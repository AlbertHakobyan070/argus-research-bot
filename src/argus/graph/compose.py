"""v4 compose (spec §3 WP-C, §2.8): section writers on their allocated notes,
the reuse rule, the R11 merge of a skipped first write, the dedupe pass and
the findings extractor.

Sectioned lengths: one ``compose.section`` call per section, which sees only
the notes the outline allocated to it (``note_ids``) plus the pinned ones,
filtered by ``writer_min_relevance`` and ``quote_verified is not False``
(``outline.usable_notes``) — never the whole evidence — and at most 24 000
chars of them (pinned first, then by relevance; the rest is recorded as a
``compose:`` line). An outline whose sections carry no ``note_ids`` (a pre-v4
checkpoint) is allocated first, by outline's repair rules. Compose writes
``panel_verdict.revise_sections`` on a panel rewrite (``next == "compose"``),
else ``outline.changed_sections`` (fresh, gap wave, extend, user revise), and
always a section not written before; every other section is reused as it was
(md, ``note_ids``, findings, re-ided in outline order) — re-extracted when it
cites ``[n]`` but has no findings. A skipped first write merges into its
neighbour (the previous section, else the next: sub-questions, notes and
focus, R11's rule), which is written once more with them; the merge sticks
for the round (compose returns the outline without the merged-away section).
When that re-write is skipped too, the neighbour keeps its version and the
notes are reported as unwritten. A skipped re-write keeps the previous
version; every section skipped raises. A section titled "Analysis" (casefold,
whitespace aside — the analyst's title, reserved) is renamed "Evidence
analysis", and compose returns the renamed outline. Sections are keyed by
title, so a repeated title (case and whitespace aside: an outline written
before titles were deduplicated, or the rename's) merges into its first
occurrence before anything is written, and compose returns the merged
outline. Flat lengths: one
``compose.flat`` call (``raise``; a reply under 40 chars or a JSON object
fails its validate hook and is retried for the markdown text) writes the body
that ``assemble_draft`` puts under ``## Findings``.

Every writer reply goes through ``normalize_cite_markers`` and loses its
footnote definitions (a ``cite:`` line each) before the
``compose.findings_extract`` pass (one call per written section; each finding
carries its verbatim ``sentence``) and the assembly. The dedupe pass cuts a
later near-duplicate of an earlier section's finding (citing no other
source; quarantine's ``claim_norm``) from a section written in this run, and
drops a section it empties — merged into its neighbour in the returned
outline, not written again.
No TL;DR here: report_builder builds it after the cuts. User revision notes
reach the writers newest first, then the panel's notes on a panel rewrite
(8 at most).
"""
from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from itertools import dropwhile, groupby

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime

from .. import llm, quarantine
from ..formulas import autoformat, clip
from . import run_config
from .archetypes import TEMPLATES
from .assemble import (ANALYSIS_SECTION, CITE_RE, assemble_draft, normalize_cite_markers, strip_duplicate_heading,
                       strip_drawings, strip_fences, strip_footnote_definitions, tables_as_lists, _code_lines)
from .glance import HEADING, shown
from .grounding import check_grounding, grounding_warning_prompt, namer
from .jsonx import parse_json_obj
from .outline import (OUTLINE_SYSTEM, _allocate, _ints, _keep_known, _merge_into, _merge_repeated,  # noqa: F401
                      _title_key, default_outline, outline_node, usable_notes)  # (re-export: moved to outline.py)
from .research import _round
from .state import OutlineSection, ResearchBrief
from .synthesis_modes import get_mode

logger = logging.getLogger("argus.compose")

_MODE_SECTION_TOKENS = {"medium": 1200, "long": 1800, "lecture": 2200}
_MIN_CHARS = 40                 # a shorter writer reply is an empty write (a skip; the flat writer: a raise)
_MAX_REVISION_NOTES = 8
_DUP_RATIO = 0.85               # = bench.metrics.cross_section_duplicate_ratio's threshold
WRITER_NOTES_CHARS = 24_000     # chars of notes per writer prompt (spec §3 WP-C)
WRITER_FORMULA_CHARS = 4_000    # and of their formulas on top of that
EVIDENCE_ANALYSIS = "Evidence analysis"     # an outline section titled "Analysis" (a reserved title, §2.8)
_FORMS = {"bullets": " (answer as a bulleted list)", "steps": " (answer as numbered steps)"}   # content.py's plan


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

SECTION_SYSTEM = """You write ONE section of a grounded research report.

Rules:
1. Use ONLY the evidence notes provided. If the evidence is thin for a
   point, say so — never bridge gaps with your own knowledge.
2. Cite with [n] immediately after each factual claim, where n is the
   source id shown on the evidence note. Multiple ids allowed: [2][5].
3. Every number, date, and name must come from a claim/quote in the
   evidence.
4. Where sources conflict, present both sides with their citations.
5. Write tight, information-dense prose. ### sub-headings and lists are
   allowed, tables and drawings are not, even if the topic asks for one:
   the program draws what the evidence holds.
6. Show a formula the section rests on (a definition, an objective, an
   estimator, a bound) instead of describing it: from the notes, in LaTeX,
   $…$ inside a sentence or $$…$$ on a line of its own for a main one,
   cited like any claim, its symbols explained. Where a note gives the
   formula, never write only that there is one ("has a closed form").
   A symbol in a sentence is LaTeX too, never Unicode letters and
   subscripts. No \\tag, no \\label, and never a formula the notes do not
   give. If they give none, do not say so unless the topic asks for one.
7. Output RAW MARKDOWN for the section BODY ONLY. Do NOT start with a
   heading, title, or bolded restatement of the section name — it is
   rendered separately; begin directly with the first sentence of
   prose. No JSON, no code fences, no Sources list (added
   automatically).
"""

FLAT_SYSTEM = """You write a complete short grounded research report in
markdown.

Rules:
1. Use ONLY the evidence notes provided; never bridge gaps with your own
   knowledge. If evidence is thin, say so.
2. Cite with [n] after each factual claim, n = the source id on the
   evidence note. Every number/date/name must come from the evidence.
3. Write the findings as short paragraphs or a numbered list, each point
   1-2 sentences with its citations. No headings (added automatically), no
   tables and no drawings, even if the question asks for one (the program
   draws what the evidence holds), no summary paragraph, no Sources
   section (added automatically).
4. Show a formula the answer rests on instead of describing it or saying
   that there is one: from the notes, in LaTeX, $…$ inside a sentence or
   $$…$$ on a line of its own, cited like any claim, its symbols explained,
   in LaTeX too, never in Unicode letters and subscripts. Never one the
   notes do not give. If they give none, do not say so unless the question
   asks for one.
5. Output RAW MARKDOWN only — no JSON, no code fences.
"""

TLDR_SYSTEM = """Write a single short paragraph (80-400 chars) answering
the user's question from the evidence notes only. Cite with [n] inline
(n = source id). Write a formula or a symbol in LaTeX between $ signs. If
the evidence can't answer, say so plainly. Output raw text only."""

EXTRACT_SYSTEM = """Extract the factual findings from ONE section of a
research report. A finding = one claim with the source ids it cites.

Return ONLY JSON:
{"findings": [{"claim": "...", "sentence": "...", "source_ids": [2, 5],
               "confidence": "high|medium|low"}]}

Rules:
- claim: the fact, condensed from the section — never invented.
- sentence: the section's own sentence (or adjacent sentences) stating
  it, copied VERBATIM with its [n] markers: character for character, no
  rewording, no shortening. A formula between $ signs is copied too (in
  JSON every backslash is doubled).
- source_ids: the [n] numbers cited by that sentence.
- Skip sentences with no citation.
"""


# ---------------------------------------------------------------------------
# Notes
# ---------------------------------------------------------------------------

def _is_local_note(n: dict) -> bool:
    """User-appended vault material (file:///) — pinned, never crowded out."""
    return str(n.get("source_url") or "").startswith("file:///")


def render_notes(evidence: list[dict], note_ids, *, max_chars: int = WRITER_NOTES_CHARS,
                 pinned: frozenset[int] = frozenset()) -> str:
    """The notes with a source id in ``note_ids`` (None: every note), plus the
    local and ``pinned`` ones, as ``[n]``-labelled blocks for a writer prompt
    — pinned first, then by relevance; a claim whose quote failed
    verification is left out — within ``max_chars`` of notes: the ones past
    it (the lowest relevance) are dropped (``_notes_within`` names them)."""
    return _notes_within(evidence, note_ids, max_chars=max_chars, pinned=pinned)[0]


def _note_block(n: dict, formulas: bool = True) -> str:
    """One note as a writer gets it, without the claims that are a formula ("The bound: $…$") if not ``formulas``."""
    claims = "\n".join(
        f"   • {c.get('text')} (conf: {c.get('confidence', 'medium')})"
        + (f'\n     quote: "{c.get("quote")}"'
           if c.get("quote") and c["quote"] not in (c.get("text") or "") else "")      # a formula is its own quote
        for c in n.get("claims") or []
        if c.get("quote_verified") is not False and (formulas or not re.search(r": \$.+\$$", str(c.get("text") or ""))))
    return (f"[{n.get('source_id')}] {n.get('title') or '(untitled)'} — {n.get('source_url')}\n"
            f"   relevance {n.get('relevance')}/5, stance: {n.get('stance')}\n{claims}")


def _notes_within(evidence: list[dict], note_ids, *, max_chars: int = WRITER_NOTES_CHARS,
                  pinned: frozenset[int] = frozenset()) -> tuple[str, str]:
    """``render_notes``' block, and what it leaves out, "" for nothing: over ``max_chars`` whole notes, the
    least relevant first. The formulas come on top, the most relevant notes' first: every source of a
    topic has the same few, so they cost no note its place."""
    def is_pinned(n: dict) -> bool:
        return _is_local_note(n) or int(n.get("source_id") or 0) in pinned

    wanted = None if note_ids is None else set(note_ids)
    picked = [n for n in evidence if wanted is None or int(n.get("source_id") or 0) in wanted or is_pinned(n)]
    picked.sort(key=lambda n: (is_pinned(n), int(n.get("relevance") or 0)), reverse=True)
    ids = [int(n.get("source_id") or 0) for n in picked]
    blocks = [_note_block(n, formulas=False) for n in picked]
    while sum(map(len, blocks)) > max_chars:
        blocks.pop()
    bare: list[int] = []
    for i, n in enumerate(picked[:len(blocks)]):
        block = _note_block(n)
        if sum(map(len, blocks)) - len(blocks[i]) + len(block) <= max_chars + WRITER_FORMULA_CHARS:
            blocks[i] = block
        else:
            bare.append(ids[i])
    left_out = [f"{what}notes [{', '.join(map(str, some))}]"
                for what, some in (("", ids[len(blocks):]), ("the formulas of ", bare)) if some]
    return "\n\n".join(blocks) or "(no evidence notes)", ", ".join(left_out)


def _budget_lines(rnd: int, title: str, left_out: str) -> list[str]:
    return [f'[r{rnd}] compose: section "{title}" — {left_out} over the writer budget'] if left_out else []


def _cut_lines(rnd: int, title: str, res: llm.LLMResult) -> list[str]:
    cut = res.record.finish_reason == "length"                 # still, after the second call llm.complete makes for it
    lines = [f'[r{rnd}] compose: section "{title}" — written from a reply cut off at the token limit'] if cut else []
    if strip_drawings(text := strip_fences(res.text)) != text:
        lines.append(f'[r{rnd}] compose: section "{title}" — a drawing by the writer left out: nothing stands behind its arrows')
    return lines


def _footnote_lines(rnd: int, title: str, ids: list[int]) -> list[str]:
    return [f'[r{rnd}] cite: removed footnote definition [^{i}] in section "{title}"' for i in ids]


def _pinned_ids(notes: list[dict], fetched: list[dict]) -> frozenset[int]:
    out = set()
    for n in notes:
        i = int(n["source_id"])
        if _is_local_note(n) or (0 < i <= len(fetched) and fetched[i - 1].get("pinned")):
            out.add(i)
    return frozenset(out)


def _revision_block(notes: list[str]) -> str:
    if not notes:
        return ""
    return "\n\nREVISION NOTES (must address):\n" + "\n".join(f"- {n}" for n in notes)


# ---------------------------------------------------------------------------
# The findings extractor
# ---------------------------------------------------------------------------

def _parse_findings(text: str) -> list[dict]:
    data = parse_json_obj(text, require_any=("findings",))
    raw = data.get("findings")
    if not isinstance(raw, list):
        raise ValueError(f"'findings' is {type(raw).__name__}, not a list")
    return [f for f in raw if isinstance(f, dict)]


def extract_findings(title: str, md: str, fetched: list[dict], *, engines, rnd: int
                     ) -> tuple[list[dict], list[dict], list[str]]:
    """The findings of one section (or of the analysis): ``(findings, model
    call records, errors)``. One ``compose.findings_extract`` call; each
    finding keeps the verbatim ``sentence`` (markers normalised) and cites
    the ids in it that the model's ``source_ids`` name — every id in it when
    the model names none of them, the model's when the sentence has none. A
    finding citing nothing is left out; one citing only unknown ids is kept
    (report_builder cuts it). A skipped call is the declared ``[r<k>] skip:
    compose.findings_extract <title> (…)`` line."""
    by_id = {i + 1: f.get("url") or "" for i, f in enumerate(fetched)}
    try:
        res = llm.complete("compose.findings_extract", [
            SystemMessage(content=EXTRACT_SYSTEM),
            HumanMessage(content=f"Section: {title}\n\n{md}\n\nReturn the findings JSON.")],
            # 4000: the proxy's reasoning models spend part of the budget thinking; at 2000 the JSON was cut off.
            # It copies the cited sentences: a text over 6000 chars needs more, in the same proportion.
            engines=engines, temperature=0.1, max_tokens=max(4000, len(md) * 2 // 3), validate=_parse_findings,
            item=title)
    except llm.EngineSkipped as e:
        logger.warning("compose.findings_extract skipped for %r (%s)", title, e)
        return [], [a.model_dump() for a in e.attempts], [f"[r{rnd}] skip: compose.findings_extract {title} ({e})"]
    out: list[dict] = []
    for fd in res.parsed:
        claim = str(fd.get("claim") or "").strip()
        if not claim:
            continue
        sentence = normalize_cite_markers(str(fd.get("sentence") or "")).strip()
        marked, named = list(dict.fromkeys(int(i) for i in CITE_RE.findall(sentence))), _ints(fd.get("source_ids"))
        ids = [i for i in marked if i in named] or marked or named
        if not ids:
            continue
        confidence = fd.get("confidence") if fd.get("confidence") in ("high", "medium", "low") else "medium"
        out.append({"claim": clip(autoformat(claim), 600), "citation_urls": [by_id[i] for i in ids if by_id.get(i)],
                    "confidence": confidence, "section": title, "source_ids": ids, "sentence": sentence,
                    "status": "kept"})
    return out, [r.model_dump() for r in res.records], []


# ---------------------------------------------------------------------------
# Validated assessment — honest metrics, not LLM self-grading.
# ---------------------------------------------------------------------------

def build_assessment(sections: list[dict], findings: list[dict],
                     coverage: dict, brief: ResearchBrief) -> dict:
    per_section: list[dict] = []
    claims_per_section: dict[str, int] = {}
    for s in sections:
        title = s.get("title", "")
        n_claims = sum(1 for f in findings if f.get("section") == title)
        confs = [f.get("confidence") for f in findings
                 if f.get("section") == title]
        high = sum(1 for c in confs if c == "high")
        conf = ("high" if confs and high >= len(confs) / 2
                else "low" if n_claims == 0 else "medium")
        gaps = [brief.sub_questions[i].q
                for i in (s.get("sub_qs") or [])
                if str(i) in coverage and coverage[str(i)] < 2
                and i < len(brief.sub_questions)]
        per_section.append({
            "name": title, "confidence": conf,
            "open_challenges": [f"thin evidence: {g}" for g in gaps[:3]],
            "claim_count": n_claims,
        })
        claims_per_section[title] = n_claims
    n_findings = len(findings)
    n_cites = sum(len(f.get("citation_urls") or []) for f in findings)
    return {
        "sections": per_section,
        "overall_relevancy": ("high" if n_findings >= 6 else
                              "medium" if n_findings >= 2 else "low"),
        "knowledge_density": {
            "claims_per_section": claims_per_section,
            "citations_per_claim": round(n_cites / n_findings, 2)
            if n_findings else 0.0,
            "conflict_markers": 0,   # not computed in v3 — always 0
        },
        "reviewer_unsupported": [],
        "reviewer_fabrication_flags": [],
    }


def _no_evidence_md(topic: str, *, length: str, fetched_count: int,
                    reason: str) -> str:
    mode = get_mode(length)
    return (
        f"# {topic}\n\n"
        "⚠️ **Synthesis could not produce findings.**\n\n"
        "- **Class:** `synthesis_no_evidence`\n"
        f"- **Mode:** {mode.label}\n"
        f"- **Fetched evidence:** {fetched_count} item(s)\n"
        f"- **Reason:** {reason or '(no reason given)'}\n\n"
        "This is a classified synthesis failure (not a successful "
        "report). The pipeline could not derive at least one grounded, "
        "cited finding from the digested evidence.\n\n"
        "**Try:**\n"
        "1. `/research <narrower scope>` — fewer sub-topics, more "
        "concrete entity.\n"
        "2. Retry in a minute — transient proxy errors auto-recover.\n"
        "3. If it persists, the topic may genuinely have thin public "
        "coverage.\n"
    )


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------

def _emit(runtime: Runtime | None, kind: str, data: dict) -> None:
    if runtime is not None:
        runtime.stream_writer({"kind": kind, "node": "compose", "data": data})


class _Ctx:
    """What every writer of one compose run shares."""

    def __init__(self, state, rc: run_config.RunConfig, brief: ResearchBrief, notes: list[dict],
                 revision_notes: list[str], n_sections: int):
        self.state, self.rc, self.brief, self.notes = state, rc, brief, notes
        self.fetched = state.get("fetched") or []
        self.pinned = _pinned_ids(notes, self.fetched)
        self.revision_notes = revision_notes
        self.n_sections = n_sections
        self.rnd = _round(state)
        self.grounding_warn = grounding_warning_prompt(check_grounding(state), state.get("user_request") or "")
        self.block = block = shown(state.get("content"))
        self.shown = (f"\n\nSHOWN ABOVE YOUR TEXT, under \"{HEADING}\" (the reader has read it: do not repeat it, "
                      f"explain it, say what it rests on and where it does not hold, never write that the evidence lacks "
                      f"what it states"
                      + ("; what the revision notes ask of a table or a diagram is done there, write none" if revision_notes else "")
                      + f"):\n{block}" if block else "")
        if copied := (state.get("content") or {}).get("samples"):
            ids = dict.fromkeys(f"[{s['source_id']}]" for s in copied)
            self.shown += (f"\n\nBelow your text the program puts code from {' and '.join(ids)}: write no code yourself, and "
                           "never that the evidence has none.")
        self._forms = (state.get("content") or {}).get("forms") or {}

    def ask(self, k: int) -> str:
        """Sub-question ``k`` with the form its answer should take."""
        return f"- {self.brief.sub_questions[k].q}{_FORMS.get(self._forms.get(str(k)), '')}"


_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def _uncopied(md: str, above: str) -> str:
    """``md`` without a copy of the whole block ``above`` it. A part of it stays, and so does a list that the writer goes
    on with: the labels in it are those of the writer's own points, too."""
    def words(line: str) -> str:
        return " ".join(re.findall(r"\w+", CITE_RE.sub("", _ITEM.sub("", line)).lower())) or line.strip()   # or a fence

    block = above.split("\n")
    said = {words(line) for line in ("", HEADING, *block)}
    entries = {words(line) for line in block if CITE_RE.search(line)}
    out: list[str] = []
    for own, lines in groupby([*md.split("\n"), ""], key=lambda line: words(line) not in said):
        run = list(lines)
        after = next((i for i in range(len(run), 0, -1) if words(run[i - 1]) in entries), 0)      # the last entry's
        whole = entries <= {words(line) for line in run} and after < len(run)
        out += ["", *dropwhile(lambda line: not line.strip(), run[after:])] if whole and not own else run
    return "\n".join(out).strip()


def _body(reply: str, title: str = "", above: str = "") -> tuple[str, list[int]]:
    """A writer's reply after its clean-up — without a fence around it, a repeated ``title`` and footnote definitions,
    a table as a list, no drawing, no copy of the block ``above`` it, no loop (a small model can fall into one) — and
    the definitions' ids. A cut-off reply and the second one are weighed after it, too."""
    md, defs = strip_footnote_definitions(tables_as_lists(normalize_cite_markers(autoformat(
        strip_duplicate_heading(strip_drawings(strip_fences(reply)), title)))))
    if above:
        md = _uncopied(md, _body(above)[0])                     # its tables are lists by now, as the copy's are
    head, said = "", []                                         # the sentences, each with the heading it stands under
    for b in quarantine._blocks(md := md.strip()):
        head = b.lines[0] if b.kind == "heading" else head
        said += [(head, s) for s in b.sentences]
    if 2 * len(set(said)) <= len(said):                         # at least half of it is there a second time
        md = quarantine.cut(md, [i for i, s in enumerate(said) if s in said[:i]])
    return md, defs


# How a whole sentence ends; a citation or a formula ends one that has no full stop.
_ENDS = re.compile(r"(?:[.!?…。！？։]|\[\d{1,3}\]|(?<=\S)\$)[\"'”’»)*_`]*\Z")


def _whole(md: str, res: llm.LLMResult) -> str:
    """The text of a cut-off reply without the code, the sentence or the heading that the token limit broke off; of any other, ``md``."""
    if res.record.finish_reason != "length":
        return md
    lines = md.split("\n")
    while _code_lines([*lines, ""])[-1]:                        # in a block still open: it would go on through the report
        lines.pop()
    said = quarantine.sentences(md := "\n".join(lines).rstrip() or md)
    if said and md.endswith(said[-1]) and not _ENDS.search(said[-1]):
        md = quarantine.cut(md, [len(said) - 1]) or md
    return re.sub(r"(?:\n+#{1,6} [^\n]*)+\Z", "", md)


def _write_section(ctx: _Ctx, section: OutlineSection, note_ids: list[int]
                   ) -> tuple[str | None, list[dict], list[str], list[str]]:
    """One ``compose.section`` write: ``(md | None, records, error lines, notes on the text)``."""
    mode = get_mode(ctx.rc.length)
    title = section.title
    covered = "\n".join(ctx.ask(i) for i in section.sub_qs if i < len(ctx.brief.sub_questions))
    notes, left_out = _notes_within(ctx.notes, note_ids, pinned=ctx.pinned)
    lines = _budget_lines(ctx.rnd, title, left_out)
    human = (
        f"Report topic: {ctx.state.get('user_request')}\n"
        f"Section: {title}\n"
        f"Focus: {section.focus or '(general)'}\n"
        f"Sub-questions to answer here:\n{covered or '- (general coverage)'}\n"
        f"Target: ~{max(400, mode.target_chars_max // max(1, ctx.n_sections))} chars."
        f"{_revision_block(ctx.revision_notes)}{ctx.shown}\n\n"
        f"EVIDENCE NOTES:\n{notes}\n\n"
        "Write the section body markdown now."
    )

    def chars(reply: str) -> int:                               # none for a reply too short to be the section
        n = len(_body(reply, title, ctx.block)[0])
        return n if n >= _MIN_CHARS else 0

    try:
        res = llm.complete("compose.section", [SystemMessage(content=SECTION_SYSTEM + ctx.grounding_warn),
                                               HumanMessage(content=human)],
                           engines=ctx.rc.engines, temperature=mode.temperature,
                           max_tokens=_MODE_SECTION_TOKENS.get(ctx.rc.length, 1200),
                           size=chars, item=title)
    except llm.EngineSkipped as e:
        logger.warning("compose.section skipped for %r (%s)", title, e)
        return None, [a.model_dump() for a in e.attempts], [*lines, f"[r{ctx.rnd}] skip: compose.section {title} ({e})"], []
    md, defs = _body(res.text, title, ctx.block)
    if len(md) < _MIN_CHARS:
        res.record.ok, res.record.error = False, "empty reply"
        lines.append(f"[r{ctx.rnd}] skip: compose.section {title} (empty reply)")
        return None, [r.model_dump() for r in res.records], lines, []
    return (_whole(md, res), [r.model_dump() for r in res.records], lines,
            [*_cut_lines(ctx.rnd, title, res), *_footnote_lines(ctx.rnd, title, defs)])


# ---------------------------------------------------------------------------
# The dedupe pass
# ---------------------------------------------------------------------------

def _dedupe(order: list[str], mds: dict[str, str], found: dict[str, list[dict]], written: set[str],
            named: quarantine.Namer) -> list[str]:
    """In place: a finding of a section written in this run whose claim
    nearly repeats (ratio ≥ 0.85) a finding of an earlier section, citing no
    source that one does not and about no other of the run's names, is cut
    from that section's md (its whole sentences) and dropped — unless its sentences also state another finding
    of that section, or cannot be located. The first occurrence wins; a reused
    section is never touched. Returns the written sections it emptied."""
    seen: list[tuple[str, str, set[int]]] = []               # (claim, normalised, its sources)
    emptied: list[str] = []
    for title in order:
        mine = found.get(title) or []
        if title in written:
            claims = [quarantine.claim_norm(f["claim"]) for f in mine]
            # ponytail: every claim against every earlier one through difflib, O(n²) over one
            # report's findings (tens to a few hundred); an index if reports grow far past that.
            dup = [any(set(f.get("source_ids") or []) <= ids
                       and SequenceMatcher(None, claim, s, autojunk=False).ratio() >= _DUP_RATIO
                       and not quarantine.differ(f["claim"], text, named) for text, s, ids in seen)
                   for f, claim in zip(mine, claims)]
            where = [quarantine.locate(f.get("sentence") or f["claim"], mds[title]) or [] for f in mine]
            keep_at = {i for k, idx in enumerate(where) if not dup[k] for i in idx}
            gone = {k for k, idx in enumerate(where) if dup[k] and idx and not set(idx) & keep_at}
            if gone:
                mds[title] = quarantine.cut(mds[title], {i for k in gone for i in where[k]})
                found[title] = [f for k, f in enumerate(mine) if k not in gone]
                if not mds[title].strip():
                    emptied.append(title)
        seen.extend((f["claim"], quarantine.claim_norm(f["claim"]), set(f.get("source_ids") or []))
                    for f in found.get(title) or [])
    return emptied


# ---------------------------------------------------------------------------
# The node
# ---------------------------------------------------------------------------

def _extras(state, brief: ResearchBrief, rc: run_config.RunConfig, sections: list[dict], findings: list[dict],
            draft: str) -> dict:
    """The v3 title-page assessment and the lecture appendix (mode-dependent)."""
    mode = get_mode(rc.length)
    fetched = state.get("fetched") or []
    out: dict = {}
    if mode.include_validated_assessment:
        out["validated_assessment"] = build_assessment(sections, findings, state.get("coverage") or {}, brief)
    if mode.include_appendix:
        cites = sum(len(f.get("citation_urls") or []) for f in findings)
        out["lecture_appendix"] = {
            "methodology": (
                f"{len(state.get('queries') or [])} live queries across "
                f"Exa/DDGS/arXiv/GitHub; {len(fetched)} sources fetched; "
                f"{len(state.get('evidence') or [])} digested into evidence notes over "
                f"{state.get('research_rounds') or 1} wave(s)."),
            "tool_calls": [f"{q.get('provider')}: {q.get('query')}" for q in (state.get("queries") or [])][:30],
            "density_metrics": {
                "total_chars": len(draft), "total_findings": len(findings), "total_citations": cites,
                "unique_sources": len(fetched),
                "avg_citations_per_finding": round(cites / len(findings), 2) if findings else 0.0,
            },
        }
    return out


def _records(calls: list[dict]) -> list[llm.CallRecord]:
    """The attempt records an all-skipped EngineError carries (as research's does)."""
    return [llm.CallRecord(**c) for c in calls]


def _extract_all(ctx: _Ctx, written: dict[str, str], pool_size: int
                 ) -> tuple[dict[str, list[dict]], list[dict], list[str], bool]:
    """Extraction over every given section, on the pool: (findings by
    section, records, errors, every attempted extraction skipped)."""
    found: dict[str, list[dict]] = {}
    calls: list[dict] = []
    errors: list[str] = []
    skipped = 0
    with ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix="argus-extract") as ex:
        futs = {t: ex.submit(extract_findings, t, md, ctx.fetched, engines=ctx.rc.engines, rnd=ctx.rnd)
                for t, md in written.items()}
        for title, fut in futs.items():
            fs, recs, errs = fut.result()
            found[title] = fs
            calls.extend(recs)
            errors.extend(errs)
            skipped += bool(errs)
    return found, calls, errors, bool(written) and skipped == len(written)


def _json_object(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:                          # not JSON: a markdown body
        return False


_JSON_FENCE = re.compile(r"```json[ \t\r]*\n", re.IGNORECASE)            # a leading ```json fence line


def _flat_body(text: str, above: str = "") -> tuple[str, list[int]]:
    """``compose.flat``'s validate hook: the reply as a body without its
    footnote definitions (and their ids), at least as long as a section's and
    no JSON object — bare, or behind a leading ```json fence line, closed or
    not (either is retried, then the role raises)."""
    reply = strip_fences(text)
    obj = strip_footnote_definitions(reply)[0].strip()      # as it came: written anew, a formula or [1, 2] in it is no JSON
    if fence := _JSON_FENCE.match(obj):         # strip_fences keeps a fence it finds no match for
        obj = re.sub(r"\n[ \t]*```[ \t]*\Z", "", obj[fence.end():]).strip()
    if obj.startswith("{") and _json_object(obj):
        raise ValueError("a JSON object is no report body")
    md, defs = _body(text, above=above)
    if len(md) < _MIN_CHARS:
        raise ValueError(f"a {len(md)}-char reply is no report body (at least {_MIN_CHARS})")
    return md, defs


def _flat(state, ctx: _Ctx, pv: dict, runtime: Runtime | None) -> dict:
    rc = ctx.rc
    prior = [s for s in state.get("sections") or [] if s.get("title") == "Report"]
    if pv.get("next") == "compose" and "Report" not in (pv.get("revise_sections") or []) and prior:
        section = prior[0]                       # a panel rewrite of other sections only (the analysis)
        findings = [{**f, "status": "kept"} for f in state.get("findings") or [] if f.get("section") == "Report"]
        calls, errors = [], []
        _emit(runtime, "section", {"title": "Report", "ok": True, "chars": len(section["md"]), "reused": True})
    else:
        mode = get_mode(rc.length)
        system = (TLDR_SYSTEM if rc.length == "tldr" else FLAT_SYSTEM) + ctx.grounding_warn
        notes, left_out = _notes_within(ctx.notes, None, pinned=ctx.pinned)
        forms = "\n".join(ask for k in range(len(ctx.brief.sub_questions)) if (ask := ctx.ask(k)).endswith(tuple(_FORMS.values())))
        human = (f"Question: {state.get('user_request')}\n"
                 f"Target length: {mode.target_chars_min}-{mode.target_chars_max} chars.\n"
                 f"Emphasis: {TEMPLATES[ctx.brief.archetype]['flat']['body_emphasis']}."
                 + (f"\nForm of the answers:\n{forms}" if forms else "") +
                 f"{_revision_block(ctx.revision_notes)}{ctx.shown}\n\n"
                 f"EVIDENCE NOTES:\n{notes}\n\n"
                 "Write the markdown now.")
        res = llm.complete("compose.flat", [SystemMessage(content=system), HumanMessage(content=human)],
                           engines=rc.engines, temperature=mode.temperature, max_tokens=mode.max_tokens,
                           validate=lambda text: _flat_body(text, ctx.block),
                           size=lambda reply: len(_body(reply, above=ctx.block)[0]))
        calls = [r.model_dump() for r in res.records]
        md, defs = res.parsed
        md = _whole(md, res)
        section = {"title": "Report", "md": md, "note_ids": [int(n["source_id"]) for n in ctx.notes]}
        found, ecalls, eerrors, all_skipped = _extract_all(ctx, {"Report": md}, 1)
        calls.extend(ecalls)
        errors = [*_budget_lines(ctx.rnd, "Report", left_out), *_cut_lines(ctx.rnd, "Report", res),
                  *_footnote_lines(ctx.rnd, "Report", defs), *eerrors]
        findings = found["Report"]
        if all_skipped:
            raise llm.EngineError(f"compose: the findings extraction was skipped ({eerrors[0]})",
                                  role="compose.findings_extract", attempts=_records(ecalls))
        _emit(runtime, "section", {"title": "Report", "ok": True, "chars": len(md), "reused": False})
    findings = [{**f, "id": f"f{i}"} for i, f in enumerate(findings)]
    draft = assemble_draft(tldr=None, sections=[section], analysis_md=None, fetched=ctx.fetched, flat=True)
    return {
        "draft_md": draft, "sections": [section], "findings": findings,
        "compose_runs": int(state.get("compose_runs") or 0) + 1,
        "model_calls": calls, "errors": errors,
        "messages": [{"role": "assistant", "content": f"🧠 Composed flat report, {len(findings)} findings."}],
        **_extras(state, ctx.brief, rc, [section], findings, draft),
    }


def _merge_skipped(outline: list[OutlineSection], lost: list[str], alive: set[str]
                   ) -> dict[str, tuple[OutlineSection, list[str]]]:
    """R11: each skipped first write merges into its neighbour — the previous
    section still alive, else the next one — as outline's ``_merge_into`` does
    (sub-questions, notes, focus): ``{neighbour: (its merged copy, the
    merged-away titles)}``."""
    order = [s.title for s in outline]
    by_title = {s.title: s for s in outline}
    plan: dict[str, tuple[OutlineSection, list[str]]] = {}
    for title in lost:
        k = order.index(title)
        before = [t for t in order[:k] if t in alive]
        into = before[-1] if before else next(t for t in order[k + 1:] if t in alive)
        merged, srcs = plan.setdefault(into, (by_title[into].model_copy(deep=True), []))
        _merge_into(merged, by_title[title])
        srcs.append(title)
    return plan


def compose_node(state, runtime: Runtime | None = None) -> dict:
    """Write (or rewrite) the report sections from their allocated notes."""
    rc = run_config.require(state)
    brief = ResearchBrief.model_validate(state.get("brief") or {})
    fetched = state.get("fetched") or []
    runs = int(state.get("compose_runs") or 0) + 1
    notes = usable_notes(state.get("evidence") or [], fetched, rc.research.writer_min_relevance)
    if not notes:
        reason = (f"No digested evidence note reached relevance >= {rc.research.writer_min_relevance} "
                  "with at least one verified claim.")
        return {"draft_md": _no_evidence_md(state.get("user_request") or "", length=rc.length,
                                            fetched_count=len(fetched), reason=reason),
                "findings": [], "sections": [], "compose_runs": runs,
                "messages": [{"role": "assistant", "content": "⚠️ Compose: no usable evidence."}]}

    pv = state.get("panel_verdict") or {}
    panel_rewrite = pv.get("next") == "compose"
    revision_notes = [*reversed(state.get("revision_notes") or []),
                      *((pv.get("notes") or []) if panel_rewrite else [])][:_MAX_REVISION_NOTES]
    outline = [OutlineSection.model_validate(s) for s in (state.get("outline") or {}).get("sections") or []]
    changed = (state.get("outline") or {}).get("changed_sections")
    renamed = [s for s in outline if _title_key(s.title) == _title_key(ANALYSIS_SECTION)]
    for s in renamed:           # "Analysis" is the analyst's title (§2.8 Allocation): the section is renamed
        s.title = EVIDENCE_ANALYSIS
    n_sections = len(outline)
    # every section below is keyed by its title: a repeat (an older outline, or the rename's "Evidence
    # analysis", any case) merges into its first occurrence, never collapses into one body
    outline = _merge_repeated(outline)
    merged = len(outline) < n_sections
    if (renamed or merged) and changed is not None:     # each changed title as the title that survives the merge
        alive = {_title_key(s.title): s.title for s in outline}
        keys = (_title_key(EVIDENCE_ANALYSIS) if _title_key(t) == _title_key(ANALYSIS_SECTION) else _title_key(t)
                for t in changed)
        changed = list(dict.fromkeys(alive[k] for k in keys if k in alive))
    ctx = _Ctx(state, rc, brief, notes, revision_notes, len(outline))
    if not outline:
        return _flat(state, ctx, pv, runtime)
    legacy = not any(s.note_ids for s in outline)           # a pre-v4 checkpoint's outline: allocate first
    if legacy:
        _keep_known(outline, {int(n["source_id"]) for n in notes})
        _allocate(outline, notes)

    # a text that rests on a source the reader left out since is no earlier version: it is written anew
    gone = {int(n["source_id"]) for n in state.get("evidence_out") or []}
    prior = {s["title"]: s for s in state.get("sections") or []
             if not gone & {*(s.get("note_ids") or []), *map(int, CITE_RE.findall(s["md"]))}}
    if panel_rewrite:
        targets = set(pv.get("revise_sections") or [])
    else:
        targets = {s.title for s in outline} if changed is None else set(changed)
    order = [s.title for s in outline]
    to_write = [s for s in outline if s.title in targets or s.title not in prior]
    pool_size = max(1, min(rc.compose.concurrency, len(outline)))

    calls: list[dict] = []
    errors: list[str] = []
    note_ids = {s.title: list(s.note_ids) for s in outline}
    mds: dict[str, str] = {}
    about: dict[str, list[str]] = {}                             # the notes on each text of this run as it stands
    written: set[str] = set()
    failed: set[str] = set()                                     # a write of this run that was skipped

    def run(batch: list[tuple[OutlineSection, list[int]]]) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        with ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix="argus-compose") as ex:
            for (section, _), (md, recs, lines, notes) in zip(batch, ex.map(lambda b: _write_section(ctx, *b), batch)):
                calls.extend(recs)
                errors.extend(lines)
                if md is not None:
                    about[section.title] = notes
                out[section.title] = md
        return out

    for title, md in run([(s, note_ids[s.title]) for s in to_write]).items():
        if md is not None:
            mds[title] = md
            written.add(title)
        elif title in prior:                                     # a skipped re-write keeps the previous version
            failed.add(title)
    for title in order:
        if title in prior and title not in mds:
            mds[title] = prior[title]["md"]
            note_ids[title] = list(prior[title].get("note_ids") or [])
    lost = [s.title for s in to_write if s.title not in mds]
    if lost and not mds:
        raise llm.EngineError("compose: every section was skipped", role="compose.section", attempts=_records(calls))
    plan = _merge_skipped(outline, lost, set(mds))
    if plan:
        batch = [(merged, list(merged.note_ids)) for merged, _ in plan.values()]
        for (merged, ids), md in zip(batch, run(batch).values()):
            title = merged.title
            if md is not None:
                mds[title], note_ids[title] = md, ids
                written.add(title)
                failed.discard(title)
            else:
                for src in plan[title][1]:
                    errors.append(f'[r{ctx.rnd}] compose: section "{src}" dropped — notes '
                                  f'{", ".join(map(str, note_ids[src])) or "none"} not written '
                                  f'(its merge into "{title}" was skipped)')
    order = [t for t in order if t in mds]

    # A reused section that cites [n] but has no findings is extracted again (its md stays as it is).
    had = {f.get("section") for f in state.get("findings") or []}
    extract = {t: mds[t] for t in order if t in written or (t not in had and CITE_RE.search(mds[t]))}
    found, ecalls, eerrors, all_skipped = _extract_all(ctx, extract, pool_size)
    calls.extend(ecalls)
    errors.extend(eerrors)
    for title in order:
        if title not in extract:
            found[title] = [{**f, "status": "kept"} for f in state.get("findings") or [] if f.get("section") == title]
    if all_skipped and not any(found.values()):
        raise llm.EngineError(f"compose: every findings extraction was skipped ({eerrors[0]})",
                              role="compose.findings_extract", attempts=_records(ecalls))
    emptied: list[str] = []
    if rc.compose.dedupe_pass:
        emptied = _dedupe(order, mds, found, written, namer([*brief.entities, *brief.options]))
        for title in emptied:
            errors.append(f'[r{ctx.rnd}] compose: section "{title}" dropped — the dedupe pass cut every sentence '
                          "(each repeats an earlier section)")
            del mds[title]
        order = [t for t in order if t in mds]
    errors += [line for t in order for line in about.get(t, [])]

    sections = [{"title": t, "md": mds[t], "note_ids": note_ids[t]} for t in order]
    findings = [{**f, "id": f"f{i}"} for i, f in enumerate(f for t in order for f in found[t])]
    for title in [s.title for s in outline]:
        if title in mds:
            _emit(runtime, "section", {"title": title, "ok": title not in failed, "chars": len(mds[title]),
                                       "reused": title not in written})
        else:
            _emit(runtime, "section", {"title": title, "ok": False, "chars": 0, "reused": False})
    draft = assemble_draft(tldr=None, sections=sections, analysis_md=None, fetched=fetched, flat=False)
    mode = get_mode(rc.length)
    out = {
        "draft_md": draft, "sections": sections, "findings": findings, "compose_runs": runs,
        "model_calls": calls, "errors": errors,
        "messages": [{"role": "assistant",
                      "content": (f"🧠 Composed {len(sections)} sections ({len(written)} written), "
                                  f"{len(findings)} findings ({mode.label}).")}],
        **_extras(state, brief, rc, sections, findings, draft),
    }
    final = [plan[s.title][0] if s.title in plan else s for s in outline if s.title not in lost]
    if emptied:                 # each merges into its neighbour as a skipped first write does, with no re-write
        merges = _merge_skipped(final, emptied, set(mds))
        final = [merges[s.title][0] if s.title in merges else s for s in final if s.title not in emptied]
    if plan or legacy or renamed or merged or emptied:     # the outline as it stands for the rest of the round
        gone = {*lost, *emptied}
        out["outline"] = {"sections": [s.model_dump() for s in final],
                          "changed_sections": None if changed is None else [t for t in changed if t not in gone]}
    return out


__all__ = ["outline_node", "compose_node", "render_notes", "extract_findings", "build_assessment",
           "default_outline", "SECTION_SYSTEM", "FLAT_SYSTEM", "TLDR_SYSTEM", "OUTLINE_SYSTEM", "EXTRACT_SYSTEM"]

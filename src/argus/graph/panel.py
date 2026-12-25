"""v4 review panel (spec §3 WP-C, §2.8 R1/R14): batched grounding, the
coverage judge, the precision scan and a deterministic merge that writes
``panel_verdict.next``.

- **grounding** (``panel.grounding``, ``skip_item``): batches of at most
  ``judge_batch_size`` findings grouped by section, each prompt holding
  exactly the batch's cited notes — of each the two claims nearest to every
  finding that cites it (by word overlap), the one that says most of what
  those two leave open, and at least 3, quotes up to 250 chars — within
  24 000 chars (system + human); a batch over that is halved
  until it fits, and a single finding still over it is skipped. Batches run
  on a pool of 3. Every finding gets a verdict of its own: one a reply says
  nothing about is asked for again (the verdicts of both replies count) and
  is **unjudged** without one (``judged < total``), never passed; so is a
  whole batch that is skipped, fails or returns unparseable JSON — an id
  that, normalised (``[f3]``, ``F3``, ``3``, a ``finding_id`` key), names no
  finding of the batch included. When the judge served a model of a writer's
  family, the batches are rerun once on an engine of the binding from another
  family (``panel.diversity_rerun``); the rerun's verdict counts when it
  judged as much, else ``judge_not_diverse``. The rejected findings are
  judged once more: only what both looks reject stays flagged
  (``judge_verdicts["second_look"]``).
- **coverage** (``panel.coverage``, ``skip_item``): weak sections and the
  sub-questions no section answers (``missing_sub_qs``).
- **precision** (``panel.precision_mode``): the deterministic
  ``precision.scan`` (``uncited_specifics``), no LLM.

``next`` is coverage first: an eligible gap (R14: a sub-question under
``coverage_min_strong`` or owned by no section, then ``missing_sub_qs``,
minus the sub-questions whose last gap wave added no strong note) goes back
to ``research`` while ``gap_waves < gap_waves_max``; else a wanted rewrite (a
flagged share ≥ ``rewrite_flag_ratio`` of the judged findings, or a weak
section) goes to ``compose`` while ``revision_rounds <
max_compose_revisions``; else ``report_builder``. The verdict is also written
as the v2 ``review_verdict``.
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime

from .. import llm
from ..engines.registry import family
from ..formulas import clip, fold
from . import precision, run_config
from .assemble import ANALYSIS_SECTION, CITE_RE
from .calc import stated_numbers
from .glance import HEADING, shown
from .insight import _STOP
from .jsonx import parse_json_obj
from .outline import _ints
from .research import _round
from .state import PanelVerdict, ResearchBrief

logger = logging.getLogger("argus.panel")

BATCH_BUDGET = 24_000             # chars of system + human per grounding batch (spec §2.8 R1)
_CLAIMS_PER_NOTE = 3
_QUOTE_CHARS = 250
_POOL = 3
_WRITER_ROLES = ("compose.section", "compose.flat", "compose.analyst")

GROUNDING_SYSTEM = """You are an adversarial grounding auditor for a
research report. You get a batch of the report's findings — each with its
id, its section, the source ids it cites and the sentence the report
states it in — and, for every cited source, its evidence claims with their
verbatim quotes.

Give every finding a verdict. "supported" is false when:
- a fact its sentence states is in no claim or quote of a source it cites;
- it states a number, date, name or formula absent from the cited evidence;
- a cited source contradicts it (unless the sentence presents the
  conflict).

Otherwise it is true. Be strict but fair: invented specifics are not
supported, but none of these is a reason to reject a finding:
- condensed or other wording, a synonym, an abbreviation spelled out;
- parts of the sentence that come from different sources it cites;
- a detail or caveat it leaves out, unless it is wrong without it.
A formula is supported by the same formula in another notation
(LaTeX, Unicode, renamed symbols); one with another term, sign or index is
not. Judge only the findings listed. Return ONLY JSON, with a verdict for
every finding listed:
{"verdicts": [{"id": "f1", "supported": true},
              {"id": "f2", "supported": false, "reason": "what the evidence lacks"}, ...],
 "notes": ["actionable note for the writer", ...]}
"""

COVERAGE_SYSTEM = """You audit a research report for COVERAGE against its
brief. You get the brief (numbered sub-questions + success criteria) and
the report's section titles with short excerpts.

Judge: does the report substantively answer each sub-question and success
criterion? Name the sections that are thin or off-topic, and the numbers
of the sub-questions no section answers.

Return ONLY JSON:
{"verdict": "pass|revise",
 "weak_sections": ["exact section title", ...],
 "missing_sub_qs": [2, ...],
 "notes": ["actionable note", ...]}
Verdict is "revise" only for MATERIAL gaps (an unanswered sub-question),
not stylistic wishes.
"""

_CODE = re.compile(r"\b(429|5\d\d)\b")
_ERROR_TYPE = re.compile(r"\b([A-Z]\w*(?:Error|Exception|Timeout))\b")


def failure_reason(text: str) -> str:
    """The short reason of a skip (a facade message or a ``skip:`` line):
    "unparseable", else an HTTP 429/5xx code, else the error type, else the
    text itself."""
    if "(last: " in text:
        text = text.rsplit("(last: ", 1)[1]
    elif text.endswith(")") and "(" in text:
        text = text[text.index("(") + 1:]
    text = " ".join(text.rstrip(")").split())
    if text.startswith("unparseable"):
        return "unparseable"
    if m := _CODE.search(text):
        return m.group(1)
    if m := _ERROR_TYPE.search(text):
        return m.group(1)
    return text[:80]


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------

def decide_next(*, gaps: list[int], wants_rewrite: bool, gap_waves: int, revision_rounds: int,
                rc: run_config.RunConfig) -> str:
    """Coverage first: research while the gap reserve lasts, then a rewrite
    while the revision budget lasts, else the report."""
    if gaps and rc.panel.coverage_to_research and gap_waves < rc.research.gap_waves_max:
        return "research"
    if wants_rewrite and revision_rounds < rc.panel.max_compose_revisions:
        return "compose"
    return "report_builder"


def gap_signal(state, rc: run_config.RunConfig, missing_sub_qs) -> list[int]:
    """R14: the sub-questions under ``coverage_min_strong`` or owned by no
    outline section (a sectioned report only), then the coverage judge's
    ``missing_sub_qs``; minus the zero-yield ones — a sub-question whose last
    gap wave (``gap_history``) added no strong note."""
    brief = ResearchBrief.model_validate(state.get("brief") or {})
    n = len(brief.sub_questions)
    coverage = state.get("coverage") or {}
    sections = (state.get("outline") or {}).get("sections") or []
    owned = {k for s in sections for k in s.get("sub_qs") or []}
    gaps = [k for k in range(n)
            if int(coverage.get(str(k)) or 0) < rc.research.coverage_min_strong or (sections and k not in owned)]
    gaps += [k for k in _ints(missing_sub_qs, lambda k: 0 <= k < n) if k not in gaps]
    last: dict[int, dict] = {}
    for entry in state.get("gap_history") or []:
        for k in entry.get("sub_qs") or []:
            last[int(k)] = entry
    dead = {k for k, e in last.items()
            if (e.get("new_strong_by_subq") or {}).get(str(k), e.get("new_strong")) == 0}
    return [k for k in gaps if k not in dead]


# ---------------------------------------------------------------------------
# Grounding batches
# ---------------------------------------------------------------------------

def _words(text: str) -> set[str]:
    """The words of three letters or more but "the" and its like, a formula's letters by name (LaTeX or Unicode alike)."""
    return {w for w in re.findall(r"\w+", fold(text or "").lower()) if len(w) >= 3 and w not in _STOP}


def _numbers(text: str) -> set[float]:
    """The numbers ``text`` states, its citations aside."""
    return set(stated_numbers(CITE_RE.sub(" ", text)))


def _shown(claims: list[dict], sentences: list[str]) -> list[dict]:
    """The claims of a cited note that the judge sees, by word overlap: the two nearest to each of
    the ``sentences`` citing it, the one that holds most of the words those two do not and, for a
    number none of these states, the nearest that does, for a finding judged without the claims it
    rests on is cut; then the nearest to all of them, up to ``_CLAIMS_PER_NOTE``."""
    texts = [f"{c.get('text')} {c.get('quote')}" for c in claims]
    said, stated = [_words(t) for t in texts], [_numbers(t) for t in texts]

    def nearest(words: set[str]) -> list[int]:
        return sorted(range(len(claims)), key=lambda k: -len(words & said[k]))

    shown: set[int] = set()
    for sentence in sentences:
        words = _words(sentence)
        own = nearest(words)[:2]
        rest = words.difference(*(said[k] for k in own))
        own += [k for k in nearest(rest)[:1] if rest & said[k]]
        for number in sorted(_numbers(sentence)):
            if not any(number in stated[k] for k in own):
                own += [k for k in nearest(words) if number in stated[k]][:1]
        shown.update(own)
    for k in nearest(_words(" ".join(sentences))):
        if len(shown) >= _CLAIMS_PER_NOTE:
            break
        shown.add(k)
    return [claims[k] for k in sorted(shown)]


def _cited(f: dict, notes: dict[int, dict]) -> list[int]:
    """The sources a finding is judged on: every one its sentence cites. A sentence split into several findings,
    each with its own source, is still judged whole."""
    own = f.get("source_ids") or []
    return _ints([*CITE_RE.findall(f.get("sentence") or ""), *own], lambda i: i in notes or i in own)


def _batch_prompt(batch: list[dict], notes: dict[int, dict]) -> str:
    cited = [_cited(f, notes) for f in batch]
    lines = ["FINDINGS:"]
    for f, on in zip(batch, cited):
        ids = "".join(f"[{i}]" for i in on)
        text = " ".join((f.get("sentence") or f.get("claim") or "").split())
        lines.append(f"[{f.get('id')}] (section: {f.get('section') or 'Report'} · cites {ids or 'nothing'}) {text}")
    lines += ["", "CITED SOURCES:"]
    for i in sorted({i for on in cited for i in on}):
        n = notes.get(i)
        if n is None:
            continue
        lines.append(f"[{i}] {n.get('title') or '(untitled)'} — {n.get('source_url')}")
        for c in _shown([c for c in n.get("claims") or [] if c.get("quote_verified") is not False],
                        [f.get("sentence") or f.get("claim") or "" for f, on in zip(batch, cited) if i in on]):
            lines.append(f"   • {c.get('text')}")
            if c.get("quote"):
                lines.append(f'     quote: "{clip(str(c["quote"]), _QUOTE_CHARS)}"')
    return "\n".join([*lines, "", "Return the audit JSON, with a verdict for each of "
                                  f"{', '.join(str(f.get('id')) for f in batch)}."])


def _fit(batch: list[dict], notes: dict[int, dict]) -> list[tuple[list[dict], str | None]]:
    """``batch`` as ``(findings, prompt)`` pieces within the budget, halving
    an oversized one; a single finding still over it gets prompt None."""
    prompt = _batch_prompt(batch, notes)
    if len(GROUNDING_SYSTEM) + len(prompt) <= BATCH_BUDGET:
        return [(batch, prompt)]
    if len(batch) == 1:
        return [(batch, None)]
    mid = len(batch) // 2
    return _fit(batch[:mid], notes) + _fit(batch[mid:], notes)


def _batches(findings: list[dict], size: int, notes: dict[int, dict]) -> list[tuple[list[dict], str | None]]:
    """Section groups split into chunks of ≤ ``size``, packed in order, then fitted."""
    groups: dict[str, list[dict]] = {}
    for f in findings:
        groups.setdefault(f.get("section") or "", []).append(f)
    packed: list[list[dict]] = []
    for group in groups.values():
        for k in range(0, len(group), size):
            chunk = group[k:k + size]
            if packed and len(packed[-1]) + len(chunk) <= size:
                packed[-1] = packed[-1] + chunk
            else:
                packed.append(chunk)
    return [piece for b in packed for piece in _fit(b, notes)]


_FID = re.compile(r"\[?\s*f?\s*(\d+)\s*\]?", re.I)          # [f3]  f3  F3  3  → f3


_SAID = {"true": True, "yes": True, "supported": True,
         "false": False, "no": False, "unsupported": False, "not supported": False}


def _parse_grounding(text: str, ids: set[str], got: dict[str, str | None]) -> list[str]:
    """Adds the reply's verdicts to ``got`` (finding id → why it is rejected, None when it is
    supported) and returns its notes. Each entry's id (or ``finding_id``) is normalised; one that
    names no finding of the batch makes the whole reply unparseable, and so does a finding that has
    no verdict by now: retried, then unjudged (spec R1), never passed."""
    data = parse_json_obj(text, require_any=("verdicts",))
    raw = data.get("verdicts")
    if not isinstance(raw, list):
        raise ValueError(f"'verdicts' is {type(raw).__name__}, not a list")
    found: dict[str, str | None] = {}
    for item in raw:
        item = item if isinstance(item, dict) else {"id": item}
        fid = item.get("id", item.get("finding_id"))
        m = _FID.fullmatch(str(fid).strip())
        key = f"f{int(m.group(1))}" if m else None
        if key not in ids:
            raise ValueError(f"verdict id {fid!r} names no finding of this batch")
        said = _SAID.get(str(item.get("supported")).strip().lower())
        if said is False:                     # the stricter of two verdicts on one finding
            found[key] = " ".join(str(item.get("reason") or "").split()) or "not supported by its sources"
        elif said:
            found.setdefault(key, None)
    got.update(found)
    if missing := _in_order(ids - got.keys()):
        raise ValueError(f"no verdict on {', '.join(missing)}")
    notes = data.get("notes")
    return [str(n) for n in notes if str(n).strip()] if isinstance(notes, list) else []


def _in_order(ids) -> list[str]:
    return sorted(ids, key=lambda i: (len(i), i))


class _Judged:
    """One pass over every batch."""

    def __init__(self):
        self.verdicts: dict[str, str | None] = {}    # finding id → why it is rejected, None when supported
        self.notes: list[str] = []
        self.batches = 0                      # this pass's batches
        self.skipped: list[str] = []          # skipped_judges entries
        self.errors: list[str] = []
        self.calls: list[dict] = []
        self.events: list[dict] = []
        self.families: set[str] = set()
        self.second_look: dict | None = None

    @property
    def judged(self) -> int:
        return len(self.verdicts)

    @property
    def flagged(self) -> dict[str, str]:
        return {i: reason for i, reason in self.verdicts.items() if reason is not None}


def _judge(pieces: list[tuple[list[dict], str | None]], engines, rnd: int, item: str = "batch") -> _Judged:
    out = _Judged()
    out.batches = len(pieces)
    got: list[dict[str, str | None]] = [{} for _ in pieces]      # the verdicts of every attempt at a batch

    def one(i: int, piece):
        batch, prompt = piece
        if prompt is None:
            return None
        ids = {str(f.get("id")) for f in batch}
        try:
            return llm.complete("panel.grounding", [SystemMessage(content=GROUNDING_SYSTEM),
                                                    HumanMessage(content=prompt)],
                                engines=engines, temperature=0.1, max_tokens=1200,
                                validate=lambda text: _parse_grounding(text, ids, got[i - 1]), item=f"{item} {i}")
        except llm.EngineSkipped as e:
            return e

    with ThreadPoolExecutor(max_workers=_POOL, thread_name_prefix="argus-panel") as ex:
        results = list(ex.map(one, range(1, len(pieces) + 1), pieces))
    for i, ((batch, _), res, verdicts) in enumerate(zip(pieces, results, got), start=1):
        failed = isinstance(res, llm.EngineSkipped)
        records = res.attempts if failed else res.records if res is not None else []
        out.calls += [r.model_dump() for r in records]
        if res is None or (failed and not verdicts):
            reason = f"input over the {BATCH_BUDGET}-char budget" if res is None else failure_reason(str(res))
            out.skipped.append(f"grounding {item} {i}: {reason}")
            out.errors.append(f"[r{rnd}] skip: panel.grounding {item} {i} "
                              f"({res if res is not None else reason})")
            out.events.append({"name": "grounding", "batch": i, "verdict": "skipped", "skipped": True})
            continue
        if failed:                            # some findings never got a verdict: the others' count
            missing = ", ".join(_in_order({str(f.get("id")) for f in batch} - verdicts.keys()))
            out.skipped.append(f"grounding, {item} {i}: no verdict")
            out.errors.append(f"[r{rnd}] skip: panel.grounding {item} {i} (no verdict on {missing})")
        else:
            out.notes += res.parsed
        out.families |= {family(r.served_model or r.requested_model) for r in records
                         if r.ok or "no verdict on" in r.error}          # each reply whose verdicts count
        out.verdicts.update(verdicts)
        flagged = sum(reason is not None for reason in verdicts.values())
        out.events.append({"name": "grounding", "batch": i, "skipped": False,
                           "verdict": f"{flagged} flagged" if flagged else "pass"})
    return out


def _second_look(out: _Judged, findings: list[dict], size: int, notes: dict[int, dict], engines, rnd: int) -> None:
    """The rejected findings are judged once more, and one supported now is no longer flagged: a slip
    of the judge is rarely repeated (measured on three real runs), a claim its sources do not state is
    rejected again. Without a second verdict the first one stands."""
    rejected = [f for f in findings if f.get("id") in out.flagged]
    if not rejected:
        return
    again = _judge(_batches(rejected, size, notes), engines, rnd, "second look")
    cleared = [i for i, reason in again.verdicts.items() if reason is None]
    out.verdicts.update(dict.fromkeys(cleared))
    if cleared:
        out.families |= again.families
    for c in again.calls:
        c["retry_reason"] = c["retry_reason"] or "second_look"
    out.calls += again.calls
    out.errors += again.errors
    out.second_look = {"findings": len(rejected), "cleared": len(cleared)}


def _diverse_engines(rc: run_config.RunConfig, writers: set[str]):
    """A copy of the snapshot whose ``panel.grounding`` binding is one engine
    of another family than the writers', or None."""
    binding = rc.engines.roles["panel.grounding"]
    other = next((e for e in [binding.primary, *binding.fallbacks] if e.model and family(e.model) not in writers),
                 None)
    if other is None:
        return None
    roles = {**rc.engines.roles, "panel.grounding": binding.model_copy(update={"primary": other, "fallbacks": []})}
    return rc.engines.model_copy(update={"roles": roles})


def ground(state, rc: run_config.RunConfig, findings: list[dict], rnd: int, *,
           writer_roles: tuple[str, ...] = _WRITER_ROLES, item: str = "batch") -> tuple[_Judged, bool]:
    """The grounding pass, with the diversity rerun and the second look: (result, judge_not_diverse).
    ``writer_roles`` wrote the findings; ``item`` names a batch in the run's notes."""
    notes = {int(n["source_id"]): n for n in state.get("evidence") or []}
    pieces = _batches(findings, rc.panel.judge_batch_size, notes)
    writers = {family(c["served_model"]) for c in state.get("model_calls") or []
               if c.get("role") in writer_roles and c.get("ok", True) and c.get("served_model")}
    engines = rc.engines
    out = _judge(pieces, engines, rnd, item)
    not_diverse = bool(out.families & writers)
    other = _diverse_engines(rc, writers) if not_diverse and rc.panel.diversity_rerun else None
    if other is not None:
        rerun = _judge(pieces, other, rnd, item)
        for c in rerun.calls:
            c["retry_reason"] = "diversity_rerun"
        if rerun.judged < out.judged:                      # a failed rerun: the first verdict stands
            out.calls += rerun.calls
        else:
            rerun.calls = out.calls + rerun.calls
            rerun.events = out.events
            if out.verdicts.keys() - rerun.verdicts.keys():     # what it says nothing about keeps its first verdict
                rerun.verdicts = {**out.verdicts, **rerun.verdicts}
                rerun.families |= out.families
            out, engines = rerun, other
    _second_look(out, findings, rc.panel.judge_batch_size, notes, engines, rnd)
    return out, bool(out.families & writers)


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------

def _parse_coverage(text: str) -> dict:
    data = parse_json_obj(text, require_any=("verdict", "weak_sections", "missing_sub_qs"))
    weak = data.get("weak_sections") or []
    return {"verdict": "revise" if data.get("verdict") == "revise" else "pass",
            "weak_sections": [str(t) for t in weak] if isinstance(weak, list) else [],
            "missing_sub_qs": _ints(data.get("missing_sub_qs")),
            "notes": [str(n) for n in data.get("notes") or [] if str(n).strip()]
            if isinstance(data.get("notes"), list) else []}


def _coverage(state, rc: run_config.RunConfig, rnd: int) -> tuple[dict | None, list[dict], list[str]]:
    brief = ResearchBrief.model_validate(state.get("brief") or {})
    subs = "\n".join(f"({k}) {sq.q}" for k, sq in enumerate(brief.sub_questions)) or "(none)"
    criteria = "\n".join(f"- {c}" for c in brief.success_criteria) or "- (none)"
    parts = [(HEADING, block[:3000])] if (block := shown(state.get("content"))) else []
    parts += [(s.get("title"), (s.get("md") or "")[:400]) for s in state.get("sections") or []]
    excerpts = "\n\n".join(f"### {title}\n{md}" for title, md in parts)
    human = (f"SUB-QUESTIONS:\n{subs}\n\nSUCCESS CRITERIA:\n{criteria}\n\n"
             f"REPORT SECTIONS:\n{excerpts[:6000] or '(none)'}\n\nReturn the coverage JSON.")
    try:
        res = llm.complete("panel.coverage", [SystemMessage(content=COVERAGE_SYSTEM), HumanMessage(content=human)],
                           engines=rc.engines, temperature=0.1, max_tokens=900, validate=_parse_coverage,
                           item="report")
    except llm.EngineSkipped as e:
        return None, [a.model_dump() for a in e.attempts], [f"[r{rnd}] skip: panel.coverage report ({e})"]
    return res.parsed, [r.model_dump() for r in res.records], []


# ---------------------------------------------------------------------------
# The node
# ---------------------------------------------------------------------------

def _emit(runtime: Runtime | None, kind: str, data: dict) -> None:
    if runtime is not None:
        runtime.stream_writer({"kind": kind, "node": "panel", "data": data})


def panel_node(state, runtime: Runtime | None = None) -> dict:
    """Judge the draft and decide where the run goes next."""
    rc = run_config.require(state)
    findings = state.get("findings") or []
    rnd = _round(state)
    if not findings or not rc.panel.enabled:
        pv = PanelVerdict(judge_verdicts={"grounding": "off", "coverage": "off"} if findings else {})
        return {"panel_verdict": pv.model_dump(), "review_verdict": _to_review_verdict(pv), "coverage_gaps": [],
                "messages": [{"role": "assistant", "content": (
                    "🔬 Panel off." if findings else "🔬 Panel skipped (no findings to audit).")}]}

    calls: list[dict] = []
    errors: list[str] = []
    skipped: list[str] = []
    judge_verdicts: dict = {"grounding": "off", "coverage": "off"}
    flagged: dict[str, str] = {}
    judge_notes: list[str] = []
    judged = total = 0
    not_diverse = False
    if rc.panel.grounding:
        g, not_diverse = ground(state, rc, findings, rnd)
        for event in g.events:
            _emit(runtime, "judge", event)
        calls += g.calls
        errors += g.errors
        skipped += g.skipped
        judged, total = g.judged, len(findings)
        flagged = {f["id"]: g.flagged[f["id"]] for f in findings if f.get("id") in g.flagged}
        judge_notes = g.notes
        judge_verdicts["grounding"] = "unjudged" if not judged else "revise" if flagged else "pass"
        judge_verdicts["flag_reasons"] = flagged
        judge_verdicts["grounding_batches"] = g.batches   # the degraded-run count is over this pass (§2.3)
        if g.second_look:
            judge_verdicts["second_look"] = g.second_look
    coverage = None
    if rc.panel.coverage:
        coverage, ccalls, cerrors = _coverage(state, rc, rnd)
        calls += ccalls
        errors += cerrors
        if coverage is None:
            skipped.append(f"coverage: {failure_reason(cerrors[0])}")
        judge_verdicts["coverage"] = coverage["verdict"] if coverage else "unjudged"
        _emit(runtime, "judge", {"name": "coverage", "verdict": judge_verdicts["coverage"],
                                 "skipped": coverage is None})
    uncited: list[str] = []
    if rc.panel.precision_mode == "deterministic":
        analysis = (state.get("analysis") or {}).get("md") or ""
        uncited = precision.scan("\n\n".join([*(s.get("md") or "" for s in state.get("sections") or []), analysis]))

    titles = [s.get("title") for s in state.get("sections") or []]
    weak = [t for t in (coverage or {}).get("weak_sections") or [] if t in titles]
    flagged_sections = {f.get("section") for f in findings if f.get("id") in flagged}
    revise_sections = [t for t in titles if t != ANALYSIS_SECTION and (t in flagged_sections or t in weak)]
    wants_rewrite = bool(flagged and judged and len(flagged) / judged >= rc.panel.rewrite_flag_ratio) or bool(weak)
    gaps = gap_signal(state, rc, (coverage or {}).get("missing_sub_qs") or [])
    rounds = int(state.get("revision_rounds") or 0)
    nxt = decide_next(gaps=gaps, wants_rewrite=wants_rewrite, gap_waves=int(state.get("gap_waves") or 0),
                      revision_rounds=rounds, rc=rc)
    by_id = {f.get("id"): f for f in findings}
    notes = [f'{by_id[i].get("section") or "Report"}: "{by_id[i].get("claim")}" is not supported by its sources '
             f"— {reason}" for i, reason in flagged.items()]
    notes += judge_notes + list((coverage or {}).get("notes") or [])
    pv = PanelVerdict(
        verdict="revise" if wants_rewrite else "pass", judge_verdicts=judge_verdicts, notes=notes,
        flagged_finding_ids=list(flagged), unsupported_claims=[by_id[i].get("claim") or "" for i in flagged],
        revise_sections=revise_sections, next=nxt, coverage_gaps=gaps, wants_rewrite=wants_rewrite,
        judge_not_diverse=not_diverse, uncited_specifics=uncited, skipped_judges=skipped, judged=judged,
        total=total)
    out = {
        "panel_verdict": pv.model_dump(),
        "review_verdict": _to_review_verdict(pv),
        "coverage_gaps": gaps if nxt == "research" else [],
        "model_calls": calls,
        "errors": errors,
        "messages": [{"role": "assistant", "content": (
            f"🔬 Panel: {pv.verdict} — judged {judged}/{total}, {len(flagged)} flagged → {nxt}.")}],
    }
    if nxt == "compose":
        out["revision_rounds"] = rounds + 1
    return out


def _to_review_verdict(pv: PanelVerdict) -> dict:
    """v2 ReviewVerdict-compatible dict (the bot reads it)."""
    return {
        "verdict": pv.verdict,
        "notes": list(pv.notes),
        "unsupported_claims": list(pv.unsupported_claims),
        "fabrication_flags": list(pv.fabrication_flags),
        "flagged_finding_ids": list(pv.flagged_finding_ids),
    }


def route_after_panel(state) -> str:
    """The panel's own decision (``panel_verdict.next``)."""
    return (state.get("panel_verdict") or {}).get("next") or "report_builder"


__all__ = ["panel_node", "route_after_panel", "decide_next", "gap_signal", "failure_reason", "ground",
           "GROUNDING_SYSTEM", "COVERAGE_SYSTEM", "BATCH_BUDGET"]

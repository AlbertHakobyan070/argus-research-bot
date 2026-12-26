"""v4 research node — the deep phase (runs after plan approval).

Every fetched document is READ by a cheap LLM (the *digest*,
``research.digest``), which extracts atomic claims with quotes, relevance,
stance and the source type, keyed to the brief's sub-questions; each quote
is then checked against the document (verbatim verification). Writers
downstream work from these EvidenceNotes, never from raw excerpts.

One node run is one *pass*, chosen from the state:

- first   (no research yet) — up to ``research.waves`` waves over the
          scout's sources; after a wave that leaves coverage gaps, one
          follow-up querygen (``research.followup_querygen``) + search;
- gap     (``coverage_gaps``, set by the panel) — ONE wave restricted to
          those sub-questions: follow-up queries, ``gap_fetch_per_wave``
          fetches, at most 2 Exa searches; appends to ``gap_history``,
          ``gap_waves += 1``, clears ``coverage_gaps``; refused at
          ``gap_waves_max``;
- cells   (the content step found places of its table empty) — ONE gap wave
          for these alone, twice as many fetches as places; ``gap_waves += 1``;
- extend  (a user Extend; ``extend_prep`` only bumped its counters) — one
          fresh allowance (``fetch_per_wave`` fetches, ``max_searches //
          waves`` Exa searches), widened queries
          (``research.extend_querygen``), for what the table lacks too, then
          waves as in the first pass;
- append  (``append_only``: /continue after /append) — exactly the
          appended sources, no search.

A wave is: pick (``research.rerank`` scores the candidates, or keyword
``triage``; at most ``per_subq_target`` per sub-question before the
leftover slots go by rank) → fetch (``engines/fetchers``) → digest →
coverage. Every budget goes through one ``SpendLedger`` (spec §2.4); pinned
``/append`` sources bypass every cap and win the dedupe. Between items the node reads
``runtime.drain_requested`` (spec §2.5): once it is set no new fetch
starts, what was fetched is still digested, the remaining waves are
skipped, and the partial update carries a ``cancelled:`` line.
"""
from __future__ import annotations

import bisect
import logging
import math
import re
import tempfile
from collections import Counter
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime

from .. import llm
from ..engines import fetchers
from ..engines.formula_reader import printed, printed_in, set_out
from ..engines.ledger import SpendLedger
from ..engines.search import run_wave
from ..engines.urls import canonical_url, domain
from ..formulas import OPERATORS, PLACEHOLDER, autoformat, clip, displayed, fold, mask, stands_in, unlabelled, unmask
from ..tools import normalize_to_markdown
from . import run_config
from .credibility import (CREDIBILITY_FLOOR, authority_prior, credibility_score, note_authority,
                          score_fetched)
from .jsonx import parse_json_obj
from .scout import _web_provider
from .search_providers import exa_enabled
from .state import EvidenceNote, FetchedItem, ResearchBrief, SubQuestion

logger = logging.getLogger("argus.research")

_APPENDED = ("appended-asset", "appended-url")      # bot/history.py _sources_from_refs
_RERANK_MAX = 40          # candidates one rerank call scores; keyword triage pre-selects them
_EXCERPT_CHARS = 600
_DRAIN_POLL_S = 0.5        # how often a fetch pool re-reads the drain while fetches run
_STRONG = 3               # a "strong" note: relevance >= 3
_MODE_LABEL = {"first": "first pass", "gap": "gap wave", "cells": "second search", "extend": "extend", "append": "appended sources"}
_DEGRADE_LINE = re.compile(r"degrade: (\S+) → (\S+) \((.*)\)$", re.DOTALL)
SOURCE_TYPES = ("official_doc", "paper", "repo", "news", "blog", "forum", "other")


def _round(state) -> int:
    """k of the ``[r<k>]`` line tag: 1 + revise_rounds + extend_rounds (spec §2.8)."""
    return 1 + int(state.get("revise_rounds") or 0) + int(state.get("extend_rounds") or 0)


def _emit(runtime: Runtime | None, kind: str, data: dict) -> None:
    """One custom stream event ``{kind, node, data}`` (spec §2.5), from the node thread."""
    if runtime is not None:
        runtime.stream_writer({"kind": kind, "node": "research", "data": data})


def _is_pinned(src: dict) -> bool:
    """A user-appended source (/append, local file): bypasses every cap."""
    return bool(src.get("pinned") or src.get("local_path") or src.get("source") in _APPENDED)


def _local_url(local_path: str) -> str:
    return "file:///" + str(Path(local_path)).replace("\\", "/")


def _source_key(src: dict) -> str:
    """The dedupe key: the canonical URL; ``file:///…`` for local appends.
    ``ValueError`` for a malformed URL (``_keep_valid`` drops those first)."""
    return _local_url(src["local_path"]) if src.get("local_path") else canonical_url(src.get("url") or "")


def _keep_valid(sources: list[dict], errors: list[str]) -> list[dict]:
    """``sources`` without those whose URL ``canonical_url`` rejects — one errors
    line each, so one bad hit never fails the node (spec §2.8)."""
    out = []
    for s in sources:
        try:
            _source_key(s)
        except ValueError as e:
            errors.append(f"research: dropped source with a malformed URL {s.get('url')!r} ({e})")
            continue
        out.append(s)
    return out


# ---------------------------------------------------------------------------
# Triage — keyword ranking of un-fetched candidates (the rerank's degradation).
# ---------------------------------------------------------------------------

def _snippet_relevance(src: dict, keywords: list[str]) -> float:
    hay = ((src.get("title") or "") + " "
           + (src.get("snippet") or src.get("summary") or "")).lower()
    words = [w for k in keywords
             for w in re.split(r"[^a-z0-9]+", (k or "").lower())
             if len(w) >= 3]
    words = list(dict.fromkeys(words))
    if not words:
        return 0.5
    return sum(1 for w in words if w in hay) / len(words)


def triage(sources: list[dict], fetched_urls: set[str],
           brief: ResearchBrief, *, cap: int) -> list[dict]:
    """Rank un-fetched candidates and pick this wave's fetch set.

    Score = credibility prior (domain/URL heuristics) + snippet keyword
    relevance. Balanced across sub-questions (round-robin by tag) so one
    hot sub-question can't starve the others. Local (``local_path``)
    sources are always taken — they are explicit user appends.
    """
    pending = [s for s in sources
               if (s.get("url") or "") not in fetched_urls
               and (s.get("url") or s.get("local_path"))]
    locals_ = [s for s in pending if s.get("local_path")]
    web = [s for s in pending if not s.get("local_path")]

    scored: list[tuple[float, dict]] = []
    for s in web:
        item = FetchedItem(url=s.get("url", ""), title=s.get("title", ""))
        cred = credibility_score(item, user_request=" ".join(
            brief.must_have_keywords) or "")
        rel = _snippet_relevance(s, brief.must_have_keywords)
        score = 0.55 * cred + 0.45 * rel
        if cred < CREDIBILITY_FLOOR:
            score -= 0.25   # soft demotion, not a hard drop
        scored.append((score, s))
    scored.sort(key=lambda t: t[0], reverse=True)

    # Round-robin across sub-question tags for balance.
    by_subq: dict[int, list[dict]] = {}
    untagged: list[dict] = []
    for score, s in scored:
        tags = s.get("sub_qs") or []
        if tags:
            by_subq.setdefault(tags[0], []).append(s)
        else:
            untagged.append(s)
    picked: list[dict] = list(locals_)
    idxs = sorted(by_subq)
    rank = 0
    while len(picked) < cap and (any(by_subq.values()) or untagged):
        progressed = False
        for i in idxs:
            bucket = by_subq.get(i) or []
            if rank < len(bucket) and len(picked) < cap:
                picked.append(bucket[rank])
                progressed = True
        rank += 1
        if not progressed:
            while untagged and len(picked) < cap:
                picked.append(untagged.pop(0))
            break
    return picked[:max(cap, len(locals_))]


def _quota_pick(ranked: list[dict], cap: int, per_subq: int) -> list[dict]:
    """A wave's ``cap`` picks from ``ranked`` (best first) under the
    ``research.per_subq_target`` quota: each sub-question — a source's first
    ``sub_qs`` tag, triage's bucket — first takes up to ``per_subq`` of its best,
    in rank order; the leftover slots then go by rank, and only they take
    untagged sources. Quota picks come first, then the leftovers."""
    quota, per = [], Counter()
    for i, s in enumerate(ranked):
        tags = s.get("sub_qs") or []
        if len(quota) < cap and tags and per[tags[0]] < per_subq:
            per[tags[0]] += 1
            quota.append(i)
    taken = set(quota)
    leftovers = [i for i in range(len(ranked)) if i not in taken][:max(0, cap - len(quota))]
    return [ranked[i] for i in quota + leftovers]


# ---------------------------------------------------------------------------
# Rerank — research.rerank scores the candidates before anything is fetched.
# ---------------------------------------------------------------------------

RERANK_SYSTEM = """You rank candidate sources for a research brief BEFORE any page is fetched.

You get the research question, its numbered sub-questions and numbered
candidates (domain, title, snippet, and the sub-questions each was found
for). Score EVERY candidate 0-5 for how likely its page holds specific,
first-hand evidence for the sub-questions:
5 = primary source, official documentation or a paper directly on point;
3 = useful secondary coverage; 1 = tangential; 0 = off-topic, spam or an
SEO page.

Return ONLY JSON: {"scores": [{"id": <candidate number>, "score": <0-5>}, ...]}
"""


@dataclass
class RerankResult:
    picked: list[dict]
    calls: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    degraded: bool = False
    event: dict = field(default_factory=dict)       # the "rerank" event's data


def _sub_question_lines(brief: ResearchBrief, idxs=None) -> str:
    n = len(brief.sub_questions)
    idxs = range(n) if idxs is None else [i for i in idxs if 0 <= i < n]
    return "\n".join(f"- ({i}) {brief.sub_questions[i].q}" for i in idxs) or "- (none)"


def rerank(candidates: list[dict], brief: ResearchBrief, user_request: str, *,
           rc: run_config.RunConfig, wave: int, rnd: int, cap: int) -> RerankResult:
    """``research.rerank``: one call scores every candidate; the wave takes
    ``cap`` of them by score under the ``per_subq_target`` quota
    (``_quota_pick``; ties keep candidate order, score 0 is dropped, a
    candidate the reply leaves out ranks after every scored one). Degrade →
    ``keyword_triage``: the same quota over ``triage``'s order, and the
    ``degrade:`` line says so."""
    n = len(candidates)
    lines = []
    for i, c in enumerate(candidates, 1):
        snippet = " ".join((c.get("snippet") or c.get("summary") or "").split())[:160]
        tags = ", ".join(str(t) for t in c.get("sub_qs") or []) or "any"
        lines.append(f"{i}. [{domain(c.get('url') or '') or 'unknown'}] {(c.get('title') or '')[:120]} — "
                     f"{snippet} (sub-questions: {tags})")
    human = (f"Research question: {user_request}\nSub-questions:\n{_sub_question_lines(brief)}\n\n"
             "Candidates:\n" + "\n".join(lines) + "\n\nReturn the scores JSON.")

    def validate(text: str) -> dict[int, int]:
        scores: dict[int, int] = {}
        for s in parse_json_obj(text, require_any=("scores",)).get("scores") or []:
            if not isinstance(s, dict):
                continue
            try:
                i, v = int(s.get("id")), int(s.get("score"))
            except (TypeError, ValueError):
                continue
            if 1 <= i <= n:
                scores[i] = max(0, min(5, v))
        if not scores:
            raise ValueError("no candidate scores in the reply")
        return scores

    per_subq = rc.research.per_subq_target
    try:
        res = llm.complete("research.rerank", [SystemMessage(content=RERANK_SYSTEM), HumanMessage(content=human)],
                           engines=rc.engines, temperature=0.0, max_tokens=200 + 16 * n, validate=validate)
    except llm.EngineDegraded as e:
        picked = _quota_pick(triage(candidates, set(), brief, cap=n), cap, per_subq)
        return RerankResult(picked, [a.model_dump() for a in e.attempts],
                            [f"[r{rnd}] degrade: research.rerank → {e.degradation} ({e})"], True,
                            {"wave": wave, "candidates": n, "kept": len(picked)})
    scores = res.parsed
    keep = sorted((i for i in range(1, n + 1) if scores.get(i, 0.5) > 0), key=lambda i: -scores.get(i, 0.5))
    picked = _quota_pick([candidates[i - 1] for i in keep], cap, per_subq)
    return RerankResult(picked, [r.model_dump() for r in res.records], [], False,
                        {"wave": wave, "candidates": n, "kept": len(picked)})


# ---------------------------------------------------------------------------
# Fetch — one source → FetchedItem dict (the chain lives in engines/fetchers).
# ---------------------------------------------------------------------------

def _scratch_dir() -> Path:
    d = Path(tempfile.gettempdir()) / "argus_local_md"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _fetch_local(src: dict, local_path: str, sub_qs: list[int]) -> tuple[dict | None, list[str]]:
    """Appended LOCAL sources (vault transcripts, saved reports) carry
    ``local_path`` instead of a fetchable URL."""
    try:
        p = Path(local_path)
        if not p.exists():
            msg = f"research: appended local file missing: {local_path}"
            logger.warning(msg)
            return None, [msg]
        if p.suffix.lower() == ".md":
            md_path = p
        elif p.suffix.lower() == ".txt":
            md_path = _scratch_dir() / (p.stem + ".md")
            md_path.write_text(p.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
        else:
            res = normalize_to_markdown(str(p))
            if not (res.ok and res.markdown_path):
                return None, [f"research: could not normalize local file {p.name}: {res.error or 'not ok'}"]
            md_path = Path(res.markdown_path)
        text = md_path.read_text(encoding="utf-8", errors="replace")
        url = _local_url(local_path)
        return FetchedItem(
            url=url, title=src.get("title") or p.stem, markdown_path=str(md_path),
            section=src.get("kind", "local"), excerpt=text[:_EXCERPT_CHARS], sub_qs=sub_qs,
            provider="local", canonical_url=url, fetcher="local", chars=len(text),
            authority_prior=authority_prior(url), pinned=True,
        ).model_dump(), []
    except Exception as e:      # any failure on the user's own file is reported, never dropped silently
        msg = f"research: local file {local_path} failed: {e!r}"
        logger.warning(msg)
        return None, [msg]


def fetch_one_source(src: dict, *, cfg, ledger: SpendLedger | None,
                     exa_enabled: bool) -> tuple[dict | None, list[str]]:
    """Fetch ONE source into a FetchedItem dict (or None) + error strings."""
    sub_qs = list(src.get("sub_qs") or [])
    if src.get("local_path"):
        return _fetch_local(src, src["local_path"], sub_qs)
    url = src.get("url")
    if not url or not isinstance(url, str) or not url.startswith("http"):
        msg = f"research skipping source with no/empty/non-http URL: {src!r}"
        logger.info(msg)
        return None, [msg]
    res = fetchers.fetch(src, cfg=cfg, ledger=ledger, exa_enabled=exa_enabled, pinned=_is_pinned(src))
    if not res.ok:
        msg = (f"fetch {url} failed: {res.error} "
               f"(rungs tried: {', '.join(t['rung'] for t in res.rungs_tried) or 'none'})")
        logger.warning(msg)
        return None, [msg]
    kind = src.get("kind") or "search_result"
    excerpt = Path(res.markdown_path).read_text(encoding="utf-8")[:_EXCERPT_CHARS]
    return FetchedItem(
        url=url, title=res.title or src.get("title") or "", markdown_path=res.markdown_path,
        section=kind, excerpt=excerpt, sub_qs=sub_qs, provider=src.get("provider") or src.get("source") or "",
        canonical_url=canonical_url(url), domain=domain(url), published=src.get("published") or "",
        fetcher=res.fetcher, fetch_ms=res.ms, chars=res.chars,
        authority_prior=authority_prior(url, kind), pinned=_is_pinned(src), rungs_tried=res.rungs_tried,
    ).model_dump(), []


def _parallel_fetch(picked: list[dict], *, cfg, ledger: SpendLedger, exa_on: bool, kind: str | None = None,
                    stop: Callable[[], bool] | None = None,
                    on_fetch: Callable[[dict, dict | None], None] | None = None
                    ) -> tuple[list[dict], list[str]]:
    """Fetch ``picked`` → ``(fetched, errors)``, both in pick order.

    At most ``cfg.concurrency`` fetches are in flight; the next is submitted
    only when one finishes and only while ``stop()`` is false — the drain
    check, read on the node thread (pool threads never see the runtime).
    Each non-pinned source takes one ``kind`` unit from the ledger at
    submit; pinned sources never do (``kind=None``: no budget, for direct
    calls). ``on_fetch(src, item | None)`` runs on the node thread as each
    fetch completes.

    Once ``stop()`` is true (read again every ``_DRAIN_POLL_S`` while fetches
    run, so a drain landing during a slow fetch is seen), research stops
    waiting on the fetches still in flight at once: each is a failed fetch
    "abandoned on cancel", and the digest of what was fetched runs (live check
    12: one URL ran 4.5 min after the drain and the drain cap cancelled the
    pass). Its thread is left to finish on its own; its result is dropped."""
    if not picked:
        return [], []
    workers = max(1, min(cfg.concurrency, len(picked)))
    queue = list(enumerate(picked))
    results: dict[int, tuple[dict | None, list[str]]] = {}
    unfunded = 0
    ex = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="argus-fetch")
    abandoned = False
    try:
        running: dict = {}
        while True:
            while queue and len(running) < workers and not (stop is not None and stop()):
                i, src = queue.pop(0)
                if kind is not None and not _is_pinned(src) and not ledger.take(kind):
                    unfunded += 1
                    continue
                running[ex.submit(fetch_one_source, src, cfg=cfg, ledger=ledger, exa_enabled=exa_on)] = i
            if not running:
                break
            done, _ = wait(running, timeout=None if stop is None else _DRAIN_POLL_S, return_when=FIRST_COMPLETED)
            for fut in done:
                i = running.pop(fut)
                results[i] = fut.result()
                if on_fetch is not None:
                    on_fetch(picked[i], results[i][0])
            if running and stop is not None and stop():          # the drain: stop waiting at once
                for fut, i in list(running.items()):
                    del running[fut]
                    if fut.done():                               # finished since wait() returned: kept
                        results[i] = fut.result()
                        if on_fetch is not None:
                            on_fetch(picked[i], results[i][0])
                        continue
                    abandoned = True
                    msg = f"fetch {picked[i].get('url')} failed: abandoned on cancel"
                    logger.warning(msg)
                    results[i] = (None, [msg])
                    if on_fetch is not None:
                        on_fetch(picked[i], None)
    finally:
        ex.shutdown(wait=not abandoned, cancel_futures=True)
    order = sorted(results)
    errors = [e for i in order for e in results[i][1]]
    if unfunded:
        errors.append(f"research: {kind} budget spent — {unfunded} source(s) left unfetched")
    return [results[i][0] for i in order if results[i][0] is not None], errors


# ---------------------------------------------------------------------------
# Quote verification (spec §2.8, B4) — verbatim.
# ---------------------------------------------------------------------------

# quote marks and emphasis asterisks dropped, dashes unified, "_" a space (``_x_`` emphasis, snake_case alike)
_QUOTE_FOLD = str.maketrans({**dict.fromkeys("\"'`“”„‟‘’‚‛«»‹›*"), **dict.fromkeys("–—‐‑−", "-"), "_": " "})
# no run here crosses a "]" (link text: nor a "["), so the scans never overlap: linear on many unclosed "[" / "]("
_FOOTNOTE = re.compile(r"\[\d+\](?:\([^)\]]*\))?")        # a footnote marker, [3] (or linked: [3](#fn3))
_MD_LINK = re.compile(r"!?\[([^\[\]]*)\]\([^)\]]*\)")     # a markdown link or image → its text
_LIST_MARKER = re.compile(r"^[ \t]*\d+[.)][ \t]+", re.M)  # an ordered-list marker at a line start
_BLOCKQUOTE = re.compile(r"^[ \t]*(?:>[ \t]?)+", re.M)    # blockquote markers at a line start: ">", ">>", "> >"
_FENCE = re.compile(r"`{3,}[\w+#.-]*(?=\s|$)")            # a code fence and its language
# whole numbers (a sign only when no word character precedes it, . , : only between digits, a trailing %),
# the comparison symbols, words: "0.5%" ≠ "5%", "-5%" ≠ "5%", "≤" ≠ "≥"; a number glued to letters is one
# word ("50m", "2nd", "10x"), so "$50" ≠ "$50M" — a decimal too, never split at its separator: "2.5ghz"
# (atomic groups: a number that a letter follows never backtracks into a shorter one, so "at 2" ≠ "at 2.5GHz")
_TOKEN = re.compile(r"(?<!\w)[-+]?(?>\d+(?:[.,:]\d+)*)%?(?!\w)|(?>\d+(?:[.,:]\d+)*)\w+|[<>≤≥≠±=]|\w+")
_MATH_TOKEN = re.compile(r"[-+<>≤≥≠±=]|\d+(?:[.:]\d+)*|[^\W\d_]+")       # a formula's: every sign one of its own, + and - too
# in one spelling (``formulas.fold``) the operators count as well, and "�" for a sign that the text has lost
_SIGNED = re.compile(rf"[{OPERATORS}�]|{_TOKEN.pattern}|[-+]")
_SIGNED_MATH = re.compile(rf"[{OPERATORS}�]|{_MATH_TOKEN.pattern}")
_NEGATORS = frozenset("not never cannot cant dont doesnt isnt arent wasnt werent wont wouldnt shouldnt "
                      "couldnt didnt hasnt havent hadnt aint mustnt neednt mightnt shant oughtnt without"
                      .split())                           # the fold deletes apostrophes: don't → dont
_NOT = rf"(?i)(?<!\w)({'|'.join(re.sub('nt$', "n['’]?t", n) for n in sorted(_NEGATORS, key=len, reverse=True))})"      # as typed
_DENIED = re.compile(rf"{_NOT}[\s*_]+{PLACEHOLDER.pattern}")      # "is not $x = 1$"
_ELLIPSIS = re.compile(r"\.\.\.|…")
_SEGMENT_GAP = 3000          # chars from one ellipsis segment's end to the next one's first character
_MAX_SEGMENTS = 8            # a quote with more ellipsis segments never verifies (bounds the occurrence scan)


def _words(text: str, token: re.Pattern[str] = _TOKEN) -> str:
    """``text`` normalised — ``<=`` ``>=`` ``!=`` as ``≤`` ``≥`` ``≠`` (first, so a
    ``>=`` opening a line is no blockquote marker), markdown links and images
    (their text), footnote markers, blockquote and ordered-list markers at line
    starts, code fences, quote marks, dashes, case — as its tokens (``_TOKEN``), one space before
    each and after the last. A ``>`` anywhere else stays a symbol token."""
    text = _MD_LINK.sub(r"\1", _FOOTNOTE.sub("", _FENCE.sub(" ", text).replace("<=", "≤").replace(">=", "≥").replace("!=", "≠")))
    text = _LIST_MARKER.sub("", _BLOCKQUOTE.sub("", text))    # blockquote markers first: "> 1. x" is a list item
    return " " + "".join(t + " " for t in token.findall(text.translate(_QUOTE_FOLD).lower()))


def _formula_words(text: str, token: re.Pattern[str] = _MATH_TOKEN) -> str:
    """``_words`` for comparing formulas, in one spelling: ``+``, ``-`` and primes count too, wherever they stand,
    and no bracket is a link's."""
    return _words(re.sub(r"['’′]", " prime ", re.sub(r"[][]", " ", fold(text))), token)


def _clean_words(text: str) -> str:
    """``_formula_words``, operators too, with the LaTeX of each formula as ``mask`` cleans it."""
    return _formula_words(unlabelled(unmask(*mask(text), lambda f: f" ${f.tex}$ ")), _SIGNED_MATH)


def _places(words: str, text: str) -> list[int]:
    places, at = [], text.find(words)
    while at >= 0:
        places.append(at)
        at = text.find(words, at + 1)
    return places


def _cut_off(text: str, at: int) -> bool:
    """Does an excerpt that begins at this place of ``text`` (``_words``) lose the negator or the fraction's sign
    before it? Other signs may stand between them: "not-for-profit", "not ≈ 5"."""
    for _ in range(8):
        start = text.rfind(" ", 0, max(at, 0)) + 1
        if (before := text[start:max(at, 0)]) in _NEGATORS or before == "⁄":
            return True
        if not before or re.search(r"\w", before):
            break
        at = start - 1
    return False


def _in_order(segments: list[str], text: str) -> bool:
    """Do the segments occur in ``text`` (all ``_words``) one after the other, near enough, and nothing cut off before the first?"""
    ends: list[int] | None = None
    for seg in segments:
        starts = _places(seg, text)
        if ends is None:
            starts = [s for s in starts if not _cut_off(text, s)]
        else:                                     # after a previous end; its first char (s + 1) within the gap
            starts = [s for s in starts
                      if (i := bisect.bisect_right(ends, s)) and s + 1 - ends[i - 1] <= _SEGMENT_GAP]
        if not starts:
            return False
        ends = [s + len(seg) - 1 for s in starts]     # the trailing space, where the next segment may start
    return bool(segments)


class QuoteIndex:
    """One document's normalised tokens (``_words``), built once per document; what its
    formulas are compared by is made when the first one is claimed."""

    def __init__(self, text: str):
        text = text or ""
        # a sign that a PDF's font does not name: code 0 is TeX's minus then, but with a code 1 a big bracket; a box before a space ends a proof
        self.text = re.sub(r"□(?=\S)" + ("" if "\1" in text else "|\0"), "�", text)
        self.words = _words(self.text)

    @cached_property
    def signed(self) -> str:
        return _words(fold(self.text), _SIGNED)

    @cached_property
    def formula_words(self) -> str:
        return _clean_words(self.text)

    @cached_property
    def said(self) -> str:
        """The document without the formulas that it denies, each right after a negator. Where they have Greek letters
        or signs and no LaTeX at all ("$Y=Dθ0+g0(X)$": a converter lost it), they are text in plain characters."""
        masked, found = mask(self.text)
        typed = "".join(f.raw for f in found)
        flat = not typed.isascii() and not re.search(r"\\[A-Za-z]|[_^][\w{\\]", typed)
        return unmask(_DENIED.sub(r"\1 ", masked), found, lambda f: f"\n{f.tex}\n" if flat else f.raw)

    @cached_property
    def chains(self) -> list[tuple[str, set[str]]]:
        """The formulas that the document states (``_chains``), shortest first, each with its steps."""
        return [(c, set().union(*map(_steps, {c, unlabelled(c)})))
                for c in sorted(dict.fromkeys(_chains(self.said)), key=len)]

    @cached_property
    def formulas(self) -> list[tuple[str, str, str]]:
        """The same and the blocks of lines they stand in, each with its words and what it prints."""
        texts = [_in_text(f.tex)[1:-1] for f in mask(self.said)[1]] + [c for c, _ in self.chains]
        return [(t, _formula_words(unlabelled(t)), printed(unlabelled(t))) for t in sorted(dict.fromkeys(texts), key=len)]

    @cached_property
    def plain(self) -> tuple[str, set[int], set[int]]:
        """What the text prints outside its LaTeX: there a formula stands in plain characters, and none begins right after a negator."""
        return set_out(re.sub(rf"{_NOT}\s+", r"\1", PLACEHOLDER.sub(" ", mask(self.said)[0])))


def quote_verified(quote: str, idx: QuoteIndex) -> bool | None:
    """Is ``quote`` verbatim in the document (spec §2.8)? ``None``: no quote.

    The quote's tokens, normalised as the document's, must occur contiguously
    and in order, the first not right after a negator (an excerpt may not cut a
    negation off); an ellipsis (``...`` / ``…``) splits it into at most
    ``_MAX_SEGMENTS`` segments that must each occur so, in order, each one's first
    character at most ``_SEGMENT_GAP`` chars (of the normalised document) after the
    previous one's end. A substituted, added or dropped word, number or symbol fails.
    So does a formula in another spelling than the document's (LaTeX, Unicode) with another
    operator in it, and in the quote's own LaTeX a ``+``, ``-``, prime or operator that no
    formula of the document has there. In plain characters those are punctuation: "a + b" is also
    a quote of "a - b"."""
    parts = [part for part in _ELLIPSIS.split(quote or "") if _words(part) != " "]
    if not parts:
        return None
    if len(parts) > _MAX_SEGMENTS:
        return False
    if (not _in_order([_words(part) for part in parts], idx.words)
            and not _in_order([w for part in parts if (w := _words(fold(part), _SIGNED)) != " "], idx.signed)):
        return False
    formulas = (part for f in mask(quote)[1] for part in _ELLIPSIS.split(unlabelled(f.tex)) if _formula_words(part) != " ")
    words = _clean_words(quote)
    for part in formulas:
        place = _in_any_spacing(part, token=_SIGNED_MATH)
        # there, and there too the numerator of a fraction ("$a$/b") or none
        ours, theirs = ({text.endswith("⁄", 0, m.start()) for m in place.finditer(text)} for text in (words, idx.formula_words))
        if (ours or {False}).isdisjoint(theirs):
            return False
    return True


# ---------------------------------------------------------------------------
# Digest — a cheap LLM READS each fetched document and extracts evidence.
# ---------------------------------------------------------------------------

DIGEST_SYSTEM = """You are a research analyst reading ONE source document.

You get the research question, specific sub-questions this source was
gathered for, and the document text (or one part of a long document).
Extract the evidence THIS text actually contains:

- claims: up to 5 atomic factual claims RELEVANT to the question. Each
  claim needs a short supporting quote copied VERBATIM from the text
  (<= 200 chars). Skip claims the text does not directly support. A
  formula inside a claim stands in LaTeX between $ signs.
- formulas: apart from the claims, up to 4 formulas the question rests
  on, the most important first: a definition, an objective, an
  estimator, a bound, an update rule. The ones listed from the parts
  left out belong to the text too. "says": what the formula is and what
  its symbols mean, each symbol between $ signs. "latex": the WHOLE
  formula copied from the text with every step, or typeset by you if
  the text has it in plain characters; only then "quote" is that place
  copied VERBATIM. In JSON every backslash is doubled:
  "\\\\frac{a}{b}". [] when the text gives none.
- relevance: 0-5 — how useful this document is for the sub-questions
  (0 = off-topic, 5 = directly answers one or more).
- stance: does the document "supports" the mainstream framing of the
  question, is it "mixed", does it "contradicts" common claims, or is it
  general "background"?
- source_type: what the document is — "official_doc" (the vendor's or
  project's own documentation), "paper" (academic paper or preprint),
  "repo" (a code repository or its README), "news", "blog", "forum"
  (Q&A or discussion thread) or "other".

Numbers, dates, names: only include them inside claims if the quote
contains them. Never invent.

Return ONLY JSON:
{"relevance": 0-5, "stance": "supports|mixed|contradicts|background",
 "source_type": "official_doc|paper|repo|news|blog|forum|other",
 "claims": [{"text": "...", "quote": "...",
             "confidence": "high|medium|low"}],
 "formulas": [{"says": "...", "latex": "...", "quote": ""}]}
"""
_PROMPT_CHARS = 12_000          # a digest prompt's length, at most
_NOTE_PARTS = 12                # of a note of the reader's own, one digest call each
_RELATION = re.compile("(?<= )(?:[<>≤≥≠=]|equiv|simeq|propto)(?= )")       # between a formula's steps, among its ``_words``


def _head_and_middle(text: str, head: int, mid: int) -> str:
    if len(text) <= head + mid:
        return text
    at = len(text) // 2
    return text[:head] + "\n\n[... document truncated ...]\n\n" + text[at:at + mid]


def note_chars(research, question: str, brief: ResearchBrief) -> int:
    """How long a note of the reader's own may be to be read in full: each of its parts shares a prompt with the question."""
    beside = len(question) + len(_sub_question_lines(brief)) + 800         # its title, its address and the prompt's own words
    return _NOTE_PARTS * min(research.digest_head_chars + research.digest_mid_chars, max(500, _PROMPT_CHARS - beside))


def _digest_chunks(text: str, research, *, note: int = 0) -> list[tuple[str, str]]:
    """The text's parts, each with what the digest reads of it: the whole
    text when it fits ``head + mid`` chars; else ``digest_chunks_long_doc``
    equal parts (no more than the length needs), each cut to its head +
    middle. A note of the reader's own was given to be considered: as many
    parts as it takes to read all of it, up to ``note`` (``note_chars``)."""
    head, mid, most = research.digest_head_chars, research.digest_mid_chars, research.digest_chunks_long_doc
    if note:
        most, room = _NOTE_PARTS, note // _NOTE_PARTS
        head = min(head, room)
        mid = min(mid, room - head)
    if len(text) <= head + mid:
        return [(text, text)]
    k = min(most, math.ceil(len(text) / (head + mid)))
    size = math.ceil(len(text) / k)
    return [(part, _head_and_middle(part, head, mid))
            for part in (text[i * size:(i + 1) * size] for i in range(k))]


def _unread_formulas(text: str, read: str, room: int) -> str:
    """The displayed formulas of ``text`` that are not in ``read``, what the
    digest reads of it: each between the words around it, in the text's
    order, as many as fit ``room`` chars; "" for none. A paper's main
    formulas often stand between its first pages and its middle.
    ponytail: the text's order; rank them by the sub-questions if early
    ones crowd out the main ones."""
    title = "\n\nDISPLAYED FORMULAS OF THE PARTS LEFT OUT, each with the words around it:"
    room -= len(title)
    lines: dict[str, str] = {}
    for formula, excerpt in displayed(text):
        line = f"\n- {excerpt}"
        if formula not in read and formula not in lines and len(line) <= room:
            lines[formula] = line
            room -= len(line)
    return title + "".join(lines.values()) if lines else ""


def _in_text(tex: str) -> str:
    """A formula as a claim's text holds it: without the number of a displayed one."""
    return "$" + re.sub(r"\s*\\tag\*?\{[^{}]*\}", "", tex).rstrip("\\ ") + "$"


def _formula_claim(f: dict) -> dict | None:
    """One of a reply's formulas as a claim: what it is, then the formula, whatever
    delimiters it came with, and the place it was copied from. None for no formula."""
    tex = " ".join(re.sub(r"\$|(?<!\\)\\[][()]", " ", str(f.get("latex") or "")).split())
    found = mask(f"$${tex}$$")[1]
    if not found:
        return None
    formula = _in_text(found[0].tex)
    says = clip(str(f.get("says") or "").strip().rstrip(".:"), 400) or "Formula"
    return {"text": f"{says}: {formula}", "quote": str(f.get("quote") or "").strip() or formula, "formula": formula,
            "confidence": "high"}


def _steps(tex: str) -> set[str]:
    """What stands between a formula's relation signs, and those signs."""
    words = _formula_words(tex)
    return {"".join(step.split()) for step in _RELATION.split(words)} | {*_RELATION.findall(words)}


def _in_any_spacing(tex: str, whole: bool = False, token: re.Pattern[str] = _MATH_TOKEN) -> re.Pattern[str]:
    """Finds a formula among ``_formula_words``, wherever its spaces stand; one without words nowhere, a ``whole``
    equation not where a term before or after it belongs to it as well, and a ``whole`` sum not after a minus."""
    words = _formula_words(tex, token)
    find = " " + " ?".join(map(re.escape, "".join(words.split()))) + " "
    if whole and _RELATION.search(words):
        find = rf"(?<! [-+±]){find}(?![-+±])"
    elif whole and re.search("[-+±]", words):
        find = rf"(?<! -){find}"
    return re.compile(find)


def _own_formula(formula: str, quote: str, idx: QuoteIndex) -> str:
    """``formula`` as the document has it, "" for one that it does not have. It stays as it is where the
    document's LaTeX lays it out alike, or where its text has it in plain characters, typeset by the
    model. A model also changes the layout or loses a hat, leaves out the labels of the braces, puts two
    formulas in one with a space between them, leaves out steps (``a = c`` for the page's ``a = b = c``)
    or changes their order: then the document's own takes its place. The last resort is the document's
    formula that holds ``quote``, the place the model copied it from before it tidied it up."""
    def own(part: str) -> str:
        bare = re.sub(r"^\\text\{[^{}]*\}", "", part)          # "where"
        for p in (part, bare):
            place, exact = (_in_any_spacing(p, whole=True, token=token) for token in (_MATH_TOKEN, _SIGNED_MATH))
            if theirs := [tex for tex, words, _ in idx.formulas if place.search(words)]:
                if any(stands_in(p, t) for tex in theirs for t in (tex, unlabelled(tex))):
                    return part
                return next((t for t in theirs if exact.search(_formula_words(unlabelled(t), _SIGNED_MATH))), theirs[0])
        wanted = _steps(part)
        closed = sum(map(part.count, "([")) == sum(map(part.count, ")]"))       # or the model lost one: plain characters do not tell
        return (next((c for c, steps in idx.chains if wanted <= steps), "")
                or next((tex for tex, _, signs in idx.formulas if printed_in(bare, signs)), "")
                or (part if closed and printed_in(bare, *idx.plain) else ""))

    given = re.sub(r"(\\text\{[^{}]*\})\s*\\q?quad(?![A-Za-z])\s*", r"\1\\ ", formula[1:-1])      # "with" belongs to what comes after it
    parts = [p.strip() for p in re.split(r"\\q?quad(?![A-Za-z])|(?<=,)\s*\\[;, ]", given) if p.strip()]
    if len(parts) > _MAX_SEGMENTS or any(p.count(a) != p.count(b) or r"\begin" in p for p in parts for a, b in ("{}", "()")):
        parts = []                                              # a space inside a formula, not between two
    for pieces in (parts, [formula[1:-1]]):
        owned = dict.fromkeys(map(own, pieces))
        if owned and all(owned):                                # a part that another one's formula holds: once
            own_ones = [p for i, p in enumerate(owned) if not any(
                stands_in(p, q) and (j < i or not stands_in(q, p)) for j, q in enumerate(owned) if j != i)]
            return "$" + r" \quad ".join(own_ones) + "$"
    copied = unlabelled(max((f.tex for f in mask(quote)[1]), key=len, default=quote))
    if not _RELATION.search(_formula_words(copied)):            # a symbol, not a formula
        return ""
    place = _in_any_spacing(copied)
    return next((f"${tex}$" for tex, words, _ in idx.formulas if place.search(words)), "")


def _in_block(tex: str) -> list[str]:
    """The formulas in one block of aligned lines: a line with a left side of its own begins the next."""
    block = re.fullmatch(r"\s*\\begin\{(aligned|align\*?|split|gathered)\}(.*)\\end\{\1\}\s*", tex, re.S)
    if not block or r"\begin" in block[2]:                       # one formula, or a block with a matrix or cases in it
        return [tex]
    formulas: list[str] = []
    for line in re.split(r"\\\\(?:[ ]*\[[^\]\n]*\])?", block[2]):
        first, *more = _RELATION.split(_formula_words(line))
        if formulas and (not more or not first.strip() or first.split()[0] in "+-"):
            formulas[-1] += r"\\" + line
        else:
            formulas.append(line)
    return [rf"\begin{{{block[1]}}} {f.strip()} \end{{{block[1]}}}" for f in formulas] if len(formulas) > 1 else [tex]


def _chains(text: str) -> list[str]:
    """The formulas of ``text``, those that go on in the next one put together: a page may
    have each step of one as a formula of its own, with its number after it."""
    masked, found = mask(text)
    chains: list[list[str]] = []
    end, open_end = 0, False
    for m in PLACEHOLDER.finditer(masked):
        apart, end = masked[end:m.start()], m.end()
        for own in _in_block(_in_text(found[int(m[1])].tex)[1:-1]):
            first, *more = _RELATION.split(_words(fold(own)))
            goes_on = bool(more) and not first.strip()
            if chains and (open_end or goes_on) and re.fullmatch(r"\s*(?:\(\d+[a-z]?\)\s*)?", apart):
                if open_end and goes_on:                        # the sign at the line's end, and again on the next
                    chains[-1][-1] = re.sub(r"(?:\\[A-Za-z]+|[^\w\s{}\\])\s*$", "", chains[-1][-1]).rstrip()
                chains[-1].append(own)
            else:
                chains.append([own])
            open_end, apart = bool(more) and not more[-1].strip(), ""
    return [" ".join(chain) for chain in chains]


def _digest_reply(text: str) -> dict:
    """The validate hook: the reply's JSON, normalised (raises on no JSON), its formulas
    as claims after the others. A claim's formulas are written ``$…$``; its quote stays
    as the page has it. Both are cut between words: a quote ending in a word fragment
    never verifies."""
    data = parse_json_obj(text, require_any=("relevance", "claims"))
    given = data.get("formulas")
    given = [given] if isinstance(given, dict) else given if isinstance(given, list) else []        # damaged, they cost no claim
    found = [{**c, "formula": ""} for c in (data.get("claims") or [])[:5] if isinstance(c, dict)]
    found += [c for f in given[:4] if isinstance(f, dict) and (c := _formula_claim(f))]
    claims = []
    for c in found:
        if not str(c.get("text") or "").strip():
            continue
        conf = c.get("confidence") if c.get("confidence") in ("high", "medium", "low") else "medium"
        claims.append({"text": clip(autoformat(str(c["text"])), 500), "quote": clip(str(c.get("quote") or ""), 250),
                       "formula": c["formula"], "confidence": conf})
    try:
        relevance = max(0, min(5, int(data.get("relevance", 0))))
    except (TypeError, ValueError):
        relevance = 0
    stance = data.get("stance")
    source_type = data.get("source_type")
    return {"relevance": relevance, "claims": claims,
            "stance": stance if stance in ("supports", "mixed", "contradicts", "background") else "background",
            "source_type": source_type if source_type in SOURCE_TYPES else "other"}


def _verified(claim: dict, idx: QuoteIndex) -> dict:
    """A claim with ``quote_verified``. A formula (the claim's ``formula``, or its whole quote) is looked
    for itself and stands as the document has it: a sentence quoted with it proves nothing about it."""
    c, quote = {k: v for k, v in claim.items() if k != "formula"}, claim["quote"]
    formula = claim["formula"] or (quote if re.fullmatch(r"\$[^$]+\$", quote) else "")
    if not formula:
        return {**c, "quote_verified": quote_verified(quote, idx)}
    own = _own_formula(formula, quote, idx)
    return {**c, "text": c["text"].replace(formula, own or formula), "quote": own or quote, "quote_verified": bool(own)}


def digest_one(item: dict, source_id: int, brief: ResearchBrief, user_request: str, *,
               rc: run_config.RunConfig, rnd: int) -> tuple[dict | None, list[dict], list[str]]:
    """Digest ONE fetched item → ``(EvidenceNote dict | None, model_calls, errors)``.

    A long document is read in ``digest_chunks_long_doc`` parts (call items
    ``<url>#chunk<i>``) and merged: relevance is the best part's and the
    stance and source type come with it; claims are deduplicated by text.
    A part whose engines are exhausted is a ``skip:`` line; the note is
    built from the parts that were read."""
    url = item.get("url") or ""
    path = item.get("markdown_path")
    try:
        raw = Path(path).read_text(encoding="utf-8", errors="replace") if path else ""
    except OSError as e:
        return None, [], [f"digest: {url} unreadable ({type(e).__name__}: {e})"]
    text = re.sub(r"\n{3,}", "\n\n", raw).strip()
    if len(text) < 200:
        return None, [], [f"digest: {url} has <200 chars of text; skipped"]
    tags = list(item.get("sub_qs") or [])
    sub_q_lines = "\n".join(f"- ({i}) {brief.sub_questions[i].q}"
                            for i in tags if 0 <= i < len(brief.sub_questions)) or "- (any aspect)"
    chunks = _digest_chunks(text, rc.research, note=note_chars(rc.research, user_request, brief) if item.get("section") == "note" else 0)
    parts: list[dict] = []
    calls: list[dict] = []
    errors: list[str] = []
    for n, (whole, chunk) in enumerate(chunks, 1):
        label = f"{url}#chunk{n}" if len(chunks) > 1 else url
        part = f"Part {n} of {len(chunks)} of the document (each part is read separately).\n" if len(chunks) > 1 else ""
        human = (f"Research question: {user_request}\n"
                 f"Sub-questions this source was gathered for:\n{sub_q_lines}\n\n"
                 f"Document title: {item.get('title') or '(untitled)'}\n"
                 f"Document URL: {url}\n{part}\n"
                 f"DOCUMENT TEXT:\n{chunk}")
        ask = "\n\nReturn the evidence JSON."
        human += _unread_formulas(whole, chunk, _PROMPT_CHARS - len(human) - len(ask)) + ask
        try:
            res = llm.complete("research.digest", [SystemMessage(content=DIGEST_SYSTEM),
                                                   HumanMessage(content=human[:_PROMPT_CHARS])],
                               engines=rc.engines, temperature=0.1, max_tokens=2400, validate=_digest_reply,
                               item=label)
        except llm.EngineSkipped as e:
            calls += [a.model_dump() for a in e.attempts]
            errors.append(f"[r{rnd}] skip: research.digest {label} ({e})")
            continue
        calls += [r.model_dump() for r in res.records]
        parts.append(res.parsed)
    if not parts:
        return None, calls, errors
    best = max(parts, key=lambda p: p["relevance"])
    idx = QuoteIndex(text)
    claims, seen = [], set()
    for p in parts:
        for c in p["claims"]:
            key = " ".join(c["text"].lower().split())
            if key not in seen:
                seen.add(key)
                claims.append(_verified(c, idx))
    note = EvidenceNote(
        source_id=source_id, source_url=url, title=item.get("title", ""), sub_qs=tags,
        relevance=best["relevance"], stance=best["stance"], claims=claims, source_type=best["source_type"],
        authority=note_authority(int(item.get("authority_prior", 1)), best["source_type"]),
    )
    return note.model_dump(), calls, errors


def _parallel_digest(items: list[dict], id_offset: int, brief: ResearchBrief, user_request: str, *,
                     rc: run_config.RunConfig, rnd: int,
                     on_digest: Callable[[int, dict | None], None] | None = None
                     ) -> tuple[list[dict], list[dict], list[str]]:
    """Digest ``items`` on ``digest_concurrency`` workers → ``(notes, calls,
    errors)`` in item order; source ids continue after ``id_offset``."""
    if not items:
        return [], [], []
    notes: list[dict] = []
    calls: list[dict] = []
    errors: list[str] = []
    workers = max(1, min(rc.research.digest_concurrency, len(items)))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="argus-digest") as ex:
        futs = [ex.submit(digest_one, item, id_offset + i + 1, brief, user_request, rc=rc, rnd=rnd)
                for i, item in enumerate(items)]
        for i, f in enumerate(futs):
            note, item_calls, errs = f.result()
            if note is not None:
                notes.append(note)
            calls += item_calls
            errors += errs
            if on_digest is not None:
                on_digest(id_offset + i + 1, note)
    return notes, calls, errors


# ---------------------------------------------------------------------------
# Coverage + follow-up / extend queries
# ---------------------------------------------------------------------------

def compute_coverage(brief: ResearchBrief, evidence: list[dict]) -> dict:
    """Per sub-question: count of strong notes (relevance >= 3)."""
    cov = {str(i): 0 for i in range(len(brief.sub_questions))}
    for n in evidence:
        if int(n.get("relevance") or 0) < _STRONG:
            continue
        for i in n.get("sub_qs") or []:
            key = str(i)
            if key in cov:
                cov[key] += 1
    return cov


def _gap_subqs(coverage: dict, min_strong: int) -> list[int]:
    return sorted(int(k) for k, v in coverage.items() if v < min_strong)


FOLLOWUP_SYSTEM = """Earlier searches under-covered some research
sub-questions. Write ONE better search query per listed sub-question —
different wording/angle than before, concrete, 3-9 words.

Return ONLY JSON:
{"queries": [{"sub_q": <index>, "q": "...",
              "provider": "web|arxiv|github"}]}
"""

EXTEND_SYSTEM = """The user asked to EXTEND finished research: find sources
the earlier searches missed. For each listed sub-question write 1-2 search
queries from a NEW angle — adjacent aspects, primary sources, recent
developments, counter-evidence — never a rewording of a query already
tried; concrete, 3-9 words.

Return ONLY JSON:
{"queries": [{"sub_q": <index>, "q": "...",
              "provider": "web|arxiv|github"}]}
"""

_QUERYGEN = {"research.followup_querygen": (FOLLOWUP_SYSTEM, 1),
             "research.extend_querygen": (EXTEND_SYSTEM, 2)}


def followup_queries(brief: ResearchBrief, gaps: list[int], prior_queries: list[dict], *,
                     rc: run_config.RunConfig, role: str = "research.followup_querygen",
                     rnd: int = 1) -> tuple[list[dict], list[dict], list[str]]:
    """One querygen call → ``(queries, model_calls, errors)``:
    ``research.followup_querygen`` for coverage gaps (one query per
    sub-question), ``research.extend_querygen`` for a user Extend (up to
    two). No queries → no search. Degrade (``skip_followup_wave`` /
    ``skip_extend_wave``) → no queries and the ``degrade:`` line."""
    system, per_subq = _QUERYGEN[role]
    gaps = [i for i in gaps if 0 <= i < len(brief.sub_questions)]
    prior = "\n".join(f"- {q.get('query')}" for q in prior_queries[-12:]) or "- (none)"
    human = (f"Sub-questions:\n{_sub_question_lines(brief, gaps)}\n\n"
             f"Queries already tried:\n{prior}\n\nReturn the queries JSON.")

    def validate(text: str) -> list:
        items = parse_json_obj(text, require_any=("queries",)).get("queries")
        if not isinstance(items, list):
            raise ValueError(f"'queries' is {type(items).__name__}, not a list")
        return items

    try:
        res = llm.complete(role, [SystemMessage(content=system), HumanMessage(content=human[:5000])],
                           engines=rc.engines, temperature=0.4, max_tokens=max(500, 40 * per_subq * len(gaps)),
                           validate=validate)
    except llm.EngineDegraded as e:
        return [], [a.model_dump() for a in e.attempts], [f"[r{rnd}] degrade: {role} → {e.degradation} ({e})"]
    out: list[dict] = []
    per: Counter = Counter()
    for item in res.parsed:
        if not isinstance(item, dict):
            continue
        q = " ".join(str(item.get("q") or "").split())
        try:
            idx = int(item.get("sub_q", -1))
        except (TypeError, ValueError):
            continue
        if not q or idx not in gaps or per[idx] >= per_subq:
            continue
        prov = item.get("provider") if item.get("provider") in ("arxiv", "github") else _web_provider()
        out.append({"query": q[:120], "provider": prov, "sub_qs": [idx]})
        per[idx] += 1
    return out, [r.model_dump() for r in res.records], []


# ---------------------------------------------------------------------------
# The node
# ---------------------------------------------------------------------------

class _Pass:
    """One research_node run: the working lists, the ledger, the wave loop. ``lacking``: what the
    table lacks (graph/content.py), further sub-questions until ``finish``."""

    def __init__(self, state, rc: run_config.RunConfig, brief: ResearchBrief, runtime: Runtime | None, lacking: list[str]):
        self.state, self.rc, self.plan, self.runtime = state, rc, brief, runtime
        self.brief = brief.model_copy(update={"sub_questions": [*brief.sub_questions, *(SubQuestion(q=q) for q in lacking)]})
        self.user_request = state.get("user_request") or ""
        self.rnd = _round(state)
        self.ledger = SpendLedger.for_run(rc, state.get("search_spend"))
        self.recency = self.ledger.snapshot()["recency"]          # decided once, by the scout
        self.exa_on = "exa" in rc.search.providers_enabled and exa_enabled()
        self.calls: list[dict] = []
        self.errors: list[str] = []
        self.sources = _keep_valid(list(state.get("sources") or []), self.errors)
        self.fetched = list(state.get("fetched") or [])
        self.evidence = list(state.get("evidence") or [])
        self.queries = list(state.get("queries") or [])
        self.extra: dict[str, Any] = {}
        self.waves = 0
        self.done = {canonical_url(f.get("url") or "") for f in self.fetched}
        # submitted this run (a failure is not retried in a later wave), or left out by the reader (graph/choice.py)
        self.attempted: set[str] = set(state.get("left_out") or [])
        self.last = (0, 0, 1)                     # (fetches done, picked, wave) for the cancelled: line
        self.drain_seen = self.drain_noted = False

    # -- events and the drain ----------------------------------------------
    def emit(self, kind: str, data: dict) -> None:
        _emit(self.runtime, kind, data)

    def draining(self) -> bool:
        if self.runtime is None or not self.runtime.drain_requested:
            return False
        if not self.drain_seen:
            self.drain_seen = True
            self.emit("stage", {"status": "draining", "summary": self.runtime.drain_reason or ""})
        return True

    def stop_drained(self) -> None:
        if not self.drain_noted:
            self.drain_noted = True
            k, n, w = self.last
            self.errors.append(f"cancelled: research stopped after {k}/{n} fetches in wave {w} "
                               f"({self.runtime.drain_reason})")

    def note(self, calls: list[dict], lines: list[str]) -> None:
        """A role's attempts and its error lines; a ``degrade:`` line is also an event."""
        self.calls += calls
        for line in lines:
            m = _DEGRADE_LINE.search(line)
            if m:
                self.emit("degrade", {"role": m[1], "degradation": m[2], "reason": m[3]})
        self.errors += lines

    # -- search, pick, one wave ----------------------------------------------
    def search(self, queries: list[dict], mode: str, wave: int) -> None:
        hits, errs = run_wave(queries, cfg=self.rc.search, ledger=self.ledger, recency=self.recency, mode=mode)
        self.errors += errs
        self.queries += queries
        index = {_source_key(s): i for i, s in enumerate(self.sources)}
        for h in _keep_valid(hits, self.errors):
            key = h.get("canonical_url") or canonical_url(h.get("url") or "")
            if key not in index:
                index[key] = len(self.sources)
                self.sources.append(h)
                continue
            prev = self.sources[index[key]]
            tags = list(dict.fromkeys([*(prev.get("sub_qs") or []), *(h.get("sub_qs") or [])]))
            keep = h if h.get("text") and not prev.get("text") and not _is_pinned(prev) else prev
            self.sources[index[key]] = {**keep, "sub_qs": tags}
        self.emit("search", {"wave": wave, "mode": mode, "queries": len(queries), "hits": len(hits),
                             "errors": len(errs)})

    def pick(self, *, kind: str, cap: int, wave: int, only: set[int] | None = None,
             pinned_only: bool = False) -> list[dict]:
        """Pinned pending sources (always; never reranked, quota'd or capped) + up
        to ``cap`` (and the ledger's ``kind`` remainder) of the others under the
        ``per_subq_target`` quota, restricted to ``only`` sub-questions. Pinned
        sources are visited first, so a pinned copy wins the dedupe."""
        pending, seen = [], set()
        for s in sorted(self.sources, key=lambda s: not _is_pinned(s)):
            key = _source_key(s)
            if key and key not in seen and key not in self.done and key not in self.attempted:
                seen.add(key)
                pending.append(s)
        pinned = [s for s in pending if _is_pinned(s)]
        web = [s for s in pending if not _is_pinned(s)
               and (only is None or set(s.get("sub_qs") or []) & only)]
        cap = min(cap, self.ledger.remaining(kind))
        if pinned_only or cap <= 0 or not web:
            return pinned
        if not self.rc.research.rerank:
            return pinned + _quota_pick(triage(web, set(), self.brief, cap=len(web)), cap,
                                        self.rc.research.per_subq_target)
        r = rerank(triage(web, set(), self.brief, cap=_RERANK_MAX), self.brief, self.user_request,
                   rc=self.rc, wave=wave, rnd=self.rnd, cap=cap)
        self.note(r.calls, r.errors)
        self.emit("rerank", r.event)
        return pinned + r.picked

    def wave(self, picked: list[dict], *, kind: str | None, wave: int) -> None:
        done = [0]

        def on_fetch(src: dict, item: dict | None) -> None:
            done[0] += 1
            self.emit("fetch", {"url": src.get("url") or (item or {}).get("url", ""), "ok": item is not None,
                                "fetcher": (item or {}).get("fetcher", ""), "ms": (item or {}).get("fetch_ms", 0),
                                "pinned": _is_pinned(src)})

        def on_digest(source_id: int, note: dict | None) -> None:
            self.emit("digest", {"source_id": source_id, "ok": note is not None,
                                 "relevance": note["relevance"] if note else None, "cached": False})

        self.attempted |= {_source_key(s) for s in picked}
        new, errs = _parallel_fetch(picked, cfg=self.rc.fetch, ledger=self.ledger, exa_on=self.exa_on,
                                    kind=kind, stop=self.draining, on_fetch=on_fetch)
        self.errors += errs
        self.last = (done[0], len(picked), wave)
        self.waves += 1
        if new:
            scored = score_fetched([FetchedItem.model_validate(f) for f in new], user_request=self.user_request)
            new = [s.model_dump() for s in scored]
        notes, calls, derrs = _parallel_digest(new, len(self.fetched), self.brief, self.user_request,
                                               rc=self.rc, rnd=self.rnd, on_digest=on_digest)
        self.calls += calls
        self.errors += derrs
        self.fetched += new
        self.done |= {canonical_url(f.get("url") or "") for f in new}
        self.evidence += notes

    def run_waves(self, *, kind: str, search_mode: str, max_waves: int, cap: int,
                  only: set[int] | None = None, opening: list[dict] | None = None) -> None:
        """Up to ``max_waves`` waves. ``opening``: the queries searched before
        wave 1; before every later wave, while coverage gaps and the pass's
        fetch budget remain, one follow-up querygen + search (none after a
        querygen gave nothing). The drain is read at the top of every wave,
        before every pick (so no rerank call runs after it) and before every
        fetch submit."""
        followups = True
        for w in range(1, max_waves + 1):
            if self.draining():
                return self.stop_drained()
            if w == 1 and opening:
                self.search(opening, search_mode, w)
            elif w > 1:
                gaps = _gap_subqs(compute_coverage(self.brief, self.evidence), self.rc.research.coverage_min_strong)
                if not gaps or self.ledger.remaining(kind) <= 0:
                    break                          # nothing to cover, or nothing left to fetch it with
                if followups:
                    fq, calls, errs = followup_queries(self.brief, gaps, self.queries, rc=self.rc,
                                                       role="research.followup_querygen", rnd=self.rnd)
                    self.note(calls, errs)
                    followups = bool(fq)
                    if fq:
                        self.search(fq, search_mode, w)
            if self.draining():
                return self.stop_drained()
            picked = self.pick(kind=kind, cap=cap, wave=w, only=only)
            if not picked:
                if w == 1 and kind == "fetch_first" and not self.fetched:
                    self.errors.append("research: no fetchable sources — scout wave found nothing usable")
                break
            self.wave(picked, kind=kind, wave=w)
            if self.draining():
                return self.stop_drained()

    # -- the passes ------------------------------------------------------------
    def first_pass(self) -> None:
        r = self.rc.research
        self.run_waves(kind="fetch_first", search_mode="first", max_waves=r.waves, cap=r.fetch_per_wave)

    def extend_pass(self) -> None:
        self.ledger.grant_extend()
        if self.draining():                       # before the querygen: a drain costs no LLM call
            return self.stop_drained()
        everything = list(range(len(self.brief.sub_questions)))
        queries, calls, errs = followup_queries(self.brief, everything, self.queries, rc=self.rc,
                                                role="research.extend_querygen", rnd=self.rnd)
        self.note(calls, errs)
        r = self.rc.research
        self.run_waves(kind="fetch_extend", search_mode="extend", max_waves=r.waves, cap=r.fetch_per_wave,
                       opening=queries)

    def gap_pass(self, coverage_gaps: list[int]) -> None:
        r = self.rc.research
        gap_waves = int(self.state.get("gap_waves") or 0)
        history = list(self.state.get("gap_history") or [])
        self.extra = {"coverage_gaps": [], "gap_waves": gap_waves, "gap_history": history}
        if gap_waves >= r.gap_waves_max:
            self.errors.append(f"research: gap wave refused — gap_waves_max ({r.gap_waves_max}) reached")
            return
        gaps = sorted({int(i) for i in coverage_gaps if 0 <= int(i) < len(self.brief.sub_questions)})
        if not gaps:
            return
        coverage = compute_coverage(self.brief, self.evidence)
        owned = {i for s in (self.state.get("outline") or {}).get("sections") or [] for i in s.get("sub_qs") or []}
        starved = any(coverage.get(str(i), 0) < r.coverage_min_strong or i not in owned for i in gaps)
        if self.draining():                       # before the querygen: a drain costs no LLM call
            return self.stop_drained()
        queries, calls, errs = followup_queries(self.brief, gaps, self.queries, rc=self.rc,
                                                role="research.followup_querygen", rnd=self.rnd)
        self.note(calls, errs)
        before = len(self.evidence)
        self.run_waves(kind="fetch_gap", search_mode="gap", max_waves=1, cap=r.gap_fetch_per_wave,
                       only=set(gaps), opening=queries)
        strong = [n for n in self.evidence[before:] if int(n.get("relevance") or 0) >= _STRONG]
        history.append({"round": self.rnd, "wave": gap_waves + 1, "sub_qs": gaps, "new_strong": len(strong),
                        "source": "coverage" if starved else "judge",
                        "new_strong_by_subq": {str(i): sum(1 for n in strong if i in (n.get("sub_qs") or []))
                                               for i in gaps}})
        self.extra["gap_waves"] = gap_waves + 1

    def cells_pass(self) -> None:
        if self.draining():                       # before the querygen: a drain costs no LLM call
            return self.stop_drained()
        lacking = list(range(len(self.plan.sub_questions), len(self.brief.sub_questions)))
        queries, calls, errs = followup_queries(self.brief, lacking, self.queries, rc=self.rc, rnd=self.rnd)
        self.note(calls, errs)
        self.run_waves(kind="fetch_gap", search_mode="gap", max_waves=1,
                       cap=min(self.rc.research.gap_fetch_per_wave, 2 * len(lacking)), only=set(lacking), opening=queries)
        self.extra = {"gap_waves": int(self.state.get("gap_waves") or 0) + 1}

    def append_pass(self) -> None:
        picked = self.pick(kind="fetch_first", cap=0, wave=1, pinned_only=True)
        if picked:
            self.wave(picked, kind=None, wave=1)
            if self.draining():
                self.stop_drained()

    def file_lacking(self) -> None:
        """What was found for a place of the table goes to the plan's sub-question that shares most words
        with it, the names compared aside; to none if none does."""
        def words(text: str) -> set[str]:
            return set(re.findall(r"\w{3,}", text.lower()))

        own = len(self.plan.sub_questions)
        names = words(" ".join(self.plan.options))
        near: dict[int, list[int]] = {}
        for i, extra in enumerate(self.brief.sub_questions[own:], start=own):
            shared = [len(words(extra.q) - names & words(sq.q)) for sq in self.plan.sub_questions]
            near[i] = [shared.index(max(shared))] if any(shared) else []
        for items in (self.sources, self.fetched, self.evidence, self.queries):
            items[:] = [{**x, "sub_qs": list(dict.fromkeys(k for i in tags for k in near.get(i, [i])))}
                        if near.keys() & set(tags := x.get("sub_qs") or []) else x for x in items]
        self.brief = self.plan

    def finish(self, mode: str) -> dict:
        self.file_lacking()
        coverage = compute_coverage(self.brief, self.evidence)
        if self.fetched and not self.evidence:   # ALL_SKIPPED_RAISES (spec §2.3): never ship a hollow report
            last = next((e for e in reversed(self.errors) if "research.digest" in e or e.startswith("digest:")), "")
            raise llm.EngineError(
                f"research: fetched {len(self.fetched)} source(s) but digested 0 evidence notes — reports would "
                "be ungrounded" + (f" (last: {last})" if last else ""), role="research.digest",
                attempts=[llm.CallRecord(**c) for c in self.calls if c.get("role") == "research.digest"])
        if self.sources and not self.fetched:
            self.errors.append(f"research: all {len([s for s in self.sources if s.get('url')])} "
                               "source(s) failed to fetch")
        strong = sum(1 for n in self.evidence if int(n.get("relevance") or 0) >= _STRONG)
        message = (f"📚 Research ({_MODE_LABEL[mode]}): {len(self.fetched)} sources read, "
                   f"{len(self.evidence)} digested ({strong} strong) over {self.waves} wave(s).")
        out: dict[str, Any] = {
            "sources": self.sources, "fetched": self.fetched, "evidence": self.evidence,
            "coverage": coverage, "queries": self.queries,
            "append_only": False,   # consumed — clear for later passes
            "research_rounds": int(self.state.get("research_rounds") or 0) + self.waves,
            "model_calls": self.calls, "search_spend": self.ledger.snapshot(),
            "messages": [{"role": "assistant", "content": message}], **self.extra,
        }
        if self.errors:
            out["errors"] = self.errors
        self.emit("stage", {"status": "end", "summary": message})
        return out


def pass_mode(state) -> str:
    """The pass research_node runs on ``state``: append · cells · gap · first · extend.
    Only ``first`` follows the plan gate, so a run resting at ``("research",)``
    waits at its plan gate exactly when its pass would be ``first`` (the run
    driver reads it so)."""
    if state.get("append_only"):
        return "append"
    if (state.get("content") or {}).get("next") == "research":
        return "cells"
    if state.get("coverage_gaps"):
        return "gap"
    if not int(state.get("research_rounds") or 0) and not int(state.get("extend_rounds") or 0):
        return "first"
    return "extend"


def research_node(state, runtime: Runtime | None = None) -> dict:
    """One research pass (see the module doc); LangGraph injects ``runtime``."""
    rc = run_config.require(state)
    brief = ResearchBrief.model_validate(state.get("brief") or {})
    mode = pass_mode(state)
    lacking = (state.get("content") or {}).get("gaps") or []
    p = _Pass(state, rc, brief, runtime, lacking if mode in ("cells", "extend") else [])
    p.emit("stage", {"status": "start", "summary": _MODE_LABEL[mode]})
    if mode == "append":
        p.append_pass()
    elif mode == "cells":
        p.cells_pass()
    elif mode == "gap":
        p.gap_pass(list(state.get("coverage_gaps") or []))
    elif mode == "first":
        p.first_pass()
    else:
        p.extend_pass()
    return p.finish(mode)


__all__ = ["research_node", "pass_mode", "triage", "rerank", "RerankResult", "fetch_one_source", "digest_one",
           "QuoteIndex", "quote_verified", "compute_coverage", "followup_queries",
           "DIGEST_SYSTEM", "RERANK_SYSTEM", "SOURCE_TYPES"]

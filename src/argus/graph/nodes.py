"""Argus LangGraph node implementations — shared nodes.

The research pipeline lives in dedicated modules (brief.py, scout.py,
research.py, outline.py, compose.py, insight.py, panel.py). This module
keeps the nodes that frame it: intake, report_builder, deliver + the
extend/revise preps, and the quick-answer path. Each node is a function
(state) -> partial state update; no black-box prebuilt agents.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime

from .. import llm, quarantine
from ..citations import SourceRegistry, sanitize_report, verify_citations
from ..engines.registry import summarize_calls
from ..formulas import autoformat
from ..sources_block import sanitize_sources_block
from ..tools import markdown_to_pdf
from . import calc, precision, run_config, samples
from .archetypes import TEMPLATES
from .assemble import ANALYSIS_SECTION, assemble_draft
from .brief import asked_block, asked_code
from .choice import left_ids, set_aside
from .content import PLAN, RECHOSEN
from .evidence_export import DEGRADATION_LINE, run_config_dump, write_evidence
from .glance import draw, stands
from .grounding import check_grounding, grounding_banner, namer
from .insight import ANALYSIS_LABEL
from .research import _round
from .state import ArgusState

logger = logging.getLogger("argus.nodes")


# ---------------------------------------------------------------------------
# intake
# ---------------------------------------------------------------------------

INTAKE_SYSTEM = """You are the intake classifier for Argus, a research bot.

Given the user's raw request, decide:
- mode: "quick" for short factual / definitional questions; "deep" for
  anything that wants a report with sources.
- refined_query: the user's request in clean words: typos and small talk
  gone, nothing added. An aspect, a name or a comparison that the user did
  not write is not part of the request.

Return ONLY valid JSON matching the schema:
{"mode": "quick" | "deep", "refined_query": "..."}
"""


def _parse_intake(text: str) -> tuple[str, str]:
    data = _parse_json_obj(text, require_any=("mode",))
    if data.get("mode") not in ("quick", "deep"):
        raise ValueError(f"mode {data.get('mode')!r} is neither 'quick' nor 'deep'")
    return data["mode"], str(data.get("refined_query") or "").strip()


def intake_node(state: ArgusState, runtime: Runtime | None = None) -> dict:
    """Classify the request as quick vs deep and clean it up
    (``intake.classify``; degrade → ``default_classification``: deep, the raw
    request)."""
    rc = run_config.require(state)
    raw = state.get("user_request") or ""
    message = {"role": "user", "content": raw, "ts": _ts()}
    try:
        res = llm.complete("intake.classify", [SystemMessage(content=INTAKE_SYSTEM),
                                               HumanMessage(content=raw[:4000])],
                           engines=rc.engines, temperature=0.0, max_tokens=200, validate=_parse_intake)
    except llm.EngineDegraded as e:
        logger.warning("intake.classify degraded (%s)", e)
        if runtime is not None:
            runtime.stream_writer({"kind": "degrade", "node": "intake",
                                   "data": {"role": e.role, "degradation": e.degradation, "reason": str(e)}})
        return {"mode": "deep", "user_request": raw, "model_calls": [a.model_dump() for a in e.attempts],
                "errors": [f"[r{_round(state)}] degrade: intake.classify → {e.degradation} ({e})"],
                "messages": [message]}
    mode, refined = res.parsed
    if len(refined) > 2 * len(raw.strip()) + 60:      # it says more than the user did: the added things would be researched too
        refined = ""
    return {"mode": mode, "user_request": refined or raw, "model_calls": [r.model_dump() for r in res.records],
            "messages": [message]}


# ---------------------------------------------------------------------------
# report_builder
# ---------------------------------------------------------------------------

def _integrity(md: str, fetched: list[dict]) -> str:
    """The v3 citation-integrity passes: URLs that resolve to no fetched
    source are stripped (``citations``), dangling ``[N]`` Sources slots
    dropped (``sources_block``). They raise on failure — never skipped."""
    registry = SourceRegistry()
    registry.add_from_fetched(fetched)
    verified = verify_citations(md, registry)
    sanitized = sanitize_report(verified.verified_report)
    if verified.removed_citations or sanitized.removed:
        logger.info("citation integrity: stripped %d unregistered URL(s), %d sanitized URL(s)",
                    len(verified.removed_citations), len(sanitized.removed))
    block = sanitize_sources_block(sanitized.cleaned_text)
    if block.dropped_count:
        logger.info("sources block: dropped %d dangling slot(s)", block.dropped_count)
        return block.cleaned_text
    return sanitized.cleaned_text


def report_builder_node(state: ArgusState) -> dict:
    """The deliverable (v4 spec §3 WP-C).

    1. Cut-not-flag: the panel's flagged findings, every finding citing
       only unknown source ids and the kept near-duplicates of those are cut
       from their section or the analysis, with the findings their cut
       sentences state (``quarantine.apply_cuts``: whole sentences; a section
       left empty is dropped); a flag that cannot be located stays in the
       body and is listed as such. Findings come back with their status. An
       unknown id cited beside known ones is stripped (a ``cite:`` line).
       An entry of the "At a glance" block goes with the flagged finding it
       says the same as; then the block is drawn (``glance.draw``). The id of
       a source the reader left out is an unknown one, here and below.
    2. The deterministic TL;DR over what was kept (``tldr_md``), then
       ``assemble_draft``: TL;DR → At a glance → sections → Code samples
       (``samples.draw``) → Analysis (dropped when the cuts left only its
       label) → appendices (cut, unlocated, uncited specifics) → Sources
       over all of them. Without sections (no usable evidence) the draft is
       the body. Copied code is a mark until the text is finished: no pass
       below may take ``data[1]`` for a citation or strip its addresses.
    3. Title block with the engines / recency / research lines; the
       grounding banner and the "⚠ Not fact-checked" (unjudged findings, and
       each section or the Analysis citing ``[n]`` with no finding) /
       "⚠ Degraded run" banners above the body; the degradation notes by
       round after Sources; the citation-integrity passes. A table of the
       block that does not come through them and the formatting whole is
       replaced by a list.
    4. report.md, report.pdf (ReportLab; a failure is an ``[r<k>] pdf:``
       line and a degradation note, and report.md is written again with
       it), evidence.json and metadata.json; then the report-preview gate.
    """
    from ..config import get_settings
    from .report_builder_helpers import (
        TLDR_LABEL, build_sidecar_metadata, build_tldr, degraded_run, info_lines, merge_reviewer_into_assessment,
        not_fact_checked, now_iso, render_degradation_notes, render_lecture_appendix, render_title_block,
        sidecar_to_json, unjudged_sections)
    from .synthesis_modes import get_mode

    rc = run_config.require(state)
    mode = get_mode(rc.length)
    rnd = _round(state)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    topic = re.sub(r"[^A-Za-z0-9_-]+", "_", state["user_request"])[:50] or "report"
    folder = get_settings().reports_root / f"{stamp}_{topic}_{rc.length}"
    folder.mkdir(parents=True, exist_ok=True)
    md_path, pdf_path, evidence_path = folder / "report.md", folder / "report.pdf", folder / "evidence.json"
    left = left_ids(state)
    fetched = [{} if i in left else f for i, f in enumerate(state.get("fetched") or [], start=1)]     # [n] is a place in it
    known = {i for i, f in enumerate(fetched, start=1) if f}
    pv = state.get("panel_verdict") or {}
    model_calls = state.get("model_calls") or []
    new_errors: list[str] = []

    # 1. the cuts
    sections = state.get("sections") or []
    analysis = state.get("analysis")
    mds = {s["title"]: s["md"] for s in sections}
    if analysis:            # its findings are the analyst's: insight replaces an "Analysis" section's
        mds[ANALYSIS_SECTION] = analysis["md"]
    reasons = (pv.get("judge_verdicts") or {}).get("flag_reasons") or {}
    flagged = {i: reasons.get(i) or "not supported by its sources" for i in pv.get("flagged_finding_ids") or []}
    brief = state.get("brief") or {}
    named = namer([*(brief.get("entities") or []), *(brief.get("options") or [])])
    findings, cut_mds, cut_rows, unlocated = quarantine.apply_cuts(state.get("findings") or [], mds, flagged,
                                                                   known, named)
    for title in cut_mds:
        cut_mds[title], dropped = quarantine.strip_unknown_ids(cut_mds[title], known)
        new_errors += [f'[r{rnd}] cite: dropped {"left-out" if i in left else "unknown"} source id [{i}] in section "{title}"'
                       for i in dropped]
    appendices = [quarantine.render_cut_appendix(cut_rows), quarantine.render_unlocated_appendix(unlocated)]
    content = state.get("content")
    if content:
        # the rejected claims and their near-duplicates; one cut only because it shares a sentence with them was supported
        rejected = [f for f in findings if f.get("id") in flagged]
        rejected += [f for f in findings if f.get("id") not in flagged and quarantine.twin(f, rejected, named)]
        content = {**content, "entries": [{**e, "status": "cut" if any(
            quarantine.twin({"claim": x["claim"], "source_ids": [x["source_id"]]}, rejected, named)
            for x in e["evidence"]) else "kept"} for e in content["entries"]]}
        if gone := sum(e["status"] == "cut" for e in content["entries"]):
            new_errors.append(f"[r{rnd}] format: left out {gone} {'entry' if gone == 1 else 'entries'} whose claim was cut from the text")
    glance, notes = draw(content, keep=lambda e: e["status"] == "kept")
    new_errors += [f"[r{rnd}] format: {n}" for n in notes]
    copied = (content or {}).get("samples") or []
    marks = {f"COPIED-CODE-{k}": s["code"] for k, s in enumerate(copied)}
    code = samples.draw([{**s, "code": mark} for s, mark in zip(copied, marks)])

    # 2. the TL;DR and the body
    tldr_md = None
    tldr = {"source": "omitted", "items": []}
    unjudged: list[str] = []
    if sections:
        def body(s: dict) -> str:       # a section titled "Analysis" composed before compose renamed it keeps its body
            return s["md"] if analysis and s["title"] == ANALYSIS_SECTION else cut_mds[s["title"]]
        kept_sections = [{**s, "md": body(s)} for s in sections if body(s).strip()]
        absent = [t for t in rc.compose.sections if t not in {s["title"] for s in kept_sections}]
        if absent and rc.length != "tldr":
            new_errors.append(f"[r{rnd}] format: no section of its own, for lack of evidence or text: {', '.join(absent)}")
        analysis_md = cut_mds[ANALYSIS_SECTION] if analysis else ""
        if analysis and analysis_md.strip() == ANALYSIS_LABEL:
            analysis_md = ""
            new_errors.append("analysis: every takeaway cut — section dropped")
        items, source = build_tldr(analysis=analysis, analysis_md=analysis_md, sections=kept_sections,
                                   findings=findings, named=named)
        items = [quarantine.strip_unknown_ids(i, known)[0] for i in items]
        tldr = {"source": source, "items": items}
        if rc.panel.enabled and rc.panel.grounding:     # with the judge off, nothing is due for judging
            parts = [(s["title"], s["md"]) for s in kept_sections]
            if analysis_md:
                parts.append((ANALYSIS_SECTION, analysis_md))
            unjudged = unjudged_sections(parts, findings, [*(state.get("errors") or []), *new_errors])
        if items:
            tldr_md = TLDR_LABEL + "\n\n" + "\n".join(f"- {i}" for i in items)
        else:
            new_errors.append(f"[r{rnd}] tldr: omitted — no kept takeaway or finding")
        worked, gone = calc.render_appendix(state.get("calculations") or [],
                                            {f["id"] for f in findings if f.get("status") == "kept" and f.get("id")})
        appendices.insert(0, worked)
        new_errors += [f"[r{rnd}] calc: dropped {label!r} — a figure it uses was cut" for label in gone]
        if rc.panel.precision_mode == "deterministic":
            appendices.append(precision.render_appendix(precision.scan(
                "\n\n".join([*(s["md"] for s in kept_sections), analysis_md]))))

        def assembled(glance: str) -> str:
            return assemble_draft(tldr=tldr_md, sections=kept_sections, analysis_md=analysis_md or None,
                                  appendices=appendices, fetched=fetched,
                                  flat=not (state.get("outline") or {}).get("sections"),
                                  tldr_heading="Executive TL;DR" if rc.length == "lecture" else "TL;DR", glance=glance, code=code)
    else:
        def assembled(glance: str) -> str:
            return "\n\n".join(x for x in [(state.get("draft_md") or "# (empty draft)").rstrip(), *appendices] if x)

    # 3. the title block, the banners, the integrity passes
    kept = [f for f in findings if f.get("status") == "kept"]
    validated = merge_reviewer_into_assessment(state.get("validated_assessment") or {}, state.get("review_verdict"))
    title_block = render_title_block(
        topic=state["user_request"], length=rc.length, length_label=mode.label, stamp=now_iso(),
        n_findings=len(kept), n_sources=len(known), revision_rounds=int(state.get("revision_rounds") or 0),
        validated_assessment=validated,
        info_lines=info_lines(state=state, rc=rc, panel=pv,
                              reroute_rate=summarize_calls(model_calls)["reroute_rate"]))
    unchecked = not_fact_checked(rc, pv, findings, unjudged)
    degraded_items = degraded_run(model_calls, [*(state.get("errors") or []), *new_errors], pv)
    banners = "".join(f"> ⚠ {b}\n\n" for b in (
        f"Not fact-checked — {unchecked}" if unchecked else None,
        f"Degraded run — {degraded_items}" if degraded_items else None) if b)
    head = title_block + grounding_banner(check_grounding(state)) + banners
    body = assembled(glance)
    text = _integrity(head + body, fetched)
    if sections and glance and not stands(glance, autoformat(text)):
        glance, notes = draw(content, keep=lambda e: e["status"] == "kept", table=False)
        new_errors += [f"[r{rnd}] format: {notes[0]}"]
        body = assembled(glance)
        text = _integrity(head + body, fetched)
    footer = f"\n\n---\n\n_Generated by Argus • {now_iso()} • mode: {mode.label}_\n"
    appendix = render_lecture_appendix(state.get("lecture_appendix") or {}, density_metrics={},
                                       total_chars=len(body)) if mode.include_appendix else ""

    def render() -> str:
        notes = render_degradation_notes([*(state.get("errors") or []), *new_errors], rnd)
        md = autoformat(text.rstrip() + ("\n\n" + notes if notes else "") + footer + appendix)
        return re.sub(r"(?m)^(```.*\n)(COPIED-CODE-\d)$", lambda m: m[1] + marks.get(m[2], m[2]), md)

    # 4. the files
    md_text = render()
    md_path.write_text(md_text, encoding="utf-8")
    try:
        # the human-readable topic (not the slug): PDF metadata only — the
        # body's own "# {topic}" line is the one visible title.
        pdf_problems = markdown_to_pdf(md_text, str(pdf_path), title=state["user_request"])
        pdf = str(pdf_path)
    except Exception as e:      # ReportLab has no fallback: recorded, and report.md still ships
        logger.warning("PDF render failed: %s", e, exc_info=True)
        pdf_problems, pdf = [f"{type(e).__name__}: {e}"], None
    if pdf_problems:
        new_errors += [f"[r{rnd}] pdf: {p}" for p in pdf_problems]
        md_path.write_text(render(), encoding="utf-8")

    errors = [*(state.get("errors") or []), *new_errors]
    spend = state.get("search_spend") or {}
    engines = summarize_calls(model_calls, errors, exa_usd=spend.get("exa_usd"))
    degraded = bool(degraded_items) or int(pv.get("judged") or 0) < int(pv.get("total") or 0) or bool(unjudged)
    write_evidence(evidence_path, state, findings=findings, errors=errors, degraded=degraded, tldr=tldr,
                   engines=engines, generated_at=now_iso(), content=content)
    meta = build_sidecar_metadata(
        topic=state["user_request"], thread_id=state.get("thread_id"), user_id=state.get("user_id"),
        length=rc.length, length_label=mode.label, stamp=stamp, n_findings=len(kept), n_sources=len(known),
        revision_rounds=int(state.get("revision_rounds") or 0), validated_assessment=validated,
        lecture_appendix=state.get("lecture_appendix"), model_calls=model_calls, engines=engines,
        run_config=run_config_dump(rc), evidence_path=str(evidence_path),
        degradations=[e for e in errors if DEGRADATION_LINE.match(e)], degraded=degraded,
        exa_usd=spend.get("exa_usd"))
    (folder / "metadata.json").write_text(sidecar_to_json(meta), encoding="utf-8")

    paths = {"folder": str(folder), "md": str(md_path), "pdf": pdf, "evidence": str(evidence_path)}
    result: dict[str, Any] = {
        "report_paths": paths,
        "findings": findings,
        "tldr_md": tldr_md,
        # a later pass may fill the place of an entry cut now
        **({"content": {**content, "entries": [{k: v for k, v in e.items() if k != "status"} for e in content["entries"]
                                               if e["status"] == "kept"]}} if content else {}),
        "hitl": {"pending": True, "kind": "report_preview", "ctx": {"paths": dict(paths)}},
        "messages": [{"role": "assistant",
                      "content": f"📝 Report ready ({mode.label}). Awaiting your sign-off."}],
    }
    if new_errors:
        result["errors"] = new_errors
    return result


# ---------------------------------------------------------------------------
# deliver + Phase 2 HITL "extend research" loop
# ---------------------------------------------------------------------------

MAX_EXTEND_ROUNDS = 2


MAX_REVISE_ROUNDS = 2
REVISE_NOTE = "USER REVISION REQUEST: "         # opens the revision note of a user's request
# ... and what it says when they only changed which sources count
SOURCES_NOTE = "the choice of sources changed. Write from the evidence notes shown here, and say nothing about the change."


def _will_extend(state: ArgusState) -> bool:
    """True when the user asked to extend and we're under the round cap."""
    return bool(state.get("extend_requested")) and \
        int(state.get("extend_rounds") or 0) < MAX_EXTEND_ROUNDS


def _will_revise(state: ArgusState) -> bool:
    """True when the user asked to revise at the preview gate and we're
    under the user-revise round cap (distinct from the reviewer's own
    reflexion budget)."""
    return bool(state.get("revision_requested")) and \
        int(state.get("revise_rounds") or 0) < MAX_REVISE_ROUNDS


def deliver_node(state: ArgusState) -> dict:
    """Records the paths; the Telegram bot layer does the actual send.

    If the user asked to extend or revise at the preview gate (and we're
    under the respective round cap), this is a no-op pass-through —
    ``route_after_deliver`` sends the run back through ``extend_prep`` or
    ``revise_prep`` instead of finalising.
    """
    if _will_extend(state):
        return {"messages": [{"role": "assistant",
                              "content": "↪️ Extending research…"}]}
    if _will_revise(state):
        return {"messages": [{"role": "assistant",
                              "content": "🔁 Revising report…"}]}
    paths = state.get("report_paths") or {}
    return {
        "hitl": {"pending": False},
        "messages": [{"role": "assistant", "content": (
            f"✅ Delivered. Folder: {paths.get('folder')}")}],
    }


def route_after_deliver(state: ArgusState) -> str:
    """Loop back to deepen research, revise the report, or end the run.

    Extend wins over revise if somehow both are set (deepening subsumes
    a re-synthesis)."""
    if _will_extend(state):
        return "extend"
    if _will_revise(state):
        return "revise"
    return "end"


def revise_prep_node(state: ArgusState) -> dict:
    """Prepare a user-requested revision pass (report-preview gate).

    Clears the request flag, bumps the user-revise counter, resets the
    round's counters (``revision_rounds``, ``compose_runs``) and the stale
    panel verdict, and marks every outline section changed, so ``compose``
    rewrites every section with the user's notes (``revision_notes``, which
    the bot appended before resuming; the writers read them newest first).

    A request that names the block under "At a glance" or its parts
    (``brief.asked_block``) or the code samples (``brief.asked_code``) goes
    through the content step first: ``asked`` in ``content`` holds it, and
    another format becomes the run's, as if chosen on the plan card. One about
    the code alone resets nothing: the text stands, and with it its verdict.

    A changed choice of sources (``choice.set_aside``) goes through the content
    and the outline step, too, which find what rests on it. Alone
    (``SOURCES_NOTE``) it rewrites only that; with words, every section.
    """
    rnd = int(state.get("revise_rounds") or 0) + 1
    chosen = set_aside(state)
    state = {**state, **chosen}
    asked = {
        **chosen,
        "revision_requested": False,
        "revise_rounds": rnd,
        "messages": [{"role": "assistant",
                      "content": f"🔁 Applying your revision (round {rnd})…"}],
    }
    out = {
        **asked,
        "revision_rounds": 0,   # a fresh panel budget for the revision round
        "compose_runs": 0,      # per-round counter (spec §2.4)
        "panel_verdict": None,  # no stale targeted rewrite
    }
    note = (state.get("revision_notes") or [""])[-1].removeprefix(REVISE_NOTE)
    words = note != SOURCES_NOTE
    outline = state.get("outline") or {}
    if outline.get("sections"):
        out["outline"] = {**outline, "changed_sections": [s["title"] for s in outline["sections"]],
                          **({"rewrite": True} if chosen and words else {})}
    content = state.get("content")
    want, (code, alone) = (asked_block(note, (content or {}).get("block")), asked_code(note)) if words else (None, (None, False))
    if want is None and code is None:
        return out
    rc = run_config.require(state)
    if want == "plain":
        rest = {**content, "block": None, "entries": [], "rejected": [], "gaps": []}
        out["content"] = {**rest, "asked": note} if code is not None else rest if content.get("samples") or chosen else None
    elif PLAN in rc.engines.roles:
        out["content"] = {**(content or {}), "asked": note}
        if want is None and alone and not chosen:
            return {**asked, "content": out["content"]}
    else:                                           # a run whose engines snapshot predates the step
        out["errors"] = [f"[r{_round(state)}] format: skipped — this run's engines snapshot has no {PLAN} binding"]
        return out
    if want:
        criteria = rc.compose.criteria if TEMPLATES.get(want, {}).get("block") in ("table", "scorecard") else []
        applied = {k: v for k, v in rc.overrides_applied.items() if k != "compose.criteria" or criteria}
        out["run_config"] = rc.model_copy(update={
            "compose": rc.compose.model_copy(update={"format": want, "criteria": criteria}),
            "overrides_applied": {**applied, "compose.format": want}}).model_dump()
    return out


def route_after_revise_prep(state: ArgusState) -> str:
    content = state.get("content") or {}
    return "content" if content.get("asked") or content.get(RECHOSEN) else "compose"


def extend_prep_node(state: ArgusState) -> dict:
    """Prepare a user-requested Extend pass (report-preview gate or a
    plain /continue): clear the flag, bump ``extend_rounds``, reset the
    round's counters (``revision_rounds``, ``compose_runs``) and the stale
    panel verdict — counters and flags only, like ``revise_prep``. v4:
    ``research_node`` runs the Extend pass itself (a fresh allowance,
    ``research.extend_querygen``, the widened search wave), so no search
    happens here; the run rejoins at ``research`` without re-triggering the
    plan gate. A changed choice of sources is applied, as in ``revise_prep``.

    ``append_only``: /continue after /append ingests EXACTLY the user's
    appended sources (already merged into ``state["sources"]`` by the
    bot before the resume) without running fresh searches.
    """
    rnd = int(state.get("extend_rounds") or 0) + 1
    base = {
        **set_aside(state),
        "extend_requested": False,
        "extend_rounds": rnd,
        "revision_rounds": 0,
        "compose_runs": 0,
        "panel_verdict": None,
    }
    if state.get("append_only"):
        # NB: append_only stays True — research_node consumes it (it
        # must see the flag to skip fresh search waves) and clears it.
        srcs = state.get("sources") or []
        return {
            **base,
            "sources": srcs,
            "messages": [{"role": "assistant",
                          "content": (f"➕ Continuing with appended sources "
                                      f"only (round {rnd}) — "
                                      f"{len(srcs)} total.")}],
        }
    return {
        **base,
        "messages": [{"role": "assistant",
                      "content": f"🔎 Extending research (round {rnd})…"}],
    }


# ---------------------------------------------------------------------------
# quick_answer
# ---------------------------------------------------------------------------

QUICK_SYSTEM = ("You are Argus, a research assistant. Answer the user's question "
                "concisely and accurately. If you don't know, say so. No fake citations. "
                "Write formulas in LaTeX: $…$ inside a sentence, $$…$$ on a line of its own.")


def quick_answer_node(state: ArgusState) -> dict:
    """Cheap single-shot answer (``quick.answer``, ``raise``): grounded in the
    model's training only (no fabrication guarantees)."""
    rc = run_config.require(state)
    res = llm.complete("quick.answer", [SystemMessage(content=QUICK_SYSTEM),
                                        HumanMessage(content=state["user_request"][:4000])],
                       engines=rc.engines, temperature=0.3, max_tokens=600)
    answer = autoformat(res.text)
    return {
        "quick_answer": answer,
        "model_calls": [r.model_dump() for r in res.records],
        "messages": [{"role": "assistant", "content": answer}],
    }


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

# Robust JSON parsing lives in jsonx.py (v3); legacy names kept for
# existing imports/tests.
from .jsonx import (  # noqa: E402
    parse_json_obj as _parse_json_obj,
    repair_json as _repair_json,
    salvage_findings as _salvage_findings,
)


def _ts() -> str:
    return datetime.now().astimezone().isoformat()

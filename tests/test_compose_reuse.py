"""v4 WP-C — compose (spec §3 WP-C): allocation-only notes, the reuse rule,
``compose_runs``, the skipped-writer merge (R11), the dedupe pass, the
revision-notes order, the flat body and the extractor's verbatim sentence.

A section writer sees only its allocated notes (``note_ids``) plus the
pinned ones, filtered by ``writer_min_relevance`` and ``quote_verified is
not False``, within 24 000 chars (the rest recorded). Compose rewrites only
``panel_verdict.revise_sections`` (a panel rewrite) or
``outline.changed_sections`` (fresh, gap wave, extend, user revise) — new
sections always; the rest keep md, ``note_ids`` and findings (re-ided), and
one citing ``[n]`` without findings is extracted again. A pre-v4 outline is
allocated first. A first write that is skipped merges into its neighbour (the
previous section, else the next: sub-questions, notes, focus), written once
more, and the merge sticks for the round; a skipped re-write keeps the
previous version; every section skipped raises. A section titled "Analysis"
is renamed "Evidence analysis" (the title is the analyst's); a section the
dedupe pass empties merges into its neighbour in the outline; footnote
definitions in writer output are removed (a ``cite:`` line).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from langgraph.runtime import Runtime

from argus import config as config_mod
from argus import llm
from argus.engines.llm_openai import DriverError
from argus.graph import nodes as nodes_mod
from argus.graph.compose import (EXTRACT_SYSTEM, FLAT_SYSTEM, OUTLINE_SYSTEM, SECTION_SYSTEM, TLDR_SYSTEM, _body,
                                 compose_node, extract_findings, render_notes)
from argus.graph.glance import shown
from argus.graph.insight import ANALYST_SYSTEM
from argus.graph.nodes import revise_prep_node
from argus.graph.report_builder_helpers import render_degradation_notes
from argus.graph.run_config import RunConfig
from helpers import fake_llm, make_run_config

WORDS = {1: "graphs pause at interrupts", 2: "checkpoints persist the state", 3: "resume takes a command",
         4: "the user clip mentions approvals", 5: "weak evidence", 6: "subgraphs restart from the top"}
FETCHED = [{"url": f"https://s{i}.example/p", "title": f"S{i}"} for i in range(1, 7)]
FETCHED[3] = {"url": "file:///V/clip.txt", "title": "My clip", "pinned": True}


def _note(i, subqs, relevance=4, claims=None):
    return {"source_id": i, "source_url": FETCHED[i - 1]["url"], "title": FETCHED[i - 1]["title"],
            "sub_qs": subqs, "relevance": relevance, "stance": "supports",
            "claims": claims or [{"text": f"fact {i}", "quote": f"quote {i}", "confidence": "high",
                                  "quote_verified": True}]}


NOTES = [_note(1, [0]),
         _note(2, [0], claims=[{"text": "fact 2", "quote": "q2", "confidence": "high", "quote_verified": True},
                               {"text": "BAD CLAIM 2", "quote": "nope", "confidence": "high",
                                "quote_verified": False}]),
         _note(3, [1]), _note(4, [], relevance=1), _note(5, [0], relevance=1), _note(6, [2])]
BRIEF = {"sub_questions": [{"q": "A?", "kind": "web"}, {"q": "B?", "kind": "web"}, {"q": "C?", "kind": "web"}],
         "summary": "s"}
OUTLINE = {"sections": [{"title": "A", "focus": "", "sub_qs": [0], "note_ids": [1, 2, 5]},
                        {"title": "B", "focus": "", "sub_qs": [1], "note_ids": [3]},
                        {"title": "C", "focus": "", "sub_qs": [2], "note_ids": [6]}],
           "changed_sections": ["A", "B", "C"]}


def _sentence(i: int) -> str:
    return f"{WORDS[i].capitalize()} [{i}]."


PRIOR_SECTIONS = [{"title": "A", "md": f"{_sentence(1)} {_sentence(2)}", "note_ids": [1, 2, 5]},
                  {"title": "B", "md": _sentence(3), "note_ids": [3]},
                  {"title": "C", "md": _sentence(6), "note_ids": [6]}]


def _finding(fid, section, i, status="kept"):
    return {"id": fid, "claim": WORDS[i].capitalize(), "citation_urls": [FETCHED[i - 1]["url"]],
            "confidence": "high", "section": section, "source_ids": [i], "sentence": _sentence(i), "status": status}


PRIOR_FINDINGS = [_finding("f0", "A", 1), _finding("f1", "A", 2, "cut"), _finding("f2", "B", 3),
                  _finding("f3", "C", 6), _finding("f4", "Analysis", 1)]


def _state(**over) -> dict:
    state = {"thread_id": "tg:1:abcd1234", "user_request": "A, B and C", "length": "medium",
             "run_config": make_run_config("medium"), "brief": BRIEF, "evidence": NOTES, "fetched": FETCHED,
             "outline": OUTLINE, "coverage": {"0": 2, "1": 1, "2": 1}, "model_calls": [], "errors": []}
    state.update(over)
    return state


def _later(**over) -> dict:
    """A state after a first compose: its sections, findings and compose_runs."""
    return _state(**{"sections": PRIOR_SECTIONS, "findings": PRIOR_FINDINGS, "compose_runs": 1,
                     "outline": {**OUTLINE, "changed_sections": []}, **over})


def _llm(monkeypatch, *, fail=lambda title, human: False, write=None, extract=None):
    def reply(system, human):
        if system.startswith(SECTION_SYSTEM):
            title = re.search(r"^Section: (.+)$", human, re.M).group(1)
            if fail(title, human):
                raise DriverError("provider fake: boom")
            if write and title in write:                                # a list: one reply per call
                return write[title].pop(0) if isinstance(write[title], list) else write[title]
            return " ".join(_sentence(int(i)) for i in re.findall(r"^\[(\d+)\] ", human, re.M))
        if system == EXTRACT_SYSTEM:
            title = re.match(r"Section: (.+)", human).group(1)
            if extract and title in extract:
                return extract[title]
            md = human.split("\n\n", 1)[1].rsplit("\n\nReturn the findings JSON.", 1)[0]
            return json.dumps({"findings": [
                {"claim": re.sub(r"\s*\[\d+\]", "", s).rstrip("."), "sentence": s,
                 "source_ids": [int(x) for x in re.findall(r"\[(\d+)\]", s)], "confidence": "high"}
                for s in re.split(r"(?<=\.)\s+", md) if s.strip()]})
        raise AssertionError(f"unexpected system prompt {system[:40]!r}")
    return fake_llm(monkeypatch, reply)


def _writes(seen) -> list[tuple[str, str]]:
    return [(re.search(r"^Section: (.+)$", m[1], re.M).group(1), m[1]) for m in seen
            if m[0].startswith(SECTION_SYSTEM)]


# ---------------------------------------------------------------------------
# Allocation-only notes
# ---------------------------------------------------------------------------

def test_each_writer_sees_only_its_allocated_notes_and_the_pinned_one(monkeypatch):
    seen = _llm(monkeypatch)
    compose_node(_state())
    prompts = dict(_writes(seen))
    ids = {t: sorted(int(i) for i in re.findall(r"^\[(\d+)\] ", p, re.M)) for t, p in prompts.items()}
    assert ids == {"A": [1, 2, 4], "B": [3, 4], "C": [4, 6]}, "5 is below writer_min_relevance; 4 is pinned"
    assert "fact 2" in prompts["A"] and "BAD CLAIM 2" not in prompts["A"], "a failed quote never reaches a writer"


def test_render_notes_puts_pinned_notes_first():
    block = render_notes(NOTES, [1, 2], pinned=frozenset({4}))
    assert block.index("[4] ") < block.index("[1] ") and "[3] " not in block


def test_a_formula_that_is_its_own_quote_is_printed_once():
    elbo, sample = r"$\log p(x) \geq \mathcal{L}(x)$", r"$z = \mu + \sigma \odot \epsilon$"
    block = render_notes([_note(1, [0], claims=[{"text": f"The bound: {elbo}", "quote": elbo, "quote_verified": True},
                                                {"text": f"The sample: {sample}", "quote": "z = µ + σ ⊙ ε", "quote_verified": True}])], [1])
    assert block.count(elbo) == 1 and block.count("quote:") == 1 and 'quote: "z = µ + σ ⊙ ε"' in block


def _big(i: int, relevance: int) -> dict:
    """A note whose block is ~7 000 chars: three fit the 24 000-char writer budget, four do not."""
    return _note(i, [0], relevance=relevance,
                 claims=[{"text": f"claim {i} " + "x" * 7000, "confidence": "high", "quote_verified": True}])


BIG = [_big(1, 3), _big(2, 5), _big(3, 4), _big(4, 1), _big(6, 3)]          # 4 is the pinned local clip


def test_render_notes_keeps_24000_chars_dropping_the_lowest_relevance_first():
    block = render_notes(BIG, [1, 2, 3, 6])
    assert [int(i) for i in re.findall(r"^\[(\d+)\] ", block, re.M)] == [4, 2, 3], (
        "the pinned note first, then by relevance — no longer the silent 7 000-char cap")


def test_formulas_cost_no_note_its_place_in_the_writer_budget(monkeypatch):
    """Every source of a mathematical topic has the same few formulas: they must not cost another source its place."""
    bound = "$" + r"\mathcal{L}(x) + " * 150 + "0$"             # ~2 500 chars: beside three notes there is room for two of them
    others = [{"text": t, "quote_verified": True} for t in ("A run costs 20 US$", r"The level was $\alpha = 0.1$")]
    notes = [{**n, "claims": [*n["claims"], *others, {"text": f"The bound: {bound}", "quote": bound, "quote_verified": True}]}
             for n in (_big(2, 5), _big(3, 4), _big(6, 3), _big(1, 3))]
    seen = _llm(monkeypatch)
    outline = {"sections": [{"title": "A", "sub_qs": [0, 1, 2], "note_ids": [1, 2, 3, 6]}], "changed_sections": ["A"]}
    out = compose_node(_state(evidence=notes[:3], outline=outline))
    (_, prompt), = _writes(seen)
    blocks = {int(b.split("]")[0]): b for b in re.split(r"^\[(?=\d+\] )", prompt, flags=re.M)[1:]}
    assert {i: bound in b for i, b in blocks.items()} == {2: True, 3: True, 6: False}, "the least relevant one's first"
    assert all(c["text"] in blocks[6] for c in others), "a claim that ends in a price or a value stays"
    assert '[r1] compose: section "A" — the formulas of notes [6] over the writer budget' in out["errors"]
    seen.clear()
    out = compose_node(_state(evidence=notes, outline=outline))
    (_, prompt), = _writes(seen)
    assert re.findall(r"^\[(\d+)\] ", prompt, re.M) == ["2", "3", "6"] and prompt.count(bound) == 2
    assert '[r1] compose: section "A" — notes [1], the formulas of notes [6] over the writer budget' in out["errors"]


def test_notes_over_the_writer_budget_are_recorded(monkeypatch):
    seen = _llm(monkeypatch)
    outline = {"sections": [{"title": "A", "sub_qs": [0, 1, 2], "note_ids": [1, 2, 3, 6]}], "changed_sections": ["A"]}
    out = compose_node(_state(evidence=BIG, outline=outline))
    (_, prompt), = _writes(seen)
    assert sorted(int(i) for i in re.findall(r"^\[(\d+)\] ", prompt, re.M)) == [2, 3, 4]
    assert '[r1] compose: section "A" — notes [1, 6] over the writer budget' in out["errors"]


# ---------------------------------------------------------------------------
# The reuse rule and compose_runs
# ---------------------------------------------------------------------------

def test_a_panel_rewrite_rewrites_only_the_revise_sections(monkeypatch):
    seen = _llm(monkeypatch)
    out = compose_node(_later(panel_verdict={"next": "compose", "revise_sections": ["B"],
                                             "notes": ["B: quote the evidence"]}))
    writes = _writes(seen)
    assert [t for t, _ in writes] == ["B"] and "- B: quote the evidence" in writes[0][1]
    assert out["compose_runs"] == 2
    secs = {s["title"]: s for s in out["sections"]}
    assert secs["A"] == PRIOR_SECTIONS[0] and secs["C"] == PRIOR_SECTIONS[2], "reused: md and note_ids"
    assert [(f["id"], f["section"], f["claim"], f["status"]) for f in out["findings"]] == [
        ("f0", "A", "Graphs pause at interrupts", "kept"), ("f1", "A", "Checkpoints persist the state", "kept"),
        ("f2", "B", "The user clip mentions approvals", "kept"), ("f3", "B", "Resume takes a command", "kept"),
        ("f4", "C", "Subgraphs restart from the top", "kept")], (
        "reused findings keep their text, reset to kept; B's rewrite renders the pinned note first")
    extracted = [m[1] for m in seen if m[0] == EXTRACT_SYSTEM]
    assert len(extracted) == 1 and extracted[0].startswith("Section: B")


def test_the_changed_sections_are_rewritten_after_a_gap_wave_or_an_extend(monkeypatch):
    seen = _llm(monkeypatch)
    state = _later(panel_verdict={"next": "research", "revise_sections": ["B"]},
                   outline={**OUTLINE, "changed_sections": ["C"]})
    compose_node(state)
    assert [t for t, _ in _writes(seen)] == ["C"]


def test_a_new_section_is_always_written(monkeypatch):
    seen = _llm(monkeypatch)
    outline = {"sections": [*OUTLINE["sections"], {"title": "D", "sub_qs": [2], "note_ids": [6]}],
               "changed_sections": []}
    out = compose_node(_later(outline=outline))
    assert [t for t, _ in _writes(seen)] == ["D"]
    assert [s["title"] for s in out["sections"]] == ["A", "B", "C", "D"]


def test_a_user_revise_rewrites_every_section_with_the_newest_note_first(monkeypatch):
    seen = _llm(monkeypatch)
    state = _later(revision_notes=["first ask", "second ask"], panel_verdict={"next": "report_builder"})
    state = {**state, **revise_prep_node(state)}
    assert state["outline"]["changed_sections"] == ["A", "B", "C"] and state["compose_runs"] == 0
    out = compose_node(state)
    writes = _writes(seen)
    assert sorted(t for t, _ in writes) == ["A", "B", "C"]
    assert all("REVISION NOTES (must address):\n- second ask\n- first ask\n" in p for _, p in writes)
    assert out["compose_runs"] == 1


LEGACY_OUTLINE = {"sections": [{"title": t, "focus": "", "sub_qs": [k]} for k, t in enumerate("ABC")]}
LEGACY_SECTIONS = [{"title": "A", "md": _sentence(1)}, {"title": "B", "md": _sentence(3)},
                   {"title": "C", "md": _sentence(6)}]


def test_a_revise_on_a_pre_v4_checkpoint_allocates_the_notes_first(monkeypatch):
    seen = _llm(monkeypatch)
    state = _state(outline=LEGACY_OUTLINE, sections=LEGACY_SECTIONS, findings=[], compose_runs=1,
                   revision_notes=["make it shorter"], panel_verdict={"next": "report_builder"})
    state = {**state, **revise_prep_node(state)}
    out = compose_node(state)
    ids = {t: sorted(int(i) for i in re.findall(r"^\[(\d+)\] ", p, re.M)) for t, p in _writes(seen)}
    assert ids == {"A": [1, 2, 4], "B": [3, 4], "C": [4, 6]}, "every writer gets its sub-questions' notes"
    assert [s["note_ids"] for s in out["sections"]] == [[1, 2, 4], [3], [6]]
    assert [s["note_ids"] for s in out["outline"]["sections"]] == [[1, 2, 4], [3], [6]]


def test_a_reused_section_citing_sources_without_findings_is_re_extracted(monkeypatch):
    seen = _llm(monkeypatch)
    out = compose_node(_later(findings=[f for f in PRIOR_FINDINGS if f["section"] != "B"],
                              panel_verdict={"next": "compose", "revise_sections": ["C"], "notes": []}))
    assert sorted(m[1].split("\n", 1)[0] for m in seen if m[0] == EXTRACT_SYSTEM) == ["Section: B", "Section: C"]
    assert [t for t, _ in _writes(seen)] == ["C"]
    assert next(s for s in out["sections"] if s["title"] == "B") == PRIOR_SECTIONS[1], "reused, byte-identical"
    assert [f["claim"] for f in out["findings"] if f["section"] == "B"] == ["Resume takes a command"]


def _report_md(monkeypatch, tmp_path, state) -> tuple[str, dict]:
    monkeypatch.setattr(config_mod, "get_settings", lambda: SimpleNamespace(reports_root=tmp_path))
    monkeypatch.setattr(nodes_mod, "markdown_to_pdf", lambda *a, **k: None)
    out = nodes_mod.report_builder_node(state)
    folder = Path(out["report_paths"]["folder"])
    return (folder / "report.md").read_text(encoding="utf-8"), json.loads(
        (folder / "metadata.json").read_text(encoding="utf-8"))


def _judged(state: dict, out: dict) -> dict:
    """``out`` applied to ``state`` as the graph would, every finding judged and passed."""
    n = len(out["findings"])
    return {**state, **out, "errors": state["errors"] + out["errors"],
            "model_calls": state["model_calls"] + out["model_calls"],
            "panel_verdict": {"verdict": "pass", "judged": n, "total": n, "flagged_finding_ids": []}}


def test_a_skipped_extraction_is_named_in_the_banner_until_a_later_compose_re_extracts_it(monkeypatch, tmp_path):
    _llm(monkeypatch, extract={"B": "no json at all"})
    first = _judged(_state(), compose_node(_state()))
    assert not [f for f in first["findings"] if f["section"] == "B"]
    md, meta = _report_md(monkeypatch, tmp_path, first)
    assert '> ⚠ Not fact-checked — section "B" was not fact-checked (unparseable)' in md
    assert meta["degraded"] is True

    _llm(monkeypatch)
    later = compose_node({**first, "panel_verdict": {"next": "compose", "revise_sections": ["C"], "notes": []}})
    b = next(s for s in later["sections"] if s["title"] == "B")
    assert b == next(s for s in first["sections"] if s["title"] == "B"), "reused, byte-identical"
    assert [f["claim"] for f in later["findings"] if f["section"] == "B"] == [
        "The user clip mentions approvals", "Resume takes a command"]
    md, meta = _report_md(monkeypatch, tmp_path / "later", _judged(first, later))
    assert "⚠ Not fact-checked" not in md and "⚠ Degraded run" not in md and meta["degraded"] is False


def test_revision_notes_are_the_users_then_the_panels_capped_at_eight(monkeypatch):
    seen = _llm(monkeypatch)
    compose_node(_later(revision_notes=["u1", "u2"],
                        panel_verdict={"next": "compose", "revise_sections": ["A"],
                                       "notes": [f"p{i}" for i in range(1, 10)]}))
    (_, prompt), = _writes(seen)
    notes = prompt.split("REVISION NOTES (must address):\n", 1)[1].split("\n\n", 1)[0].splitlines()
    assert notes == ["- u2", "- u1", "- p1", "- p2", "- p3", "- p4", "- p5", "- p6"]


# ---------------------------------------------------------------------------
# Skipped writers (R11 merge) and the ALL_SKIPPED_RAISES rule
# ---------------------------------------------------------------------------

def test_a_skipped_first_write_merges_its_notes_into_the_previous_section(monkeypatch):
    seen = _llm(monkeypatch, fail=lambda title, human: title == "B")
    out = compose_node(_state())
    assert [s["title"] for s in out["sections"]] == ["A", "C"]
    a = next(s for s in out["sections"] if s["title"] == "A")
    assert a["note_ids"] == [1, 2, 5, 3] and "[3]" in a["md"], "A was written once more, with B's notes"
    assert [t for t, _ in _writes(seen)].count("A") == 2
    assert any(e.startswith("[r1] skip: compose.section B (role compose.section: every engine failed")
               for e in out["errors"])


def test_a_skipped_first_section_merges_into_the_next(monkeypatch):
    _llm(monkeypatch, fail=lambda title, human: title == "A")
    out = compose_node(_state())
    assert [s["title"] for s in out["sections"]] == ["B", "C"]
    assert out["sections"][0]["note_ids"] == [3, 1, 2, 5]


def test_when_the_merged_rewrite_is_skipped_too_the_neighbour_keeps_its_first_version(monkeypatch):
    _llm(monkeypatch, fail=lambda title, human: title == "B" or (title == "A" and "\n[3] " in human))
    out = compose_node(_state())
    a = out["sections"][0]
    assert [s["title"] for s in out["sections"]] == ["A", "C"]
    assert a["note_ids"] == [1, 2, 5] and "[3]" not in a["md"]
    assert '[r1] compose: section "B" dropped — notes 3 not written (its merge into "A" was skipped)' in out["errors"]
    assert sum(e.startswith("[r1] skip: compose.section ") for e in out["errors"]) == 2


def _subqs(prompt: str) -> list[str]:
    return re.search(r"Sub-questions to answer here:\n(.*?)\nTarget", prompt, re.S).group(1).splitlines()


def test_the_merged_rewrite_carries_the_skipped_sections_sub_questions_and_focus(monkeypatch):
    outline = {"sections": [{**s, "focus": f"focus {s['title']}"} for s in OUTLINE["sections"]],
               "changed_sections": ["A", "B", "C"]}
    seen = _llm(monkeypatch, fail=lambda title, human: title == "B")
    out = compose_node(_state(outline=outline))
    merged = [p for t, p in _writes(seen) if t == "A"][-1]
    assert _subqs(merged) == ["- A?", "- B?"] and "Focus: focus A; focus B\n" in merged
    assert out["outline"] == {"sections": [
        {"title": "A", "focus": "focus A; focus B", "sub_qs": [0, 1], "note_ids": [1, 2, 5, 3]},
        {"title": "C", "focus": "focus C", "sub_qs": [2], "note_ids": [6]}], "changed_sections": ["A", "C"]}, (
        "the merge sticks: B is merged into A and removed from the outline")


def _next(state: dict, out: dict, **over) -> dict:
    """The state a later compose of the round sees: this compose's output applied."""
    return {**state, **{k: out[k] for k in ("sections", "findings", "compose_runs", "outline") if k in out},
            **over}


@pytest.mark.parametrize("later", ["a panel rewrite of C", "a gap wave changing only C"])
@pytest.mark.parametrize("skipped", ["A", "B"])
def test_the_merge_sticks_for_the_round(monkeypatch, skipped, later):
    fail = {skipped}
    seen = _llm(monkeypatch, fail=lambda title, human: title in fail)
    first = compose_node(_state())
    fail.clear()
    seen.clear()
    if later == "a panel rewrite of C":
        over = {"panel_verdict": {"next": "compose", "revise_sections": ["C"], "notes": []}}
    else:                                   # the extend-mode outline: only C's notes changed
        over = {"panel_verdict": {"next": "research"},
                "outline": {**first.get("outline", OUTLINE), "changed_sections": ["C"]}}
    out = compose_node(_next(_state(), first, **over))
    assert [t for t, _ in _writes(seen)] == ["C"], "the merged-away section is not written again"
    assert skipped not in [s["title"] for s in out["sections"]]
    for i in (1, 2, 3):
        assert out["draft_md"].count(_sentence(i)) == 1, f"note {i}'s sentence once"


def test_every_section_skipped_raises(monkeypatch):
    _llm(monkeypatch, fail=lambda title, human: True)
    with pytest.raises(llm.EngineError, match="every section"):
        compose_node(_state())


def test_a_skipped_rewrite_keeps_the_previous_version(monkeypatch):
    _llm(monkeypatch, fail=lambda title, human: title == "B")
    out = compose_node(_later(panel_verdict={"next": "compose", "revise_sections": ["B"], "notes": []}))
    assert out["sections"] == PRIOR_SECTIONS
    assert [f["claim"] for f in out["findings"] if f["section"] == "B"] == ["Resume takes a command"]


def test_an_empty_reply_is_a_skipped_write(monkeypatch):
    _llm(monkeypatch, write={"C": "  short "})
    out = compose_node(_state())
    assert [s["title"] for s in out["sections"]] == ["A", "B"]
    assert "[r1] skip: compose.section C (empty reply)" in out["errors"]


# ---------------------------------------------------------------------------
# The dedupe pass
# ---------------------------------------------------------------------------

def test_dedupe_cuts_a_later_near_duplicate_in_a_rewritten_section(monkeypatch):
    _llm(monkeypatch, write={"B": "Graphs pause at interrupts here [1]. Resume takes a command [3]."})
    out = compose_node(_later(panel_verdict={"next": "compose", "revise_sections": ["B"], "notes": []}))
    secs = {s["title"]: s for s in out["sections"]}
    assert secs["B"]["md"] == "Resume takes a command [3]."
    assert secs["A"] == PRIOR_SECTIONS[0], "the first occurrence wins; a reused section stays byte-identical"
    assert [f["claim"] for f in out["findings"] if f["section"] == "B"] == ["Resume takes a command"]


def test_dedupe_keeps_a_duplicate_whose_sentence_backs_another_finding(monkeypatch):
    md = "Graphs pause at interrupts and resume takes a command [1][3]."
    extract = json.dumps({"findings": [
        {"claim": "Graphs pause at interrupts", "sentence": md, "source_ids": [1]},
        {"claim": "Resume takes a command from the user", "sentence": md, "source_ids": [3]}]})
    _llm(monkeypatch, write={"B": md}, extract={"B": extract})
    out = compose_node(_later(panel_verdict={"next": "compose", "revise_sections": ["B"], "notes": []}))
    assert next(s for s in out["sections"] if s["title"] == "B")["md"] == md
    assert len([f for f in out["findings"] if f["section"] == "B"]) == 2


def test_dedupe_drops_a_rewritten_section_it_empties(monkeypatch):
    _llm(monkeypatch, write={"B": "Graphs pause at interrupts here [1]. Checkpoints persist the state here [2]."})
    out = compose_node(_later(panel_verdict={"next": "compose", "revise_sections": ["B"], "notes": []}))
    assert [s["title"] for s in out["sections"]] == ["A", "C"] and "## B" not in out["draft_md"]
    assert ('[r1] compose: section "B" dropped — the dedupe pass cut every sentence (each repeats an earlier '
            'section)') in out["errors"]


def test_dedupe_keeps_a_near_duplicate_citing_other_sources(monkeypatch):
    md = "Graphs pause at interrupts here [3]. Resume takes a command [3]."
    _llm(monkeypatch, write={"B": md})
    out = compose_node(_later(panel_verdict={"next": "compose", "revise_sections": ["B"], "notes": []}))
    assert next(s for s in out["sections"] if s["title"] == "B")["md"] == md, (
        "[3] is not within the earlier finding's [1]: a different source, not a duplicate")


def test_dedupe_keeps_the_same_claim_about_another_named_thing(monkeypatch):
    md = "Crews pause at interrupts [1]. Resume takes a command [3]."
    revise = {"next": "compose", "revise_sections": ["B"], "notes": []}

    def section_b(**brief):
        _llm(monkeypatch, write={"B": md})
        state = _later(panel_verdict=revise)
        out = compose_node({**state, "brief": {**state["brief"], **brief}})
        return next(s for s in out["sections"] if s["title"] == "B")["md"]

    assert section_b() == "Resume takes a command [3].", "near enough to 'Graphs pause at interrupts' for the ratio"
    assert section_b(entities=["graphs", "crews"]) == md
    assert section_b(options=["Graphs", "Crews"]) == md, "things that are compared need not be proper names"


def test_dedupe_can_be_switched_off(monkeypatch):
    _llm(monkeypatch, write={"B": "Graphs pause at interrupts here [1]. Resume takes a command [3]."})
    out = compose_node(_later(run_config=make_run_config("medium", **{"compose.dedupe_pass": False}),
                              panel_verdict={"next": "compose", "revise_sections": ["B"], "notes": []}))
    assert len([f for f in out["findings"] if f["section"] == "B"]) == 2


# ---------------------------------------------------------------------------
# The extractor
# ---------------------------------------------------------------------------

def test_the_extractor_returns_the_verbatim_sentence_and_its_ids(monkeypatch):
    reply = json.dumps({"findings": [
        {"claim": "Rates rose", "sentence": "Rates rose sharply 【2】.", "source_ids": [5], "confidence": "high"},
        {"claim": "Ghost", "sentence": "Ghost fact [9].", "source_ids": [9]},
        {"claim": "No ids", "sentence": "No citation here.", "source_ids": []},
        {"claim": "Model ids only", "sentence": "", "source_ids": [1, "x", 1]},
        "not a finding"]})
    fake_llm(monkeypatch, lambda system, human: reply)
    rc = RunConfig.model_validate(make_run_config("medium"))
    findings, calls, errors = extract_findings("A", "Rates rose sharply [2].", FETCHED, engines=rc.engines, rnd=2)
    assert findings == [
        {"claim": "Rates rose", "citation_urls": [FETCHED[1]["url"]], "confidence": "high", "section": "A",
         "source_ids": [2], "sentence": "Rates rose sharply [2].", "status": "kept"},
        {"claim": "Ghost", "citation_urls": [], "confidence": "medium", "section": "A", "source_ids": [9],
         "sentence": "Ghost fact [9].", "status": "kept"},
        {"claim": "Model ids only", "citation_urls": [FETCHED[0]["url"]], "confidence": "medium", "section": "A",
         "source_ids": [1], "sentence": "", "status": "kept"}]
    assert [c["role"] for c in calls] == ["compose.findings_extract"] and errors == []


def test_the_extractor_intersects_the_models_ids_with_the_sentences(monkeypatch):
    reply = json.dumps({"findings": [
        {"claim": "X holds", "sentence": "X holds [1], and Y holds [2].", "source_ids": [1]},
        {"claim": "Y holds", "sentence": "X holds [1], and Y holds [2].", "source_ids": [2, 7]}]})
    fake_llm(monkeypatch, lambda system, human: reply)
    rc = RunConfig.model_validate(make_run_config("medium"))
    findings, _, _ = extract_findings("A", "X holds [1], and Y holds [2].", FETCHED, engines=rc.engines, rnd=1)
    assert [f["source_ids"] for f in findings] == [[1], [2]]


def test_a_skipped_extraction_is_declared(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: (_ for _ in ()).throw(DriverError("provider fake: boom")))
    rc = RunConfig.model_validate(make_run_config("medium"))
    findings, calls, errors = extract_findings("Analysis", "x [1].", FETCHED, engines=rc.engines, rnd=3)
    assert findings == [] and [c["ok"] for c in calls] == [False]
    assert errors == ["[r3] skip: compose.findings_extract Analysis (role compose.findings_extract: every engine "
                      "failed after 1 attempt (last: DriverError: provider fake: boom))"]


def test_every_extraction_skipped_raises(monkeypatch):
    _llm(monkeypatch, extract={t: "no json at all" for t in "ABC"})
    with pytest.raises(llm.EngineError, match="extraction"):
        compose_node(_state())


def test_writer_markers_are_normalised_before_extraction(monkeypatch):
    seen = _llm(monkeypatch, write={"A": "Graphs pause at interrupts 【1】. Checkpoints persist [2, 1]."})
    out = compose_node(_state())
    a = next(s for s in out["sections"] if s["title"] == "A")
    assert a["md"] == "Graphs pause at interrupts [1]. Checkpoints persist [2][1]."
    assert "【" not in next(m[1] for m in seen if m[0] == EXTRACT_SYSTEM and m[1].startswith("Section: A"))


# ---------------------------------------------------------------------------
# The flat body, no evidence, events
# ---------------------------------------------------------------------------

def test_the_flat_writer_writes_a_body_without_tldr_or_key_findings(monkeypatch):
    assert "TL;DR" not in FLAT_SYSTEM and "Key Findings" not in FLAT_SYSTEM
    seen = fake_llm(monkeypatch, lambda system, human: (
        "Graphs pause at interrupts [1]. Resume takes a command [3]." if system.startswith(FLAT_SYSTEM)
        else json.dumps({"findings": [{"claim": "Graphs pause", "sentence": "Graphs pause at interrupts [1].",
                                       "source_ids": [1]}]})))
    out = compose_node(_state(length="short", run_config=make_run_config("short"),
                              outline={"sections": [], "changed_sections": []}))
    assert [s["title"] for s in out["sections"]] == ["Report"]
    assert out["draft_md"].startswith("## Findings\n\nGraphs pause at interrupts [1].")
    assert [f["section"] for f in out["findings"]] == ["Report"] and out["compose_runs"] == 1
    assert sorted(int(i) for i in re.findall(r"^\[(\d+)\] ", seen[0][1], re.M)) == [1, 2, 3, 4, 6]


def test_a_flat_writer_failure_raises(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: (_ for _ in ()).throw(DriverError("provider fake: boom")))
    with pytest.raises(llm.EngineError):
        compose_node(_state(length="short", run_config=make_run_config("short"),
                            outline={"sections": [], "changed_sections": []}))


def test_a_too_short_flat_reply_raises_after_the_retry(monkeypatch):
    seen = fake_llm(monkeypatch, lambda system, human: (
        "  short [1] " if system.startswith(FLAT_SYSTEM)
        else json.dumps({"findings": [{"claim": "s", "sentence": "short [1]", "source_ids": [1]}]})))
    with pytest.raises(llm.EngineError, match="unparseable"):
        compose_node(_state(length="short", run_config=make_run_config("short"),
                            outline={"sections": [], "changed_sections": []}))
    assert len(seen) == 2, "the sections' 40-char rule, through the validate hook: one retry, then raise"


def test_no_usable_note_is_the_classified_no_evidence_draft(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: pytest.fail("no writer without evidence"))
    out = compose_node(_state(evidence=[_note(1, [0], relevance=1)], compose_runs=0))
    assert "synthesis_no_evidence" in out["draft_md"] and out["findings"] == [] and out["sections"] == []
    assert out["compose_runs"] == 1


def test_section_events(monkeypatch):
    _llm(monkeypatch, fail=lambda title, human: title == "C")
    events: list = []
    compose_node(_later(panel_verdict={"next": "compose", "revise_sections": ["B", "C"], "notes": []}),
                 Runtime(stream_writer=events.append))
    rows = {e["data"]["title"]: e["data"] for e in events if e["kind"] == "section"}
    assert rows["A"] == {"title": "A", "ok": True, "chars": len(PRIOR_SECTIONS[0]["md"]), "reused": True}
    assert rows["B"]["ok"] is True and rows["B"]["reused"] is False
    assert rows["C"] == {"title": "C", "ok": False, "chars": len(PRIOR_SECTIONS[2]["md"]), "reused": True}, (
        "a skipped re-write: the write failed, the previous version stays")
    assert all(e["node"] == "compose" for e in events)


# ---------------------------------------------------------------------------
# Fix round 2: the reserved "Analysis" title, a section the dedupe empties,
# footnote definitions, the flat writer's markdown nudge
# ---------------------------------------------------------------------------

def test_a_section_titled_analysis_is_renamed_evidence_analysis(monkeypatch):
    assert "Do NOT title a section TL;DR, Sources or Analysis" in " ".join(OUTLINE_SYSTEM.split())
    outline = {"sections": [OUTLINE["sections"][0], {**OUTLINE["sections"][1], "title": " analysis "},
                            OUTLINE["sections"][2]], "changed_sections": ["A", " analysis ", "C"]}
    seen = _llm(monkeypatch)
    out = compose_node(_state(outline=outline))
    assert sorted(t for t, _ in _writes(seen)) == ["A", "C", "Evidence analysis"]
    assert [s["title"] for s in out["sections"]] == ["A", "Evidence analysis", "C"]
    assert "Evidence analysis" in {f["section"] for f in out["findings"]} and "## Analysis" not in out["draft_md"]
    assert out["outline"] == {"sections": [OUTLINE["sections"][0],
                                           {**OUTLINE["sections"][1], "title": "Evidence analysis"},
                                           OUTLINE["sections"][2]],
                              "changed_sections": ["A", "Evidence analysis", "C"]}, (
        "compose returns the renamed outline, as the merge does")


ANALYST = {"md": "_Analysis — interpretation by Argus._\n\n### Key takeaways\n\n"
                 "- Graphs pause at interrupts [1] — confidence **high** (2 independent sources)",
           "takeaways": [{"text": "Graphs pause at interrupts [1]", "source_ids": [1], "confidence": "high",
                          "reasons": ["2 independent sources"]}],
           "stance_map": {}, "has_disagreement_section": False, "has_scenarios": False, "archetype": "explainer"}
ANALYST_FINDING = {"claim": "Graphs pause at interrupts", "citation_urls": [], "confidence": "high",
                   "section": "Analysis", "source_ids": [1], "sentence": "Graphs pause at interrupts [1]",
                   "status": "kept"}


def _with_analysis(state: dict, out: dict, flagged=()) -> dict:
    findings = [*out["findings"], {**ANALYST_FINDING, "id": f"f{len(out['findings'])}"}]
    return {**_judged(state, out), "analysis": ANALYST, "findings": findings,
            "panel_verdict": {"verdict": "pass", "judged": len(findings), "total": len(findings),
                              "flagged_finding_ids": [f["id"] for f in findings if flagged and flagged(f)]}}


def test_a_repeated_outline_title_is_one_section_and_its_flagged_finding_is_cut(monkeypatch, tmp_path):  # final I1
    """An outline written before the degrade path deduplicated titles: compose
    merges the repeat into its first occurrence, writes it once, returns the
    merged outline, and a flagged finding from either half is cut from the body
    it is in — never listed as "still in body" while its text is gone."""
    outline = {"sections": [{"title": "A", "focus": "", "sub_qs": [0], "note_ids": [1, 2]},
                            {"title": "B", "focus": "", "sub_qs": [1], "note_ids": [3]},
                            {"title": "A", "focus": "", "sub_qs": [2], "note_ids": [6]}],
               "changed_sections": ["A", "B", "A"]}
    state = _state(outline=outline)
    seen = _llm(monkeypatch)
    out = compose_node(state)
    assert sorted(t for t, _ in _writes(seen)) == ["A", "B"]
    assert [(s["title"], s["note_ids"]) for s in out["sections"]] == [("A", [1, 2, 6]), ("B", [3])]
    assert out["outline"] == {"sections": [{"title": "A", "focus": "", "sub_qs": [0, 2], "note_ids": [1, 2, 6]},
                                           {"title": "B", "focus": "", "sub_qs": [1], "note_ids": [3]}],
                              "changed_sections": ["A", "B"]}
    judged = _judged(state, out)
    flagged = [f["id"] for f in out["findings"] if f["source_ids"] == [1]]
    judged["panel_verdict"] = {**judged["panel_verdict"], "flagged_finding_ids": flagged}
    md, _ = _report_md(monkeypatch, tmp_path, judged)
    assert "still in body" not in md
    shown = md.split("## ⚠ Flagged claims")[0]
    assert "Graphs pause at interrupts [1]" not in shown and "Subgraphs restart from the top [6]." in shown
    assert shown.count("\n## A\n") == 1


def test_the_renamed_section_is_judged_cut_and_stripped_like_any_other(monkeypatch, tmp_path):
    outline = {"sections": [OUTLINE["sections"][0], {**OUTLINE["sections"][1], "title": "Analysis"},
                            OUTLINE["sections"][2]], "changed_sections": None}
    state = _state(outline=outline)
    body = "Resume takes a command [3]. The user clip mentions approvals [4][9]."
    _llm(monkeypatch, write={"Evidence analysis": body})
    out = compose_node(state)
    md, _ = _report_md(monkeypatch, tmp_path, _with_analysis(
        state, out, flagged=lambda f: f["section"] == "Evidence analysis" and "[3]" in f["sentence"]))
    shown = md.split("## ⚠ Flagged claims")[0]
    assert shown.count("\n## Analysis\n") == 1 and "\n## Evidence analysis\n" in shown, "one Analysis: the analyst's"
    assert "Resume takes a command" not in shown, "its flagged sentence is cut, as in any section"
    assert "The user clip mentions approvals [4]." in shown and "[9]" not in shown, "its unknown id is stripped"

    _llm(monkeypatch, write={"Evidence analysis": body}, extract={"Evidence analysis": "no json at all"})
    out = compose_node(state)
    md, meta = _report_md(monkeypatch, tmp_path / "unjudged", _with_analysis(state, out))
    assert 'section "Evidence analysis" was not fact-checked (unparseable)' in md and meta["degraded"] is True, (
        "the analyst's own findings no longer hide the section's")


def test_a_section_the_dedupe_empties_leaves_the_outline(monkeypatch):               # re-review open point (d)
    twice = "Graphs pause at interrupts here [1]. Checkpoints persist the state here [2]."     # A's two findings
    seen = _llm(monkeypatch, write={"B": twice})
    first = compose_node(_later(panel_verdict={"next": "compose", "revise_sections": ["B"], "notes": []}))
    assert [t for t, _ in _writes(seen)] == ["B"], "merged into A in the outline only: A is not written again"
    assert first["outline"] == {"sections": [
        {"title": "A", "focus": "", "sub_qs": [0, 1], "note_ids": [1, 2, 5, 3]},
        {"title": "C", "focus": "", "sub_qs": [2], "note_ids": [6]}], "changed_sections": []}
    seen.clear()
    out = compose_node(_next(_later(), first,
                             panel_verdict={"next": "compose", "revise_sections": ["C"], "notes": []}))
    assert [t for t, _ in _writes(seen)] == ["C"], "a later compose of the round does not write B again"
    assert [s["title"] for s in out["sections"]] == ["A", "C"]


def test_footnote_definitions_in_a_sections_reply_are_removed_and_recorded(monkeypatch):
    _llm(monkeypatch, write={"A": "Graphs pause at interrupts [^1]. Checkpoints persist the state [2].\n\n"
                                  "[^1]: https://s1.example/p\n[^2]: The second source"})
    out = compose_node(_state())
    assert next(s for s in out["sections"] if s["title"] == "A")["md"] == (
        "Graphs pause at interrupts [1]. Checkpoints persist the state [2].")
    assert [e for e in out["errors"] if " cite: " in e] == [
        '[r1] cite: removed footnote definition [^1] in section "A"',
        '[r1] cite: removed footnote definition [^2] in section "A"']


def test_footnote_definitions_in_the_flat_reply_are_removed_and_recorded(monkeypatch):
    body = "Graphs pause at interrupts [^1], and resume takes a command [3]."
    fake_llm(monkeypatch, lambda system, human: (
        f"{body}\n\n[^1]: https://s1.example/p" if system.startswith(FLAT_SYSTEM)
        else json.dumps({"findings": [{"claim": "Graphs pause", "sentence": "Graphs pause at interrupts [1], and "
                                       "resume takes a command [3].", "source_ids": [1, 3]}]})))
    out = compose_node(_state(length="short", run_config=make_run_config("short"),
                              outline={"sections": [], "changed_sections": []}))
    assert out["sections"][0]["md"] == "Graphs pause at interrupts [1], and resume takes a command [3]."
    assert '[r1] cite: removed footnote definition [^1] in section "Report"' in out["errors"]


def test_a_writers_own_drawing_is_left_out_and_recorded(monkeypatch):
    drawing = "+--------+     +--------+\n| Client | --> | Broker |\n+--------+     +--------+"
    text = "Graphs pause at interrupts [1]. Checkpoints persist the state [2]."
    note = '[r1] compose: section "{}" — a drawing by the writer left out: nothing stands behind its arrows'
    _llm(monkeypatch, write={"A": f"{drawing}\n\n{text}"})
    out = compose_node(_state())
    assert next(s for s in out["sections"] if s["title"] == "A")["md"] == text
    assert [e for e in out["errors"] if "drawing" in e] == [note.format("A")]
    fake_llm(monkeypatch, lambda system, human: f"{drawing}\n\n{text}" if system.startswith(FLAT_SYSTEM) else json.dumps(
        {"findings": [{"claim": "Graphs pause", "sentence": "Graphs pause at interrupts [1].", "source_ids": [1]}]}))
    out = compose_node(_state(length="short", run_config=make_run_config("short"), outline={"sections": [], "changed_sections": []}))
    assert out["sections"][0]["md"] == text
    assert [e for e in out["errors"] if "drawing" in e] == [note.format("Report")]


def test_a_too_short_flat_reply_is_retried_for_markdown_never_json(monkeypatch):     # re-review probe (item 20)
    body = "X is true, as the source states it plainly [1]. More text here."

    def reply(system, human):
        if not system.startswith(FLAT_SYSTEM):
            return json.dumps({"findings": [{"claim": "X is true", "sentence": "X is true, as the source states "
                                             "it plainly [1].", "source_ids": [1]}]})
        nudge = seen[-1][2:]                        # this attempt's retry message, if any
        if not nudge:
            return ""                               # too short: the validate hook's retry follows
        return json.dumps({"report": body}) if "JSON" in nudge[0] else body     # a model does as it is told

    seen = fake_llm(monkeypatch, reply)
    out = compose_node(_state(length="short", run_config=make_run_config("short"),
                              outline={"sections": [], "changed_sections": []}))
    retry = [m for m in seen if m[0].startswith(FLAT_SYSTEM)][1]
    assert retry[-1] == "Reply with only the complete markdown text. /no_think"
    assert out["sections"][0]["md"] == body, "the body is the markdown, never a JSON object"


@pytest.mark.parametrize("prompt", [SECTION_SYSTEM, FLAT_SYSTEM, TLDR_SYSTEM, ANALYST_SYSTEM])
def test_no_writers_prompt_holds_a_formula_to_copy(prompt):
    """A weak model put the example into its report on Kafka, four sources behind it."""
    assert not re.findall(r"\$[^$\n]*[\\_^=][^$\n]*\$", prompt)


@pytest.mark.parametrize("prompt, asks", [(SECTION_SYSTEM, "topic"), (FLAT_SYSTEM, "question")], ids=["section", "flat"])
def test_the_formula_rule_wants_no_remark_where_there_is_none(prompt, asks):
    """A free model answered the rule in the report: "Evidence notes do not contain explicit formulas." """
    assert f"If they give none, do not say so unless the {asks} asks for one." in " ".join(prompt.split())


@pytest.mark.parametrize("loop", ["\n".join, "\n\n".join, " ".join, lambda said: "\n".join(f"{n}. {s}" for n, s in enumerate(said, 1))],
                         ids=["lines", "paragraphs", "one-paragraph", "list"])
def test_a_text_that_goes_round_in_circles_says_each_thing_once(monkeypatch, loop):
    """A small model without its thinking falls into a loop: 182 lines of a report, 24 of them different."""
    said = [_sentence(1), _sentence(2), _sentence(3)]
    _llm(monkeypatch, write={"A": (loop(said * 40), "length")})
    md = next(s for s in compose_node(_state())["sections"] if s["title"] == "A")["md"]
    assert [md.count(s) for s in said] == [1, 1, 1] and len(md) < len(loop(said)) + 10


@pytest.mark.parametrize("whole", [
    f"{_sentence(1)} It holds. {_sentence(2)} It holds.\n\n```python\nprint('the same line')\nprint('the same line')\n"
    "```\n\n### SQLite\n\n- Speed: 10 ms [1]\n- Cost: not stated in the evidence that was found\n\n"
    "### PostgreSQL\n\n- Speed: 20 ms [2]\n- Cost: not stated in the evidence that was found",
    "### SQLite\n\n- It has transactions [1].\n\n### PostgreSQL\n\n- It has transactions [1]."])     # the same of two things
def test_what_a_text_may_say_twice_stays(monkeypatch, whole):
    _llm(monkeypatch, write={"A": whole})
    assert next(s for s in compose_node(_state())["sections"] if s["title"] == "A")["md"] == whole


# ---------------------------------------------------------------------------
# A writer that copies "At a glance", the block above its text: seen in a report on Kafka
# ---------------------------------------------------------------------------

def _block(kind, options, criteria, *entries):
    return {"format": "comparison", "block": kind, "options": options, "criteria": criteria, "entries": [
        {"option": o, "criterion": c, "side": side, "reading": "", "value": v, "judged": True,
         "evidence": [{"source_id": i, "claim": v, "quote": "q"}]} for o, c, side, v, i in entries]}


FLOW = _block("diagram", ["Producer", "Broker", "Consumer"], [], ("Producer", "Broker", "to", "The producer sends records to the leader", 1),
              ("Broker", "Consumer", "to", "The broker hands them out in order", 2), ("Consumer", "Broker", "to", "The consumer commits its offset", 3))
SPEEDS = _block("table", ["uv", "PDM"], ["Speed", "Lockfile"], ("uv", "Speed", "", "2 s", 1), ("PDM", "Speed", "", "38 s", 2),
                ("uv", "Lockfile", "", "universal", 1))
POINTS = _block("sides", ["Nim"], [], ("Nim", "", "for", "Small binaries", 1), ("Nim", "", "for", "Few pauses", 2), ("Nim", "", "against", "Few libraries", 3))
OWN = "- **Producers** map events to partitions [1].\n- **Brokers** keep the logs [2]."


@pytest.mark.parametrize("block, reply, kept", [
    (FLOW, "**At a glance**\n\n{block}\n\n{own}", "{own}"),
    (FLOW, "{own}\n\n## At a Glance\n{block}", "{own}"),
    (FLOW, "- The producer sends records to the leader.\n- **The broker** hands them out in order [2].\n- The consumer commits its offset\n\n{own}", "{own}"),
    (SPEEDS, "### At a glance\n\n{block}\n\n{own}", "{own}"),
    (POINTS, "{block}\n\n**Against**\n\n{own}", "**Against**\n\n{own}"),
    (FLOW, "```sh\nls\n```\n\n{block}\n\n```\npwd\n```\n\n{own}", "```sh\nls\n```\n\n```\npwd\n```\n\n{own}"),
    (FLOW, "```python\ndef a(): ...\n\n\ndef b(): ...\n```\n\n{own}", None),
    (POINTS, "**For**\n\n- Small binaries [1]\n- Few pauses [2]\n- It compiles to C [4]\n\n**Against**\n\n- Few libraries [3]", None),
    (POINTS, "{block}\n- No debugger [4]", None),
    (FLOW, "1. The producer sends records to the leader [1]\n   It waits for the acks [1].\n2. The broker hands them out in order [2]\n"
           "   One partition, one order [2].", None),
    (FLOW, "At a glance, the producer sends records to the leader [1].\n\n{own}", None),
    (POINTS, "**For**\n\n{own}\n\n**Against**\n\n- Few libraries [3]", None)],
    ids=["above", "below", "without-numbers", "table", "a-label-of-its-own", "between-code", "blank-lines-in-code",
         "a-part-to-go-on-from", "the-whole-to-go-on-from", "one-by-one-to-explain-it", "a-sentence", "its-labels"])
def test_a_writer_does_not_say_the_block_above_its_text_again(block, reply, kept):
    reply, kept = (t and t.format(block=shown(block), own=OWN) for t in (reply, kept))
    assert _body(reply, above=shown(block))[0] == (kept or reply)


def test_a_copy_of_the_block_is_no_text(monkeypatch):
    text = f"{_sentence(1)} {_sentence(2)}"
    _llm(monkeypatch, write={"A": f"{shown(FLOW)}\n\n{text}", "B": shown(FLOW)})
    out = compose_node(_state(content=FLOW))
    assert next(s for s in out["sections"] if s["title"] == "A")["md"] == text
    assert "B" not in [s["title"] for s in out["sections"]] and any("skip: compose.section B (empty reply)" in e for e in out["errors"])


def test_a_short_report_that_only_copies_the_block_is_asked_for_again(monkeypatch):
    text = f"{_sentence(1)} {_sentence(2)}"
    replies = iter([shown(FLOW), f"{shown(FLOW)}\n\n{text}"])
    seen = fake_llm(monkeypatch, lambda system, human: next(replies) if system.startswith(FLAT_SYSTEM) else json.dumps(
        {"findings": [{"claim": "Graphs pause", "sentence": "Graphs pause at interrupts [1].", "source_ids": [1]}]}))
    out = compose_node(_state(length="short", run_config=make_run_config("short"), content=FLOW, outline={"sections": [], "changed_sections": []}))
    assert out["sections"][0]["md"] == text and len([m for m in seen if m[0].startswith(FLAT_SYSTEM)]) == 2


@pytest.mark.parametrize("reply", [
    '{"report": "X is true, as the source states it plainly [1]. More text here."}',
    '{"report": "The bound is $$a=b$$ and holds, as the source states it plainly [1]."}',             # set on a line of its own,
    '{"report": "X is true, as the source states it plainly [1]. More.", "sources": [1, 2]}'])        # or as [1][2], it is no JSON
def test_a_json_reply_is_never_the_flat_body(monkeypatch, reply):                   # re-review probe (item 20)
    replies = iter(["", reply])
    seen = fake_llm(monkeypatch, lambda system, human: next(replies) if system.startswith(FLAT_SYSTEM)
                    else pytest.fail("no extraction without a body"))
    with pytest.raises(llm.EngineError, match="unparseable"):
        compose_node(_state(length="short", run_config=make_run_config("short"),
                            outline={"sections": [], "changed_sections": []}))
    assert len(seen) == 2, "the JSON object fails the validate hook as the empty reply did: then the role raises"

# ---------------------------------------------------------------------------
# Fix round 3: the rename into an existing "Evidence analysis" of any case, a fenced JSON flat reply,
# cite: lines for written sections only
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("existing", ["Evidence analysis", "Evidence Analysis", "EVIDENCE  ANALYSIS"])
def test_a_renamed_analysis_merged_into_an_existing_evidence_analysis_is_written(monkeypatch, existing):  # N2
    seen = _llm(monkeypatch)
    prior = [{"title": "A", "md": _sentence(1), "note_ids": [1]}, {"title": existing, "md": _sentence(2),
                                                                   "note_ids": [2]},
             {"title": "C", "md": _sentence(6), "note_ids": [6]}]
    outline = {"sections": [{"title": "A", "focus": "", "sub_qs": [0], "note_ids": [1]},
                            {"title": existing, "focus": "", "sub_qs": [0], "note_ids": [2]},
                            {"title": "C", "focus": "", "sub_qs": [2], "note_ids": [6]},
                            {"title": "Analysis", "focus": "extend's new section", "sub_qs": [1], "note_ids": [3]}],
               "changed_sections": ["Analysis"]}                         # an extend wave: the new section only
    out = compose_node(_state(sections=prior, findings=[_finding("f0", "A", 1), _finding("f1", existing, 2),
                                                        _finding("f2", "C", 6)], compose_runs=1, outline=outline))
    assert [t for t, _ in _writes(seen)] == [existing], "the section the new notes merged into is rewritten"
    assert _sentence(3) in out["draft_md"]
    assert out["outline"]["changed_sections"] == [existing], "changed_sections names only existing titles"
    assert [s["note_ids"] for s in out["outline"]["sections"] if s["title"] == existing] == [[2, 3]]


def test_a_fenced_json_reply_is_never_the_flat_body(monkeypatch):                     # re-review N3
    fenced = '```json\n{"report": "X is true, as the source states it plainly [1]. More text here."}\n```'
    seen = fake_llm(monkeypatch, lambda system, human: fenced if system.startswith(FLAT_SYSTEM)
                    else pytest.fail("no extraction without a body"))
    with pytest.raises(llm.EngineError, match="unparseable"):
        compose_node(_state(length="short", run_config=make_run_config("short"),
                            outline={"sections": [], "changed_sections": []}))
    assert len(seen) == 2, "the fenced object fails the validate hook, as a bare one does: then the role raises"


def test_cite_lines_are_recorded_only_for_a_written_section(monkeypatch):            # re-review N5
    _llm(monkeypatch, write={"A": "Graphs pause [^1].\n\n[^1]: https://s1.example/p"})
    out = compose_node(_state())
    assert "[r1] skip: compose.section A (empty reply)" in out["errors"]
    assert not [e for e in out["errors"] if " cite: " in e], "a skipped reply removed nothing from the report"

# ---------------------------------------------------------------------------
# Fix round 5: a ```json fence left unclosed in the flat writer's guard (round 4's matched fences keep it)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fence", ["```json", "```JSON"])
def test_an_unclosed_fenced_json_reply_is_never_the_flat_body(monkeypatch, fence):
    unclosed = f'{fence}\n{{"report": "X is true, as the source states it plainly [1]. More text here."}}'
    seen = fake_llm(monkeypatch, lambda system, human: unclosed if system.startswith(FLAT_SYSTEM)
                    else pytest.fail("no extraction without a body"))
    with pytest.raises(llm.EngineError, match="unparseable"):
        compose_node(_state(length="short", run_config=make_run_config("short"),
                            outline={"sections": [], "changed_sections": []}))
    assert len(seen) == 2, "the unclosed fence fails the validate hook as the closed one does: then the role raises"


@pytest.mark.parametrize("block", ['```json\n{"a": 1}\n```', '```json\n{"a": 1}'])
def test_a_flat_body_holding_a_json_block_later_on_is_the_body(monkeypatch, block):
    body = f"X is true, as the source states it plainly [1]. More text here.\n\n{block}"

    def reply(system, human):
        if system.startswith(FLAT_SYSTEM):
            return body
        return json.dumps({"findings": [{"claim": "X is true", "sentence": "X is true, as the source states it "
                                         "plainly [1].", "source_ids": [1]}]})

    seen = fake_llm(monkeypatch, reply)
    out = compose_node(_state(length="short", run_config=make_run_config("short"),
                              outline={"sections": [], "changed_sections": []}))
    assert out["sections"][0]["md"] == body
    assert len([m for m in seen if m[0].startswith(FLAT_SYSTEM)]) == 1, "the first reply is the body"

# ---------------------------------------------------------------------------
# A writer's reply cut off at the token limit (the second call itself: test_llm_facade.py)
# ---------------------------------------------------------------------------

CUT_OFF = ("Graphs pause at interrupts [1]. Checkpoints persist the", "length")
SAID = "Graphs pause at interrupts [1]."                        # without the sentence that the limit broke off


def test_a_section_cut_off_twice_ships_with_a_note_the_reader_sees(monkeypatch):
    _llm(monkeypatch, write={"A": CUT_OFF})
    out = compose_node(_state())
    assert next(s for s in out["sections"] if s["title"] == "A")["md"] == SAID
    line = '[r1] compose: section "A" — written from a reply cut off at the token limit'
    assert out["errors"] == [line], "none for the complete sections"
    assert f"- {line}" in render_degradation_notes(out["errors"], 1)


@pytest.mark.parametrize("text, kept", [
    ("{a}\n\n- {b}\n- The partition is $\\text{{abs}}(\\text{{hash", "{a}\n\n- {b}"),
    ("{a}\n\n### What it costs\n\nIt costs about", "{a}"),
    ("{a}\n\n### What it co", "{a}"), ("{a} The partition is computed as:", "{a}"),
    ("{a}\n\n- Checkpoints persist state [2]", None), ("{a}\n\n- {b}", None), ("{a} {b}", None),
    ("{a}\n\nThe loss is:\n\n$$L = x^2$$", None), ("{a} The loss is $L = x^2$", None),
    ("{a}\n\n```python\nx = 1\n\ny = ", "{a}"), ("```markdown\n{a}\n\n- {b}\n- Half", "{a}\n\n- {b}"),
    ("{a}\n\n```python\nx = 1\n```", None), ("Checkpoints persist the state of every graph that pauses at", None)],
    ids=["a-formula", "a-heading-with-it", "a-heading", "a-colon", "a-citation-ends-an-item", "a-whole-item", "a-whole-sentence", "a-whole-formula", "a-formula-in-the-line", "code", "a-fence-around-it", "whole-code",
         "nothing-else"])
def test_a_cut_off_text_ends_with_a_whole_sentence(monkeypatch, text, kept):
    text, kept = (t and t.format(a=_sentence(1), b=_sentence(2)) for t in (text, kept))
    _llm(monkeypatch, write={"A": (text, "length")})
    assert next(s for s in compose_node(_state())["sections"] if s["title"] == "A")["md"] == (kept or text)


def test_a_complete_reply_ends_as_its_writer_ended_it(monkeypatch):
    _llm(monkeypatch, write={"A": f"{_sentence(1)} And a last word without a stop"})
    out = compose_node(_state())
    assert next(s for s in out["sections"] if s["title"] == "A")["md"].endswith("without a stop") and out["errors"] == []


def test_a_section_its_second_call_completed_has_no_note(monkeypatch):
    whole = f"{_sentence(1)} {_sentence(2)}"
    _llm(monkeypatch, write={"A": [CUT_OFF, whole]})
    out = compose_node(_state())
    assert next(s for s in out["sections"] if s["title"] == "A")["md"] == whole and out["errors"] == []


def test_a_second_reply_too_short_for_a_section_leaves_the_first(monkeypatch):
    """Complete and over half as long, but no section: taking it would drop the text that the first call wrote."""
    first = "Graphs pause at interrupts and persist state [1]."
    left = [(first, "length"), "Checkpoints persist state [1]."]
    _llm(monkeypatch, write={"A": left})
    out = compose_node(_state())
    assert not left and out["sections"][0] == {"title": "A", "md": first, "note_ids": [1, 2, 5]}


def test_the_notes_on_a_text_go_with_it_when_a_merge_writes_it_anew(monkeypatch):
    first = f"{CUT_OFF[0]}\n\n[^9]: https://s9.example/p"
    left = [(first, "length"), (first, "length"), f"{_sentence(1)} {_sentence(3)}"]
    _llm(monkeypatch, write={"A": left}, fail=lambda title, human: title == "B")
    out = compose_node(_state())
    assert not left and out["sections"][0]["md"] == f"{_sentence(1)} {_sentence(3)}"
    assert [e.split(" (")[0] for e in out["errors"]] == ["[r1] skip: compose.section B"]


def test_a_text_keeps_its_notes_when_the_merge_is_skipped(monkeypatch):
    left = [CUT_OFF, CUT_OFF]
    _llm(monkeypatch, write={"A": left}, fail=lambda title, human: title == "B" or not left)
    out = compose_node(_state())
    assert out["sections"][0]["md"] == SAID
    assert '[r1] compose: section "A" — written from a reply cut off at the token limit' in out["errors"]


def test_a_section_the_dedupe_pass_drops_takes_its_notes_along(monkeypatch):
    twice = ("Graphs pause at interrupts here [1]. Checkpoints persist the state here [2].", "length")
    _llm(monkeypatch, write={"B": twice})
    out = compose_node(_later(panel_verdict={"next": "compose", "revise_sections": ["B"], "notes": []}))
    assert [s["title"] for s in out["sections"]] == ["A", "C"]
    assert [e for e in out["errors"] if "cut off at the token limit" in e] == []


def test_an_empty_cut_off_reply_is_the_attempt_marked_not_the_failed_second_call(monkeypatch):
    replies = [("Graphs", "length")]
    _llm(monkeypatch, write={"C": replies}, fail=lambda title, human: title == "C" and not replies)
    out = compose_node(_state())
    assert out["errors"] == ["[r1] skip: compose.section C (empty reply)"], "a skipped reply was not shipped cut off"
    assert [(c["ok"], c["error"]) for c in out["model_calls"] if (c["role"], c["item"]) == ("compose.section", "C")] == [
        (False, "empty reply"), (False, "DriverError: provider fake: boom")]


@pytest.mark.parametrize("chars, budget", [(3000, 4000), (15000, 10000)])
def test_the_extractor_has_room_for_a_text_its_second_call_made_long(monkeypatch, chars, budget):
    """It copies the cited sentences: with 4000 tokens the findings of such a text are lost, and with them a flat run."""
    fake_llm(monkeypatch, lambda system, human: '{"findings": []}')
    sent, answer = [], llm._driver.complete
    monkeypatch.setattr(llm._driver, "complete", lambda *a, **kw: sent.append(kw["max_tokens"]) or answer(*a, **kw))
    extract_findings("A", "x" * chars, [], engines=RunConfig.model_validate(make_run_config("medium")).engines, rnd=1)
    assert sent == [budget]


def test_a_flat_body_cut_off_twice_ships_with_a_note(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: CUT_OFF if system.startswith(FLAT_SYSTEM)
             else json.dumps({"findings": [{"claim": "Graphs pause", "sentence": "Graphs pause at interrupts [1].",
                                            "source_ids": [1]}]}))
    out = compose_node(_state(length="short", run_config=make_run_config("short"),
                              outline={"sections": [], "changed_sections": []}))
    assert out["sections"][0]["md"] == SAID
    assert out["errors"] == ['[r1] compose: section "Report" — written from a reply cut off at the token limit']


@pytest.mark.parametrize("case", ["section", "flat", "repeated-title"])
def test_a_second_reply_is_weighed_after_its_clean_up(monkeypatch, case):
    """What it removes does not ship: it must not carry a short text past the longer cut-off one."""
    said = " ".join(_sentence(i) for i in range(1, 7))
    first = f"{said} Checkpoints persist the"
    second = f"{_sentence(1)} {_sentence(2)}" + "".join(f"\n\n[^{i}]: {'A long title ' * 9}" for i in range(1, 6))
    if case == "repeated-title":
        second = f"## A\n\n{first[:len(first) // 2]}"                       # half as long: not enough
    left = [(first, "length"), second]
    if case == "flat":
        fake_llm(monkeypatch, lambda system, human: left.pop(0) if system.startswith(FLAT_SYSTEM) else json.dumps(
            {"findings": [{"claim": WORDS[1], "sentence": _sentence(1), "source_ids": [1]}]}))
        out = compose_node(_state(length="short", run_config=make_run_config("short"),
                                  outline={"sections": [], "changed_sections": []}))
    else:
        _llm(monkeypatch, write={"A": left})
        out = compose_node(_state())
    assert not left and out["sections"][0]["md"] == said

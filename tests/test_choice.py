"""The reader's choice of sources in the pipeline (graph/choice.py): an unticked source is not read, and one that was
read leaves nothing behind — no note, table entry, section, citation or line in the evidence file.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_choice.py -q
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from argus import config as config_mod
from argus.engines.llm_openai import DriverError
from argus.graph import nodes as nodes_mod
from argus.graph import research as research_mod
from argus.graph import scout as scout_mod
from argus.graph.brief import BRIEF_SYSTEM, brief_node
from argus.graph.choice import key, left_ids, set_aside, short
from argus.graph.compose import EXTRACT_SYSTEM, FLAT_SYSTEM, SECTION_SYSTEM, compose_node
from argus.graph.content import FILL_SYSTEMS, RECHOSEN, content_node, route_after_content
from argus.graph.evidence_export import write_evidence
from argus.graph.nodes import (REVISE_NOTE, SOURCES_NOTE, extend_prep_node, report_builder_node, revise_prep_node,
                               route_after_revise_prep)
from argus.graph.outline import outline_node
from argus.graph.scout import scout_node

import test_anchors
import test_content
import test_outline
from helpers import fake_llm, make_run_config
from test_compose_reuse import (BRIEF, FETCHED, NOTES, OUTLINE, PRIOR_FINDINGS, PRIOR_SECTIONS, WORDS, _later, _llm,
                                _note, _writes)
from test_glance_report import ORDER, SPEED, _content, _entry
from test_research_depth import _fake_fetch, _node_state

S = {i: key(f) for i, f in enumerate(FETCHED, start=1)}


def _ids(notes) -> list[int]:
    return [n["source_id"] for n in notes]


def _apply(state: dict, out: dict) -> dict:
    """``out`` written to ``state`` as the graph does it."""
    more = {k: [*(state.get(k) or []), *(out.get(k) or [])] for k in ("messages", "model_calls", "errors")}
    return {**state, **out, **more}


# ---------------------------------------------------------------------------
# What a source is known by
# ---------------------------------------------------------------------------

def test_a_source_is_known_by_its_canonical_address():
    assert key({"url": "https://Example.com/a?utm_source=x#top"}) == key({"url": "https://example.com/a"})
    assert key({"url": "http://[broken"}) == "http://[broken", "a malformed address as given, never an error"


def test_a_file_is_known_by_the_same_key_before_and_after_it_was_read(tmp_path):
    (tmp_path / "note.md").write_text("words " * 100, encoding="utf-8")
    src = {"url": "", "title": "Note", "local_path": str(tmp_path / "note.md")}
    item, errors = research_mod.fetch_one_source(src, cfg=None, ledger=None, exa_enabled=False)
    assert errors == [] and key(item) == key(src)


def test_the_short_form_fits_a_chat_button():
    assert re.fullmatch(r"[0-9a-f]{8}", short(S[1])) and short(S[1]) == short(S[1]) != short(S[2])


# ---------------------------------------------------------------------------
# Setting notes aside
# ---------------------------------------------------------------------------

def test_nothing_changes_while_nothing_that_was_read_is_left_out():
    assert set_aside(_later()) == {}
    assert set_aside(_later(left_out=["https://never-read.example/p"])) == {}


def test_a_source_left_out_takes_its_note_and_its_coverage():
    out = set_aside(_later(left_out=[S[2], S[3]]))
    assert _ids(out["evidence"]) == [1, 4, 5, 6] and _ids(out["evidence_out"]) == [2, 3]
    assert out["coverage"] == {"0": 1, "1": 0, "2": 1}
    assert "fetched" not in out, "[n] is a place in that list"
    assert left_ids(_later(left_out=[S[2], S[3]])) == {2, 3}


def test_an_applied_choice_changes_nothing_more():
    state = _later(left_out=[S[2]])
    assert set_aside({**state, **set_aside(state)}) == {}


def test_a_source_ticked_again_brings_its_note_back_in_its_place():
    state = _later(left_out=[S[2], S[3]])
    state = {**state, **set_aside(state), "left_out": [S[3]]}
    out = set_aside(state)
    assert _ids(out["evidence"]) == [1, 2, 4, 5, 6] and _ids(out["evidence_out"]) == [3]
    back = set_aside({**state, "left_out": []})
    assert back["evidence"] == NOTES and back["evidence_out"] == []


def test_a_source_that_could_not_be_digested_has_nothing_to_take_away():
    fetched = [*FETCHED, {"url": "https://s7.example/p", "title": "S7"}]
    assert set_aside(_later(fetched=fetched, left_out=[key(fetched[6])])) == {}


def test_the_entries_and_the_code_that_rest_on_it_go_whole():
    both = {**_entry("RabbitMQ", ORDER, "per queue", 2), "evidence": [
        {"source_id": 2, "claim": "c", "quote": "q"}, {"source_id": 3, "claim": "c", "quote": "q"}]}
    content = _content(_entry("Kafka", ORDER, "per partition", 1), both, _entry("Kafka", SPEED, "605 MB/s", 3),
                       samples=[{"source_id": 1, "code": "a"}, {"source_id": 3, "code": "b"}], code=True,
                       rejected=[{"option": "Kafka", "criterion": SPEED, "side": "", "value": "9", "reason": "r"}])
    new = set_aside(_later(content=content, left_out=[S[3]]))["content"]
    assert [e["value"] for e in new["entries"]] == ["per partition"], "an entry that also rests on another source goes, too"
    assert [s["source_id"] for s in new["samples"]] == [1]
    assert new["seen"] == 0 and new["rejected"] == [], "all lines are read once more"
    assert new["gaps"] == [f"RabbitMQ: {ORDER}", f"Kafka: {SPEED}", f"RabbitMQ: {SPEED}"]
    assert new[RECHOSEN] is True
    assert content["entries"][1] is both and content["seen"] == 3, "the state it was given is left as it was"


# ---------------------------------------------------------------------------
# The two preparation steps
# ---------------------------------------------------------------------------

def _revise(note, **over) -> tuple[dict, dict]:
    """``revise_prep`` on a request → (what it returns, the state after it)."""
    state = _later(revision_notes=[REVISE_NOTE + note], **over)
    out = revise_prep_node(state)
    return out, _apply(state, out)


def test_a_choice_alone_goes_through_the_steps_that_read_the_evidence():
    out, after = _revise(SOURCES_NOTE, left_out=[S[3]], content=_content())
    assert _ids(out["evidence_out"]) == [3] and out["content"][RECHOSEN] is True
    assert route_after_revise_prep(after) == "content"
    assert (out["revise_rounds"], out["compose_runs"], out["panel_verdict"]) == (1, 0, None)
    assert not out["outline"].get("rewrite"), "only what rests on it is written anew"


def test_a_choice_alone_never_does_an_older_request_again():
    state = _later(left_out=[S[3]], content=_content(),
                   revision_notes=[REVISE_NOTE + "add a diagram of the parts", REVISE_NOTE + SOURCES_NOTE])
    out = revise_prep_node(state)
    assert "asked" not in out["content"] and "run_config" not in out


def test_words_and_a_choice_together_rewrite_every_section():
    out, after = _revise("shorter sentences", left_out=[S[3]], content=_content())
    assert out["outline"]["rewrite"] is True and route_after_revise_prep(after) == "content"


def test_words_alone_go_straight_to_the_writers():
    out, after = _revise("shorter sentences", content=_content())
    assert route_after_revise_prep(after) == "compose" and "evidence" not in out and not out["outline"].get("rewrite")


@pytest.mark.parametrize("note", ["no table, prose only", "remove the code"])
def test_a_request_about_the_block_keeps_the_choice(note):
    content = _content(samples=[{"source_id": 1, "code": "a"}], code=True)
    out, after = _revise(note, left_out=[S[3]], content=content)
    assert _ids(out["evidence_out"]) == [3] and route_after_revise_prep(after) == "content"
    assert out["content"][RECHOSEN] is True and out["compose_runs"] == 0, "the text rests on it, so it is written anew"


def test_an_extend_applies_the_choice_too():
    out = extend_prep_node(_later(left_out=[S[3]], content=_content(), append_only=True))
    assert _ids(out["evidence_out"]) == [3] and out["content"][RECHOSEN] is True and out["extend_rounds"] == 1
    assert "evidence" not in extend_prep_node(_later())


# ---------------------------------------------------------------------------
# Before anything is read
# ---------------------------------------------------------------------------

def test_an_unticked_source_is_never_read_not_even_an_own_link(monkeypatch, tmp_path):
    _fake_fetch(monkeypatch, tmp_path)
    monkeypatch.setattr(research_mod, "digest_one", lambda item, source_id, *a, **kw: (
        {"source_id": source_id, "source_url": item["url"], "sub_qs": item["sub_qs"], "relevance": 4, "claims": []}, [], []))
    monkeypatch.setattr(research_mod, "followup_queries", lambda *a, **kw: ([], [], []))
    state = _node_state(tmp_path, n_sources=4)
    state["sources"][0]["pinned"] = True
    state["left_out"] = [key(state["sources"][0]), key(state["sources"][2])]
    out = research_mod.research_node(state)
    assert [f["url"] for f in out["fetched"]] == ["https://s1.example/p", "https://s3.example/p"]


def test_a_new_draft_gives_the_place_of_an_unticked_source_to_another(monkeypatch):
    monkeypatch.setattr(scout_mod, "SCOUT_SOURCE_CAP", 2)
    monkeypatch.setattr(scout_mod, "plan_queries", lambda *a, **kw: ([{"query": "q", "provider": "ddgs", "sub_qs": [0]}], [], []))
    monkeypatch.setattr(scout_mod, "run_wave", lambda queries, **kw: (
        [{"url": f"https://new{i}.example/p", "title": "N", "sub_qs": [0]} for i in range(3)], []))
    old = [{"url": f"https://old{i}.example/p", "title": "O", "sub_qs": [0]} for i in range(2)]
    out = scout_node({"user_request": "q", "run_config": make_run_config("short"), "brief": BRIEF, "sources": old,
                      "left_out": [key(old[0])]})
    assert [s["url"] for s in out["sources"]] == [
        "https://old1.example/p", "https://new0.example/p", "https://old0.example/p"], "it stays in sight, to be ticked again"


def test_a_new_draft_does_not_read_an_unticked_link_as_background(monkeypatch, tmp_path):
    test_anchors._stub_reading(monkeypatch, tmp_path)
    url = test_anchors.REPO
    seen = fake_llm(monkeypatch, lambda system, human: json.dumps(test_anchors.BRIEF))
    first = brief_node(test_anchors._state(f"What does {url} do?"))
    assert "CONTEXT FROM THE USER'S LINKS" in next(m[1] for m in seen if m[0] == BRIEF_SYSTEM)
    seen.clear()
    every = [url, *(p["url"] for a in first["anchors"] for p in a["pages"])]
    brief_node(test_anchors._state(f"What does {url} do?", anchors=first["anchors"], plan_feedback="more on cost",
                                   brief=first["brief"], left_out=[key({"url": u}) for u in every]))
    assert "CONTEXT FROM THE USER'S LINKS" not in next(m[1] for m in seen if m[0] == BRIEF_SYSTEM)


# ---------------------------------------------------------------------------
# The steps after it
# ---------------------------------------------------------------------------

def test_a_place_left_empty_is_filled_from_a_source_read_before(monkeypatch):
    evidence = [*test_content.EVIDENCE, test_content._note(4, "Kafka reached 700 MB/s in the vendor's test")]
    fetched = [{"url": n["source_url"], "title": n["title"]} for n in evidence]
    first, _ = test_content._run(monkeypatch, test_content._state(evidence, fetched=fetched))
    assert test_content._values(first)["Kafka", test_content.SPEED] == "605 MB/s"
    state = {**test_content._state(evidence, fetched=fetched, compose_runs=0), "content": first["content"],
             "left_out": [key(fetched[0])], "revise_rounds": 1}

    def fill(human):
        rows = [("criterion", 2, "700 MB/s", "700 MB/s")] if "Option: Kafka" in human else []
        return json.dumps({"entries": [{"criterion": c, "value": v, "lines": [test_content._line(human, w)]}
                                       for _, c, v, w in rows if w in human]})
    again, seen = test_content._run(monkeypatch, {**state, **set_aside(state)}, fill=fill)
    values = test_content._values(again)
    assert values["Kafka", test_content.SPEED] == "700 MB/s" and ("Kafka", test_content.ORDER) not in values
    assert values["RabbitMQ", test_content.SPEED] == "38 MB/s" and seen["plan"] == [], "what stands is kept, nothing is planned anew"
    assert RECHOSEN not in again["content"] and route_after_content(again) == "outline"


def test_a_request_in_words_goes_through_the_outline_when_sources_changed(monkeypatch):
    state = {**test_content._state(revise_rounds=1), "content": {"asked": "add the price", RECHOSEN: True}}
    out, _ = test_content._run(monkeypatch, state)
    assert route_after_content(out) == "outline"
    plain, _ = test_content._run(monkeypatch, {**state, "content": {"asked": "add the price"}})
    assert route_after_content(plain) == "compose"


def _outline(gone=(), *, evidence=test_outline.EVIDENCE, rewrite=False, sections=None):
    """The outline step after ``gone`` was left out."""
    old = sections or [("One", [0], [1, 2]), ("Two", [1], [3, 4]), ("Three", [2, 3], [5, 6, 7, 8])]
    state = test_outline._state(evidence=[n for n in evidence if n["source_id"] not in gone],
                                evidence_out=[n for n in evidence if n["source_id"] in gone])
    state["outline"] = {"sections": [{"title": t, "focus": "", "sub_qs": q, "note_ids": n} for t, q, n in old],
                        "changed_sections": [], **({"rewrite": True} if rewrite else {})}
    return outline_node(state)


def test_a_section_loses_the_note_without_a_model_call(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: pytest.fail("nothing new to place"))
    out = _outline({3, 8})
    assert test_outline._layout(out) == [("One", [0], [1, 2]), ("Two", [1], [4]), ("Three", [2, 3], [5, 6, 7])]
    assert out["outline"]["changed_sections"] == ["Two", "Three"] and "rewrite" not in out["outline"]


def test_a_section_with_no_note_left_goes_and_its_question_moves(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: pytest.fail("nothing new to place"))
    out = _outline({3, 4})
    assert test_outline._layout(out) == [("One", [0, 1], [1, 2]), ("Three", [2, 3], [5, 6, 7, 8])]
    assert out["outline"]["changed_sections"] == [], "its neighbour's text rests on what it rested on"
    first = _outline({1, 2})
    assert test_outline._layout(first) == [("Two", [1, 0], [3, 4]), ("Three", [2, 3], [5, 6, 7, 8])]


def test_words_with_a_choice_rewrite_every_section_of_the_outline(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: pytest.fail("nothing new to place"))
    assert _outline({3}, rewrite=True)["outline"]["changed_sections"] == ["One", "Two", "Three"]
    assert _outline(rewrite=True)["outline"]["changed_sections"] == ["One", "Two", "Three"], "nothing taken out"


def test_a_section_that_cites_it_is_written_anew_whatever_the_outline_says(monkeypatch):
    sections = [PRIOR_SECTIONS[0], PRIOR_SECTIONS[1], {"title": "C", "md": f"{WORDS[6]} [6]. {WORDS[3]} [3].", "note_ids": [6]}]
    state = _later(sections=sections, left_out=[S[3]], outline={"sections": [OUTLINE["sections"][0], OUTLINE["sections"][2]],
                                                                "changed_sections": []})
    seen = _llm(monkeypatch)
    out = compose_node({**state, **set_aside(state)})
    assert [t for t, _ in _writes(seen)] == ["C"] and "[3]" not in out["draft_md"]


def test_a_rewrite_that_fails_never_brings_the_old_text_back(monkeypatch):
    state = _later(left_out=[S[2]], outline={**OUTLINE, "changed_sections": ["A"]})
    _llm(monkeypatch, fail=lambda title, human: title == "A")
    out = compose_node({**state, **set_aside(state)})
    assert [s["title"] for s in out["sections"]] == ["B", "C"], "its notes went to the next section, as after a failed first write"
    assert WORDS[1].capitalize() in out["draft_md"] and WORDS[2].capitalize() not in out["draft_md"]


def _finish(monkeypatch, tmp_path, state) -> tuple[str, dict]:
    """The finished report of ``state`` → (its text, its evidence file)."""
    monkeypatch.setattr(config_mod, "get_settings", lambda: type("S", (), {"reports_root": tmp_path}))
    monkeypatch.setattr(nodes_mod, "markdown_to_pdf", lambda *a, **k: None)
    n = len(state["findings"])
    paths = report_builder_node({**state, "panel_verdict": {"verdict": "pass", "judged": n, "total": n,
                                                            "flagged_finding_ids": []}})["report_paths"]
    return Path(paths["md"]).read_text(encoding="utf-8"), json.loads(Path(paths["evidence"]).read_text(encoding="utf-8"))


def test_the_number_of_a_left_out_source_is_an_unknown_one(monkeypatch, tmp_path):
    sections = [{"title": "A", "md": f"{WORDS[1].capitalize()} [1][2].", "note_ids": [1]}]
    findings = [{**PRIOR_FINDINGS[0], "sentence": f"{WORDS[1].capitalize()} [1][2].", "source_ids": [1, 2]}]
    state = _later(sections=sections, findings=findings, left_out=[S[2]])
    md, evidence = _finish(monkeypatch, tmp_path, {**state, **set_aside(state), "content": None})
    report, notes = md.split("## Degradation notes")
    assert f"{WORDS[1].capitalize()} [1]." in report and "[2]" not in report and "s2.example" not in md
    assert 'cite: dropped left-out source id [2] in section "A"' in notes
    assert "_Research: 5 sources (1 left out by the reader) ·" in md
    assert [s["id"] for s in evidence["sources"]] == [1, 3, 4, 5, 6], "the others keep their numbers"
    assert 2 not in _ids(evidence["notes"])


def test_the_evidence_file_lists_every_source_when_none_is_left_out(tmp_path):
    write = lambda state: write_evidence(tmp_path / "e.json", state, findings=[], errors=[], degraded=False,   # noqa: E731
                                         tldr={"source": "omitted", "items": []}, engines={}, generated_at="t")
    assert len(write(_later())["sources"]) == len(FETCHED)


# ---------------------------------------------------------------------------
# The whole way: nothing of it is left
# ---------------------------------------------------------------------------

def _writers(monkeypatch, *, fail=lambda title: False):
    """Every role of the writing steps: a writer states each note it is shown, the table gets no new entry."""
    def said(human):
        return " ".join(f"{WORDS[int(i)].capitalize()} [{i}]." for i in re.findall(r"^\[(\d+)\] ", human, re.M))

    def reply(system, human):
        if system.startswith(SECTION_SYSTEM):
            if fail(re.search(r"^Section: (.+)$", human, re.M)[1]):
                raise DriverError("provider fake: boom")
            return said(human)
        if system.startswith(FLAT_SYSTEM):
            return said(human)
        if system in FILL_SYSTEMS.values():
            return json.dumps({"entries": []})
        assert system == EXTRACT_SYSTEM, system[:60]
        md = human.split("\n\n", 1)[1].rsplit("\n\nReturn the findings JSON.", 1)[0]
        return json.dumps({"findings": [{"claim": re.sub(r"\s*\[\d+\]", "", s).rstrip("."), "sentence": s, "confidence": "high",
                                         "source_ids": [int(x) for x in re.findall(r"\[(\d+)\]", s)]}
                                        for s in re.split(r"(?<=\.)\s+", md) if s.strip()]})
    return fake_llm(monkeypatch, reply)


TABLE = _content(_entry("Kafka", ORDER, "per partition", 1), _entry("RabbitMQ", ORDER, "per queue", 2),
                 _entry("Kafka", SPEED, "605 MB/s", 6), _entry("RabbitMQ", SPEED, "38 MB/s", 3), seen=6, code=False, samples=[])
QUIET = {"compose.analyst": False, "panel.grounding": False}


@pytest.mark.parametrize("how", ["apply", "words", "extend, and the added link cannot be read"])
@pytest.mark.parametrize("length", ["medium", "short"])
def test_a_source_left_out_is_gone_from_the_finished_report(monkeypatch, tmp_path, length, how):
    flat = {"outline": {"sections": [], "changed_sections": []}, "sections": [
        {"title": "Report", "md": " ".join(s["md"] for s in PRIOR_SECTIONS), "note_ids": [1, 2, 3, 4, 6]}],
        "findings": [{**f, "section": "Report"} for f in PRIOR_FINDINGS]}
    held = [{**s, "note_ids": [3, 4]} if s["title"] == "B" else s for s in OUTLINE["sections"]]       # every note has its section
    state = _later(content=TABLE, left_out=[S[2]], messages=[], length=length, run_config=make_run_config(length, **QUIET),
                   sources=[{"url": f["url"], "title": f["title"], "sub_qs": [0]} for f in FETCHED],
                   **(flat if length == "short" else {"outline": {"sections": held, "changed_sections": []}}))
    # the section that holds the source cannot be rewritten: the old text must not come back
    _writers(monkeypatch, fail=lambda title: title == "A")
    if how.startswith("extend"):
        added = {"url": "https://mine.example/p", "title": "Mine", "source": "appended-url", "pinned": True}
        state = {**state, "append_only": True, "sources": [*state["sources"], added]}
        monkeypatch.setattr(research_mod, "fetch_one_source", lambda src, **kw: (None, [f"research: {src['url']} timed out"]))
        state = _apply(state, extend_prep_node(state))
        state = _apply(state, research_mod.research_node(state))
        assert any("mine.example" in e for e in state["errors"])
    else:
        state["revision_notes"] = [REVISE_NOTE + (SOURCES_NOTE if how == "apply" else "shorter sentences")]
        state = _apply(state, revise_prep_node(state))
        assert route_after_revise_prep(state) == "content"
    state = _apply(state, content_node(state))
    assert route_after_content(state) == "outline"
    state = _apply(state, outline_node(state))
    state = _apply(state, compose_node(state))
    md, evidence = _finish(monkeypatch, tmp_path, state)
    told = json.dumps(evidence)
    for trace in ("[2]", "s2.example", WORDS[2], WORDS[2].capitalize(), "per queue"):
        assert trace not in md, f"{trace!r} is left in the report"
    for trace in ("s2.example", WORDS[2].capitalize(), "per queue"):
        assert trace not in told, f"{trace!r} is left in the evidence file"
    for i in (1, 3, 6):
        assert f"{WORDS[i].capitalize()} [{i}]" in md and f"\n{i}. [S{i}]" in md, f"source {i} stays, with its number"
    assert "| **Ordering** | per partition [1] |" in md

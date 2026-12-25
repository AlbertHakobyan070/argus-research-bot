"""The "At a glance" block on its way through the run: the pipeline's order, what the writers and the
coverage judge are shown, and the finished report (graph/graph.py, compose.py, panel.py, nodes.py).

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_glance_report.py -q
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from langgraph.runtime import Runtime

from argus.graph import nodes as nodes_mod
from argus.graph.compose import EXTRACT_SYSTEM, FLAT_SYSTEM, SECTION_SYSTEM, compose_node
from argus.graph.content import content_node
from argus.graph.panel import COVERAGE_SYSTEM, panel_node
from argus.graph.report_builder_helpers import render_degradation_notes

from helpers import fake_llm, judge_reply, make_run_config
from test_compose_reuse import _state as _compose_state
from test_cut_not_flag import _report, _state

ORDER, SPEED = "Ordering", "Throughput"


def _entry(option, criterion, value, source_id, claim=None, judged=True):
    return {"option": option, "criterion": criterion, "side": "", "reading": "", "value": value, "judged": judged,
            "evidence": [{"source_id": source_id, "claim": claim or f"{option} has {value}", "quote": "q"}]}


def _content(*entries, **over):
    return {"format": "comparison", "from": "comparison", "why": "", "block": "table", "options": ["Kafka", "RabbitMQ"],
            "also": {}, "criteria": [ORDER, SPEED], "forms": {}, "rejected": [], "seen": 3, "entries": list(entries) or [
                _entry("Kafka", ORDER, "per partition", 1), _entry("RabbitMQ", ORDER, "per queue", 2),
                _entry("Kafka", SPEED, "605 MB/s", 3), _entry("RabbitMQ", SPEED, "38 MB/s", 3)], **over}


# ---------------------------------------------------------------------------
# The finished report
# ---------------------------------------------------------------------------

def test_the_block_opens_the_report_after_the_tldr(monkeypatch, tmp_path):
    _, md, _, evidence, _ = _report(monkeypatch, tmp_path, _state(content=_content()))
    order = [md.index(f"\n## {h}\n") for h in ("TL;DR", "At a glance", "Mechanism", "Sources")]
    assert order == sorted(order)
    assert "| **Ordering** | per partition [1] | per queue [2] |" in md
    assert evidence["content"]["entries"][0]["evidence"] == [{"source_id": 1, "claim": "Kafka has per partition", "quote": "q"}]


def test_a_source_only_the_block_cites_is_listed(monkeypatch, tmp_path):
    state = _state(content=_content())
    state["sections"] = [{"title": "Usage", "md": "Teams use it for approvals [1].", "note_ids": [1]}]
    state["findings"] = [f for f in state["findings"] if f["id"] == "f7"]
    state["panel_verdict"] = {"judged": 1, "total": 1, "judge_verdicts": {"grounding": "pass"}}
    _, md, *_ = _report(monkeypatch, tmp_path, state)
    assert all(f"\n{i}. [" in md.split("## Sources")[1] for i in (1, 2, 3))


def test_an_entry_goes_with_the_finding_the_judge_rejected(monkeypatch, tmp_path):
    claim = "The pause keeps the state in a checkpoint"              # f1, flagged, source 2
    content = _content(*_content()["entries"][:3], _entry("RabbitMQ", SPEED, "in a checkpoint", 2, claim))
    out, md, *_ = _report(monkeypatch, tmp_path, _state(content=content))
    assert "in a checkpoint [2] |" not in md and "| **Throughput** | 605 MB/s [3] | – |" in md
    assert "[r1] format: left out 1 entry whose claim was cut from the text" in out["errors"]


def test_an_entry_goes_with_a_near_duplicate_of_the_rejected_finding(monkeypatch, tmp_path):
    """What is cut only because it shares a sentence with a rejected claim was supported: its entry stays."""
    from test_cut_not_flag import FINDINGS, _f
    twin = "The pause always keeps the whole state in a checkpoint"       # of f1, which the judge rejected
    entry = "A pause always keeps the whole graph state in one checkpoint"          # the twin's, not f1's
    shared = "Approvals wait for a person [1] and time out after a day [2]."
    state = _state(content=_content(_entry("Kafka", ORDER, "waits for a person", 1, "Approvals wait for a person"),
                                    _entry("RabbitMQ", ORDER, "in one checkpoint", 2, entry),
                                    _entry("Kafka", SPEED, "605 MB/s", 3), _entry("RabbitMQ", SPEED, "38 MB/s", 3)))
    state["sections"][1]["md"] = f"{twin} [2]. {shared}"
    state["findings"] = [dict(FINDINGS[1]), _f("f8", "Usage", f"{twin} [2].", [2]),
                         _f("f9", "Usage", shared, [1], "Approvals wait for a person"),
                         _f("f10", "Usage", shared, [2], "Approvals time out after a day")]
    state["panel_verdict"] = {"flagged_finding_ids": ["f1", "f10"], "judged": 4, "total": 4, "judge_verdicts": {"grounding": "revise"}}
    out, md, *_ = _report(monkeypatch, tmp_path, state)
    assert [f["status"] for f in out["findings"]] == ["cut"] * 4
    assert "| **Ordering** | waits for a person [1] | – |" in md
    assert "[r1] format: left out 1 entry whose claim was cut from the text" in out["errors"]


def test_what_the_block_could_not_show_stands_in_the_notes(monkeypatch, tmp_path):
    out, md, *_ = _report(monkeypatch, tmp_path, _state(content=_content(
        _entry("Kafka", ORDER, "per partition", 1), _entry("Kafka", SPEED, "605 MB/s", 3))))
    line = "[r1] format: table → list: checked evidence on Kafka only"
    assert line in out["errors"] and "table → list: checked evidence on Kafka only" in render_degradation_notes([line], 1)
    assert "## At a glance" in md and "- **Ordering**: per partition [1]" in md


def test_no_block_no_heading(monkeypatch, tmp_path):
    for content in (None, _content(block=None, entries=[])):
        _, md, *_ = _report(monkeypatch, tmp_path, _state(content=content))
        assert "At a glance" not in md


def test_a_table_the_formatting_would_break_becomes_a_list(monkeypatch, tmp_path):
    real = nodes_mod.autoformat
    monkeypatch.setattr(nodes_mod, "autoformat", lambda md: real(md).replace("| per queue [2] |", "| per | queue [2] |"))
    out, md, *_ = _report(monkeypatch, tmp_path, _state(content=_content()))
    assert "- **Ordering**: per queue [2]" in md and "|---|" not in md
    assert any("the table did not survive the report's formatting" in e for e in out["errors"])


# ---------------------------------------------------------------------------
# The writers and the coverage judge
# ---------------------------------------------------------------------------

def _prompts(monkeypatch, state, node=compose_node) -> dict[str, list[str]]:
    seen: dict[str, list[str]] = {}

    def reply(system, human):
        seen.setdefault(next((s for s in (SECTION_SYSTEM, FLAT_SYSTEM, EXTRACT_SYSTEM, COVERAGE_SYSTEM)
                              if system.startswith(s)), "judge"), []).append(human)
        if system.startswith(EXTRACT_SYSTEM):
            return '{"findings": []}'
        if system.startswith(COVERAGE_SYSTEM):
            return '{"verdict": "pass", "weak_sections": [], "missing_sub_qs": [], "notes": []}'
        return ("Graphs pause at interrupts and go on when they are resumed [1]." if system.startswith((SECTION_SYSTEM, FLAT_SYSTEM))
                else judge_reply(human))

    fake_llm(monkeypatch, reply)
    node(state)
    return seen


def test_section_writers_see_the_block_and_the_form_of_their_answers(monkeypatch):
    state = _compose_state(content=_content(forms={"0": "steps", "2": "bullets"}))
    first, second, third = sorted(_prompts(monkeypatch, state)[SECTION_SYSTEM], key=lambda h: h.index("Section: ") and h)
    assert "- A? (answer as numbered steps)" in first and "- B?\n" in second and "- C? (answer as a bulleted list)" in third
    assert "| **Ordering** | per partition [1] | per queue [2] |" in first
    assert "do not repeat it" in first.split("| **Ordering**")[0]
    assert "never write that the evidence lacks what it states" in first.split("| **Ordering**")[0]


def test_a_writer_is_told_that_the_table_a_revise_asks_for_is_made(monkeypatch):
    state = _compose_state(content=_content())
    assert "write none" not in _prompts(monkeypatch, state)[SECTION_SYSTEM][0]
    human = _prompts(monkeypatch, {**state, "revision_notes": ["USER REVISION REQUEST: make it a table"]})[SECTION_SYSTEM][0]
    assert "what the revision notes ask of a table or a diagram is done there, write none):\n" in human


def test_the_flat_writer_sees_them_too_and_its_formats_emphasis(monkeypatch):
    state = _compose_state(outline={"sections": [], "changed_sections": []}, content=_content(forms={"1": "steps"}),
                           run_config=make_run_config("short"), length="short")
    state["brief"] = {**state["brief"], "archetype": "tradeoffs"}
    human = _prompts(monkeypatch, state)[FLAT_SYSTEM][0]
    assert "per partition [1]" in human and "- B? (answer as numbered steps)" in human and "- A?" not in human
    assert "give the drawbacks as much room as the advantages" in human


def test_the_analyst_sees_it_as_well(monkeypatch):
    from argus.graph.insight import analyst_node
    state = _state(content=_content(), run_config=make_run_config("medium"))
    seen = []
    fake_llm(monkeypatch, lambda system, human: seen.append(human) or "### Key takeaways\n\n- Kafka is fast [3].")
    analyst_node(state)
    assert "| **Throughput** | 605 MB/s [3] | 38 MB/s [3] |" in seen[0]


def test_a_writers_table_is_written_as_a_list(monkeypatch):
    """Its rows would be no sentences: the judge could reject one, and nothing could cut it."""
    def reply(system, human):
        if system.startswith(EXTRACT_SYSTEM):
            return '{"findings": []}'
        return "What each broker does:\n\n| Broker | Order |\n|---|---|\n| Kafka | per partition [1] |\n| RabbitMQ | per queue [2] |"
    fake_llm(monkeypatch, reply)
    out = compose_node(_compose_state())
    assert "- **Kafka**: Order: per partition [1]\n- **RabbitMQ**: Order: per queue [2]" in out["sections"][0]["md"]
    assert "|" not in out["draft_md"]


def test_without_a_block_a_prompt_names_none(monkeypatch):
    human = _prompts(monkeypatch, _compose_state(content=None))[SECTION_SYSTEM][0]
    assert "SHOWN" not in human and "(answer as" not in human


def test_the_coverage_judge_is_shown_the_block(monkeypatch):
    state = _state(content=_content(), run_config=make_run_config("medium"))
    prompt = _prompts(monkeypatch, state, panel_node)[COVERAGE_SYSTEM][0]
    assert "### At a glance\n" in prompt and "605 MB/s" in prompt


def test_two_options_are_two_things_when_near_duplicates_are_cut(monkeypatch, tmp_path):
    """The options count as names beside the brief's entities (quarantine.differ)."""
    from test_cut_not_flag import _f
    text = "Kafka guarantees the order of messages in one lane [1]. Pulsar guarantees the order of messages in one lane [1]."
    state = _state(brief={"sub_questions": [{"q": "a"}], "options": ["Kafka", "Pulsar"]}, sections=[
        {"title": "Usage", "md": text, "note_ids": [1]}], findings=[
        _f("f0", "Usage", "Kafka guarantees the order of messages in one lane [1].", [1]),
        _f("f1", "Usage", "Pulsar guarantees the order of messages in one lane [1].", [1])],
        panel_verdict={"flagged_finding_ids": ["f0"], "judged": 2, "total": 2, "judge_verdicts": {"grounding": "revise"}})
    out, md, *_ = _report(monkeypatch, tmp_path, state)
    assert [f["status"] for f in out["findings"]] == ["cut", "kept"]


# ---------------------------------------------------------------------------
# The user's view of the step
# ---------------------------------------------------------------------------

def test_the_progress_card_names_the_step():
    from argus.bot.progress import RunEvent, describe
    fields = {"seq": 1, "ts": 0.0, "run_id": "r", "node": "content", "kind": "content"}
    fields = {k: v for k, v in fields.items() if k in RunEvent.__dataclass_fields__}
    assert describe(RunEvent(**fields, data={"format": "Comparison", "options": ["Kafka", "RabbitMQ"], "criteria": [ORDER]})) == (
        "Comparison: Kafka, RabbitMQ by Ordering")
    assert describe(RunEvent(**fields, data={"format": "Pros and cons", "options": ["Kafka"], "criteria": []})) == (
        "Pros and cons: Kafka")
    assert describe(RunEvent(**fields, data={"format": "Comparison", "entries": 5, "rejected": 1})) == (
        "Comparison: 5 checked entries, 1 rejected")
    assert describe(RunEvent(**fields, data={"format": "Comparison", "entries": 3, "rejected": 1, "unjudged": 2})) == (
        "Comparison: 3 checked entries, 1 rejected, 2 not checked")


def test_entries_without_a_verdict_are_not_called_checked(monkeypatch):
    from test_content import _run, _state as _run_state
    events = []
    monkeypatch.setattr("argus.graph.content._emit", lambda runtime, data: events.append(data))
    out, _ = _run(monkeypatch, _run_state(config={"panel.grounding": False}))
    assert events[-1] == {"format": "Comparison", "entries": 0, "rejected": 0, "unjudged": 6}
    assert out["messages"][0]["content"] == "🧩 Comparison: 0 checked entries, 6 not checked, for Kafka, RabbitMQ."


def test_the_step_streams_its_events(monkeypatch):
    events = []
    monkeypatch.setattr("argus.graph.content._fill", lambda *a: ([], []))
    fake_llm(monkeypatch, lambda system, human: json.dumps({"format": "comparison", "options": ["Kafka", "RabbitMQ"], "criteria": [ORDER]}))
    note = {"source_id": 1, "source_url": "u", "title": "t", "sub_qs": [0], "relevance": 4, "claims": [
        {"text": "Kafka and RabbitMQ differ", "quote": "q", "quote_verified": True}] * 2}
    content_node({"user_request": "Kafka vs RabbitMQ", "run_config": make_run_config("short"), "evidence": [note], "fetched": [],
                  "brief": {"sub_questions": [{"q": "a"}], "options": ["Kafka", "RabbitMQ"], "archetype": "comparison"}},
                 Runtime(stream_writer=events.append))
    assert [(e["kind"], e["node"]) for e in events] == [("content", "content")] * 2
    assert events[0]["data"]["options"] == ["Kafka", "RabbitMQ"] and events[1]["data"]["entries"] == 0

"""The content step (graph/content.py): the evidence decides what a report shows beside its prose,
and every entry of a table, a pros-and-cons list or a scorecard is checked by code and by the judge.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_content.py -q
"""
from __future__ import annotations

import json
import re

import pytest

from argus import llm
from argus.graph import content as content_mod
from argus.graph.content import FILL_SYSTEMS, PLAN_SYSTEM, _named, content_node
from argus.graph.panel import GROUNDING_SYSTEM

from helpers import fake_llm, judge_reply, make_run_config

ORDER, SPEED, LICENSE = "Message ordering", "Throughput", "License"


def _note(source_id, *claims, title="A page", relevance=4, verified=True):
    return {"source_id": source_id, "source_url": f"https://s{source_id}.example/a", "title": title, "sub_qs": [0],
            "relevance": relevance, "claims": [{"text": c, "quote": f"“{c}”", "quote_verified": verified} for c in claims]}


EVIDENCE = [
    _note(1, "Kafka keeps the order of messages within a partition", "Kafka reached 605 MB/s in the benchmark"),
    _note(2, "RabbitMQ keeps the order of messages within a queue", "RabbitMQ reached 38 MB/s in the benchmark"),
    _note(3, "Kafka is released under the Apache License 2.0", "RabbitMQ is released under the MPL 2.0"),
]
BRIEF = {"summary": "s", "archetype": "comparison", "options": ["Kafka", "RabbitMQ"],
         "criteria": [ORDER, SPEED, LICENSE],
         "sub_questions": [{"q": "How do they order messages?"}, {"q": "How fast are they?"}]}


def _state(evidence=EVIDENCE, *, length="short", config=None, brief=None, **extra):
    brief = {**BRIEF, **(brief or {})}                              # its format is the one the words ask for, unless it says so
    return {"user_request": "Kafka vs RabbitMQ", "run_config": make_run_config(length, **(config or {})),
            "brief": {"worded": brief["archetype"], **brief}, "evidence": evidence, "fetched": [], **extra}


def _line(human: str, words: str) -> int:
    """The number of the evidence line holding ``words`` in a fill prompt."""
    return next(int(ln[1:ln.index("]")]) for ln in human.splitlines() if ln.startswith("[") and words in ln)


CELLS = {"Kafka": [(1, "within a partition", "within a partition"), (2, "605 MB/s", "605 MB/s"),
                   (3, "Apache 2.0", "Apache License")],
         "RabbitMQ": [(1, "within a queue", "within a queue"), (2, "38 MB/s", "38 MB/s"), (3, "MPL 2.0", "MPL")]}


def _cells(human: str) -> str:
    option = next(o for o in CELLS if f"Option: {o}" in human)
    return json.dumps({"entries": [{"criterion": c, "value": v, "lines": [_line(human, words)]}
                                   for c, v, words in CELLS[option] if words in human]})


def _run(monkeypatch, state, *, plan=None, fill=_cells, judge=judge_reply):
    """The node on fake replies → (what it returns, the prompts of each role)."""
    seen = {"plan": [], "fill": [], "judge": []}

    def reply(system, human):
        if system == PLAN_SYSTEM:
            seen["plan"].append(human)
            return plan if isinstance(plan, str) else json.dumps({"format": "comparison", "why": "w", "options": [],
                                                                  "criteria": [], "forms": {}, **(plan or {})})
        if system in FILL_SYSTEMS.values():
            seen["fill"].append(human)
            return fill(human)
        assert system == GROUNDING_SYSTEM
        seen["judge"].append(human)
        return judge(human)

    fake_llm(monkeypatch, reply)
    return content_node(state), seen


def _values(out) -> dict:
    return {(e["option"], e["criterion"] or e["side"]): e["value"] for e in out["content"]["entries"]}


def test_the_users_criteria_are_the_only_ones(monkeypatch):
    config = {"compose.format": "comparison", "compose.criteria": [SPEED, "Price"]}
    out, seen = _run(monkeypatch, _state(config=config), plan={"criteria": [LICENSE]}, fill=lambda human: json.dumps({"entries": []}))
    assert out["content"]["criteria"] == [SPEED, "Price"]
    assert f"Criteria the user set, keep exactly these: {SPEED}; Price" in seen["plan"][0]


# ---------------------------------------------------------------------------
# Filling, checking, judging
# ---------------------------------------------------------------------------

def test_a_comparison_is_filled_from_the_evidence_and_judged(monkeypatch):
    out, seen = _run(monkeypatch, _state())
    content = out["content"]
    assert (content["format"], content["block"]) == ("comparison", "table")
    assert content["options"] == ["Kafka", "RabbitMQ"] and content["criteria"] == [ORDER, SPEED, LICENSE]
    assert _values(out)["Kafka", SPEED] == "605 MB/s" and len(content["entries"]) == 6
    entry = next(e for e in content["entries"] if e["option"] == "RabbitMQ" and e["criterion"] == LICENSE)
    assert entry["judged"] is True and entry["evidence"] == [{
        "source_id": 3, "claim": "RabbitMQ is released under the MPL 2.0",
        "quote": "“RabbitMQ is released under the MPL 2.0”"}]
    assert len(seen["plan"]) == 1 and len(seen["fill"]) == 2 and len(seen["judge"]) == 1
    assert {c["role"] for c in out["model_calls"]} == {"content.plan", "content.fill", "panel.grounding"}
    assert out["errors"] == []


def test_an_option_is_filled_only_from_lines_about_it(monkeypatch):
    evidence = [*EVIDENCE, _note(4, "It keeps every message for a week", title="Kafka retention explained"),
                _note(5, "It is easy to run", title="Kafka vs RabbitMQ"),
                _note(6, "Kafka loses messages", verified=False), _note(7, "Kafka was forked", verified=None),
                _note(8, "Kafka has a mascot", relevance=1)]
    _, seen = _run(monkeypatch, _state(evidence))
    kafka = next(h for h in seen["fill"] if "Option: Kafka" in h)
    assert "within a partition" in kafka and "within a queue" not in kafka
    assert "keeps every message for a week" in kafka, "the page's title says what the line is about"
    assert "easy to run" not in kafka, "a title that names both says nothing"
    assert "loses messages" not in kafka and "was forked" not in kafka, "no quote found on the page"
    assert "mascot" not in kafka, "not relevant enough for a writer"


@pytest.mark.parametrize("raw,why", [
    ({"criterion": 2, "value": "650 MB/s", "lines": "605"}, "650"),
    ({"criterion": 2, "value": "605 MB/s", "lines": [99]}, "line"),
    ({"criterion": 2, "value": "605 MB/s", "lines": []}, "line"),
    ({"criterion": 2, "value": "605 MB/s in the benchmark of the vendor, measured on three brokers with one topic of "
                               "a hundred partitions", "lines": "605"}, "too long"),
    ({"criterion": 2, "value": "see https://x.example", "lines": "605"}, "link"),
    ({"criterion": 2, "value": "Not stated in the sources", "lines": "605"}, "no value"),
    ({"criterion": 2, "value": "", "lines": "605"}, "no value"),
])
def test_code_rejects_what_the_evidence_does_not_carry(monkeypatch, raw, why):
    def fill(human):
        if "Option: Kafka" not in human:
            return _cells(human)
        lines = [_line(human, raw["lines"])] if isinstance(raw["lines"], str) else raw["lines"]
        return json.dumps({"entries": [{**raw, "lines": lines}]})
    out, seen = _run(monkeypatch, _state(), fill=fill)
    assert ("Kafka", SPEED) not in _values(out) and ("RabbitMQ", SPEED) in _values(out)
    asked_again = [h for h in seen["fill"] if "Option: Kafka" in h]
    assert len(asked_again) == 2 and why in asked_again[1].split("Rejected")[1]
    assert [r["option"] for r in out["content"]["rejected"]] == ["Kafka"]


@pytest.mark.parametrize("claim,value", [
    ("Kafka needs two copies of the log", "2 copies"),
    ("Kafka cut the cost by half", "50% lower cost"),
    ("Kafka stores 1.2 billion events", "1,200 million events"),
    ("Kafka holds 10,000 topics", "10k topics"),
    ("Kafka 4 dropped ZooKeeper", "no ZooKeeper since 4.0"),
])
def test_a_number_may_be_written_another_way(monkeypatch, claim, value):
    out, _ = _run(monkeypatch, _state([*EVIDENCE, _note(4, claim)]), fill=lambda human: json.dumps({"entries": [
        {"criterion": 2, "value": value, "lines": [_line(human, claim)]}]}) if "Option: Kafka" in human else _cells(human))
    assert _values(out)["Kafka", SPEED] == value


def test_a_value_a_little_longer_than_asked_for_is_no_loss(monkeypatch):
    """The prompt says 60 characters, a cell has room for more: "95 characters, at most 90" cost three good entries."""
    value = "605 MB/s in the benchmark of the vendor, measured on three brokers"
    out, seen = _run(monkeypatch, _state(brief={"options": ["Kafka"], "archetype": "evaluation", "criteria": [SPEED]}),
                     plan={"format": "evaluation"}, fill=lambda human: json.dumps({"entries": [
                         {"criterion": 1, "value": value + ", " + "x" * 40, "lines": [_line(human, "605")]}]}))
    assert len(out["content"]["entries"]) == 1 and len(value) + 42 > 90


def test_unknown_criteria_and_replies_that_are_no_entries_are_ignored(monkeypatch):
    out, _ = _run(monkeypatch, _state(), fill=lambda human: json.dumps({"entries": [
        "x", {"criterion": 9, "value": "605 MB/s", "lines": [1]}, {"value": "605 MB/s", "lines": [1]},
        {"criterion": "1", "value": " in order\n **always** [3]", "lines": ["1"]}]}))
    assert set(_values(out).values()) == {"in order always"}, "a number sent as text counts, markup and citations go"


def test_a_rejected_entry_is_asked_for_once_more_and_the_repair_is_judged(monkeypatch):
    def judge(human):
        wrong = [ln[1:ln.index("]")] for ln in human.splitlines() if "Kafka — Message ordering: globally" in ln]
        return judge_reply(human, wrong, "only within a partition")

    def fill(human):
        if "Option: Kafka" in human and "Rejected" not in human:
            return json.dumps({"entries": [{"criterion": 1, "value": "globally ordered", "lines": [1]},
                                           {"criterion": 2, "value": "605 MB/s", "lines": [_line(human, "605")]}]})
        return _cells(human)
    out, seen = _run(monkeypatch, _state(), fill=fill, judge=judge)
    again = next(h for h in seen["fill"] if "Rejected" in h)
    assert "globally ordered" in again and "only within a partition" in again
    assert _values(out)["Kafka", ORDER] == "within a partition"
    assert SPEED not in again and LICENSE in again, "all that is still empty is asked for, nothing that stands"
    assert len(out["content"]["entries"]) == 6
    assert len(seen["fill"]) == 3 and out["content"]["rejected"] == []
    assert len(seen["judge"]) == 3, "the entries, the rejected one again, its repair"


def test_what_is_rejected_twice_stays_empty_and_is_on_record(monkeypatch):
    def judge(human):
        return judge_reply(human, [ln[1:ln.index("]")] for ln in human.splitlines() if "Kafka — Throughput" in ln], "no")
    out, seen = _run(monkeypatch, _state(), judge=judge)
    assert ("Kafka", SPEED) not in _values(out) and len(out["content"]["entries"]) == 5
    assert out["content"]["rejected"] == [{"option": "Kafka", "criterion": SPEED, "side": "", "value": "605 MB/s",
                                           "reason": "no"}]
    assert len(seen["fill"]) == 3, "two for the options, one repair, never a third round"


def test_the_judge_sees_an_entry_beside_its_own_lines_only(monkeypatch):
    _, seen = _run(monkeypatch, _state())
    prompt = seen["judge"][0]
    assert "Kafka — Message ordering: within a partition" in prompt
    first = prompt.split("CITED SOURCES:")[1].split("\n[2]")[0]
    assert "order of messages within a partition" in first and "605" not in first


def test_without_a_judge_the_entries_say_so(monkeypatch):
    out, seen = _run(monkeypatch, _state(config={"panel.grounding": False}))
    assert seen["judge"] == [] and {e["judged"] for e in out["content"]["entries"]} == {None}
    out, _ = _run(monkeypatch, _state(), judge=lambda human: "no JSON at all")
    assert len(out["content"]["entries"]) == 6 and {e["judged"] for e in out["content"]["entries"]} == {None}
    assert any("panel.grounding glance batch 1" in e for e in out["errors"])


def test_one_option_that_cannot_be_filled_does_not_stop_the_others(monkeypatch):
    out, _ = _run(monkeypatch, _state(), fill=lambda human: "no JSON" if "Option: Kafka" in human else _cells(human))
    assert {o for o, _ in _values(out)} == {"RabbitMQ"}
    assert any(e.startswith("[r1] skip: content.fill Kafka (") for e in out["errors"])


@pytest.mark.parametrize("differs,kept", [(True, ["605 MB/s", "420 MB/s"]), (False, ["605 MB/s"])])
def test_a_cell_has_a_second_value_only_where_sources_disagree(monkeypatch, differs, kept):
    evidence = [*EVIDENCE, _note(4, "Kafka reached 420 MB/s in our test"), _note(5, "Kafka reached 300 MB/s here")]

    def fill(human):
        if "Option: Kafka" not in human:
            return _cells(human)
        return json.dumps({"entries": [{"criterion": 2, "value": f"{v} MB/s", "lines": [_line(human, v)], "differs": differs}
                                       for v in ("605", "605", "420", "300")]})
    out, _ = _run(monkeypatch, _state(evidence), fill=fill)
    assert [e["value"] for e in out["content"]["entries"] if e["option"] == "Kafka"] == kept


# ---------------------------------------------------------------------------
# Which format, which options, which criteria
# ---------------------------------------------------------------------------

def test_a_format_the_user_asked_for_stands_and_auto_may_change(monkeypatch):
    out, _ = _run(monkeypatch, _state(), plan={"format": "none"})
    assert out["content"]["format"] == "comparison" and "brief" not in out
    out, _ = _run(monkeypatch, _state(brief={"worded": ""}, config={"compose.format": "comparison"}), plan={"format": "none"})
    assert out["content"]["format"] == "comparison"

    out, seen = _run(monkeypatch, _state(brief={"worded": ""}), plan={"format": "none", "why": "It is\none story."})
    assert out["content"]["block"] is None and out["content"]["entries"] == [] and seen["fill"] == []
    assert out["brief"]["archetype"] == "explainer"
    assert out["errors"] == ["[r1] format: comparison → explainer (It is one story.)"]


def test_a_choice_let_go_leaves_the_words_of_the_request(monkeypatch):
    """Pros and cons in the command, Auto on the plan card: the brief holds them still, its words want a comparison."""
    let_go = {"archetype": "tradeoffs", "worded": "comparison"}
    for length in ("short", "tldr"):
        out, _ = _run(monkeypatch, _state(length=length, brief=let_go), plan={"format": "none"})
        assert (out["content"]["format"], len(out["content"]["entries"])) == ("comparison", 6)
        assert out["brief"]["archetype"] == "comparison"
    out, _ = _run(monkeypatch, _state([_note(1, "Kafka is fast", verified=None)], brief=let_go))
    assert out["errors"] == ["[r1] format: table → prose: no claim with a quote found in its source"]


def test_the_planner_can_give_an_explainer_a_table(monkeypatch):
    out, _ = _run(monkeypatch, _state(brief={"worded": "", "archetype": "explainer", "options": [], "criteria": []}),
                  plan={"options": [{"name": "Kafka", "also": []}, "RabbitMQ", {"name": "Pulsar"}, {"name": "Kafka"}],
                        "criteria": [ORDER, SPEED, LICENSE]})
    assert out["content"]["options"] == ["Kafka", "RabbitMQ"], "Pulsar is in no line of the evidence"
    assert out["brief"]["archetype"] == "comparison" and out["content"]["from"] == "explainer"
    assert len(out["content"]["entries"]) == 6
    assert out["brief"]["options"] == ["Kafka", "RabbitMQ"] and out["brief"]["criteria"] == [ORDER, SPEED, LICENSE]


def test_the_users_choice_of_a_format_the_brief_did_not_plan(monkeypatch):
    out, _ = _run(monkeypatch, _state(brief={"worded": "", "archetype": "explainer", "options": [], "criteria": []},
                                      config={"compose.format": "comparison"}),
                  plan={"format": "none", "options": ["Kafka", "RabbitMQ"], "criteria": [ORDER, SPEED, LICENSE]})
    assert out["brief"]["archetype"] == "comparison" and len(out["content"]["entries"]) == 6


def test_a_table_needs_two_things_to_compare(monkeypatch):
    out, seen = _run(monkeypatch, _state(brief={"options": []}), plan={"options": ["Pulsar"]})
    assert out["content"]["block"] is None and seen["fill"] == []
    assert out["errors"] == ["[r1] format: table → prose: nothing to compare is named in the evidence"]


def test_a_comparison_of_one_thing_becomes_an_evaluation(monkeypatch):
    out, _ = _run(monkeypatch, _state(brief={"options": ["Kafka"]}), plan={"options": ["Pulsar"]})
    assert (out["content"]["format"], out["content"]["block"]) == ("evaluation", "scorecard")
    assert out["brief"]["archetype"] == "evaluation" and len(out["content"]["entries"]) == 3
    assert out["errors"] == ["[r1] format: comparison → evaluation: only Kafka is named in the evidence"]


def test_other_names_of_an_option_count_and_only_its_own(monkeypatch):
    evidence = [*EVIDENCE, _note(4, "RMQ needs Erlang"), _note(5, "The broker is written in Java")]
    out, seen = _run(monkeypatch, _state(evidence), plan={"options": [
        {"name": "Kafka", "also": ["RabbitMQ", "broker", "KFK"]}, {"name": "RabbitMQ", "also": ["RMQ", 5]}]})
    assert out["content"]["also"] == {"RabbitMQ": ["RMQ"]}, "another option, a plain word and an unused name are none"
    assert "needs Erlang" in next(h for h in seen["fill"] if "Option: RabbitMQ" in h)


def test_an_option_counts_under_the_name_the_pages_use(monkeypatch):
    evidence = [_note(1, "Kafka keeps the order", "Kafka reached 605 MB/s"), _note(2, "RMQ keeps the order", "RMQ reached 38 MB/s")]
    out, seen = _run(monkeypatch, _state(evidence, brief={"options": ["Kafka"]}), plan={"options": [
        "Kafka", {"name": "RabbitMQ (the message broker)", "also": ["RMQ"]}]}, fill=lambda human: '{"entries": []}')
    assert out["content"]["options"] == ["Kafka", "RabbitMQ (the message broker)"]
    assert "at least two" in seen["plan"][0], "the planner is told that one is missing"
    assert "RMQ reached 38 MB/s" in next(h for h in seen["fill"] if "Option: RabbitMQ" in h)


def test_a_name_inside_another_takes_none_of_its_lines(monkeypatch):
    evidence = [_note(1, "Cigarettes are smoked by 50% of men", "Filtered cigarettes sell best"),
                _note(2, "E-cigarettes are used by 9.7% of students", "Electronic cigarettes are taxed alike")]
    out, seen = _run(monkeypatch, _state(evidence, brief={"options": ["cigarettes", "e-cigarettes"]}), plan={"options": [
        {"name": "e-cigarettes", "also": ["Electronic cigarettes"]}, {"name": "cigarettes", "also": ["Filtered cigarettes"]}]},
        fill=lambda human: '{"entries": []}')
    assert out["content"]["also"] == {"e-cigarettes": ["Electronic cigarettes"]}, "a kind of a thing is no other name of it"
    plain = next(h for h in seen["fill"] if "Option: cigarettes" in h)
    assert "sell best" in plain and "taxed alike" not in plain and "9.7%" not in plain


def test_the_plans_criteria_come_first_and_the_evidence_may_add(monkeypatch):
    out, _ = _run(monkeypatch, _state(brief={"criteria": [ORDER]}), plan={"criteria": [SPEED, "message ordering", LICENSE]})
    assert out["content"]["criteria"] == [ORDER, SPEED, LICENSE]


def test_a_criterion_in_other_words_is_no_second_one(monkeypatch):
    out, _ = _run(monkeypatch, _state(brief={"criteria": ["reasoning accuracy on small models", "read speed"]}), plan={
        "criteria": ["small-model reasoning accuracy", "write speed", "the reading speed", "license"]})
    assert out["content"]["criteria"] == ["reasoning accuracy on small models", "read speed", "write speed", "license"]


def test_a_shorter_name_of_a_criterion_is_no_second_one(monkeypatch):
    offered = ["Memory cost", "Accuracy on small models", "Cost"]
    out, _ = _run(monkeypatch, _state(brief={"criteria": ["Memory cost per parameter", "Accuracy"]}), plan={"criteria": offered},
                  fill=lambda human: json.dumps({"entries": []}))
    assert out["content"]["criteria"] == ["Memory cost per parameter", "Accuracy", "Accuracy on small models", "Cost"]


@pytest.mark.parametrize("options,room", [(["Kafka"], 5), (["Kafka", "RabbitMQ"], 4), (["Kafka", "RabbitMQ", "NATS"], 3)])
def test_the_more_options_the_fewer_points_each(monkeypatch, options, room):
    """Five for and five against each of four options are no glance."""
    points = [f"Kafka keeps its {w} messages in order" for w in ("small", "urgent", "compressed", "encrypted", "replicated", "archived")]
    out, seen = _run(monkeypatch, _state([_note(k, p) for k, p in enumerate(points, start=1)],
                                         brief={"archetype": "tradeoffs", "options": options}), plan={"format": "tradeoffs"},
                     fill=lambda human: json.dumps({"entries": [{"side": "for", "value": p, "lines": [_line(human, p)]} for p in points]}))
    assert f"at most {room} points each" in seen["fill"][0] and len(out["content"]["entries"]) == room


def test_a_planner_that_fails_leaves_the_plan_made_before_the_research(monkeypatch):
    out, _ = _run(monkeypatch, _state(), plan="no JSON")
    assert len(out["content"]["entries"]) == 6
    assert out["errors"][0].startswith("[r1] degrade: content.plan → format_of_the_brief (")


def test_no_step_for_prose_only_and_for_a_tldr_nobody_shaped(monkeypatch):
    for state in (_state(config={"compose.format": "plain"}), _state(length="tldr", brief={"worded": ""})):
        out, seen = _run(monkeypatch, state)
        assert out["content"] is None and seen == {"plan": [], "fill": [], "judge": []}
    out, _ = _run(monkeypatch, _state(length="tldr"))
    assert len(out["content"]["entries"]) == 6, "the user asked for a comparison"


def test_no_verified_evidence_means_prose(monkeypatch):
    out, seen = _run(monkeypatch, _state([_note(1, "Kafka is fast", verified=None)]))
    assert out["content"]["block"] is None and seen == {"plan": [], "fill": [], "judge": []}
    assert out["errors"] == ["[r1] format: table → prose: no claim with a quote found in its source"]


def test_the_form_of_each_answer(monkeypatch):
    out, _ = _run(monkeypatch, _state(brief={"archetype": "howto"}), plan={
        "format": "none", "steps": [0, "x", 9], "bullets": "1"})
    assert out["content"]["forms"] == {"0": "steps"}, "prose is the default, and there are two sub-questions"
    assert out["content"]["block"] is None and out["content"]["format"] == "howto"
    many = [{"q": f"Question {k}?"} for k in range(6)]
    out, _ = _run(monkeypatch, _state(brief={"sub_questions": many}), plan={"steps": [1], "bullets": [3, 1, 0, 4, 5]})
    assert out["content"]["forms"] == {"1": "steps", "3": "bullets", "0": "bullets"}, "a report of nothing but lists is none"


# ---------------------------------------------------------------------------
# Pros and cons, evaluation
# ---------------------------------------------------------------------------

def test_pros_and_cons_have_a_side_and_no_point_twice(monkeypatch):
    evidence = [_note(1, "Each service is deployed on its own", "Teams release without waiting for others"),
                _note(2, "Calls over the network fail and need retries")]

    def fill(human):
        assert "Criteria" not in human
        return json.dumps({"entries": [
            {"side": "for", "value": "Each service is deployed on its own", "lines": [1]},
            {"side": "For", "value": "Each service gets deployed on its own", "lines": [1]},
            {"side": "against", "value": "Network calls fail and need retries", "lines": [3]},
            {"side": "neutral", "value": "It is an architecture", "lines": [1]}]})
    out, seen = _run(monkeypatch, _state(evidence, brief={"archetype": "tradeoffs", "options": ["microservices"], "criteria": []}),
                     plan={"format": "tradeoffs"}, fill=fill)
    assert out["content"]["block"] == "sides"
    assert _values(out) == {("microservices", "for"): "Each service is deployed on its own",
                            ("microservices", "against"): "Network calls fail and need retries"}
    assert "A drawback of microservices: Network calls fail" in seen["judge"][0]


def test_a_point_for_an_option_does_not_say_that_another_is_better(monkeypatch):
    """Seen in a real run: "AdamW generalizes better than Adam" as an advantage of Adam. The judge let it through."""
    evidence = [_note(1, "AdamW generalizes better than Adam with L2", "Adam trains faster than SGD")]

    def fill(human):
        if "Option: Adam\n" not in human:
            return json.dumps({"entries": [{"side": "for", "value": "Generalizes better than Adam with L2", "lines": [1]}]})
        return json.dumps({"entries": [{"side": side, "value": value, "lines": [_line(human, value[:6])]} for side, value in [
            ("for", "AdamW generalizes better than Adam with L2"), ("for", "AdamW outperforms plain Adam"),
            ("for", "Adam trains faster than SGD"),
            ("against", "AdamW generalizes better than Adam with L2")]]})
    out, seen = _run(monkeypatch, _state(evidence, brief={"archetype": "tradeoffs", "options": ["Adam", "AdamW"], "criteria": []}),
                     plan={"format": "tradeoffs"}, fill=fill)
    assert [(e["option"], e["side"], e["value"]) for e in out["content"]["entries"]] == [
        ("Adam", "for", "Adam trains faster than SGD"), ("Adam", "against", "AdamW generalizes better than Adam with L2"),
        ("AdamW", "for", "Generalizes better than Adam with L2")]
    assert any("compares something else with Adam" in h for h in seen["fill"]), "asked for once more, with the reason"


def test_an_evaluation_has_a_reading(monkeypatch):
    evidence = [_note(1, "DuckDB scans 1.5 GB/s on a laptop"), _note(2, "DuckDB allows one writer at a time")]
    out, _ = _run(monkeypatch, _state(evidence, brief={"archetype": "evaluation", "options": ["DuckDB"], "criteria": [SPEED, "Writers"]}),
                  plan={"format": "evaluation"}, fill=lambda human: json.dumps({"entries": [
                      {"criterion": 1, "value": "scans 1.5 GB/s", "reading": "Strong", "lines": [1]},
                      {"criterion": 2, "value": "one writer at a time", "reading": "9/10", "lines": [2]}]}))
    assert [(e["reading"], e["value"]) for e in out["content"]["entries"]] == [
        ("strong", "scans 1.5 GB/s"), ("", "one writer at a time")]


def test_a_second_finding_of_an_evaluation_has_another_reading(monkeypatch):
    evidence = [_note(1, "DuckDB scans 1.5 GB/s"), _note(2, "DuckDB scans 2 GB/s on a server"), _note(3, "DuckDB joins spill to disk")]
    out, _ = _run(monkeypatch, _state(evidence, brief={"archetype": "evaluation", "options": ["DuckDB"], "criteria": [SPEED]}),
                  plan={"format": "evaluation"}, fill=lambda human: json.dumps({"entries": [
                      {"criterion": 1, "value": v, "reading": r, "lines": [k]} for k, (v, r) in enumerate([
                          ("scans 1.5 GB/s", "strong"), ("scans 2 GB/s on a server", "strong"), ("joins spill to disk", "weak")], 1)]}))
    assert [(e["reading"], e["value"]) for e in out["content"]["entries"]] == [
        ("strong", "scans 1.5 GB/s"), ("weak", "joins spill to disk")]


# ---------------------------------------------------------------------------
# Later passes, older runs, failures
# ---------------------------------------------------------------------------

def test_a_later_pass_fills_what_is_empty_from_the_new_notes(monkeypatch):
    first = {
        "format": "comparison", "from": "comparison", "why": "", "block": "table", "options": ["Kafka", "RabbitMQ"],
        "also": {}, "criteria": [ORDER, SPEED, LICENSE], "forms": {"0": "steps"}, "seen": 2, "rejected": [], "entries": [
            {"option": o, "criterion": c, "side": "", "reading": "", "value": f"{o} {c}", "judged": True, "evidence": []}
            for o in ("Kafka", "RabbitMQ") for c in (ORDER, SPEED)]}
    out, seen = _run(monkeypatch, _state(content=first, gap_waves=1))
    assert seen["plan"] == [], "the plan of the first pass stands"
    kafka = next(h for h in seen["fill"] if "Option: Kafka" in h)
    assert ORDER not in kafka and LICENSE in kafka and "605" not in kafka, "only what is empty, only what is new"
    assert _values(out)["Kafka", LICENSE] == "Apache 2.0" and _values(out)["Kafka", ORDER] == f"Kafka {ORDER}"
    assert len(out["content"]["entries"]) == 6 and out["content"]["seen"] == 3 and out["content"]["forms"] == {"0": "steps"}


def test_a_later_pass_without_new_notes_asks_nobody(monkeypatch):
    out, _ = _run(monkeypatch, _state())
    again, seen = _run(monkeypatch, _state(content=out["content"], gap_waves=1))
    assert seen == {"plan": [], "fill": [], "judge": []} and again["content"] == out["content"]


# ---------------------------------------------------------------------------
# A Revise request about the block
# ---------------------------------------------------------------------------

def _revise(monkeypatch, asked, *, plan, first=None, config=None, evidence=EVIDENCE, **kw):
    """A first pass, then the one after a Revise request → (what the first one left, the second's output, its prompts)."""
    state = _state(evidence, **(first or {}))
    done, _ = _run(monkeypatch, state)
    state |= done | {"run_config": make_run_config("short", **(config or {})), "content": {**done["content"], "asked": asked}}
    out, seen = _run(monkeypatch, state, plan=plan, **kw)
    return done["content"], out, seen


def test_a_revise_adds_what_it_asks_for_and_keeps_the_rest(monkeypatch):
    before, out, seen = _revise(monkeypatch, "add a column for the license", first={"brief": {"criteria": [ORDER, SPEED]}},
                                plan={"criteria": [ORDER, SPEED, LICENSE]})
    assert before["criteria"] == [ORDER, SPEED] and out["content"]["criteria"] == [ORDER, SPEED, LICENSE]
    assert out["content"]["entries"][:4] == before["entries"] and len(out["content"]["entries"]) == 6
    assert 'The reader of the report now asks: "add a column for the license"' in seen["plan"][0]
    assert all(f"Criteria:\n3. {LICENSE}\n" in h for h in seen["fill"]) and len(seen["fill"]) == 2, "only what is open"
    assert "asked" not in out["content"] and out["content"]["next"] == "compose"
    assert out["brief"]["criteria"] == [ORDER, SPEED, LICENSE]


@pytest.mark.parametrize("asked,left", [
    ("add the license to the table", [ORDER, SPEED, LICENSE]),          # a planner that forgets a row drops none
    ("only the license in the table", [LICENSE]),
])
def test_a_revise_drops_only_what_its_words_let_go(monkeypatch, asked, left):
    before, out, _ = _revise(monkeypatch, asked, plan={"criteria": [LICENSE]})
    assert out["content"]["criteria"] == left
    assert out["content"]["entries"] == [e for e in before["entries"] if e["criterion"] in left]


@pytest.mark.parametrize("asked", ["only Kafka and RabbitMQ in the table", "the throughput of Kafka in the table is wrong"])
def test_a_revise_that_adds_nothing_gets_nothing_new(monkeypatch, asked):
    before, out, _ = _revise(monkeypatch, asked, evidence=[*EVIDENCE, _note(4, "Pulsar is newer"), _note(5, "Pulsar is slower")],
                             plan={"criteria": [ORDER, SPEED, LICENSE, "Community"],
                                   "options": [{"name": "Kafka"}, {"name": "RabbitMQ"}, {"name": "Pulsar"}]})
    assert (out["content"]["options"], out["content"]["criteria"]) == (["Kafka", "RabbitMQ"], [ORDER, SPEED, LICENSE])


def test_a_value_the_reader_questions_is_looked_up_again(monkeypatch):
    asked = "the throughput of Kafka in the table is wrong"
    before, out, seen = _revise(monkeypatch, asked, plan={}, fill=lambda human: json.dumps({"entries": [
        {"criterion": 2, "value": "605 MB/s in the benchmark", "lines": [_line(human, "605 MB/s")]}]}))
    assert len(seen["fill"]) == 1 and "Option: Kafka" in seen["fill"][0] and f'The reader asks: "{asked}"' in seen["fill"][0]
    assert _values(out)["Kafka", SPEED] == "605 MB/s in the benchmark" and len(out["content"]["entries"]) == 6
    assert [e for e in out["content"]["entries"] if (e["option"], e["criterion"]) != ("Kafka", SPEED)] == [
        e for e in before["entries"] if (e["option"], e["criterion"]) != ("Kafka", SPEED)]


POINTS = [("for", "Keeps the order of messages"), ("for", "Reached 605 MB/s in a benchmark"),
          ("against", "Kafka needs a cluster of brokers, RabbitMQ none")]


@pytest.mark.parametrize("asked,now,left", [
    ("remove the benchmark claim from the pros and cons", POINTS, [POINTS[0], POINTS[2]]),       # and it does not come back
    ("just remove the benchmark from the pros and cons too", POINTS, [POINTS[0], POINTS[2]]),
    ("drop the point on brokers from the pros and cons and add one on the benchmark", [], POINTS),     # rather nothing than the wrong one
    ("the benchmark claim in the pros and cons is wrong", [("for", "Reached 605 MB/s with three brokers")],
     [POINTS[0], POINTS[2], ("for", "Reached 605 MB/s with three brokers")]),
    ("add another benchmark to the pros and cons", [], POINTS), ("only the benchmark in the pros and cons", [], POINTS),
    ("remove RabbitMQ from the pros and cons, Kafka is enough", [], POINTS),                       # the names are no word of a point
])
def test_a_revise_can_name_a_point_by_its_words(monkeypatch, asked, now, left):
    evidence = [_note(1, "Kafka keeps the order of messages"), _note(2, "Kafka reached 605 MB/s in a benchmark with three brokers"),
                _note(3, "Kafka needs a cluster of brokers, RabbitMQ none")]

    def points(some):
        return lambda human: json.dumps({"entries": [
            {"side": side, "value": value, "lines": [_line(human, next(w for w in ("605", "order", "none") if w in value))]}
            for side, value in some if "Option: Kafka" in human]})
    state = _state(evidence, brief={"archetype": "tradeoffs", "options": ["Kafka", "RabbitMQ"], "criteria": []})
    done, _ = _run(monkeypatch, state, plan={"format": "tradeoffs"}, fill=points(POINTS))
    assert [(e["side"], e["value"]) for e in done["content"]["entries"]] == POINTS
    state |= done | {"content": {**done["content"], "asked": asked}}
    out, _ = _run(monkeypatch, state, plan={"format": "tradeoffs", "options": [{"name": "Kafka"}]}, fill=points(now))
    assert [(e["side"], e["value"]) for e in out["content"]["entries"]] == left


def test_a_point_the_reader_removed_stays_away_until_asked_for_again(monkeypatch):
    points = {"keeps the order": "Keeps the order of messages", "605": "Reached 605 MB/s in a benchmark",
              "700": "Reached 700 MB/s in a second benchmark", "Apache": "Is under the Apache License"}
    state = _state([_note(1, "Kafka keeps the order of messages"), _note(2, "Kafka reached 605 MB/s in a benchmark")],
                   brief={"archetype": "tradeoffs", "options": ["Kafka"], "criteria": []})

    def after(state, asked="", *more):
        """One more pass: a Revise with ``asked``, or an Extend that brought the notes ``more``."""
        state = {**state, "evidence": [*state["evidence"], *more], "content": {**(state.get("content") or {}), **({"asked": asked} if asked else {})}}
        return state | _run(monkeypatch, state, plan={"format": "tradeoffs"}, fill=lambda human: json.dumps({"entries": [
            {"side": "for", "value": value, "lines": [_line(human, words)]} for words, value in points.items() if words in human]}))[0]

    def said(state) -> set[str]:
        return {words for words, value in points.items() if value in [e["value"] for e in state["content"]["entries"]]}
    removed = after(after(state), "remove the benchmark claim from the pros and cons")
    assert said(removed) == {"keeps the order"}
    later = after(removed, "", _note(3, "Kafka reached 700 MB/s in a second benchmark", "Kafka is under the Apache License 2.0"))
    assert said(later) == {"keeps the order", "Apache"}, "an Extend finds others, not that one"
    assert said(after(later, "add the license to the pros and cons")) == {"keeps the order", "Apache"}, "a request about another point"
    assert "605" in said(after(later, "bring the benchmark back into the pros and cons"))


def test_a_removal_names_the_options_of_its_time(monkeypatch):
    """"The benchmark of RabbitMQ" is none of Kafka's, also when only Kafka is left."""
    content = {"block": "sides", "options": ["Kafka"], "also": {}, "criteria": [], "entries": [],
               "requests": [{"asked": "remove the benchmark of RabbitMQ from the pros and cons", "options": ["Kafka", "RabbitMQ"]}]}
    point = {"option": "Kafka", "side": "for", "criterion": "", "value": "Reached 605 MB/s in a benchmark"}
    assert not content_mod._gone(point, content)
    assert content_mod._gone({**point, "option": "RabbitMQ"}, {**content, "options": ["Kafka", "RabbitMQ"]})


def test_a_revise_to_another_format_starts_its_entries_afresh(monkeypatch):
    _, out, seen = _revise(monkeypatch, "turn the table into pros and cons", config={"compose.format": "tradeoffs"}, plan={},
                           fill=lambda human: json.dumps({"entries": [
                               {"side": "for", "value": "Keeps the order", "lines": [_line(human, "keeps the order")]}]}))
    assert (out["content"]["format"], out["content"]["block"]) == ("tradeoffs", "sides")
    assert {(e["option"], e["side"], e["criterion"]) for e in out["content"]["entries"]} == {("Kafka", "for", ""), ("RabbitMQ", "for", "")}


def test_a_revise_starts_from_the_format_shown_not_from_the_one_the_words_asked_for(monkeypatch):
    """A comparison that found one option is a scorecard now, and another row does not make it a table again."""
    plan = {"options": [{"name": "Kafka"}], "criteria": [ORDER, SPEED]}
    first, _ = _run(monkeypatch, _state(brief={"options": ["Kafka"], "criteria": [ORDER, SPEED]}), plan=plan)
    assert (first["brief"]["archetype"], first["brief"]["worded"]) == ("evaluation", "comparison")
    out, seen = _run(monkeypatch, _state(brief=first["brief"], content={**first["content"], "asked": "add a row for the license"}),
                     plan={**plan, "criteria": [ORDER, SPEED, LICENSE]})
    assert "keep it: evaluation" in seen["plan"][0] and "at least two" not in seen["plan"][0]
    assert (out["content"]["block"], out["content"]["criteria"], out["errors"]) == ("scorecard", [ORDER, SPEED, LICENSE], [])


def test_a_revise_can_name_another_option(monkeypatch):
    """Named by the reader it joins, also without evidence: the block then says that the sources read say nothing about it."""
    evidence = [*EVIDENCE, _note(4, "Pulsar keeps the order of messages within a partition"), _note(5, "Pulsar reached 700 MB/s")]
    offered = {"options": [{"name": "Kafka"}, {"name": "RabbitMQ"}, {"name": "NATS"}, {"name": "Pulsar"}]}
    nothing = lambda human: json.dumps({"entries": []})  # noqa: E731
    _, out, _ = _revise(monkeypatch, "compare them with NATS too", plan=offered, evidence=evidence, fill=nothing)
    assert out["content"]["options"] == ["Kafka", "RabbitMQ", "NATS"], "not the one that only the evidence names"
    _, out, _ = _revise(monkeypatch, "add the other broker to the table", plan=offered, evidence=evidence, fill=nothing)
    assert out["content"]["options"] == ["Kafka", "RabbitMQ", "Pulsar"], "the reader names none: the evidence must"


def test_a_table_asked_for_in_a_revise_of_a_report_without_one(monkeypatch):
    plan = {"format": "none", "options": [{"name": "Kafka"}, {"name": "RabbitMQ"}], "criteria": [ORDER, SPEED]}
    state = _state(brief={"archetype": "explainer", "worded": "", "options": [], "criteria": []},
                   config={"compose.format": "comparison"}, content={"asked": "make it a table"})
    out, _ = _run(monkeypatch, state, plan=plan)
    assert (out["content"]["format"], out["content"]["block"], out["content"]["next"]) == ("comparison", "table", "compose")
    assert _values(out)["Kafka", SPEED] == "605 MB/s" and len(out["content"]["entries"]) == 4


def test_a_pass_after_research_goes_on_to_the_outline(monkeypatch):
    out, _ = _run(monkeypatch, _state())
    assert out["content"]["next"] == "outline"


def test_a_revise_the_planner_cannot_read_leaves_the_block(monkeypatch):
    before, out, _ = _revise(monkeypatch, "add a column for the license", first={"brief": {"criteria": [ORDER, SPEED]}},
                             plan="no JSON")
    assert out["content"]["criteria"] == [ORDER, SPEED] and out["content"]["entries"] == before["entries"]
    assert any("format: your request changed nothing in the table (Extend looks for more sources)" in e for e in out["errors"])


def test_a_run_whose_engines_predate_the_step_goes_on_in_prose(monkeypatch):
    state = _state()
    for role in ("content.plan", "content.fill"):
        del state["run_config"]["engines"]["roles"][role]
    out, seen = _run(monkeypatch, state)
    assert out["content"] is None and seen["plan"] == []
    assert out["errors"] == ["[r1] format: skipped — this run's engines snapshot has no content.plan binding"]


def test_a_profile_that_raises_costs_the_block_not_the_report(monkeypatch):
    state = _state()
    for role in ("content.plan", "content.fill"):
        state["run_config"]["engines"]["roles"][role]["on_exhausted"] = "raise"
    out, _ = _run(monkeypatch, state, plan="no JSON", fill=lambda human: "no JSON")
    assert out["content"]["entries"] == []
    assert [e.split(" (")[0] for e in out["errors"]] == [
        "[r1] degrade: content.plan → format_of_the_brief", "[r1] skip: content.fill Kafka", "[r1] skip: content.fill RabbitMQ"]


def test_an_empty_quota_pauses_the_run(monkeypatch):
    def complete(role, messages, **kw):
        raise llm.QuotaExhausted("429", role=role, attempts=[])
    monkeypatch.setattr(llm, "complete", complete)
    with pytest.raises(llm.QuotaExhausted):
        content_node(_state())


def test_a_large_evidence_set_keeps_every_prompt_within_its_budget(monkeypatch):
    evidence = [_note(k, *(f"Kafka and RabbitMQ differ in point {k}.{j}: " + "x" * 200 for j in range(8))) for k in range(1, 60)]
    evidence.append(_note(60, "Kafka is released under the Apache License 2.0"))
    _, seen = _run(monkeypatch, _state(evidence), fill=lambda human: '{"entries": []}')
    assert max(map(len, seen["plan"] + seen["fill"])) < 17_000
    assert "point 59.0" in seen["plan"][0], "each source gets a turn before one gets a second"
    assert "Apache License" in next(h for h in seen["fill"] if "Option: Kafka" in h), "a line on a criterion comes first"


# ---------------------------------------------------------------------------
# The second search
# ---------------------------------------------------------------------------

THIN = [EVIDENCE[0], EVIDENCE[1], _note(3, "Kafka is released under the Apache License 2.0")]


def test_what_the_table_lacks_is_searched_for_and_filled_in(monkeypatch):
    state = _state(THIN, length="medium")
    out, _ = _run(monkeypatch, state)
    content = out["content"]
    assert content["next"] == "research" and content["gaps"] == content["searched"] == ["RabbitMQ: License"]
    more = [*THIN, _note(4, "RabbitMQ is released under the MPL 2.0")]
    out, seen = _run(monkeypatch, state | {"content": content, "evidence": more, "gap_waves": 1})
    assert _values(out)["RabbitMQ", LICENSE] == "MPL 2.0" and len(out["content"]["entries"]) == 6
    assert (out["content"]["next"], out["content"]["gaps"], seen["plan"]) == ("outline", [], [])
    assert len(seen["fill"]) == 1, "the one option with an empty place, from the new page alone"


def test_a_second_search_that_brings_nothing_is_the_last(monkeypatch):
    state = _state(THIN, length="medium")
    first, _ = _run(monkeypatch, state)
    out, seen = _run(monkeypatch, state | {"content": first["content"], "gap_waves": 1})
    assert out["content"]["next"] == "outline" and out["content"]["gaps"] == ["RabbitMQ: License"], "Extend looks for it"
    assert seen == {"plan": [], "fill": [], "judge": []}


@pytest.mark.parametrize("evidence,length,extra", [
    (EVIDENCE, "medium", {}),                             # nothing is missing
    (THIN, "short", {}),                                  # the quick depth has no gap wave
    (THIN, "medium", {"gap_waves": 2}),                   # they are used up
    (THIN, "medium", {"extend_rounds": 1}),               # an Extend has asked for the gaps itself
])
def test_no_second_search(monkeypatch, evidence, length, extra):
    out, _ = _run(monkeypatch, _state(evidence, length=length, **extra))
    assert out["content"]["next"] == "outline" and "searched" not in out["content"]
    assert out["content"]["gaps"] == ([] if evidence is EVIDENCE else ["RabbitMQ: License"])


def test_a_revise_never_searches(monkeypatch):
    _, out, _ = _revise(monkeypatch, "add a column for the license", first={"brief": {"criteria": [ORDER, SPEED]}, "length": "medium"},
                        plan={"criteria": [ORDER, SPEED, LICENSE]}, evidence=THIN)
    assert out["content"]["next"] == "compose" and out["content"]["gaps"] == ["RabbitMQ: License"]


def test_the_best_filled_criteria_are_searched_for_first(monkeypatch):
    options = ["Kafka", "RabbitMQ", "NATS", "Pulsar"]
    out, _ = _run(monkeypatch, _state(THIN, length="medium", brief={"options": options, "criteria": [LICENSE, ORDER, SPEED]}),
                  fill=lambda human: json.dumps({"entries": [
                      {"criterion": k, "value": v, "lines": [_line(human, w)]}
                      for k, v, w in ((2, "within one", "keeps the order"), (3, "measured", "MB/s"), (1, "Apache 2.0", "Apache"))
                      if w in human]}))
    assert out["content"]["gaps"] == ["NATS: Message ordering", "Pulsar: Message ordering", "NATS: Throughput",
                                      "Pulsar: Throughput", "RabbitMQ: License", "NATS: License"], "six at most"


def test_a_side_nobody_speaks_for_is_a_gap(monkeypatch):
    out, _ = _run(monkeypatch, _state(length="medium", brief={"archetype": "tradeoffs", "criteria": []}),
                  plan={"format": "tradeoffs"},
                  fill=lambda human: json.dumps({"entries": [{"side": "for" if "Option: Kafka" in human else "against",
                                                              "value": "Keeps the order of messages", "lines": [1]}]}))
    assert out["content"]["gaps"] == ["Advantages of RabbitMQ", "Drawbacks, risks and limits of Kafka"]


def test_the_graph_searches_once_more_and_goes_on(monkeypatch):
    from langgraph.types import Command

    from argus.graph import graph as graph_mod
    visited = []

    def research(state):
        again = (state.get("content") or {}).get("next") == "research"
        return {"evidence": [*THIN, _note(4, "RabbitMQ is released under the MPL 2.0")] if again else THIN,
                "research_rounds": 1, "gap_waves": int(again)}

    nodes = {"intake": lambda s: {"mode": "deep"}, "brief": lambda s: {"brief": BRIEF}, "scout": lambda s: {"sources": []},
             "research": research, "content": content_node, "outline": lambda s: {}, "compose": lambda s: {},
             "analyst": lambda s: {}, "panel": lambda s: {"panel_verdict": {"next": "report_builder"}},
             "report_builder": lambda s: {}}
    for name, node in nodes.items():
        monkeypatch.setattr(graph_mod, f"{name}_node", lambda s, name=name, node=node: visited.append(name) or node(s))
    fake_llm(monkeypatch, lambda system, human: json.dumps({"format": "comparison"}) if system == PLAN_SYSTEM
             else _cells(human) if system in FILL_SYSTEMS.values() else judge_reply(human))
    g, cfg = graph_mod.build_graph(), {"configurable": {"thread_id": "t:cells"}}
    g.invoke({"thread_id": "t:cells", "user_id": 1, "user_request": "Kafka vs RabbitMQ", "length": "medium",
              "run_config": make_run_config("medium")}, config=cfg)
    g.invoke(Command(resume=True), config=cfg)
    assert visited[3:] == ["research", "content", "research", "content", "outline", "compose", "analyst", "panel", "report_builder"]
    done = g.get_state(cfg)
    assert done.next == ("deliver",) and _values({"content": done.values["content"]})["RabbitMQ", LICENSE] == "MPL 2.0"


# ---------------------------------------------------------------------------
# The parts of a system and what passes between them
# ---------------------------------------------------------------------------

SYSTEM = [
    _note(1, "Producers send records to the brokers in batches", "The broker appends each record to a log"),
    _note(2, "Followers fetch new records from the broker", "Consumers poll the broker for records every 500 ms"),
    _note(3, "The controller tells each broker which partitions it leads", "Kafka was written at LinkedIn"),
]
PARTS = [{"name": "Producer"}, {"name": "Broker"}, {"name": "Follower replica", "also": ["follower"]}, {"name": "Consumer"},
         {"name": "Controller"}, {"name": "ZooKeeper"}]
LINKS = [("Producer", "Broker", "The producer sends records to the broker in batches", "Producers send"),
         ("Broker", "Consumer", "The broker hands out records to consumers on a poll every 500 ms", "Consumers poll"),
         ("Controller", "Broker", "The controller tells each broker which partitions it leads", "controller tells")]


def _links(*links):
    """A fill reply: (from, to, value, words of the line it rests on), by the numbers of the prompt."""
    def fill(human):
        number = {m[2]: int(m[1]) for m in re.finditer(r"^(\d+)\. (.+?)(?: \(also called .*\))?$", human, re.M)}
        return json.dumps({"entries": [{"from": number.get(a), "to": number.get(b), "value": value, "lines": [_line(human, words)]}
                                       for a, b, value, words in links if words in human]})
    return fill


def _system(monkeypatch, evidence=SYSTEM, *, links=LINKS, parts=PARTS, config=None, brief=None, **extra):
    state = _state(evidence, config={"compose.format": "system", **(config or {})},
                   brief={"archetype": "system", "options": [], "criteria": [], **(brief or {})}, **extra)
    return _run(monkeypatch, {**state, "user_request": "How does Kafka work?"}, fill=_links(*links),
                plan={"format": "system", "options": parts})


def _arrows(out) -> list[tuple]:
    return [(e["option"], e["criterion"], e["side"]) for e in out["content"]["entries"]]


def test_a_system_is_its_parts_and_what_passes_between_them(monkeypatch):
    out, seen = _system(monkeypatch)
    content = out["content"]
    assert (content["format"], content["block"], content["criteria"]) == ("system", "diagram", [])
    assert content["options"] == ["Producer", "Broker", "Follower replica", "Consumer", "Controller"], "ZooKeeper is on no page"
    assert _arrows(out) == [("Producer", "Broker", "to"), ("Broker", "Consumer", "to"), ("Controller", "Broker", "to")]
    entry = content["entries"][1]
    assert entry["value"].endswith("on a poll every 500 ms") and entry["judged"] is True
    assert [e["source_id"] for e in entry["evidence"]] == [2]
    assert len(seen["fill"]) == 1, "one call for all links"
    assert ") The broker hands out records to consumers on a poll every 500 ms\n" in seen["judge"][0], "a plain sentence"
    assert out["brief"]["archetype"] == "system" and out["brief"]["options"] == content["options"]


def test_only_lines_that_name_two_parts_are_offered(monkeypatch):
    _, seen = _system(monkeypatch)
    assert "Followers fetch new records" in seen["fill"][0], "by another name, and in the plural"
    assert "appends each record" not in seen["fill"][0] and "LinkedIn" not in seen["fill"][0]


def test_a_link_rests_on_a_line_that_names_both_of_its_parts(monkeypatch):
    wrong = ("Producer", "Controller", "The producer asks the controller for the leader", "Producers send")
    out, seen = _system(monkeypatch, links=[*LINKS, wrong])
    assert ("Producer", "Controller", "to") not in _arrows(out) and len(_arrows(out)) == 3
    assert len(seen["fill"]) == 2 and "Producer → Controller" in seen["fill"][1] and "speaks of both parts" in seen["fill"][1]
    assert [(r["option"], r["criterion"]) for r in out["content"]["rejected"]] == [("Producer", "Controller")]


def test_two_sentences_that_name_one_part_each_say_nothing_of_a_link(monkeypatch):
    evidence = [*SYSTEM, _note(4, "The producer keeps a buffer. The controller elects a leader"),
                _note(5, "The consumer polls the broker again. The controller keeps the metadata")]
    out, seen = _system(monkeypatch, evidence, links=[
        *LINKS, ("Producer", "Controller", "The producer asks the controller", "keeps a buffer"),
        ("Consumer", "Controller", "The consumer asks the controller", "polls the broker again")])
    assert "keeps a buffer" not in seen["fill"][0] and "polls the broker again" in seen["fill"][0]
    assert len(_arrows(out)) == 3 and "speaks of both parts" in seen["fill"][1]


@pytest.mark.parametrize("a,b,value", [
    ("Producer", "Broker", "sends records in batches"),                                 # to whom?
    ("Producer", "Broker", "The producer sends records in batches"),
    ("Broker", "Producer", "The producer sends records to the broker in batches"),      # an arrow the wrong way round
])
def test_the_sentence_of_a_link_names_who_acts_first_and_then_the_other(monkeypatch, a, b, value):
    out, seen = _system(monkeypatch, links=[(a, b, value, "Producers send"), *LINKS[1:]])
    assert _arrows(out) == [("Broker", "Consumer", "to"), ("Controller", "Broker", "to")]
    assert f"must begin with {a}, the part that acts, and then name {b}" in seen["fill"][1]


def test_what_a_parts_name_has_in_brackets_is_another_name_of_it(monkeypatch):
    evidence = [_note(1, "Producers send records to the leader", "The controller elects a leader"),
                _note(2, "Consumers fetch records from the broker", "Consumers wait in poll()")]
    parts = [{"name": "Producer"}, {"name": "Broker (leader)"}, {"name": "Controller"}, {"name": "Consumer"}, {"name": "poll()"}]
    out, seen = _system(monkeypatch, evidence, parts=parts, links=[
        ("Producer", "Broker", "Producers send records to the leader", "Producers send"),
        ("Controller", "Broker", "The controller elects the leader", "elects"),
        ("Consumer", "Broker", "Consumers fetch records from the broker", "Consumers fetch")])
    assert out["content"]["options"] == ["Producer", "Broker", "Controller", "Consumer", "poll()"] and len(_arrows(out)) == 3
    assert "2. Broker (also called leader)" in seen["fill"][0]


@pytest.mark.parametrize("parts,text,named", [
    (["kube-scheduler", "kube-apiserver", "etcd"], "The scheduler asks the API servers", {"kube-scheduler", "kube-apiserver"}),
    (["Partition leader", "Producer"], "Producers write to the leader", {"Partition leader", "Producer"}),
    (["Access controller", "Quorum controller", "Broker"], "The controller tells the broker", {"Broker"}),      # which of them?
    (["Leader", "Partition leader", "Broker"], "The leader runs on a broker", {"Leader", "Broker"}),
    (["Message bus", "Database", "Cache"], "Message buses feed the databases and the caches", {"Message bus", "Database", "Cache"}),
])
def test_a_part_is_known_by_the_end_of_its_name(parts, text, named):
    assert _named({"block": "diagram", "options": parts, "also": {}})(text) == named


def test_a_part_offered_by_a_longer_name_than_the_evidence_has_is_kept(monkeypatch):
    """"Kafka producer", where every page says "a producer": free models name the parts so, and the main one was lost."""
    parts = [{"name": n} for n in ("Kafka producer", "Message broker", "Consumer group member", "Kafka consumer", "Controller")]
    out, _ = _system(monkeypatch, parts=parts, links=[
        ("Kafka producer", "Message broker", "The producer sends records to the broker in batches", "Producers send"),
        ("Kafka consumer", "Message broker", "Consumers poll the broker for records", "Consumers poll"),
        ("Controller", "Message broker", "The controller tells each broker which partitions it leads", "controller tells")])
    assert out["content"]["options"] == ["Kafka producer", "Message broker", "Kafka consumer", "Controller"]
    assert _arrows(out) == [("Kafka producer", "Message broker", "to"), ("Kafka consumer", "Message broker", "to"), ("Controller", "Message broker", "to")]
    out, _ = _system(monkeypatch, parts=[*PARTS[:4], {"name": "Access controller"}, {"name": "Quorum controller"}])
    assert out["content"]["options"] == ["Producer", "Broker", "Follower replica", "Consumer", "controller"], "it does not say which of the two"


@pytest.mark.parametrize("offered,kept", [
    (["Producer", "Leader broker", "Follower broker", "Consumer"], ["Producer", "broker", "Leader broker", "Consumer"]),
    (["Producer", "Lead-Broker", "Follower-Broker", "Consumer"], ["Producer", "Broker", "Consumer"]),
    (["Producer", "Broker", "Leader broker", "Follower broker"], ["Producer", "Broker", "Leader broker"]),             # it is there
    (["Producer", ["Leader broker", "broker"], "Follower broker", "Consumer"], ["Producer", "Leader broker", "Consumer"]),   # the planner says which
    (["Producer", "Leader broker", "Consumer"], ["Producer", "Leader broker", "Consumer"]),                             # one: its own end
    (["Draft model", "Target model", "Producer", "Consumer"], ["Draft model", "Target model", "Producer", "Consumer"]),
    (["Broker 1", "Consumer 1", "Producer", "Controller"], ["Producer", "Controller"]),
])
def test_a_part_the_sources_call_by_a_plain_word_is_one(monkeypatch, offered, kept):
    """"Leader broker" and "Follower broker", where nearly every line just says "broker", left all those lines to no part."""
    evidence = [*SYSTEM, _note(4, "The leader broker of a partition takes the writes"),
                _note(5, "The draft model proposes tokens to the target model", "The target model checks the draft model", "A model has 1 head")]
    parts = [{"name": o[0], "also": o[1:]} if isinstance(o, list) else {"name": o} for o in offered]
    out, _ = _system(monkeypatch, evidence, parts=parts)
    assert out["content"]["options"] == kept


def test_the_plain_word_a_reader_wants_gone_does_not_come_back():
    parts = ["Producer", "Leader broker", "Follower broker"]
    lines = [{"claim": f"The producer writes batch {k} to the broker.", "quote": ""} for k in range(3)]
    brief = content_mod.ResearchBrief(sub_questions=[], archetype="system", options=["Broker", *parts])
    offered = [{"name": n, "also": []} for n in parts]
    assert content_mod._options(offered, brief, "diagram", lines, "Remove the broker, the leader and the follower are enough")[0] == parts


def test_an_arrow_can_rest_on_a_sentence_of_the_page(monkeypatch, tmp_path):
    """The notes keep a few claims of a page. What it says of two parts in one sentence is offered word for word."""
    page = tmp_path / "3.md"
    page.write_text("# Kafka\n\nThe follower asks the controller\nfor the new leader. Consumers commit offsets.\n\n"
                    "```\nproducer broker consumer\n```\n", encoding="utf-8")
    fetched = [{}, {}, {"markdown_path": str(page)}]
    out, seen = _system(monkeypatch, fetched=fetched, links=[
        *LINKS, ("Follower replica", "Controller", "A follower asks the controller for the new leader", "asks the controller")])
    assert "Consumers commit" not in seen["fill"][0] and "producer broker consumer" not in seen["fill"][0]
    assert ("Follower replica", "Controller", "to") in _arrows(out)
    said = "The follower asks the controller for the new leader."
    assert [(e["source_id"], e["claim"], e["quote"]) for e in out["content"]["entries"][-1]["evidence"]] == [(3, said, said)]


def test_a_part_inside_another_ones_name_is_told_apart(monkeypatch):
    evidence = [_note(1, "The API server stores every object in etcd", "The API is versioned"),
                _note(2, "The scheduler asks the API server for new pods", "The kubelet reports to the API server")]
    out, _ = _system(monkeypatch, evidence, parts=[{"name": n} for n in ("API", "API server", "etcd", "Scheduler", "kubelet")],
                     links=[("API server", "etcd", "The API server stores every object in etcd", "stores every"),
                            ("Scheduler", "API server", "Schedulers ask the API server for new pods", "asks the API")])
    assert _arrows(out) == [("API server", "etcd", "to"), ("Scheduler", "API server", "to")]


def test_who_acts_first_is_told_by_the_whole_name(monkeypatch):
    """"The API server calls …" begins with the API server, and with no part called API."""
    evidence = [_note(1, "The API server calls the API", "The API server stores every object in etcd"), _note(2, "The scheduler asks the API server")]
    parts = [{"name": n} for n in ("API", "API server", "etcd", "Scheduler")]
    links = [("API server", "etcd", "The API server stores every object in etcd", "stores every"),
             ("Scheduler", "API server", "The scheduler asks the API server", "scheduler asks")]
    for a, b in (("API", "API server"), ("API server", "API")):
        out, _ = _system(monkeypatch, evidence, parts=parts, links=[*links, (a, b, "The API server calls the API", "calls the API")])
        assert ((a, b, "to") in _arrows(out)) is (a == "API server"), (a, b)


def test_a_link_is_drawn_once_and_never_from_a_part_to_itself(monkeypatch):
    out, _ = _system(monkeypatch, links=[*LINKS, ("Producer", "Broker", "The producer pushes messages to the broker", "Producers send"),
                                         ("Broker", "Producer", "The broker acknowledges the batch to the producer", "Producers send"),
                                         ("Broker", "Broker", "The broker talks to the broker", "Producers send"),
                                         ("Broker", "ZooKeeper", "The broker registers with ZooKeeper", "Producers send")])
    assert _arrows(out) == [("Producer", "Broker", "to"), ("Broker", "Consumer", "to"), ("Controller", "Broker", "to"),
                            ("Broker", "Producer", "to")]


def test_fewer_than_three_parts_are_no_system(monkeypatch):
    out, seen = _system(monkeypatch, parts=PARTS[:2] + PARTS[-1:])
    assert out["content"]["block"] is None and not seen["fill"]
    assert out["errors"] == ["[r1] format: diagram → prose: fewer than three parts are named in the evidence"]


def test_a_part_without_an_arrow_is_searched_for(monkeypatch):
    out, _ = _system(monkeypatch, length="medium")
    assert out["content"]["gaps"] == ["What does the Follower replica send to or get from the other parts (Producer, Broker, Consumer, Controller)?"]
    assert out["content"]["next"] == "research"
    more = ("Follower replica", "Broker", "Followers fetch new records from the broker", "Followers fetch")
    out, _ = _system(monkeypatch, length="medium", links=[*LINKS, more])
    assert out["content"]["gaps"] == [] and out["content"]["next"] == "outline"


def test_a_later_pass_adds_links_from_the_new_notes_alone(monkeypatch):
    first, _ = _system(monkeypatch)
    more = [*SYSTEM, _note(4, "The controller moves a partition from the broker to a follower")]
    out, seen = _system(monkeypatch, more, links=[
        ("Controller", "Follower replica", "The controller moves a partition to a follower", "moves a partition"),
        ("Controller", "Broker", "The controller takes a partition from the broker", "moves a partition")],
                        content=first["content"], brief=first["brief"])
    assert _arrows(out)[:3] == _arrows(first) and _arrows(out)[3:] == [("Controller", "Follower replica", "to")]
    assert not seen["plan"] and "Producers send" not in seen["fill"][0]
    assert "- Producer → Broker: The producer sends records" in seen["fill"][0], "what is there already"


def test_the_things_a_table_compares_are_no_parts(monkeypatch):
    table, _ = _run(monkeypatch, _state())
    out, seen = _system(monkeypatch, [*EVIDENCE, *(dict(n, source_id=n["source_id"] + 3) for n in SYSTEM)],
                        brief={"archetype": "comparison", "options": ["Kafka", "RabbitMQ"], "criteria": [ORDER]},
                        content={**table["content"], "asked": "turn the table into a diagram"})
    assert out["content"]["block"] == "diagram" and out["content"]["options"][:2] == ["Producer", "Broker"]
    assert "RabbitMQ" not in out["content"]["options"]


def test_a_revise_looks_an_arrow_up_again(monkeypatch):
    first, _ = _system(monkeypatch)
    out, _ = _system(monkeypatch, links=[("Consumer", "Broker", "Consumers poll the broker", "Consumers poll")], brief=first["brief"],
                     content={**first["content"], "asked": "the arrow between the broker and the consumer is wrong"})
    assert _arrows(out) == [("Producer", "Broker", "to"), ("Controller", "Broker", "to"), ("Consumer", "Broker", "to")]


def test_an_arrow_the_reader_wants_gone_stays_away(monkeypatch):
    first, _ = _system(monkeypatch)
    again = ("Controller", "Broker", "The controller tells the brokers which partitions they lead", "controller tells")
    out, _ = _system(monkeypatch, links=[*LINKS, again], brief=first["brief"],
                     content={**first["content"], "asked": "remove the arrow from the controller to the broker"})
    assert _arrows(out) == [("Producer", "Broker", "to"), ("Broker", "Consumer", "to")]
    note = _note(4, "The controller tells the brokers when a leader changes", "The controller names a new leader to the follower")
    later, _ = _system(monkeypatch, [*SYSTEM, note], brief=first["brief"], content=out["content"], links=[
        ("Controller", "Broker", "The controller tells the broker when a leader changes", "a leader changes"),
        ("Controller", "Follower replica", "The controller names a new leader to the follower", "a new leader")])
    assert _arrows(later) == [*_arrows(out), ("Controller", "Follower replica", "to")], "an Extend finds others, not that one"


def test_the_planner_can_draw_an_explainer(monkeypatch):
    out, _ = _system(monkeypatch, config={"compose.format": "auto"}, brief={"archetype": "explainer", "worded": ""})
    assert out["content"]["block"] == "diagram"
    assert out["errors"] == ["[r1] format: explainer → system (w)"]

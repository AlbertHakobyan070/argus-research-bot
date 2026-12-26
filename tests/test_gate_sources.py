"""The choice of sources at the approval steps, through the run driver (bot/runs.py): the list, ticks, links and notes the
reader adds, what a look at each came to, and how Approve, Edit, Extend, Revise, Apply, Send and /continue carry it.

The real graph with its gates and preparing steps; search, reading, writing and the model are stand-ins.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_gate_sources.py -q
"""
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from argus.bot import additions, common, history, runs
from argus.bot.additions import Found
from argus.graph import choice
from argus.graph import graph as graph_mod
from argus.graph.nodes import MAX_EXTEND_ROUNDS, MAX_REVISE_ROUNDS, REVISE_NOTE, SOURCES_NOTE

from helpers import settle_runs
from test_runs_driver import CHAT, _at_plan_gate, _at_report_gate, _ctx, _sent, _snap, _source_statuses, _update, env  # noqa: F401

PAGES = [f"https://s{i}.example/p" for i in (1, 2, 3)]
IDS = [choice.short(choice.key({"url": u})) for u in PAGES]
MINE = "https://mine.example/x"
NOTE = "What running it for three years taught me about its cost. " * 6


class Reads:
    """A research node that reads each ticked source once and takes a note from it."""

    def __init__(self) -> None:
        self.passes: list[tuple[bool, list[str]]] = []

    def __call__(self, state, runtime) -> dict:
        had = list(state.get("fetched") or [])
        seen = {choice.key(f) for f in had} | set(state.get("left_out") or [])
        new = {choice.key(s): s for s in state.get("sources") or [] if choice.key(s) not in seen}
        self.passes.append((bool(state.get("append_only")), [s["url"] for s in new.values()]))
        fetched = had + [{"url": s["url"], "title": s["title"], "excerpt": "x"} for s in new.values()]
        return {"fetched": fetched, "append_only": False, "evidence": [*(state.get("evidence") or []), *(
            {"source_id": i, "source_url": f["url"], "relevance": 4, "claims": [{"text": f"c{i}", "quote_verified": True}]}
            for i, f in enumerate(fetched, 1) if i > len(had))]}


@pytest.fixture
async def gate(env, monkeypatch):                       # noqa: F811
    """The driver tests' run with three sources found; a report cites all it has notes of but [3]."""
    monkeypatch.setattr(graph_mod, "scout_node", lambda s: {
        "sources": [{"kind": "web", "title": f"Page {i}", "url": u, "summary": f"about {i}"} for i, u in enumerate(PAGES, 1)],
        "search_spend": {"exa_usd": 0.0, "recency": None}})
    monkeypatch.setattr(graph_mod, "compose_node", lambda s: {"draft_md": "d", "findings": [], "sections": [
        {"title": "S", "md": " ".join(f"Claim [{n['source_id']}]." for n in s["evidence"] if n["source_id"] != 3), "note_ids": []}]})
    env.graph = env.app.bot_data["graph"] = graph_mod.build_graph(checkpointer=env.graph.checkpointer)
    env.state.research = env.reads = Reads()
    env.found = {}                                      # ref → what the look at it comes to (else: it fits)
    env.looked = []

    def look(src, **kw):
        env.looked.append((src["ref"], kw["question"], kw["paid"]))
        return env.found.get(src["ref"], Found("ok", "It fits.", ("remove",), "Mine", 4, 4)), [
            {"role": "research.rerank", "ok": True, "item": src["ref"]}]

    monkeypatch.setattr(additions, "look", look)
    return env


async def _looked(run_id: str) -> None:
    """Until every look at what was added has ended."""
    while await runs.look_ended(run_id):
        pass


async def _add(run_id: str, *items: dict):
    out = await runs.add_sources(run_id, list(items))
    await _looked(run_id)
    return out


async def _view(run_id: str) -> dict:
    return await runs.sources_view(run_id)


def _on(view: dict) -> list[bool]:
    return [s["on"] for s in view["sources"]]


async def _values(env, run_id: str) -> dict:             # noqa: F811
    return (await _snap(env, run_id)).values


# ---------------------------------------------------------------------------
# The plan step
# ---------------------------------------------------------------------------

async def test_the_plan_step_lists_what_was_found_all_ticked(gate):
    run_id = await _at_plan_gate(gate)
    view = await _view(run_id)
    assert (view["run_id"], view["gate"], view["added"], view["unread"]) == (run_id, "plan", [], [])
    assert [(s["id"], s["title"], s["url"], s["domain"], s["about"], s["own"], s["on"]) for s in view["sources"]] == [
        (IDS[i], f"Page {i + 1}", PAGES[i], f"s{i + 1}.example", f"about {i + 1}", False, True) for i in range(3)]


async def test_an_unticked_source_is_not_read(gate):
    run_id = await _at_plan_gate(gate)
    assert (await runs.choose_sources(run_id, [IDS[1]])).code == "updated"
    assert _on(await _view(run_id)) == [True, False, True]
    common._inflight.clear()                            # a restart: the choice is in the library
    assert _on(await _view(run_id)) == [True, False, True]
    assert (await runs.approve_plan(run_id)).code == "started"
    await settle_runs()
    assert gate.reads.passes == [(False, [PAGES[0], PAGES[2]])]
    assert (await _values(gate, run_id))["left_out"] == [PAGES[1]]


async def test_a_choice_on_an_older_list_is_refused(gate):
    run_id = await _at_plan_gate(gate)
    out = await runs.choose_sources(run_id, [IDS[0], "ffffffff"])
    assert out.code == "refused" and "changed" in out.text and _on(await _view(run_id)) == [True] * 3


async def test_a_run_the_library_does_not_know_keeps_no_choice(gate):
    run_id = await _at_plan_gate(gate)
    await gate.lib.delete_run(run_id)
    out = await runs.choose_sources(run_id, [IDS[0]])
    assert out.code == "refused" and "library" in out.text


async def test_nothing_to_choose_while_a_run_works_or_after_it(gate):
    assert await _view("nope0000") is None and (await runs.choose_sources("nope0000", [])).code == "not_found"
    run_id = await _at_report_gate(gate)
    await runs.report_action(run_id, "send")
    assert await _view(run_id) is None and (await runs.add_sources(run_id, [{"url": MINE}])).code == "not_found"


async def test_a_plan_with_every_source_unticked_is_not_approved(gate):
    run_id = await _at_plan_gate(gate)
    await runs.choose_sources(run_id, IDS)
    out = await runs.approve_plan(run_id)
    assert out.code == "refused" and "every source is unticked" in out.text and "add" in out.text
    assert gate.reads.passes == [] and (await _view(run_id))["gate"] == "plan", "it still waits at its plan"
    await _add(run_id, {"url": MINE})
    assert (await runs.approve_plan(run_id)).code == "started"
    await settle_runs()
    assert gate.reads.passes == [(False, [MINE])], "the reader's own source alone"


async def test_a_plan_card_counts_what_the_reader_chose(gate):
    run_id = await _at_plan_gate(gate)
    await runs.choose_sources(run_id, [IDS[1]])
    card = gate.bot.edit_message_text.await_args.kwargs["text"]
    assert "Page 1" in card and "Page 2" not in card and "1 left out by you" in card
    await _add(run_id, {"url": MINE})
    payload = await runs.plan_payload(run_id)
    assert (payload["left_out"], payload["added"]) == ([IDS[1]], 1)


# ---------------------------------------------------------------------------
# Adding
# ---------------------------------------------------------------------------

async def test_added_links_are_looked_at_and_taken_in_with_the_plan(gate):
    run_id = await _at_plan_gate(gate)
    out = await runs.add_sources(run_id, [{"text": f"Look at {MINE} and at https://b.example/y"}])
    assert out.code == "updated" and [(i["title"], i["state"]) for i in out.items] == [
        (MINE, "checking"), ("https://b.example/y", "checking")]
    await _looked(run_id)
    assert [(a["title"], a["state"], a["why"], a["moves"], a["fit"], a["trust"]) for a in (await _view(run_id))["added"]] == [
        ("Mine", "ok", "It fits.", ["remove"], 4, 4)] * 2
    assert gate.looked[0] == (MINE, "topic", True), "judged against the request; the paid reader may still open it"
    assert (await runs.approve_plan(run_id)).code == "started"
    await settle_runs()
    ((again, urls),) = gate.reads.passes
    assert not again and urls[:3] == PAGES and set(urls[3:]) == {MINE, "https://b.example/y"}
    assert await _source_statuses(gate, run_id) == {MINE: "ingested", "https://b.example/y": "ingested"}
    assert [c["item"] for c in (await _values(gate, run_id))["model_calls"]] == [MINE, "https://b.example/y"]
    assert (await _view(run_id))["added"] == [], "they are among the sources now"


async def test_a_look_nobody_waited_for_is_counted_with_a_run_that_is_sent(gate):
    run_id = await _at_report_gate(gate)
    await _add(run_id, {"url": MINE})
    before = len((await _values(gate, run_id))["model_calls"])
    await runs.report_action(run_id, "send")
    assert [c["item"] for c in (await _values(gate, run_id))["model_calls"]][before:] == [MINE]


async def test_one_bad_source_never_stops_the_others(gate):
    run_id = await _at_plan_gate(gate)
    out = await _add(run_id, {"url": "ftp://a.example/x"}, {"url": MINE}, {"name": "paper.pdf", "text": NOTE},
                     {"text": "too short"}, {"name": "years.md", "text": NOTE})
    assert out.code == "updated" and [i["state"] for i in out.items] == ["refused", "checking", "refused", "refused", "checking"]
    assert ["web address" in out.items[0]["why"], "PDF" in out.items[2]["why"], "at least" in out.items[3]["why"]] == [True] * 3
    assert "2 added" in out.text and "3 refused" in out.text
    assert [a["ref"].split(":")[0] for a in (await _view(run_id))["added"]] == ["https", "asset"]


async def test_nothing_usable_in_a_message_is_said_and_changes_nothing(gate):
    run_id = await _at_plan_gate(gate)
    out = await runs.add_sources(run_id, [{"text": "hello"}])
    assert out.code == "refused" and "https://" in out.text and (await _view(run_id))["added"] == []


async def test_a_library_that_fails_is_said_and_the_run_waits_on(gate, monkeypatch):
    run_id = await _at_plan_gate(gate)

    async def locked(*_a, **_kw):
        raise OSError("database is locked")

    monkeypatch.setattr(gate.lib, "add_run_source", locked)
    monkeypatch.setattr(gate.lib, "update_run", locked)
    for out in (await runs.add_sources(run_id, [{"url": MINE}]), await runs.choose_sources(run_id, [IDS[0]])):
        assert out.code == "refused" and "database is locked" in out.text
    assert (await _view(run_id))["gate"] == "plan" and not common._inflight[run_id].lock.locked()


async def test_a_note_becomes_a_library_item_the_research_reads(gate):
    run_id = await _at_plan_gate(gate)
    await _add(run_id, {"name": "years.md", "text": NOTE})
    (asset,) = await gate.lib.list_assets(kind="transcript")
    assert (asset["platform"], asset["title"]) == ("notes", "years") and gate.looked[0][0] == f"asset:{asset['asset_id']}"
    view = json.dumps(await _view(run_id))
    assert str(gate.tmp_path).replace("\\", "/") not in view.replace("\\\\", "/"), "no path of this machine in it"
    await runs.approve_plan(run_id)
    await settle_runs()
    assert gate.reads.passes[0][1][-1].startswith("file:///")


async def test_a_link_the_search_found_too_becomes_the_readers_own(gate):
    """What the search found is read only if it is picked; what the reader asks for by name always is."""
    run_id = await _at_plan_gate(gate)
    await runs.choose_sources(run_id, [IDS[0]])
    out = await _add(run_id, {"url": PAGES[0] + "/"}, {"url": PAGES[1]}, {"url": MINE}, {"url": MINE + "?utm_source=x"})
    assert [i["state"] for i in out.items] == ["checking", "checking", "checking", "known"]
    view = await _view(run_id)
    assert [s["id"] for s in view["sources"]] == [IDS[2]] and [a["id"] for a in view["added"]][:2] == IDS[:2]
    await runs.source_action(run_id, IDS[1], "remove")
    assert [(s["id"], s["on"]) for s in (await _view(run_id))["sources"]] == [(IDS[1], False), (IDS[2], True)], "back, unticked"
    await runs.approve_plan(run_id)
    await settle_runs()
    assert gate.reads.passes == [(False, [PAGES[0] + "/", PAGES[2], MINE])]
    assert (await _view(run_id))["sources"][0]["on"], "it counts: the tick it once lost is forgotten"


async def test_a_link_that_was_read_already_only_gets_its_tick_back(gate):
    run_id = await _at_report_gate(gate)
    await runs.choose_sources(run_id, [IDS[0]])
    out = await _add(run_id, {"url": PAGES[0]}, {"url": PAGES[1]})
    assert [i["state"] for i in out.items] == ["ticked", "known"] and _on(await _view(run_id)) == [True] * 3


async def test_a_run_takes_so_many_own_sources_at_a_time(gate, monkeypatch):
    monkeypatch.setattr(runs, "MAX_ADDED", 2)
    run_id = await _at_plan_gate(gate)
    out = await _add(run_id, *({"url": f"https://m{i}.example"} for i in range(3)))
    assert [i["state"] for i in out.items] == ["checking", "checking", "refused"] and "at most 2" in out.items[2]["why"]


async def test_a_refused_source_waits_for_the_reader(gate):
    """Refused by the look: not read, unless the reader says so; looked at again on request; or taken back."""
    gate.found = {u: Found("refused", "It is about Franz Kafka.", ("use", "remove"), "Kafka", 0, 4)
                  for u in (MINE, "https://b.example/y", "https://c.example/z")}
    gate.found["https://b.example/y"] = Found("refused", "It could not be opened (HTTP 503).", ("retry", "remove"))
    run_id = await _at_plan_gate(gate)
    await _add(run_id, *({"url": u} for u in gate.found))
    mine, b, c = [a["id"] for a in (await _view(run_id))["added"]]
    assert (await runs.source_action(run_id, mine, "use")).code == "updated"
    del gate.found["https://b.example/y"]
    assert (await runs.source_action(run_id, b, "retry")).code == "updated"
    await _looked(run_id)
    assert [(a["state"], a["why"]) for a in (await _view(run_id))["added"]] == [
        ("warned", "It is about Franz Kafka."), ("ok", "It fits."), ("refused", "It is about Franz Kafka.")]
    assert (await runs.source_action(run_id, c, "remove")).code == "updated"
    assert (await runs.source_action(run_id, c, "remove")).code == "refused", "it is gone already"
    assert (await runs.source_action(run_id, mine, "retry")).code == "refused", "not a move for that one"
    await runs.approve_plan(run_id)
    await settle_runs()
    assert set(gate.reads.passes[0][1][3:]) == {MINE, "https://b.example/y"}


async def test_a_source_still_being_looked_at_is_read_all_the_same(gate, monkeypatch):
    release = threading.Event()
    gate.state.gates.append(type("G", (), {"release": release}))

    def slow(src, **kw):
        assert release.wait(10)
        return Found("refused", "late", ("use",)), []

    monkeypatch.setattr(additions, "look", slow)
    run_id = await _at_plan_gate(gate)
    await runs.add_sources(run_id, [{"url": MINE}])
    assert (await _view(run_id))["added"][0]["state"] == "checking"
    await runs.approve_plan(run_id)
    release.set()
    await settle_runs()
    assert gate.reads.passes[0][1][-1] == MINE and await _source_statuses(gate, run_id) == {MINE: "ingested"}


async def test_a_look_that_breaks_never_holds_a_source_back(gate, monkeypatch, caplog):
    monkeypatch.setattr(additions, "look", lambda src, **kw: 1 / 0)
    run_id = await _at_plan_gate(gate)
    await _add(run_id, {"url": MINE})
    (a,) = (await _view(run_id))["added"]
    assert a["state"] == "unchecked" and "used as it is" in a["why"] and a["moves"] == ["retry", "remove"]
    assert "ZeroDivisionError" in caplog.text
    common._inflight.clear()                            # after a restart nobody has looked at it: said, and used
    await gate.lib.set_source_check(run_id, MINE, None, status="pending")
    assert (await _view(run_id))["added"][0]["state"] == "unchecked"


async def test_a_new_draft_of_the_plan_keeps_the_choice(gate):
    run_id = await _at_plan_gate(gate)
    await runs.choose_sources(run_id, [IDS[2]])
    await _add(run_id, {"url": MINE})
    assert (await runs.edit_plan(run_id, "more about cost")).code == "started"
    await settle_runs()
    view = await _view(run_id)
    assert (view["gate"], _on(view), len(view["added"])) == ("plan", [True, True, False], 1)
    assert (await _values(gate, run_id))["left_out"] == [PAGES[2]], "the scout knows it, too"


async def test_append_at_the_plan_step_says_approve_takes_it_in(gate):
    run_id = await _at_plan_gate(gate)
    u = _update()
    await history.append_cmd(u, _ctx(gate, [run_id, MINE]))
    assert "Approve" in u.message.reply_text.await_args.args[0]
    common._inflight.clear()
    await history.continue_cmd(_update(), _ctx(gate, [run_id]))
    assert _sent(gate)[-1] == f"📎 Run `{run_id}` has 1 pending appended source(s): ✅ Approve takes them in."


# ---------------------------------------------------------------------------
# The report step
# ---------------------------------------------------------------------------

async def _reported(gate, *left: str) -> str:
    """A run at its report step, the sources ``left`` unticked at its plan step."""
    run_id = await _at_plan_gate(gate)
    if left:
        await runs.choose_sources(run_id, list(left))
    await runs.approve_plan(run_id)
    await settle_runs()
    return run_id


async def test_the_report_step_lists_what_was_read_and_how_it_is_used(gate):
    run_id = await _reported(gate, IDS[2])
    view = await _view(run_id)
    assert view["gate"] == "report" and [(s["n"], s["cited"], s["relevance"], s["on"]) for s in view["sources"]] == [
        (1, 1, 4, True), (2, 1, 4, True)]
    assert [(s["id"], s["title"], s["moves"]) for s in view["unread"]] == [(IDS[2], "Page 3", ["read"])]
    assert view["apply"] == {"action": None, "problem": None, "text": "Nothing has changed."}


async def test_apply_rewrites_the_report_without_a_source_it_cites(gate):
    run_id = await _reported(gate)
    await runs.choose_sources(run_id, [IDS[1]])
    apply = (await _view(run_id))["apply"]
    assert apply["action"] == "revise" and "[2]" in apply["text"]
    assert (await runs.report_action(run_id, "apply")).code == "started"
    await settle_runs()
    v = await _values(gate, run_id)
    assert v["revision_notes"] == [REVISE_NOTE + SOURCES_NOTE] and v["revise_rounds"] == 1 and len(gate.reads.passes) == 1
    assert [n["source_id"] for n in v["evidence"]] == [1, 3] and v["sections"][0]["md"] == "Claim [1]."
    assert (await _view(run_id))["apply"]["action"] is None, "applied"
    await runs.choose_sources(run_id, [])               # a tick given back: its note returns, nothing is read again
    assert (await _view(run_id))["apply"]["action"] == "revise"
    await runs.report_action(run_id, "apply")
    await settle_runs()
    v = await _values(gate, run_id)
    assert v["sections"][0]["md"] == "Claim [1]. Claim [2]." and len(gate.reads.passes) == 1


async def test_apply_says_how_much_is_written_again(gate):
    """A report without sections (tldr, short) is one text, and a change rewrites all of it."""
    run_id = await _reported(gate)
    await runs.choose_sources(run_id, [IDS[1]])
    assert (await _view(run_id))["apply"]["text"] == "Leaves out [2]. The whole text is written again."
    await gate.graph.aupdate_state(common._inflight[run_id].cfg, {"outline": {"sections": [{"title": "S"}], "changed_sections": []}})
    assert (await _view(run_id))["apply"]["text"] == "Leaves out [2]. The parts this changes are written again."


async def test_apply_spends_no_round_when_the_report_does_not_rest_on_it(gate):
    run_id = await _reported(gate)
    out = await runs.report_action(run_id, "apply")
    assert (out.code, out.text) == ("updated", "Nothing has changed.")
    await runs.choose_sources(run_id, [IDS[2]])
    out = await runs.report_action(run_id, "apply")
    assert out.code == "updated" and "stays as it is" in out.text
    assert not (await _values(gate, run_id)).get("revise_rounds") and (await _view(run_id))["gate"] == "report"
    assert (await runs.report_action(run_id, "send")).code == "delivered", "nothing in the report rests on it"


async def test_apply_reads_the_new_sources_and_no_others(gate):
    run_id = await _reported(gate)
    await runs.choose_sources(run_id, [IDS[0]])
    await _add(run_id, {"url": MINE})
    assert (await _view(run_id))["apply"]["action"] == "extend"
    assert (await runs.report_action(run_id, "apply")).code == "started"
    await settle_runs()
    assert gate.reads.passes[1:] == [(True, [MINE])] and await _source_statuses(gate, run_id) == {MINE: "ingested"}
    v = await _values(gate, run_id)
    assert v["extend_rounds"] == 1 and [n["source_id"] for n in v["evidence"]] == [2, 3, 4]
    assert (await runs.report_action(run_id, "extend")).code == "started"
    await settle_runs()
    assert gate.reads.passes[2][0] is False, "a later Extend searches again"


async def test_extend_and_revise_carry_the_choice(gate):
    run_id = await _reported(gate)
    await runs.choose_sources(run_id, [IDS[0]])
    assert (await runs.report_action(run_id, "extend")).code == "started"
    await settle_runs()
    assert [n["source_id"] for n in (await _values(gate, run_id))["evidence"]] == [2, 3]
    await runs.choose_sources(run_id, [IDS[1]])
    assert (await runs.report_action(run_id, "revise", feedback="shorter")).code == "started"
    await settle_runs()
    v = await _values(gate, run_id)
    assert [n["source_id"] for n in v["evidence"]] == [1, 3] and v["revision_notes"][-1] == REVISE_NOTE + "shorter"


async def test_a_report_is_not_sent_with_a_source_the_reader_left_out(gate):
    run_id = await _reported(gate)
    await runs.choose_sources(run_id, [IDS[0], IDS[2]])
    out = await runs.report_action(run_id, "send")
    assert out.code == "refused" and "[1]" in out.text and "[3]" not in out.text and "Apply" in out.text and "tick" in out.text
    assert (await _view(run_id))["gate"] == "report"
    await runs.choose_sources(run_id, [IDS[2]])
    assert (await runs.report_action(run_id, "send")).code == "delivered"


async def test_a_report_keeps_something_to_rest_on(gate):
    run_id = await _reported(gate)
    await runs.choose_sources(run_id, IDS)
    for action in ("apply", "extend", "revise"):
        out = await runs.report_action(run_id, action, feedback="shorter")
        assert out.code == "refused" and "keep at least one" in out.text, action
    v = await _values(gate, run_id)
    assert not v.get("left_out") and not v.get("extend_rounds"), "nothing was written"


@pytest.mark.parametrize("rounds,what", [({"revise_rounds": MAX_REVISE_ROUNDS}, "ticks"), ({"extend_rounds": MAX_EXTEND_ROUNDS}, "added")])
async def test_a_used_up_allowance_says_how_to_go_on(gate, rounds, what):
    run_id = await _reported(gate)
    await gate.graph.aupdate_state(common._inflight[run_id].cfg, rounds)
    await (runs.choose_sources(run_id, [IDS[0]]) if what == "ticks" else _add(run_id, {"url": MINE}))
    out = await runs.report_action(run_id, "apply")
    assert out.code == "refused" and "already used" in out.text and f"/continue {run_id}" in out.text


async def test_a_source_left_out_before_the_research_is_read_after_all(gate):
    run_id = await _reported(gate, IDS[2])
    assert (await runs.source_action(run_id, IDS[2], "read")).code == "updated"
    await _looked(run_id)
    view = await _view(run_id)
    assert view["unread"] == [] and [a["ref"] for a in view["added"]] == [PAGES[2]]
    await runs.report_action(run_id, "apply")
    await settle_runs()
    assert gate.reads.passes[1:] == [(True, [PAGES[2]])]


async def test_a_source_that_could_not_be_read_says_why_and_may_be_tried_again(gate):
    run_id = await _reported(gate)
    await _add(run_id, {"url": MINE})
    gate.state.research = lambda s, runtime: {"append_only": False, "errors": [f"fetch {MINE} failed: HTTP 403 (rungs tried: native)"]}
    await runs.report_action(run_id, "apply")
    await settle_runs()
    (a,) = (await _view(run_id))["added"]
    assert a["state"] == "failed" and "HTTP 403" in a["why"] and a["moves"] == ["retry", "remove"]
    await runs.source_action(run_id, a["id"], "retry")
    await _looked(run_id)
    assert (await _view(run_id))["added"][0]["state"] == "ok"


async def test_a_finished_run_goes_on_with_the_choice(gate):
    run_id = await _reported(gate)
    await runs.choose_sources(run_id, [IDS[2]])
    await runs.report_action(run_id, "send")
    row = await gate.lib.get_run(run_id)
    assert (await runs.continue_run(row, chat_id=CHAT)).code == "started"
    await settle_runs()
    assert [n["source_id"] for n in (await _values(gate, run_id))["evidence"]] == [1, 2]


async def test_two_messages_at_once_are_added_one_after_the_other(gate):
    run_id = await _at_plan_gate(gate)
    await asyncio.gather(*(runs.add_sources(run_id, [{"url": f"https://m{i}.example"}]) for i in range(4)))
    await _looked(run_id)
    assert len((await _view(run_id))["added"]) == 4

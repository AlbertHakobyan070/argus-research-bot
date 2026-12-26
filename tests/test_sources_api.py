"""The sources of a waiting run over HTTP (webapp/sources_api.py), for the Mini App and for another program: the real
driver on a stubbed graph (test_runs_driver.py) behind the real console app.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_sources_api.py -q
"""
from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer

from argus.bot import common, runs
from argus.bot.additions import NOTE_MAX, Found
from argus.webapp import api, server

from helpers import settle_runs
from test_gate_sources import IDS, MINE, NOTE, PAGES, _looked, gate  # noqa: F401
from test_runs_driver import CHAT, _at_plan_gate, _at_report_gate, _snap, env  # noqa: F401
from webapp_fakes import SERVICE_HOST, SERVICE_TOKEN, TOKEN, auth, bearer

ME = auth(CHAT)


@pytest.fixture
async def web(gate):                                    # noqa: F811
    deps = api.Deps(runs=runs, library=gate.lib, bot=gate.bot, bot_data=gate.app.bot_data, bot_token=TOKEN, allowed_user_id=CHAT,
                    max_age_s=3600, reports_root=gate.tmp_path, service_token=SERVICE_TOKEN,
                    service_hosts=frozenset({SERVICE_HOST}))
    async with TestClient(TestServer(server.build_app(deps))) as client:
        yield client


async def _ask(web, method: str, path: str, body=None, *, status: int = 200, headers=None) -> dict:
    r = await web.request(method, f"/api/runs/{path}".rstrip("/"), headers=headers or ME, json=body)
    assert r.status == status, await r.text()
    return await r.json()


async def test_the_list_and_its_ticks(gate, web):       # noqa: F811
    run_id = await _at_plan_gate(gate)
    view = await _ask(web, "GET", f"{run_id}/sources")
    assert view["gate"] == "plan" and [(s["id"], s["title"], s["on"]) for s in view["sources"]] == [
        (IDS[i], f"Page {i + 1}", True) for i in range(3)]
    out = await _ask(web, "PUT", f"{run_id}/sources", {"left_out": [IDS[1]]})
    assert out["outcome"] == "updated" and [s["on"] for s in out["sources"]["sources"]] == [True, False, True]
    assert out["sources"] == await _ask(web, "GET", f"{run_id}/sources"), "a change answers with the list as it is then"


async def test_what_is_added_gets_its_own_answer(gate, web):    # noqa: F811
    gate.found = {MINE: Found("refused", "It is about Franz Kafka.", ("use", "remove"), "Kafka", 0, 4)}
    run_id = await _at_plan_gate(gate)
    out = await _ask(web, "POST", f"{run_id}/sources", {"items": [
        {"url": MINE}, {"url": "http://localhost/x"}, {"text": NOTE, "name": "years.md"}, {"text": f"{PAGES[2]} https://b.example/y"}]})
    assert [i["state"] for i in out["items"]].count("refused") == 1 and "http://localhost/x" in out["message"]
    assert {i["state"] for i in out["items"]} == {"checking", "refused"} and len(out["sources"]["added"]) == 4
    await _looked(run_id)
    (mine,) = [a for a in (await _ask(web, "GET", f"{run_id}/sources"))["added"] if a["ref"] == MINE]
    assert (mine["state"], mine["why"], mine["moves"]) == ("refused", "It is about Franz Kafka.", ["use", "remove"])
    out = await _ask(web, "POST", f"{run_id}/sources/{mine['id']}", {"action": "use"})
    assert [a["state"] for a in out["sources"]["added"] if a["ref"] == MINE] == ["warned"]
    out = await _ask(web, "POST", f"{run_id}/sources/{mine['id']}", {"action": "remove"})
    assert MINE not in [a["ref"] for a in out["sources"]["added"]]
    body = await _ask(web, "POST", f"{run_id}/sources/{mine['id']}", {"action": "retry"}, status=409)
    assert body["error"]["code"] == "refused" and "no longer possible" in body["error"]["message"]


async def test_nothing_that_can_be_used_is_409_with_every_reason(gate, web):    # noqa: F811
    run_id = await _at_plan_gate(gate)
    body = await _ask(web, "POST", f"{run_id}/sources", {"items": [{"url": "http://localhost/x"}, {"text": "%PDF", "name": "a.pdf"}]},
                      status=409)
    text = body["error"]["message"]
    assert "http://localhost/x" in text and "a.pdf" in text and (await _ask(web, "GET", f"{run_id}/sources"))["added"] == []


@pytest.mark.parametrize("method, path, body", [
    ("PUT", "", {}), ("PUT", "", {"left_out": "all"}), ("PUT", "", {"left_out": [1]}), ("PUT", "", {"left_out": ["x"] * 501}),
    ("POST", "", {}), ("POST", "", {"items": []}), ("POST", "", {"items": [MINE]}), ("POST", "", {"items": [{"url": 1}]}),
    ("POST", "", {"items": [{"ref": "asset:1"}]}), ("POST", "", {"items": [{"url": MINE, "local_path": "/etc/passwd"}]}),
    ("POST", "", {"items": [{"name": "a.md"}]}), ("POST", "", {"items": [{"url": MINE}] * 51}),
    ("POST", f"/{IDS[0]}", {}), ("POST", f"/{IDS[0]}", {"action": "delete"})])
async def test_bad_bodies_are_400_and_change_nothing(gate, web, method, path, body):    # noqa: F811
    run_id = await _at_plan_gate(gate)
    before = await runs.sources_view(run_id)
    out = await _ask(web, method, f"{run_id}/sources{path}", body, status=400)
    assert out["error"]["code"] == "bad_request" and await runs.sources_view(run_id) == before


async def test_a_run_that_does_not_wait_says_so(gate, web):     # noqa: F811
    await _ask(web, "GET", "nope0001/sources", status=404)
    await _ask(web, "PUT", "nope0001/sources", {"left_out": []}, status=404)
    run_id = await _at_report_gate(gate)
    await runs.report_action(run_id, "send")
    body = await _ask(web, "GET", f"{run_id}/sources", status=409)
    assert body["error"]["code"] == "refused" and "approval step" in body["error"]["message"]


async def test_a_note_may_be_as_long_as_the_chat_takes_it(gate, web):    # noqa: F811
    run_id = await _at_plan_gate(gate)
    text = "Сколько стоит. " * (NOTE_MAX // 15)         # over a megabyte as it travels
    out = await _ask(web, "POST", f"{run_id}/sources", {"items": [{"text": text, "name": "long.md"}]})
    assert [i["state"] for i in out["items"]] == ["checking"]
    body = await _ask(web, "POST", f"{run_id}/sources", {"items": [{"text": "ж" * 9_000_000, "name": "far too long.md"}]}, status=413)
    assert body["error"]["code"]


async def test_the_choice_is_applied_to_the_report(gate, web):  # noqa: F811
    run_id = await _at_report_gate(gate)
    out = await _ask(web, "PUT", f"{run_id}/sources", {"left_out": [IDS[0]]})
    assert out["sources"]["apply"]["action"] and "[1]" in out["sources"]["apply"]["text"]
    assert (await _ask(web, "POST", f"{run_id}/report", {"action": "apply"}))["outcome"] == "started"
    await settle_runs()
    assert "[1]" not in (await _snap(gate, run_id)).values["sections"][0]["md"]


async def test_another_program_goes_through_the_plan_step_on_its_own(gate, web):        # noqa: F811
    agent = bearer()
    run_id = (await _ask(web, "POST", "", {"topic": "Kafka or RabbitMQ", "length": "short"}, headers=agent))["run_id"]
    await common._inflight[run_id].task
    view = await _ask(web, "GET", f"{run_id}/sources", headers=agent)
    await _ask(web, "PUT", f"{run_id}/sources", {"left_out": [view["sources"][1]["id"]]}, headers=agent)
    await _ask(web, "POST", f"{run_id}/sources", {"items": [{"url": MINE}, {"text": NOTE, "name": "ours.md"}]}, headers=agent)
    await _looked(run_id)
    states = {a["state"] for a in (await _ask(web, "GET", f"{run_id}/sources", headers=agent))["added"]}
    assert states == {"ok"}
    assert (await _ask(web, "POST", f"{run_id}/plan", {"action": "approve"}, headers=agent))["outcome"] == "started"
    await settle_runs()
    ((_, read),) = gate.reads.passes
    assert PAGES[1] not in read and MINE in read and len(read) == 4
    # what it cites is the owner's to judge: a program reads the list there, and changes nothing
    view = await _ask(web, "GET", f"{run_id}/sources", headers=agent)
    assert view["gate"] == "report"
    for method, path, body in (("PUT", "", {"left_out": [IDS[0]]}), ("POST", "", {"items": [{"url": "https://b.example/y"}]}),
                               ("POST", f"/{IDS[0]}", {"action": "read"})):
        out = await _ask(web, method, f"{run_id}/sources{path}", body, status=409, headers=agent)
        assert "plan step" in out["error"]["message"]
    assert await _ask(web, "GET", f"{run_id}/sources") == view
    r = await web.post(f"/api/runs/{run_id}/report", headers=agent, json={"action": "apply"})
    assert r.status == 401


async def test_another_program_does_not_learn_of_the_owners_sources(gate, web):         # noqa: F811
    run_id = await _at_plan_gate(gate)
    for method, path, body in (("GET", "", None), ("PUT", "", {"left_out": []}), ("POST", "", {"items": [{"url": MINE}]}),
                               ("POST", f"/{IDS[0]}", {"action": "remove"})):
        out = await _ask(web, method, f"{run_id}/sources{path}", body, status=404, headers=bearer())
        assert out["error"] == {"code": "not_found", "message": f"no run {run_id}"}

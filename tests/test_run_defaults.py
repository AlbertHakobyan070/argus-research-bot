"""What a new run starts with when nothing else is said (run_defaults.py): kept on the console's Settings page, read by
/research, the 🔎 button under a link and the New research form.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_run_defaults.py -q
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from argus import report_formats as formats
from argus import run_defaults
from argus.bot import read, research, runs
from argus.graph.run_config import RunConfig
from argus.library import Library
from argus.run_defaults import Defaults

from helpers import fake_engines_snapshot
from test_webapp_api import engines  # noqa: F401  (a fixture)
from webapp_fakes import USER_ID, FakeRuns, auth, make_app

CHECK = formats.Choice("comparison", ("latency", "cost"))
MINE = {"length": "long", "depth": "exhaustive", "format": "db-check", "web": "free", "recency": "m"}
ARGUS_OWN = {"length": "short", "depth": None, "web": "exa", "overrides": {}}


@pytest.fixture
async def lib(tmp_path):
    lib = Library(tmp_path / "library.sqlite")
    await lib.open()
    await formats.keep(lib, "db-check", CHECK)
    yield lib
    await lib.close()


# ---------------------------------------------------------------------------
# The setting
# ---------------------------------------------------------------------------

async def test_without_a_setting_a_run_starts_as_it_always_did(lib):
    for library in (lib, None):
        assert await run_defaults.load(library) == (Defaults(), {})
        assert await run_defaults.start_options(library) == ARGUS_OWN


async def test_what_is_kept_is_what_a_run_starts_with(lib):
    assert await run_defaults.save(lib, MINE) == Defaults(**MINE)
    options = await run_defaults.start_options(lib)
    assert options == {"length": "long", "depth": "exhaustive", "web": "free",
                       "overrides": {"compose.format": "comparison", "compose.criteria": ["latency", "cost"], "recency": "m"}}
    rc = RunConfig.from_preset(**options, engines=fake_engines_snapshot(), origin="telegram")
    assert (rc.research.waves, rc.recency, rc.search.providers_enabled[0]) == (5, "m", "ddgs")


async def test_what_the_command_says_wins(lib):
    await run_defaults.save(lib, MINE)
    said = await run_defaults.start_options(lib, length="tldr", web="exa", choice=formats.Choice("tradeoffs"))
    assert said == {"length": "tldr", "depth": "exhaustive", "web": "exa",
                    "overrides": {"compose.format": "tradeoffs", "recency": "m"}}
    assert (await run_defaults.start_options(lib, choice=formats.Choice()))["overrides"] == {"recency": "m"}, "/format auto"


async def test_saving_replaces_the_whole_setting(lib):
    await run_defaults.save(lib, MINE)
    assert await run_defaults.save(lib, {"web": "free", "length": "short"}) == Defaults(web="free")
    assert await lib.get_json(run_defaults.SETTING) == {"web": "free"}, "Argus's own values are not frozen into the setting"
    await run_defaults.save(lib, {})
    assert await run_defaults.load(lib) == (Defaults(), {})


@pytest.mark.parametrize("raw,why", [
    ({"length": "huge"}, "length must be one of tldr, short, medium, long, lecture"),
    ({"length": None}, "length must be one of"), ({"length": ["short"]}, "length must be one of"),
    ({"depth": "bottomless"}, "depth must be one of quick, standard, deep, exhaustive"),
    ({"web": "bing"}, "web must be one of exa, free"), ({"recency": "decade"}, "recency must be one of d, w, m, y, any"),
    ({"format": "matrix"}, "format must be one of auto, plain, .*, db-check"),
    ({"web": "free", "colour": "red"}, "no default called 'colour'"),
])
async def test_what_does_not_fit_is_refused_and_nothing_changes(lib, raw, why):
    await run_defaults.save(lib, MINE)
    with pytest.raises(ValueError, match=why):
        await run_defaults.save(lib, raw)
    assert await run_defaults.load(lib) == (Defaults(**MINE), {})


async def test_a_format_that_was_deleted_counts_as_auto_and_is_named(lib):
    await run_defaults.save(lib, MINE)
    await formats.drop(lib, "db-check")
    said, lost = await run_defaults.load(lib)
    assert (said.format, said.length, lost) == ("auto", "long", {"format": "db-check"})
    assert (await run_defaults.start_options(lib))["overrides"] == {"recency": "m"}


@pytest.mark.parametrize("recency", run_defaults.RECENCY)
def test_every_window_is_one_a_run_can_have(recency):
    RunConfig.from_preset(length="short", engines=fake_engines_snapshot(), overrides={"recency": recency}, origin="telegram")


# ---------------------------------------------------------------------------
# The chat
# ---------------------------------------------------------------------------

@pytest.fixture
def started(monkeypatch):
    """What ``runs.start_run`` was asked for."""
    monkeypatch.setattr(research, "_allowed", lambda s, uid: True)
    monkeypatch.setattr(research, "get_settings", lambda: None)
    calls = []

    async def start_run(**kw):
        calls.append(kw)
        return runs.Outcome("started", "", "r1")

    monkeypatch.setattr(runs, "start_run", start_run)
    return calls


def _update():
    return SimpleNamespace(effective_user=SimpleNamespace(id=1), effective_chat=SimpleNamespace(id=1),
                           message=SimpleNamespace(reply_text=AsyncMock()))


def _ctx(lib, *args):
    return SimpleNamespace(args=list(args), application=SimpleNamespace(bot_data={"library": lib}, bot=MagicMock()))


async def test_research_starts_with_the_defaults_and_its_own_words_win(lib, started):
    await run_defaults.save(lib, MINE)
    await research.research_cmd(_update(), _ctx(lib, "Kafka", "at", "home"))
    await research.research_cmd(_update(), _ctx(lib, "/exa", "/length", "short", "/format", "auto", "Kafka"))
    first, second = started
    assert (first["topic"], first["length"], first["depth"], first["web"]) == ("Kafka at home", "long", "exhaustive", "free")
    assert first["overrides"]["compose.criteria"] == ["latency", "cost"] and first["overrides"]["recency"] == "m"
    assert (second["length"], second["web"], second["overrides"]) == ("short", "exa", {"recency": "m"})


async def test_the_research_button_under_a_link_starts_with_them_too(lib, started):
    await run_defaults.save(lib, {"length": "medium"})
    key = read._pool_put(1, "https://example.org/a what is new?")
    await read.handle_callback(_update(), _ctx(lib), "res", key)
    assert [(c["topic"], c["length"]) for c in started] == [("https://example.org/a what is new?", "medium")]


async def test_a_quick_answer_does_not_ask_them(lib, started):
    await run_defaults.save(lib, MINE)
    await research.ask_cmd(_update(), _ctx(lib, "why", "is", "the", "sky", "blue"))
    assert started[0]["quick"] is True and "depth" not in started[0] and started[0].get("web", "exa") == "exa"


# ---------------------------------------------------------------------------
# The console
# ---------------------------------------------------------------------------

@pytest.fixture
async def console(tmp_path, lib, engines):  # noqa: F811
    fake = FakeRuns()
    async with TestClient(TestServer(make_app(fake, reports_root=tmp_path, library=lib))) as client:
        yield SimpleNamespace(client=client, fake=fake)


async def _answer(response, status=200):
    assert response.status == status, await response.text()
    return json.loads(await response.text())


async def test_the_console_keeps_them_and_its_form_starts_with_them(console, lib):
    said = await _answer(await console.client.get("/api/config/presets", headers=auth()))
    assert (said["defaults"], said["defaults_lost"]) == ({"length": "short", "depth": None, "format": "auto", "web": "exa", "recency": None}, {})
    kept = await _answer(await console.client.put("/api/settings/runs", headers=auth(), json=MINE))
    assert kept == {"defaults": MINE}
    assert (await _answer(await console.client.get("/api/config/presets", headers=auth())))["defaults"] == MINE
    refused = await _answer(await console.client.put("/api/settings/runs", headers=auth(), json={"length": "huge"}), 400)
    assert refused["error"]["code"] == "bad_request" and "length must be one of" in refused["error"]["message"]
    await formats.drop(lib, "db-check")
    said = await _answer(await console.client.get("/api/config/presets", headers=auth()))
    assert (said["defaults"]["format"], said["defaults_lost"]) == ("auto", {"format": "db-check"})


async def test_a_program_that_starts_a_run_gets_what_the_api_says(console, lib):
    await run_defaults.save(lib, MINE)
    await _answer(await console.client.post("/api/runs", headers=auth(), json={"topic": "x"}))
    assert console.fake.calls == [("start_run", {"chat_id": USER_ID, "user_id": USER_ID, "topic": "x", "overrides": {}, "origin": "webapp"})]

"""The console's Recipes (webapp/recipes.py, webapp/recipes_api.py): what a report of a format and a length is made of,
the configuration behind a choice, and what is known of the user's finished reports.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_recipes.py -q
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from argus import report_formats as formats
from argus import run_defaults
from argus.graph.archetypes import OWN_HEADINGS, TEMPLATES
from argus.graph.assemble import assemble_draft
from argus.graph.run_config import PRESETS, RunConfig
from argus.graph.state import VALID_LENGTHS
from argus.graph.synthesis_modes import SYNTHESIS_MODES
from argus.webapp import recipes

from helpers import fake_engines_snapshot
from test_webapp_api import engines  # noqa: F401  (a fixture)
from webapp_fakes import FakeLibrary, FakeRuns, auth, make_app, seed_run

OWN = {"db-check": formats.Choice("comparison", ("latency", "cost")),
       "vendor": formats.Choice("evaluation", ("price",), ("What it is", "Risks"))}


def _config(length="short", **kw) -> RunConfig:
    return RunConfig.from_preset(length=length, engines=fake_engines_snapshot(), origin="telegram", **kw)


# ---------------------------------------------------------------------------
# The configuration
# ---------------------------------------------------------------------------

def test_every_setting_says_what_it_does_and_every_line_has_its_setting():
    settings = recipes.values(_config())
    assert set(recipes.ABOUT) == set(settings)
    assert all(about[0].isupper() and about.endswith(".") and len(about) <= 160 for about in recipes.ABOUT.values())


def test_the_engines_of_a_run_are_never_among_them():
    rc = _config("long", overrides={"research.waves": 2})
    assert "fake-model" in rc.model_dump_json()
    said = json.dumps(recipes.rows(recipes.values(rc), recipes.usual("long")))
    assert "fake" not in said and "engines" not in said and "origin" not in said


def test_a_value_that_differs_from_the_usual_says_what_is_usual():
    rows = {r["key"]: r for r in recipes.rows(recipes.values(_config("short", depth="deep", web="free")), recipes.usual("short"))}
    assert (rows["research.waves"]["value"], rows["research.waves"]["usual"]) == (4, 1)
    assert rows["search.providers_enabled"]["usual"] == ["exa", "ddgs", "arxiv", "github"]
    assert "usual" not in rows["fetch.timeout_s"] and "usual" not in rows["recency"]
    assert list(rows)[0] == "recency" and [r["group"] for r in rows.values()] == sorted(
        (r["group"] for r in rows.values()), key=recipes.GROUPS.index), "in groups, in the order the run goes through them"


def test_the_configuration_of_an_older_run_is_read_as_it_was_kept():
    kept = json.loads(_config("medium").model_dump_json())
    del kept["compose"]["calculations"], kept["recency"]
    kept["research"]["a_setting_that_is_gone"] = 7
    rows = {r["key"]: r for r in recipes.rows(recipes.values(kept), recipes.usual("medium"))}
    assert rows["research.a_setting_that_is_gone"] == {"key": "research.a_setting_that_is_gone", "group": "research", "about": "", "value": 7}
    assert "compose.calculations" not in rows and rows["research.waves"]["value"] == 3 and "usual" not in rows["research.waves"]


def test_what_to_use_again_leaves_out_what_goes_without_saying():
    assert recipes.use(json.loads(_config().model_dump_json())) == {"length": "short"}
    rc = _config("long", depth="exhaustive", web="free", overrides={
        **OWN["vendor"].overrides(), "recency": "m", "research.waves": 2, "fetch.chain": ["native"]})
    assert recipes.use(json.loads(rc.model_dump_json())) == {
        "length": "long", "depth": "exhaustive", "web": "free", "recency": "m",
        "format": {"format": "evaluation", "criteria": ["price"], "sections": ["What it is", "Risks"]},
        "overrides": {"research.waves": 2, "fetch.chain": ["native"]}}


# ---------------------------------------------------------------------------
# What a report is made of
# ---------------------------------------------------------------------------

def _parts(choice, length) -> dict:
    return {p["title"]: p for p in recipes.parts(choice, length)}


def test_a_short_report_is_one_text_between_the_answer_and_the_analysis():
    parts = _parts(formats.Choice("comparison"), "short")
    assert list(parts) == ["TL;DR", "At a glance", "Findings", "Code samples", "Analysis", "Notes", "Sources"]
    assert parts["At a glance"]["about"].startswith("A table, options by criteria")
    assert "600 to 1,600 characters" in parts["Findings"]["about"]
    assert [i["title"] for i in parts["Analysis"]["inside"]] == [
        "Key takeaways", "Where sources agree and disagree", "Open questions and limits"]
    assert _parts(OWN["db-check"], "short")["At a glance"]["about"].startswith("A table, options by latency, cost")


def test_a_longer_one_has_the_formats_sections_and_the_whole_analysis():
    parts = _parts(formats.Choice("forecast"), "medium")
    assert list(parts) == ["TL;DR", "Sections", "Code samples", "Analysis", "Notes", "Sources"], "a format in prose has no block"
    assert [(i["title"], i["about"]) for i in parts["Sections"]["inside"]] == TEMPLATES["forecast"]["sectioned"]
    assert parts["Sections"]["about"].startswith("Up to 4")
    assert [i["title"] for i in parts["Analysis"]["inside"]] == list(TEMPLATES["forecast"]["analyst_sections"])


def test_auto_says_what_is_decided_later():
    parts = _parts(formats.Choice(), "medium")
    assert "Argus decides" in parts["At a glance"]["about"] and "inside" not in parts["Sections"]
    assert "Only for a forecast or a decision" in str(parts["Analysis"]["inside"])
    assert "At a glance" not in _parts(formats.Choice("plain"), "medium") and "Code samples" not in _parts(formats.Choice("plain"), "medium")


def test_a_tldr_is_one_paragraph_whatever_the_format():
    assert list(_parts(formats.Choice(), "tldr")) == ["TL;DR", "Findings", "Notes", "Sources"]
    for choice in (formats.Choice("comparison"), OWN["vendor"]):
        assert list(_parts(choice, "tldr")) == ["TL;DR", "At a glance", "Findings", "Code samples", "Notes", "Sources"]
    assert "Worked numbers" not in str(_parts(formats.Choice(), "tldr"))


def test_the_users_own_sections_stand_in_their_order_at_every_length_but_a_tldr():
    for length in ("short", "medium", "long", "lecture"):
        parts = _parts(OWN["vendor"], length)
        assert [i["title"] for i in parts["Sections"]["inside"]] == ["What it is", "Risks"] and "Findings" not in parts


def test_a_lecture_goes_in_parts_and_ends_with_how_it_was_researched():
    parts = recipes.parts(formats.Choice("sota_review"), "lecture")
    assert parts[0]["title"] == "Executive TL;DR" and parts[-1]["title"] == "Appendix"
    assert [i["title"][:8].strip(" \u2014") for i in parts[1]["inside"]] == ["Part I", "Part II", "Part III", "Part IV"]


@pytest.mark.parametrize("length", VALID_LENGTHS)
@pytest.mark.parametrize("name", [*formats.LABELS, *OWN])
def test_the_parts_stand_in_the_order_the_report_is_put_together_in(name, length):
    parts = recipes.parts(formats.resolve(name, OWN), length)
    assert all(p["title"] and p["about"] for part in parts for p in (part, *part.get("inside", ())))
    said = [p["title"] for p in parts if p["title"] != "Appendix"]             # it stands below the footer
    report = assemble_draft(
        tldr="x", tldr_heading=said[0], glance="x" * ("At a glance" in said), code="x" * ("Code samples" in said),
        sections=[{"title": "Sections", "md": "x [1]"}], flat="Findings" in said, analysis_md="x" * ("Analysis" in said),
        appendices=["## Notes\n\nx"], fetched=[{"title": "t", "url": "u"}])
    assert [ln[3:] for ln in report.split("\n") if ln.startswith("## ")] == said
    assert all(t.casefold() in OWN_HEADINGS or t in ("Executive TL;DR", "Sections", "Notes") for t in said)


# ---------------------------------------------------------------------------
# Samples
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("block,shows", [("table", "<table>"), ("sides", "<strong>Against</strong>"),
                                         ("scorecard", "Reading</th>"), ("diagram", '<svg class="diagram"')])
def test_a_sample_is_drawn_as_a_reports_own_block_is(block, shows):
    sample = recipes.sample(block)
    assert shows in sample and 'class="cite"' in sample
    assert not [w for w in ("Planned as", "\u2013", "checked against") if w in sample], "whole, every cell filled, and no claim of a check"


def test_every_kind_of_block_has_a_sample_and_prose_has_none():
    assert {t["block"] for t in TEMPLATES.values()} - {None} == set(recipes.SAMPLES)
    assert recipes.sample(None) == ""


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------

def test_the_list_holds_every_format_length_and_depth():
    said = recipes.catalogue(OWN, [])
    assert [f["name"] for f in said["formats"]] == [f["name"] for f in formats.listed(OWN)]
    comparison = next(f for f in said["formats"] if f["name"] == "comparison")
    assert comparison["parts"][0] == dict(zip(("title", "about"), TEMPLATES["comparison"]["sectioned"][0]))
    assert comparison["analysis"] == list(TEMPLATES["comparison"]["analyst_sections"])
    vendor = next(f for f in said["formats"] if f["name"] == "vendor")
    assert [p["title"] for p in vendor["parts"]] == ["What it is", "Risks"] and vendor["criteria"] == ["price"]
    assert [length["name"] for length in said["lengths"]] == list(SYNTHESIS_MODES) and said["lengths"][3]["depth"] == "deep"
    assert [d["name"] for d in said["depths"]] == list(PRESETS)
    assert said["depths"][0]["lengths"] == ["TL;DR", "Short"] and said["depths"][3]["lengths"] == []
    waves = next(s for s in said["settings"] if s["key"] == "research.waves")
    assert waves["values"] == [PRESETS[d]["research"]["waves"] for d in PRESETS] and waves["about"] == recipes.ABOUT["research.waves"]


def _row(run_id, rc=None, **row):
    return {"run_id": run_id, "topic": f"topic {run_id}", "status": "done", "length": "short", "depth": "quick", "archetype": None,
            "updated_at": "2026-12-25T10:00:00+00:00", "config_json": rc.model_dump_json() if rc else None, **row}


def test_a_finished_report_is_listed_under_the_format_it_was_made_with():
    rows = [_row("asked", _config("long", web="free", overrides=OWN["db-check"].overrides())),
            _row("chosen", _config(), archetype="tradeoffs"), _row("old"), _row("waiting", _config(), status="awaiting_plan"),
            _row("prose", _config(overrides={"compose.format": "plain"}), archetype="comparison")]
    said = {r["run_id"]: r for r in recipes.catalogue(OWN, rows)["reports"]}
    assert set(said) == {"asked", "chosen", "prose"}, "one without a kept configuration has nothing to show, one not finished no report"
    assert (said["asked"]["format"], said["asked"]["name"], said["asked"]["label"], said["asked"]["web"]) == ("comparison", "db-check", "db-check", "free")
    assert (said["chosen"]["format"], said["chosen"]["name"], said["chosen"]["label"]) == ("tradeoffs", "tradeoffs", "Pros and cons, chosen by Argus")
    assert (said["prose"]["format"], said["prose"]["label"]) == ("plain", "Prose only")
    assert "config_json" not in said["asked"] and said["asked"]["topic"] == "topic asked"


# ---------------------------------------------------------------------------
# Over HTTP
# ---------------------------------------------------------------------------

@pytest.fixture
def lib():
    return FakeLibrary()


@pytest.fixture
async def console(tmp_path, lib, engines):  # noqa: F811
    fake = FakeRuns()
    app = make_app(fake, reports_root=tmp_path, library=lib)
    await formats.keep(lib, "db-check", OWN["db-check"])
    async with TestClient(TestServer(app)) as client:
        async def ask(path, status=200):
            r = await client.get(path, headers=auth())
            assert r.status == status, await r.text()
            return json.loads(await r.text())
        yield SimpleNamespace(ask=ask, client=client, fake=fake, seed=lambda *a, **kw: seed_run(fake, app, *a, **kw))


async def test_the_list_over_http_knows_the_users_formats_and_reports(console):
    console.seed("r1", status="done", config_json=_config(overrides=OWN["db-check"].overrides()).model_dump_json())
    said = await console.ask("/api/recipes")
    assert set(said) == {"formats", "lengths", "depths", "reports", "settings"}
    assert said["formats"][-1]["name"] == "db-check" and said["reports"][0]["name"] == "db-check"


async def test_the_configuration_of_a_choice(console):
    said = await console.ask("/api/recipes/config?format=db-check&length=long&depth=quick&web=free")
    rows = {r["key"]: r for r in said["settings"]}
    assert (said["length"], said["depth"], said["web"], said["exa_usd"]) == ("long", "quick", "free", 0)
    assert rows["compose.criteria"]["value"] == ["latency", "cost"] and rows["research.waves"]["usual"] == 4
    assert said["use"] == {"length": "long", "depth": "quick", "web": "free", "format": "db-check"}
    assert said["command"] == "/research /free /length long /format db-check" and "Quick on the plan card" in said["command_lacks"]
    assert "<table>" in said["sample"] and said["parts"][0]["title"] == "TL;DR"
    plain = await console.ask("/api/recipes/config?format=auto")
    assert (plain["length"], plain["depth"], plain["command"], plain["command_lacks"], plain["use"]) == (
        "short", "quick", "/research /exa /length short /format auto", "", {"length": "short"})
    assert plain["exa_usd"] == pytest.approx(6 * 0.005 + 12 * 0.001)


@pytest.mark.parametrize("query,why", [("format=matrix", "unknown report format"), ("length=huge", "length must be one of"),
                                       ("depth=huge", "depth must be one of"), ("web=bing", "web must be one of")])
async def test_a_choice_that_does_not_exist_is_refused(console, query, why):
    assert why in (await console.ask(f"/api/recipes/config?{query}", 400))["error"]["message"]


async def test_the_configuration_a_run_was_given(console):
    console.seed("r1", status="done", length="long", config_json=_config("long", overrides={"research.waves": 2}).model_dump_json())
    console.seed("old", status="done")
    said = await console.ask("/api/runs/r1/config")
    waves = next(r for r in said["settings"] if r["key"] == "research.waves")
    assert (waves["value"], waves["usual"]) == (2, 4) and said["use"] == {"length": "long", "overrides": {"research.waves": 2}}
    assert (said["length"], said["depth"], said["web"], said["label"]) == ("long", "deep", "exa", "Auto")
    assert "before" in (await console.ask("/api/runs/old/config", 404))["error"]["message"]
    assert (await console.ask("/api/runs/nope/config", 404))["error"]["code"] == "not_found"


# ---------------------------------------------------------------------------
# What the page offers for copying gives the same configuration
# ---------------------------------------------------------------------------

def _started_with(call: dict) -> dict:
    return recipes.values(RunConfig.from_preset(engines=fake_engines_snapshot(), origin="webapp",
                                                **{k: call[k] for k in ("length", "depth", "web", "overrides") if k in call}))


@pytest.mark.parametrize("rc", [
    _config("tldr"), _config("medium", depth="quick"), _config("long", web="free", overrides=OWN["vendor"].overrides()),
    _config(overrides={"compose.sections": ["Only this"], "recency": "any", "panel.enabled": False, "search.exa.num_results": 3}),
    _config(overrides={"compose.criteria": ["price"]}), _config(overrides={"compose.format": "tradeoffs", "compose.criteria": ["price"]})])
async def test_a_program_gets_the_configuration_of_a_run_again(console, rc):
    console.seed("r1", status="done", config_json=rc.model_dump_json())
    said = await console.ask("/api/runs/r1/config")
    r = await console.client.post("/api/runs", headers=auth(), json={"topic": "x", **said["use"]})
    assert r.status == 200, await r.text()
    assert _started_with(console.fake.calls[-1][1]) == recipes.values(rc)


@pytest.mark.parametrize("defaults", [{}, {"length": "long", "web": "free", "format": "decision"}])
@pytest.mark.parametrize("query", ["format=db-check&length=long&web=free", "format=auto", "format=tradeoffs&length=tldr"])
async def test_the_command_gives_the_configuration_shown_whatever_the_defaults(console, lib, monkeypatch, defaults, query):
    from argus.bot import research, runs
    calls = []

    async def start_run(**kw):
        calls.append(kw)
        return runs.Outcome("started", "", "r1")

    monkeypatch.setattr(research, "_allowed", lambda s, uid: True)
    monkeypatch.setattr(research, "get_settings", lambda: None)
    monkeypatch.setattr(runs, "start_run", start_run)
    await run_defaults.save(lib, defaults)
    said = await console.ask(f"/api/recipes/config?{query}")
    word, *args = said["command"].split()
    assert word == "/research"
    chat = SimpleNamespace(effective_user=SimpleNamespace(id=1), effective_chat=SimpleNamespace(id=1),
                           message=SimpleNamespace(reply_text=AsyncMock()))
    await research.research_cmd(chat, SimpleNamespace(args=[*args, "tea", "or", "coffee"], application=SimpleNamespace(
        bot_data={"library": lib}, bot=MagicMock())))
    assert calls[0]["topic"] == "tea or coffee" and said["command_lacks"] == ""
    assert _started_with(calls[0]) == {r["key"]: r["value"] for r in said["settings"]}


async def test_the_depth_the_chat_cannot_say_is_named(console, lib):
    assert "set it to Deep" in (await console.ask("/api/recipes/config?depth=deep"))["command_lacks"]
    await run_defaults.save(lib, {"depth": "deep"})
    assert (await console.ask("/api/recipes/config?depth=deep"))["command_lacks"] == ""
    assert "set it to Quick" in (await console.ask("/api/recipes/config"))["command_lacks"]


async def test_a_time_window_of_the_defaults_goes_with_the_command_and_is_named(console, lib):
    await run_defaults.save(lib, {"recency": "m"})
    said = await console.ask("/api/recipes/config")
    assert "🕒" in said["command_lacks"] and "depth" not in said["command_lacks"]

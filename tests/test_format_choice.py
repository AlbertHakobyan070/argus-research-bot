"""Which report format a run is asked for (report_formats.py): its names, the plan card's button, the formats the
user keeps under a name of their own, and how the choice reaches the brief, the outline and the content step.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_format_choice.py -q
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from argus import report_formats as formats
from argus.bot import common, research
from argus.graph.archetypes import MAX_CRITERIA, TEMPLATES
from argus.graph.brief import brief_node
from argus.graph.outline import OUTLINE_SYSTEM, outline_node
from argus.graph.run_config import RunConfig
from argus.library import Library

from helpers import fake_engines_snapshot, fake_llm, make_run_config

CHECK = formats.Choice("comparison", ("latency", "cost", "license"))
REVIEW = formats.Choice("evaluation", ("price", "support"), ("What it is", "Risks"))
OWN = {"db-check": CHECK, "vendor": REVIEW}


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("asked,means", [
    ("comparison", "comparison"), ("Compare", "comparison"), ("table", "comparison"), ("pros-and-cons", "tradeoffs"),
    ("trade-offs", "tradeoffs"), ("pros", "tradeoffs"), ("evaluate", "evaluation"), ("how-to", "howto"), ("news", "news_update"),
    ("sota_review", "sota_review"), ("diagram", "system"), ("architecture", "system"), ("auto", "auto"), ("plain", "plain"),
])
def test_a_format_is_found_by_its_names(asked, means):
    assert formats.resolve(asked, OWN) == formats.Choice(means)


@pytest.mark.parametrize("typed,means,topic", [
    ("pros and cons Kafka vs RabbitMQ", "tradeoffs", "Kafka vs RabbitMQ"), ("pros & cons Kafka", "tradeoffs", "Kafka"),
    ("how to cook rice", "howto", "cook rice"), ("Comparison table formats", "comparison", "table formats"),
    ("prose only", "plain", ""), ("system map OAuth 2.0", "system", "OAuth 2.0"),
])
def test_a_format_of_several_words_is_taken_whole(typed, means, topic):
    choice, rest = formats.take(typed.split(), OWN)
    assert (choice, " ".join(rest)) == (formats.Choice(means), topic)


def test_every_built_in_format_is_found_by_its_label():
    assert all(formats.resolve(t["label"].replace(" ", "-"), {}).format == name for name, t in TEMPLATES.items())


def test_the_users_own_format_brings_its_criteria_and_sections():
    assert formats.resolve("DB-Check", OWN) == CHECK and formats.resolve("vendor", OWN) == REVIEW


def test_an_unknown_name_is_refused_with_those_there_are():
    with pytest.raises(ValueError, match="unknown report format 'matrix'.*comparison.*tradeoffs.*db-check"):
        formats.resolve("matrix", OWN)


def test_the_plan_cards_button_goes_round_the_formats_with_a_block_and_the_users_own():
    at, seen = formats.Choice(), []
    for _ in range(8):
        at = formats.after(at, OWN)
        seen.append(formats.label(at, OWN))
    assert seen == ["Comparison", "Pros and cons", "Evaluation", "System map", "db-check", "vendor", "Prose only", "Auto"]
    assert formats.after(formats.Choice("howto"), OWN) == formats.Choice(), "one that is not on the round goes to Auto"
    assert formats.label(formats.Choice("comparison", ("speed",)), OWN) == "Comparison by speed"
    assert formats.label(formats.Choice("howto", (), ("Setup", "Use")), OWN) == "How-to with its own sections"


# ---------------------------------------------------------------------------
# /research /format <name>
# ---------------------------------------------------------------------------

async def _lib(tmp_path) -> Library:
    lib = Library(tmp_path / "library.sqlite")
    await lib.open()
    return lib


def _update():
    return SimpleNamespace(effective_user=SimpleNamespace(id=1), effective_chat=SimpleNamespace(id=1),
                           message=SimpleNamespace(reply_text=AsyncMock()))


def _ctx(lib, args):
    return SimpleNamespace(args=args, application=SimpleNamespace(bot_data={"library": lib}, bot=MagicMock()))


@pytest.fixture
def started(monkeypatch):
    """What ``runs.start_run`` was asked for."""
    from argus.bot import runs
    monkeypatch.setattr(research, "_allowed", lambda s, uid: True)
    monkeypatch.setattr(research, "get_settings", lambda: None)
    calls = []

    async def start_run(**kw):
        calls.append(kw)
        return runs.Outcome("started", "", "r1")

    monkeypatch.setattr(runs, "start_run", start_run)
    return calls


@pytest.mark.parametrize("args,overrides,rest", [
    (["/format", "pros", "Kafka", "at", "home"], {"compose.format": "tradeoffs"}, ("Kafka at home", "short", "exa")),
    (["/free", "/format", "db-check", "/length", "long", "A", "vs", "B"],
     {"compose.format": "comparison", "compose.criteria": ["latency", "cost", "license"]}, ("A vs B", "long", "free")),
    (["/length", "medium", "--format", "vendor", "X"],
     {"compose.format": "evaluation", "compose.criteria": ["price", "support"], "compose.sections": ["What it is", "Risks"]},
     ("X", "medium", "exa")),
    (["/format", "auto", "X"], {}, ("X", "short", "exa")),
    (["what", "does", "/format", "do"], {}, ("what does /format do", "short", "exa")),
])
async def test_research_takes_a_format_before_the_topic(tmp_path, started, args, overrides, rest):
    lib = await _lib(tmp_path)
    try:
        await formats.keep(lib, "db-check", CHECK)
        await formats.keep(lib, "vendor", REVIEW)
        await research.research_cmd(_update(), _ctx(lib, args))
    finally:
        await lib.close()
    assert [(c["overrides"], (c["topic"], c["length"], c["web"])) for c in started] == [(overrides, rest)]


@pytest.mark.parametrize("args", [["/format", "matrix", "A", "vs", "B"], ["/format"]])
async def test_a_wrong_format_starts_nothing_and_says_which_there_are(tmp_path, started, args):
    lib, update = await _lib(tmp_path), _update()
    try:
        await research.research_cmd(update, _ctx(lib, args))
    finally:
        await lib.close()
    assert started == [] and "comparison" in update.message.reply_text.await_args.args[0]


# ---------------------------------------------------------------------------
# /formats
# ---------------------------------------------------------------------------

async def _say(lib, *args) -> str:
    update = _update()
    await research.formats_cmd(update, _ctx(lib, list(args)))
    return update.message.reply_text.await_args.args[0]


@pytest.fixture
def allowed(monkeypatch):
    monkeypatch.setattr(research, "_allowed", lambda s, uid: True)
    monkeypatch.setattr(research, "get_settings", lambda: None)


async def test_a_format_is_kept_listed_replaced_and_deleted(tmp_path, allowed):
    lib = await _lib(tmp_path)
    try:
        assert "db-check" not in await _say(lib)
        said = await _say(lib, *"save DB-Check comparison by latency, cost,  license".split(" "))
        assert "db-check" in said and "/research /format db-check" in said
        assert await formats.kept(lib) == {"db-check": CHECK}
        await _say(lib, *"save vendor evaluation by price, support sections What it is; Risks".split())
        assert await formats.kept(lib) == OWN
        listed = await _say(lib)
        assert "latency, cost, license" in listed and "What it is; Risks" in listed and "Pros and cons" in listed
        await _say(lib, *"save db-check comparison by speed".split())
        assert (await formats.kept(lib))["db-check"] == formats.Choice("comparison", ("speed",))
        assert "db-check" in await _say(lib, "delete", "db-check")
        assert list(await formats.kept(lib)) == ["vendor"]
        assert "no format" in (await _say(lib, "delete", "db-check")).lower()
    finally:
        await lib.close()


@pytest.mark.parametrize("line,why", [
    ("save comparison evaluation by price", "built-in"), ("save pros comparison by price", "built-in"),
    ("save x! comparison by price", "name"), ("save db-check matrix by price", "unknown report format"),
    ("save db-check comparison", "criteria"), ("save db-check tradeoffs by price", "criteria"),
    ("save db-check comparison by " + ", ".join(f"c{k}" for k in range(MAX_CRITERIA + 1)), "at most"),
    ("save db-check comparison by " + "x" * 60, "characters"), ("save", "/formats save"), ("rename a b", "/formats save"),
    ("save db-check howto sections Setup; Sources", "Sources"),
    ("save db-check howto sections Setup; at a  Glance", "at a Glance"), ("save db-check howto sections See [1]", "brackets"),
])
async def test_what_cannot_be_kept_is_refused_with_the_reason(tmp_path, allowed, line, why):
    lib = await _lib(tmp_path)
    try:
        assert why in await _say(lib, *line.split())
        assert await formats.kept(lib) == {}
    finally:
        await lib.close()


async def test_a_kept_format_that_no_longer_fits_is_left_out(tmp_path):
    lib = await _lib(tmp_path)
    try:
        await lib.set_json(formats.SETTING, {"old": {"format": "gone"}, "vendor": {
            "format": "evaluation", "criteria": ["price", "support"], "sections": ["What it is", "Risks"]}})
        assert await formats.kept(lib) == {"vendor": REVIEW}
        await formats.keep(lib, "db-check", CHECK)
        assert set(await lib.get_json(formats.SETTING)) == {"old", "vendor", "db-check"}, "it is not thrown away either"
        assert await formats.drop(lib, "Old") == "old"
    finally:
        await lib.close()


async def test_a_list_too_long_for_one_message_comes_in_several(tmp_path, allowed):
    lib, update = await _lib(tmp_path), _update()
    try:
        for k in range(formats.MAX_KEPT):
            await formats.keep(lib, f"mine-{k}", formats.Choice("howto", (), tuple(f"{k}.{n} " + "t" * 70 for n in range(8))))
        await research.formats_cmd(update, _ctx(lib, []))
        said = [call.args[0] for call in update.message.reply_text.await_args_list]
        assert len(said) > 1 and all(common._tg_len(text) <= common.TG_LIMIT for text in said)
        assert "\n".join(said) == research._overview(await formats.kept(lib)), "nothing left out, no line in two"
    finally:
        await lib.close()


async def test_formats_saved_and_deleted_at_once_do_not_undo_each_other(tmp_path):
    lib = await _lib(tmp_path)
    try:
        await formats.keep(lib, "old", CHECK)
        await asyncio.gather(formats.keep(lib, "one", CHECK), formats.drop(lib, "old"), formats.keep(lib, "two", REVIEW))
        assert await formats.kept(lib) == {"one": CHECK, "two": REVIEW}
    finally:
        await lib.close()


# ---------------------------------------------------------------------------
# What a run makes of the choice
# ---------------------------------------------------------------------------

def test_the_run_config_checks_criteria_and_sections():
    rc = RunConfig.from_preset(length="medium", engines=fake_engines_snapshot(), origin="telegram", overrides=REVIEW.overrides())
    assert (rc.compose.format, rc.compose.criteria, rc.compose.sections) == ("evaluation", ["price", "support"],
                                                                            ["What it is", "Risks"])
    assert formats.Choice.of(rc) == REVIEW and formats.Choice().overrides() == {}
    for bad in ({"compose.criteria": ["x"] * (MAX_CRITERIA + 1)}, {"compose.criteria": [""]}, {"compose.sections": ["y" * 200]},
                {"compose.sections": ["Risks", "ANALYSIS"]},
                {"compose.criteria": ["latency, p99"]}):        # every form that shows them splits them at commas
        with pytest.raises(ValueError):
            RunConfig.from_preset(length="medium", engines=fake_engines_snapshot(), origin="telegram", overrides=bad)
    with pytest.raises(ValueError, match="criteria belong to a table or a scorecard"):
        formats.spelled_out({"format": "tradeoffs", "criteria": ["price"]})


DRAFT = {"sub_questions": [{"q": "What does it cost?"}, {"q": "How good is the support?"}, {"q": "What are the risks?"}],
         "must_have_keywords": ["Framework"], "summary": "s", "success_criteria": [], "archetype": "explainer",
         "options": ["Framework"], "criteria": ["screen"]}


def test_the_brief_plans_for_the_users_criteria_and_sections(monkeypatch):
    seen = fake_llm(monkeypatch, lambda system, human: json.dumps(DRAFT))
    out = brief_node({"user_request": "Framework laptops", "run_config": make_run_config("medium", **REVIEW.overrides())})
    assert out["brief"]["archetype"] == "evaluation" and out["brief"]["criteria"] == ["price", "support"]
    assert "price; support" in seen[0][1] and "What it is; Risks" in seen[0][1]


def _notes(n=6, subs=lambda k: [k % 3]):
    return [{"source_id": k, "source_url": f"https://s{k}.example/p", "title": f"S{k}", "sub_qs": subs(k), "relevance": 4,
             "claims": [{"text": f"claim {k}", "quote": "q", "quote_verified": True}]} for k in range(1, n + 1)]


def _outline(length="medium", notes=None, sections=("What it is", "Risks"), **state):
    notes = _notes() if notes is None else notes
    rc = make_run_config(length, **{"compose.format": "evaluation", "compose.sections": list(sections)})
    return outline_node({"user_request": "q", "length": length, "brief": {**DRAFT, "archetype": "evaluation"}, "evidence": notes,
                         "run_config": rc, "fetched": [{"url": n["source_url"], "title": n["title"]} for n in notes], **state})


def _planned(**ids):
    return json.dumps({"sections": [{"title": t.replace("_", " "), "focus": "f", "sub_qs": [], "note_ids": i} for t, i in ids.items()]})


@pytest.mark.parametrize("length", ["short", "medium", "lecture"])
def test_the_outline_keeps_the_users_sections(monkeypatch, length):
    asked = []

    def reply(system, human):
        assert system == OUTLINE_SYSTEM
        asked.append(human)
        return _planned(Risks=[4, 5, 6], What_it_is=[1, 2, 3])

    fake_llm(monkeypatch, reply)
    out = _outline(length)
    assert [(s["title"], s["note_ids"]) for s in out["outline"]["sections"]] == [("What it is", [1, 2, 3]), ("Risks", [4, 5, 6])]
    assert "The user's own sections" in asked[0] and "- What it is\n- Risks" in asked[0] and "Part I" not in asked[0]
    assert TEMPLATES["evaluation"]["sectioned"][0][0] not in asked[0] and out["errors"] == []


def test_a_section_the_model_forgot_or_added_changes_nothing(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: _planned(What_it_is=[1, 2, 3], Something_else=[4, 5]))
    out = _outline(notes=_notes(6, lambda k: [0] if k < 4 else [1]))
    titles = [s["title"] for s in out["outline"]["sections"]]
    assert "Something else" not in titles and {i for s in out["outline"]["sections"] for i in s["note_ids"]} == {1, 2, 3, 4, 5, 6}


def test_one_note_is_enough_for_a_section_the_user_wants_and_none_leaves_it_out(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: _planned(What_it_is=[1, 2], Risks=[3], Price=[]))
    out = _outline(notes=_notes(3, lambda k: []), sections=("What it is", "Risks", "Price"))
    assert [s["title"] for s in out["outline"]["sections"]] == ["What it is", "Risks"]


def test_without_a_plan_the_questions_are_dealt_out_to_the_users_sections(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: "no JSON at all")
    out = _outline()
    assert out["errors"][0].startswith("[r1] degrade: outline.plan")
    assert [(s["title"], s["sub_qs"]) for s in out["outline"]["sections"]] == [("What it is", [0, 2]), ("Risks", [1])]


def test_a_plan_with_none_of_the_users_titles_is_no_plan(monkeypatch):
    fake_llm(monkeypatch, lambda system, human: _planned(Overview=[1, 2, 3, 4, 5, 6]))
    out = _outline()
    assert [(s["title"], s["sub_qs"]) for s in out["outline"]["sections"]] == [("What it is", [0, 2]), ("Risks", [1])]
    assert all(s["note_ids"] for s in out["outline"]["sections"])


def test_an_extension_opens_no_section_beside_the_users(monkeypatch):
    before = {"sections": [{"title": "What it is", "focus": "", "sub_qs": [0], "note_ids": [1, 2]},
                           {"title": "Risks", "focus": "", "sub_qs": [1, 2], "note_ids": [3]}], "changed_sections": []}
    fake_llm(monkeypatch, lambda system, human: json.dumps({"assign": [], "new_section": {
        "title": "Support", "focus": "f", "sub_qs": [2], "note_ids": [4, 5, 6]}}))
    out = _outline(notes=_notes(6, lambda k: [0] if k < 4 else [2]), outline=before)
    assert [s["title"] for s in out["outline"]["sections"]] == ["What it is", "Risks"]


@pytest.mark.parametrize("section, titles, changed", [
    ("Price", {"What it is": [1, 2], "Price": [4], "Risks": [3, 5]}, ["Price", "Risks"]),
    ("Risks", {"What it is": [1, 2], "Risks": [3, 4, 5]}, ["Risks"]),
])
def test_a_section_of_the_users_that_had_no_evidence_opens_when_some_comes(monkeypatch, section, titles, changed):
    before = {"sections": [{"title": "What it is", "focus": "", "sub_qs": [0], "note_ids": [1, 2]},
                           {"title": "Risks", "focus": "", "sub_qs": [1, 2], "note_ids": [3]}], "changed_sections": []}
    seen = fake_llm(monkeypatch, lambda system, human: json.dumps(
        {"assign": [{"note_id": 4, "section": section}, {"note_id": 5, "section": "Risks"}], "new_section": None}))
    out = _outline(notes=_notes(5, lambda k: [0] if k < 3 else [7]), sections=("What it is", "Price", "Risks"), outline=before)
    assert '- "What it is"' in seen[0][1] and '- "Price"' in seen[0][1]
    assert {s["title"]: s["note_ids"] for s in out["outline"]["sections"]} == titles, "only what the plan gave it opens it"
    assert [s["title"] for s in out["outline"]["sections"]] == list(titles) and out["outline"]["changed_sections"] == changed


def test_a_tldr_has_no_sections_and_says_so():
    out = _outline("tldr")
    assert out["outline"]["sections"] == [] and out["errors"] == [
        "[r1] format: a TL;DR is one paragraph, the format's sections (What it is, Risks) are for longer reports"]

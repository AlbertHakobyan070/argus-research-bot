"""The console's looks (webapp/looks.py, looks_api.py, static/looks/): what a look may hold, the look in use, the
user's own ones, import and export; and that every look reads, measured here on what the page's own code computes."""
from __future__ import annotations

import base64
import itertools
import json
import re
import shutil
import subprocess

import pytest
from aiohttp.test_utils import TestClient, TestServer
from telegram.error import TelegramError

from argus.webapp import looks, server
from webapp_fakes import USER_ID, FakeBot, FakeRuns, auth, bearer, make_app

STATIC = server.STATIC_DIR
PLAIN = {"mode": "telegram", "light": "ledger", "dark": "dark", "style": "classic"}
NIGHT = {"name": "Night", "theme": "slate", "buttons": "outline", "radius": 0}
DAY = {"name": "Day", "theme": "steel", "colors": {"accent": "#0a6b5e"}}


class Settings:
    """The library's settings, and nothing else of it."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.writes = 0

    async def get_setting(self, key, default=None):
        return self.kv.get(key, default)

    async def set_setting(self, key, value):
        self.kv[key] = value
        self.writes += 1

    async def get_json(self, key, default=None):
        return json.loads(self.kv[key]) if key in self.kv else default

    async def set_json(self, key, value):
        await self.set_setting(key, json.dumps(value))


@pytest.fixture
def lib():
    return Settings()


def export(*given, **top) -> str:
    return json.dumps({"format": "argus-looks", "version": 1, "looks": list(given), **top})


# --- what a look may hold -----------------------------------------------------

def test_a_look_is_filled_up_with_what_the_plain_console_has():
    assert looks.check({"theme": "slate"}) == {
        "name": "", "theme": "slate", "colors": {}, "style": "classic",
        "backdrop": {"kind": "none", "strength": 60, "speed": "slow", "colors": []},
        "buttons": "solid", "surface": "line", "radius": 5, "density": "normal", "text": 100,
        "heading": "condensed", "title": "plain", "motion": "calm", "haptics": False}
    full = looks.check({**DAY, "backdrop": {"kind": "aurora", "colors": ["#abcdef"]}})
    assert full["colors"] == {"accent": "#0A6B5E"} and full["backdrop"]["colors"] == ["#ABCDEF"]
    assert looks.check(full) == full


@pytest.mark.parametrize("change, says", [
    ({"theme": "neon"}, '"theme" must be one of'),
    ({"theme": None}, '"theme" must be one of'),
    ({"css": "body{}"}, '"css" is not a part of a look'),
    ({"buttons": "neon"}, '"buttons" must be one of solid, soft'),
    ({"buttons": ["solid"]}, '"buttons" must be one of solid, soft'),
    ({"radius": 400}, '"radius" must be a whole number from 0 to 24, not 400'),
    ({"radius": True}, '"radius" must be a whole number from 0 to 24, not true'),
    ({"text": 100.5}, '"text" must be a whole number from 90 to 130, not 100.5'),
    ({"haptics": "yes"}, '"haptics" must be true or false, not "yes"'),
    ({"colors": {"accent": "red"}}, '"colors.accent" must be a colour like #1A2B3C, not "red"'),
    ({"colors": {"accent": "#12345"}}, '"colors.accent" must be a colour like #1A2B3C'),
    ({"colors": {"accent": "#1A2B3C\n"}}, '"colors.accent" must be a colour like #1A2B3C'),
    ({"colors": {"accent": "url(https://x.example)"}}, '"colors.accent" must be a colour like #1A2B3C'),
    ({"colors": {"--ground": "#000000"}}, '"colors.--ground" is not a part of a look'),
    ({"colors": []}, '"colors" must be an object'),
    ({"backdrop": "aurora"}, '"backdrop" must be an object'),
    ({"backdrop": {"kind": "fire"}}, '"backdrop.kind" must be one of none'),
    ({"backdrop": {"strength": -1}}, '"backdrop.strength" must be a whole number from 0 to 100, not -1'),
    ({"backdrop": {"colors": ["#000000"] * 4}}, '"backdrop.colors" takes up to 3 colours like #1A2B3C'),
    ({"backdrop": {"colors": ["blue"]}}, '"backdrop.colors" takes up to 3 colours like #1A2B3C'),
    ({"name": "x" * 41}, '"name" must have 1 to 40 characters'),
    ({"name": "a\u202eb"}, '"name" must have 1 to 40 characters'),
    ({"name": 7}, '"name" must have 1 to 40 characters'),
])
def test_what_a_look_may_not_hold_is_said_in_plain_words(change, says):
    with pytest.raises(ValueError) as e:
        looks.check({"theme": "slate", **change})
    assert says in str(e.value)


def test_every_problem_of_a_look_is_named_at_once():
    with pytest.raises(ValueError) as e:
        looks.check({"theme": "slate", "buttons": "neon", "radius": -1, "x": 1})
    assert all(part in str(e.value) for part in ('"buttons"', '"radius"', '"x"'))
    with pytest.raises(ValueError, match="a look must be an object"):
        looks.check(["slate"])


def test_the_ready_made_looks_are_looks_with_names_of_their_own():
    names = [r["look"]["name"] for r in looks.READY.values()]
    assert len(set(names)) == len(names) >= 14
    for r in looks.READY.values():
        assert looks.check(r["look"]) == r["look"] and r["look"]["name"] and r["note"] and r["group"]


# --- the look in use ----------------------------------------------------------

async def test_a_console_without_a_look_answers_as_it_always_did(lib):
    assert await looks.saved(lib) == PLAIN
    old = {"mode": "dark", "light": "solar", "dark": "slate", "style": "cozy"}
    lib.kv[looks.KEY] = json.dumps(old)
    assert await looks.saved(lib) == old
    assert await looks.change(lib, {"mode": "light"}) == {**old, "mode": "light"}


async def test_a_look_goes_into_the_place_of_its_themes_mode(lib):
    got = await looks.change(lib, {"mode": "dark", "looks": {"dark": NIGHT}})
    assert got == {**PLAIN, "mode": "dark", "dark": "slate", "looks": {"dark": looks.check(NIGHT)}}
    assert await looks.saved(lib) == got
    got = await looks.change(lib, {"mode": "telegram", "looks": {"light": DAY}})
    assert got["looks"] == {"light": looks.check(DAY), "dark": looks.check(NIGHT)}, "a pair: one for each"
    with pytest.raises(ValueError, match='"light" takes a look on a light theme; slate is a dark one'):
        await looks.change(lib, {"looks": {"light": NIGHT}})
    with pytest.raises(ValueError, match='"looks" holds a "light" and a "dark" look'):
        await looks.change(lib, {"looks": {"night": NIGHT}})
    with pytest.raises(ValueError, match='"looks" holds a "light" and a "dark" look'):
        await looks.change(lib, {"looks": [NIGHT]})
    assert await looks.saved(lib) == got, "a refused change saves nothing"


async def test_a_ready_made_look_can_be_asked_for_by_its_id(lib):
    ready, r = next((i, r) for i, r in looks.READY.items() if r["look"]["theme"] in looks.DARK_THEMES)
    assert (await looks.change(lib, {"looks": {"dark": ready}}))["looks"]["dark"] == r["look"]
    with pytest.raises(ValueError, match='no ready-made look "nope"'):
        await looks.change(lib, {"looks": {"dark": "nope"}})


async def test_a_plain_theme_or_style_takes_the_look_off(lib):
    pair = {"looks": {"light": DAY, "dark": NIGHT}}
    await looks.change(lib, pair)
    assert (await looks.change(lib, {"dark": "graphite"}))["looks"] == {"light": looks.check(DAY)}
    assert "looks" not in await looks.change(lib, {"light": "paper"})
    await looks.change(lib, pair)
    assert await looks.change(lib, {"style": "cozy"}) == {"mode": "telegram", "light": "steel", "dark": "slate", "style": "cozy"}
    before = await looks.change(lib, pair)
    await looks.change(lib, {**PLAIN, "looks": {"light": None, "dark": None}})
    assert await looks.saved(lib) == PLAIN
    assert await looks.change(lib, before) == before, "undo: the whole answer goes back as it came"


async def test_a_stored_look_that_no_longer_fits_is_left_out(lib, caplog):
    lib.kv[looks.KEY] = json.dumps({**PLAIN, "looks": {"dark": {"theme": "gone"}, "light": looks.check(DAY)}})
    assert (await looks.saved(lib))["looks"] == {"light": looks.check(DAY)}
    assert "gone" in caplog.text


# --- the user's own looks -----------------------------------------------------

async def test_looks_are_kept_renamed_replaced_and_dropped(lib):
    await looks.keep(lib, NIGHT)
    assert [k["name"] for k in await looks.keep(lib, DAY)] == ["Night", "Day"]
    assert await looks.kept(lib) == [looks.check(NIGHT), looks.check(DAY)]
    with pytest.raises(looks.Taken, match='"night" is taken'):
        await looks.keep(lib, {**DAY, "name": "night"})
    mine = await looks.keep(lib, {**NIGHT, "radius": 9}, replace=True)
    assert [(k["name"], k["radius"]) for k in mine] == [("Night", 9), ("Day", 5)], "in its place"
    with pytest.raises(looks.Taken):
        await looks.rename(lib, "Night", "DAY")
    assert [k["name"] for k in await looks.rename(lib, "Night", " Late   night ")] == ["Late night", "Day"]
    assert [k["name"] for k in await looks.rename(lib, "Day", "day")] == ["Late night", "day"], "only the case changes"
    with pytest.raises(LookupError):
        await looks.rename(lib, "Night", "X")
    with pytest.raises(ValueError, match='"name" must have 1 to 40'):
        await looks.rename(lib, "day", " ")
    assert [k["name"] for k in await looks.drop(lib, "Late night")] == ["day"]
    with pytest.raises(LookupError):
        await looks.drop(lib, "Late night")
    with pytest.raises(ValueError, match='"name" must have 1 to 40'):
        await looks.keep(lib, {"theme": "slate"})


async def test_the_number_of_kept_looks_has_a_limit(lib, monkeypatch):
    monkeypatch.setattr(looks, "MAX_KEPT", 2)
    await looks.keep(lib, NIGHT)
    await looks.keep(lib, DAY)
    with pytest.raises(ValueError, match="2 looks are kept already; delete one first"):
        await looks.keep(lib, {"name": "Third", "theme": "paper"})
    assert len(await looks.keep(lib, {**DAY, "radius": 1}, replace=True)) == 2


# --- import and export --------------------------------------------------------

async def test_an_export_comes_back_as_it_was(lib):
    text = looks.export([NIGHT, DAY])
    assert json.loads(text)["format"] == "argus-looks" and json.loads(text)["version"] == 1
    assert looks.read(text) == [looks.check(NIGHT), looks.check(DAY)]
    code = "argus-look:" + base64.urlsafe_b64encode(export({"name": "Ночь", "theme": "slate"}).encode()).decode().rstrip("=")
    assert looks.read(f"  {code}\n") == [looks.check({"name": "Ночь", "theme": "slate"})], "the one-line share code"


@pytest.mark.parametrize("text, says", [
    ("", "there is nothing to read"),
    ("hello", "this is not an export of looks"),
    ("[1,", "this is not an export of looks"),
    ("[" * 60000, "this is not an export of looks"),
    ('{"format":"argus-looks","version":1,"looks":[{"name":"A","theme":"slate","radius":NaN}]}', "this is not an export of looks"),
    ("[1]", '"format" must be "argus-looks"'),
    ('{"format":"noetrix-themes"}', '"format" must be "argus-looks"'),
    (export(NIGHT, version=2), "a newer Argus wrote this (version 2); this one reads version 1"),
    (export(NIGHT, version=True), '"version" must be 1'),
    (export(NIGHT, css="x"), '"css" is not a part of an export'),
    (export(), '"looks" must be a list of 1 to 40 looks'),
    (export(*[NIGHT] * 41), '"looks" must be a list of 1 to 40 looks'),
    (export(NIGHT, looks={}), '"looks" must be a list of 1 to 40 looks'),
    (export(NIGHT, {**DAY, "buttons": "neon"}), 'look 2 ("Day"): "buttons" must be one of solid'),
    (export(NIGHT, 5), "look 2: a look must be an object"),
    (export({"theme": "slate"}), 'look 1: "name" must have 1 to 40 characters'),
    (export(NIGHT, {**DAY, "name": "NIGHT"}), 'look 2 ("NIGHT"): the name stands in this export twice'),
    ("argus-look:%%%", "the share code is damaged"),
    ("argus-look:aGVsbG8", "this is not an export of looks"),
    ("argus-look:_w", "the share code is damaged"),
    ("x" * 70000, "the text is too long"),
])
def test_an_import_says_what_is_wrong_and_where(text, says):
    with pytest.raises(ValueError) as e:
        looks.read(text)
    assert says in str(e.value)


async def test_an_import_shows_first_and_adds_all_or_nothing(lib):
    await looks.keep(lib, NIGHT)
    await looks.keep(lib, DAY)
    writes = lib.writes
    other = {**NIGHT, "name": "night", "radius": 3}
    text = export(other, DAY, {"name": "New", "theme": "paper"})
    plan = await looks.bring(lib, text)
    assert [(p["look"]["name"], p["state"], p["as"]) for p in plan["found"]] == [
        ("night", "taken", "night 2"), ("Day", "same", None), ("New", "new", "New")]
    assert [k["name"] for k in plan["mine"]] == ["Night", "Day"] and lib.writes == writes, "only shown"
    done = await looks.bring(lib, text, add=True)
    assert [k["name"] for k in done["mine"]] == ["Night", "Day", "night 2", "New"] and lib.writes == writes + 1
    done = await looks.bring(lib, export(other), clash="replace", add=True)
    assert [(k["name"], k["radius"]) for k in done["mine"]][:2] == [("night", 3), ("Day", 5)], "in the place of the old one"
    done = await looks.bring(lib, export({**other, "radius": 8}), clash="skip", add=True)
    assert done["found"][0]["as"] is None and done["mine"][0]["radius"] == 3
    with pytest.raises(ValueError, match='"clash" must be one of both, replace, skip'):
        await looks.bring(lib, text, clash="x")


async def test_an_import_that_does_not_fit_adds_nothing(lib, monkeypatch):
    monkeypatch.setattr(looks, "MAX_KEPT", 3)
    await looks.keep(lib, NIGHT)
    await looks.keep(lib, DAY)
    writes = lib.writes
    with pytest.raises(ValueError, match="2 more would make 4; at most 3 are kept"):
        await looks.bring(lib, export({"name": "A", "theme": "paper"}, {"name": "B", "theme": "paper"}), add=True)
    assert lib.writes == writes


async def test_a_name_that_is_taken_gets_the_next_free_number(lib):
    long = "x" * 40
    for name in ("A", "a 2", long):
        await looks.keep(lib, {"name": name, "theme": "paper"})
    plan = await looks.bring(lib, export({"name": "A", "theme": "slate"}, {"name": long, "theme": "slate"}, {"name": "A 3", "theme": "slate"}))
    assert [p["as"] for p in plan["found"]] == ["A 4", "x" * 38 + " 2", "A 3"], "never one that comes with the same import"


# --- over HTTP ----------------------------------------------------------------

@pytest.fixture
def bot():
    return FakeBot()


@pytest.fixture
async def call(tmp_path, bot):
    async with TestClient(TestServer(make_app(FakeRuns(), reports_root=tmp_path, bot=bot))) as c:
        async def call(method: str, path: str, body=None, status: int = 200, **kw):
            r = await c.request(method, path, json=body, headers=auth(), **kw)
            assert r.status == status, await r.text()
            got = await r.json()
            return got if status == 200 else (got["error"]["code"], got["error"]["message"])
        call.client = c
        yield call


async def test_the_api_lists_looks_and_keeps_the_users_own(call):
    got = await call("GET", "/api/looks")
    assert got["mine"] == [] and got["max"] == looks.MAX_KEPT and got["parts"]["buttons"]["solid"] == "Solid"
    assert [r["id"] for r in got["ready"]] == list(looks.READY) and {t["id"] for t in got["themes"]} >= {"ledger", "tokyo-night", "argus"}
    assert all(looks.check(r["look"]) == r["look"] and r["group"] in got["groups"] for r in got["ready"])
    odd = 'A/B? & "ночь" #1'
    assert (await call("PUT", "/api/looks", {"look": {**NIGHT, "name": odd}}))["mine"] == [looks.check({**NIGHT, "name": odd})]
    assert await call("PUT", "/api/looks", {"look": {**NIGHT, "name": odd}}, 409) == ("taken", f'"{odd}" is taken')
    assert (await call("PUT", "/api/looks", {"look": {**DAY, "name": odd}, "replace": True}))["mine"][0]["theme"] == "steel"
    assert await call("PATCH", "/api/looks", {"name": "x"}, 404, params={"name": "nobody"}) == ("not_found", 'there is no look "nobody"')
    assert (await call("PATCH", "/api/looks", {"name": "Plain"}, params={"name": odd}))["mine"][0]["name"] == "Plain"
    assert (await call("GET", "/api/looks"))["mine"][0]["name"] == "Plain"
    assert (await call("DELETE", "/api/looks", params={"name": "Plain"}))["mine"] == []
    for body in ({}, {"look": {"theme": "neon"}}, {"look": NIGHT, "replace": "yes"}):
        assert (await call("PUT", "/api/looks", body, 400))[0] == "bad_request"


async def test_the_api_wears_a_look_and_me_brings_it_whole(call):
    got = await call("PUT", "/api/appearance", {"mode": "dark", "looks": {"dark": "peacock"}})
    assert got["appearance"]["looks"]["dark"] == looks.READY["peacock"]["look"] and got["appearance"]["dark"] == "argus"
    assert (await call("GET", "/api/me"))["appearance"] == got["appearance"]
    code, says = await call("PUT", "/api/appearance", {"looks": {"dark": {**NIGHT, "buttons": "neon"}}}, 400)
    assert code == "bad_request" and '"buttons" must be one of solid' in says
    assert (await call("GET", "/api/me"))["appearance"] == got["appearance"]


async def test_the_api_exports_sends_and_imports(call, bot):
    text = await call("POST", "/api/looks/export", {"looks": [NIGHT]})
    assert looks.read(text["text"]) == looks.read(text["code"]) == [looks.check(NIGHT)] and "\n" not in text["code"]
    assert (await call("POST", "/api/looks/export", {"looks": [NIGHT, DAY]}))["code"] is None
    for bad in ({}, {"looks": []}, {"looks": "x"}, {"looks": [{"theme": "slate"}]}):
        assert (await call("POST", "/api/looks/export", bad, 400))[0] == "bad_request"
    assert await call("POST", "/api/looks/send", {"looks": [{**NIGHT, "name": "../../a: b"}]}) == {"sent": "argus-look-a-b.json"}
    assert await call("POST", "/api/looks/send", {"looks": [NIGHT, DAY]}) == {"sent": "argus-looks.json"}
    assert [d["chat_id"] for d in bot.documents] == [USER_ID] * 2
    file = bot.documents[1]["data"].decode()
    assert (await call("POST", "/api/looks/import", {"text": file}))["mine"] == []
    assert [k["name"] for k in (await call("POST", "/api/looks/import", {"text": file, "add": True}))["mine"]] == ["Night", "Day"]
    code, says = await call("POST", "/api/looks/import", {"text": export(NIGHT, {**DAY, "radius": 99})}, 400)
    assert code == "bad_request" and says == 'look 2 ("Day"): "radius" must be a whole number from 0 to 24, not 99'
    assert (await call("POST", "/api/looks/import", {"text": 5}, 400))[1] == "there is nothing to read"

    async def broken(**_kw):
        raise TelegramError("no chat")
    bot.send_document = broken
    assert await call("POST", "/api/looks/send", {"looks": [NIGHT]}, 502) == ("send_failed", "⚠️ send failed: no chat")


async def test_looks_are_for_the_signed_in_user_only(tmp_path):
    app = make_app(FakeRuns(), reports_root=tmp_path, service_token="svc-TEST-not-a-real-token")
    async with TestClient(TestServer(app)) as c:
        for method, path in (("GET", "/api/looks"), ("PUT", "/api/looks"), ("DELETE", "/api/looks"), ("POST", "/api/looks/send")):
            for headers, why in (({}, "missing_field"), (bearer(), "not_allowed")):
                r = await c.request(method, path, headers=headers)
                assert (r.status, (await r.json())["error"]["code"]) == (401, why), (method, path)


# --- colours: the themes ------------------------------------------------------

def _css(*path: str) -> str:
    return re.sub(r"/\*.*?\*/", "", STATIC.joinpath(*path).read_text(encoding="utf-8"), flags=re.S)


def _tokens() -> dict[str, dict[str, str]]:
    """Each theme's tokens as the page has them: the kit's status colours, then what the theme's own block sets."""
    kit = _css("vendor", "arsenal", "tokens", "tokens.css")
    status = dict(re.findall(r"--(status-\w+):\s*(#\w{6})", kit))
    out: dict[str, dict[str, str]] = {}
    for selectors, body in re.findall(r"(:root\[[^{}]*)\{([^{}]*)\}", kit + _css("themes-noetrix.css") + _css("looks", "themes.css")):
        for theme in re.findall(r':root\[data-theme="([\w-]+)"\]', selectors):
            out.setdefault(theme, dict(status)).update(re.findall(r"--([\w-]+):\s*([^;}]+?)\s*(?=[;}]|$)", body))
    return out


TOKENS = _tokens()
OWN_THEMES = [t["id"] for t in looks.LISTING["themes"] if "bd-1" in TOKENS[t["id"]]]
KINDS = ("why", "trap", "mech", "cost")


def _rgb(colour: str) -> tuple[float, ...]:
    assert re.fullmatch(r"#[0-9A-Fa-f]{6}", colour), colour
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


def _light(c) -> float:
    r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (x / 255 for x in c))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b) -> float:
    a, b = (_light(_rgb(c) if isinstance(c, str) else c) for c in (a, b))
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def _over(ground, colour, alpha: float) -> tuple[float, ...]:
    ground, colour = (_rgb(c) if isinstance(c, str) else c for c in (ground, colour))
    return tuple(g + (c - g) * alpha for g, c in zip(ground, colour))


def test_the_listing_and_the_stylesheets_name_the_same_themes():
    listed = {t["id"]: t for t in looks.THEMES}
    assert len(listed) == len(looks.THEMES) and all(t["name"] for t in looks.THEMES)
    assert {"light", *listed} == set(TOKENS), "a theme without a block, or a block nobody can choose"
    assert sum(listed[t]["mode"] == "light" for t in OWN_THEMES) >= 5 <= sum(listed[t]["mode"] == "dark" for t in OWN_THEMES)
    for t in OWN_THEMES:
        assert listed[t]["note"] and f'.tsw[data-theme-id="{t}"]' in _css("looks", "themes.css")
        assert f'data-theme="{t}"]{{color-scheme:{listed[t]["mode"]};' in _css("looks", "themes.css")


@pytest.mark.parametrize("theme", OWN_THEMES)
def test_a_theme_of_the_looks_is_complete_and_reads_as_it_stands(theme):
    t = TOKENS[theme]
    assert set(TOKENS["graphite"]) | {"accent-2", "bd-1", "bd-2", "bd-3"} <= set(t)
    accent, alpha = t["accent"], float(t["accent-soft"].rsplit(",", 1)[1].rstrip(")"))
    pages = [t["ground"], t["panel"]]
    for on in (*pages, t["panel-2"]):
        assert contrast(t["ink"], on) >= 7 and contrast(t["ink-dim"], on) >= 4.5 and contrast(t["ink-faint"], on) >= 3
        assert contrast(accent, on) >= 4.5 and contrast(t["trap"], on) >= 4.5
    for on in (*pages, t["code-bg"]):
        assert min(contrast(t[k], on) for k in KINDS) >= 4.5
    assert min(contrast(accent, _over(on, accent, alpha)) for on in pages) >= 4.5, "a chip that is pressed"
    assert contrast(t["on-fill"], accent) >= 4.5 and contrast(t["on-fill"], t["trap"]) >= 4.5
    assert all(_rgb(t[k]) for k in t if re.match(r"c\d|bd-|status-|accent-2|line", k))


# where the older themes fall short of that in the plain console, which stays as it was (inside a look they reach it)
SHORT = {"ledger": "accent on-fill", "dark": "trap", "tokyo-night": "ink-dim ink-faint", "nordic-slate-frosted-glass": "ink-faint accent on-fill",
         "atelier-cream-indigo": "ink-faint accent on-fill", "matcha-dragon-fruit": "ink-faint accent trap on-fill", "retro-futuristic": "accent trap on-fill",
         "obsidian-electric-iris": "on-fill", "warm-espresso-smoked-coppe": "trap", "high-voltage": "ink-faint trap"}


def test_the_older_themes_fall_short_where_it_is_known_and_nowhere_else():
    found = {}
    for theme, t in TOKENS.items():
        pairs = [(name, on, need) for name, need in (("ink", 7), ("ink-dim", 4.5), ("ink-faint", 3), ("accent", 4.5), ("trap", 4.5)) for on in ("ground", "panel")]
        weak = dict.fromkeys(name for name, on, need in (*pairs, ("on-fill", "accent", 4.5)) if contrast(t[name], t[on]) < need)
        if weak and theme != "light":                  # Ledger is in the kit's sheet under both names
            found[theme] = " ".join(weak)
    assert found == SHORT


def test_late_evening_sends_out_hardly_any_blue():
    ember = {k: _rgb(v) for k, v in TOKENS["ember"].items() if v.startswith("#")}
    assert all(b <= 0.62 * r for r, _, b in ember.values()), "less blue than red in every colour of the theme"


# how the three kinds of colour blindness see a colour (Machado, Oliveira and Fernandes 2009, complete deficiency)
BLIND = {"none": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
         "protan": ((.152286, 1.052583, -.204868), (.114503, .786281, .099216), (-.003882, -.048116, 1.051998)),
         "deutan": ((.367322, .860646, -.227968), (.280085, .672501, .047413), (-.011820, .042940, .968881)),
         "tritan": ((1.255528, -.076749, -.178779), (-.078411, .930809, .147602), (.004733, .691367, .303900))}


def _seen(colour: str, matrix) -> tuple[float, ...]:
    """OKLab, times 100: a distance of 2 is just visible."""
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (x / 255 for x in _rgb(colour))]
    r, g, b = (min(1, max(0, sum(m * v for m, v in zip(row, linear)))) for row in matrix)
    l_, m_, s_ = ((r * x + g * y + b * z) ** (1 / 3) for x, y, z in (
        (.4122214708, .5363325363, .0514459929), (.2119034982, .6806995451, .1073969566), (.0883024619, .2817188376, .6299787005)))
    return (100 * (.2104542553 * l_ + .7936177850 * m_ - .0040720468 * s_), 100 * (1.9779984951 * l_ - 2.4285922050 * m_ + .4505937099 * s_),
            100 * (.0259040371 * l_ + .7827717662 * m_ - .8086757660 * s_))


def test_status_colours_stay_apart_for_every_kind_of_colour_blindness():
    def least(theme: str) -> float:
        states = [TOKENS[theme][f"status-{s}"] for s in ("good", "warning", "serious", "critical")]
        return min(sum((p - q) ** 2 for p, q in zip(_seen(a, m), _seen(b, m))) ** .5
                   for m in BLIND.values() for a, b in itertools.combinations(states, 2))
    assert least("signals") > 14 and least("signals-night") > 14
    assert least("ledger") < 6, "what these two themes are for: the usual green and red all but meet"


# --- colours: what the page makes of a look ------------------------------------

def _node(probe: str, module: str, data) -> object:
    """Run ``probe`` in node with ``m`` = the module and ``data``; returns what it hands to ``out``."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: the console probes need it")
    head = ("const m = await import(process.argv[1]); const data = JSON.parse((await import('node:fs')).readFileSync(0, 'utf8'));"
            "const out = (v) => process.stdout.write(JSON.stringify(v));")
    got = subprocess.run([node, "--input-type=module", "-e", head + probe, (STATIC / "looks" / module).as_uri()],
                         input=json.dumps(data), capture_output=True, encoding="utf-8", timeout=60)
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout)


def _dressed(given: list[dict]) -> list[dict]:
    return _node("out(data.looks.map((l) => m.dress(l, data.themes[l.theme])));", "colour.js", {"looks": given, "themes": TOKENS})


# every way to lay three colours over a ground, in sixths
_BLENDS = [(a / 6, b / 6, c / 6) for a in range(7) for b in range(7 - a) for c in range(7 - a - b)]


def _failures(look: dict, t: dict) -> list[str]:
    """Where a look does not read, on the worst point of its backdrop, its panels, its gradients and its shine."""
    bad = []

    def least(what: str, names: str, on: list, need: float) -> None:
        for name in names.split():
            got = min(contrast(t[name], g) for g in on)
            if got < need:
                bad.append(f"{what}: {name} {got:.2f} < {need}")

    ground, colours, alpha = _rgb(t["ground"]), [_rgb(t[f"bd-{i}"]) for i in (1, 2, 3)], float(t["bd-a"])
    page = [ground]
    if look["backdrop"]["kind"] != "none":
        page += [tuple(g * (1 - alpha * sum(w)) + alpha * sum(p * c[i] for p, c in zip(w, colours)) for i, g in enumerate(ground))
                 for w in _BLENDS]
    panels = [t["panel"]] + ([_over(p, t["panel"], .7) for p in page] if look["surface"] == "glass" else [])
    for where, on in (("page", page), ("panel", panels), ("inset", [t["panel-2"]])):
        least(where, "ink", on, 7)
        least(where, "ink-dim accent trap", on, 4.5)
        least(where, "edge", on if where != "page" else [ground], 3)
        least(where, "ink-faint", on, 3)
    least("small text without a backdrop", "ink-faint", [ground, t["panel"], t["panel-2"]], 4.5)
    least("callouts and code", " ".join(KINDS), [t["ground"], t["code-bg"], *panels], 4.5)
    least("tinted", "accent", [_over(g, t["accent"], .12) for g in (t["ground"], t["panel"])], 4.5)
    if look["title"] == "gradient":
        for i in range(9):
            if min(contrast(_over(t["ink"], t["accent"], i / 8), p) for p in page) < 4.5:
                bad.append("title")
    fills = [_over(t["fill"], t["fill-2"], i / 8) for i in range(9)] if look["buttons"] in ("gradient", "shimmer") else [t["fill"]]
    least("button", "on-fill", fills + [_over(f, "#FFFFFF", float(t["shine"])) for f in fills], 4.5)
    least("soft button", "soft-ink", [t["soft"]], 4.5)
    if look["buttons"] == "glass":
        least("second button", "ink", [g for p in page for q in [_over(p, t["panel-2"], .72)] for g in (q, _over(q, "#FFFFFF", .09))], 4.5)
    least("danger", "on-trap", [t["trap"]], 4.5)
    return bad


def test_every_ready_made_look_reads():
    ready = [r["look"] for r in looks.READY.values()]
    dressed = _dressed(ready)
    assert {r["name"]: bad for r, t in zip(ready, dressed) if (bad := _failures(r, t))} == {}
    for look, t in zip(ready, dressed):
        assert _rgb(t["ground"]) == _rgb(TOKENS[look["theme"]]["ground"]), "Telegram's header takes the ground"
        assert look["backdrop"]["kind"] == "none" or float(t["bd-a"]) > .08, f"{look['name']}: a backdrop nobody sees"


def test_any_theme_reads_in_a_look_with_any_button_and_backdrop():
    """Some of the older themes do not reach these limits on their own (their plain use stays as it was)."""
    given = [looks.check({"theme": theme, "buttons": buttons, "surface": surface, "title": "gradient",
                          "backdrop": {"kind": "mesh", "strength": 100, "colors": colors}})
             for theme in TOKENS if theme != "light"
             for buttons, surface, colors in (("solid", "flat", []), ("gradient", "glass", []), ("shimmer", "line", ["#FF0000", "#0000FF", "#00FF00"]),
                                              ("glass", "edge", ["#FFFFFF", "#000000"]))]
    assert {f"{g['theme']} {g['buttons']}": bad for g, t in zip(given, _dressed(given)) if (bad := _failures(g, t))} == {}


def test_no_two_button_colours_hold_the_page_up():
    """These lie so close to the limit that whole colour steps never bring them together: the page must not wait for
    that. A look is worked out at every start, so one like this would lock the console."""
    pairs = [("#7844E6", "#9566AF"), ("#417E08", "#4D8A14"), ("#BC3144", "#C44099"), ("#256552", "#54C7CF"), ("#3453C3", "#689DD7"), ("#19786B", "#28AACA")]
    given = [looks.check({"theme": "paper", "buttons": "shimmer", "colors": {"accent": a, "accent2": b}}) for a, b in pairs]
    assert {json.dumps(g["colors"]): bad for g, t in zip(given, _dressed(given)) if (bad := _failures(g, t))} == {}


async def test_the_page_knows_at_once_what_the_bot_will_answer(lib):
    """The studio shows a tap before the bot has answered: its change() is the bot's."""
    dark, light = (next(i for i, r in looks.READY.items() if r["look"]["theme"] in t) for t in (looks.DARK_THEMES, looks.LIGHT_THEMES))
    pair = {"mode": "telegram", "looks": {"light": looks.check(DAY), "dark": looks.check(NIGHT)}}
    steps, answers, now = [], [], await looks.saved(lib)
    for body in ({"mode": "dark"}, {"mode": "dark", "looks": {"dark": dark}}, {"mode": "light", "looks": {"light": light}}, pair,
                 {"light": "paper", "mode": "light"}, {"dark": "graphite"}, pair, {"looks": {"dark": None}}, {"style": "cozy"}, pair, PLAIN,
                 {**PLAIN, **pair}):
        steps.append([now, body])
        now = await looks.change(lib, body)
        answers.append(now)
    assert _node("out(data.steps.map(([now, body]) => m.change(now, body, data.ready)));", "change.js", {"steps": steps, "ready": looks.READY}) == answers


HUES = [(h, c, l) for h in range(0, 360, 24) for c, l in ((0, .5), (.06, .8), (.12, .35), (.2, .6))]


def test_a_palette_from_any_one_colour_reads():
    made = _node("""const { fromLch } = await import(new URL('colour.js', process.argv[1]));
        out(data.hues.flatMap(([h, c, l]) => [false, true].map((dark) => ({ ...data.plain, ...m.fromSeed(fromLch([l, c, h]), dark) }))));""",
                 "palette.js", {"hues": HUES, "plain": looks.PLAIN})
    given = [looks.check({**look, "buttons": buttons, "backdrop": {"kind": "mesh", "strength": 100}})
             for n, look in enumerate(made) for buttons in (("solid", "gradient") if n % 2 else ("shimmer", "soft"))]
    assert {json.dumps(g["colors"]): bad for g, t in zip(given, _dressed(given)) if (bad := _failures(g, t))} == {}


def test_a_look_by_chance_is_a_look_and_reads():
    chances = """let seed = 7; const random = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
        out(Array.from({ length: 150 }, () => m.surprise(data, random)));"""
    given = [looks.check(look) for look in _node(chances, "palette.js", looks.PLAIN)]
    assert {json.dumps(g["colors"]): bad for g, t in zip(given, _dressed(given)) if (bad := _failures(g, t))} == {}
    assert len({json.dumps(g) for g in given}) == len(given)
    for part, least in (("buttons", 8), ("surface", 6), ("heading", 4)):
        assert len({g[part] for g in given}) >= least
    assert {g["backdrop"]["kind"] for g in given} == set(looks.PARTS["backdrop.kind"])


def test_repair_makes_any_choice_of_colours_read():
    """What a person can do with five colour fields: whatever it is, one tap makes it read."""
    odd = ["#FFFFFF", "#000000", "#808080", "#FF0000", "#FFE97F", "#1B2A6B", "#6B6B00", "#C8C8C8"]
    given = [looks.check({"theme": theme, "buttons": "gradient", "colors": dict(zip(looks.COLOURS, colours))})
             for theme in ("ledger", "argus") for colours in itertools.islice(itertools.product(odd, repeat=5), 0, None, 131)]
    given += [looks.check({"theme": theme, "colors": {part: colour}}) for theme in ("ledger", "argus") for part in looks.COLOURS for colour in odd]
    probe = """out(data.looks.map((l) => { const theme = data.themes[l.theme]; const fixed = m.repair(l, theme);
        return [fixed, m.dress(fixed, theme), m.audit(fixed, theme).every(([, ratio, least]) => ratio >= least), m.audit(l, theme).every(([, ratio, least]) => ratio >= least)]; }));"""
    found = _node(probe, "colour.js", {"looks": given, "themes": TOKENS})
    assert sum(not before for *_, before in found) > 50, "the editor warns"
    for look, (fixed, t, passes, before) in zip(given, found):
        assert passes and _failures(looks.check(fixed), t) == [], look["colors"]
        assert not before or fixed["colors"].keys() == look["colors"].keys()


# --- the page's styles ----------------------------------------------------------

def _rules(css: str) -> list[tuple[str, str]]:
    """(selector, body) of every rule, those inside @media, @supports and @starting-style as well."""
    css = re.sub(r"@(media|supports|starting-style)[^{]*\{|@import[^;]*;", "", css)
    frames = re.sub(r"@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*\s*\}", "", css)
    return [(sel.strip(" }\n\r"), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", frames)]


def _each(selectors: str) -> list[str]:
    """The selectors of a list; a comma inside brackets does not part them."""
    while selectors != (selectors := re.sub(r"\(([^()]*)\)", lambda m: f"\x01{m[1].replace(',', chr(3))}\x02", selectors)):
        pass
    return [s.translate({1: "(", 2: ")", 3: ","}) for s in selectors.split(",")]


def test_a_page_without_a_look_is_not_touched():
    look = r"\[data-(look|buttons|surface|heading|title|density|text|motion|rest|bd)\b|\.bd\b"
    for selectors, _ in _rules(_css("look.css")):
        for selector in _each(selectors):
            assert re.search(look, selector), f"{selector!r} would change the pages of somebody without a look"


def test_what_moves_moves_by_transform_and_opacity_and_only_where_it_may():
    css = _css("look.css") + _css("looks", "studio.css")
    frames = re.findall(r"@keyframes\s+([\w-]+)\s*\{((?:[^{}]*\{[^{}]*\})*)", css)
    assert frames
    for name, body in frames:
        moved = {p.split(":")[0].strip() for step in re.findall(r"\{([^{}]*)\}", body) for p in step.split(";") if p.strip()}
        assert moved <= {"transform", "opacity"}, name
    assert "@media (prefers-reduced-motion:reduce){.bd > i,[data-look] :is(.btn-a,.ib-a)::before{animation:none!important}}" in css
    assert '[data-motion="off"] *' in css and '[data-rest]' in css


def test_every_choice_has_its_styles_and_every_picture_is_there():
    css, listed = _css("look.css"), looks.LISTING["parts"]
    for attribute, part, usual in (("buttons", "buttons", "solid"), ("surface", "surface", "line"), ("heading", "heading", "condensed"),
                                   ("title", "title", "plain"), ("density", "density", "normal"), ("motion", "motion", None), ("bd", "backdrop.kind", "none")):
        for choice in listed[part]:
            assert choice == usual or f'[data-{attribute}="{choice}"]' in css, f"{part} {choice}"
    everything = css + _css("looks", "themes.css") + _css("looks", "studio.css")
    used = set(re.findall(r"url\(([^)]*)\)", everything))
    assert used and all((STATIC / u.strip('"')).is_file() for u in used), "only our own files"
    assert "//" not in everything and "expression" not in everything


def test_the_icons_of_the_studio_are_in_the_kits_set():
    kit = STATIC.joinpath("vendor", "arsenal", "kits", "web-ui", "icons", "icons.js").read_text(encoding="utf-8")
    code = "".join((STATIC / "looks" / name).read_text(encoding="utf-8") for name in ("studio.js", "editor.js"))
    used = set(re.findall(r'icon\((?:fine \? )?"([\w-]+)"', code) + re.findall(r'fine \? "[\w-]+" : "([\w-]+)"\)', code) + re.findall(r'item\("\w+", "([\w-]+)"', code))
    assert len(used) > 10 and {name for name in used if f'"{name}":[' not in kit} == set()


def test_the_looks_stay_small():
    files = [STATIC / "look.js", STATIC / "look.css", STATIC / "views" / "look.js", *(STATIC / "looks").iterdir()]
    assert sum(len(f.read_bytes().replace(b"\r\n", b"\n")) for f in files) < 160_000

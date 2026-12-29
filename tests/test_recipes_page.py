"""The Recipes and Settings pages of the console (webapp/static/views/recipes.js, config.js, settings.js, new.js): the
search, a configuration in words, the link that fills the New research form, and what the form makes of it.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_recipes_page.py -q
"""
from __future__ import annotations

import json
import re

import pytest

from argus import report_formats as formats
from argus.graph.run_config import PRESETS, RunConfig
from argus.webapp import recipes, server

from helpers import fake_engines_snapshot
from test_webapp_render import _node

VIEWS = server.STATIC_DIR / "views"
OWN = {"db-check": formats.Choice("comparison", ("latency", "cost")),
       "vendor": formats.Choice("evaluation", ("price",), ("What it is", "Risks"))}


def _js(view: str, call: str, *values):
    """``call`` (JavaScript on ``m``, the module, and ``v``, the values) → what it gives."""
    return _node(f"const m = await import(process.argv[1]); const v = JSON.parse(process.argv[2]);"
                 f"process.stdout.write(JSON.stringify({call}));", (VIEWS / view).as_uri(), json.dumps(values))


def _key(name: str) -> str:
    """A setting's name as the page writes it: a long one may break at its dots and underscores."""
    return f"<code>{re.sub('([._])', r'\1<wbr>', name)}</code>"


def _report(run_id="r1", **kw) -> dict:
    rc = RunConfig.from_preset(length="long", engines=fake_engines_snapshot(), origin="telegram", **kw)
    return {"run_id": run_id, "topic": "Is <b>tea</b> healthy?", "status": "done", "archetype": "evaluation",
            "updated_at": "2026-12-25T10:00:00+00:00", "config_json": rc.model_dump_json()}


@pytest.fixture(scope="module")
def listed():
    return recipes.catalogue(OWN, [_report(), _report("r2", web="free", overrides=OWN["vendor"].overrides())])


# ---------------------------------------------------------------------------
# The search
# ---------------------------------------------------------------------------

def _found(listed, query) -> list[dict]:
    return _js("recipes.js", "m.found(m.entries(v[0]), v[1]).map(({ group, href, because }) => ({ group, href, because }))",
               listed, query)


def test_without_a_word_everything_is_listed(listed):
    said = _found(listed, "  ")
    assert [sum(e["group"] == g for e in said) for g in ("formats", "lengths", "depths", "reports", "settings")] == [
        len(listed["formats"]), 5, 4, 2, len(recipes.ABOUT)]
    assert not any(e["because"] for e in said)


@pytest.mark.parametrize("query,hrefs", [
    ("SCORECARD", ["#/recipes/evaluation", "#/recipes/vendor"]),
    ("risks", ["#/recipes/decision", "#/recipes/vendor"]),
    ("tea healthy", ["#/run/r1?show=config", "#/run/r2?show=config"]),
    ("tea free", ["#/run/r2?show=config"]),
    ("exhaustive", ["#/recipes/depth/exhaustive"]),
    ("appendix", ["#/recipes/auto?length=lecture"]),
])
def test_every_word_must_be_found_in_what_an_entry_says(listed, query, hrefs):
    assert [e["href"] for e in _found(listed, query) if e["href"]] == hrefs


def test_one_found_by_what_its_card_does_not_show_says_so(listed):
    vendor, = _found(listed, "vendor risks")
    assert vendor["because"] == ["Section “Risks”"]
    explainer = next(e for e in _found(listed, "failure modes") if e["href"] == "#/recipes/explainer")
    assert explainer["because"] == ["Section “Trade-offs & limitations”: costs, failure modes and known weaknesses"]


def test_a_setting_is_found_by_its_name_or_by_what_it_does(listed):
    for query in ("max_searches", "paid searches"):
        assert "settings" in {e["group"] for e in _found(listed, query)}, query
    assert _found(listed, "no-such-word-anywhere") == []


def test_the_list_never_lets_a_title_be_markup(listed):
    html = _js("recipes.js", "m.listHtml(m.found(m.entries(v[0]), ''), '', '')", listed)
    assert "<b>tea" not in html and "&lt;b&gt;tea&lt;/b&gt;" in html
    assert "Rounds of searching" not in html, "the settings are listed only when asked for"
    assert "Rounds of searching" in _js("recipes.js", "m.listHtml(m.found(m.entries(v[0]), 'rounds of'), '', 'rounds of')", listed)
    only = _js("recipes.js", "m.listHtml(m.found(m.entries(v[0]), ''), 'depths', '')", listed)
    assert only.count('href="#/recipes/depth/') == 4 and "#/recipes/comparison" not in only


def test_nothing_found_offers_the_way_back(listed):
    html = _js("recipes.js", "m.listHtml([], '', v[0])", "<i>x</i>")
    assert "&lt;i&gt;x&lt;/i&gt;" in html and "data-clear" in html


# ---------------------------------------------------------------------------
# A template's page
# ---------------------------------------------------------------------------

def _recipe(choice, length="short", **kw) -> dict:
    rc = recipes.configuration(length, choice=choice, **kw)
    return {"length": length, "depth": rc.depth, "web": rc.web, "parts": recipes.parts(choice, length), "sample": recipes.sample("table"),
            "settings": recipes.rows(recipes.values(rc), recipes.usual(length)), "exa_usd": 0.042, "use": {"length": length},
            "command": "/research /exa", "command_lacks": ""}


def test_the_sample_stands_where_the_report_has_it():
    html = _js("recipes.js", "m.partsHtml(v[0])", _recipe(formats.Choice("comparison")))
    titles = [html.index(f"<b>{t}</b>") for t in ("TL;DR", "At a glance", "Findings", "Analysis", "Sources")]
    assert titles == sorted(titles) and titles[1] < html.index("<table>") < titles[2]
    assert "Sample" in html and "Key takeaways" in html
    assert "Sample" not in _js("recipes.js", "m.partsHtml(v[0])", {**_recipe(formats.Choice("howto")), "sample": ""})


@pytest.mark.parametrize("kw,said", [({}, "One round of searching · up to 12 pages · Exa: $0.042 at most"),
                                     ({"length": "long", "web": "free"}, "Up to 4 rounds of searching · up to 78 pages · no Exa"),
                                     ({"exa_usd": None}, "Exa: no price set")])
def test_the_facts_of_a_choice_in_one_line(kw, said):
    price = {"exa_usd": kw.pop("exa_usd")} if "exa_usd" in kw else {}
    assert said in _js("recipes.js", "m.factsText(v[0])", {**_recipe(formats.Choice(), **kw), **price})


def test_the_depths_stand_side_by_side(listed):
    html = _js("recipes.js", "m.depthsHtml(v[0], 'deep')", listed)
    assert html.count("<th scope=\"col\"") == 4 and 'aria-current="true">deep' in html
    assert _key("research.waves") in html and _key("fetch.timeout_s") not in html, "only what differs"


# ---------------------------------------------------------------------------
# A configuration
# ---------------------------------------------------------------------------

def test_values_are_said_in_words():
    assert _js("config.js", "v.map(m.valueText)", None, True, False, 25_000_000, 0.3, ["exa", "ddgs"], [], "", "auto") == [
        "not set", "on", "off", "25,000,000", "0.3", "exa, ddgs", "none", "none", "auto"]


def test_what_differs_from_the_usual_comes_first():
    rows = recipes.rows(recipes.values(recipes.configuration("short", "deep")), recipes.usual("short"))
    html = _js("config.js", "m.settingsHtml(v[0])", rows)
    first, rest = html.split("<details", 1)
    assert _key("research.waves") in first and "usually 1" in first and _key("fetch.timeout_s") not in first
    assert all(_key(key) in rest for key in recipes.ABOUT) and f"All {len(rows)} settings" in rest
    assert "as usual" in _js("config.js", "m.settingsHtml(v[0])", recipes.rows(recipes.usual("short"), recipes.usual("short")))
    assert "<script" not in _js("config.js", "m.settingsHtml(v[0])", [
        {"key": "a.b", "group": "research", "about": "<script>", "value": "<script>", "usual": 1}])


def test_a_run_shows_what_it_was_told_and_the_way_to_another_like_it():
    rows = recipes.rows(recipes.values(recipes.configuration("long", web="free")), recipes.usual("long"))
    html = _js("config.js", "m.runConfigHtml(v[0])", {"length": "long", "depth": "deep", "web": "free", "label": "My <b>own</b>",
                                                      "settings": rows, "use": {"length": "long", "web": "free"}})
    assert "My &lt;b&gt;own&lt;/b&gt; · Long · deep · free web" in html and _key("search.providers_enabled") in html
    assert 'href="#/new?length=long&amp;depth=auto&amp;web=free&amp;recency=auto&amp;format=auto"' in html


# ---------------------------------------------------------------------------
# From a recipe to the form
# ---------------------------------------------------------------------------

def _presets(**defaults) -> dict:
    return {"presets": PRESETS, "formats": formats.listed(OWN),
            "defaults": {"length": "medium", "depth": "exhaustive", "format": "vendor", "web": "free", "recency": "y", **defaults}}


def _form(link: str, presets: dict) -> dict:
    return _js("new.js", "m.prefill(new URLSearchParams(v[0].split('?')[1]), v[1])", link, presets)


@pytest.mark.parametrize("kw", [
    {"length": "tldr"}, {"length": "long", "depth": "quick", "web": "free"},
    {"length": "short", "overrides": {**OWN["vendor"].overrides(), "recency": "m", "research.waves": 2, "fetch.chain": ["native"],
                                      "search.exa.search_type": "fast"}}])
def test_a_configuration_goes_through_the_link_into_the_form_unchanged(kw):
    use = recipes.use(json.loads(RunConfig.from_preset(engines=fake_engines_snapshot(), origin="telegram", **kw).model_dump_json()))
    said = _form(_js("config.js", "m.newRunLink(v[0])", use), _presets())
    assert said["unknown"] == []
    typed = _js("new.js", "[m.parseOverrides(v[0].overrides), m.typed(v[1].formats, v[0])]", said, _presets())
    form = {"length": said["length"], "depth": said["depth"], "web": said["web"] if said["web"] == "free" else "",
            "recency": said["recency"], "overrides": typed[0], "format": typed[1] if typed[1] != "auto" else ""}
    assert {k: v for k, v in form.items() if v} == use, "nothing of the user's own defaults slips in"


def test_the_form_starts_with_the_defaults_where_the_link_says_nothing():
    said = _form("#/new?length=long&topic=Tea%20%26%20coffee", _presets())
    assert (said["length"], said["depth"], said["web"], said["recency"], said["format"], said["topic"]) == (
        "long", "exhaustive", "free", "y", "vendor", "Tea & coffee")
    assert _form("#/new", _presets(depth=None, recency=None))["depth"] == ""


def test_what_the_link_asks_for_and_nobody_knows_is_named():
    said = _form("#/new?length=huge&depth=deep&format=matrix&web=bing&recency=decade&colour=red", _presets())
    assert (said["length"], said["depth"], said["format"], said["web"], said["recency"]) == ("medium", "deep", "vendor", "free", "y")
    assert said["unknown"] == ["length “huge”", "format “matrix”", "web “bing”", "recency “decade”", "colour “red”"]


# ---------------------------------------------------------------------------
# The Settings page and the rail
# ---------------------------------------------------------------------------

def _defaults(**more) -> str:
    return _js("settings.js", "m.defaultsHtml(v[0])", {**_presets(), "defaults_lost": {}, **more})


def test_the_settings_page_stands_on_the_defaults():
    html = _defaults()
    for said in ('value="medium" checked', 'value="free" checked', '<option value="exhaustive" selected>',
                 '<option value="vendor" selected>', '<option value="y" selected>'):
        assert html.count(said) == 1, said
    assert html.count(" checked") == 2 and html.count(" selected") == 3 and "no longer" not in html


def test_a_default_that_is_gone_is_named():
    html = _defaults(defaults_lost={"format": "<old>", "depth": "bottomless"})
    assert "format “&lt;old&gt;”, depth “bottomless”" in html and "no longer" in html


def test_every_tab_of_the_rail_has_a_route():
    page = (server.STATIC_DIR / "index.html").read_text(encoding="utf-8")
    router = (server.STATIC_DIR / "app.js").read_text(encoding="utf-8")
    tabs = re.findall(r'<li(?: data-(?:research|media))?><a href="#/([a-z]+)" data-route="([a-z]+)">', page)
    assert [name for name, _ in tabs] == ["runs", "new", "recipes", "media", "engines", "settings"]
    for name, route in tabs:
        assert name == route and re.search(rf"^  \[/\^\\/{name}.*, \"{name}\"\],$", router, re.M), name


def test_the_page_of_every_template_has_a_route(listed):
    router = (server.STATIC_DIR / "app.js").read_text(encoding="utf-8")
    route = re.compile(re.search(r"^  \[/(.+)/, recipes,", router, re.M)[1].replace(r"\/", "/"))
    assert [f["name"] for f in listed["formats"] if not route.fullmatch(f"/recipes/{f['name']}")] == []


# ---------------------------------------------------------------------------
# A slow answer
# ---------------------------------------------------------------------------

_SLOW = """
    const waiting = [], shown = [];
    globalThis.fetch = (path) => new Promise((r) => { waiting.push(async (data, status = 200) => {
      r(new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } }));
      await new Promise((go) => { setTimeout(go, 5); }); }); });
    globalThis.window = { UI: { init() {} } }; globalThis.location = { hash: "" };
    globalThis.history = { replaceState: (_s, _t, to) => { shown.push(to); } };
    const part = () => ({ parts: {}, on: {}, hidden: true, querySelector(q) { return (this.parts[q] ??= part()); }, querySelectorAll: () => [],
                          addEventListener(type, fn) { this.on[type] = fn; }, setAttribute() {}, scrollIntoView() {}, value: "" });
    const m = await import(process.argv[1]), listed = JSON.parse(process.argv[2]);
    (await import(new URL("../auth.js", process.argv[1]))).takeLaunchParams();
    const el = Object.assign(part(), { isConnected: true }), ctx = { crumbs() {}, query: new URLSearchParams() };
"""


def test_the_list_that_answers_after_the_page_was_left_changes_nothing(listed):
    got = _node(_SLOW + """
        const done = m.render(el, [], ctx);
        el.isConnected = false;
        await waiting[0](listed); await done;
        process.stdout.write(JSON.stringify([shown, el.innerHTML ?? ""]));
    """, (VIEWS / "recipes.js").as_uri(), json.dumps(listed))
    assert got == [[], ""], "the address is the newer page's"


def test_the_page_for_looks_waits_for_its_styles_however_often_it_is_opened():
    got = _node(_SLOW + """
        const links = [];
        document.createElement = () => ({ remove() {} }); document.head = { append: (link) => { links.push(link); } };
        document.querySelector = () => links[0];
        const asked = async () => { await new Promise((go) => { setTimeout(go, 150); }); return waiting.length; };   // then it asks the bot two things
        m.render(el, [], ctx); m.render(el, [], ctx);
        const before = await asked();
        links[0].onload();
        process.stdout.write(JSON.stringify([links.length, before, await asked()]));
        process.exit(0);
    """, (VIEWS / "look.js").as_uri(), "null")
    assert got == [1, 0, 4]


def test_a_choice_counts_at_once_and_the_refusal_of_an_older_one_is_not_shown(listed):
    got = _node(_SLOW + """
        const done = m.render(el, [undefined, "comparison"], ctx);
        await waiting[0](listed);
        const form = el.parts["#rc-form"], links = [form.parts["#rc-use"]?.href];
        form.elements = { namedItem: (name) => ({ value: { length: "long", web: "free" }[name] }) }; form.depth = { value: "" };
        form.on.change?.();
        links.push(form.parts["#rc-use"]?.href);
        await waiting[1]({ error: { code: "x", message: "no" } }, 500);
        const older = el.parts["#notice"].hidden;
        await waiting[2]?.({ error: { code: "x", message: "no" } }, 500);
        process.stdout.write(JSON.stringify([links.map((l) => l && Object.fromEntries(new URLSearchParams(l.split("?")[1]))), older, el.parts["#notice"].hidden]));
    """, (VIEWS / "recipes.js").as_uri(), json.dumps(listed))
    as_said = [{"length": n, "depth": "auto", "web": w, "recency": "auto", "format": "comparison"} for n, w in (("short", "exa"), ("long", "free"))]
    assert got == [as_said, True, False]

"""Report HTML for the console (v4 spec §2.7, Review Focus 4): markdown →
allowlist sanitiser → ``[n]`` wrapped as cite spans in text nodes only; the
CSP backstop never allows inline script."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from argus.webapp import render, server

from webapp_fakes import FakeRuns, auth, make_app

HOSTILE = """\
# Title <img src=x onerror="alert(1)">

Plain claim [1] and another [12].

<script>alert("pwned")</script>

<div onclick="steal()">raw <b onmouseover="x()">html</b> block</div>

[click](javascript:alert(1)) · [spaced](  JaVaScRiPt:alert(2)) · [entity](&#106;avascript:alert(3))
[tab](java\tscript:alert(4)) · [data](data:text/html;base64,PHNjcmlwdD4=) · [ok](https://example.com/a?b=1&c=2)

<a href="vbscript:msgbox(1)">vb</a> <a href="https://good.example" onclick="bad()" target="_top">good</a>

<iframe src="https://evil.example"></iframe><svg onload="alert(5)"><script>alert(6)</script></svg>

<style>body{display:none}</style><form action="https://evil.example"><input name=x></form>

`inline [3] code` and

```python
x = "[4]"  # <script>alert(7)</script>
```

| a | b |
|---|---|
| [5] | <span style="color:red" onclick="z()">cell</span> |
"""


def test_hostile_markdown_is_sanitised():
    out = render.render_report(HOSTILE)
    low = out.lower()
    for bad in ("<script", "<iframe", "<svg", "<style", "<form", "<input", "<img", "<div",
                "onerror", "onclick", "onmouseover", "onload", "javascript:", "vbscript:", "data:text",
                "style=", "target="):
        assert bad not in low, bad
    assert 'alert("pwned")' not in out and "display:none" not in out   # dropped with their element
    # what survives: structure, safe links (with rel), escaped code, tables
    assert "<h1>" in out and "<table>" in out and "<td>" in out
    assert '<a href="https://example.com/a?b=1&amp;c=2" rel="noopener noreferrer">ok</a>' in out
    assert '<a href="https://good.example" rel="noopener noreferrer">good</a>' in out
    assert "<a>click</a>" in out or ">click<" in out                     # the link text stays, its href does not
    assert "raw <b>html</b> block" in out
    assert "&lt;script&gt;alert(7)&lt;/script&gt;" in out                # code shows the text, escaped


def test_every_tag_and_attribute_in_the_output_is_allowlisted():
    out = render.render_report(HOSTILE)
    for tag, attrs in re.findall(r"<([a-z0-9]+)([^>]*)>", out):
        assert tag in render.ALLOWED_TAGS, tag
        for name in re.findall(r'([a-z-]+)="', attrs):
            assert name in render.ALLOWED_ATTRS.get(tag, ()) or (tag, name) in (
                ("span", "class"), ("span", "data-n"), ("a", "rel")), (tag, name)


def test_citations_are_wrapped_in_text_nodes_only():
    out = render.render_report(HOSTILE)
    assert '<span class="cite" data-n="1">[1]</span>' in out
    assert '<span class="cite" data-n="12">[12]</span>' in out
    assert '<td><span class="cite" data-n="5">[5]</span></td>' in out    # a table cell is text
    assert "<code>inline [3] code</code>" in out                         # never inside code
    assert 'x = "[4]"' in out and 'data-n="4"' not in out                # nor in a fenced block


def test_cite_wrapping_never_reaches_into_attributes():
    out = render.render_report("See [the doc](https://x.example/[2]) and [7].")
    assert 'href="https://x.example/[2]"' in out
    assert 'data-n="2"' not in out and 'data-n="7"' in out


def test_entities_and_unclosed_tags_stay_well_formed():
    out = render.render_report("a < b & c > d <b>bold <i>both")
    assert "a &lt; b &amp; c &gt; d" in out
    assert out.count("<b>") == out.count("</b>") and out.count("<i>") == out.count("</i>")


@pytest.mark.parametrize("hostile", ["Intro text.\n\n<style>unclosed <p>all gone?\n\nMore [1].",
                                     "Intro text.\n\n<script>alert(1)\n\n## Later\n\nMore [1]."])
def test_an_unclosed_script_or_style_cannot_blank_the_report(hostile):
    out = render.render_report(hostile)
    assert "Intro text." in out
    assert out.endswith("<p>[content removed by the sanitiser]</p>")
    assert "all gone" not in out and "alert" not in out and "More" not in out   # the dropped text stays dropped


def test_no_marker_when_nothing_is_left_open():
    assert "content removed" not in render.render_report("<script>x</script>ok")


# --- formulas: elements that hold their LaTeX, for the page's KaTeX ----------

ELBO = r"\log p_\theta(x) \ge \mathbb{E}_{q}\left[\log \frac{p_\theta(x, z)}{q_\phi(z \mid x)}\right]"


def _cite(n: int) -> str:
    return f'<span class="cite" data-n="{n}">[{n}]</span>'


def test_a_formula_reaches_the_page_as_an_element_holding_its_latex():
    out = render.render_report(
        "# On $\\beta$\n\nAn old \\(x_1 < x_2\\) here [1], and $x[2]$.\n\n\\[\nL = \\frac{a}{b}\n\\]\n[2][3]\n\n"
        "- The loss is: $$y^2$$ [4] where $y_1$ is.\n\n| a | b |\n|---|---|\n| $\\lvert x\\rvert$ | [5] |\n\n"
        "`$code_1$` costs $5 to $7.\n")
    assert '<h1>On <span class="tex">\\beta</span></h1>' in out
    assert f'An old <span class="tex">x_1 &lt; x_2</span> here {_cite(1)}, and <span class="tex-nb"><span class="tex">x[{{2}}]</span>.</span>' in out
    assert f'<p class="eq"><span class="tex tex-d">L = \\frac{{a}}{{b}}</span><span>{_cite(2)}{_cite(3)}</span></p>' in out
    assert f'<li>The loss is: <span class="tex tex-d">y^2</span> {_cite(4)} where <span class="tex">y_1</span> is.</li>' in out
    assert f'<td><span class="tex">\\lvert x\\rvert</span></td>\n<td>{_cite(5)}</td>' in out
    assert "<code>$code_1$</code> costs $5 to $7." in out


def test_a_formula_keeps_the_punctuation_beside_it_on_its_line():
    out = render.render_report("Stable (\\(\\kappa_n\\) bounded) as $n \\to 0$, or $y_1$ (see $z_1$).")
    assert out == ('<p>Stable <span class="tex-nb">(<span class="tex">\\kappa_n</span></span> bounded) as '
                   '<span class="tex-nb"><span class="tex">n \\to 0</span>,</span> or <span class="tex">y_1</span> '
                   '(see <span class="tex-nb"><span class="tex">z_1</span>).</span></p>')


def test_a_long_run_of_brackets_does_not_hold_up_a_title():
    started = time.perf_counter()
    out = render.with_formulas(f"{'(' * 60_000} and ((\\(x_1\\)).")
    assert time.perf_counter() - started < 3
    assert out.endswith('( and <span class="tex-nb">((<span class="tex">x_1</span>).</span>')


def test_a_formula_carries_no_markup_into_the_page():
    out = render.render_report("So $\\eta <img src=x onerror=alert(1)>$ and $$\\href{javascript:alert(2)}{y} </span><b>$$ [1].")
    assert "<img" not in out and "<b>" not in out and out.count("</span>") == 4      # 2 formulas, the citation, its column
    assert "\\eta &lt;img src=x onerror=alert(1)&gt;</span>" in out


def test_an_attribute_keeps_its_text():
    out = render.render_report('<a href="#$x_1$" title="On $y_1$">Go</a> to $z_1$.\n\n[a paper][p]\n\n[p]: https://a.example "The \\(k_1\\) paper"\n')
    assert '<a href="#$x_1$" title="On $y_1$" rel="noopener noreferrer">Go</a> to <span class="tex-nb"><span class="tex">z_1</span>.</span>' in out
    assert '<a href="https://a.example" title="The $k_1$ paper" rel="noopener noreferrer">a paper</a>' in out


def test_a_page_quote_keeps_its_text_and_marks_its_formulas():
    assert render.with_formulas("From <b> $5 & \\(x_1\\)") == 'From &lt;b&gt; $5 &amp; <span class="tex">x_1</span>'
    assert render.with_formulas("From $5 to $7 & `$x_1$`") is None, "nothing to draw"
    assert render.with_formulas(r"as \(L_1 [3][4]\) & later") == 'as <span class="tex">L_1</span> [3][4] &amp; later'


def test_the_console_draws_with_the_vendored_katex():
    """What ``formulas`` writes, KaTeX draws, with the options the console passes it."""
    formulas = [ELBO, r"\tag{3} a = b", r"\begin{aligned} a &= b \\ c &= d \end{aligned} \tag{1}", r"\mathbb{1}[x > 0]",
                r"D_{\operatorname{KL}}(q \| p)", r"x[{2}]", r"\text{if } 50\%", "θ̂ = Σ x"]
    got = _node("""
        import { createRequire } from "node:module";
        const m = await import(process.argv[1]);
        const katex = createRequire(process.argv[1])(process.argv[2]);
        process.stdout.write(JSON.stringify(JSON.parse(process.argv[3]).map((tex) => {
          try { return katex.renderToString(tex, m.katexOptions(true)).includes("katex-html"); } catch (e) { return String(e); }
        })));""", (server.STATIC_DIR / "views" / "common.js").as_uri(),
                str(server.STATIC_DIR / "vendor/arsenal/vendor/js/katex@0.19.0/katex.min.js"), json.dumps(formulas))
    assert got == [True] * len(formulas)
    common = (server.STATIC_DIR / "views" / "common.js").read_text(encoding="utf-8")
    [folder] = re.findall(r'KATEX = "/static/([^"]+)"', common)
    names = re.findall(r"\$\{KATEX\}([\w.]+)", common)
    assert names and all((server.STATIC_DIR / folder / name).is_file() for name in names), names


def test_a_formula_stays_readable_when_the_renderer_breaks():
    """Refused LaTeX stays LaTeX and the others are drawn; any other error is thrown, and nothing is left empty."""
    got = _node("""
        const element = (tex) => ({ textContent: tex, classes: ["tex"], querySelectorAll: () => [],
                                    classList: { contains: () => false, add(c) { this.of.classes.push(c); } } });
        const els = ["bad", "good", "broken", "last"].map(element);
        for (const el of els) el.classList.of = el;
        class ParseError extends Error {}
        globalThis.window = { katex: { ParseError, render(tex, el) {
          el.textContent = "";
          if (tex === "bad") throw new ParseError("no");
          if (tex === "broken") throw new TypeError("a bug");
          el.textContent = `drawn ${tex}`;
        } } };
        const loaded = (tag) => { const el = { remove() {} }; setTimeout(() => el.onload()); return el; };
        globalThis.document = { createElement: loaded, head: { append() {} } };
        const m = await import(process.argv[1]);
        let error = null;
        try { await m.drawFormulas({ querySelectorAll: () => els }); } catch (e) { error = String(e); }
        process.stdout.write(JSON.stringify({ error, shown: els.map((el) => el.textContent), raw: els[0].classes }));
    """, (server.STATIC_DIR / "views" / "common.js").as_uri())
    assert got == {"error": "TypeError: a bug", "shown": ["bad", "drawn good", "broken", "last"], "raw": ["tex", "tex-raw"]}


# --- the report header follows the report's banners (final review I2) -------

RUN_JS = server.STATIC_DIR / "views" / "run.js"
NOT_CHECKED = "⚠ Not fact-checked — the grounding judge is off"
DEGRADED = "⚠ Degraded run — 3 of 4 sources could not be digested (429)"


def _node(probe: str, *args: str):
    """Run the ES-module ``probe`` in node (``process.argv[1:]`` = ``args``) and
    return the JSON it writes; run.js registers one document listener at load,
    so the probe gets a stub ``document``."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: the console probes need it")
    out = subprocess.run([node, "--input-type=module", "-e",
                          "globalThis.document = { addEventListener() {} };" + probe, *args],
                         capture_output=True, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _header(cases: list) -> list[dict]:
    """``trustHeader(banners, evidence)`` of run.js for each case."""
    return _node("const m = await import(process.argv[1]);"
                 "const cases = JSON.parse(process.argv[2]);"
                 "process.stdout.write(JSON.stringify(cases.map(([b, ev]) => ({"
                 "  html: m.trustHeader(b, ev), banner: b.map((t) => m.BANNER.test(t))}))));",
                 RUN_JS.as_uri(), json.dumps(cases))


def test_the_console_header_never_claims_fact_checked_against_the_reports_banners():
    ok = {"degraded": False, "panel": {"judged": 5, "total": 5, "verdict": "pass"}}
    off = {"degraded": False, "panel": {"judged": 0, "total": 0, "verdict": "pass"}}   # judge off: not degraded
    cases = [
        [[NOT_CHECKED], off],
        [[DEGRADED], {**ok, "degraded": True}],
        [[], {**ok, "degraded": True}],                     # degraded with no banner found: still no claim
        [[NOT_CHECKED, DEGRADED], {**ok, "degraded": True, "panel": {"judged": 3, "total": 5, "verdict": "pass"}}],
        [[], ok],
        [[], {"missing": True}],                            # an older run without evidence.json
        [[], {"error": {"message": "x"}}],
        [[], off],
        [['⚠ Not fact-checked — section "<b>" was not fact-checked (unparseable)'], ok],
        [["⚠ Limited evidence — something else"], ok],
    ]
    got = _header(cases)
    for (banners, ev), r in zip(cases[:4], got[:4]):
        assert 'data-kind="trap"' in r["html"] and "Fact-checked:" not in r["html"], (banners, ev)
        assert all(r["banner"]), "the banner prefixes are recognised"
    assert all(b.removeprefix("⚠ ") in got[i]["html"] for i in (0, 1, 3) for b in cases[i][0])
    assert got[4]["html"].startswith('<p class="meta">Fact-checked: all 5 findings judged · panel verdict pass.')
    assert [r["html"] for r in got[5:8]] == ["", "", ""], "no evidence, or no finding judged: no claim either way"
    assert "&lt;b&gt;" in got[8]["html"] and "<b>" not in got[8]["html"] and "Fact-checked:" not in got[8]["html"]
    assert got[9]["banner"] == [False] and "Fact-checked: all 5" in got[9]["html"], "only the two trust banners"


def test_a_refresh_after_an_action_shows_a_network_failure_instead_of_rejecting():   # final review M14
    got = _node("const api = await import(process.argv[1]);"
                "const m = await import(process.argv[2]);"
                "api.get.run = async () => { throw new api.ApiError(0, 'network', 'the tunnel dropped'); };"
                "const slot = { hidden: true, innerHTML: '', scrollIntoView() {},"
                "  querySelector: () => ({ addEventListener() {} }) };"
                "let outcome = 'resolved';"
                "try { await m.refresh({ id: 'r1', notice: slot, stopped: false }); }"
                "catch (e) { outcome = 'rejected: ' + e.message; }"
                "process.stdout.write(JSON.stringify({ outcome, hidden: slot.hidden, html: slot.innerHTML }));",
                (server.STATIC_DIR / "api.js").as_uri(), RUN_JS.as_uri())
    assert got["outcome"] == "resolved" and got["hidden"] is False and "the tunnel dropped" in got["html"], got


def test_a_refresh_paints_the_report_anew_when_a_short_pass_is_over_before_it():
    got = _node("""
        const api = await import(process.argv[1]);
        const m = await import(process.argv[2]);
        const made = {};
        const el = (q) => made[q] ??= { painted: 0, set innerHTML(v) { this.painted += 1; }, dataset: {}, addEventListener() {},
                                        querySelector: el, querySelectorAll: () => [] };
        globalThis.window = { UI: { init() {} } };
        // the same file at the same step both times: nothing in the answer tells that a pass ran in between
        api.get.run = async () => ({ run: { run_id: "r1", awaiting: null, in_flight: false },
                                     snapshot: { report_paths: { md: "report.md" }, compose_runs: 1 } });
        api.get.report = () => new Promise(() => {});
        const s = { id: "r1", el: el("page"), notice: el("#notice"), events: [] };
        await m.refresh(s);
        await m.refresh(s);
        clearTimeout(s.timer);
        process.stdout.write(JSON.stringify(made["#report"].painted));""",
                (server.STATIC_DIR / "api.js").as_uri(), RUN_JS.as_uri())
    assert got == 2


def test_a_swipe_commits_only_when_long_and_flat_enough_and_never_past_the_ends():
    # (tabs, current, dx, dy) -> the tab it lands on; a finger moving left (dx < 0) goes to the next tab
    cases = [[5, 0, -80, 10], [5, 2, 80, -10], [5, 0, 80, 0], [5, 4, -80, 0], [5, 2, -40, 0],
             [5, 2, -80, 60], [5, -1, -80, 0], [1, 0, -200, 0]]
    got = _node("const m = await import(process.argv[1]);"
                "process.stdout.write(JSON.stringify(JSON.parse(process.argv[2]).map((c) => m.swipeTarget(...c))));",
                (server.STATIC_DIR / "swipe.js").as_uri(), json.dumps(cases))
    assert got == [1, 1, -1, -1, -1, -1, -1, -1]


# --- the report format in the New research form and at the plan gate ---------

FORMATS = [{"name": "auto", "label": "Auto", "format": "auto", "criteria": [], "sections": [], "block": None, "own": False, "shows": "a"},
           {"name": "comparison", "label": "Comparison", "format": "comparison", "criteria": [], "sections": [], "block": "table",
            "own": False, "shows": "a table"},
           {"name": "howto", "label": "How-to", "format": "howto", "criteria": [], "sections": [], "block": None, "own": False,
            "shows": "prose"},
           {"name": "db-check", "label": "db-<check>", "format": "comparison", "criteria": ["latency", "cost"], "sections": [],
            "block": "table", "own": True, "shows": "Comparison by latency, cost"}]


def test_a_format_goes_out_by_its_name_until_its_parts_are_changed():
    common = (server.STATIC_DIR / "views" / "common.js").as_uri()
    got = _node("""
        const m = await import(process.argv[1]);
        const [auto, table, howto, own] = JSON.parse(process.argv[2]);
        process.stdout.write(JSON.stringify([
          m.formatChoice(auto, "", ""), m.formatChoice(own, "latency,  cost ,", " \\n"), m.formatChoice(own, "latency", ""),
          m.formatChoice(howto, "", "Setup\\n\\n Use it "), m.formatOptions([auto, table, howto, own], "db-check")]));
    """, common, json.dumps(FORMATS))
    assert got[:4] == ["auto", "db-check", {"format": "comparison", "criteria": ["latency"], "sections": []},
                       {"format": "howto", "criteria": [], "sections": ["Setup", "Use it"]}]
    options = got[4]
    assert [options.index(g) for g in ('value="auto"', "With a table or lists", 'value="comparison"', "Prose with sections",
                                       'value="howto"', "Yours", 'value="db-check" selected')] == sorted(
        options.index(g) for g in ('value="auto"', "With a table or lists", 'value="comparison"', "Prose with sections",
                                   'value="howto"', "Yours", 'value="db-check" selected'))
    assert "db-&lt;check&gt;" in options and options.count(" selected") == 1


def test_the_plan_gate_shows_the_format_and_sends_only_a_changed_one():
    plan = {"length": "short", "depth": "quick", "depth_auto": True, "profiles": ["p"], "profile": "p", "format": "auto",
            "format_criteria": [], "format_sections": [], "format_label": "Auto", "format_planned": "Comparison (auto)",
            "format_about": "Compares A, B by <x>"}
    own = {**plan, "format": "comparison", "format_criteria": ["latency", "cost"], "format_label": "db-check"}
    spelled = {**plan, "format": "howto", "format_sections": ["Setup"], "format_label": "How-to with its own sections"}
    got = _node("""
        const m = await import(process.argv[1]);
        const [formats, plans] = JSON.parse(process.argv[2]);
        const s = { presets: { presets: { quick: {} }, formats } };
        process.stdout.write(JSON.stringify(plans.map((p) => m.formatRow(s, p))
          .concat([m.changedFormat("auto", "auto"), m.changedFormat("howto", "auto"), m.changedFormat("", "")])));
    """, RUN_JS.as_uri(), json.dumps([FORMATS, [plan, own, spelled]]))
    assert "Comparison (auto) — Compares A, B by &lt;x&gt;" in got[0] and 'value="auto" selected' in got[0]
    assert 'value="db-check" selected' in got[1] and 'data-was="db-check"' in got[1]
    assert '<option value="" selected>How-to with its own sections</option>' in got[2] and got[2].count(" selected") == 1
    assert got[3:] == [{}, {"format": "howto"}, {}]


# --- the CSP backstop ------------------------------------------------------

def _directives(csp: str) -> dict[str, list[str]]:
    return {d.split()[0]: d.split()[1:] for d in (p.strip() for p in csp.split(";")) if d}


def test_csp_has_no_inline_script():
    d = _directives(server.CSP)
    assert d["script-src"] == ["'self'", "https://telegram.org"]
    assert "'unsafe-inline'" not in server.CSP and "'unsafe-eval'" not in server.CSP
    assert d["default-src"] == ["'self'"] and d["connect-src"] == ["'self'"]
    assert d["frame-ancestors"] == ["'self'", "https://web.telegram.org", "https://*.telegram.org"]


async def test_security_headers_on_every_response(tmp_path):
    async with TestClient(TestServer(make_app(FakeRuns(), reports_root=tmp_path))) as c:
        for path, headers in (("/", {}), ("/api/me", {}), ("/api/me", auth()), ("/nope", {})):
            r = await c.get(path, headers=headers)
            assert r.headers["Content-Security-Policy"] == server.CSP, path
            assert r.headers["X-Content-Type-Options"] == "nosniff"
            assert r.headers["Referrer-Policy"] == "no-referrer"

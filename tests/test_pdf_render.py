"""Regression tests for the ReportLab PDF renderer (2026-07-16 redesign).

Covers three concrete bugs found in a live-generated report
("Bitcoin market trends", Long mode) and fixed alongside the "old
money" editorial redesign:

1. Double title — the folder-name slug ("Bitcoin_market_trends") was
   rendered as its own H1 above the markdown body's real title
   ("Bitcoin market trends"), which is written by
   ``render_title_block``. Fixed by no longer drawing a title
   separately from the markdown body's own ``# ...`` line.
2. Fragmented quality-summary card — ``render_title_block`` emits a
   bare ``>`` (no trailing space) as a blank blockquote-continuation
   line, which the old ``line.lstrip().startswith("> ")`` check missed,
   splitting the "Quality summary" callout into two disconnected boxes
   with a stray literal ">" rendered as plain text between them.
3. Invisible emoji glyphs — headings containing emoji (e.g.
   ``## ⚠️ Unverified / flagged claims``) rendered as missing-glyph
   boxes in every available PDF text font.

No PDF-parsing library is a project dependency, so these tests assert
on renderer behaviour that's directly observable without one: the
function completes without raising, produces a non-trivial file, and
the pure helper functions (``_strip_emoji``, ``_register_report_fonts``)
behave correctly in isolation.
"""
from __future__ import annotations

import re
from pathlib import Path
from time import perf_counter

import pypdf
import pytest
import reportlab.platypus

from argus.tools import _register_report_fonts, _strip_emoji, markdown_to_pdf
from helpers import make_run_config


# ---------------------------------------------------------------------------
# _strip_emoji — the PDF-only emoji removal pass
# ---------------------------------------------------------------------------

def test_strip_emoji_removes_warning_sign_and_variation_selector():
    out = _strip_emoji("⚠️ Unverified / flagged claims")
    assert out == "Unverified / flagged claims"


def test_strip_emoji_removes_leading_emoji_from_heading():
    out = _strip_emoji("## ⚠️ Unverified / flagged claims")
    assert out == "## Unverified / flagged claims"


def test_strip_emoji_leaves_plain_text_untouched():
    text = "Bitcoin's price has shown volatility [10][16]."
    assert _strip_emoji(text) == text


def test_strip_emoji_leaves_markdown_structure_untouched():
    """Emoji stripping must not eat structural markers (#, -, >, |)."""
    assert _strip_emoji("- a bullet point") == "- a bullet point"
    assert _strip_emoji("> a blockquote") == "> a blockquote"
    assert _strip_emoji("| a | table |") == "| a | table |"


# ---------------------------------------------------------------------------
# _register_report_fonts — bundled fonts must actually load
# ---------------------------------------------------------------------------

def test_report_fonts_register_to_bundled_files_not_base14():
    """The REAL bundled fonts are what's active in this environment (a
    missing or broken font file raises — there is no base14 fallback)."""
    fonts = _register_report_fonts()
    assert fonts["display"] == "Cardo-Regular"
    assert fonts["body"] == "CrimsonText-Regular"
    assert fonts["caps"] == "CormorantSC-SemiBold"


def test_bundled_font_files_exist_on_disk():
    from argus.tools import FONTS_DIR
    for name in ("Cardo-Regular", "Cardo-Bold", "Cardo-Italic",
                 "CrimsonText-Regular", "CrimsonText-Italic",
                 "CrimsonText-SemiBold", "CrimsonText-Bold",
                 "CrimsonText-BoldItalic", "CormorantSC-SemiBold"):
        assert (FONTS_DIR / f"{name}.ttf").exists(), name


# ---------------------------------------------------------------------------
# markdown_to_pdf — end-to-end render smoke tests
# ---------------------------------------------------------------------------

_SAMPLE_MD = """# Sample Research Report

_Mode: **Long** • 2026-07-16T00:00:00+04:00 • findings: 2 • sources: 2 • revisions: 1_

> **Quality summary**
>
> Overall relevancy: [HIGH] high
> Reviewer flagged 1 unsupported claim(s).

---

## TL;DR

A short summary with a citation [1].

> WARNING: **Limited direct evidence:** only
> 1 of 3 credible sources
> mention the queried entity.

## A Section Heading

Body prose for the section [1].

```
raw code line one
raw code line two
```

## Sources

1. [Example Source](https://example.com/a)

---

## ⚠️ Unverified / flagged claims

_Flagged findings preserved for audit._

- (id=f0) An unsupported claim [1]
"""


def test_markdown_to_pdf_renders_without_raising(tmp_path):
    out = tmp_path / "report.pdf"
    markdown_to_pdf(_SAMPLE_MD, str(out), title="Sample Research Report")
    assert out.exists()
    # A near-empty file would indicate the renderer silently produced a
    # blank/broken document rather than the multi-page report above.
    assert out.stat().st_size > 20_000


def test_markdown_to_pdf_handles_title_page_and_body_h1_without_raising(tmp_path):
    """Regression for the double-title bug: passing a topic string that
    differs from the body's own leading '# ...' line (as the real
    report_builder now does — folder slug vs. raw user_request) must
    not raise, and must not require any special-casing in the caller."""
    out = tmp_path / "report.pdf"
    md = "# Bitcoin market trends\n\nBody text with a citation [1].\n"
    markdown_to_pdf(md, str(out), title="Bitcoin market trends")
    assert out.exists()
    assert out.stat().st_size > 5_000


def test_a_missing_font_dir_raises(tmp_path, monkeypatch):
    """No hidden base14 fallback (v4 WP-C): a missing bundled font raises, so
    report_builder records the PDF failure (``[r<k>] pdf: …`` in errors and
    the degradation notes) while report.md still ships.

    monkeypatch reverts both attributes (including the font-role cache)
    to their pre-test values on teardown.
    """
    from reportlab.pdfbase.ttfonts import TTFError

    import argus.tools as tools_mod
    monkeypatch.setattr(tools_mod, "_REPORT_FONT_ROLES", None)
    monkeypatch.setattr(tools_mod, "FONTS_DIR", tmp_path / "does-not-exist")
    with pytest.raises(TTFError, match="does-not-exist"):
        tools_mod._register_report_fonts()
    assert tools_mod._REPORT_FONT_ROLES is None, "nothing half-registered is cached"


# ---------------------------------------------------------------------------
# No hidden PDF fallback (v4 WP-0b): ReportLab is the only renderer.
# ---------------------------------------------------------------------------

def test_markdown_to_pdf_raises_without_chromium_fallback(tmp_path, monkeypatch):
    """When ReportLab fails, ``markdown_to_pdf`` re-raises. It must not try
    a Chromium renderer (the intel-stack helper).

    A canary ``_common.py`` stands in for the intel-stack helper, so a
    regression (the fallback coming back) fails here by name instead of
    launching a real browser.
    """
    import argus.tools as tools_mod

    (tmp_path / "_common.py").write_text(
        "def markdown_to_pdf(*a, **kw):\n"
        "    raise AssertionError('Chromium fallback was invoked')\n",
        encoding="utf-8")
    monkeypatch.setattr(tools_mod, "INTEL_STACK_DIR", tmp_path)

    def boom(*a, **kw):
        raise RuntimeError("reportlab exploded")

    monkeypatch.setattr(tools_mod, "_render_pdf_reportlab", boom)

    with pytest.raises(RuntimeError, match="reportlab exploded"):
        markdown_to_pdf("# t\n\nbody\n", str(tmp_path / "r.pdf"), title="t")


def test_report_builder_records_pdf_failure(tmp_path, monkeypatch):
    """A PDF failure is never hidden: report_builder_node reports the PDF as
    missing and puts the exception in the run's ``errors``. The markdown
    report is still produced."""
    import types

    from argus import config as config_mod
    from argus.graph import nodes as nodes_mod

    monkeypatch.setattr(config_mod, "get_settings",
                        lambda: types.SimpleNamespace(reports_root=tmp_path))

    def boom(*a, **kw):
        raise RuntimeError("reportlab exploded")

    monkeypatch.setattr(nodes_mod, "markdown_to_pdf", boom)

    out = nodes_mod.report_builder_node({
        "user_request": "pdf failure probe", "length": "short",
        "run_config": make_run_config("short"),
        "draft_md": "# probe\n\nBody text.\n",
    })

    assert out["report_paths"]["pdf"] is None
    assert out["hitl"]["ctx"]["paths"]["pdf"] is None
    errors = out.get("errors") or []
    assert len(errors) == 1 and errors[0].startswith("[r1] pdf: RuntimeError: "), errors
    assert "reportlab exploded" in errors[0]
    assert Path(out["report_paths"]["md"]).exists()


def test_report_builder_returns_pdf_path_on_success(tmp_path, monkeypatch):
    """Success path of the same node: the real ReportLab render yields a PDF
    path on disk and adds nothing to ``errors``."""
    import types

    from argus import config as config_mod
    from argus.graph import nodes as nodes_mod

    monkeypatch.setattr(config_mod, "get_settings",
                        lambda: types.SimpleNamespace(reports_root=tmp_path))

    out = nodes_mod.report_builder_node({
        "user_request": "pdf success probe", "length": "short",
        "run_config": make_run_config("short"),
        "draft_md": "# probe\n\nBody text.\n",
    })

    pdf = Path(out["report_paths"]["pdf"])
    assert pdf.exists() and pdf.stat().st_size > 5_000
    assert out["hitl"]["ctx"]["paths"]["pdf"] == str(pdf)
    assert "errors" not in out


def test_the_pdf_prints_escaped_brackets_as_report_md_renders_them(tmp_path, monkeypatch):   # re-review (d)
    marks: list[str] = []

    class Spy(reportlab.platypus.Paragraph):                    # the markup handed to ReportLab
        def __init__(self, text, *args, **kwargs):
            marks.append(text)
            super().__init__(text, *args, **kwargs)

    monkeypatch.setattr(reportlab.platypus, "Paragraph", Spy)
    out = tmp_path / "report.pdf"
    markdown_to_pdf("## ⚠ Flagged claims (removed from the body)\n\n"
                    r"- **Report:** It holds [1]. — the source prints the pair as (\[42, 42\]), not a checkpoint"
                    "\n\n"
                    r"A reason quoting \[3\] is no citation [2]."
                    "\n", str(out), title="Escapes")
    text = "".join(page.extract_text() for page in pypdf.PdfReader(out).pages)
    assert "the pair as ([42, 42]), not a checkpoint" in text and "\\" not in text
    assert 'A reason quoting [3] is no citation <font color="#6E2A34"><b>[2]</b></font>.' in marks, (
        "unescaped after the [n] styling: an escaped [3] is no citation")


# ---------------------------------------------------------------------------
# Formulas: drawn as vector outlines in the text's line, their LaTeX under them
# ---------------------------------------------------------------------------

ELBO = r"\log p_\theta(x) \ge \mathbb{E}_{q}\left[\log \frac{p_\theta(x, z)}{q_\phi(z \mid x)}\right]"


def _read(md: str, out) -> tuple[str, list]:
    problems = markdown_to_pdf(md, str(out), title="Formulas")
    text = "\n".join(page.extract_text() for page in pypdf.PdfReader(out).pages)
    return " ".join(text.split()), problems


def test_formulas_are_drawn_and_their_latex_stays_searchable(tmp_path):
    md = ("# The bound $O(n)$\n\n## Loss $L_\\beta$\n\nThe decoder $p_\\theta(x \\mid z)$ (and $q_\\phi$), as in [1].\n\n"
          f"$${ELBO}$$ [1][2]\n\n"
          "- A bullet with $\\beta > 1$.\n\n> **Note:** a card with $\\sigma^2$.\n\n"
          "| symbol | meaning |\n|---|---|\n| $\\lvert x\\rvert$ | size |\n| $\\hat\\beta$ | $\\frac{a}{b}$ |\n")
    text, problems = _read(md, tmp_path / "r.pdf")
    assert problems == []
    assert r"The decoder $p_\theta(x \mid z)$ (and $q_\phi$), as in [1]." in text, "in reading order, punctuation in place"
    assert f"$${ELBO}$$" in text and "[1][2]" in text
    for formula in (r"$O(n)$", r"$L_\beta$", r"$\beta > 1$", r"$\sigma^2$", r"$\lvert x\rvert$", r"$\hat\beta$", r"$\frac{a}{b}$"):
        assert formula in text, formula


def test_a_quotation_mark_between_two_formulas_loses_neither(tmp_path):
    text, problems = _read("The rates \"$\\alpha$\"/\"$\\beta$\" and '$\\gamma$''$\\delta$' differ.", tmp_path / "r.pdf")
    assert problems == [] and "The rates \"$\\alpha$\"/\"$\\beta$\" and '$\\gamma$''$\\delta$' differ." in text


def test_a_long_run_of_brackets_does_not_hold_up_the_pdf(tmp_path):
    started = perf_counter()
    text, problems = _read(f"{'(' * 30_000} is no formula, $x_1$ is one.", tmp_path / "r.pdf")
    assert perf_counter() - started < 6 and problems == [] and "( is no formula, $x_1$ is one." in text


def test_a_formula_in_a_line_opens_no_address(tmp_path, monkeypatch):
    """What a paragraph may open differs between ReportLab's versions: 5.0 refuses even ``data:``."""
    reportlab.lib.utils.open_for_read(__file__).close()     # up to 5.0 the first call sets the function anew
    def files_only(name, mode="b", _open=reportlab.lib.utils.open_for_read):
        if isinstance(name, str) and not Path(name).is_file():
            raise OSError(f"Cannot open resource {name!r}")
        return _open(name, mode)

    monkeypatch.setattr(reportlab.lib.utils, "open_for_read", files_only)
    text, problems = _read("So $z = \\mu$ here.\n", tmp_path / "r.pdf")
    assert problems == [] and r"So $z = \mu$ here." in text


def _drawings(md: str, tmp_path, monkeypatch) -> list:
    """Every formula drawn: (x, y, width, height, LaTeX) of its box, y up from the first page's foot,
    each further page below the one before."""
    from argus import pdf_formulas
    boxes, outlines = [], pdf_formulas.Drawn.outlines

    def spy(self, canvas, x, baseline):
        x0, y0 = canvas.absolutePosition(x, baseline - self.descent)
        boxes.append((x0, y0 - PAGE_HEIGHT * (canvas.getPageNumber() - 1), self.width, self.height, self.formula.tex))
        return outlines(self, canvas, x, baseline)

    monkeypatch.setattr(pdf_formulas.Drawn, "outlines", spy)
    markdown_to_pdf(md, str(tmp_path / "r.pdf"), title="t")
    return boxes


MARGIN, PAGE_WIDTH, PAGE_HEIGHT = 56.69, 595.28, 841.89         # 20 mm on A4


def test_no_formula_leaves_the_text_column(tmp_path, monkeypatch):
    wide = " + ".join(rf"\frac{{\partial L_{{{k}}}}}{{\partial \theta_{{{k}}}}}" for k in range(40))
    unbreakable = r"\underbrace{" + "x" * 300 + "}_{n}"
    tall = r"\begin{pmatrix}" + r" \\ ".join(["a & b"] * 90) + r"\end{pmatrix}"
    md = (f"Inline ${wide}$ here.\n\n$${wide} = 0$$ [1][2][3]\n\n$${unbreakable}$$ [4]\n\n$${tall}$$\n\n"
          f"| a | b | c |\n|---|---|---|\n| ${wide}$ | ${unbreakable}$ | short |\n\n- Item ${unbreakable}$ [5].\n")
    boxes = _drawings(md, tmp_path, monkeypatch)
    assert len(boxes) == 7
    for x, y, width, height, tex in boxes:
        assert x >= MARGIN - 0.5 and x + width <= PAGE_WIDTH - MARGIN + 0.5, (x, width, tex[:40])
        assert MARGIN - 0.5 <= y % PAGE_HEIGHT and y % PAGE_HEIGHT + height <= PAGE_HEIGHT - MARGIN + 0.5, (y, height, tex[:40])


def test_lines_of_tall_formulas_keep_apart_over_page_breaks(tmp_path, monkeypatch):
    kinds = [r"\underbrace{x}_{\frac{a}{b}}", r"\frac{\frac{a}{b}}{c}", r"\underbrace{x}_{\frac{a}{b}}", r"x^{2^{2^{2}}}"]
    md = "\n\n".join(f"Paragraph {n}. " + " ".join(f"some words, then ${kinds[n % 4]}$ again" for _ in range(3 + n % 23))
                     for n in range(60))
    boxes = _drawings(md, tmp_path, monkeypatch)
    assert len(boxes) == sum(3 + n % 23 for n in range(60)) and boxes[-1][1] < -5 * PAGE_HEIGHT, "over several pages"
    for (x, y, width, height, tex), (x2, y2, width2, height2, tex2) in zip(boxes, boxes[1:]):
        beside = x + width <= x2                                # in the same line, or wholly below
        assert beside or y2 + height2 <= y + 0.01, (tex, tex2, y, y2 + height2)
    for x, y, width, height, tex in boxes:
        assert MARGIN - 0.5 <= y % PAGE_HEIGHT and y % PAGE_HEIGHT + height <= PAGE_HEIGHT - MARGIN + 0.5, (y, height, tex)


@pytest.mark.parametrize("above, formula", [("x", r"\sqrt{\frac{p(1-p)}{b}}"), (r"\sqrt{\frac{p(1-p)}{b}}", "x")], ids=["tall", "small"])
def test_a_line_that_starts_with_a_formula_is_as_high_as_one_that_has_it_later(above, formula, tmp_path, monkeypatch):
    boxes = _drawings("\n\n".join(f"${above}$ {'word ' * n}${formula}$ ends it." for n in range(14, 24)), tmp_path, monkeypatch)
    lines = [(x, y - y2) for (_, y, *_), (x, y2, *_) in zip(boxes[::2], boxes[1::2], strict=True)]
    first = next(n for n, (x, _) in enumerate(lines) if x < MARGIN + 1)
    later = next(step for x, step in lines[first:] if x > MARGIN + 9)           # with a word before it in the second line
    assert lines[first][1] == pytest.approx(later, abs=0.01)


@pytest.mark.parametrize("line", [r"A bound $\frac{\frac{a}{b}}{\frac{c}{d}}$ holds.", "Words of a long quotation."], ids=["formulas", "words"])
def test_a_quote_longer_than_a_page_goes_on_over_the_next(tmp_path, line):
    markdown_to_pdf("Before.\n\n" + "\n".join(f"> {n}: {line}" for n in range(120)) + "\n\nAfter.\n", str(tmp_path / "r.pdf"), title="t")
    pages = [page.extract_text() for page in pypdf.PdfReader(tmp_path / "r.pdf").pages]
    text = " ".join(" ".join(pages).split())
    assert len(pages) > 1 and "Before." in pages[0] and "After." in pages[-1]
    assert [int(n) for n in re.findall(r"(\d+): (?:A bound|Words)", text)] == list(range(120))


def test_a_long_quote_starts_with_its_first_line(tmp_path):
    quote = "\n".join(f"> {n}: Words of a long quotation." for n in range(120))
    seen = set()
    for above in range(20, 40):                                     # it starts lower and lower on the first page
        markdown_to_pdf("Before.\n\n" * above + quote + "\n", str(tmp_path / "r.pdf"), title="t")
        first = pypdf.PdfReader(tmp_path / "r.pdf").pages[0]
        card, words = b".945098 .909804 .839216 rg" in first.get_contents().get_data(), "quotation" in first.extract_text()
        assert card == words, f"an empty strip of the card under {above} paragraphs"
        seen.add(card)
    assert seen == {True, False}


def test_a_quote_that_fits_on_a_page_is_not_split(tmp_path):
    lines = "\n".join(f"> {n}: $x_{{{n}}}$ holds." for n in range(20))
    markdown_to_pdf("Words.\n\n" * 25 + lines + "\n", str(tmp_path / "r.pdf"), title="t")
    [first, second] = [page.extract_text() for page in pypdf.PdfReader(tmp_path / "r.pdf").pages]
    assert "holds" not in first and second.count("holds") == 20


def test_a_glyph_of_a_font_with_quadratic_outlines_is_drawn(tmp_path):
    from reportlab.lib.styles import ParagraphStyle

    from argus.formulas import mask
    from argus.pdf_formulas import Drawn
    text, problems = _read("A launch $\\text{\U0001f680}_1$ in a formula.\n", tmp_path / "r.pdf")
    assert problems == [] and "in a formula." in text
    [formula] = mask(r"$x_1$")[1]
    drawn, path = Drawn(formula, ParagraphStyle("s"), 400), []

    class Path:
        def __getattr__(self, name):
            return lambda *at: path.append((name, *at))

    drawn._glyphs = {"g": "M0 0 Q30 60 60 0 L60 -9 Z"}
    drawn._glyph(Path(), {"x": "100", "href": "#g"})
    assert path == [("moveTo", 100, 0), ("curveTo", 120, 40, 140, 40, 160, 0), ("lineTo", 160, -9), ("close",)]


@pytest.mark.parametrize("sign", [
    r"\mathrel{\rotatebox[origin=c]{90}{$\models$}}",          # how papers write "is independent of"
    r"a \rotatebox{90}{bcd} e", r"\rotatebox{90}{\rotatebox{30}{abc}}", r"\resizebox{4em}{1em}{x}", r"\reflectbox{abc}",
    r"\rotatebox{30}{\reflectbox{Rx}}", r"\textcircled{1}",
])
def test_a_turned_mirrored_or_circled_sign_is_drawn_whole_in_its_place(sign, tmp_path, monkeypatch):
    pdfium = pytest.importorskip("pypdfium2")
    [(x, y, width, height, _)] = _drawings(f"$${sign}$$\n", tmp_path, monkeypatch)
    page = pdfium.PdfDocument(tmp_path / "r.pdf")[0].render(scale=4).to_pil().convert("L").point(lambda grey: 255 * (grey < 128))
    top = page.height / 4 - y - height
    left, upper, right, lower = (n / 4 for n in page.crop((0, int(4 * top) - 40, page.width, int(4 * (top + height)) + 40)).getbbox())
    assert x - 1 < left and right < x + width + 1 and 9 < upper and lower < 11 + height, "nothing outside its box"
    assert right - left > 0.7 * width and lower - upper > 0.7 * height, "and the box is full"


@pytest.mark.parametrize("coloured, plain", [
    (r"\style{color:(5,5,5)}{1}", "1"), (r"\bbox[shade,5px]{x}", r"\bbox[5px]{x}"),
    (r"\enclose{circle}[mathcolor=red]{x}", r"\enclose{circle}{x}"), (r"\bbox[2px,border:4px solid red]{x}", r"\boxed{x}"),
    (r"\style{color:red}{\rule{1em}{1em}}", r"\rule{1em}{1em}"), (r"\bbox[red]{.}", "{.}"),
    (r"\enclose{box}[mathbackground=red]{x}", r"\enclose{box}{x}"),
])
def test_a_sources_colours_neither_stop_the_pdf_nor_hide_a_formula(coloured, plain, tmp_path):
    pdfium = pytest.importorskip("pypdfium2")
    pages = []
    for name, tex in {"coloured": coloured, "plain": plain}.items():
        assert markdown_to_pdf(f"$${tex}$$\n", str(tmp_path / f"{name}.pdf")) == []
        pages.append(pdfium.PdfDocument(tmp_path / f"{name}.pdf")[0].render(scale=2).to_pil().tobytes())
    assert pages[0] == pages[1]


def test_a_formula_broken_over_lines_keeps_every_symbol(tmp_path):
    def curves(times: int) -> int:
        markdown_to_pdf("$$" + r"\alpha + \beta = " * times + "0$$\n", str(tmp_path / "r.pdf"), title="t")
        [page] = pypdf.PdfReader(tmp_path / "r.pdf").pages
        return len(re.findall(rb" c\b", page.get_contents().get_data()))

    once, twice, broken = curves(1), curves(2), curves(40)
    assert twice > once > 0 and broken - once == 39 * (twice - once)


def test_a_displayed_formula_is_centred_and_a_tall_one_keeps_off_its_neighbours(tmp_path, monkeypatch):
    md = f"First line.\n\n$${ELBO}$$ [1]\n\n$\\sum_{{i=1}}^n \\frac{{\\frac{{a}}{{b}}}}{{c}}$ opens this paragraph.\n"
    (x, y, width, height, _), (_, below, _, tall, _) = _drawings(md, tmp_path, monkeypatch)
    assert abs((x + width / 2) - PAGE_WIDTH / 2) < 1
    assert below + tall < y, "the next paragraph's first line starts below the displayed formula"


def test_a_formula_that_cannot_be_drawn_shows_its_source_and_is_reported(tmp_path):
    deep = "{" * 90 + "x" + "}" * 90
    md = f"Good $x^2$, unknown $a \\nosuchcommand b$, deep ${deep}^2$.\n\n$$\\scalebox{{x}}{{y}}$$ [7]\n\nThe end.\n"
    text, problems = _read(md, tmp_path / "r.pdf")
    assert "$x^2$" in text and "$a \\nosuchcommand b$" in text and "The end." in text
    assert "\\scalebox{x}{y}" in text and "[7]" in text and "{{{" in text
    assert len(problems) == 3 and all(p.startswith("formula ") and "`" in p for p in problems), problems
    assert "nosuchcommand" in problems[0] and "scalebox" in problems[2]


def test_a_report_without_formulas_needs_no_formula_engine(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "mathra", None)            # an import of it raises
    monkeypatch.delitem(sys.modules, "argus.pdf_formulas", raising=False)
    monkeypatch.delattr("argus.pdf_formulas", raising=False)
    assert markdown_to_pdf(_SAMPLE_MD, str(tmp_path / "plain.pdf"), title="Plain") == []
    with pytest.raises(ImportError):
        markdown_to_pdf("So $x^2$ holds.\n", str(tmp_path / "maths.pdf"), title="Maths")


def test_a_sign_outside_a_formula_is_no_empty_box(tmp_path, monkeypatch):
    """The text's font has few of them: the others come from another font, or are drawn as a formula."""
    from reportlab.pdfbase.ttfonts import TTFont

    from argus import pdf_formulas
    boxes, split = [], TTFont.splitString

    def spy(self, text, *args, **kwargs):
        boxes.extend((self.fontName, sign) for sign in text if ord(sign) not in self.face.charToGlyph)
        return split(self, text, *args, **kwargs)

    monkeypatch.setattr(TTFont, "splitString", spy)
    monkeypatch.setattr(pdf_formulas.Drawn, "latex", lambda *_: None)          # the invisible text over a formula
    md = ("# A β-VAE\n\nThen E→p 0, with ⊙ the product, **≈ 5 %** of a β-VAE's θ̃ and `β`,\nso a ⇒ b.\n\n> The σ-field\n\n"
          "| ⊙ | size |\n|---|---|\n| λ | noise ∼ signal |\n\n```\nα → β\n```\n")
    drawn = _drawings(md, tmp_path, monkeypatch)
    text = " ".join("".join(page.extract_text() for page in pypdf.PdfReader(tmp_path / "r.pdf").pages).split())
    assert boxes == [] and "Then E→p 0, with" in text and "≈ 5 % of a β-VAE's θ̃ and" in text
    assert [tex for *_, tex in drawn] == [r"\odot", "⇒", r"\odot", r"\sim"] and min(width for _, _, width, *_ in drawn) > 3


def test_report_builder_records_a_formula_the_pdf_could_not_draw(tmp_path, monkeypatch):
    import types

    from argus import config as config_mod
    from argus.graph import nodes as nodes_mod
    monkeypatch.setattr(config_mod, "get_settings", lambda: types.SimpleNamespace(reports_root=tmp_path))
    out = nodes_mod.report_builder_node({"user_request": "formula probe", "length": "short", "run_config": make_run_config("short"),
                                         "draft_md": "# probe\n\nSo $a \\nosuchcommand b$ and $x^2$ hold.\n"})
    assert Path(out["report_paths"]["pdf"]).exists(), "the PDF ships all the same"
    [error] = out["errors"]
    assert error.startswith("[r1] pdf: formula ") and "nosuchcommand" in error
    assert error in Path(out["report_paths"]["md"]).read_text(encoding="utf-8"), "and the report says so"

r"""Displayed formulas of a PDF (engines/formula_reader.py): found by the page's own glyphs,
read by an image-to-LaTeX model, kept only when they print what the PDF has there.
The model is a fake (the real one is a download); the PDFs are written by hand, with the names
of TeX's fonts (pypdfium2 is in the dev group)."""
import json
import logging
import subprocess
import threading
import time
from collections import Counter

import pytest

from argus.engines import fetchers, formula_reader
from argus.formulas import stands_in

pytest.importorskip("pypdfium2")

# name → base font, and the names its PDF gives to some codes ("NS": signs with names, "SY": without); one name
# for all codes makes an embedded font, whose glyphs are all one box: PDFium knows no "G0"
_FONTS = {"T": ("Times-Roman", ""), "MI": ("CMMI10", "15 /epsilon1 96 /lscript"), "SY": ("CMSY10", ""), "EX": ("CMEX10", ""), "AM": ("MSAM10", ""),
          "NX": ("CMEX9", "88 /summation 90 /integral"), "CM": ("CMMI8", "/G0"), "LM": ("LMMathItalic10-Bold", "/G0"), "BX": ("CMBX10", "/G0"), "GS": ("CMSY10", "/G0"),
          "PZ": ("PazoMath-Italic", ""),
          "NS": ("CMSY8", "0 /minus 17 /radical 20 /lessequal 24 /similar 33 /arrowright 50 /element 59 /uni21DD")}
_PROSE = "The estimator solves the moment condition below and it converges at the usual rate"


def _pdf(*pages: list[tuple], bars: str = "path", form: str = "", crop: str = "") -> bytes:
    """A PDF of pages, each a list of runs ``(font, size, x, y, text)`` and thin rules ``(x, y, width)``,
    which are paths or images; with ``form`` (a matrix) each page is one form under it, with
    ``crop`` (a box) only that part of it is shown."""
    first = len(_FONTS) + 4                                     # the catalogue, the page tree, the fonts, the box
    forms: list[str] = []
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Count {len(pages)} /Kids [{' '.join(f'{first + 2 * n} 0 R' for n in range(len(pages)))}] >>"]
    box = "500 0 0 0 500 700 d1 0 0 500 700 re f"
    objects += [f"<< /Type /Font /Subtype /Type1 /BaseFont /{name} /Encoding << /Type /Encoding /Differences [{names}] >> >>"
                if names[:1] != "/" else
                f"<< /Type /Font /Subtype /Type3 /BaseFont /{name} /FontBBox [0 0 500 700] /FontMatrix [0.001 0 0 0.001 0 0] /Resources << >>"
                f" /CharProcs << {names} {first - 1} 0 R >> /Encoding << /Type /Encoding /Differences [0 {f'{names} ' * 40}] >>"
                f" /FirstChar 0 /LastChar 39 /Widths [{'500 ' * 40}] >>" for name, names in _FONTS.values()]
    objects.append(f"<< /Length {len(box)} >>\nstream\n{box}\nendstream")
    fonts = " ".join(f"/{key} {k + 3} 0 R" for k, key in enumerate(_FONTS))
    bar = {"path": "{} {} {} 0.5 re f", "image": "q {2} 0 0 0.5 {0} {1} cm BI /W 1 /H 1 /IM true ID @ EI Q"}[bars]
    for n, page in enumerate(pages):
        ops = "\n".join(bar.format(*x) if len(x) == 3 else
                        f"BT /{x[0]} {x[1]} Tf {x[2]} {x[3]} Td ({x[4]}) Tj ET" for x in page)
        inner = f"/Font << {fonts} >>"
        if form:
            forms.append(f"<< /Type /XObject /Subtype /Form /BBox [0 0 600 800] /Resources << {inner} >> /Length {len(ops)} >>\n"
                         f"stream\n{ops}\nendstream")
            inner, ops = f"/XObject << /F {first + 2 * len(pages) + n} 0 R >>", f"q {form} cm /F Do Q"
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /CropBox [{crop or '0 0 600 800'}]"
                       f" /Resources << {inner} >> /Contents {len(objects) + 2} 0 R >>")
        objects.append(f"<< /Length {len(ops)} >>\nstream\n{ops}\nendstream")
    objects += forms
    out, places = "%PDF-1.4\n", []
    for n, obj in enumerate(objects, 1):
        places.append(len(out))
        out += f"{n} 0 obj\n{obj}\nendobj\n"
    table = "".join(f"{p:010d} 00000 n \n" for p in places)
    return (f"{out}xref\n0 {len(places) + 1}\n0000000000 65535 f \n{table}trailer << /Size {len(places) + 1} /Root 1 0 R >>\n"
            f"startxref\n{len(out)}\n%%EOF").encode("latin-1")


def _text(y: float, lines: int) -> list[tuple]:
    return [("T", 10, 72, y - 12 * k, _PROSE) for k in range(lines)]


def _row(y: float, left: str = "Y", right: str = "DU", x: float = 200) -> list[tuple]:
    """``left = right``, letters in TeX's maths italic."""
    return [("MI", 10, x, y, left), ("T", 10, x + 10, y, "="), ("MI", 10, x + 20, y, right)]


class _Fake:
    """A model: its answers in the order its pictures come, the last one for all further ones, and the pictures it was shown."""

    def __init__(self):
        self.answers, self.pictures = [], []

    def read(self, picture):
        self.pictures.append(picture)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    def formulas(self, *pages: list[tuple], **drawn: str) -> dict[int, list[str]]:
        return formula_reader._formulas(_pdf(*pages, **drawn), len(pages), lambda: self)[0]


@pytest.fixture
def model():
    return _Fake()


def test_a_displayed_formula_is_read_from_its_page(model):
    model.answers = ["Y = D U"]
    page = [*_text(700, 3), *_row(645), *_text(615, 3)]
    assert model.formulas(_text(700, 5), page) == {1: ["Y=DU"]}
    assert len(model.pictures) == 1
    width, height = model.pictures[0].size
    assert 100 < width < 250 and height < 70, "the formula alone, not its page"


def test_only_the_asked_pages_are_read(model):
    pdf = _pdf(_text(700, 5), [*_text(700, 3), *_row(645), *_text(615, 3)])
    assert formula_reader._formulas(pdf, 1, lambda: model) == ({}, 0, 0) and not model.pictures


def test_a_line_of_the_text_is_no_displayed_formula(model):
    inside = [*_text(700, 3), *_row(664, x=72), ("T", 10, 130, 664, "for every unit of the sample"), *_text(652, 3)]
    alone = [*_text(700, 3), *_row(664, x=72), *_text(652, 3)]          # the short last line of a paragraph
    assert model.formulas(inside, alone) == {} and not model.pictures


def test_text_without_a_maths_font_is_not_looked_at(model):
    page = [*_text(700, 3), ("T", 10, 200, 645, "Y = DU"), *_text(615, 3)]
    assert model.formulas(page) == {} and not model.pictures


@pytest.mark.parametrize("reading", ["Y = D", "Y = D U U", "Y = D V", r"Y = \mathrm { D U a n d }", r"Y = D U _ { 1 }",
                                     "Y = D + U", "Y = - D U", "Y = D = U"])
def test_a_reading_with_other_letters_than_the_page_is_dropped(model, reading):
    model.answers = [reading]
    assert model.formulas([*_text(700, 3), *_row(645), *_text(615, 3)]) == {}


@pytest.mark.parametrize("number, reading, kept", [
    ("12.5", "1 2 . 5", True), ("12.5", "1 2 5", False), ("12.5", "2 1 . 5", False), ("125", "1 2 . 5", False), ("1, 2", "2 1", False),
    ("12", r"\frac { 1 } { 2 }", True), ("10 000", r"1 0 \, 0 0 0", True),
    (".125", ". 1 2 5", True), (".125", "1 2 5", False), ("125", ". 1 2 5", False), ("[.6, .8]", "[ . 6 , . 8 ]", True), ("[.6, .8]", "[ 6 , . 8 ]", False),
    ("(1).3", "( 1 ) . ^ { 3 }", True), ("0.5", "0 . ^ { 5 }", True), ("1...5", r"1 \ldots 5", True), ("s.t. 5", r"\mathrm { s . t . } 5", True)])      # a footnote's number
def test_a_number_has_the_pages_digits_in_their_order(model, number, reading, kept):
    model.answers = [f"Y = D U + {reading}"]
    page = [*_text(700, 3), *_row(645), ("T", 10, 238, 645, f"+ {number}"), *_text(615, 3)]
    assert bool(model.formulas(page)) is kept


def test_a_decimal_point_may_have_its_fonts_code(model):
    model.answers = ["Y = D U + 1 2 . 5"]
    page = [*_text(700, 3), *_row(645), ("T", 10, 238, 645, "+ 12"), ("MI", 10, 256, 645, ":"), ("T", 10, 259, 645, "5"), *_text(615, 3)]
    assert model.formulas(page) == {0: ["Y=DU+12.5"]}


@pytest.mark.parametrize("further, reading, kept", [
    ((), r"\not =", False), ((), r"\neq", False), ((), r"= \nabla", False), (("T", r"\("), r"\neq (", False), (("MI", ","), r"\neq ,", False),
    (("T", "/"), r"\neq", True), (("T", "~"), r"= \sim", True), (("SY", "8"), r"= \nabla", True), (("SY", "8"), r"\neq \nabla", False)])
def test_a_reading_has_a_further_sign_only_where_the_page_has_one_without_a_name(model, further, reading, kept):
    model.answers = [f"Y {reading} D U"]
    between = [(further[0], 10, 217, 645, further[1])] if further else []
    page = [*_text(700, 3), ("MI", 10, 200, 645, "Y"), ("T", 10, 210, 645, "="), *between, ("MI", 10, 225 if further else 220, 645, "DU"), *_text(615, 3)]
    assert bool(model.formulas(page)) is kept


def test_a_reading_that_the_page_contradicts_gets_two_more_looks(model):
    page = [*_text(700, 3), *_row(645), *_text(615, 3)]
    model.answers = ["Y = D V", "Y = D", "Y = D U"]
    assert model.formulas(page) == {0: ["Y=DU"]}
    first, half, close = (picture.size for picture in model.pictures)
    assert abs(first[0] - 2 * half[0]) <= 2 and close[0] == first[0] - 12, "half the size, then cut closer"
    model.answers, model.pictures = ["Y = D V"], []
    assert model.formulas(page) == {} and len(model.pictures) == 3


@pytest.mark.parametrize("sign, reading, kept", [
    (r"\024", r"Y \leqslant D U", True), (r"\024", r"Y \geq D U", False), (r"\024", "Y D U", False),        # ≤
    (r";", r"Y \leadsto D U", True), (r";", r"Y \sim D U", False),                                          # ⇝
    (r"\000", "Y - D U", True), (r"\000", "Y + D U", False),                                                # −
    (r"\021", r"Y \sqrt { D U }", True), (r"\021", "Y D U", False), ("", r"Y \sqrt { D U }", False),          # √
    (r"\000!", r"Y \xrightarrow { } D U", True),                                # an arrow is drawn with a minus sign
])
def test_a_reading_with_another_sign_than_the_page_names_is_dropped(model, sign, reading, kept):
    model.answers = [f"{reading} = 0"]
    page = [*_text(700, 3), ("NS", 10, 200, 645, f"Y{sign}DU"), ("T", 10, 228, 645, "= 0"), *_text(615, 3)]
    assert bool(model.formulas(page)) is kept


@pytest.mark.parametrize("signs, reading, kept", [
    (r"Y\000!DU", r"Y \to D U", True), (r"Y\000\000!DU", r"Y \longrightarrow D U", True), ("YY!DU", r"Y Y \longrightarrow D U", True),
    (r"Y!D\000U", r"Y \to D U", False), (r"Y!D\000U", r"Y \to D - U", True),
    (r"Y\000 !DU", r"Y \to D U", False), (r"Y\000 !DU", r"Y - \to D U", True), (r"Y\000!DU", r"Y - \to D U", False)])
def test_only_the_minus_signs_that_touch_an_arrow_are_its_shaft(model, signs, reading, kept):
    model.answers = [f"{reading} = 0"]
    page = [*_text(700, 3), ("NS", 10, 200, 645, signs), ("T", 10, 236, 645, "= 0"), *_text(615, 3)]
    assert bool(model.formulas(page)) is kept


@pytest.mark.parametrize("font, code, reading, kept", [
    ("GS", r"\024", r"\leq", True), ("GS", r"\024", "<", False), ("SY", r"\241", "-", True), ("SY", r"\241", "+", False),
    ("SY", "!", r"\to", True), ("SY", "!", r"\sim", False), ("SY", "2", r"\in", True), ("SY", "2", "2", False),
    ("AM", "6", r"\leqslant", True), ("AM", "6", "<", False), ("AM", "w", r"\backsimeq", True), ("AM", "w", r"\succeq", False),
    ("GS", r"\000", "+", True), ("SY", "+", "+", True), ("SY", ";", "+", False),       # any sign may have the code 0; ∅ is none of them
    ("MI", ":", ".", True), ("T", ":", ":", True), ("T", ":", ",", False), ("T", ":", r"\colon", True),
    ("PZ", r"\267", r"\infty", True), ("PZ", r"\267", "", False),                                     # ∞ under a bullet's code
])
def test_a_sign_may_have_only_its_fonts_code(model, font, code, reading, kept):
    model.answers = [f"Y {reading} D U = 0"]
    page = [*_text(700, 3), ("MI", 10, 200, 645, "Y"), (font, 10, 210, 645, code), ("MI", 10, 220, 645, "DU"), ("T", 10, 238, 645, "= 0"), *_text(615, 3)]
    assert bool(model.formulas(page)) is kept


def test_a_relation_with_only_its_fonts_code_makes_a_formula(model):
    model.answers = [r"Y \leq D U"]
    page = [*_text(700, 3), ("MI", 10, 200, 645, "Y"), ("GS", 10, 210, 645, r"\024"), ("MI", 10, 220, 645, "DU"), *_text(615, 3)]
    assert model.formulas(page) == {0: [r"Y\leq DU"]}


def test_a_definitions_sign_is_a_colon_and_an_equals_sign(model):
    model.answers = [r"Y \coloneqq D U"]
    page = [*_text(700, 3), ("MI", 10, 200, 645, "Y"), ("T", 10, 210, 645, ":="), ("MI", 10, 222, 645, "DU"), *_text(615, 3)]
    assert model.formulas(page) == {0: [r"Y\coloneqq DU"]}


@pytest.mark.parametrize("font, code, reading, kept", [
    ("CM", r"\022", r"\theta", True), ("CM", r"\022", r"\boldsymbol { \Theta }", False), ("CM", r"\022", r"\phi", False),
    ("CM", r"\036", r"\varphi", True), ("CM", r"\014", r"\beta", True),         # two codes that Python takes for a space
    ("CM", "!", r"\omega", True), ("LM", r"\017", r"\epsilon", True), ("LM", r"\017", r"\delta", False),
    ("BX", r"\010", r"\mathbf { \Phi }", True), ("T", r"\010", r"\Phi", False),
    ("PZ", "q", r"\theta", True), ("PZ", "q", "q", False), ("PZ", "S", r"\Sigma", True), ("T", "q", r"\theta", False),
    ("CM", r"\000", r"\theta", True), ("CM", r"\000", r"\phi", True),           # no name, no code: some Greek letter, no more is known
    ("CM", r"\000", "a", False), ("CM", r"\000", "", False), ("CM", r"\000", r"\theta \theta", False),
])
def test_a_greek_letter_may_have_only_its_fonts_code(model, font, code, reading, kept):
    model.answers = [f"Y {reading} = D U"]
    page = [*_text(700, 3), ("MI", 10, 200, 645, "Y"), (font, 10, 208, 645, code), ("T", 10, 216, 645, "="), ("MI", 10, 226, 645, "DU"), *_text(615, 3)]
    assert bool(model.formulas(page)) is kept
    assert formula_reader._prints("✓", "CMMI10") == "?", "what a Mac's PDF has for θ"


@pytest.mark.parametrize("font, code, reading, kept", [
    ("NX", "X0", r"\sum", True), ("NX", "X0", r"\prod", False), ("NX", "X0", "", False),        # "0": a piece of a tall bracket
    ("NX", "Z0", r"\int", True), ("NX", "Z0", r"\sum", False),
    ("EX", "X0", r"\sum", True), ("EX", "X0", r"\prod", True),                     # without a name, no more is known
])
def test_a_large_sign_with_a_name_is_compared(model, font, code, reading, kept):
    model.answers = [f"Y = {reading} D U"]
    page = [*_text(700, 3), ("MI", 10, 190, 645, "Y"), ("T", 10, 200, 645, "="), (font, 10, 210, 645, code), ("MI", 10, 225, 645, "DU"), *_text(615, 3)]
    assert bool(model.formulas(page)) is kept


@pytest.mark.parametrize("ch, font, counts_for", [
    ("Y", "CMEX10", ""), ("Y", "LMMathExtension10-Regular", ""), ("Y", "txexs", ""), ("Y", "Fourier-Math-Extension", ""),
    ("Y", "TeXGyreTermesMath-Regular", "Y"), ("∑", "TeXGyreTermesMath-Regular", "∑"), ("∑", "CMEX10", "∑"), ("∬", "CambriaMath", "∫∫"),
    ("Â", "PazoMath", "∑"), ("E", "PazoMathBlackboardBold", "E"), ("•", "PazoMath", "∞"), ("•", "CMSY9", ""),
])
def test_only_a_font_of_large_signs_has_them_under_letters(ch, font, counts_for):
    assert formula_reader._prints(ch, font) == counts_for


def test_a_reading_that_is_no_whole_latex_is_dropped(model):
    model.answers = [r"\frac { Y } { D = U"]
    assert model.formulas([*_text(700, 3), *_row(645), *_text(615, 3)]) == {}


def test_rows_under_each_other_are_one_formula_read_row_by_row(model):
    page = [*_text(700, 3), *_row(645, "Y", "DU"), *_row(632, "X", "AB"), *_text(600, 3)]
    model.answers = ["Y = D U", "X = A B"]
    assert model.formulas(page) == {0: [r"\begin{aligned} &Y=DU \\ &X=AB \end{aligned}"]}
    model.answers = ["Y = D U", "X = A"]                                # one row wrong: a step would be missing
    assert model.formulas(page) == {}


def test_what_follows_a_low_index_belongs_to_its_row(model):
    model.answers = ["Y = D U _ { X } = 0"]                 # like a derivative at a point: ∂ψ|_{η=η₀} = 0
    page = [*_text(700, 3), *_row(645), ("MI", 7, 237, 636, "X"), ("T", 10, 247, 645, "= 0"), ("T", 10, 270, 645, "(3)"), *_text(610, 3)]
    assert model.formulas(page) == {0: ["Y=DU_{X}=0"]}


def test_the_left_side_a_wide_space_away_belongs_to_its_row(model):
    model.answers = ["K = X D U"]                            # as eqnarray sets it, the K in a font that says nothing
    page = [*_text(700, 3), ("T", 10, 187, 645, "K"), ("T", 10, 207, 645, "="), ("MI", 10, 218, 645, "XDU"), *_text(615, 3)]
    assert model.formulas(page) == {0: ["K=XDU"]}


def test_the_label_of_a_drawing_is_no_part_of_the_formula_beside_it(model):
    model.answers = ["Y = D U"]
    page = [*_text(700, 3), ("MI", 10, 182, 649, "g"), *_row(645), ("MI", 10, 246, 649, "g"), *_text(615, 3)]
    assert model.formulas(page) == {0: ["Y=DU"]}


def test_a_formula_without_its_left_side_is_not_read(model):
    model.answers = ["= X D U"]
    page = [*_text(700, 3), ("T", 10, 150, 645, "K"), ("T", 10, 207, 645, "="), ("MI", 10, 218, 645, "XDU"), *_text(615, 3)]
    assert model.formulas(page) == {} and not model.pictures


def test_a_formula_with_a_row_too_long_for_the_model_is_not_read(model):
    page = [*_text(700, 3), *_row(645), *_row(632, "X", "il" * 62, x=72), *_text(600, 3)]
    assert formula_reader._formulas(_pdf(page), 1, lambda: model) == ({}, 1, 0) and not model.pictures


def test_a_formulas_number_is_no_part_of_it(model):
    model.answers = ["Y = D U"]
    page = [*_text(700, 3), *_row(645), ("T", 10, 480, 645, r"\(12\)"), *_text(615, 3)]
    assert model.formulas(page) == {0: ["Y=DU"]}
    assert model.pictures[0].size[0] < 250


def test_a_formulas_number_under_it_is_no_row_of_it(model):
    model.answers = ["Y = D U D U D U D U"]
    page = [*_text(700, 3), *_row(645, "Y", "DUDUDUDU"), ("T", 10, 268, 634.5, r"\(12\)"), *_text(605, 3)]
    assert model.formulas(page) == {0: ["Y=DUDUDUDU"]}


def test_a_brace_under_a_formula_belongs_to_it(model):
    model.answers = [r"Y = \underbrace { D U } _ { \mathrm { g a i n } }"]
    page = [*_text(700, 3), *_row(645), ("EX", 10, 218, 635.5, "|{z}"), ("T", 7, 219, 626, "gain"), *_text(595, 3)]
    assert model.formulas(page) == {0: [r"Y=\underbrace{DU}_{\mathrm{gain}}"]}
    assert model.pictures[0].size[1] > 70, "the formula with its brace and label"


@pytest.mark.parametrize("drawn", [{}, {"bars": "image"}, {"form": "1 0 0 1 9 -70"}, {"form": "0.9 0 0 0.9 9 40", "bars": "image"}])
def test_a_fraction_keeps_the_number_over_its_bar(model, drawn):
    model.answers = [r"Y = \frac { 1 } { D U D U D U D U }"]                 # far from all other glyphs, over a wide denominator
    page = [*_text(705, 3), *_row(645, "Y", ""), ("T", 10, 247, 651.5, "1"), (219, 647.5, 60), ("MI", 10, 221, 637, "DUDUDUDU"), *_text(605, 3)]
    assert model.formulas(page, **drawn) == {0: [r"Y=\frac{1}{DUDUDUDU}"]}


def test_a_fraction_keeps_the_number_under_its_bar(model):
    model.answers = [r"Y = \frac { D U } { 2 }"]
    page = [*_text(705, 3), *_row(645, "Y", ""), ("MI", 10, 221, 652, "DU"), (219, 647.5, 18), ("T", 10, 225, 637, "2"), *_text(605, 3)]
    assert model.formulas(page) == {0: [r"Y=\frac{DU}{2}"]}


def test_a_symbol_fonts_codes_are_no_letters(model):
    model.answers = [r"\| Y \| = \sum U \epsilon \ell"]                 # CMSY has the norm's bar at "k", CMMI ell at "`"
    page = [*_text(700, 3), ("SY", 10, 190, 645, "k"), ("MI", 10, 196, 645, "Y"), ("SY", 10, 204, 645, "k"), ("T", 10, 212, 645, "="),
            ("EX", 10, 222, 645, "X"), ("MI", 10, 232, 645, r"U\017`"), *_text(615, 3)]
    assert model.formulas(page) == {0: [r"\|Y\|=\sum U\epsilon\ell"]}


@pytest.mark.parametrize("tex, page", [
    (r"S\stackrel{\Delta}{=}\{\alpha\}", "S∆={α}"), (r"S\overset{\triangle}{=}\{\alpha\}", "S≜{α}"),
    (r"v^{\mathsf T}\hat{\theta}", "v⊺θˆ"), (r"v^{\intercal}\hat{\theta}", "v⊺θˆ"), (r"v^{\top}\theta", "v⊤θ"),
    (r"\varphi+\phi+\varepsilon", "φ+ϕ+ϵ"), (r"\log\mathbb{E}_{q}[\mathcal{L}]", "log𝔼q[ℒ]"),
    (r"x\neq y\notin A", "x≠y∉A"), (r"x\neq y\notin A", "x̸=y̸∈A"), (r"x\leqslant y\ge z", "x≤y⩾z"), (r"a\leadsto b", "a❀b"),
    (r"\sum_i\prod_j\int x\iint y", "∑i∏j∫x∬y"), (r"a\implies b\iff c", "a=⇒b⇐⇒c"), (r"x\mapsto x+1", "x→x+1"), (r"\|x\|\cdot|y|", "∥x∥·|y|"),
])
def test_letters_and_signs_are_the_same_in_any_spelling(tex, page):
    assert Counter(formula_reader._plain(formula_reader._signs(tex))) == Counter(formula_reader._plain(page))


@pytest.mark.parametrize("tex, text, there", [
    (r"\bar{y} = \frac{1}{n} \sum_{i=1}^{n} y_i", "the mean ȳ = 1\nn\nnX\ni=1\nyi. (6)", True),            # TeX's fonts have the sum as an X
    (r"\bar{y} = \frac{1}{n} \sum_{i=1}^{n} y_i", "the mean ȳ = 1\nn\nn∑\ni=1\nyi. (6)", True),
    (r"\bar{y} = \frac{1}{n} \sum_{i=1}^{n} z_i", "the mean ȳ = 1\nn\nnX\ni=1\nyi. (6)", False),
    (r"p = \iint f", "p =\nZZ\nf", True), (r"p = \iint f", "p = ∬ f", True), (r"p = \iint f", "p = ∫ f", False),
    (r"p = \int f(x)\,dx", "p =\nZ\nf(x) dx", True), (r"p = \prod_j f_j", "p =\nY\nj\nfj", True), (r"p = \sum_j f_j", "p =\nY\nj\nfj", False),
    ("a = b + c", "so a = b + c holds", True), ("a = b + c", "so a = b − c holds", False), ("a = b + c", "so a = bc holds", False),
    ("a = b", "so a = b + c holds", False), ("a = b", "− a = b", False), (r"y = \frac{a}{b}", "so y = − a/b", False), ("b + c", "so a = b + c − d", True),       # a term is missing
    ("a = b + c", "a word, then = and, much later, b + c", False), ("a_1 = b", "so a<sub>1</sub> = b", True),
    (r"K_k = P_k C_k^T (C_k P_k C_k^T + R_k)^{-1}", "Kk = PkC T k (CkPkC T k + Rk)\n−1", True),       # the exponent before the index
    (r"K_k = P_k C_k^T (C_k P_k C_k^T - R_k)^{-1}", "Kk = PkC T k (CkPkC T k + Rk)\n−1", False),
    ("x := y", r"x \coloneqq y", True), ("x = y", "x ≜ y", True), (r"\|x\|", "||x||", True), ("", "a = b", False), (r"\frac{}{}", "a = b", False),
])
def test_a_formula_typeset_from_plain_characters_is_looked_for_in_them(tex, text, there):
    assert formula_reader.printed_in(tex, *formula_reader.set_out(text)) is there


def test_an_arrays_column_lines_are_no_part_of_the_formula():
    line, dashed = (rf"x = \begin{{array}}{{c{sign}c}} a & b \end{{array}}" for sign in "|:")
    assert formula_reader.printed(line) == formula_reader.printed(dashed) and stands_in(line, dashed)


@pytest.mark.parametrize("tex, text, there", [
    (r"y = \frac{1}{n} \sum_i w_i \odot y_i", "so y = 1\nn\nX\ni\nwi ⊙ yi. (6)", True), (r"y = \frac{1}{n} \sum_i w_i \otimes y_i", "so y = 1\nn\nX\ni\nwi ⊙ yi. (6)", False),
    (r"y = \frac{1}{n} \sum_i w_i y_i", "so y = 1\nn\nX\ni\nwi ⊙ yi. (6)", False), (r"y = \frac{1}{n} \sum_i w_i \odot y_i", "so y = 1\nn\nX\ni\nwi yi. (6)", False),
    # a PDF's text may have lost a fraction's bar, but it shows no product there
    (r"y = \frac{a}{b}", "so y = a\nb is", True), ("y = a/b", "so y = a\nb is", True), (r"y = a \cdot b", "so y = a\nb is", False),
    (r"y = \frac{a}{b}", "so y = a / b is", True), (r"y = a \cdot b", "so y = a / b is", False), ("y = a b", "so y = a/b is", False),
    # a product may go without its sign, but it is no quotient
    (r"y = a \cdot b", "so y = a · b is", True), ("y = a b", "so y = a · b is", True), (r"y = \frac{a}{b}", "so y = a · b is", False), (r"y = \frac{a}{b}", "so y = a × b is", False),
    (r"y = 2 \cdot x", "so y = 2 * x is", True), ("y = 2x", "so y = 2 * x is", True), (r"y = \frac{2}{x}", "so y = 2 * x is", False), (r"y = a \cdot b", "so y = a*b is", True),
    (r"Q^*(s) = \frac{a}{b}", "so Q ∗ (s) = a\nb is", True), (r"y = x_1 + \cdots + x_n", "so y = x1 + · · · + xn is", True), (r"E[\psi(\cdot)] = c", "so E[ψ(·)] = c is", True),
    (r"\|f(\cdot)\|", "the norm ∥f(·)∥ is", True), (r"\theta = 90^\circ", "so θ = 90° is", True), ("z = a", "so z = a ⊕ b is", False), (r"p(x_i, z) = c", "so p(xi|z) = c is", False),
    # a division's sign is a fraction's too, but no bar that a text may have lost
    (r"y = a \div b", "so y = a ÷ b is", True), (r"y = a \div b", "so y = a / b is", True), (r"y = \frac{a}{b}", "so y = a ÷ b is", True), (r"y = \frac{6}{2}", "so y = 6 ÷ 2 is", True),
    (r"y = a \div b", "so y = ab is", False), ("y = ab", "so y = a ÷ b is", False), (r"y = a \cdot b", "so y = a ÷ b is", False), (r"y = a \mp b", "so y = a ∓ b is", True),
    (r"y = a \mp b", "so y = a ± b is", False), (r"C = A \setminus B", "so C = A ∖ B is", True), (r"C = A \setminus B", r"so C = A \ B is", True), ("C = A B", r"so C = A \ B is", False),
    (r"C = A \setminus B", "so C = A B is", False), (r"A \cap B = \emptyset", "so A ∩ B = ∅ is", True), (r"A \cap B = \emptyset", "so A ∩ B = C is", False), (r"A \subset B", "so A ⊊ B is", False),
    (r"x \downarrow 0", "as x ↓ 0 is", True), (r"x \downarrow 0", "as x ↑ 0 is", False), (r"A \leftrightarrow B", "so A ↔ B is", True), (r"A \to B", "so A ↔ B is", False),
    (r"A \rightleftharpoons B", "so A ⇌ B is", True), (r"A \ni x", "so A ∋ x is", True),
])
def test_a_formula_in_plain_characters_has_the_same_operators(tex, text, there):
    assert formula_reader.printed_in(tex, *formula_reader.set_out(text)) is there


@pytest.mark.parametrize("tex, text, there", [
    (r"f(n) \in O(g(n)) \iff \exists c > 0", "so f(n)∈O(g(n))⇔∃c>0 is", True), (r"p \Leftrightarrow q", "so p ⇐⇒ q is", True), (r"p \iff q", "so p ⇐ ⇒ q is", True),
    (r"p \iff q", "so p ⟺ q is", True), (r"p \iff q", "so p ⇒ q is", False), (r"p \implies q", "so p ⇔ q is", False), (r"p \implies q", "so p ⇒ q is", True),
    (r"p \Rightarrow q", "so p =⇒ q is", True), (r"p \implies q", "so p ⟹ q is", True), (r"x \longrightarrow y", "so x → y is", True), (r"x \to y", "so x −→ y is", True),
    (r"x \longmapsto y", "so x ⟼ y is", True), (r"x_n \xrightarrow{p} 0", "so xn p−→ 0 as", True), (r"x \to y", "so x ⇒ y is", False)])
def test_an_arrows_length_says_nothing(tex, text, there):
    """TeX sets a long one of two signs."""
    assert formula_reader.printed_in(tex, *formula_reader.set_out(text)) is there


@pytest.mark.parametrize("tex, text, there", [
    # a decimal point, a percent sign and the gap between two numbers count like signs
    (r"\eta = 1.5", "so η = 1.5 is", True), (r"\eta = 15", "so η = 1.5 is", False), (r"\eta = .5", "so η = 0.5 is", True), (r"\eta = 5", "so η = .5 is", False),
    (r"n = 5\%", "so n = 5% is", True), ("n = 5", "so n = 5% is", False), ("n = 5", "so n = 5 % is", False), ("n = 1000", "so n = 1,000 is", True), ("n = 1", "so n = 1,000 is", False),
    (r"\eta = \frac{1}{2}", "so η = 1\n2 is", True), (r"\eta = \frac{1}{2}", "so η = 12 is", False), (r"\eta = 12", "so η = 1\n2 is", False), ("y = 10^2", "so y = 102 is", True),
    # each sign stands in its place: only an index and a power change places, and what stands around a large sign or over an arrow
    (r"P = \frac{TP}{TP + FP}", "so P = TP/(TP + FP) is", True), (r"P = \frac{TP + FP}{TP}", "so P = TP/(TP + FP) is", False), (r"\tau = Y_1 - Y_0", "so τ = Y1 − Y0 is", True),
    (r"\tau = Y_0 - Y_1", "so τ = Y1 − Y0 is", False), ("y = x_i^2", "so y = x2\ni is", True), ("[x - y]^2 = 0", "so [x − y]2 = 0 is", True), (r"\lim_{n \to \infty} x_n = 0", "so lim\nn→∞\nxn = 0 is", True),
    (r"x_n \xrightarrow{p} 0", "so xn p→ 0 as", True), (r"x_n \xrightarrow{d} 0", "so xn p→ 0 as", False), (r"x_n \xrightarrow[n \to \infty]{p} 0", "so xn p→\nn→∞ 0 as", True),
    # a star between two letters is a product or the end of Markdown's emphasis, no quotient
    (r"E[\psi(W; \theta_0, \eta_0)] = 0", "so *E*[*ψ*(*W*; *θ*0*, η*0)] = 0*,* is", True), (r"y = \frac{a}{b}", "so y = a*b is", False), ("y = a_2", "so y = a · 2 is", False),
    # TeX's fonts have the tall brackets under letters, and an equation's number stands at its row's end
    (r"y = E\left[x\right]", "so y = E\nh\nx\ni\nis", True), (r"a = b \\ c = d", "a = b (3)\nc = d (4)", True), (r"a = b \\ c = d", "a = b (3)\nc = e (4)", False),
    # roots, relations, quantifiers, and a bar through a sign, which TeX sets before it
    (r"y = \sqrt{x}", "so y = √x is", True), (r"y = \sqrt{x}", "so y = x is", False), ("y = x", "so y = √x is", False), (r"x \ll y", "so x ≪ y is", True), (r"x \gg y", "so x ≪ y is", False),
    (r"A \preceq B", "so A ⪰ B is", False), (r"A \subset B", "so A ⊃ B is", False), (r"\forall x: x > 0", "so ∀x : x > 0 is", True), (r"\exists x: x > 0", "so ∀x : x > 0 is", False),
    ("p = q", "so p = ¬q is", False), (r"\theta = 90", "so θ = 90° is", False), (r"x \neq y", "so x ̸= y is", True), ("x = y", "so x ̸= y is", False), (r"x \mapsto y", "so x ↦ y is", True),
    (r"A \not\subset B", "so A ⊄ B is", True), (r"a \nmid b", "so a ∤ b is", True),
    # none begins after a minus, nor after a term that belongs to it
    ("b + c", "so a − b + c is", False), ("b + c", "so a + b + c is", True), ("p(x) = a", "so log p(x) = a holds", False), (r"\psi(W) = 0", "the condition E ψ(W) = 0 holds", False),
    ("y = 2", "x = 1 y = 2", True), ("y = x", "the GAE y = x is", True)])
def test_a_formula_in_plain_characters_is_there_sign_after_sign(tex, text, there):
    assert formula_reader.printed_in(tex, *formula_reader.set_out(text)) is there


def test_a_formula_with_braces_in_braces_takes_no_time():
    wide = "x"
    for _ in range(7):
        wide = rf"\sum_{{{wide}}}^{{{wide}}}"
    signs = formula_reader.set_out("hx=" * 40_000)
    t0 = time.perf_counter()
    for tex in (wide, "{" * 1500 + "x = 1" + "}" * 1500, "x_{" * 900 + "1" + "}" * 900, "=".join(["[x"] * 500)):
        formula_reader.printed_in(tex, *signs)
    assert time.perf_counter() - t0 < 10


@pytest.mark.parametrize("piece", [r"\sum_{", r"\xrightarrow{", r"\sum_{a}^{b_{", "x_{a}^{"])
def test_what_stands_in_braces_is_looked_for_once_at_each_place(piece):
    """A page may have hundreds of formulas, and each is compared."""
    tex = piece * 9 + "x" + "}" * (piece * 9).count("{") + " = 1"
    signs = formula_reader.printed(piece + "x" + "}" * piece.count("{") + " = 2")
    t0 = time.perf_counter()
    assert not any(formula_reader.printed_in(tex, signs + str(n)) for n in range(100))
    assert time.perf_counter() - t0 < 1


@pytest.mark.parametrize("tex, page", [
    ("[" * 14 + "x = 1", "h"), (r"\{" * 14 + "x = 1", "n"), (r"\\ " * 7 + "x = 1", "1"), (r"\widehat{" * 11 + "x" + "}" * 11 + " = 1", "b"),
    ("/" * 14 + "x = 1", "/"), (r"\frac{}{}" * 14 + "x = 1", "/")])
def test_signs_that_may_be_missing_take_no_time_where_many_follow_each_other(tex, page):
    """Each doubles the ways to look: for 24 brackets in a row the bot would have stood still for good."""
    signs = formula_reader.set_out(page * 5000)
    t0 = time.perf_counter()
    assert not formula_reader.printed_in(tex, *signs)
    assert time.perf_counter() - t0 < 1


@pytest.mark.parametrize("tex, there", [
    ("\ue010x = 1", True), ("\ue013x = 1", True), ("\ue016x = 1", True), ("\ue018x = 1", True), ("⁎x = 1", True), ("‧x = 1", True), ("\ue0162\ue017x = 1", False)])
def test_a_character_that_the_check_uses_itself_is_no_sign_of_a_formula(tex, there):
    assert formula_reader.printed_in(tex, *formula_reader.set_out("so x = 1 is")) is there


@pytest.mark.parametrize("tex, there", [(r"\frac{a} = 1", True), (r"\frac{b} = 1", False), (r"\frac{\frac{a}} = 1", True), (r"a = 1 \frac", True), (r"a = \frac1", True)])
def test_a_fraction_without_its_second_part_is_no_error(tex, there):
    assert formula_reader.printed_in(tex, *formula_reader.set_out("so a = 1 is")) is there


@pytest.mark.parametrize("tex, text, whole", [
    ("E = m", "so E=mc² holds", False), ("E = m", "so E = m c² holds", False), ("E = mc^2", "so E = m c² holds", True),
    (r"(Y_1, Y_0) \perp D", "given that (Y1, Y0) ⫫ D | X, the", False), (r"(Y_1, Y_0) \perp D \mid X", "given that (Y1, Y0) ⫫ D | X, the", True),
    ("y = a", "y=ab", False), (r"y = \theta", "y=θx+b", False), (r"y = \theta", "y = θ x + b", False), (r"y = \theta", "y = θ (x - c)", False),
    ("y = x", "y=x/2", False), ("y = x", "y = x / 2", False), ("y = x", "y = x · z", False), ("y = x", "y = x * z", False), ("y = x", "y = x log z", False), ("y = x", "y = x z + 2", False),
    ("y = x", "y = x (1 - z)", False), ("y = 2", "y = 2 x", False), ("y = 0", "y = 0.5", False), ("y = x", "y=x²", False), ("y = x", "2y = x", False),
    # a condition or an argument that its bracket has too, a factor with a relation in its bracket
    ("t = E[Y]", "t = E[Y | D = 1] is", False), ("t = E[Y]", "t = E [Y ∣ D] is", False), ("t = E[f(Y)]", "t = E[f(Y) | D = 1, g(X)] is", False),
    (r"t = E[Y \mid D = 1]", "t = E[Y | D = 1] is", True), ("y = f(x)", "y = f(x, z) = 1", False), ("y = q", "y = q p(x=1) is", False),
    # what stands beside a formula and is no part of it: a word, a mark, a bracket's end, a number, the rest of a chain
    ("y = x", "we have y = x where", True), ("y = x", "if y = x, it", True), ("y = x", "(y = x) is", True), ("y = x", "y = x (2.1)", True), ("y = x", "y = x (see it)", True),
    ("y = x", "**y = x** is", True), ("y = x^*", "y = x* is", True), ("a = b", "a=b=c", True), ("b = c", "a = b = c", True), ("x = 1", "x = 1 y = 2", True), ("y = 2", "x = 1 y = 2", True),
    (r"|x| = \log|y|", "|x| = log |y| (4)", True), ("y = x", "| the rule | y = x | 5 |", True), ("y = x", "y = x\nz is", True), ("y = x", "y = x\n* one", True),
    ("y = p(z)", "y = p(z)| {z }\nELBO", True),                                    # a brace under it, in TeX's glyphs
    # after a comma the next formula, whatever spaces its left side has: but not the next entry of a list
    (r"Y = D\theta_0 + U", "Y = Dθ 0 + U, E[U | X, D] = 0, (1.1)", True), ("y = u", "y = u, θ 0 = 5", True), ("y = u", "y = u; E [g (w; h0)] = 0", True),
    ("k = 1", "k = 1, 2, 3 and", False), ("y = a", "y = a, b, c = 2", False),
    ("y = a", "y = a ÷ b", False), ("y = a", "y = a ∓ b", False), ("C = A", "C = A ∪ B", False), ("C = A", "C = A ∩ B", False), ("C = A", r"C = A \ B", False), ("B = C", "A ∪ B = C", False),
])
def test_a_formula_in_plain_characters_is_there_whole(tex, text, whole):
    assert formula_reader.printed_in(tex, *formula_reader.set_out(text)) is whole


def test_the_next_rows_glyphs_are_not_in_a_rows_picture(model):
    model.answers = ["Y = D U", "X = A B"]
    model.formulas([*_text(700, 3), *_row(645), *_row(636, "X", "AB"), *_text(605, 3)])
    first, second = (picture.convert("L") for picture in model.pictures)
    margin = 8                                                  # pixels: 3 points at the picture's scale, all but one
    assert first.crop((0, first.height - margin, first.width, first.height)).getextrema()[0] > 250
    assert second.crop((0, 0, second.width, margin)).getextrema()[0] > 250


@pytest.mark.parametrize("crop", ["0 480 600 800", "0 449 600 800", "0 0 225 800"])
def test_a_formula_not_wholly_on_the_visible_part_of_its_page_is_not_read(model, crop):
    model.answers = ["Y = D U"]
    page = [*_text(700, 3), *_row(645, x=180), *_text(615, 3), *_text(500, 3), *_row(445, "X", "AB"), *_text(415, 3)]
    assert model.formulas(page, crop=crop) == {0: ["Y=DU"]} and len(model.pictures) == 1


def test_the_time_for_one_pdf_is_limited(model, monkeypatch):
    monkeypatch.setattr(formula_reader, "_SECONDS", 0)
    page = [*_text(700, 3), *_row(645), *_text(615, 3)]
    assert formula_reader._formulas(_pdf(_text(700, 5), page), 2, lambda: model) == ({}, 0, 2)


@pytest.mark.parametrize("raw, written", [
    (r"\mathbb { E } [ m ( Z , \theta _ { 0 } ) ] = 0", r"\mathbb{E}[m(Z,\theta_{0})]=0"),
    (r"\alpha x + \log p", r"\alpha x+\log p"),
    (r"\operatorname* { m a x } _ { a } f + \operatorname { V a r } ( X )", r"\max_{a}f+\operatorname{Var}(X)"),
    (r"\mathrm { ~ s o l v e s ~ } \ x \, y", r"\mathrm{~solves~}\ x\,y"),
    (r"\begin{aligned} { \hat { \mu } } & { { } = O ( n ) } \\ \end{aligned}", r"\hat{\mu}=O(n)"),
    (r"\begin{array} { l l } { a = b } \\ \end{array}", "a=b"),
    (r"\begin{aligned} { a } & { { } = b } \\ { } & { { } = c } \\ \end{aligned}", r"\begin{aligned}{a}&{{}=b}\\{}&{{}=c}\\\end{aligned}"),
    (r"\left[ D \right| X \right]", "[D|X]"),
    (r"\left( a \right)", r"\left(a\right)"),
    (r"\; = \; \; \! \mathbb { E } \! \! \! \Bigg[ a \qquad \qquad \quad \log \! p", r"=\;\mathbb{E}\Bigg[a\qquad\log p"),
])
def test_the_models_latex_is_written_as_a_person_would(raw, written):
    assert formula_reader._tidy(raw) == written


# --- its own process ------------------------------------------------------------------------------------------------

@pytest.fixture
def no_model(monkeypatch, tmp_path):
    """A computer that has never read a formula and is offline."""
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")


def test_a_pdf_without_formulas_needs_no_model(no_model):
    assert formula_reader.read(_pdf(_text(700, 5)), 1) == {}


def test_the_first_formula_downloads_the_model(monkeypatch, no_model):
    pytest.importorskip("huggingface_hub")
    downloads = []
    monkeypatch.setattr(formula_reader, "_files", lambda: downloads.append("asked"))
    with pytest.raises(RuntimeError, match=f"exit {formula_reader._NO_MODEL}: the model is not downloaded"):
        formula_reader.read(_pdf([*_text(700, 3), *_row(645), *_text(615, 3)]), 1)
    assert downloads == ["asked"]


def test_a_slow_download_goes_on_and_the_pdfs_go_without(monkeypatch, no_model):
    begun, finish = [], threading.Event()
    monkeypatch.setattr(formula_reader, "_files", lambda: begun.append("asked") or finish.wait(60))
    monkeypatch.setattr(formula_reader, "_SECONDS", 0.02)
    monkeypatch.setattr(formula_reader, "_download", None)
    monkeypatch.setattr(formula_reader.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 0 if finish.is_set() else formula_reader._NO_MODEL, b"[{}, 0, 0]", b""))
    for _ in range(2):
        with pytest.raises(TimeoutError, match="still being downloaded"):
            formula_reader.read(b"%PDF", 1)
    assert begun == ["asked"], "one download, and the second PDF does not wait for it"
    finish.set()
    assert formula_reader.read(b"%PDF", 1) == {}


def test_a_process_that_fails_says_why(no_model):
    with pytest.raises(RuntimeError, match="exit 1: .*PdfiumError"):
        formula_reader.read(b"%PDF-1.4 not really a pdf", 1)


def test_what_the_process_found_is_passed_on(monkeypatch, no_model, caplog):
    answer = json.dumps([{"0": ["Y=DU"], "3": ["a", "b"]}, 1, 4]).encode()
    monkeypatch.setattr(formula_reader.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, answer, b""))
    with caplog.at_level(logging.INFO, "argus.engines"):
        assert formula_reader.read(b"%PDF", 9) == {0: ["Y=DU"], 3: ["a", "b"]}
    assert "over at page 4 of 9" in caplog.text and "3 formulas read, 1 dropped" in caplog.text


def test_the_real_model_reads_a_formula():
    """Only where the ``ocr`` group is installed and has read a PDF before: no test downloads a model."""
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    errors = pytest.importorskip("huggingface_hub.errors")
    try:
        formula_reader._files(local_files_only=True)
    except errors.LocalEntryNotFoundError:
        pytest.skip("the model is not downloaded")
    [tex] = formula_reader.read(_pdf([*_text(700, 3), *_row(645), *_text(615, 3)]), 1)[0]
    assert Counter(formula_reader.printed(tex)) == Counter("Y=DU")      # the stand-in font is upright, so is the reading


# --- in the fetcher -------------------------------------------------------------------------------------------------

def test_a_pdfs_formulas_follow_their_pages_text(monkeypatch):
    monkeypatch.setattr(fetchers, "OCR_AVAILABLE", True)
    monkeypatch.setattr(formula_reader, "read", lambda body, pages: {0: [r"Y=D\theta", "a=b"]})
    text = fetchers._pdf_text(_pdf(_text(700, 1), _text(600, 2)), 60_000)
    first, second = text.split(r"\[a=b\]")
    assert first.startswith(_PROSE) and r"\[Y=D\theta\]" in first
    assert second.strip() == f"{_PROSE}\n{_PROSE}"


def test_a_failing_reader_costs_no_text(monkeypatch, caplog):
    def broken(body, pages):
        raise OSError("no network to download the model")
    monkeypatch.setattr(fetchers, "OCR_AVAILABLE", True)
    monkeypatch.setattr(formula_reader, "read", broken)
    with caplog.at_level(logging.WARNING, "argus.engines"):
        assert fetchers._pdf_text(_pdf(_text(700, 1)), 60_000) == _PROSE
    assert "OSError: no network to download the model" in caplog.text


@pytest.mark.parametrize("installed, says", [(True, "formulas"), (False, 'uv pip install -e ".[ocr]"')])
def test_the_fetchers_status_says_whether_formulas_are_read(monkeypatch, installed, says):
    monkeypatch.setattr(fetchers, "OCR_AVAILABLE", installed)
    monkeypatch.setattr(fetchers, "BROWSER_AVAILABLE", False)
    assert says in next(r["detail"] for r in fetchers.status() if r["rung"] == "native")

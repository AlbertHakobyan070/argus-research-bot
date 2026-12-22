r"""Displayed formulas of a PDF (engines/formula_reader.py): found by the page's own glyphs,
read by an image-to-LaTeX model, kept only when they print what the PDF has there.
The model is a fake (the real one is a download); the PDFs are written by hand, with the names
of TeX's fonts (pypdfium2 is in the dev group)."""
import json
import logging
import subprocess
from collections import Counter

import pytest

from argus.engines import fetchers, formula_reader

pytest.importorskip("pypdfium2")

# name → base font, and the names its PDF gives to some codes ("NS": signs with names, "SY": without)
_FONTS = {"T": ("Times-Roman", ""), "MI": ("CMMI10", "15 /epsilon1 96 /lscript"), "SY": ("CMSY10", ""), "EX": ("CMEX10", ""),
          "NS": ("CMSY8", "0 /minus 20 /lessequal 24 /similar 33 /arrowright 50 /element 59 /uni21DD")}
_PROSE = "The estimator solves the moment condition below and it converges at the usual rate"


def _pdf(*pages: list[tuple]) -> bytes:
    """A PDF of pages, each a list of runs ``(font, size, x, y, text)`` and thin rules ``(x, y, width)``."""
    first = len(_FONTS) + 3                                     # the catalogue, the page tree, the fonts
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Count {len(pages)} /Kids [{' '.join(f'{first + 2 * n} 0 R' for n in range(len(pages)))}] >>"]
    objects += [f"<< /Type /Font /Subtype /Type1 /BaseFont /{name} /Encoding << /Type /Encoding /Differences [{names}] >> >>"
                for name, names in _FONTS.values()]
    fonts = " ".join(f"/{key} {k + 3} 0 R" for k, key in enumerate(_FONTS))
    for page in pages:
        ops = "\n".join(f"{x[0]} {x[1]} {x[2]} 0.5 re f" if len(x) == 3 else
                        f"BT /{x[0]} {x[1]} Tf {x[2]} {x[3]} Td ({x[4]}) Tj ET" for x in page)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << {fonts} >> >> "
                       f"/Contents {len(objects) + 2} 0 R >>")
        objects.append(f"<< /Length {len(ops)} >>\nstream\n{ops}\nendstream")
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
    """A model: its answers in the order its pictures come, and the pictures it was shown."""

    def __init__(self):
        self.answers, self.pictures = [], []

    def read(self, picture):
        self.pictures.append(picture)
        return self.answers.pop(0)

    def formulas(self, *pages: list[tuple]) -> dict[int, list[str]]:
        return formula_reader._formulas(_pdf(*pages), len(pages), lambda: self)[0]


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


@pytest.mark.parametrize("reading", ["Y = D", "Y = D U U", "Y = D V", r"Y = \mathrm { D U a n d }", r"Y = D U _ { 1 }"])
def test_a_reading_with_other_letters_than_the_page_is_dropped(model, reading):
    model.answers = [reading]
    assert model.formulas([*_text(700, 3), *_row(645), *_text(615, 3)]) == {}


@pytest.mark.parametrize("sign, reading, kept", [
    (r"\024", r"Y \leqslant D U", True), (r"\024", r"Y \geq D U", False), (r"\024", "Y D U", False),        # ≤
    (r";", r"Y \leadsto D U", True), (r";", r"Y \sim D U", False),                                          # ⇝
    (r"\000", "Y - D U", True), (r"\000", "Y + D U", False),                                                # −
    (r"\000!", r"Y \xrightarrow { } D U", True),                                # an arrow is drawn with a minus sign
])
def test_a_reading_with_another_sign_than_the_page_names_is_dropped(model, sign, reading, kept):
    def page(font):
        return [*_text(700, 3), (font, 10, 200, 645, f"Y{sign}DU"), ("T", 10, 228, 645, "= 0"), *_text(615, 3)]
    model.answers = [f"{reading} = 0"] * 2
    assert bool(model.formulas(page("NS"))) is kept
    assert model.formulas(page("SY")), "a sign without a name is not compared"


def test_a_reading_that_is_no_whole_latex_is_dropped(model):
    model.answers = [r"\frac { Y } { D = U"]
    assert model.formulas([*_text(700, 3), *_row(645), *_text(615, 3)]) == {}


def test_rows_under_each_other_are_one_formula_read_row_by_row(model):
    page = [*_text(700, 3), *_row(645, "Y", "DU"), *_row(632, "X", "AB"), *_text(600, 3)]
    model.answers = ["Y = D U", "X = A B"]
    assert model.formulas(page) == {0: [r"\begin{aligned} &Y=DU \\ &X=AB \end{aligned}"]}
    model.answers = ["Y = D U", "X = A"]                                # one row wrong: a step would be missing
    assert model.formulas(page) == {}


def test_a_formulas_number_is_no_part_of_it(model):
    model.answers = ["Y = D U"]
    page = [*_text(700, 3), *_row(645), ("T", 10, 480, 645, r"\(12\)"), *_text(615, 3)]
    assert model.formulas(page) == {0: ["Y=DU"]}
    assert model.pictures[0].size[0] < 250


def test_a_fraction_keeps_the_number_under_its_bar(model):
    model.answers = [r"Y = \frac { D U } { 2 }"]
    page = [*_text(700, 3), *_row(645, "Y", ""), ("MI", 10, 221, 652, "DU"), (219, 647.5, 18), ("T", 10, 225, 637, "2"), *_text(610, 3)]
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
    (r"a\implies b\iff c", "a=⇒b⇐⇒c"), (r"x\mapsto x+1", "x→x+1"), (r"\|x\|\cdot|y|", "∥x∥·|y|"),
])
def test_letters_and_signs_are_the_same_in_any_spelling(tex, page):
    assert formula_reader._printed(tex) == Counter(formula_reader._plain(page))


def test_the_next_rows_glyphs_are_not_in_a_rows_picture(model):
    model.answers = ["Y = D U", "X = A B"]
    model.formulas([*_text(700, 3), *_row(645), *_row(636, "X", "AB"), *_text(605, 3)])
    first, second = (picture.convert("L") for picture in model.pictures)
    margin = 8                                                  # pixels: 3 points at the picture's scale, all but one
    assert first.crop((0, first.height - margin, first.width, first.height)).getextrema()[0] > 250
    assert second.crop((0, 0, second.width, margin)).getextrema()[0] > 250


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
    with pytest.raises(RuntimeError, match=f"exit {formula_reader._NO_MODEL}"):         # it still is not there
        formula_reader.read(_pdf([*_text(700, 3), *_row(645), *_text(615, 3)]), 1)
    assert downloads == ["asked"]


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
    cached = pytest.importorskip("huggingface_hub").try_to_load_from_cache(
        formula_reader.MODEL, "encoder_model.onnx", revision=formula_reader._REVISION)
    if not isinstance(cached, str):
        pytest.skip("the model is not downloaded")
    [tex] = formula_reader.read(_pdf([*_text(700, 3), *_row(645), *_text(615, 3)]), 1)[0]
    assert formula_reader._printed(tex) == Counter("Y=DU")      # the stand-in font is upright, so is the reading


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

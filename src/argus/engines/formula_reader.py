r"""Displayed formulas of a PDF as LaTeX (the ``ocr`` install group).

A PDF holds no formulas, only glyphs at places: its text has a fraction as two numbers and
an index as one more letter. So a displayed formula is read from the page's picture:

- ``_displays`` finds it by the page's own glyphs, without a model: rows set mostly in fonts
  that hold nothing but maths, apart from the lines of the text;
- ``_Model``, an image-to-LaTeX model (``MODEL``: MIT licence, about 120 MB, downloaded for the
  first formula), reads each row's picture on the CPU;
- a reading counts only when it prints what the PDF has at that place (``_same``): the same
  letters and digits, and every sign that the PDF names. A row that still differs at the third
  look drops its whole formula, which would miss a step.

Many PDFs have no names for the glyphs of their maths fonts. A Greek letter or a sign is then
known by its code in TeX's fonts. Without even that, a letter counts as some Greek letter and
a sign is not compared. Nor is the layout (what is an index of what).

A formula inside a line of text stays as the text extraction gives it. A maths font is known
by its name (TeX's, and every "Math" one), so a publisher's own font with another name hides
its formulas, and a scanned page has no glyphs to go by.

``read`` is the one entry. It runs this file as a process of its own, so a PDF that crashes
PDFium or never ends costs its formulas and not the bot; the file imports nothing of Argus.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import statistics
import subprocess
import sys
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Container
from functools import lru_cache
from itertools import islice, permutations
from typing import Any, NamedTuple

logger = logging.getLogger("argus.engines")

MODEL = "breezedeus/pix2text-mfr-1.5"
_REVISION = "1cef9f0bdcd6a4c63df7de1311fb0894593340cc"
_SECONDS = 60                   # for one PDF, the model's loading not counted; its process is ended after five times that: a full PC needs minutes to load it
_TOKENS = 256                   # of one row: beyond that the model goes round in circles
_LONG = 120                     # signs of one row: a longer one needs more tokens than that and is not read
_GLYPHS = 20_000                # a page with more is a drawing, not a page of text
_OBJECTS = 20_000               # drawn objects looked at on one page
_RULES = 500                    # thin rules looked at on one page
_PIXELS = 2000                  # a picture's longer side at most, whatever size the PDF gives its page
_LOCK = threading.Lock()        # one PDF at a time: a model fills half the CPU
_NO_MODEL = 3                   # the process's exit code: there is a formula to read, and no model yet
_download: threading.Thread | None = None       # of the model, for the first formula

# --- the page's glyphs ----------------------------------------------------------------------------------------------

_MATHS = re.compile(r"CM(?:MI|SY|EX|BSY|MIB)|MS[AB]M|EU[FSR][MB]|rsfs|Math|MT(?:MI|SY|EX)|(?:tx|px|newtx|newpx)(?:mi|sy|ex|bmi|bsy)"
                    r"|New[PT]XMI|stmary|esint|bbold|dsrom", re.I)
_BIG = re.compile(r"(?:CM|MT|[TP]X)EX|Math-?Ext|esint", re.I)   # sums and tall brackets, under any letter
_SYMBOLS = re.compile(r"SY|MS[AB]M|stmary", re.I)               # signs under any ASCII code, but its capitals are letters
_LETTERS = re.compile(r"(?:CM|MT|[TP]X)B?MI|LMMathItalic", re.I)
_UPRIGHT = re.compile(r"CM(?:R|BX|SS|TI|SL)", re.I)             # text fonts with the capital Greek letters of formulas
_GREEK = "ΓΔΘΛΞΠΣΥΦΨΩαβγδεζηθικλμνξπρστυφχψωεθπρσφ"             # TeX's codes 0 to 39 in ``_LETTERS``, 0 to 10 in ``_UPRIGHT``
_NAMELESS = re.compile("[\0\xa1-\xb4\xb6-\xc3↵⇠-⇣⌘⌫✓◆\uf8ff]")     # what older and Mac-made PDFs have for a letter of ``_LETTERS``
# the signs of other codes, by font: ℓ and a point in the maths italic; CMSY's under TeX's codes, an older PDF's and a Mac's; MSAM's;
# those of mathpazo, which has its Greek where Adobe's Symbol font has it, in a Mac's PDF
_CODES = [(re.compile(fonts, re.I), dict(zip(codes, signs, strict=True))) for fonts, codes, signs in (
    (_LETTERS.pattern, "`:", "l."),
    ("(?:CM|MT)B?SY|LMMathSymbols", "\2\6\x10\x11\x12\x14\x15\x18\x19\x1a!'()/126?[jkr" "¡£´¸»¼½" "⇠",
     "×±≍≡⊆≤≥∼≈⊂→≃⇐⇒∝∞∈\u0338⊥∪|∥∇" "-×≡≥∼≈⊂" "∼"),
    ("MSAM", ",6>w", "≜≤≥⋍"),
    ("PazoMath(?!Black)", "abgdezhqJiklmnxpvrsVtufjcywGDQLXPSUFYWÂ•", "αβγδεζηθθικλμνξππρσστυφφχψωΓΔΘΛΞΠΣΥΦΨΩ∑∞"))]
_NAMES = frozenset("log exp max min arg argmax argmin sup inf lim limsup liminf sin cos tan tanh det dim ker var cov corr diag sign "
                   "sgn rank span prob for and all where otherwise else with subject softmax sigmoid mod gcd such that".split())
_BULLETS = "•▶►★■◦‣▪●"


class _Glyph(NamedTuple):
    """One sign, its box and its baseline in points."""
    x0: float
    y0: float
    x1: float
    y1: float
    maths: bool | None          # in a font that holds only maths; None: a fraction's bar
    ch: str = ""
    prints: str = ""            # what it counts for against ``_plain``
    base: float | None = None
    size: float = 0.0
    prose: bool = False         # a letter of a word


# the signs that are compared, and the commands that print them
_SIGNS = {"-": "", "+": "", ":": "colon vcentcolon", "=": "doteq", "<": "lt", ">": "gt", "≤": "le leq leqslant", "≥": "ge geq geqslant",
          "≲": "lesssim", "≳": "gtrsim", "∼": "sim", "≈": "approx", "≃": "simeq", "⋍": "backsimeq", "≍": "asymp", "∝": "propto", "≡": "equiv",
          "∈": "in", "⊂": "subset", "⊆": "subseteq", "∪": "cup", "∩": "cap", "\u0338": "not", "→": "to rightarrow xrightarrow mapsto",
          "⇝": "leadsto rightsquigarrow", "⇒": "Rightarrow", "⇐": "Leftarrow", "|": "mid vert lvert rvert",
          "∥": "| Vert lVert rVert parallel", "∑": "sum", "∏": "prod", "∫": "int", "∂": "partial", "∇": "nabla", "∞": "infty", "×": "times", "±": "pm", "⊥": "perp bot"}
# and the ones that count besides them where a text has a formula in plain characters: "‧" is a decimal point, "⁎" a star
# between two letters, which is a product or Markdown's emphasis, "�" a sign that the text has lost
_COUNTED = {"/": "over", "÷": "div", "·": "cdot", "⁎": "", "⊙": "odot", "⊗": "otimes", "⊕": "oplus", "∘": "circ", "√": "sqrt", "%": "%", "‧": "", "�": "",
            "≪": "ll", "≫": "gg", "≺": "prec", "≻": "succ", "⪯": "preceq", "⪰": "succeq", "⊃": "supset", "⊇": "supseteq", "⊊": "subsetneq", "∋": "ni",
            "∓": "mp", "∖": "setminus smallsetminus", "∅": "emptyset varnothing", "↔": "leftrightarrow longleftrightarrow", "⇔": "Leftrightarrow",
            "⇌": "rightleftharpoons", "↑": "uparrow", "↓": "downarrow", "∀": "forall", "∃": "exists", "¬": "neg lnot", "∧": "wedge land", "∨": "vee lor"}
_SPELLED = str.maketrans({"−": "-", "⩽": "≤", "⩾": "≥", "❀": "⇝", "‖": "∥", "∣": "|", "⟂": "⊥", "≜": "Δ=", "≅": "∼=", "≐": "=", "–": "-", "∆": "Δ", "△": "Δ", "⊺": "T", "↦": "→", "⋅": "·", "∙": "·", "°": "∘", "⁄": "/"})


def _plain(text: str, more: Container[str] = ()) -> str:
    """The letters, digits, ``_SIGNS`` and signs of ``more`` in ``text``, each in one form: 𝔼 and 𝐸 are E, ≠ is
    = and its bar, a transpose's sign is the T it is read as."""
    text = unicodedata.normalize("NFKD", text).translate(_SPELLED)
    return "".join(c for c in text if c in _SIGNS or c in more or unicodedata.category(c) in ("Lu", "Ll", "Nd"))


def _prints(ch: str, font: str) -> str:
    """What a glyph counts for: ``?`` is a Greek letter without a name, and nothing when its
    font has signs under the codes of other characters."""
    letters = _LETTERS.search(font)
    if "\0" < ch < chr(len(_GREEK) if letters else 11 if _UPRIGHT.match(font) else 0):
        return _GREEK[ord(ch)]
    if letters and _NAMELESS.match(ch):
        return "?"
    for fonts, signs in _CODES:
        if ch in signs and fonts.search(font):
            return _plain(signs[ch])
    if _BIG.search(font) and ch not in "∑∏∫" or _SYMBOLS.search(font) and ch.isascii() and not (ch.isupper() or ch == "|"):
        return ""
    return _plain(ch)


def _glyphs(page) -> list[_Glyph]:
    """Every sign of the page and every rule that has signs right above and below it."""
    import pypdfium2.raw as pdfium
    text = page.get_textpage()
    count = pdfium.FPDFText_CountChars(text)
    if count > _GLYPHS:
        return []
    box, matrix = [ctypes.c_double() for _ in range(6)], pdfium.FS_MATRIX()
    name, flags = ctypes.create_string_buffer(128), ctypes.c_int()
    out: list[_Glyph] = []
    word: list[int] = []                                        # places in ``out``
    half = ""

    def close() -> None:
        if len(word) >= 3 and "".join(out[i].ch for i in word).lower() not in _NAMES:
            for i in word:
                out[i] = out[i]._replace(prose=True)
        word.clear()

    for i in range(count):
        ch = chr(pdfium.FPDFText_GetUnicode(text, i))
        if "\ud800" <= ch <= "\udbff":                          # a letter beyond U+FFFF comes in two halves
            half = ch
            continue
        if "\udc00" <= ch <= "\udfff":
            ch = (half + ch).encode("utf-16", "surrogatepass").decode("utf-16", "replace")
        length = pdfium.FPDFText_GetFontInfo(text, i, name, len(name), ctypes.byref(flags))
        font = name.raw[:length].decode("utf-8", "replace").strip("\0").split("+")[-1] if length <= len(name) else ""
        maths = bool(_MATHS.search(font))
        prints = _prints(ch, font) if maths or _UPRIGHT.match(font) else _plain(ch)
        if (ch in _BULLETS or ch.isspace()) and not prints or pdfium.FPDFText_IsGenerated(text, i):    # φ can have a space's code, ∞ a bullet's
            close()
            continue
        x0, x1, y0, y1, x, base = box
        pdfium.FPDFText_GetCharBox(text, i, *map(ctypes.byref, (x0, x1, y0, y1)))
        pdfium.FPDFText_GetCharOrigin(text, i, *map(ctypes.byref, (x, base)))
        pdfium.FPDFText_GetMatrix(text, i, ctypes.byref(matrix))
        if ch in "([":                                          # "Bernoulli(": a function's name, no word
            word.clear()
        if maths or not ch.isalpha():
            close()
        out.append(_Glyph(x0.value, y0.value, x1.value, y1.value, maths, ch, prints, base.value,
                          pdfium.FPDFText_GetFontSize(text, i) * abs(matrix.d or matrix.c)))
        if not maths and ch.isalpha():
            word.append(len(out) - 1)
    close()

    signs, rules = list(out), []
    drawn = [pdfium.FPDF_PAGEOBJ_TEXT, pdfium.FPDF_PAGEOBJ_PATH, pdfium.FPDF_PAGEOBJ_IMAGE]
    for item in islice(page.get_objects(filter=drawn, max_depth=3, textpage=text), _OBJECTS):
        bounds, form = item.get_bounds(), item.container
        while form:                                             # an object of a form has the form's coordinates
            bounds, form = form.get_matrix().on_rect(*bounds), form.container
        x0, y0, x1, y1 = bounds
        if item.type == pdfium.FPDF_PAGEOBJ_TEXT:
            if x1 > x0 and y1 > y0 and not item.extract().strip():      # a tall bracket without a character of its own
                out.append(_Glyph(x0, y0, x1, y1, True))
        elif y1 - y0 < 2 < x1 - x0 and len(rules) < _RULES:     # a thin line, in some PDFs an image
            rules.append(bounds)
    for x0, y0, x1, y1 in rules:
        near = [g for g in signs if g.x0 < x1 and g.x1 > x0]
        above = [g for g in near if 0 < g.y0 - y0 + 1 < 1.2 * g.size]
        below = [g for g in near if 0 < y1 - g.y1 + 1 < 1.2 * g.size]
        if above and below and any(g.maths for g in above + below):
            low, high, em = max(g.y1 for g in below), min(g.y0 for g in above), max(g.size for g in above + below)
            root = any(abs(g.x1 - x0) < 1.5 and abs(g.y1 - y1) < 1.5 and g.y0 < y0 - 2 for g in out)      # the line begins at its corner
            if not root and max(high - y1, y0 - low) < 0.6 * em:            # a fraction's bar: it holds both parts together
                y0, y1 = min(y0, low), max(y1, high)
            out.append(_Glyph(x0, y0, x1, y1, None))
    return out


# --- finding the displayed formulas -----------------------------------------------------------------------------------

_COMPARE = tuple("=≤≥⩽⩾≲≳∼≈∝≡∈≠≜")                          # a formula does not begin with one of them
_RELATION = re.compile(f"[{''.join(_COMPARE)}<>→⇝⇒⇔↦←↔]")
_LABEL = re.compile(r"\((?:[A-Za-z]|[ivx]+|[A-Z]{0,4}[\d.]+[a-z]?)\)[.:]?")


class _Line(NamedTuple):
    x0: float
    x1: float
    base: float


class _Group:
    """Glyphs that belong together: a line of the text, a row of a formula."""

    def __init__(self, own: list[_Glyph]):
        self.own = own
        self.x0, self.x1 = min(g.x0 for g in own), max(g.x1 for g in own)
        self.y0, self.y1 = min(g.y0 for g in own), max(g.y1 for g in own)
        signs = [g for g in own if g.maths is not None]
        size = sorted(g.size for g in signs)[int(0.9 * len(signs))]
        self.full = [g for g in signs if g.size > 0.88 * size]          # no indices, no label under a brace
        self.text = "".join(g.prints or g.ch for g in signs)
        self.maths = sum(bool(g.maths) for g in signs)
        self.prose = sum(g.prose for g in self.full)

    def worded(self) -> bool:
        """Does it begin with a word, as a line of the text does?"""
        return next((g.prose for g in sorted(self.full, key=lambda g: g.x0) if g.prose or g.maths), False)

    def lines(self, prose: float = 0.0) -> list[_Line]:
        """Its lines, by the baselines of its full-size glyphs (a tall bracket hangs from its line)."""
        rows = defaultdict(list)
        for g in self.full:
            if g.base is not None and g.y1 - g.y0 < 1.25 * g.size:
                rows[round(g.base)].append(g)
        return [_Line(min(g.x0 for g in row), max(g.x1 for g in row), base) for base, row in rows.items()
                if len(row) > 2 and sum(g.prose for g in row) >= prose * len(row)]


def _groups(glyphs: list[_Glyph], dx: float, dy: float) -> list[_Group]:
    """The glyphs joined with their neighbours within ``dx`` beside and ``dy`` above each other."""
    up = list(range(len(glyphs)))

    def root(i: int) -> int:
        while up[i] != i:
            up[i] = i = up[up[i]]
        return i

    order = sorted(range(len(glyphs)), key=lambda i: glyphs[i].x0)
    for k, i in enumerate(order):
        a = glyphs[i]
        for j in order[k + 1:]:
            b = glyphs[j]
            if b.x0 > a.x1 + dx:
                break
            if max(a.y0, b.y0) - min(a.y1, b.y1) <= dy:
                up[root(i)] = root(j)
    out = defaultdict(list)
    for i, g in enumerate(glyphs):
        out[root(i)].append(g)
    return [_Group(own) for own in out.values() if any(g.maths is not None for g in own)]


def _rows(block: _Group) -> list[_Group]:
    """A block's rows: lines set so tight that they are one group are parted where no glyph crosses."""
    bands: list[list[_Glyph]] = []
    for g in sorted(block.own, key=lambda g: -g.y1):
        if bands and g.y1 >= min(x.y0 for x in bands[-1]):
            bands[-1].append(g)
        else:
            bands.append([g])
    size = max(g.size for g in block.full)
    rows = [list(band) for band in bands
            if sum(g.size > 0.88 * size and bool(g.prints or g.ch not in "z{|}") for g in band) > 2]      # no row: the four pieces of a brace
    if len(rows) < 2:
        return [block]
    edges = [(min(g.y0 for g in row), max(g.y1 for g in row)) for row in rows]
    for band in bands:                                          # a sum's limits, a label: with the nearer row
        if band not in rows:
            low, high = min(g.y0 for g in band), max(g.y1 for g in band)
            rows[min(range(len(edges)), key=lambda i: min(abs(edges[i][0] - high), abs(low - edges[i][1])))] += band
    return [_Group(row) for row in rows]


def _unlabelled(row: _Group, em: float) -> _Group:
    """The row without its number at the right end or its "(ii)" at the left."""
    own = sorted(row.own, key=lambda g: g.x0)
    for step in (1, -1):
        seen = own[::step]
        for k in range(3, min(len(seen), 12)):
            part = sorted(seen[:k], key=lambda g: g.x0)
            space = seen[k].x0 - part[-1].x1 if step == 1 else part[0].x0 - seen[k].x1
            if space > 0.3 * em and not any(g.maths for g in part) and _LABEL.fullmatch("".join(g.ch for g in part)):
                own = [g for g in own if g not in part]
                break
    return _Group(own)


def _displays(glyphs: list[_Glyph]) -> list[list[_Group]]:
    """The displayed formulas of a page, each as its rows. The distances are measured on PDFs of
    several publishers, in ems of the page's text and in its line spacing."""
    letters = [g for g in glyphs if g.prose]
    if len(letters) < 50 or sum(bool(g.maths) for g in glyphs) < 3:
        return []
    em = statistics.mode(round(g.size, 1) for g in letters)
    groups = _groups(glyphs, 1.1 * em, 0.45 * em)
    rows = [g for g in groups if g.maths >= 3 and g.prose <= (0.3 if g.worded() else 0.5) * len(g.full)]
    lines = [line for g in groups if g not in rows for line in g.lines(prose=0.3)]
    bits = sorted((g for g in groups if g not in rows and not g.prose), key=lambda g: g.x0)

    def gap(x0: float, x1: float, base: float) -> float:
        """From this baseline to the nearest text line's, above or below."""
        return min((d for d in (abs(o.base - base) for o in lines if o.x0 < x1 and o.x1 > x0) if d > 0.6 * em), default=float("inf"))

    pitches = [d for d in (gap(*o) for o in lines if o.x1 - o.x0 > 10 * em) if d < 2.2 * em]
    pitch = statistics.median(pitches) if pitches else 1.2 * em

    def in_text(g: _Group) -> bool:
        """Is this row a line of the text: in its line spacing, not set in from both sides?"""
        own = g.lines() or [_Line(g.x0, g.x1, g.y0)]
        beside = [o for o in lines if o.x0 < g.x1 and o.x1 > g.x0 and min(abs(o.base - mine.base) for mine in own) < 3 * pitch]
        if beside and g.x0 - min(o.x0 for o in beside) > 2.5 * em and max(o.x1 for o in beside) - g.x1 > 2.5 * em:
            return False
        return min(gap(g.x0, g.x1, o.base) for o in own) <= 1.35 * pitch

    while text := [g for g in rows if in_text(g)]:              # a line found makes its neighbour one, too
        rows = [g for g in rows if g not in text]
        lines += [line for g in text for line in g.lines()]

    # the pieces of one row, with the words between them; a text line above or below that
    # crosses the space tells it from the space between two columns
    whole: list[_Group] = []
    for g in sorted(rows, key=lambda g: g.x0):
        left = next((m for m in whole if g.x0 - m.x1 < 7 * em and min(m.y1, g.y1) - max(m.y0, g.y0) > 0.4 * min(m.y1 - m.y0, g.y1 - g.y0)
                     and any(o.x0 < m.x1 and o.x1 > g.x0 and abs(o.base - g.y0) < 6 * pitch for o in lines)), None)
        if left:
            between = [x for x in glyphs if left.x1 <= x.x0 and x.x1 <= g.x0 and max(left.y0, g.y0) < (x.y0 + x.y1) / 2 < min(left.y1, g.y1)]
            whole[whole.index(left)] = _Group(left.own + between + g.own)
        else:
            whole.append(g)
    # what stands beside a row on its line, up to a \quad away: the left side in an eqnarray; the "= 0" after
    # ∂ψ|_{η=η₀}, which is too high above the index to have been joined with it
    for g in bits:
        bases = [x.base for x in g.full if x.base is not None]
        row = next((m for m in whole if max(g.x0 - m.x1, m.x0 - g.x1) <= 1.5 * em
                    and any(x.base is not None and abs(x.base - base) < 0.1 * em for x in m.full for base in bases)), None)
        if row:
            whole[whole.index(row)] = _Group(row.own + g.own)
    whole = [_unlabelled(row, em) for block in whole for row in _rows(block)]
    whole = [row for row in whole if not _LABEL.fullmatch(row.text)]        # a number under its formula

    # rows under each other are one formula, a short last one ("= 0,") with them
    short = [g for g in groups if g not in rows and g.maths and not g.prose and len(g.full) < 12]
    formulas: list[list[_Group]] = []
    for g in sorted(whole + short, key=lambda g: -g.y1):
        above = next((f for f in formulas if min(f[-1].x1, g.x1) > max(f[-1].x0, g.x0) and -0.5 * em <= f[-1].y0 - g.y1 <= 1.2 * em), None)
        if above:
            above.append(g)
        elif g in whole:
            formulas.append([g])
    formulas = [f for f in formulas if not f[0].text.startswith(_COMPARE)
                and any(_RELATION.search(g.text) or sum(bool(x.maths) and (x.prints or x.ch).isalpha() for x in g.own) >= 6 for g in f)]
    # all that stands in a row's place: a sign can be too far from its neighbours to have been joined with them
    return [[_Group([x for x in glyphs if g.x0 <= (x.x0 + x.x1) / 2 <= g.x1 and g.y0 <= (x.y0 + x.y1) / 2 <= g.y1]) for g in f] for f in formulas]


# --- reading one row --------------------------------------------------------------------------------------------------

def _picture(page, row: _Group, glyphs: list[_Glyph], margin: float, scale: float):
    """The row alone, black on white, ``scale`` pixels a point: other glyphs in its box are painted over."""
    from PIL import ImageDraw
    left, bottom, right, top = page.get_bbox()
    x0, y0, x1, y1 = max(left, row.x0 - margin), max(bottom, row.y0 - margin), min(right, row.x1 + margin), min(top, row.y1 + margin)
    scale = min(scale, _PIXELS / max(x1 - x0, y1 - y0, 1))
    image = page.render(scale=scale, crop=(x0 - left, y0 - bottom, right - x1, top - y1)).to_pil().convert("RGB")
    draw = ImageDraw.Draw(image)
    for g in set(glyphs) - set(row.own):
        if g.x0 < x1 and g.x1 > x0 and g.y0 < y1 and g.y1 > y0:
            draw.rectangle([(g.x0 - x0) * scale - 1, (y1 - g.y1) * scale - 1,       # PDFium cuts at the next whole pixel
                            (g.x1 - x0) * scale, (y1 - g.y0) * scale], fill="white")
    return image


class _Model:
    """The image-to-LaTeX model: a picture of one row → its LaTeX, a space between any two signs."""

    def __init__(self, encoder: str, decoder: str, tokenizer: str) -> None:
        import onnxruntime
        from tokenizers import Tokenizer
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)
        self._encoder, self._decoder = (onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])
                                        for path in (encoder, decoder))
        self._tokenizer = Tokenizer.from_file(tokenizer)
        self._seen: list[int] = []

    def read(self, picture) -> str:
        """Greedy decoding. A formula repeats itself and its neighbours, so what followed the last
        signs before is guessed and checked in one step: the same LaTeX in a third of the time."""
        import numpy as np
        pixels = np.asarray(picture.resize((384, 384), 3), dtype=np.float32) / 127.5 - 1        # 3: bicubic
        hidden = self._encoder.run(None, {"pixel_values": pixels.transpose(2, 0, 1)[None]})[0]
        start, end = 1, 2
        ids = [start]
        while len(ids) < _TOKENS and ids[-1] != end:
            guess = self._guess(self._seen + ids)
            logits = self._decoder.run(None, {"input_ids": np.array([ids + guess], dtype=np.int64), "encoder_hidden_states": hidden})[0][0]
            best = logits[len(ids) - 1:].argmax(-1).tolist()
            right = next((k for k, (a, b) in enumerate(zip(guess, best)) if a != b or a == end), len(guess))
            ids += best[:right + 1]
        self._seen += ids
        return self._tokenizer.decode(ids[1:], skip_special_tokens=True)

    @staticmethod
    def _guess(ids: list[int]) -> list[int]:
        for k in (3, 2, 1):
            tail = ids[-k:]
            at = next((i for i in range(len(ids) - k - 1, -1, -1) if ids[i:i + k] == tail), None)
            if at is not None:
                return ids[at + k:at + k + 10]
        return []


# --- its LaTeX --------------------------------------------------------------------------------------------------------

_FUNCTIONS = ("arccos arcsin arctan arg cos cosh cot coth csc deg det dim exp gcd hom inf ker lg lim liminf limsup ln log max min "
              "Pr sec sin sinh sup tan tanh").split()
# what a command prints; the long arrows and some relations are drawn as two signs
_LARGE, _QUOTIENT, _HAT, _OPEN, _CLOSE, _ROW_END, _HELD, _END, _APART = "\ue010\ue011\ue012\ue013\ue014\ue015\ue016\ue017\ue018"      # marks for ``_braces``
_PRINTED = {name: name for name in _FUNCTIONS} | {name: sign for sign, names in (_SIGNS | _COUNTED).items() for name in names.split()} | {
    "iint": "∬", "iiint": "∭", "ell": "l", "Re": "R", "Im": "I", "hbar": "ħ", "intercal": "T", "triangle": "Δ", "triangleq": "Δ=", "coloneq": ":=", "coloneqq": ":=",
    "eqqcolon": "=:", "neq": "≠", "ne": "≠", "notin": "∉", "cong": "∼=", "models": "|=", "longrightarrow": "-→", "longmapsto": "-→",
    "Longrightarrow": "=⇒", "implies": "=⇒", "Longleftrightarrow": "⇐⇒", "iff": "⇐⇒", "nmid": "∤", "nsubseteq": "⊈",
    **dict.fromkeys(["frac", "cfrac", "dfrac", "tfrac"], _QUOTIENT), "widehat": _HAT, "widetilde": _HAT, "{": _OPEN, "}": _CLOSE, "\\": _ROW_END}
for _name in ("alpha beta gamma delta epsilon zeta eta theta iota kappa lamda mu nu xi pi rho sigma tau upsilon phi chi psi omega").split():
    _letter, _command = unicodedata.lookup(f"GREEK SMALL LETTER {_name}"), _name.replace("lamda", "lambda")
    _PRINTED |= {_command: _letter, f"var{_command}": _letter, _command.capitalize(): _letter.upper()}


_IN_FONT = re.compile(r"\\(?:math[a-z]+|text[a-z]*|boldsymbol|bm|operatorname\*?)\s*\{([^{}]*)\}")


def _signs(tex: str) -> str:
    """``tex`` with each command as the sign that it prints, "&" for one that prints none."""
    tex = re.sub(r"\\(?:begin|end)\{[^{}]*\}(?:\{[lcr|:]*\})?", "&", tex)
    for _ in range(3):
        tex = _IN_FONT.sub(r" \1 ", tex)
    return re.sub(r"\\([A-Za-z]+|.)", lambda m: _PRINTED.get(m[1], "&" if m[1].isalpha() else ""), tex)


# how a PDF's text has them: a large sign as the letter whose code it has in TeX's font. Every "is set to" is an "=",
# every "is independent of" one sign, and what stands over or under a sign or an arrow is its limit
_IN_TEXT = {"sum": "X", "∑": "X", "prod": "Y", "∏": "Y", "int": "Z", "∫": "Z", "||": "∥", "iint": "ZZ", "∬": "ZZ", "iiint": "ZZZ", "∭": "ZZZ",
            **dict.fromkeys(["gets", "leftarrow", "coloneqq", "triangleq", "←", "≔", "≜", ":="], "="), "⫫": "⊥"}
_SIGN_IN_TEXT = re.compile(r"\\(sum|prod|i{0,2}int|gets|leftarrow|coloneqq|triangleq)(?![A-Za-z])|[∑∏∫∬∭←≔≜⫫]|:=|(?<!\\)\|\|")
_UNDER = re.compile(r"\\(?:(?:under|over)set|stackrel)\s*+(\{(?:[^{}]++|\{[^{}]*+\})*+\})\s*+(\{(?:[^{}]++|\{[^{}]*+\})*+\})")
_ARROW = re.compile(r"\\x((?:right|left)arrow)\s*+(?:\[([^][]*)\])?")
_RELATIONS = "=<>≤≥≠≈≃≡∼∝→∈≪≫≺≻⪯⪰⊂⊆⊃⊇"
_BAR = re.compile("\u0338[ \t]*([=<>≤≥≡∼≈∈∃|⊂⊆⊃⊇])")                # TeX sets it before the sign that it crosses
_STRETCHED = re.compile("(=⇒|⟹)|(⇐[ \t]?⇒|⟺)|[-−–]→|⟶|⟼")               # and a long arrow of two signs: its length says nothing


def _short(text: str) -> str:
    return _STRETCHED.sub(lambda m: "⇒" if m[1] else "⇔" if m[2] else "→", text)


def _in_text(tex: str) -> str:
    """``tex``, or a text, with each sign as a PDF's text has it."""
    tex = _ARROW.sub(rf"{_LARGE}\\\1_{{\2}}^", _UNDER.sub(rf"{_LARGE}\2_\1", tex))
    tex = _SIGN_IN_TEXT.sub(lambda m: _LARGE * ((sign := _IN_TEXT[m[1] or m[0]])[0] in "XYZ") + sign, tex)
    return _BAR.sub("\\1\u0338", re.sub("⊥(?:[^\\S\\n]*⊥)+", "⊥", _short(_signs(tex))))


def printed(text: str, more: Container[str] = ()) -> str:
    """What ``printed_in`` compares of a document's formula or text."""
    return _plain(_in_text(_TAG.sub("", text)), more)


# where a formula may begin or end in a text: at a space, after a mark, beside a plus, a minus or a relation. Not beside
# a sign that binds, nor before a condition or a factor of the same line, if that does not begin a formula of its own
_RELATED = "=≠<>≤≥⩽⩾≈∼≃≡∝→∈≪≫≲≳≍⇔⇒⇐⊂⊆⊃⊇⫫⊥"
_BESIDE = rf"+\-−–±{_RELATED}"
_GAP = re.compile(rf"\s+|(?<=[,;:.!?])(?![\d=])|(?<=[{_BESIDE}])|(?<!:)(?=[{_BESIDE}])|\Z")
_BINDS = re.compile(r"(?<![ \t])[ \t]++(?=[×·⋅÷/^⊙⊗⊕∘°%]|[*∗∓∪∩∖][ \t])|(?<=[×·⋅÷/^⊙⊗⊕∘])[ \t]+|(?<=[ \t][*∗∓∪∩∖])[ \t]+")
_WORD = r"(?:[^\W\d_]*[a-z]{3}|(?:[Aa]n?|[Aa]s|[Aa]t|[Bb]e|[Bb]y|[Dd]o|[Ii][fnst]|[Nn]o|[Oo][fnr]|[Ss]o|[Tt]o|[Uu]s|[Ww]e)\b)"
_CALLED = "(?:log|ln|exp|max|min|sin|cos|tan|det|sup|inf|lim)(?![a-z])"
# "log p", "E x": none begins after such a term either, if that does not end one ("x = 1 y = 2")
_TERM = re.compile(rf"(?<!\w)(?:{_CALLED}|(?<![{_RELATED}])(?<![{_RELATED}][ \t])(?!{_WORD}|[A-Z]{{3}})\w+)[ \t]+")
_IN_BRACKETS = r"[(\[](?:[^()\[\]\n]|[(\[][^()\[\]\n]{0,99}+[)\]]){0,99}+[)\]]"
_FACTOR = re.compile(
    rf"(?!(?<=[,;])[ \t]+(?:{_IN_BRACKETS}|[^()\[\]\n,;{_RELATED}]){{0,60}}+[{_RELATED}])[ \t]+"    # after a comma: the next formula
    rf"(?:[|∣](?:{_IN_BRACKETS}|[^()\[\]\n]){{0,99}}+[)\]]"                                         # a condition in the same bracket
    rf"|(?:\|[ \t]*)?(?:{_CALLED}|(?!{_WORD})[^\W_]|[(\[](?!{_WORD}|[A-Z]{{3}}|[A-Z]?\.?[\d.]+[a-z]?[)\]])[^\W_])"
    rf"(?!(?:{_IN_BRACKETS}|[^\s)\]{_RELATED}])*+[ \t]*[{_RELATED}]))")
_TAG = re.compile("</?su[bp]>")
_BRACE = re.compile(r"\|\s*\{z\s*\}")                              # under a formula, in the glyphs of TeX's font
_ROW = re.compile(r"^[ \t]*\|[ \t].*[ \t]\|[ \t]*$", re.M)        # of a Markdown table: its bars are borders


_NO_ZERO = re.compile(r"(?<![\w.)\]}])\.[ \t]?(?=\d)")             # ".5" is 0.5
_POINT = re.compile(r"(?<=\d)\.(?=\d)")


def set_out(text: str) -> tuple[str, set[int], set[int]]:
    """``printed`` for a text with formulas in plain characters, its operators too, and the places in it where one may begin and end."""
    text = re.sub(r"(?<=[ \t])\*(?=[ \t])", "·", re.sub(r"(?<=\w)\*(?=\w)", "⁎", re.sub(r"([·⋅])(?: ?\1){2}", "…", text)))
    text = _short(re.sub(r"(?<=\S )\\(?= \S)", "∖", text))
    text = _BAR.sub("\\1\u0338", _ROW.sub(lambda m: m[0].replace("|", ";"), _BRACE.sub(";", _TAG.sub("", text))))
    text = _NO_ZERO.sub("0.", _BINDS.sub("", text))
    signs, starts, ends, at = "", {0}, set(), 0
    inside = {m.end() for m in _TERM.finditer(text)}
    for gap in _GAP.finditer(text):
        piece = printed(_POINT.sub("‧", text[at:gap.start()]), _COUNTED)
        if signs[-1:].isdigit() and piece[:1].isdigit():        # "1 2" is no 12
            starts |= {len(signs) + 1} if len(signs) in starts else set()
            signs += _APART
        signs, at = signs + piece, gap.end()
        if at not in inside:
            starts.add(len(signs))
        if not _FACTOR.match(text, gap.start()):
            ends.add(len(signs))
    return signs, starts, ends


_ATOM = rf"(?:{_HELD}\d+{_END}|\d+(?:‧\d+)*|[^\s{{}}_^&{_LARGE}{_QUOTIENT}{_HELD}{_END}])"
_FRACTION = re.compile(rf"{_QUOTIENT}\s*({_ATOM})\s*({_ATOM})")
_UNIT = re.compile(rf"({_LARGE}?)({_ATOM})((?:[\s&]*[_^]\s*{_ATOM})*)")
# TeX's fonts have tall brackets and wide hats under the codes of letters, and an equation's number stands at the end of its line
_BESIDES = {"[": "h", "]": "i", _OPEN: "n", _CLOSE: "o", _HAT: "bcdefg"}
_NUMBER = re.compile(r"([A-Z]?\d{1,3}(?:‧\d{1,3}){0,3})[a-z]?")
_DEEPEST, _MOST_LOOKS = 20, 2_000_000   # braces in braces, and places looked at for one formula: no real one needs more


@lru_cache(maxsize=64)
def _braces(tex: str) -> list[list[tuple[str, str, list[str]]]]:
    """What stands in each pair of braces of the formula ``tex``, the whole of it last: sign after sign, each with a mark
    before it if it is a large one, and with what stands at its corners. Nothing for one with too many braces in braces."""
    rows: list[list[tuple[str, str, list[str]]]] = []

    def hold(units: list[tuple[str, str, list[str]]]) -> str:
        rows.append(units)
        return f"{_HELD}{len(rows) - 1}{_END}"

    def row(inner: str) -> str:
        inner = _FRACTION.sub(lambda m: hold([("", m[1], []), ("", "/", []), ("", m[2], [])]), inner)
        return hold([(large, atom, re.findall(_ATOM, re.sub("[_^]", " ", corners))) for large, atom, corners in _UNIT.findall(inner)])

    tex = _in_text(_POINT.sub("‧", _NO_ZERO.sub("0.", re.sub(rf"[⁎‧{_LARGE}-{_APART}]", "", tex))))
    for _ in range(_DEEPEST):
        if tex == (tex := re.sub(r"\{([^{}]*)\}", lambda m: row(m[1]), tex)):
            row(re.sub(r"[{}]", " ", tex))
            return rows
    return []


def _after(tex: str, text: str, places: set[int], operators: bool) -> set[int]:
    """Where in ``text`` the formula ``tex`` ends if it begins at one of ``places``. It stands there sign after sign: only a
    letter's index and its power change places, and what stands around a large sign; a fraction's bar may be lost, and a
    product's sign left out. (No pattern of ``re``: that could not be stopped, and holds the interpreter.)"""
    rows, looks = _braces(tex), 0
    held: dict[tuple[str, frozenset[int]], set[int]] = {}       # where a pair of braces ends, by the places it begins at

    def past(signs: str, places: set[int]) -> set[int]:
        return {p + 1 for p in places if p < len(text) and text[p] in signs}

    def follow(atom: str, places: set[int]) -> set[int]:
        nonlocal looks
        looks += len(places) + 1
        if not places or looks > _MOST_LOOKS:
            return set()
        if atom[0] == _HELD:
            if (key := (atom, frozenset(places))) not in held:
                held[key] = along(rows[int(atom[1:-1])], places)
            return held[key]
        if atom in _BESIDES:
            return places | past(_BESIDES[atom], places)
        if atom == _ROW_END:
            return places | {end for p in places if (m := _NUMBER.match(text, p)) for end in (m.end(1), m.end())}
        sign = _plain(atom, _COUNTED if operators else ())
        if sign == "/":                                         # between two numbers there is a gap at least
            return past("/÷" + _APART, places) | {p for p in places if not text[p - 1:p + 1].isdigit()}
        return past({"·": "·⁎", "÷": "÷/"}[sign], places) if sign in ("·", "÷") else {p + len(sign) for p in places if text.startswith(sign, p)}

    def along(units: list[tuple[str, str, list[str]]], places: set[int]) -> set[int]:
        last = ""
        for large, atom, around in units:
            if operators and last and not {last, atom} & {"/", "·"}:
                places = places | past("·⁎" + _APART, places)
            orders = [around] if len(around) > 3 else permutations(around)
            there: set[int] = set()
            for order in permutations([atom, *around]) if large and len(around) <= 3 else ((atom, *order) for order in orders):
                here = follow(order[0], places)
                for corner in order[1:]:
                    here = follow(corner, here | past("⁎" + _APART, here))
                there |= here
            places, last = there, atom if atom[0] == _HELD or _plain(atom, _COUNTED) else last
        return places

    return along(rows[-1], places) if rows else set()


def printed_in(tex: str, text: str, starts: set[int] | None = None, ends: Container[int] = ()) -> bool:
    """Is the formula ``tex`` in ``text`` (``printed``, or ``set_out``: whole, with its operators), where it stands in plain
    characters? Its signs are there in its own order (``_after``), no minus before a sum, and no other term beside an equation."""
    signs = printed(tex)
    if not any(map(str.isalnum, signs)):
        return False
    related = any(c in signs for c in _RELATIONS)
    terms = "+-±" if related else "-" if any(c in signs for c in "+-±") else ""
    first = {p for p in (range(len(text)) if starts is None else starts) if not p or text[p - 1] not in terms}
    return any((starts is None or p in ends) and not (related and text[p:p + 1] in {*"+-±"})
               for p in _after(tex, text, first, starts is not None))


def _shaft(signs: list[_Glyph]) -> list[_Glyph]:
    """The minus signs that an arrow is drawn with: each touches the arrow or the next of them."""
    heads = [g for g in signs if g.prints == "→"]
    shaft: list[_Glyph] = []
    for g in sorted((g for g in signs if g.prints == "-" and heads), key=lambda g: -g.x0):
        if any(g.x0 < h.x0 < g.x1 + 0.2 * h.size and abs(g.base - h.base) < 0.1 * h.size for h in heads + shaft):
            shaft.append(g)                                     # a minus before an arrow stands 0.4 em from it
    return shaft


def _same(tex: str, row: _Group) -> bool:
    """Does ``tex`` print the row's letters and digits, a Greek one for each without a name, its
    numbers and points as they stand there, at least the signs the PDF names there, no plus, minus or
    equals sign that it does not have, and another sign only for one that has no name?"""
    shaft = _shaft(row.own)
    page = Counter("".join(g.prints or "√" * (g.ch == "√") for g in row.own if g not in shaft))
    signs = _signs(re.sub(r"\\long(?:rightarrow|mapsto)(?![A-Za-z])", r"\\to ", tex))
    read = Counter(_plain(signs, "√"))
    maybe = Counter(g.ch for g in row.own if not g.prints)      # a "+" of a font of signs; and any sign may have the code 0
    if any(read[c] > page[c] + maybe[c] + maybe["\0"] for c in "+-="):
        return False
    stream = " " + "".join(g.prints or g.ch or " " for g in row.own).replace(":", ".")  # the maths italic has the point there
    numbers = [re.sub(r"[\s^{]", "", n) for n in re.findall(r"(?:\.[\s^{]*)?\d+(?:\.\d+)*", signs)]    # ").^{3}", a footnote's, is ").3"
    if not all(re.search(rf"(?<![^\w.]\.){re.escape(n)}", stream) for n in numbers):
        return False
    nameless = page.pop("?", 0)
    unnamed = sum(not g.prints and g.ch != "√" and (g.ch in ("/", "~") or bool(g.maths) and g.ch not in (",", ".", ";", ":")) for g in row.own)
    more = read - page
    letters = {c: n for c, n in more.items() if c.isalnum()}
    return (not page - read and sum(letters.values()) == nameless and all(c in _GREEK for c in letters)
            and more.total() - sum(letters.values()) <= unnamed)


def _whole(tex: str) -> bool:
    """Does every brace that opens close?"""
    depth = 0
    for sign in re.findall(r"\\.|[{}]", tex):
        depth += (sign == "{") - (sign == "}")
        if depth < 0:
            return False
    return depth == 0


def _bare(tex: str) -> str:
    """``tex`` without braces around all of it."""
    tex = tex.strip()
    while re.fullmatch(r"\{.*\}", tex) and _whole(tex[1:-1]):
        tex = tex[1:-1].strip()
    return re.sub(r"^\{\s*\}", "", tex)


_SPACES = frozenset({r"\,", r"\:", r"\;", r"\!", r"\ ", "~", r"\quad", r"\qquad"})


def _tidy(tex: str) -> str:
    """The model's LaTeX as a person writes it: no table around one line, no space between signs,
    of its spacing commands one at a time and none that goes backwards."""
    one = re.fullmatch(r"\\begin\{(aligned|array)\}(?:\s*\{[lcr| ]*\})?(.*?)(?:\\\\\s*)?\\end\{\1\}", tex.strip())
    if one and not re.search(r"\\\\|\\begin", one[2]):
        tex = " ".join(_bare(cell) for cell in one[2].split("&"))
    out, spaced = "", True
    for sign in re.findall(r"\\[A-Za-z]+\*?|\\.|\S", tex):
        if sign in _SPACES and (spaced or sign == r"\!"):
            continue
        spaced = sign in _SPACES
        apart = sign[0].isalpha() and re.search(r"\\[A-Za-z]+$", out) or sign == "[" and out.endswith("\\\\")
        out += " " * bool(apart) + sign
    out = re.sub(rf"\\operatorname\*?\{{({'|'.join(_FUNCTIONS)})\}}(?=([A-Za-z])?)", lambda m: f"\\{m[1]}{' ' * bool(m[2])}", out)
    if len(re.findall(r"\\left(?![A-Za-z])", out)) != len(re.findall(r"\\right(?![A-Za-z])", out)):
        out = re.sub(r"\\(?:left|right)(?![A-Za-z])\.?", "", out)
    return _bare(out)


# --- one PDF ----------------------------------------------------------------------------------------------------------

def _reading(model, page, row: _Group, glyphs: list[_Glyph]) -> str:
    """The row's LaTeX, "" for none that prints the row. A wrong reading often comes right from
    another picture of the same row, so there are three: as it is, half the size, cut closer."""
    for margin, scale in ((3, 3.0), (3, 1.5), (1, 3.0)):
        tex = _tidy(model.read(_picture(page, row, glyphs, margin, scale)))
        if _whole(tex) and _same(tex, row):
            return tex
    return ""


def _formulas(body: bytes, pages: int, load: Callable[[], Any]) -> tuple[dict[int, list[str]], int, int]:
    """The formulas of the first ``pages`` pages by page (from 0), how many were dropped, and
    the page (from 1) where the time was over, or 0. ``load`` is called for the first one found."""
    import pypdfium2
    out: dict[int, list[str]] = {}
    dropped, model, start = 0, None, time.monotonic()
    pdf = pypdfium2.PdfDocument(body)
    for n in range(min(pages, len(pdf))):
        page = pdf[n]
        glyphs = [] if page.get_rotation() else _glyphs(page)
        left, bottom, right, top = page.get_bbox()              # its visible part: PDFium has the signs outside it, too
        for rows in _displays(glyphs):
            if any(sum(bool(g.ch) for g in row.own) > _LONG or row.x0 < left or row.x1 > right or row.y0 < bottom or row.y1 > top
                   for row in rows):
                dropped += 1
                continue
            if time.monotonic() - start >= _SECONDS:
                return out, dropped, n + 1
            if model is None:
                loading = time.monotonic()
                model = load()
                start += time.monotonic() - loading
            written = []
            for row in rows:
                written.append(_reading(model, page, row, glyphs))
                if not written[-1]:
                    dropped += 1
                    break
            else:
                out.setdefault(n, []).append(
                    written[0] if len(written) == 1 else r"\begin{aligned} " + r" \\ ".join(f"&{tex}" for tex in written) + r" \end{aligned}")
    return out, dropped, 0


def _files(**how: bool) -> list[str]:
    """The model's files in the Hugging Face cache; the first call downloads them."""
    from huggingface_hub import hf_hub_download
    return [hf_hub_download(MODEL, name, revision=_REVISION, **how) for name in ("encoder_model.onnx", "decoder_model.onnx", "tokenizer.json")]


def _fetch_model() -> None:
    """The model's files. A slow line may take as long as one PDF's process; then the PDFs go
    without their formulas until the download, which goes on, is done."""
    global _download
    if _download is None or not _download.is_alive():
        _download = threading.Thread(target=_files, daemon=True)
        _download.start()
        _download.join(5 * _SECONDS)
    if _download.is_alive():
        raise TimeoutError(f"{MODEL} is still being downloaded")


def _load() -> _Model:
    """The model, for the process ``read`` starts, which ends here when its files are not there."""
    from huggingface_hub.errors import LocalEntryNotFoundError
    try:
        return _Model(*_files(local_files_only=True))
    except LocalEntryNotFoundError:
        print("the model is not downloaded", file=sys.stderr)
        sys.exit(_NO_MODEL)


def read(body: bytes, pages: int) -> dict[int, list[str]]:
    """The displayed formulas of the first ``pages`` pages, by page (from 0): LaTeX without delimiters."""
    def process() -> subprocess.CompletedProcess[bytes]:
        return subprocess.run([sys.executable, "-I", __file__, str(pages)], input=body, capture_output=True, timeout=5 * _SECONDS)

    with _LOCK:
        done = process()
        if done.returncode == _NO_MODEL:
            _fetch_model()
            done = process()
    if done.returncode:
        raise RuntimeError(f"exit {done.returncode}: {(done.stderr.decode('utf-8', 'replace').strip().splitlines() or ['no message'])[-1]}")
    out, dropped, stopped = json.loads(done.stdout)
    if stopped:
        logger.warning("%s: %d s were over at page %d of %d, the formulas after it are not read", MODEL, _SECONDS, stopped, pages)
    logger.info("%s: %d formulas read, %d dropped (too long, cut off by the page's edge, or read as something else than the page has)",
                MODEL, sum(map(len, out.values())), dropped)
    return {int(n): formulas for n, formulas in out.items()}


if __name__ == "__main__":      # the process ``read`` starts: a PDF on stdin
    print(json.dumps(_formulas(sys.stdin.buffer.read(), int(sys.argv[1]), _load)))

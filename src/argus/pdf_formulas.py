"""LaTeX formulas in the PDF report, drawn as vector outlines (``mathra``: no browser, no TeX).

``Drawn`` is one formula at a text size. ``paragraph`` sets formulas in a paragraph's line,
on its baseline, and lets it wrap around them; ``Equation`` is a displayed formula on a line
of its own, its citations at the right edge. Over each lies its LaTeX as invisible text: a
search finds it and a copy takes it.

Imported by ``tools._render_pdf_reportlab`` only for a report that has formulas.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from itertools import groupby

import mathra
from reportlab.lib.colors import HexColor
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase.pdfmetrics import getAscentDescent, stringWidth
from reportlab.pdfgen.canvas import FILL_NON_ZERO, Canvas
from reportlab.platypus import Flowable, Paragraph

from .formulas import PLACEHOLDER, Formula

_SVG = "{http://www.w3.org/2000/svg}"
_TALLEST = 600                                  # points: less than a page's text column, whatever the formula
_UNKNOWN = "#c0392b"                            # the engine's red for LaTeX that it does not know
_NUMBER = re.compile(r"-?[\d.]+(?:e-?\d+)?")
# a formula with what must not part from it at the end of a line: "(" before, "th," after; a run of brackets
# counts from its first one, else a long run takes quadratic time
_IN_LINE = re.compile(rf"((?:(?<![(\[“‘\"'])[(\[“‘\"']+)?){PLACEHOLDER.pattern}([\w)\]”’\"'.,;:!?%/-]*)")


def _numbers(text: str) -> list[float]:
    return [float(n) for n in _NUMBER.findall(text)]


def _parts(group: ET.Element, turns: tuple = ()) -> Iterator[tuple[ET.Element, tuple]]:
    """The shapes in a <g>, each with the matrices of the groups it lies in: ``\\rotatebox`` has
    one, a line of a formula broken over lines has none."""
    for part in group:
        if part.tag == _SVG + "g":
            turn = part.get("transform")
            yield from _parts(part, (*turns, tuple(_numbers(turn))) if turn else turns)
        else:
            yield part, turns


class Drawn:
    """``formula`` at the text size and colour of ``style``, broken at its relations or
    scaled down where it would be wider than ``room``. ``problems``: what the engine could
    not draw as LaTeX means it. An input it refuses is a ``ValueError``."""

    def __init__(self, formula: Formula, style: ParagraphStyle, room: float):
        self.formula, self.style = formula, style
        result = mathra.render(formula.tex, display=formula.display, max_width=room / style.fontSize)
        self.problems = [w["description"] for w in result["warnings"]]
        try:
            root = ET.fromstring(result["svg"])
        except ET.ParseError as e:              # a control character in the LaTeX
            raise ValueError(f"unreadable drawing: {e}") from e
        self.left, top, width, height = _numbers(root.get("viewBox"))
        self.scale = min(style.fontSize / 1000, room / max(width, 1), _TALLEST / max(height, 1))
        self.width, self.height = max(width, 1) * self.scale, height * self.scale
        self.descent = (top + height) * self.scale
        self.before = self.after = ""           # punctuation in the line with it (``paragraph``)
        self._glyphs = {p.get("id"): p.get("d") for p in root.iter(_SVG + "path")}
        self._parts = list(_parts(root.find(_SVG + "g")))

    def outlines(self, canvas: Canvas, x: float, baseline: float) -> None:
        """The formula itself, its left edge at ``x``."""
        canvas.saveState()
        canvas.translate(x - self.left * self.scale, baseline)
        canvas.scale(self.scale, self.scale)
        for (fill, turns), parts in groupby(self._parts, lambda part: (part[0].get("fill"), part[1])):
            canvas.saveState()
            for turn in turns:
                canvas.transform(*turn)
            colour = HexColor(fill) if fill == _UNKNOWN else self.style.textColor      # a source's colour may be any text
            canvas.setFillColor(colour)
            canvas.setStrokeColor(colour)
            path = canvas.beginPath()
            for part, _ in parts:
                if part.tag == _SVG + "use":
                    self._glyph(path, part)
                elif part.tag == _SVG + "rect":                 # a rule or a frame: ``formulas`` leaves no coloured ground
                    path.rect(*(float(part.get(k)) for k in ("x", "y", "width", "height")))
                elif part.tag == _SVG + "line":                 # \cancel
                    canvas.setLineWidth(float(part.get("stroke-width")))
                    canvas.line(*(float(part.get(k)) for k in ("x1", "y1", "x2", "y2")))
                elif part.tag == _SVG + "ellipse":              # \textcircled
                    canvas.setLineWidth(float(part.get("stroke-width")))
                    cx, cy, rx, ry = (float(part.get(k)) for k in ("cx", "cy", "rx", "ry"))
                    canvas.ellipse(cx - rx, cy - ry, cx + rx, cy + ry)
            canvas.drawPath(path, stroke=0, fill=1, fillMode=FILL_NON_ZERO)
            canvas.restoreState()
        canvas.restoreState()

    def _glyph(self, path, use) -> None:
        dx, dy, sx, sy = float(use.get("x") or 0), float(use.get("y") or 0), 1.0, 1.0
        if move := use.get("transform"):                        # "translate(x y) scale(s)", of a mirrored one "scale(-s s)"
            dx, dy, *scale = _numbers(move)
            sx, sy = (scale * 2)[:2]
        x = y = 0.0
        for command, points in re.findall(r"([MLCQZ])([^MLCQZ]*)", self._glyphs[use.get("href")[1:]]):
            at = [dx + n * sx if k % 2 == 0 else dy + n * sy for k, n in enumerate(_numbers(points))]
            if command == "Q":                                  # an emoji's: written as the cubic curve it equals
                bx, by, *end = at
                at = [x + (bx - x) * 2 / 3, y + (by - y) * 2 / 3, end[0] + (bx - end[0]) * 2 / 3, end[1] + (by - end[1]) * 2 / 3, *end]
            {"M": path.moveTo, "L": path.lineTo, "C": path.curveTo, "Q": path.curveTo, "Z": path.close}[command](*at)
            x, y = at[-2:] or (x, y)

    def latex(self, text_object) -> None:
        """Its LaTeX where it stands, invisible and as wide as it is."""
        mark = "$$" if self.formula.display else "$"
        source, size = f"{mark}{self.formula.tex}{mark}", self.style.fontSize
        text_object.setTextRenderMode(3)
        text_object.setHorizScale(100 * self.width / stringWidth(source, self.style.fontName, size))
        text_object.textOut(source)
        text_object.setHorizScale(100)
        text_object.setTextRenderMode(0)

    # --- in a paragraph's line: what ReportLab takes for an inline image ---

    def place(self) -> dict:
        """What a paragraph knows of an ``<img>``: its room in the line; a tall one keeps off the lines around it."""
        around = 0.12 * self.style.fontSize if self.height > 1.25 * self.style.fontSize else 0.0
        width = self.width + sum(stringWidth(s, self.style.fontName, self.style.fontSize) for s in (self.before, self.after))
        return {"kind": "img", "image": self, "width": width, "height": self.height + 2 * around, "valign": -self.descent - around}

    def in_line(self, canvas: Canvas, text_object, x: float, bottom: float, height: float) -> None:
        """Drawn into the paragraph whose ``text_object`` stands at ``x``."""
        style = self.style
        baseline = bottom + (height - self.height) / 2 + self.descent
        text_object._setFont(style.fontName, style.fontSize)    # as Paragraph sets it: it keeps the leading
        text_object.XtraState.textColor = style.textColor
        text_object.setFillColor(style.textColor)
        text_object.textOut(self.before)
        self.outlines(canvas, x + stringWidth(self.before, style.fontName, style.fontSize), baseline)
        self.latex(text_object)
        text_object.textOut(self.after)


class FormulaCanvas(Canvas):
    """Draws a ``Drawn`` where a paragraph has an inline image."""

    def beginText(self, *args, **kwargs):
        self._text_object = super().beginText(*args, **kwargs)
        return self._text_object

    def drawImage(self, image, x, y, width=None, height=None, *args, **kwargs):
        if isinstance(image, Drawn):
            return image.in_line(self, self._text_object, x, y, height)
        return super().drawImage(image, x, y, width, height, *args, **kwargs)


class _Paragraph(Paragraph):
    """One with formulas in it, as high as its lines are when drawn. ReportLab measures lines
    with images shorter than it stacks them, and puts the first baseline one font size below
    the top whatever stands in that line: tall formulas would reach into the neighbours."""
    _lower = 0.0

    def breakLines(self, width):
        broken = super().breakLines(width)
        for line in broken.lines if broken.kind == 1 else ():   # one that starts with an image comes with the height of the last
            spans = [(word.cbDefn.valign, word.cbDefn.valign + word.cbDefn.height) if hasattr(word, "cbDefn")
                     else getAscentDescent(word.fontName, word.fontSize)[::-1] for word in line.words]
            line.descent, line.ascent = min(low for low, _ in spans), max(high for _, high in spans)
        return broken

    def wrap(self, width, height):
        width, self.height = super().wrap(width, height)
        self._lower = 0.0
        if self.blPara.kind == 1:                               # 0: the part of a split without a formula
            size, leading, lines = self.style.fontSize, self.style.leading, self.blPara.lines
            above = [max(leading * 5 / 6, line.ascent) for line in lines]       # as reportlab's _putFragLine does
            below = [max(leading / 6, -line.descent) for line in lines]
            self._lower = max(0.0, lines[0].ascent - size)
            self.height = size + self._lower + sum(above[1:]) + sum(below[:-1]) + max(below[-1], leading - size)
        return width, self.height

    def split(self, width, height):
        width = getattr(self, "width", width)                   # as wrapped: a table names its cell's, padding included
        room = height
        while parts := super().split(width, room):              # by its own measure: less room until the first part fits
            over = parts[0].wrap(width, height)[1] - height
            if over < 1e-6:
                break
            room -= max(over, 1)
        return parts

    def draw(self):
        self.canv.translate(0, -self._lower)
        super().draw()

    def minWidth(self):
        only = self.frags[0] if len(self.frags) == 1 else None
        return only.cbDefn.width if hasattr(only, "cbDefn") else super().minWidth()


def paragraph(html: str, style: ParagraphStyle, draw: Callable[[int], Drawn | str], **kwargs) -> Paragraph:
    """A paragraph of ReportLab markup with formula placeholders (``formulas.mask``).
    ``draw`` gives the formula of an index, or markup to stand for it."""
    boxes: list[Drawn] = []

    def box(m: re.Match) -> str:
        drawn = draw(int(m[2]))
        if isinstance(drawn, str):
            return m[1] + drawn + m[3]
        drawn.before, drawn.after = m[1], m[3]
        boxes.append(drawn)
        return '<ondraw name="formula"/>'       # not <img>: that opens its source, and ReportLab 5.0 refuses every address

    out = _Paragraph(_IN_LINE.sub(box, html), ParagraphStyle(style.name, parent=style, autoLeading="max"), **kwargs)
    for place, drawn in zip([f.cbDefn for f in out.frags if hasattr(f, "cbDefn")], boxes, strict=True):
        vars(place).update(drawn.place())
    return out


class Equation(Flowable):
    """A displayed formula, centred, its citations at the right edge as an equation's number."""
    _AROUND = 4
    spaceAfter = 5

    def __init__(self, drawn: Drawn, cites: str, cite_font: str, cite_colour):
        super().__init__()
        self.drawn, self.cites, self.cite_font, self.cite_colour = drawn, cites, cite_font, cite_colour

    def wrap(self, width, height):
        self.width, self.height = width, self.drawn.height + 2 * self._AROUND
        return self.width, self.height

    def draw(self):
        drawn, canvas, size = self.drawn, self.canv, self.drawn.style.fontSize
        free = self.width - stringWidth(self.cites, self.cite_font, size) - drawn.width
        x, baseline = max(0, min((self.width - drawn.width) / 2, free)), self._AROUND + drawn.descent
        drawn.outlines(canvas, x, baseline)
        source = canvas.beginText(x, baseline)
        source.setFont(drawn.style.fontName, size)
        drawn.latex(source)
        canvas.drawText(source)
        canvas.setFont(self.cite_font, size)
        canvas.setFillColor(self.cite_colour)
        canvas.drawRightString(self.width, baseline, self.cites)


__all__ = ["Drawn", "Equation", "FormulaCanvas", "paragraph"]

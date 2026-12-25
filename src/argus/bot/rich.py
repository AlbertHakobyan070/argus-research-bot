"""Report and /ask Markdown → Telegram rich-message HTML (Bot API 10.1,
``sendRichMessage``; the "Rich HTML style" and "Rich Message Limits"
sections of the Bot API docs).

python-``markdown`` as the console renders it (``webapp/render.py``) but with
raw HTML off — the text is LLM and web content, so a tag written in it ("the
``<details>`` element") shows as written; ``<br>`` alone stays a line break —
then the console's sanitiser with the rich-message allowlist: only the tags and
attribute values listed here, links only with an ``http(s):``, ``mailto:``,
``tel:`` or ``#`` target (an unsafe link keeps its text), every other tag
unwrapped (``thead``/``tbody`` included: rich tables take ``tr`` directly),
``<script>``/``<style>`` dropped with their content, all text escaped, and
each ``[n]`` outside code bold, as the PDF prints it. Formulas go as Telegram's
own ``<tg-math>`` and ``<tg-math-block>``, which its apps draw.

A message over a limit is never sent: ``report_html`` falls back to a
condensed report, then to None, as does ``answer_html``.
"""
from __future__ import annotations

import html
import re
from collections.abc import Sequence
from html.parser import HTMLParser

import markdown
from markdown.inlinepatterns import SubstituteTagInlineProcessor

from .. import diagram
from ..formulas import _BRACES, PLACEHOLDER, SIGNS, Formula, autoformat, mask, unmask
from ..graph.assemble import CITE_RE, _code_lines
from ..graph.glance import HEADING
from ..webapp.render import _DROP_CONTENT, _INVISIBLE, _NO_CITE, _VOID, _Sanitiser
from .common import _md_escape

MAX_CHARS = 32768       # of text, a formula's LaTeX included; tags and link targets are not text
MAX_BLOCKS = 500
MAX_DEPTH = 16
MAX_COLUMNS = 20

_NUM = re.compile(r"\d{1,4}")
_CELL = {"colspan": _NUM, "rowspan": _NUM, "align": re.compile("left|center|right"),
         "valign": re.compile("top|middle|bottom")}
_INLINE = frozenset({"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "mark", "sub", "sup",
                     "tg-spoiler", "a", "br", "tg-math"})
TAGS = _INLINE | frozenset({
    "h1", "h2", "h3", "h4", "h5", "h6", "p", "pre", "footer", "hr", "ul", "ol", "li", "blockquote", "cite",
    "aside", "table", "caption", "tr", "th", "td", "details", "summary", "tg-math-block"})
# tag → {attribute: the pattern its whole value must match; None: a flag, written bare}
ATTRS: dict[str, dict[str, re.Pattern | None]] = {
    "a": {"href": re.compile(r"(?:https?:|mailto:|tel:|#)\S*", re.IGNORECASE), "name": re.compile(r"[\w.-]+")},
    "ol": {"start": _NUM, "type": re.compile("[1aAiI]"), "reversed": None},
    "li": {"value": _NUM, "type": re.compile("[1aAiI]")},
    "code": {"class": re.compile(r"language-[\w+#.-]+")},      # inside <pre> only
    "table": {"bordered": None, "striped": None, "compact": None},
    "th": _CELL, "td": _CELL,
    "blockquote": {"expandable": None},
    "details": {"open": None},
}
_MD_OPTS = {"extensions": ["tables", "fenced_code", "sane_lists"],
            "extension_configs": {"tables": {"use_align_attribute": True}}}
# Raw HTML off (block and inline), but an LLM's <br> (table cells) is still a line break.
# ponytail: one shared instance, reset per conversion; fine on the event loop, one per thread if ever threaded.
_MD = markdown.Markdown(**_MD_OPTS)
_MD.preprocessors.deregister("html_block")
_MD.inlinePatterns.deregister("html")
_MD.inlinePatterns.register(SubstituteTagInlineProcessor(r"(?i)<br\s*/?>", "br"), "br", 90)
_FORMULA = re.compile(rf"{PLACEHOLDER.pattern}([.,;:]+(?=\s|$))?")       # a displayed one's full stop would stand alone
_NOT_BLOCKS = frozenset({"summary", "caption", "cite", "th", "td"})     # parts of a block (rows count, not cells)
_LINK = re.compile(r"\[(.*)\]\((\S*)\)")
_SOURCES = re.compile(r"^## Sources[ \t]*$", re.M)
_SECTION_END = re.compile(r"^(?:#{1,2} |-{3,}[ \t]*$)", re.M)    # the next h1/h2 or a rule (the footer's)
_H2 = re.compile(r"^## ", re.M)
_TLDR = re.compile(r"^## [^\n]*TL;DR", re.M)
_GLANCE = re.compile(rf"^## {HEADING}[ \t]*$", re.M)
_ITEM = re.compile(r"^[ \t]*(\d{1,4})\.[ \t]+(.+?)[ \t]*$", re.M)
_TOO_LONG = ("<p><i>The full report is too long for one message: it is in the attached "
             "report.md / report.pdf.</i></p>")

# Telegram's apps draw a formula with engines of their own (SwiftMath on an iPhone, tmath on the desktop). Over one
# command it does not know the iPhone shows the whole formula as LaTeX, and it leaves out a sign typed in Unicode;
# the desktop prints such a command in red. So a formula goes out in what both know, their tables of December 2026.
_COMMANDS = {
    "dots": r"\ldots", "dotsc": r"\ldots", "dotsb": r"\cdots", "dotsm": r"\cdots", "lvert": r"\vert", "rvert": r"\vert",
    "lVert": r"\Vert", "rVert": r"\Vert", "bm": r"\boldsymbol", "mathscr": r"\mathcal", "operatorname": r"\operatorname",
    "dbinom": r"\binom", "tbinom": r"\binom", "bigm": r"\big", "Bigm": r"\Big", "coloneqq": ":=", "sharp": r"\#",
    "vcentcolon": ":", "lesssim": r"\text{≲}", "gtrsim": r"\text{≳}", "leadsto": r"\text{⇝}", "triangleq": r"\text{≜}",
    "rightsquigarrow": r"\text{⇝}", "underbrace": r"\underline", "fbox": r"\text", ":": r"\;"} | dict.fromkeys(
        "/ tiny scriptsize footnotesize small normalsize large middle boxed mathop mathrel mathbin mathord".split(), "")
_NAME = r"\\[A-Za-z]+\*?(?:\{[A-Za-z\\, ]*\})?"
_STACKED = re.compile(rf"\\(underset|overset|stackrel)\s*({_BRACES})\s*"        # over or under one sign or operator
                      rf"(?:\{{\s*((?:{_NAME}\s*)+|[^\\{{}}\s])\s*\}}|({_NAME}|[^\\{{}}\s]))(?=\s*([\^_'])?)")


def _unstacked(m: re.Match) -> str:
    """As a script; in braces where its own script follows: no sign takes two."""
    tex = f"{(m[3] or m[4]).strip()}{'_' if m[1] == 'underset' else '^'}{m[2]}"
    return f"{{{tex}}}" if m[5] else tex


def _tex(tex: str) -> str:
    """A formula's LaTeX in the commands and signs that both of Telegram's engines draw."""
    tex = re.sub(r"\\tag\*?\{([^{}]*)\}", r"\\qquad (\1)", tex)
    tex = re.sub(r"\\\\\s*\[\s*-?[\d.]+\s*[a-z]{2}\s*\]", r"\\\\", tex)                  # a line break's own spacing
    tex = re.sub(rf"\\begin\{{array\}}\s*{_BRACES}", r"\\begin{matrix}", tex).replace(r"\end{array}", r"\end{matrix}")
    tex = tex.replace("{gathered}", "{gather}").replace("~", r"\ ")
    tex = re.sub(rf"\\xrightarrow\s*({_BRACES})", r"\\longrightarrow^\1", tex)
    tex = _STACKED.sub(_unstacked, re.sub(r"\{(\{[^{}]*\})\}", r"\1", tex))                 # "\stackrel{{p}}{{\to}}"
    tex = re.sub(r"\\([A-Za-z]+|.)(\*?)", lambda m: _COMMANDS.get(m[1], f"\\{m[1]}")      # "\alpha*": one name to an iPhone
                 + " *" * (bool(m[2]) and m[1] != "operatorname"), tex)
    return re.sub(r"(\\text[a-z]*\{[^{}]*\})|([^\x00-\x7f])",
                  lambda m: m[1] or SIGNS.get(m[2], rf"\text{{{m[2]}}}"), tex)


class _Rich(_Sanitiser):
    def __init__(self, found: Sequence[Formula] = ()) -> None:
        super().__init__()
        self.found = found

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _DROP_CONTENT:
            self.dropping += 1
            return
        if self.dropping or tag not in TAGS:
            return
        kept = []
        for name, value in attrs:
            allowed = ATTRS.get(tag, {})
            if name not in allowed:
                continue
            clean = _INVISIBLE.sub("", value or "")        # browsers ignore these inside a URL scheme
            if allowed[name] is None:
                kept.append(f" {name}")
            elif allowed[name].fullmatch(clean) and (tag != "code" or self.open[-1:] == ["pre"]):
                kept.append(f' {name}="{html.escape(clean)}"')
        if tag == "a" and not kept:               # no safe target: the link text stays, unlinked
            return
        self.out.append(f"<{tag}{''.join(kept)}>")
        if tag not in _VOID:
            self.open.append(tag)

    def handle_data(self, data: str) -> None:
        if self.dropping:
            return
        text = html.escape(data)
        if not _NO_CITE.intersection(self.open):
            text = CITE_RE.sub(r"<b>[\1]</b>", text)
        self.out.append(_FORMULA.sub(self._formula, text))

    def _formula(self, m: re.Match) -> str:
        """A displayed formula is a block, which ends the paragraph it is in; any other,
        and one in a cell or in formatted text, stays in its line."""
        n = int(m[1])
        if n >= len(self.found):                                    # the text's own private-use characters
            return m[0]
        tex = html.escape(_tex(self.found[n].tex))
        if not self.found[n].display or self.open[-1:] not in (["p"], ["li"]):
            return f"<tg-math>{tex}</tg-math>{m[2] or ''}"
        block = f"<tg-math-block>{tex}</tg-math-block>"
        return f"</p>{block}<p>" if self.open[-1] == "p" else block


class _Measure(HTMLParser):
    """Counts blocks as the Bot API does: every element but the inline ones
    and a block's parts (``_NOT_BLOCKS``), plus the implicit paragraph that
    holds a list item's text (every ``li`` counts 2) and the text of a
    blockquote or details of its own, or after a formula block; nesting over
    all elements; a row's columns with their colspans."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chars = self.blocks = self.deepest = self.columns = self.row = 0
        self.open: list[list] = []          # [tag, its own text's paragraph still uncounted]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _INLINE:
            self._own_text()
        else:
            self.blocks += (tag not in _NOT_BLOCKS) + (tag == "li")
        if tag == "tr":
            self.row = 0
        elif tag in ("td", "th"):
            self.row += int(dict(attrs).get("colspan") or 1)
            self.columns = max(self.columns, self.row)
        if tag not in _VOID:
            self.open.append([tag, tag in ("blockquote", "details")])
            self.deepest = max(self.deepest, len(self.open))

    def handle_endtag(self, tag: str) -> None:
        if tag not in _VOID:
            self.open.pop()
        if tag == "tg-math-block" and self.open:
            self.open[-1][1] = True

    def handle_data(self, data: str) -> None:
        self.chars += len(data)
        if data.strip():
            self._own_text()

    def _own_text(self) -> None:
        """Text or an inline element straight inside a blockquote or details:
        its implicit paragraph, counted once."""
        if self.open and self.open[-1][1]:
            self.blocks += 1
            self.open[-1][1] = False


def fits(doc: str) -> bool:
    """``doc`` within every rich-message limit."""
    m = _Measure()
    m.feed(doc)
    m.close()
    return (m.chars <= MAX_CHARS and m.blocks <= MAX_BLOCKS and m.deepest <= MAX_DEPTH
            and m.columns <= MAX_COLUMNS)


_DRAWN = re.compile(r'<pre><code class="language-mermaid">(.+?)</code></pre>', re.S)
_ELSEWHERE = "<p><em>It is drawn in the console, and in report.pdf if there is one.</em></p>"        # no message can hold a drawing


def md_to_rich_html(md: str) -> str:
    masked, found = mask(autoformat(md))
    parser = _Rich(found)
    parser.feed(_DRAWN.sub(lambda m: _ELSEWHERE if diagram.parse(html.unescape(m[1])) else m[0], _MD.reset().convert(masked)))
    return re.sub(r"<p>\s*</p>", "", parser.result()).strip()       # what a formula block left of its paragraph


def _source(text: str) -> str:
    """One source line: ``[title](url)`` as a link, else the line as is. The
    title is a page's own and always text (MDN's read ``<style>: …``); the
    sanitiser checks the href (unsafe: the title unlinked) and bolds ``[n]``."""
    title, url = m.groups() if (m := _LINK.fullmatch(text)) else (text, "")
    title, found = mask(autoformat(title))
    parser = _Rich(found)
    parser.feed(f'<a href="{html.escape(url)}">{html.escape(title)}</a>')
    return parser.result()


def _folded(section: str) -> str:
    """A ``## Sources`` body (``n. [title](url)`` lines) as a collapsed
    list keeping each source's own number; "" with no item."""
    items = _ITEM.findall(section)
    if not items:
        return ""
    lis = "".join(f'<li value="{n}">{_source(text)}</li>' for n, text in items)
    return f"<details><summary>Sources ({len(items)})</summary><ol>{lis}</ol></details>"


def _headed(md: str) -> str:
    """``md`` with its code blanked, letter for letter: to look for headings in, "## Sources" in a sample is none."""
    lines = md.split("\n")
    return "\n".join(" " * len(ln) if code else ln for ln, code in zip(lines, _code_lines(lines)))


def _section(md: str, heading: re.Pattern) -> str:
    """The section under ``heading``, with it; "" without one."""
    seen = _headed(md)
    if not (m := heading.search(seen)):
        return ""
    end = _H2.search(seen, m.end())
    return md[m.start():end.start() if end else len(md)]


def report_html(md_text: str) -> str | None:
    """report.md as one rich message, its Sources folded; over a limit, the
    title block, the TL;DR, "At a glance" where it fits too, a pointer to the
    attached files and the folded Sources; None when even that breaks a limit."""
    before, folded, after = md_text, "", ""
    seen = _headed(md_text)
    if m := _SOURCES.search(seen):
        end = _SECTION_END.search(seen, m.end())
        stop = end.start() if end else len(md_text)
        before, folded, after = md_text[:m.start()], _folded(md_text[m.end():stop]), md_text[stop:]
    full = md_to_rich_html(before) + folded + md_to_rich_html(after)
    if fits(full):
        return full
    head = _H2.search(seen, 0, len(before))
    parts = [before[:head.start()] if head else before, _section(before, _TLDR), _section(before, _GLANCE)]
    for some in (parts, parts[:2]):
        short = md_to_rich_html("\n\n".join(some)) + _TOO_LONG + folded
        if fits(short):
            return short
    return None


def answer_html(md: str) -> str | None:
    """A /ask answer as a rich message; None when empty or over a limit."""
    doc = md_to_rich_html(md)
    return doc if doc and fits(doc) else None


def answer_md(md: str) -> str:
    """The Markdown message an answer falls back to: its formulas as LaTeX, whose
    ``_`` and ``*`` format nothing."""
    masked, found = mask(autoformat(md))
    return unmask(masked, found, lambda f: _md_escape(f.raw))


def plain_md(text: str) -> str:
    """A page's title as an answer's Markdown: nothing in it formats, its formulas
    stay formulas."""
    masked, found = mask(autoformat(text))
    return unmask(_md_escape(masked), found)

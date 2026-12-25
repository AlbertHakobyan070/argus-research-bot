"""Report markdown → HTML for the console (v4 spec §2.7, Review Focus 4).

Formulas are taken out first (``formulas.mask``), and put back at the end as
``<span class="tex">`` elements that hold their LaTeX, escaped: the page's
KaTeX draws them (``static/views/common.js``). In between,
python-``markdown`` (``tables``, ``fenced_code``, ``sane_lists``) → a stdlib
allowlist sanitiser → every ``[n]`` in a text node outside code wrapped as
``<span class="cite" data-n="n">``. The report is fetched web content, so
the sanitiser keeps only the tags and attributes listed here, links only
with an ``http(s):``, ``mailto:`` or ``#`` target, drops ``<script>`` and
``<style>`` with their content, and escapes all text. The page CSP (no
inline script) is the backstop."""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

import markdown

from .. import diagram
from ..formulas import Formula, autoformat, mask, unmask
from ..graph.assemble import CITE_RE

ALLOWED_TAGS = frozenset({
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "code",
    "em", "strong", "b", "i", "del", "sup", "sub", "a", "table", "thead", "tbody", "tr", "th", "td", "span"})
ALLOWED_ATTRS: dict[str, frozenset[str]] = {"a": frozenset({"href", "title"}), "ol": frozenset({"start"})}
_VOID = frozenset({"br", "hr"})
_DROP_CONTENT = frozenset({"script", "style"})
_NO_CITE = frozenset({"code", "pre"})
_SAFE_HREF = re.compile(r"(?:https?:|mailto:|#)", re.IGNORECASE)
_INVISIBLE = re.compile(r"[\x00-\x20\x7f]+")      # browsers ignore these inside a URL scheme
_CITE = '<span class="cite" data-n="{0}">[{0}]</span>'
REMOVED_MARKER = "<p>[content removed by the sanitiser]</p>"
# no line break between them; a run of brackets counts from its first one, else a long run takes quadratic time
_BESIDE = re.compile(r'((?:(?<![(\[“‘])[(\[“‘]+)?)<span class="tex">[^<]*</span>([,.;:!?)\]’”]*)')
_EQUATION = re.compile(r'<p>(<span class="tex tex-d">[^<]*</span>)\s*((?:<span class="cite"[^<]*</span>\s*)*)</p>')


class _Sanitiser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.open: list[str] = []
        self.dropping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _DROP_CONTENT:
            self.dropping += 1
            return
        if self.dropping or tag not in ALLOWED_TAGS:
            return
        kept = []
        for name, value in attrs:
            if value is None or name not in ALLOWED_ATTRS.get(tag, ()):
                continue
            if name == "href" and not _SAFE_HREF.match(_INVISIBLE.sub("", value)):
                continue
            kept.append(f' {name}="{html.escape(value)}"')
        if tag == "a":
            kept.append(' rel="noopener noreferrer"')
        self.out.append(f"<{tag}{''.join(kept)}>")
        if tag not in _VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _DROP_CONTENT:
            self.dropping = max(self.dropping - 1, 0)
            return
        if self.dropping or tag not in self.open:
            return
        while self.open:                          # close what it left open: the output stays well-formed
            closed = self.open.pop()
            self.out.append(f"</{closed}>")
            if closed == tag:
                return

    def handle_data(self, data: str) -> None:
        if self.dropping:
            return
        text = html.escape(data, quote=False)
        if not _NO_CITE.intersection(self.open):
            text = CITE_RE.sub(lambda m: _CITE.format(m.group(1)), text)
        self.out.append(text)

    def result(self) -> str:
        """The output, its open tags closed. A ``<script>``/``<style>`` never
        closed dropped everything after it: a visible marker says so (the
        dropped text itself is never emitted)."""
        self.close()
        out = "".join(self.out) + "".join(f"</{t}>" for t in reversed(self.open))
        return out + REMOVED_MARKER if self.dropping else out


def sanitise(fragment: str) -> str:
    """``fragment`` with only the allowlisted tags and attributes, and its
    ``[n]`` citations wrapped outside code."""
    parser = _Sanitiser()
    parser.feed(fragment)
    return parser.result()


def _put(out: str, found: list[Formula]) -> str:
    """HTML with its formulas back, each an element that holds its LaTeX, escaped, and after it the citations
    written in it; inside a tag, as the text has it."""
    out = re.sub("<[^<>]*>", lambda tag: unmask(tag[0], found, lambda f: html.escape(f.raw)), out)
    out = unmask(out, found, lambda f: f'<span class="tex{" tex-d" if f.display else ""}">{html.escape(f.tex)}</span>'
                 + f" {f.cites}" * bool(f.cites))
    return _BESIDE.sub(lambda m: f'<span class="tex-nb">{m[0]}</span>' if m[1] or m[2] else m[0], out)


def _drawn(block: re.Match) -> str:
    ours = diagram.parse(html.unescape(block[1]))
    return diagram.svg(*ours) if ours else block[0]


def render_report(md_text: str) -> str:
    masked, found = mask(autoformat(md_text))
    out = sanitise(markdown.markdown(masked, extensions=["tables", "fenced_code", "sane_lists"]))
    out = _EQUATION.sub(r'<p class="eq">\1<span>\2</span></p>', _put(out, found))
    return re.sub(r"<pre><code>(flowchart .*?)</code></pre>", _drawn, out, flags=re.S)


def with_formulas(text: str) -> str | None:
    """A page's own words as HTML, their formulas marked as in a report; None without a formula."""
    masked, found = mask(text)
    return _put(html.escape(masked, quote=False), found) if found else None

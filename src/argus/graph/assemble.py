"""Report assembly (v4 spec §2.8): TL;DR → At a glance → sections → Analysis → appendices → Sources.

``assemble_draft`` lays the report out (lecture passes
``tldr_heading="Executive TL;DR"``); the flat lengths (``tldr``/``short``, or a
brief with one sub-question) put their single body under ``## Findings`` — the
flat writer emits no headings of its own (WP-C). The TL;DR is never written by
an LLM: report_builder builds it after the cuts and passes it in.
``normalize_cite_markers`` rewrites the citation forms models emit (CJK
brackets, lists, ranges, footnotes, ``[Source n]``) to ``[n][m]…`` and never
touches code, links or URLs; compose applies it to every writer reply before
extraction and assembly, and removes the reply's footnote definitions
(``strip_footnote_definitions``). ``prose_text`` is the text the normaliser
reads (the bench counts raw markers there). ``ANALYSIS_SECTION`` names the
analysis: its heading and its findings' section.
"""
from __future__ import annotations

import re
from itertools import zip_longest

from .glance import HEADING
from .samples import HEADING as CODE_HEADING

CITE_RE = re.compile(r"\[(\d{1,3})\]")
ANALYSIS_SECTION = "Analysis"
_WRAPPER = re.compile(r"```(?:markdown|md|json)?\s*", re.IGNORECASE)        # a reply's leading fence line


def strip_fences(text: str) -> str:
    """``text`` stripped and, when its first line is a fence of three
    backticks (bare, or with ``markdown``, ``md`` or ``json``, in any case),
    without that line and its matching closing fence line — the first bare
    backtick fence outside every block opened inside it — the text after that
    fence kept as written. Never closed, the line goes alone: it would make code
    of the rest of the report (a ``json`` one stays: no report body follows it)."""
    t = (text or "").strip()
    lines = t.split("\n")
    if _WRAPPER.fullmatch(lines[0]):
        for k in range(1, len(lines)):
            m = _FENCE.fullmatch(lines[k])
            # a blank line after lines[1:k] is code only inside a block opened there and still open
            if m and m.group(1)[0] == "`" and not m.group(2).strip() and not _code_lines([*lines[1:k], ""])[-1]:
                return "\n".join([*lines[1:k], *lines[k + 1:]]).strip()
        if "json" not in lines[0].lower():
            return "\n".join(lines[1:]).strip()
    return t


_HEADING_PREFIX_RE = re.compile(r"^#{1,6}\s*")
_EMPHASIS_MARKER_RE = re.compile(r"^\*{1,2}|\*{1,2}$")


def _normalize_heading_text(s: str) -> str:
    """Normalize a heading candidate for duplicate comparison: strip
    markdown heading markers and bold/italic markers, then casefold."""
    s = _HEADING_PREFIX_RE.sub("", s.strip())
    s = _EMPHASIS_MARKER_RE.sub("", s.strip())
    return s.strip().rstrip(":.-").casefold()


def strip_duplicate_heading(md: str, title: str) -> str:
    """Drop a leading line that just repeats the section title.

    Section writers are told not to repeat the heading (the assembler
    renders it separately), but weaker proxy-routed models often
    disregard that instruction and open the section with
    ``## <title>`` or ``**<title>**`` anyway — producing a visibly
    duplicated heading in the rendered report. This is a structural
    guard rather than relying on prompt compliance: it removes at most
    ONE leading line, and only when it is a near-exact echo of the
    title, so a section that legitimately opens with a sentence
    sharing a few words with the title is left untouched.
    """
    if not title:
        return md
    lines = md.splitlines()
    if not lines:
        return md
    target = _normalize_heading_text(title)
    if not target or _normalize_heading_text(lines[0]) != target:
        return md
    rest = lines[1:]
    while rest and not rest[0].strip():
        rest.pop(0)
    return "\n".join(rest)


def build_sources_block(body: str, fetched: list[dict]) -> str:
    """## Sources listing every source id cited in the body, id order."""
    cited = sorted({int(m) for m in CITE_RE.findall(body)})
    by_id: dict[int, dict] = {i + 1: f for i, f in enumerate(fetched)}
    lines = ["", "## Sources", ""]
    for i in cited:
        f = by_id.get(i)
        if not f:
            continue
        title = (f.get("title") or "").strip() or f.get("url", "")
        lines.append(f"{i}. [{title[:90]}]({f.get('url')})")
    if len(lines) == 3:
        return ""
    return "\n".join(lines) + "\n"


_N = r"\d{1,3}(?!\d)"
_ITEM = _N + r"(?:\s*[-–—]\s*" + _N + r")?"                                  # 3, or a range 1-3
_SEP = r"\s*[,，;；、]\s*"
_GROUP = _ITEM + r"(?:" + _SEP + _ITEM + r")*"
_CJK = re.compile(r"[【［〔]\s*(" + _GROUP + r")[^】］〕\n]*[】］〕]")       # 【4】 ［3］ 〔5〕 【2†L1-L4】 【1-3】
_FOOTNOTE = re.compile(r"\[\^(" + _N + r")\]")                             # [^2]
_SOURCE = re.compile(r"\[\s*sources?\s*:?\s*(" + _GROUP + r")\s*\]", re.I)  # [Source 3] [Source: 3] [Sources 3, 4]
_BRACKET = re.compile(r"\[\s*(" + _ITEM + _SEP + _GROUP + r"|" + _N + r"\s*[-–—]\s*" + _N + r")\s*\]")
_RANGE_MAX = 20     # a wider "range" is not a citation (a span of years, a version range)
# Never prose: a code span (any backtick run), a link or image destination, a bare URL,
# a footnote definition line.
_KEEP = re.compile(r"(?<!`)(`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)\1(?!`)|\]\([^)\n]*\)|https?://\S+"
                   r"|^ {0,3}\[\^\d{1,3}\]:[^\n]*", re.S | re.M)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_LIST_ITEM = re.compile(r"\s*(?:[-*+]|\d{1,9}[.)])(?:\s|$)")


def _ids(m: re.Match) -> str:
    """The match's ids as ``[n][m]…``; the match as written when an id is 0 or
    a range is reversed or wider than ``_RANGE_MAX``."""
    ids: list[int] = []
    for item in re.split(_SEP, m.group(1)):
        ends = [int(x) for x in re.split(r"\s*[-–—]\s*", item)]
        lo, hi = ends[0], ends[-1]
        if not 0 < lo <= hi < lo + _RANGE_MAX:
            return m.group(0)
        ids.extend(range(lo, hi + 1))
    return "".join(f"[{i}]" for i in ids)


def _kept_spans(text: str):
    last = 0
    for m in _KEEP.finditer(text):
        yield text[last:m.start()], True
        yield m.group(0), False
        last = m.end()
    yield text[last:], True


def _pieces(md: str):
    """``md`` as ``(text, is_prose)`` pieces, in order: code lines and the
    ``_KEEP`` spans are not prose."""
    lines = md.splitlines(keepends=True)
    prose: list[str] = []
    for line, is_code in zip(lines, _code_lines(lines)):
        if is_code:
            yield from _kept_spans("".join(prose))
            yield line, False
            prose = []
        else:
            prose.append(line)
    yield from _kept_spans("".join(prose))


def _normalize_markers(text: str) -> str:
    for pattern in (_FOOTNOTE, _SOURCE, _CJK, _BRACKET):
        text = pattern.sub(_ids, text)
    return text


def _code_lines(lines: list[str]) -> list[bool]:
    """Which lines are code: a fence (``` or ~~~, to its closing fence or the
    end), or an indented block after a blank line that is not a list's
    continuation (CommonMark, simplified)."""
    code = [False] * len(lines)
    fence: tuple[str, int] | None = None
    indented = False
    before = ""                                 # the last non-blank prose line
    for k, line in enumerate(lines):
        bare = line.rstrip("\r\n")
        if fence:
            code[k] = True
            m = _FENCE.fullmatch(bare)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip():
                fence, before = None, bare
            continue
        m = _FENCE.fullmatch(bare)
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence, code[k] = (m.group(1)[0], len(m.group(1))), True
            continue
        if not bare.strip():
            continue
        if re.match(r"(?: {4}|\t)", bare) and (indented or (k == 0 or not lines[k - 1].strip())
                                                and not _LIST_ITEM.match(before) and not before[:1].isspace()):
            code[k] = indented = True
            continue
        indented, before = False, bare
    return code


def normalize_cite_markers(md: str) -> str:
    """``【n】``, ``［n］``, ``〔n〕``, ``【n†…】``, ``[n, m]`` / ``[n; m]``, ranges
    ``[1-3]`` / ``[1–3]`` (at most 20 wide, in a list or CJK brackets too),
    ``[^n]`` and ``[Source n]`` / ``[Source: n]`` → ``[n][m]…`` (spec §2.8).
    Never touched: code (fences, an unterminated one included, indented
    blocks, spans), link and image destinations and their bracketed text, bare
    URLs, footnote definitions, and an id list holding a 0; ``[n]`` already is
    the form."""
    return "".join(_normalize_markers(text) if prose else text for text, prose in _pieces(md))


def prose_text(md: str) -> str:
    """``md`` with each piece ``normalize_cite_markers`` never touches (code,
    link and image destinations, bare URLs, footnote definitions) replaced by
    a space: where a citation marker can stand (bench.metrics counts there)."""
    return "".join(text if prose else " " for text, prose in _pieces(md))


_DEFINITION = re.compile(r" {0,3}\[\^(\d{1,3})\]:.*")


def strip_footnote_definitions(md: str) -> tuple[str, list[int]]:
    """``md`` without its footnote-definition lines (``[^n]: …``, outside
    code, with the indented continuation lines right below) and their ids in
    order — spec B1: compose removes them from writer output (a ``cite:``
    line each); the references became ``[n]``."""
    lines = md.splitlines(keepends=True)
    out, ids = [], []
    inside = False                              # below a definition: its indented continuation lines go too
    for line, is_code in zip(lines, _code_lines(lines)):
        m = None if is_code else _DEFINITION.fullmatch(line.rstrip("\r\n"))
        if m:
            ids.append(int(m.group(1)))
            inside = True
        elif inside and not is_code and line[:1] in (" ", "\t") and line.strip():
            continue
        else:
            inside = False
            out.append(line)
    return "".join(out), ids


_ROW_ENDS = re.compile(r"^\s*\||(?<!\\)\|\s*$")
_DELIMITER_ROW = re.compile(r"\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*")


def _row(line: str) -> list[str]:
    cells = re.split(r"(?<!\\)\|", _ROW_ENDS.sub("", line))
    return [" ".join(c.replace("\\|", "|").split()) for c in cells]


def tables_as_lists(md: str) -> str:
    """Each markdown table outside code as a list, one item per row: "- **first cell**: Head:
    cell; …", empty cells left out. A row is no sentence: the judge could reject what it says
    and nothing could cut it (``quarantine.sentences``); an item can be cut. The report's own
    table is drawn from checked entries (``glance.py``). What the first head cites, every row does."""
    lines = md.split("\n")
    code = _code_lines(lines)
    out: list[str] = []
    k = 0
    while k < len(lines):
        head = lines[k]
        if (code[k] or "|" not in head or k + 1 >= len(lines) or "|" not in lines[k + 1] or code[k + 1]
                or not _DELIMITER_ROW.fullmatch(lines[k + 1])):
            out.append(head)
            k += 1
            continue
        heads, items, k = _row(head), [], k + 2
        sources = [m.group(0) for m in CITE_RE.finditer(heads[0])]
        while k < len(lines) and not code[k] and lines[k].strip() and "|" in lines[k]:
            label, *cells = _row(lines[k])
            said = "; ".join(f"{h}: {c}" if h else c for h, c in zip_longest(heads[1:], cells, fillvalue="") if c not in ("", "-", "–", "—"))
            label = label.strip("*_ ")
            item = "- " + ": ".join(x for x in (label and f"**{label}**", said) if x)
            unsaid = "".join(s for s in sources if s not in item)
            items.append(f"{item} {unsaid}" if unsaid else item)
            k += 1
        if out and out[-1].strip():
            out.append("")
        out += items
        if k < len(lines) and lines[k].strip():
            out.append("")
    return "\n".join(out)


# What only a drawing made of characters has: a box's edge or corner, an arrow from box to box that no sentence is around …
_EDGE = re.compile(r"\+[-=]{3,}|[-=]{3,}\+|[┌┐└┘├┤┬┴┼╭╮╰╯╔╗╚╝╠╣╦╩╬]")
_TO_BOX = re.compile(r"[\])]\s*[-=]{2,}>\s*[\[(]")
# … and a line of nothing but the strokes and arrowheads between the boxes.
_STROKES = re.compile(r"(?=.*[|v^│↑↓▲▼])[\s|/\\v^<>+=.\-─│←-↓▲▼◀▶]+", re.I)
# The listing of a folder, as "tree" prints it, has strokes of its own, but no box and no arrow but a link's.
_BRANCH = re.compile(r"^[\s│|]*(?:[├└╰][─-]{1,3}|[|`]-{2,3}) ?(?=[^\s─-])")
_LINK = re.compile(r" -> (?=\S*[./])\S+(?=\s*(?:#.*)?$)")                                    # "current -> releases/v1"
_ARROW = re.compile(r"[-─=][>►▶]|[→←↔⇒]")
_SENTENCE = re.compile(r"[.!?:](?:\s*\[\d{1,3}\])*\s*$")                                   # how a line of prose ends
_DRAWS = re.compile(r"\s*(?:mermaid|dot|graphviz|plantuml|puml|ascii)", re.I)        # a fence that says so itself


def strip_drawings(md: str) -> str:
    """``md`` without the drawings a writer made in it, of characters or in a diagram language: no claim
    stands behind their arrows, the judge reads sentences only, and outside a fence they are a heap of signs
    on the page. The report's own diagram is drawn from checked entries (``glance.py``)."""
    lines, out, k = md.split("\n"), [], 0
    while k < len(lines):
        if not lines[k].strip():
            out.append(lines[k])
            k += 1
            continue
        fence = _FENCE.fullmatch(lines[k])
        if fence:
            end = next((j + 1 for j in range(k + 1, len(lines)) if (m := _FENCE.fullmatch(lines[j]))
                        and m[1].startswith(fence[1]) and not m[2].strip()), len(lines))
        else:
            end = next((j for j in range(k + 1, len(lines)) if not lines[j].strip() or _FENCE.fullmatch(lines[j])), len(lines))
        block = lines[k:end]
        k = end
        marks = [i for i, line in enumerate(block) if _EDGE.search(line) or _STROKES.fullmatch(line)
                 or _TO_BOX.search(line) and not _SENTENCE.search(line)]
        if any(map(_BRANCH.match, block)) and not any(_EDGE.search(_BRANCH.sub("", line)) or _ARROW.search(_LINK.sub("", line)) for line in block):
            marks = []
        table = sum(bool(_DELIMITER_ROW.fullmatch(line)) for line in block) == 1
        if fence:
            left = [] if _DRAWS.match(fence[2]) or len(marks) > 1 else block
        elif not marks or table or len(marks) == 1 < len(block):
            left = block
        else:
            top, end = marks[0], marks[-1] + 1
            if top and _STROKES.fullmatch(block[top]) and not _SENTENCE.search(block[top - 1]):        # strokes lead to
                top -= 1                                                                               # a box without an edge
            if end < len(block) and _STROKES.fullmatch(block[end - 1]) and not _SENTENCE.search(block[end]):
                end += 1
            left = block[:top] + block[end:]
        out += left
        while not left and k < len(lines) and not lines[k].strip():        # one gap less than there were blocks
            k += 1
    return "\n".join(out)


def assemble_draft(*, tldr: str | None, sections: list[dict], analysis_md: str | None,
                   appendices: list[str] | None = None, fetched: list[dict], flat: bool,
                   tldr_heading: str = "TL;DR", glance: str = "", code: str = "") -> str:
    """``## <tldr_heading>`` → ``## At a glance`` (``glance``, drawn by
    ``glance.py``) → sections (flat: ``## Findings`` + body) →
    ``## Code samples`` (``code``, by ``samples.py``) → ``## Analysis`` →
    appendices → ``## Sources``.

    Each appendix is a markdown block with its own heading. Blank ``tldr``,
    ``glance``, ``code``, ``analysis_md`` and appendices are omitted; Sources
    lists the ids cited anywhere above it, appendices included.
    """
    if flat:
        body = "## Findings\n\n" + "\n\n".join(s["md"] for s in sections)
    else:
        body = "\n\n".join(f"## {s['title']}\n\n{s['md']}" for s in sections)
    if glance:
        body = f"## {HEADING}\n\n{glance}\n\n{body}"
    if code:
        body = f"{body}\n\n## {CODE_HEADING}\n\n{code}"
    if tldr and tldr.strip():
        body = f"## {tldr_heading}\n\n{tldr.strip()}\n\n{body}"
    if analysis_md and analysis_md.strip():
        body = f"{body}\n\n## {ANALYSIS_SECTION}\n\n{analysis_md.strip()}"
    for appendix in appendices or []:
        if appendix.strip():
            body = f"{body}\n\n{appendix.strip()}"
    return body + "\n" + build_sources_block(body, fetched)

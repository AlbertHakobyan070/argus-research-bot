"""The diagram of a system (src/argus/diagram.py): its Markdown, which only code writes and reads back, its layout, and
its drawing in the PDF, the console and the chat.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_diagram.py -q
"""
from __future__ import annotations

import random
import re
from pathlib import Path
from time import perf_counter
from xml.etree import ElementTree

import pypdf
import pypdfium2 as pdfium
import pytest
from reportlab.pdfbase.pdfmetrics import stringWidth

from argus import diagram
from argus.bot.rich import md_to_rich_html
from argus.formulas import autoformat
from argus.tools import markdown_to_pdf
from argus.webapp.render import render_report

KAFKA = (["Producer", "Broker (leader)", "Follower replicas", "Consumer group", "Controller quorum"],
         [(0, 1), (1, 2), (1, 3), (4, 1), (4, 2)])
OTHER = "```mermaid\nsequenceDiagram\n    Alice->>Bob: hi\n```"


def _width(text: str) -> float:
    return stringWidth(text, "Helvetica", diagram.SIZE)


def _code(parts, links) -> str:
    return diagram.markdown(parts, links).removeprefix("```mermaid\n").removesuffix("\n```")


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------

def test_a_diagram_is_a_mermaid_flowchart_with_numbered_arrows():
    assert diagram.markdown(["Producer", "Broker"], [(0, 1), (1, 0)]).split("\n") == [
        "```mermaid", "flowchart TD", '    p1["Producer"]', '    p2["Broker"]', "    p1 -->|1| p2", "    p2 -->|2| p1", "```"]


@pytest.mark.parametrize("name", ['the "hot" path', "data[1]", "$5 or $6", "C# (Mono)", "n < m", "Großrechner", "数据库", "`x` **y**",
                                  "#35;", "a|b", "end", "x_1 = y"])
def test_a_name_survives_the_markdown_and_cannot_break_it(name):
    parts, links = ["A", name, "B"], [(0, 1), (1, 2), (2, 0)]
    md = diagram.markdown(parts, links)
    assert diagram.parse(_code(parts, links)) == (parts, links)
    assert re.fullmatch(r'    p2\["[\w\s().,:/+#;-]+"\]', md.split("\n")[3])
    assert autoformat(f"Text.\n\n{md}\n\nMore.") == f"Text.\n\n{md}\n\nMore."


@pytest.mark.parametrize("code", [
    "sequenceDiagram\n    A->>B: hi",
    "flowchart TD\n    A[Start] --> B[End]",
    'flowchart LR\n    p1["A"]\n    p2["B"]\n    p1 -->|1| p2',
    "flowchart TD",
    'flowchart TD\n    p1["A"]\n    p2["B"]',
    'flowchart TD\n    p1["A"]\n    p2["B"]\n    p1 -->|2| p2',
    'flowchart TD\n    p1["A"]\n    p2["B"]\n    p1 -->|1| p3',
    'flowchart TD\n    p1["A"]\n    p2["B"]\n    p1 -->|1| p0',
    'flowchart TD\n    p1["A"]\n    p2["B"]\n    p1 -->|1| p1',
    'flowchart TD\n    p1["A"]\n    p2["B"]\n    p1 -->|1| p2\n    style p1 fill:#f00',
    'flowchart TD\n    p1[" "]\n    p2["B"]\n    p1 -->|1| p2',                 # no name: a box without a line
    'flowchart TD\n    p1["A"]\n    p2["#32;"]\n    p1 -->|1| p2',
    f'flowchart TD\n    p{"1" * 5000}["A"]',
    f'flowchart TD\n    p1["A"]\n    p2["B"]\n    p1 -->|{"1" * 5000}| p2',
    _code([f"Part {k}" for k in range(diagram.MAX_PARTS + 1)], [(0, 1)]),
    _code(["A", "B"], [(0, 1)] * (diagram.MAX_LINKS + 1)),
])
def test_a_flowchart_somebody_else_wrote_is_none_of_ours(code):
    assert diagram.parse(code) is None


def test_a_code_that_is_no_character_stays_as_it_is():
    """Half a character (55296) cannot be sent to a browser."""
    assert diagram.parse('flowchart TD\n    p1["#55296;"]\n    p2["#1114112;"]\n    p1 -->|1| p2')[0] == ["#55296;", "#1114112;"]


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------

WORDS = ("broker producer consumer group leader kube-controller-manager etcd scheduler API gateway vector database LLM user cache "
         "load-balancer replica_set ObjectStorageBucketNotificationService draft model target").split()


def _some(rng: random.Random) -> tuple[list[str], list[tuple[int, int]]]:
    """Parts and links as a run could bring them: every part has a link."""
    names = list(dict.fromkeys(" ".join(rng.sample(WORDS, rng.randint(1, 4)))[:40] for _ in range(rng.randint(3, diagram.MAX_PARTS))))
    pairs = [(a, b) for a in range(len(names)) for b in range(len(names)) if a != b]
    links = rng.sample(pairs, min(len(pairs), rng.randint(1, diagram.MAX_LINKS)))
    used = sorted({end for link in links for end in link})
    return [names[u] for u in used], [(used.index(a), used.index(b)) for a, b in links]


def _path(arrow: diagram.Arrow) -> list[tuple[float, float]]:
    """An arrow as many points."""
    x, y = arrow.start
    out = [(x, y)]
    for step in arrow.steps:
        a, b = ((step[0:2], step[2:4]) if len(step) == 6 else ((x, y), step))
        for k in range(1, 61):
            t = k / 60
            u = 1 - t
            out.append(tuple(u ** 3 * p + 3 * u * u * t * q + 3 * u * t * t * r + t ** 3 * s for p, q, r, s in zip((x, y), a, b, step[-2:]))
                       if len(step) == 6 else (x + (step[0] - x) * t, y + (step[1] - y) * t))
        x, y = step[-2:]
    return out


def _faults(links, d: diagram.Drawing) -> list[str]:
    out, r = [], diagram.BADGE
    for i, b in enumerate(d.boxes):
        if b.x < 0 or b.x + b.w > d.width or b.y < 0 or b.y + b.h > d.height:
            out.append(f"box {i} leaves the drawing")
        if any(_width(line) > b.w for line in b.lines):
            out.append(f"box {i} is too narrow for its name")
        if any(b.x < c.x + c.w and c.x < b.x + b.w and b.y < c.y + c.h and c.y < b.y + b.h for c in d.boxes[:i]):
            out.append(f"box {i} covers another")
    for k, (a, (start, end)) in enumerate(zip(d.arrows, links)):
        points = _path(a)
        if any(not 0 <= x <= d.width for x, _ in points):
            out.append(f"arrow {k} leaves the drawing")
        if any(b.x < x < b.x + b.w and b.y + .1 < y < b.y + b.h - .1 for b in d.boxes for x, y in points):
            out.append(f"arrow {k} crosses a box")
        x, y, way = a.tip
        there, here = d.boxes[end], d.boxes[start]
        if not (there.x < x < there.x + there.w and abs(y - (there.y if way > 0 else there.y + there.h)) < .1):
            out.append(f"arrow {k} does not point at its part")
        x, y = points[-1] if way < 0 else points[0]
        if not (here.x < x < here.x + here.w and min(abs(y - here.y), abs(y - here.y - here.h)) < .1):
            out.append(f"arrow {k} does not begin at its part")
        x, y = a.badge
        if min((x - p) ** 2 + (y - q) ** 2 for p, q in points) > 4 or not r <= x <= d.width - r:
            out.append(f"number {k} is not on its arrow")
        if any(b.x - r < x < b.x + b.w + r and b.y - r < y < b.y + b.h + r for b in d.boxes):
            out.append(f"number {k} covers a box")
        if any((x - o.badge[0]) ** 2 + (y - o.badge[1]) ** 2 < 4 * r * r for o in d.arrows[:k]):
            out.append(f"number {k} covers another")
    return out


def test_nothing_overlaps_and_no_arrow_crosses_a_box():
    rng = random.Random(7)
    for _ in range(200):
        parts, links = _some(rng)
        assert _faults(links, diagram.layout(parts, links, _width)) == [], (parts, links)


def test_what_sends_stands_above_what_receives():
    top = [b.y for b in diagram.layout(*KAFKA, _width).boxes]
    assert max(top[0], top[4]) < top[1] < min(top[2], top[3])


def test_a_way_back_runs_upwards_beside_the_way_there():
    d = diagram.layout(["Client", "Server", "Database"], [(0, 1), (1, 2), (2, 1), (1, 0)], _width)
    assert [b.y for b in d.boxes] == sorted(b.y for b in d.boxes)
    assert [a.tip[2] for a in d.arrows] == [1, 1, -1, -1]


def test_the_arrows_are_numbered_from_the_top_down():
    parts = ["User", "Retriever", "Vector database", "Reranker", "Model", "Document store", "Chunker"]
    links = [(0, 1), (2, 1), (1, 3), (3, 4), (4, 0), (5, 6), (6, 2)]
    ordered = diagram.numbered(parts, links)
    assert sorted(ordered) == sorted(links) and ordered != links
    d = diagram.layout(parts, ordered, _width)
    gaps = [sum(b.y < a.badge[1] for b in d.boxes) for a in d.arrows]
    assert gaps == sorted(gaps) and len(set(gaps)) > 3


def test_a_very_long_name_takes_no_time():
    started = perf_counter()
    assert "".join(re.findall(r">(x+)<", diagram.svg(["x" * 800, "B"], [(0, 1)]))) == "x" * 800
    assert perf_counter() - started < 1


def test_the_numbers_do_not_move_the_drawing():
    parts, links = KAFKA
    one, other = diagram.layout(parts, links, _width), diagram.layout(parts, links[::-1], _width)
    assert one.boxes == other.boxes and one.arrows == other.arrows[::-1]


# ---------------------------------------------------------------------------
# What the reader sees
# ---------------------------------------------------------------------------

REPORT = f"# T\n\n## At a glance\n\n{diagram.markdown(*KAFKA)}\n\n1. Producers send records to the leader [1]\n\n{OTHER}\n"


def test_the_console_draws_it_and_leaves_any_other_as_code():
    html = render_report(REPORT)
    assert html.count("<svg") == 1 and "flowchart TD" not in html
    assert "<pre><code>sequenceDiagram\n    Alice-&gt;&gt;Bob: hi" in html
    drawn = ElementTree.fromstring(re.search(r"<svg.*?</svg>", html, re.S)[0])
    texts = ["".join(t.itertext()) for t in drawn.iter("text")]
    assert "Producer" in texts and [t for t in texts if t.isdigit()] == ["1", "2", "3", "4", "5"]
    assert drawn.get("role") == "img" and drawn.get("aria-label")


def test_no_style_of_the_console_means_something_else_by_the_names_of_the_drawing():
    """An arrowhead with the class of a tooltip was there and could not be seen."""
    names = set(re.findall(r'class="([\w-]+)"', diagram.svg(*KAFKA)))
    static = Path(diagram.__file__).parent / "webapp" / "static"
    others = [f for f in static.rglob("*.css") if f.name != "app.css"]
    assert others and len(names) > 3
    for sheet in others:
        assert not names & set(re.findall(r"\.([a-zA-Z][\w-]*)", sheet.read_text(encoding="utf-8"))), sheet.name
    own = (static / "app.css").read_text(encoding="utf-8")
    assert all(re.search(rf"\.diagram (?:\.{name}\b)|^\.{name}\{{", own, re.M) for name in names), "each has a style"


def test_a_name_brings_no_markup_into_the_console():
    svg = diagram.svg(['<script>alert("x")</script>', "A & B", "C"], [(0, 1), (1, 2), (2, 0)])
    assert "<script" not in svg and "A &amp; B" in svg
    assert not re.search(r"\b(?:style|fill|stroke|on\w+)=", svg), "the page's style sheet colours it"


def test_the_chat_says_where_the_drawing_is():
    html = md_to_rich_html(REPORT)
    assert "flowchart TD" not in html and "report.pdf" in html
    assert "Producers send records to the leader" in html and "sequenceDiagram" in html


def test_the_chat_leaves_a_drawing_inside_a_block_of_code_alone():
    html = md_to_rich_html(f"Write it so:\n\n````markdown\n{diagram.markdown(*KAFKA)}\n````\n")
    assert "flowchart TD" in html and "report.pdf" not in html


def _pdf(md: str, tmp_path) -> str:
    out = tmp_path / "r.pdf"
    assert markdown_to_pdf(md, str(out)) == []
    return "\n".join(page.extract_text() for page in pypdf.PdfReader(out).pages)


def test_the_pdf_draws_it_and_leaves_any_other_as_code(tmp_path):
    text = _pdf(REPORT, tmp_path)
    assert "Controller quorum" in text and "flowchart" not in text and "-->" not in text
    assert "sequenceDiagram" in text


def test_in_the_pdf_it_stands_in_the_middle_of_the_page(tmp_path):
    chain = diagram.markdown(["Producer", "Broker", "Consumer", "Archive"], [(0, 1), (1, 2), (2, 3)])
    _pdf(f"# T\n\n{chain}\n", tmp_path)
    page = pdfium.PdfDocument(tmp_path / "r.pdf")[0]
    text = page.get_textpage()
    at, count = text.search("Consumer").get_next()
    left, right = text.get_charbox(at)[0], text.get_charbox(at + count - 1)[2]
    assert abs((left + right) / 2 - page.get_width() / 2) < 2


def test_a_narrow_drawing_stands_in_the_middle():
    d = diagram.layout(["Producer", "Broker", "Partition leader", "Follower replica", "Controller quorum"],
                       [(0, 1), (0, 2), (1, 4), (4, 1), (2, 4), (2, 3), (3, 2)], _width)
    left, right = min(b.x for b in d.boxes), d.width - max(b.x + b.w for b in d.boxes)
    assert left > 20 and abs(left - right) < 1


def test_a_drawing_higher_than_a_page_is_made_smaller(tmp_path):
    parts = [f"{name} of a long and winding name" for name in "ABCDEFGHI"]
    links = [(k, k + 1) for k in range(8)] + [(k, k + 2) for k in range(6)]
    assert diagram.layout(parts, links, _width).height > 600
    assert "winding" in _pdf(f"# T\n\n{diagram.markdown(parts, links)}\n", tmp_path)

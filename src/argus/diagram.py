"""The diagram of a report: the parts of a system and what passes between them
(docs/superpowers/specs/2026-12-25-report-formats-design.md).

In the Markdown it is a ``mermaid`` flowchart, which Obsidian and GitHub draw. Code writes it (``markdown``) and code
reads it back (``parse``): the PDF and the console draw it from the report's file, so an old report too. A mermaid block
of any other shape is none of ours and stays a block of code. The arrows carry numbers; the list under the diagram says
what each stands for, and on which source.

``layout`` puts the parts in rows from the top down, at most three to a row, so that a phone can show them. An arrow
leaves its box downwards or enters it from below, and passes a row in a lane of its own: none crosses a box.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from html import escape

MIN_LINKS, MAX_LINKS, MIN_PARTS, MAX_PARTS = 3, 14, 3, 9
SIZE = 11.0                                             # of the text
BADGE = 7.5                                             # radius of a number on its arrow
_ACROSS = 3                                             # boxes in a row
_WIDTH = 340.0                                          # a phone's
_PAD, _LINE, _APART, _LANE = 8.0, 14.0, 10.0, 12.0      # inside a box, of its lines, between two boxes, of an arrow passing a row
_PORT, _STUB, _GAP = 17.0, 8.0, 34.0                    # between two arrows on a box, the straight end of one, between two rows

Link = tuple[int, int]                                  # from one part to another, by their places in the list


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------

def markdown(parts: list[str], links: list[Link]) -> str:
    """The n-th of ``links`` is the arrow with the number n."""
    def safe(name: str) -> str:
        return re.sub(r"[^\w\s().,:/+-]", lambda m: f"#{ord(m[0])};", name)

    return "\n".join(["```mermaid", "flowchart TD", *(f'    p{k}["{safe(name)}"]' for k, name in enumerate(parts, 1)),
                      *(f"    p{a + 1} -->|{n}| p{b + 1}" for n, (a, b) in enumerate(links, 1)), "```"])


def parse(code: str) -> tuple[list[str], list[Link]] | None:
    """The parts and links of a block that ``markdown`` wrote (without its fence), None for any other."""
    first, *rest = code.strip().split("\n")
    parts: list[str] = []
    links: list[Link] = []
    for line in rest:
        if (m := re.fullmatch(r'\s*p(\d{1,2})\["([^"]+)"\]\s*', line)) and int(m[1]) == len(parts) + 1 and not links:
            parts.append(re.sub(r"#(\d{2,7});", lambda c: chr(n) if (n := int(c[1])) < 0xD800 or 0xDFFF < n < 0x110000 else c[0], m[2]))
        elif (m := re.fullmatch(r"\s*p(\d{1,2}) -->\|(\d{1,2})\| p(\d{1,2})\s*", line)) and int(m[2]) == len(links) + 1:
            links.append((int(m[1]) - 1, int(m[3]) - 1))
        else:
            return None
    ours = (first.strip() == "flowchart TD" and 0 < len(links) <= MAX_LINKS and len(parts) <= MAX_PARTS and all(map(str.strip, parts))
            and all(0 <= a < len(parts) and 0 <= b < len(parts) and a != b for a, b in links))
    return (parts, links) if ours else None


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Box:
    """``x``, ``y``: its left upper corner; y grows downwards."""
    x: float
    y: float
    w: float
    h: float
    lines: tuple[str, ...]

    def text(self) -> list[tuple[float, float, str]]:
        """Its lines, each with the middle of its baseline."""
        first = self.y + self.h / 2 - (len(self.lines) - 1) * _LINE / 2 + 0.36 * SIZE
        return [(self.x + self.w / 2, first + k * _LINE, line) for k, line in enumerate(self.lines)]


@dataclass(frozen=True)
class Arrow:
    """From ``start``, its upper end, down along ``steps``: (x, y) is a straight line to that point, (x1, y1, x2, y2, x, y)
    a curve. ``tip``: where it points, and 1 (down) or -1 (up). ``badge``: the middle of its number."""
    start: tuple[float, float]
    steps: tuple[tuple[float, ...], ...]
    tip: tuple[float, float, int]
    badge: tuple[float, float]

    def head(self) -> list[tuple[float, float]]:
        x, y, way = self.tip
        return [(x, y), (x - 3.5, y - 7 * way), (x + 3.5, y - 7 * way)]


@dataclass(frozen=True)
class Drawing:
    width: float
    height: float
    boxes: tuple[Box, ...]
    arrows: tuple[Arrow, ...]


def _rows(n: int, links: list[Link]) -> tuple[list[int], set[int]]:
    """The row of each part, and the links that run upwards: those that would close a circle."""
    seen, up = [0] * n, set()

    def visit(u: int) -> None:
        seen[u] = 1
        for k, (a, b) in enumerate(links):
            if a == u and seen[b] == 1:
                up.add(k)
            elif a == u and not seen[b]:
                visit(b)
        seen[u] = 2

    for u in sorted(range(n), key=lambda u: any(b == u for _, b in links)):             # where nothing comes in, first
        if not seen[u]:
            visit(u)
    down = [(b, a) if k in up else (a, b) for k, (a, b) in enumerate(links)]
    row: dict[int, int] = {}

    def free(r: int) -> bool:
        return sum(q == r for q in row.values()) < _ACROSS

    while len(row) < n:
        u = next(u for u in range(n) if u not in row and all(a in row for a, b in down if b == u))
        row[u] = next(r for r in range(max((row[a] + 1 for a, b in down if b == u), default=0), n) if free(r))
    for u in range(n):                              # a part where nothing comes in stands right above what it leads to
        below = [row[b] for a, b in down if a == u]
        if below and not any(b == u for _, b in down):
            row[u] = next((r for r in range(min(below) - 1, row[u], -1) if free(r)), row[u])
    used = sorted(set(row.values()))
    return [used.index(row[u]) for u in range(n)], up


def _wrap(name: str, limit: float, measure: Callable[[str], float]) -> tuple[str, ...]:
    """``name`` in lines no wider than ``limit``, broken at a space, after a hyphen, a slash or a dot, else anywhere."""
    lines = [""]
    for word in re.findall(r"\s*[^\s/_.-]*[/_.-]*", name):
        if measure((lines[-1] + word).strip()) <= limit:
            lines[-1] += word
            continue
        rest = word.strip()
        lines += [""] * bool(lines[-1].strip())
        while measure(rest) > limit and len(rest) > 1:
            cut = max(1, next(k for k in range(1, len(rest) + 1) if measure(rest[:k]) > limit) - 1)
            lines[-1], rest = rest[:cut], rest[cut:]
            lines.append("")
        lines[-1] = rest
    return tuple(line.strip() for line in lines if line.strip())


def _order(rows: list[list], chains: list[list]) -> list[list]:
    """Each row in the order that lets few arrows cross: by the middle of its neighbours, then by swapping."""
    between = [[(c[i], c[i + 1]) for c in chains for i in range(len(c) - 1) if c[i] in rows[r] and c[i + 1] in rows[r + 1]]
               for r in range(len(rows) - 1)]

    def crossings(rows: list[list]) -> int:
        total = 0
        for r, pairs in enumerate(between):
            ends = [(rows[r].index(a), rows[r + 1].index(b)) for a, b in pairs]
            total += sum((a - c) * (b - d) < 0 for k, (a, b) in enumerate(ends) for c, d in ends[:k])
        return total

    best, now = rows, [list(row) for row in rows]
    for turn in range(8):
        for r in range(1, len(now)) if turn % 2 == 0 else range(len(now) - 2, -1, -1):
            other, pairs = (now[r - 1], [(b, a) for a, b in between[r - 1]]) if turn % 2 == 0 else (now[r + 1], between[r])
            there = {x: k / len(now[r]) for k, x in enumerate(now[r])}
            for x in now[r]:
                near = [other.index(b) / len(other) for a, b in pairs if a == x]
                there[x] = sum(near) / len(near) if near else there[x]
            now[r].sort(key=there.__getitem__)
        if crossings(now) < crossings(best):
            best = [list(row) for row in now]
    swapped = True
    while swapped:
        swapped = False
        for r in range(len(best)):
            for k in range(len(best[r]) - 1):
                other = [list(row) for row in best]
                other[r][k:k + 2] = other[r][k + 1], other[r][k]
                if crossings(other) < crossings(best):
                    best, swapped = other, True
    return best


def _spread(wanted: list[float], widths: list[float], width: float) -> list[float]:
    """The middles nearest to ``wanted`` that keep the order, the distance and the margins."""
    offsets = [0.0]
    for a, b in zip(widths, widths[1:]):
        offsets.append(offsets[-1] + (a + b) / 2 + _APART)
    blocks: list[list[float]] = []                  # [sum, count]: neighbours that push each other stand together
    for x, off in zip(wanted, offsets):
        blocks.append([x - off, 1])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            total, count = blocks.pop()
            blocks[-1][0] += total
            blocks[-1][1] += count
    low, high = widths[0] / 2, width - widths[-1] / 2 - offsets[-1]
    level = [min(max(total / count, low), high) for total, count in blocks for _ in range(int(count))]
    return [x + off for x, off in zip(level, offsets)]


def _curve(a: tuple[float, float], b: tuple[float, float], t: float) -> tuple[float, float]:
    """The point at ``t`` of the curve that leaves ``a`` and reaches ``b`` upright."""
    middle = (a[1] + b[1]) / 2
    return (a[0] + (b[0] - a[0]) * t * t * (3 - 2 * t),
            (1 - t) ** 3 * a[1] + 3 * (1 - t) * t * middle + t ** 3 * b[1])


def _badges(bends: list[list], width: float) -> list[tuple[float, float]]:
    """A place for each number on its own arrow: off the other numbers, off the other arrows where there is one; []
    when the rows stand too close for that."""
    paths = [[_curve(a, b, k / 12) for a, b in curves for k in range(13)] for curves in bends]
    out: list[tuple[float, float]] = []
    for k, curves in enumerate(bends):
        places = []
        for i, (a, b) in enumerate(curves):
            for t in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8):
                x, y = _curve(a, b, t)
                if BADGE < x < width - BADGE and all((x - p) ** 2 + (y - q) ** 2 >= (2 * BADGE + 1) ** 2 for p, q in out):
                    near = sum(any((x - p) ** 2 + (y - q) ** 2 < (BADGE + 2) ** 2 for p, q in path)
                               for j, path in enumerate(paths) if j != k)
                    places.append(((near, abs(i - (len(curves) - 1) / 2), abs(t - 0.5)), (x, y)))
        if not places:
            return []
        out.append(min(places)[1])
    return out


def layout(parts: list[str], links: list[Link], measure: Callable[[str], float], width: float = _WIDTH) -> Drawing:
    """Where everything stands. ``measure``: the width of a text at ``SIZE``. The order of ``links`` numbers the arrows
    and moves nothing."""
    order = sorted(range(len(links)), key=links.__getitem__)
    links = [links[k] for k in order]
    row, up = _rows(len(parts), links)
    rows: list[list] = [[u for u in range(len(parts)) if row[u] == r] for r in range(max(row) + 1)]
    chains: list[list] = []                         # each link from its upper end to its lower one: a part, its lanes, a part
    for k, (a, b) in enumerate(links):
        a, b = (b, a) if k in up else (a, b)
        lanes = [(k, r) for r in range(row[a] + 1, row[b])]
        for lane in lanes:
            rows[lane[1]].append(lane)
        chains.append([a, *lanes, b])
    rows = _order(rows, chains)

    lines: dict[int, tuple[str, ...]] = {}
    size: dict = {}
    for items in rows:
        boxes = [u for u in items if isinstance(u, int)]
        room = (width - _APART * (len(items) - 1) - _LANE * (len(items) - len(boxes))) / max(1, len(boxes))
        for u in items:
            size[u] = _LANE
            if u in boxes:
                lines[u] = _wrap(parts[u], min(room, 150.0) - 2 * _PAD, measure)
                ports = max(sum(c[0] == u for c in chains), sum(c[-1] == u for c in chains))
                size[u] = min(room, max(max(map(measure, lines[u])) + 2 * _PAD, 44.0, ports * _PORT + 4))
    at = {u: x for items in rows for u, x in zip(items, _spread([width / 2] * len(items), [size[u] for u in items], width))}
    for turn in range(8):                           # each to the middle of its neighbours
        for items in rows if turn % 2 == 0 else rows[::-1]:
            wanted = []
            for u in items:
                near = [at[c[j]] for c in chains for i, x in enumerate(c) if x == u for j in (i - 1, i + 1) if 0 <= j < len(c)]
                wanted.append(sum(near) / len(near) if near else at[u])
            at.update(zip(items, _spread(wanted, [size[u] for u in items], width)))
    beside = (width - min(x - size[u] / 2 for u, x in at.items()) - max(x + size[u] / 2 for u, x in at.items())) / 2
    at = {u: x + beside for u, x in at.items()}     # the rows moved each other to one side: back to the middle

    def ports(end: int, step: int) -> dict[int, float]:
        """Where each link meets the box at that end of it, side by side in the order of where they go."""
        out = {}
        for u in range(len(parts)):
            mine = sorted((k for k, c in enumerate(chains) if c[end] == u), key=lambda k: (at[chains[k][end + step]], k))
            apart = min(_PORT, (size[u] - 12) / max(1, len(mine)))
            out.update({k: at[u] + (i - (len(mine) - 1) / 2) * apart for i, k in enumerate(mine)})
        return out

    leaves, enters = ports(0, 1), ports(-1, -1)
    tall = [max(len(lines[u]) for u in items if u in lines) * _LINE + 2 * _PAD - 4 for items in rows]
    gap = _GAP
    while True:
        tops = [1 + sum(tall[:r]) + r * (gap + 2 * _STUB) for r in range(len(rows))]
        bends = [[((leaves[k] if i == 0 else at[c[i]], tops[r] + tall[r] + _STUB),
                   (enters[k] if i == len(c) - 2 else at[c[i + 1]], tops[r + 1] - _STUB))
                  for i, r in enumerate(range(row[c[0]], row[c[-1]]))] for k, c in enumerate(chains)]
        if (badges := _badges(bends, width)) or gap > 6 * _GAP:
            break
        gap += 8
    placed = []
    for u, name in enumerate(parts):
        h = len(lines[u]) * _LINE + 2 * _PAD - 4
        placed.append(Box(at[u] - size[u] / 2, tops[row[u]] + (tall[row[u]] - h) / 2, size[u], h, lines[u]))
    arrows: dict[int, Arrow] = {}
    for k, c in enumerate(chains):
        top, bottom = placed[c[0]], placed[c[-1]]
        steps: list[tuple[float, ...]] = []
        for (ax, ay), (bx, by) in bends[k]:
            steps += [(ax, ay), (ax, (ay + by) / 2, bx, (ay + by) / 2, bx, by)]
        start, end = (leaves[k], top.y + top.h), (enters[k], bottom.y)
        arrows[order[k]] = Arrow(start, (*steps, end), (*start, -1) if k in up else (*end, 1),
                                 badges[k] if badges else _curve(*bends[k][0], 0.5))
    return Drawing(width, tops[-1] + tall[-1] + 1, tuple(placed), tuple(arrows[k] for k in range(len(links))))


def numbered(parts: list[str], links: list[Link]) -> list[Link]:
    """``links`` in the order a reader meets their arrows: from the top down, then from the left."""
    d = layout(parts, links, lambda text: 0.55 * SIZE * len(text))

    def place(k: int) -> tuple[int, float]:
        x, y = d.arrows[k].badge
        return sum(b.y + b.h / 2 < y for b in d.boxes), x

    return [links[k] for k in sorted(range(len(links)), key=place)]


# ---------------------------------------------------------------------------
# The console's drawing
# ---------------------------------------------------------------------------

def _wide(text: str) -> float:
    """The width of ``text`` in a page's font, rather too much than too little."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    return sum(1.08 * stringWidth(c, "Helvetica", SIZE) if ord(c) < 256
               else SIZE * (1.0 if unicodedata.east_asian_width(c) in "WF" else 0.7) for c in text)


def svg(parts: list[str], links: list[Link]) -> str:
    """The drawing for a page, whose style sheet gives it its colours and fonts."""
    def n(value: float) -> str:
        return f"{value:.1f}".removesuffix(".0")

    d = layout(parts, links, _wide)
    out = [f'<svg class="diagram" viewBox="0 0 {n(d.width)} {n(d.height)}" role="img" '
           'aria-label="Diagram: the parts and what passes between them, as the list below says">']
    for a in d.arrows:
        way = f"M{n(a.start[0])} {n(a.start[1])}" + "".join("LC"[len(s) == 6] + " ".join(map(n, s)) for s in a.steps)
        out.append(f'<path class="shaft" d="{way}"/><path class="arrowhead" d="M{"L".join(f"{n(x)} {n(y)}" for x, y in a.head())}Z"/>')
    for b in d.boxes:
        out.append(f'<rect x="{n(b.x)}" y="{n(b.y)}" width="{n(b.w)}" height="{n(b.h)}" rx="5"/>'
                   + "".join(f'<text x="{n(x)}" y="{n(y)}">{escape(line)}</text>' for x, y, line in b.text()))
    for k, a in enumerate(d.arrows, 1):
        x, y = a.badge
        out.append(f'<circle cx="{n(x)}" cy="{n(y)}" r="{n(BADGE)}"/><text class="number" x="{n(x)}" y="{n(y + 3)}">{k}</text>')
    return "".join(out) + "</svg>"


__all__ = ["markdown", "parse", "layout", "numbered", "svg", "Box", "Arrow", "Drawing", "MIN_LINKS", "MAX_LINKS", "MIN_PARTS",
           "MAX_PARTS", "SIZE", "BADGE"]

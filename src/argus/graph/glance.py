"""The "At a glance" block of a report: checked entries → Markdown
(docs/superpowers/specs/2026-12-25-report-formats-design.md).

``content.py`` fills ``state["content"]`` with entries: what the evidence says
about one option on one criterion (or for and against it), each resting on
claims whose quote was found on its page. Only here do they become a table, two
lists, a scorecard or a diagram, so no model writes a table and none can break
one. The layout follows from what is left when it is drawn: under half of the
cells, a single option or too few arrows give a list; fewer than two entries give
nothing, and the prose stands alone. ``draw`` says what it stepped down from and
why.

An entry: ``{"option", "criterion", "side": "" | "for" | "against", "reading",
"value", "evidence": [{"source_id", "claim", "quote"}], "judged": True | None}``.
One of a diagram is an arrow: from the part "option" to the part "criterion", its
"side" is "to" and its value a sentence that names both.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from math import ceil

from .. import diagram
from ..formulas import in_cell, mask, unmask

HEADING = "At a glance"
_ACROSS = 3             # columns beside the label: more than a phone can show
_MIN_ENTRIES = 2        # a single entry is a sentence, no block
_SIDES = (("for", "For", "for"), ("against", "Against", "against"))


def _cell(text: str) -> str:
    """``text`` for a table cell: a "|" would end it, outside a formula and inside one."""
    masked, found = mask(" ".join(text.split()))
    return unmask(masked.replace("|", "/"), found, lambda f: f"${in_cell(f.tex)}$")


def _headed(criterion: str) -> str:
    """A criterion as a row's or a column's label: with a capital letter, but for a first word with a
    spelling of its own ("mAP", "p99")."""
    first = criterion.split(" ", 1)[0]
    return criterion[:1].upper() + criterion[1:] if first.islower() and first.replace("-", "").isalpha() else criterion


def _reading(entries: list[dict]) -> str:
    """The reading of one place: that of its entries, "mixed" where they differ."""
    said = {e["reading"] for e in entries if e.get("reading")}
    return said.pop() if len(said) == 1 else "mixed" if said else ""


def _cited(entry: dict) -> str:
    ids = dict.fromkeys(e["source_id"] for e in entry["evidence"])
    return f"{_cell(entry['value'])} {''.join(f'[{i}]' for i in ids)}"


def _grid(head: list[str], rows: list[list[str]]) -> str:
    """A table whose first column holds the row's label."""
    return "\n".join([f"| | {' | '.join(map(_cell, head))} |", "|---" * (len(head) + 1) + "|",
                      *(f"| **{_cell(label)}** | {' | '.join(cells)} |" for label, *cells in rows)])


def _table(options: list[str], criteria: list[str], at: dict, block: str) -> str:
    """Two or three options stand across the top; more go down the side, the criteria in even groups."""
    def cell(option: str, criterion: str) -> str:
        here = at.get((option, criterion), [])
        reading = _reading(here)
        return (f"**{reading}**: " if reading else "") + "; ".join(map(_cited, here)) or "–"

    if block == "scorecard" and len(options) == 1:
        rows = [[_headed(c), _reading(at[options[0], c]) or "–", "; ".join(map(_cited, at[options[0], c]))] for c in criteria]
        return _grid(["Reading", "Evidence"], rows)
    if len(options) <= _ACROSS:
        return _grid(options, [[_headed(c), *(cell(o, c) for o in options)] for c in criteria])
    size = ceil(len(criteria) / ceil(len(criteria) / _ACROSS))
    groups = [criteria[k:k + size] for k in range(0, len(criteria), size)]
    return "\n\n".join(_grid(list(map(_headed, g)), [[o, *(cell(o, c) for c in g)] for o in options]) for g in groups)


def _lists(options: list[str], criteria: list[str], at: dict, block: str, headed: bool) -> tuple[str, list[str]]:
    """A list per option, for and against apart, and the options one side of which is empty."""
    parts, bare = [], []
    for option in options:
        if headed:
            parts.append(f"### {option}")
        if block != "sides":
            parts.append("\n".join(
                f"- **{_cell(_headed(c))}**" + (f" ({_reading(here)})" if _reading(here) else "")
                + f": {'; '.join(map(_cited, here))}" for c in criteria if (here := at.get((option, c)))))
            continue
        for side, title, word in _SIDES:
            points = [f"- {_cited(e)}" for e in at[option, ""] if e["side"] == side]
            if not points:
                bare.append(f"{word} {option}")
            parts += [f"**{title}**", "\n".join(points) or f"- _The sources read name nothing {word} it._"]
    return "\n\n".join(parts), bare


def _system(parts: list[str], entries: list[dict]) -> str:
    """The parts with numbered arrows between them, and the list that says what each stands for and on which source."""
    says = {(parts.index(e["option"]), parts.index(e["criterion"])): _cited(e) for e in entries}
    links = diagram.numbered(parts, list(says))
    return f"{diagram.markdown(parts, links)}\n\n" + "\n".join(f"{k}. {says[link]}" for k, link in enumerate(links, 1))


def draw(content: dict | None, *, keep: Callable[[dict], bool] = lambda entry: True,
         table: bool = True) -> tuple[str, list[str]]:
    """The block of ``content`` without its heading ("" for none) and the notes on what it could
    not show. ``keep``: which entries still stand; ``table=False``: as a list, whatever it could
    carry (the table or the diagram was damaged on its way into the report)."""
    block = (content or {}).get("block")
    if not block:
        return "", []
    entries = [e for e in content["entries"] if keep(e)]
    if len(entries) < _MIN_ENTRIES:
        return "", [f"{block} → prose: {'only 1' if entries else 'no'} entry passed the checks"]
    over = len(entries) - diagram.MAX_LINKS if block == "diagram" else 0
    if over > 0:                                      # the last ones go, but none that brings in a part
        there: set[str] = set()
        spare = []
        for e in entries:
            ends = {e["option"], e["criterion"]}
            if ends <= there:
                spare.append(e)
            there |= ends
        entries = [e for e in entries if e not in spare[-over:]]
    options = [o for o in content["options"] if any(o == e["option"] or e["side"] == "to" and o == e["criterion"] for e in entries)]
    criteria = [c for c in content["criteria"] if any(e["criterion"] == c for e in entries)]
    at: dict[tuple[str, str], list[dict]] = {}
    for e in entries:
        at.setdefault((e["option"], e["criterion"]), []).append(e)

    unjudged = sum(not e.get("judged") for e in entries)
    label = ("Drawn from claims whose quotes were found in the cited sources; "
             + (f"{unjudged} of its {len(entries)} entries were not checked against them." if unjudged
                else "each entry was checked against them."))
    if block == "scorecard":
        label += " The readings (strong, mixed, weak) are Argus's own."
    drawn = block == "diagram" and table and len(entries) >= diagram.MIN_LINKS
    if drawn:
        label += " The numbers in the diagram are those of the list."
    parts, notes, shown = [f"_{label}_"], [], block
    cells = len(options) * len(criteria)
    if over > 0:
        notes.append(f"left out of the diagram for lack of room: {over} connections")
    if block == "diagram" and not drawn:
        shown = "list"
        notes.append("diagram → list: " + (f"checked evidence for {len(entries)} connections" if table
                                           else "the diagram did not survive the report's formatting"))
        if table:
            parts.append(f"_Planned as a diagram, but the checked evidence holds only {len(entries)} connections._")
    elif block not in ("sides", "diagram"):
        alone = [names[0] for names in (options, criteria) if len(names) == 1]
        if block == "scorecard" and len(options) == 1 < len(criteria):
            alone = []
        why = ("the table did not survive the report's formatting" if not table
               else f"checked evidence on {alone[0]} only" if alone
               else f"checked evidence for {len(at)} of {cells} cells" if 2 * len(at) < cells else "")
        if why:
            shown = "list"
            notes.append(f"{block} → list: {why}")
        if why and table:
            parts.append(f"_Planned as a {block}, but the checked evidence "
                         + (f"is on {alone[0]} only._" if alone else f"fills only {len(at)} of its {cells} cells._"))
    if block == "diagram":
        parts.append(_system(options, entries) if drawn else "\n".join(f"- {_cited(e)}" for e in entries))
    elif shown in ("table", "scorecard"):
        parts.append(_table(options, criteria, at, block))
        if len(at) < cells:
            parts.append("_“–”: the sources read say nothing about it._")
    else:
        text, bare = _lists(options, criteria, at, block, headed=len(content["options"]) > 1)
        parts.append(text)
        if bare:
            notes.append(f"for and against: nothing {', nothing '.join(bare)} in the evidence")
    missing = [n for names, left in ((content["options"], options), (content["criteria"], criteria))
               for n in names if n not in left]
    if missing:
        parts.append(f"_The sources read say nothing checkable about: {'; '.join(missing)}._")
        notes.append(f"left out of the {'lists' if shown == 'sides' else shown} for lack of evidence: "
                     f"{'; '.join(missing)}")
    return "\n\n".join(parts), notes


def shown(content: dict | None) -> str:
    """The block for a prompt: what the reader sees, without the lines in italics about it, and a drawing in words."""
    return "\n\n".join("(A diagram of these parts, its arrows numbered as below.)" if part.startswith("```") else part
                       for part in draw(content)[0].split("\n\n") if not part.startswith("_"))


def stands(md: str, text: str) -> bool:
    """The finished report ``text`` holds the tables of the block ``md`` as they were drawn: as
    many rows under the heading, each with as many cells; and its diagram."""
    def shape(part: str) -> tuple:
        drawing = re.search(r"^```mermaid\n(.*?)^```$", part, re.S | re.M)
        return [line.count("|") for line in part.splitlines() if line.startswith("|")], drawing and diagram.parse(drawing[1])

    section = text.partition(f"## {HEADING}\n")[2].partition("\n## ")[0]
    return shape(section) == shape(md)


__all__ = ["draw", "shown", "stands", "HEADING"]

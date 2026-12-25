"""The "At a glance" block of a report: checked entries → Markdown
(docs/superpowers/specs/2026-12-25-report-formats-design.md).

``content.py`` fills ``state["content"]`` with entries: what the evidence says
about one option on one criterion (or for and against it), each resting on
claims whose quote was found on its page. Only here do they become a table, two
lists or a scorecard, so no model writes a table and none can break one. The
layout follows from what is left when it is drawn: under half of the cells, or a
single option, gives a list per option; fewer than two entries give nothing, and
the prose stands alone. ``draw`` says what it stepped down from and why.

An entry: ``{"option", "criterion", "side": "" | "for" | "against", "reading",
"value", "evidence": [{"source_id", "claim", "quote"}], "judged": True | None}``.
"""
from __future__ import annotations

from collections.abc import Callable

from ..formulas import in_cell, mask, unmask

HEADING = "At a glance"
_ACROSS = 3             # columns beside the label: more than a phone can show
_MIN_ENTRIES = 2        # a single entry is a sentence, no block
_SIDES = (("for", "For", "for"), ("against", "Against", "against"))


def _cell(text: str) -> str:
    """``text`` for a table cell: a "|" would end it, outside a formula and inside one."""
    masked, found = mask(" ".join(text.split()))
    return unmask(masked.replace("|", "/"), found, lambda f: f"${in_cell(f.tex)}$")


def _cited(entry: dict) -> str:
    ids = dict.fromkeys(e["source_id"] for e in entry["evidence"])
    return f"{_cell(entry['value'])} {''.join(f'[{i}]' for i in ids)}"


def _grid(head: list[str], rows: list[list[str]]) -> str:
    """A table whose first column holds the row's label."""
    return "\n".join([f"| | {' | '.join(map(_cell, head))} |", "|---" * (len(head) + 1) + "|",
                      *(f"| **{_cell(label)}** | {' | '.join(cells)} |" for label, *cells in rows)])


def _table(options: list[str], criteria: list[str], at: dict, block: str) -> str:
    """Two or three options stand across the top; more go down the side, the criteria in groups."""
    def cell(option: str, criterion: str) -> str:
        return "; ".join(f"**{e['reading']}**: {_cited(e)}" if e.get("reading") else _cited(e)
                         for e in at.get((option, criterion), [])) or "–"

    if block == "scorecard" and len(options) == 1:
        rows = [[c, "; ".join(e.get("reading") or "–" for e in at[options[0], c]),
                 "; ".join(map(_cited, at[options[0], c]))] for c in criteria]
        return _grid(["Reading", "Evidence"], rows)
    if len(options) <= _ACROSS:
        return _grid(options, [[c, *(cell(o, c) for o in options)] for c in criteria])
    groups = [criteria[k:k + _ACROSS] for k in range(0, len(criteria), _ACROSS)]
    return "\n\n".join(_grid(g, [[o, *(cell(o, c) for c in g)] for o in options]) for g in groups)


def _lists(options: list[str], entries: list[dict], block: str, headed: bool) -> tuple[str, list[str]]:
    """A list per option, for and against apart, and the options one side of which is empty."""
    parts, bare = [], []
    for option in options:
        mine = [e for e in entries if e["option"] == option]
        if headed:
            parts.append(f"### {option}")
        if block != "sides":
            parts.append("\n".join(f"- **{_cell(e['criterion'])}**: {_cited(e)}" for e in mine))
            continue
        for side, title, word in _SIDES:
            points = [f"- {_cited(e)}" for e in mine if e["side"] == side]
            if not points:
                bare.append(f"{word} {option}")
            parts += [f"**{title}**", "\n".join(points) or f"- _The sources read name nothing {word} it._"]
    return "\n\n".join(parts), bare


def draw(content: dict | None, *, keep: Callable[[dict], bool] = lambda entry: True,
         table: bool = True) -> tuple[str, list[str]]:
    """The block of ``content`` without its heading ("" for none) and the notes on what it could
    not show. ``keep``: which entries still stand; ``table=False``: as a list, whatever it could
    carry (the table was damaged on its way into the report)."""
    block = (content or {}).get("block")
    if not block:
        return "", []
    entries = [e for e in content["entries"] if keep(e)]
    if len(entries) < _MIN_ENTRIES:
        return "", [f"{block} → prose: {'only 1' if entries else 'no'} entry passed the checks"]
    options = [o for o in content["options"] if any(e["option"] == o for e in entries)]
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
    parts, notes, shown = [f"_{label}_"], [], block
    cells = len(options) * len(criteria)
    if block != "sides":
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
    if shown in ("table", "scorecard"):
        parts.append(_table(options, criteria, at, block))
        if len(at) < cells:
            parts.append("_“–”: the sources read say nothing about it._")
    else:
        text, bare = _lists(options, entries, block, headed=len(content["options"]) > 1)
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


def stands(md: str, text: str) -> bool:
    """The finished report ``text`` holds the tables of the block ``md`` as they were drawn: as
    many rows under the heading, each with as many cells."""
    def shape(part: str) -> list[int]:
        return [line.count("|") for line in part.splitlines() if line.startswith("|")]

    section = text.partition(f"## {HEADING}\n")[2].partition("\n## ")[0]
    return shape(section) == shape(md)


__all__ = ["draw", "stands", "HEADING"]

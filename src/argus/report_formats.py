"""The report formats a user can ask for: the built-in ones (graph/archetypes.py) and those they keep themselves.

A format of one's own is a built-in one with criteria, sections or both, kept under a name in the library's settings
(``/formats save``, the console's New research form). A run is given what the name stands for (``compose.format``,
``compose.criteria``, ``compose.sections``), never the name: changing or deleting a format touches no run."""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
from dataclasses import dataclass

from .graph.archetypes import TEMPLATES
from .graph.run_config import RunConfig, format_names

logger = logging.getLogger("argus.formats")

SETTING = "formats"             # {name: {"format": ..., "criteria": [...], "sections": [...]}}
MAX_KEPT = 20
_CHANGE = asyncio.Lock()        # each change reads all of them and writes them back
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,23}")
LABELS = {"auto": "Auto", "plain": "Prose only", **{name: t["label"] for name, t in TEMPLATES.items()}}
SHOWS = {"auto": "Argus reads the question and the evidence and decides", "plain": "no table, no lists of its own",
         "comparison": "a table, options by criteria", "decision": "the same table, when you have to choose one",
         "tradeoffs": "what speaks for and against each option", "evaluation": "a scorecard: criterion, reading, evidence",
         "system": "a diagram: its parts and what passes between them"}
_ROUND = ("comparison", "tradeoffs", "evaluation", "system")      # the plan card's button: these, the user's own, prose, Auto


def _key(text: str) -> str:
    return re.sub(r"[\s_]+", "-", text.replace("&", " and ").strip().lower())


_BUILT_IN = {**{_key(label): name for name, label in LABELS.items()}, **{_key(name): name for name in LABELS},
             "compare": "comparison", "vs": "comparison", "table": "comparison", "pros": "tradeoffs", "pros-cons": "tradeoffs",
             "trade-offs": "tradeoffs", "evaluate": "evaluation", "sota": "sota_review", "news": "news_update", "prose": "plain",
             "diagram": "system", "architecture": "system", "topology": "system"}


@dataclass(frozen=True)
class Choice:
    format: str = "auto"
    criteria: tuple[str, ...] = ()
    sections: tuple[str, ...] = ()

    @classmethod
    def of(cls, rc: RunConfig) -> Choice:
        return cls(rc.compose.format, tuple(rc.compose.criteria), tuple(rc.compose.sections))

    def overrides(self) -> dict:
        """The run config's overrides that ask for it: none for Auto."""
        wants = {"format": self.format if self.format != "auto" else None, "criteria": list(self.criteria),
                 "sections": list(self.sections)}
        return {f"compose.{k}": v for k, v in wants.items() if v}


OVERRIDES = ("compose.format", "compose.criteria", "compose.sections")


def spelled_out(raw: dict) -> Choice:
    """A format given by its parts; ValueError with the reason when one does not fit."""
    extra = sorted(set(raw) - {"format", "criteria", "sections"})
    if extra or not isinstance(raw.get("format"), str):
        raise ValueError(f"a report format is {{format, criteria, sections}}, not {', '.join(extra) or raw.get('format')!r}")
    if raw["format"] not in LABELS:
        raise ValueError(f"unknown report format {raw['format']!r} (there are {', '.join(LABELS)})")
    if raw.get("criteria") and TEMPLATES.get(raw["format"], {}).get("block") not in ("table", "scorecard"):
        raise ValueError("criteria belong to a table or a scorecard (comparison, decision, evaluation), "
                         f"not to {raw['format']}")
    return Choice(raw["format"], tuple(format_names("criteria", raw.get("criteria") or [])),
                  tuple(format_names("sections", raw.get("sections") or [])))


def resolve(name: str, own: dict[str, Choice]) -> Choice:
    """The format called ``name``: one of the user's own, else a built-in one by its name or its label."""
    key = _key(name)
    if key in own:
        return own[key]
    if key not in _BUILT_IN:
        raise ValueError(f"unknown report format {name!r} (there are {', '.join([*LABELS, *own])})")
    return Choice(_BUILT_IN[key])


def take(words: list[str], own: dict[str, Choice]) -> tuple[Choice, list[str]]:
    """The format ``words`` begin with ("pros and cons Kafka …" too) and the words after it."""
    n = next((n for n in (3, 2) if _key(" ".join(words[:n])) in {*_BUILT_IN, *own}), 1)
    return resolve(" ".join(words[:n]), own), words[n:]


def asked(value: str | dict, own: dict[str, Choice]) -> Choice:
    return spelled_out(value) if isinstance(value, dict) else resolve(value, own)


def label(choice: Choice, own: dict[str, Choice]) -> str:
    for name, kept_ in own.items():
        if kept_ == choice:
            return name
    return describe(choice)


def describe(choice: Choice) -> str:
    return (LABELS[choice.format] + (f" by {', '.join(choice.criteria)}" if choice.criteria else "")
            + (" with its own sections" if choice.sections else ""))


def after(choice: Choice, own: dict[str, Choice]) -> Choice:
    """The next one on the plan card's button."""
    ring = list(dict.fromkeys([Choice(), *map(Choice, _ROUND), *own.values(), Choice("plain")]))
    return ring[(ring.index(choice) + 1) % len(ring)] if choice in ring else Choice()


def listed(own: dict[str, Choice]) -> list[dict]:
    """Every format for the console: Auto and prose, those with a block of their own, the others, the user's."""
    def row(name: str, title: str, c: Choice, mine: bool) -> dict:
        shows = describe(c) if mine else SHOWS.get(name) or f"prose: {' · '.join(t for t, _ in TEMPLATES[name]['sectioned'])}"
        return {"name": name, "label": title, "format": c.format, "criteria": list(c.criteria), "sections": list(c.sections),
                "block": TEMPLATES.get(c.format, {}).get("block"), "own": mine, "shows": shows}

    rows = [row(name, title, Choice(name), False) for name, title in LABELS.items()]
    return [*rows[:2], *sorted(rows[2:], key=lambda r: r["block"] is None), *(row(n, n, c, True) for n, c in own.items())]


# ---------------------------------------------------------------------------
# The user's own, in the library's settings
# ---------------------------------------------------------------------------

async def kept(lib) -> dict[str, Choice]:
    """The user's own formats; one that no longer fits what formats can be is logged and left out."""
    out: dict[str, Choice] = {}
    for name, raw in ((await lib.get_json(SETTING, {})) if lib is not None else {}).items():
        try:
            out[name] = spelled_out(raw)
        except ValueError as e:
            logger.warning("the kept report format %r is not used: %s", name, e)
    return out


async def keep(lib, name: str, choice: Choice) -> str:
    """Store ``choice`` under ``name`` (a format of that name is replaced) → the name as stored."""
    key = _key(name)
    if key in _BUILT_IN:
        raise ValueError(f"{key!r} is a built-in format; choose another name")
    if not _NAME.fullmatch(key):
        raise ValueError("a name has 2 to 24 letters, digits or hyphens")
    if not (choice.criteria or choice.sections):
        raise ValueError(f"a format of your own needs criteria or sections; /format {choice.format} is there already")
    async with _CHANGE:
        stored = await lib.get_json(SETTING, {})
        if key not in stored and len(stored) >= MAX_KEPT:
            raise ValueError(f"{MAX_KEPT} formats are kept already; delete one first")
        await lib.set_json(SETTING, {**stored, key: dataclasses.asdict(choice)})
    return key


async def drop(lib, name: str) -> str | None:
    """Delete the user's format ``name`` → its name as it was stored, None when there is none."""
    key = _key(name)
    async with _CHANGE:
        stored = await lib.get_json(SETTING, {})
        if stored.pop(key, None) is None:
            return None
        await lib.set_json(SETTING, stored)
    return key

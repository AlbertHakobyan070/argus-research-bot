"""What a new run starts with when nothing else is said: the user's own defaults, kept in the library's settings
(docs/superpowers/specs/2026-12-26-recipes-and-settings-design.md).

Read by /research, the 🔎 button under a link and the console's New research form; what the command or the form says
wins. Not by /ask, nor by ``POST /api/runs``, where an absent field means what the API says."""
from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from typing import get_args

from . import report_formats as formats
from .graph.run_config import PRESETS, Web
from .graph.state import DEFAULT_LENGTH, VALID_LENGTHS

logger = logging.getLogger("argus.defaults")

SETTING = "runs.defaults"               # only what differs from Argus's own values
RECENCY = ("d", "w", "m", "y", "any")


@dataclass(frozen=True)
class Defaults:
    length: str = DEFAULT_LENGTH
    depth: str | None = None            # None: the depth that goes with the length
    format: str = "auto"                # a built-in format or one of the user's own, by its name
    web: str = "exa"
    recency: str | None = None          # None: the question decides


def _may_be(own: dict[str, formats.Choice]) -> dict[str, tuple]:
    return {"length": tuple(VALID_LENGTHS), "depth": (None, *PRESETS), "format": (*formats.LABELS, *own),
            "web": get_args(Web), "recency": (None, *RECENCY)}


async def load(lib) -> tuple[Defaults, dict]:
    """The defaults, and those kept values that no longer fit (a format deleted since): Argus's own stand in for them."""
    raw = await lib.get_json(SETTING, {}) if lib is not None else {}
    may_be = _may_be(await formats.kept(lib))
    lost = {key: value for key, value in raw.items() if value not in may_be.get(key, ())}
    if lost:
        logger.warning("defaults for new runs that no longer fit are not used: %s", lost)
    return Defaults(**{key: value for key, value in raw.items() if key not in lost}), lost


async def save(lib, raw: dict) -> Defaults:
    """Keep ``raw`` in place of the defaults there were; what it leaves out is Argus's own. ValueError for a value that
    does not fit, and nothing changes."""
    may_be = _may_be(await formats.kept(lib))
    for key, value in raw.items():
        if key not in may_be:
            raise ValueError(f"there is no default called {key!r} (there are {', '.join(may_be)})")
        if value not in may_be[key]:
            raise ValueError(f"{key} must be one of {', '.join(v for v in may_be[key] if v)}")
    kept, argus = Defaults(**raw), dataclasses.asdict(Defaults())
    await lib.set_json(SETTING, {key: value for key, value in dataclasses.asdict(kept).items() if value != argus[key]})
    return kept


async def start_options(lib, *, length: str = "", web: str | None = None, choice: formats.Choice | None = None) -> dict:
    """``runs.start_run``'s options for a run asked for in the chat: what the command says, else the defaults."""
    said, _ = await load(lib)
    if choice is None:
        choice = formats.resolve(said.format, await formats.kept(lib))
    return {"length": length or said.length, "depth": said.depth, "web": web or said.web,
            "overrides": {**choice.overrides(), **({"recency": said.recency} if said.recency else {})}}

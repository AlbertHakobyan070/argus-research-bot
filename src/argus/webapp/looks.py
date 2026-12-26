"""The console's look, kept in the library's settings: follow Telegram's
light/dark or pin one, a light and a dark theme, and the style (shape and
motion), independent of the colours. ``looks_api`` serves it, ``static/look.js``
applies it."""
from __future__ import annotations

import json
from pathlib import Path

KEY = "console.appearance"
MODES = ("telegram", "light", "dark")
STYLES = ("classic", "cozy")
# the kit's themes plus the imported Noetrix ones (scripts/import_noetrix_themes.py writes the listing)
_NOETRIX = json.loads((Path(__file__).resolve().parent / "static" / "themes-noetrix.json").read_text(encoding="utf-8"))
LIGHT_THEMES = ("ledger", "steel", "solar", "paper", *(t["id"] for t in _NOETRIX if t["mode"] == "light"))
DARK_THEMES = ("dark", "graphite", "slate", "contrast", *(t["id"] for t in _NOETRIX if t["mode"] == "dark"))
DEFAULT = {"mode": "telegram", "light": "ledger", "dark": "dark", "style": "classic"}


async def saved(library) -> dict:
    raw = await library.get_setting(KEY)
    return {**DEFAULT, **(json.loads(raw) if raw else {})}


async def change(library, body: dict) -> dict:
    """The saved look with ``body``'s keys changed; ``ValueError`` for an unknown value, and nothing is saved."""
    cur = await saved(library)
    for key, allowed in (("mode", MODES), ("light", LIGHT_THEMES), ("dark", DARK_THEMES), ("style", STYLES)):
        if key in body:
            if body[key] not in allowed:
                raise ValueError(f"{key} must be one of {', '.join(allowed)}")
            cur[key] = body[key]
    await library.set_setting(KEY, json.dumps(cur))
    return cur

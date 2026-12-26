"""The console's look, kept in the library's settings.

Without anything else it is a light and a dark theme (Telegram's own switch or a pinned one) in the classic or the cozy
style. A look (``check``) goes further: a theme with colours of one's own, a backdrop, buttons, surfaces, shape, type
and motion. One can stand in for the light theme and one for the dark one, and the user keeps their own under a name,
exports and imports them. ``static/looks/looks.json`` lists what there is to choose from, ``looks_api`` serves it,
``static/look.js`` puts it on the page. A look holds only known keys with values from a list, numbers in a range and
``#RRGGBB`` colours: never CSS, an address or markup."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from pathlib import Path

logger = logging.getLogger("argus.looks")

KEY = "console.appearance"
MINE = "console.looks"          # the user's own looks, a list
MAX_KEPT = 40
MAX_NAME = 40
MAX_TEXT = 64 * 1024            # an import
FORMAT, VERSION, CODE = "argus-looks", 1, "argus-look:"
CLASHES = ("both", "replace", "skip")
_CHANGE = asyncio.Lock()        # each change reads all of it and writes it back

_STATIC = Path(__file__).resolve().parent / "static"
LISTING = json.loads((_STATIC / "looks" / "looks.json").read_text(encoding="utf-8"))
# the kit's themes and the looks' own, plus the imported Noetrix ones (scripts/import_noetrix_themes.py)
THEMES = [*LISTING["themes"], *json.loads((_STATIC / "themes-noetrix.json").read_text(encoding="utf-8"))]
LIGHT_THEMES = tuple(t["id"] for t in THEMES if t["mode"] == "light")
DARK_THEMES = tuple(t["id"] for t in THEMES if t["mode"] == "dark")
MODES = ("telegram", "light", "dark")
PARTS = {path: tuple(options) for path, options in LISTING["parts"].items()} | {"theme": LIGHT_THEMES + DARK_THEMES}
STYLES = PARTS["style"]
RANGES = LISTING["ranges"]
PLAIN = LISTING["plain"]        # a look that adds nothing to its theme
COLOURS = ("ground", "panel", "ink", "accent", "accent2")
DEFAULT = {"mode": "telegram", "light": "ledger", "dark": "dark", "style": "classic"}
_PLACES = {"light": LIGHT_THEMES, "dark": DARK_THEMES}
_HEX = re.compile(r"#[0-9A-Fa-f]{6}")


class Taken(ValueError):
    """The user has a look of that name."""


class Missing(LookupError):
    """The user has no look of that name."""


def _missing(name: str) -> Missing:
    return Missing(f'there is no look "{name}"')


def _shown(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 40 else text[:39] + "…"


def _name(value: object) -> str:
    name = " ".join(value.split()) if isinstance(value, str) else ""
    if not 1 <= len(name) <= MAX_NAME or not name.isprintable():
        raise ValueError(f'"name" must have 1 to {MAX_NAME} characters, all of them visible')
    return name


def _hex(value: object) -> str | None:
    return value.upper() if isinstance(value, str) and _HEX.fullmatch(value) else None


def check(raw: object) -> dict:
    """``raw`` as a whole look, with what it leaves out filled up. ``ValueError`` names everything that does not fit."""
    if not isinstance(raw, dict):
        raise ValueError("a look must be an object")
    bad: list[str] = []

    def part(path: str, value: object) -> object:
        if path in PARTS:
            if not (isinstance(value, str) and value in PARTS[path]):
                bad.append(f'"{path}" must be one of {", ".join(PARTS[path])}')
        elif path in RANGES:
            low, high = RANGES[path]
            if type(value) is not int or not low <= value <= high:
                bad.append(f'"{path}" must be a whole number from {low} to {high}, not {_shown(value)}')
        elif path == "name":
            try:
                return _name(value) if value != "" else ""
            except ValueError as e:
                bad.append(str(e))
        elif path == "haptics":
            if type(value) is not bool:
                bad.append(f'"{path}" must be true or false, not {_shown(value)}')
        elif path == "backdrop.colors":
            if isinstance(value, list) and len(value) <= 3 and all(map(_hex, value)):
                return [_hex(c) for c in value]
            bad.append(f'"{path}" takes up to 3 colours like #1A2B3C')
        elif path in ("colors", "backdrop"):
            if not isinstance(value, dict):
                bad.append(f'"{path}" must be an object')
            elif path == "backdrop":
                return whole(value, PLAIN["backdrop"], "backdrop.")
            else:
                bad.extend(f'"colors.{c}" is not a part of a look' for c in value if c not in COLOURS)
                bad.extend(f'"colors.{c}" must be a colour like #1A2B3C, not {_shown(value[c])}'
                           for c in COLOURS if c in value and not _hex(value[c]))
                return {c: _hex(value[c]) for c in COLOURS if c in value}
        return value

    def whole(given: dict, plain: dict, at: str = "") -> dict:
        bad.extend(f'"{at}{key}" is not a part of a look' for key in given if key not in plain)
        return {key: part(at + key, given.get(key, usual)) for key, usual in plain.items()}

    look = whole(raw, PLAIN)
    if bad:
        raise ValueError("; ".join(bad))
    return look


def _named(raw: object) -> dict:
    look = check(raw)
    return {**look, "name": _name(look["name"])}


READY = {r["id"]: {**r, "look": _named(r["look"])} for r in LISTING["ready"]}


# ---------------------------------------------------------------------------
# The look in use
# ---------------------------------------------------------------------------

async def saved(library) -> dict:
    """What the console wears: the four plain keys and, when there is one, ``looks`` with a "light" and a "dark" look.
    A stored look that no longer fits is logged and left out: its theme shows."""
    raw = await library.get_setting(KEY)
    out = {**DEFAULT, **(json.loads(raw) if raw else {})}
    worn = {}
    for place, look in out.pop("looks", {}).items():
        try:
            worn[place] = check(look)
        except ValueError as e:
            logger.warning("the %s look in use is left out: %s: %s", place, e, _shown(look))
    return {**out, "looks": worn} if worn else out


async def change(library, body: dict) -> dict:
    """The saved look with ``body``'s keys changed; ``ValueError`` for an unknown value, and nothing is saved.

    A plain ``light`` or ``dark`` theme takes the look in that place off, ``style`` both; ``looks`` puts looks on, each
    a whole look or a ready-made one's id, None for none. So a whole earlier answer brings that look back."""
    async with _CHANGE:
        cur = await saved(library)
        worn = cur.pop("looks", {})
        for key, allowed in (("mode", MODES), ("light", LIGHT_THEMES), ("dark", DARK_THEMES), ("style", STYLES)):
            if key in body:
                if body[key] not in allowed:
                    raise ValueError(f"{key} must be one of {', '.join(allowed)}")
                cur[key] = body[key]
                worn = {} if key == "style" else {place: look for place, look in worn.items() if place != key}
        given = body.get("looks", {})
        if not isinstance(given, dict) or not given.keys() <= _PLACES.keys():
            raise ValueError('"looks" holds a "light" and a "dark" look')
        for place, look in given.items():
            worn.pop(place, None)
            if look is None:
                continue
            if isinstance(look, str) and look not in READY:
                raise ValueError(f"there is no ready-made look {_shown(look)}")
            look = READY[look]["look"] if isinstance(look, str) else check(look)
            if look["theme"] not in _PLACES[place]:
                other = "dark" if place == "light" else "light"
                raise ValueError(f'"{place}" takes a look on a {place} theme; {look["theme"]} is a {other} one')
            worn[place], cur[place] = look, look["theme"]
        out = {**cur, "looks": worn} if worn else cur
        await library.set_setting(KEY, json.dumps(out))
    return out


# ---------------------------------------------------------------------------
# The user's own looks
# ---------------------------------------------------------------------------

def _fits(stored: list) -> list[dict]:
    out = []
    for raw in stored:
        try:
            out.append(_named(raw))
        except ValueError as e:
            logger.warning("a kept look is left out: %s: %s", e, _shown(raw))
    return out


async def kept(library) -> list[dict]:
    """The user's own looks; one that no longer fits what a look can be stays stored, is logged and left out."""
    return _fits(await library.get_json(MINE, []))


def _place(stored: list, name: str) -> int | None:
    return next((i for i, raw in enumerate(stored) if raw["name"].casefold() == name.casefold()), None)


async def keep(library, raw: object, replace: bool = False) -> list[dict]:
    """Keep a look under its name → all of them. A name in use is ``Taken`` unless the look is to ``replace`` that one."""
    look = _named(raw)
    async with _CHANGE:
        stored = await library.get_json(MINE, [])
        at = _place(stored, look["name"])
        if at is None:
            if len(stored) >= MAX_KEPT:
                raise ValueError(f"{MAX_KEPT} looks are kept already; delete one first")
            stored.append(look)
        elif replace:
            stored[at] = look
        else:
            raise Taken(f'"{look["name"]}" is taken')
        await library.set_json(MINE, stored)
    return _fits(stored)


async def rename(library, name: str, new: object) -> list[dict]:
    new = _name(new)
    async with _CHANGE:
        stored = await library.get_json(MINE, [])
        at = _place(stored, name)
        if at is None:
            raise _missing(name)
        if _place(stored, new) not in (None, at):
            raise Taken(f'"{new}" is taken')
        stored[at] = {**stored[at], "name": new}
        await library.set_json(MINE, stored)
    return _fits(stored)


async def drop(library, name: str) -> list[dict]:
    async with _CHANGE:
        stored = await library.get_json(MINE, [])
        at = _place(stored, name)
        if at is None:
            raise _missing(name)
        del stored[at]
        await library.set_json(MINE, stored)
    return _fits(stored)


# ---------------------------------------------------------------------------
# Export and import
# ---------------------------------------------------------------------------

def _envelope(given: list) -> dict:
    return {"format": FORMAT, "version": VERSION, "looks": given}


def export(given: list) -> str:
    """Looks as a text to keep, send and read back (``read``)."""
    return json.dumps(_envelope([_named(raw) for raw in given]), ensure_ascii=False, indent=1)


def share(raw: object) -> str:
    """One look on one line: the same export without what every look has anyway, as base64."""
    look = _named(raw)
    short = {key: value for key, value in look.items() if value != PLAIN[key]}
    if "backdrop" in short:
        short["backdrop"] = {key: value for key, value in look["backdrop"].items() if value != PLAIN["backdrop"][key]}
    text = json.dumps(_envelope([short]), ensure_ascii=False, separators=(",", ":"))
    return CODE + base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _no_number(word: str) -> None:
    raise ValueError(f"{word} is not JSON")


def read(text: object) -> list[dict]:
    """The looks in an export or a share code. ``ValueError`` says what is wrong and where, one problem a line."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("there is nothing to read")
    if len(text) > MAX_TEXT:
        raise ValueError(f"the text is too long; an export has at most {MAX_TEXT // 1024} KB")
    text = text.strip()
    if text.startswith(CODE):
        code = "".join(text[len(CODE):].split())
        try:
            text = base64.b64decode(code + "=" * (-len(code) % 4), altchars=b"-_", validate=True).decode()
        except ValueError:
            raise ValueError("the share code is damaged; copy the whole line again") from None
    try:
        data = json.loads(text, parse_constant=_no_number)
    except (ValueError, RecursionError):
        raise ValueError("this is not an export of looks") from None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError(f'this is not an export of looks: its "format" must be "{FORMAT}"')
    version, given = data.get("version"), data.get("looks")
    if type(version) is int and version > VERSION:
        raise ValueError(f"a newer Argus wrote this (version {version}); this one reads version {VERSION}")
    if type(version) is not int or version != VERSION:
        raise ValueError(f'"version" must be {VERSION}')
    bad = [f'"{key}" is not a part of an export' for key in data if key not in _envelope([])]
    if not isinstance(given, list) or not 1 <= len(given) <= MAX_KEPT:
        raise ValueError("\n".join([*bad, f'"looks" must be a list of 1 to {MAX_KEPT} looks']))
    out: list[dict] = []
    for n, raw in enumerate(given, 1):
        called = raw.get("name") if isinstance(raw, dict) else None
        where = f"look {n} ({_shown(called)})" if isinstance(called, str) else f"look {n}"
        try:
            look = _named(raw)
            if _place(out, look["name"]) is not None:
                raise ValueError("the name stands in this export twice")
            out.append(look)
        except ValueError as e:
            bad.append(f"{where}: {e}")
    if bad:
        raise ValueError("\n".join(bad))
    return out


def _free(name: str, used: set[str]) -> str:
    n = 2
    while (new := f"{name[:MAX_NAME - len(str(n)) - 1].rstrip()} {n}").casefold() in used:
        n += 1
    return new


async def bring(library, text: object, clash: str = "both", add: bool = False) -> dict:
    """What an import holds and does: ``found`` looks, each "new", "taken" (the user has another look of that name) or
    "same", and the name it is added ``as`` (None: it is not); ``mine``, the user's looks; ``problem``, why it cannot be
    added. With ``add`` all of it is added in one write, or, with a ``ValueError``, nothing."""
    if clash not in CLASHES:
        raise ValueError(f'"clash" must be one of {", ".join(CLASHES)}')
    given = read(text)
    async with _CHANGE:
        stored = await library.get_json(MINE, [])
        after, used = list(stored), {raw["name"].casefold() for raw in [*stored, *given]}
        found = []
        for look in given:
            at = _place(stored, look["name"])
            state = "new" if at is None else "same" if stored[at] == look else "taken"
            name = look["name"] if state != "same" else None
            if state == "taken" and clash == "both":
                name = _free(name, used)
                used.add(name.casefold())
            elif state == "taken" and clash == "skip":
                name = None
            found.append({"look": look, "state": state, "as": name})
            if name is not None and state == "taken" and clash == "replace":
                after[at] = look
            elif name is not None:
                after.append({**look, "name": name})
        more = len(after) - len(stored)
        problem = f"{more} more would make {len(after)}; at most {MAX_KEPT} are kept" if more and len(after) > MAX_KEPT else None
        if add:
            if problem:
                raise ValueError(problem)
            await library.set_json(MINE, after)
    return {"found": found, "mine": _fits(after if add else stored), "problem": problem}

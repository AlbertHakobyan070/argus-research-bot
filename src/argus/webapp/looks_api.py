"""The console's looks over HTTP (``looks`` holds the rules). ``GET /api/me``
carries the look in use, so the console paints it with its first answer."""
from __future__ import annotations

import functools
import re

from aiohttp import web
from telegram.error import TelegramError

from . import looks
from .api import ApiError, _bad, _body, _deps, _ok, _opt


def _refusals(handler):
    """What ``looks`` refuses, as the console's own errors."""
    @functools.wraps(handler)
    async def wrapped(request: web.Request) -> web.Response:
        try:
            return _ok(await handler(request))
        except looks.Taken as e:
            raise ApiError(409, "taken", str(e)) from None
        except looks.Missing as e:
            raise ApiError(404, "not_found", str(e)) from None
        except ValueError as e:
            raise _bad(str(e)) from None
    return wrapped


@_refusals
async def put_appearance(request: web.Request) -> dict:
    return {"appearance": await looks.change(_deps(request).library, await _body(request))}


@_refusals
async def list_looks(request: web.Request) -> dict:
    """What there is to choose from, the ready-made looks and the user's own."""
    return {**looks.LISTING, "themes": looks.THEMES, "ready": list(looks.READY.values()),
            "mine": await looks.kept(_deps(request).library), "max": looks.MAX_KEPT}


@_refusals
async def keep_look(request: web.Request) -> dict:
    body = await _body(request)
    return {"mine": await looks.keep(_deps(request).library, body.get("look"), replace=_opt(body, "replace", bool) or False)}


# a look's name may hold any character, so it is a query parameter, not a part of the path
@_refusals
async def rename_look(request: web.Request) -> dict:
    body = await _body(request)
    return {"mine": await looks.rename(_deps(request).library, request.query.get("name", ""), body.get("name"))}


@_refusals
async def drop_look(request: web.Request) -> dict:
    return {"mine": await looks.drop(_deps(request).library, request.query.get("name", ""))}


def _asked(body: dict) -> list:
    given = _opt(body, "looks", list) or []
    if not 1 <= len(given) <= looks.MAX_KEPT:
        raise ValueError(f'"looks" must be a list of 1 to {looks.MAX_KEPT} looks')
    return given


@_refusals
async def export_looks(request: web.Request) -> dict:
    """Looks as a text to copy, and one look on one line as well."""
    given = _asked(await _body(request))
    return {"text": looks.export(given), "code": looks.share(given[0]) if len(given) == 1 else None}


@_refusals
async def send_looks(request: web.Request) -> dict:
    """Looks as a file to the user's chat: inside Telegram a page cannot start a download everywhere."""
    d, given = _deps(request), _asked(await _body(request))
    text = looks.export(given)
    named = re.sub(r"[^\w-]+", "-", looks.check(given[0])["name"]).strip("-") if len(given) == 1 else ""
    filename = f"argus-look-{named}.json" if named else "argus-looks.json"
    try:
        await d.bot.send_document(chat_id=d.allowed_user_id, document=text.encode(), filename=filename,
                                  caption="Argus looks. To use them again: console, Look, Mine, Bring looks in.")
    except TelegramError as e:
        raise ApiError(502, "send_failed", f"⚠️ send failed: {e}") from None
    return {"sent": filename}


@_refusals
async def import_looks(request: web.Request) -> dict:
    """Without ``add`` only what the text holds and would do."""
    body = await _body(request)
    return await looks.bring(_deps(request).library, body.get("text"), clash=body.get("clash", "both"),
                             add=_opt(body, "add", bool) or False)


def setup(app: web.Application) -> None:
    r = app.router
    r.add_put("/api/appearance", put_appearance)
    r.add_get("/api/looks", list_looks)
    r.add_put("/api/looks", keep_look)
    r.add_patch("/api/looks", rename_look)
    r.add_delete("/api/looks", drop_look)
    r.add_post("/api/looks/export", export_looks)
    r.add_post("/api/looks/send", send_looks)
    r.add_post("/api/looks/import", import_looks)

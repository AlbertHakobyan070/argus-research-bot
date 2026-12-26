"""The console's look over HTTP (``looks`` holds the rules). ``GET /api/me``
carries the saved look, so the console paints it with its first answer."""
from __future__ import annotations

from aiohttp import web

from . import looks
from .api import _bad, _body, _deps, _ok


async def put_appearance(request: web.Request) -> web.Response:
    try:
        return _ok({"appearance": await looks.change(_deps(request).library, await _body(request))})
    except ValueError as e:
        raise _bad(str(e)) from None


def setup(app: web.Application) -> None:
    app.router.add_put("/api/appearance", put_appearance)

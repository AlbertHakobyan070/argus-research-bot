"""The console's Recipes and Settings over HTTP (docs/superpowers/specs/2026-12-26-recipes-and-settings-design.md)."""
from __future__ import annotations

import dataclasses

from aiohttp import web

from .. import run_defaults
from .api import _bad, _body, _deps, _ok


async def put_defaults(request: web.Request) -> web.Response:
    try:
        return _ok({"defaults": dataclasses.asdict(await run_defaults.save(_deps(request).library, await _body(request)))})
    except ValueError as e:
        raise _bad(str(e)) from None


def setup(app: web.Application) -> None:
    app.router.add_put("/api/settings/runs", put_defaults)

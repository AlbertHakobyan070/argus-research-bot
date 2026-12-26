"""The sources of a run that waits at an approval step (``bot/gate_sources.py``), for the Mini App and for a program that
goes through the step in the reader's place.

``GET /api/runs/{id}/sources``                 the list: ``runs.sources_view``
``PUT /api/runs/{id}/sources``                 ``{"left_out": [id, …]}``: every source that has no tick, by its id
``POST /api/runs/{id}/sources``                ``{"items": [{"url"} | {"text", "name"?}, …]}``: add links and notes
``POST /api/runs/{id}/sources/{source}``       ``{"action": "remove" | "retry" | "use" | "read"}``, as its ``moves`` allow

A change answers with the list as it is then (``sources``); an addition also with what became of each item (``items``).
What was added is checked in the background: ask for the list again while a state is ``checking``. Nothing of this
starts the run: Approve or Edit at the plan step, Apply at the report step do. A service token chooses at the plan
step alone; at the report step it may read the list."""
from __future__ import annotations

from typing import Any

from aiohttp import web

from .api import DEPS, USER, ApiError, _bad, _body, _ok, _outcome, _row

MAX_ITEMS, MAX_LEFT_OUT = 50, 500       # of one request; the driver has its own limit for a run
_BODY_BYTES = 8 << 20                   # a note of ``additions.NOTE_MAX`` characters on its way, beside aiohttp's 1 MB
_ACTIONS = ("remove", "retry", "use", "read")


async def _view(request: web.Request, *, change: bool = True) -> dict:
    d, run_id = request.app[DEPS], request.match_info["id"]
    view = await d.runs.sources_view(run_id)
    if view is None:
        await _row(d, run_id)
        raise ApiError(409, "refused", f"Run {run_id} is not waiting at an approval step, so its sources cannot be changed now.")
    if change and request[USER].service and view["gate"] != "plan":
        raise ApiError(409, "refused", "A service token chooses sources at the plan step only.")
    return view


async def _changed(request: web.Request, out: Any) -> web.Response:
    if out.code != "updated":
        return _outcome(out)
    return _ok({"outcome": out.code, "message": out.text, "run_id": out.run_id, "items": list(out.items),
                "sources": await request.app[DEPS].runs.sources_view(out.run_id)})


async def get_sources(request: web.Request) -> web.Response:
    return _ok(await _view(request, change=False))


async def put_sources(request: web.Request) -> web.Response:
    left = (await _body(request)).get("left_out")
    if not isinstance(left, list) or len(left) > MAX_LEFT_OUT or not all(isinstance(i, str) for i in left):
        raise _bad(f"left_out must be a list of source ids, at most {MAX_LEFT_OUT}")
    await _view(request)
    return await _changed(request, await request.app[DEPS].runs.choose_sources(request.match_info["id"], left))


async def post_sources(request: web.Request) -> web.Response:
    items = (await _body(request.clone(client_max_size=_BODY_BYTES))).get("items")
    if not isinstance(items, list) or not 0 < len(items) <= MAX_ITEMS:
        raise _bad(f"items must be a list of 1 to {MAX_ITEMS} links and notes")
    for item in items:
        if (not isinstance(item, dict) or set(item) not in ({"url"}, {"text"}, {"text", "name"})
                or not all(isinstance(v, str) for v in item.values())):
            raise _bad('each item must be {"url"}, or {"text"} with the "name" of its file')
    await _view(request)
    return await _changed(request, await request.app[DEPS].runs.add_sources(request.match_info["id"], items))


async def post_source(request: web.Request) -> web.Response:
    action = (await _body(request)).get("action")
    if action not in _ACTIONS:
        raise _bad(f"action must be one of {', '.join(_ACTIONS)}")
    await _view(request)
    run_id, source = request.match_info["id"], request.match_info["source"]
    return await _changed(request, await request.app[DEPS].runs.source_action(run_id, source, action))


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/runs/{id}/sources", get_sources)
    r.add_put("/api/runs/{id}/sources", put_sources)
    r.add_post("/api/runs/{id}/sources", post_sources)
    r.add_post("/api/runs/{id}/sources/{source}", post_source)

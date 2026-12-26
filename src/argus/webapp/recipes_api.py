"""The console's Recipes and Settings over HTTP (docs/superpowers/specs/2026-12-26-recipes-and-settings-design.md)."""
from __future__ import annotations

import dataclasses
import json

from aiohttp import web

from .. import report_formats as formats
from .. import run_defaults
from ..engines import registry
from ..graph.archetypes import TEMPLATES
from ..graph.run_config import PRESETS, RunConfig
from ..graph.state import VALID_LENGTHS
from . import recipes
from .api import ApiError, _bad, _body, _deps, _ok, _row

_REPORTS = 200          # of the newest runs looked through for finished reports


async def get_recipes(request: web.Request) -> web.Response:
    d = _deps(request)
    runs = await d.library.list_runs(limit=_REPORTS, exclude_origin=d.service_origin)
    return _ok(recipes.catalogue(await formats.kept(d.library), runs))


def _one_of(request: web.Request, name: str, allowed, default: str) -> str:
    value = request.query.get(name) or default
    if value not in allowed:
        raise _bad(f"{name} must be one of {', '.join(allowed)}")
    return value


def _exa_usd(rc: RunConfig) -> float | None:
    """At most this much for Exa; None without a price: a broken engines file is said on the Engines page."""
    if "exa" not in rc.search.providers_enabled:
        return 0
    try:
        return rc.exa_cost_estimate_usd(registry.current_config().pricing.exa)
    except registry.EngineConfigError:
        return None


async def get_recipe(request: web.Request) -> web.Response:
    """The configuration behind a format, a length, a depth (none: the usual one) and a web mode, and what comes of it."""
    lib = _deps(request).library
    own, name = await formats.kept(lib), request.query.get("format") or "auto"
    length, way = _one_of(request, "length", VALID_LENGTHS, "short"), _one_of(request, "web", ("exa", "free"), "exa")
    normal = RunConfig.default_depth(length)
    depth = _one_of(request, "depth", tuple(PRESETS), normal)
    try:
        choice = formats.resolve(name, own)
    except ValueError as e:
        raise _bad(str(e)) from None
    rc = recipes.configuration(length, depth, way, choice)
    told = {"length": length, "depth": depth if depth != normal else None, "web": way if way != "exa" else None,
            "format": name if name != "auto" else None}
    in_chat, _ = await run_defaults.load(lib)
    lacks = [f"The chat has no word for the depth: set it to {depth.capitalize()} on the plan card."] if depth != (in_chat.depth or normal) else []
    if in_chat.recency:
        lacks.append("The time window of your defaults goes with it: 🕒 on the plan card changes that.")
    return _ok({
        "length": length, "depth": depth, "web": way, "parts": recipes.parts(choice, length),
        "sample": recipes.sample(TEMPLATES.get(choice.format, {}).get("block")),
        "settings": recipes.rows(recipes.values(rc), recipes.usual(length)), "exa_usd": _exa_usd(rc),
        "use": {key: value for key, value in told.items() if value},
        "command": f"/research /{way} /length {length} /format {name}", "command_lacks": " ".join(lacks)})


async def get_run_config(request: web.Request) -> web.Response:
    d, run_id = _deps(request), request.match_info["id"]
    row = await _row(d, run_id)
    if not row.get("config_json"):
        raise ApiError(404, "no_config", "This run was made before Argus kept the settings of a run.")
    kept = json.loads(row["config_json"])
    return _ok({"length": kept["length"], "depth": kept["depth"], "web": kept.get("web", "exa"),
                "label": recipes.made_with(kept, row.get("archetype"), await formats.kept(d.library))["label"],
                "settings": recipes.rows(recipes.values(kept), recipes.usual(kept["length"])), "use": recipes.use(kept)})


async def put_defaults(request: web.Request) -> web.Response:
    try:
        return _ok({"defaults": dataclasses.asdict(await run_defaults.save(_deps(request).library, await _body(request)))})
    except ValueError as e:
        raise _bad(str(e)) from None


def setup(app: web.Application) -> None:
    app.router.add_get("/api/recipes", get_recipes)
    app.router.add_get("/api/recipes/config", get_recipe)
    app.router.add_get("/api/runs/{id}/config", get_run_config)
    app.router.add_put("/api/settings/runs", put_defaults)

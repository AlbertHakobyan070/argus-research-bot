"""The console's JSON API (v4 spec §2.7): a thin layer over the run driver.

Every action calls ``bot/runs.py`` with ``actor="webapp"`` (``"service"``
for the service token; the driver
takes the run's lock, claims it, attaches an untracked run resting at a
gate, and edits the Telegram gate message); its ``Outcome`` maps to HTTP:
``busy`` / ``already_running`` / ``refused`` → 409, ``not_found`` → 404,
anything else listed in ``_SUCCESS`` → 200 ``{outcome, message, run_id}``.
Views read the library and the driver (``tracked``, ``snapshot``,
``plan_payload``, the bus), never the graph per row. Report files are
served only through the run's ``report_paths``, contained in
``reports_root``. Every error is ``{"error": {"code", "message"}}``.

A service token (``Authorization: Bearer``, ``Deps.service_token``) lets
another program start runs and read and act on them: only on
``_SERVICE_ROUTES``, only with a Host in ``service_hosts``, and only on the
runs it started (``origin`` = ``service_origin``; any other run is 404). A
known ``external_ref`` answers 200 ``existing`` with its run.
"""
from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiohttp import ClientError, ClientPayloadError, ClientSession, ClientTimeout, web
from pydantic import ValidationError
from telegram.error import TelegramError
from yarl import URL

from .. import __version__, guests, run_defaults, updates
from .. import report_formats as formats
from ..engines import fetchers, registry
from ..engines.registry import EngineConfigError
from ..engines.schema import ProfileOverrides, TranscriberConfig
from ..graph.run_config import FREE_FETCH_CHAIN, PRESETS, FetchConfig, RunConfig
from ..graph.state import VALID_LENGTHS
from ..tools import refresh_report
from . import looks, render
from .auth import AuthError, AuthUser, validate_init_data, validate_service_token

logger = logging.getLogger("argus.webapp")


@dataclass
class Deps:
    """What the API runs on: the driver (``bot/runs.py``, or a fake), the
    library, the bot (Send to chat), the PTB ``bot_data`` (console health)
    and the auth settings."""
    runs: Any
    library: Any
    bot: Any
    bot_data: dict
    bot_token: str
    allowed_user_id: int
    max_age_s: float
    reports_root: Path
    settings: Any = None             # config.Settings: the vault roots the media routes write to and serve from
    service_token: str = ""          # "": no Bearer is accepted
    service_hosts: frozenset[str] = frozenset()   # the Host headers a Bearer is accepted with
    service_origin: str = "api"      # the origin of the service's runs, the only runs it sees
    media_only: bool = False         # no address of a run, an engine or a model is registered
    guest: bool = False              # a guest's console (guests.py): none of media, none of the updates
    guests: Path | None = None       # the list of whose requests are answered by a console of their own


DEPS = web.AppKey("deps", Deps)
USER = web.RequestKey("user", AuthUser)

_HTTP = {"busy": 409, "already_running": 409, "refused": 409, "not_found": 404}
BODY_BYTES = 8 << 20                                  # the largest body: a note (sources_api.py), beside aiohttp's 1 MB
PASS_ON_S = 50                      # for a guest's console to answer; a stopping server waits a minute for its requests
ANSWER_BYTES = 64 << 20             # of a guest's console, held in memory; far more than a report
_PASSED_ON = "X-Argus-Passed-On"
_SUCCESS = frozenset({"started", "existing", "updated", "attached", "delivered", "draining", "cancelled"})
_AWAITING = {"awaiting_plan": "plan", "awaiting_report": "report"}
_ROW_KEYS = ("run_id", "thread_id", "topic", "length", "depth", "archetype", "status", "origin", "created_at",
             "updated_at", "report_dir", "exa_usd")
_FILES = ("md", "pdf", "evidence")                    # report_paths keys the console may read or send
_ENGINES_KEYS = frozenset({"active_profile", "overrides", "transcriber"})
_OVERRIDE_KEYS = frozenset({"tiers", "roles"})
_AUTH_MESSAGES = {
    "missing_field": "missing or incomplete Telegram initData — open the console from the Argus menu button",
    "hash_mismatch": "initData signature mismatch — reopen the console from the Argus menu button",
    "expired": "session expired — reopen from the menu button",
    "wrong_user": "this console belongs to another Telegram user",
    "wrong_host": "a service token is not accepted on this host",
    "bad_token": "invalid service token",
    "not_allowed": "this route does not accept a service token",
}
# What a service token may call: start, read, approve / edit / cancel and choose the sources at the plan
# gate, cancel. Never Send (POST .../report delivers to the owner's chat) nor anything else.
_SERVICE_ROUTES = frozenset({("POST", "/api/runs"), ("GET", "/api/runs/{id}"), ("GET", "/api/runs/{id}/events"),
                             ("GET", "/api/runs/{id}/evidence"), ("GET", "/api/runs/{id}/report"),
                             ("POST", "/api/runs/{id}/plan"), ("POST", "/api/runs/{id}/cancel"),
                             ("GET", "/api/runs/{id}/sources"), ("PUT", "/api/runs/{id}/sources"),
                             ("POST", "/api/runs/{id}/sources"), ("POST", "/api/runs/{id}/sources/{source}")})
_START_OPTIONS = {"notify_chat": bool, "external_ref": str, "auto_approve_plan": bool, "auto_send_report": bool}
_EXTERNAL_REF = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_FIELD_NAME = re.compile(r"[A-Za-z0-9_]{1,32}")
_MAX_LOGGED_FIELDS = 10
_dumps = functools.partial(json.dumps, default=str, ensure_ascii=False)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": {"code": code, "message": message}}, status=status, dumps=_dumps)


def _ok(data: Any) -> web.Response:
    return web.json_response(data, dumps=_dumps)


def _field_names(fields: tuple[str, ...]) -> str:
    """The initData field names for a log line: only plain names (a key is
    attacker-chosen, so no newline or other text can forge a line), at
    most ``_MAX_LOGGED_FIELDS``, the rest counted."""
    plain = [f for f in fields if _FIELD_NAME.fullmatch(f)][:_MAX_LOGGED_FIELDS]
    other = len(fields) - len(plain)
    return (", ".join(plain) + (f" +{other} other" if other else "")).strip() or "none"


def _bad(message: str) -> ApiError:
    return ApiError(400, "bad_request", message)


# ---------------------------------------------------------------------------
# middlewares
# ---------------------------------------------------------------------------

@web.middleware
async def errors(request: web.Request, handler) -> web.StreamResponse:
    """Every failure under ``/api`` as the error JSON: ours, an engines
    config refusal (400 with its text), a bad body, aiohttp's own (404,
    405), and anything else (500, logged with its traceback)."""
    try:
        return await handler(request)
    except ApiError as e:
        return _error(e.status, e.code, e.message)
    except EngineConfigError as e:
        return _error(400, "engine_config", str(e))
    except ValidationError as e:
        return _error(400, "bad_request", str(e))
    except web.HTTPException as e:
        if not request.path.startswith("/api") or e.status < 400:
            raise
        return _error(e.status, e.reason.lower().replace(" ", "_"), e.reason)
    except Exception:
        logger.exception("webapp: %s %r failed", request.method, request.path)
        return _error(500, "internal", "internal error — see the bot log")


@web.middleware
async def auth(request: web.Request, handler) -> web.StreamResponse:
    """``/api/*`` needs ``Authorization: tma <initData>``, or, with a service
    token set, ``Bearer <token>`` (module docstring). A refusal logs the
    reason code and the names of the fields present — never a value, the
    header or the token. The source IP is never trusted (tunnel traffic
    arrives from loopback). A request of a guest goes on to their own console:
    everybody opens the same address."""
    if not request.path.startswith("/api"):
        return await handler(request)
    d = request.app[DEPS]
    scheme, _, credential = request.headers.get("Authorization", "").partition(" ")
    try:
        if scheme == "Bearer" and d.service_token:
            user = _service_user(request, d, credential)
        elif scheme != "tma" or not credential:
            raise AuthError("missing_field")
        else:
            user = validate_init_data(credential, d.bot_token, d.allowed_user_id, d.max_age_s)
    except AuthError as e:
        if (e.user_id is not None and _PASSED_ON not in request.headers  # a list with our own port would go round
                and (guest := guests.find(d.guests, e.user_id)) is not None):
            return await _pass_on(request, guest.port)
        logger.warning("webapp: %s %r refused: %s (fields present: %s)", request.method, request.path, e.code,
                       _field_names(e.fields))
        code = "missing_field" if e.code == "wrong_host" else e.code    # the public side cannot tell it is on
        return _error(e.status, code, _AUTH_MESSAGES[code])
    request[USER] = user
    run_id = request.match_info.get("id")
    if user.service and run_id is not None:
        row = await d.library.get_run(run_id)
        if row is None or row.get("origin") != d.service_origin:
            return _error(404, "not_found", f"no run {run_id}")
    return await handler(request)


async def _pass_on(request: web.Request, port: int) -> web.Response:
    """The answer of a guest's console on this machine, which checks the initData once more, for its own person. What
    comes from there is not trusted: a program that has taken it over must not hold up or fill the owner's."""
    body = await request.clone(client_max_size=BODY_BYTES).read()
    url = URL.build(scheme="http", host="127.0.0.1", port=port, path=request.rel_url.raw_path,
                    query_string=request.rel_url.raw_query_string, encoded=True)
    headers = {_PASSED_ON: "1"} | {k: request.headers[k] for k in ("Authorization", "Content-Type")
                                   if k in request.headers}
    try:
        async with (ClientSession(timeout=ClientTimeout(total=PASS_ON_S), auto_decompress=False) as session,
                    session.request(request.method, url, headers=headers, data=body or None,
                                    allow_redirects=False) as r):                               # it goes nowhere else
            answer = bytearray()
            async for part in r.content.iter_any():
                answer += part
                if len(answer) > ANSWER_BYTES:
                    raise ClientPayloadError("too long")
            return web.Response(status=r.status, body=bytes(answer), headers={"Content-Type": r.headers["Content-Type"]})
    except (ClientError, TimeoutError) as e:
        logger.warning("webapp: the console of a guest on port %s does not answer (%s)", port, type(e).__name__)
        raise ApiError(502, "not_running", "your Argus does not answer just now — try again in a minute") from None


def _service_user(request: web.Request, d: Deps, token: str) -> AuthUser:
    """The service principal: the Host first (the tunnel's own never matches), then the token, then the route."""
    if request.host.lower() not in d.service_hosts:
        raise AuthError("wrong_host")
    user = validate_service_token(token, d.service_token)
    resource = request.match_info.route.resource
    if (request.method, resource.canonical if resource is not None else None) not in _SERVICE_ROUTES:
        raise AuthError("not_allowed")
    return user


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _deps(request: web.Request) -> Deps:
    return request.app[DEPS]


async def _body(request: web.Request) -> dict:
    if not request.can_read_body:
        return {}
    try:
        body = await request.json()
    except ValueError as e:
        raise _bad(f"the body is not JSON ({e})") from None
    if not isinstance(body, dict):
        raise _bad("the body must be a JSON object")
    return body


def _opt(body: dict, key: str, kind: type = str):
    value = body.get(key)
    if value is not None and not isinstance(value, kind):
        raise _bad(f"{key} must be a {kind.__name__}")
    return value


def _service_refuses(request: web.Request, body: dict, keys: tuple[str, ...], what: str) -> None:
    """The service principal may not set ``keys`` (present at all) at ``what``."""
    got = [k for k in keys if k in body]
    if request[USER].service and got:
        raise _bad(f"not accepted from a service token at {what}: {', '.join(got)}")


def _actor(request: web.Request) -> str:
    """Who acts, for the driver's events and gate edits: the console, or the service token."""
    return "service" if request[USER].service else "webapp"


def _int_query(request: web.Request, key: str, default: int, lo: int, hi: int) -> int:
    raw = request.query.get(key)
    try:
        value = default if raw is None else int(raw)
    except ValueError:
        raise _bad(f"{key} must be an integer") from None
    if not lo <= value <= hi:
        raise _bad(f"{key} must be between {lo} and {hi}")
    return value


def _outcome(out) -> web.Response:
    """A driver ``Outcome`` as HTTP (module docstring)."""
    if out.code in _HTTP:
        return _error(_HTTP[out.code], out.code, out.text)
    if out.code not in _SUCCESS:
        raise RuntimeError(f"run driver returned an unknown outcome {out.code!r}")
    return _ok({"outcome": out.code, "message": out.text, "run_id": out.run_id})


async def _row(d: Deps, run_id: str) -> dict:
    row = await d.library.get_run(run_id)
    if row is None:
        raise ApiError(404, "not_found", f"no run {run_id}")
    return row


def _run_json(row: dict, *, in_flight: bool, stage: str | None, awaiting: str | None) -> dict:
    return {**{k: row.get(k) for k in _ROW_KEYS}, "stage": stage or None, "awaiting": awaiting,
            "in_flight": in_flight}


def _checked_path(raw: str, root: Path) -> tuple[Path, bool, bool]:
    """``raw`` resolved (symlinks and ``..`` included), whether it lies in
    ``root``, whether it is a file (filesystem calls: run in a thread)."""
    path = Path(raw).resolve()
    return path, path.is_relative_to(root.resolve()), path.is_file()


async def _report_file(d: Deps, run_id: str, key: str, snap: dict | None = None) -> Path:
    """The run's registered ``report_paths[key]`` (in ``snap``, its snapshot), if it lies in reports_root and exists."""
    snap = snap or await d.runs.snapshot(run_id)
    if snap is None:
        raise ApiError(404, "not_found", f"no run {run_id}")
    raw = (snap["values"].get("report_paths") or {}).get(key)
    if not raw:
        raise ApiError(404, "not_found", f"run {run_id} has no {key} file yet")
    path, inside, exists = await asyncio.to_thread(_checked_path, raw, d.reports_root)
    if not inside:
        logger.warning("webapp: run %r: its %s path is outside reports_root; refused", run_id, key)
        raise ApiError(404, "not_found", f"the {key} file of run {run_id} is outside reports_root")
    if not exists:
        raise ApiError(404, "not_found", f"the {key} file of run {run_id} is missing on disk ({path.name})")
    return path


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------

async def me(request: web.Request) -> web.Response:
    d, user = _deps(request), request[USER]
    try:
        profile = registry.current_config().active_profile
    except EngineConfigError:
        profile = None                               # no engines config loaded: GET /api/engines says why
    return _ok({"user": {"id": user.id, "first_name": user.first_name},
                "bot": {"allowed_user_id": d.allowed_user_id, "active_profile": profile,
                        "public_url": d.bot_data.get("webapp_public_url") or None,
                        "console_ok": d.bot_data.get("webapp_ok") is True, "version": __version__, "guest": d.guest},
                "appearance": await looks.saved(d.library)})


async def list_runs(request: web.Request) -> web.Response:
    """The library rows plus the in-flight registry: ``in_flight`` is a live
    drive, ``awaiting`` the library's gate status while none runs."""
    d = _deps(request)
    limit = _int_query(request, "limit", 20, 1, 200)
    origin = request.query.get("origin")
    if origin not in (None, "all"):
        raise _bad("origin must be all (absent: the service token's runs are hidden)")
    tracked = d.runs.tracked()
    out = []
    for row in await d.library.list_runs(limit=limit, exclude_origin=None if origin == "all" else d.service_origin):
        h = tracked.get(row["run_id"])
        live = bool(h is not None and h.live)
        out.append(_run_json(row, in_flight=live, stage=h.stage if h is not None else None,
                             awaiting=None if live else _AWAITING.get(row.get("status"))))
    return _ok({"runs": out})


async def get_run(request: web.Request) -> web.Response:
    d, run_id = _deps(request), request.match_info["id"]
    row = await _row(d, run_id)
    snap = await d.runs.snapshot(run_id)
    if snap is None:
        raise ApiError(404, "not_found", f"no run {run_id}")
    v = snap["values"]
    return _ok({
        "run": _run_json(row, in_flight=snap["in_flight"], stage=snap["stage"], awaiting=snap["awaiting"]),
        "snapshot": {
            "next": snap["next"],
            "counts": {k: len(v.get(k) or []) for k in ("sources", "fetched", "evidence", "findings")},
            "coverage": v.get("coverage") or {},
            "run_config": v.get("run_config"),
            "engines_summary": registry.summarize_calls(v.get("model_calls") or [], v.get("errors") or [],
                                                        exa_usd=row.get("exa_usd")),
            "panel_verdict": v.get("panel_verdict"),
            "report_paths": v.get("report_paths") or {},
            # the plan card's data: same knobs, same Exa estimate
            "plan": await d.runs.plan_payload(run_id, service=request[USER].service),
            "compose_runs": v.get("compose_runs") or 0,
            "gap_waves": v.get("gap_waves") or 0,
        },
        "pending_sources": await d.library.pending_sources(run_id),   # queued by /append or the media library
        "last_seq": snap["last_seq"],
    })


async def events(request: web.Request) -> web.Response:
    d, run_id = _deps(request), request.match_info["id"]
    after = _int_query(request, "after", 0, 0, 2**62)
    await _row(d, run_id)
    return _ok({"events": [dataclasses.asdict(e) for e in d.runs.bus.since(run_id, after)],
                "last_seq": d.runs.bus.last_seq(run_id)})


async def report(request: web.Request) -> web.Response:
    d, run_id = _deps(request), request.match_info["id"]
    if request.query.get("format", "html") != "html":
        raise _bad("format must be html")
    await _row(d, run_id)
    path = await _report_file(d, run_id, "md")
    text = await asyncio.to_thread(path.read_text, encoding="utf-8")
    html = await asyncio.to_thread(render.render_report, text)
    return web.Response(text=html, content_type="text/html", charset="utf-8")


async def evidence(request: web.Request) -> web.Response:
    """evidence.json as it is; with ``?format=html`` (the console), a title or a quote
    that holds a formula also as ``title_html`` / ``quote_html``, for KaTeX."""
    d, run_id = _deps(request), request.match_info["id"]
    await _row(d, run_id)
    path = await _report_file(d, run_id, "evidence")
    body = await asyncio.to_thread(path.read_bytes)
    if request.query.get("format") == "html":
        body = await asyncio.to_thread(_marked_evidence, body)
    return web.Response(body=body, content_type="application/json")


def _marked_evidence(raw: bytes) -> bytes:
    doc = json.loads(raw)
    for item, key in [*((s, "title") for s in doc.get("sources") or []),
                      *((c, "quote") for n in doc.get("notes") or [] for c in n.get("claims") or [])]:
        if marked := render.with_formulas(item.get(key) or ""):
            item[f"{key}_html"] = marked
    return json.dumps(doc, ensure_ascii=False).encode()


async def send(request: web.Request) -> web.Response:
    """Send to chat: the bot sends the chosen report files to the run's chat
    (downloads cannot carry the Authorization header). Every file is checked
    before the first is sent, and an older report's formulas are written and
    drawn as a new one's are (a failure there is part of the answer, and holds
    no file back); nothing about the run changes."""
    from ..bot.common import _send_md_doc            # lazy: bot.app imports the webapp
    d, run_id = _deps(request), request.match_info["id"]
    what = (await _body(request)).get("what")
    if not isinstance(what, list) or not what or any(w not in _FILES for w in what):
        raise _bad(f"what must be a non-empty list of {', '.join(_FILES)}")
    row = await _row(d, run_id)
    snap = await d.runs.snapshot(run_id)                # one look: a Revise may register the next report meanwhile
    paths = [await _report_file(d, run_id, key, snap) for key in dict.fromkeys(what)]
    note = ""
    if "md" in what or "pdf" in what:
        try:                            # the folder as registered: resolved, a file that is a link no longer shows it
            folder = Path(snap["values"]["report_paths"][what[0]]).parent
            if problems := await asyncio.to_thread(refresh_report, folder, title=row["topic"], pdf="pdf" in what):
                note = f" ⚠️ report.pdf shows as source what it could not draw: {'; '.join(problems)}"
        except Exception as e:
            logger.exception("webapp: run %r: the report's formulas could not be brought up to date", run_id)
            note = f" ⚠️ The report's formulas could not all be brought up to date, and the files went as they are now: {e}"
    sent: list[str] = []
    try:
        for path in paths:
            await _send_md_doc(d.bot, row["chat_id"], path, caption=f"Argus report {run_id} — {path.name}")
            sent.append(path.name)
    except TelegramError as e:
        logger.warning("webapp: run %r: send to chat failed after %d file(s): %s", run_id, len(sent), e)
        raise ApiError(502, "send_failed", f"⚠️ send failed after {len(sent)} file(s): {e}") from None
    return _ok({"outcome": "sent", "message": f"Sent {', '.join(sent)} to the chat.{note}", "sent": sent})


async def _asked_format(request: web.Request, value: Any) -> formats.Choice:
    """A format by its name or by its parts ({format, criteria, sections}); one that does not fit is a 400. A
    service token knows the built-in names alone: those the owner keeps are the owner's."""
    if not isinstance(value, (str, dict)):
        raise _bad("format must be a name or an object")
    try:
        return formats.asked(value, {} if request[USER].service else await formats.kept(_deps(request).library))
    except ValueError as e:
        raise _bad(str(e)) from None


async def start_run(request: web.Request) -> web.Response:
    d, body = _deps(request), await _body(request)
    topic = body.get("topic")
    if not isinstance(topic, str) or not topic.strip():
        raise _bad("topic must be a non-empty string")
    _service_refuses(request, body, ("overrides", "engines_profile"), "start")
    knobs = {k: _opt(body, k) for k in ("length", "depth", "engines_profile", "web")}
    if knobs["web"] not in (None, "exa", "free"):
        raise _bad("web must be 'exa' or 'free'")
    overrides = dict(_opt(body, "overrides", dict) or {})
    recency = _opt(body, "recency")
    if recency is not None:
        overrides["recency"] = recency                   # an overridable root of RunConfig
    if body.get("format") is not None:
        overrides.pop("compose.format", None)            # "auto" asks for none
        overrides.update((await _asked_format(request, body["format"])).overrides())
    options = {k: _opt(body, k, kind) for k, kind in _START_OPTIONS.items()}
    if options["external_ref"] is not None and not _EXTERNAL_REF.fullmatch(options["external_ref"]):
        raise _bad("external_ref must be 1-128 characters of A-Z, a-z, 0-9, '.', '_', ':' or '-'")
    user = request[USER]
    out = await d.runs.start_run(chat_id=d.allowed_user_id, user_id=user.id, topic=topic.strip(),
                                 **{k: v for k, v in knobs.items() if v is not None}, overrides=overrides,
                                 origin=d.service_origin if user.service else "webapp",
                                 **{k: v for k, v in options.items() if v is not None})
    return _outcome(out)


async def plan_action(request: web.Request) -> web.Response:
    d, run_id, body = _deps(request), request.match_info["id"], await _body(request)
    action = body.get("action")
    if action == "approve":
        _service_refuses(request, body, ("length", "depth", "engines_profile"), "approve")
        knobs = {k: _opt(body, k) for k in ("length", "depth", "engines_profile")}
        if body.get("format") is not None:
            knobs["report_format"] = dataclasses.asdict(await _asked_format(request, body["format"]))
        return _outcome(await d.runs.approve_plan(run_id, actor=_actor(request), **knobs))
    if action == "edit":
        feedback = _opt(body, "feedback")
        if feedback is None:
            raise _bad("edit needs feedback")
        return _outcome(await d.runs.edit_plan(run_id, feedback, actor=_actor(request)))
    if action == "cancel":
        return _outcome(await d.runs.cancel_run(run_id, actor=_actor(request)))
    raise _bad("action must be approve, edit or cancel")


async def report_action(request: web.Request) -> web.Response:
    d, run_id, body = _deps(request), request.match_info["id"], await _body(request)
    action = body.get("action")
    if action not in ("send", "apply", "extend", "revise", "cancel"):
        raise _bad("action must be send, apply, extend, revise or cancel")
    feedback = _opt(body, "feedback")
    return _outcome(await d.runs.report_action(run_id, action, feedback=feedback, actor="webapp"))


async def cancel(request: web.Request) -> web.Response:
    d, run_id = _deps(request), request.match_info["id"]
    return _outcome(await d.runs.cancel_run(run_id, actor=_actor(request)))


async def continue_run(request: web.Request) -> web.Response:
    """Continue, as ``/continue``: a finished run is extended with its
    pending appended sources (append-only, no new searches) or a fresh
    search pass; a stopped one resumes; one at a gate is re-attached. The
    next report gate marks each append, naming failures in the chat."""
    from ..bot.common import _safe_send                     # lazy: bot.app imports the webapp
    from ..bot.history import appends_marker, pending_appends
    d, run_id = _deps(request), request.match_info["id"]
    row = await _row(d, run_id)
    graph = d.bot_data.get("graph")
    if graph is None:
        raise ApiError(409, "refused", "the bot is not fully initialized (no graph) — restart it")
    pending, appended = await pending_appends(d.library, run_id)

    async def reply(text: str) -> None:
        await _safe_send(d.bot, row["chat_id"], text, parse_mode=None)

    on_report = appends_marker(d.library, graph, {"configurable": {"thread_id": row["thread_id"]}}, run_id,
                               pending, appended, reply)
    return _outcome(await d.runs.continue_run(row, chat_id=row["chat_id"], appended=appended, on_report=on_report))


async def _engines_body(d: Deps) -> dict:
    cfg = registry.current_config()
    config = cfg.model_dump(mode="json")
    for prov in config["providers"].values():
        env = prov.pop("api_key_env")
        prov["api_key"] = {"env": env, "present": bool(os.environ.get(env)) if env else None}
    try:
        snap = (await registry.active_snapshot()).model_dump(mode="json")
        validation = {"ok": True, "errors": []}
    except EngineConfigError as e:
        snap, validation = None, {"ok": False, "errors": [str(e)]}
    mtd = await d.library.exa_usd_month_to_date() if d.library is not None else None
    fetch = {"rungs": await asyncio.to_thread(fetchers.status),     # blocking: the Playwright driver, once
             "chains": {"exa": fetchers.available_chain(FetchConfig().chain),
                        "free": fetchers.available_chain(FREE_FETCH_CHAIN)}}
    return {"config": config, "active_profile": cfg.active_profile, "snapshot": snap, "validation": validation,
            "exa_month_to_date_usd": mtd, "fetch": fetch}


async def get_engines(request: web.Request) -> web.Response:
    return _ok(await _engines_body(_deps(request)))


async def put_engines(request: web.Request) -> web.Response:
    """Per-profile tier/role overrides, the transcriber, the active profile —
    through ``registry.set_*`` (validated before it persists). One change
    per request (one part, overrides for one profile), so a request is
    applied whole or not at all. Provider definitions are file-only: any
    other key is refused before anything changes."""
    d, body = _deps(request), await _body(request)
    extra = sorted(set(body) - _ENGINES_KEYS)
    overrides = _opt(body, "overrides", dict) or {}
    for profile, ov in overrides.items():
        if not isinstance(ov, dict):
            raise _bad(f"overrides.{profile} must be an object")
        extra += [f"overrides.{profile}.{k}" for k in sorted(set(ov) - _OVERRIDE_KEYS)]
    if extra:
        raise _bad(f"not editable here: {', '.join(extra)} (provider definitions and pricing are file-only; "
                   "edit argus_engines.json)")
    parts = sorted(k for k in _ENGINES_KEYS if k in body)
    many_profiles = "overrides" in body and len(overrides) != 1
    if len(parts) != 1 or many_profiles:
        got = ", ".join(parts) or "nothing"
        if many_profiles:
            got += f" (overrides for {len(overrides)} profiles)"
        raise _bad("change one thing per request: overrides for one profile, the transcriber, or the "
                   f"active profile (got {got})")
    if "overrides" in body:
        [(profile, ov)] = overrides.items()
        await registry.set_overrides(profile, ProfileOverrides.model_validate(ov))
    elif "transcriber" in body:
        await registry.set_transcriber(TranscriberConfig.model_validate(body["transcriber"]))
    else:
        active = _opt(body, "active_profile")
        if active is None:
            raise _bad("active_profile must be a string")
        await registry.set_active_profile(active)
    return _ok(await _engines_body(d))


async def provider_models(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    return _ok({"provider": name, "models": await asyncio.to_thread(registry.live_models, name)})


async def get_updates(request: web.Request) -> web.Response:
    return _ok({"components": await updates.status()})


async def post_update(request: web.Request) -> web.Response:
    """Upgrade one component of ``updates.COMPONENTS`` (the path names it; no
    body is read): 409 ``busy`` / ``refused`` (it would change other
    packages), 502 ``failed`` (uv's own error)."""
    name = request.match_info["name"]
    if name not in updates.COMPONENTS:
        raise ApiError(404, "not_found", f"no updatable component {name!r}")
    try:
        result = await updates.upgrade(name)
    except updates.UpdateError as e:
        logger.warning("webapp: update %s %s: %s", name, e.code, e)
        raise ApiError(502 if e.code == "failed" else 409, e.code, str(e)) from None
    logger.info("webapp: update %s: %s", name, result["changes"] or "already up to date")
    return _ok({**result, "components": await updates.status()})


async def put_format(request: web.Request) -> web.Response:
    """Keep a report format of the user's own under the name in the path."""
    d, body = _deps(request), await _body(request)
    try:
        name = await formats.keep(d.library, request.match_info["name"], formats.spelled_out(body))
    except ValueError as e:
        raise _bad(str(e)) from None
    return _ok({"name": name, "formats": formats.listed(await formats.kept(d.library))})


async def delete_format(request: web.Request) -> web.Response:
    d, name = _deps(request), request.match_info["name"]
    if not await formats.drop(d.library, name):
        raise ApiError(404, "not_found", f"no report format {name!r} is kept")
    return _ok({"formats": formats.listed(await formats.kept(d.library))})


async def presets(request: web.Request) -> web.Response:
    exa, lib = registry.current_config().pricing.exa, _deps(request).library
    defaults, lost = await run_defaults.load(lib)
    return _ok({"presets": PRESETS, "default_depth": {n: RunConfig.default_depth(n) for n in VALID_LENGTHS},
                "formats": formats.listed(await formats.kept(lib)),
                "defaults": dataclasses.asdict(defaults), "defaults_lost": lost,        # what the form starts with
                "exa_prices": exa.model_dump(mode="json") if exa is not None else None})


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/me", me)
    if app[DEPS].media_only:
        return
    r.add_get("/api/runs", list_runs)
    r.add_post("/api/runs", start_run)
    r.add_get("/api/runs/{id}", get_run)
    r.add_get("/api/runs/{id}/events", events)
    r.add_get("/api/runs/{id}/report", report)
    r.add_get("/api/runs/{id}/evidence", evidence)
    r.add_post("/api/runs/{id}/send", send)
    r.add_post("/api/runs/{id}/plan", plan_action)
    r.add_post("/api/runs/{id}/report", report_action)
    r.add_post("/api/runs/{id}/cancel", cancel)
    r.add_post("/api/runs/{id}/continue", continue_run)
    r.add_get("/api/engines", get_engines)
    r.add_put("/api/engines", put_engines)
    r.add_get("/api/engines/providers/{name}/models", provider_models)
    r.add_get("/api/config/presets", presets)
    r.add_put("/api/formats/{name}", put_format)
    r.add_delete("/api/formats/{name}", delete_format)
    if app[DEPS].guest:                              # the packages are everybody's
        return
    r.add_get("/api/updates", get_updates)
    r.add_post("/api/updates/{name}", post_update)

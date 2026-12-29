"""Application wiring: the handler modules, the free-text and callback
dispatchers, startup and shutdown (saver, library, graphs, orphaned-run
reconciliation), the hook points for later work packages, and main()."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import SimpleNamespace, TracebackType

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application, ApplicationHandlerStop, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, TypeHandler,
    filters,
)

from .. import guests, media_service, places
from ..cache_cleanup import cleanup_argus_ytt_cache
from ..config import _PROJECT_ROOT, _bool_env, get_settings
from ..engines import registry
from ..engines.registry import EngineConfigError
from ..graph import async_sqlite_saver_cm, build_graph, quick_answer_graph
from ..library import Library
from ..media import resolve_ffmpeg
from ..webapp import server as webapp_server
from . import delete, engines_cmd, history, media, read, repos, research, runs, sources_card
from .common import (
    _TG_CONNECT_TIMEOUT_S, _TG_MEDIA_WRITE_TIMEOUT_S, _TG_POOL_TIMEOUT_S,
    _TG_READ_TIMEOUT_S, _TG_WRITE_TIMEOUT_S, _allowed, _safe_send, _set_run_status,
)

logger = logging.getLogger("argus.bot")


# Hook points for later work packages. Each HANDLER_MODULES entry has
# register(app), called in list order by build_application. Each POST_*
# hook is ``async def hook(app: Application) -> None``, awaited in list
# order: POST_INIT_HOOKS at the end of _post_init (an exception aborts the
# startup); POST_STOP_HOOKS from post_stop, after Application.stop() has
# awaited the app.create_task tasks; POST_SHUTDOWN_HOOKS at the start of
# _post_shutdown, before the library and checkpoint saver close. A failing
# stop/shutdown hook is logged and the later hooks and the closes still run.
# A raising post_stop would make PTB skip shutdown() and post_shutdown, so
# _post_stop stores its first failure and _post_shutdown re-raises it after
# the closes (or its own first failure).
HANDLER_MODULES = [research, media, history, delete]
HANDLER_MODULES.append(engines_cmd)
HANDLER_MODULES.append(read)
HANDLER_MODULES.append(repos)
POST_INIT_HOOKS: list = []
POST_STOP_HOOKS: list = []
POST_SHUTDOWN_HOOKS: list = []
POST_INIT_HOOKS.append(runs.init)
POST_INIT_HOOKS.append(runs.rearm_auto_gates)        # after the reconcile and init: the unattended gate steps
POST_STOP_HOOKS.append(runs.drain_all)
POST_INIT_HOOKS.append(webapp_server.start)
POST_SHUTDOWN_HOOKS.append(webapp_server.stop)


async def on_stray(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """What a guest sent and ``guests.Sorter`` could not hand over (it logged why). Telegram will not bring it again."""
    s = get_settings()
    if guests.sender(update, s.guests, s.telegram_allowed_user_id):
        await _safe_send(ctx.bot, update.effective_user.id,
                         "⚠️ That did not reach your Argus. Please try it again in a few minutes.", parse_mode=None)
        raise ApplicationHandlerStop


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Free-text router. Order: (1) a pending HITL reply (plan-edit /
    revise feedback), (2) pasted media links → action keyboard, (3) other
    pasted links → Read / Research buttons, else ignore. With
    ``media_only`` just (2), for a link of any site; a guest has (1) and
    (3), and (3) is for a link of any site."""
    s = get_settings()
    if not _allowed(s, update.effective_user.id):
        return  # silently ignore strangers
    text = (update.message.text or "") if update.message else ""
    chat_id = update.effective_chat.id
    if s.media_only:
        await media.handle_text(update, ctx, chat_id, text)
        return
    if await research.handle_pending_reply(update, ctx, chat_id, text):
        return
    if not s.inbox:
        await media.handle_text(update, ctx, chat_id, text)
    await read.handle_text(update, ctx, chat_id, text, any_site=s.inbox is not None)


# ---------------------------------------------------------------------------
# Inline-keyboard callbacks
# ---------------------------------------------------------------------------


async def on_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    s = get_settings()
    if not _allowed(s, update.effective_user.id):
        await update.callback_query.answer("Unauthorized.", show_alert=True)
        return
    q = update.callback_query
    try:
        await q.answer()
    except BadRequest as e:                      # answered too late ("query is too old"): still act on the tap
        logger.warning("could not answer callback query %s (%s)", q.id, e)
    data = q.data or ""
    # v2: every callback is run-scoped — ``<ns>:<action>:<run8>``.
    parts = data.split(":")
    if len(parts) != 3:
        # Buttons minted before the v2 upgrade (or garbage) — the run they
        # belonged to cannot be identified; say so instead of guessing.
        await q.edit_message_text("(stale button — start a new /research)")
        return
    ns, action, run_id = parts
    if s.media_only and ns not in ("m", "vc", "qs", "del", "t") and (ns, action) not in (("mx", "mp3"), ("mx", "tr")):
        return                                   # no button here sends that: an altered Telegram app did
    if s.inbox and ns in ("m", "vc", "qs", "mx", "rp", "bk", "t"):
        return                                   # nor these to a guest, who has no media

    # Media buttons (m:dl:<i> / m:tr:<i> / m:both:<i>) act on the
    # per-chat result pool, not on a run — handle before run lookup.
    if ns == "m":
        await media.handle_callback(update, ctx, ns, action, run_id)
        return

    # Video-card buttons (vc:f/q/a/ok/x/retry/plain:<arg>), keyed by the tapped message.
    if ns == "vc":
        await media.handle_card_callback(update, ctx, action, run_id)
        return

    # /quality buttons (qs:set:<quality>).
    if ns == "qs":
        await media.handle_quality_callback(update, ctx, action, run_id)
        return

    # Library item buttons (mx:mp3/tr/tag/ok/inv:<asset_id>).
    if ns == "mx":
        await media.handle_item_callback(update, ctx, action, run_id)
        return

    # Investigate's result (rp:t/ok/bm:<asset>.<rev>[.<i>]) and /repos bookmarks (bk:pg/o/gh/rm/rmy:…).
    if ns in ("rp", "bk"):
        await repos.handle_callback(update, ctx, ns, action, run_id)
        return

    # Delete-browser buttons (del:cat/tgl/pg/ok/yes/no/cancel).
    if ns == "del":
        await delete.handle_callback(update, ctx, ns, action, run_id)
        return

    # Transcript library buttons (t:send:<asset_id>).
    if ns == "t" and action == "send":
        await media.handle_callback(update, ctx, ns, action, run_id)
        return

    # Read buttons (rd:read/brw/res:<key>) act on a pooled link request, not on a run.
    if ns == read.NS:
        await read.handle_callback(update, ctx, action, run_id)
        return

    # The Sources card of a run at an approval step (src:open/f0/y0/add/go/close…).
    if ns == sources_card.NS:
        await sources_card.handle_callback(update, ctx, action, run_id)
        return

    # Everything else is run-scoped (len / dep / prof / rec / plan / report):
    # the driver acts on the run, attaching one that rests at its gate (also
    # untracked after a restart); the not-in-flight notice replaces the card
    # only when there is nothing to act on. Other namespaces do nothing.
    await research.handle_callback(update, ctx, ns, action, run_id)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


async def _on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Global error handler.

    Without one, python-telegram-bot logs 'No error handlers are registered'
    for every polling hiccup (e.g. a 409 Conflict when a second bot instance
    is running). We log concisely; transient polling conflicts (409) are
    demoted to a warning since they resolve once the duplicate poller exits.
    """
    err = getattr(ctx, "error", None)
    from telegram.error import Conflict
    if isinstance(err, Conflict):
        logger.warning("Telegram 409 Conflict — another bot instance is "
                       "polling this token. Stop the duplicate (see run.sh).")
        return
    logger.error("Unhandled bot error: %r", err, exc_info=err)


async def _post_init(app: Application) -> None:
    """Open the shared checkpoint saver + library and compile both graphs.

    ONE AsyncSqliteSaver serves every run — isolation comes from per-run
    thread ids, not per-run connections. This replaces the old per-run
    saver keep-alive dance (and its connection leaks) entirely.
    """
    s = get_settings()
    saver_cm = async_sqlite_saver_cm(str(s.checkpoint_db))
    saver = await saver_cm.__aenter__()
    lib = Library(s.library_db)
    await lib.open()
    app.bot_data["saver_cm"] = saver_cm
    app.bot_data["saver"] = saver
    app.bot_data["graph"] = build_graph(checkpointer=saver)
    app.bot_data["quick_graph"] = quick_answer_graph(checkpointer=saver)
    app.bot_data["library"] = lib
    await places.load(lib, public_only=s.media_only)
    if s.media_only:
        # a tag suggestion needs a model; the sync goes to its owner's collection
        await media_service.save_settings(lib, {"auto_tag": False, "swiss_sync": False})
    ffmpeg = resolve_ffmpeg()
    if ffmpeg:
        logger.info("ffmpeg: %s", ffmpeg)
    else:
        logger.warning("ffmpeg NOT found — media downloads fall back to "
                       "single-file formats (set ARGUS_FFMPEG or install "
                       "imageio-ffmpeg)")
    # Surface the downloader version up front. When a platform changes its
    # API this is the first thing to check, and a missing yt-dlp should
    # not first show up as a failed download half an hour later.
    try:
        from yt_dlp.version import __version__ as ytdlp_version
        logger.info("yt-dlp: %s (if a platform breaks, update it: "
                    "uv pip install -U --pre yt-dlp)", ytdlp_version)
    except Exception:
        logger.error("yt-dlp is NOT importable — every media download will "
                     "fail. Install it into this venv: uv pip install yt-dlp")
    loop_name = type(asyncio.get_running_loop()).__name__
    if "Proactor" not in loop_name and os.name == "nt":
        # asyncio subprocesses (Phase 2 media engine) need the Proactor
        # loop on Windows. PTB does not override the policy; this fires
        # only if some future import does.
        logger.warning("event loop is %s, not Proactor — asyncio "
                       "subprocesses will not work on Windows", loop_name)
    logger.info("post_init: saver + library + graphs ready (loop=%s, "
                "library=%s)", loop_name, s.library_db)
    # Engines (v4 WP-A, spec §2.2): load and check statically, no network,
    # so the bot starts with the LLM proxy down (media, /find, /runs).
    # Problems are logged and DM'd once; runs are refused at run start.
    try:
        engines_cfg = await registry.load_config(library=lib)
        registry.validate_schema(engines_cfg)
        problems = registry.static_problems(engines_cfg)
    except EngineConfigError as e:
        problems = [str(e)]
    for problem in problems:
        logger.warning("engines: %s", problem)
    if problems and s.telegram_allowed_user_id and not s.media_only:
        await _safe_send(app.bot, s.telegram_allowed_user_id,
                         "⚠️ Engines configuration problems (research runs are refused "
                         "until fixed; /engines shows the state):\n"
                         + "\n".join(f"• {p}" for p in problems), parse_mode=None)
    for knob, replacement in registry.REMOVED_ENV_KNOBS.items():
        if knob in os.environ:
            logger.warning("%s is set but no longer read; replaced by %s", knob, replacement)
    # Reconcile runs orphaned by the previous process (crash / restart):
    # their in-memory _inflight is gone, but their inline buttons still work
    # (an action attaches a run resting at its gate). Mark each from its
    # checkpoint and tell each user how to go on.
    try:
        await _reconcile_orphaned_runs(app)
    except Exception:
        logger.exception("orphaned-run reconciliation failed")
    for hook in POST_INIT_HOOKS:
        await hook(app)


async def _reconcile_orphaned_runs(app: Application) -> None:
    """A restart wipes _inflight, so any run left non-terminal is orphaned.
    For each, inspect the checkpoint: paused at a gate → awaiting_* (its
    buttons attach it on the next tap); interrupted mid-drive → cancelled,
    resumable from its last saved step; no checkpoint → error. A quick /ask
    (which /continue refuses) is cancelled and told to ask again — its own
    graph's deliver step reads as ("deliver",) through the deep graph. Each
    user is DM'd how to go on, except about a run started with notify_chat
    off (its status is still set). Bounded + best-effort."""
    lib: Library | None = app.bot_data.get("library")
    graph = app.bot_data.get("graph")
    if lib is None or graph is None:
        return
    orphans = await lib.list_runs_by_status(
        ("planning", "awaiting_plan", "running", "awaiting_report"), limit=25)
    if not orphans:
        return
    logger.info("reconciling %d orphaned run(s) from a prior process",
                len(orphans))
    for run in orphans:
        run_id = run["run_id"]
        cfg = {"configurable": {"thread_id": run["thread_id"]}}
        try:
            snap = await graph.aget_state(cfg)
        except Exception:
            logger.exception("reconcile: aget_state failed for %s", run_id)
            snap = None
        nxt = tuple(snap.next) if (snap and snap.next) else ()
        # the driver's gate rule: ("research",) is the plan gate only before the run passed it
        gate = runs._gate(nxt, snap.values or {}) if snap is not None else None
        topic = (run.get("topic") or "")[:48]
        if run.get("mode") == "quick":
            await _set_run_status(app_ctx(app), run_id, "cancelled")
            msg = f"♻️ /ask `{run_id}` ({topic}) was interrupted by a bot restart — ask again with /ask."
        elif gate == runs.PLAN:
            await _set_run_status(app_ctx(app), run_id, "awaiting_plan")
            msg = (f"♻️ Run `{run_id}` ({topic}) was interrupted by a bot "
                   f"restart at the plan step.\nSend /continue {run_id} to "
                   "review the plan and resume.")
        elif gate == runs.REPORT:
            await _set_run_status(app_ctx(app), run_id, "awaiting_report")
            msg = (f"♻️ Run `{run_id}` ({topic}) was interrupted by a bot "
                   f"restart at the report preview.\nSend /continue {run_id} "
                   "to see the report.")
        elif snap is not None and snap.values:
            await _set_run_status(app_ctx(app), run_id, "cancelled")
            msg = (f"♻️ Run `{run_id}` ({topic}) was interrupted by a bot restart mid-step. "
                   f"/continue {run_id} resumes it from its last saved step.")
        else:
            await _set_run_status(app_ctx(app), run_id, "error")
            msg = (f"⚠️ Run `{run_id}` ({topic}) was interrupted by a bot "
                   "restart and can't be resumed from where it stopped.\n"
                   "Please /research it again.")
        if not runs._options(run).get("notify_chat", True):
            continue
        try:
            await app.bot.send_message(chat_id=run["chat_id"], text=msg,
                                       parse_mode=ParseMode.MARKDOWN)
        except Exception:
            logger.warning("reconcile: could not notify chat %s about %s",
                           run.get("chat_id"), run_id)


def app_ctx(app: Application):
    """Minimal shim exposing ``.application`` so the registry helpers
    (_set_run_status / _get_library) work from post_init, where there's
    no real Context object yet."""
    return SimpleNamespace(application=app)


async def _run_hooks(hooks: list, app: Application) -> None:
    """Await every hook in order. A failing hook is logged and the later
    ones still run; the first failure is re-raised at the end."""
    first: Exception | None = None
    for hook in hooks:
        try:
            await hook(app)
        except Exception as e:
            logger.exception("hook %s failed", getattr(hook, "__qualname__", hook))
            first = first or e
    if first is not None:
        raise first


async def _post_stop(app: Application) -> None:
    """Run every stop hook; the first failure is stored, not raised: PTB
    skips ``shutdown()`` and ``post_shutdown`` when ``post_stop`` raises, and
    the saver and library would never close. ``_post_shutdown`` re-raises it."""
    try:
        await _run_hooks(POST_STOP_HOOKS, app)
    except Exception as e:
        app.bot_data["post_stop_error"] = e


async def _post_shutdown(app: Application) -> None:
    """The shutdown hooks, then the library and saver close; then the stored
    stop-hook failure (or the first shutdown-hook one) is raised."""
    error = app.bot_data.pop("post_stop_error", None)
    try:
        await _run_hooks(POST_SHUTDOWN_HOOKS, app)
    except Exception as e:
        error = error or e
    finally:
        lib = app.bot_data.get("library")
        if lib is not None:
            try:
                await lib.close()
            except Exception:
                logger.exception("library close on shutdown failed")
        saver_cm = app.bot_data.get("saver_cm")
        if saver_cm is not None:
            try:
                await saver_cm.__aexit__(None, None, None)
            except Exception:
                logger.exception("saver close on shutdown failed")
    if error is not None:
        raise error


def build_application() -> Application:
    s = get_settings()
    if not s.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN missing from .env")
    # Timeouts. PTB's defaults (connect/read/write 5s, pool 1s,
    # media_write 20s) are sized for text messages and silently break
    # file delivery: a 40 MB video cannot leave a home uplink in 20s, so
    # send_video raised TimedOut, the send_document fallback timed out
    # too, and the user got "✅ Saved <path>" with no file ever arriving.
    # media_write_timeout covers the upload body; read_timeout covers
    # Telegram transcoding the video server-side before it answers.
    builder = (
        Application.builder()
        .token(s.telegram_bot_token)
        .connect_timeout(_TG_CONNECT_TIMEOUT_S)
        .read_timeout(_TG_READ_TIMEOUT_S)
        .write_timeout(_TG_WRITE_TIMEOUT_S)
        .pool_timeout(_TG_POOL_TIMEOUT_S)
        .media_write_timeout(_TG_MEDIA_WRITE_TIMEOUT_S)
        .post_init(_post_init)
        .post_stop(_post_stop)
        .post_shutdown(_post_shutdown)
    )
    if s.guests:
        builder.update_queue(guests.Sorter(s.guests, s.telegram_allowed_user_id))
    if s.inbox:
        builder.get_updates_request(guests.Inbox(s.inbox))
    app = builder.build()
    if s.guests:
        app.add_handler(TypeHandler(Update, on_stray), group=-1)     # before all the others
    for mod in (media, delete) if s.media_only else HANDLER_MODULES:
        if not (s.inbox and mod is repos):       # what it shows was found in saved videos
            mod.register(app)
    if s.media_only or s.inbox:
        app.add_handler(CommandHandler(["start", "help"], history.help_cmd))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(_on_error)
    return app


_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
# Telegram puts the token in every API URL: https://api.telegram.org/bot<id>:<secret>/<method>.
_BOT_TOKEN_URL = re.compile(r"bot\d{5,}:[A-Za-z0-9_-]{30,}")


class _RedactingFormatter(logging.Formatter):
    """The usual line with the bot token and the user's Telegram id scrubbed
    from all of it: the message and any traceback or stack text, since httpx
    logs every request URL at INFO and exception texts carry URLs too."""

    def format(self, record: logging.LogRecord) -> str:
        text = _BOT_TOKEN_URL.sub("bot<redacted>", super().format(record))
        # The bare token, without its "bot" prefix (python-telegram-bot's
        # InvalidToken message has it). Read per line, and never "": an empty
        # string would make str.replace insert the marker between every character.
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        text = text.replace(token, "<redacted>") if token else text
        try:
            user = int(os.environ.get("TELEGRAM_ALLOWED_USER_ID") or 0)      # as Settings.load reads it
        except ValueError:                       # which refuses this one
            return text
        # as a whole number, and only a real id: 0 (unset) would hit every count
        return re.sub(rf"(?<!\d){user}(?!\d)", "<user>", text) if user > 9999 else text


def _log_uncaught(exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None) -> None:
    """sys.excepthook: log what escapes main() instead of letting Python print
    it past the formatter (python-telegram-bot's InvalidToken message carries the
    bare token). Ctrl-C keeps Python's own handling."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    logging.getLogger("argus").critical("Uncaught exception", exc_info=(exc_type, exc, tb))


def _log_uncaught_in_thread(args: threading.ExceptHookArgs) -> None:
    """threading.excepthook: the same for an exception that ends a thread.
    SystemExit stays silent, as in threading's own hook."""
    if args.exc_type is SystemExit:
        return
    name = args.thread.name if args.thread is not None else "unknown"
    logging.getLogger("argus").critical(
        "Uncaught exception in thread %s", name,
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


def _configure_logging() -> None:
    """Root logging for main(): the ARGUS_LOG level, one format, the bot token
    redacted from every line of every logger (always), and ARGUS_LOG_HTTP=false
    to stop the httpx/httpcore request lines (their warnings and errors stay).
    ARGUS_LOG_FILE (off when unset or empty) also writes every line, through the
    same redaction, to a rotating file (relative paths are under the repo root,
    e.g. logs/argus.log), so the log outlives the console window.
    An exception that escapes main() or ends a thread is logged too, not left to
    Python's own excepthooks, which print past the formatter.

    Both knobs come from os.environ, which argus.config has already filled from
    .env: it loads at import, and this module imports it. Safe to call twice:
    basicConfig adds no second handler, setFormatter replaces the formatter, and
    the hooks are module-level functions, set again and never wrapped."""
    log_http = _bool_env("ARGUS_LOG_HTTP", True)      # a garbage value raises before logging is touched
    log_file = _log_file_path()
    logging.basicConfig(level=os.environ.get("ARGUS_LOG", "INFO"), format=_LOG_FORMAT)
    if log_file is not None:
        _add_log_file(log_file)
    formatter = _RedactingFormatter(_LOG_FORMAT)
    for handler in logging.getLogger().handlers:
        handler.setFormatter(formatter)
    if not log_http:
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_uncaught_in_thread


_LOG_FILE_MAX_BYTES = 5_000_000
_LOG_FILE_BACKUPS = 3


def _log_file_path() -> Path | None:
    """ARGUS_LOG_FILE as an absolute path (relative ones are under the repo
    root), or None when it is unset or empty."""
    raw = os.environ.get("ARGUS_LOG_FILE", "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return (path if path.is_absolute() else _PROJECT_ROOT / path).resolve()


def _add_log_file(path: Path) -> None:
    """A rotating file handler on the root for `path`, once: configuring twice
    must not write every line twice. Its formatter is set by the caller."""
    root = logging.getLogger()
    for handler in root.handlers:
        if isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename) == path:
            return
    path.parent.mkdir(parents=True, exist_ok=True)
    root.addHandler(RotatingFileHandler(path, maxBytes=_LOG_FILE_MAX_BYTES,
                                        backupCount=_LOG_FILE_BACKUPS, encoding="utf-8"))


def main():
    _configure_logging()
    app = build_application()
    logger.info("Argus bot starting; long-polling…")
    # Age out the legacy tempdir transcript cache (current callers write
    # to the vault instead). Best-effort, exception-tolerant.
    _removed = cleanup_argus_ytt_cache()
    if _removed:
        logger.info(
            "argus_ytt cache cleanup: removed %d stale deliverable(s)", _removed,
        )
    # widget_query: taps inside the video-card widget (Bot API 10.4, /widgets on).
    app.run_polling(allowed_updates=["message", "callback_query", "widget_query"])

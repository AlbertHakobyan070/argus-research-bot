"""The bot token never reaches a log line, and ARGUS_LOG_HTTP silences httpx's request lines.

Telegram puts the token in every API URL and httpx logs each request at INFO,
so `HTTP Request: POST https://api.telegram.org/bot<token>/getUpdates` used to
land, token included, in the console and in any file it is redirected to.

Python's own excepthooks print an uncaught traceback straight to stderr, past
every handler, and an exception that escapes main() can be python-telegram-bot's
InvalidToken, whose message carries the bare token. `_configure_logging()`
therefore routes both hooks (main thread and threads) through logging as well.

Hermetic: synthetic tokens only (the real value from .env is removed from the
environment for every test), no network (httpx runs on a MockTransport).
`_configure_logging()` runs on a handler-less root logger inside
`_clean_logging()`, which puts the root's handlers and levels and the two
excepthooks back afterwards, so other tests' caplog keeps working."""
from __future__ import annotations

import contextlib
import io
import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest
from telegram.error import InvalidToken

from argus.bot import app as bot_app

TOKEN = "123456789:AAEexampleexampleexampleexample_x1"      # synthetic, token-shaped
SECRET = TOKEN.split(":")[1]
URL = f"https://api.telegram.org/bot{TOKEN}/getUpdates"
REJECTED = f"The token `{TOKEN}` was rejected by the server."      # python-telegram-bot's InvalidToken text
LOGGERS = ["httpx", "telegram.ext.Application", "argus.bot", "apscheduler.scheduler"]
SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    # argus.config loaded the real .env into os.environ when it was imported:
    # neither the real token nor a real knob may take part in these tests.
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_ID", "ARGUS_LOG", "ARGUS_LOG_HTTP", "ARGUS_LOG_FILE"):
        monkeypatch.delenv(name, raising=False)


@contextlib.contextmanager
def _clean_logging():
    """A handler-less root and unset httpx/httpcore levels, so basicConfig acts
    as at process start. pytest keeps its capture handlers on the root, which
    makes basicConfig a no-op, and puts them back at the start of the test body,
    so a fixture cannot empty the root: this has to run inside the test.
    Handlers, levels and the two excepthooks that _configure_logging() sets are
    put back on exit."""
    root = logging.getLogger()
    quiet = [logging.getLogger(name) for name in ("httpx", "httpcore")]
    handlers, level, levels = root.handlers[:], root.level, [lg.level for lg in quiet]
    hooks = sys.excepthook, threading.excepthook
    root.handlers[:] = []
    for lg in quiet:
        lg.setLevel(logging.NOTSET)
    try:
        yield
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers[:] = handlers
        root.setLevel(level)
        for lg, lvl in zip(quiet, levels):
            lg.setLevel(lvl)
        sys.excepthook, threading.excepthook = hooks


def _configured() -> io.StringIO:
    """Run _configure_logging() and point the handler it installed at a buffer."""
    bot_app._configure_logging()
    (handler,) = logging.getLogger().handlers
    out = io.StringIO()
    handler.setStream(out)
    return out


def _post_through_httpx() -> None:
    """One real httpx request on a MockTransport: httpx itself writes the log line."""
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True, "result": []}))
    with httpx.Client(transport=transport) as client:
        client.post(URL)


# ---- the token is redacted ----------------------------------------------------------------


@pytest.mark.parametrize("name", LOGGERS)
def test_the_token_in_a_url_is_redacted_on_every_logger(name):
    with _clean_logging():
        out = _configured()
        logging.getLogger(name).info('HTTP Request: %s %s "%s %d %s"', "POST", URL, "HTTP/1.1", 200, "OK")
        text = out.getvalue()
    assert "https://api.telegram.org/bot<redacted>/getUpdates" in text
    assert TOKEN not in text and SECRET not in text


@pytest.mark.parametrize("given,line,said", [
    ("123454321", "menu button registered for chat 123454321", "menu button registered for chat <user>"),
    (" 123454321 ", "pooled 2 result(s) for tg:123454321", "pooled 2 result(s) for tg:<user>"),
    ("+123454321", "chat 123454321", "chat <user>"), ("0123454321", "chat 123454321", "chat <user>"),   # as Settings reads them
    ("123454321", "size 91234543210", "size 91234543210"),        # part of a longer number
    ("me", "about me", "about me"),                               # Settings.load refuses it, not the log
    ("0", "0 of 10", "0 of 10"), ("", "took 0.5 s", "took 0.5 s"), ("42", "42 files", "42 files")])      # no real id
def test_the_users_id_is_hidden(monkeypatch, given, line, said):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", given)
    with _clean_logging():
        out = _configured()
        logging.getLogger("argus.webapp").info(line)
        assert out.getvalue().endswith(said + "\n")


def test_a_real_httpx_request_line_is_redacted():
    with _clean_logging():
        out = _configured()
        _post_through_httpx()
        text = out.getvalue()
    assert "HTTP Request: POST https://api.telegram.org/bot<redacted>/getUpdates" in text
    assert TOKEN not in text and SECRET not in text


def test_an_exception_message_and_its_traceback_are_redacted():
    with _clean_logging():
        out = _configured()
        try:
            try:
                raise ConnectionError(f"cannot reach {URL}")
            except ConnectionError as exc:
                raise RuntimeError("polling failed") from exc
        except RuntimeError:
            logging.getLogger("argus.bot").exception("poll of %s failed", URL)
        text = out.getvalue()
    message, _, traceback = text.partition("Traceback")
    assert "poll of https://api.telegram.org/bot<redacted>/getUpdates failed" in message
    assert "ConnectionError: cannot reach https://api.telegram.org/bot<redacted>/getUpdates" in traceback
    assert TOKEN not in text and SECRET not in text


def test_stack_text_is_redacted_too():
    stack = f'Stack (most recent call last):\n  File "poll.py", line 3, in poll\n    get("{URL}")'
    record = logging.LogRecord("argus.bot", logging.WARNING, __file__, 1, "slow", None, None, sinfo=stack)
    with _clean_logging():
        _configured()
        (handler,) = logging.getLogger().handlers
        text = handler.format(record)
    assert 'get("https://api.telegram.org/bot<redacted>/getUpdates")' in text
    assert TOKEN not in text and SECRET not in text


def test_the_configured_token_is_redacted_without_the_bot_prefix(monkeypatch):
    # python-telegram-bot's InvalidToken message carries the bare token.
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    with _clean_logging():
        out = _configured()
        logging.getLogger("telegram.ext.Application").error("The token `%s` was rejected by the server.", TOKEN)
        text = out.getvalue()
    assert "The token `<redacted>` was rejected by the server." in text
    assert TOKEN not in text and SECRET not in text


@pytest.mark.parametrize("token_env", [None, ""])
def test_ordinary_lines_are_left_alone(monkeypatch, token_env):
    # An empty TELEGRAM_BOT_TOKEN must not turn into str.replace("", ...) on every character.
    if token_env is not None:
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", token_env)
    line = "bot_data ready at 12:34:56; fetched 1234:5678 of 99"
    with _clean_logging():
        out = _configured()
        logging.getLogger("argus.bot").info(line)
        text = out.getvalue()
    assert text.endswith(f"argus.bot: {line}\n")


# ---- the old level and format, one handler -------------------------------------------------


def test_the_level_and_format_are_the_old_ones(monkeypatch):
    monkeypatch.setenv("ARGUS_LOG", "DEBUG")
    with _clean_logging():
        out = _configured()
        level = logging.getLogger().level
        logging.getLogger("argus.bot").debug("hello")
        text = out.getvalue()
    assert level == logging.DEBUG
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} DEBUG argus\.bot: hello\n", text)


def test_configuring_twice_does_not_stack_handlers_or_formatters():
    with _clean_logging():
        out = _configured()
        (handler,) = logging.getLogger().handlers
        bot_app._configure_logging()
        assert logging.getLogger().handlers == [handler]
        logging.getLogger("argus.bot").info("poll %s", URL)
        text = out.getvalue()
    assert text.count("\n") == 1 and text.count("bot<redacted>") == 1


def test_main_configures_logging_before_it_builds_the_bot(monkeypatch):
    class Stop(Exception):
        pass

    seen = []

    def build():
        seen.append("build")
        raise Stop

    monkeypatch.setattr(bot_app, "_configure_logging", lambda: seen.append("logging"))
    monkeypatch.setattr(bot_app, "build_application", build)      # main() stops here: no bot, no polling
    with pytest.raises(Stop):
        bot_app.main()
    assert seen == ["logging", "build"]


# ---- ARGUS_LOG_HTTP -----------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "1", "true", "yes", "on"])
def test_request_logging_is_on_by_default(monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("ARGUS_LOG_HTTP", value)
    with _clean_logging():
        bot_app._configure_logging()
        levels = [logging.getLogger(name).getEffectiveLevel() for name in ("httpx", "httpcore")]
    assert levels == [logging.INFO, logging.INFO]


@pytest.mark.parametrize("value", ["0", "false", "no", "off"])
def test_the_knob_off_sets_httpx_and_httpcore_to_warning(monkeypatch, value):
    monkeypatch.setenv("ARGUS_LOG_HTTP", value)
    monkeypatch.setenv("ARGUS_LOG", "DEBUG")        # httpcore only talks at DEBUG: the knob must win
    with _clean_logging():
        bot_app._configure_logging()
        levels = [logging.getLogger(name).getEffectiveLevel() for name in ("httpx", "httpcore")]
    assert levels == [logging.WARNING, logging.WARNING]


def test_with_the_knob_off_request_lines_stop_but_warnings_still_show(monkeypatch):
    monkeypatch.setenv("ARGUS_LOG_HTTP", "0")
    with _clean_logging():
        out = _configured()
        _post_through_httpx()
        logging.getLogger("httpx").warning("pool is slow for %s", URL)
        text = out.getvalue()
    assert "HTTP Request" not in text
    assert "pool is slow for https://api.telegram.org/bot<redacted>/getUpdates" in text


def test_a_garbage_knob_value_raises_before_logging_is_touched(monkeypatch):
    monkeypatch.setenv("ARGUS_LOG_HTTP", "maybe")
    with _clean_logging():
        hooks = sys.excepthook, threading.excepthook
        with pytest.raises(ValueError, match="ARGUS_LOG_HTTP"):
            bot_app._configure_logging()
        assert logging.getLogger().handlers == []
        assert (sys.excepthook, threading.excepthook) == hooks


# ---- uncaught exceptions ------------------------------------------------------------------

# The shipped main() with python-telegram-bot's getMe answering 401 (a rejected token), run in
# a child process exactly as `python -m argus.bot` leaves an escaping exception. Everything is
# on an httpx MockTransport; socket.getaddrinfo fails, so a real request cannot even start; the
# real .env is never read; build_application and the temp-cache cleanup are the only stubs.
_CHILD_MAIN = '''\
import os
import socket

import dotenv

dotenv.load_dotenv = lambda *args, **kwargs: False      # the real .env is never read


def _offline(*args, **kwargs):
    raise RuntimeError("the network is off in this test")


socket.getaddrinfo = _offline

import httpx
from telegram.ext import Application
from telegram.request import HTTPXRequest

from argus.bot import app as bot_app

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]


def getme_is_rejected(request):
    return httpx.Response(401, json={"ok": False, "error_code": 401, "description": "Unauthorized"})


def build_application():
    transport = httpx.MockTransport(getme_is_rejected)
    return (Application.builder().token(TOKEN)
            .request(HTTPXRequest(httpx_kwargs={"transport": transport}))
            .get_updates_request(HTTPXRequest(httpx_kwargs={"transport": transport}))
            .build())


bot_app.build_application = build_application
bot_app.cleanup_argus_ytt_cache = lambda: 0
bot_app.main()
'''


def test_an_uncaught_exception_is_logged_redacted_and_not_printed(monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    with _clean_logging():
        out = _configured()
        try:
            raise InvalidToken(REJECTED)
        except InvalidToken:
            sys.excepthook(*sys.exc_info())
        text = out.getvalue()
    assert "CRITICAL argus: Uncaught exception" in text
    assert "Traceback (most recent call last)" in text
    assert "InvalidToken: The token `<redacted>` was rejected by the server." in text
    assert TOKEN not in text and SECRET not in text
    assert SECRET not in capsys.readouterr().err        # nothing was printed around the handler either


def test_keyboard_interrupt_still_goes_to_the_default_hook(monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "__excepthook__", lambda *exc: seen.append(exc[0]))
    with _clean_logging():
        out = _configured()
        sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
        text = out.getvalue()
    assert seen == [KeyboardInterrupt]
    assert text == ""


def test_a_thread_exception_is_logged_with_the_thread_name_and_redacted(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)

    def boom():
        raise InvalidToken(REJECTED)

    with _clean_logging():
        out = _configured()
        worker = threading.Thread(target=boom, name="redact-probe")
        worker.start()
        worker.join()
        text = out.getvalue()
    assert "CRITICAL argus: Uncaught exception in thread redact-probe" in text
    assert "InvalidToken: The token `<redacted>` was rejected by the server." in text
    assert TOKEN not in text and SECRET not in text


def test_a_thread_that_calls_sys_exit_stays_silent():
    with _clean_logging():
        out = _configured()
        worker = threading.Thread(target=sys.exit)
        worker.start()
        worker.join()
        text = out.getvalue()
    assert text == ""


def test_configuring_twice_does_not_chain_the_hooks():
    with _clean_logging():
        out = _configured()
        bot_app._configure_logging()
        try:
            raise RuntimeError("main thread")
        except RuntimeError:
            sys.excepthook(*sys.exc_info())
        worker = threading.Thread(target=lambda: 1 / 0, name="second-thread")
        worker.start()
        worker.join()
        text = out.getvalue()
    assert text.count("Uncaught exception") == 2        # one record per exception, not one per call


def test_the_shipped_main_never_prints_a_rejected_token_when_it_dies(tmp_path):
    script = tmp_path / "child_main.py"
    script.write_text(_CHILD_MAIN, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("TELEGRAM_BOT_TOKEN", "ARGUS_LOG", "ARGUS_LOG_HTTP")}
    env.update(TELEGRAM_BOT_TOKEN=TOKEN, PYTHONPATH=str(SRC), PYTHONIOENCODING="utf-8")
    proc = subprocess.run([sys.executable, str(script)], cwd=tmp_path, env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120)
    err = proc.stderr
    assert proc.returncode != 0                                          # the InvalidToken escaped main()
    assert "Argus bot starting" in err                                   # ... the shipped main() ran
    assert "POST https://api.telegram.org/bot<redacted>/getMe" in err    # ... through the real httpx line
    assert "CRITICAL argus: Uncaught exception" in err                   # and the crash went through logging
    assert "InvalidToken: The token `<redacted>` was rejected by the server." in err
    assert TOKEN not in err and SECRET not in err
    assert TOKEN not in proc.stdout and SECRET not in proc.stdout


# ---- ARGUS_LOG_FILE ------------------------------------------------------------------------


def _file_handlers():
    return [h for h in logging.getLogger().handlers if isinstance(h, bot_app.RotatingFileHandler)]


def test_no_log_file_unless_asked():
    with _clean_logging():
        bot_app._configure_logging()
        assert _file_handlers() == []


def test_the_log_file_gets_every_line_redacted(monkeypatch, tmp_path):
    log = tmp_path / "sub" / "argus.log"
    monkeypatch.setenv("ARGUS_LOG_FILE", str(log))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    with _clean_logging():
        bot_app._configure_logging()
        _post_through_httpx()
        logging.getLogger("argus.bot").info("bare %s and url %s", TOKEN, URL)
        for handler in _file_handlers():
            handler.flush()
        text = log.read_text(encoding="utf-8")
    assert SECRET not in text
    assert "HTTP Request: POST https://api.telegram.org/bot<redacted>/getUpdates" in text
    assert "bare <redacted> and url https://api.telegram.org/bot<redacted>/getUpdates" in text


def test_configuring_twice_adds_one_log_file(monkeypatch, tmp_path):
    monkeypatch.setenv("ARGUS_LOG_FILE", str(tmp_path / "argus.log"))
    with _clean_logging():
        bot_app._configure_logging()
        bot_app._configure_logging()
        assert len(_file_handlers()) == 1
        assert len(logging.getLogger().handlers) == 2      # the console and the file


def test_a_relative_log_file_is_under_the_repo_root(monkeypatch):
    monkeypatch.setenv("ARGUS_LOG_FILE", "logs/argus.log")
    assert bot_app._log_file_path() == (bot_app._PROJECT_ROOT / "logs" / "argus.log").resolve()


@pytest.mark.parametrize("value", ["", "   "])
def test_an_empty_log_file_value_is_off(monkeypatch, value):
    monkeypatch.setenv("ARGUS_LOG_FILE", value)
    assert bot_app._log_file_path() is None

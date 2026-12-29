"""Several people, one bot (guests.py). The owner's Argus asks Telegram for the messages and hands a guest's on, their
console requests, too; the guest's Argus has research and no media, and a library of its own."""
from __future__ import annotations

import asyncio
import gzip
import inspect
import json
import logging
import os
import stat
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from aiohttp.web_runner import BaseRunner
from telegram import Bot, Update
from telegram.ext import CommandHandler
from telegram.request import HTTPXRequest

from argus import config, guests
from argus.engines import fetchers, registry
from argus.bot import additions, app as bot_app, common, delete, engines_cmd, history, media as bot_media, read, sources_card
from argus.webapp import api, server
from test_webapp_api import ENGINES
from test_webapp_render import _node
from webapp_fakes import TOKEN, USER_ID, FakeLibrary, FakeRuns, auth, make_app, media_settings, seed_run

GUEST, STRANGER = 77001, 99001
YOUTUBE, ARTICLE = "https://youtu.be/jNQXAC9IVRw", "https://example.com/an-article"


def _update(n: int, user: int, text: str = "/start", **more) -> Update:
    return Update.de_json({"update_id": n, "message": {
        "message_id": n, "date": 1766000000, "text": text, "chat": {"id": user, "type": "private"},
        "from": {"id": user, "is_bot": False, "first_name": "T"},
        "entities": [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}], **more}}, None)


@pytest.fixture
def house(tmp_path):
    """The list with one guest in it, and the folder of that guest."""
    folder, listed = tmp_path / "their folder", tmp_path / "guests"
    folder.mkdir()
    listed.write_text(f"# who uses the bot, too\n\n{GUEST}  8789  {folder}\n", encoding="utf-8")
    return SimpleNamespace(folder=folder, listed=listed)


# ---- the settings and the list -------------------------------------------------------------------

def test_both_are_off_unless_they_are_set(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    for name in ("ARGUS_GUESTS", "ARGUS_INBOX", "ARGUS_MEDIA_ONLY"):
        monkeypatch.delenv(name, raising=False)
    s = config.Settings.load()
    assert (s.guests, s.inbox) == (None, None)
    monkeypatch.setenv("ARGUS_GUESTS", str(tmp_path / "guests"))
    monkeypatch.setenv("ARGUS_INBOX", str(tmp_path / "in"))
    s = config.Settings.load()
    assert (s.guests, s.inbox) == (tmp_path / "guests", tmp_path / "in")
    monkeypatch.setenv("ARGUS_MEDIA_ONLY", "true")          # a guest has no media, and the page of such a bot no research
    for name, other in (("ARGUS_INBOX", "ARGUS_GUESTS"), ("ARGUS_GUESTS", "ARGUS_INBOX")):
        monkeypatch.delenv(name)
        with pytest.raises(ValueError, match=f"{other}.*ARGUS_MEDIA_ONLY"):
            config.Settings.load()
        monkeypatch.setenv(name, str(tmp_path))


def test_the_list_counts_as_soon_as_it_is_written(house):
    assert guests.find(house.listed, GUEST) == guests.Guest(8789, house.folder)
    assert guests.find(house.listed, STRANGER) is None
    house.listed.write_text(f"{STRANGER} 8790 {house.folder}   # a friend\n#{GUEST} 8789 {house.folder}\n", encoding="utf-8")
    assert guests.find(house.listed, GUEST) is None
    assert guests.find(house.listed, STRANGER) == guests.Guest(8790, house.folder)
    assert guests.find(None, GUEST) is None


@pytest.mark.parametrize("line", [f"{GUEST}x 8789 /somewhere", f"{GUEST} port /somewhere", f"{GUEST} 8789", str(GUEST)])
def test_a_line_that_cannot_be_read_is_named_in_the_log_and_shuts_nobody_else_out(house, line, caplog):
    house.listed.write_text(f"# who\n{line}\n{STRANGER} 8790 {house.folder}\n", encoding="utf-8")
    assert guests.find(house.listed, STRANGER) == guests.Guest(8790, house.folder)
    assert [r.levelname for r in caplog.records] == ["ERROR"] and "line 2" in caplog.text
    assert str(GUEST) not in caplog.text.replace(str(house.listed), ""), "the line is not quoted: the number is somebody's"
    assert guests.find(house.listed, GUEST) is None


# ---- the owner's side: whose message is it -------------------------------------------------------

def _drain(q: asyncio.Queue) -> list:
    return [q.get_nowait() for _ in range(q.qsize())]


async def test_a_guests_message_goes_to_their_folder_and_nowhere_else(house):
    q, stop = guests.Sorter(house.listed, USER_ID), object()          # at its stop the library puts what is no update
    mine, theirs, strange = _update(1, USER_ID), _update(2, GUEST), _update(3, STRANGER)
    for item in (mine, theirs, strange, stop):
        await q.put(item)
    assert _drain(q) == [mine, strange, stop]
    assert [p.name for p in house.folder.iterdir()] == ["2.json"]


async def test_a_tap_on_a_button_goes_there_too(house):
    q = guests.Sorter(house.listed, USER_ID)
    await q.put(Update.de_json({"update_id": 5, "callback_query": {
        "id": "1", "chat_instance": "x", "data": "plan:ok:abc", "from": {"id": GUEST, "is_bot": False, "first_name": "T"}}}, None))
    assert q.empty() and (house.folder / "5.json").is_file()


async def test_what_a_guest_writes_in_a_group_is_not_for_their_argus(house):
    """It would answer there, and write over a card of the owner's that they tap on."""
    q = guests.Sorter(house.listed, USER_ID)
    await q.put(theirs := _update(4, GUEST, chat={"id": -100123, "type": "group", "title": "T"}))
    assert _drain(q) == [theirs] and not list(house.folder.iterdir())


async def test_a_message_has_its_name_only_when_all_of_it_is_there(house, monkeypatch):
    seen = []
    monkeypatch.setattr(guests.os, "fsync", lambda _fd: seen.append([p.name for p in house.folder.iterdir()]))
    await guests.Sorter(house.listed, USER_ID).put(_update(2, GUEST))
    assert seen == [[".2"]] and [p.name for p in house.folder.iterdir()] == ["2.json"]


async def test_the_owner_stays_the_owner_even_on_the_list(house):
    house.listed.write_text(f"{USER_ID} 8789 {house.folder}\n", encoding="utf-8")
    q = guests.Sorter(house.listed, USER_ID)
    await q.put(mine := _update(1, USER_ID))
    assert _drain(q) == [mine] and not list(house.folder.iterdir())


@pytest.mark.parametrize("broken", ["the list", "a line", "the folder"])
async def test_what_goes_wrong_is_logged_and_the_polling_goes_on(house, broken, caplog):
    if broken == "the list":
        house.listed.unlink()
    elif broken == "a line":
        house.listed.write_text(f"{GUEST}, 8789\n", encoding="utf-8")
    else:
        house.folder.rmdir()
    q = guests.Sorter(house.listed, USER_ID)
    await q.put(theirs := _update(2, GUEST))                  # would end the polling, for everybody, if it raised
    await q.put(mine := _update(3, USER_ID))
    assert _drain(q) == [theirs, mine], "to the owner's bot, which answers a stranger"
    assert [r.levelname for r in caplog.records] == ["ERROR"]
    assert str(GUEST) not in caplog.text.replace(str(house.listed), "")


@pytest.mark.skipif(os.name == "nt", reason="the modes of POSIX")
async def test_another_user_of_the_machine_can_read_it(house):
    """Two services, two users: the owner's writes with a strict umask, the folder keeps everybody else out."""
    before = os.umask(0o077)
    try:
        await guests.Sorter(house.listed, USER_ID).put(_update(2, GUEST))
    finally:
        os.umask(before)
    assert stat.S_IMODE((house.folder / "2.json").stat().st_mode) == 0o644


@pytest.mark.skipif(os.name == "nt", reason="a link needs a right of its own there")
@pytest.mark.parametrize("laid", ["before", "in between"])
async def test_a_link_in_the_folder_leads_to_no_file_of_the_owner(house, tmp_path, monkeypatch, laid):
    """The folder belongs to the guest's Argus. A program that has taken it over must not reach the owner's files that way."""
    own, part = tmp_path / "the owner's", house.folder / ".2"
    own.write_text("theirs alone", encoding="utf-8")
    own.chmod(0o600)

    def lay(_fd=None):
        part.unlink(missing_ok=True)
        part.symlink_to(own)
    lay() if laid == "before" else monkeypatch.setattr(guests.os, "fsync", lay)
    await guests.Sorter(house.listed, USER_ID).put(_update(2, GUEST))
    assert own.read_text(encoding="utf-8") == "theirs alone" and stat.S_IMODE(own.stat().st_mode) == 0o600
    assert (house.folder / "2.json").is_symlink() is (laid == "in between"), "its own messages are all it can spoil"


# ---- the guest's side: the folder instead of Telegram --------------------------------------------

def _bot(folder) -> Bot:
    return Bot(TOKEN, get_updates_request=guests.Inbox(folder))


async def test_the_inbox_gives_what_came_in_order_and_whole(house):
    q = guests.Sorter(house.listed, USER_ID)
    sent = [_update(10, GUEST, "/ask why", a_field_of_tomorrow={"x": [1, "é"]}), _update(9, GUEST)]
    for u in sent:
        await q.put(u)
    (house.folder / ".11").write_text("half a mess", encoding="utf-8")        # still being written
    got = await _bot(house.folder).get_updates(offset=0, timeout=0)
    assert [u.update_id for u in got] == [9, 10]
    assert [u.to_dict() for u in got] == [sent[1].to_dict(), sent[0].to_dict()]
    assert got[1].message.api_kwargs == {"a_field_of_tomorrow": {"x": [1, "é"]}}


async def test_the_next_question_confirms_the_last_answer(house):
    q, bot = guests.Sorter(house.listed, USER_ID), _bot(house.folder)
    await q.put(_update(9, GUEST))
    for _ in range(2):                         # the second time as after an answer that got lost on its way
        assert len(await bot.get_updates(offset=0, timeout=0)) == 1
    assert len(await _bot(house.folder).get_updates(offset=0, timeout=0)) == 1, "a program that ended here gets it again"
    await q.put(_update(3, GUEST))             # Telegram starts anywhere after a quiet week: a lower number is no old one
    assert [u.update_id for u in await bot.get_updates(offset=10, timeout=0)] == [3]
    assert [p.name for p in house.folder.iterdir()] == ["3.json"]
    # the question the library asks at its stop: it throws the answer away, so what came meanwhile has to stay
    assert [u.update_id for u in await _bot(house.folder).get_updates(offset=0, timeout=0)] == [3]


async def test_the_inbox_waits_as_long_as_it_is_asked_to(house, monkeypatch):
    monkeypatch.setattr(guests, "LOOK_S", 0.01)
    q, bot = guests.Sorter(house.listed, USER_ID), _bot(house.folder)
    assert await asyncio.wait_for(bot.get_updates(timeout=0), 2) == ()
    waiting = asyncio.create_task(bot.get_updates(timeout=5))
    await asyncio.sleep(0.05)
    assert not waiting.done()
    await q.put(_update(9, GUEST))
    assert [u.update_id for u in await asyncio.wait_for(waiting, 2)] == [9]


async def test_a_guests_argus_does_not_start_without_its_folder(tmp_path):
    with pytest.raises(RuntimeError, match="ARGUS_INBOX"):
        await guests.Inbox(tmp_path / "none").initialize()


# ---- both programs, one after the other, on a made-up Telegram -----------------------------------

@pytest.fixture
def settings(monkeypatch, tmp_path):
    """``put(**changes)``: the settings every module of the chat sees from now on."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("ARGUS_VAULT_ROOT", str(tmp_path / "vault"))
    base = replace(config.Settings.load(), telegram_allowed_user_id=USER_ID, media_only=False, webapp_enabled=False,
                   guests=None, inbox=None, checkpoint_db=tmp_path / "cp.sqlite", library_db=tmp_path / "lib.sqlite")
    now = {"s": base}
    for module in (bot_app, bot_media, history, delete, engines_cmd, read):
        monkeypatch.setattr(module, "get_settings", lambda: now["s"])

    def put(**changes):
        now["s"] = replace(base, **changes)
        return now["s"]
    return put


async def _run(app, until) -> None:
    async with app:
        await app.start()
        await app.updater.start_polling()
        try:
            async with asyncio.timeout(10):
                while not until():
                    await asyncio.sleep(0.01)
        finally:
            await app.updater.stop()
            await app.stop()


@pytest.fixture
def telegram(monkeypatch):
    """``waiting``: what it has for the bot; ``said``: what the bot sent; ``asked``: all it was called for."""
    t = SimpleNamespace(waiting=[], said=[], asked=[])

    async def answer(self, url, method, request_data=None, **_kw):
        what, p = url.rsplit("/", 1)[1], request_data.parameters if request_data else {}
        t.asked.append(what)
        result = True
        if what == "getMe":
            result = {"id": 123456, "is_bot": True, "first_name": "Argus", "username": "argus_bot"}
        elif what == "getUpdates":
            result, t.waiting = t.waiting, []
            await asyncio.sleep(0.01)
        elif what == "sendMessage":
            t.said.append((p["chat_id"], p["text"]))
            result = {"message_id": 5, "date": 1766000000, "chat": {"id": p["chat_id"], "type": "private"}}
        return 200, json.dumps({"ok": True, "result": result}).encode()
    monkeypatch.setattr(HTTPXRequest, "do_request", answer)
    monkeypatch.setattr(guests, "LOOK_S", 0.01)
    return t


async def test_a_guest_whose_message_did_not_get_there_hears_it(house, settings, telegram):
    """To Telegram it has arrived, so it does not come again; "Unauthorized." or nothing at all would mislead."""
    house.folder.rmdir()
    telegram.waiting = [u.to_dict() for u in (_update(1, GUEST), _update(2, GUEST, "a longer one", entities=[]), _update(3, STRANGER, "/help"))]
    settings(guests=house.listed)
    await _run(bot_app.build_application(), lambda: len(telegram.said) == 3)
    (who, text), again, refused = telegram.said
    assert who == GUEST and "did not reach your Argus" in text and again == (who, text)
    assert refused == (STRANGER, "Unauthorized.")


async def test_a_guest_is_answered_by_their_own_argus_with_the_same_bot(house, settings, telegram):
    said, asked = telegram.said, telegram.asked
    telegram.waiting = [_update(1, GUEST).to_dict(), _update(2, USER_ID, "/help").to_dict()]

    settings(guests=house.listed)
    await _run(bot_app.build_application(), lambda: said)
    assert [chat for chat, _ in said] == [USER_ID], "the owner's says nothing to the guest"
    assert (house.folder / "1.json").is_file()

    said.clear(), asked.clear()
    settings(inbox=house.folder, telegram_allowed_user_id=GUEST)
    await _run(bot_app.build_application(), lambda: said and not list(house.folder.iterdir()))
    assert said == [(GUEST, common.GUEST_HELP)]
    assert "getUpdates" not in asked, "Telegram gives them to one program only"


# ---- the guest's chat: research, and no media ----------------------------------------------------

@pytest.fixture
def visitor(settings, house):
    return settings(inbox=house.folder, telegram_allowed_user_id=GUEST)


def _chat(text: str = "", **message) -> MagicMock:
    u = MagicMock()
    u.effective_user.id = u.effective_chat.id = GUEST
    u.message = MagicMock(text=text, reply_text=AsyncMock(), **message)
    return u


def _ctx() -> MagicMock:
    ctx = MagicMock(args=[])
    ctx.application.bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=7))
    ctx.application.bot_data = {"library": MagicMock()}
    return ctx


def _taps(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def test_only_the_research_commands_are_there(visitor):
    app = bot_app.build_application()
    assert {c for group in app.handlers.values() for h in group if isinstance(h, CommandHandler) for c in h.commands} == {
        "start", "help", "research", "ask", "formats", "read", "runs", "report", "continue", "append", "status", "cancel",
        "engines", "delete"}


async def test_start_says_what_it_does_and_brings_the_button_of_the_app(visitor, monkeypatch):
    monkeypatch.setattr(history.webapp_server, "menu_button", button := AsyncMock())
    ctx = _ctx()
    await history.help_cmd(_chat(), ctx)
    text = ctx.application.bot.send_message.await_args.kwargs["text"]
    assert all(c in text for c in ("/research", "/ask", "/read", "/runs", "/report"))
    assert not any(w in text for w in ("/media", "/find", "/fetch", "mp3", "vault", "/swiss", "/repos", "download"))
    button.assert_awaited_once_with(ctx.application)          # refused at the start: Telegram did not know the chat yet


async def test_a_link_of_any_site_can_be_read_or_researched(visitor):
    u = _chat(f"look: {YOUTUBE} and {ARTICLE}")
    await bot_app.on_text(u, _ctx())
    u.message.reply_text.assert_awaited_once()
    taps = _taps(u.message.reply_text.await_args.kwargs["reply_markup"])
    assert [t.rsplit(":", 1)[0] for t in taps] == ["rd:read", "rd:res"] * 2


async def test_a_file_is_a_source_or_gets_a_word(visitor, monkeypatch):
    seen = []

    async def takes(update, _ctx):
        seen.append(update)
        return len(seen) == 1
    monkeypatch.setattr(sources_card, "handle_file", takes)
    kept = AsyncMock()
    monkeypatch.setattr(bot_media.ms, "import_file", kept)
    first, second = _chat(), _chat()
    await bot_media.handle_file(first, _ctx())
    first.message.reply_text.assert_not_awaited()
    await bot_media.handle_file(second, _ctx())
    assert "Sources" in second.message.reply_text.await_args.args[0]
    kept.assert_not_awaited()
    app = bot_app.build_application()
    assert any(getattr(h, "callback", None) is bot_media.handle_file for group in app.handlers.values() for h in group)


async def test_delete_offers_the_runs_and_the_notes_given_to_them(visitor):
    u = _chat()
    await delete.delete_cmd(u, _ctx())
    kb = u.message.reply_text.await_args.kwargs["reply_markup"]
    assert _taps(kb) == ["del:cat:runs", "del:cat:transcript"]
    assert [b.text for row in kb.inline_keyboard for b in row] == ["🗂 Runs", "📝 Notes"]


async def test_no_text_sends_a_guest_to_what_is_not_there(visitor, monkeypatch):
    lib = MagicMock(list_runs=AsyncMock(return_value=[{"run_id": "abc", "status": "done", "length": "brief", "topic": "t"}]),
                    resolve_run=AsyncMock(return_value={"run_id": "abc"}))
    for command, args, has in ((history.append_cmd, [], "/runs"), (history.append_cmd, ["abc", "no address"], "URLs"),
                               (history.runs_cmd, [], "/append"), (engines_cmd.engines_cmd, ["what"], "/engines models")):
        u, ctx = _chat(), _ctx()
        ctx.args, ctx.application.bot_data["library"] = args, lib
        await command(u, ctx)
        said = u.message.reply_text.await_args.args[0]
        assert has in said and not any(w in said for w in ("transcri", "asset")), said

    refused = SimpleNamespace(ok=False, error="blocked", rungs_tried=[])
    monkeypatch.setattr(fetchers, "fetch", lambda *_a, **_kw: refused)
    look = lambda: additions.look({"url": YOUTUBE}, question="q", brief=None, rc=SimpleNamespace(fetch=None), paid=False)[0].why  # noqa: E731
    monkeypatch.delenv("ARGUS_INBOX", raising=False)
    assert "under Media" in look()
    monkeypatch.setenv("ARGUS_INBOX", str(visitor.inbox))
    assert "transcript as a note" in look() and "Media" not in look()


@pytest.mark.parametrize("data,there", [
    ("rd:res:1", True), ("src:open:abc", True), ("plan:ok:abc", True), ("del:cat:runs", True),
    ("m:dl:1", False), ("vc:ok:_", False), ("qs:set:720", False), ("mx:tr:5", False), ("mx:inv:5", False), ("rp:ok:5.1", False),
    ("bk:pg:0", False), ("t:send:5", False)])
async def test_a_made_up_tap_reaches_no_media(visitor, monkeypatch, data, there):
    """No button here sends the second kind, but an altered Telegram app can."""
    reached = []

    async def handler(*_a):
        reached.append(data)
    for module, names in ((bot_media, ("handle_callback", "handle_card_callback", "handle_quality_callback", "handle_item_callback")),
                          *((m, ("handle_callback",)) for m in (delete, bot_app.repos, read, sources_card, bot_app.research))):
        for name in names:
            monkeypatch.setattr(module, name, handler)
    u = _chat()
    u.callback_query.data, u.callback_query.answer = data, AsyncMock()
    await bot_app.on_callback(u, _ctx())
    assert reached == ([data] if there else [])


# ---- the console: one address, everybody at their own --------------------------------------------

def _paths(app) -> set[str]:
    return {r.resource.canonical for r in app.router.routes() if r.resource is not None}


def test_a_guests_console_has_no_media_and_no_updates(tmp_path):
    everything, some = (_paths(make_app(FakeRuns(), reports_root=tmp_path, settings=media_settings(tmp_path), guest=g))
                        for g in (False, True))
    gone = {p for p in everything if p.startswith(("/api/media", "/api/bookmarks", "/api/updates", "/files"))}
    assert len(gone) > 25 and some == everything - gone
    assert {"/", "/api/me", "/api/runs", "/api/engines", "/api/recipes", "/api/looks", "/api/runs/{id}/sources"} <= some


@pytest.fixture
async def two(tmp_path, house):
    """The owner's console, and a guest's behind it: ``ask(method, path, user, …)`` goes to the owner's address."""
    mine, theirs = FakeRuns(), FakeRuns()
    behind = make_app(theirs, reports_root=tmp_path, library=FakeLibrary(), guest=True, allowed_user_id=GUEST)
    front = make_app(mine, reports_root=tmp_path, library=FakeLibrary(), guests=house.listed)
    seed_run(mine, front, "owners01", topic="the owner's")
    seed_run(theirs, behind, "guests01", topic="the guest's")
    far = TestServer(behind)
    await far.start_server()
    house.listed.write_text(f"{GUEST} {far.port} {house.folder}\n", encoding="utf-8")
    async with TestClient(TestServer(front)) as c:
        async def ask(method, path, user, headers=None, **kw):
            r = await c.request(method, path, headers=headers or auth(user), **kw)
            return r.status, await r.json()
        yield SimpleNamespace(ask=ask, far=far, mine=mine, theirs=theirs, client=c)
    await far.close()


async def test_everybody_sees_their_own_runs_at_the_same_address(two):
    for user, run, other, guest in ((USER_ID, "owners01", "guests01", False), (GUEST, "guests01", "owners01", True)):
        status, me = await two.ask("GET", "/api/me", user)
        assert (status, me["user"]["id"], me["bot"]["guest"]) == (200, user, guest)
        status, body = await two.ask("GET", "/api/runs?limit=50", user)
        assert (status, [r["run_id"] for r in body["runs"]]) == (200, [run])
        assert (await two.ask("GET", f"/api/runs/{run}", user))[0] == 200
        status, body = await two.ask("GET", f"/api/runs/{other}", user)
        assert (status, body["error"]["code"]) == (404, "not_found")


async def test_what_a_guest_starts_starts_at_theirs(two):
    status, body = await two.ask("POST", "/api/runs", GUEST, json={"topic": "why is the sky blue — é"})
    assert (status, body["outcome"]) == (200, "started")
    assert not two.mine.calls
    (name, args), = two.theirs.calls
    assert (name, args["topic"], args["chat_id"], args["user_id"]) == ("start_run", "why is the sky blue — é", GUEST, GUEST)
    status, body = await two.ask("POST", "/api/runs", GUEST, data=b"{no json", headers={**auth(GUEST), "Content-Type": "application/json"})
    assert (status, body["error"]["code"]) == (400, "bad_request"), "their Argus's own words come back"


async def test_nobody_else_gets_through(two):
    for headers, status, code in ((auth(STRANGER), 403, "wrong_user"), (auth(GUEST, auth_date=1), 401, "expired"),
                                  (auth(GUEST, token="123456:another-token"), 401, "hash_mismatch"), ({"X": "1"}, 401, "missing_field")):
        got, body = await two.ask("GET", "/api/runs", None, headers=headers)
        assert (got, body["error"]["code"]) == (status, code)


async def test_off_the_list_is_out(two, house):
    assert (await two.ask("GET", "/api/me", GUEST))[0] == 200
    house.listed.write_text("", encoding="utf-8")
    status, body = await two.ask("GET", "/api/me", GUEST)
    assert (status, body["error"]["code"]) == (403, "wrong_user")


async def test_a_guest_whose_argus_is_down_is_told_and_the_owner_is_not_touched(two, caplog):
    caplog.set_level(logging.WARNING, logger="argus.webapp")
    await two.far.close()
    status, body = await two.ask("GET", "/api/me", GUEST)
    assert (status, body["error"]["code"]) == (502, "not_running")
    assert str(GUEST) not in caplog.text
    assert (await two.ask("GET", "/api/me", USER_ID))[0] == 200


@pytest.fixture
async def another(house):
    """``await another(handler)``: a program at the guest's port that answers everything with ``handler``."""
    servers = []

    async def serve(handler):
        program = web.Application()
        program.router.add_route("*", "/{any:.*}", handler)
        servers.append(there := TestServer(program))
        await there.start_server()
        house.listed.write_text(f"{GUEST} {there.port} {house.folder}\n", encoding="utf-8")
    yield serve
    for there in servers:
        await there.close()


async def test_a_guest_whose_argus_hangs_is_told_the_same(two, another, monkeypatch):
    assert api.PASS_ON_S < inspect.signature(BaseRunner.__init__).parameters["shutdown_timeout"].default, (
        "a request that waits longer than that holds up the stop of the owner's Argus")
    monkeypatch.setattr(api, "PASS_ON_S", 0.2)

    async def never(_request):
        await asyncio.sleep(3600)
    await another(never)
    status, body = await two.ask("GET", "/api/me", GUEST)
    assert (status, body["error"]["code"]) == (502, "not_running")


async def test_a_guests_argus_sends_the_owners_nowhere(two, another):
    """The owner's may reach programs of the machine that a guest's may not, so it goes to no address that one names."""
    reached = []

    async def elsewhere(request):
        reached.append((request.path, dict(request.query)))
        raise web.HTTPTemporaryRedirect("/another/program")
    await another(elsewhere)
    r = await two.client.get("/api/runs/r1/files/pdf?format=html&name=a%26b", headers=auth(GUEST), allow_redirects=False)
    assert reached == [("/api/runs/r1/files/pdf", {"format": "html", "name": "a&b"})], "all of the question, and once"
    assert r.status == 307 and "Location" not in r.headers


async def test_a_guests_argus_cannot_fill_the_memory_of_the_owners(two, another, monkeypatch):
    monkeypatch.setattr(api, "ANSWER_BYTES", 100_000)
    packed = gzip.compress(bytes(1_000_000))

    async def small_until_it_is_unpacked(_request):
        return web.Response(body=packed, headers={"Content-Type": "application/json", "Content-Encoding": "gzip"})
    await another(small_until_it_is_unpacked)
    r = await two.client.get("/api/me", headers=auth(GUEST))
    assert (r.status, await r.read()) == (200, packed), "as it came"

    async def without_an_end(request):
        r = web.StreamResponse(headers={"Content-Type": "application/json"})
        await r.prepare(request)
        while True:
            await r.write(bytes(10_000))
    await another(without_an_end)
    status, body = await asyncio.wait_for(two.ask("GET", "/api/me", GUEST), 10)
    assert (status, body["error"]["code"]) == (502, "not_running")


async def test_a_list_that_names_the_owners_own_port_goes_round_only_once(two, house, monkeypatch):
    monkeypatch.setattr(api, "PASS_ON_S", 1)
    house.listed.write_text(f"{GUEST} {two.client.port} {house.folder}\n", encoding="utf-8")
    status, body = await two.ask("GET", "/api/me", GUEST)
    assert (status, body["error"]["code"]) == (403, "wrong_user")


_PAGE = """
    const [, view, bot, said] = process.argv;
    document.documentElement = { dataset: bot ? { bot } : {} };
    globalThis.window = { UI: { init() {} } };
    const api = await import(new URL("../api.js", view));
    const m = await import(view);
    const asked = [], made = {};
    const el = (q) => made[q] ??= { html: "", set innerHTML(v) { this.html = v; }, dataset: {}, addEventListener() {}, scrollIntoView() {},
                                    querySelector: el, querySelectorAll: () => [] };
    const ask = (what) => async () => {
      asked.push(what);
      if (said) return JSON.parse(said);
      throw new api.ApiError(404, "not_found", "nothing");
    };
    Object.assign(api.get, { presets: ask("presets"), engines: ask("engines") });
    Object.assign(api.media, { settings: ask("media"), places: ask("places") });
    api.updates.list = ask("updates");
"""


def _page(view: str, bot: str, said: str = "") -> tuple[list[str], str]:
    """What the page of ``view`` asks the console for, and its text, for a guest's ``bot`` or the owner's ("")."""
    got = _node(_PAGE + """
        await m.render(el("page"), [], { crumbs() {} });
        process.stdout.write(JSON.stringify([asked.sort(), made.page.html]));
    """, (server.STATIC_DIR / "views" / view).as_uri(), bot, said)
    return got[0], got[1]


def test_the_settings_of_a_guest_are_those_of_their_research():
    asked, html = _page("settings.js", "guest")
    assert asked == ["presets"] and "New runs" in html and "Themes" in html and 'href="#/engines"' in html
    assert not any(w in html for w in ("Downloads", "Backend", "media", "speech"))
    asked, html = _page("settings.js", "")
    assert asked == ["media", "places", "presets", "updates"] and "Downloads" in html and "Backend" in html and "speech" in html


async def test_the_engines_of_a_guest_have_no_speech_to_text(two, monkeypatch, tmp_path):
    monkeypatch.setattr(registry, "_state", registry._State())
    monkeypatch.setenv("T_WEB_FIXED_KEY", "sk-test-not-shown")
    (tmp_path / "engines.json").write_text(json.dumps(ENGINES), encoding="utf-8")
    await registry.load_config([tmp_path / "engines.json"], library=FakeLibrary())
    status, body = await two.ask("GET", "/api/engines", GUEST)
    assert status == 200
    for bot, there in (("guest", False), ("", True)):
        asked, html = _page("engines.js", bot, json.dumps(body))
        assert asked == ["engines"] and 'id="profiles"' in html and ('id="transcriber"' in html) is there


def test_a_note_that_waits_leads_a_guest_nowhere():
    for bot, want in (("guest", "Note 12"), ("", '<a href="#/media/item/12">Library item 12</a>')):
        got = _node(_PAGE + """process.stdout.write(JSON.stringify([m.queuedHtml("asset:12"), m.queuedHtml("https://a.b/?x=<")]));""",
                    (server.STATIC_DIR / "views" / "run.js").as_uri(), bot)
        assert got == [want, "https://a.b/?x=&lt;"]


async def test_a_large_note_of_a_guest_gets_through(two):
    body = {"items": [{"text": "x" * 2_000_000, "name": "long.md"}]}
    status, answer = await two.ask("POST", "/api/runs/guests01/sources", GUEST, json=body)
    assert (status, answer["outcome"]) == (200, "updated")
    assert [(name, len(args["items"][0]["text"])) for name, args in two.theirs.calls] == [("add_sources", 2_000_000)]


_APP = """
    const [, app] = process.argv;
    // a page that has every part asked for, each of which takes everything; what app.js sets there can be read
    const parts = new Map(), heard = {}, removed = [], asked = [];
    const part = (name) => {
      if (!parts.has(name)) {
        const has = { dataset: {}, addEventListener: (what, f) => { heard[`${name} ${what}`] = f; }, remove: () => removed.push(name),
                      querySelector: (q) => part(q), querySelectorAll: () => [] };
        parts.set(name, new Proxy(() => {}, { set: (_, k, v) => { has[k] = v; return true; },
          get: (_, k) => (k in has ? has[k] : k === "then" || typeof k === "symbol" ? undefined : part(`${name}.${k}`)) }));
      }
      return parts.get(name);
    };
    Object.assign(globalThis, {
      window: globalThis, UI: { init() {} }, innerHeight: 800, scrollY: 0, scrollTo() {}, addEventListener() {}, dispatchEvent() {},
      matchMedia: () => ({ matches: false, addEventListener() {} }), getComputedStyle: () => ({ getPropertyValue: () => "" }),
      location: { hash: "", search: "", pathname: "/", replace() {} }, history: { length: 1 }, sessionStorage: { getItem: () => null, setItem() {} },
      localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
      document: { documentElement: part("html"), body: part("body"), addEventListener() {}, querySelector: (q) => part(q),
                  querySelectorAll: (q) => (q === "#nav [data-media]" ? [part("the Media tab")] : []), createElement: () => part("a box") },
    });
    let down = true;
    globalThis.fetch = async (path) => {
      asked.push(path);
      const body = down ? { error: { code: "not_running", message: "try again in a minute" } }
        : path === "/api/me" ? { user: { id: 7, first_name: "G" }, bot: { guest: true, version: "1" }, appearance: {} } : { runs: [] };
      return new Response(JSON.stringify(body), { status: down ? 502 : 200, headers: { "Content-Type": "application/json" } });
    };
    const until = async (done) => { for (let i = 0; i < 300 && !done(); i += 1) await new Promise((r) => setTimeout(r, 10)); };
    const now = () => ({ asked: asked.splice(0), media: !removed.includes("the Media tab"), bot: part("html").dataset.bot ?? null, who: part("#who").textContent });
    await import(app);
    await until(() => typeof part("#who").textContent === "string");
    const seen = [now()];
    down = false;
    heard["#refresh click"]();
    await until(() => asked.some((path) => path.startsWith("/api/runs")));
    seen.push(now());
    heard["#refresh click"]();
    await until(() => asked.length);
    process.stdout.write(JSON.stringify([...seen, now()]));
    process.exit(0);
"""


def test_a_guest_who_came_while_their_argus_was_down_gets_their_own_page_all_the_same():
    """Who is signed in decides which pages there are, so the app asks until it is told, and then no more."""
    down, back, later = _node(_APP, (server.STATIC_DIR / "app.js").as_uri())
    assert (down["asked"], down["who"], down["bot"], down["media"]) == (["/api/me"], "not reachable", None, True)
    assert (back["asked"], back["bot"], back["media"]) == (["/api/me", "/api/runs?limit=50"], "guest", False)
    assert back["who"].startswith("Signed in as G")
    assert later["asked"] == ["/api/runs?limit=50"]


async def test_the_page_itself_is_the_same_for_all(two):
    r = await two.client.get("/")
    page = await r.text()
    assert r.status == 200 and "data-bot" not in page
    assert '<li data-media><a href="#/media"' in page, "app.js takes this one away for a guest"

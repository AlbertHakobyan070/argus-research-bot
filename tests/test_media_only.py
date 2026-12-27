"""ARGUS_MEDIA_ONLY: the same bot for somebody who only saves and converts media. Research, its commands and its
addresses in the console are not there at all, a link of any site goes to the download card, nothing asks a model."""
from __future__ import annotations

import asyncio
import json
import logging
import socket
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from telegram.ext import CommandHandler

from argus import config, media, media_service as ms, places, tools
from argus.bot import app as bot_app, common, delete, history, media as bot_media
from argus.library import Library
from argus.media import MediaResult
from webapp_fakes import USER_ID, FakeRuns, auth, make_app, media_settings

ARTICLE = "https://example.com/a-page-with-a-video"
TIKTOK = "https://www.tiktok.com/@someone/video/7106594312292453675"
YOUTUBE = "https://youtu.be/jNQXAC9IVRw"


@pytest.fixture
def solo(monkeypatch, tmp_path):
    """Settings of a media-only bot, seen by every module of the chat."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST-not-a-real-token")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", str(USER_ID))
    monkeypatch.setenv("ARGUS_VAULT_ROOT", str(tmp_path))
    s = replace(config.Settings.load(), media_only=True, webapp_enabled=False, checkpoint_db=tmp_path / "cp.sqlite",
                library_db=tmp_path / "lib.sqlite")
    for module in (bot_app, bot_media, history, delete):
        monkeypatch.setattr(module, "get_settings", lambda: s)
    bot_media._video_pool.clear()
    yield s
    bot_media._video_pool.clear()


def _update(text: str = "") -> MagicMock:
    u = MagicMock()
    u.effective_user.id = u.effective_chat.id = USER_ID
    u.message.text = text
    u.message.reply_text = AsyncMock()
    return u


def _ctx(*args: str) -> MagicMock:
    ctx = MagicMock()
    ctx.args = list(args)
    ctx.application.bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=7))
    ctx.application.bot_data = {"library": MagicMock()}
    return ctx


def _buttons(markup) -> list[str]:
    return [b.callback_data or b.web_app.url for row in markup.inline_keyboard for b in row]


# ---- the setting ---------------------------------------------------------------------------------

def test_it_is_off_unless_it_is_set(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST-not-a-real-token")
    monkeypatch.delenv("ARGUS_MEDIA_ONLY", raising=False)
    assert config.Settings.load().media_only is False
    monkeypatch.setenv("ARGUS_MEDIA_ONLY", "true")
    assert config.Settings.load().media_only is True
    monkeypatch.setenv("ARGUS_MEDIA_ONLY", "perhaps")
    with pytest.raises(ValueError, match="ARGUS_MEDIA_ONLY"):
        config.Settings.load()


# ---- the chat ------------------------------------------------------------------------------------

def _commands(app) -> set[str]:
    return {c for group in app.handlers.values() for h in group if isinstance(h, CommandHandler) for c in h.commands}


def test_only_the_media_commands_are_there(solo):
    assert _commands(bot_app.build_application()) == {
        "start", "help", "delete", "video", "find", "fetch", "quality", "transcript", "transcripts", "media", "rename",
        "widgets"}


async def test_start_and_help_say_what_it_does_and_nothing_of_research(solo):
    ctx = _ctx()
    await history.help_cmd(_update(), ctx)
    text = ctx.application.bot.send_message.await_args.kwargs["text"]
    assert "link" in text and "mp3" in text and "/media" in text
    assert not any(w in text for w in ("research", "/ask", "/runs", "/engines", "/repos", "/swiss"))

    ctx = _ctx("full")                           # the long guide is about research
    await history.help_cmd(_update(), ctx)
    ctx.application.bot.send_document.assert_not_called()
    assert ctx.application.bot.send_message.await_args.kwargs["text"] == text


async def test_start_brings_the_button_of_the_app(solo, monkeypatch):
    monkeypatch.setattr(history.webapp_server, "menu_button", button := AsyncMock())
    stranger, ctx = _update(), _ctx()
    stranger.effective_user.id = USER_ID + 1
    await history.help_cmd(stranger, ctx)
    button.assert_not_awaited()
    await history.help_cmd(_update(), ctx)
    button.assert_awaited_once_with(ctx.application)


async def test_a_link_of_any_site_gets_the_download_buttons(solo):
    u = _update(f"look: {TIKTOK} and {ARTICLE} and {YOUTUBE}")
    await bot_app.on_text(u, _ctx())
    u.message.reply_text.assert_awaited_once()
    assert [r["url"] for r in bot_media._pool_get(f"tg:{USER_ID}")] == [TIKTOK, ARTICLE, YOUTUBE]
    assert [r["platform"] for r in bot_media._pool_get(f"tg:{USER_ID}")] == ["tiktok", "link", "youtube"]
    assert "m:dl:3" in _buttons(u.message.reply_text.await_args.kwargs["reply_markup"])

    u = _update("just words")
    await bot_app.on_text(u, _ctx())
    u.message.reply_text.assert_not_awaited()


async def test_fetch_takes_a_link_of_any_site(solo, monkeypatch):
    asked = []
    monkeypatch.setattr(bot_media, "_fetch_one_media", lambda _app, _chat, url: asked.append(url))
    await bot_media.fetch_cmd(_update(), _ctx(TIKTOK, ARTICLE))
    assert asked == [TIKTOK, ARTICLE]


async def test_the_card_downloads_what_it_could_read(solo, monkeypatch):
    seen = {}

    async def download(url, **kw):
        seen.update(kw, url=url)
        return MediaResult(ok=False, url=url, platform="other", error="nothing there")
    monkeypatch.setattr(bot_media, "download_media", download)
    monkeypatch.setattr(bot_media.cards, "settle", AsyncMock())
    card = bot_media.cards.Card(chat_id=USER_ID, url=ARTICLE, platform="", quality="720")
    await bot_media._fetch_one_media(_ctx().application, USER_ID, ARTICLE, card=card)
    assert seen["url"] == ARTICLE and seen["any_url"] is True and seen["audio"] is None


def test_an_item_has_no_button_that_asks_a_model(solo):
    app = SimpleNamespace(bot_data={"webapp_public_url": "https://argus.example"})
    item = {"asset_id": 5, "kind": "media", "path": "a.mp4", "meta": {}}
    assert _buttons(bot_media._item_keyboard(app, item)) == ["mx:mp3:5", "mx:tr:5", "https://argus.example/#/media/item/5"]


async def test_the_library_card_speaks_of_no_tags_to_review(solo):
    ctx, u = _ctx(), _update()
    ctx.application.bot_data = {"library": MagicMock(search_assets=AsyncMock(return_value=([], 3)),
                                                     asset_facets=AsyncMock(return_value={"tags": [], "pending": 0})),
                                "webapp_public_url": "https://argus.example"}
    await bot_media.media_cmd(u, ctx)
    text, kb = u.message.reply_text.await_args.args[0], u.message.reply_text.await_args.kwargs["reply_markup"]
    assert "3 item(s)" in text and "suggestion" not in text and "untagged" not in text
    assert _buttons(kb) == ["https://argus.example/#/media", "https://argus.example/#/media/get"]


async def test_delete_offers_media_and_transcripts(solo):
    u = _update()
    await delete.delete_cmd(u, _ctx())
    assert _buttons(u.message.reply_text.await_args.kwargs["reply_markup"]) == ["del:cat:media", "del:cat:transcript"]


@pytest.mark.parametrize("data,there", [
    ("m:dl:1", True), ("vc:ok:_", True), ("qs:set:720", True), ("mx:mp3:5", True), ("mx:tr:5", True), ("del:cat:media", True),
    ("t:send:5", True), ("mx:tag:5", False), ("mx:inv:5", False), ("mx:ok:5", False), ("rp:ok:5.1", False), ("bk:pg:0", False),
    ("rd:res:1", False), ("src:open:abc", False), ("plan:ok:abc", False)])
async def test_a_made_up_tap_reaches_nothing_that_is_not_there(solo, monkeypatch, data, there):
    """No button here sends the second kind, but an altered Telegram app can."""
    reached = []

    async def handler(*_a):
        reached.append(data)
    for module, names in ((bot_media, ("handle_callback", "handle_card_callback", "handle_quality_callback", "handle_item_callback")),
                          *((m, ("handle_callback",)) for m in (delete, bot_app.repos, bot_app.read, bot_app.sources_card, bot_app.research))):
        for name in names:
            monkeypatch.setattr(module, name, handler)
    u = _update()
    u.callback_query.data, u.callback_query.answer = data, AsyncMock()
    await bot_app.on_callback(u, _ctx())
    assert reached == ([data] if there else [])


# ---- the start -----------------------------------------------------------------------------------

async def test_the_start_sends_no_word_about_engines_and_asks_no_model(solo, monkeypatch, tmp_path, caplog):
    engines = tmp_path / "engines.json"
    engines.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("ARGUS_ENGINES_FILE", str(engines))
    monkeypatch.setattr("argus.webapp.server.get_settings", lambda: solo)
    caplog.set_level(logging.WARNING, logger="argus.bot")
    before = Library(solo.library_db)
    await before.open()
    await ms.save_settings(before, {"auto_tag": True, "swiss_sync": True})
    await before.close()
    app = MagicMock(bot_data={})
    app.bot.send_message = AsyncMock()
    try:
        await bot_app._post_init(app)
        kept = await ms.load_settings(app.bot_data["library"])
        assert (kept["auto_tag"], kept["swiss_sync"]) == (False, False)
        assert await ms.maybe_autotag(app.bot_data["library"], 1, "a title") is None
    finally:
        await bot_app._post_shutdown(app)
    app.bot.send_message.assert_not_awaited()
    assert any("invalid JSON" in r.getMessage() for r in caplog.records), "it stays in the log"


# ---- the console ---------------------------------------------------------------------------------

def _paths(app) -> set[str]:
    return {r.resource.canonical for r in app.router.routes() if r.resource is not None}


def _console(tmp_path, *, media_only: bool, library=None):
    return make_app(FakeRuns(), reports_root=tmp_path, library=library, settings=media_settings(tmp_path), media_only=media_only)


def test_the_console_has_no_research_addresses(tmp_path):
    everything, some = (_paths(_console(tmp_path, media_only=m)) for m in (False, True))
    gone = {p for p in everything if p.startswith(("/api/runs", "/api/engines", "/api/config", "/api/formats", "/api/updates",
                                                   "/api/recipes", "/api/settings", "/api/bookmarks"))}
    gone |= {f"/api/media/{{id}}/{what}" for what in ("tag", "investigate", "repos", "bookmark", "attach")}
    gone |= {"/api/media/tag-untagged", "/api/media/swiss-sync"}
    assert len(gone) > 25 and gone <= everything
    assert some == everything - gone
    assert {"/", "/api/me", "/api/looks", "/api/appearance", "/api/media", "/api/media/fetch", "/api/media/places",
            "/api/media/{id}/convert", "/api/media/{id}/transcribe", "/api/media/{id}/tags", "/files/{token}/{name}"} <= some


async def test_the_page_is_told(tmp_path):
    lib = Library(tmp_path / "lib.sqlite")
    await lib.open()
    try:
        for media_only in (True, False):
            async with TestClient(TestServer(_console(tmp_path, media_only=media_only, library=lib))) as c:
                for path in ("/", "/static/index.html"):
                    r = await c.get(path)
                    assert r.status == 200 and r.content_type == "text/html" and "Content-Security-Policy" in r.headers
                    assert ('<html data-bot="media" lang="en">' in await r.text()) is media_only, path
                assert (await c.get("/api/me", headers=auth())).status == 200
                r = await c.get("/api/runs", headers=auth())
                assert r.status == (404 if media_only else 200)
                if media_only:
                    assert json.loads(await r.text())["error"]["code"] == "not_found"
    finally:
        await lib.close()


async def test_the_console_cannot_switch_on_what_is_not_there(tmp_path):
    lib = Library(tmp_path / "lib.sqlite")
    await lib.open()
    try:
        async with TestClient(TestServer(_console(tmp_path, media_only=True, library=lib))) as c:
            for key in ("auto_tag", "swiss_sync"):
                r = await c.put("/api/media/settings", json={key: True, "mp3_quality": "v0"}, headers=auth())
                assert r.status == 400 and key in (await r.json())["error"]["message"]
            assert (await ms.load_settings(lib))["mp3_quality"] == "320"
            assert (await c.put("/api/media/settings", json={"mp3_quality": "v0"}, headers=auth())).status == 200
            assert (await ms.load_settings(lib))["mp3_quality"] == "v0"
    finally:
        await lib.close()


# ---- links that lead inside ----------------------------------------------------------------------

@pytest.fixture
def dns(monkeypatch):
    """Host names and what they resolve to; the hosts that were looked up."""
    known, asked = {"inside.example": "10.0.0.5", "example.com": "93.184.215.14"}, []

    def getaddrinfo(host, *_a, **_k):
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (known[host], 0))]
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return asked


@pytest.fixture
def fetched(monkeypatch):
    """The links that reach the downloader of this machine."""
    out = []

    async def download(url, **_kw):
        out.append(url)
        return MediaResult(ok=True, url=url, platform="other", path="a.mp4")

    async def probe(url, **_kw):
        out.append(url)
        return {"title": "t"}

    def transcript(url, **_kw):
        out.append(url)
        return tools.YouTubeTranscriptResult(ok=True, url=url, transcript_text="t")
    monkeypatch.setattr(tools, "youtube_video_transcript", transcript)
    monkeypatch.setattr(media, "download_media", download)
    monkeypatch.setattr(media, "probe_url", probe)
    monkeypatch.setattr(places, "_public_only", False)           # put back after the test
    monkeypatch.delenv("ARGUS_HELPERS", raising=False)
    return out


@pytest.mark.parametrize("url", ["http://127.0.0.1:8787/api/me", "http://169.254.169.254/latest", "http://[::1]/a.mp4",
                                 "http://inside.example/a.mp4", "http://100.64.0.2:8791/"])
async def test_a_link_to_an_inside_address_is_refused(url, dns, fetched, tmp_path):
    await places.load(MagicMock(get_json=AsyncMock(return_value={})), public_only=True)
    with pytest.raises(RuntimeError, match="private address"):
        await places.probe_url(url)
    r = await places.download_media(url, dest_root=tmp_path, any_url=True)
    assert not r.ok and "private address" in r.error
    r = await asyncio.to_thread(places.youtube_video_transcript, url)
    assert not r.ok and "private address" in r.error
    assert fetched == []


async def test_other_links_pass_and_a_known_site_is_not_looked_up(dns, fetched, tmp_path):
    await places.load(MagicMock(get_json=AsyncMock(return_value={})), public_only=True)
    for url in (ARTICLE, TIKTOK):
        assert (await places.download_media(url, dest_root=tmp_path, any_url=True)).ok
        assert await places.probe_url(url)
    assert fetched == [ARTICLE, ARTICLE, TIKTOK, TIKTOK] and set(dns) == {"example.com"}


async def test_the_owners_own_bot_may_fetch_from_its_network(dns, fetched, tmp_path):
    await places.load(MagicMock(get_json=AsyncMock(return_value={})))
    assert (await places.download_media("http://inside.example/a.mp4", dest_root=tmp_path, any_url=True)).ok
    assert fetched == ["http://inside.example/a.mp4"] and dns == []


def test_help_text_fits_one_message():
    assert len(common.MEDIA_HELP) < common.TG_LIMIT

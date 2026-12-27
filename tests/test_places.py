"""Which tool on which machine fetches a link (argus.places), and the helper that does it on another
machine (argus.helper). The two talk over real HTTP here; only yt-dlp is a stub script."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from html import unescape
import textwrap
import threading
import time
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, unused_port

from argus import helper, media, media_service as ms, places, tools, transcribe
from argus.bot import media as bot_media
from argus.library import Library
from argus.media import MediaResult
from test_recipes_page import _js
from webapp_fakes import FakeRuns, auth, make_app, media_settings

YT = "https://www.youtube.com/watch?v=abc123DEF45"
IG = "https://www.instagram.com/reel/Cabc123/"
HERE, HOME = "yt-dlp@here", "yt-dlp@home"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """No helper, no order of the user's, and no gallery-dl, whatever is installed here."""
    monkeypatch.delenv("ARGUS_HELPERS", raising=False)
    monkeypatch.setattr(places, "_orders", {})
    monkeypatch.setattr(places, "installed", lambda tool: None if tool == "gallery-dl" else "1.0")


@pytest.fixture
async def lib(tmp_path):
    library = Library(tmp_path / "lib.sqlite")
    await library.open()
    yield library
    await library.close()


# ---------------------------------------------------------------------------
# sites, helpers, orders
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("url,site", [
    (YT, "youtube"), ("https://youtu.be/abc123DEF45", "youtube"), ("https://m.youtube.com/live/abc123DEF45", "youtube"),
    ("https://mobile.twitter.com/u/status/1", "x"), ("https://X.com/u/status/1", "x"), ("https://vm.tiktok.com/ZM1/", "tiktok"),
    ("https://www.facebook.com/watch?v=1", "facebook"), ("https://b23.tv/abc", "bilibili"), ("https://v.redd.it/x", "reddit"),
    ("https://youtube.com.evil.example/watch?v=1", "other"), ("https://notyoutube.com/watch?v=1", "other"),
    ("https://youtube.com@evil.example/watch?v=1", "other"), ("https://example.com/v.mp4", "other"), ("http://[", "other"),
])
def test_a_site_is_known_by_its_host(url, site):
    assert places.site_of(url) == site


def test_helpers_are_read_in_their_order(monkeypatch):
    assert places.helpers() == {}
    monkeypatch.setenv("ARGUS_HELPERS", " home=http://100.64.0.2:8791/ , mac=http://100.64.0.3:8791")
    assert list(places.helpers().items()) == [("home", "http://100.64.0.2:8791"), ("mac", "http://100.64.0.3:8791")]


@pytest.mark.parametrize("value", ["100.64.0.2:8791", "home=100.64.0.2:8791", "here=http://100.64.0.2:8791", "Home PC=http://1.2.3.4:1",
                                   "home=ftp://1.2.3.4", "home=http://1.2.3.4:1/x", "home=http://a:1,home=http://b:1", "home=http://a:port"])
def test_a_malformed_helper_is_named(monkeypatch, value):
    monkeypatch.setenv("ARGUS_HELPERS", value)
    with pytest.raises(ValueError, match="ARGUS_HELPERS"):
        places.helpers()


def test_without_a_helper_everything_runs_here():
    assert {tuple(places.order(s)) for s in [*places.SITES, "other"]} == {(HERE,)}


def test_the_orders_with_a_helper(monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    assert places.order("youtube") == [HOME]                       # it turns servers away: no second try there
    assert places.order("bilibili") == [HOME, HERE]
    assert places.order("instagram") == places.order("vimeo") == [HERE, HOME]
    assert places.order("tumblr") == [HERE]                        # it turns the home line away
    assert places.order("other") == [HERE]                         # a helper takes the known sites only
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791,mac=http://100.64.0.3:8791")
    assert places.order("youtube") == [HOME, "yt-dlp@mac"]


async def test_an_order_is_kept_and_counts_at_once(lib, monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    await places.save(lib, "x", [HOME])
    assert places.order("x") == [HOME] and places.order("reddit") == [HERE, HOME]
    monkeypatch.setattr(places, "_orders", {})                     # the next start
    await places.load(lib)
    assert places.order("x") == [HOME]
    monkeypatch.setenv("ARGUS_HELPERS", "")                        # the helper is gone: its entry goes, the usual order stands
    assert places.order("x") == [HERE]
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    await places.save(lib, "x", None)
    assert places.order("x") == [HERE, HOME]


async def test_two_orders_saved_at_once_are_both_kept(lib, monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    await asyncio.gather(places.save(lib, "x", [HOME]), places.save(lib, "reddit", [HERE]))
    assert places._orders == await lib.get_json(places.KEY, {}) == {"x": [HOME], "reddit": [HERE]}


@pytest.mark.parametrize("site,entries", [("other", [HERE]), ("nowhere", [HERE]), ("x", []), ("x", ["yt-dlp@mars"]), ("x", ["wget@here"]),
                                          ("x", ["yt-dlp"]), ("x", [HERE, HERE]), ("x", "yt-dlp@here"), ("x", [1])])
async def test_an_order_that_cannot_work_is_refused(lib, monkeypatch, site, entries):
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    with pytest.raises(ValueError):
        await places.save(lib, site, entries)
    assert places._orders == {} and await lib.get_json(places.KEY, {}) == {}


async def test_a_malformed_setting_stops_the_start(lib, monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", "home")
    with pytest.raises(ValueError, match="ARGUS_HELPERS"):
        await places.load(lib)


# ---------------------------------------------------------------------------
# from one entry to the next
# ---------------------------------------------------------------------------

@pytest.fixture
def walk(monkeypatch):
    """Both machines faked: ``answers[place]`` is an error text, or None for a file. The places asked, in order."""
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    answers: dict[str, str | None] = {}
    asked: list[str] = []

    def result(place, url):
        asked.append(place)
        if (error := answers.get(place)) is None:
            return MediaResult(ok=True, url=url, platform="instagram", path="/v/a.mp4", title="T")
        return MediaResult(ok=False, url=url, platform="instagram", error=error)

    async def here(url, **kw):
        return result("here", url)

    async def there(place, url, **kw):
        return result(place, url)

    monkeypatch.setattr(media, "download_media", here)
    monkeypatch.setattr(places, "_fetch", there)
    return answers, asked


async def test_a_refusal_moves_on_and_the_result_says_who_did_it(walk):
    answers, asked = walk
    answers["here"] = "ERROR: [Instagram] login required"
    r = await places.download_media(IG, dest_root="/v")
    assert r.ok and r.by == HOME and asked == ["here", "home"]


async def test_the_first_that_works_is_the_last_asked(walk):
    _, asked = walk
    r = await places.download_media(IG, dest_root="/v")
    assert r.ok and r.by == HERE and asked == ["here"]


async def test_when_all_refuse_each_reason_is_said(walk):
    answers, asked = walk
    answers.update(here="WARNING: slow\nERROR: [Instagram] Cabc123: login required\n\n💡 Set COOKIES.", home="cannot be reached")
    r = await places.download_media(IG, dest_root="/v")
    assert not r.ok and asked == ["here", "home"]
    assert r.error == "The bot's machine: [Instagram] Cabc123: login required\nhome: cannot be reached\n\n💡 Set COOKIES."


async def test_one_entry_alone_says_its_reason_as_it_is(walk, monkeypatch):
    answers, _ = walk
    monkeypatch.setenv("ARGUS_HELPERS", "")
    answers["here"] = "ERROR: x\n\n💡 Hint."
    assert (await places.download_media(IG, dest_root="/v")).error == "ERROR: x\n\n💡 Hint."


@pytest.mark.parametrize("error", ["ERROR: Private video. Sign in", "ERROR: This video has been removed by the uploader",
                                   "ERROR: unable to write data: [Errno 28] No space left on device", "download hit the 5400s ceiling"])
async def test_what_no_other_machine_can_mend_ends_it(walk, error):
    answers, asked = walk
    answers["here"] = error
    r = await places.download_media(IG, dest_root="/v")
    assert not r.ok and asked == ["here"] and r.error == error


async def test_a_404_may_be_meant_for_this_address_only(walk):
    """Facebook says it to a server about posts that a home line can open."""
    answers, asked = walk
    answers["here"] = "ERROR: [facebook] 1: Unable to download webpage: HTTP Error 404: Not Found"
    r = await places.download_media(IG, dest_root="/v")
    assert r.ok and r.by == HOME and asked == ["here", "home"]


async def test_a_post_without_a_video_is_not_asked_for_again_with_the_same_tool(walk):
    answers, asked = walk
    answers["here"] = "ERROR: [twitter] 1: No video could be found in this tweet"
    r = await places.download_media("https://x.com/u/status/1", dest_root="/v")
    assert not r.ok and asked == ["here"]


async def test_a_link_outside_the_four_platforms_is_refused_before_any_machine(monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    r = await places.download_media("https://vimeo.com/1", dest_root="/v")
    assert not r.ok and "unsupported platform" in r.error


async def test_reading_a_link_moves_on_too(monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")

    async def here(url, **kw):
        raise RuntimeError("ERROR: login required")

    async def there(place, path, body, **kw):
        assert (place, path, body["url"]) == ("home", "/probe", IG)
        return {"probe": {"title": "T", "sizes": {"720": 5}}}

    monkeypatch.setattr(media, "probe_url", here)
    monkeypatch.setattr(places, "_json", there)
    assert await places.probe_url(IG) == {"title": "T", "sizes": {720: 5}}

    async def off(place, path, body, **kw):
        raise RuntimeError("cannot be reached")

    monkeypatch.setattr(places, "_json", off)
    with pytest.raises(RuntimeError, match="The bot's machine: login required\nhome: cannot be reached"):
        await places.probe_url(IG)


# ---------------------------------------------------------------------------
# with a real helper: HTTP between the two, a stub instead of yt-dlp
# ---------------------------------------------------------------------------

_STUB = textwrap.dedent("""\
    import json, sys, time
    from pathlib import Path
    argv = sys.argv[1:]
    if "-J" in argv:
        print(json.dumps({"title": "Stub", "id": "fake1", "duration": 61, "formats": [
            {"vcodec": "h264", "acodec": "aac", "width": 1280, "height": 720, "filesize": 1000}]})); sys.exit()
    dest = Path(argv[argv.index("-P") + 1])
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / "20260101_fake1_stub.mp4"
    print(f"[info] fake1: Downloading 1 format(s): 18", flush=True)
    print(f"[download] Destination: {out}", flush=True)
    print("ARGUSP|  10.0%|00:20|100|1000", flush=True)
    if "slow" in argv[0]:
        Path(str(out) + ".part").write_bytes(b"x")
        (dest.parent.parent / "started").write_text("1")
        time.sleep(60)
    out.write_bytes(bytes(range(256)) * 4000)
    out.with_suffix(".info.json").write_text(json.dumps({"title": "Stub video", "id": "fake1", "duration": 61.5}), encoding="utf-8")
    out.with_suffix(".jpg").write_bytes(b"jpg")
    marker = argv[argv.index("--print-to-file") + 2]
    Path(marker).write_text(str(out), encoding="utf-8")
""")


@pytest.fixture
async def home(tmp_path, monkeypatch):
    """A helper started as `python -m argus.helper` starts one, with its own temp folder; ARGUS_HELPERS names it."""
    stub, tmp = tmp_path / "stub.py", tmp_path / "helper-tmp"
    stub.write_text(_STUB, encoding="utf-8")
    tmp.mkdir()
    monkeypatch.setattr(media, "_YTDLP_PREFIX", [sys.executable, str(stub)])
    monkeypatch.setattr(helper.tempfile, "tempdir", str(tmp))
    port = unused_port()
    runner = await helper.start("127.0.0.1", port, {"127.0.0.1"})
    monkeypatch.setenv("ARGUS_HELPERS", f"home=http://127.0.0.1:{port}")
    yield tmp
    await runner.cleanup()


async def _until(true) -> bool:
    for _ in range(200):
        if true():
            return True
        await asyncio.sleep(0.05)
    return False


async def test_a_download_at_home_lands_in_the_same_folder(home, tmp_path):
    seen = []
    r = await places.download_media(YT, dest_root=tmp_path / "vault", on_status=seen.append)
    assert r.ok, r.error
    p = Path(r.path)
    assert p == tmp_path / "vault" / "youtube" / "20260101_fake1_stub.mp4" and p.read_bytes() == bytes(range(256)) * 4000
    assert Path(r.info_json_path).is_file() and Path(r.thumb_path).read_bytes() == b"jpg"
    assert (r.title, r.media_id, r.duration_s, r.size_bytes, r.by) == ("Stub video", "fake1", 61.5, 1024000, HOME)
    assert list(dict.fromkeys(s["stage"] for s in seen)) == ["starting", "download", "transfer"]
    assert seen[-1]["pct"] == 100.0 and seen[-1]["done_bytes"] == seen[-1]["total_bytes"] > 1024000
    assert next(s["pct"] for s in seen if s["pct"] is not None) == 10.0
    assert sorted(f.name for f in p.parent.iterdir()) == ["20260101_fake1_stub.info.json", "20260101_fake1_stub.jpg", p.name]
    assert await _until(lambda: not list(home.iterdir()))          # nothing stays on the helper


async def test_reading_a_link_at_home(home):
    info = await places.probe_url(YT)
    assert info["title"] == "Stub" and info["platform"] == "youtube"
    assert info["sizes"] == {720: 1000}                            # by height, as numbers: JSON has text for keys


async def test_a_cancel_here_stops_the_downloader_there(home, tmp_path, monkeypatch):
    killed, kill = [], media._kill_tree
    monkeypatch.setattr(media, "_kill_tree", lambda pid: (killed.append(pid), kill(pid)))
    task = asyncio.create_task(places.download_media(YT + "&slow=1", dest_root=tmp_path / "vault"))
    assert await _until((home / "started").exists)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await _until(lambda: killed and [f.name for f in home.iterdir()] == ["started"])
    assert not [f for f in (tmp_path / "vault").rglob("*") if f.is_file()]


async def test_a_quiet_helper_gives_signs_of_life(home, tmp_path, monkeypatch):
    monkeypatch.setattr(helper, "HEARTBEAT_S", 0.05)
    monkeypatch.setattr(places, "SILENCE_S", 0.6)

    async def slow(url, **kw):
        await asyncio.sleep(1.5)                                   # a long merge: not one line from yt-dlp
        return MediaResult(ok=False, url=url, error="ERROR: no")

    monkeypatch.setattr(media, "download_media", slow)
    r = await places.download_media(YT, dest_root=tmp_path / "vault")
    assert r.error == "home: no"


async def test_a_refusal_at_home_is_the_sites_own(home, tmp_path, monkeypatch):
    stub = tmp_path / "no.py"
    stub.write_text("import sys; print('ERROR: [youtube] abc: gone wrong', file=sys.stderr); sys.exit(1)", encoding="utf-8")
    monkeypatch.setattr(media, "_YTDLP_PREFIX", [sys.executable, str(stub)])
    r = await places.download_media(YT, dest_root=tmp_path / "vault")
    assert not r.ok and r.error == "home: [youtube] abc: gone wrong"
    with pytest.raises(RuntimeError, match="home: .*gone wrong"):
        await places.probe_url(YT)


async def test_captions_at_home_are_kept_here(home, tmp_path, monkeypatch):
    def fake(url, *, langs, timeout, format, out_dir):
        assert format == "srt" and Path(out_dir).is_dir()
        return tools.YouTubeTranscriptResult(ok=True, url=url, title="T", language="en", transcript_text="hi ö", transcript_bytes="hi ö".encode(),
                                             suggested_filename="20260101_abc_T.srt", transcript_path=str(Path(out_dir) / "x"))

    monkeypatch.setattr(tools, "youtube_video_transcript", fake)
    out = tmp_path / "vault" / "transcripts"
    r = await asyncio.to_thread(places.youtube_video_transcript, YT, format="srt", out_dir=out)
    assert r.ok and r.transcript_bytes == "hi ö".encode() and r.title == "T"
    assert Path(r.transcript_path) == out / "20260101_abc_T.srt" and Path(r.transcript_path).read_text(encoding="utf-8") == "hi ö"

    monkeypatch.setattr(tools, "youtube_video_transcript", lambda url, **kw: tools.YouTubeTranscriptResult(ok=False, url=url, error="no .vtt"))
    r = await asyncio.to_thread(places.youtube_video_transcript, YT, out_dir=out)
    assert not r.ok and r.error == "home: no .vtt"


async def test_a_cancel_while_captions_are_read_leaves_nothing_there(home, monkeypatch):
    begun, go, done = threading.Event(), threading.Event(), threading.Event()

    def fake(url, *, out_dir, **_kw):
        begun.set()
        go.wait(10)
        Path(out_dir).mkdir(parents=True, exist_ok=True)           # as the real one does before it writes
        (Path(out_dir) / "x.txt").write_text("hi")
        done.set()
        return tools.YouTubeTranscriptResult(ok=False, url=url, error="no")

    monkeypatch.setattr(tools, "youtube_video_transcript", fake)
    task = asyncio.create_task(places._captions("home", YT))
    assert await asyncio.to_thread(begun.wait, 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.3)                                       # the helper has noticed
    go.set()
    assert await asyncio.to_thread(done.wait, 10)
    assert await _until(lambda: not list(home.iterdir()))


async def test_two_transfers_of_one_video_do_not_mix(tmp_path):
    class Slow:                                                    # small pieces, the other one's in between
        def __init__(self, byte):
            self.byte = byte

        async def read(self, n):
            await asyncio.sleep(0)
            return self.byte * min(n, 1000)

    file = places._File(field="path", name="a.mp4", size=50_000)
    await asyncio.gather(*(places._receive(Slow(b), [file], tmp_path, "home", lambda _s: None) for b in (b"a", b"b")))
    data = (tmp_path / "a.mp4").read_bytes()
    assert len(data) == 50_000 and len(set(data)) == 1
    assert [p.name for p in tmp_path.iterdir()] == ["a.mp4"]


async def test_a_helper_that_is_off_is_said_plainly(monkeypatch, tmp_path):
    monkeypatch.setenv("ARGUS_HELPERS", f"home=http://127.0.0.1:{unused_port()}")
    r = await places.download_media(YT, dest_root=tmp_path)
    assert not r.ok and r.error == "home: cannot be reached. Is that machine on, and its helper running?"
    with pytest.raises(RuntimeError, match="home: cannot be reached"):
        await places.probe_url(YT)


async def _other_helper(monkeypatch, handler) -> TestServer:
    app = web.Application()
    app.router.add_post("/fetch", handler)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv("ARGUS_HELPERS", f"home=http://127.0.0.1:{server.port}")
    return server


@pytest.mark.parametrize("name,size", [("a.mp4", 10), ("../a.mp4", 5), ("..\\a.mp4", 5), (".env", 5)])
async def test_a_broken_or_strange_transfer_leaves_nothing(monkeypatch, tmp_path, name, size):
    async def handler(request):
        r = web.StreamResponse()
        await r.prepare(request)
        head = {"result": {"ok": True, "url": YT, "platform": "youtube"}, "files": [{"field": "path", "name": name, "size": size}]}
        await r.write(json.dumps(head).encode() + b"\n12345")
        return r

    server = await _other_helper(monkeypatch, handler)
    r = await places.download_media(YT, dest_root=tmp_path / "vault")
    await server.close()
    assert not r.ok and r.error.startswith("home: ")
    assert not [f for f in tmp_path.rglob("*") if f.is_file()]


async def test_a_helper_that_falls_silent_is_given_up(monkeypatch, tmp_path):
    async def handler(request):
        r = web.StreamResponse()
        await r.prepare(request)
        await r.write(b'{"status": {"stage": "starting"}}\n')
        await asyncio.sleep(5)
        return r

    monkeypatch.setattr(places, "SILENCE_S", 0.3)
    server = await _other_helper(monkeypatch, handler)
    t = time.monotonic()
    r = await places.download_media(YT, dest_root=tmp_path / "vault")
    assert not r.ok and "stopped answering" in r.error and time.monotonic() - t < 3
    await server.close()


async def test_a_full_disk_here_is_said_as_that(home, tmp_path, monkeypatch):
    real = Path.open

    def full(self, mode="r", *a, **kw):
        if "vault" in self.parts and "w" in mode:
            raise OSError(28, "No space left on device")
        return real(self, mode, *a, **kw)

    monkeypatch.setattr(Path, "open", full)
    r = await places.download_media(YT, dest_root=tmp_path / "vault")
    assert not r.ok and "could not be saved on the bot's machine" in r.error and "No space left on device" in r.error


# ---------------------------------------------------------------------------
# whom the helper answers, and what it fetches
# ---------------------------------------------------------------------------

async def test_only_the_named_machine_may_ask():
    port = unused_port()
    runner = await helper.start("127.0.0.1", port, {"100.64.0.9"})
    async with aiohttp.ClientSession() as s:
        for method, path in (("GET", "/"), ("POST", "/probe"), ("POST", "/fetch"), ("POST", "/captions")):
            async with s.request(method, f"http://127.0.0.1:{port}{path}", json={"url": YT}) as r:
                assert r.status == 403, path
    await runner.cleanup()


@pytest.mark.parametrize("path,body", [
    ("/fetch", {"url": "http://192.168.1.1/a.mp4"}), ("/fetch", {"url": "https://example.com/a.mp4"}), ("/fetch", {"url": "file:///etc/passwd"}),
    ("/fetch", {"url": YT, "quality": "huge"}), ("/fetch", {"url": YT, "audio": "999"}), ("/fetch", {}), ("/fetch", {"url": YT, "quality": 720}),
    ("/probe", {"url": "http://192.168.1.1/"}), ("/probe", {"url": "ytsearch:x"}), ("/captions", {"url": IG}),
    ("/captions", {"url": YT, "format": "exe"}), ("/captions", {"url": YT, "langs": "en --exec x"}),
])
async def test_a_helper_takes_known_sites_and_known_values_only(home, path, body):
    async with aiohttp.ClientSession() as s, s.post(places.helpers()["home"] + path, json=body) as r:
        assert r.status == 400 and (await r.json())["error"]


async def test_the_state_of_the_machines(home, monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", f"{os.environ['ARGUS_HELPERS']},mac=http://127.0.0.1:{unused_port()}")
    here, at_home, mac = await places.machines()
    assert here["name"] == "here" and here["ok"] and here["tools"]["yt-dlp"]
    assert at_home["name"] == "home" and at_home["ok"] and at_home["tools"]["yt-dlp"]
    assert mac["name"] == "mac" and not mac["ok"] and "cannot be reached" in mac["error"]


@pytest.mark.parametrize("text,kind", [("[1, 2]", "application/json"), ("{}", "application/json"), ("{broken", "application/json"),
                                       ("<html>", "text/html")])
async def test_another_program_at_the_helpers_address_is_no_helper(monkeypatch, text, kind):
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", lambda _r: _answer(text, kind))
    async with TestServer(app) as server:
        monkeypatch.setenv("ARGUS_HELPERS", f"home=http://127.0.0.1:{server.port}")
        _, home = await places.machines()
        assert not home["ok"] and home["error"]
        with pytest.raises(RuntimeError, match="^home: ."):
            await places.probe_url(YT)


async def _answer(text: str, kind: str) -> web.Response:
    return web.Response(text=text, content_type=kind)


@pytest.mark.parametrize("listen", ["0.0.0.0:8791", "[::]:8791", "8791", "example.com:8791", "100.64.0.2", "100.64.0.2:x"])
def test_the_helper_listens_on_one_address_only(listen, capsys):
    with pytest.raises(SystemExit):
        helper.parse_args(["--listen", listen, "--allow", "100.64.0.9"])
    assert "--listen" in capsys.readouterr().err


def test_the_helpers_arguments():
    a = helper.parse_args(["--listen", "100.64.0.2:8791", "--allow", "100.64.0.9"])
    assert a.listen == ("100.64.0.2", 8791) and a.allow == ["100.64.0.9"]


async def test_a_helper_waits_for_its_address(monkeypatch):
    """At log-in the private network can come up after the helper."""
    tries = []

    async def not_yet(host, port, allow):
        tries.append((host, port, allow))
        if len(tries) < 3:
            raise OSError(99, "Cannot assign requested address")
        return "runner"

    monkeypatch.setattr(helper, "start", not_yet)
    monkeypatch.setattr(helper, "RETRY_S", 0)
    assert await helper.start_when_ready("100.64.0.2", 8791, {"100.64.0.9"}) == "runner" and len(tries) == 3


def test_yt_dlp_is_started_in_one_way_for_downloads_and_captions(monkeypatch):
    """A helper leaves out yt-dlp's reader for any web page; that has to reach the captions as well."""
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        return tools.subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(media, "_YTDLP_PREFIX", ["py", "-m", "yt_dlp", "--ies", "default,-generic"])
    monkeypatch.setattr(tools.subprocess, "run", run)
    tools._run_yt_dlp(["-J", "u"])
    assert seen == [["py", "-m", "yt_dlp", "--ies", "default,-generic", "-J", "u"]]


# ---------------------------------------------------------------------------
# where links come in: the chat, the Mini App, transcripts
# ---------------------------------------------------------------------------

def test_the_chat_and_the_transcripts_ask_through_the_order():
    for module in (bot_media, transcribe):
        for name in ("download_media", "youtube_video_transcript"):
            assert getattr(module, name) is getattr(places, name), (module.__name__, name)
    assert bot_media.probe_url is places.probe_url


@pytest.fixture
async def client(lib, tmp_path):
    s = media_settings(tmp_path / "vault")
    await ms.save_settings(lib, {"auto_tag": False})
    async with TestClient(TestServer(make_app(FakeRuns(), reports_root=s.reports_root, library=lib, settings=s))) as c:
        yield c


async def test_the_mini_app_reads_and_fetches_through_the_order(client, home, lib, monkeypatch):
    r = await client.post("/api/media/probe", json={"url": YT}, headers=auth())
    assert r.status == 200 and (await r.json())["probe"]["title"] == "Stub"
    said, keep = [], ms.Job.__setattr__
    monkeypatch.setattr(ms.Job, "__setattr__", lambda job, k, v: (said.append(v) if k == "message" else None, keep(job, k, v))[1])
    job = (await (await client.post("/api/media/fetch", json={"url": YT}, headers=auth())).json())["job"]
    assert await _until(lambda: ms.JOBS[job["id"]].state != "running")
    done = ms.JOBS[job["id"]]
    assert done.state == "done", done.error
    assert "copying to Argus · 100% · ETA 00:00" in said
    item = (await (await client.get(f"/api/media/{done.asset_id}", headers=auth())).json())["item"]
    assert item["by"] == HOME and item["platform"] == "youtube"


async def test_the_settings_page_reads_and_sets_the_orders(client, home):
    async def put(**body) -> int:
        return (await client.put("/api/media/places", json=body, headers=auth())).status

    said = await (await client.get("/api/media/places", headers=auth())).json()
    assert [(m["name"], m["ok"]) for m in said["machines"]] == [("here", True), ("home", True)]
    assert said["sites"][0] == {"id": "youtube", "name": "YouTube", "order": [HOME], "usual": [HOME], "choices": [HERE, HOME]}
    assert await put(site="youtube", order=[HOME, HERE]) == 200 and places.order("youtube") == [HOME, HERE]
    assert await put(site="youtube", order=None) == 200 and places.order("youtube") == [HOME]
    for body in ({"site": "x"}, {"site": "x", "order": ["yt-dlp@mars"]}, {"site": ["x"], "order": [HERE]}, {"site": "other", "order": [HERE]}):
        assert await put(**body) == 400, body
    assert places._orders == {}


SAID = {"machines": [{"name": "here", "ok": True, "tools": {"yt-dlp": "2026.1"}},
                     {"name": "home", "ok": False, "error": "cannot be reached. <b>Is</b> that machine on?"}],
        "sites": [{"id": key, "name": name, "order": order, "usual": usual, "choices": [HERE, HOME]} for key, name, order, usual in (
            ("youtube", "YouTube", [HOME], [HOME]), ("x", "X", [HOME, HERE], [HERE, HOME]),
            ("reddit", "Reddit", [HERE, HOME], [HERE, HOME]), ("tiktok", "TikTok", [HERE, HOME], [HERE, HOME]))]}


def _rows(html: str) -> list[str]:
    return [" ".join(unescape(re.sub(r"<[^>]+>", " ", part)).split()) for part in re.split(r'<div class="set-row[^>]*>', html)[1:]]


def test_the_downloads_section_says_who_answers_and_what_is_asked_first():
    html = _js("settings.js", "m.placesHtml(v[0], 'x')", SAID)
    assert "<b>Is</b>" not in html and "&lt;b&gt;Is" in html
    rows = _rows(html)
    assert rows[0].startswith("The bot's machine answers") and "yt-dlp 2026.1" in rows[0]
    assert rows[1].startswith("home does not answer cannot be reached.")
    assert any("home : YouTube" in r and "the bot's machine, then home : Reddit, TikTok" in r and "the bot's machine : every other link" in r
               for r in rows), rows
    editor = html[html.index('id="dl-order"'):]
    picked = re.findall(r"<option value=\"([^\"]*)\" selected>", editor)
    assert picked == [HOME, HERE] and 'data-do="usual"' in editor
    assert 'data-do="usual"' not in _js("settings.js", "m.placesHtml(v[0], 'youtube')", SAID)      # it is the usual one


def test_every_step_of_a_long_order_is_shown():
    entries = [HERE, *(f"yt-dlp@{n}" for n in ("home", "mac", "attic", "office"))]
    said = {**SAID, "sites": [{"id": "x", "name": "X", "order": entries, "usual": entries, "choices": entries}]}
    editor = _js("settings.js", "m.placesHtml(v[0], 'x')", said).split('id="dl-order"')[1]
    assert re.findall(r"<option value=\"([^\"]*)\" selected>", editor) == entries


def test_without_a_helper_the_downloads_section_says_what_one_is_for():
    alone = {"machines": SAID["machines"][:1], "sites": [{"id": "x", "name": "X", "order": [HERE], "usual": [HERE], "choices": [HERE]}]}
    html = _js("settings.js", "m.placesHtml(v[0], 'x')", alone)
    assert "ARGUS_HELPERS" in html and "<select" not in html       # one machine, one tool: nothing to choose


def test_two_tools_are_told_apart_and_each_site_offers_its_own():
    photos = "gallery-dl@here"
    one = {"machines": SAID["machines"][:1], "sites": [
        {"id": "youtube", "name": "YouTube", "order": [HERE], "usual": [HERE], "choices": [HERE]},
        {"id": "x", "name": "X", "order": [HERE, photos], "usual": [HERE, photos], "choices": [HERE, photos]}]}
    html = _js("settings.js", "m.placesHtml(v[0], 'x')", one)
    rows = _rows(html)
    assert "ARGUS_HELPERS" in html                                 # still only one machine
    assert any("the bot's machine (yt-dlp), then the bot's machine (gallery-dl) : X" in r and "gallery-dl the photos of a post" in r for r in rows), rows
    of = lambda text: re.findall(r"<option value=\"([^\"]*)\"", text.split('id="dl-order"')[1])                    # noqa: E731
    assert of(html) == [HERE, photos, "", HERE, photos] and of(_js("settings.js", "m.placesHtml(v[0], 'youtube')", one)) == [HERE]
    assert "gallery-dl" not in _js("settings.js", "m.placesHtml(v[0], 'x')", SAID)


@pytest.mark.parametrize("first,then,third,order", [(HOME, HERE, "", [HOME, HERE]), (HERE, "", "", [HERE]), (HERE, "", HOME, [HERE, HOME]),
                                                    (HERE, HERE, HOME, [HERE, HOME])])
def test_the_form_becomes_an_order(first, then, third, order):
    assert _js("settings.js", "m.orderOf(v[0])", [first, then, third]) == order

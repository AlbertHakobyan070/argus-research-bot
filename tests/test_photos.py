"""The photos of a post: gallery-dl as the second tool (argus.gallery), from the link to the library, the chat and
the console. gallery-dl and yt-dlp are stub scripts here; the helper is a real one, over real HTTP."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import aiohttp
import pytest
from aiohttp.test_utils import unused_port
from telegram import Bot
from telegram.error import BadRequest, RetryAfter, TimedOut
from telegram.request import BaseRequest

from argus import gallery, helper, media, places, transcribe
from argus import media_service as ms
from argus.bot import cards, tgx
from argus.bot import delete as bot_delete
from argus.bot import media as bot_media
from test_cards import _Bot, _app, _btns, _clean, _datas, _drain  # noqa: F401  (_clean: a fixture)
from test_delete_browser import _ctx
from test_media_library import _add, _file, auth, client, lib, roots  # noqa: F401  (fixtures)
from test_recipes_page import _js
from webapp_fakes import TOKEN, FakeBot

POST = "https://x.com/perrypumas/status/894001459754180609"
YT_HERE, YT_HOME, GD_HERE, GD_HOME = "yt-dlp@here", "yt-dlp@home", "gallery-dl@here", "gallery-dl@home"

_YTDLP = """import sys; print("ERROR: [twitter] 894: No video could be found in this tweet", file=sys.stderr); sys.exit(1)"""

_GALLERY = textwrap.dedent("""\
    import json, re, sys, time
    from pathlib import Path
    argv, url = sys.argv[1:], sys.argv[-1]
    post = {"category": "twitter", "subcategory": "tweet", "tweet_id": 894001459754180609, "date": "2017-08-06 01:05:32",
            "content": "Thank you Big Two!\\nSee you at the g\\u00e4me", "author": {"name": "perrypumas", "nick": "Perry P\\u00fcmas"}, "count": 3}
    names = [] if "none" in url else ["894_1.jpg", "894_2.png", "894_10.jpg"]
    if "mixed" in url:
        names = ["894_1.jpg", "894_2.mp4", "894_3.jpg"]
    if "many" in url:
        names = [f"894_{i}.jpg" for i in range(1, 31)]
    if "board" in url:
        post = {"category": "pinterest", "subcategory": "board", "id": 7}
    if "nameless" in url:
        del post["tweet_id"]
    folder = post
    if "fbid=" in url:             # a photo of Facebook: its folder's record knows only the album
        folder = {"category": "facebook", "subcategory": "photo", "set_id": "a.55", "username": "Jane Doe", "title": "Mobile uploads"}
        post = {**folder, "id": re.search("fbid=([0-9]+)", url)[1], "date": "2024-10-08 12:45:56", "caption": ""}
        names = [post["id"] + ".jpg"]
    if "gone" in url:
        if "-J" in argv:
            print(json.dumps([[-1, {"error": "NotFoundError", "message": "Requested tweet could not be found"}]]))
            sys.exit()
        print("[twitter][error] NotFoundError: Requested tweet could not be found", file=sys.stderr)
        sys.exit(8)
    if "-J" in argv:
        files = [[3, "https://pbs.example/" + n, {**post, "num": i, "extension": n.split(".")[-1]}] for i, n in enumerate(names, 1)]
        print(json.dumps([[2, post], *files] if names else []))
        sys.exit()
    dest = Path(argv[argv.index("-D") + 1])
    dest.mkdir(parents=True, exist_ok=True)
    for i, n in enumerate(names, 1):
        if "long" in url:
            time.sleep(0.7)
        (dest / n).write_bytes(n.encode() * 100)
        if "--write-metadata" in argv:
            (dest / (n + ".json")).write_text("{" if "broken" in url else json.dumps({**post, "num": i}), encoding="utf-8")
        print(dest / n, flush=True)
        if "slow" in url:
            (dest.parent.parent.parent / "started").write_text("1")
            time.sleep(60)
    if names:
        (dest / "894_4.svg").write_text("<svg/>")
        if "--write-info-json" in argv:
            (dest / "info.json").write_text("{" if "broken" in url else json.dumps(folder), encoding="utf-8")
    if "part" in url:
        print("[facebook][error] Failed to find photo download URL for https://www.facebook.com/photo/?fbid=2&set=pcb.1. Skipping.",
              file=sys.stderr)
""")


@pytest.fixture(autouse=True)
def _tools(tmp_path, monkeypatch):
    """Both tools as stubs, both installed; no helper."""
    for name, text, module, attr in (("ytdlp.py", _YTDLP, media, "_YTDLP_PREFIX"), ("gallery.py", _GALLERY, gallery, "_PREFIX")):
        (tmp_path / name).write_text(text, encoding="utf-8")
        monkeypatch.setattr(module, attr, [sys.executable, "-X", "utf8", str(tmp_path / name)])
    monkeypatch.delenv("ARGUS_HELPERS", raising=False)
    monkeypatch.setattr(places, "_orders", {})
    monkeypatch.setattr(places, "installed", lambda _tool: "1.0")


@pytest.fixture
async def home(tmp_path, monkeypatch):
    tmp = tmp_path / "helper-tmp"
    tmp.mkdir()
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


def _files(folder: Path) -> list[str]:
    return sorted(f.relative_to(folder).as_posix() for f in folder.rglob("*") if f.is_file())


# ---------------------------------------------------------------------------
# where it stands in the orders
# ---------------------------------------------------------------------------

def test_photos_come_after_every_try_for_a_video(monkeypatch):
    assert places.order("x") == places.order("bluesky") == places.order("pinterest") == places.order("tumblr") == [YT_HERE, GD_HERE]
    assert places.order("facebook") == [YT_HERE]                   # its photos open from a home line only
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    assert places.order("x") == [YT_HERE, YT_HOME, GD_HERE, GD_HOME]
    assert places.order("facebook") == [YT_HERE, YT_HOME, GD_HOME]
    assert places.order("tumblr") == places.order("bluesky") == [YT_HERE, GD_HERE]
    assert places.order("youtube") == [YT_HOME] and places.order("instagram") == [YT_HERE, YT_HOME]


def test_a_site_offers_the_tools_that_know_it(monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    assert places.choices("x") == [YT_HERE, YT_HOME, GD_HERE, GD_HOME]
    assert places.choices("youtube") == places.choices("tiktok") == [YT_HERE, YT_HOME]
    assert places.choices("tumblr") == places.choices("bluesky") == [YT_HERE, GD_HERE]      # a post names any address there


def test_without_gallery_dl_nothing_changes(monkeypatch):
    monkeypatch.setattr(places, "installed", lambda tool: None if tool == "gallery-dl" else "1.0")
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    assert places.order("x") == places.choices("x") == [YT_HERE, YT_HOME]
    assert places.tool_versions() == {"yt-dlp": "1.0", "gallery-dl": None}


async def test_an_order_takes_only_what_the_site_offers(lib, monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    await places.save(lib, "x", [GD_HOME, YT_HERE])
    assert places.order("x") == [GD_HOME, YT_HERE]
    for site, entry in (("youtube", GD_HERE), ("tumblr", GD_HOME), ("bluesky", YT_HOME)):
        with pytest.raises(ValueError):
            await places.save(lib, site, [entry])


# ---------------------------------------------------------------------------
# a download
# ---------------------------------------------------------------------------

async def test_a_post_without_a_video_brings_its_photos(tmp_path):
    seen = []
    r = await places.download_media(POST, dest_root=tmp_path / "vault", photos=True, on_status=seen.append)
    assert r.ok, r.error
    stem = "20170806_894001459754180609_Perry_P_mas_Thank_you_Big_Two"
    folder = tmp_path / "vault" / "x"
    assert [Path(p).name for p in (r.path, *r.more)] == [f"{stem}_1.jpg", f"{stem}_2.png", f"{stem}_3.jpg"]
    assert Path(r.more[1]).read_bytes() == b"894_10.jpg" * 100     # the tenth comes after the second
    assert (r.by, r.platform, r.media_id, r.title) == (GD_HERE, "x", "894001459754180609", "Perry Pümas - Thank you Big Two!")
    assert r.size_bytes == sum(Path(p).stat().st_size for p in (r.path, *r.more)) and r.duration_s is None
    info = json.loads(Path(r.info_json_path).read_text(encoding="utf-8"))
    assert info == {"id": "894001459754180609", "title": r.title, "description": "Thank you Big Two!\nSee you at the gäme",
                    "uploader": "Perry Pümas", "upload_date": "20170806", "webpage_url": POST, "extractor": "gallery-dl:twitter"}
    assert _files(tmp_path / "vault") == sorted(f"x/{stem}{end}" for end in ("_1.jpg", "_2.png", "_3.jpg", "_1.info.json"))
    assert [p for p in folder.iterdir() if p.is_dir()] == []
    assert "photos" in [s["stage"] for s in seen]


async def test_the_video_of_a_mixed_post_comes_first(tmp_path):
    r = await gallery.download_media(POST + "?mixed", dest_root=tmp_path / "vault")
    assert r.ok and [Path(p).suffix for p in (r.path, *r.more)] == [".mp4", ".jpg", ".jpg"]
    assert Path(r.path).read_bytes() == b"894_2.mp4" * 100


async def test_a_link_that_names_no_post_stays_with_yt_dlp(tmp_path, home):
    """A video page: gallery-dl would only add that it does not take it."""
    link = "https://www.facebook.com/watch/?v=10153231379946729"
    r = await places.download_media(link, dest_root=tmp_path / "vault", photos=True, any_url=True)
    assert not r.ok and "gallery-dl" not in r.error and r.error.count("No video could be found") == 1
    with pytest.raises(RuntimeError) as e:
        await places.probe_url(link)
    assert "gallery-dl" not in str(e.value)


@pytest.mark.parametrize("how", ["broken", "nameless"])          # nameless: another post's files would get the same names
async def test_files_without_a_readable_description_are_an_error(tmp_path, how):
    r = await gallery.download_media(f"{POST}?{how}", dest_root=tmp_path / "vault")
    assert not r.ok and r.error.startswith("gallery-dl's files could not be kept: ") and _files(tmp_path / "vault") == []


async def test_two_photos_of_one_facebook_album_are_two_downloads(tmp_path):
    got = [await gallery.download_media(f"https://www.facebook.com/photo/?fbid={n}", dest_root=tmp_path / "vault") for n in (101, 202)]
    assert [(r.ok, r.media_id, r.title, Path(r.path).name) for r in got] == [
        (True, str(n), "Jane Doe - Mobile uploads", f"20241008_{n}_Jane_Doe_Mobile_uploads_1.jpg") for n in (101, 202)]
    assert [Path(r.path).read_bytes()[:7] for r in got] == [b"101.jpg", b"202.jpg"]


async def test_a_post_with_a_photo_passed_over_is_not_called_whole(tmp_path):
    """gallery-dl logs an error, goes on and ends with 0."""
    r = await gallery.download_media(POST + "?part", dest_root=tmp_path / "vault")
    assert not r.ok and "not complete" in r.error and "fbid=2" in r.error and _files(tmp_path / "vault") == []


async def test_a_file_that_takes_long_is_no_standstill(tmp_path, monkeypatch):
    """gallery-dl prints a line only when a file is finished."""
    monkeypatch.setattr(media, "_WATCHDOG_TICK_S", 0.05)
    monkeypatch.setitem(media._run_streaming.__kwdefaults__, "stall_s", 0.3)
    r = await gallery.download_media(POST + "?long", dest_root=tmp_path / "vault")
    assert r.ok and len(r.more) == 2, r.error


class _Kept:
    async def set_json(self, *_a) -> None:
        pass


async def test_who_did_not_ask_for_photos_gets_none(tmp_path):
    for audio, photos in ((None, False), ("320", True)):           # a transcript; an mp3 of a post of photos
        r = await places.download_media(POST, dest_root=tmp_path / "vault", audio=audio, photos=photos)
        assert not r.ok and "No video could be found" in r.error
    await places.save(_Kept(), "x", [GD_HERE])                     # even when the order names nothing else
    r = await places.download_media(POST, dest_root=tmp_path / "vault")
    assert not r.ok and "No video could be found" in r.error and r.by == YT_HERE


async def test_a_post_with_neither_says_both(tmp_path, monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://127.0.0.1:1")
    r = await places.download_media(POST + "?none", dest_root=tmp_path / "vault", photos=True)
    assert not r.ok and r.error == ("The bot's machine (yt-dlp): [twitter] 894: No video could be found in this tweet\n"
                                    "The bot's machine (gallery-dl): no photos in this post")          # and home is not asked
    assert not [p for p in (tmp_path / "vault").rglob("*") if p.is_file()]


async def test_a_post_that_is_gone_ends_it(tmp_path, monkeypatch):
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://127.0.0.1:1")
    r = await places.download_media(POST + "?gone", dest_root=tmp_path / "vault", photos=True)
    assert not r.ok and r.error.endswith("(gallery-dl): NotFoundError: Requested tweet could not be found")


@pytest.mark.parametrize("url", ["https://x.com/perrypumas", "https://x.com/perrypumas/media", "https://www.pinterest.com/someone/board/",
                                 "https://bsky.app/profile/a.bsky.social", "https://demo.tumblr.com/", "https://www.facebook.com/someone",
                                 "https://www.facebook.com/media/set/?set=a.1160743615421607", "-o https://x.com/u/status/1",
                                 "https://www.instagram.com/p/BqvsDleB3lV/", "https://example.org/status/1"])
async def test_a_link_that_names_no_single_post_is_not_followed(tmp_path, monkeypatch, url):
    monkeypatch.setattr(gallery, "_PREFIX", ["never-started"])
    r = await gallery.download_media(url, dest_root=tmp_path / "vault")
    assert not r.ok and "one post" in r.error
    with pytest.raises(RuntimeError, match="one post"):
        await gallery.probe_url(url)


@pytest.mark.parametrize("url", [POST, "https://twitter.com/i/web/status/1", "https://pin.it/3xYz", "https://www.pinterest.com/pin/858146903966145189/",
                                 "https://bsky.app/profile/bsky.app/post/3kh5rarr3gn2n", "http://demo.tumblr.com/post/459265350",
                                 "https://www.tumblr.com/demo/459265350/slug", "https://www.facebook.com/photo.php?fbid=1160743615421607",
                                 "https://www.facebook.com/photo/?set=a.1&fbid=1160743615421607",
                                 "https://www.facebook.com/joho.press.jp/posts/pfbid02mfFRpVkErLQxQ8cpD2f1hwXEV"])
def test_a_link_to_one_post_is_taken(url):
    assert gallery.takes(url)


async def test_a_short_link_to_a_whole_board_is_refused(tmp_path):
    r = await gallery.download_media("https://pin.it/board", dest_root=tmp_path / "vault")
    assert not r.ok and "a whole board" in r.error and _files(tmp_path / "vault") == []
    with pytest.raises(RuntimeError, match="a whole board"):
        await gallery.probe_url("https://pin.it/board")


@pytest.mark.parametrize("post,one", [
    ({"subcategory": "set", "set_id": "pcb.1160563418981189"}, True),       # the photos of one Facebook post
    ({"subcategory": "set", "set_id": ""}, True),                           # a post with a single photo
    ({"subcategory": "set", "set_id": "a.1160743615421607"}, False), ({"subcategory": "quotes"}, False), ({}, False)])
def test_what_counts_as_one_post(post, one):
    assert gallery._one_post(post) is one


def test_a_post_is_described_alike_wherever_it_comes_from():
    def about(**post):
        return {k: v for k, v in gallery._about(post, "u").items() if k in ("id", "title", "upload_date", "description")}

    assert about(id=858146903966145189, created_at="Sat, 03 Sep 2016 07:52:17 +0000", title="", grid_title="Best cities",
                 pinner={"full_name": "Travel"}) == {"id": "858146903966145189", "title": "Travel - Best cities",
                                                     "upload_date": "20160903", "description": "Best cities"}
    assert about(post_id="3kh5rarr3gn2n", date="2023-12-22 16:55:58", text="hello https://bsky.app\nthere",
                 author={"handle": "bsky.app", "displayName": ""}) == {
        "id": "3kh5rarr3gn2n", "title": "bsky.app - hello", "upload_date": "20231222", "description": "hello https://bsky.app\nthere"}
    for text in ("", "What A wrote\nmore"):
        said = text or "Photos from A's post"
        assert about(id="1160562248981306", date="2024-10-08 12:45:56", caption="", title="Photos from A's post", post_text=text, username="A") == {
            "id": "1160562248981306", "title": f"A - {said.splitlines()[0]}", "upload_date": "20241008", "description": said}
    assert about(id=1, date=None, title={"format": "x"}) == {"id": "1", "title": "", "upload_date": "", "description": ""}


async def test_a_cancel_leaves_nothing(tmp_path, monkeypatch):
    killed, kill = [], media._kill_tree
    monkeypatch.setattr(media, "_kill_tree", lambda pid: (killed.append(pid), kill(pid)))
    task = asyncio.create_task(gallery.download_media(POST + "?slow", dest_root=tmp_path / "vault"))
    assert await _until((tmp_path / "started").exists)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert killed and list((tmp_path / "vault" / "x").iterdir()) == []


async def test_photos_wait_for_their_turn_like_videos(tmp_path):
    seen = []
    await media._download_sem.acquire()
    await media._download_sem.acquire()
    try:
        task = asyncio.create_task(gallery.download_media(POST, dest_root=tmp_path / "vault", on_status=seen.append))
        assert await _until(lambda: seen) and seen[0]["stage"] == "queued"
        await asyncio.sleep(0.2)
        assert not task.done()
    finally:
        media._download_sem.release()
        media._download_sem.release()
    assert (await task).ok


# ---------------------------------------------------------------------------
# reading a link
# ---------------------------------------------------------------------------

async def test_reading_a_post_of_photos_says_how_many():
    info = await places.probe_url(POST)
    assert info == {"url": POST, "platform": "x", "title": "Perry Pümas - Thank you Big Two!", "uploader": "Perry Pümas", "duration_s": None,
                    "heights": [], "audio_kbps": None, "description": "Thank you Big Two!\nSee you at the gäme", "id": "894001459754180609",
                    "thumbnail": None, "sizes": {}, "audio_bytes": None, "offer": "3 photos"}


async def test_reading_a_post_with_neither_says_both():
    with pytest.raises(RuntimeError, match="No video could be found in this tweet\n.*no photos in this post"):
        await places.probe_url(POST + "?none")
    with pytest.raises(RuntimeError, match="NotFoundError: Requested tweet could not be found"):
        await places.probe_url(POST + "?gone")


@pytest.mark.parametrize("names,said", [(["a.jpg"], "1 photo"), (["a.jpg", "b.PNG"], "2 photos"), (["a.mp4", "b.jpg", "c.webp"], "1 video, 2 photos"),
                                        (["a.mp4", "b.mov"], "2 videos")])
def test_what_a_post_holds_is_counted(names, said):
    assert gallery.counted(names) == said


# ---------------------------------------------------------------------------
# at the helper
# ---------------------------------------------------------------------------

async def test_photos_from_home_land_in_the_same_folder(home, tmp_path):
    await places.save(_Kept(), "x", [GD_HOME])
    seen = []
    r = await places.download_media(POST, dest_root=tmp_path / "vault", photos=True, on_status=seen.append)
    assert r.ok and r.by == GD_HOME, r.error
    assert [Path(p).suffix for p in (r.path, *r.more)] == [".jpg", ".png", ".jpg"]
    assert Path(r.more[1]).read_bytes() == b"894_10.jpg" * 100 and Path(r.info_json_path).is_file()
    assert _files(tmp_path / "vault") == sorted("x/" + Path(p).name for p in (r.path, *r.more, r.info_json_path))
    assert list(dict.fromkeys(s["stage"] for s in seen)) == ["photos", "transfer"]
    assert await _until(lambda: not list(home.iterdir()))
    assert (await places.probe_url(POST))["offer"] == "3 photos"
    assert (await places.probe_url(POST + "?many"))["offer"] == "30 photos, the most Argus takes"     # there may be more


async def test_a_helper_follows_a_post_into_no_strange_host(home):
    """A Tumblr or Bluesky post can name any address for its files, so one in the helper's own network."""
    for path, body in (("/fetch", {"url": "https://demo.tumblr.com/post/459265350", "tool": "gallery-dl"}),
                       ("/fetch", {"url": "https://bsky.app/profile/a.example/post/3kh5rarr3gn2n"}),
                       ("/probe", {"url": "https://www.youtube.com/watch?v=abc123DEF45", "tool": "gallery-dl"}),
                       ("/probe", {"url": POST, "tool": "wget"})):
        async with aiohttp.ClientSession() as s, s.post(places.helpers()["home"] + path, json=body) as r:
            assert r.status == 400 and (await r.json())["error"], body


# ---------------------------------------------------------------------------
# one post, one item of the library
# ---------------------------------------------------------------------------

STEM = "20170806_894001459754180609_Perry_P_mas_Thank_you_Big_Two"
TITLE = "Big Two: day 1"


def _job() -> ms.Job:
    return ms.Job(id="j", kind="fetch", title="t")


async def _post(lib, roots, *names: str) -> dict:
    """A post of these files, 1000 bytes each, as ``ms.keep`` leaves it: one row, and a small picture beside every file."""
    files = [_file(roots.media_root, f"x/{n}", n.encode().ljust(1000)) for n in names]
    small = [_file(roots.media_root, f"x/{n}.thumb.jpg", b"small") for n in names]
    info = _file(roots.media_root, f"x/{files[0].stem}.info.json", b'{"description": "see github.com/acme/kit"}')
    return await lib.get_asset(await _add(lib, files[0], title=TITLE, platform="x", source_url=POST, meta={
        "by": GD_HERE, "more": [*names[1:]], "thumb": str(small[0]), "info_json": str(info)}))


@pytest.mark.parametrize("ext", [".jpg", ".png", ".gif"])
async def test_the_small_picture_of_a_photo(tmp_path, ext):
    """The real ffmpeg: told to start at a second, even at 0, it finds nothing in a still picture."""
    src, small = tmp_path / f"photo{ext}", tmp_path / "small.jpg"
    subprocess.run([media.resolve_ffmpeg(), "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=1200x800",
                    "-frames:v", "1", str(src)], check=True)
    assert await media.make_thumbnail(src, small, at_s=0) and small.read_bytes()[:2] == b"\xff\xd8"


@pytest.fixture
def drawn(monkeypatch) -> list[tuple[str, int]]:
    """No ffmpeg: which files got a small picture, and of which second."""
    seen: list[tuple[str, int]] = []

    async def draw(src, dest, *, at_s=3, ffmpeg=None):
        seen.append((Path(src).name, at_s))
        Path(dest).write_bytes(b"small")
        return True

    async def seconds(path, *, ffmpeg=None):
        return 12.5
    monkeypatch.setattr(media, "make_thumbnail", draw)
    monkeypatch.setattr(media, "media_duration", seconds)
    return seen


async def test_a_post_is_one_item_with_all_its_files(lib, roots, drawn):
    job = _job()
    a = await lib.get_asset(await ms.fetch(lib, roots, POST, job))
    names = [f"{STEM}_1.jpg", f"{STEM}_2.png", f"{STEM}_3.jpg"]
    assert (await lib.search_assets())[1] == 1 and ms.media_type(a) == "photo"
    assert [f.name for f in ms.files_of(a)] == names and all(f.is_file() for f in ms.files_of(a))
    assert a["meta"] == {"via": "console", "by": GD_HERE, "info_json": str(Path(a["path"]).with_name(f"{STEM}_1.info.json")),
                         "more": names[1:], "thumb": a["path"] + ".thumb.jpg"}
    assert a["bytes"] == sum(f.stat().st_size for f in ms.files_of(a)) and a["duration_s"] is None
    assert drawn == [(n, 0) for n in names] and [ms.thumb_path(a, n).name for n in range(3)] == [f"{n}.thumb.jpg" for n in names]
    assert job.message == "saved · 3 photos · 0.0 MB"


async def test_a_post_with_a_video_is_a_video(lib, roots, drawn, monkeypatch):
    monkeypatch.setitem(places._orders, "x", [GD_HERE])
    a = await lib.get_asset(await ms.fetch(lib, roots, POST + "?mixed", _job()))
    assert ms.media_type(a) == "video" and a["duration_s"] == 12.5 and len(a["meta"]["more"]) == 2
    assert [(Path(n).suffix, at_s) for n, at_s in drawn] == [(".mp4", 3), (".jpg", 0), (".jpg", 0)]


async def test_a_video_and_an_mp3_are_kept_as_before(lib, roots):
    clip = _file(roots.media_root, "x/clip.mp4")
    r = media.MediaResult(ok=True, url="u", platform="x", path=str(clip), info_json_path="i", thumb_path="t", title="T", media_id="9",
                          size_bytes=5, duration_s=2.0, by=YT_HERE)
    a = await lib.get_asset(await ms.keep(lib, r, "u", via="telegram", quality="720"))
    assert a["meta"] == {"via": "telegram", "by": YT_HERE, "info_json": "i", "thumb": "t", "quality": "720"}
    assert (a["title"], a["media_id"], a["bytes"], a["duration_s"], a["source_url"]) == ("T", "9", 5, 2.0, "u")
    r = r.model_copy(update={"path": str(_file(roots.media_root, "x/clip_audio.mp3"))})
    a = await lib.get_asset(await ms.keep(lib, r, "u", via="console", quality="720", audio="v0"))
    assert a["meta"] == {"via": "console", "by": YT_HERE, "info_json": "i", "thumb": "t", "format": "mp3", "mp3_quality": "v0"}


async def test_photos_are_a_type_of_their_own(lib, roots):
    ids = {name: await _add(lib, _file(roots.media_root, f"x/{name}")) for name in ("a.mp4", "b.mp3", "c.jpg", "d.WEBP", "e.gif")}
    for kind, names in (("video", ["a.mp4"]), ("audio", ["b.mp3"]), ("photo", ["c.jpg", "d.WEBP", "e.gif"])):
        rows, total = await lib.search_assets(media_type=kind)
        assert {r["asset_id"] for r in rows} == {ids[n] for n in names} and total == len(names)
        assert {ms.media_type(r) for r in rows} == {kind}
    with pytest.raises(ValueError):
        await lib.search_assets(media_type="picture")


async def test_a_photo_gets_a_small_picture(tmp_path):
    ffmpeg = media.resolve_ffmpeg()
    if ffmpeg is None:
        pytest.skip("no ffmpeg")
    photo = tmp_path / "photo.png"
    subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=1200x800", "-frames:v", "1", str(photo)],
                   check=True)
    assert not await media.make_thumbnail(photo, tmp_path / "third-second.jpg")
    assert await media.make_thumbnail(photo, tmp_path / "small.jpg", at_s=0) and (tmp_path / "small.jpg").stat().st_size > 100


async def test_every_file_of_a_post_has_a_name_and_a_picture(lib, roots):
    a = await _post(lib, roots, "p_1.jpg", "p_2.PNG")
    assert [ms.download_name(a, n) for n in (0, 1)] == ["Big Two day 1.jpg", "Big Two day 1 (2).png"]
    ms.thumb_path(a, 1).unlink()
    assert ms.thumb_path(a, 1) == Path(roots.media_root, "x/p_2.PNG")         # none was made: the photo itself


def test_a_link_names_one_file_of_an_item():
    token = ms.sign_link(TOKEN, 7, "f2", now=1000)
    assert ms.verify_link(TOKEN, token, now=1000) == (7, "f2")
    for other in (".f3.", ".f.", ".d2."):
        with pytest.raises(ms.MediaError):
            ms.verify_link(TOKEN, token.replace(".f2.", other), now=1000)
    for kind in ("f100", "2", "x1", "", "f-1"):
        with pytest.raises(ValueError):
            ms.sign_link(TOKEN, 7, kind)


async def test_a_photo_has_no_sound(lib, roots):
    a = (await _post(lib, roots, "p_1.jpg"))["asset_id"]
    for work in (lambda: ms.convert(lib, a, _job()), lambda: ms.transcribe(lib, roots, a, _job())):
        with pytest.raises(ms.MediaError, match=f"item {a} is a photo: there is no sound in it"):
            await work()


async def test_investigate_reads_what_a_post_says(lib, roots, monkeypatch):
    a, seen = await _post(lib, roots, "p_1.jpg", "p_2.jpg"), []

    async def find(m, *, stage=None):
        seen.append(m)
        return {"found": [], "model": "m", "skipped": {}, "read": {}}
    monkeypatch.setattr(ms.finder, "find", find)
    await ms.investigate(lib, roots, a["asset_id"], _job())
    assert "github.com/acme/kit" in seen[0].description and seen[0].transcript == ""
    assert (await lib.get_asset(a["asset_id"]))["meta"]["investigate"]["note"] == ""      # nothing was tried and failed


async def test_a_transcript_is_never_made_from_a_photo(lib, roots, monkeypatch):
    await _post(lib, roots, "p_1.jpg")
    asked = []

    async def download(url, **_kw):
        asked.append(url)
        return media.MediaResult(ok=False, url=url, error="No video could be found in this tweet")
    monkeypatch.setattr(transcribe, "download_media", download)
    monkeypatch.setattr(transcribe, "asr_engine", lambda *_: SimpleNamespace(backend="fake"))
    r = await transcribe._asr(POST, "x", roots.transcripts_root, SimpleNamespace(transcriber=None), [], media_root=roots.media_root,
                              quality="auto", library=lib, t0=0.0)
    assert asked == [POST] and not r.ok and "No video could be found" in r.error


@pytest.mark.parametrize("names", [["p_1.jpg", "p_2.jpg"], ["p_1.mp4", "p_2.jpg"], ["p_1.png"]])
@pytest.mark.parametrize("parts", [True, False])
async def test_deleting_a_post_takes_all_its_files(lib, roots, names, parts):
    a = await _post(lib, roots, *names)
    _file(roots.media_root, "x/p_10.jpg")
    mp3 = await _add(lib, _file(roots.media_root, "x/p_1.320.mp3"), meta={"derived_from": a["asset_id"]})
    removed = await ms.delete(lib, roots, a["asset_id"], parts=parts)
    assert sorted(removed) == sorted([*names, *(f"{n}.thumb.jpg" for n in names), "p_1.info.json", *["p_1.320.mp3"] * parts])
    assert _files(roots.media_root) == ["x/p_1.320.mp3", "x/p_10.jpg"][parts:]
    assert await lib.get_asset(a["asset_id"]) is None and bool(await lib.get_asset(mp3)) is not parts


async def test_an_mp3_that_stays_keeps_the_picture_of_its_video(lib, roots):
    a = await _post(lib, roots, "p_1.mp4", "p_2.jpg")
    mp3 = await _add(lib, _file(roots.media_root, "x/p_1.320.mp3"), meta={"derived_from": a["asset_id"], "thumb": a["meta"]["thumb"]})
    await ms.delete(lib, roots, a["asset_id"], parts=False)
    assert _files(roots.media_root) == ["x/p_1.320.mp3", "x/p_1.mp4.thumb.jpg"] and ms.thumb_path(await lib.get_asset(mp3))


async def test_delete_in_the_chat_takes_all_files_of_a_post(lib, roots, monkeypatch):
    monkeypatch.setattr(bot_delete, "get_settings", lambda: roots)
    a = await _post(lib, roots, "p_1.jpg", "p_2.jpg")
    item = {"kind": "asset", "asset_id": a["asset_id"], "path": a["path"], "label": "p", "bytes": 1}
    said = await bot_delete._perform_delete(_ctx(lib=lib), 1, {"category": "media", "page": 0, "selected": {0}, "items": [item]})
    assert "Deleted 1" in said and "⚠️" not in said and _files(roots.media_root) == []


# ---------------------------------------------------------------------------
# sent to the chat
# ---------------------------------------------------------------------------

class _Chat(FakeBot):
    """What arrives in the chat: (how, the files' names, the caption). ``refuse``: Telegram's first answers, by how."""

    def __init__(self, refuse: dict[str, list[Exception]] | None = None) -> None:
        super().__init__()
        self.sent: list[tuple[str, list[str], str | None]] = []
        self.refuse = refuse or {}

    def _take(self, how: str, names: list[str], caption: str | None) -> None:
        if self.refuse.get(how):
            raise self.refuse[how].pop(0)
        self.sent.append((how, names, caption))

    async def send_photo(self, *, chat_id, photo, filename, caption=None):
        self._take("photo", [filename], caption)

    async def send_animation(self, *, chat_id, animation, filename, caption=None):
        self._take("animation", [filename], caption)

    async def send_video(self, *, chat_id, video, filename, caption=None, supports_streaming=None):
        self._take("video", [filename], caption)

    async def send_document(self, *, chat_id, document, filename, caption=None):
        self._take("document", [filename], caption)

    async def send_message(self, *, chat_id, text, reply_markup=None):
        await super().send_message(chat_id=chat_id, text=text)
        self.buttons = [b for row in reply_markup.inline_keyboard for b in row]

    async def send_media_group(self, *, chat_id, media, caption=None):
        self._take(" ".join(m.type for m in media), [m.media.filename for m in media], caption)


async def _send(bot, a, *, public_url="https://console.example") -> str:
    return await ms.send_to_chat(bot, 1, a, bot_token=TOKEN, public_url=public_url, hours=24)


@pytest.mark.parametrize("names,how", [
    (["p_1.jpg"], ["photo"]),
    (["p_1.jpg", "p_2.png", "p_3.webp"], ["photo photo photo"]),
    (["p_1.mp4", "p_2.jpg"], ["video photo"]),
    (["p_1.gif"], ["animation"]),
    (["p_1.jpg", "p_2.gif", "p_3.jpg", "p_4.jpg"], ["photo", "animation", "photo photo"]),       # an album takes no GIF
    ([f"p_{i}.jpg" for i in range(1, 13)], [" ".join(["photo"] * 10), "photo photo"]),
    (["p_1.mp4"], ["video"])])
async def test_a_post_comes_into_the_chat_as_albums(lib, roots, names, how):
    a, bot = await _post(lib, roots, *names), _Chat()
    assert await _send(bot, a) == "sent"
    assert [h for h, _, _ in bot.sent] == how
    assert [n for _, ns, _ in bot.sent for n in ns] == [ms.download_name(a, n) for n in range(len(names))]
    assert [c for _, _, c in bot.sent] == [TITLE, *[None] * (len(how) - 1)]


class _Wire(BaseRequest):
    """Telegram's end of the line: (the method, the parameters, the uploaded files) of every request."""
    read_timeout = 5.0

    def __init__(self) -> None:
        self.got: list[tuple[str, dict, dict]] = []

    async def initialize(self) -> None: ...

    async def shutdown(self) -> None: ...

    async def do_request(self, url, method, request_data=None, **_timeouts):
        self.got.append((url.rpartition("/")[2], request_data.parameters, request_data.multipart_data or {}))
        message = {"message_id": 1, "date": 0, "chat": {"id": 1, "type": "private"}}
        return 200, json.dumps({"ok": True, "result": [message] if url.endswith("Group") else message}).encode()


async def test_the_files_themselves_go_to_telegram(lib, roots):
    """Not their path on this machine, which is what an album makes of a path."""
    a, wire = await _post(lib, roots, "p_1.jpg", "p_2.mp4", "p_3.gif", "p_4.png"), _Wire()
    assert await _send(Bot(TOKEN, request=wire), a) == "sent"
    assert [method for method, _, _ in wire.got] == ["sendMediaGroup", "sendAnimation", "sendPhoto"]
    assert [(m["type"], m["media"].startswith("attach://")) for m in wire.got[0][1]["media"]] == [("photo", True), ("video", True)]
    assert [[(name, data.strip()) for name, data, _ in files.values()] for _, _, files in wire.got] == [
        [("Big Two day 1.jpg", b"p_1.jpg"), ("Big Two day 1 (2).mp4", b"p_2.mp4")],
        [("Big Two day 1 (3).gif", b"p_3.gif")], [("Big Two day 1 (4).png", b"p_4.png")]]
    assert "file:" not in json.dumps([asked for _, asked, _ in wire.got])


async def test_an_album_stays_under_what_one_message_takes(lib, roots, monkeypatch):
    a, bot = await _post(lib, roots, "p_1.jpg", "p_2.jpg", "p_3.jpg"), _Chat()
    monkeypatch.setattr("argus.bot.common._TG_UPLOAD_CAP_BYTES", 2500)
    assert await _send(bot, a) == "sent" and [h for h, _, _ in bot.sent] == ["photo photo", "photo"]
    monkeypatch.setattr("argus.bot.common._TG_UPLOAD_CAP_BYTES", 900)              # one file alone is over it
    bot = _Chat()
    assert await _send(bot, a) == "link" and not bot.sent and "download link" in bot.messages[-1]["text"]
    with pytest.raises(ms.MediaError, match="over Telegram's bot upload cap"):
        await _send(bot, a, public_url=None)


async def test_only_the_files_over_the_cap_come_as_links(lib, roots, monkeypatch):
    a, bot = await _post(lib, roots, "p_1.mp4", "p_2.mp4", "p_3.jpg", "p_4.mp4"), _Chat()
    monkeypatch.setattr("argus.bot.common._TG_UPLOAD_CAP_BYTES", 2500)
    for n in (0, 3):
        ms.files_of(a)[n].write_bytes(b"v" * 3000)
    assert await _send(bot, a) == "link"
    assert bot.sent == [("video photo", ["Big Two day 1 (2).mp4", "Big Two day 1 (3).jpg"], TITLE)]
    first, last, _open = bot.buttons
    assert ["1 of 4" in first.text, "4 of 4" in last.text] == [True, True]
    assert [ms.verify_link(TOKEN, b.url.split("/files/")[1].split("/")[0])[1] for b in (first, last)] == ["d", "d3"]


async def test_what_telegram_takes_as_no_photo_comes_as_a_file(lib, roots, monkeypatch):
    a, one = await _post(lib, roots, "p_1.jpg", "p_2.jpg"), await _post(lib, roots, "q_1.jpg")
    refused = lambda how: _Chat({how: [BadRequest("Photo_invalid_dimensions")]})              # noqa: E731
    bot = refused("photo photo")
    assert await _send(bot, a) == "sent" and bot.sent == [("document document", ["Big Two day 1.jpg", "Big Two day 1 (2).jpg"], TITLE)]
    bot = refused("photo")
    assert await _send(bot, one) == "sent" and bot.sent == [("document", ["Big Two day 1.jpg"], TITLE)]
    monkeypatch.setattr(ms, "_TG_PHOTO_CAP_BYTES", 900)                            # too big for a photo: not even tried as one
    bot = _Chat({"photo photo": [AssertionError()], "photo": [AssertionError()]})
    assert await _send(bot, a) == "sent" and [h for h, _, _ in bot.sent] == ["document", "document"]


async def test_a_flood_limit_between_albums_is_waited_out(lib, roots, monkeypatch):
    waits = []

    async def sleep(s):
        waits.append(s)
    monkeypatch.setattr(tgx, "_sleep", sleep)
    a, bot = await _post(lib, roots, "p_1.jpg", "p_2.gif"), _Chat({"animation": [RetryAfter(3)]})
    assert await _send(bot, a) == "sent" and [h for h, _, _ in bot.sent] == ["photo", "animation"] and waits == [3]


# ---------------------------------------------------------------------------
# the console
# ---------------------------------------------------------------------------

async def _asked(client, path: str) -> dict:
    r = await client.get(path, headers=auth())
    assert r.status == 200
    return await r.json()


async def test_the_console_serves_every_file_of_a_post(client, lib, roots):
    a = await _post(lib, roots, "p_1.webp", "p_2.mp4", "p_3.png")
    (listed,), total = (r := await _asked(client, "/api/media?type=photo"))["items"], r["total"]
    assert total == 1 and (listed["type"], listed["holds"]) == ("photo", "1 video, 2 photos")
    got = await _asked(client, f"/api/media/{a['asset_id']}")
    assert [(f["type"], f["file_name"]) for f in got["more"]] == [
        ("video", "Big Two day 1 (2).mp4"), ("photo", "Big Two day 1 (3).png")]
    for f, name, mime in zip([got["item"], *got["more"]], ("p_1.webp", "p_2.mp4", "p_3.png"),
                             ("image/webp", "video/mp4", "image/png")):
        shown = await client.get(f["links"]["file"])
        assert (shown.status, shown.content_type, (await shown.read()).strip()) == (200, mime, name.encode())
        down = await client.get(f["links"]["download"])
        assert down.headers["Content-Disposition"] == f"attachment; filename*=UTF-8''{quote(f['file_name'])}"
        small = await client.get(f["links"]["thumb"])
        assert (small.content_type, await small.read()) == ("image/jpeg", b"small")


async def test_a_file_that_is_not_there_is_not_shown(client, lib, roots):
    a = await _post(lib, roots, "p_1.jpg", "p_2.jpg", "p_3.jpg")
    ms.files_of(a)[1].unlink()
    got = await _asked(client, f"/api/media/{a['asset_id']}")
    assert got["present"] and [f["file_name"] for f in got["more"]] == ["Big Two day 1 (3).jpg"]
    assert (await client.post(f"/api/media/{a['asset_id']}/send", headers=auth())).status == 409     # not half a post
    for kind in ("f1", "d3", "t99"):
        r = await client.get(ms.link_url("", ms.sign_link(TOKEN, a["asset_id"], kind), "x.jpg"))
        assert r.status == 404, kind


async def test_what_the_console_says_of_a_single_photo(client, lib, roots):
    a = await _post(lib, roots, "p_1.jpg")
    got = await _asked(client, f"/api/media/{a['asset_id']}")
    assert (got["item"]["type"], got["item"]["holds"], got["more"]) == ("photo", None, [])
    for work in ("convert", "transcribe"):
        r = await client.post(f"/api/media/{a['asset_id']}/{work}", headers=auth(), json={})
        assert r.status == 409 and "there is no sound in it" in (await r.json())["error"]["message"]
    r = await client.get("/api/media?type=picture", headers=auth())
    assert r.status == 400 and "video, audio, photo or transcript" in (await r.json())["error"]["message"]


async def test_the_console_names_the_sites_whose_photos_come(client, monkeypatch):
    async def photos() -> set[str]:
        return set((await _asked(client, "/api/media/settings"))["photos"])
    assert await photos() == {"X", "Pinterest", "Bluesky", "Tumblr"}
    monkeypatch.setenv("ARGUS_HELPERS", "home=http://100.64.0.2:8791")
    assert await photos() == {"X", "Pinterest", "Bluesky", "Tumblr", "Facebook"}                 # from a home line only
    monkeypatch.setattr(places, "installed", lambda _tool: None)
    assert await photos() == set()


def test_the_item_page_shows_each_kind_of_file():
    links = {"file": "/files/a", "thumb": "/files/t"}
    say = lambda kind, **kw: _js("media_item.js", "m.view(...v)", {"type": kind, "links": links, **kw}, "A <b> title")      # noqa: E731
    assert say("photo") == '<img class="media-photo" src="/files/a" alt="A &lt;b&gt; title">'
    assert say("video").startswith("<video ") and 'poster="/files/t"' in say("video")
    assert say("audio").startswith("<audio ") and "/files/a" in say("audio")


def test_the_item_page_lets_you_choose_among_a_posts_files():
    photo, clip = {"type": "photo", "links": {"file": "/files/a", "thumb": "/files/t"}}, {"type": "video", "links": {"file": "/files/b"}}
    assert _js("media_item.js", "m.strip(v)", photo) == ""
    html = _js("media_item.js", "m.strip(v)", photo, clip)
    assert html.count("<button ") == 2 and html.count('aria-pressed="true"') == 1
    assert 'aria-label="Photo 1 of 2"' in html and 'aria-label="Video 2 of 2"' in html
    assert html.count("<img ") == 1 and ">Video<" in html                      # no picture of the clip: its kind in words


def test_a_card_says_what_a_post_holds():
    say = lambda **kw: _js("media_common.js", "m.typeLabel(v[0])", kw)                                                     # noqa: E731
    assert say(type="photo", holds="3 photos") == "3 photos" and say(type="photo", holds=None) == "Photo"
    assert say(type="video", format="mp3") == "MP3"


# ---------------------------------------------------------------------------
# the chat's card
# ---------------------------------------------------------------------------

class _Cards(_Bot):
    down: Exception | None = None

    async def send_media_group(self, **kw):
        self.calls.append(("send_media_group", kw))
        if self.down:
            raise self.down

    async def send_photo(self, **kw):
        self.calls.append(("send_photo", kw))


@pytest.fixture
def chat(lib, roots, drawn, monkeypatch):
    roots.telegram_bot_token = TOKEN
    monkeypatch.setattr(bot_media, "get_settings", lambda: roots)
    bot = _Cards()
    return bot, _app(bot, lib)


async def test_a_post_of_photos_on_the_card(chat, lib):
    bot, app = chat
    card = await bot_media.open_card(app, 1, POST, fmt="a")                       # an mp3 was asked for: there is none
    await _drain(app)
    drawn = bot.named("edit_message_text")[-1]
    assert "<b>3 photos</b>" in drawn["text"] and "Tap Download" in drawn["text"] and "quality" not in drawn["text"]
    assert _datas(drawn["reply_markup"]) == ["vc:ok:_", "vc:x:_"]
    for action, arg in (("f", "a"), ("q", "720"), ("a", "v0")):
        assert (await bot_media.card_action(app, 1, 500, action, arg)).fmt == "v" and card.quality == "auto"
    state = cards.widget_state(card)
    assert json.loads(state)["o"] == "3 photos" and not {"vq", "aq"} & set(json.loads(state)) and len(state.encode()) <= 1024

    await bot_media.card_action(app, 1, 500, "ok", "_")
    await _drain(app)
    done = bot.named("edit_message_text")[-1]
    assert card.phase == "done" and "3 photos · 3 KB · asset:1" in done["text"]
    assert not [b for b in _btns(done["reply_markup"]) if "MP3" in b.text or "Transcribe" in b.text]
    sent, = bot.named("send_media_group")
    assert len(sent["media"]) == 3 and sent["caption"].startswith("Perry") and not bot.named("send_video")
    a = await lib.get_asset(1)
    assert a["meta"]["via"] == "telegram" and len(ms.files_of(a)) == 3


async def test_photos_without_a_card_of_choices(chat):
    """/fetch asks nothing: the same post arrives."""
    bot, app = chat
    await bot_media._fetch_one_media(app, 1, POST)
    assert len(bot.named("send_media_group")[0]["media"]) == 3


async def test_photos_that_could_not_be_sent_are_said_to_be_saved(chat, lib, monkeypatch):
    bot, app = chat
    bot.down = TimedOut("Timed out")
    await bot_media._fetch_one_media(app, 1, POST)
    said = bot.named("send_message")[-1]["text"]
    assert said.startswith("📁 3 photos saved to the vault, but Telegram delivery failed (TimedOut")

    async def full(**_kw):
        raise OSError("the disk is full")
    monkeypatch.setattr(lib, "add_asset", full)
    await bot_media._fetch_one_media(app, 1, POST)
    said = bot.named("send_message")[-1]["text"]
    assert "3 photos" in said and "not in the library" in said and not bot.named("send_video")


def test_photos_have_a_stage_of_their_own():
    c = cards.Card(chat_id=1, url=POST, offer="3 photos", phase="dl", stage="photos")
    assert "3 photos" in cards.render_text(c) and "Fetching photos" in cards.render_text(c)


def test_the_card_of_a_single_photo():
    c = cards.Card(chat_id=1, url=POST, offer="1 photo", phase="pick")
    assert "<b>1 photo</b>" in cards.render_text(c) and "them" not in cards.render_text(c)

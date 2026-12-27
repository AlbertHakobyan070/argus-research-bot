"""Which tool on which machine fetches a link, and what comes next when a site refuses.

A *place* is a machine: ``here``, where the bot runs, or a helper: ``python -m argus.helper`` on another
machine, named in ``ARGUS_HELPERS`` (``home=http://100.64.0.2:8791``; several with commas). Some sites turn
a server's address away and let a home connection in, YouTube above all. So each site has an order of
``tool@place`` entries: the first is asked, and when the site refuses it, the next. The orders are a setting
(console Settings → Downloads) that counts from the next link on, without a restart. The helpers' addresses
are not: only the bot's own environment names them, so nobody who reaches the console can point it elsewhere.

There are two tools: yt-dlp for videos and sound, and gallery-dl for the photos of a post (``gallery``; it
counts once it is installed on this machine), usually asked when yt-dlp has found no video.

``download_media``, ``probe_url`` and ``youtube_video_transcript`` stand in front of the functions of those
names in ``media``, ``gallery`` and ``tools`` and take the same arguments. Whichever machine fetched a file, it
ends up in the same folder. Without a helper everything runs here.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal, NamedTuple
from urllib.parse import urlsplit

import aiohttp
from pydantic import BaseModel, NonNegativeInt

from . import gallery, media, tools
from .media import MediaResult
from .updates import installed

logger = logging.getLogger("argus.media")

KEY = "media.orders"         # library setting: {site: [entry, ...]}
HERE = "here"
TOOLS = {"yt-dlp": media, "gallery-dl": gallery}
CONNECT_S = 6.0              # a machine that is off does not answer at all
SILENCE_S = 45.0             # a helper at work says something every helper.HEARTBEAT_S

_HERE, _HELPER = "yt-dlp@here", "yt-dlp@helper"      # @helper: every helper, in the order ARGUS_HELPERS names them
_PHOTOS_HERE, _PHOTOS_HELPER = "gallery-dl@here", "gallery-dl@helper"


class Site(NamedTuple):
    name: str
    hosts: tuple[str, ...]   # and every name below them
    order: tuple[str, ...]   # unless the user set another; a helper takes only what this names for it


# Measured in December 2026 with public links, from a data centre and from a home line: YouTube and Bilibili let
# only the home line in, Tumblr only the data centre, VK and LinkedIn the home line more often. Facebook shows its
# photos to the home line only. The others treat both alike; their second entry is for the day one of them blocks
# the first address. Bluesky and Tumblr have none: there a post can name any address for its files, and a helper
# would follow it into its own network.
# ponytail: share links that only redirect (b23.tv, fb.watch, …/share/…) are followed here, not by a helper.
SITES: dict[str, Site] = {
    "youtube": Site("YouTube", ("youtube.com", "youtu.be", "youtube-nocookie.com"), (_HELPER,)),
    **{key: Site(name, hosts, (_HERE, _HELPER, *photos)) for key, name, hosts, *photos in (
        ("instagram", "Instagram", ("instagram.com",)),
        ("x", "X", ("x.com", "twitter.com"), _PHOTOS_HERE, _PHOTOS_HELPER),
        ("tiktok", "TikTok", ("tiktok.com",)),
        ("facebook", "Facebook", ("facebook.com", "fb.watch"), _PHOTOS_HELPER),
        ("reddit", "Reddit", ("reddit.com", "redd.it")),
        ("vimeo", "Vimeo", ("vimeo.com",)),
        ("linkedin", "LinkedIn", ("linkedin.com",)),
        ("vk", "VK", ("vk.com", "vk.ru", "vkvideo.ru")),
        ("twitch", "Twitch", ("twitch.tv",)),
        ("soundcloud", "SoundCloud", ("soundcloud.com",)),
        ("pinterest", "Pinterest", ("pinterest.com", "pin.it"), _PHOTOS_HERE, _PHOTOS_HELPER),
        ("dailymotion", "Dailymotion", ("dailymotion.com", "dai.ly")),
    )},
    "bluesky": Site("Bluesky", ("bsky.app",), (_HERE, _PHOTOS_HERE)),
    "tumblr": Site("Tumblr", ("tumblr.com",), (_HERE, _PHOTOS_HERE)),
    "bilibili": Site("Bilibili", ("bilibili.com", "b23.tv"), (_HELPER, _HERE)),
}
OTHER = "other"              # any other link: here, since a helper takes the sites above and nothing else

_SPEC = re.compile(r"([a-z][a-z0-9-]{0,19})=(https?://(?:\[[0-9a-fA-F:]+\]|[\w.-]+):\d{1,5})/?")
_UNSAVED = "it was fetched, but could not be saved on the bot's machine"
# What another machine would meet too: the post is gone, the time is up, the file has no room here. A 404 is no such
# word: Facebook gives it to a server for posts that a home line can open.
_FINAL = re.compile(r"private video|has been (?:removed|deleted)|no longer available|could not be found|\ds ceiling|"
                    + re.escape(_UNSAVED), re.I)
_FULL = re.compile(r"no space left|not enough space", re.I)
# There is nothing for this tool, wherever the post is read; the other tool may still have something.
_NOTHING = re.compile(r"no video could be found|there is no video in this post|no media found|is not a video|"
                      r"\[pinterest\].*no video formats found|no photos in this post", re.I)

_orders: dict[str, list[str]] = {}       # the user's orders, by site
_public_only = False                     # see load
_saving = asyncio.Lock()


# ---------------------------------------------------------------------------
# the orders
# ---------------------------------------------------------------------------

def helpers() -> dict[str, str]:
    """Each helper's name and address, as ``ARGUS_HELPERS`` lists them."""
    out: dict[str, str] = {}
    for part in filter(None, (p.strip() for p in (os.environ.get("ARGUS_HELPERS") or "").split(","))):
        m = _SPEC.fullmatch(part)
        if not m or m[1] in (HERE, "helper", *out):
            raise ValueError(f"ARGUS_HELPERS: {part!r} is not name=http://address:port "
                             "(a name of a-z, 0-9 and -, each used once)")
        out[m[1]] = m[2]
    return out


def site_of(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return OTHER
    return next((key for key, s in SITES.items() if any(host == h or host.endswith("." + h) for h in s.hosts)), OTHER)


def usual(site: str) -> list[str]:
    """The order a site has as long as the user set no other."""
    names, photos, out = list(helpers()), installed("gallery-dl"), []
    for entry in SITES[site].order if site in SITES else (_HERE,):
        tool, _, place = entry.partition("@")
        if tool == "yt-dlp" or photos:
            out += [f"{tool}@{n}" for n in names] if place == "helper" else [entry]
    return out or [_HERE]


def choices(site: str) -> list[str]:
    """Every entry the order of a site can hold now."""
    return [_HERE, *(e for e in usual(site) if e != _HERE)]


def order(site: str) -> list[str]:
    known = choices(site)                        # a helper taken out of the environment leaves the orders too
    return [e for e in _orders.get(site, ()) if e in known] or usual(site)


async def load(lib, *, public_only: bool = False) -> None:
    """At the bot's start: the user's orders; a malformed ``ARGUS_HELPERS`` stops it here, not at the first link.
    ``public_only`` (somebody else uses the bot): no link may lead into this machine's own network."""
    global _public_only
    _public_only = public_only
    helpers()
    kept = await lib.get_json(KEY, {}) or {}
    _orders.clear()
    _orders.update(kept)


async def save(lib, site: str, entries: list[str] | None) -> None:
    """Keep the user's order for a site; None: the usual one again."""
    if not isinstance(site, str) or site not in SITES:
        raise ValueError(f"unknown site {site!r}")
    known = choices(site)
    if entries is not None and not (isinstance(entries, list) and entries and all(e in known for e in entries)
                                    and len(set(entries)) == len(entries)):
        raise ValueError(f"an order is a list of different entries out of: {', '.join(known)}")
    async with _saving:
        new = {k: v for k, v in _orders.items() if k != site}
        if entries:
            new[site] = entries
        await lib.set_json(KEY, new)
        _orders.clear()
        _orders.update(new)


def tool_versions() -> dict[str, str | None]:
    return {t: installed(t) for t in TOOLS}


async def machines() -> list[dict[str, Any]]:
    """Every place with ``name``, ``ok`` and its ``tools``' versions, or the ``error`` that keeps it from answering."""
    async def ask(name: str) -> dict[str, Any]:
        try:
            return {"name": name, "ok": True, **_as(_State, await _json(name, "/", None, total=2 * CONNECT_S)).model_dump()}
        except RuntimeError as e:
            return {"name": name, "ok": False, "error": str(e)}

    return [{"name": HERE, "ok": True, "tools": tool_versions()}, *await asyncio.gather(*map(ask, helpers()))]


# ---------------------------------------------------------------------------
# from one entry to the next
# ---------------------------------------------------------------------------

def _reason(error: str) -> tuple[str, str]:
    """The line of an error that says it, and the hint ``media.explain_error`` put below."""
    text, _, hint = error.partition("\n\n💡 ")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()] or ["no reason given"]
    line = next((ln for ln in lines if ln.startswith("ERROR")), lines[-1])
    return line.removeprefix("ERROR:").strip()[:300], hint.strip()


class Refused(RuntimeError):
    """A link that is not fetched, whatever machine would."""


async def _ask[T](url: str, attempt: Callable[[str, str], Awaitable[tuple[T, str | None]]], *,
                  photos: bool = False) -> tuple[T, str | None]:
    """The link's entries, one after the other, until ``attempt(tool, place)`` has no error: its answer and None,
    or the last answer and why each of them failed. ``Refused`` before any of them (see ``_refusal``). gallery-dl
    is left out without ``photos``, and for a link that names no single post."""
    if (why := await _refusal(url)) is not None:
        raise Refused(why)
    photos = photos and gallery.takes(url)
    failed: list[tuple[str, str, str]] = []      # tool, place, why
    for entry in [e for e in order(site_of(url)) if photos or not e.startswith("gallery-dl@")] or [_HERE]:
        tool, _, place = entry.partition("@")
        if any(t == tool and _NOTHING.search(why) for t, _, why in failed):
            continue
        answer, error = await attempt(tool, place)
        if error is None:
            return answer, None
        failed.append((tool, place, error))
        logger.info("%s did not get %s: %s", entry, url, _reason(error)[0])
        if _FINAL.search(error) or (place == HERE and _FULL.search(error)):
            break
    if len(failed) == 1 and failed[0][1] == HERE:
        return answer, failed[0][2]
    lines, hints = [], []
    both = len({tool for tool, _, _ in failed}) > 1
    for tool, place, why in failed:
        line, hint = _reason(why)
        lines.append(("The bot's machine" if place == HERE else place) + (f" ({tool})" if both else "") + f": {line}")
        if hint and hint not in hints and not (both and _NOTHING.search(why)):
            hints.append(hint)
    return answer, "\n".join(lines) + "".join(f"\n\n💡 {h}" for h in hints)


async def _refusal(url: str) -> str | None:
    """Why a link outside the known sites may not be fetched: its host is this machine or its network. What a site
    does next (a redirect, an address in its page) is not seen here: that takes a firewall (see docs/help.md)."""
    if not _public_only or site_of(url) != OTHER:
        return None
    from .engines import fetchers                # here: a helper has no use for it
    try:
        await asyncio.to_thread(fetchers.check_target, url)
    except (fetchers._Refused, fetchers._RungError) as e:
        return str(e)
    return None


def run(tool: str, url: str, *, dest_root: Path | str, quality: str, audio: str | None, any_url: bool,
        on_status: Callable[[dict], None] | None) -> Awaitable[MediaResult]:
    """One download by one tool, on this machine."""
    if tool == "gallery-dl":
        return gallery.download_media(url, dest_root=dest_root, on_status=on_status)
    return media.download_media(url, dest_root=dest_root, quality=quality, audio=audio, any_url=any_url, on_status=on_status)


async def download_media(url: str, *, dest_root: Path | str, quality: str = "auto", audio: str | None = None,
                         any_url: bool = False, photos: bool = False,
                         on_status: Callable[[dict], None] | None = None) -> MediaResult:
    """``media.download_media`` through the link's order. ``by`` names the entry that did it (or failed last). A
    helper adds one stage, ``transfer``: the file on its way from there. ``photos``: a post without a video may
    bring its photos instead (never for an mp3); who asks for sound only leaves it out."""
    if not any_url and media.detect_platform(url) is None:
        return await media.download_media(url, dest_root=dest_root)       # says which links it takes

    async def attempt(tool: str, place: str) -> tuple[MediaResult, str | None]:
        if place == HERE:
            r = await run(tool, url, dest_root=dest_root, quality=quality, audio=audio, any_url=any_url, on_status=on_status)
        else:
            try:
                r = await _fetch(place, url, tool=tool, dest_root=dest_root, quality=quality, audio=audio, on_status=on_status)
            except (RuntimeError, OSError) as e:
                r = MediaResult(ok=False, url=url, platform=media.detect_platform(url) or OTHER, error=_why(e))
        return r.model_copy(update={"by": f"{tool}@{place}"}), None if r.ok else r.error or "no reason given"

    try:
        r, error = await _ask(url, attempt, photos=photos and not audio)
    except Refused as e:
        return MediaResult(ok=False, url=url, platform=OTHER, error=str(e))
    return r if error is None else r.model_copy(update={"error": error})


async def probe_url(url: str, *, timeout_s: int = 90) -> dict[str, Any]:
    """``media.probe_url`` through the link's order. ``offer`` in the answer: these are photos, and how many."""
    async def attempt(tool: str, place: str) -> tuple[dict | None, str | None]:
        try:
            if place == HERE:
                return await TOOLS[tool].probe_url(url, timeout_s=timeout_s), None
            said = await _json(place, "/probe", {"url": url, "tool": tool}, total=timeout_s + 10)
        except RuntimeError as e:
            return None, str(e) or "no reason given"
        if not isinstance(info := said.get("probe"), dict):
            return None, said.get("error") or "no reason given"
        info["sizes"] = {int(h): n for h, n in (info.get("sizes") or {}).items()}         # JSON made its keys text
        return info, None

    info, error = await _ask(url, attempt, photos=True)
    if error is not None:
        raise RuntimeError(error)
    return info


def youtube_video_transcript(url: str, **kw: Any) -> tools.YouTubeTranscriptResult:
    """``tools.youtube_video_transcript`` through the link's order. Blocking like that one: call it in a thread."""
    async def attempt(_tool: str, place: str) -> tuple[tools.YouTubeTranscriptResult, str | None]:
        if place == HERE:
            r = tools.youtube_video_transcript(url, **kw)
        else:
            try:
                r = await _captions(place, url, **kw)
            except (RuntimeError, OSError) as e:
                r = tools.YouTubeTranscriptResult(ok=False, url=url, error=_why(e))
        return r, None if r.ok else r.error or "no reason given"

    try:
        r, error = asyncio.run(_ask(url, attempt))
    except Refused as e:
        return tools.YouTubeTranscriptResult(ok=False, url=url, error=str(e))
    return r if error in (None, r.error) else r.model_copy(update={"error": error})


# ---------------------------------------------------------------------------
# asking a helper
# ---------------------------------------------------------------------------

def _why(e: Exception) -> str:
    """``_call`` turns everything that goes wrong over there into a RuntimeError; an OSError is this machine's disk."""
    return str(e) if isinstance(e, RuntimeError) else f"{_UNSAVED}: {e}"


def _as[M: BaseModel](model: type[M], said: Any) -> M:
    try:
        return model.model_validate(said)
    except ValueError as e:
        raise RuntimeError(f"its helper answered with something else ({str(e).splitlines()[0]})") from e


@asynccontextmanager
async def _call(place: str, path: str, body: dict | None, *, total: float | None = None):
    """The helper's answer, open. RuntimeError with the reason when the helper cannot be had or breaks off. Leaving
    early hangs up, which stops the work there."""
    timeout = aiohttp.ClientTimeout(total=total, sock_connect=CONNECT_S, sock_read=None if total else SILENCE_S)
    try:
        async with (aiohttp.ClientSession(timeout=timeout) as session,
                    session.request("GET" if body is None else "POST", helpers()[place] + path, json=body) as r):
            if r.status != 200:
                raise RuntimeError(f"its helper answered {r.status}: {(await r.text())[:200]}")
            yield r
    except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError) as e:
        raise RuntimeError("cannot be reached. Is that machine on, and its helper running?") from e
    except (aiohttp.ClientError, TimeoutError) as e:
        raise RuntimeError(f"stopped answering ({type(e).__name__})") from e


async def _json(place: str, path: str, body: dict | None, *, total: float) -> dict[str, Any]:
    async with _call(place, path, body, total=total) as r:
        try:
            said = await r.json()
        except (ValueError, aiohttp.ContentTypeError):
            said = None
    if not isinstance(said, dict):
        raise RuntimeError("another program answers at that address, not Argus's helper")
    return said


class _State(BaseModel):
    tools: dict[str, str | None]


async def _captions(place: str, url: str, *, langs: str = "en.*", timeout: int = 90, format: str = "txt",
                    out_dir: Path | str | None = None) -> tools.YouTubeTranscriptResult:
    said = await _json(place, "/captions", {"url": url, "langs": langs, "format": format}, total=timeout + 15)
    r = _as(tools.YouTubeTranscriptResult, said)
    if not r.ok:
        return r
    kept = None
    if out_dir is not None:
        kept = Path(out_dir) / _plain(r.suggested_filename)
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(r.transcript_text, encoding="utf-8")
    return r.model_copy(update={"transcript_bytes": r.transcript_text.encode("utf-8"),
                                "transcript_path": str(kept) if kept else None})


class _File(BaseModel):
    field: Literal["path", "more", "info_json_path", "thumb_path"]      # of the MediaResult
    name: str
    size: NonNegativeInt


async def _fetch(place: str, url: str, *, tool: str, dest_root: Path | str, quality: str, audio: str | None,
                 on_status: Callable[[dict], None] | None) -> MediaResult:
    """One download by a helper. Its answer: JSON lines with the downloader's stages as they come, one with the
    result and its files' names and sizes, then the files themselves, one after the other."""
    t0 = time.monotonic()

    def tell(status: dict) -> None:
        if on_status is None:
            return
        try:
            on_status(status)
        except Exception:
            logger.exception("on_status callback failed")

    async with _call(place, "/fetch", {"url": url, "tool": tool, "quality": quality, "audio": audio}) as r:
        said: dict[str, Any] = {}
        async for line in r.content:
            try:
                said = json.loads(line)
            except ValueError as e:
                raise RuntimeError(f"its helper answered with something else ({e})") from e
            if "result" in said:
                break
            if "status" in said:
                tell(said["status"])
        else:
            raise RuntimeError("stopped answering before the end")
        result = _as(MediaResult, said["result"])
        if not result.ok:
            return result
        folder = Path(dest_root) / (media.detect_platform(url) or OTHER)
        paths = await _receive(r.content, [_as(_File, f) for f in said.get("files") or []], folder, place, tell)
        return result.model_copy(update={**paths, "elapsed_s": time.monotonic() - t0})


def _plain(name: str) -> str:
    """A name out of another machine's answer, as a name for a file: no folder in it, nothing hidden."""
    if not name or name.startswith(".") or re.search(r'[\\/:*?"<>|\x00-\x1f]', name):
        raise RuntimeError(f"its helper sent a file with a strange name ({name[:60]!r})")
    return name


async def _receive(content: aiohttp.StreamReader, files: list[_File], folder: Path, place: str,
                   tell: Callable[[dict], None]) -> dict[str, str | list[str]]:
    """The files as they come in, under their names only once all of them are complete: ``{result field: path}``."""
    # ponytail: a transfer that breaks starts over; resume when long videos over a weak line make that hurt.
    total, done, since = sum(f.size for f in files), 0, time.monotonic()
    mine = uuid.uuid4().hex[:8]                  # the same video may be on its way twice, in two qualities
    coming = [(f, folder / f"{_plain(f.name)}.from-{place}-{mine}") for f in files]
    folder.mkdir(parents=True, exist_ok=True)
    try:
        for f, part in coming:
            left = f.size
            with part.open("wb") as out:
                while left:
                    chunk = await content.read(min(left, 1 << 18))
                    if not chunk:
                        raise RuntimeError("the connection broke while the file was on its way")
                    out.write(chunk)
                    left, done = left - len(chunk), done + len(chunk)
                    eta = int((time.monotonic() - since) * (total - done) / done)
                    tell({"stage": "transfer", "pct": 100 * done / total, "eta": f"{eta // 60:02d}:{eta % 60:02d}",
                          "done_bytes": done, "total_bytes": total})
        for f, part in coming:
            part.replace(folder / f.name)
    except BaseException:
        for _, part in coming:
            part.unlink(missing_ok=True)
        raise
    return {**{f.field: str(folder / f.name) for f in files}, "more": [str(folder / f.name) for f in files if f.field == "more"]}

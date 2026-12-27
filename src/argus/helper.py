"""A helper: fetches links for a bot that runs elsewhere, over this machine's own line.

    python -m argus.helper --listen 100.64.0.2:8791 --allow 100.64.0.9

``--listen`` is this machine's address in a private network (Tailscale, WireGuard, a LAN), ``--allow`` the
bot's. The bot names this one in its ``ARGUS_HELPERS`` (see ``argus.places``, the asking side). The helper
answers nobody else, takes links of the sites in ``places.SITES`` only, and keeps nothing: a file goes to a
temporary folder, from there to the bot, and is gone. When the bot hangs up, the download stops.

It needs yt-dlp with a JavaScript runtime, ffmpeg, aiohttp, httpx and pydantic, for photos gallery-dl too, none
of the bot's settings and no key.
"""
from __future__ import annotations

import argparse
import asyncio
import errno
import ipaddress
import json
import logging
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from aiohttp import web
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from . import media, places, tools

logger = logging.getLogger("argus.helper")

HEARTBEAT_S = 0.5            # how often the bot hears something while a download runs
RETRY_S = 15                 # at log-in the private network can come up after the helper
_PREFIX = "argus-helper-"
_FILES = ("path", "info_json_path", "thumb_path")


class _Asked(BaseModel):
    """What the bot may ask: a link of a known site, a tool that site has here, and values the downloader knows."""
    url: str
    tool: Literal[*places.TOOLS] = "yt-dlp"
    quality: str = "auto"
    audio: Literal[*media.MP3_QUALITIES] | None = None
    langs: str = Field("en.*", pattern=r"^[\w.,*-]+$")
    format: Literal["txt", "srt"] = "txt"

    @field_validator("url")
    @classmethod
    def _known_site(cls, v: str) -> str:
        if urlsplit(v).scheme not in ("http", "https") or places.site_of(v) == places.OTHER:
            raise ValueError("not a link of a site this helper takes")
        return v

    @field_validator("quality")
    @classmethod
    def _known_quality(cls, v: str) -> str:
        media.quality_format(v, ffmpeg_available=True)
        return v

    @model_validator(mode="after")
    def _tool_of_the_site(self) -> _Asked:
        site = places.SITES[places.site_of(self.url)]
        if f"{self.tool}@helper" not in site.order:
            raise ValueError(f"a helper does not use {self.tool} for {site.name}")
        return self


def _bad(message: str) -> web.HTTPBadRequest:
    return web.HTTPBadRequest(text=json.dumps({"error": message}), content_type="application/json")


async def _asked(request: web.Request) -> _Asked:
    try:
        return _Asked.model_validate_json(await request.read())
    except ValidationError as e:
        raise _bad("; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())) from e


def _folder() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(prefix=_PREFIX, ignore_cleanup_errors=True)


async def _state(_request: web.Request) -> web.Response:
    return web.json_response({"tools": places.tool_versions()})


async def _probe(request: web.Request) -> web.Response:
    asked = await _asked(request)
    try:
        return web.json_response({"probe": await places.TOOLS[asked.tool].probe_url(asked.url)})
    except RuntimeError as e:
        return web.json_response({"error": str(e) or "no reason given"})


async def _captions(request: web.Request) -> web.Response:
    asked = await _asked(request)
    if places.site_of(asked.url) != "youtube":
        raise _bad("captions are read from YouTube only")
    with _folder() as tmp:
        work = asyncio.create_task(asyncio.to_thread(tools.youtube_video_transcript, asked.url, langs=asked.langs,
                                                     timeout=90, format=asked.format, out_dir=tmp))
        try:
            r = await asyncio.shield(work)
        finally:                                 # the bot hung up: a thread cannot be stopped, so its folder waits for it
            await asyncio.wait({work})
    return web.json_response(r.model_dump(exclude={"transcript_bytes", "transcript_path"}))


async def _fetch(request: web.Request) -> web.StreamResponse:
    """A download: JSON lines while it runs, one with the result and its files, then the files' bytes."""
    asked = await _asked(request)
    out = web.StreamResponse()
    out.content_type = "application/octet-stream"
    await out.prepare(request)

    async def say(*lines: dict[str, Any]) -> None:
        await out.write(b"".join(json.dumps(x).encode() + b"\n" for x in lines))

    with _folder() as tmp:
        news: list[dict] = []
        work = asyncio.create_task(places.run(asked.tool, asked.url, dest_root=tmp, quality=asked.quality, audio=asked.audio,
                                              any_url=True, on_status=news.append))
        try:
            while not work.done():
                await asyncio.wait({work}, timeout=HEARTBEAT_S)
                now, news[:] = news[:], []
                await say(*({"status": s} for s in now), *([] if now else [{}]))        # {}: still at it
            r = work.result()
        finally:                                 # the bot hung up: the downloader ends before its folder goes
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
        files = [*((field, Path(p)) for field in _FILES if (p := getattr(r, field))), *(("more", Path(p)) for p in r.more)]
        await say({"result": r.model_dump(exclude={*_FILES, "more"}),
                   "files": [{"field": field, "name": p.name, "size": p.stat().st_size} for field, p in files]})
        for _, p in files:
            with p.open("rb") as f:
                while chunk := f.read(1 << 18):
                    await out.write(chunk)
    await out.write_eof()
    return out


def build_app(allow: set[str]) -> web.Application:
    @web.middleware
    async def named_only(request: web.Request, handler):
        if request.remote not in allow:
            logger.warning("refused %s: --allow does not name it", request.remote)
            raise web.HTTPForbidden(text="this helper does not answer your address")
        return await handler(request)

    app = web.Application(middlewares=[named_only])
    app.add_routes([web.get("/", _state), web.post("/probe", _probe), web.post("/captions", _captions),
                    web.post("/fetch", _fetch)])
    return app


async def start(host: str, port: int, allow: set[str]) -> web.AppRunner:
    # handler_cancellation: without it a download would go on after the bot has hung up
    runner = web.AppRunner(build_app(allow), handler_cancellation=True, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, host, port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner


async def start_when_ready(host: str, port: int, allow: set[str]) -> web.AppRunner:
    """``start``, waiting as long as this machine does not have the address yet."""
    while True:
        try:
            return await start(host, port, allow)
        except OSError as e:
            if e.errno not in (None, errno.EADDRNOTAVAIL):       # None: asyncio's own "could not bind on any address"
                raise
            logger.info("%s is not there yet (%s); trying again in %s s", host, e, RETRY_S)
            await asyncio.sleep(RETRY_S)


def _listen(value: str) -> tuple[str, int]:
    m = re.fullmatch(r"\[?([0-9a-fA-F.:]+?)\]?:(\d{1,5})", value)
    try:
        ip = ipaddress.ip_address(m[1] if m else "")
    except ValueError:
        ip = None
    if ip is None or ip.is_unspecified or not 0 < int(m[2]) < 65536:
        raise argparse.ArgumentTypeError(f"{value!r} is not ADDRESS:PORT with one address of this machine")
    return str(ip), int(m[2])


def _address(value: str) -> str:
    try:
        return str(ipaddress.ip_address(value))
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="argus.helper", description="Fetches links for an Argus bot on another machine.")
    p.add_argument("--listen", type=_listen, required=True, metavar="ADDRESS:PORT",
                   help="this machine's address in the private network, and a free port")
    p.add_argument("--allow", type=_address, required=True, nargs="+", metavar="ADDRESS",
                   help="the bot's address there; nobody else is answered")
    return p.parse_args(argv)


async def _serve(a: argparse.Namespace) -> None:
    runner = await start_when_ready(*a.listen, set(a.allow))
    for left in Path(tempfile.gettempdir()).glob(_PREFIX + "*"):         # of a helper that was killed at work
        shutil.rmtree(left, ignore_errors=True)
    logger.info("listening on %s:%s for %s (%s)", *a.listen, ", ".join(a.allow), places.tool_versions())
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


def main(argv: list[str] | None = None) -> None:
    a = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if media.resolve_ffmpeg() is None:
        sys.exit("ffmpeg is missing, so videos would come in poor quality: install imageio-ffmpeg, or set ARGUS_FFMPEG")
    # Without yt-dlp's reader for any web page, which follows a link into this machine's own network as well.
    media._YTDLP_PREFIX = [*media._YTDLP_PREFIX, "--ies", "default,-generic"]
    try:
        asyncio.run(_serve(a))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

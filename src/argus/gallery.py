"""The photos of a post: gallery-dl, the second download tool (``places`` says which link goes to it, and when).

yt-dlp reads videos only. gallery-dl brings the photos of a post, and its videos if it has any. It runs as a
program of its own, like yt-dlp, and gets only links that name one post: behind any other (a profile, a board)
it would fetch everything there is.
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from . import media
from .media import IMAGE_EXTS, MediaResult

_PREFIX = [sys.executable, "-m", "gallery_dl"]       # tests put a stub script here
MOST = 30                                            # files of one post
_ARGS = ("--config-ignore", "--no-input", "--retries", "2", "--http-timeout", "30", "--range", f"1-{MOST}")
_VIDEO_EXTS = (".mp4", ".webm", ".mov", ".m4v")

_POST = re.compile(
    r"https?://(?:"
    r"(?:(?:www|mobile)\.)?(?:x|twitter)\.com/(?:i/web|[^/?#]+)/status/\d+"
    r"|bsky\.app/profile/[^/?#]+/post/[^/?#]+"
    r"|(?:www\.)?tumblr\.com/(?:blog/view/)?[\w-]+/\d+"
    r"|[\w-]+\.tumblr\.com/post/\d+"
    r"|(?:[\w-]+\.)?pinterest\.com/pin/[^/?#]+"
    r"|pin\.it/[^/?#]+"
    r"|(?:[\w-]+\.)?facebook\.com/(?:photo(?:\.php)?/?\?(?:[^&#]+&)*fbid=\d+|[^/?#]+/posts/[^?#]+)"
    r")", re.I)
_NOT_ONE = "gallery-dl is asked for one post, and this link does not name one"
_WHOLE = "this link leads to a whole board or album, not to one post"
_NOTHING = "no photos in this post"


def takes(url: str) -> bool:
    return bool(_POST.match(url))


def counted(names: list[str]) -> str:
    """What a post holds, by its files' names: "1 video, 2 photos"."""
    photos = sum(Path(n).suffix.lower() in IMAGE_EXTS for n in names)
    return ", ".join(f"{n} {what}{'s' * (n > 1)}" for n, what in ((len(names) - photos, "video"), (photos, "photo")) if n)


def _kept(name: str) -> bool:
    return Path(name).suffix.lower() in (*IMAGE_EXTS, *_VIDEO_EXTS)


def _one_post(post: dict[str, Any]) -> bool:
    """Where the link led, in gallery-dl's words: a short link can end at a board, a Facebook post at a whole album."""
    kind = post.get("subcategory")
    return kind in ("tweet", "post", "pin", "photo") or (kind == "set" and str(post.get("set_id") or "pcb.").startswith("pcb."))


def _about(post: dict[str, Any], url: str) -> dict[str, str]:
    """The post under the names yt-dlp's info.json has. Each site calls them differently."""
    def first(*names: str) -> str:
        for name in names:
            value: Any = post
            for key in name.split("."):
                value = value.get(key) if isinstance(value, dict) else None
            if isinstance(value, (str, int)) and (text := str(value).strip()):
                return text
        return ""

    who = first("author.nick", "author.displayName", "author.handle", "author.name", "pinner.full_name", "blog_name", "username")
    text = first("content", "text", "summary", "post_text", "caption", "title", "grid_title", "description", "seo_title")
    when = first("date", "created_at")
    try:
        day = (parsedate_to_datetime if "," in when else datetime.fromisoformat)(when).strftime("%Y%m%d")
    except ValueError:
        day = ""
    line = re.sub(r"\s*https?://\S+", "", text.partition("\n")[0]).strip()
    return {"id": first("tweet_id", "post_id", "id"), "title": " - ".join(filter(None, (who, line)))[:200],
            "description": text, "uploader": who, "upload_date": day, "webpage_url": url,
            "extractor": f"gallery-dl:{first('category')}"}


def _error(stderr: str) -> str:
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    said = next((ln for ln in lines if "][error] " in ln), lines[-1] if lines else "gallery-dl gave no reason")
    return said.partition("][error] ")[2] or said


async def download_media(url: str, *, dest_root: Path | str, on_status: Callable[[dict], None] | None = None) -> MediaResult:
    """Every photo and video of one post into ``dest_root/<platform>/``: ``path`` the first, ``more`` the others,
    videos before photos. ``size_bytes`` counts them all. Stages: queued, photos. A cancel stops it and leaves nothing."""
    t0 = time.monotonic()
    platform = media.detect_platform(url) or "other"

    def failed(why: str) -> MediaResult:
        return MediaResult(ok=False, url=url, platform=platform, error=why, elapsed_s=time.monotonic() - t0)

    def tell(stage: str) -> None:
        if on_status is not None:
            on_status({"stage": stage, "pct": None, "eta": None, "done_bytes": None, "total_bytes": None})

    if not takes(url):
        return failed(_NOT_ONE)
    folder = Path(dest_root) / platform
    folder.mkdir(parents=True, exist_ok=True)
    names: list[str] = []                        # as gallery-dl prints them: in the post's order
    with tempfile.TemporaryDirectory(prefix=".gallery-", dir=folder, ignore_cleanup_errors=True) as tmp:
        if media._download_sem.locked():
            tell("queued")
        async with media._download_sem:
            tell("photos")
            code, stderr = await media._run_streaming(
                [*_PREFIX, *_ARGS, "--write-metadata", "-D", tmp, url], timeout_s=media.DEFAULT_TIMEOUT_S,
                stall_s=media.DEFAULT_TIMEOUT_S,       # it prints only finished files, and gives up a dead connection itself
                on_line=lambda line: names.append(Path(line).name))
        if code or "][error] " in stderr:        # it passes over a photo it cannot get, and still ends with 0
            return failed(("" if code else "the post is not complete: ") + _error(stderr))
        files = [p for n in dict.fromkeys(names) if _kept(n) and (p := Path(tmp, n)).is_file()]
        if not files:
            return failed(_NOTHING)
        files.sort(key=lambda p: p.suffix.lower() in IMAGE_EXTS)
        info = files[0].with_name(files[0].name + ".json")     # the file's own record: only there has a Facebook photo its number
        try:
            post = json.loads(info.read_text(encoding="utf-8"))
            if not _one_post(post):
                return failed(_WHOLE)
            about = _about(post, url)
            if not about["id"]:
                raise ValueError("the post has no number, so the next one could overwrite them")
            info.write_text(json.dumps(about, ensure_ascii=False, indent=1), encoding="utf-8")
            stem = "_".join(filter(None, (re.sub(r"[^A-Za-z0-9]+", "_", about[k])[:60].strip("_") for k in ("upload_date", "id", "title"))))
            path, *more = [p.replace(folder / f"{stem}_{i}{p.suffix.lower()}") for i, p in enumerate(files, 1)]
            info = info.replace(path.with_suffix(".info.json"))
        except (OSError, ValueError) as e:
            return failed(f"gallery-dl's files could not be kept: {e}")
    return MediaResult(ok=True, url=url, platform=platform, path=str(path), more=[str(p) for p in more], info_json_path=str(info),
                       title=about["title"], media_id=about["id"], size_bytes=sum(p.stat().st_size for p in (path, *more)),
                       elapsed_s=time.monotonic() - t0)


async def probe_url(url: str, *, timeout_s: int = 90) -> dict[str, Any]:
    """What a post holds, without downloading, in the shape of ``media.probe_url`` plus ``offer`` ("3 photos").
    RuntimeError with the reason when it cannot be read or holds neither photos nor videos."""
    if not takes(url):
        raise RuntimeError(_NOT_ONE)
    _, out, stderr = await media._output([*_PREFIX, *_ARGS, "-J", url], timeout_s=timeout_s)
    try:
        said = json.loads(out)
    except ValueError:
        raise RuntimeError(_error(stderr)) from None
    for kind, *_, about in said:
        if kind == -1:
            raise RuntimeError(f"{about.get('error')}: {about.get('message')}")
    files = [about for kind, *_, about in said if kind == 3]
    names = [n for f in files if _kept(n := f"file.{f.get('extension')}")]
    if not names:
        raise RuntimeError(_NOTHING)
    if not _one_post(files[0]):
        raise RuntimeError(_WHOLE)
    about = _about(files[0], url)
    return {"url": url, "platform": media.detect_platform(url) or "other", "title": about["title"], "uploader": about["uploader"],
            "duration_s": None, "heights": [], "audio_kbps": None, "description": about["description"][:600], "id": about["id"],
            "thumbnail": None, "sizes": {}, "audio_bytes": None,
            "offer": counted(names) + (", the most Argus takes" if len(files) == MOST else "")}

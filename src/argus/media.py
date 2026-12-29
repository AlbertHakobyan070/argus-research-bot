"""Argus media engine — download real platform media into the DS vault.

Phase 2 of the v2 rebuild. yt-dlp is a direct dependency of the argus
venv and is invoked as an *async* subprocess (``sys.executable -m
yt_dlp``) so downloads run in the background while the bot keeps
serving; progress is streamed via ``--progress-template`` lines.

Platforms: YouTube (watch/shorts/youtu.be), X/Twitter (status links),
Reddit (post / v.redd.it links), Instagram (reel/p links — usually
needs cookies; without them failures are surfaced honestly).

ffmpeg: resolved from ARGUS_FFMPEG → the imageio-ffmpeg bundled binary
→ PATH. Without ffmpeg yt-dlp cannot merge separate video+audio
streams, so quality falls back to single-file formats.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable, Literal

import httpx
from pydantic import BaseModel

logger = logging.getLogger("argus.media")

Platform = Literal["youtube", "x", "reddit", "instagram"]

# Command prefix for the downloader subprocess. Tests swap this for a
# stub script; production uses the venv's own yt-dlp module.
_YTDLP_PREFIX: list[str] = [sys.executable, "-m", "yt_dlp"]

# Absolute ceiling for one download. A 72-minute X/Twitter HLS video is
# a legitimate ~20-minute download, so the old blanket 900s killed real
# work mid-stream (observed: a 4335s tweet died at fragment 871 of ~867,
# leaving a 129 MB .part orphan). The *stall* timeout below is what
# actually catches dead downloads; this cap is just a backstop.
DEFAULT_TIMEOUT_S = int(os.environ.get("ARGUS_MEDIA_TIMEOUT", "5400"))

# Kill a download that has produced no output at all for this long. This
# is the honest liveness signal — bytes are still arriving or they are
# not, regardless of how big the video is.
STALL_TIMEOUT_S = int(os.environ.get("ARGUS_MEDIA_STALL_TIMEOUT", "300"))

# yt-dlp downloads m3u8/DASH fragments serially by default, which is why
# HLS-only platforms (X in particular) crawled. Measured on a real
# 2-hour X video: 30.1 MB in 45s serial vs 135.9 MB with -N 8 — 4.5x.
_FRAGMENT_CONCURRENCY = int(os.environ.get("ARGUS_MEDIA_FRAGMENTS", "8"))

_CONCURRENCY = int(os.environ.get("ARGUS_MEDIA_CONCURRENCY", "2"))
_download_sem = asyncio.Semaphore(_CONCURRENCY)

# pct | eta | downloaded bytes | total bytes (the estimate when the total is
# unknown, e.g. HLS); yt-dlp prints NA for a missing value.
_PROGRESS_TEMPLATE = ("ARGUSP|%(progress._percent_str)s|%(progress._eta_str)s|%(progress.downloaded_bytes)s"
                      "|%(progress.total_bytes,progress.total_bytes_estimate)s")
_PROGRESS_RE = re.compile(r"^ARGUSP\|\s*([\d.]+)%\|\s*([^\s|]+)")

# The yt-dlp lines that mark a download's stage (see download_media's on_status).
_FORMATS_RE = re.compile(r"^\[info\] .+: Downloading \d+ format\(s\): (.+)$")
_DEST_RE = re.compile(r"^\[download\] Destination: (.+)$")
_DONE_RE = re.compile(r"^\[download\] (.+) has already been downloaded$")
# The files this run's post-processors are about to write (yt-dlp prints these
# only right before its own ffmpeg starts): the mp3 itself, a merge / fixup target.
_EXTRACT_RE = re.compile(r"^\[ExtractAudio\] Destination: (.+)$")
_MERGER_RE = re.compile(r'^\[Merger\] Merging formats into "(.+)"$')
_FIXUP_RE = re.compile(r'^\[Fixup\w*\] .+ of "(.+)"$')
# ponytail: post-processor tags are CamelCase ([Merger], [MoveFiles]) while the
# downloaders' are lower case ([download], [hlsnative]); a new lower-case PP would read as no stage.
_PP_RE = re.compile(r"^\[([A-Z]\w*)\]")

# How often the liveness watchdog checks for a stalled download.
_WATCHDOG_TICK_S = 5.0

VALID_QUALITIES = ("auto", "min", "max")  # or a numeric pixel height


# ---------------------------------------------------------------------------
# URL routing
# ---------------------------------------------------------------------------

_PLATFORM_PATTERNS: list[tuple[Platform, re.Pattern]] = [
    ("youtube", re.compile(
        r"https?://(?:[\w-]+\.)?(?:youtube\.com/(?:watch\?|shorts/)|youtu\.be/)",
        re.I)),
    ("x", re.compile(
        r"https?://(?:[\w-]+\.)?(?:x|twitter)\.com/[^/\s]+/status/\d+", re.I)),
    ("reddit", re.compile(
        r"https?://(?:(?:[\w-]+\.)?reddit\.com/r/[^/\s]+/comments/"
        r"|redd\.it/|v\.redd\.it/)", re.I)),
    ("instagram", re.compile(
        r"https?://(?:[\w-]+\.)?instagram\.com/(?:reels?|p)/", re.I)),
]

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def detect_platform(url: str) -> Platform | None:
    """Map a URL onto a supported platform, or None."""
    for platform, pat in _PLATFORM_PATTERNS:
        if pat.search(url or ""):
            return platform
    return None


def extract_urls(text: str) -> list[str]:
    """Pull http(s) URLs out of free text — deduped, order-preserving,
    trailing punctuation stripped."""
    seen: set[str] = set()
    out: list[str] = []
    for m in _URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(".,;:!?")
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


# ---------------------------------------------------------------------------
# ffmpeg + quality
# ---------------------------------------------------------------------------


def resolve_ffmpeg() -> str | None:
    """ARGUS_FFMPEG env → imageio-ffmpeg bundled binary → PATH → None."""
    env = os.environ.get("ARGUS_FFMPEG")
    if env:
        # ~ so a macOS/Linux .env can say ARGUS_FFMPEG=~/bin/ffmpeg.
        expanded = Path(env).expanduser()
        if expanded.exists():
            return str(expanded)
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    return shutil.which("ffmpeg")


def _dimension_cap(short_side: int) -> str:
    """A resolution ceiling that is correct for BOTH orientations.

    yt-dlp's ``height`` filter silently assumes landscape. Capping
    height at 1080 rejects an ordinary 1080p *vertical* video (1080 wide
    by 1922 tall) and downgrades it to 480p-class — and vertical is most
    of what gets fetched from Reels, Shorts and X. Verified live on a
    1080x1222 tweet: ``height<=1080`` picked 720x814.

    "1080p" independent of orientation means the SHORT side is 1080,
    i.e. ``min(width, height)``. yt-dlp exposes that as ``res`` in -S
    sorting but offers no ``res`` format *filter*, so the ceiling here
    bounds both dimensions at 2x the short side — a hard cap admitting
    any aspect ratio up to 2:1 — and :func:`quality_sort` then picks the
    right rung inside it.
    """
    long_side = short_side * 2
    return f"[width<={long_side}][height<={long_side}]"


def quality_format(quality: str, *, ffmpeg_available: bool) -> str:
    """Map the /quality setting onto a yt-dlp format string.

    ``auto`` caps at 1080p; ``min``/``max`` are the extremes; a bare
    number is a pixel cap on the short side. Without ffmpeg, merged
    (video+audio) formats are impossible, so single-file variants are
    used. Pair with :func:`quality_sort` for the ``-S`` argument.
    """
    q = (quality or "auto").strip().lower()
    if q == "max":
        return "bv*+ba/b" if ffmpeg_available else "b[ext=mp4]/b"
    if q == "min":
        return "wv*+wa/w" if ffmpeg_available else "w[ext=mp4]/w"
    if q == "auto":
        short = 1080
    elif q.isdigit():
        short = int(q)
    else:
        raise ValueError(
            f"quality must be auto|min|max|<pixel height>, got {quality!r}")
    cap = _dimension_cap(short)
    if ffmpeg_available:
        # mp4/m4a first so the merge lands in a container Telegram plays
        # inline rather than a .webm it shows as a file attachment.
        return (f"bv*{cap}[ext=mp4]+ba[ext=m4a]/bv*{cap}+ba/b{cap}/b")
    return f"b{cap}[ext=mp4]/b{cap}/b"


def quality_sort(quality: str) -> str | None:
    """The ``-S`` argument pairing with :func:`quality_format`, or None.

    ``res`` is yt-dlp's min(width, height), so ``res:1080`` means "1080p"
    for portrait and landscape alike. ``min``/``max`` already express an
    extreme and need no sort.
    """
    q = (quality or "auto").strip().lower()
    if q == "auto":
        return "res:1080"
    if q.isdigit():
        return f"res:{int(q)}"
    return None


def parse_progress_line(line: str) -> tuple[float, str] | None:
    m = _PROGRESS_RE.match((line or "").strip())
    if not m:
        return None
    try:
        return float(m.group(1)), m.group(2)
    except ValueError:
        return None


def _num(s: str) -> float | None:
    try:
        return float(s)
    except ValueError:
        return None


def parse_progress_fields(line: str) -> dict[str, Any] | None:
    """Every field of an ``ARGUSP`` progress line as ``{"pct", "eta",
    "done_bytes", "total_bytes"}``, each None where yt-dlp had no value
    (NA, N/A, Unknown, or a two-field line without byte counts); None for
    any other line."""
    s = (line or "").strip()
    if not s.startswith("ARGUSP|"):
        return None
    pct, eta, done, total = ([p.strip() for p in s.split("|")[1:]] + [""] * 4)[:4]
    done_n, total_n = _num(done), _num(total)
    return {"pct": _num(pct.rstrip("%")), "eta": None if eta in ("", "NA", "Unknown") else eta,
            "done_bytes": None if done_n is None else int(done_n),
            "total_bytes": None if total_n is None else int(total_n)}


# ---------------------------------------------------------------------------
# download
# ---------------------------------------------------------------------------


# Raw yt-dlp stderr is accurate but not actionable — "No video could be
# found in this tweet" doesn't tell you the fix is browser cookies. Each
# entry is (needle, hint); the first match wins.
_ERROR_HINTS: list[tuple[str, str]] = [
    ("no video could be found",
     "The post has no playable video, or it's protected/deleted. If you "
     "can see the video while logged in, give Argus your browser cookies: "
     "set ARGUS_YTDLP_COOKIES_BROWSER=chrome (or firefox/edge/safari)."),
    ("nsfw", "Age-restricted post — needs logged-in cookies. Set "
             "ARGUS_YTDLP_COOKIES_BROWSER=chrome (or firefox/edge/safari)."),
    ("sign in to confirm your age",
     "Age-restricted video — set ARGUS_YTDLP_COOKIES_BROWSER=chrome "
     "(or firefox/edge/safari) so yt-dlp can use your login."),
    ("sign in to confirm you're not a bot",
     "The site does not trust this machine's address, as it often does "
     "with servers. A helper on a home connection can fetch the link "
     "(ARGUS_HELPERS, see docs/help.md), or retry later."),
    ("login required", "Login-walled post — set "
                       "ARGUS_YTDLP_COOKIES_BROWSER=chrome (or firefox/"
                       "edge/safari)."),
    ("private video", "This video is private — only a logged-in account "
                      "with access can fetch it (ARGUS_YTDLP_COOKIES_BROWSER)."),
    ("video unavailable", "The platform says this video is unavailable — "
                          "it may be deleted or region-blocked."),
    ("restricted video", "Region- or age-restricted — try cookies via "
                         "ARGUS_YTDLP_COOKIES_BROWSER."),
    ("requested format is not available",
     "No stream matched the current /quality setting. Try /quality auto."),
    ("unable to download webpage", "Network problem reaching the platform "
                                   "(DNS/proxy/offline?)."),
    ("unable to extract",
     "The platform changed its page layout and this yt-dlp can't parse it. "
     "Update the downloader: uv pip install -U --pre yt-dlp"),
    ("unsupported url",
     "yt-dlp has no extractor for this link. Update it "
     "(uv pip install -U --pre yt-dlp) or check the URL."),
    ("stalled —", "The download made no progress for several minutes — "
                  "usually a dropped connection. Re-send the link; yt-dlp "
                  "resumes from the partial file."),
    ("ceiling", "The download exceeded its time ceiling. Re-send the link "
                "to resume, or raise ARGUS_MEDIA_TIMEOUT."),
]


def explain_error(stderr: str) -> str:
    """Append an actionable hint to a raw downloader error, when we
    recognise it. The original stderr is always preserved."""
    low = (stderr or "").lower().replace("\u2019", "'")          # YouTube writes "you’re"
    for needle, hint in _ERROR_HINTS:
        if needle in low:
            return f"{stderr.strip()}\n\n💡 {hint}"
    return (stderr or "").strip()


IMAGE_EXTS: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif")


class MediaResult(BaseModel):
    ok: bool
    url: str = ""
    platform: str = ""
    path: str = ""
    more: list[str] = []     # the further files of a post (its photos)
    info_json_path: str = ""
    thumb_path: str = ""
    title: str = ""
    media_id: str = ""
    size_bytes: int = 0
    duration_s: float | None = None
    error: str | None = None
    elapsed_s: float = 0.0
    by: str = ""             # tool@place, from places.download_media


# mp3 quality: "320" is mp3's ceiling (CBR), "v0" the best VBR (~245 kbit/s).
MP3_QUALITIES = ("320", "v0", "192", "128")


def _mp3_ytdlp(q: str) -> str:
    """``--audio-quality`` for an MP3_QUALITIES value."""
    if q not in MP3_QUALITIES:
        raise ValueError(f"mp3 quality must be one of {', '.join(MP3_QUALITIES)}, got {q!r}")
    return "0" if q == "v0" else f"{q}K"


def _mp3_ffmpeg(q: str) -> list[str]:
    if q not in MP3_QUALITIES:
        raise ValueError(f"mp3 quality must be one of {', '.join(MP3_QUALITIES)}, got {q!r}")
    return ["-q:a", "0"] if q == "v0" else ["-b:a", f"{q}k"]


def _build_argv(url: str, platform: str, dest_root: Path, fmt: str,
                marker: Path, ffmpeg: str | None,
                sort: str | None = None, audio: str | None = None) -> list[str]:
    argv = [
        url,
        "-P", str(dest_root / platform),
        # an audio download gets its own stem, so it never shares (or overwrites) the
        # video's .info.json and thumbnail
        "-o", f"%(upload_date>%Y%m%d|na)s_%(id)s_%(title).60B{'_audio' if audio else ''}.%(ext)s",
        "--restrict-filenames",
        "--no-playlist",
        "--write-info-json",
        "--no-write-comments",
        "--newline",
        "--progress-template", _PROGRESS_TEMPLATE,
        "--print-to-file", "after_move:filepath", str(marker),
        "-f", fmt,
        # Parallel fragment fetch — the single biggest win for HLS/DASH
        # (X, and YouTube's DASH formats). Serial fragments are what made
        # long videos time out.
        "--concurrent-fragments", str(_FRAGMENT_CONCURRENCY),
        # Survive the transient 5xx/reset that a single fragment hits on a
        # 900-fragment stream instead of failing the whole download.
        "--retries", "10",
        "--fragment-retries", "20",
        "--retry-sleep", "linear=1::5",
        # Don't let one wedged socket burn the whole stall budget.
        "--socket-timeout", "30",
    ]
    if sort:
        argv += ["-S", sort]
    if audio:
        argv += ["-x", "--audio-format", "mp3", "--audio-quality", _mp3_ytdlp(audio)]
    if ffmpeg:
        # A jpg thumbnail beside the file, for the console's library cards.
        argv += ["--ffmpeg-location", ffmpeg, "--write-thumbnail", "--convert-thumbnails", "jpg"]
    cookies_file = os.environ.get("ARGUS_YTDLP_COOKIES")
    cookies_browser = os.environ.get("ARGUS_YTDLP_COOKIES_BROWSER")
    if cookies_file:
        argv += ["--cookies", cookies_file]
    elif cookies_browser:
        argv += ["--cookies-from-browser", cookies_browser]
    return argv


def _kill_tree(pid: int) -> None:
    """Kill the downloader *and its children*.

    yt-dlp spawns ffmpeg to merge video+audio and to remux HLS. Killing
    only the parent leaves ffmpeg running, still writing into the vault
    minutes after we already reported failure to the user — which is how
    two fully-downloaded files (647 MB and 106 MB) ended up on disk with
    no library row and no Telegram delivery.
    """
    import subprocess

    if os.name == "nt":
        # No process groups; taskkill /T walks the child tree.
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True)
        return
    import signal
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


async def _run_streaming(cmd: list[str], *, timeout_s: int,
                         on_line: Callable[[str], None],
                         stall_s: int = STALL_TIMEOUT_S) -> tuple[int, str]:
    """Run cmd, streaming stdout lines to ``on_line``. Returns
    (returncode, stderr_tail).

    Liveness is judged by *silence*, not by total elapsed time: the
    download is killed after ``stall_s`` with no output, or at the
    ``timeout_s`` backstop. A blanket wall-clock limit cannot tell a
    healthy 70-minute download from a wedged one.

    Falls back to a thread-blocking run when the running loop can't spawn
    subprocesses (non-Proactor Windows loop) — progress lines are then
    delivered only at the end, and only ``timeout_s`` applies.
    """
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    spawn_kwargs: dict[str, Any] = {}
    if os.name != "nt":
        # Own process group so _kill_tree can killpg the ffmpeg child.
        spawn_kwargs["start_new_session"] = True
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=env, **spawn_kwargs)
    except NotImplementedError:
        logger.warning("event loop lacks subprocess support; running "
                       "downloader in a thread (no live progress)")
        import subprocess

        def _blocking() -> tuple[int, str]:
            p = subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace",
                               timeout=timeout_s, env=env)
            for line in (p.stdout or "").splitlines():
                on_line(line)
            return p.returncode, (p.stderr or "")[-2000:]

        return await asyncio.to_thread(_blocking)

    stderr_buf: list[bytes] = []
    started = time.monotonic()
    watch = {"last": started, "reason": ""}

    async def _pump_stdout():
        assert proc.stdout is not None
        async for raw in proc.stdout:
            watch["last"] = time.monotonic()
            on_line(raw.decode("utf-8", "replace").rstrip())

    async def _pump_stderr():
        assert proc.stderr is not None
        data = await proc.stderr.read()
        stderr_buf.append(data)

    async def _watchdog():
        while True:
            await asyncio.sleep(_WATCHDOG_TICK_S)
            now = time.monotonic()
            if now - watch["last"] > stall_s:
                watch["reason"] = (
                    f"stalled — no progress for {stall_s}s "
                    f"(after {int(now - started)}s of downloading)")
            elif now - started > timeout_s:
                watch["reason"] = f"hit the {timeout_s}s ceiling"
            else:
                continue
            logger.warning("killing download tree: %s", watch["reason"])
            _kill_tree(proc.pid)
            return

    watchdog = asyncio.create_task(_watchdog())
    try:
        await asyncio.gather(_pump_stdout(), _pump_stderr(), proc.wait())
    except BaseException:                       # cancel, or on_line raising: never leave the tree running
        if proc.returncode is None:
            _kill_tree(proc.pid)
        await proc.wait()
        raise
    finally:
        watchdog.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watchdog

    if watch["reason"]:
        return 124, f"download {watch['reason']}"
    stderr = b"".join(stderr_buf).decode("utf-8", "replace")
    return proc.returncode or 0, stderr[-2000:]


def _remove_partials(announced: list[Path], folder: Path, written: list[Path]) -> None:
    """Delete what a cancelled download left: each file its own Destination
    lines announced, plus that file's .part / .ytdl / .part-Frag* siblings,
    and each file its post-processors began writing (``written``), exactly.
    Nothing else, and nothing outside ``folder``, is touched."""
    root = folder.resolve()
    for p in [*announced, *written]:
        if root not in p.resolve().parents:
            logger.warning("not removing %s: outside %s", p, root)
            continue
        siblings = []
        if p in announced:                      # a downloader's file: its resume state goes too
            siblings = [p.with_name(p.name + ".part"), p.with_name(p.name + ".ytdl")]
            if p.parent.is_dir():
                siblings += [f for f in p.parent.iterdir() if f.name.startswith(p.name + ".part-Frag")]
        for f in (p, *siblings):
            try:
                f.unlink(missing_ok=True)
            except OSError:                     # logged; the cancel itself must still propagate
                logger.exception("could not remove the cancelled download's %s", f)


async def download_media(
    url: str, *, dest_root: Path | str, quality: str = "auto",
    on_progress: Callable[[float, str], None] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    stall_s: int = STALL_TIMEOUT_S,
    audio: str | None = None, any_url: bool = False,
    on_status: Callable[[dict], None] | None = None,
) -> MediaResult:
    """Download one media URL into ``dest_root/<platform>/``.

    ``audio`` (an MP3_QUALITIES value) fetches the best audio stream as
    mp3 instead of the video. ``any_url`` lets yt-dlp try a link outside
    the four platforms (into ``other/``).

    ``on_status`` gets ``{"stage", "pct", "eta", "done_bytes",
    "total_bytes"}`` on each stage change and each progress line. Stages:
    queued (waiting for a free slot), starting, video / audio (the two
    streams of a merged format; audio also for an mp3), download (a
    single-file format), merging, converting (to mp3), finishing (the
    other post-processors).

    A cancel kills the downloader tree, deletes this download's partial
    files and re-raises. A run that fails deletes what its post-processors
    were writing (a truncated mp3 would be served as "already downloaded").

    Returns a fail-soft :class:`MediaResult` — ``ok=False`` carries the
    downloader's stderr tail so the bot can surface WHY it failed
    (age-gate, login wall, dead link) instead of a generic error.
    """
    t0 = time.monotonic()
    platform = detect_platform(url) or ("other" if any_url and _URL_RE.fullmatch(url or "") else None)
    if platform is None:
        return MediaResult(
            ok=False, url=url,
            error=("unsupported platform — expected a YouTube / X / "
                   "Reddit / Instagram media link"))

    dest_root = Path(dest_root)
    plat_dir = dest_root / platform
    plat_dir.mkdir(parents=True, exist_ok=True)
    marker = plat_dir / f".argus_marker_{os.getpid()}_{time.monotonic_ns()}"

    ffmpeg = resolve_ffmpeg()
    if audio and not ffmpeg:
        return MediaResult(ok=False, url=url, platform=platform,
                           error="mp3 needs ffmpeg (set ARGUS_FFMPEG or install imageio-ffmpeg)")
    fmt = "ba/b" if audio else quality_format(quality, ffmpeg_available=bool(ffmpeg))
    argv = _build_argv(url, platform, dest_root, fmt, marker, ffmpeg,
                       None if audio else quality_sort(quality), audio=audio)
    cmd = [*_YTDLP_PREFIX, *argv]
    announced: list[Path] = []                  # this download's own files, from its Destination lines
    written: list[Path] = []                    # what its post-processors began writing
    st = {"stage": "", "merged": False, "n": 0}  # n: streams so far, fetched or already on disk

    def _status(stage: str, fields: dict | None = None) -> None:
        st["stage"] = stage
        if on_status is None:
            return
        try:
            on_status({"stage": stage, "pct": None, "eta": None, "done_bytes": None, "total_bytes": None,
                       **(fields or {})})
        except Exception:
            logger.exception("on_status callback failed")

    def _next_stream() -> None:
        st["n"] += 1
        _status("audio" if audio or (st["merged"] and st["n"] >= 2)
                else "video" if st["merged"] else "download")

    def _on_line(line: str) -> None:
        parsed = parse_progress_line(line)
        if parsed and on_progress is not None:
            try:
                on_progress(*parsed)
            except Exception:
                logger.exception("on_progress callback failed")
        fields = parse_progress_fields(line)
        if fields is not None:
            _status(st["stage"], fields)
        elif m := _FORMATS_RE.match(line):
            st["merged"] = "+" in m.group(1)
        elif m := _DEST_RE.match(line):
            p = Path(m.group(1).strip())
            if p not in announced:              # a mid-stream retry re-announces the same file
                announced.append(p)
                _next_stream()
        elif _DONE_RE.match(line):              # resuming: maybe an earlier finished file, so never announced
            _next_stream()
        elif st["n"] and (m := _PP_RE.match(line)):
            if w := _EXTRACT_RE.match(line):
                written.append(Path(w.group(1).strip()))
            elif w := _MERGER_RE.match(line) or _FIXUP_RE.match(line):
                x = Path(w.group(1))
                written.extend([x, x.with_name(f"{x.stem}.temp{x.suffix}")])
            stage = {"Merger": "merging", "ExtractAudio": "converting"}.get(m.group(1), "finishing")
            if stage != st["stage"]:
                _status(stage)

    try:
        if _download_sem.locked():
            _status("queued")
        async with _download_sem:
            _status("starting")
            rc, stderr = await _run_streaming(
                cmd, timeout_s=timeout_s, on_line=_on_line,
                stall_s=stall_s)
    except asyncio.CancelledError:
        _remove_partials(announced, plat_dir, written)
        marker.unlink(missing_ok=True)
        raise
    except Exception as e:
        logger.exception("downloader subprocess failed to run")
        _remove_partials([], plat_dir, written)
        marker.unlink(missing_ok=True)
        return MediaResult(ok=False, url=url, platform=platform,
                           error=f"downloader failed to run: {e}",
                           elapsed_s=time.monotonic() - t0)

    final_path: Path | None = None
    if marker.exists():
        text = marker.read_text(encoding="utf-8", errors="replace").strip()
        marker.unlink(missing_ok=True)
        if text:
            # yt-dlp may append multiple lines on retries; last wins.
            candidate = Path(text.splitlines()[-1].strip())
            if candidate.exists():
                final_path = candidate

    if final_path is None:
        # a killed ffmpeg's output is corrupt; the stream partials stay, so a resend resumes
        _remove_partials([], plat_dir, written)
        err = stderr.strip() or f"yt-dlp exited {rc} without an output file"
        return MediaResult(ok=False, url=url, platform=platform,
                           error=explain_error(err)[-800:],
                           elapsed_s=time.monotonic() - t0)
    if rc != 0:
        # The file was moved into place, so the download itself finished —
        # a non-zero rc here is a post-step (or our own watchdog kill)
        # racing the finish. Keep the file instead of calling it a failure
        # and orphaning a complete video in the vault.
        logger.warning("yt-dlp exited %s but produced %s — keeping it",
                       rc, final_path)

    title, media_id, duration = "", "", None
    info_path = final_path.with_suffix(".info.json")
    if not info_path.exists():
        # merged outputs can differ in extension from the info json stem
        hits = sorted(final_path.parent.glob(final_path.stem + "*.info.json"))
        info_path = hits[0] if hits else info_path
    if info_path.exists():
        try:
            info = json.loads(info_path.read_text(encoding="utf-8",
                                                  errors="replace"))
            title = info.get("title") or ""
            media_id = str(info.get("id") or "")
            duration = info.get("duration")
        except Exception:
            logger.warning("could not parse info.json %s", info_path)

    thumb = final_path.with_suffix(".jpg")
    return MediaResult(
        ok=True, url=url, platform=platform, path=str(final_path),
        info_json_path=str(info_path) if info_path.exists() else "",
        thumb_path=str(thumb) if thumb.exists() else "",
        title=title, media_id=media_id,
        size_bytes=final_path.stat().st_size,
        duration_s=float(duration) if duration is not None else None,
        elapsed_s=time.monotonic() - t0)


# ---------------------------------------------------------------------------
# Audio chunks for cloud speech-to-text (v4 WP-F, the openai_audio engine)
# ---------------------------------------------------------------------------

_PCM_RATE = 16000
_PCM_BYTES_PER_S = _PCM_RATE * 2          # mono s16le


async def extract_audio_chunks(src: Path | str, out_dir: Path | str, *, chunk_seconds: int,
                               ffmpeg: str | None = None, timeout_s: float = 3600) -> list[Path]:
    """The audio of ``src`` as 16 kHz mono MP3 files of ``chunk_seconds``
    each (the last one shorter): ``out_dir/chunk_000.mp3`` …, in order.

    Contiguous with nothing lost: the audio is decoded once to raw PCM, cut
    at exact sample offsets, and each cut is encoded on its own, so each
    chunk decodes alone to exactly its share (a segment muxer over one MP3
    stream loses a little at every boundary). No overlap, so no word is sent
    twice. ``timeout_s`` bounds each ffmpeg run. A cancel kills and awaits
    the running ffmpeg, so no child outlives the call holding files open.

    Raises ``RuntimeError`` naming the cause: no ffmpeg, ffmpeg failing (its
    stderr tail), the timeout, or no audio at all."""
    ffmpeg = ffmpeg or resolve_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("audio extraction needs ffmpeg (set ARGUS_FFMPEG or install imageio-ffmpeg)")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pcm = out / "audio.pcm"
    base = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    try:
        await _run_ffmpeg([*base, "-i", str(src), "-vn", "-ac", "1", "-ar", str(_PCM_RATE),
                           "-f", "s16le", str(pcm)], timeout_s=timeout_s)
    except RuntimeError as e:
        if "does not contain any stream" in str(e):         # nothing left to write without the picture
            raise RuntimeError("the media has no audio track") from e
        raise
    try:
        size = pcm.stat().st_size
        if size == 0:
            raise RuntimeError("ffmpeg produced no audio (does the media have an audio track?)")
        step = int(chunk_seconds) * _PCM_BYTES_PER_S
        chunks = []
        for i, offset in enumerate(range(0, size, step)):
            data = await asyncio.to_thread(_read_slice, pcm, offset, step)
            chunk = out / f"chunk_{i:03d}.mp3"
            await _run_ffmpeg([*base, "-f", "s16le", "-ar", str(_PCM_RATE), "-ac", "1", "-i", "pipe:0",
                               "-c:a", "libmp3lame", "-b:a", "48k", str(chunk)],
                              stdin=data, timeout_s=timeout_s)
            chunks.append(chunk)
        return chunks
    finally:
        pcm.unlink(missing_ok=True)


def _read_slice(path: Path, offset: int, n: int) -> bytes:
    with path.open("rb") as f:
        f.seek(offset)
        return f.read(n)


async def _run_ffmpeg(cmd: list[str], *, stdin: bytes | None = None, timeout_s: float) -> None:
    """Run one ffmpeg to completion. On a cancel or the timeout the child is
    killed and awaited before the error propagates."""
    kw: dict[str, Any] = {} if os.name == "nt" else {"start_new_session": True}
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, **kw)
    try:
        _, err = await asyncio.wait_for(proc.communicate(stdin), timeout_s)
    except BaseException as e:                  # cancel, timeout: never leave the child running
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        if isinstance(e, TimeoutError):
            raise RuntimeError(f"ffmpeg timed out after {timeout_s:.0f}s extracting audio") from e
        raise
    if proc.returncode != 0:
        tail = (err or b"").decode("utf-8", "replace").strip()[-500:]
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {tail}")


# ---------------------------------------------------------------------------
# The console's media actions: probe a link, mp3 from a file, duration, thumbnail
# ---------------------------------------------------------------------------

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")
_OUT_TIME_RE = re.compile(r"^out_time_(?:us|ms)=(\d+)$")


async def _output(cmd: list[str], *, timeout_s: float) -> tuple[int, str, str]:
    """Run a program that reads a link: its exit code, what it printed and its
    stderr. That is often one line of several hundred KB, so this is
    communicate(), not the line-streaming runner (its readline limit is 64 KB)."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    kw: dict[str, Any] = {} if os.name == "nt" else {"start_new_session": True}      # _kill_tree kills its group
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env, **kw)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout_s)
    except BaseException as e:                  # timeout or cancel: never leave it running
        _kill_tree(proc.pid)
        await proc.wait()
        if isinstance(e, TimeoutError):
            raise RuntimeError(f"reading the link timed out after {timeout_s}s") from e
        raise
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace").strip()


async def probe_url(url: str, *, timeout_s: int = 90) -> dict[str, Any]:
    """What a link offers, without downloading: title, duration, uploader,
    the video heights on offer (short side, i.e. orientation-free) with their
    approximate download sizes (``sizes``, heights of unknown size left out),
    the best audio bitrate and size, the id and the thumbnail URL. Raises
    ``RuntimeError`` with the downloader's explained error."""
    code, out, stderr = await _output([*_YTDLP_PREFIX, "-J", "--no-playlist", "--no-warnings", url], timeout_s=timeout_s)
    try:
        info = json.loads(out)
    except ValueError:
        info = None
    if not isinstance(info, dict):              # nothing, or the ``null`` it writes when a site refuses
        raise RuntimeError(explain_error(stderr or f"yt-dlp exited {code} without metadata")[-800:])
    fmts = info.get("formats") or []
    vids = [f for f in fmts if f.get("vcodec") not in (None, "none") and f.get("width") and f.get("height")]
    heights = sorted({min(f["width"], f["height"]) for f in vids})
    abr = max((f.get("abr") or 0 for f in fmts if f.get("acodec") not in (None, "none")), default=0)
    # yt-dlp lists formats worst to best, so the last one of a kind is its best
    audio_only = [f for f in fmts if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")]
    best_audio = audio_only[-1] if audio_only else {}
    audio_size = best_audio.get("filesize") or best_audio.get("filesize_approx")
    rate, duration = best_audio.get("abr") or abr, info.get("duration")
    audio_bytes = int(audio_size) if audio_size else (round(duration * rate * 1000 / 8) if duration and rate else None)
    sizes: dict[int, int] = {}
    for h in heights:
        sized = [f for f in vids if min(f["width"], f["height"]) == h and (f.get("filesize") or f.get("filesize_approx"))]
        if sized:
            best = ([f for f in sized if f.get("ext") == "mp4"] or sized)[-1]
            n = best.get("filesize") or best.get("filesize_approx")
            if best.get("acodec") in (None, "none"):     # video-only: the merge adds the best audio
                n += audio_size or 0
            sizes[h] = int(n)
    return {"url": url, "platform": detect_platform(url) or "other", "title": info.get("title") or "",
            "uploader": info.get("uploader") or info.get("channel") or "", "duration_s": info.get("duration"),
            "heights": heights, "audio_kbps": round(abr) or None,
            "description": (info.get("description") or "")[:600],
            "id": info.get("id"), "thumbnail": info.get("thumbnail"), "sizes": sizes, "audio_bytes": audio_bytes}


async def media_duration(path: Path | str, *, ffmpeg: str | None = None) -> float | None:
    """The duration ffmpeg reads from a file's header, or None (no ffmpeg,
    or no duration in the header)."""
    ffmpeg = ffmpeg or resolve_ffmpeg()
    if not ffmpeg:
        return None
    proc = await asyncio.create_subprocess_exec(ffmpeg, "-hide_banner", "-nostdin", "-i", str(path),
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()        # exits 1 (no output named): the header is all we want
    m = _DURATION_RE.search((err or b"").decode("utf-8", "replace"))
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None


async def make_thumbnail(src: Path | str, dest: Path | str, *, at_s: int = 3, ffmpeg: str | None = None) -> bool:
    """One frame of ``src`` (``at_s`` seconds in, 0 for a photo; 480 px wide) as a jpg; False when there
    is no ffmpeg or no video frame (an audio file) — a card shows its glyph."""
    ffmpeg = ffmpeg or resolve_ffmpeg()
    if not ffmpeg:
        return False
    try:
        # "-ss 0" is not the same as none: in a still picture ffmpeg 9 then finds nothing.
        await _run_ffmpeg([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *(("-ss", str(at_s)) if at_s else ()),
                           "-i", str(src), "-frames:v", "1", "-vf", "scale=480:-2", str(dest)], timeout_s=60)
    except RuntimeError as e:
        logger.info("no thumbnail for %s: %s", src, e)
        return False
    return Path(dest).is_file()


async def convert_to_mp3(src: Path | str, dest: Path | str, *, quality: str = "320",
                         duration_s: float | None = None,
                         on_progress: Callable[[float, str], None] | None = None,
                         timeout_s: int = DEFAULT_TIMEOUT_S) -> Path:
    """The audio of ``src`` as an mp3 at ``quality`` (MP3_QUALITIES), with
    ffmpeg's progress as a percentage when the duration is known. Written to
    ``dest`` via a ``.part`` file, so a failure never leaves a half mp3.
    Raises ``RuntimeError`` (no ffmpeg, ffmpeg's error, the stall/timeout)."""
    ffmpeg = resolve_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("mp3 needs ffmpeg (set ARGUS_FFMPEG or install imageio-ffmpeg)")
    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vn",
           "-map_metadata", "0", "-c:a", "libmp3lame", *_mp3_ffmpeg(quality), "-f", "mp3",
           "-progress", "pipe:1", str(part)]

    def on_line(line: str) -> None:
        m = _OUT_TIME_RE.match(line.strip())
        if m and duration_s and on_progress is not None:
            on_progress(min(99.0, int(m.group(1)) / 1e6 / duration_s * 100), "")

    rc, stderr = await _run_streaming(cmd, timeout_s=timeout_s, on_line=on_line)
    if rc != 0 or not part.is_file():
        part.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed ({rc}): {stderr.strip()[-500:]}")
    part.replace(dest)
    return dest


# ---------------------------------------------------------------------------
# Reddit search (public search.json — no auth, real UA, fail-soft)
# ---------------------------------------------------------------------------

_REDDIT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) argus-research-bot/"
              "0.1 (personal research assistant)")


_REDDIT_POST_RE = re.compile(
    r"https?://(?:[\w-]+\.)?reddit\.com(/r/([^/\s]+)/comments/[^\s?#]+)", re.I)


async def reddit_search(query: str, *, limit: int = 8,
                        timeout: float = 15.0) -> list[dict[str, Any]]:
    """Search Reddit for VIDEO posts. Returns the same result shape as
    ``tools.youtube_search`` (title/url/channel/duration/views) so the
    bot's pool + keyboards work identically.

    Primary backend: Reddit's public ``search.json`` (no auth). Reddit
    403-blocks that from many networks, so on ANY failure we fall back
    to DuckDuckGo restricted to reddit post URLs — less precise (no
    is_video flag; yt-dlp reports non-video posts honestly at download
    time), but it works everywhere. Fail-soft: [] when both fail.
    """
    payload: dict | None = None
    try:
        async with httpx.AsyncClient(
                headers={"User-Agent": _REDDIT_UA},
                timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(
                "https://www.reddit.com/search.json",
                params={"q": query, "limit": 25, "sort": "relevance",
                        "raw_json": 1, "type": "link"})
            resp.raise_for_status()
            payload = resp.json()
    except Exception as e:
        logger.warning("reddit search.json failed (%s); trying ddgs fallback", e)

    if payload is not None:
        out: list[dict[str, Any]] = []
        for child in (payload.get("data", {}).get("children") or []):
            d = child.get("data") or {}
            if not d.get("is_video"):
                continue
            permalink = d.get("permalink") or ""
            if not permalink:
                continue
            duration = None
            media = d.get("media") or {}
            rv = media.get("reddit_video") or {}
            if rv.get("duration") is not None:
                duration = rv["duration"]
            out.append({
                "title": d.get("title") or "(untitled)",
                "url": f"https://www.reddit.com{permalink}",
                "channel": f"r/{d.get('subreddit', '?')}",
                "duration": duration,
                "views": d.get("score"),
                "platform": "reddit",
            })
            if len(out) >= limit:
                break
        return out

    # ddgs fallback — surface reddit post links found by web search.
    from .tools import ddgs_search
    try:
        hits = await asyncio.to_thread(
            ddgs_search, f"site:reddit.com {query} video", max_results=25)
    except Exception as e:
        logger.warning("reddit ddgs fallback failed: %s", e)
        return []
    out = []
    seen: set[str] = set()
    for h in hits or []:
        m = _REDDIT_POST_RE.search(h.get("url") or "")
        if not m:
            continue
        url = f"https://www.reddit.com{m.group(1)}"
        if url in seen:
            continue
        seen.add(url)
        out.append({
            "title": (h.get("title") or url)[:120],
            "url": url,
            "channel": f"r/{m.group(2)}",
            "duration": None,
            "views": None,
            "platform": "reddit",
        })
        if len(out) >= limit:
            break
    return out

"""Swiss knife sync: send what Argus saves to the Swiss knife knowledge base.

Off by default. It runs when both are true:

* the media setting ``swiss_sync`` is on (console: Media → Settings, or
  ``media_service.save_settings``), and
* ``SWISS_KNIFE_URL`` and ``SWISS_KNIFE_TOKEN`` are set in ``.env`` (the
  engine's base URL, e.g. your tailnet name, and its ``SK_API_TOKEN``).

What goes over: each library item that has a source link (downloads from a
URL; uploads and chat files without one stay local), every repo or tool
attached to an item, and every bookmark. Each save carries
``source = "argus"`` and a stable ``source_ref`` (``argus:<asset_id>``,
``argus:<asset_id>:repo:<key>``, ``argus:bm:<bookmark_id>``), so sending
the same thing again never makes a duplicate on the engine: it adds tags
and updates the collection and note (engine 2026-12-16 or newer). Confirmed tags go as raw tags (the engine maps them onto its own tree)
and the group becomes the collection. The model's gist becomes the note.

The hooks in ``media_service`` (a new item, accepted tags, a new bookmark)
call ``schedule_*``: a background task that never blocks or fails the
action. The last outcome is kept in the library setting ``swiss.last`` and
shown by ``status``. ``sync_all`` sends everything at once (the console's
"Sync all now" and ``scripts/swiss_sync.py``).
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import config  # noqa: F401  (loads .env)

logger = logging.getLogger("argus.swiss")

SOURCE = "argus"
BATCH = 500                      # the engine takes at most 1000 per batch
TIMEOUT_S = 20.0
STATUS_KEY = "swiss.last"
INBOX = "Argus inbox"
BOOKMARKS = "Argus bookmarks"
MAX_NOTE = 800

_TASKS: set[asyncio.Task] = set()    # keep references so background sends are not collected
_LOOPBACK = ("localhost", "127.0.0.1", "::1")


class SyncError(RuntimeError):
    """The engine could not be reached or refused the batch, with the reason."""


def target() -> tuple[str, str] | None:
    """(base URL, token) from the environment, or None when either is missing."""
    url = (os.environ.get("SWISS_KNIFE_URL") or "").strip().rstrip("/")
    token = (os.environ.get("SWISS_KNIFE_TOKEN") or "").strip()
    if not url or not token:
        return None
    return url, token


def check_url(url: str) -> None:
    """``SyncError`` unless ``url`` is https, or http to this machine: the
    token must not cross a network in clear text."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        raise SyncError(f"SWISS_KNIFE_URL is not a valid URL: {url!r}") from None
    if parts.scheme == "https" and host:
        return
    if parts.scheme == "http" and host in _LOOPBACK:
        return
    raise SyncError(f"SWISS_KNIFE_URL must be an https:// URL (plain http only to localhost), not {url!r}")


def summary(out: dict[str, int]) -> str:
    """One line for the chat and the console."""
    return (f"Sent {out['sent']} save(s): {out['created']} new, {out['merged']} merged, "
            f"{out['repeated']} already there" + (f", {out['errors']} refused" if out["errors"] else "") + ".")


def _ms(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _http(url: str | None) -> bool:
    return isinstance(url, str) and url.startswith(("http://", "https://"))


def _is_part(asset: dict) -> bool:
    m = asset.get("meta") or {}
    return m.get("derived_from") is not None or m.get("media_asset_id") is not None


def saves_for_asset(asset: dict, *, repos_only: bool = False) -> list[dict[str, Any]]:
    """The engine saves for one library item: the item itself (when it has a
    link) and each repo or tool attached to it. A part (an mp3 or transcript
    of another item) gives only its attached repos: its item speaks for the rest.
    An item without a link lends its repos only its tags and group, not its
    title (an upload's title can be a local file name)."""
    if asset.get("kind") not in ("media", "transcript"):
        return []
    part = _is_part(asset)
    meta = asset.get("meta") or {}
    title = (asset.get("title") or "").strip()
    tags = [t for t in meta.get("tags") or [] if isinstance(t, str) and t]
    group = (meta.get("group") or "").strip()
    gist = ((meta.get("suggest") or {}).get("summary") or "").strip()
    saved_at = _ms(asset.get("created_at"))
    out: list[dict[str, Any]] = []
    linked = _http(asset.get("source_url"))
    if linked and not part and not repos_only:
        note = "\n\n".join(p for p in (title, gist) if p)[:MAX_NOTE]
        out.append({"url": asset["source_url"], "source": SOURCE, "source_ref": f"argus:{asset['asset_id']}",
                    "collection": group or INBOX, "note": note or None, "saved_at": saved_at, "tags": tags})
    for r in meta.get("repos") or []:
        if not isinstance(r, dict) or not _http(r.get("url")) or not r.get("key"):
            continue
        kind_tag = ["github"] if r.get("kind") == "repo" else []
        origin = f"From: {title}" if title and linked else ""
        note = " · ".join(p for p in ((r.get("about") or "").strip(), origin) if p)
        out.append({"url": r["url"], "source": SOURCE, "source_ref": f"argus:{asset['asset_id']}:repo:{r['key']}",
                    "collection": group or INBOX, "note": note[:MAX_NOTE] or None, "saved_at": saved_at,
                    "tags": [*tags, *kind_tag]})
    return out


def save_for_bookmark(b: dict) -> dict[str, Any] | None:
    if not _http(b.get("url")):
        return None
    note = "\n\n".join(p for p in ((b.get("note") or "").strip(), (b.get("about") or "").strip()) if p)
    return {"url": b["url"], "source": SOURCE, "source_ref": f"argus:bm:{b['bookmark_id']}",
            "collection": BOOKMARKS, "note": note[:MAX_NOTE] or None, "saved_at": _ms(b.get("created_at")),
            "tags": ["github"] if b.get("kind") == "repo" else []}


async def push(saves: list[dict[str, Any]], *, client: httpx.AsyncClient | None = None) -> dict[str, int]:
    """Send ``saves`` to the engine in batches; the summed counts
    ``{sent, created, merged, repeated, errors}``. Raises ``SyncError``."""
    tgt = target()
    if tgt is None:
        raise SyncError("SWISS_KNIFE_URL and SWISS_KNIFE_TOKEN are not both set in .env")
    url, token = tgt
    check_url(url)
    totals = {"sent": 0, "created": 0, "merged": 0, "repeated": 0, "errors": 0}
    if not saves:
        return totals
    own = client is None
    # plain http is allowed only to this machine: never route it through a proxy from the environment
    direct = urlsplit(url).scheme == "http"
    client = client or httpx.AsyncClient(timeout=TIMEOUT_S, trust_env=not direct)
    try:
        for i in range(0, len(saves), BATCH):
            chunk = saves[i:i + BATCH]
            try:
                r = await client.post(f"{url}/api/ingest/batch", json={"items": chunk},
                                      headers={"Authorization": f"Bearer {token}"})
            except httpx.HTTPError as e:
                raise SyncError(f"could not reach the Swiss knife engine at {url}: {type(e).__name__}") from None
            if r.status_code == 401:
                raise SyncError("the Swiss knife engine refused the token (check SWISS_KNIFE_TOKEN)")
            if r.status_code >= 400:
                raise SyncError(f"the Swiss knife engine answered {r.status_code}: {r.text[:200]}")
            try:
                body = r.json()
                # the engine's batch answer: created, merged_duplicates, already_had, errors
                fields = ("created", "merged_duplicates", "already_had")
                if not isinstance(body, dict) or not all(isinstance(body.get(k), int) and not isinstance(body.get(k), bool)
                                                         and body[k] >= 0 for k in fields):
                    raise ValueError("not a batch answer")
                if not isinstance(body.get("errors"), list):
                    raise ValueError("errors is missing or not a list")
                counts = {"created": body["created"], "merged": body["merged_duplicates"],
                          "repeated": body["already_had"]}
                errors = len(body.get("errors") or [])
            except ValueError:
                raise SyncError(f"the Swiss knife engine at {url} did not answer with its JSON "
                                f"(status {r.status_code}); is SWISS_KNIFE_URL the engine?") from None
            totals["sent"] += len(chunk)
            for k, v in counts.items():
                totals[k] += v
            totals["errors"] += errors
    finally:
        if own:
            await client.aclose()
    return totals


async def enabled(lib) -> bool:
    """The ``swiss_sync`` media setting is on and the engine is configured."""
    from . import media_service              # media_service imports this module
    return target() is not None and bool((await media_service.load_settings(lib)).get("swiss_sync"))


async def _record(lib, what: str, outcome: dict | str) -> None:
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "what": what}
    entry.update(outcome if isinstance(outcome, dict) else {"error": outcome})
    try:
        await lib.set_json(STATUS_KEY, entry)
    except Exception:                        # the library may be closing; the log still has it
        logger.debug("could not record the sync status", exc_info=True)


async def _send(lib, what: str, saves: list[dict]) -> dict | None:
    if not saves:
        return None
    try:
        out = await push(saves)
    except SyncError as e:
        logger.warning("swiss sync (%s): %s", what, e)
        await _record(lib, what, str(e))
        return None
    logger.info("swiss sync (%s): %s", what, out)
    await _record(lib, what, out)
    return out


def _spawn(coro) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task


async def sync_asset(lib, asset_id: int) -> dict | None:
    """Send one item now when the sync is on; the counts, or None (off, nothing to send, or failed)."""
    if not await enabled(lib):
        return None
    a = await lib.get_asset(int(asset_id))
    return await _send(lib, f"item {asset_id}", saves_for_asset(a) if a else [])


async def sync_bookmark(lib, bookmark_id: int) -> dict | None:
    if not await enabled(lib):
        return None
    b = await lib.get_bookmark(int(bookmark_id))
    save = save_for_bookmark(b) if b else None
    return await _send(lib, f"bookmark {bookmark_id}", [save] if save else [])


def schedule_asset(lib, asset_id: int | None) -> asyncio.Task | None:
    """``sync_asset`` in the background (no-op without a running loop or an id)."""
    if asset_id is None:
        return None
    try:
        return _spawn(sync_asset(lib, asset_id))
    except RuntimeError:
        return None


def schedule_bookmark(lib, bookmark_id: int | None) -> asyncio.Task | None:
    if bookmark_id is None:
        return None
    try:
        return _spawn(sync_bookmark(lib, bookmark_id))
    except RuntimeError:
        return None


async def all_saves(lib) -> list[dict[str, Any]]:
    """Every save the library has for the engine: items (with their attached repos) and bookmarks."""
    saves: list[dict[str, Any]] = []
    primary: set[int] = set()
    for only_primary in (True, False):       # items give themselves; every other asset only its repos
        offset = 0
        while True:
            rows, total = await lib.search_assets(primary=only_primary, limit=200, offset=offset)
            for a in rows:
                if only_primary:
                    primary.add(a["asset_id"])
                    saves += saves_for_asset(a)
                elif a["asset_id"] not in primary:
                    saves += saves_for_asset(a, repos_only=True)
            offset += len(rows)
            if not rows or offset >= total:
                break
    offset = 0
    while True:
        rows, total = await lib.list_bookmarks(limit=200, offset=offset)
        saves += [s for s in (save_for_bookmark(b) for b in rows) if s]
        offset += len(rows)
        if not rows or offset >= total:
            break
    return saves


async def sync_all(lib) -> dict[str, int]:
    """Send everything (whatever the setting says: this is the explicit
    "sync now"). Raises ``SyncError`` when the engine is not configured or refuses."""
    saves = await all_saves(lib)
    try:
        out = await push(saves)
    except SyncError as e:
        await _record(lib, "all", str(e))
        raise
    await _record(lib, "all", out)
    return out


async def status(lib) -> dict[str, Any]:
    """For the console: configured?, the setting, and the last outcome."""
    from . import media_service
    tgt = target()
    return {"configured": tgt is not None, "url": tgt[0] if tgt else None,
            "on": bool((await media_service.load_settings(lib)).get("swiss_sync")),
            "last": await lib.get_json(STATUS_KEY, None)}

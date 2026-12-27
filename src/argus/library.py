"""SQLite registry for Argus research runs and vault assets.

Phase 1 of the v2 rebuild. One aiosqlite connection, opened once at bot
startup (PTB ``post_init``) and closed at shutdown. Tables:

- ``runs``         — one row per /research or /ask run. ``thread_id`` is
                     the per-run LangGraph checkpoint thread
                     (``tg:<chat>:<run8>``), so any run can be re-attached
                     after a bot restart and continued via /continue.
- ``assets``       — every file Argus writes into the DS vault (media,
                     transcript, report). ``UNIQUE(kind, path)`` so
                     re-downloading the same target upserts instead of
                     duplicating.
- ``run_sources``  — sources a reader added to a run (at an approval step
                     or with /append). ``ref`` is a URL or ``asset:<id>``;
                     ``check_json`` what a look at it found. A ``pending``
                     one is read by the run's next pass that takes them in,
                     a ``refused`` one never.
- ``settings``     — global key/value toggles, e.g. ``media_quality``
                     (the /quality setting), and the ``engines.*`` JSON
                     values of the engines registry.
- ``bookmarks``    — saved GitHub repos (``kind='repo'``, ``key`` =
                     lowercase ``owner/name``) and tools or sites
                     (``kind='tool'``, ``key`` = canonical URL): your
                     ``note`` and the project's own ``about``. The items
                     that mention one carry it in ``meta.repos`` (Investigate).

v4 (spec §2.4) adds to ``runs``: ``config_json`` (the run's RunConfig;
its ``length``/``depth`` columns mirror it), ``depth``, ``archetype``,
``origin`` and ``exa_usd`` (per-run Exa spend). ``_migrate`` adds them to
an existing DB: guarded, additive only, idempotent; pre-v4 rows keep NULL
there (``origin`` defaults to ``'telegram'``, the only pre-v4 writer).
The service token's start options add ``external_ref`` (the caller's
idempotency key, unique per origin) and ``options_json`` (the start options
that differ from their defaults); NULL for every other run.
``left_out_json``: the sources the reader unticked at an approval step, as
a JSON list of ``graph/choice.py`` keys — what they want, applied to the run
by its next action.

The DB itself lives in the project directory (NOT the synced Obsidian
vault — SQLite WAL + sync tooling is a corruption hazard). The vault
gets write-once files only; ``mirror_run_md`` writes the human-readable
``run.md`` sidecar into the run's report folder.
"""
from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from .media import IMAGE_EXTS

logger = logging.getLogger("argus.library")

VALID_RUN_STATUSES: tuple[str, ...] = (
    "planning",         # /research accepted, planner running
    "awaiting_plan",    # paused at the plan-approval HITL gate
    "running",          # resumed, pipeline executing
    "awaiting_report",  # paused at the report-preview HITL gate
    "done",             # delivered (or report exists and run closed)
    "cancelled",
    "paused",           # every engine of a call ran out of quota; /continue reruns the node
    "error",
)

ASSET_KINDS: tuple[str, ...] = ("media", "transcript", "report")
BOOKMARK_KINDS: tuple[str, ...] = ("repo", "tool")
# every bookmark column, plus how many library items carry it
_BOOKMARK_COLS = ("bookmarks.*, (SELECT count(DISTINCT a.asset_id) FROM assets a, json_each(a.meta_json, '$.repos') j"
                  " WHERE json_extract(j.value, '$.kind') = bookmarks.kind"
                  " AND json_extract(j.value, '$.key') = bookmarks.key) AS items")
AUDIO_EXTS: tuple[str, ...] = (".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".flac")

_SOURCE_STATUSES: tuple[str, ...] = ("pending", "ingested", "failed", "refused")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  run_id      TEXT PRIMARY KEY,
  thread_id   TEXT NOT NULL UNIQUE,
  chat_id     INTEGER NOT NULL,
  topic       TEXT NOT NULL,
  length      TEXT NOT NULL DEFAULT 'short',
  mode        TEXT NOT NULL DEFAULT 'deep',
  status      TEXT NOT NULL DEFAULT 'planning',
  report_dir  TEXT,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_chat ON runs(chat_id, created_at DESC);

CREATE TABLE IF NOT EXISTS assets (
  asset_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  kind       TEXT NOT NULL CHECK (kind IN ('media','transcript','report')),
  platform   TEXT,
  source_url TEXT,
  media_id   TEXT,
  title      TEXT,
  path       TEXT NOT NULL,
  bytes      INTEGER NOT NULL DEFAULT 0,
  duration_s REAL,
  meta_json  TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  UNIQUE (kind, path)
);
CREATE INDEX IF NOT EXISTS idx_assets_kind ON assets(kind, created_at DESC);

CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_sources (
  run_id      TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
  ref         TEXT NOT NULL,
  kind        TEXT NOT NULL DEFAULT 'url',
  status      TEXT NOT NULL DEFAULT 'pending',
  added_at    TEXT NOT NULL,
  ingested_at TEXT,
  PRIMARY KEY (run_id, ref)
);

CREATE TABLE IF NOT EXISTS bookmarks (
  bookmark_id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL CHECK (kind IN ('repo','tool')),
  key         TEXT NOT NULL,
  name        TEXT NOT NULL,
  url         TEXT NOT NULL,
  note        TEXT NOT NULL DEFAULT '',
  about       TEXT,
  stars       INTEGER,
  asset_id    INTEGER REFERENCES assets(asset_id) ON DELETE SET NULL,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  UNIQUE (kind, key)
);
CREATE INDEX IF NOT EXISTS idx_bookmarks_created ON bookmarks(created_at DESC);
"""

# Columns v4 adds to ``runs`` (spec §2.4), in the order _migrate adds them.
_V4_RUN_COLUMNS: tuple[tuple[str, str], ...] = (
    ("config_json", "TEXT"), ("depth", "TEXT"), ("archetype", "TEXT"),
    ("origin", "TEXT DEFAULT 'telegram'"), ("exa_usd", "REAL"))
# Columns the service token's start options add, in the order _migrate adds them.
_API_RUN_COLUMNS: tuple[tuple[str, str], ...] = (("external_ref", "TEXT"), ("options_json", "TEXT"))
# Columns the choice of sources adds (at the approval steps).
_GATE_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {"runs": (("left_out_json", "TEXT"),),
                                                         "run_sources": (("check_json", "TEXT"),)}
# What update_run may set (the identity columns and created_at never change).
_UPDATABLE_RUN_COLUMNS = frozenset({"topic", "length", "mode", "status", "report_dir", "external_ref", "left_out_json",
                                    *(name for name, _ in _V4_RUN_COLUMNS)})


async def _migrate(db: aiosqlite.Connection) -> None:
    """Add each missing column to ``runs`` and ``run_sources``. Additive only, so it is safe
    on any older DB and a no-op on a migrated one."""
    for table, columns in {"runs": (*_V4_RUN_COLUMNS, *_API_RUN_COLUMNS, *_GATE_COLUMNS["runs"]),
                           "run_sources": _GATE_COLUMNS["run_sources"]}.items():
        async with db.execute(f"PRAGMA table_info({table})") as cur:
            have = {row[1] for row in await cur.fetchall()}
        for name, decl in columns:
            if name not in have:
                await db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_external_ref ON runs(origin, external_ref)")
    await db.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_run_id() -> str:
    """8-hex run id — short enough for Telegram callback data + typing."""
    return uuid.uuid4().hex[:8]


def _row_to_run(row: aiosqlite.Row) -> dict[str, Any]:
    return dict(row)


def _require_json_object(text: str) -> None:
    try:
        value = json.loads(text)
    except (TypeError, json.JSONDecodeError) as e:
        raise ValueError(f"config_json is not JSON ({e})") from e
    if not isinstance(value, dict):
        raise ValueError(f"config_json must be a JSON object, got {type(value).__name__}")


def _row_to_asset(row: aiosqlite.Row) -> dict[str, Any]:
    d = dict(row)
    try:
        d["meta"] = json.loads(d.pop("meta_json") or "{}")
    except json.JSONDecodeError:
        logger.warning("asset %s has corrupt meta_json", d.get("asset_id"))
        d["meta"] = {}
    return d


class Library:
    """Async registry over one aiosqlite connection.

    ``open()`` before use; all methods raise ``RuntimeError`` if called
    on an unopened library (a wiring bug, not a user error).
    """

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self._db: aiosqlite.Connection | None = None

    async def open(self) -> None:
        if self._db is not None:
            return
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        db = await aiosqlite.connect(str(self.db_path))
        try:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA foreign_keys=ON")
            await db.executescript(_SCHEMA)
            await db.commit()
            await _migrate(db)
        except BaseException:           # a corrupt or read-only DB: no connection is left open
            await db.close()
            raise
        self._db = db

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    def _conn(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("Library not opened — call await lib.open() first")
        return self._db

    # -- runs ---------------------------------------------------------------

    async def create_run(self, *, run_id: str, thread_id: str, chat_id: int,
                         topic: str, length: str = "short",
                         mode: str = "deep",
                         status: str = "planning",
                         config_json: str, depth: str,
                         archetype: str | None = None,
                         origin: str, external_ref: str | None = None,
                         options: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """``config_json`` is the run's RunConfig as JSON text
        (``rc.model_dump_json()``); ``length``/``depth``/``origin`` are its
        own values. ``external_ref`` / ``options``: the service token's start
        options (``options``: those that differ from their defaults)."""
        if status not in VALID_RUN_STATUSES:
            raise ValueError(f"unknown run status {status!r}")
        _require_json_object(config_json)
        db = self._conn()
        ts = _now()
        await db.execute(
            "INSERT INTO runs (run_id, thread_id, chat_id, topic, length,"
            " mode, status, created_at, updated_at, config_json, depth,"
            " archetype, origin, external_ref, options_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, thread_id, chat_id, topic, length, mode, status, ts, ts,
             config_json, depth, archetype, origin, external_ref,
             json.dumps(dict(options)) if options else None),
        )
        await db.commit()
        run = await self.get_run(run_id)
        assert run is not None
        return run

    async def set_run_config(self, run_id: str, config: Mapping[str, Any]) -> bool:
        """Store a run's (re)built RunConfig dict, with the ``length`` and
        ``depth`` columns it implies — Approve with another length must
        update the row (the v3 stale-length bug). False when the run does
        not exist."""
        db = self._conn()
        cur = await db.execute(
            "UPDATE runs SET config_json = ?, length = ?, depth = ?, updated_at = ?"
            " WHERE run_id = ?",
            (json.dumps(dict(config), ensure_ascii=False), config["length"],
             config["depth"], _now(), run_id))
        await db.commit()
        return cur.rowcount > 0

    async def get_run_config(self, run_id: str) -> dict[str, Any] | None:
        """The stored RunConfig dict; None for an unknown run or a pre-v4 row."""
        db = self._conn()
        async with db.execute(
                "SELECT config_json FROM runs WHERE run_id = ?", (run_id,)) as cur:
            row = await cur.fetchone()
        if row is None or row[0] is None:
            return None
        return json.loads(row[0])

    async def update_run(self, run_id: str, /, **cols: Any) -> bool:
        """Set ``runs`` columns by name (e.g. ``exa_usd``, ``archetype``);
        ``updated_at`` follows. Unknown columns, the identity columns and an
        unknown status raise ValueError. False when the run does not exist."""
        if not cols:
            raise ValueError("update_run needs at least one column")
        bad = sorted(set(cols) - _UPDATABLE_RUN_COLUMNS)
        if bad:
            raise ValueError(f"update_run cannot set {', '.join(bad)} "
                             f"(updatable: {', '.join(sorted(_UPDATABLE_RUN_COLUMNS))})")
        if "status" in cols and cols["status"] not in VALID_RUN_STATUSES:
            raise ValueError(f"unknown run status {cols['status']!r}")
        db = self._conn()
        sets = ", ".join(f"{name} = ?" for name in cols)
        cur = await db.execute(
            f"UPDATE runs SET {sets}, updated_at = ? WHERE run_id = ?",
            (*cols.values(), _now(), run_id))
        await db.commit()
        return cur.rowcount > 0

    async def exa_usd_month_to_date(self) -> float:
        """Exa spend (``runs.exa_usd``) of the runs created this calendar
        month, UTC; a run without a recorded spend counts 0."""
        # ponytail: by created_at — a run that spans midnight on the 1st counts in its start month
        start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        db = self._conn()
        async with db.execute(
                "SELECT COALESCE(SUM(exa_usd), 0.0) FROM runs WHERE created_at >= ?",
                (start.isoformat(timespec="seconds"),)) as cur:
            row = await cur.fetchone()
        return float(row[0])

    async def get_run(self, run_id: str) -> dict[str, Any] | None:
        db = self._conn()
        async with db.execute(
                "SELECT * FROM runs WHERE run_id = ?", (run_id,)) as cur:
            row = await cur.fetchone()
        return _row_to_run(row) if row else None

    async def get_run_by_ref(self, origin: str, external_ref: str) -> dict[str, Any] | None:
        """The run ``origin`` started with ``external_ref``, or None."""
        db = self._conn()
        async with db.execute("SELECT * FROM runs WHERE origin = ? AND external_ref = ?",
                              (origin, external_ref)) as cur:
            row = await cur.fetchone()
        return _row_to_run(row) if row else None

    async def resolve_run(self, chat_id: int, ref: str) -> dict[str, Any] | None:
        """Resolve a (possibly partial) run id typed by the user.

        Chat-scoped. Returns the run only when the prefix matches exactly
        one of this chat's runs — an ambiguous prefix must never silently
        pick one.
        """
        ref = (ref or "").strip().lower()
        if not ref:
            return None
        db = self._conn()
        async with db.execute(
                "SELECT * FROM runs WHERE chat_id = ? AND run_id LIKE ?"
                " LIMIT 2", (chat_id, ref + "%")) as cur:
            rows = await cur.fetchall()
        if len(rows) != 1:
            return None
        return _row_to_run(rows[0])

    async def list_runs(self, *, chat_id: int | None = None, limit: int = 10,
                        exclude_origin: str | None = None) -> list[dict[str, Any]]:
        """Newest first: all runs or one chat's, without those of ``exclude_origin``."""
        db = self._conn()
        where, args = [], []
        for clause, value in (("chat_id = ?", chat_id), ("origin IS NOT ?", exclude_origin)):
            if value is not None:
                where.append(clause)
                args.append(value)
        q = ("SELECT * FROM runs" + (f" WHERE {' AND '.join(where)}" if where else "")
             + " ORDER BY created_at DESC, rowid DESC LIMIT ?")
        async with db.execute(q, (*args, limit)) as cur:
            rows = await cur.fetchall()
        return [_row_to_run(r) for r in rows]

    async def list_runs_by_status(self, statuses: tuple[str, ...],
                                  limit: int = 50) -> list[dict[str, Any]]:
        """All runs currently in any of ``statuses`` (newest first).

        Used at startup to find runs orphaned by a crash/restart — those
        left in a non-terminal state (planning/awaiting_*/running) whose
        owning process is gone.
        """
        if not statuses:
            return []
        db = self._conn()
        marks = ",".join("?" * len(statuses))
        async with db.execute(
                f"SELECT * FROM runs WHERE status IN ({marks})"
                " ORDER BY created_at DESC, rowid DESC LIMIT ?",
                [*statuses, limit]) as cur:
            rows = await cur.fetchall()
        return [_row_to_run(r) for r in rows]

    async def set_run_status(self, run_id: str, status: str, *,
                             report_dir: str | None = None) -> bool:
        """Update a run's status (and optionally its report folder).

        Returns False when the run doesn't exist — callers on bot error
        paths must not crash the handler over a missing registry row.
        """
        if status not in VALID_RUN_STATUSES:
            raise ValueError(f"unknown run status {status!r}")
        db = self._conn()
        if report_dir is not None:
            cur = await db.execute(
                "UPDATE runs SET status = ?, report_dir = ?, updated_at = ?"
                " WHERE run_id = ?",
                (status, report_dir, _now(), run_id))
        else:
            cur = await db.execute(
                "UPDATE runs SET status = ?, updated_at = ? WHERE run_id = ?",
                (status, _now(), run_id))
        await db.commit()
        return cur.rowcount > 0

    async def delete_run(self, run_id: str) -> bool:
        db = self._conn()
        cur = await db.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
        await db.commit()
        return cur.rowcount > 0

    # -- assets ---------------------------------------------------------------

    async def add_asset(self, *, kind: str, path: str,
                        platform: str | None = None,
                        source_url: str | None = None,
                        media_id: str | None = None,
                        title: str | None = None,
                        size_bytes: int = 0,
                        duration_s: float | None = None,
                        meta: dict | None = None) -> int:
        if kind not in ASSET_KINDS:
            raise ValueError(f"unknown asset kind {kind!r}")
        db = self._conn()
        async with db.execute(
                "INSERT INTO assets (kind, platform, source_url, media_id,"
                " title, path, bytes, duration_s, meta_json, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(kind, path) DO UPDATE SET"
                "  platform=excluded.platform, source_url=excluded.source_url,"
                "  media_id=excluded.media_id, title=excluded.title,"
                "  bytes=excluded.bytes, duration_s=excluded.duration_s,"
                # merged, not replaced: a re-download keeps the item's tags and group
                "  meta_json=json_patch(assets.meta_json, excluded.meta_json)"
                " RETURNING asset_id",
                (kind, platform, source_url, media_id, title, str(path),
                 int(size_bytes), duration_s,
                 json.dumps(meta or {}, ensure_ascii=False), _now())) as cur:
            row = await cur.fetchone()
        await db.commit()
        return int(row[0])

    async def get_assets(self, asset_ids: list[int]) -> list[dict[str, Any]]:
        if not asset_ids:
            return []
        db = self._conn()
        marks = ",".join("?" * len(asset_ids))
        async with db.execute(
                f"SELECT * FROM assets WHERE asset_id IN ({marks})"
                " ORDER BY asset_id", [int(i) for i in asset_ids]) as cur:
            rows = await cur.fetchall()
        return [_row_to_asset(r) for r in rows]

    async def get_asset_by_source(self, source_url: str,
                                  kind: str) -> dict[str, Any] | None:
        """Newest asset of ``kind`` registered for a source URL (lets the
        transcriber reuse an already-downloaded media file)."""
        if kind not in ASSET_KINDS:
            raise ValueError(f"unknown asset kind {kind!r}")
        db = self._conn()
        async with db.execute(
                "SELECT * FROM assets WHERE source_url = ? AND kind = ?"
                " ORDER BY asset_id DESC LIMIT 1", (source_url, kind)) as cur:
            row = await cur.fetchone()
        return _row_to_asset(row) if row else None

    async def list_assets(self, *, kind: str | None = None, limit: int = 20,
                          offset: int = 0) -> list[dict[str, Any]]:
        if kind is not None and kind not in ASSET_KINDS:
            raise ValueError(f"unknown asset kind {kind!r}")
        db = self._conn()
        if kind is None:
            q = ("SELECT * FROM assets ORDER BY created_at DESC,"
                 " asset_id DESC LIMIT ? OFFSET ?")
            args: tuple = (limit, offset)
        else:
            q = ("SELECT * FROM assets WHERE kind = ? ORDER BY created_at"
                 " DESC, asset_id DESC LIMIT ? OFFSET ?")
            args = (kind, limit, offset)
        async with db.execute(q, args) as cur:
            rows = await cur.fetchall()
        return [_row_to_asset(r) for r in rows]

    async def get_asset(self, asset_id: int) -> dict[str, Any] | None:
        rows = await self.get_assets([asset_id])
        return rows[0] if rows else None

    async def update_asset_meta(self, asset_id: int, patch: dict) -> dict[str, Any] | None:
        """Merge ``patch`` into the asset's meta in one statement (SQLite's
        RFC 7396 ``json_patch``: a None value removes the key, objects merge,
        lists are replaced). The updated row, or None for an unknown id."""
        db = self._conn()
        cur = await db.execute(
            "UPDATE assets SET meta_json = json_patch(meta_json, ?) WHERE asset_id = ?",
            (json.dumps(patch, ensure_ascii=False), int(asset_id)))
        await db.commit()
        return await self.get_asset(asset_id) if cur.rowcount else None

    async def rename_asset(self, asset_id: int, title: str) -> dict[str, Any] | None:
        """Set the asset's title; the updated row, or None for an unknown id."""
        db = self._conn()
        cur = await db.execute("UPDATE assets SET title = ? WHERE asset_id = ?", (title, int(asset_id)))
        await db.commit()
        return await self.get_asset(asset_id) if cur.rowcount else None

    async def search_assets(self, *, q: str | None = None, kind: str | None = None,
                            media_type: str | None = None, tag: str | None = None,
                            group: str | None = None, review: str | None = None, primary: bool = True,
                            limit: int = 30, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        """The media library's browse query over media and transcript assets,
        newest first: ``q`` matches title, source URL and meta (tags, gist);
        ``media_type`` audio|video|photo splits media by file extension; ``tag`` a
        confirmed tag; ``group`` the confirmed group; ``review`` pending (a
        suggestion waits) | untagged (no confirmed tags, nothing pending).
        ``primary`` lists items, not parts: an mp3 made from a file and a
        transcript of a media asset show on that asset's page instead.
        Returns (rows, total matching)."""
        where, args = ["kind IN ('media','transcript')"], []
        if primary:
            where.append(
                "json_extract(meta_json, '$.derived_from') IS NULL AND NOT (kind = 'transcript' AND ("
                "json_extract(meta_json, '$.media_asset_id') IS NOT NULL OR EXISTS (SELECT 1 FROM assets m"
                " WHERE m.kind = 'media' AND m.source_url IS NOT NULL AND m.source_url = assets.source_url)))")
        if kind is not None:
            if kind not in ("media", "transcript"):
                raise ValueError(f"kind must be media or transcript, got {kind!r}")
            where.append("kind = ?")
            args.append(kind)
        if media_type is not None:
            ends = {"audio": AUDIO_EXTS, "photo": IMAGE_EXTS, "video": AUDIO_EXTS + IMAGE_EXTS}.get(media_type)
            if ends is None:
                raise ValueError(f"media_type must be audio, video or photo, got {media_type!r}")
            named = " OR ".join(f"lower(path) LIKE '%{ext}'" for ext in ends)
            where.append(f"kind = 'media' AND {'NOT ' if media_type == 'video' else ''}({named})")
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(title LIKE ? ESCAPE '\\' OR source_url LIKE ? ESCAPE '\\'"
                         " OR meta_json LIKE ? ESCAPE '\\')")
            args += [like, like, like]
        if tag:
            where.append("EXISTS (SELECT 1 FROM json_each(assets.meta_json, '$.tags') WHERE value = ?)")
            args.append(tag)
        if group:
            where.append("json_extract(meta_json, '$.group') = ?")
            args.append(group)
        if review == "pending":
            where.append("json_extract(meta_json, '$.review') = 'pending'")
        elif review == "untagged":
            where.append("coalesce(json_array_length(meta_json, '$.tags'), 0) = 0"
                         " AND coalesce(json_extract(meta_json, '$.review'), '') != 'pending'")
        elif review is not None:
            raise ValueError(f"review must be pending or untagged, got {review!r}")
        sql_where = " AND ".join(where)
        db = self._conn()
        async with db.execute(f"SELECT count(*) FROM assets WHERE {sql_where}", args) as cur:
            total = (await cur.fetchone())[0]
        async with db.execute(
                f"SELECT * FROM assets WHERE {sql_where} ORDER BY created_at DESC, asset_id DESC"
                " LIMIT ? OFFSET ?", [*args, int(limit), int(offset)]) as cur:
            rows = await cur.fetchall()
        return [_row_to_asset(r) for r in rows], int(total)

    async def asset_facets(self) -> dict[str, Any]:
        """Confirmed tags and groups with their counts (most used first), and
        how many suggestions wait for review."""
        db = self._conn()
        async with db.execute(
                "SELECT j.value, count(*) AS n FROM assets, json_each(assets.meta_json, '$.tags') AS j"
                " WHERE kind IN ('media','transcript') GROUP BY j.value ORDER BY n DESC, j.value") as cur:
            tags = [[r[0], r[1]] for r in await cur.fetchall()]
        async with db.execute(
                "SELECT json_extract(meta_json, '$.group') AS g, count(*) AS n FROM assets"
                " WHERE kind IN ('media','transcript') AND g IS NOT NULL AND g != ''"
                " GROUP BY g ORDER BY n DESC, g") as cur:
            groups = [[r[0], r[1]] for r in await cur.fetchall()]
        async with db.execute(
                "SELECT count(*) FROM assets WHERE json_extract(meta_json, '$.review') = 'pending'") as cur:
            pending = (await cur.fetchone())[0]
        return {"tags": tags, "groups": groups, "pending": int(pending)}

    async def related_assets(self, asset: dict[str, Any]) -> list[dict[str, Any]]:
        """Other assets made from or for ``asset``: derived from it (an mp3),
        transcribing it (``meta.media_asset_id``), the one it was made from,
        or a transcript sharing its source URL (captions). Two media files of
        one link (its video and its mp3) are separate items, not parts."""
        db = self._conn()
        aid = int(asset["asset_id"])
        async with db.execute(
                "SELECT * FROM assets WHERE asset_id != ? AND kind IN ('media','transcript') AND ("
                " json_extract(meta_json, '$.derived_from') = ?"
                " OR json_extract(meta_json, '$.media_asset_id') = ?"
                " OR (? IS NOT NULL AND source_url = ? AND (kind = 'transcript' OR ? = 'transcript'))"
                " OR asset_id = json_extract(?, '$.derived_from')"
                " OR asset_id = json_extract(?, '$.media_asset_id'))"
                " ORDER BY asset_id",
                (aid, aid, aid, asset.get("source_url"), asset.get("source_url"), asset["kind"],
                 json.dumps(asset.get("meta") or {}), json.dumps(asset.get("meta") or {}))) as cur:
            rows = await cur.fetchall()
        return [_row_to_asset(r) for r in rows]

    async def delete_assets(self, asset_ids: list[int]) -> int:
        if not asset_ids:
            return 0
        db = self._conn()
        marks = ",".join("?" * len(asset_ids))
        cur = await db.execute(
            f"DELETE FROM assets WHERE asset_id IN ({marks})",
            [int(i) for i in asset_ids])
        await db.commit()
        return cur.rowcount

    # -- bookmarks (Investigate) ------------------------------------------------

    async def add_bookmark(self, *, kind: str, key: str, name: str, url: str, note: str = "",
                           stars: int | None = None, asset_id: int | None = None) -> dict[str, Any]:
        """Save a repo or tool, or refresh a saved one (name, url, stars; the
        note only when it was empty; the item it came from only when unset).
        The bookmark."""
        if kind not in BOOKMARK_KINDS:
            raise ValueError(f"unknown bookmark kind {kind!r}")
        if not key or not name or not url:
            raise ValueError("a bookmark needs a key, a name and a url")
        db, now = self._conn(), _now()
        async with db.execute(
                "INSERT INTO bookmarks (kind, key, name, url, note, stars, asset_id, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(kind, key) DO UPDATE SET name=excluded.name, url=excluded.url,"
                "  stars=coalesce(excluded.stars, bookmarks.stars),"
                "  note=CASE WHEN bookmarks.note = '' THEN excluded.note ELSE bookmarks.note END,"
                "  asset_id=coalesce(bookmarks.asset_id, excluded.asset_id), updated_at=excluded.updated_at"
                " RETURNING bookmark_id",
                (kind, key, name, url, note or "", stars, asset_id, now, now)) as cur:
            row = await cur.fetchone()
        await db.commit()
        return await self.get_bookmark(int(row[0]))

    async def get_bookmark(self, bookmark_id: int) -> dict[str, Any] | None:
        db = self._conn()
        async with db.execute(f"SELECT {_BOOKMARK_COLS} FROM bookmarks WHERE bookmark_id = ?",
                              (int(bookmark_id),)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def get_bookmark_by_key(self, kind: str, key: str) -> dict[str, Any] | None:
        db = self._conn()
        async with db.execute(f"SELECT {_BOOKMARK_COLS} FROM bookmarks WHERE kind = ? AND key = ?",
                              (kind, key)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def list_bookmarks(self, *, q: str | None = None, kind: str | None = None, limit: int = 50,
                             offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        """Bookmarks newest first, each with ``items`` (how many library items
        carry it); ``q`` matches name, URL, note and about. (rows, total)."""
        where, args = ["1=1"], []
        if kind is not None:
            if kind not in BOOKMARK_KINDS:
                raise ValueError(f"unknown bookmark kind {kind!r}")
            where.append("kind = ?")
            args.append(kind)
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(name LIKE ? ESCAPE '\\' OR url LIKE ? ESCAPE '\\' OR note LIKE ? ESCAPE '\\'"
                         " OR coalesce(about, '') LIKE ? ESCAPE '\\')")
            args += [like] * 4
        sql_where = " AND ".join(where)
        db = self._conn()
        async with db.execute(f"SELECT count(*) FROM bookmarks WHERE {sql_where}", args) as cur:
            total = (await cur.fetchone())[0]
        async with db.execute(
                f"SELECT {_BOOKMARK_COLS} FROM bookmarks WHERE {sql_where}"
                " ORDER BY created_at DESC, bookmark_id DESC LIMIT ? OFFSET ?",
                [*args, int(limit), int(offset)]) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
        return rows, int(total)

    async def update_bookmark(self, bookmark_id: int, **cols: Any) -> dict[str, Any] | None:
        """Set ``note``, ``about``, ``stars``, ``name`` or ``url``; the updated
        bookmark, or None for an unknown id."""
        bad = set(cols) - {"note", "about", "stars", "name", "url"}
        if bad:
            raise ValueError(f"cannot update bookmark column(s): {', '.join(sorted(bad))}")
        if not cols:
            return await self.get_bookmark(bookmark_id)
        db = self._conn()
        sets = ", ".join(f"{k} = ?" for k in cols)
        cur = await db.execute(f"UPDATE bookmarks SET {sets}, updated_at = ? WHERE bookmark_id = ?",
                               (*cols.values(), _now(), int(bookmark_id)))
        await db.commit()
        return await self.get_bookmark(bookmark_id) if cur.rowcount else None

    async def delete_bookmark(self, bookmark_id: int) -> bool:
        db = self._conn()
        cur = await db.execute("DELETE FROM bookmarks WHERE bookmark_id = ?", (int(bookmark_id),))
        await db.commit()
        return cur.rowcount > 0

    async def bookmarked_keys(self, keys: list[str]) -> set[str]:
        """Which of ``keys`` are saved as bookmarks (either kind)."""
        if not keys:
            return set()
        db = self._conn()
        async with db.execute(f"SELECT key FROM bookmarks WHERE key IN ({','.join('?' * len(keys))})",
                              list(keys)) as cur:
            return {r[0] for r in await cur.fetchall()}

    async def bookmark_items(self, kind: str, key: str) -> list[dict[str, Any]]:
        """The library items that carry this repo or tool (``meta.repos``), newest first."""
        db = self._conn()
        async with db.execute(
                "SELECT DISTINCT assets.* FROM assets, json_each(assets.meta_json, '$.repos') AS j"
                " WHERE json_extract(j.value, '$.kind') = ? AND json_extract(j.value, '$.key') = ?"
                " ORDER BY assets.created_at DESC, assets.asset_id DESC", (kind, key)) as cur:
            rows = await cur.fetchall()
        return [_row_to_asset(r) for r in rows]

    # -- settings kv (global toggles like /quality) ----------------------------

    async def get_setting(self, key: str, default: str | None = None) -> str | None:
        db = self._conn()
        async with db.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
        return row[0] if row else default

    async def set_setting(self, key: str, value: str) -> None:
        db = self._conn()
        await db.execute(
            "INSERT INTO settings (key, value) VALUES (?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        await db.commit()

    async def get_json(self, key: str, default: Any = None) -> Any:
        """A JSON setting, decoded; ``default`` when unset. A stored value
        that is not JSON raises ``json.JSONDecodeError``."""
        raw = await self.get_setting(key)
        return default if raw is None else json.loads(raw)

    async def set_json(self, key: str, value: Any) -> None:
        await self.set_setting(key, json.dumps(value, ensure_ascii=False))

    # -- run_sources (append/continue) ----------------------------------------

    async def add_run_source(self, run_id: str, ref: str,
                             kind: str = "url") -> None:
        """Queue ``ref`` for the run's next pass that takes them in. A ``failed``
        or ``refused`` ref is queued again (the retry /continue tells the user
        to make), what was found then forgotten; a ``pending`` or
        ``ingested`` one is left as it is."""
        db = self._conn()
        await db.execute(
            "INSERT INTO run_sources (run_id, ref, kind, status,"
            " added_at) VALUES (?,?,?,'pending',?)"
            " ON CONFLICT(run_id, ref) DO UPDATE SET status='pending', check_json=NULL"
            " WHERE run_sources.status IN ('failed','refused')",
            (run_id, ref, kind, _now()))
        await db.commit()

    async def run_sources(self, run_id: str) -> list[dict[str, Any]]:
        """Every source added to the run, whatever became of it, oldest first;
        ``check``: what a look at it found (None: nobody looked)."""
        async with self._conn().execute("SELECT * FROM run_sources WHERE run_id = ? ORDER BY rowid", (run_id,)) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
        for r in rows:
            r["check"] = json.loads(r.pop("check_json") or "null")
        return rows

    async def set_source_check(self, run_id: str, ref: str, check: dict[str, Any] | None, *, status: str) -> bool:
        """What a look at an added source found, and the status it gives it. False when it is not there."""
        if status not in _SOURCE_STATUSES:
            raise ValueError(f"unknown source status {status!r}")
        db = self._conn()
        cur = await db.execute("UPDATE run_sources SET check_json = ?, status = ? WHERE run_id = ? AND ref = ?",
                               (json.dumps(check, ensure_ascii=False) if check else None, status, run_id, ref))
        await db.commit()
        return cur.rowcount > 0

    async def drop_run_source(self, run_id: str, ref: str) -> bool:
        """Take an added source back; one that was read stays (False), since the report may cite it."""
        db = self._conn()
        cur = await db.execute("DELETE FROM run_sources WHERE run_id = ? AND ref = ? AND status <> 'ingested'", (run_id, ref))
        await db.commit()
        return cur.rowcount > 0

    async def pending_sources(self, run_id: str) -> list[dict[str, Any]]:
        db = self._conn()
        async with db.execute(
                "SELECT * FROM run_sources WHERE run_id = ? AND"
                " status = 'pending' ORDER BY added_at, ref",
                (run_id,)) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def mark_sources(self, run_id: str, refs: list[str],
                           status: str) -> None:
        if status not in _SOURCE_STATUSES:
            raise ValueError(f"unknown source status {status!r}")
        if not refs:
            return
        db = self._conn()
        marks = ",".join("?" * len(refs))
        ingested_at = _now() if status == "ingested" else None
        await db.execute(
            f"UPDATE run_sources SET status = ?, ingested_at = ?"
            f" WHERE run_id = ? AND ref IN ({marks})",
            [status, ingested_at, run_id, *refs])
        await db.commit()


# ---------------------------------------------------------------------------
# Vault mirror — human-readable run.md next to the report files.
# ---------------------------------------------------------------------------


def mirror_run_md(run: dict[str, Any], *,
                  sources: list[dict[str, Any]] | None = None) -> Path | None:
    """Write ``run.md`` into the run's report folder (sync — call via
    ``asyncio.to_thread`` from the bot). Returns the written path, or
    None when the run has no report folder yet (e.g. quick /ask runs).
    """
    folder = run.get("report_dir")
    if not folder:
        return None
    folder_p = Path(folder)
    folder_p.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# Argus run — {run.get('topic', '(untitled)')}",
        "",
        f"- run_id: `{run.get('run_id')}`",
        f"- thread_id: `{run.get('thread_id')}`",
        f"- chat_id: `{run.get('chat_id')}`",
        f"- mode: {run.get('mode')} · length: {run.get('length')}",
        f"- status: {run.get('status')}",
        f"- created: {run.get('created_at')} · updated: {run.get('updated_at')}",
        f"- report folder: `{folder}`",
    ]
    if sources:
        lines += ["", "## Appended sources", ""]
        for s in sources:
            lines.append(f"- `{s.get('status', '?')}` — {s.get('ref', '')}")
    lines.append("")
    out = folder_p / "run.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out

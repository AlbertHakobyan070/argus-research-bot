"""Argus configuration loader. Reads secrets from .env, never hardcodes."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# Load .env from the repo root (three levels above this file).
# override=False: variables already set in the process environment win.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(_PROJECT_ROOT / ".env", override=False)


def _path_env(name: str, default: str | Path) -> Path:
    """Read a path from the environment, expanding a leading ``~``.

    ``Path("~/DS_Vault")`` is a *literal* directory called "~", so on
    macOS/Linux — where writing ``~/...`` in .env is the natural thing to
    do — an unexpanded value silently creates a "~" folder inside the
    repo instead of pointing at the home directory.
    """
    raw = os.environ.get(name) or str(default)
    return Path(raw).expanduser()


def _opt_path_env(name: str) -> Path | None:
    return _path_env(name, "") if os.environ.get(name) else None


def _bool_env(name: str, default: bool) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name}={os.environ[name]!r} is not a boolean (use true or false)")


# The origins Argus's own writers give a run: a service origin equal to one would let
# the service token see the owner's runs.
_BUILTIN_ORIGINS = ("telegram", "webapp", "bench", "live_check", "demo", "legacy")
_ORIGIN = re.compile(r"[a-z0-9_-]{1,32}")


def _hosts_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """A comma-separated list of ``host:port`` values, lower-cased; unset or blank: ``default``."""
    hosts = tuple(h.strip().lower() for h in (os.environ.get(name) or "").split(",") if h.strip())
    return hosts or default


def _origin_env(name: str, default: str) -> str:
    raw = (os.environ.get(name) or "").strip() or default
    if not _ORIGIN.fullmatch(raw) or raw in _BUILTIN_ORIGINS:
        raise ValueError(f"{name}={raw!r} must be 1-32 characters of a-z, 0-9, _ or - and not one of "
                         f"Argus's own origins ({', '.join(_BUILTIN_ORIGINS)})")
    return raw


@dataclass(frozen=True)
class Settings:
    """Resolved runtime configuration. Frozen so it can be hashed/cached."""

    freellmapi_base_url: str
    freellmapi_api_key: str
    telegram_bot_token: str
    telegram_allowed_user_id: int

    # Optional knobs (with sane defaults).
    reports_root: Path
    checkpoint_db: Path
    library_db: Path
    vault_root: Path
    media_root: Path
    transcripts_root: Path
    history_root: Path
    ffmpeg_path: str | None         # unread: media.resolve_ffmpeg reads ARGUS_FFMPEG itself

    # v4 (spec §7). These defaults are the only ones: load() falls back to
    # them. Read by the run driver (WP-E1: drain on cancel and on shutdown)
    # and the console (WP-E2). ARGUS_ENGINES_FILE / ARGUS_ENGINES_LOCAL_FILE
    # are read by the engines registry only (registry.default_paths).
    webapp_enabled: bool = True
    webapp_port: int = 8787
    media_only: bool = False                # ARGUS_MEDIA_ONLY: save and convert media, no research at all
    # Several people on one bot (guests.py)
    guests: Path | None = None              # ARGUS_GUESTS: the list of whose messages go to an Argus of their own
    inbox: Path | None = None               # ARGUS_INBOX: this is a guest's Argus (research alone); its messages come from here
    cancel_drain_timeout_s: float = 300.0   # cancel: wait this long for the drain, then task.cancel()
    shutdown_drain_s: float = 120.0         # shutdown: bound on draining every live run

    # The service token for other programs (README "API access for other programs"):
    # ARGUS_SERVICE_TOKEN unset or blank = off; a Bearer is accepted only with a Host
    # in service_hosts; the runs it starts carry service_origin.
    service_token: str = field(default="", repr=False)
    service_hosts: tuple[str, ...] = ("host.docker.internal:8787",)
    service_origin: str = "api"

    @classmethod
    def load(cls) -> "Settings":
        base = os.environ.get("FREELLMAPI_BASE_URL", "http://127.0.0.1:3001/v1")
        key = os.environ.get("FREELLMAPI_API_KEY", "")
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        # 0 (unset) is accepted here: the bot still starts, and
        # bot._allowed() then rejects every user.
        allowed = int(os.environ.get("TELEGRAM_ALLOWED_USER_ID", "0") or "0")

        # FREELLMAPI_API_KEY is not checked here: the bot must start without
        # it (media, /find). The engines registry reports a missing key at
        # startup and refuses a run that needs it (v4 spec §2.2).
        if not token or ":" not in token:
            raise RuntimeError(
                "TELEGRAM_BOT_TOKEN missing or malformed in .env "
                "(expected '<id>:<secret>' from @BotFather)."
            )

        media_only = _bool_env("ARGUS_MEDIA_ONLY", cls.media_only)
        guests, inbox = _opt_path_env("ARGUS_GUESTS"), _opt_path_env("ARGUS_INBOX")
        if media_only and (guests or inbox):
            raise ValueError("ARGUS_GUESTS and ARGUS_INBOX are for research, ARGUS_MEDIA_ONLY is for media alone: "
                             "they do not go together")

        # DS vault — the single home for everything Argus produces.
        # Directories are created lazily by the writers (media downloader,
        # report builder, mirror), NOT here: Settings.load() must stay
        # filesystem-neutral so hermetic tests / CI (no A:\ drive) work.
        vault_root = _path_env(
            "ARGUS_VAULT_ROOT",
            r"A:\DS_Vault\DS Main Vault\DS_AUA_Toolkit\Assets\Argus",
        )
        media_root = vault_root / "media"
        transcripts_root = vault_root / "transcripts"
        history_root = vault_root / "research history"

        # Reports live in the vault research-history folder by default
        # (v2 decision). ARGUS_REPORTS_ROOT still overrides for tests.
        reports_root = _path_env("ARGUS_REPORTS_ROOT", history_root)
        checkpoint_db = _path_env(
            "ARGUS_CHECKPOINT_DB", _PROJECT_ROOT / "argus_checkpoints.sqlite")
        library_db = _path_env(
            "ARGUS_LIBRARY_DB", _PROJECT_ROOT / "argus_library.sqlite")

        return cls(
            freellmapi_base_url=base.rstrip("/"),
            freellmapi_api_key=key,
            telegram_bot_token=token,
            telegram_allowed_user_id=allowed,
            reports_root=reports_root,
            checkpoint_db=checkpoint_db,
            library_db=library_db,
            vault_root=vault_root,
            media_root=media_root,
            transcripts_root=transcripts_root,
            history_root=history_root,
            ffmpeg_path=os.environ.get("ARGUS_FFMPEG") or None,
            webapp_enabled=_bool_env("ARGUS_WEBAPP_ENABLED", cls.webapp_enabled),
            media_only=media_only,
            guests=guests,
            inbox=inbox,
            webapp_port=int(os.environ.get("ARGUS_WEBAPP_PORT") or cls.webapp_port),
            cancel_drain_timeout_s=float(os.environ.get("ARGUS_CANCEL_DRAIN_TIMEOUT_S")
                                         or cls.cancel_drain_timeout_s),
            shutdown_drain_s=float(os.environ.get("ARGUS_SHUTDOWN_DRAIN_S") or cls.shutdown_drain_s),
            service_token=(os.environ.get("ARGUS_SERVICE_TOKEN") or "").strip(),
            service_hosts=_hosts_env("ARGUS_SERVICE_HOSTS", cls.service_hosts),
            service_origin=_origin_env("ARGUS_SERVICE_ORIGIN", cls.service_origin),
        )


# Convenience singleton (lazy).
_cached: Settings | None = None


def get_settings() -> Settings:
    global _cached
    if _cached is None:
        _cached = Settings.load()
    return _cached
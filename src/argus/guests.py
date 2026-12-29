"""Several people, one bot. Telegram gives a bot's messages to one program only, so the owner's Argus fetches all of them
and puts those of the people on its list (``ARGUS_GUESTS``) into a folder of each. A guest's own Argus takes them from
there (``ARGUS_INBOX``: that folder) and answers through the same bot, with a library and settings of its own."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

from telegram import Update
from telegram.request import BaseRequest

logger = logging.getLogger("argus.guests")

LOOK_S = 0.3                    # between two looks into the folder


@dataclass(frozen=True)
class Guest:
    port: int                   # of their console, on this machine
    inbox: Path


def find(listed: Path | None, user_id: int) -> Guest | None:
    """``user_id`` on the list: a line ``<telegram id> <console port> <folder>`` for each person, ``#`` starts a comment. It
    is read anew each time, so whoever is added is in at once. ``ValueError`` names a line that cannot be read and does not
    quote it: the id in it would stand in the log."""
    if listed is None:
        return None
    for n, line in enumerate(listed.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            who, port, folder = line.split(None, 2)
            who, port = int(who), int(port)
        except ValueError:
            raise ValueError(f"{listed}: line {n} is not <telegram id> <console port> <folder>") from None
        if who == user_id:
            return Guest(port, Path(folder.strip()))
    return None


class Sorter(asyncio.Queue):
    """The queue between the polling and the handlers of the owner's bot. What a guest sends goes to their folder instead,
    so no handler here ever sees it."""

    def __init__(self, listed: Path, owner: int) -> None:
        super().__init__()
        self._listed, self._owner = listed, owner

    async def put(self, item) -> None:
        # nothing in here waits: at a stop the library counts on having put all it fetched, or none of it
        if not (isinstance(item, Update) and self._handed_over(item)):
            await super().put(item)

    def _handed_over(self, update: Update) -> bool:
        user = update.effective_user
        if user is None or user.id == self._owner:
            return False
        try:
            guest = find(self._listed, user.id)
            if guest is not None:
                _write(guest.inbox, update)
        except Exception:                       # it would end the polling, for the owner, too
            logger.exception("guests: a message could not be handed over")
            return False
        return guest is not None


def _write(folder: Path, update: Update) -> None:
    # the folder belongs to the guest's program, so what lies in it is not trusted: always a new file ("x"), never one that
    # a link there leads to, and the mode goes to the open file and not to its name
    part = folder / f".{update.update_id}"
    part.unlink(missing_ok=True)                # of a start that was cut off here
    with part.open("x", encoding="utf-8") as f:
        f.write(update.to_json())
        if hasattr(os, "fchmod"):               # not on Windows
            os.fchmod(f.fileno(), 0o644)        # the guest's Argus runs as another user; the folder keeps the others out
        f.flush()
        os.fsync(f.fileno())                    # all of it on the disk before it gets its name
    part.replace(folder / f"{update.update_id}.json")


class Inbox(BaseRequest):
    """Answers ``getUpdates`` of a guest's bot from its folder as Telegram would: the ``offset`` of the next question says
    what has arrived, and only then it goes, so a program that stops in between gets it again."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._given: list[Path] = []

    @property
    def read_timeout(self) -> float | None:
        return None

    async def initialize(self) -> None:
        if not os.access(self._folder, os.R_OK | os.W_OK | os.X_OK):
            raise RuntimeError(f"ARGUS_INBOX: {self._folder} is not a folder this bot can read and empty")

    async def shutdown(self) -> None:
        pass

    async def do_request(self, url, method, request_data=None, **_timeouts) -> tuple[int, bytes]:
        asked = request_data.parameters if request_data else {}
        for path in self._given:                # and no other: after a quiet week Telegram counts on from any number
            if int(path.stem) < asked.get("offset", 0):
                path.unlink(missing_ok=True)
        until = time.monotonic() + asked.get("timeout", 0)
        while not (found := sorted(self._folder.glob("*.json"), key=lambda p: int(p.stem))) and time.monotonic() < until:
            await asyncio.sleep(LOOK_S)
        self._given = found
        return 200, b'{"ok": true, "result": [%s]}' % b",".join(p.read_bytes() for p in found)


__all__ = ["Guest", "find", "Sorter", "Inbox"]

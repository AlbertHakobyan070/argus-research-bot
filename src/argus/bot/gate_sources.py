"""The sources of a run at its approval steps: what was found or read, what the reader left out, what they added.

``GateSources`` is one reading of that, from three places: the checkpoint (what was found and read, and ``left_out``, the
choice already applied), the run's library row (``left_out_json``, the choice as the reader has it now) and the library's
``run_sources`` (what they added, each with what a look at it found). The driver (``runs.py``) holds the run, keeps the
choice and starts the drives.

A source is known by its key (``graph/choice.py``); a page and a chat button carry the key's short form, its id."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from collections import Counter
from collections.abc import Iterable
from functools import cached_property

from ..engines.urls import domain
from ..graph import choice
from ..graph.assemble import CITE_RE
from ..graph.nodes import MAX_EXTEND_ROUNDS, MAX_REVISE_ROUNDS
from ..graph.outline import usable_notes
from ..graph.research import _is_pinned
from ..graph.run_config import require
from . import additions
from .additions import Found

logger = logging.getLogger("argus.bot")
LOOKS_AT_ONCE = 3               # of one run


def refs(ids: Iterable[int]) -> str:
    return ", ".join(f"[{n}]" for n in ids)


def _line(text: str | None, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


@dataclasses.dataclass
class GateSources:
    run_id: str
    plan: bool                  # at the plan step; else at the report step or after it
    values: dict                # the checkpoint's
    out: set[str]               # the keys the reader wants left out
    mine: dict[str, dict]       # key → the ``run_sources`` row of what they added and nobody has read, with its ``src``
    looking: frozenset[str]     # the refs of those being looked at now

    @cached_property
    def read(self) -> dict[str, tuple[int, dict]]:
        """key → ``[n]`` and the page, of what the research read."""
        pages: dict[str, tuple[int, dict]] = {}
        for n, page in enumerate(self.values.get("fetched") or [], start=1):
            pages.setdefault(choice.key(page), (n, page))
        return pages

    @cached_property
    def found(self) -> dict[str, dict]:
        """key → what the search found and the links of the question itself."""
        hits: dict[str, dict] = {}
        for s in self.values.get("sources") or []:
            if not s.get("ref"):                        # one added at a step has its row
                hits.setdefault(choice.key(s), s)
        return hits

    @property
    def listed(self) -> list[dict]:
        """At the plan step: what has a tick there. One the reader added as well is among their own."""
        return [s for k, s in self.found.items() if k not in self.mine]

    @property
    def ticks(self) -> dict[str, str]:
        """id → key of every source that has a tick."""
        return {choice.short(k): k for k in (map(choice.key, self.listed) if self.plan else self.read)}

    @property
    def new(self) -> list[dict]:
        """What the reader added and the next pass reads."""
        return [r["src"] for r in self.mine.values() if r["status"] == "pending" and r["src"]]

    @property
    def unread(self) -> dict[str, dict]:
        """key → what was found and left out before the research."""
        left = self.out | set(self.values.get("left_out") or [])
        return {k: s for k, s in self.found.items() if k in left and k not in self.read and k not in self.mine}

    @cached_property
    def cited(self) -> Counter:
        """``[n]`` → how often the report rests on it: in its text, its block and its code samples."""
        md = [s.get("md") or "" for s in self.values.get("sections") or []] + [(self.values.get("analysis") or {}).get("md") or ""]
        content = self.values.get("content") or {}
        return Counter([*(int(n) for n in CITE_RE.findall("\n".join(md))),
                        *(n for e in content.get("entries") or [] for n in {x["source_id"] for x in e["evidence"]}),
                        *(s["source_id"] for s in content.get("samples") or [])])

    def _notes(self) -> list[dict]:
        return [*(self.values.get("evidence") or []), *(self.values.get("evidence_out") or [])]

    def _now_out(self) -> set[int]:
        return choice.left_ids({**self.values, "left_out": list(self.out)})

    def _moved(self) -> tuple[list[int], list[int]]:
        """The ``[n]`` left out, and those ticked again, since the report was written."""
        now, before = self._now_out(), choice.left_ids(self.values)
        return sorted(now - before), sorted(before - now)

    # -- what the reader sees

    def view(self) -> dict:
        """The list for a page, a chat card or an agent: ``sources`` (each with a tick), ``unread`` (left out before the
        research; report step), ``added`` (not read yet) and what ``apply`` would do (report step). No path of this machine."""
        if self.plan:
            listed = [self._entry(choice.key(s), s, s.get("summary")) for s in self.listed]
        else:
            notes = {n["source_id"]: n for n in self._notes()}
            listed = [{**self._entry(k, page, ((notes.get(n) or {}).get("claims") or [{}])[0].get("text")), "n": n,
                       "cited": self.cited[n], "relevance": notes[n].get("relevance") if n in notes else None}
                      for k, (n, page) in self.read.items()]
        return {"run_id": self.run_id, "gate": "plan" if self.plan else "report", "sources": listed,
                "unread": [] if self.plan else [{**self._entry(k, s, s.get("summary")), "moves": ["read"]}
                                                for k, s in self.unread.items()],
                "added": [self._added(k, r) for k, r in self.mine.items()], "apply": self.apply()}

    def _entry(self, key: str, src: dict, about: str | None = "") -> dict:
        url = src.get("url") or ""
        try:
            web = domain(url)
        except ValueError:                              # malformed: the research drops it
            web = ""
        return {"id": choice.short(key), "title": _line(src.get("title") or web or "Untitled", 160), "url": url if web else "",
                "domain": web, "about": _line(about, 240), "own": _is_pinned(src), "on": key not in self.out}

    def _added(self, key: str, row: dict) -> dict:
        src = row["src"] or {}
        if not src:
            found = Found("gone", "It is no longer in the library.", ("remove",))
        elif row["status"] == "failed":
            found = Found("failed", self._unreadable(src), ("retry", "remove"))
        elif row["ref"] in self.looking:
            found = Found("checking", "", ("remove",))
        elif not row["check"]:
            found = Found("unchecked", "Nobody has checked it; it is used as it is.", ("retry", "remove"))
        else:
            found = Found(**row["check"])
        entry = self._entry(key, {**src, "title": found.title or src.get("title") or row["ref"]})
        return {**entry, "own": True, "ref": row["ref"], "state": found.state, "why": found.why, "moves": list(found.moves),
                "fit": found.fit, "trust": found.trust}

    def moves(self, source_id: str) -> tuple[str, list[str]]:
        """The key of one that was added, or left out before the research, and what can be done with it (nothing: it is not there)."""
        key = next((k for k in (*self.mine, *self.unread) if choice.short(k) == source_id), "")
        return key, self._added(key, self.mine[key])["moves"] if key in self.mine else ["read"] if key else []

    def _unreadable(self, src: dict) -> str:
        """Why the research could not read it, from its own error line."""
        at = src.get("local_path") or src["url"]
        line = next((e for e in reversed(self.values.get("errors") or []) if at in e), "")
        why = line.partition(at)[2].removeprefix(" failed:").partition(" (rungs tried")[0].strip()
        return f"It could not be read{f': {_line(why, 160)}' if why else ''}." + ("" if src.get("local_path") else f" {additions.BLOCKED}")

    # -- what the choice comes to

    @property
    def nothing_to_read(self) -> bool:
        """At the plan step: sources were found, and neither one of them nor one of the reader's own is left."""
        return bool(self.found) and not self.new and all(k in self.out or k in self.mine for k in self.found)

    def update(self, appended: list[dict] | None = None) -> dict:
        """The state's fields for the choice; with ``appended`` those sources, too. What a look refused or the research
        could not read counts as left out until the reader says otherwise: the search may have found the same page."""
        from . import history                           # lazy: history imports runs, which imports this module
        fields: dict = {}
        left = sorted(self.out | {k for k, r in self.mine.items() if r["status"] != "pending"})
        if left != sorted(self.values.get("left_out") or []):
            fields["left_out"] = left
        if appended:                                    # last-value channel: the full list
            fields["sources"] = history.merged_sources(self.values.get("sources"), appended)
        return fields

    def still_cited(self) -> list[int]:
        """The ``[n]`` left out since the report was written that it rests on."""
        return [n for n in self._moved()[0] if self.cited[n]]

    def apply(self) -> dict | None:
        """What Apply does at the report step: the action (None: nothing), in words, and why it cannot be done (None: it can)."""
        if self.plan:
            return None
        (gone, back), new = self._moved(), len(self.new)
        aside = {n["source_id"] for n in self.values.get("evidence_out") or []}
        action = "extend" if new else "revise" if any(self.cited[n] for n in gone) or aside & set(back) else None
        if action is None:
            return {"action": None, "problem": None, "text": "Nothing has changed." if not gone + back else
                    f"Nothing in the report rests on {refs(gone + back)}, so it stays as it is."}
        does = [f"reads {new} new source{'s' * (new > 1)} into the report"] * bool(new) + [f"leaves out {refs(gone)}"] * bool(gone) + [
            f"brings {refs(back)} back in"] * bool(back)
        text = " and ".join(filter(None, (", ".join(does[:-1]), does[-1])))
        parts = (self.values.get("outline") or {}).get("sections")      # none: the report is one text (tldr, short)
        return {"action": action, "problem": self.problem(action), "text": f"{text[0].upper()}{text[1:]}. "
                f"{'The parts this changes are' if parts else 'The whole text is'} written again."}

    def rounds_left(self, action: str) -> int:
        most, used = (MAX_EXTEND_ROUNDS, "extend_rounds") if action == "extend" else (MAX_REVISE_ROUNDS, "revise_rounds")
        return most - int(self.values.get(used) or 0)

    def problem(self, action: str) -> str | None:
        """Why an Extend or a Revise cannot follow the choice, and the way on; None: it can."""
        if self.rounds_left(action) <= 0:
            return (f"This run already used its {MAX_EXTEND_ROUNDS if action == 'extend' else MAX_REVISE_ROUNDS} {action.capitalize()} "
                    f"rounds. Send the report as it is; /continue {self.run_id} then goes on with your choice.")
        fetched, least = self.values.get("fetched") or [], require(self.values).research.writer_min_relevance
        now = self._now_out()
        if usable_notes(self._notes(), fetched, least) and not usable_notes(
                [n for n in self._notes() if n["source_id"] not in now], fetched, least):
            return ("Every source the report can rest on is unticked. Please keep at least one; what you add counts once "
                    "it has been read.")
        return None


async def read(lib, run_id: str, values: dict, *, plan: bool, looking: Iterable[str] = ()) -> GateSources:
    from . import history                               # lazy: history imports runs, which imports this module
    run = await lib.get_run(run_id) if lib is not None else None
    rows = await lib.run_sources(run_id) if lib is not None else []
    srcs = {s["ref"]: s for s in await history._sources_from_refs(lib, rows)}
    done = {choice.key(f) for f in values.get("fetched") or []}
    mine = {}
    for r in rows:
        src = srcs.get(r["ref"])                        # None: its library item is gone
        key = choice.key(src) if src else r["ref"]
        if r["status"] != "ingested" and key not in done:
            mine[key] = {**r, "src": src}
    kept = json.loads((run or {}).get("left_out_json") or "null")
    out = set(values.get("left_out") or [] if kept is None else kept)
    # what is to be read is not left out, whatever was unticked before it was added
    return GateSources(run_id, plan, values, out - {k for k, r in mine.items() if r["status"] == "pending"}, mine, frozenset(looking))


async def accept(desk: GateSources, lib, s, part: dict, *, most: int) -> dict:
    """One link or note of the reader's (``additions.sort_out``) for the run: the answer to them, ``title``, ``state``
    (checking · ticked · known · refused) and ``why``, with its ``id`` and ``ref`` when it was added. ``desk`` follows."""
    from . import history                               # lazy: history imports runs, which imports this module
    link = part.get("url")
    title = _line(link if link is not None else part["name"] or (part["text"] if isinstance(part["text"], str) else ""), 80) or "Note"
    full = {"title": title, "state": "refused",
            "why": f"a run takes at most {most} of your own sources at a time; take these in first, or remove one"}
    try:
        if link is not None:
            ref = additions.address(link)
        else:
            title, text = additions.note(part["name"], part["text"])
            if len(desk.mine) >= most:
                return full
            ref = f"asset:{await additions.keep(lib, s, title, text)}"
    except ValueError as e:
        return {"title": title, "state": "refused", "why": str(e)}
    src, = await history._sources_from_refs(lib, [{"ref": ref}])
    key = choice.key(src)
    row = desk.mine.get(key)
    if key in desk.read:
        if key not in desk.out:
            return {"title": title, "state": "known", "why": "it is among the sources already"}
        desk.out.discard(key)
        return {"title": title, "state": "ticked", "why": "it was read already, and it counts again"}
    if row is not None:
        if row["status"] == "pending":
            return {"title": title, "state": "known", "why": "you have added it already"}
        ref = row["ref"]
        await lib.set_source_check(desk.run_id, ref, None, status="pending")
    elif len(desk.mine) >= most:
        return full
    else:
        await lib.add_run_source(desk.run_id, ref, kind="url" if link is not None else "asset")
    desk.out.discard(key)
    desk.mine[key] = {"ref": ref, "status": "pending", "check": None, "src": {**src, "ref": ref}}
    return {"title": title, "state": "checking", "why": "", "id": choice.short(key), "ref": ref}


_SAID = {"checking": "added", "ticked": "ticked again", "known": "in the list already", "refused": "refused"}


def told(answers: list[dict]) -> str:
    """What became of a message full of sources, in a chat's words: the counts, then every one that was not taken."""
    n = Counter(a["state"] for a in answers)
    head = ", ".join(f"{n[state]} {word}" for state, word in _SAID.items() if n[state]) or "Nothing to add"
    return "\n".join([f"{'⚠️ Nothing was added' if set(n) <= {'refused'} else '➕ ' + head}.",
                      *(f"• {a['title']}: {a['why']}." for a in answers if a["state"] == "refused")])


def look_at(h, lib, src: dict, **about) -> None:
    """Look at one added source in the background (``additions.look``; ``about``: its other arguments): what was found
    goes on its row, the model calls on the handle for the run's next state write."""
    ref = src["ref"]
    if ref in h.looks:
        h.looks[ref].cancel()
    task = h.looks[ref] = asyncio.create_task(_look(h, lib, src, about), name=f"run {h.run_id} look at {ref}")

    def ended(t: asyncio.Task) -> None:
        if h.looks.get(ref) is t:
            del h.looks[ref]
        if not t.cancelled() and t.exception() is not None:
            logger.error("run %s: what the look at %s found could not be kept", h.run_id, ref, exc_info=t.exception())

    task.add_done_callback(ended)


async def _look(h, lib, src: dict, about: dict) -> None:
    async with h.look_slots:
        try:
            found, calls = await asyncio.to_thread(additions.look, src, **about)
        except Exception as e:                          # a look that breaks never holds a source back
            logger.error("run %s: the look at %s failed", h.run_id, src["ref"], exc_info=e)
            found, calls = Found("unchecked", "It could not be checked just now, so it is used as it is.", ("retry", "remove"),
                                 src.get("title") or ""), []
    h.look_calls += calls
    await lib.set_source_check(h.run_id, src["ref"], dataclasses.asdict(found),
                               status="refused" if found.state == "refused" else "pending")


__all__ = ["GateSources", "read", "accept", "told", "look_at", "refs", "LOOKS_AT_ONCE"]

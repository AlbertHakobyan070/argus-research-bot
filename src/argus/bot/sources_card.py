"""The Sources card (``src:*``): what a run found or read, in the chat, while it waits at an approval step.

One message with a page of the list and a tick for each source, or with what the reader added and what became of it;
Approve or Apply is on it, too. The driver (``runs.py``) keeps the choice and does the work.

Callback data has the three parts of every button: ``src:<what>:<run8>``. ``f<page>`` is a page of the list, ``y<page>`` one of
the reader's own; ``f0-off-<id>``, ``f0-all`` or ``y0-<move>-<id>`` act and show that page again. All that a tap needs is in the
library and the checkpoint, so a card works after a restart."""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from . import additions, common, runs
from .common import _tg_cut
from .progress import edit_text
from .repos import _NO_PREVIEW, _e, _link

logger = logging.getLogger("argus.bot")

NS, REPLY = "src", "add_sources"        # the buttons' namespace, and the kind of reply Add waits for
PAGE = 8
_HEAD_CHARS = 900                       # of what became of a message full of links, above the list
_TAP = re.compile(r"([fy])(\d+)(?:-(on|off|all|none|use|retry|read|remove)(?:-(\w+))?)?")
_MOVES = {"use": "Use anyway", "retry": "Try again", "read": "Read it", "remove": "Remove"}
_STATES = {"checking": "⏳ Being checked…", "ok": "✅", "warned": "⚠️", "unchecked": "❔", "refused": "⛔ Not used:",
           "failed": "⛔ Not read:", "gone": "⛔"}
_ASK = ("➕ Send me what to add: links (one or many), a .md or .txt file, or a text of your own. "
        "Each one is checked first; a note of yours is read in full.")

_watched: dict[tuple[int, int], tuple[str, int, str]] = {}      # (chat, message) of a card with a look under way → what it shows
_watchers: set[asyncio.Task] = set()
_album: dict[int, tuple[str, str, int, str]] = {}               # chat → the last album added: its id, the run, the card, its head


def label(p: dict) -> str:
    """The plan card's button, from its payload."""
    n, out = len(p.get("sources") or []), len(p.get("left_out") or [])
    return ("📚 Sources" + (f": {n - out} of {n}" if out else f": {n}" if n else "")
            + (f" + {p['added']} of yours" if p.get("added") else ""))


# ---------------------------------------------------------------------------
# the card
# ---------------------------------------------------------------------------

def _short(text: str | None, n: int) -> str:
    text = text or ""
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _named(s: dict) -> str:
    title = _short(s["title"], 70)
    return f"{_link(s['url'], title)} · {_e(_short(s['domain'], 40))}" if s["url"] else f"<b>{_e(title)}</b>"


def _count(view: dict) -> str:
    mine = sum(s["state"] not in ("refused", "failed", "gone") for s in view["added"])
    return (f"📚 <b>Sources</b> · {sum(s['on'] for s in view['sources'])} of {len(view['sources'])} ticked"
            + (f" · {mine} of yours" if mine else ""))


def _facts(s: dict) -> str:
    """At the report step: what rests on it."""
    if "n" not in s:
        return ""
    cited = "not cited" if not s["cited"] else "cited once" if s["cited"] == 1 else f"cited {s['cited']} times"
    return f" · {cited}" + (f" · relevance {s['relevance']}/5" if s["relevance"] is not None else "")


def _render(view: dict, tab: str, page: int, head: str) -> tuple[str, InlineKeyboardMarkup]:
    plan, does = view["gate"] == "plan", view["apply"]
    waiting = [*view["added"], *view["unread"]]
    items = list(enumerate(view["sources"] if tab == "f" else waiting, 1))
    pages = max(1, -(-len(items) // PAGE))
    page = min(page, pages - 1)

    def button(text: str, what: str, style: str | None = None) -> InlineKeyboardButton:
        return InlineKeyboardButton(text, callback_data=f"{NS}:{what}:{view['run_id']}", style=style)

    title = _count(view) if tab == "f" else f"📥 <b>{'Added by you' if plan else 'Not read yet'}</b>"
    lines = [title + (f" · page {page + 1} of {pages}" if pages > 1 else "")]
    if tab == "f":
        lines.append("<i>One without a tick is not used.</i>")
    ticks, rows = [], []
    for i, s in items[page * PAGE:(page + 1) * PAGE]:
        if tab == "f":
            n, mark = i if plan else s["n"], "☑" if s["on"] else "☐"
            lines.append(f"<b>{n}</b> {mark} {_named(s)}{_facts(s)}")
            if s["about"]:
                lines.append(f"    <i>{_e(_short(s['about'], 110))}</i>")
            ticks.append(button(f"{mark} {n}", f"f{page}-{'off' if s['on'] else 'on'}-{s['id']}"))
        else:
            state = _STATES[s["state"]] if "state" in s else "☐ Not read: left out before the research."
            lines += [f"<b>{i}</b> {_named(s)}", f"    {state} {_e(_short(s.get('why'), 160))}".rstrip()]
            rows.append([button(f"{i} · {_MOVES[m]}", f"y{page}-{m}-{s['id']}") for m in s["moves"]])
    if not items:
        lines.append("Nothing was found." if tab == "f" else "Nothing is waiting here.")
    if does is not None:
        lines.append(f"\n⚠️ {_e(_short(does['problem'], 300))}" if does["problem"] else f"\n🔁 {_e(_short(does['text'], 300))}")
    rows += [ticks[i:i + 4] for i in range(0, len(ticks), 4)]
    rows.append([*([button("⬅ Prev", f"{tab}{page - 1}")] if page else []),
                 *([button("Next ➡", f"{tab}{page + 1}")] if page < pages - 1 else [])])
    if tab == "f":
        if len(items) > 1:
            rows.append([button("Tick all", f"f{page}-all"), button("Untick all", f"f{page}-none")])
        rows.append([button("➕ Add your own", "add"),
                     *([button(f"📥 {'Yours' if plan else 'Not read yet'} ({len(waiting)})", "y0")] if waiting else [])])
    else:
        rows.append([button("➕ Add more", "add"), button("📚 All sources", "f0")])
    go = [button("✅ Approve", "go", "success")] if plan else [
        button("🔁 Apply", "go", "success")] if does["action"] and not does["problem"] else []
    rows.append([*go, button("✖ Close", "close")])
    text = "\n".join(lines)
    if head:
        text = f"{_plain(head)}\n\n{text}"
    return text, InlineKeyboardMarkup([r for r in rows if r])


def _plain(text: str) -> str:
    """A driver's line in this card's HTML."""
    return _e(_tg_cut(text, _HEAD_CHARS).replace("`", ""))


def _closing(view: dict) -> str:
    does = view["apply"]
    return _count(view) + (f"\nNot applied to the report yet: {_e(does['text'])}" if does and does["action"] else "")


async def _put(app, chat_id: int, mid: int | None, text: str, markup: InlineKeyboardMarkup | None = None) -> int:
    """The message ``mid`` shows ``text`` (HTML), or a new one does; its id."""
    shown = {"chat_id": chat_id, "text": text, "reply_markup": markup, "parse_mode": ParseMode.HTML, "link_preview_options": _NO_PREVIEW}
    if mid is not None and await edit_text(app.bot, message_id=mid, **shown):
        return mid
    return (await app.bot.send_message(**shown)).message_id


async def _draw(app, chat_id: int, mid: int | None, run_id: str, tab: str, page: int, head: str = "") -> int:
    view = await runs.sources_view(run_id)
    if view is None:
        gone = f"📚 Run {run_id} is not waiting at an approval step, so its sources cannot be changed now."
        return await _put(app, chat_id, mid, "\n\n".join(filter(None, (_plain(head), gone))))
    return await _put(app, chat_id, mid, *_render(view, tab, page, head))


def _watch(app, chat_id: int, mid: int, run_id: str, tab: str, page: int, head: str = "") -> None:
    """The card follows the looks at what was added, on the page it shows by then."""
    key = (chat_id, mid)
    known = key in _watched
    _watched[key] = (tab, page, head)
    if not known:
        task = asyncio.create_task(_follow(app, key, run_id), name=f"run {run_id} sources card")
        _watchers.add(task)
        task.add_done_callback(_watchers.discard)


async def _follow(app, key: tuple[int, int], run_id: str) -> None:
    more, shown = True, None
    try:
        while more or _watched.get(key) is not shown:       # at the end once more: one may have ended, or begun, meanwhile
            more = await runs.look_ended(run_id)
            shown = _watched.get(key)
            if shown is None:                               # the reader closed it
                return
            if await _draw(app, *key, run_id, *shown) != key[1]:
                return                                      # its message was deleted; the new one is followed no further
    except Exception as e:                                  # the card stays as it is; a tap draws it again
        logger.warning("run %s: the sources card was not brought up to date: %s", run_id, e)
    finally:
        _watched.pop(key, None)


# ---------------------------------------------------------------------------
# taps, replies, files
# ---------------------------------------------------------------------------

async def handle_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE, action: str, run_id: str) -> None:
    app, chat_id, q = ctx.application, update.effective_chat.id, update.callback_query
    if action == "open":
        await _draw(app, chat_id, None, run_id, "f", 0)
        return
    mid = q.message.message_id if q.message is not None else None
    view = await runs.sources_view(run_id)
    out, tab, page, verb = None, "f", 0, None
    if view is None:
        _watched.pop((chat_id, mid), None)
    elif action == "close":
        _watched.pop((chat_id, mid), None)
        if common._pending_reply.get(chat_id) == (REPLY, run_id):
            del common._pending_reply[chat_id]
        await _put(app, chat_id, mid, _closing(view))
        return
    elif action == "go":
        out = await (runs.approve_plan(run_id) if view["gate"] == "plan" else runs.report_action(run_id, "apply"))
        if out.code == "started":
            _watched.pop((chat_id, mid), None)
            await _put(app, chat_id, mid, _count(view))
            return
    elif action == "add":
        out = await runs.await_sources(run_id)
        if out.code == "updated":
            await _put(app, chat_id, None, _e(_ASK))
            return
    elif tap := _TAP.fullmatch(action):
        tab, page, verb = tap[1], int(tap[2]), tap[3]
        if verb in ("on", "off", "all", "none"):
            off = {s["id"] for s in view["sources"] if not s["on"]}
            off = {"on": off - {tap[4]}, "off": off | {tap[4]}, "all": set(), "none": {s["id"] for s in view["sources"]}}[verb]
            out = await runs.choose_sources(run_id, sorted(off))
        elif verb:
            out = await runs.source_action(run_id, tap[4], verb)
    head = out.text if out is not None and out.code != "updated" else ""
    if (chat_id, mid) in _watched:
        _watched[chat_id, mid] = (tab, page, head)
    mid = await _draw(app, chat_id, mid, run_id, tab, page, head)
    if verb in ("retry", "read") or view is not None and any(s["state"] == "checking" for s in view["added"]):
        _watch(app, chat_id, mid, run_id, tab, page, head)


async def _add(app, chat_id: int, run_id: str, items: list[dict], *, mid: int | None = None, head: str = "") -> tuple[int, str]:
    """Add them and show what became of each: in a new card, or in ``mid`` below its ``head``. The card and its head."""
    out = await runs.add_sources(run_id, items)
    head = "\n".join(filter(None, (head, out.text)))
    mid = await _draw(app, chat_id, mid, run_id, "y", 0, head)
    _watch(app, chat_id, mid, run_id, "y", 0, head)
    return mid, head


async def handle_reply(update: Update, ctx: ContextTypes.DEFAULT_TYPE, chat_id: int, run_id: str, text: str) -> None:
    """The text Add waited for; the links behind its words count, too."""
    hidden = [e.url for e in update.message.entities or () if e.type == MessageEntity.TEXT_LINK]
    await _add(ctx.application, chat_id, run_id, [{"text": "\n".join([text, *hidden])}])


async def handle_file(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    """A document sent while Add waits, or with others in the album that answered it: a note, or a list of links. False:
    it is none of these. Its caption names the note; links in the caption are added beside it."""
    msg, chat_id = update.message, update.effective_chat.id
    pending, album = common._pending_reply.get(chat_id), _album.get(chat_id)
    doc = getattr(msg, "document", None)
    if doc is None:
        return False
    if album is not None and msg.media_group_id == album[0]:
        _, run_id, mid, head = album
    elif pending is not None and pending[0] == REPLY:
        del common._pending_reply[chat_id]
        run_id, mid, head = pending[1], None, ""
    else:
        return False
    app, name, caption = ctx.application, doc.file_name or "file", (msg.caption or "").strip()
    links = [p for p in additions.sort_out(caption) if "url" in p] if caption else []
    try:
        data = (bytes(additions.NOTE_MAX + 1) if (doc.file_size or 0) > additions.NOTE_MAX      # refused by its length, unread
                else bytes(await (await doc.get_file()).download_as_bytearray()))
    except Exception as e:
        logger.warning("run %s: the file %s could not be fetched: %s", run_id, name, e)
        head = "\n".join(filter(None, (head, f"⚠️ {name} could not be fetched from Telegram ({_short(str(e), 160)}). Send it again.")))
        common._pending_reply[chat_id] = (REPLY, run_id)
        mid = await _draw(app, chat_id, mid, run_id, "y", 0, head)
    else:
        if caption and not links:
            name = re.sub(r"[/\\]", "-", caption.splitlines()[0]) + Path(name).suffix
        mid, head = await _add(app, chat_id, run_id, [{"name": name, "text": data}, *links], mid=mid, head=head)
    if msg.media_group_id:
        _album[chat_id] = (msg.media_group_id, run_id, mid, head)
    return True

"""The Sources card in the chat (bot/sources_card.py): ticks page by page, links and files the reader sends, what became of
each, and the way on from there.

Taps, texts and files go through the bot's own handlers (as in test_runs_driver.py); the graph is the real one.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_sources_card.py -q
"""
from __future__ import annotations

import asyncio
import re
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.constants import ParseMode

from argus.bot import additions, common, runs, sources_card
from argus.bot import media as bot_media
from argus.bot.additions import Found
from argus.bot.common import TG_LIMIT, _tg_len
from argus.bot.research import _plan_keyboard, _report_keyboard
from argus.graph import graph as graph_mod
from argus.graph.nodes import MAX_REVISE_ROUNDS

from helpers import settle_runs
from test_gate_sources import IDS, MINE, NOTE, PAGES, _add, _looked, _on, _view, gate  # noqa: F401
from test_runs_driver import CHAT, _TAPPED, _at_plan_gate, _at_report_gate, _ctx, _edits, _reply, _snap, _tap, _update, env  # noqa: F401

CARD = 700                                              # the message a Sources card is in when it is tapped


def _buttons(card: dict) -> dict[str, str]:
    markup = card.get("reply_markup")
    return {b.text: b.callback_data for row in (markup.inline_keyboard if markup else ()) for b in row}


def _last_sent(env) -> tuple[int, dict]:                # noqa: F811
    """The newest message and its id (the stand-in counts from 100)."""
    return 99 + env.bot.send_message.await_count, env.bot.send_message.await_args.kwargs


async def _open(env, run_id: str) -> dict:              # noqa: F811
    await _tap(env, f"src:open:{run_id}")
    return _last_sent(env)[1]


async def _press(env, card: dict, label: str) -> dict:  # noqa: F811
    """A tap on one of the card's buttons, and the card as it is then."""
    await _tap(env, _buttons(card)[label], CARD)
    return _edits(env, CARD)[-1]


async def _looks(run_id: str) -> None:
    await _looked(run_id)
    await asyncio.gather(*sources_card._watchers)       # the card follows


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------

async def test_both_gate_cards_lead_to_the_sources(gate):
    run_id = await _at_plan_gate(gate)

    async def button() -> tuple[str, str]:
        return next((b.text, b.callback_data) for row in _plan_keyboard(await runs.plan_payload(run_id)).inline_keyboard
                    for b in row if "Sources" in b.text)

    assert await button() == ("📚 Sources: 3", f"src:open:{run_id}")
    await runs.choose_sources(run_id, [IDS[0]])
    await _add(run_id, {"url": MINE}, {"url": PAGES[1]})
    assert await button() == ("📚 Sources: 1 of 2 + 2 of yours", f"src:open:{run_id}"), "one it had found is the reader's own now"
    assert ("📚 Sources", "src:open:ab12cd34") in [(b.text, b.callback_data) for row in _report_keyboard("ab12cd34").inline_keyboard
                                                  for b in row]


async def test_the_card_lists_every_source_with_its_tick(gate):
    run_id = await _at_plan_gate(gate)
    card = await _open(gate, run_id)
    assert card["parse_mode"] == ParseMode.HTML and card["link_preview_options"].is_disabled
    assert "3 of 3 ticked" in card["text"]
    assert f'<b>1</b> ☑ <a href="{PAGES[0]}">Page 1</a> · s1.example\n' in card["text"] and "about 1" in card["text"]
    buttons = _buttons(card)
    assert buttons["☑ 1"] == f"src:f0-off-{IDS[0]}:{run_id}" and {"➕ Add your own", "✅ Approve", "✖ Close"} <= set(buttons)
    assert "Next ➡" not in buttons and all(len(d.encode()) <= 64 for d in buttons.values())


async def test_a_tap_unticks_and_ticks(gate):
    run_id = await _at_plan_gate(gate)
    card = await _press(gate, await _open(gate, run_id), "☑ 2")
    assert _on(await _view(run_id)) == [True, False, True] and "2 of 3 ticked" in card["text"]
    card = await _press(gate, card, "☐ 2")
    assert _on(await _view(run_id)) == [True] * 3
    card = await _press(gate, card, "Untick all")
    assert _on(await _view(run_id)) == [False] * 3 and "0 of 3 ticked" in card["text"]
    await _press(gate, card, "Tick all")
    assert _on(await _view(run_id)) == [True] * 3


async def test_a_long_list_has_pages_that_fit_a_message(gate, monkeypatch):
    many = [{"kind": "web", "title": f"{i} <Page> & more " + "x" * 200, "url": f"https://s{i}.example/{'p' * 120}?a=1&b=2",
             "summary": "It is said that *this* _matters_ & <b>that</b> too. " * 8} for i in range(1, 21)]
    monkeypatch.setattr(graph_mod, "scout_node", lambda s: {"sources": many, "search_spend": {"exa_usd": 0.0, "recency": None}})
    gate.graph = gate.app.bot_data["graph"] = graph_mod.build_graph(checkpointer=gate.graph.checkpointer)
    run_id = await _at_plan_gate(gate)
    card = await _open(gate, run_id)
    assert "page 1 of 3" in card["text"] and "&lt;Page&gt; &amp; more" in card["text"] and "?a=1&amp;b=2" in card["text"]
    assert "⬅ Prev" not in _buttons(card)
    card = await _press(gate, card, "Next ➡")
    assert "page 2 of 3" in card["text"] and "☑ 9" in _buttons(card) and "☑ 8" not in _buttons(card)
    card = await _press(gate, card, "☑ 9")
    assert "page 2 of 3" in card["text"] and "☐ 9" in _buttons(card) and "19 of 20 ticked" in card["text"]
    card = await _press(gate, card, "Next ➡")
    assert "page 3 of 3" in card["text"] and "Next ➡" not in _buttons(card)
    for edit in [_last_sent(gate)[1], *_edits(gate, CARD)]:
        assert _tg_len(edit["text"]) <= TG_LIMIT


async def test_the_card_approves_the_plan_and_says_what_goes_on(gate):
    run_id = await _at_plan_gate(gate)
    card = await _press(gate, await _open(gate, run_id), "☑ 2")
    card = await _press(gate, card, "✅ Approve")
    await settle_runs()
    assert gate.reads.passes == [(False, [PAGES[0], PAGES[2]])]
    assert _buttons(card) == {} and "2 of 3 ticked" in card["text"]


async def test_an_approve_that_is_refused_keeps_the_card(gate):
    run_id = await _at_plan_gate(gate)
    card = await _press(gate, await _open(gate, run_id), "Untick all")
    card = await _press(gate, card, "✅ Approve")
    assert "every source is unticked" in card["text"] and "☐ 1" in _buttons(card) and gate.reads.passes == []


async def test_close_leaves_one_line(gate):
    run_id = await _at_plan_gate(gate)
    card = await _press(gate, await _open(gate, run_id), "✖ Close")
    assert _buttons(card) == {} and card["text"].count("\n") == 0 and "3 of 3 ticked" in card["text"]


async def test_a_card_of_a_run_that_went_on_says_so(gate):
    run_id = await _at_plan_gate(gate)
    card = await _open(gate, run_id)
    await _at_report_gate(gate)
    await runs.approve_plan(run_id)
    await settle_runs()
    await runs.report_action(run_id, "send")
    for label in ("☑ 1", "✅ Approve", "➕ Add your own", "✖ Close"):
        after = await _press(gate, card, label)
        assert "not waiting" in after["text"] and _buttons(after) == {}, label
    await _open(gate, run_id)
    assert "not waiting" in _last_sent(gate)[1]["text"]
    assert common._pending_reply == {}


async def test_after_a_restart_the_plan_card_is_the_gates_message_again(gate):
    run_id = await _at_plan_gate(gate)
    common._inflight.clear()                            # the restart
    card = await _open(gate, run_id)
    await _press(gate, card, "☑ 2")
    await _tap(gate, f"plan:approve:{run_id}")
    await settle_runs()
    assert _edits(gate, _TAPPED)[-1]["text"].endswith("_✅ Approved — continuing._")
    assert gate.reads.passes == [(False, [PAGES[0], PAGES[2]])]


# ---------------------------------------------------------------------------
# What the reader adds
# ---------------------------------------------------------------------------

async def test_a_reply_adds_links_and_its_answer_follows_their_check(gate, monkeypatch):
    hold = threading.Event()
    found = {MINE: Found("refused", "It is about Franz Kafka.", ("use", "remove"), "Kafka", 0, 4)}
    monkeypatch.setattr(additions, "look", lambda src, **kw: (
        hold.wait(5) and found.get(src["ref"], Found("ok", "It fits.", ("remove",), "Theirs", 4, 4)), []))
    run_id = await _at_plan_gate(gate)
    await _press(gate, await _open(gate, run_id), "✖ Close")
    await _tap(gate, f"src:add:{run_id}", CARD)
    assert common._pending_reply[CHAT] == ("add_sources", run_id)
    assert ".md" in _last_sent(gate)[1]["text"]
    await _reply(gate, f"{MINE} https://b.example/y http://localhost/x")
    mid, card = _last_sent(gate)
    assert card["parse_mode"] == ParseMode.HTML and "2 added, 1 refused" in card["text"] and "http://localhost/x" in card["text"]
    assert card["text"].count("⏳") == 2 and "1 · Remove" in _buttons(card)
    hold.set()
    await _looks(run_id)
    card = _edits(gate, mid)[-1]
    assert "⏳" not in card["text"] and "http://localhost/x" in card["text"], "what was refused at once stays in sight"
    assert "Not used: It is about Franz Kafka." in card["text"] and "It fits." in card["text"]
    n = next(label for label in _buttons(card) if "Use anyway" in label)
    await _tap(gate, _buttons(card)[n], mid)
    assert [a["state"] for a in (await _view(run_id))["added"] if a["ref"] == MINE] == ["warned"]
    await _tap(gate, _buttons(card)[n.replace("Use anyway", "Remove")], mid)
    assert MINE not in [a["ref"] for a in (await _view(run_id))["added"]]
    assert common._pending_reply == {}, "one reply, one message"


async def test_a_card_opened_while_checks_run_follows_them(gate, monkeypatch):
    hold = threading.Event()
    monkeypatch.setattr(additions, "look", lambda src, **kw: (hold.wait(5) and Found("ok", "It fits.", ("remove",), "Theirs", 4, 4), []))
    run_id = await _at_plan_gate(gate)
    await runs.add_sources(run_id, [{"url": MINE}])     # from the console, or before the card was closed
    card = await _press(gate, await _open(gate, run_id), "📥 Yours (1)")
    assert "⏳ Being checked…" in card["text"]
    hold.set()
    await _looks(run_id)
    assert "It fits." in _edits(gate, CARD)[-1]["text"]


async def test_the_count_leaves_out_what_is_not_used(gate):
    gate.found = {MINE: Found("refused", "It is about Franz Kafka.", ("use", "remove"), "Kafka", 0, 4)}
    run_id = await _at_plan_gate(gate)
    await _add(run_id, {"url": MINE}, {"url": "https://b.example/y"})
    card = await _open(gate, run_id)
    assert "3 of 3 ticked · 1 of yours" in card["text"] and "📥 Yours (2)" in _buttons(card)


async def test_a_card_deleted_while_checks_run_comes_back_once(gate, monkeypatch):
    monkeypatch.setattr(sources_card, "edit_text", AsyncMock(return_value=False))      # its message is gone
    hold = [threading.Event() for _ in range(3)]
    monkeypatch.setattr(additions, "look", lambda src, **kw: (
        hold[int(src["ref"][-1])].wait(5) and Found("ok", "It fits.", ("remove",), "T", 4, 4), []))
    run_id = await _at_plan_gate(gate)
    await _tap(gate, f"src:add:{run_id}", CARD)
    await _reply(gate, "https://a.example/0 https://a.example/1 https://a.example/2")
    sent = gate.bot.send_message.await_count
    for h in hold:
        h.set()
        await runs.look_ended(run_id)
        await asyncio.sleep(0.01)
    await _looks(run_id)
    assert gate.bot.send_message.await_count == sent + 1 and sources_card._watched == {}


async def test_a_check_begun_while_the_card_is_drawn_for_the_last_time_is_followed(gate, monkeypatch):
    run_id = await _at_plan_gate(gate)
    draw, again = sources_card._draw, []

    async def drawn(app, chat_id, mid, *shown):
        done = await draw(app, chat_id, mid, *shown)
        if not again and mid is not None and not common._inflight[run_id].looks:
            again.append(True)                          # a tap on Try again comes in just now
            gate.found = {MINE: Found("warned", "Little of it fits.", ("remove",), "T", 2, 3)}
            await runs.source_action(run_id, (await _view(run_id))["added"][0]["id"], "remove")
            await runs.add_sources(run_id, [{"url": MINE}])
            sources_card._watch(app, chat_id, mid, run_id, "y", 0)
        return done

    monkeypatch.setattr(sources_card, "_draw", drawn)
    await _tap(gate, f"src:add:{run_id}", CARD)
    await _reply(gate, MINE)
    mid = _last_sent(gate)[0]
    await _looks(run_id)
    assert again and "Little of it fits." in _edits(gate, mid)[-1]["text"]


async def test_close_also_ends_the_wait_for_a_reply(gate):
    run_id = await _at_plan_gate(gate)
    card = await _open(gate, run_id)
    await _tap(gate, _buttons(card)["➕ Add your own"], CARD)
    await _press(gate, card, "✖ Close")
    assert common._pending_reply == {}


def test_the_longest_card_fits_a_message():
    s = {"title": "T" * 300, "url": "https://x.example/", "domain": "d" * 250, "id": "0" * 8, "about": "a" * 900, "on": True,
         "why": "w" * 900, "state": "refused", "moves": ["use", "retry", "remove"], "n": 1, "cited": 12, "relevance": 5}
    view = {"run_id": "ab12cd34", "gate": "report", "sources": [s] * 40, "added": [s] * 20, "unread": [],
            "apply": {"action": "revise", "problem": None, "text": "Leaves out " + ", ".join(f"[{i}]" for i in range(200))}}
    for tab in "fy":
        text, _ = sources_card._render(view, tab, 0, "• refused: " * 400)
        assert _tg_len(re.sub(r"<[^>]+>", "", text)) <= TG_LIMIT, tab


async def test_a_reply_nothing_of_which_can_be_used(gate):
    run_id = await _at_plan_gate(gate)
    await _tap(gate, f"src:add:{run_id}", CARD)
    await _reply(gate, "thanks <3")
    card = _last_sent(gate)[1]
    assert "Nothing was added" in card["text"] and "thanks &lt;3" in card["text"] and "at least" in card["text"]
    assert "➕ Add more" in _buttons(card) and (await _view(run_id))["added"] == []


async def test_links_hidden_in_a_forwarded_text_are_read(gate):
    run_id = await _at_plan_gate(gate)
    await _tap(gate, f"src:add:{run_id}", CARD)
    update = _update("This one, and that")
    update.message.entities = [SimpleNamespace(type="text_link", url=MINE), SimpleNamespace(type="bold", url=None)]
    from argus.bot import app as bot_app
    await bot_app.on_text(update, _ctx(gate))
    assert [a["ref"] for a in (await _view(run_id))["added"]] == [MINE]


def _file(name: str, data: bytes, *, size: int | None = None) -> SimpleNamespace:
    file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(data)))
    return SimpleNamespace(file_name=name, file_size=len(data) if size is None else size, get_file=AsyncMock(return_value=file))


async def _send_file(env, document, *, caption: str | None = None, album: str | None = None):    # noqa: F811
    update = _update()
    update.message = SimpleNamespace(document=document, caption=caption, media_group_id=album, message_id=5, chat_id=CHAT,
                                     reply_text=AsyncMock(), video=None, audio=None, voice=None, video_note=None)
    await bot_media.handle_file(update, _ctx(env))
    return update.message


@pytest.fixture
def files(gate, monkeypatch):                           # noqa: F811
    monkeypatch.setattr(bot_media, "get_settings", lambda: gate.settings)
    monkeypatch.setattr(bot_media, "_allowed", lambda _s, _u: True)
    return gate


async def test_a_file_sent_as_the_reply_is_a_note(files):
    run_id = await _at_plan_gate(files)
    await _tap(files, f"src:add:{run_id}", CARD)
    await _send_file(files, _file("years.md", NOTE.encode()), caption="What Kafka cost us v1.5\n(ask Ann)")
    (note,) = (await _view(run_id))["added"]
    assert note["title"] in ("What Kafka cost us v1.5", "Mine") and note["ref"].startswith("asset:")
    (asset,) = await files.lib.get_assets([int(note["ref"].removeprefix("asset:"))])
    assert (asset["platform"], asset["title"]) == ("notes", "What Kafka cost us v1.5"), "a caption names it"
    assert common._pending_reply == {}


async def test_a_file_of_links_with_links_in_its_caption(files):
    run_id = await _at_plan_gate(files)
    await _tap(files, f"src:add:{run_id}", CARD)
    await _send_file(files, _file("links.txt", b"https://a.example/1\nhttps://a.example/2"), caption=f"and {MINE}")
    assert {a["ref"] for a in (await _view(run_id))["added"]} == {"https://a.example/1", "https://a.example/2", MINE}


async def test_the_files_of_one_album_are_one_reply(files):
    run_id = await _at_plan_gate(files)
    await _tap(files, f"src:add:{run_id}", CARD)
    sent = files.bot.send_message.await_count
    await _send_file(files, _file("paper.pdf", b"%PDF"), album="g1")
    await _send_file(files, _file("a.md", NOTE.encode()), album="g1")
    await _send_file(files, _file("b.md", (NOTE + "b").encode()), album="g1")
    assert len((await _view(run_id))["added"]) == 2 and files.bot.send_message.await_count == sent + 1
    mid = _last_sent(files)[0]
    assert "a PDF is not read as a note" in _edits(files, mid)[-1]["text"], "each file's answer stays in the one card"


async def test_a_file_too_long_for_a_note_is_not_downloaded(files):
    run_id = await _at_plan_gate(files)
    await _tap(files, f"src:add:{run_id}", CARD)
    big = _file("dump.txt", b"", size=5_000_000)
    await _send_file(files, big)
    assert "at most 1 MB" in _last_sent(files)[1]["text"] and not big.get_file.await_count


async def test_a_file_that_cannot_be_fetched_is_said(files):
    run_id = await _at_plan_gate(files)
    await _tap(files, f"src:add:{run_id}", CARD)
    bad = _file("n.md", b"")
    bad.get_file.side_effect = OSError("no route")
    await _send_file(files, bad)
    card = _last_sent(files)[1]
    assert "n.md" in card["text"] and "no route" in card["text"] and "➕ Add more" in _buttons(card)
    await _send_file(files, _file("n.md", NOTE.encode()))
    assert len((await _view(run_id))["added"]) == 1 and common._pending_reply == {}, "sent again, as it says, it is added"


async def test_one_file_of_an_album_that_cannot_be_fetched_can_be_sent_again(files):
    run_id = await _at_plan_gate(files)
    await _tap(files, f"src:add:{run_id}", CARD)
    sent, bad = files.bot.send_message.await_count, _file("n.md", b"")
    bad.get_file.side_effect = OSError("no route")
    await _send_file(files, bad, album="g2")
    await _send_file(files, _file("a.md", NOTE.encode()), album="g2")
    assert files.bot.send_message.await_count == sent + 1, "the album's others stay in the one card"
    await _send_file(files, _file("n.md", (NOTE + "n").encode()))
    assert len((await _view(run_id))["added"]) == 2 and common._pending_reply == {}


async def test_a_file_nobody_asked_for_goes_to_the_library_as_ever(files):
    await _at_plan_gate(files)
    msg = await _send_file(files, _file("tool.exe", b"x"))
    assert msg.reply_text.await_args.args[0].startswith("⚠️ Not saved")


# ---------------------------------------------------------------------------
# The report step
# ---------------------------------------------------------------------------

async def test_the_report_step_shows_what_rests_on_each_and_applies_the_choice(gate):
    run_id = await _at_report_gate(gate)
    card = await _open(gate, run_id)
    assert "3 of 3 ticked" in card["text"] and "cited once" in card["text"] and "not cited" in card["text"]
    assert "Nothing has changed" in card["text"] and "🔁 Apply" not in _buttons(card)
    card = await _press(gate, card, "☑ 1")
    assert "Leaves out [1]" in card["text"] and "🔁 Apply" in _buttons(card)
    card = await _press(gate, card, "🔁 Apply")
    await settle_runs()
    assert _buttons(card) == {} and "[1]" not in (await _snap(gate, run_id)).values["sections"][0]["md"]


async def test_the_report_step_offers_what_was_left_out_before(gate):
    run_id = await _at_plan_gate(gate)
    await runs.choose_sources(run_id, [IDS[1]])
    await runs.approve_plan(run_id)
    await settle_runs()
    card = await _press(gate, await _open(gate, run_id), "📥 Not read yet (1)")
    assert "Page 2" in card["text"] and "left out before the research" in card["text"]
    card = await _press(gate, card, "1 · Read it")
    await _looks(run_id)
    assert [a["ref"] for a in (await _view(run_id))["added"]] == [PAGES[1]] and "Reads 1 new source" in card["text"]


async def test_a_choice_that_cannot_be_applied_says_what_to_do(gate):
    run_id = await _at_report_gate(gate)
    for _ in range(MAX_REVISE_ROUNDS):
        assert (await runs.report_action(run_id, "revise", feedback="shorter")).code == "started"
        await settle_runs()
    card = await _press(gate, await _open(gate, run_id), "☑ 1")
    assert "Revise rounds" in card["text"] and f"/continue {run_id}" in card["text"] and "🔁 Apply" not in _buttons(card)

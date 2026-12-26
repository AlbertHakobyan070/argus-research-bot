"""The sources of a run on its page (webapp/static/views/sources.js): what is shown, how a file is read, how ticks are saved."""
from __future__ import annotations

import base64
import json

import pytest

from argus.bot import additions
from argus.webapp import server

from test_webapp_render import _node

SOURCES_JS = (server.STATIC_DIR / "views" / "sources.js").as_uri()


def _entry(i: int, **more) -> dict:
    return {"id": f"{i:08x}", "title": f"Page {i}", "url": f"https://a{i}.example/x", "domain": f"a{i}.example",
            "about": f"About page {i}", "own": False, "on": True, **more}


def _view(gate: str = "plan", **more) -> dict:
    return {"run_id": "r0000001", "gate": gate, "sources": [], "unread": [], "added": [], "apply": None, **more}


def _html(call: str, *views) -> list[str]:
    """``call`` (JavaScript on ``m``, the module, and ``v``) for each of ``views``."""
    return _node(f"const m = await import(process.argv[1]); const all = JSON.parse(process.argv[2]);"
                 f"process.stdout.write(JSON.stringify(all.map((v) => {call})));", SOURCES_JS, json.dumps(views))


def test_the_list_gives_every_source_a_tick_and_first_shows_ten():
    view = _view(sources=[_entry(1, title='<b onclick="x">One</b>', on=False), _entry(2, own=True, url="", domain="")]
                 + [_entry(i) for i in range(3, 13)])
    short, = _html("m.listHtml(v, false)", view)
    whole, = _html("m.listHtml(v, true)", view)
    assert short.count('type="checkbox"') == 10 and "Show the other 2" in short
    assert whole.count('type="checkbox"') == 12 and "Show the other" not in whole
    assert whole.count(" checked") == 11 and 'value="00000001">' in whole, "the first one has no tick"
    assert "<b onclick" not in whole and "&lt;b onclick=&quot;x&quot;&gt;One&lt;/b&gt;" in whole
    assert whole.count("data-ext") == 11 and 'aria-label="Open Page 3"' in whole, "one without an address has no link"
    assert whole.count(">yours</span>") == 1 and "About page 3" in whole


def test_a_link_that_is_no_web_address_is_never_a_link():
    html, = _html("m.listHtml(v, true)", _view(sources=[_entry(1, url="javascript:alert(1)")]))
    assert "href" not in html and "javascript" not in html


def test_at_the_report_step_the_list_says_what_the_report_rests_on():
    html, = _html("m.listHtml(v, true)", _view("report", sources=[
        _entry(1, n=1, cited=3, relevance=4), _entry(2, n=2, cited=1, relevance=0), _entry(3, n=3, cited=0, relevance=None)]))
    for said in ("[1]</b>", "a1.example · cited 3 times · relevance 4/5", "a2.example · cited once · relevance 0/5",
                 "a3.example · not cited<"):
        assert said in html, said


@pytest.mark.parametrize("gate, said", [("plan", "Approving would read nothing"), ("report", "No source could be read")])
def test_an_empty_list_says_what_that_means(gate, said):
    html, = _html("m.listHtml(v, false)", _view(gate))
    assert said in html and "checkbox" not in html


def test_with_nothing_found_what_the_reader_added_is_still_read():
    used, refused = _html("m.listHtml(v, false)", *(_view(added=[_entry(1, state=state, why="", moves=[])])
                                                     for state in ("checking", "refused")))
    assert "Only what you added is read" in used and "Approving would read nothing" in refused


def test_what_the_reader_added_shows_its_state_the_reason_and_the_moves():
    added = [_entry(1, own=True, ref="https://a1.example/x", state="checking", why="", moves=["remove"], fit=None, trust=None),
             _entry(2, own=True, ref="asset:4", url="", domain="", state="refused", why="It is <i>not</i> about the question.",
                    moves=["use", "remove"], fit=0, trust="ok")]
    html, none = _html("m.ownHtml(v)", _view(added=added), _view())
    assert none == ""
    assert "Added by you" in html and "Being checked" in html and "a1.example" in html
    assert "Not used" in html and "Your note" in html and "It is &lt;i&gt;not&lt;/i&gt; about the question." in html
    assert [html.count(f'data-move="{m}" data-id="{i}"') for m, i in (
        ("remove", "00000001"), ("use", "00000002"), ("remove", "00000002"), ("use", "00000001"))] == [1, 1, 1, 0]
    assert 'aria-label="Use anyway: Page 2"' in html


def test_at_the_report_step_what_was_left_out_before_the_research_can_be_read():
    html, = _html("m.ownHtml(v)", _view("report", unread=[_entry(7, on=False, moves=["read"])]))
    assert "Not read yet" in html and "Left out before the research" in html
    assert 'data-move="read" data-id="00000007"' in html and "Read it" in html


def test_apply_has_a_button_only_when_it_can_be_done():
    same, stays, does, cannot, plan = _html("m.applyHtml(v)", *[
        {"action": None, "problem": None, "text": "Nothing has changed."},
        {"action": None, "problem": None, "text": "Nothing in the report rests on [2], so it stays as it is."},
        {"action": "revise", "problem": None, "text": "Leaves out [1]. The parts this changes are written again."},
        {"action": "revise", "problem": "Every source <all> is unticked.", "text": "Leaves out [1]."}, None])
    assert plan == "" and "Nothing has changed." in same and "rests on [2]" in stays
    assert "Leaves out [1]" in does and "data-apply" in does
    assert "&lt;all&gt;" in cannot and 'data-kind="trap"' in cannot
    assert not [h for h in (same, stays, cannot) if "data-apply" in h]


# --- a file of the reader's --------------------------------------------------

def _files(*files) -> dict:
    """``notesOf`` for ``(name, bytes)``; a size instead of bytes: a file that tells when it is opened."""
    return _node("""
        const m = await import(process.argv[1]); const opened = [];
        const files = JSON.parse(process.argv[2]).map(([name, data]) => (typeof data === "number"
          ? { name, size: data, arrayBuffer: async () => { opened.push(name); throw new DOMException("gone", "NotReadableError"); } }
          : Object.assign(new Blob([Buffer.from(data, "base64")]), { name })));
        process.stdout.write(JSON.stringify({ ...(await m.notesOf(files)), opened }));
    """, SOURCES_JS, json.dumps([[n, d if isinstance(d, int) else base64.b64encode(d).decode()] for n, d in files]))


def test_a_note_is_read_as_the_chat_reads_it():
    text = "Größe: 5 µm\r\nпример — 例\n" * 20
    data = [text.encode(), b"\xef\xbb\xbf" + text.encode(), b"\xff\xfe" + text.encode("utf-16-le"), b"\xfe\xff" + text.encode("utf-16-be")]
    got = _files(*((f"note {i}.MD", d) for i, d in enumerate(data)))
    assert got["why"] == [] and [i["name"] for i in got["items"]] == [f"note {i}.MD" for i in range(4)]
    assert [i["text"] for i in got["items"]] == [additions.note("a.md", d)[1] for d in data] == [text] * 4


def test_a_file_that_cannot_be_read_says_why_and_stops_no_other():
    got = _files(("old.txt", "Größe".encode("latin-1")), ("good.md", b"A note of mine."), ("away.md", 20), ("big.txt", 9_000_000),
                 ("last.md", b"Another note of mine."))
    assert [i["name"] for i in got["items"]] == ["good.md", "last.md"]
    assert [w.partition(":")[0] for w in got["why"]] == ["old.txt", "away.md", "big.txt"]
    assert "UTF-8" in got["why"][0] and "could not open it" in got["why"][1] and "1 MB" in got["why"][2]
    assert got["opened"] == ["away.md"], "one that is too large is not opened"


def test_another_kind_of_file_is_not_opened_the_server_says_what_to_do():
    got = _files(("paper.pdf", 90_000_000), ("photo.jpg", 12), ("good.md", b"A note of mine."))
    assert got["opened"] == [] and got["why"] == []
    assert got["items"][:2] == [{"name": "paper.pdf", "text": ""}, {"name": "photo.jpg", "text": ""}]
    for item in got["items"][:2]:
        with pytest.raises(ValueError, match="link|save its text"):
            additions.note(item["name"], item["text"])


# --- saving the ticks --------------------------------------------------------

@pytest.mark.parametrize("asked", ["before the save", "during the save"])
def test_a_list_from_before_a_saved_tick_does_not_undo_it(asked):
    """While something is being checked, the page asks for the list again and again, and answers can overtake each other."""
    view = _view(sources=[_entry(1), _entry(2)], added=[_entry(3, state="checking", why="", moves=[])])
    got = _node("""
        const [view, asked] = JSON.parse(process.argv[2]);
        const wait = new Map(); let timers = 0;
        globalThis.setTimeout = (fn, ms) => { wait.set(++timers, [ms, fn]); return timers; };
        globalThis.clearTimeout = (id) => { wait.delete(id); };
        const fire = (ms) => { const [id, [, fn]] = [...wait].find(([, [m]]) => m === ms); wait.delete(id); fn(); };
        const settle = () => new Promise((r) => { setImmediate(r); });
        const calls = [];
        globalThis.fetch = (path, { method, body }) => new Promise((r) => {
          calls.push({ method, left: body && JSON.parse(body).left_out, answer: async (data) => {
            r(new Response(JSON.stringify(data), { headers: { "Content-Type": "application/json" } })); await settle(); } });
        });
        globalThis.window = { UI: { init() {} } }; globalThis.location = { hash: "" };
        const part = () => ({ setAttribute() {}, addEventListener() {}, querySelector: part });
        const parts = {}, on = {};
        const slot = { isConnected: true, querySelector: (q) => (parts[q] ??= part()), addEventListener: (type, fn) => { on[type] = fn; } };
        const m = await import(process.argv[1]);
        (await import(new URL("../auth.js", process.argv[1]))).takeLaunchParams();

        const as = (...off) => ({ ...view, sources: view.sources.map((x) => ({ ...x, on: !off.includes(x.id) })) });
        const [one, two] = view.sources.map((x) => x.id);
        const untick = (id) => on.change({ target: { matches: () => true, checked: false, value: id } });
        const s = { id: "r0000001", data: { run: { awaiting: "plan" } } };
        const shown = m.showSources(s, slot, () => {});
        await calls[0].answer(as()); await shown;
        if (asked === "before the save") fire(2500);
        untick(one); fire(800); await settle();
        if (asked === "during the save") fire(2500);
        const save = calls.find((c) => c.method === "PUT"), old = calls.slice(1).find((c) => c.method === "GET");
        await save.answer({ sources: as(one) }); await old.answer(as());
        const polls = [...wait.values()].filter(([ms]) => ms === 2500).length;
        untick(two); fire(800); await settle();
        process.stdout.write(JSON.stringify({ saved: calls.filter((c) => c.method === "PUT").map((c) => c.left), polls }));
    """, SOURCES_JS, json.dumps([view, asked]))
    assert got == {"saved": [["00000001"], ["00000001", "00000002"]], "polls": 1}, "and the page goes on asking"


def test_ticks_are_saved_one_request_at_a_time_and_none_is_lost():
    got = _node("""
        const m = await import(process.argv[1]);
        const later = (ms) => new Promise((r) => setTimeout(r, ms));
        let ticks = 0, ok = true, running = 0, most = 0, answer; const sent = [], out = {};
        const saver = m.saver(async () => {
          sent.push(ticks); running += 1; most = Math.max(most, running);
          await new Promise((r) => { answer = r; }); running -= 1; return ok;
        }, 10);
        const tap = () => { ticks += 1; saver.tap(); };
        out.nothing = await saver.flush();                      // nothing was tapped: nothing is sent
        tap(); tap(); tap(); await later(40);                   // three quick taps: one request
        out.quick = [...sent];
        tap(); const flushed = saver.flush(); await later(20);  // a tap while it is on its way, and Approve at once
        out.during = [...sent, saver.waiting];
        answer(); await later(5); answer();                     // the first is answered, then the one for the last tap
        out.flushed = await flushed; out.all = [...sent]; out.left = saver.waiting;
        ok = false; tap(); const failed = saver.flush(); await later(5); answer();
        out.failed = await failed; out.kept = saver.waiting;    // not saved: it is still to be saved
        ok = true; const again = saver.flush(); await later(5); answer();
        out.again = await again; out.end = [...sent]; out.most = most;
        process.stdout.write(JSON.stringify(out));
    """, SOURCES_JS)
    assert got == {"nothing": True, "quick": [3], "during": [3, True], "flushed": True, "all": [3, 4], "left": False,
                   "failed": False, "kept": True, "again": True, "end": [3, 4, 5, 5], "most": 1}

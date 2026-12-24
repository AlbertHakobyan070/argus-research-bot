"""An old report whose files are asked for again: ``tools.refresh_report`` writes the formulas
of report.md in the canonical form and draws them in report.pdf, and leaves everything else as
it was. The chat's ``/report`` and the report gate's Send go through it (the console's Send:
``test_webapp_api.py``)."""
from __future__ import annotations

import os
import time
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

import pypdf
import pytest
from pypdf.annotations import FreeText

from argus import tools
from argus.bot import history, runs
from test_runs_driver import CHAT, _at_report_gate, _ctx, _sent, _service_start, _settled, _update, env  # noqa: F401

TOPIC = "Double machine learning"
OLD = ("# Double machine learning\n\n> **Note:** mine, `\\(code\\)`\n\nThe score \\(\\psi(W;\\theta)\\) is orthogonal [1].\n\n"
       "$$\n\\hat\\theta = \\frac{1}{n}\\sum_i \\psi_i\n$$\n[2]\n\nIt costs $5, then $7.  \n\n\n* my own note\n")
NEW = ("# Double machine learning\n\n> **Note:** mine, `\\(code\\)`\n\nThe score $\\psi(W;\\theta)$ is orthogonal [1].\n\n"
       "$$\\hat\\theta = \\frac{1}{n}\\sum_i \\psi_i$$ [2]\n\nIt costs $5, then $7.  \n\n\n* my own note\n")


@pytest.fixture
def drawn(monkeypatch) -> list[str]:
    """The LaTeX of every formula a PDF draws, in order."""
    from argus import pdf_formulas
    seen, outlines = [], pdf_formulas.Drawn.outlines
    monkeypatch.setattr(pdf_formulas.Drawn, "outlines",
                        lambda self, *a: seen.append(self.formula.tex) or outlines(self, *a))
    return seen


def _saved(folder, md: str, *, newline: str = "\r\n"):
    folder.mkdir(exist_ok=True)
    (folder / "report.md").write_bytes(md.replace("\n", newline).encode())
    (folder / "report.pdf").write_bytes(b"%PDF-1.4\n% ReportLab, as an older Argus used it\n%%EOF\n")
    return folder


def _files(folder) -> dict:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}


@pytest.mark.parametrize("newline", ["\r\n", "\n"])
def test_an_old_report_gets_its_formulas_written_and_drawn(tmp_path, drawn, newline):
    _saved(tmp_path, OLD, newline=newline)
    assert tools.refresh_report(tmp_path, title=TOPIC) == []
    assert (tmp_path / "report.md").read_bytes() == NEW.replace("\n", newline).encode(), "only the maths, line ends kept"
    assert drawn == [r"\psi(W;\theta)", r"\hat\theta = \frac{1}{n}\sum_i \psi_i"]
    assert pypdf.PdfReader(tmp_path / "report.pdf").metadata.title == TOPIC
    assert sorted(_files(tmp_path)) == ["report.md", "report.pdf"], "nothing left beside them"


def test_a_second_request_changes_nothing(tmp_path, drawn):
    tools.refresh_report(_saved(tmp_path, OLD), title=TOPIC)
    before = _files(tmp_path)
    drawn.clear()
    assert tools.refresh_report(tmp_path, title=TOPIC) == [] and _files(tmp_path) == before and drawn == []


@pytest.mark.parametrize("new", [NEW, NEW + "\nHere ⊙ is the product.\n", "# A sign\n\nHere ⊙ is the product.\n"])
def test_a_new_reports_pdf_is_not_rendered_again(tmp_path, drawn, new):
    (tmp_path / "report.md").write_text(new, encoding="utf-8")
    tools.markdown_to_pdf(new, str(tmp_path / "report.pdf"), title=TOPIC)
    before = _files(tmp_path)
    drawn.clear()
    assert tools.refresh_report(tmp_path, title=TOPIC) == [] and _files(tmp_path) == before and drawn == []


def test_a_report_without_formulas_keeps_its_files(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "markdown_to_pdf", lambda *a, **k: pytest.fail("rendered"))
    before = _files(_saved(tmp_path, "# Money\n\nFrom $5 to $7, `$x$` in code, \\[a note\\].\n"))
    assert tools.refresh_report(tmp_path, title="Money") == [] and _files(tmp_path) == before
    viewer = pypdf.PdfWriter()
    viewer.add_blank_page(100, 100)
    viewer.add_metadata({"/Keywords": "money"})
    viewer.write(tmp_path / "report.pdf")
    before = _files(tmp_path)
    assert tools.refresh_report(tmp_path, title="Money") == [] and _files(tmp_path) == before, "its keywords are not ours"


def test_the_pdf_is_drawn_when_it_is_asked_for(tmp_path, drawn):
    pdf = _files(_saved(tmp_path, OLD))["report.pdf"]
    tools.refresh_report(tmp_path, title=TOPIC, pdf=False)
    files = _files(tmp_path)
    assert files["report.md"][0] == NEW.replace("\n", "\r\n").encode() and files["report.pdf"] == pdf and drawn == []
    tools.refresh_report(tmp_path, title=TOPIC)                      # report.md is canonical, its PDF is still the old one
    assert len(drawn) == 2 and _files(tmp_path)["report.md"] == files["report.md"]


@pytest.mark.parametrize("mine", [r"\(\eta_0\)", r"$\eta_0$"])
def test_a_formula_added_by_hand_reaches_the_pdf(tmp_path, drawn, mine):
    tools.refresh_report(_saved(tmp_path, OLD), title=TOPIC)
    with (tmp_path / "report.md").open("a", encoding="utf-8", newline="") as f:
        f.write(f"\r\nMine: {mine}.\r\n")
    drawn.clear()
    tools.refresh_report(tmp_path, title=TOPIC)
    assert drawn[-1:] == [r"\eta_0"] and (tmp_path / "report.md").read_bytes().endswith(b"Mine: $\\eta_0$.\r\n")


def test_an_edit_made_while_the_pdf_is_rendered_stays(tmp_path, monkeypatch):
    def slow(md_text, pdf_path, *, title):
        with (tmp_path / "report.md").open("a", encoding="utf-8", newline="") as f:
            f.write("Typed meanwhile.\r\n")
        with open(pdf_path, "wb") as f:
            f.write(b"%PDF new")
        return []

    monkeypatch.setattr(tools, "markdown_to_pdf", slow)
    tools.refresh_report(_saved(tmp_path, OLD), title=TOPIC)
    assert (tmp_path / "report.md").read_bytes() == NEW.replace("\n", "\r\n").encode() + b"Typed meanwhile.\r\n"


def test_an_edit_saved_while_the_formulas_are_written_is_not_lost(tmp_path, monkeypatch):
    """An editor saves report.md after it was read: that text stands, and the next request formats it."""
    def slow(text, _autoformat=tools.autoformat):
        if "meanwhile" not in text:
            (tmp_path / "report.md").write_bytes(OLD.encode() + b"Typed \\(\\eta_0\\) meanwhile.\n")
        return _autoformat(text)

    pdf = _files(_saved(tmp_path, OLD))["report.pdf"]
    monkeypatch.setattr(tools, "autoformat", slow)
    with pytest.raises(RuntimeError, match="report.md was saved by another program"):
        tools.refresh_report(tmp_path, title=TOPIC)
    after = _files(tmp_path)
    assert after["report.md"][0].endswith(b"meanwhile.\n") and after["report.pdf"] == pdf and len(after) == 2
    tools.refresh_report(tmp_path, title=TOPIC)
    assert (tmp_path / "report.md").read_bytes() == NEW.encode() + b"Typed $\\eta_0$ meanwhile.\n"


def test_a_formula_taken_out_by_hand_leaves_the_pdf_too(tmp_path, drawn):
    tools.refresh_report(_saved(tmp_path, "The score \\(\\psi\\) is mine.\n"), title=TOPIC)
    (tmp_path / "report.md").write_bytes(b"The score is mine.\r\n")
    assert tools.refresh_report(tmp_path, title=TOPIC) == [] and drawn == [r"\psi"]
    assert "psi" not in "".join(page.extract_text() for page in pypdf.PdfReader(tmp_path / "report.pdf").pages)
    before = _files(tmp_path)
    assert tools.refresh_report(tmp_path, title=TOPIC) == [] and _files(tmp_path) == before


@pytest.mark.parametrize("appended", [False, True])             # a viewer saves the file anew, or appends what it changed
def test_a_pdf_with_the_readers_own_notes_stays_beside_the_new_one(tmp_path, appended):
    pdf = _saved(tmp_path, OLD) / "report.pdf"
    tools.markdown_to_pdf("As an older Argus rendered it.\n", str(pdf), title=TOPIC)
    viewer = pypdf.PdfWriter(pdf, incremental=appended)
    viewer.add_annotation(0, FreeText(text="mine", rect=(50, 50, 200, 90)))
    viewer.write(pdf)
    mine = pdf.read_bytes()
    tools.refresh_report(tmp_path, title=TOPIC)
    [kept] = tmp_path.glob("report-*.pdf")
    assert kept.read_bytes() == mine and tools._keywords(pdf)[0].startswith("formulas drawn")
    before = _files(tmp_path)
    assert tools.refresh_report(tmp_path, title=TOPIC) == [] and _files(tmp_path) == before


def test_notes_saved_while_the_old_pdf_is_put_aside_are_not_lost(tmp_path, monkeypatch):
    pdf = _saved(tmp_path, OLD) / "report.pdf"
    pdf.write_bytes(b"%PDF-1.7 with notes")

    def slow(path, data, write=Path.write_bytes):
        write(path, data)
        write(pdf, b"%PDF-1.7 with one more note")

    with monkeypatch.context() as m, pytest.raises(RuntimeError, match="report.pdf was saved by another program"):
        m.setattr(Path, "write_bytes", slow)
        tools.refresh_report(tmp_path, title=TOPIC)
    assert pdf.read_bytes() == b"%PDF-1.7 with one more note"
    tools.refresh_report(tmp_path, title=TOPIC)
    assert b"%PDF-1.7 with one more note" in [kept.read_bytes() for kept in tmp_path.glob("report-*.pdf")]


def test_the_old_pdf_is_not_written_through_a_link_in_its_place(tmp_path):
    pdf, other = _saved(tmp_path / "run", OLD) / "report.pdf", tmp_path / "other"
    pdf.write_bytes(b"%PDF-1.7 with notes")
    other.write_bytes(b"another file")
    aside = pdf.with_name(time.strftime("report-%Y%m%d_%H%M%S.pdf", time.localtime(pdf.stat().st_mtime)))
    os.link(other, aside)               # a hard link: a symbolic one needs rights on Windows
    tools.refresh_report(pdf.parent, title=TOPIC)
    assert other.read_bytes() == b"another file" and aside.read_bytes() == b"%PDF-1.7 with notes"


def test_a_missing_file_is_not_made_up(tmp_path, drawn):
    assert tools.refresh_report(tmp_path, title=TOPIC) == [] and _files(tmp_path) == {}
    _saved(tmp_path, OLD)
    (tmp_path / "report.pdf").unlink()
    tools.refresh_report(tmp_path, title=TOPIC)
    assert sorted(_files(tmp_path)) == ["report.md"] and drawn == []


def test_a_failed_render_leaves_the_old_pdf_whole(tmp_path, monkeypatch):
    def half(md_text, pdf_path, *, title):
        with open(pdf_path, "wb") as f:
            f.write(b"%PDF half")
        raise ValueError("no room")

    before = _files(_saved(tmp_path, OLD))
    monkeypatch.setattr(tools, "markdown_to_pdf", half)
    with pytest.raises(ValueError, match="no room"):
        tools.refresh_report(tmp_path, title=TOPIC)
    after = _files(tmp_path)
    assert sorted(after) == sorted(before) and after["report.pdf"] == before["report.pdf"]
    assert after["report.md"][0] == NEW.replace("\n", "\r\n").encode(), "report.md has its formulas all the same"


@pytest.mark.parametrize("linked", ["report.md", "report.pdf"])
def test_a_report_file_that_is_a_link_is_left_alone(tmp_path, monkeypatch, drawn, linked):
    """It may lead out of the folder that the caller has checked."""
    before = _files(_saved(tmp_path, OLD))
    monkeypatch.setattr(Path, "is_symlink", lambda path: path.name == linked)     # a real one needs rights on Windows
    with pytest.raises(RuntimeError, match=f"{linked} is a link to another file"):
        tools.refresh_report(tmp_path, title=TOPIC)
    assert _files(tmp_path) == before and drawn == []


@pytest.mark.parametrize("held", ["report.md", "report.pdf"])
def test_a_file_another_program_holds_is_named(tmp_path, monkeypatch, held):
    def replace(src, dst, _replace=os.replace):
        if dst.name == held:
            raise PermissionError(13, "Access is denied")
        _replace(src, dst)

    before = _files(_saved(tmp_path, OLD))
    monkeypatch.setattr(tools.os, "replace", replace)
    with pytest.raises(PermissionError, match=rf"{held} could not be replaced.*open in another program"):
        tools.refresh_report(tmp_path, title=TOPIC)
    after = _files(tmp_path)
    assert sorted(after) == sorted(before) and after[held] == before[held] and after["report.pdf"] == before["report.pdf"]


def test_what_the_pdf_cannot_draw_is_returned(tmp_path, drawn):
    problems = tools.refresh_report(_saved(tmp_path, "So \\(a \\nosuchcommand b\\), \\(θ \\nosuchtoo\\).\n"), title=TOPIC)
    assert ["nosuchcommand" in problems[0], "nosuchtoo" in problems[1], len(problems)] == [True, True, 2]
    drawn.clear()
    assert tools.refresh_report(tmp_path, title=TOPIC) == problems and drawn == [], "each time the PDF is sent"


def test_a_formula_set_apart_by_hand_reaches_the_pdf(tmp_path, drawn):
    """The same LaTeX, now displayed: another drawing."""
    (tmp_path / "report.md").write_text("So $x = 1$ holds.\n", encoding="utf-8")
    tools.markdown_to_pdf("So $x = 1$ holds.\n", str(tmp_path / "report.pdf"), title=TOPIC)
    drawn.clear()
    assert tools.refresh_report(tmp_path, title=TOPIC) == [] == drawn
    (tmp_path / "report.md").write_text("So\n\n$$x = 1$$\n\nholds.\n", encoding="utf-8")
    assert tools.refresh_report(tmp_path, title=TOPIC) == [] and drawn == ["x = 1"]


# --- the chat -----------------------------------------------------------------

async def _done(env, md: str = OLD) -> str:
    """A finished run whose report an older Argus built, its files in ``env``'s folder."""
    run_id = await _at_report_gate(env)
    assert (await runs.report_action(run_id, "send")).code == "delivered"
    folder = _saved(env.tmp_path / "report", md)
    cfg = {"configurable": {"thread_id": f"tg:{CHAT}:{run_id}"}}
    await env.graph.aupdate_state(cfg, {"report_paths": {"folder": str(folder), "md": str(folder / "report.md"),
                                                         "pdf": str(folder / "report.pdf")}}, as_node="deliver")
    for sent in (env.bot.send_document, env.bot.send_message, env.bot.do_api_request):
        sent.reset_mock()
    return run_id


async def _report(env, *args) -> str:
    """``/report``: the text it answered with, in the reply or the chat ("" for none)."""
    update = _update()
    await history.report_cmd(update, _ctx(env, args))
    return "\n".join([str(c.args[0]) for c in update.message.reply_text.await_args_list] + _sent(env))


async def test_report_sends_a_finished_report_again_with_its_formulas(env, drawn):
    env.bot.do_api_request = AsyncMock(return_value={"message_id": 5})
    run_id = await _done(env)
    row = await env.lib.get_run(run_id)
    assert await _report(env, run_id[:5]) == "", "the report is the answer"
    [rich] = [c for c in env.bot.do_api_request.await_args_list if c.args[0] == "sendRichMessage"]
    assert "Double machine learning" in rich.kwargs["api_kwargs"]["rich_message"]["html"]
    md, pdf = [c.kwargs for c in env.bot.send_document.await_args_list]
    assert (md["filename"], md["chat_id"], md["document"]) == ("report.md", CHAT, NEW.replace("\n", "\r\n").encode())
    assert pdf["filename"] == "report.pdf" and pypdf.PdfReader(BytesIO(pdf["document"])).metadata.title == "topic"
    assert len(drawn) == 2
    assert await env.lib.get_run(run_id) == row, "the run itself does not move"


async def test_report_sends_a_quiet_runs_report_too(env):
    """``notify_chat`` off keeps what the run itself would post away, not the answer to a command."""
    out = await _service_start(notify_chat=False, auto_approve_plan=True, auto_send_report=True)
    await _settled(env, out.run_id, "done")
    _saved(env.tmp_path / "report", OLD)
    assert not env.bot.send_document.await_count and not _sent(env)
    await _report(env, out.run_id)
    assert [c.kwargs["filename"] for c in env.bot.send_document.await_args_list] == ["report.md"]       # this run's PDF is None


async def test_the_gates_send_brings_an_old_report_up_to_date(env, drawn):
    run_id = await _at_report_gate(env)
    _saved(env.tmp_path / "report", OLD)
    assert (await runs.report_action(run_id, "send")).code == "delivered"
    [md] = [c.kwargs for c in env.bot.send_document.await_args_list]            # this run's PDF is None
    assert md["document"] == NEW.replace("\n", "\r\n").encode() and "✅ Delivered." in _sent(env)


def _linked_out(inside: Path, outside: Path) -> Path:
    """A report's folder moved out of the reports folder, a link in its place. A folder's needs no rights on Windows."""
    inside.rename(outside)
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside), str(inside))
    else:
        inside.symlink_to(outside)
    return outside


async def test_the_gates_send_changes_no_report_outside_the_reports_folder(env, drawn, tmp_path_factory):
    run_id = await _at_report_gate(env)
    _saved(env.tmp_path / "report", OLD)
    outside = _linked_out(env.tmp_path / "report", tmp_path_factory.mktemp("elsewhere") / "report")
    before = _files(outside)
    assert (await runs.report_action(run_id, "send")).code == "delivered"
    assert _files(outside).items() >= before.items() and "outside the reports folder" in "\n".join(_sent(env))
    assert [c.kwargs["document"] for c in env.bot.send_document.await_args_list] == [before["report.md"][0]], "sent all the same"


async def test_formulas_that_cannot_be_brought_up_to_date_hold_no_report_back(env, monkeypatch):
    run_id = await _done(env)
    monkeypatch.setattr(runs, "refresh_report", lambda *a, **k: (_ for _ in ()).throw(PermissionError("it is open")))
    said = await _report(env, run_id)
    assert "it is open" in said and "could not all be brought up to date" in said and "as they are now" in said
    assert [c.kwargs["filename"] for c in env.bot.send_document.await_args_list] == ["report.md", "report.pdf"]


async def test_report_says_what_it_cannot_send(env):
    assert "Usage: /report" in await _report(env)
    assert "No unique run matches 'zz'" in await _report(env, "zz")
    run_id = await _done(env)
    (env.tmp_path / "report" / "report.md").unlink()
    assert "has no report" in await _report(env, run_id)
    assert not env.bot.send_document.await_count


async def test_report_sends_nothing_from_outside_the_reports_folder(env, tmp_path_factory):
    """The console's Send has the same rule."""
    run_id = await _done(env)
    outside = _linked_out(env.tmp_path / "report", tmp_path_factory.mktemp("elsewhere") / "report")
    before = _files(outside)
    assert "outside the reports folder" in await _report(env, run_id)
    assert not env.bot.send_document.await_count and _files(outside) == before


async def test_report_names_a_formula_the_pdf_shows_as_source(env):
    run_id = await _done(env, "So \\(a \\nosuchcommand b\\).\n")
    assert "nosuchcommand" in await _report(env, run_id) and env.bot.send_document.await_count == 2


async def test_report_answers_only_its_owner(env, monkeypatch):
    run_id = await _done(env)
    monkeypatch.setattr(history, "_allowed", lambda _s, _u: False)
    assert await _report(env, run_id) == "Unauthorized." and not env.bot.send_document.await_count

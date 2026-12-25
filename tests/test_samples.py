"""Code samples (graph/samples.py, the content step): the lines come from a page that was read, word for
word; a model only says which, and what they show.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_samples.py -q
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import pypdfium2 as pdfium

from argus import llm
from argus.bot.rich import report_html
from argus.graph import samples
from argus.graph.compose import SECTION_SYSTEM
from argus.graph.content import FILL_SYSTEMS, PLAN_SYSTEM, content_node
from argus.graph.panel import GROUNDING_SYSTEM
from argus.tools import markdown_to_pdf

from helpers import fake_llm, judge_reply, make_run_config
from test_cut_not_flag import _report, _state as _cut_state
from test_glance_report import _compose_state, _content, _prompts

FENCED = """# Lion

Install it first.

```bash
$ pip install lion-pytorch
```

Then use it like any optimizer; it takes a smaller learning rate = less noise.

```python
from lion_pytorch import Lion

opt = Lion(
    model.parameters(),
    lr=1e-4,
)
opt.step()
```

```bibtex
@misc{lion, title = {Symbolic Discovery}}
```

```text
step 1: loss = 0.31
step 2: loss = 0.29
```
"""

# What trafilatura leaves of a documentation page: the lines and their indentation, no fences
BARE = """Lazy API
Polars supports two modes of operation: lazy and eager. In the eager API the query is executed immediately.
df = pl.read_csv("iris.csv")
print(df)
In this example we use the eager API to:
- Read the iris dataset.
- Filter it (length > 5).
q = (
    pl.scan_csv("iris.csv")
    .filter(pl.col("sepal_length") > 5)
    # one row per species
    .group_by("species")
)

df = q.collect()
Once the query is defined you call collect to inform Polars that you want to execute it.
The update is θ = θ − η m, with η = 0.1 as in the paper (see Figure 3).
"""


def _found(text):
    return [(language, "\n".join(lines)) for language, lines in samples.find(text)]


def test_fenced_code_comes_with_its_language_and_no_citations_or_output():
    assert _found(FENCED) == [
        ("bash", "$ pip install lion-pytorch"),
        ("python", "from lion_pytorch import Lion\n\nopt = Lion(\n    model.parameters(),\n    lr=1e-4,\n)\nopt.step()")]


def test_code_on_a_page_without_fences_is_found_between_its_prose():
    assert _found(BARE) == [
        ("", 'df = pl.read_csv("iris.csv")\nprint(df)'),
        ("", 'q = (\n    pl.scan_csv("iris.csv")\n    .filter(pl.col("sepal_length") > 5)\n    # one row per species\n'
             '    .group_by("species")\n)\n\ndf = q.collect()')]


@pytest.mark.parametrize("prose", [
    "Accuracy rose from 0.91 to 0.93.\nFor the large model, it did not (see Table 2).\nReturn on investment = profit / cost, roughly.",
    "Import duties are paid by the buyer;\nWith this rule, the price rises (by 5%).",
    "Title: A study\nAuthors: A. Author, B. Author\nYear: 2024",
    "- item one;\n- item two;\n- item three;",
    "θ = θ − η m\nm = β m + (1 − β) g",
])
def test_prose_lists_and_formulas_are_no_code(prose):
    assert _found(prose) == []


def test_of_a_session_only_what_was_typed_is_code():
    """As the copy button of a documentation gives it: no prompts, and nothing that came back."""
    session = '>>> lf = pl.scan_csv(\n...     "a.csv",\n... )\n>>> lf.collect()\nshape: (3, 2)\n>>>\n>>> def f(x):\n...     return x\n...'
    typed = 'lf = pl.scan_csv(\n    "a.csv",\n)\nlf.collect()\n\ndef f(x):\n    return x'
    assert _found(f"```\n{session}\n```") == [("python", typed)]
    assert _found("```\nIn [1]: df = f()\n\nIn [2]: df.g(\n   ...:     1)\nOut[2]: 3\n```") == [("python", "df = f()\ndf.g(\n    1)")]


@pytest.mark.parametrize("said, language", [("python3", "python"), ("ipython3", "python"), ("py", "python"), ("pycon", "python"),
                                            ("Python", "python"), ("toml", "toml"), ("pyrex", "pyrex")])
def test_every_name_of_python_is_the_one_a_reader_app_colours(said, language):
    assert _found(f"```{said}\nx = 1\n```") == [(language, "x = 1")]


def test_a_pages_label_between_two_blocks_ends_the_first():
    """The tabs of a guide, Python and Rust, come out as one text."""
    python, rust = 'q = pl.scan_csv("a.csv")\ndf = q.collect()', 'let q = LazyCsvReader::new(path);\nlet df = q.collect()?;'
    assert _found(f"{python}\n  LazyCsvReader ·  Available on feature csv\n{rust}") == [("", python), ("", rust)]
    inside = 'def f(x):\n    """Doubles — once."""\n    return x * 2\ny = f(1)'
    assert _found(inside) == [("", inside)]


def test_the_words_that_lead_into_a_block_are_the_pages():
    """An issue: "Supported example: (" and the statement goes on below."""
    code = '(\n    pl.scan_csv("a.csv")\n    .sink_parquet("b.parquet")\n)'
    assert _found(f"Supported example: {code}") == [("", code)]
    assert _found(f"Example: q = {code}\nq.show()") == [("", f"q = {code}\nq.show()")]
    typed = "Vector: TypeAlias = list[float]\nx: Vector = [1.0]"
    assert _found(typed) == [("", typed)], "a name with its type"


def test_a_tab_stays_a_tab():
    """A Makefile's recipe line has to begin with one."""
    assert _found("```make\n\tall: x.c\n\t\tcc -o x x.c\n```") == [("make", "all: x.c\n\tcc -o x x.c")]
    assert _found("Build it like this.\nfunc main() {\n\tx := f(1)\n\tg(x)\n}\nThen run it.") == [
        ("", "func main() {\n\tx := f(1)\n\tg(x)\n}")]


def test_a_line_that_begins_like_a_fence_does_not_end_the_block():
    """Else the real end would open one, and the page's words after it would be code."""
    page = "~~~python\nx = 1\n~~~ (no end)\ny = 2\n~~~\n\nWords of the page.\n\n```python\nz = 3\n```"
    assert _found(page) == [("python", "x = 1\n~~~ (no end)\ny = 2"), ("python", "z = 3")]


def test_a_block_the_report_cannot_show_is_left_out():
    """Letters the PDF's Courier lacks, and a fence inside the code: it would end the block of the report."""
    ok = "```python\nprint('ok')\n```"
    assert _found(f"```python\nprint('Привет')\n```\n\n{ok}") == [("python", "print('ok')")]
    assert _found(f"```js\n{'a();' * 60}\n```\n\n{ok}") == [("python", "print('ok')")], "a line of 240 characters is no sample"
    hidden = 'deps = ["numpy @ git+https://github.com/numpy/[email\xa0protected]"]'      # a page that hides what looks like an address
    assert _found(f"```toml\n{hidden}\n```\n\n{ok}") == [("python", "print('ok')")]
    assert _found(f"~~~python\nmd = \"\"\"\n```\nx\n```\n\"\"\"\n~~~\n\n{ok}") == [("python", "print('ok')")]


def _blocks(*found):
    return [{"source_id": 7, "title": "t", "language": language, "lines": lines} for language, lines in found]


BLOCKS = _blocks(*samples.find(BARE), *samples.find(FENCED))          # 1 read, 2 the query, 3 install, 4 Lion


@pytest.mark.parametrize("raw,code", [
    ({"block": 2}, "q = (\n    pl.scan_csv(\"iris.csv\")\n    .filter(pl.col(\"sepal_length\") > 5)\n    # one row per species\n"
                   "    .group_by(\"species\")\n)\n\ndf = q.collect()"),
    ({"block": "4", "first": 3, "last": 6}, "opt = Lion(\n    model.parameters(),\n    lr=1e-4,\n)"),
    ({"block": 4, "first": 3, "last": 4}, "opt = Lion(\n    model.parameters(),\n    lr=1e-4,\n)"),      # up to where the bracket closes
])
def test_the_lines_are_copied_from_the_page(raw, code):
    sample, why = samples.take(raw, BLOCKS)
    assert why == "" and sample["code"] == code and sample["source_id"] == 7


@pytest.mark.parametrize("raw,why", [
    ({"block": 9}, "no block"),
    ({}, "no block"),
    ({"block": 2, "first": 3, "last": 5}, "middle"),
    ({"block": 4, "first": 6, "last": 6}, "middle"),
    ({"block": 4, "first": 7, "last": 2}, "no lines"),
])
def test_half_a_statement_is_no_sample(raw, why):
    sample, reason = samples.take(raw, BLOCKS)
    assert sample is None and why in reason


INSIDE = _blocks(
    ("python", ["import g", "def f(x):", "    y = g(x)", "    return y", "class A:", "    def f(self):", "        return 1", "", "print(f(1))"]),
    ("python", ["def f(x):", "    y = {", "        'a': x,", "    }", "    return {", "        'b': y,", "    }", "print(f(1))"]),
    ("python", ["class A:", "    def f(", "        self, x", "    ):", "        return x", "", "a = A()"]),
    ("js", ["class A {", "  f() {", "    return 1;", "  }", "  g() {}", "}"]),
    ("yaml", ["steps:", "  - name: Set up", "    uses: actions/setup-python@v5", "  - run: pytest"]),
    ("xml", ["<all>", "  <one>", "    <id>x</id>", "  </one>", "</all>"]))


@pytest.mark.parametrize("block,first,last,whole", [
    (1, 1, 9, True), (1, 2, 4, True), (1, 3, 4, False), (1, 4, 4, False),       # "return y" of what?
    (1, 5, 7, True), (1, 6, 7, True), (1, 7, 7, False), (1, 9, 9, True),        # a method is whole without its class
    (2, 1, 7, True), (2, 2, 4, False), (2, 5, 7, False),                        # a value in braces is no body
    (3, 2, 5, True), (4, 2, 4, True), (4, 3, 3, False),
    (5, 2, 3, True), (5, 3, 3, False), (6, 2, 4, True),                         # an item, an element
])
def test_a_sample_does_not_begin_inside_a_body(block, first, last, whole):
    sample, why = samples.take({"block": block, "first": first, "last": last}, INSIDE)
    assert (sample is not None) is whole and ("middle" in why) is not whole


def test_a_block_that_never_closes_and_one_that_is_too_long():
    blocks = _blocks(("", ["f(", "    1,"]), ("", [f"x{k} = {k}" for k in range(60)]),
                     ("python", ["def f(x):", "", "    return x", "y = 1"]), ("python", ["x = 1", "def f(x):"]))
    assert "bracket" in samples.take({"block": 1}, blocks)[1]
    assert "at most" in samples.take({"block": 2}, blocks)[1]
    assert samples.take({"block": 2, "first": 1, "last": 5}, blocks)[0]["code"] == "\n".join(f"x{k} = {k}" for k in range(5))
    assert samples.take({"block": 3, "last": 1}, blocks)[0]["code"] == "def f(x):\n\n    return x", "up to the end of its body"
    assert "body" in samples.take({"block": 4}, blocks)[1]


@pytest.mark.parametrize("line", ["print(\"it's (\")", "x = ')'  # don't (", "s = \"a [b\" + 'c'", "let c: &'a str = f(x);"])
def test_brackets_in_strings_and_comments_do_not_count(line):
    assert samples.take({"block": 1}, _blocks(("", [line])))[1] == ""


# ---------------------------------------------------------------------------
# In the content step
# ---------------------------------------------------------------------------

def _state(tmp_path, *pages, length="short", **extra):
    fetched, evidence = [], []
    for k, (title, text) in enumerate(pages, start=1):
        path = tmp_path / f"p{k}.md"
        path.write_text(text, encoding="utf-8")
        fetched.append({"url": f"https://s{k}.example/a", "title": title, "markdown_path": str(path)})
        evidence.append({"source_id": k, "source_url": f"https://s{k}.example/a", "title": title, "sub_qs": [0], "relevance": 4,
                         "claims": [{"text": f"{title} says something", "quote": "q", "quote_verified": True}]})
    return {"user_request": "How do I group a CSV with Polars?", "run_config": make_run_config(length),
            "brief": {"summary": "s", "archetype": "howto", "options": [], "criteria": [], "sub_questions": [{"q": "How?"}]},
            "evidence": evidence, "fetched": fetched, **extra}


def _run(monkeypatch, state, *, code=True, chosen=None, judge=judge_reply):
    seen = {"choose": [], "judge": []}

    def reply(system, human):
        if system == PLAN_SYSTEM:
            return json.dumps({"format": "none", "why": "w", "options": [], "criteria": [], "code": code})
        if system == samples.SYSTEM:
            seen["choose"].append(human)
            replies = chosen if isinstance(chosen, list) and chosen and isinstance(chosen[0], list) else [chosen]
            return json.dumps({"samples": replies[min(len(seen["choose"]), len(replies)) - 1]})
        assert system == GROUNDING_SYSTEM and system not in FILL_SYSTEMS.values()
        seen["judge"].append(human)
        return judge(human)

    fake_llm(monkeypatch, reply)
    return content_node(state), seen


def test_a_sample_is_chosen_copied_and_its_caption_judged(monkeypatch, tmp_path):
    state = _state(tmp_path, ("About Polars", "Polars is fast."), ("Lazy API", BARE))
    out, seen = _run(monkeypatch, state, chosen=[{"block": 1, "language": "python", "shows": "Groups a CSV by species, lazily."}])
    (sample,) = out["content"]["samples"]
    assert sample["source_id"] == 2 and sample["language"] == "python" and sample["code"].startswith("q = (\n    pl.scan_csv")
    assert sample["shows"] == "Groups a CSV by species, lazily"
    assert "Block 1: from [2] Lazy API\n1| q = (" in seen["choose"][0], "the block that shares words with the question first"
    assert "Block 2: from [2] Lazy API\n1| df = pl.read_csv" in seen["choose"][0]
    assert "Groups a CSV by species" in seen["judge"][0] and ".group_by(" in seen["judge"][0], "the caption beside the code"
    assert {c["role"] for c in out["model_calls"]} == {"content.plan", "content.fill", "panel.grounding"} and out["errors"] == []


def test_a_caption_the_judge_rejects_is_dropped_and_the_code_stays(monkeypatch, tmp_path):
    out, _ = _run(monkeypatch, _state(tmp_path, ("Lazy API", BARE)), chosen=[{"block": 1, "shows": "Writes a CSV"}],
                  judge=lambda human: judge_reply(human, rejects=("f1",), reason="it reads one"))
    (sample,) = out["content"]["samples"]
    assert sample["shows"] == "" and sample["code"].startswith("q = (")


def test_a_bad_choice_is_asked_for_once_more(monkeypatch, tmp_path):
    out, seen = _run(monkeypatch, _state(tmp_path, ("Lazy API", BARE)),
                     chosen=[[{"block": 1, "first": 3, "last": 5, "shows": "a"}], [{"block": 1, "shows": "Groups lazily"}]])
    assert len(seen["choose"]) == 2 and "middle of a statement" in seen["choose"][1]
    assert [s["shows"] for s in out["content"]["samples"]] == ["Groups lazily"]


def test_at_most_two_samples_and_none_twice(monkeypatch, tmp_path):
    out, _ = _run(monkeypatch, _state(tmp_path, ("Lazy API", BARE), ("Lion", FENCED)),
                  chosen=[{"block": 1, "shows": "a"}, {"block": 1, "first": 1, "last": 6, "shows": "b"}, {"block": 3, "shows": "c"},
                          {"block": 4, "shows": "d"}])
    assert [s["shows"] for s in out["content"]["samples"]] == ["a", "c"]


@pytest.mark.parametrize("code,pages", [(False, [("Lazy API", BARE)]), (True, [("About Polars", "Polars is fast.")])])
def test_no_call_when_no_code_is_wanted_or_there_is_none(monkeypatch, tmp_path, code, pages):
    state = _state(tmp_path, *pages, user_request="What is Polars?")
    state["brief"]["archetype"] = "explainer"
    out, seen = _run(monkeypatch, state, code=code, chosen=[])
    assert out["content"]["samples"] == [] and seen["choose"] == []


@pytest.mark.parametrize("request_,archetype,chosen,there", [
    ("How do I group a CSV with Polars?", "howto", "", True),
    ("Grouping a CSV with Polars", "explainer", "howto", True),
    ("How to remove dead code from a Polars script", "howto", "", True),
    ("Compare Polars and DuckDB, with code examples", "comparison", "", True),
    ("How do I group a CSV without code?", "howto", "", False)])
def test_the_words_of_the_question_and_a_how_to_come_before_the_planner(monkeypatch, tmp_path, request_, archetype, chosen, there):
    """Two of the free models said "no code" to each of these, however they were asked."""
    state = _state(tmp_path, ("Lazy API", BARE), user_request=request_)
    state["brief"]["archetype"] = archetype
    state["run_config"] = make_run_config("short", **({"compose.format": chosen} if chosen else {}))
    out, _ = _run(monkeypatch, state, code=not there, chosen=[{"block": 1, "shows": "Groups lazily"}])
    assert bool(out["content"]["samples"]) is there


def test_a_page_that_is_gone_has_no_code(monkeypatch, tmp_path):
    state = _state(tmp_path, ("Lazy API", BARE), ("Lion", FENCED))
    (tmp_path / "p1.md").unlink()
    out, seen = _run(monkeypatch, state, chosen=[{"block": 2, "shows": "Uses Lion"}])
    assert out["content"]["samples"][0]["source_id"] == 2 and "Lazy API" not in seen["choose"][0]


def test_a_page_that_cannot_be_read_costs_its_code_alone(monkeypatch, tmp_path):
    state, read = _state(tmp_path, ("Locked", BARE), ("Lazy API", BARE)), Path.read_text

    def denied(self, *args, **kw):
        if self.name == "p1.md":
            raise PermissionError(13, "Permission denied")
        return read(self, *args, **kw)
    monkeypatch.setattr(Path, "read_text", denied)
    out, _ = _run(monkeypatch, state, chosen=[{"block": 1, "language": "python", "shows": "Groups a CSV by species"}])
    assert [s["source_id"] for s in out["content"]["samples"]] == [2]
    assert out["errors"] == ["[r1] format: no code from source 1: its saved page could not be read (Permission denied)"]


def test_a_later_pass_looks_only_at_the_new_pages(monkeypatch, tmp_path):
    state = _state(tmp_path, ("Lazy API", BARE))
    first, _ = _run(monkeypatch, state, chosen=[])
    assert first["content"]["samples"] == []
    later = {**_state(tmp_path, ("Lazy API", BARE), ("Lion", FENCED)), "content": first["content"]}
    second, seen = _run(monkeypatch, later, chosen=[{"block": 2, "shows": "Uses Lion"}])
    assert "Lazy API" not in seen["choose"][0] and second["content"]["samples"][0]["source_id"] == 2
    third, seen = _run(monkeypatch, {**later, "content": second["content"]}, chosen=[{"block": 1}])
    assert seen["choose"] == [] and third["content"]["samples"] == second["content"]["samples"]


def _choosing_fails(monkeypatch, error):
    def complete(role, *a, item=None, **kw):
        if item == "code":
            raise error
        return real(role, *a, item=item, **kw)

    fake_llm(monkeypatch, lambda system, human: json.dumps({"format": "none", "code": True}))
    real = llm.complete
    monkeypatch.setattr(llm, "complete", complete)


def test_an_engine_that_fails_costs_the_sample_not_the_run(monkeypatch, tmp_path):
    _choosing_fails(monkeypatch, llm.EngineError("503", role="content.fill", attempts=[]))
    out = content_node(_state(tmp_path, ("Lazy API", BARE)))
    assert out["content"]["samples"] == [] and any("code samples" in e for e in out["errors"])


def test_an_empty_quota_pauses_the_run(monkeypatch, tmp_path):
    _choosing_fails(monkeypatch, llm.QuotaExhausted("empty", role="content.fill", attempts=[]))
    with pytest.raises(llm.QuotaExhausted):
        content_node(_state(tmp_path, ("Lazy API", BARE)))


# ---------------------------------------------------------------------------
# A Revise request
# ---------------------------------------------------------------------------

def test_a_revise_can_ask_for_code_and_let_it_go(monkeypatch, tmp_path):
    state = _state(tmp_path, ("Lazy API", BARE))
    first, _ = _run(monkeypatch, state, code=False)
    asked = {**state, "revise_rounds": 1, "content": {**first["content"], "asked": "add a code example"}}
    second, seen = _run(monkeypatch, asked, chosen=[{"block": 1, "shows": "Groups lazily"}])
    assert len(second["content"]["samples"]) == 1 and 'The reader asks: "add a code example"' in seen["choose"][0]
    other = {**state, "revise_rounds": 2, "content": {**second["content"], "asked": "turn it into pros and cons"}}
    third, _ = _run(monkeypatch, other, code=False)
    assert third["content"]["samples"] == second["content"]["samples"], "nobody asked for it to go"
    without = {**state, "revise_rounds": 2, "content": {**second["content"], "asked": "remove the code"}}
    gone, seen = _run(monkeypatch, without, code=True)
    assert gone["content"]["samples"] == [] and gone["model_calls"] == [], "words enough: no model is asked"


def test_a_revise_for_code_alone_leaves_the_text_and_the_block(monkeypatch, tmp_path):
    state = _state(tmp_path, ("Lazy API", BARE))
    first, _ = _run(monkeypatch, state, code=False)
    table = {**first["content"], "block": "table", "format": "comparison", "options": ["A", "B"], "criteria": ["Price"]}
    asked = {**state, "revise_rounds": 1, "content": {**table, "asked": "Add a code example, please."}}
    out, _ = _run(monkeypatch, {**asked, "compose_runs": 1}, chosen=[{"block": 2, "shows": "Groups lazily"}])
    assert out["content"]["next"] == "report_builder" and out["content"]["options"] == ["A", "B"]
    assert {c["role"] for c in out["model_calls"]} == {"content.fill", "panel.grounding"}, "nothing is planned anew"
    out, _ = _run(monkeypatch, {**asked, "compose_runs": 0}, chosen=[{"block": 1}])
    assert out["content"]["next"] == "compose", "revise_prep has let the verdict go: without a new text what was cut would be back"
    asked = "add a code example and explain the lazy API in more depth"
    out, _ = _run(monkeypatch, {**state, "revise_rounds": 1, "content": {**table, "asked": asked}}, chosen=[{"block": 2}])
    assert out["content"]["next"] == "compose" and len(out["content"]["samples"]) == 1


def test_another_sample_is_looked_for_and_the_old_one_stays_if_there_is_none(monkeypatch, tmp_path):
    state = _state(tmp_path, ("Lazy API", BARE))
    first, _ = _run(monkeypatch, state, chosen=[{"block": 1, "shows": "Groups lazily"}])
    asked = {**state, "revise_rounds": 1, "content": {**first["content"], "asked": "show another code example"}}
    second, seen = _run(monkeypatch, asked, chosen=[{"block": 2}])
    assert second["content"]["samples"][0]["code"].startswith("df = ") and "shows now:\n- from [1] Groups lazily: q = (" in seen["choose"][0]
    out, _ = _run(monkeypatch, asked, chosen=[])
    assert out["content"]["samples"] == first["content"]["samples"] and any("no code" in e for e in out["errors"])


@pytest.mark.parametrize("config", [{"compose.format": "plain"}, {}])
def test_a_report_of_prose_gets_code_only_when_it_is_asked_for(monkeypatch, tmp_path, config):
    state = _state(tmp_path, ("Lazy API", BARE), length="short" if config else "tldr")
    state["run_config"] = make_run_config("short" if config else "tldr", **config)
    state["brief"]["archetype"] = "comparison"
    first, seen = _run(monkeypatch, state)
    assert first == {"content": None} and seen["choose"] == []
    out, _ = _run(monkeypatch, {**state, "revise_rounds": 1, "compose_runs": 1, "content": {"asked": "add a code example"}},
                  chosen=[{"block": 2}])
    assert len(out["content"]["samples"]) == 1 and out["content"]["block"] is None and out["content"]["next"] == "report_builder"
    later, _ = _run(monkeypatch, {**state, "extend_rounds": 1, "content": out["content"]})
    assert later["content"]["samples"] == out["content"]["samples"] and later["content"]["block"] is None


@pytest.mark.parametrize("length,config", [("short", {"compose.format": "plain"}), ("tldr", {})])
def test_code_that_is_not_there_is_no_reason_for_a_new_text(monkeypatch, tmp_path, length, config):
    state = {**_state(tmp_path, ("Lazy API", BARE)), "run_config": make_run_config(length, **config), "revise_rounds": 1, "compose_runs": 1}
    out, _ = _run(monkeypatch, {**state, "content": {"asked": "remove the code"}})
    assert out["content"]["next"] == "report_builder" and out["model_calls"] == []
    assert out["errors"] == ["[r2] format: there was no code sample to remove"]


def test_code_asked_for_and_not_found_is_said(monkeypatch, tmp_path):
    state = _state(tmp_path, ("About Polars", "Polars is fast."))
    out, _ = _run(monkeypatch, {**state, "revise_rounds": 1, "content": {**_run(monkeypatch, state, code=False)[0]["content"],
                                                                         "asked": "show me the code"}})
    assert any("no code" in e for e in out["errors"])


# ---------------------------------------------------------------------------
# In the report
# ---------------------------------------------------------------------------

def test_the_writers_are_told_of_the_code_and_given_nothing_to_copy(monkeypatch):
    """A live run: the hint's heading and captions stood in the text as a section of their own."""
    content = _content(block=None, entries=[], samples=[{"source_id": 3, "language": "", "code": "x = 1", "shows": "Sets x to one"}])
    human = _prompts(monkeypatch, _compose_state(content=content))[SECTION_SYSTEM][0]
    assert "code from [3]" in human and "write no code" in human
    assert samples.HEADING not in human and "Sets x" not in human and "x = 1" not in human


CODE = """x = data[1]  # not a citation
cost = "$5 and $x$, a [link](https://nowhere.example/x) and **bold**"
r = get("https://api.example.com/v1/items?key=1", timeout=3)

def f(q, p):
    return q * p  # α is no formula: E[x] = x_1^2"""


def test_the_section_says_where_the_code_is_from():
    md = samples.draw([{"source_id": 4, "language": "python", "code": CODE, "shows": "Reads the second value"},
                       {"source_id": 2, "language": "", "code": "a", "shows": ""}])
    assert md == f"_{samples.LABEL}_\n\n**Reads the second value** [4]\n\n```python\n{CODE}\n```\n\nFrom [2]:\n\n```\na\n```"
    assert samples.draw([]) == "" and samples.draw(None) == ""


def _built(monkeypatch, tmp_path, *shown, pdf=None, **over):
    content = {"format": "howto", "from": "howto", "why": "", "block": None, "options": [], "also": {}, "criteria": [], "forms": {},
               "entries": [], "rejected": [], "seen": 3, "code": True, "samples": list(shown)}
    return _report(monkeypatch, tmp_path, _cut_state(content=content, **over), **({"pdf": pdf} if pdf else {}))


def test_the_code_stands_in_the_report_letter_by_letter(monkeypatch, tmp_path):
    """Its addresses are no unknown sources to strip, "data[1]" is no citation, "$x$" no formula."""
    code = CODE.replace("α", "alpha")
    state = {"sections": [{"title": "Usage", "md": "Teams use it for approvals [2].", "note_ids": [2]}], "findings": [],
             "panel_verdict": {"judged": 1, "total": 1, "judge_verdicts": {"grounding": "pass"}}}
    out, md, _, evidence, _ = _built(monkeypatch, tmp_path, {"source_id": 3, "language": "python", "code": code, "shows": "Reads it"},
                                     **state)
    assert f"## {samples.HEADING}\n\n_{samples.LABEL}_\n\n**Reads it** [3]\n\n```python\n{code}\n```\n" in md
    assert md.index("## Usage") < md.index(f"## {samples.HEADING}") < md.index("## Sources")
    listed = md.split("## Sources")[1].split("\n---")[0]
    assert "\n2. [" in listed and "\n3. [" in listed and "\n1. [" not in listed, "only what is cited"
    assert evidence["content"]["samples"][0]["code"] == code and out["content"]["samples"][0]["code"] == code
    html = report_html(md)
    assert '<pre><code class="language-python">x = data[1]  # not a citation\n' in html and "$5 and $x$" in html


def test_code_that_names_the_reports_own_marks_is_left_alone(monkeypatch, tmp_path):
    first, second = 'print("COPIED-CODE-1")', "COPIED-CODE-0 = 2"
    _, md, *_ = _built(monkeypatch, tmp_path, {"source_id": 1, "language": "python", "code": first, "shows": ""},
                       {"source_id": 2, "language": "", "code": second, "shows": ""})
    assert f"```python\n{first}\n```" in md and f"```\n{second}\n```" in md


@pytest.mark.parametrize("length,lines", [(60, 1), (110, 1), (190, 2)])
def test_a_long_line_of_code_stays_inside_the_pdfs_panel(tmp_path, length, lines):
    """Set smaller, and where that would be too small to read, wrapped."""
    line = ("result = client.search(" + ", ".join(f"arg{k}={k}" for k in range(40)))[:length - 6] + " # end"
    assert len(line) == length
    markdown_to_pdf(f"# T\n\n```python\n{line}\nprint(result[1])\n```\n", str(tmp_path / "r.pdf"), title="T")
    page = pdfium.PdfDocument(tmp_path / "r.pdf")[0]
    text = page.get_textpage()
    boxes = [text.get_charbox(k) for k in range(text.count_chars())]
    assert max(b[2] for b in boxes) < page.get_width() - 50, "nothing runs over the edge"
    first, last = (text.search(s).get_next()[0] for s in ("result =", "# end"))
    assert (boxes[first][1] - boxes[last][1] > 3) == (lines == 2)


def test_a_block_of_code_longer_than_a_page_goes_on_with_the_next(tmp_path):
    for count in (*range(58, 72), 150):                             # a page holds about 64 lines
        code = "\n".join(f"step_{k} = f({k})" for k in range(count))
        markdown_to_pdf(f"# T\n\nBefore.\n\n```python\n{code}\n```\n\nAfter.\n", str(tmp_path / "r.pdf"), title="T")
        text = "\n".join(p.get_textpage().get_text_range() for p in pdfium.PdfDocument(tmp_path / "r.pdf"))
        assert all(f"step_{k} = f({k})" in text for k in range(count)) and "After." in text, count

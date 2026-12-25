"""v4 WP-0 / WP-C — graph/assemble.py (spec §2.8).

The two EXPECTED strings were captured from compose_node's inline
assembly at commit 012a756 (before the helpers moved), by driving the
real sectioned path with the writer/TL;DR/extraction LLM calls stubbed.
"""
import pytest

from argus.graph.assemble import (
    assemble_draft, normalize_cite_markers, strip_drawings, strip_fences, strip_footnote_definitions, tables_as_lists)
from argus.graph.compose import _body

SECTIONS = [
    {"title": "Background",
     "md": "Alpha was first described in 2019 [1]. Later work refined it [3]."},
    {"title": "Current state",
     "md": "Two vendors ship it today [2][3].\n\n### Details\n\n"
           "An uncited aside, and a stale id [9]."},
]
FETCHED = [
    {"url": "https://example.org/alpha", "title": "Alpha: the original paper"},
    {"url": "https://example.com/vendors", "title": ""},
    {"url": "https://docs.example.net/guide",
     "title": "A very long title " + "x" * 100},
]

_SOURCES = (
    "## Sources\n\n"
    "1. [Alpha: the original paper](https://example.org/alpha)\n"
    "2. [https://example.com/vendors](https://example.com/vendors)\n"
    "3. [A very long title " + "x" * 72 + "](https://docs.example.net/guide)\n")
EXPECTED_NO_TLDR = (
    "## Background\n\nAlpha was first described in 2019 [1]. Later work "
    "refined it [3].\n\n## Current state\n\nTwo vendors ship it today "
    "[2][3].\n\n### Details\n\nAn uncited aside, and a stale id [9].\n\n"
    + _SOURCES)
EXPECTED_WITH_TLDR = "## TL;DR\n\nAlpha is a thing [1].\n\n" + EXPECTED_NO_TLDR


def test_assembly_identical_to_pre_split_output():
    assert assemble_draft(tldr=None, sections=SECTIONS, analysis_md=None,
                          fetched=FETCHED, flat=False) == EXPECTED_NO_TLDR


def test_assembly_with_tldr_identical_to_pre_split_output():
    assert assemble_draft(tldr="  Alpha is a thing [1].  ", sections=SECTIONS,
                          analysis_md=None, fetched=FETCHED,
                          flat=False) == EXPECTED_WITH_TLDR


def test_blank_tldr_and_analysis_are_omitted():
    assert assemble_draft(tldr="  ", sections=SECTIONS, analysis_md="\n",
                          fetched=FETCHED, flat=False) == EXPECTED_NO_TLDR


def test_analysis_follows_sections_and_feeds_sources():
    md = assemble_draft(tldr="T [1].", sections=SECTIONS[:1],
                        analysis_md="Takeaway [2].", fetched=FETCHED, flat=False)
    order = [md.index(h) for h in
             ("## TL;DR", "## Background", "## Analysis", "## Sources")]
    assert order == sorted(order)
    assert "2. [https://example.com/vendors]" in md   # cited only in Analysis


def test_tldr_heading_is_configurable():
    # Lecture passes "Executive TL;DR", the heading compose writes for it today.
    md = assemble_draft(tldr="Alpha is a thing [1].", sections=SECTIONS,
                        analysis_md=None, fetched=FETCHED, flat=False,
                        tldr_heading="Executive TL;DR")
    assert md == ("## Executive TL;DR\n\nAlpha is a thing [1].\n\n"
                  + EXPECTED_NO_TLDR)


def test_appendices_render_before_sources_and_feed_them():
    md = assemble_draft(
        tldr=None, sections=SECTIONS[:1], analysis_md="Takeaway [1].",
        appendices=["## Uncited specifics\n\n- It grew 40% in 2024 [2].\n",
                    "  ",                                   # blank: omitted
                    "## Flagged claims\n\n- A cut claim [9]."],
        fetched=FETCHED, flat=False)
    # [2] is cited only in an appendix and still gets its Sources entry.
    assert md == (
        "## Background\n\nAlpha was first described in 2019 [1]. Later work "
        "refined it [3].\n\n## Analysis\n\nTakeaway [1].\n\n"
        "## Uncited specifics\n\n- It grew 40% in 2024 [2].\n\n"
        "## Flagged claims\n\n- A cut claim [9].\n\n" + _SOURCES)


def test_flat_renders_findings_heading():
    md = assemble_draft(tldr="T [1].", sections=[{"title": "Report",
                                                  "md": "Body [3]."}],
                        analysis_md="A [1].", fetched=FETCHED, flat=True)
    assert md == ("## TL;DR\n\nT [1].\n\n## Findings\n\nBody [3].\n\n"
                  "## Analysis\n\nA [1].\n\n## Sources\n\n"
                  "1. [Alpha: the original paper](https://example.org/alpha)\n"
                  "3. [A very long title " + "x" * 72
                  + "](https://docs.example.net/guide)\n")


@pytest.mark.parametrize("raw,clean", [
    ("```markdown\nHello [1]\n```", "Hello [1]"),
    ("```MD\nHello\n```  ", "Hello"),
    ("  plain text ", "plain text"),
    # fix round 4: a leading fence goes only with its matching closing fence; what follows is kept as written
    ("```markdown\n## Scope\n\nBody [1].\n```\n\nMore prose after the block [2].",
     "## Scope\n\nBody [1].\n\nMore prose after the block [2]."),
    ("```md\n## Scope\n\nBody [1].\n\n- Item [2].\n```", "## Scope\n\nBody [1].\n\n- Item [2]."),
    # never closed, as in a reply cut off at the token limit: open, it would make code of all that follows in the report
    ("```markdown\n## Scope\n\nBody [1].", "## Scope\n\nBody [1]."), ("```\nBody [1].", "Body [1]."),
    ("```md\nIntro [1].\n\n```python\nx = 1\n```\n\nOutro [2].", "Intro [1].\n\n```python\nx = 1\n```\n\nOutro [2]."),
    ('```json\n{"report": "Body [1]."}', '```json\n{"report": "Body [1]."}'),                 # the flat writer's guard looks for it
    ("```markdown\nIntro [1].\n\n```python\nx = 1\n```\n\nOutro [2].\n```",              # a block inside the fence
     "Intro [1].\n\n```python\nx = 1\n```\n\nOutro [2]."),
    ("Prose [1].\n\n```python\nx = 1\n```", "Prose [1].\n\n```python\nx = 1\n```"),          # no leading fence
])
def test_strip_fences(raw, clean):
    assert strip_fences(raw) == clean


@pytest.mark.parametrize("raw,clean", [
    ("Rates rose 【4】.", "Rates rose [4]."),
    ("Rates rose【2†L1-L4】.", "Rates rose[2]."),
    ("Rates rose ［3］ and 〔5〕.", "Rates rose [3] and [5]."),
    ("Rates rose 【1, 2】.", "Rates rose [1][2]."),
    ("Rates rose [1, 2].", "Rates rose [1][2]."),
    ("Rates rose [1; 2; 7].", "Rates rose [1][2][7]."),
    ("Rates rose [1-3].", "Rates rose [1][2][3]."),
    ("Rates rose [4–6].", "Rates rose [4][5][6]."),
    ("Rates rose [^2].", "Rates rose [2]."),
    ("Rates rose [Source 3].", "Rates rose [3]."),
    ("Rates rose [sources 3, 4].", "Rates rose [3][4]."),
    # fix round 1 (reviewer A's probe inputs)
    ("Rates rose 【1-3】.", "Rates rose [1][2][3]."),
    ("Rates rose 【3:0†source】.", "Rates rose [3]."),
    ("Rates rose [1–3, 5].", "Rates rose [1][2][3][5]."),
    ("Rates rose [Source: 3].", "Rates rose [3]."),
    ("Rates rose [1，2].", "Rates rose [1][2]."),
    ("Many [1-20].", "Many " + "".join(f"[{i}]" for i in range(1, 21)) + "."),
    ("Claim [^2].\n\n[^2]: https://example.com/paper", "Claim [2].\n\n[^2]: https://example.com/paper"),
    ("- Item [1, 2].\n\n    More of the item [3, 4].", "- Item [1][2].\n\n    More of the item [3][4]."),
    # the documented [n, m] form: prose that looks like a list cannot be told apart
    ("The array [1, 2, 3] is sorted.", "The array [1][2][3] is sorted."),
])
def test_normalize_cite_markers_table(raw, clean):
    assert normalize_cite_markers(raw) == clean


@pytest.mark.parametrize("md", [
    "Rates rose [2][5] and [12].",
    "An array `[1, 2]` and a fence:\n```\nx = 【4】\n```\n",
    "A wide span [1-40] is not a citation range.",
    "Years [2019, 2020] are not source ids.",
    # fix round 1 (reviewer A's probe inputs): never a fabricated citation
    "See [the guide](https://ex.com/a?ids[1,2]=x) for details [3].",
    "See [docs](https://ex.com/r/[1-3]/x) [4].",
    "[1-3](https://ex.com/p) is the paper.",
    "Read [Source 3](https://src3.example) now.",
    "![1, 2](img.png)",
    "See https://ex.com/a?ids[1,2]=x now [3].",
    "Scores are normalised to [0, 1] before ranking.",
    "~~~\nx = [1, 2]\n~~~",
    "Use ``a [1, 2] b`` here.",
    "```python\nx = [1, 2]\n",
    "Code:\n\n    x = [1, 2]\n",
    "[^2]: https://example.com/paper",
    "Many [1-21].",
])
def test_normalize_cite_markers_leaves_the_rest(md):
    assert normalize_cite_markers(md) == md


def test_footnote_definitions_are_stripped_outside_code():                        # spec B1
    md = ("Claim [2] and more [1].\n\n[^2]: https://example.com/paper\n   [^13]: Another source\n\n"
          "```\n[^4]: code, not a definition\n```")
    assert strip_footnote_definitions(md) == (
        "Claim [2] and more [1].\n\n\n```\n[^4]: code, not a definition\n```", [2, 13])
    assert strip_footnote_definitions("Untouched [^2] reference.") == ("Untouched [^2] reference.", [])


def test_a_footnote_definitions_indented_continuation_lines_go_with_it():               # re-review N4
    md = ("- Item [1]\n  continued.\n\n[^1]: Smith et al.\n    https://example.com/paper\n\tp. 4\n[^2]: Jones\n"
          "  2025\n\nNext para [2].")
    assert strip_footnote_definitions(md) == ("- Item [1]\n  continued.\n\n\nNext para [2].", [1, 2])


# ---------------------------------------------------------------------------
# A writer's own table
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("table,items", [
    ("| Broker | Order | Speed |\n|---|:--:|---|\n| **Kafka** | per partition [1] | 605 MB/s [3] |\n| RabbitMQ | per queue [2] | – |",
     "- **Kafka**: Order: per partition [1]; Speed: 605 MB/s [3]\n- **RabbitMQ**: Order: per queue [2]"),
    ("Step | Command\n--- | ---\n1 | `a \\| b`", "- **1**: Command: `a | b`"),                    # no outer bars
    ("| | A |\n|---|---|\n| Loss | $\\vert x \\vert$ [4] |\n| | none |\n| B |", "- **Loss**: A: $\\vert x \\vert$ [4]\n- A: none\n- **B**"),
    ("| A | B |\n|---|---|\n| 1 | 2 | 3 |", "- **1**: B: 2; 3"),                                  # a cell too many is kept
    ("| Part [1][4] | Role |\n|---|---|\n| Worker | Takes tasks. |\n| Broker | Keeps them [4]. |",        # the first head's sources
     "- **Worker**: Role: Takes tasks. [1][4]\n- **Broker**: Role: Keeps them [4]. [1]"),
])
def test_a_writers_own_table_becomes_a_list(table, items):
    assert tables_as_lists(f"Text before [1].\n{table}\n\nAfter.") == f"Text before [1].\n\n{items}\n\nAfter."


def test_the_sources_of_a_tables_head_are_read_in_any_form_a_writer_gives_them():
    table = "| Part [1, 2] | Role |\n|---|---|\n| Worker | Takes tasks. |\n| Queue 【3†L5】 | Keeps them. |"
    assert _body(table)[0] == "- **Worker**: Role: Takes tasks. [1][2]\n- **Queue [3]**: Role: Keeps them. [1][2]"


def test_a_table_ends_where_a_block_of_code_begins():
    fence = "```python | demo\nx = 1\n```"
    assert tables_as_lists(f"| A | B |\n|---|---|\n| 1 | 2 |\n{fence}") == f"- **1**: B: 2\n\n{fence}"


@pytest.mark.parametrize("md", [
    "A | B is no table.\n\n--- \n", "```\n| a | b |\n|---|---|\n| 1 | 2 |\n```", "    | a |\n    |---|\n    | 1 |",
    "| a | b |\n\n| c | d |", "Heading\n---\n\ntext", ""])
def test_what_is_no_table_is_left_alone(md):
    assert tables_as_lists(md) == md


# ---------------------------------------------------------------------------
# A writer's own drawing
# ---------------------------------------------------------------------------

DRAWN = '''+----------+        1. Write Message        +-------------------------+
   | Producer | -----------------------------> | Partition Leader Broker |
   +----------+                                +-------------------------+
                                                            |
                                               2. Pull Fetch Request
                                                            v
   +------------------+     3. Find Coordinator    +-------------------------+
   | Consumer Group   | -------------------------> | Any Kafka Broker        |
   +------------------+                            +-------------------------+'''   # as a free model put it into a report


@pytest.mark.parametrize("drawing", [
    DRAWN, f"```\n{DRAWN}\n```",
    "┌──────────┐     ┌────────┐\n│ Producer │────▶│ Broker │\n└──────────┘     └────────┘",
    "[Producer] --> [Broker] --> [Consumer]\n                   |\n                   v\n               [Replica]\n",
    "+--------+\n| Broker |\n+--------+\n\n    |\n    v\n\n+----------+\n| Consumer |\n+----------+",
    "```mermaid\nflowchart TD\n    A[Producer] --> B[Broker]\n\n    B --> C[Consumer]\n```",
    "~~~ dot\ndigraph { a -> b }\n~~~", "[Producer] --> [Broker] --> [Consumer]", "(Producer) --> (Broker) [1]",
    "    Producer ---> Leader broker (partition P) ---> Consumer (reads from leader) [6]\n"                # a real one, too
    "                          |\n                          | followers fetch from leader like consumers [6]\n"
    "                          v\n                  Follower brokers (identical logs) [6]"])
def test_a_writers_own_drawing_is_left_out(drawing):
    assert strip_drawings(f"Text before [1].\n\n{drawing}\n\nAfter [2].") == "Text before [1].\n\nAfter [2]."


def test_the_prose_around_a_drawing_stays():
    assert strip_drawings(f"One [1].\n{DRAWN}\nTwo [2].\n\n- Three [3].") == "One [1].\nTwo [2].\n\n- Three [3]."
    assert strip_drawings("One [1].\n   |\n   v\n[Broker]\n   |\n   v\nTwo [2].") == "One [1].\nTwo [2]."
    assert _body(f"## Flow\n\n{DRAWN}\n\nA producer writes to the leader [1, 2].", "Flow")[0] == "A producer writes to the leader [1][2]."


@pytest.mark.parametrize("md", [
    "| A | B |\n|---|---|\n| 1 | 2 |\n| | |", "| Part |\n|---|\n| Broker |", "Kafka ── a log ── keeps order [1].",
    "Heading\n---\n\n- C++ [1]\n- a | b, `a --> b`, x^2\n\n---\n\nSee [1] -> [2].", "$$\n\\|x\\|_2\n+ \\lambda |w|\n= v\n$$",
    "```python\nprint('+-----+')\nx = a | b\n```", "```\na | b\n\nc --> d\n```", "A → B → C [1].", "",
    "The transition (pending) --> (running) starts the worker [1].",                   # an arrow inside a sentence
    "A job goes (new) --> (queued) first [1].\nThen (queued) --> (running) follows [2]."])
def test_what_is_no_drawing_is_left_alone(md):
    assert strip_drawings(md) == md


@pytest.mark.parametrize("tree", [
    "app/\n├── main.py\n├── routers/\n│   ├── users.py\n│   └── items.py\n└── tests/",
    "app/\n│\n├── main.py        # starts the app\n│\n└── .env",
    "app/\n|\n|-- main.py\n|   `-- users.py\n|\n`-- tests/",
    "app/\n├── main.py\n├── current -> releases/v1\n└── python -> python3.12"])                  # links, as "tree" prints them
def test_the_listing_of_a_folder_is_no_drawing(tree):
    """What "How do I structure a FastAPI project?" is answered with."""
    for md in (f"The layout [1]:\n\n```\n{tree}\n```\n\nEach router has its file [2].", f"The layout [1]:\n\n{tree}\n\nMore [2]."):
        assert strip_drawings(md) == md


@pytest.mark.parametrize("drawing", [
    "Producer ──► Leader\n              ├── Follower 1\n              └── Follower 2",       # it has an arrow
    "├── Broker ──┐\n└── Consumer ┘", "Kafka\n├── Producer -> Broker\n└── Broker -> Consumer"])
def test_branches_do_not_make_a_drawing_a_listing(drawing):
    assert strip_drawings(f"Before [1].\n\n```\n{drawing}\n```\n\nAfter [2].") == "Before [1].\n\nAfter [2]."

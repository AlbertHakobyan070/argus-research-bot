"""The "At a glance" block (graph/glance.py): checked entries → a table, for and against, a
scorecard, or the next simpler thing they can carry.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_glance.py -q
"""
from __future__ import annotations

import pytest

from argus.formulas import autoformat
from argus.graph.glance import draw, shown, stands


def _entry(option, what, value, *ids, judged=True, **more):
    side = {"side": what} if what in ("for", "against") else {"criterion": what}
    return {"option": option, "criterion": "", "side": "", "reading": "", **side, "value": value, "judged": judged,
            "evidence": [{"source_id": i, "claim": f"{option} {what} {value}", "quote": "q"} for i in ids], **more}


def _content(block, options, criteria, *entries):
    return {"format": "comparison", "block": block, "options": options, "criteria": criteria, "entries": list(entries)}


ORDER, SPEED, PRICE, LICENSE = "Ordering", "Throughput", "Price", "License"


def test_two_or_three_options_stand_across_the_top():
    md, notes = draw(_content("table", ["Kafka", "RabbitMQ"], [ORDER, SPEED, PRICE],
                              _entry("Kafka", ORDER, "per partition", 1, 4),
                              _entry("RabbitMQ", ORDER, "per queue", 2),
                              _entry("Kafka", SPEED, "605 MB/s", 3),
                              _entry("RabbitMQ", PRICE, "$20/month", 5)))
    assert md.split("\n") == [
        "_Drawn from claims whose quotes were found in the cited sources; each entry was checked against them._",
        "",
        "| | Kafka | RabbitMQ |",
        "|---|---|---|",
        "| **Ordering** | per partition [1][4] | per queue [2] |",
        "| **Throughput** | 605 MB/s [3] | – |",
        "| **Price** | – | $20/month [5] |",
        "",
        "_“–”: the sources read say nothing about it._"]
    assert notes == []


def test_four_options_go_down_the_side_with_the_criteria_in_even_groups():
    names = ["Adam", "AdamW", "Lion", "Sophia"]
    criteria = ["Memory", "Speed", "Tuning", "License"]
    md, _ = draw(_content("table", names, criteria,
                          *(_entry(o, c, f"{o[0]}{c[0]}", 1) for o in names for c in criteria)))
    tables = [part for part in md.split("\n\n") if part.startswith("|")]
    assert [t.split("\n")[0] for t in tables] == ["| | Memory | Speed |", "| | Tuning | License |"]
    assert tables[0].split("\n")[3] == "| **AdamW** | AM [1] | AS [1] |"
    assert all(len(t.split("\n")) == 6 for t in tables)


def test_what_has_no_entry_at_all_is_left_out_and_named():
    md, notes = draw(_content("table", ["Kafka", "RabbitMQ", "NATS"], [ORDER, SPEED, PRICE],
                              *(_entry(o, c, "x", 1) for o in ("Kafka", "RabbitMQ") for c in (ORDER, SPEED))))
    assert "NATS |" not in md and "**Price**" not in md
    assert "_The sources read say nothing checkable about: NATS; Price._" in md
    assert notes == ["left out of the table for lack of evidence: NATS; Price"]


def test_an_option_that_is_a_criterion_too_is_judged_by_its_own_entries():
    md, notes = draw(_content("scorecard", ["Redis", "KeyDB"], ["Redis", SPEED],
                              _entry("KeyDB", "Redis", "speaks its protocol", 1), _entry("KeyDB", SPEED, "1M requests/s", 1)))
    assert "| | Reading | Evidence |" in md, "of KeyDB alone"
    assert notes == ["left out of the scorecard for lack of evidence: Redis"]


def test_two_values_of_one_cell_are_both_shown():
    md, _ = draw(_content("table", ["A", "B"], [ORDER, SPEED],
                          _entry("A", ORDER, "strict", 1), _entry("A", ORDER, "none", 2), _entry("B", ORDER, "none", 3),
                          _entry("A", SPEED, "fast", 1), _entry("B", SPEED, "slow", 1)))
    assert "| **Ordering** | strict [1]; none [2] | none [3] |" in md


def test_a_criterion_opens_with_a_capital_letter():
    names = ["memory use", "mAP on COCO", "p99 latency"]
    for options in (["A", "B"], ["A", "B", "C", "D"]):
        md, _ = draw(_content("table", options, names, *(_entry(o, c, "x", 1) for o in options for c in names)))
        assert "Memory use" in md and "mAP on COCO" in md and "p99 latency" in md
    md, _ = draw(_content("table", ["A", "B"], names, *(_entry("A", c, "x", 1) for c in names)))
    assert "- **Memory use**: x [1]" in md


def test_too_few_cells_step_down_to_a_list_and_the_reader_is_told():
    md, notes = draw(_content("table", ["Kafka", "RabbitMQ", "NATS"], [ORDER, SPEED, PRICE, LICENSE],
                              _entry("Kafka", ORDER, "per partition", 1), _entry("RabbitMQ", SPEED, "50k/s", 2),
                              _entry("NATS", PRICE, "free", 3), _entry("NATS", LICENSE, "Apache-2.0", 3)))
    assert "|" not in md
    assert "### NATS\n\n- **Price**: free [3]\n- **License**: Apache-2.0 [3]" in md
    assert "_Planned as a table, but the checked evidence fills only 4 of its 12 cells._" in md
    assert notes == ["table → list: checked evidence for 4 of 12 cells"]


def test_one_option_or_criterion_left_is_no_table():
    md, notes = draw(_content("table", ["Kafka", "RabbitMQ"], [ORDER, SPEED],
                              _entry("Kafka", ORDER, "per partition", 1), _entry("Kafka", SPEED, "605 MB/s", 3)))
    assert "|" not in md and "### Kafka" in md and "RabbitMQ" in md.split("\n")[-1]
    assert notes[0] == "table → list: checked evidence on Kafka only"


@pytest.mark.parametrize("block", ["table", "sides", "scorecard"])
def test_fewer_than_two_entries_leave_the_prose_alone(block):
    assert draw(_content(block, ["Kafka", "RabbitMQ"], [ORDER, SPEED])) == (
        "", [f"{block} → prose: no entry passed the checks"])
    side = "for" if block == "sides" else ORDER
    assert draw(_content(block, ["Kafka", "RabbitMQ"], [ORDER, SPEED], _entry("Kafka", side, "x", 1))) == (
        "", [f"{block} → prose: only 1 entry passed the checks"])


def test_for_and_against_and_a_missing_side_is_said():
    md, notes = draw(_content("sides", ["Kafka", "NATS"], [],
                              _entry("Kafka", "for", "Replays a topic from any offset", 1),
                              _entry("Kafka", "against", "Needs a cluster to run", 2, 3),
                              _entry("NATS", "for", "One small binary", 4)))
    assert md.split("\n")[2:] == [
        "### Kafka", "",
        "**For**", "", "- Replays a topic from any offset [1]", "",
        "**Against**", "", "- Needs a cluster to run [2][3]", "",
        "### NATS", "",
        "**For**", "", "- One small binary [4]", "",
        "**Against**", "", "- _The sources read name nothing against it._"]
    assert notes == ["for and against: nothing against NATS in the evidence"]


def test_a_scorecard_of_one_thing_has_a_reading_and_the_evidence():
    md, notes = draw(_content("scorecard", ["DuckDB"], [SPEED, LICENSE, PRICE],
                              _entry("DuckDB", SPEED, "scans 1.5 GB/s", 1, reading="strong"),
                              _entry("DuckDB", LICENSE, "MIT", 2, reading="strong")))
    assert "| | Reading | Evidence |\n|---|---|---|\n| **Throughput** | strong | scans 1.5 GB/s [1] |" in md
    assert "The readings (strong, mixed, weak) are Argus's own." in md
    assert notes == ["left out of the scorecard for lack of evidence: Price"]


def test_a_scorecard_of_several_things_puts_the_reading_into_the_cell():
    md, _ = draw(_content("scorecard", ["DuckDB", "SQLite"], [SPEED, LICENSE],
                          *(_entry(o, c, f"{o} {c}", 1, reading=r) for o, c, r in (
                              ("DuckDB", SPEED, "strong"), ("SQLite", SPEED, "weak"),
                              ("DuckDB", LICENSE, "mixed"), ("SQLite", LICENSE, "")))))
    assert "| **Throughput** | **strong**: DuckDB Throughput [1] | **weak**: SQLite Throughput [1] |" in md
    assert "| **License** | **mixed**: DuckDB License [1] | SQLite License [1] |" in md


def test_two_readings_of_one_criterion_make_a_mixed_one():
    entries = [_entry("DuckDB", SPEED, "scans 1.5 GB/s", 1, reading="strong"), _entry("DuckDB", SPEED, "joins spill", 3, reading="weak"),
               _entry("DuckDB", LICENSE, "MIT", 2, reading="strong")]
    md, _ = draw(_content("scorecard", ["DuckDB"], [SPEED, LICENSE], *entries))
    assert "| **Throughput** | mixed | scans 1.5 GB/s [1]; joins spill [3] |" in md
    md, _ = draw(_content("scorecard", ["DuckDB", "SQLite"], [SPEED, LICENSE], *entries, _entry("SQLite", SPEED, "slow", 4)))
    assert "| **Throughput** | **mixed**: scans 1.5 GB/s [1]; joins spill [3] | slow [4] |" in md


def test_a_scorecard_as_a_list_keeps_its_readings():
    md, notes = draw(_content("scorecard", ["DuckDB", "SQLite", "Polars"], [SPEED, LICENSE, PRICE],
                              _entry("DuckDB", SPEED, "scans 1.5 GB/s", 1, reading="strong"),
                              _entry("DuckDB", SPEED, "joins spill", 3, reading="weak"),
                              _entry("SQLite", LICENSE, "public domain", 2), _entry("Polars", PRICE, "free", 4, reading="strong")))
    assert notes[0] == "scorecard → list: checked evidence for 3 of 9 cells"
    assert "- **Throughput** (mixed): scans 1.5 GB/s [1]; joins spill [3]\n" in md and "- **License**: public domain [2]" in md


def test_entries_no_judge_looked_at_are_counted():
    entries = [_entry("A", ORDER, "x", 1), _entry("B", ORDER, "y", 1, judged=None),
               _entry("A", SPEED, "z", 1, judged=None), _entry("B", SPEED, "w", 1)]
    md, _ = draw(_content("table", ["A", "B"], [ORDER, SPEED], *entries))
    assert md.startswith("_Drawn from claims whose quotes were found in the cited sources; 2 of its 4 entries were not "
                         "checked against them._")


def test_a_dropped_entry_can_take_the_table_with_it():
    content = _content("table", ["A", "B"], [ORDER, SPEED], *(_entry(o, c, f"{o}{c}", k) for k, (o, c) in enumerate(
        [("A", ORDER), ("B", ORDER), ("A", SPEED), ("B", SPEED)], start=1)))
    assert "| **Ordering** |" in draw(content)[0]
    assert "|" not in draw(content, keep=lambda e: e["option"] == "A")[0]


def test_no_block_draws_nothing():
    assert draw(None) == ("", []) == draw({}) == draw(_content(None, [], []))


# ---------------------------------------------------------------------------
# The drawn table after the report's formatting passes
# ---------------------------------------------------------------------------

def test_a_table_with_prices_formulas_and_bars_stands_after_the_formatter():
    md, _ = draw(_content("table", ["A", "B"], [PRICE, "Loss", ORDER],
                          _entry("A", PRICE, "$5 to $9", 1), _entry("B", PRICE, "$20/month", 2),
                          _entry("A", "Loss", "$|x|$ of the error", 1), _entry("B", "Loss", "O(n^2) | n log n", 2),
                          _entry("A", ORDER, "a|b", 1), _entry("B", ORDER, "none", 2)))
    assert "$20/month [2]" in md and "a/b [1]" in md
    assert stands(md, autoformat(f"# T\n\n## At a glance\n\n{md}\n\n## Findings\n\n| x |\n|---|\n| y |\n"))


@pytest.mark.parametrize("damage", [
    lambda t: t.replace("| **Ordering** | Aa [1] |", "| **Ordering** | Aa [1] | x |"),        # a cell too many
    lambda t: t.replace("| **Ordering** | Aa [1] | Ba [1] |\n", ""),                          # a row gone
    lambda t: t.replace("|---|---|---|\n", ""),                                               # no longer a table
    lambda t: t.replace("## At a glance", "## Findings"),
])
def test_a_damaged_table_is_noticed(damage):
    md, _ = draw(_content("table", ["A", "B"], [ORDER, SPEED], *(
        _entry(o, c, f"{o}a", 1) for o in "AB" for c in (ORDER, SPEED))))
    text = f"## At a glance\n\n{md}\n\n## Findings\n\nText [1].\n"
    assert stands(md, text)
    assert damage(text) != text and not stands(md, damage(text))


def test_a_list_can_be_asked_for():
    md, notes = draw(_content("table", ["A", "B"], [ORDER, SPEED], *(
        _entry(o, c, f"{o}{c}", 1) for o in "AB" for c in (ORDER, SPEED))), table=False)
    assert "|" not in md and "### A" in md
    assert notes == ["table → list: the table did not survive the report's formatting"]


# ---------------------------------------------------------------------------
# The parts of a system
# ---------------------------------------------------------------------------

def _system(*links, parts=("Producer", "Broker", "Follower", "Consumer")):
    return {**_content("diagram", list(parts), [], *(_entry(a, b, value, k, side="to") for k, (a, b, value) in enumerate(links, 1))),
            "format": "system"}


LINKS = (("Broker", "Consumer", "The broker hands out records to consumers"),
         ("Producer", "Broker", "The producer sends records to the broker"),
         ("Broker", "Follower", "The broker copies them to each follower"))


def test_a_diagram_has_numbered_arrows_and_the_list_that_says_them():
    md, notes = draw(_system(*LINKS))
    assert md.split("\n") == [
        "_Drawn from claims whose quotes were found in the cited sources; each entry was checked against them. "
        "The numbers in the diagram are those of the list._",
        "",
        "```mermaid", "flowchart TD", '    p1["Producer"]', '    p2["Broker"]', '    p3["Follower"]', '    p4["Consumer"]',
        "    p1 -->|1| p2", "    p2 -->|2| p3", "    p2 -->|3| p4", "```",
        "",
        "1. The producer sends records to the broker [2]",
        "2. The broker copies them to each follower [3]",
        "3. The broker hands out records to consumers [1]"]
    assert notes == []


def test_two_links_are_a_list_and_a_part_without_one_is_named():
    md, notes = draw(_system(*LINKS[:2]))
    assert "mermaid" not in md
    assert "- The broker hands out records to consumers [1]\n- The producer sends records to the broker [2]" in md
    assert "_Planned as a diagram, but the checked evidence holds only 2 connections._" in md
    assert "_The sources read say nothing checkable about: Follower._" in md
    assert notes == ["diagram → list: checked evidence for 2 connections", "left out of the list for lack of evidence: Follower"]
    assert draw(_system(LINKS[0])) == ("", ["diagram → prose: only 1 entry passed the checks"])


def test_an_arrow_goes_with_its_entry_and_the_rest_is_numbered_anew():
    links = (*LINKS, ("Consumer", "Broker", "The consumer commits its offset to the broker"))
    md, _ = draw(_system(*links), keep=lambda e: e["option"] != "Producer")
    assert "Producer" not in md.partition("_The sources")[0] and "p1 -->|1|" in md and "|4|" not in md
    assert [line[:2] for line in md.split("\n") if line[:1].isdigit()] == ["1.", "2.", "3."]


def test_the_writers_get_the_list_and_know_of_the_drawing():
    """Without a word about it, one wrote that "the diagram must be built from the component interactions"."""
    text = shown(_system(*LINKS))
    assert text.startswith("(A diagram of these parts, its arrows numbered as below.)\n\n1. The producer sends records to the broker [2]")
    assert "mermaid" not in text and "(A diagram" not in shown(_system(*LINKS[:2])), "too few arrows for one"


def test_a_damaged_diagram_is_noticed():
    md, _ = draw(_system(*LINKS))
    text = f"## At a glance\n\n{md}\n\n## Findings\n\nText [1].\n"
    assert stands(md, autoformat(text))
    assert not stands(md, text.replace('p2["Broker"]', "p2[Broker]"))


def test_a_diagram_that_did_not_survive_is_a_list():
    md, notes = draw(_system(*LINKS), table=False)
    assert "mermaid" not in md and "- The producer sends records to the broker [2]" in md
    assert notes == ["diagram → list: the diagram did not survive the report's formatting"]


def test_no_more_arrows_than_a_diagram_can_hold():
    parts = [f"Part {c}" for c in "ABCDEF"]
    links = [(a, b, "x") for a in parts for b in parts if a != b][:20]
    md, notes = draw(_system(*links, parts=parts))
    assert "|14|" in md and "|15|" not in md and "14. " in md and "15. " not in md
    assert notes == ["left out of the diagram for lack of room: 6 connections"]


def test_lack_of_room_leaves_out_no_part():
    """Its only arrow came last, and the report said that the sources say nothing about it."""
    parts = [f"Part {c}" for c in "ABCDEF"]
    links = [(a, b, "x") for a in parts[:5] for b in parts[:5] if a != b][:16] + [("Part A", "Part F", "x")]
    md, notes = draw(_system(*links, parts=parts))
    assert '"Part F"' in md and "say nothing" not in md and "|14|" in md and "|15|" not in md
    assert notes == ["left out of the diagram for lack of room: 3 connections"]

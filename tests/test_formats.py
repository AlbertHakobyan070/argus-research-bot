"""Report formats (docs/superpowers/specs/2026-12-25-report-formats-design.md): which one a run
gets — the user's choice, then plain words in the request, then the brief's own reading — and what
the brief plans for it: the options and the criteria.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_formats.py -q
"""
from __future__ import annotations

import json

import pytest

from argus.graph.archetypes import TEMPLATES
from argus.graph.brief import BRIEF_SYSTEM, _parse_brief, asked_block, asked_code, asked_format, brief_node, question_code
from argus.graph.run_config import RunConfig

from helpers import fake_engines_snapshot, fake_llm, make_run_config

BLOCKS = {"comparison": "table", "decision": "table", "tradeoffs": "sides", "evaluation": "scorecard", "system": "diagram"}


def test_five_formats_have_a_block_of_their_own():
    assert {name: t["block"] for name, t in TEMPLATES.items() if t["block"]} == BLOCKS
    assert all(t["label"].strip() for t in TEMPLATES.values())


@pytest.mark.parametrize("request_,expected", [
    ("LangGraph vs CrewAI for agents", "comparison"),
    ("compare DuckDB and Polars for analytics", "comparison"),
    ("How does SQLite compare to DuckDB?", "comparison"),
    ("What is the difference between TCP and UDP", "comparison"),
    ("a comparison of vector databases", "comparison"),
    ("pros and cons of microservices", "tradeoffs"),
    ("Kafka vs RabbitMQ: pros and cons", "tradeoffs"),           # the more specific wish wins
    ("Advantages and disadvantages of remote work", "tradeoffs"),
    ("the trade-offs between Kafka and RabbitMQ", "tradeoffs"),
    ("Evaluate DuckDB for embedded analytics", "evaluation"),
    ("please assess the Framework laptop 16", "evaluation"),
    ("evaluate Kafka vs RabbitMQ", "comparison"),
    ("Critically assess the DecisionRAG paper. Check its results versus the baselines.", "evaluation"),
    ("I need a database. Compare DuckDB and Polars.", "comparison"),
    ("Is SQLite good enough as the main database of a small web shop?", "evaluation"),
    ("How good is the Framework laptop 16 for travel?", "evaluation"),
    ("Is SQLite good enough, or PostgreSQL? Compare them.", "evaluation"),       # its first sentence says what it is
    ("Is DuckDB good enough vs Polars", "comparison"),
    ("Winnicott's idea of the good enough mother", None),
    ("How good practice in API design came about", None),
    ("architecture diagram of Kubernetes", "system"),
    ("Draw me how OAuth 2.0 works as a diagram", "system"),
    ("Explain Kafka with a diagram", "system"),
    ("Kafka vs RabbitMQ, with a diagram", "comparison"),
    ("Explain Kafka, not as a diagram", None),
    ("how attention works", None),
    ("Venn diagrams in probability", None),
    ("how to draw a diagram in Figma", None),
    ("the architecture of the Louvre", None),
    ("LLM evaluation methods", None),                            # a topic, not a wish
    ("how did inflation change compared to last year", None),
    ("the CAP theorem and its trade-offs explained", None),
    ("evaluate the integral of x^2 from 0 to 1", None),
    ("the history of comparison shopping sites", None),
    ("", None),
])
def test_plain_words_in_the_request_name_the_format(request_, expected):
    assert asked_format(request_) == expected


@pytest.mark.parametrize("note,block,wanted", [
    # no block yet: the words must ask for one
    ("Make it a table", None, "comparison"),
    ("put the numbers into a table, please", None, "comparison"),
    ("Compare the prices in a table", None, "comparison"),
    ("table please", None, "comparison"),
    ("show them side by side", None, "comparison"),
    ("add a column for the price", None, "comparison"),
    ("add pros and cons", None, "tradeoffs"),
    ("pros/cons please", None, "tradeoffs"),
    ("rate them on a scorecard", None, "evaluation"),
    ("add a diagram", None, "system"),
    ("Draw the architecture, please", None, "system"),
    ("show it as a flowchart", None, "system"),
    ("Architecture diagram, please", None, "system"),
    ("add a visual topology breakdown", None, "system"),
    ("show me the network topology", None, "system"),
    ("Explain topology in more detail", None, None),                    # what the report is about, no wish for a drawing
    ("Topology: say more about it", None, None),
    ("explain flow charts in more detail", None, None),
    ("explain what the phase diagram says", None, None),
    ("compare it with Kafka", None, None),                              # in the text, as always
    ("explain what a hash table does", None, None),
    ("say how the tables are partitioned", None, None),
    ("the number in table 3 is from 2023", None, None),
    ("add a table of contents", None, None),
    ("drop the table", None, None),
    ("make it shorter", None, None),
    # the block there is, changed
    ("add a column for the license", "table", ""),
    ("remove the price column from the table", "table", ""),
    ("the table says 605 MB/s for Kafka, check it", "table", ""),
    ("drop RabbitMQ from the comparison", "table", ""),
    ("compare them with NATS too", "table", ""),
    ("drop the criterion Price", "scorecard", ""),
    ("the pros and cons of NATS are missing", "sides", ""),
    ("show the pros and cons as a list", "sides", ""),
    ("drop the con about the price", "sides", ""),
    ("add another advantage", "sides", ""),
    ("the second drawback is wrong", "sides", ""),
    ("add ZooKeeper to the diagram", "diagram", ""),
    ("the arrow from the broker to the consumer is wrong", "diagram", ""),
    ("make the diagram bigger, with the controller in it", "diagram", ""),
    ("add ZooKeeper to the topology", "diagram", ""),
    ("leave out the topology section", "diagram", ""),
    # another one in its place
    ("turn the table into pros and cons", "table", "tradeoffs"),
    ("pros and cons instead of a table", "table", "tradeoffs"),
    ("make it a scorecard", "table", "evaluation"),
    ("as a table, please", "sides", "comparison"),
    ("turn the table into a diagram", "table", "system"),
    ("a diagram instead of the pros and cons", "sides", "system"),
    ("make it a table", "diagram", "comparison"),
    ("turn the diagram into pros and cons", "diagram", "tradeoffs"),
    ("add a comparison table", "sides", "comparison"),                  # no writer can add one, and one block is shown
    # none
    ("drop the table", "table", "plain"),
    ("No table, please", "table", "plain"),
    ("get rid of the whole table", "table", "plain"),
    ("remove the pros and cons", "sides", "plain"),
    ("no diagram, please", "diagram", "plain"),
    ("turn the diagram into a list", "diagram", "plain"),
    ("write it as prose", "table", "plain"),
    ("turn the table into bullet points", "table", "plain"),
    ("I don't want the table", "table", "plain"),
    ("delete that scorecard, it is nonsense", "scorecard", "plain"),
    # what is not wanted is no wish for it
    ("don't use a table", None, None),
    ("delete that scorecard, it is nonsense", None, None),
    ("keep the table, no scorecard", "table", ""),
    ("no pros and cons, a table", "sides", "comparison"),
    ("don't touch the table", "table", ""),
    ("the numbers are not in the table", "table", ""),
    ("why is there no table?", None, "comparison"),
    ("why is there no table?", "sides", "comparison"),
    ("I'd like a table of the options", None, "comparison"),
    ("there should be a table", None, "comparison"),
    # not about it: the writers' business
    ("no fluff, just the facts", "table", None),
    ("use bullet points instead of long paragraphs", "table", None),
    ("remove the section about history", "table", None),
    ("say more about the architecture", "table", None),
    ("give more detail on the network topology", "table", None),
    ("say how the nodes in a mesh topology find each other", "table", None),
    ("explain the architecture in more depth", None, None),
    ("make it shorter", "table", None),
    ("add the pros and cons of each as well", "table", None),
    ("assess the risks more critically", "table", None),
    ("explain the trade-offs between them in more depth", "table", None),
    ("mention the license in the text", "table", None),
    ("say what the Pro plan costs", "sides", None),
    ("explain the consequences", "sides", None),
])
def test_a_revise_request_changes_the_block_only_when_its_words_name_it(note, block, wanted):
    assert asked_block(note, block) == wanted


@pytest.mark.parametrize("note,wanted,alone", [
    ("add a code example", True, True),
    ("Please add code samples.", True, True),
    ("show me the code", True, True),
    ("can you include a Python snippet for the lazy API?", True, True),
    ("give me the install commands", True, True),
    ("more code examples please", True, True),
    ("remove the code", False, True),
    ("no code, please", False, True),
    ("drop the second code sample", True, True),                       # not all of it: chosen anew
    # more than that: the writers read it too
    ("add a code example and explain the lazy API", True, False),
    ("Make it shorter. Add a code snippet.", True, False),
    ("explain the results in more depth, without code", False, False),
    ("the text never says how it scales; a code sample would help", True, False),
    # no wish for code samples
    ("add the install command to the table", None, False),
    ("no code in the table", None, False),
    ("compare the code quality of both", None, False),
    ("add Claude Code to the table", None, False),
    ("which no-code tools are there?", None, False),
    ("add the open-source code license of each", None, False),
    ("explain what the error code in the log means", None, False),
    ("say more about VS Code and its extensions", None, False),
    ("make it shorter", None, False),
])
def test_what_a_revise_request_wants_of_the_code_samples(note, wanted, alone):
    assert asked_code(note) == (wanted, alone)


@pytest.mark.parametrize("question,wanted", [
    ("Explain Python decorators, with code examples", True), ("What is the time complexity of quicksort? Include code", True),
    ("Show me the commands to install Docker on Ubuntu", True),
    ("How do I group a CSV without code?", False), ("Compare FastAPI and Flask, no code please", False),
    ("Without code, how does a neural network learn?", False), ("How does OAuth work? Don't include any code samples.", False),
    ("Explain Python decorators without code examples in the report.", False), ("Explain OAuth without code in the answer", False),
    ("Explain decorators, no code snippets and no tables", False), ("How do I build a website without code for free?", False),
    # there is no report yet that code could be taken out of: these are what the question is about
    ("How to get rid of legacy code", None), ("How do I deploy without code changes?", None),
    ("Which no code platform is best for a small shop?", None), ("Compare VS Code and Zed", None), ("How does Morse code work?", None),
    ("How do I leave out code in R Markdown output?", None), ("Why do READMEs without code blocks rank lower?", None)])
def test_what_a_question_says_about_code(question, wanted):
    assert question_code(question) is wanted


def test_a_question_about_removing_code_wants_no_less_of_it():
    assert question_code("How to remove dead code from a Python project") is not False


# ---------------------------------------------------------------------------
# The brief
# ---------------------------------------------------------------------------

DRAFT = {"sub_questions": [{"q": "How do they order messages?"}, {"q": "What throughput do they reach?"},
                           {"q": "What speaks against each of them?"}],
         "must_have_keywords": ["Kafka", "RabbitMQ"], "summary": "s", "success_criteria": []}


def _brief(monkeypatch, request, *, config=None, state=None, **reply):
    seen = fake_llm(monkeypatch, lambda system, human: json.dumps({**DRAFT, **reply}))
    out = brief_node({"user_request": request, "run_config": make_run_config("short", **(config or {})), **(state or {})})
    return out["brief"], seen


def test_the_request_beats_the_model_and_the_users_choice_beats_the_request(monkeypatch):
    brief, seen = _brief(monkeypatch, "Kafka vs RabbitMQ", archetype="explainer")
    assert brief["archetype"] == "comparison" and 'archetype "comparison"' in seen[0][1]
    brief, seen = _brief(monkeypatch, "Kafka vs RabbitMQ", archetype="explainer", config={"compose.format": "tradeoffs"})
    assert brief["archetype"] == "tradeoffs" and 'archetype "tradeoffs"' in seen[0][1]
    brief, seen = _brief(monkeypatch, "Kafka internals", archetype="decision")
    assert brief["archetype"] == "decision" and "archetype" not in seen[0][1], "nothing asked for: the brief decides"


def test_the_brief_keeps_the_format_the_words_ask_for(monkeypatch):
    """A choice beats them. Let go on the plan card, it was still taken for theirs."""
    asked = "Compare Kafka and RabbitMQ"
    brief, _ = _brief(monkeypatch, asked, archetype="explainer")
    assert (brief["archetype"], brief["worded"]) == ("comparison", "comparison")
    chosen, _ = _brief(monkeypatch, asked, config={"compose.format": "tradeoffs"})
    assert (chosen["archetype"], chosen["worded"]) == ("tradeoffs", "comparison")
    edited, _ = _brief(monkeypatch, "Kafka", state={"plan_feedback": "shorter", "brief": chosen})
    assert (edited["archetype"], edited["worded"]) == ("comparison", "comparison"), "on Auto they count again"
    assert _brief(monkeypatch, "Kafka internals", archetype="decision")[0]["worded"] == ""


def test_a_system_is_asked_for_its_parts_and_compares_nothing(monkeypatch):
    brief, seen = _brief(monkeypatch, "How does Kafka work?", config={"compose.format": "system"}, options=["Kafka"], criteria=["speed"])
    assert (brief["archetype"], brief["options"], brief["criteria"]) == ("system", [], [])
    assert "which parts it has and what each part does with which other one" in seen[0][1]


def test_the_users_own_words_count_when_intake_rewrote_the_request(monkeypatch):
    brief, _ = _brief(monkeypatch, "Analysis of Kafka and RabbitMQ for event streaming", archetype="explainer",
                      state={"messages": [{"role": "user", "content": "kafka or rabbitmq, pros and cons"}]})
    assert brief["archetype"] == "tradeoffs"


def test_options_are_the_things_the_request_names_in_its_own_spelling(monkeypatch):
    brief, _ = _brief(monkeypatch, "Compare Apache Kafka, RabbitMQ and NATS", archetype="comparison",
                      options=["apache kafka", "RabbitMQ", "rabbitmq", "Pulsar", 7])
    assert brief["options"] == ["Apache Kafka", "RabbitMQ"], "Pulsar is named nowhere, RabbitMQ counts once"
    brief, _ = _brief(monkeypatch, "Compare Apache Kafka and RabbitMQ", archetype="comparison",
                      entities=["Apache Kafka", "RabbitMQ"])
    assert brief["options"] == ["Apache Kafka", "RabbitMQ"], "a reply without options: the entities"
    brief, _ = _brief(monkeypatch, "How Apache Kafka works", archetype="explainer", entities=["Apache Kafka"],
                      options=["Apache Kafka"], criteria=["speed"])
    assert brief["options"] == [] == brief["criteria"], "only a format with a block has them"


@pytest.mark.parametrize("asked,offered,options", [
    ("Compare Cloudflare Code Mode with MCP (Model Context Protocol) servers", ["Cloudflare Code Mode", "MCP servers"],
     ["Cloudflare Code Mode", "MCP servers"]),                              # the brackets of the request may be left out
    ("Evaluate the 'argus-bot' project (https://github.com/x/argus-bot)", ["argus-bot", "GitHub"], ["argus-bot"]),
    ("Compare C++ vs Rust", ["c++", "Rust"], ["C++", "Rust"]), ("C#, F# or Go?", ["C#", "F#", "Go"], ["C#", "F#", "Go"]),
    ("Compare C++17 and C#", ["C", "C++", "C#"], ["C++", "C#"]), ("C or C++?", ["C", "C++"], ["C", "C++"]),      # no C in C++
    ("Compare RestSharp and Flurl", ["RestSharp", "Flurl"], ["RestSharp", "Flurl"]),
])
def test_an_option_skips_brackets_and_is_no_part_of_a_link(asked, offered, options):
    reply = json.dumps({"sub_questions": ["a", "b", "c"], "archetype": "comparison", "entities": offered})
    assert _parse_brief(reply, asked).options == options


def test_the_names_of_a_request_are_the_options_of_a_comparison_only():
    """"Which Telegram bot should I build?": Telegram is where, not what."""
    reply = {"sub_questions": ["a", "b", "c"], "entities": ["Telegram"], "criteria": ["demand"]}
    for archetype, options in (("decision", []), ("evaluation", []), ("tradeoffs", []), ("comparison", ["Telegram"])):
        assert _parse_brief(json.dumps({**reply, "archetype": archetype}), "Which Telegram bot should I build?").options == options


def test_criteria_are_short_distinct_names(monkeypatch):
    brief, _ = _brief(monkeypatch, "Kafka vs RabbitMQ", options=["Kafka", "RabbitMQ"], criteria=[
        " Message  ordering ", "message ordering", "Throughput | latency", "", None, "x" * 80, "License", "Cost",
        "Ease of use", "Clients", "Community"])
    assert brief["criteria"] == ["Message ordering", "Throughput / latency", "License", "Cost", "Ease of use", "Clients"]


def test_an_option_added_in_a_plan_edit_survives_the_next_one(monkeypatch):
    brief, _ = _brief(monkeypatch, "Kafka vs RabbitMQ", options=["Kafka", "RabbitMQ", "NATS", "Redis"],
                      state={"plan_feedback": "shorter", "brief": {"summary": "old", "options": ["Kafka", "RabbitMQ", "NATS"]}})
    assert brief["options"] == ["Kafka", "RabbitMQ", "NATS"]


def test_the_prompt_asks_for_options_criteria_and_the_new_formats():
    for word in ('"tradeoffs"', '"evaluation"', '"options"', '"criteria"'):
        assert word in BRIEF_SYSTEM


# ---------------------------------------------------------------------------
# The user's choice in the run configuration
# ---------------------------------------------------------------------------

def _config(**overrides):
    return RunConfig.from_preset(length="short", engines=fake_engines_snapshot(), origin="telegram", overrides=overrides)


def test_a_run_is_on_auto_until_the_user_chooses():
    assert _config().compose.format == "auto"
    for name in ("auto", "plain", *TEMPLATES):
        assert _config(**{"compose.format": name}).compose.format == name
    with pytest.raises(ValueError, match="listicle"):
        _config(**{"compose.format": "listicle"})


def test_the_choice_survives_a_change_of_length_and_an_old_checkpoint_has_auto():
    rc = _config(**{"compose.format": "tradeoffs"}).rebuild(length="long", engines=fake_engines_snapshot())
    assert (rc.length, rc.compose.format) == ("long", "tradeoffs")
    old = _config().model_dump()
    del old["compose"]["format"]
    assert RunConfig.model_validate(old).compose.format == "auto"

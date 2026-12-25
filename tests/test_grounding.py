"""Tests for src/argus/graph/grounding.py (v4 spec §3 WP-B).

"Mentions the entity" means the FULL entity phrase from ``brief.entities``
(normalised, case-insensitive) occurs in the fetched text — never a single
query token: baseline b5, a nonexistent entity, passed v3's gate because any
one of six generic tokens counted. A source counts only when its digest note
is relevant (relevance ≥ 3) and not of authority 0.

Run with:
    PYTHONPATH='' ./venv/Scripts/python.exe -m pytest tests/test_grounding.py -q
"""
from __future__ import annotations

from pathlib import Path

from argus.graph.grounding import (
    DEFAULT_GROUNDING_THRESHOLD,
    GroundingResult,
    check_grounding,
    grounding_banner,
    grounding_warning_prompt,
    namer,
    normalise,
)


def _state(tmp_path: Path, entities: list[str], docs: list[str], *, relevance=4, authority=1) -> dict:
    fetched, evidence = [], []
    for i, text in enumerate(docs):
        md = tmp_path / f"doc{i}.md"
        md.write_text(text, encoding="utf-8")
        url = f"https://site{i}.example/p"
        fetched.append({"url": url, "title": f"Doc {i}", "markdown_path": str(md), "excerpt": text[:600]})
        evidence.append({"source_id": i + 1, "source_url": url, "relevance": relevance,
                         "authority": authority, "claims": []})
    return {"user_request": "anything", "brief": {"entities": entities}, "fetched": fetched,
            "evidence": evidence}


def test_entity_phrase_not_tokens(tmp_path):
    """A document matching only single tokens of the entity is not a mention."""
    tokens_only = ("Quantum computing is advancing. Llama models are popular. "
                   "Version 9 of the toolkit shipped this week.")
    state = _state(tmp_path, ["Quantum Llama 9"], [tokens_only] * 3)
    r = check_grounding(state)
    assert (r.n_credible, r.mention_count, r.grounded) == (3, 0, False)
    assert r.entity_tokens == ["quantum llama 9"]

    named = "The Quantum-Llama 9 release notes describe the new model in detail."
    r = check_grounding(_state(tmp_path, ["Quantum Llama 9"], [named, named, tokens_only]))
    assert (r.mention_count, r.grounded) == (2, True), "the phrase, normalised and case-insensitive"


def test_the_phrase_is_searched_in_the_full_fetched_text(tmp_path):
    body = "Background. " * 400 + "Late in the text, GLM 5.2 is finally named."
    r = check_grounding(_state(tmp_path, ["GLM 5.2"], [body, body]))
    assert r.mention_count == 2 and r.grounded, "not only the title and the 600-char excerpt"


def test_a_longer_version_does_not_match_a_shorter_entity(tmp_path):
    r = check_grounding(_state(tmp_path, ["GLM 5"], ["GLM 5.2 is out.", "GLM 5.2 again."]))
    assert r.mention_count == 0 and not r.grounded
    r = check_grounding(_state(tmp_path, ["GLM 5.2"], ["glm-5.2 is out.", "GLM 5.2."]))
    assert r.mention_count == 2 and r.grounded


def test_a_possessive_s_is_dropped_on_both_sides(tmp_path):
    assert normalise("Bitcoin's price") == normalise("Bitcoin’s price") == "bitcoin price"
    assert normalise("O'Sullivan's books") == "o sullivan books", "only an 's at a word end"
    docs = ["Bitcoin's price could reach new highs.", "Bitcoin’s price and ETF flows."]
    r = check_grounding(_state(tmp_path, ["Bitcoin price"], docs))
    assert (r.mention_count, r.grounded) == (2, True)


def test_the_names_in_a_text_are_whole_tokens_the_longer_name_first():
    named = namer(["Adam", "AdamW", "GPT-4", "GPT-4o", "Kafka", "Kafka Streams", "C", "C++", "C#", ""])
    assert named("AdamW decouples weight decay") == {"AdamW"}
    assert named("Adam's bias correction") == {"Adam"}
    assert named("GPT-4o costs less than gpt 4; GPT-4.5 is not listed") == {"GPT-4o", "GPT-4"}
    assert named("Kafka Streams joins tables") == {"Kafka Streams"}
    assert named("KafkaStreams runs beside Kafka") == {"Kafka Streams", "Kafka"}
    assert named("C++17 has modules, C# has assemblies") == {"C++", "C#"}, "the sign is part of the name"
    assert named("nothing of the kind") == frozenset() == namer([])("Adam")


def test_a_phrase_spelled_without_its_spaces_matches_whole_tokens(tmp_path):
    """"CrewAI" ↔ "Crew AI", "Hugging Face" ↔ "HuggingFace": the phrase without its
    spaces equals a run of whole tokens; never part of a token."""
    r = check_grounding(_state(tmp_path, ["CrewAI", "Hugging Face"],
                               ["Crew AI on HuggingFace.", "crew-ai and hugging-face."]))
    assert (r.mention_count, r.grounded) == (2, True)
    r = check_grounding(_state(tmp_path, ["Crew AI"], ["CrewAI crews.", "The crewai package."]))
    assert (r.mention_count, r.grounded) == (2, True)
    r = check_grounding(_state(tmp_path, ["CrewAI"], ["A screw aims true.", "Crew aims high.", "Crew AIs."]))
    assert r.mention_count == 0, "a token's part is never a mention"
    r = check_grounding(_state(tmp_path, ["GLM 5"], ["GLM5.2 is out.", "glm 5.2 again."]))
    assert r.mention_count == 0, "a longer version still does not match"


def test_only_relevant_authoritative_sources_count(tmp_path):
    named = "LangGraph interrupts pause a graph."
    weak = check_grounding(_state(tmp_path, ["LangGraph"], [named] * 3, relevance=2))
    assert (weak.n_credible, weak.grounded) == (0, False), "digest relevance < 3 does not count"
    farm = check_grounding(_state(tmp_path, ["LangGraph"], [named] * 3, authority=0))
    assert (farm.n_credible, farm.grounded) == (0, False), "authority-0 sources do not count"


def test_every_entity_needs_the_threshold(tmp_path):
    docs = ["Mamba and the Transformer compared.", "Transformer only.", "Transformer again."]
    r = check_grounding(_state(tmp_path, ["Mamba", "Transformer"], docs))
    assert (r.mention_count, r.grounded) == (1, False), "the least-supported entity decides"
    r = check_grounding(_state(tmp_path, ["Mamba", "Transformer"], docs[:1] * 2))
    assert (r.mention_count, r.grounded) == (2, True)


def test_no_entities_means_nothing_to_check(tmp_path):
    r = check_grounding(_state(tmp_path, [], ["anything"]))
    assert r.grounded is True and r.entity_tokens == []
    assert check_grounding({"user_request": "GLM 5.2", "fetched": []}).grounded is True, (
        "the request's tokens are never the entity")


def test_entities_but_nothing_fetched_is_not_grounded():
    r = check_grounding({"brief": {"entities": ["GLM 5.2"]}, "fetched": [], "evidence": []})
    assert (r.grounded, r.n_credible, r.mention_count) == (False, 0, 0)


def test_threshold_can_be_lowered(tmp_path):
    state = _state(tmp_path, ["GLM 5.2"], ["GLM 5.2 overview"])
    assert check_grounding(state).grounded is False
    assert check_grounding(state, threshold=1).grounded is True


def test_sample_titles_are_collected(tmp_path):
    r = check_grounding(_state(tmp_path, ["Transformer"], ["Transformer"] * 5))
    assert r.sample_evidence_titles == ["Doc 0", "Doc 1", "Doc 2"]


# --- Warning prompt + banner -----------------------------------------

def test_warning_prompt_empty_when_grounded():
    r = GroundingResult(grounded=True, entity_tokens=["transformer"], mention_count=5, n_credible=5, threshold=3)
    assert grounding_warning_prompt(r, "transformer survey") == ""


def test_warning_prompt_non_empty_when_not_grounded():
    r = GroundingResult(grounded=False, entity_tokens=["glm 5.2"], mention_count=1, n_credible=2, threshold=3)
    out = grounding_warning_prompt(r, "GLM 5.2")
    assert "GROUNDING WARNING" in out
    assert "GLM 5.2" in out
    assert "strictly conservative" in out.lower()
    assert "insufficient direct evidence" in out.lower()
    assert "1" in out and "2" in out


def test_banner_empty_when_grounded():
    r = GroundingResult(grounded=True, entity_tokens=["x"], mention_count=5, n_credible=5, threshold=3)
    assert grounding_banner(r) == ""


def test_banner_non_empty_with_counts_when_not_grounded():
    r = GroundingResult(grounded=False, entity_tokens=["unicorns"], mention_count=0, n_credible=2, threshold=3)
    out = grounding_banner(r)
    assert "Limited direct evidence" in out
    assert "0" in out and "2" in out


def test_the_warning_is_about_the_things_the_sources_leave_out(tmp_path):
    """Of three things compared the sources name two: the report is thin on the third, not on its topic."""
    state = _state(tmp_path, ["nim", "c++", "micropython"], ["Nim and C++ side by side"] * 4 + ["MicroPython"])
    r = check_grounding({**state, "user_request": "Nim vs C++ vs MicroPython"})
    assert (r.grounded, r.thin) == (False, ["MicroPython"])
    banner = " ".join(grounding_banner(r).replace("\n> ", " ").split())
    assert "Limited direct evidence" in banner and "fewer than 2 of 5 credible sources mention MicroPython." in banner
    assert "this topic" not in banner and "C++" not in banner
    prompt = grounding_warning_prompt(r, "Nim vs C++ vs MicroPython")
    assert "About MicroPython you MUST be strictly conservative" in prompt and "thin on this topic" not in prompt

    r = check_grounding(_state(tmp_path, ["Nim", "Zig"], ["Rust"] * 4))
    assert r.thin == ["Nim", "Zig"] and "this topic" in grounding_banner(r), "nothing the user asked about: the topic is thin"


def test_default_threshold_constant_matches_documented():
    assert DEFAULT_GROUNDING_THRESHOLD == 2

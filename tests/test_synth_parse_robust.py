"""Robust synthesizer JSON parsing (2026-07-12).

Bug: a Medium 'LangChain vs LangGraph' run fetched 20 sources but shipped
an EMPTY report ('synthesis_no_evidence'). Cause: the weak served model
(llama-4-scout via the proxy's 'auto' route) wrote a valid report whose
'draft_md' value contained LITERAL newlines — invalid JSON. The direct
json.loads failed, and _parse_json_obj's balanced-brace fallback latched
onto the first INNER finding object ({claim, citation_urls, confidence}),
which has no 'findings'/'draft_md' key, so the synthesizer saw empty
findings and emitted a failure block — throwing away a real report.

Contract:
1. _parse_json_obj with require_any= must return the OUTER object even
   when the raw JSON has literal newlines/control chars in string values.
2. It must never return an inner object lacking every required key.
3. The synthesizer can salvage findings from a badly-broken response.
"""
from __future__ import annotations

import json

import pytest

from argus.graph import jsonx
from argus.graph.nodes import _parse_json_obj, _salvage_findings


_NEWLINE_BROKEN = '''```json
{
  "findings": [
    {"claim": "LangChain is a framework for LLM apps", "citation_urls": ["https://a"], "confidence": "high"},
    {"claim": "LangGraph adds stateful graphs", "citation_urls": ["https://b"], "confidence": "high"}
  ],
  "draft_md": "# Comparison

## TL;DR
LangChain vs LangGraph — different tools.

## Key Findings
1. LangChain is a framework [1]
2. LangGraph adds state [2]"
}
```'''


def test_parser_recovers_outer_object_despite_literal_newlines():
    d = _parse_json_obj(_NEWLINE_BROKEN,
                        require_any=("findings", "draft_md", "no_evidence"))
    assert "findings" in d, "must recover the OUTER object, not an inner finding"
    assert len(d["findings"]) == 2
    assert "draft_md" in d and "LangChain vs LangGraph" in d["draft_md"]


def test_parser_require_any_rejects_inner_finding_object():
    # A bare finding object must NOT satisfy a synthesizer parse.
    only_finding = '{"claim": "x", "citation_urls": ["https://a"], "confidence": "high"}'
    with pytest.raises(ValueError):
        _parse_json_obj(only_finding,
                        require_any=("findings", "draft_md", "no_evidence"))


def test_parser_without_require_any_is_unchanged():
    # Backwards-compat: existing callers (intake/planner) pass no require_any.
    d = _parse_json_obj('{"mode": "deep", "cleaned": "x"}')
    assert d["mode"] == "deep"


def test_parser_handles_clean_json():
    d = _parse_json_obj('{"findings": [], "draft_md": "ok", "no_evidence": true}',
                        require_any=("findings", "draft_md", "no_evidence"))
    assert d["no_evidence"] is True


# ---------------------------------------------------------------------------
# findings salvage — last-resort extraction from a broken response
# ---------------------------------------------------------------------------


def test_salvage_findings_extracts_finding_objects():
    broken = '''here is the report {"findings": [
       {"claim": "First claim about X", "citation_urls": ["https://a", "https://b"], "confidence": "high"},
       {"claim": "Second claim about Y", "citation_urls": ["https://c"], "confidence": "medium"}
    ], "draft_md": "totally broken newlines
    everywhere'''
    findings = _salvage_findings(broken)
    assert len(findings) == 2
    assert findings[0]["claim"] == "First claim about X"
    assert findings[0]["citation_urls"] == ["https://a", "https://b"]
    assert findings[1]["confidence"] == "medium"


def test_salvage_findings_empty_when_none():
    assert _salvage_findings("no json at all here") == []
    assert _salvage_findings('{"draft_md": "no findings key"}') == []


# --- LaTeX in JSON strings: a model writes "\frac" with one backslash --------------------------------------------

@pytest.mark.parametrize("tex", [
    r"\frac{a}{b}", r"\beta", r"\bar{x}", r"\theta", r"\text{if }", r"\nu", r"\nabla f", r"\neq 0", r"\rho", r"\right)",
    r"\sum_{i}", r"\mathbb{E}", r"\{x\}", r"\| x \|", r"\, dx", r"\underbrace{a}_{b}", r"\_", r"\%", r"\(x\)",
    r"{\textstyle\sum}", r"\textsc{ate}"])
def test_a_latex_command_with_one_backslash_survives_the_parse(tex):
    """``\\frac`` parsed as a form feed and "rac"; ``\\sum`` made the whole reply unparseable."""
    got = jsonx.parse_json_obj('{"claims": [{"text": "It is %s here."}]}' % tex, require_any=("claims",))
    assert got["claims"][0]["text"] == f"It is {tex} here."


def test_escapes_that_are_right_already_stay_as_they_are():
    want = {"text": "E = \\frac{a}{b}\nThe next line\tand \"quoted\" é / \\\\ end\nnew nodes\rthe rest"}
    assert jsonx.parse_json_obj(json.dumps(want)) == want


@pytest.mark.parametrize("quote", ["the objective $x \\ne 0$ given at\neq. (7),\ne.g. for all\nu in U,\n\ne 2 t \f, \b.",
                                   "\ne.g. the estimator is unbiased", "\neq. (7) holds", "see \ne.g. this and \neq. (7)",
                                   "La crescita \ne lo sviluppo del mercato", "Revenue rose to $5 million in\ne-commerce sales"])
def test_a_quotes_line_break_before_a_short_word_stays(quote):
    """``\\ne`` is also a line break and "e.g."; the evidence check needs the quote as it was."""
    want = {"quote": quote}
    assert jsonx.parse_json_obj(json.dumps(want)) == want
    assert jsonx.salvage_objects(f'{{"claims": [{json.dumps(want)}, {{"quote": "cut', required_keys=("quote",)) == [want]


@pytest.mark.parametrize("quote", [
    r"It is $x\neq0$ here", r"It is $$a\ne b$$ here", r"It is \(x\neq0\) here", r"It is $a$ or $\mu\nu$ here", r"It is (\nu) here",
    r"It is E[\nu] here", r"\nu = 1", r"\neq 0", r"\ne .5", r"p \ne.5", r"the viscosity \nu. It is",
    r"It is $x \ne yz$ here", r"It is $2\nu$ here", r"It costs $5 and $x \ne yz$ here"])
def test_a_short_command_in_a_formula_survives_the_parse(quote):
    assert jsonx.parse_json_obj('{"quote": "%s"}' % quote) == {"quote": quote}


@pytest.mark.parametrize("reply", [r'{"latex": "x \ne yz"}', r'{"latex":"x \ne yz"}', r'{"latex" : "x \ne yz"}', '{"latex":\n    "x \\ne yz"}'])
def test_the_latex_field_is_a_formula_without_dollars(reply):
    assert jsonx.parse_json_obj(reply) == {"latex": r"x \ne yz"}


def test_a_backslash_outside_a_string_changes_nothing():
    assert jsonx.escape_latex(r'\frac {"a": "\frac"}') == r'\frac {"a": "\\frac"}'


def test_salvaged_objects_keep_their_latex():
    text = r'{"claims": [{"text": "the slope \beta", "quote": "\frac{1}{2}"}, {"text": "cut'
    assert jsonx.salvage_objects(text, required_keys=("text", "quote")) == [
        {"text": r"the slope \beta", "quote": r"\frac{1}{2}"}]

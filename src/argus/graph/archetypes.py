"""Report formats, called archetypes in the code (v4 spec §3 WP-I) — plain data, no machinery.

The brief classifies the request into one, or the user picks it
(``compose.format``); it shapes the report WITHIN the length the user picked
("length wins"):

- ``label``: its name for the user. ``block``: what stands under "At a glance"
  — "table" (options by criteria), "sides" (for and against, per option),
  "scorecard" (criteria with a reading), "diagram" (parts and what passes
  between them) or None. Code draws it from checked entries (``content.py``,
  ``glance.py``); no writer is asked for a table.
- ``sectioned``: (title, focus) pairs the outline offers as a hint, inside the
  length's section budget; a lecture keeps its Part I–IV names and applies
  these focuses inside the parts.
- ``flat``: ``body_emphasis`` for the flat (tldr/short) writer and
  ``analyst_emphasis`` for the short analysis.
- ``analyst_sections``: the analysis headings, in order; only forecast and
  decision add the scenarios section.
"""
from __future__ import annotations

TAKEAWAYS = "Key takeaways"
AGREEMENT = "Where sources agree and disagree"
SCENARIOS = "Scenarios and indicators"
IMPLICATIONS = "Implications"
OPEN_QUESTIONS = "Open questions and limits"

ANALYST_CORE = (TAKEAWAYS, AGREEMENT, IMPLICATIONS, OPEN_QUESTIONS)
ANALYST_WITH_SCENARIOS = (TAKEAWAYS, AGREEMENT, SCENARIOS, IMPLICATIONS, OPEN_QUESTIONS)

DEFAULT_ARCHETYPE = "explainer"

MAX_CRITERIA, NAME_CHARS = 6, 40        # of a table or a scorecard; NAME_CHARS: of an option too, they are the heads of a table
MAX_SECTIONS, SECTION_CHARS = 8, 80     # of a format the user wrote
# Headings the report sets itself (assemble.py, glance.py, the appendices of report_builder): no section of a user's.
OWN_HEADINGS = ("tl;dr", "at a glance", "findings", "code samples", "analysis", "worked numbers", "uncited specifics",
                "flagged claims", "degradation notes", "sources", "appendix")

TEMPLATES: dict[str, dict] = {
    "explainer": {
        "label": "Explainer", "block": None,
        "sectioned": [
            ("Background & key concepts", "the terms, history and prerequisites a reader needs first"),
            ("How it works", "the mechanism step by step, with the evidence for each step"),
            ("Current state", "where things stand now: versions, adoption, recent results"),
            ("Trade-offs & limitations", "costs, failure modes and known weaknesses"),
            ("Practical guidance", "when and how to use it, as far as the evidence says"),
        ],
        "flat": {"body_emphasis": "explain what it is and how it works before the details",
                 "analyst_emphasis": "say what the evidence means for someone deciding whether to rely on it"},
        "analyst_sections": ANALYST_CORE,
    },
    "definition": {
        "label": "Definition", "block": None,
        "sectioned": [
            ("Definition & origin", "the accepted definition or definitions and where the term comes from"),
            ("Key properties", "the defining characteristics and how they are recognised or measured"),
            ("Examples & non-examples", "concrete cases that fit the term and near-misses that do not"),
            ("Related concepts & common confusions", "neighbouring terms and frequent misunderstandings"),
        ],
        "flat": {"body_emphasis": "open with the definition in one sentence, then its key properties",
                 "analyst_emphasis": "note where sources define or use the term differently"},
        "analyst_sections": ANALYST_CORE,
    },
    "comparison": {
        "label": "Comparison", "block": "table",
        "sectioned": [
            ("Context & what is compared", "the options, what each is for and the basis of comparison"),
            ("Comparison criteria", "what the options are measured by, why it matters and how it was measured"),
            ("Per-criterion analysis", "criterion by criterion, which option is stronger and why"),
            ("Decision guidance by scenario", "which option fits which situation"),
        ],
        "flat": {"body_emphasis": "go through the key criteria one by one and say which option is ahead and why",
                 "analyst_emphasis": "say which option fits which situation and where the evidence is one-sided"},
        "analyst_sections": ANALYST_CORE,
    },
    "forecast": {
        "label": "Forecast", "block": None,
        "sectioned": [
            ("Current state & baseline", "where things stand today: levels, recent trend, consensus"),
            ("Drivers & mechanisms", "the forces that move the outcome and how they act"),
            ("Scenarios (base, upside, downside)", "the plausible paths, their triggers and their likelihood"),
            ("Leading indicators", "the signals that would show which scenario is unfolding"),
        ],
        "flat": {"body_emphasis": "state the current level and the main drivers before any outlook",
                 "analyst_emphasis": "give the base, upside and downside cases and the indicator that would "
                                     "confirm each"},
        "analyst_sections": ANALYST_WITH_SCENARIOS,
    },
    "sota_review": {
        "label": "State of the art", "block": None,
        "sectioned": [
            ("Taxonomy & landscape", "the families of approaches and how they relate"),
            ("Timeline & milestones", "the key results in order, with dates"),
            ("Leading approaches & results", "the current best methods and their reported numbers"),
            ("Open problems", "what remains unsolved and where results disagree"),
        ],
        "flat": {"body_emphasis": "name the leading approaches and their reported results first",
                 "analyst_emphasis": "say which results look robust and which rest on a single source"},
        "analyst_sections": ANALYST_CORE,
    },
    "howto": {
        "label": "How-to", "block": None,
        "sectioned": [
            ("Prerequisites", "what is needed before starting: tools, versions, access"),
            ("Step-by-step", "the procedure in order, each step backed by the evidence"),
            ("Pitfalls & troubleshooting", "common failures and how to fix them"),
            ("Alternatives", "other ways to reach the same goal and when to prefer them"),
        ],
        "flat": {"body_emphasis": "give the steps in order before any background",
                 "analyst_emphasis": "flag the steps where sources disagree or the evidence is thin"},
        "analyst_sections": ANALYST_CORE,
    },
    "news_update": {
        "label": "News update", "block": None,
        "sectioned": [
            ("What happened", "the event itself: who, what, when, with dates"),
            ("Context", "the background that explains why it matters"),
            ("Reactions & analysis", "how the parties involved and observers responded"),
            ("What to watch", "the next decisions, dates and signals"),
        ],
        "flat": {"body_emphasis": "lead with what happened and when",
                 "analyst_emphasis": "say what is confirmed and what is still reported or disputed"},
        "analyst_sections": ANALYST_CORE,
    },
    "decision": {
        "label": "Decision", "block": "table",
        "sectioned": [
            ("Options", "the realistic choices and what each involves"),
            ("Criteria & evidence", "what the choice should rest on and what the evidence says per option"),
            ("Recommendation by scenario", "which option fits which situation and why"),
            ("Risks", "what could go wrong with each option"),
        ],
        "flat": {"body_emphasis": "lay out the options and the evidence for each before any recommendation",
                 "analyst_emphasis": "give the recommendation per scenario and what would change it"},
        "analyst_sections": ANALYST_WITH_SCENARIOS,
    },
    "tradeoffs": {
        "label": "Pros and cons", "block": "sides",
        "sectioned": [
            ("What is weighed", "the subject or options, what they are used for and what they are measured against"),
            ("What speaks for it", "each advantage with its evidence and the conditions it holds under"),
            ("What speaks against it", "each drawback, cost and failure mode with its evidence"),
            ("When it is worth it", "the situations in which the advantages outweigh the drawbacks, and the others"),
        ],
        "flat": {"body_emphasis": "give the drawbacks as much room as the advantages, each with the conditions it "
                                  "holds under",
                 "analyst_emphasis": "say when the advantages outweigh the drawbacks and what would tip the balance"},
        "analyst_sections": ANALYST_CORE,
    },
    "evaluation": {
        "label": "Evaluation", "block": "scorecard",
        "sectioned": [
            ("What is evaluated and how", "the subject, the criteria and what counts as good for each"),
            ("Results per criterion", "criterion by criterion, what the evidence shows, with the test conditions"),
            ("Strengths and weaknesses", "where it does well and where it falls short, against what"),
            ("Fitness for purpose", "whom it suits, whom it does not, and what nobody has tested"),
        ],
        "flat": {"body_emphasis": "go criterion by criterion: what was measured, by whom and how good the result is",
                 "analyst_emphasis": "say for which purpose the results are good enough and which rest on one source"},
        "analyst_sections": ANALYST_CORE,
    },
    "system": {
        "label": "System map", "block": "diagram",
        "sectioned": [
            ("What it is made of", "each part, what it is for and what it keeps"),
            ("How the parts work together", "what passes between them, which part starts it and what it waits for"),
            ("One case from end to end", "the way of a single request, message or item through the parts, in order"),
            ("Limits and failure cases", "what happens when a part is slow, full or gone, and what the whole depends on"),
        ],
        "flat": {"body_emphasis": "name the parts first, then follow one case through them from start to end",
                 "analyst_emphasis": "say which part the whole depends on and where the sources describe it differently"},
        "analyst_sections": ANALYST_CORE,
    },
}

"""What the console's Recipes page says of report formats, lengths, depths and settings
(docs/superpowers/specs/2026-12-26-recipes-and-settings-design.md).

Pure: a configuration comes from ``RunConfig.from_preset``, as a run's does, or is the one a run was given. ``parts``
puts in words what ``outline``, ``content``, ``insight`` and ``nodes.report_builder`` make of a format at a length;
``tests/test_recipes.py`` holds it to them. The engines of a run are never told."""
from __future__ import annotations

import json
from functools import cache

from .. import report_formats as formats
from ..engines.schema import EnginesSnapshot
from ..graph import glance
from ..graph.archetypes import (AGREEMENT, ANALYST_CORE, ANALYST_WITH_SCENARIOS, IMPLICATIONS, OPEN_QUESTIONS, SCENARIOS,
                                TAKEAWAYS, TEMPLATES)
from ..graph.outline import _MODE_SECTIONS
from ..graph.run_config import _KNOB_GROUPS, PRESETS, RunConfig, _leaves
from ..graph.synthesis_modes import SYNTHESIS_MODES
from .render import render_report

GROUPS = ("recency", *_KNOB_GROUPS)             # in the order a run goes through them

# What each setting does, in one line.
ABOUT = {
    "recency": "Only sources from a recent window: a day, a week, a month or a year. Not set: only a question about recent "
               "events gets one; any: none at all.",
    "research.waves": "Rounds of searching and reading, at most. Another follows only while a part of the question lacks evidence.",
    "research.fetch_per_wave": "Pages opened in one round, at most.",
    "research.total_fetch_cap": "Pages opened in the whole run, at most, the extra rounds for gaps included.",
    "research.gap_fetch_per_wave": "Pages opened in an extra round that fills a gap the review found.",
    "research.per_subq_target": "Pages each part of the question gets first in a round, before the rest go to the best-ranked.",
    "research.coverage_min_strong": "Good sources (relevance 3 or more) each part of the question needs to count as covered.",
    "research.gap_waves_max": "Extra rounds for gaps the review finds, at most.",
    "research.digest_head_chars": "Characters read from the start of a page, or of each part of a long one.",
    "research.digest_mid_chars": "Characters read from its middle as well.",
    "research.digest_chunks_long_doc": "Parts a long document is read in.",
    "research.digest_concurrency": "Pages the models read at the same time.",
    "research.rerank": "A model ranks the pages found before any is opened. Off: ranked by matching words.",
    "research.writer_min_relevance": "How relevant a source must be, from 0 to 5, for the writer to use it.",
    "search.providers_enabled": "Where it searches.",
    "search.exa.max_searches": "Paid Exa searches, at most, those for gaps included.",
    "search.exa.max_contents_pages": "Pages read through Exa's paid page reader, at most.",
    "search.exa.search_type": "Exa's way of searching: auto, fast or instant.",
    "search.exa.num_results": "Results asked for per Exa search.",
    "search.exa.text_max_chars": "Characters of a page's text taken along with an Exa result, at most.",
    "search.exa.text_max_chars_paper": "The same for papers.",
    "search.arxiv.enabled": "Whether arXiv may be searched.",
    "search.arxiv.min_interval_s": "Seconds between two requests to arXiv, as arXiv asks for.",
    "search.arxiv.max_queries_per_run": "Searches on arXiv, at most.",
    "search.github_mode": "How GitHub is searched: Exa limited to github.com, GitHub's own search, or not at all.",
    "search.ddgs_max_results": "Results asked for per DuckDuckGo search.",
    "fetch.chain": "Ways of opening a page, tried in this order until one gives its text.",
    "fetch.max_chars_on_disk": "Characters of a page that are kept, at most.",
    "fetch.max_bytes": "Size of a download in bytes, at most.",
    "fetch.timeout_s": "Seconds to wait for a page.",
    "fetch.concurrency": "Pages opened at the same time.",
    "compose.concurrency": "Sections written at the same time.",
    "compose.allocate_claims": "No step reads this one at present.",
    "compose.dedupe_pass": "Sentences that repeat an earlier section are cut.",
    "compose.section_min_notes": "Sources a section needs to stand alone. With fewer it joins another.",
    "compose.analyst": "The report has an Analysis: takeaways, disagreements, open questions.",
    "compose.calculations": "Worked numbers from cited figures when the question asks for numbers. Off: never.",
    "compose.format": "The report's format. Auto: Argus decides.",
    "compose.criteria": "What its table or scorecard judges by. Empty: question and evidence decide.",
    "compose.sections": "Its section titles, in order. Empty: the format's suggestions.",
    "panel.enabled": "The report is checked before you get it.",
    "panel.grounding": "Each claim is held against the quotes it cites.",
    "panel.coverage": "A check for weak sections and unanswered parts of the question.",
    "panel.precision_mode": "Numbers, dates and amounts without a source are listed at the end. Off: they are not.",
    "panel.judge_batch_size": "Claims the checking model gets at once.",
    "panel.max_compose_revisions": "Rewrites after a check, at most.",
    "panel.coverage_to_research": "A gap the check finds sends the run back to search.",
    "panel.diversity_rerun": "When writer and checker are the same kind of model, another kind checks again.",
    "panel.rewrite_flag_ratio": "Share of rejected claims from which the text is written again.",
}


# ---------------------------------------------------------------------------
# A configuration
# ---------------------------------------------------------------------------

def configuration(length: str, depth: str | None = None, web: str = "exa",
                  choice: formats.Choice = formats.Choice()) -> RunConfig:
    """What a run asked for like this is given, but for its engines: those are set when it starts."""
    return RunConfig.from_preset(length=length, depth=depth, web=web, overrides=choice.overrides(), origin="webapp",
                                 engines=EnginesSnapshot(profile="", resolved_at="", roles={}))


def values(config: RunConfig | dict) -> dict:
    """The settings of a configuration, or of a stored one as it was kept, by their dotted keys."""
    kept = config.model_dump(mode="json") if isinstance(config, RunConfig) else config
    return dict(_leaves({group: kept[group] for group in GROUPS if group in kept}))


def usual(length: str) -> dict:
    """The settings of a run of which only the length was said."""
    return values(configuration(length))


def rows(settings: dict, normal: dict) -> list[dict]:
    """A line per setting: what it does, its value, and the usual one where that differs."""
    return [{"key": key, "group": key.split(".")[0], "about": ABOUT.get(key, ""), "value": value,
             **({"usual": normal[key]} if key in normal and normal[key] != value else {})} for key, value in settings.items()]


def use(kept: dict) -> dict:
    """What ``POST /api/runs`` takes beside the topic to start a run like this stored one; what is usual is left out."""
    overrides = dict(kept.get("overrides_applied") or {})
    own = {name: v for name in ("format", "criteria", "sections") if (v := overrides.pop(f"compose.{name}", None))}
    try:
        formats.spelled_out({"format": "auto", **own})
    except ValueError:                      # set one by one, they need not go together; as a format they must
        overrides |= {f"compose.{name}": v for name, v in own.items()}
        own = {}
    overrides.pop("recency", None)
    said = {"length": kept["length"], "depth": kept["depth"] if kept["depth"] != RunConfig.default_depth(kept["length"]) else None,
            "web": "free" if kept.get("web") == "free" else None, "recency": kept.get("recency"),
            "format": {"format": "auto", **own} if own.keys() - {"format"} else own.get("format"), "overrides": overrides}
    return {key: value for key, value in said.items() if value}


# ---------------------------------------------------------------------------
# What a report is made of
# ---------------------------------------------------------------------------

_BLOCKS = {
    "table": "A table, options by {criteria}. With too little evidence for a table, a list stands there instead.",
    "sides": "What speaks for and against each option.",
    "scorecard": "A scorecard by {criteria}, each with a reading (strong, mixed, weak) and the evidence for it.",
    "diagram": "A diagram of the parts and what passes between them, its arrows numbered like the list under it.",
}
_ANALYSIS = {
    TAKEAWAYS: "What follows from the findings, and how sure it is.",
    AGREEMENT: "What several sources share, and where they contradict each other.",
    SCENARIOS: "What could happen, and the signs to watch for.",
    IMPLICATIONS: "What it means for whoever asked.",
    OPEN_QUESTIONS: "What the evidence does not settle.",
}
_SHORT = {TAKEAWAYS: "What follows from the findings: four at most.", AGREEMENT: "Only when they contradict each other.",
          OPEN_QUESTIONS: _ANALYSIS[OPEN_QUESTIONS]}
_LECTURE = (("Part I", "Background"), ("Part II", "Where things stand; it may be two sections"),
            ("Part III", "Open problems"), ("Part IV", "Practice and exercises"))


def _chars(length: str) -> str:
    mode = SYNTHESIS_MODES[length]
    return f"about {mode.target_chars_min:,} to {mode.target_chars_max:,} characters"


def _part(title: str, about: str, inside=()) -> dict:
    return {"title": title, "about": about, **({"inside": [{"title": t, "about": a} for t, a in inside]} if inside else {})}


def _body(choice: formats.Choice, length: str) -> dict:
    template, most = TEMPLATES.get(choice.format), max(_MODE_SECTIONS[length], len(choice.sections))
    if length == "tldr":
        return _part("Findings", f"One paragraph of {_chars(length)}, with its sources.")
    if choice.sections:
        return _part("Sections", "Yours, with these titles and in this order. One without evidence is left out.",
                     [(title, "Your own section.") for title in choice.sections])
    if not most:
        return _part("Findings", f"One text of {_chars(length)}, with its sources"
                     + (f". The writer is told to {template['flat']['body_emphasis']}." if template else "."))
    if length == "lecture":
        return _part("Sections", f"Up to {most}, named as the parts of a lecture"
                     + (f". Inside them: {'; '.join(focus for _, focus in template['sectioned'])}." if template else "."), _LECTURE)
    return _part("Sections", f"Up to {most}, named after what the evidence holds"
                 + (". The format suggests:" if template else "."), template["sectioned"] if template else ())


def _analysis(choice: formats.Choice, length: str) -> dict:
    heads = TEMPLATES[choice.format]["analyst_sections"] if choice.format in TEMPLATES else ANALYST_WITH_SCENARIOS
    says = _ANALYSIS if choice.format in TEMPLATES else {**_ANALYSIS, SCENARIOS: "Only for a forecast or a decision."}
    if length == "short":
        heads, says = [h for h in heads if h != IMPLICATIONS], {**says, **_SHORT}
    return _part("Analysis", "What Argus makes of the findings, set apart from them.", [(h, says[h]) for h in heads])


def parts(choice: formats.Choice, length: str) -> list[dict]:
    """The parts of a report of this format and length, in their order: ``{"title", "about", "inside"?}``."""
    block, tldr = TEMPLATES.get(choice.format, {}).get("block"), length == "tldr"
    prose = choice.format == "plain" or tldr and choice.format not in TEMPLATES          # as content_node has it
    out = [_part("Executive TL;DR" if length == "lecture" else "TL;DR", "The answer first: four points at most, with their sources.")]
    if block:
        out.append(_part(glance.HEADING, _BLOCKS[block].format(criteria=", ".join(choice.criteria) or "criteria")))
    elif choice.format == "auto" and not prose:
        out.append(_part(glance.HEADING, "A table, pros and cons, a scorecard, a diagram or nothing: Argus decides, "
                                         "from the question and what the evidence holds."))
    out.append(_body(choice, length))
    if not prose:
        out.append(_part("Code samples", "Lines copied word for word from the pages read, " + (
            "where they hold any." if choice.format == "howto" else "when the question calls for code.")))
    if not tldr:
        out.append(_analysis(choice, length))
    notes = [("Flagged claims", "Sentences cut from the text because their sources do not support them."),
             ("Uncited specifics", "Numbers, dates and amounts stated without a source.")]
    if not tldr:
        notes.insert(0, ("Worked numbers", "Calculations from cited figures, when the question asks for numbers."))
    out += [_part("Notes", "Only where there is something to say:", notes),
            _part("Sources", "Every source cited, numbered as in the text.")]
    if SYNTHESIS_MODES[length].include_appendix:
        out.append(_part("Appendix", "How it was researched: the method, the searches and some measures."))
    return out


# ---------------------------------------------------------------------------
# A sample of each block, on an invented case
# ---------------------------------------------------------------------------

def _entry(option: str, criterion: str, value: str, *sources: int, side: str = "", reading: str = "") -> dict:
    return {"option": option, "criterion": criterion, "side": side, "reading": reading, "value": value, "judged": True,
            "evidence": [{"source_id": n, "claim": value, "quote": ""} for n in sources]}


_BOOK, _APP = "Paper notebook", "Notes app"
SAMPLES = {
    "table": {"options": [_BOOK, _APP], "criteria": ["finding an old note", "writing by hand", "cost"], "entries": [
        _entry(_BOOK, "finding an old note", "leafing through it", 2), _entry(_APP, "finding an old note", "typing a word of it", 1),
        _entry(_BOOK, "writing by hand", "with any pen", 2), _entry(_APP, "writing by hand", "only on a tablet with a pen", 1, 3),
        _entry(_BOOK, "cost", "a few euros a book", 2), _entry(_APP, "cost", "free for two devices, then a monthly price", 3)]},
    "sides": {"options": [_BOOK, _APP], "criteria": [], "entries": [
        _entry(_BOOK, "", "needs no power and no account", 2, side="for"),
        _entry(_BOOK, "", "a lost book is lost for good", 1, side="against"),
        _entry(_APP, "", "finds any note by a word in it", 1, side="for"),
        _entry(_APP, "", "the free plan ends at two devices", 3, side="against")]},
    "scorecard": {"options": [_APP], "criteria": ["search", "cost", "privacy"], "entries": [
        _entry(_APP, "search", "finds a note by any word in it", 1, reading="strong"),
        _entry(_APP, "cost", "free for two devices, then a monthly price", 3, reading="mixed"),
        _entry(_APP, "privacy", "its maker can read the notes", 2, reading="weak")]},
    "diagram": {"options": ["Phone", "Sync service", "Laptop", "Backup"], "criteria": [], "entries": [
        _entry("Phone", "Sync service", "The phone sends each new note to the sync service", 1, side="to"),
        _entry("Sync service", "Laptop", "The sync service passes it on to the laptop", 1, side="to"),
        _entry("Laptop", "Backup", "The laptop copies all notes to the backup once a day", 2, side="to")]},
}


@cache
def sample(block: str | None) -> str:
    """The invented case drawn as a report's own block is, as HTML; without its first line, which tells of checks."""
    if block is None:
        return ""
    drawn, _ = glance.draw({"block": block, **SAMPLES[block]})
    return render_report(drawn.split("\n\n", 1)[1])


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------

def _format(row: dict, own: dict[str, formats.Choice]) -> dict:
    """A listed format with what is inside a report of it, for the search and the card."""
    sections = [(title, "") for title in row["sections"]] or TEMPLATES.get(row["format"], {}).get("sectioned", [])
    return {**row, "parts": [{"title": t, "about": a} for t, a in sections],
            "analysis": list(TEMPLATES.get(row["format"], {}).get("analyst_sections", ANALYST_CORE))}


def _length(name: str) -> dict:
    mode, most = SYNTHESIS_MODES[name], _MODE_SECTIONS[name]
    holds = {"tldr": ["The main points", f"one paragraph of {_chars(name)}"],
             "short": [f"One text of {_chars(name)}", "a short analysis"]}.get(
        name, [f"Up to {most} sections", f"{_chars(name)} in all", "the whole analysis"])
    holds += ["a confidence per section"] * mode.include_validated_assessment
    holds += ["an appendix on how it was researched"] * mode.include_appendix
    return {"name": name, "label": mode.label, "about": f"{', '.join(holds[:-1])} and {holds[-1]}.",
            "depth": RunConfig.default_depth(name)}


def _depth(name: str) -> dict:
    def up_to(n: int, what: str) -> str:
        return f"one {what}" if n == 1 else f"up to {n} {what}s"

    rc = configuration("medium", name)
    research, again = rc.research, rc.panel.max_compose_revisions
    about = f"{up_to(research.waves, 'round').capitalize()} of searching, up to {research.total_fetch_cap} pages. " + (
        f"Then {up_to(research.gap_waves_max, 'round')} for gaps and {up_to(again, 'rewrite')} after the checks."
        if research.gap_waves_max else "The claims are checked, but nothing is looked up again.")
    return {"name": name, "about": about,
            "lengths": [mode.label for length, mode in SYNTHESIS_MODES.items() if RunConfig.default_depth(length) == name]}


def made_with(kept: dict, archetype: str | None, own: dict[str, formats.Choice]) -> dict:
    """The format of a run by its stored configuration: the one asked for, else the one Argus chose."""
    compose = kept.get("compose") or {}
    choice = formats.Choice(compose.get("format") or "auto", tuple(compose.get("criteria") or ()), tuple(compose.get("sections") or ()))
    if choice == formats.Choice() and archetype in TEMPLATES:
        return {"format": archetype, "name": archetype, "label": f"{formats.LABELS[archetype]}, chosen by Argus"}
    return {"format": choice.format, "name": next((name for name, c in own.items() if c == choice), choice.format),
            "label": formats.label(choice, own)}


def catalogue(own: dict[str, formats.Choice], runs: list[dict]) -> dict:
    """Everything the page lists: the formats, lengths and depths, the finished reports among the library's ``runs`` whose
    configuration is known, and each setting with its value at every depth."""
    reports = []
    for row in runs:
        if row.get("status") == "done" and row.get("config_json"):
            kept = json.loads(row["config_json"])
            reports.append({**{key: row.get(key) for key in ("run_id", "topic", "updated_at")}, "length": kept["length"],
                            "depth": kept["depth"], "web": kept.get("web", "exa"), **made_with(kept, row.get("archetype"), own)})
    at = [values(configuration("medium", depth)) for depth in PRESETS]
    return {"formats": [_format(row, own) for row in formats.listed(own)], "lengths": list(map(_length, SYNTHESIS_MODES)),
            "depths": list(map(_depth, PRESETS)), "reports": reports,
            "settings": [{"key": key, "group": key.split(".")[0], "about": about, "values": [v[key] for v in at]}
                         for key, about in ABOUT.items()]}

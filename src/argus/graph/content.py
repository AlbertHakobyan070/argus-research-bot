"""What a report shows beside its prose (docs/superpowers/specs/2026-12-25-report-formats-design.md).

Runs between research and outline. One ``content.plan`` call reads the evidence
that came back and decides which block opens the report — a table, for and
against, a scorecard, a diagram or none —, what is compared by which criteria,
and the form of each answer; a format the user asked for stands. ``content.fill``
proposes the entries, one call per option, and each entry must pass two checks:

- code: it rests on 1-3 evidence lines about that option (claims whose quote was
  found on the page), every number in it is in those lines, it is short enough
  for its place and holds no link;
- the panel's grounding judge reads it beside those lines and nothing else.

The options of a diagram are the parts of one system, and one call asks for all
of its arrows. The value of an arrow is a sentence that names the part that acts
and then the other one, and one of its lines names both.

What either rejects is asked for once more with the reason; what fails again
stays empty and is kept under ``rejected``. ``glance.py`` draws what is left when
the report is built: a bad reply can cost an entry, the table or the whole block,
never the report. What the evidence says nothing about is listed in ``gaps``; in
the first round, while a gap wave is left, research runs once more for these alone.
A later pass (that one, a gap wave, Extend) fills only what is empty, from the
notes that are new.

Where the plan finds that the reader needs code, one more call names blocks of it
on the pages read and the lines are copied from there (``samples.py``).
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from itertools import zip_longest
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime

from .. import llm, quarantine
from ..diagram import MAX_LINKS, MAX_PARTS, MIN_PARTS
from ..engines.roles import DEGRADABLE_ROLES
from ..formulas import clip, mask
from . import run_config, samples
from .archetypes import DEFAULT_ARCHETYPE, TEMPLATES
from .brief import MAX_CRITERIA, MAX_OPTIONS, asked_block, asked_code, question_code, short_names
from .calc import _matches, number_readings, stated_numbers
from .glance import HEADING
from .grounding import namer, normalise
from .jsonx import parse_json_obj
from .outline import _ints, usable_notes
from .panel import _words, ground
from .research import _round
from .state import ResearchBrief

logger = logging.getLogger("argus.content")

PLAN, FILL = "content.plan", "content.fill"
_POOL = 3
_ROUNDS = 2                         # a fill and one repair
_PLAN_CHARS, _PLAN_LINE = 12_000, 160
_ASKED_CHARS = 600                  # of a Revise request
RECHOSEN = "rechosen"               # in the content: the reader changed which sources count
_FILL_CHARS, _FILL_LINE = 14_000, 320
_VALUE_CHARS = {"table": 60, "scorecard": 90, "sides": 140, "diagram": 110}
_SLACK = 1.5                        # small models miss the length they are told by a few characters: no reason to lose an entry
_MAX_BULLETS = 2                    # sub-questions answered as a list: a report is prose
_MAX_LINES, _MAX_SOURCES = 3, 2     # what an entry may rest on (the judge is shown three claims of a note)
_PER_CELL = 2
_PER_SIDE = {1: 5, 2: 4}            # points for and against, by the number of options; 3 of each for more: it is a glance
_ENOUGH = 3                         # points on one side: a later pass adds to fewer
_ALIKE = 0.85
_GAPS = 6                           # empty places one search is for
_SIDES = {"for": "Advantages of {}", "against": "Drawbacks, risks and limits of {}"}
_READINGS = ("strong", "mixed", "weak")
_ENDING = re.compile(r"(?:ings?|es?|s|ed)$")

_BLOCKS = {name: t["block"] for name, t in TEMPLATES.items() if t["block"]}

PLAN_SYSTEM = f"""You decide how a research report presents its answer. You get the
user's question, the plan made before the research and the evidence that came
back.

Return ONLY JSON:
{{"format": "<one word of the list below>",
 "why": "<one short sentence for the user>",
 "options": [{{"name": "<thing compared or judged>", "also": ["<other name of it in the evidence>"]}}],
 "criteria": ["<what the options are judged by>"],
 "steps": [<numbers of the sub-questions that ask for a procedure>],
 "bullets": [<numbers of at most {_MAX_BULLETS} whose answer is a list of parallel items>],
 "code": false}}

- format: what opens the report.
  "comparison": a table of two or more things measured by the same criteria;
  "decision": the same table, when the user has to choose one of them;
  "tradeoffs": what speaks for and against one thing or several;
  "evaluation": how good one thing or several are, criterion by criterion;
  "system": a drawing of the parts of one thing and of what passes between them,
  for how it is built or how it works, when the evidence says which part sends
  to, calls, reads or controls which other one;
  "none": prose alone. Take it for a history, a definition, a procedure or news,
  and whenever the evidence measures nothing twice and names no such parts.
- options: the 1-{MAX_OPTIONS} things, those of the plan first and spelled as there;
  others only if the plan names none, or just one for a table. For "system" its
  {MIN_PARTS}-{MAX_PARTS} parts, by the plain names the evidence has for them ("broker"), never a step,
  a property or a result. "also":
  abbreviations or longer names the evidence uses for exactly that thing, never
  a version, a variant or a part of it; [] if there are none.
- criteria: 3-{MAX_CRITERIA} names of at most four words, those of the plan first. The
  evidence must say something about each, for most of the options.
- steps, bullets: the exceptions. Every other sub-question is answered in prose.
- code: true only if the reader will write, call, configure or install something,
  or asks to see code. Lines of it are then copied from the sources.
"""

_OF_ONE = """- Use only what the lines say about this option. A line about something else
  proves nothing.
"""
_RULES = """- "lines": the numbers of the 1-3 lines the entry rests on. Everything the value
  says must be in them.
- Copy a number as the line states it, with its unit and condition. No rounding,
  no arithmetic.
- Where no line says anything, leave the entry out. Never write "not stated",
  never guess: a gap is shown as a gap.
- No citations, links or markup in a value.
"""

FILL_SYSTEMS = {
    "table": f"""You fill one option's cells of a comparison table from numbered
evidence lines.

Return ONLY JSON:
{{"entries": [{{"criterion": 1, "value": "<what the lines say>", "lines": [2, 5]}}, ...]}}

- One entry for each criterion the lines speak about: the most specific thing
  they say about it.
- "value": a phrase for a table cell, its first letter a capital, at most {_VALUE_CHARS["table"]} characters. It
  must answer the criterion as that is worded: a figure for another group, place
  or quantity does not.
- Only where another source states a different value for the same thing, add that
  as a second entry with "differs": true.
{_OF_ONE}{_RULES}""",
    "scorecard": f"""You rate one option criterion by criterion from numbered evidence
lines.

Return ONLY JSON:
{{"entries": [{{"criterion": 1, "reading": "<strong, mixed or weak>",
              "value": "<what the lines say>", "lines": [2, 5]}}, ...]}}

- One entry for each criterion the lines speak about; a second one only if other
  lines call for another reading.
- "value": the measured or stated result, its first letter a capital, at most {_VALUE_CHARS["scorecard"]} characters.
  It must answer the criterion as that is worded: a figure for another group,
  place or quantity does not.
- "reading": how good that result is for the user's question. Leave it out if the
  lines do not allow one.
{_OF_ONE}{_RULES}""",
    "sides": f"""You list what speaks for and against one option from numbered evidence
lines.

Return ONLY JSON:
{{"entries": [{{"side": "for", "value": "<one point>", "lines": [2, 5]}}, ...]}}

- "side": "for" for an advantage, "against" for a drawback, a cost, a risk or a
  limit. Look for drawbacks as hard as for advantages. A neutral fact belongs
  on neither side.
- The weightiest points first, for each side no more than the task allows. One
  point each, no point twice.
- "value": one sentence of at most {_VALUE_CHARS["sides"]} characters, with the condition it
  holds under if the lines name one.
{_OF_ONE}{_RULES}""",
    "diagram": f"""You list what the parts of one system do with each other, from numbered
evidence lines.

Return ONLY JSON:
{{"entries": [{{"from": 1, "to": 2, "value": "<one sentence>", "lines": [3]}}, ...]}}

- "from": the number of the part that acts: it sends, calls, reads, writes, starts
  or controls. "to": the number of the part it acts on.
- One entry for each connection a line states, the main way through the system
  first, at most {MAX_LINKS}. The line must name both parts. Two parts that merely stand
  in one line are not connected, and what a part is or does by itself is no
  connection.
- "value": one sentence of at most {_VALUE_CHARS["diagram"]} characters that names the acting part first,
  then what it does, then the other part: "The producer sends records to the
  broker in batches". Call each part by its name in the list, not by a shorter one.
{_RULES}""",
}

_CITATION = re.compile(r"\s*\[\d+(?:\s*,\s*\d+)*\]")
_EMPHASIS = re.compile(r"(\*\*|`)(.+?)\1")
_LINK = re.compile(r"https?://|\bwww\.|</?[a-z]", re.I)
_LETS_GO = re.compile(r"\b(?:remove|drop|delete|without|only|just|instead|rather than|replace|rename|leave out|omit|exclude|no)\b", re.I)
_REMOVES = re.compile(r"\b(?:remove|drop|delete|leave out|omit|exclude)\b", re.I)
_SPARES = re.compile(rf"\b(?:add|include|keep|(?:only|just)(?! {_REMOVES.pattern}))\b", re.I)        # takes no point away
_ADDS = re.compile(r"\b(?:add(?:ing|s|ed)?|includ(?:e|es|ing)|also|too|plus|another|others?|more|new|extra|missing|misses|needs?)\b", re.I)
_NOTHING = re.compile(          # "not stated in the sources": no value, whatever line it cites
    r"(?:n/?a|unknown|unclear|unspecified|[-–—?]+|no (?:data|info(?:rmation)?|evidence|mention|details?)"
    r"|not (?:stated|specified|mentioned|given|reported|clear|found|known|disclosed|covered|discussed|applicable))"
    r"(?: (?:in|by|from) (?:the |these |any )?(?:\w+ )?(?:sources?|lines?|evidence|texts?|documents?|claims?|pages?))?\.?", re.I)
_COUNT_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                "once": 1, "twice": 2, "double": 2, "doubles": 2, "triple": 3, "triples": 3, "half": 0.5, "halves": 0.5}
_COUNT_WORD = re.compile(rf"\b(?:{'|'.join(_COUNT_WORDS)})\b", re.I)


# ---------------------------------------------------------------------------
# The evidence
# ---------------------------------------------------------------------------

def _lines(state, rc: run_config.RunConfig) -> list[dict]:
    """Every claim a writer may use whose quote was found on its page."""
    notes = usable_notes(state.get("evidence") or [], state.get("fetched") or [], rc.research.writer_min_relevance)
    return [{"source_id": int(n["source_id"]), "title": n.get("title") or "", "relevance": int(n.get("relevance") or 0),
             "claim": " ".join(str(c.get("text") or "").split()), "quote": c.get("quote") or ""}
            for n in notes for c in n.get("claims") or [] if c.get("quote_verified") is True and c.get("text")]


def _singular(text: str) -> str:
    """``text`` as names are compared, each word without its plural: "Brokers" and "broker", "caches" and "cache"."""
    return re.sub(r"y\b", "i", re.sub(r"(?<=ss)es\b|(?<=\bbu)ses\b|(?<=[^\Ws])(?:es?|s)\b", "", normalise(text)))


def _ends(name: str) -> list[str]:
    """"kube controller manager" → "controller manager", "manager"."""
    words = name.split()
    return [" ".join(words[k:]) for k in range(1, len(words))]


def _owners(content: dict) -> tuple[Callable[[str], str], dict[str, str]]:
    """How a text is read for the options' names, and each name of theirs, read so, with its option: the parts of a system
    in the plural too, and by the end of a name that no other part shares ("the scheduler" is the kube-scheduler)."""
    diagram = content["block"] == "diagram"
    like = _singular if diagram else str
    owner = {like(name): o for o in content["options"] for name in (o, *content["also"].get(o, []))}
    ends = Counter(end for o in content["options"] for end in _ends(like(o))) if diagram else {}
    for o in content["options"] if diagram else ():
        owner |= {end: o for end in _ends(like(o)) if ends[end] == 1 and end not in owner}
    return like, owner


def _named(content: dict) -> Callable[[str], set[str]]:
    """A function from a text to the options it names, by any of their names."""
    like, owner = _owners(content)
    found = namer(owner)
    return lambda text: {owner[n] for n in found(like(text))}


def _first(content: dict, text: str) -> str | None:
    """The part that ``text`` names first, by its whole name: "The API server calls the API" begins with the API server."""
    like, owner = _owners(content)
    words, at = like(text).split(), {name.replace(" ", ""): o for name, o in owner.items()}
    return next((at[name] for i in range(len(words)) for j in range(len(words), i, -1)
                 if (name := "".join(words[i:j])) in at), None)


def _sentences(line: dict) -> list[str]:
    """What an evidence line says, sentence by sentence."""
    return [s for text in (line["claim"], line["quote"]) for s in quarantine.sentences(text) or [text]]


def _pages(state, ids: Iterable[int], what: str, rnd: int) -> tuple[dict[int, str], list[str]]:
    """The saved pages of the sources ``ids`` (id → text). One that cannot be read costs only what was wanted of it,
    with a note."""
    fetched, pages, notes = state.get("fetched") or [], {}, []
    for i in ids:
        path = fetched[i - 1].get("markdown_path") if i <= len(fetched) else None
        try:
            if path and Path(path).is_file():
                pages[i] = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            notes.append(f"[r{rnd}] format: no {what} from source {i}: its saved page could not be read ({e.strerror})")
    return pages, notes


def _said(state, content: dict, lines: list[dict], rnd: int) -> tuple[list[dict], list[str]]:
    """What the pages behind ``lines`` say in one sentence about two parts of a system, word for word, and the notes on
    pages that could not be read: the evidence keeps a few claims of a page, and an arrow needs one that names both its
    ends. Each pair of parts has its turn."""
    named, of = _named(content), {ln["source_id"]: ln for ln in lines}
    pages, notes = _pages(state, of, "sentences", rnd)
    pairs: dict[frozenset, list[dict]] = {}
    for i, page in pages.items():
        for sentence in quarantine.sentences(page):
            text = " ".join(sentence.split())
            pair = frozenset(named(text)) if 30 <= len(text) <= 300 else frozenset()
            if 2 <= len(pair) <= 3:
                pairs.setdefault(pair, []).append({**of[i], "claim": text, "quote": text})
    for some in pairs.values():
        some.sort(key=lambda ln: (-ln["relevance"], len(ln["claim"])))
    return [ln for turn in zip_longest(*pairs.values()) for ln in turn if ln], notes


def _about(lines: list[dict], content: dict) -> dict[str, list[dict]]:
    """The lines about each option: those that name it, else those on a page whose title names it
    and no other. With a single option the research was about nothing else. For a diagram, under "",
    those that name two of its parts in one sentence."""
    options, named = content["options"], _named(content)
    if content["block"] == "diagram":
        return {"": [ln for ln in lines if any(len(named(s)) > 1 for s in _sentences(ln))]}
    if len(options) == 1:
        return {options[0]: lines}
    out: dict[str, list[dict]] = {o: [] for o in options}
    for ln in lines:
        here = named(f"{ln['claim']} {ln['quote']}")
        if not here:
            titled = named(ln["title"])
            here = titled if len(titled) == 1 else here
        for o in here:
            out[o].append(ln)
    return out


def _pick(lines: list[dict], budget: int, width: int, words: set[str] = frozenset()) -> list[dict]:
    """The lines one prompt has room for: those sharing a word with ``words`` first, and every
    source has its turn before one has a second."""
    turn: Counter = Counter()
    ranked = []
    for k, ln in enumerate(lines):
        ranked.append((not words & _words(ln["claim"]), turn[ln["source_id"]], -ln["relevance"], k))
        turn[ln["source_id"]] += 1
    out, used = [], 0
    for *_, k in sorted(ranked):
        used += min(len(lines[k]["claim"]), width) + 8
        if used > budget:
            break
        out.append(lines[k])
    return out


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------

def _parse_plan(text: str) -> dict:
    return parse_json_obj(text, require_any=("format", "options", "criteria"))


def _same(a: str, b: str) -> bool:
    """Two names of one thing: equal, or one holds the other ("Apache Kafka" and "Kafka")."""
    return bool(namer([a])(b) or namer([b])(a))


def _distinct(criteria: list[str]) -> list[str]:
    """``criteria`` without one that says an earlier one in other words ("small-model accuracy", "accuracy of small models")
    or leaves its end out ("memory cost", "memory cost per parameter")."""
    out: list[tuple[str, set[str]]] = []
    for name in criteria:
        words = {_ENDING.sub("", w) for w in _words(name)}
        if not any(len(words & seen) >= 0.6 * len(words | seen) or f"{normalise(other)} ".startswith(f"{normalise(name)} ")
                   for other, seen in out if words):
            out.append((name, words))
    return [name for name, _ in out]


def _planned(brief: ResearchBrief, block: str | None) -> list[str]:
    """The options of the plan; what a table compares is no part of a system, and a part is nothing to compare."""
    return brief.options if (block == "diagram") == (_BLOCKS.get(brief.archetype) == "diagram") else []


def _heads(name, split: bool) -> list:
    """``name``; ``split``: "Broker (leader)" as "Broker" and "leader"."""
    m = re.fullmatch(r"(.+?)\s+\((.+)\)\s*", name) if split and isinstance(name, str) else None
    return [m[1], m[2]] if m else [name]


def _plain(groups: list[list[str]], said: list[str]) -> list[list[str]]:
    """``groups`` and, before the first of them, the plain word that several parts' names end with, if the evidence uses
    it more than their names: beside "Leader broker" and "Follower broker" a line on "the broker" is about neither."""
    word = {names[0]: end[-1] for names in groups if (end := _ends(_singular(names[0]))) and end[-1].isalpha()}
    shared = {w for w, n in Counter(word.values()).items() if n > 1} - {_singular(n) for names in groups for n in names}
    out = []
    for names in groups:
        if (w := word.get(names[0])) in shared:
            shared.remove(w)
            longer = [_singular(n) for n in word if word[n] == w]
            found = [namer([w, *longer])(text) for text in said]
            if sum(w in names for names in found) > sum(bool(names - {w}) for names in found):
                out.append([re.split(r"[\s-]+", names[0])[-1]])
        out.append(names)
    return out


def _options(offered: list[dict], brief: ResearchBrief, block: str, lines: list[dict], asked: str) -> tuple[list[str], dict]:
    """What is compared or judged, and the other names of each. The request's options stand; where
    it names none (for a table: fewer than two) those of the planner that two evidence lines name,
    by any of their names. A Revise request (``asked``) adds those it names, or lets some go.
    For a diagram: the parts, of which one line is enough, by the end of a name too, as the evidence is read
    (``_owners``: "a producer" is the Kafka producer), and "Broker" is none of "Broker leader"."""
    diagram = block == "diagram"
    like, same = (_singular, lambda a, b: _singular(a) == _singular(b)) if diagram else (str, _same)
    said = [like(f"{ln['claim']} {ln['quote']}") for ln in lines]
    options = list(_planned(brief, block))
    groups = [names for o in offered
              if (names := short_names([*_heads(o.get("name"), diagram), *(o["also"] if isinstance(o.get("also"), list) else [])]))]
    if diagram and not _LETS_GO.search(asked):                  # "remove the broker" is no wish for that word
        groups = _plain(groups, said)
    if _LETS_GO.search(asked):
        options = [o for o in options if any(same(names[0], o) for names in groups)] or options
    named = [names[0] for names in groups if namer(map(like, names))(like(asked)) and not any(same(names[0], o) for o in options)]
    most = MAX_PARTS if diagram else MAX_OPTIONS
    if named and (options or not diagram):
        options = [*options, *named][:most]
    elif _ADDS.search(asked) or not options or (block == "table" and len(options) < 2):
        heads = {normalise(like(n)) for n in (*options, *(names[0] for names in groups))}
        ends = Counter(end for names in groups for end in _ends(like(names[0]))) if diagram else Counter()
        for name, *more in groups:
            mentions = namer([like(name), *(like(n) for n in more if normalise(like(n)) not in heads),
                              *(end for end in _ends(like(name)) if ends[end] == 1 and end not in heads)])
            if len(options) < most and not any(same(name, o) for o in options) and sum(
                    bool(mentions(text)) for text in said) >= (1 if diagram else 2):
                options.append(name)
    also: dict[str, list[str]] = {}
    taken = {normalise(like(o)) for o in options}
    for names in groups:
        mine = (next((o for o in options if normalise(o) == normalise(names[0])), None)      # "e-cigarettes", not "cigarettes"
                or next((o for o in options if same(o, names[0])), None))
        for n in names if mine else []:
            # a plain word of its own ("the broker") would claim lines about anything; "Lion-VR" is a kind of Lion
            proper = (diagram or any(ch.isupper() or ch.isdigit() for ch in n)
                      or set(normalise(n).split()) & set(normalise(mine).split()))
            if normalise(like(n)) not in taken and proper and not namer([like(mine)])(like(n)) and any(map(namer([like(n)]), said)):
                also.setdefault(mine, []).append(n)
                taken.add(normalise(like(n)))
    return options, also


def _criteria(offered: list[str], brief: ResearchBrief, rc: run_config.RunConfig, asked: str) -> list[str]:
    """The user's own, else those of the plan and what the planner adds. After a Revise request the plan holds
    what the report shows: only a request that lets something go loses one the planner left out, and only
    one that adds something, or names it, gets a new one."""
    if rc.compose.criteria and not asked:
        return short_names(rc.compose.criteria)
    there = brief.criteria
    if offered and _LETS_GO.search(asked):
        there = [c for c in there if any(len(_distinct([o, c])) == 1 for o in offered)]
    if asked and brief.criteria and not _ADDS.search(asked):
        offered = [o for o in offered if _words(o) & _words(asked)]
    return _distinct(short_names([*there, *offered]))[:MAX_CRITERIA]


def _plan(state, rc: run_config.RunConfig, brief: ResearchBrief, lines: list[dict],
          rnd: int, asked: str = "") -> tuple[dict, list[dict], list[str]]:
    """What the report shows: ``(content without entries, model calls, notes)``. ``asked``: a Revise
    request about it; the brief then holds what it shows now."""
    chosen = rc.compose.format if rc.compose.format in TEMPLATES else ""
    name = chosen or (not asked and brief.worded) or brief.archetype
    fixed = bool(chosen or brief.worded or asked)
    planned = _planned(brief, _BLOCKS.get(name))
    subs = "\n".join(f"{k}. {sq.q}" for k, sq in enumerate(brief.sub_questions)) or "(none)"
    evidence = "\n".join(f"[{ln['source_id']}] {clip(ln['claim'], _PLAN_LINE)}" for ln in _pick(lines, _PLAN_CHARS, _PLAN_LINE))
    human = (f"Question: {state.get('user_request') or ''}\n"
             + (f"The user asked for this format, keep it: {name}\n" if fixed
                else f"Format planned before the research: {name if name in _BLOCKS else 'none'}. Change it if the evidence "
                     "calls for another.\n")
             + f"Options of the plan: {'; '.join(planned) or '(none)'}"
             + (" (a table needs at least two: name what it is compared with)\n"
                if _BLOCKS.get(name) == "table" and len(planned) == 1 else "\n") +
             (f"Criteria the user set, keep exactly these: {'; '.join(rc.compose.criteria)}" if rc.compose.criteria and not asked
              else f"Criteria of the plan: {'; '.join(brief.criteria) or '(none)'}")
             + (f'\nThe reader of the report now asks: "{asked}"\nReturn the options and the criteria it should show after '
                "that: all of the plan but what the reader wants gone, and what the reader wants added.\n" if asked else "")
             + f"\n\nSub-questions:\n{subs}\n\n"
             f"Evidence ([source] claim):\n{evidence}\n\nReturn the plan JSON.")
    raw, errors = {}, []
    try:
        res = llm.complete(PLAN, [SystemMessage(content=PLAN_SYSTEM), HumanMessage(content=human)], engines=rc.engines,
                           temperature=0.1, max_tokens=1200, validate=_parse_plan)
        raw, calls = res.parsed, [r.model_dump() for r in res.records]
    except llm.QuotaExhausted:
        raise
    except llm.EngineError as e:           # a profile may lack the role and raise: the block is no reason to end a run
        logger.warning("%s degraded (%s)", PLAN, e)
        calls = [a.model_dump() for a in e.attempts]
        errors.append(f"[r{rnd}] degrade: {PLAN} → {DEGRADABLE_ROLES[PLAN]} ({e})")

    said = str(raw.get("format") or "").strip().lower()
    fmt = name
    if not fixed and said in _BLOCKS:
        fmt = said
    elif not fixed and said == "none" and name in _BLOCKS:
        fmt = DEFAULT_ARCHETYPE
    why = " ".join(str(raw.get("why") or "").split())[:200]
    if fmt != name:
        errors.append(f"[r{rnd}] format: {name} → {fmt}" + (f" ({why})" if why else ""))
    block = _BLOCKS.get(fmt)
    offered = raw.get("options") if isinstance(raw.get("options"), list) else []
    options, also = (_options([o if isinstance(o, dict) else {"name": o} for o in offered], brief, block, lines, asked)
                     if block else ([], {}))
    criteria = _criteria(short_names(raw.get("criteria")), brief, rc, asked) if block in ("table", "scorecard") else []
    if block == "table" and len(options) == 1:
        errors.append(f"[r{rnd}] format: {fmt} → evaluation: only {options[0]} is named in the evidence")
        fmt, block = "evaluation", "scorecard"
    missing = ("" if not block
               else "" if block == "diagram" and len(options) >= MIN_PARTS
               else "fewer than three parts are named in the evidence" if block == "diagram"
               else f"nothing to {'compare' if block == 'table' else 'judge'} is named in the evidence" if not options
               else "no criterion to judge by" if block != "sides" and not criteria else "")
    if missing:
        errors.append(f"[r{rnd}] format: {block} → prose: {missing}")
        block = None
    steps, bullets = (_ints(x if isinstance(x := raw.get(form), list) else [], lambda k: 0 <= k < len(brief.sub_questions))
                      for form in ("steps", "bullets"))
    forms = {**{str(k): "bullets" for k in [k for k in bullets if k not in steps][:_MAX_BULLETS]}, **{str(k): "steps" for k in steps}}
    code = question_code(state.get("user_request") or "")       # the question's own words, then a how-to, then the model;
    if code is None:                                            # the samples are chosen by what the pages hold, or not at all
        code = "howto" in (name, brief.archetype) or raw.get("code") is True
    return {"format": fmt, "from": brief.archetype, "why": why, "block": block, "options": options, "also": also,
            "criteria": criteria, "forms": forms, "entries": [], "rejected": [], "seen": 0,
            "code": code, "samples": []}, calls, errors


# ---------------------------------------------------------------------------
# The entries
# ---------------------------------------------------------------------------

def _slot(entry: dict) -> str:
    return entry["criterion"] or entry["side"]


def _place(entry: dict) -> str:
    return f"{entry['option']} → {entry['criterion']}" if entry["side"] == "to" else _slot(entry)


def _open(content: dict, option: str) -> list[str]:
    """The criteria (or sides) of ``option`` that still want an entry; the parts of a diagram while it has room for arrows."""
    if content["block"] == "diagram":
        return content["options"] if len(content["entries"]) < MAX_LINKS else []
    have = Counter(_slot(e) for e in content["entries"] if e["option"] == option)
    return ([s for s in _SIDES if have[s] < _ENOUGH] if content["block"] == "sides"
            else [c for c in content["criteria"] if not have[c]])


def _gaps(content: dict) -> list[str]:
    """The places without an entry as questions for a search, those of the best-filled criteria first:
    what the sources tell of the others they will tell of these. Of a diagram, the parts no arrow touches."""
    if content["block"] == "diagram":
        drawn = {part for e in content["entries"] for part in (e["option"], e["criterion"])}
        return [f"What does the {o} send to or get from the other parts ({', '.join(p for p in content['options'] if p != o)})?"
                for o in content["options"] if o not in drawn][:_GAPS]
    options, have = content["options"], {(e["option"], _slot(e)) for e in content["entries"]}
    if content["block"] == "sides":
        return [ask.format(o) for side, ask in _SIDES.items() for o in options if (o, side) not in have][:_GAPS]
    filled = Counter(slot for _, slot in have)
    return [f"{o}: {c}" for c in sorted(content["criteria"], key=lambda c: -filled[c])
            for o in options if (o, c) not in have][:_GAPS]


def _parse_entries(text: str) -> list[dict]:
    raw = parse_json_obj(text, require_any=("entries",)).get("entries")
    if not isinstance(raw, list):
        raise ValueError(f"'entries' is {type(raw).__name__}, not a list")
    return [e for e in raw if isinstance(e, dict)]


def _unstated(value: str, evidence: str) -> list[str]:
    """The numbers of ``value`` that ``evidence`` does not state, in digits or in words; the sign and
    the meaning are the judge's business."""
    stated = [abs(x) for x in stated_numbers(_COUNT_WORD.sub(lambda m: f" {_COUNT_WORDS[m[0].lower()]} ", evidence))]
    return [written for written, values in number_readings(value) if not any(_matches(abs(x), stated) for x in values)]


def _entry(raw: dict, content: dict, option: str, slots: list[str], lines: list[dict]) -> tuple[dict, str] | None:
    """A raw entry of a reply as ``(entry, why it cannot stand or "")``; None when it is for no
    place that was asked for."""
    criterion = side = ""
    if content["block"] == "diagram":
        ends = [content["options"][k - 1] for end in ("from", "to") for k in _ints([raw.get(end)], lambda i: 0 < i <= len(slots))]
        if len(ends) < 2 or ends[0] == ends[1]:
            return None
        option, criterion, side = *ends, "to"
    elif content["block"] == "sides":
        side = str(raw.get("side") or "").strip().lower()
    else:
        number = _ints([raw.get("criterion")], lambda i: 0 < i <= len(content["criteria"]))
        criterion = content["criteria"][number[0] - 1] if number else ""
    if (criterion or side) not in slots:
        return None
    value = " ".join(_EMPHASIS.sub(r"\2", _CITATION.sub("", str(raw.get("value") or ""))).split()).rstrip(" .;,")
    cited = raw.get("lines") if isinstance(raw.get("lines"), list) else [raw.get("lines")]
    rests: list[dict] = []
    for i in _ints(cited, lambda i: 0 < i <= len(lines)):
        if len(rests) < _MAX_LINES and len({ln["source_id"] for ln in (*rests, lines[i - 1])}) <= _MAX_SOURCES:
            rests.append(lines[i - 1])
    reading = str(raw.get("reading") or "").strip().lower()
    entry = {"option": option, "criterion": criterion, "side": side,
             "reading": reading if content["block"] == "scorecard" and reading in _READINGS else "", "value": value,
             "evidence": [{k: ln[k] for k in ("source_id", "claim", "quote")} for ln in rests], "judged": None}
    limit, length = _VALUE_CHARS[content["block"]], len(mask(value)[0])
    names, named = "|".join(map(re.escape, (option, *content["also"].get(option, [])))), _named(content)
    unstated = _unstated(value, " ".join([option, criterion, *(f"{ln['claim']} {ln['quote']}" for ln in rests)]))
    why = ("no value: leave out what the lines do not say" if not value or _NOTHING.fullmatch(value)
           else "names no evidence line of the list" if not rests
           else "holds a link or markup" if _LINK.search(value)
           else f"too long: {length} characters, at most {limit}" if length > _SLACK * limit
           else f"{', '.join(unstated)} is in none of the lines it names" if unstated
           else f"must begin with {option}, the part that acts, and then name {criterion}" if side == "to" and not (
               criterion in named(value) and _first(content, value) == option)
           else "none of the lines it names speaks of both parts" if side == "to" and not any(
               {option, criterion} <= named(s) for ln in rests for s in _sentences(ln))
           # "AdamW generalizes better than Adam" speaks for AdamW
           else f"compares something else with {option}: no point for it" if side == "for" and re.search(
               rf"\b(?:than|beats?|outperform(?:s|ed|ing)?) (?:the |plain |standard )?(?:{names})(?!\w)", value, re.I) else "")
    return entry, why


def _repeats(entry: dict, others: list[dict], block: str, differs: bool, room: int) -> bool:
    """``entry`` adds nothing to the ``others`` of its place: the same point again, or a second value
    of the source that gave the first. A cell takes a second one only where the sources differ (a
    table) or its reading is another (a scorecard)."""
    if others and not (block == "sides" or (differs if block == "table" else entry["reading"] != others[0]["reading"])):
        return True

    def key(e: dict) -> set:
        return {(x["source_id"], x["claim"]) if block == "sides" else x["source_id"] for x in e["evidence"]}

    def alike(a: str, b: str) -> bool:
        a, b = normalise(a), normalise(b)
        return a == b or SequenceMatcher(None, a, b, autojunk=False).ratio() >= _ALIKE

    return len(others) >= room or any(
        normalise(entry["value"]) == normalise(o["value"])
        or (bool(key(entry) & key(o)) and alike(entry["value"], o["value"]) if block == "sides" else key(entry) <= key(o))
        for o in others)


def _room(content: dict) -> int:
    """The entries one place has room for."""
    return _PER_SIDE.get(len(content["options"]), 3) if content["block"] == "sides" else _PER_CELL


def _sentence(e: dict) -> str:
    if e["side"] == "to":
        return e["value"]
    if e["side"]:
        return f"{'An advantage' if e['side'] == 'for' else 'A drawback'} of {e['option']}: {e['value']}"
    return f"{e['option']} — {e['criterion']}: {e['value']}"


def _judge(entries: list[dict], state, rc: run_config.RunConfig, calls: list[dict],
           rnd: int) -> tuple[dict[int, str | None], list[dict], list[str]]:
    """The grounding judge on each entry beside its own lines: ``(index → why it is rejected or None,
    model calls, notes)``; an entry without a verdict is not in the first."""
    if not entries or not (rc.panel.enabled and rc.panel.grounding):
        return {}, [], []
    page = {int(n["source_id"]): n for n in state.get("evidence") or []}
    notes = []
    for k, e in enumerate(entries, start=1):
        ids = list(dict.fromkeys(x["source_id"] for x in e["evidence"]))
        notes.append({"source_id": k, "title": "; ".join(page[i].get("title") or "(untitled)" for i in ids),
                      "source_url": " ".join(page[i].get("source_url") or "" for i in ids),
                      "claims": [{"text": x["claim"], "quote": x["quote"], "quote_verified": True} for x in e["evidence"]]})
    findings = [{"id": f"f{k}", "section": HEADING, "sentence": _sentence(e), "source_ids": [k]}
                for k, e in enumerate(entries, start=1)]
    g, _ = ground({"evidence": notes, "model_calls": calls}, rc, findings, rnd, writer_roles=(FILL,), item="glance batch")
    return {int(i[1:]) - 1: why for i, why in g.verdicts.items()}, g.calls, g.errors


def _prompt(request: str, content: dict, option: str, slots: list[str], lines: list[dict], rejected: list[dict]) -> str:
    def called(name: str) -> str:
        return name + (f" (also called {', '.join(also)})" if (also := content["also"].get(name)) else "")

    diagram = content["block"] == "diagram"
    there = [f"- {_place(e)}: {e['value']}" for e in content["entries"] if diagram or e["option"] == option and e["side"]]
    return "\n\n".join(x for x in [
        f"Question: {request}" + ("" if diagram else f"\nOption: {called(option)}"),
        "Parts:\n" + "\n".join(f"{k}. {called(o)}" for k, o in enumerate(content["options"], start=1)) if diagram
        else f"Sides: {', '.join(slots)} (at most {_room(content)} points each)" if content["block"] == "sides"
        else "Criteria:\n" + "\n".join(f"{content['criteria'].index(c) + 1}. {c}" for c in slots),
        "Already listed, do not repeat:\n" + "\n".join(there) if there else "",
        "Evidence lines:\n" + "\n".join(f"[{k}] {clip(ln['claim'], _FILL_LINE)}" for k, ln in enumerate(lines, start=1)),
        "Rejected before. Correct each from the lines, or leave it out:\n" + "\n".join(
            f'- {_place(r)}: "{r["value"]}" — {r["reason"]}' for r in rejected) if rejected else "",
        "Return the entries JSON."] if x)


def _names(e: dict, content: dict, asked: str, former: list[str]) -> bool:
    """A Revise request names this entry ("the throughput of Kafka is wrong"). A point for or against has no name:
    it shares a word with the request, the names of the options (and of the ``former`` ones, those before it) aside.
    An arrow is named where both its ends are."""
    options = list(dict.fromkeys([*content["options"], *former]))
    named = _named({**content, "options": options})(asked) if len(options) > 1 else set(options)
    if e["side"] == "to":
        return {e["option"], e["criterion"]} <= named
    if not e["side"]:
        return e["option"] in named and bool(_words(e["criterion"]) & _words(asked))
    names = _words(" ".join([*options, *(n for also in content["also"].values() for n in also)]))
    return (e["option"] in named or not named) and bool((_words(e["value"]) & _words(asked)) - names)


def _meant(e: dict, content: dict, asked: str, former: list[str]) -> bool:
    """The request takes this entry away or has it looked up again; one that adds points or keeps some touches no point."""
    spares = e["side"] in _SIDES and (_SPARES.search(asked) or (_ADDS.search(asked) and not _REMOVES.search(asked)))
    return not spares and _names(e, content, asked, former)


def _gone(e: dict, content: dict) -> bool:
    """A point or an arrow the reader had removed: the last request that names it did so, now or in an earlier Revise."""
    last = next((r for r in reversed(content.get("requests") or []) if _names(e, content, r["asked"], r["options"])), None)
    return bool(e["side"] and last and _REMOVES.search(last["asked"]) and _meant(e, content, last["asked"], last["options"]))


def _fill(state, rc: run_config.RunConfig, content: dict, lines: list[dict], rnd: int) -> tuple[list[dict], list[str]]:
    """Fill the open places of ``content`` (changed in place) from ``lines`` → ``(model calls, notes)``."""
    block, request, asked = content["block"], state.get("user_request") or "", content.get("asked") or ""
    if asked:
        request += f'\nThe reader asks: "{asked}"'
    about = {o: _pick(mine, _FILL_CHARS, _FILL_LINE, set().union(*map(_words, content["criteria"])) if content["criteria"] else set())
             for o, mine in _about(lines, content).items()}
    calls: list[dict] = []
    errors: list[str] = []
    if block == "diagram":
        said, errors = _said(state, content, lines, rnd)
        used = sum(len(ln["claim"]) + 8 for ln in about[""])
        for ln in said:
            if (used := used + len(ln["claim"]) + 8) > _FILL_CHARS:
                break
            about[""].append(ln)
    rejected: dict[str, list[dict]] = {}

    def ask(option: str):
        slots = _open(content, option)
        try:
            return slots, llm.complete(FILL, [
                SystemMessage(content=FILL_SYSTEMS[block]),
                HumanMessage(content=_prompt(request, content, option, slots, about[option], rejected.get(option, [])))],
                engines=rc.engines, temperature=0.1, max_tokens=1500, validate=_parse_entries, item=option)
        except llm.QuotaExhausted:
            raise
        except llm.EngineError as e:
            return slots, e

    for turn in range(_ROUNDS):
        jobs = [o for o in about if about[o] and _open(content, o) and (turn == 0 or rejected.get(o))]
        with ThreadPoolExecutor(max_workers=_POOL, thread_name_prefix="argus-content") as ex:
            replies = list(ex.map(ask, jobs))
        proposed: list[dict] = []
        of: list[str] = []                      # the job each of them came from
        for option, (slots, res) in zip(jobs, replies):
            if isinstance(res, llm.EngineError):
                calls += [a.model_dump() for a in res.attempts]
                errors.append(f"[r{rnd}] skip: {FILL} {option} ({res})")
                continue
            calls += [r.model_dump() for r in res.records]
            rejected[option] = []
            for raw in res.parsed:
                entry, why = _entry(raw, content, option, slots, about[option]) or (None, "")
                if entry is None:
                    continue
                there = [e for e in (*content["entries"], *proposed) if e["option"] == entry["option"] and _slot(e) == _slot(entry)]
                if _gone(entry, content):
                    continue
                if why:
                    rejected[option].append({**entry, "reason": why})
                elif not _repeats(entry, there, block, str(raw.get("differs")).lower() == "true", _room(content)):
                    proposed.append(entry)
                    of.append(option)
        verdicts, jcalls, jerrors = _judge(proposed, state, rc, calls, rnd)
        calls += jcalls
        errors += jerrors
        for k, entry in enumerate(proposed):
            if (why := verdicts.get(k)) is not None:
                rejected[of[k]].append({**entry, "reason": why})
            else:
                content["entries"].append({**entry, "judged": True if k in verdicts else None})
    drawn = {_place(e) for e in content["entries"] if e["side"] == "to"}
    content["rejected"] += [{k: r[k] for k in ("option", "criterion", "side", "value", "reason")}
                            for o, left in rejected.items() for r in left if _slot(r) in _open(content, o) and _place(r) not in drawn]
    return calls, errors


# ---------------------------------------------------------------------------
# The code samples
# ---------------------------------------------------------------------------

def _samples(state, rc: run_config.RunConfig, sources: dict[int, str], shown: list[dict], request: str,
             rnd: int) -> tuple[list[dict], list[dict], list[str]]:
    """Code from the pages of ``sources`` (id → title), chosen by number and copied: ``(samples, model calls, notes)``.
    What a sample shows is said only where the grounding judge finds it in the code itself."""
    pages, errors = _pages(state, sources, "code", rnd)
    blocks = samples.offer(request, [(i, sources[i], page) for i, page in pages.items()])
    found: list[dict] = []
    calls: list[dict] = []
    rejected: list[str] = []
    for _ in range(_ROUNDS if blocks else 0):
        try:
            res = llm.complete(FILL, [SystemMessage(content=samples.SYSTEM),
                                      HumanMessage(content=samples.prompt(request, blocks, shown, rejected))],
                               engines=rc.engines, temperature=0.1, max_tokens=800, validate=samples.parse, item="code")
        except llm.QuotaExhausted:
            raise
        except llm.EngineError as e:
            calls += [a.model_dump() for a in e.attempts]
            errors.append(f"[r{rnd}] skip: {FILL} code samples ({e})")
            break
        calls += [r.model_dump() for r in res.records]
        for raw in res.parsed:
            sample, why = samples.take(raw, blocks)
            if why:
                rejected.append(f"- block {raw.get('block')}, lines {raw.get('first')}-{raw.get('last')}: {why}")
            elif len(found) < samples.MAX_SAMPLES and not any(set(sample["at"]) & set(s["at"]) or sample["code"] == s["code"]
                                                              for s in found):
                says = " ".join(_EMPHASIS.sub(r"\2", _CITATION.sub("", str(raw.get("shows") or ""))).split()).rstrip(" .;,:")
                found.append({**sample, "shows": "" if _LINK.search(says) or len(says) > _SLACK * samples.SHOWS_CHARS else says})
        if found or not rejected:
            break
    said = [s for s in found if s["shows"]]
    verdicts, jcalls, jerrors = _judge([{"option": "The code", "criterion": "what its lines do", "side": "", "value": s["shows"],
                                         "evidence": [{"source_id": s["source_id"], "claim": s["code"], "quote": ""}]}
                                        for s in said], state, rc, calls, rnd)
    for k, s in enumerate(said):
        s["shows"] = s["shows"] if k in verdicts and verdicts[k] is None else ""
    return [{k: s[k] for k in ("source_id", "language", "code", "shows")} for s in found], calls + jcalls, errors + jerrors


# ---------------------------------------------------------------------------
# The node
# ---------------------------------------------------------------------------

def _emit(runtime: Runtime | None, data: dict) -> None:
    if runtime is not None:
        runtime.stream_writer({"kind": "content", "node": "content", "data": data})


def _still(before: dict, content: dict, asked: str) -> list[dict]:
    """The entries of ``before`` that stand after a Revise request: their place is still there, and it is not
    about them (those are looked up again)."""
    there = content["options"] if content["block"] == "diagram" else content["criteria"]
    return [e for e in before["entries"] if e["option"] in content["options"] and (e["side"] in _SIDES or e["criterion"] in there)
            and not _meant(e, content, asked, before["options"])]


def content_node(state, runtime: Runtime | None = None) -> dict:
    """Decide what the report shows beside its prose, and fill it from the evidence. ``asked`` in the
    content: ``revise_prep`` sent a request about it, which holds for this pass alone; ``RECHOSEN``: the reader
    changed which sources count (``choice.set_aside``), so the outline is next."""
    rc = run_config.require(state)
    brief = ResearchBrief.model_validate(state.get("brief") or {})
    content = dict(state.get("content") or {})
    rechosen = content.pop(RECHOSEN, False)
    before, asked = content, clip(content.pop("asked", ""), _ASKED_CHARS)
    code = asked_code(asked)[0]
    wanted = rc.compose.format if rc.compose.format in TEMPLATES else brief.worded       # the choice, else the words
    prose = rc.compose.format == "plain" or (rc.length == "tldr" and not wanted)     # code only where a Revise asked for it
    if prose and code is None and not content.get("samples"):
        return {"content": None}
    rnd = _round(state)
    if PLAN not in rc.engines.roles:              # a run whose engines snapshot predates the step
        return {"content": None, "errors": [f"[r{rnd}] format: skipped — this run's engines snapshot has no {PLAN} binding"]}
    lines = _lines(state, rc)
    about = bool(asked) and not prose and (code is None or asked_block(asked, before.get("block")) is not None)
    if about and lines:
        content, calls, errors = _plan(state, rc, brief, lines, rnd, asked)
        content["requests"] = [{"asked": asked, "options": before.get("options") or []}]
        if content["block"] and content["block"] == before.get("block"):
            content["entries"] = _still(before, content, asked)
            content["requests"] = [*(before.get("requests") or []), *content["requests"]]
        content.update({k: before[k] for k in ("code", "samples") if k in before}, asked=asked)
    elif content and not about and (prose or code is not None or content["block"] or content["format"] not in _BLOCKS):
        content = {**content, "entries": list(content["entries"]), "rejected": list(content["rejected"])}
        calls, errors = [], []
    elif lines and not prose and code is None:    # the first pass, or one whose evidence was too thin for its block
        content, calls, errors = _plan(state, rc, brief, lines, rnd)
    else:
        fmt = wanted or brief.archetype
        content = {"format": fmt, "from": brief.archetype, "why": "", "block": None, "options": [], "also": {}, "criteria": [],
                   "forms": {}, "entries": [], "rejected": [], "seen": 0, "code": False, "samples": []}
        calls, errors = [], ([f"[r{rnd}] format: {_BLOCKS[fmt]} → prose: no claim with a quote found in its source"]
                             if fmt in _BLOCKS and not prose and code is None else [])
    label = TEMPLATES[content["format"]]["label"]
    if content["block"] and (about or not asked):
        _emit(runtime, {"format": label, "options": content["options"], "criteria": content["criteria"]})
        fresh = [ln for ln in lines if asked or ln["source_id"] > content["seen"]]
        if fresh:
            more, notes = _fill(state, rc, content, fresh, rnd)
            calls, errors = calls + more, errors + notes
        unjudged = sum(e["judged"] is None for e in content["entries"])
        _emit(runtime, {"format": label, "entries": len(content["entries"]) - unjudged, "rejected": len(content["rejected"]),
                        "unjudged": unjudged})
        if asked and all(content[k] == before.get(k) for k in ("block", "options", "criteria", "entries")):
            errors.append(f"[r{rnd}] format: your request changed nothing in the {content['block']} (Extend looks for more sources)")
    content.pop("asked", None)
    there = content.get("samples") or []
    content["code"] = code if code is not None else bool(content.get("code"))
    content["samples"] = there if content["code"] else []
    if content["code"] and (code or not there):
        sources = {ln["source_id"]: ln["title"] for ln in lines if code or ln["source_id"] > content["seen"]}
        request = (state.get("user_request") or "") + (f'\nThe reader asks: "{asked}"' if code else "")
        found, more, notes = _samples(state, rc, sources, there, request, rnd)
        content["samples"], calls, errors = found or there, calls + more, errors + notes
    if code is not None and content["samples"] == there:
        errors.append(f"[r{rnd}] format: " + ("no code sample that fits was found on the pages read (Extend looks for more sources)"
                                              if code else "there was no code sample to remove"))
    content["gaps"] = _gaps(content) if content["block"] else []         # an Extend asks for them too
    again = (content["gaps"] and rnd == 1 and "searched" not in content
             and int(state.get("gap_waves") or 0) < rc.research.gap_waves_max)
    if again:
        content["searched"] = content["gaps"]
    content["next"] = ("research" if again else "outline" if rechosen or not asked    # a Revise keeps its outline, and its text too
                       else "report_builder" if state.get("compose_runs") else "compose")   # where revise_prep reset nothing
    content["seen"] = max((int(n["source_id"]) for n in state.get("evidence") or []), default=0)
    checked = sum(e["judged"] is not None for e in content["entries"])
    unjudged = f"{len(content['entries']) - checked} not checked, " if checked < len(content["entries"]) else ""
    out = {"content": content, "model_calls": calls, "errors": errors, "messages": [{"role": "assistant", "content": (
        f"🧩 {label}: {checked} checked entries, {unjudged}for {', '.join(content['options'])}." if content["block"]
        else f"🧩 {label}: prose, no table.") + (f" Code samples from the sources: {len(content['samples'])}." if content["samples"] else "")}]}
    effective = {"archetype": content["format"], **({"options": content["options"], "criteria": content["criteria"]}
                                                     if content["block"] else {})}
    if any(getattr(brief, k) != v for k, v in effective.items()):
        out["brief"] = brief.model_copy(update=effective).model_dump()      # outline, analyst and the bot read it there
    return out


def route_after_content(state) -> str:
    return (state.get("content") or {}).get("next") or "outline"


__all__ = ["content_node", "route_after_content", "PLAN", "FILL", "PLAN_SYSTEM", "FILL_SYSTEMS"]

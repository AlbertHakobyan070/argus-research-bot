"""Brief node — scoping (replaces v2 planner + planner_reflect).

Turns the user request into a ResearchBrief: sub-questions with
source-kind hints, keywords, success criteria, and (v4, spec §3 WP-I) the
report archetype, time sensitivity with a recency hint, the academic flag
and the entity phrases the grounding check looks for. NO URLs — the scout
searches live, so the LLM never gets a chance to invent links (the v2
hallucinated-URL bug class is structurally impossible here). The links the
USER typed are read first (``anchors``): the brief drafts from an excerpt of
each, and each one read becomes a pinned source.

A v2-compatible ``plan`` dict is emitted alongside the brief so the
Telegram plan-gate renderer (``_format_plan``) works unchanged.

``brief.draft`` runs through ``llm.complete``; the parser is its validate
hook, so an unparseable reply is nudged, retried and recorded, and a role
whose engines are exhausted raises (spec §2.1: ``brief.draft`` must raise —
there is no generic fallback brief). Quality gate: deterministic checks
(sub-question count, no verbatim echo of the request, keyword coverage)
with ONE bounded re-draft — the v2 planner_reflect behaviour, folded into
the node.
"""
from __future__ import annotations

import json
import re

from langchain_core.messages import HumanMessage, SystemMessage

from .. import llm
from ..engines.ledger import SpendLedger
from . import run_config
from .anchors import brief_context, plan_view, read_anchors
from .archetypes import DEFAULT_ARCHETYPE, MAX_CRITERIA, NAME_CHARS, TEMPLATES
from .grounding import normalise
from .jsonx import parse_json_obj
from .state import ResearchBrief, SubQuestion

BRIEF_SYSTEM = """You are Argus's research scoper.

Given a research topic/question, produce a research brief that a team of
search agents will execute against live web/arXiv/GitHub search.

Rules:
- 4-7 sub_questions. Each must probe a DIFFERENT aspect (background,
  current state, comparisons, limitations, applications, evidence...).
  Never echo the topic back as a sub-question.
- Each sub_question gets a kind hint for search routing:
  "paper" (academic/arXiv), "repo" (code/GitHub), "web" (news/docs/blogs),
  "mixed" (unsure).
- must_have_keywords: 3-8 distinct signal words/phrases for relevance
  filtering.
- success_criteria: 2-4 statements describing what a COMPLETE answer
  must contain.
- archetype: the report shape that fits the request best, one of
  "explainer" (how something works / what it is), "definition" (what a
  term means), "comparison" (X vs Y, differences, which is better),
  "forecast" (outlook, prediction, future prices or trends), "sota_review"
  (state of the art: approaches and results), "howto" (steps to do or
  build something), "news_update" (what happened recently), "decision"
  (which option to choose for a goal), "tradeoffs" (what speaks for and
  against one thing or several: pros and cons), "evaluation" (how good
  something is, judged by criteria).
- options: for "comparison", "decision", "tradeoffs" and "evaluation" the
  1-6 things that are compared, weighed or judged, spelled as in the
  request ("pros and cons of microservices" → ["microservices"]); [] when
  the request names none ("best vector database for search").
- criteria: for the same four, 3-6 short names of what to judge the
  options by ("memory use", "license", "cost per month"), those that
  matter for this request. The sub_questions together must ask for each of
  them, for every option, and for what speaks AGAINST each option too.
- time_sensitive: true when the answer depends on recent events or data
  (prices, news, releases, "latest", "this month"), else false.
- recency_hint: when time_sensitive, how recent the sources must be —
  "d" (a day), "w" (a week), "m" (a month) or "y" (a year); else null.
- is_academic_topic: true when peer-reviewed research is the main
  evidence (science, medicine, ML research); false for products, markets,
  news and how-tos.
- entities: up to 6 proper names the request is about — products,
  models, organisations, people, projects, places — copied as written in
  the request. Never a date, period, price, metric or generic noun:
  "Bitcoin price outlook for Q4" → ["Bitcoin"];
  "LangGraph vs CrewAI" → ["LangGraph", "CrewAI"];
  a general topic that names nothing specific ("causes of inflation") → [].
- When the request comes with CONTEXT FROM THE USER'S LINKS, those pages
  are what the request is about or refers to: write sub-questions about
  that specific project, product or page (what it is and does, who it is
  for, how it is built, how it compares), name it in entities, and use
  its own terms in the keywords — never only the generic market around it.
- Do NOT include URLs anywhere. Live search finds the sources.

Return ONLY JSON:
{
  "sub_questions": [{"q": "...", "kind": "paper|repo|web|mixed"}, ...],
  "must_have_keywords": ["...", "..."],
  "summary": "1-2 sentence brief summary",
  "success_criteria": ["...", "..."],
  "archetype": "<one of the archetypes above>",
  "time_sensitive": <true|false>,
  "recency_hint": <"d"|"w"|"m"|"y"|null>,
  "is_academic_topic": <true|false>,
  "entities": ["<proper name>", ...],
  "options": ["<thing compared or judged>", ...],
  "criteria": ["<what it is judged by>", ...]
}
"""

_MAX_ENTITIES = 6
MAX_OPTIONS = MAX_CRITERIA
# Plain words that ask for a format, the more specific wish first. A topic that only contains the word ("LLM
# evaluation methods", "compared to last year") is no wish.
_ASKED = (
    ("tradeoffs", re.compile(r"\bpros\b.{0,20}\bcons\b|\badvantages\b.{0,20}\b(?:disadvantages|drawbacks)\b"
                             r"|\bstrengths\b.{0,20}\bweaknesses\b|\bbenefits\b.{0,20}\b(?:drawbacks|risks|downsides)\b"
                             r"|\bupsides?\b.{0,20}\bdownsides?\b|\btrade-?offs? (?:of|between)\b", re.I | re.S)),
    ("comparison", re.compile(r"\bvs\b|\bversus\b|\bcompar(?:e|ing)\b|\bcomparison (?:of|between)\b"
                              r"|\bdifferences? between\b", re.I)),
    ("evaluation", re.compile(r"\A\W*(?:please |can you |could you )?(?:\w+ly )?(?:evaluate|assess|rate)\b"
                              r"(?! (?:the |this )?(?:integral|limit|expression|sum|product|derivative)\b)"
                              r"|\A\W*(?:is|are|will|would|can|does|do)\b[^.!?\n]*\bgood enough\b|\bhow good (?:is|are)\b"
                              r"|\bscore ?card\b", re.I)),
    ("system", re.compile(r"(?<!not )\b(?:with|as|plus|including|and) (?:an? |one )(?:(?:simple|small|clear|architecture|system|block|flow) )*"
                          r"(?:diagrams?|flow ?charts?)\b"
                          r"|\b(?:architecture|system|block|component|network|topology|data ?flow) (?:diagram|map) (?:of|for)\b"
                          r"|\A\W*(?:please |can you |could you )?(?:draw|sketch) (?:me |us )?(?:how|the|its|an?)\b"
                          r"|\A\W*(?:an? |the )?(?:diagram|flow ?chart) of\b", re.I)),
)
# The words of a Revise request for the block under "At a glance" (content.py).
_TABLE = r"(?<!hash )(?<!truth )(?<!lookup )(?<!routing )(?<!database )(?:tables?|matrix)\b(?! of contents| \d)"
_CARD = r"score ?cards?\b"
_DIAGRAM = r"(?<!phase )(?<!venn )(?:diagrams?|flow ?charts?|system map|topology (?:map|breakdown)|visual topology)\b"
_SIDES = r"(?:pros\b.{0,8}\bcons|advantages\b.{0,20}\b(?:disadvantages|drawbacks))\b"
_NO_BLOCK = (r"(?<!there )(?<!there is )(?<!there's )(?<!there’s )\b(?:no|without|remove|drop|delete|skip|omit|leave out|get rid of"
             r"|(?:don['’]?t|do not) (?:use|want|need|show|include|put|make|add|give(?: me)?)) (?:(?:an?|any|all|the|that|this|whole|entire"
             rf"|comparison|summary) )*(?:{_TABLE}|{_CARD}|{_SIDES}|{_DIAGRAM})(?!'?s? (?:row|column|cell|head))"
             rf"|\b(?:{_TABLE}|{_CARD}|{_DIAGRAM})[^.!?\n]{{0,20}}\b(?:into|to|as) (?:an? )?(?:\w+ )?(?:lists?|bullets?|text|prose|paragraphs?)\b"
             r"|\b(?:as|in|into|only|just) (?:(?:plain|running|normal) )?prose\b|\b(?:as|into) (?:(?:plain|running|normal) )?text\b")
_WANTS = (r"\b(?:make|put|turn|convert|show|present|format|add|use|include|give|want|like|need|prefer|draw|create|should be"
          r"|there(?: is|['’]s) no|is there no)\b[^.!?\n]{0,50}?\b")
_A_TABLE = (rf"\A\W*(?:an? )?(?:(?:comparison|summary) )?{_TABLE}|{_WANTS}{_TABLE}|\b(?:as|in(?:to)?) (?:an? |one )?(?:\w+ )?{_TABLE}"
            r"|\bside[- ]by[- ]side\b|\badd (?:an? |another |one )?(?:\w+ )?(?:column|row)\b")
_A_DIAGRAM = (r"\A\W*(?:an? )?(?:(?:simple|small|mermaid|architecture|system|block|component|sequence|network|topology|(?:data ?)?flow) )?"
              rf"{_DIAGRAM}|{_WANTS}{_DIAGRAM}|\b(?:as|with|in(?:to)?) (?:an? |one )?(?:\w+ )?{_DIAGRAM}"
              r"|\b(?:draw|sketch) (?:me |us )?(?:how|the|its|it|an?)\b|\bshow (?:me |us )?(?:the|its|an?) (?:\w+ )?topology\b")
_INTO_SIDES = rf"\b(?:into|as|to|use|make (?:it|this|that|them)) (?:an? |the )?(?:list of )?{_SIDES}"
_PARTS = r"\b(?:columns?|rows?|cells?|criteri(?:on|a))\b|\bat a glance\b"

# A normalised token that names a period or a number, never a thing (spec §3 WP-I).
_PERIOD_TOKEN = re.compile(r"q[1-4]|h[12]|fy\d{2,4}|\d+(?:\.\d+)*|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?"
                           r"|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?"
                           r"|nov(?:ember)?|dec(?:ember)?")

_LINK = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)+/\S*")

MIN_SUB_QUESTIONS = 3
VERBATIM_OVERLAP = 0.9


def _overlap_ratio(text: str, reference: str) -> float:
    t_words = {w for w in re.findall(r"\w+", (text or "").lower()) if len(w) > 2}
    r_words = {w for w in re.findall(r"\w+", (reference or "").lower()) if len(w) > 2}
    if not t_words:
        return 0.0
    return len(t_words & r_words) / len(t_words)


def check_brief_quality(brief: ResearchBrief, user_request: str) -> list[str]:
    """Deterministic quality checks. Returns list of failure descriptions."""
    failures: list[str] = []
    if len(brief.sub_questions) < MIN_SUB_QUESTIONS:
        failures.append(
            f"only {len(brief.sub_questions)} sub_questions "
            f"(need >= {MIN_SUB_QUESTIONS})")
    for i, sq in enumerate(brief.sub_questions):
        if _overlap_ratio(sq.q, user_request) >= VERBATIM_OVERLAP:
            failures.append(
                f"sub_question #{i} is a verbatim echo of the request")
            break
    if not brief.must_have_keywords:
        failures.append("no must_have_keywords")
    else:
        req_words = {w for w in re.findall(r"\w+", user_request.lower())
                     if len(w) > 2}
        hay = " ".join(brief.must_have_keywords).lower()
        if req_words and not any(w in hay for w in req_words):
            failures.append("keywords share no word with the request")
    return failures


def _flag(value) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def _entities(raw, asked: str) -> list[str]:
    """The entity phrases, lower-cased and whitespace-collapsed, kept only
    when ``asked`` (the request, any plan feedback and the previous brief's
    entities) names them — compared the way the grounding check normalises
    them — so an invented name or abbreviation never becomes something the
    documents must contain; a phrase made only of period/number tokens
    ("Q4", "FY26", "March 2025") is no entity; one per normalised form, at
    most ``_MAX_ENTITIES``."""
    hay = f" {normalise(asked)} "
    out: list[str] = []
    keys: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, str):
            continue
        phrase = " ".join(item.lower().split())
        key = normalise(phrase)
        if (key and key not in keys and f" {key} " in hay
                and not all(_PERIOD_TOKEN.fullmatch(t) for t in key.split())):
            out.append(phrase)
            keys.add(key)
    return out[:_MAX_ENTITIES]


def asked_format(request: str) -> str | None:
    """The format that plain words in ``request`` ask for ("A vs B", "pros and cons", "evaluate …"), else None.
    One that opens with "assess …" is a comparison only if its first sentence says so."""
    found = [name for name, wish in _ASKED if wish.search(request or "")]
    if found[:2] == ["comparison", "evaluation"]:
        first = re.split(r"(?<=[.!?])\s", request.strip(), maxsplit=1)[0]
        return "comparison" if dict(_ASKED)["comparison"].search(first) else "evaluation"
    return found[0] if found else None


def asked_block(note: str, block: str | None) -> str | None:
    """What a Revise request wants of the ``block`` under "At a glance" ("table", "scorecard", "sides", "diagram" or None),
    by its words: another format, "plain" (no block), "" (this one with other rows, columns or values) or None
    (its words name no block: the writers' business, as ever)."""
    unwanted = " ".join(m.group(0) for m in re.finditer(_NO_BLOCK, note, re.I | re.S))
    wanted = re.sub(_NO_BLOCK, " ", note, flags=re.I | re.S)
    own = (r"\b(?:pros|cons?|(?:dis)?advantages?|drawbacks?)\b" if block == "sides" else rf"\b{_DIAGRAM}|\b(?:arrows?|topology)\b" if block == "diagram"
           else rf"\b{_TABLE}|\bcomparison\b" + (rf"|{_CARD}" if block == "scorecard" else ""))

    def says(pattern: str, text: str = wanted) -> bool:
        return re.search(pattern, text, re.I | re.S) is not None

    # a writer can add two lists, but no table and no drawing: only for those does the block there is have to go by its words
    if block != "sides" and says(_SIDES) and (not block or says(_INTO_SIDES) or says(r"\binstead\b|\brather than\b")):
        return "tradeoffs"
    if block != "scorecard" and says(_CARD):
        return "evaluation"
    if block in (None, "sides", "diagram") and says(_A_TABLE):
        return "comparison"
    if block != "diagram" and says(_A_DIAGRAM):
        return "system"
    if block and says(rf"{own}|\b(?:prose|text)\b", unwanted):
        return "plain"
    if block and (says(own) or block != "diagram" and (says(_PARTS) or asked_format(wanted) == "comparison")):
        return ""
    return None


_WORD = r"[\w.+#'-]+"
_OF_BLOCK = r"(?! (?:to|in|into|of|from) (?:the|a|this|that|your) (?:table|scorecard|list|row|column))"
_CODE = (r"\bcode[ -](?:samples?|examples?|snippets?|blocks?|listings?)\b|\b(?:example|sample) code\b|\bsnippets?\b"
         r"|\b(?:show|give|see|add|include|want|need|provide|insert|put|remove|drop|delete|cut|omit|skip|no|without)"
         rf"(?: {_WORD}){{0,3}}? (?<!claude )(?<!vs )(?:code|commands?)\b{_OF_BLOCK}"
         r"(?=\s*(?:[.,;:!?)]|$|(?:please|too|also|and|for|to|that|of|in|with|from)\b))")      # not "code quality"
_NO_CODE = (r"\b(?:(?<!is there )(?<!there is )(?<!there's )no|without|remove|drop|delete|cut|omit|skip|leave out|get rid of"
            r"|do(?:n['’]?t| not) (?:want|need|show|include|add))"
            rf"(?: (?!(?:first|second|last|one|other|but|and|only|just)\b){_WORD}){{0,3}}? (?:code|snippets?|commands?)\b{_OF_BLOCK}")
_ORDER = (r"(?:(?:please|can you|could you|i(?:'d like| want| need)(?: to see)?),? )*"
          r"(?:show|give|see|add|include|provide|insert|put|remove|drop|delete|cut|omit|skip|no|without|with|more|another|some|an?)\b"
          r"(?:(?!\b(?:and|then|also|but|plus)\b)[^.,;:!?]){0,100}(?:,? (?:please|thanks|thank you))?[.!?]*")


def asked_code(note: str) -> tuple[bool | None, bool]:
    """What a Revise request wants of the code samples, by its words: ``(wanted, alone)`` — True: some, or others;
    False: none; None: they name no code — and whether it is one short order that asks for nothing else."""
    note = " ".join(note.split())
    wanted = False if re.search(_NO_CODE, note, re.I) else True if re.search(_CODE, note, re.I) else None
    return wanted, wanted is not None and re.fullmatch(_ORDER, note, re.I) is not None


# In a question "remove dead code" and "without code changes" are what it is about: only these words at its end, before
# a comma, or before "in the report", "and" or "for" are a wish.
_CODELESS = (r"\b(?:no|without|skip|omit|leave out|do(?:n['’]?t| not) (?:want|need|show|include|add))(?: (?:any|the|some))?"
             r" (?:code|snippets?|commands?)(?: (?:samples?|examples?|snippets?|blocks?))?"
             r"(?= (?:please|and|or|but|for|in (?:the|your|this|my) (?:report|answer|text|pdf))\b|\s*(?:[.,;:!?)]|$))")


def question_code(question: str) -> bool | None:
    """Whether the question itself asks for code samples; None where its words do not say."""
    question = " ".join(question.split())
    if re.search(_CODELESS, question, re.I):
        return False
    return True if re.search(_CODE, re.sub(_NO_CODE, " ", question, flags=re.I), re.I) else None


def short_names(raw, ok=lambda name: True) -> list[str]:
    """The strings of ``raw`` as short distinct names (compared the way the grounding check normalises them), those
    that are too long, empty or not ``ok`` left out. No "|": they become the heads of a table."""
    out: dict[str, str] = {}
    for item in raw if isinstance(raw, list) else []:
        name = " ".join(item.replace("|", "/").split()) if isinstance(item, str) else ""
        if normalise(name) and len(name) <= NAME_CHARS and ok(name):
            out.setdefault(normalise(name), name)
    return list(out.values())


def _spelled(name: str, asked: str) -> str | None:
    """``name`` as ``asked`` spells it, None when it does not name it: "C" is not named by "C++"."""
    words = r"[\W_]*".join(map(re.escape, normalise(name).split()))
    for sign, word in (("++", "plusplus"), ("#", "sharp")):         # ``normalise`` writes them out, a request does not
        words = re.sub(rf"(?<=\w){word}(?!\w)", lambda m: re.escape(sign), words) if sign in name else words
    m = re.search(rf"(?<!\w){words}(?:(?<=[+#])|(?!\w|\+\+|#))", asked, re.I) if words else None       # "C++17" names C++
    return " ".join(m.group(0).split()) if m else None


def _parse_brief(text: str, asked: str = "", fixed: str | None = None) -> ResearchBrief:
    """The ``brief.draft`` reply as a ResearchBrief — the validate hook: a
    reply without a ``sub_questions`` list raises (and is retried). The v4
    fields take their deterministic defaults when missing or malformed: an
    unknown archetype → ``DEFAULT_ARCHETYPE``; a recency hint is passed on as
    given (``resolve_recency`` ignores an unusable one with a note). ``fixed``
    is the archetype whatever the reply says; one without a block has no
    options and no criteria, and an option the request does not name is left
    out (``content.py`` finds those in the evidence, and the parts of a system)."""
    data = parse_json_obj(text, require_any=("sub_questions",))
    raw_subs = data.get("sub_questions")
    if not isinstance(raw_subs, list):
        raise ValueError(f"'sub_questions' is {type(raw_subs).__name__}, not a list")
    sub_qs = []
    for sq in raw_subs:
        if isinstance(sq, str):
            sq = {"q": sq}
        if not isinstance(sq, dict) or not (sq.get("q") or "").strip():
            continue
        kind = sq.get("kind", "mixed")
        if kind not in ("paper", "repo", "web", "mixed"):
            kind = "mixed"
        sub_qs.append(SubQuestion(q=sq["q"].strip(), kind=kind))
    archetype = fixed or str(data.get("archetype") or "").strip().lower()
    archetype = archetype if archetype in TEMPLATES else DEFAULT_ARCHETYPE
    weighs = TEMPLATES[archetype]["block"] in ("table", "scorecard", "sides")
    prose = _LINK.sub(" ", asked)                       # "github" in a link is nothing to judge
    bare = re.sub(r"\([^()]*\)", " ", prose)            # "MCP (Model Context Protocol) servers" names MCP servers
    named = [_spelled(n, prose) or _spelled(n, bare)
             for n in short_names(data.get("options")) or short_names(data.get("entities") if archetype == "comparison" else [])]
    hint = data.get("recency_hint")
    hint = hint.strip().lower() if isinstance(hint, str) else ""
    return ResearchBrief(
        sub_questions=sub_qs,
        must_have_keywords=[str(k) for k in
                            (data.get("must_have_keywords") or []) if k][:8],
        summary=str(data.get("summary") or "")[:600],
        success_criteria=[str(c) for c in
                          (data.get("success_criteria") or []) if c][:4],
        archetype=archetype,
        time_sensitive=_flag(data.get("time_sensitive")),
        recency_hint=hint if hint not in ("", "null", "none") else None,
        is_academic_topic=_flag(data.get("is_academic_topic")),
        entities=_entities(data.get("entities"), asked),
        options=short_names(named)[:MAX_OPTIONS] if weighs else [],
        criteria=short_names(data.get("criteria"))[:MAX_CRITERIA] if weighs else [],
    )


def brief_to_plan(brief: ResearchBrief, queries: list[dict] | None = None,
                  anchors: list[dict] | None = None) -> dict:
    """v2-compatible plan dict for the Telegram plan-gate renderer.

    ``_format_plan`` reads sub_questions (strings), planned_sources
    (kind + query), must_have_keywords, summary, and ``anchors`` (the user's
    links: what was read, or why not).
    """
    planned_sources = []
    for q in (queries or []):
        planned_sources.append({
            "kind": {"arxiv": "paper", "github": "repo"}.get(
                q.get("provider", ""), "search_result"),
            "query": q.get("query", ""),
            "target_url": None,
            "rationale": f"live {q.get('provider','web')} search",
        })
    if not planned_sources:
        for sq in brief.sub_questions:
            planned_sources.append({
                "kind": {"paper": "paper", "repo": "repo"}.get(
                    sq.kind, "search_result"),
                "query": sq.q,
                "target_url": None,
                "rationale": "live search",
            })
    return {
        "sub_questions": [sq.q for sq in brief.sub_questions],
        "planned_sources": planned_sources,
        "must_have_keywords": list(brief.must_have_keywords),
        "summary": brief.summary,
        "anchors": plan_view(anchors or []),
    }


def brief_node(state) -> dict:
    """Draft (or revise, when the user replied at the plan gate) the brief.
    ``brief.draft`` exhausted → ``llm.EngineError`` propagates (the role must
    raise); every attempt that returned is in ``model_calls``."""
    rc = run_config.require(state)
    user_request = state.get("user_request") or ""
    feedback = (state.get("plan_feedback") or "").strip()
    prev = state.get("brief") if feedback else None
    # what the entities and options must come from: one of an earlier plan edit survives the next one
    asked = "\n".join([user_request, feedback, *((prev or {}).get("options") or []), *((prev or {}).get("entities") or [])])
    calls: list[dict] = []
    # the user's own links, read before drafting (a re-draft keeps those already read) — from the user's
    # own words too: intake's refined request may drop a link ("…from the provided GitHub URL", run e02ea8b8)
    raw = next((m.get("content") or "" for m in state.get("messages") or [] if m.get("role") == "user"), "")
    ledger = SpendLedger.for_run(rc, state.get("search_spend"))
    anchors, anchor_sources, errors = read_anchors(f"{raw}\n{user_request}\n{feedback}", rc=rc, ledger=ledger,
                                                   known=state.get("anchors"))
    context = brief_context(anchors, state.get("left_out") or [])
    context = f"\n{context}\n" if context else ""
    # the user's choice, else the words they used: in a plan edit, in the request as sent or as intake refined it
    worded = asked_format(feedback) or (prev or {}).get("worded") or asked_format(raw) or asked_format(user_request)
    fixed = rc.compose.format if rc.compose.format in TEMPLATES else worded
    if fixed:
        context += f'\nThe user wants the report as: {TEMPLATES[fixed]["label"]} (archetype "{fixed}").\n'
        if TEMPLATES[fixed]["block"] == "diagram":
            context += "The sub-questions must ask which parts it has and what each part does with which other one.\n"
    if rc.compose.criteria:
        context += f"It is judged by exactly these criteria: {'; '.join(rc.compose.criteria)}. The sub-questions must cover each.\n"
    if rc.compose.sections:
        context += f"It has these sections: {'; '.join(rc.compose.sections)}. The sub-questions must bring evidence for each.\n"

    def _draft(extra: str = "") -> ResearchBrief:
        if feedback:
            human = (
                f"Topic / question: {user_request}\n{context}\n"
                f"PREVIOUS BRIEF (JSON):\n{json.dumps(prev or {}, indent=2)}\n\n"
                f"USER FEEDBACK — revise the brief accordingly:\n{feedback}\n"
                f"{extra}\n\nReturn the revised brief as JSON."
            )
        else:
            human = (f"Topic / question: {user_request}\n{context}{extra}\n"
                     "Draft the research brief as JSON.")
        res = llm.complete("brief.draft", [SystemMessage(content=BRIEF_SYSTEM),
                                           HumanMessage(content=human[:14000])],
                           engines=rc.engines, temperature=0.2, max_tokens=1500,
                           validate=lambda text: _parse_brief(text, asked, fixed))
        calls.extend(r.model_dump() for r in res.records)
        res.parsed.worded = worded or ""
        if rc.compose.criteria and TEMPLATES[res.parsed.archetype]["block"]:
            res.parsed.criteria = list(rc.compose.criteria)
        return res.parsed

    brief = _draft()
    failures = check_brief_quality(brief, user_request)
    if failures:
        # ONE bounded re-draft with the failure diagnoses in hand.
        brief2 = _draft(extra=("\nYour previous brief was rejected: "
                               + "; ".join(failures)
                               + ". Fix these gaps."))
        if not check_brief_quality(brief2, user_request):
            brief = brief2
            failures = []
        elif len(brief2.sub_questions) > len(brief.sub_questions):
            brief = brief2  # still weak but strictly better
    if failures:
        errors.append(f"brief: weak after re-draft: {failures}")

    plan = brief_to_plan(brief, anchors=anchors)
    read = sum(1 for a in anchors if a["ok"])
    msg = (f"📋 Brief drafted: {len(brief.sub_questions)} sub-questions"
           + (f", {read} of your {len(anchors)} link(s) read" if anchors else "")
           + ". Scouting live sources…")
    out_sources = {"sources": [*anchor_sources, *(state.get("sources") or [])]} if anchor_sources else {}
    return {
        **out_sources,
        "anchors": anchors,
        "search_spend": ledger.snapshot(),
        "brief": brief.model_dump(),
        "plan": plan,
        "plan_feedback": "",   # consumed
        "errors": errors,
        "model_calls": calls,
        "messages": [{"role": "assistant", "content": msg}],
        "hitl": {"pending": True, "kind": "plan_approval",
                 "ctx": {"plan": plan}},
    }


__all__ = ["brief_node", "brief_to_plan", "check_brief_quality",
           "BRIEF_SYSTEM"]

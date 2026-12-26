"""Depth rebalance guards (2026-07-12).

Locks in the fix for "reports too shallow and too filtered": legit
reference/curated/primary domains must clear the credibility floor
(they used to score ~0.11 and get cut), content farms must still be
filtered (fabrication guard intact), grounding must not over-fire, and
the default 'short' mode must not be skeletal.
"""
from __future__ import annotations

import pytest

from argus.graph.credibility import CREDIBILITY_FLOOR, DomainTrust, credibility_score
from argus.graph.grounding import check_grounding
from argus.graph.state import FetchedItem
from argus.graph.synthesis_modes import get_mode


def _item(url: str, title: str = "retrieval augmented generation") -> FetchedItem:
    return FetchedItem(url=url, title=title, excerpt="RAG small models",
                       markdown_path="x.md")


# ---------------------------------------------------------------------------
# legit sources clear the floor
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("url", [
    "https://en.wikipedia.org/wiki/Retrieval-augmented_generation",
    "https://arxiv.org/abs/2410.12345",
    "https://github.com/org/rag",
    "https://huggingface.co/blog/rag",
    "https://paperswithcode.com/task/rag",
    "https://stackoverflow.com/questions/123/rag",
])
def test_legit_domains_clear_the_floor(url):
    s = credibility_score(_item(url), user_request="retrieval augmented generation")
    assert s >= CREDIBILITY_FLOOR, (
        f"{url} scored {s:.2f} < floor {CREDIBILITY_FLOOR} — legit sources "
        "must not be filtered as noise (this was the over-filtering bug)")


def test_wikipedia_is_no_longer_scored_as_noise():
    # The exact regression: Wikipedia scored 0.11 pre-rebalance.
    s = credibility_score(
        _item("https://en.wikipedia.org/wiki/Retrieval-augmented_generation"),
        user_request="retrieval augmented generation small models")
    assert s >= 0.5, f"Wikipedia should be a solidly-credible source, got {s:.2f}"


# ---------------------------------------------------------------------------
# fabrication / content-farm guard still intact
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("url", [
    "https://thetechbriefs.com/best-rag-models-2025",
    "https://glm45.org/glm-5.2-specs",
    "https://ml-briefs.com/top-10-rag",
    "https://seo-content.ai/rag",
])
def test_content_farms_still_dropped(url):
    s = credibility_score(_item(url), user_request="rag")
    assert s < CREDIBILITY_FLOOR, (
        f"content farm {url} scored {s:.2f} >= floor — the anti-fabrication "
        "guard must stay intact after the depth rebalance")


def test_tier_ordering_preserved():
    e = {d["domain"]: d["score"] for d in DomainTrust.entries()}
    # primary > trusted > (neutral default) > low still holds.
    assert DomainTrust.score_for("https://arxiv.org/abs/1") > \
        DomainTrust.score_for("https://github.com/a/b")
    assert DomainTrust.score_for("https://github.com/a/b") > \
        DomainTrust.score_for("https://glm45.org/x")


# ---------------------------------------------------------------------------
# grounding no longer over-fires on a normally-covered topic
# ---------------------------------------------------------------------------


def _grounding_state(tmp_path, entity, docs, *, authority=1):
    fetched, evidence = [], []
    for i, (url, text) in enumerate(docs):
        md = tmp_path / f"g{i}.md"
        md.write_text(text, encoding="utf-8")
        fetched.append({"url": url, "title": text[:40], "markdown_path": str(md), "excerpt": text[:600]})
        evidence.append({"source_id": i + 1, "source_url": url, "relevance": 4, "authority": authority,
                         "claims": []})
    return {"brief": {"entities": [entity]}, "fetched": fetched, "evidence": evidence}


def test_grounding_holds_on_well_covered_topic(tmp_path):
    """Three relevant sources naming the topic = grounded (no strict-
    conservatism warning) — the over-conservative gate made shallow reports."""
    text = "Retrieval augmented generation grounds small models in fetched evidence."
    res = check_grounding(_grounding_state(tmp_path, "retrieval augmented generation", [
        ("https://en.wikipedia.org/wiki/Retrieval-augmented_generation", text),
        ("https://arxiv.org/abs/2410.00001", text),
        ("https://github.com/org/rag", text)]))
    assert res.n_credible >= 3, f"expected >=3 credible, got {res.n_credible}"
    assert res.grounded, "a topic with 3 relevant sources naming it must be grounded"


def test_grounding_still_flags_thin_topic(tmp_path):
    """A lone content farm about a nonexistent entity stays ungrounded."""
    res = check_grounding(_grounding_state(tmp_path, "GLM 5.2", [
        ("https://glm45.org/glm-5.2", "GLM 5.2 specs and benchmark scores")], authority=0))
    assert not res.grounded, "a lone content farm must not ground a rare entity"


# ---------------------------------------------------------------------------
# default depth is no longer skeletal
# ---------------------------------------------------------------------------


def test_short_mode_is_not_skeletal():
    m = get_mode("short")
    assert m.target_findings >= 6, f"short bumped to >=6 findings, got {m.target_findings}"
    assert m.max_tokens >= 1800
    assert m.target_chars_max >= 1400


def test_depth_ordering_across_modes_preserved():
    modes = [get_mode(k) for k in ("tldr", "short", "medium", "long", "lecture")]
    findings = [m.target_findings for m in modes]
    # non-decreasing depth as modes get longer (tldr=0 is fine)
    assert findings == sorted(findings), findings
    assert get_mode("lecture").target_findings > get_mode("short").target_findings


# ---------------------------------------------------------------------------
# v4 research depth: rerank, chunked digest, digest fields, quote checks,
# the research.digest ALL_SKIPPED_RAISES rule, first-pass caps
# ---------------------------------------------------------------------------

import json  # noqa: E402

from argus import llm  # noqa: E402
from argus.engines import registry  # noqa: E402
from argus.engines.llm_openai import DriverResponse  # noqa: E402
from argus.engines.schema import ProviderSpec  # noqa: E402
from argus.graph import research as research_mod  # noqa: E402
from argus.graph.run_config import RunConfig  # noqa: E402
from argus.graph.state import ResearchBrief, SubQuestion  # noqa: E402

from helpers import make_run_config  # noqa: E402

BRIEF = ResearchBrief(sub_questions=[SubQuestion(q="How do LangGraph interrupts work?"),
                                     SubQuestion(q="How does a run resume?")],
                      must_have_keywords=["langgraph", "interrupt"], summary="s")


def _resp(text: str) -> DriverResponse:
    return DriverResponse(text=text, served_model="m", routed_via="", finish_reason="stop",
                          usage={"prompt_tokens": 1, "completion_tokens": 1}, headers={}, raw=None)


@pytest.fixture
def facade(monkeypatch):
    """The real llm.complete on a fake driver; ``by_system[prompt](human) -> text``."""
    by_system: dict = {}
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(registry, "provider", lambda name: ProviderSpec(name=name, base_url="http://fake/v1"))

    class _Driver:
        def complete(self, engine, provider, messages, **kw):
            system, human = messages[0].content, messages[1].content
            seen.append((system, human))
            return _resp(by_system[system](human))

    monkeypatch.setattr(llm, "_driver", _Driver())
    return by_system, seen


def _cands(n=6):
    return [{"url": f"https://c{i}.example/p", "title": f"Candidate {i} about langgraph interrupts",
             "snippet": "interrupt resume", "sub_qs": [i % 2]} for i in range(n)]


def test_rerank_scores_order_the_wave_and_drop_off_topic(facade):
    by_system, _ = facade
    by_system[research_mod.RERANK_SYSTEM] = lambda human: json.dumps({"scores": [
        {"id": 1, "score": 1}, {"id": 2, "score": 5}, {"id": 3, "score": 0}, {"id": 4, "score": 4},
        {"id": 5, "score": 3}, {"id": 6, "score": 2}]})
    rc = RunConfig.model_validate(make_run_config("medium"))
    out = research_mod.rerank(_cands(), BRIEF, "q", rc=rc, wave=1, rnd=1, cap=4)
    assert [c["url"] for c in out.picked] == ["https://c1.example/p", "https://c3.example/p",
                                               "https://c4.example/p", "https://c5.example/p"]
    assert "https://c2.example/p" not in [c["url"] for c in out.picked], "score 0 = off-topic"
    assert (out.errors, out.degraded, [c["role"] for c in out.calls]) == ([], False, ["research.rerank"])
    assert out.event == {"wave": 1, "candidates": 6, "kept": 4}


def test_rerank_degrade_falls_back_to_keyword_triage_and_is_recorded(facade):
    by_system, _ = facade
    by_system[research_mod.RERANK_SYSTEM] = lambda human: "I would rank them by relevance, roughly..."
    rc = RunConfig.model_validate(make_run_config("medium"))
    out = research_mod.rerank(_cands(), BRIEF, "q", rc=rc, wave=1, rnd=1, cap=4)
    assert out.degraded is True
    assert len(out.picked) == 4, "keyword triage still picks the wave"
    assert len(out.calls) == 2 and not any(c["ok"] for c in out.calls), "every attempt is kept"
    (line,) = out.errors
    assert line.startswith("[r1] degrade: research.rerank → keyword_triage (role research.rerank: "
                           "every engine failed after 2 attempts (last: unparseable: ValueError: ")


# research.per_subq_target — the per-wave, per-sub-question selection quota (WP-B review)

def _dominated():
    """Sub-question 0 dominates the scores: six candidates at 5; sub-question 1
    three at 2; one untagged candidate at 4."""
    cands = ([{"url": f"https://a{i}.example/p", "title": "a", "snippet": "s", "sub_qs": [0]} for i in range(6)]
             + [{"url": f"https://b{i}.example/p", "title": "b", "snippet": "s", "sub_qs": [1]} for i in range(3)]
             + [{"url": "https://u.example/p", "title": "u", "snippet": "s", "sub_qs": []}])
    scores = [5] * 6 + [2] * 3 + [4]
    return cands, json.dumps({"scores": [{"id": i + 1, "score": s} for i, s in enumerate(scores)]})


def _quota_rc(per_subq: int) -> RunConfig:
    return RunConfig.model_validate(make_run_config("medium", **{"research.per_subq_target": per_subq}))


def test_rerank_quota_holds_when_one_sub_question_dominates_the_scores(facade):
    by_system, _ = facade
    cands, reply = _dominated()
    by_system[research_mod.RERANK_SYSTEM] = lambda human: reply
    out = research_mod.rerank(cands, BRIEF, "q", rc=_quota_rc(2), wave=1, rnd=1, cap=4)
    assert [c["url"] for c in out.picked] == ["https://a0.example/p", "https://a1.example/p",
                                               "https://b0.example/p", "https://b1.example/p"], (
        "score order alone would take a0..a3")
    assert out.event["kept"] == 4


def test_rerank_quota_leftovers_fill_by_rank(facade):
    by_system, _ = facade
    cands, reply = _dominated()
    by_system[research_mod.RERANK_SYSTEM] = lambda human: reply
    out = research_mod.rerank(cands, BRIEF, "q", rc=_quota_rc(2), wave=1, rnd=1, cap=9)
    assert [c["url"] for c in out.picked] == [
        "https://a0.example/p", "https://a1.example/p", "https://b0.example/p", "https://b1.example/p",   # quota
        "https://a2.example/p", "https://a3.example/p", "https://a4.example/p", "https://a5.example/p",   # leftovers
        "https://u.example/p"], "leftovers by rank: an untagged source only here, b2 (score 2) left out"


def test_the_quota_holds_on_the_degrade_path(facade):
    by_system, _ = facade
    by_system[research_mod.RERANK_SYSTEM] = lambda human: "I would rank them by relevance, roughly..."
    hot = [{"url": f"https://hot{i}.example/p", "title": "langgraph interrupt resume", "snippet": "langgraph interrupt",
            "sub_qs": [0]} for i in range(6)]
    cold = [{"url": f"https://cold{i}.example/p", "title": "unrelated", "snippet": "nothing", "sub_qs": [1]}
            for i in range(3)]
    out = research_mod.rerank(hot + cold, BRIEF, "q", rc=_quota_rc(2), wave=1, rnd=1, cap=4)
    assert out.degraded is True
    assert [c["sub_qs"][0] for c in out.picked].count(1) == 2, "keyword_triage applies the same quota"
    assert len(out.picked) == 4


def _long_doc(tmp_path):
    head = "LangGraph interrupt() pauses the run at a node. " * 160            # ~7 700 chars
    tail = "Resuming passes Command(resume=value) back into the node. " * 400   # ~23 000 chars
    md = tmp_path / "long.md"
    md.write_text(head + tail, encoding="utf-8")
    return md


def test_chunked_digest_merges_the_chunks(facade, tmp_path):
    by_system, seen = facade

    def digest(human):
        first = "Part 1 of 2" in human
        return json.dumps({
            "relevance": 3 if first else 5, "stance": "background" if first else "supports",
            "source_type": "official_doc",
            "claims": [{"text": "interrupt() pauses the run", "quote": "interrupt() pauses the run at a node",
                        "confidence": "high"}] if first else
                      [{"text": "Command(resume=...) resumes", "quote": "Resuming passes Command(resume=value)",
                        "confidence": "high"},
                       {"text": "interrupt() pauses the run", "quote": "pauses the run at a node",
                        "confidence": "medium"}]})

    by_system[research_mod.DIGEST_SYSTEM] = digest
    rc = RunConfig.model_validate(make_run_config("medium"))           # digest_chunks_long_doc = 2
    item = {"url": "https://docs.example/interrupts", "title": "Interrupts", "sub_qs": [0, 1],
            "markdown_path": str(_long_doc(tmp_path)), "authority_prior": 1}
    note, calls, errors = research_mod.digest_one(item, 7, BRIEF, "q", rc=rc, rnd=1)
    assert errors == [] and len(calls) == 2 and len(seen) == 2
    assert [c["item"] for c in calls] == ["https://docs.example/interrupts#chunk1",
                                          "https://docs.example/interrupts#chunk2"]
    assert (note["source_id"], note["relevance"], note["stance"]) == (7, 5, "supports"), (
        "relevance is the best chunk's; stance comes with it")
    assert [c["text"] for c in note["claims"]] == ["interrupt() pauses the run", "Command(resume=...) resumes"], (
        "claims merged, duplicates dropped")
    assert (note["source_type"], note["authority"]) == ("official_doc", 2)


@pytest.mark.parametrize("question", ["q", "What does it cost to run, and why? " * 160])
def test_a_note_of_the_readers_own_is_read_in_full(facade, tmp_path, question):
    """A long page is sampled. A note was given to be considered, all of it, at the smallest depth and beside a long
    question, too."""
    by_system, _ = facade
    prompts = []

    def digest(human):
        prompts.append(human.partition("DOCUMENT TEXT:\n")[2])
        return json.dumps({"relevance": 5, "stance": "supports", "source_type": "other", "claims": [
            {"text": "a lesson", "quote": "costs more than the last one", "confidence": "high"}]})

    by_system[research_mod.DIGEST_SYSTEM] = digest
    md = tmp_path / "note.md"
    md.write_text("".join(f"Lesson {i} costs more than the last one, and here is why it did so. " for i in range(400)),
                  encoding="utf-8")
    rc = RunConfig.model_validate(make_run_config("short"))            # digest_chunks_long_doc = 1
    for section, whole in (("note", True), ("search_result", False)):
        prompts.clear()
        note, _, errors = research_mod.digest_one({"url": "file:///n.md", "title": "N", "section": section,
                                                   "markdown_path": str(md)}, 1, BRIEF, question, rc=rc, rnd=1)
        read = "".join(p.removesuffix("\n\nReturn the evidence JSON.") for p in prompts)
        assert errors == [] and note["relevance"] == 5
        assert all(f"Lesson {i} costs" in read for i in range(400)) is whole, section


def _paper(tmp_path):
    """~28,000 chars: a formula where the digest reads, one between its head and its middle, 90 after them."""
    prose = "The encoder and the decoder are trained together on the whole data set. "
    md = tmp_path / "paper.md"
    md.write_text("The evidence is \\[p(x) = \\int p(x|z)\\,p(z)\\,dz\\] here. " + prose * 100
                  + "The latent is then sampled as\n\n\\[z = \\mu + \\sigma \\odot \\epsilon\\]\n\n"
                  + "where $\\epsilon$ is standard normal noise. " + prose * 200
                  + "".join(f"Bound {i} of the appendix is\n\n$$b_{{{i}}} \\leq \\sqrt{{{i} n}}$$\n\n" for i in range(90)),
                  encoding="utf-8")
    return md


@pytest.mark.parametrize("question", ["How is z sampled?", "How is z sampled? " * 150])
def test_the_digest_sees_the_displayed_formulas_of_the_parts_it_leaves_out(facade, tmp_path, question):
    by_system, _ = facade
    prompts = []

    def digest(human):
        prompts.append(human)
        return json.dumps({"relevance": 5, "stance": "supports", "source_type": "paper", "claims": [
            {"text": r"z is sampled as $z = \mu + \sigma \odot \epsilon$", "confidence": "high",
             "quote": r"sampled as \[z = \mu + \sigma \odot \epsilon\] where $\epsilon$ is standard normal noise"}]})

    by_system[research_mod.DIGEST_SYSTEM] = digest
    rc = RunConfig.model_validate(make_run_config("short"))            # digest_chunks_long_doc = 1
    note, _, errors = research_mod.digest_one(
        {"url": "https://p.example/p", "title": "P", "sub_qs": [0], "markdown_path": str(_paper(tmp_path))}, 1, BRIEF,
        question, rc=rc, rnd=1)
    prompt, = prompts
    assert errors == [] and [c["quote_verified"] for c in note["claims"]] == [True]
    assert (r"The latent is then sampled as \[z = \mu + \sigma \odot \epsilon\] where $\epsilon$ is standard "
            "normal noise.") in prompt, "with the words that say what it is"
    assert prompt.count(r"\int p(x|z)") == 1, "one that is read is not listed again"
    assert r"$$b_{0} \leq \sqrt{0 n}$$" in prompt and r"$$b_{60} \leq" not in prompt, "as many as fit"
    assert len(prompt) <= 12000 and prompt.endswith("\n\nReturn the evidence JSON.")


def test_a_formula_that_leaves_steps_out_becomes_the_documents_own(facade, tmp_path):
    """Models hand back ``a = c`` for the page's ``a = b = c``: what counts is what the page says, whole."""
    by_system, _ = facade
    md = tmp_path / "kl.md"
    md.write_text("The regulariser is " + r"""

\[\begin{aligned} L_{reg} &= D_{KL}(q_\phi(z|x) \| p(z)) \tag{6} \\ &= \tfrac{1}{2} \sum_{j=1}^{d} (\mu_j^2 + \sigma_j^2 - \log \sigma_j^2 - 1). \tag{7} \end{aligned}\]

The rate is $R = I(x; z)$ and the distortion is $D = \beta$, so $\beta \geq 1$ costs detail. """ + "More words follow. " * 20, encoding="utf-8")
    formulas = [{"says": "The KL term in closed form", "quote": "",
                 "latex": r"L_{reg} = \tfrac{1}{2} \sum_{j=1}^{d} (\mu_j^2 + \sigma_j^2 - \log \sigma_j^2 - 1)"},
                {"says": "A part of it, its quote in LaTeX", "latex": r"D_{KL}(q_\phi(z|x) \| p(z)) = \tfrac{1}{2} \sum_{j=1}^{d}"
                 r" (\mu_j^2 + \sigma_j^2 - \log \sigma_j^2 - 1)", "quote": r"D_{KL} = \tfrac{1}{2} \sum_{j=1}^{d}"},
                {"says": "Made of two formulas", "latex": r"R = \beta"},
                {"says": "The rate", "latex": "R = I(x; z)"}]
    by_system[research_mod.DIGEST_SYSTEM] = lambda human: json.dumps({"relevance": 5, "claims": [], "formulas": formulas})
    note, _, _ = research_mod.digest_one({"url": "https://p.example/kl", "title": "KL", "sub_qs": [0], "markdown_path": str(md)},
                                         1, BRIEF, "q", rc=RunConfig.model_validate(make_run_config("short")), rnd=1)
    whole = (r"$\begin{aligned} L_{reg} &= D_{KL}(q_\phi(z|x) \| p(z)) \\ &= \tfrac{1}{2} \sum_{j=1}^{d} "
             r"(\mu_j^2 + \sigma_j^2 - \log \sigma_j^2 - 1). \end{aligned}$")
    part = f"${formulas[1]['latex']}$"
    assert [(c["text"], c["quote"], c["quote_verified"]) for c in note["claims"]] == [
        (f"The KL term in closed form: {whole}", whole, True), (f"A part of it, its quote in LaTeX: {part}", part, True),
        (r"Made of two formulas: $R = \beta$", r"$R = \beta$", False), ("The rate: $R = I(x; z)$", "$R = I(x; z)$", True)]


def test_a_documents_formula_may_stand_in_pieces(facade, tmp_path):
    """Search results have each step of a paper's derivation as a formula of its own, its number after it."""
    by_system, _ = facade
    md = tmp_path / "pieces.md"
    md.write_text(r"""The regularization loss has a closed form expression given by:

$\displaystyle L_{reg}$

$\displaystyle=D_{KL}(q_{\phi}(z|x)||p(z))$

(6)

$\displaystyle=\frac{1}{2}||\mu_{\phi}(x)||_{2}^{2}-d$

(7)

The decoder is only affected by the reconstruction loss $L_{rec}$ and $=d$ is no step of it. """ + "More words follow. " * 20, encoding="utf-8")
    formulas = [{"says": "The KL term in closed form", "latex": r"L_{reg}=\frac{1}{2}||\mu_{\phi}(x)||_{2}^{2}-d"},
                {"says": "No formula there", "latex": "L_{rec}=d"}]
    by_system[research_mod.DIGEST_SYSTEM] = lambda human: json.dumps({"relevance": 5, "claims": [], "formulas": formulas})
    note, _, _ = research_mod.digest_one({"url": "https://p.example/kl", "title": "KL", "sub_qs": [0], "markdown_path": str(md)},
                                         1, BRIEF, "q", rc=RunConfig.model_validate(make_run_config("short")), rnd=1)
    whole = r"$L_{reg} =D_{KL}(q_{\phi}(z|x)||p(z)) =\frac{1}{2}||\mu_{\phi}(x)||_{2}^{2}-d$"
    assert [(c["text"], c["quote_verified"]) for c in note["claims"]] == [
        (f"The KL term in closed form: {whole}", True), ("No formula there: $L_{rec}=d$", False)]


_PAGE = r"""The bound follows from Jensen's inequality:

\[\log p(x) \geq E_q[\log p(x|z)] - D(q(z|x) \| p(z)) \equiv\] \[\equiv \mathcal{L}(\theta, \phi)\]

For the evidence of the data that is

$\log P(X) \geq E_q[\log \frac{P(X,Z)}{q(Z)}] = F$

and the latent variable of a data point is

$$\begin{aligned} L(x) &\simeq \frac{1}{2} \sum_{j} v_j \\ \text{where} \quad z &= \mu + \sigma \odot \epsilon \quad \text{and} \quad \epsilon \sim \mathcal{N}(0, I) \end{aligned}$$

which the next part reads as

$$G(q) = \underbrace{E_q[\log p(y)]}_{\text{fit}} - \underbrace{K(q \| p)}_{\text{penalty}}$$

and, from the text of a PDF,

*pθ*(x) = Z

*pθ*(x*|*z)*p*(z)dz*.* (1)

Its target is $y = r + \gamma \max_{a^{\prime}} Q(s^{\prime}, a^{\prime}; \theta^{\star}) -2 b$ where
${\rm KL}(q \parallel p) = {a \over b}$ and $\int f(x) d x = 1$ hold, so $-\mathcal{L}(\phi) = E_q[r] + 1$. Two formulas share a block:

$$\begin{aligned} s(x) &= u(x) - v(x) \\ &= - c (e(x, y) - e(x)) \\ \bar{e}(x) &= e(x, y) + w (e(x, y) - e(x)) \\[4pt]
&= (w + 1) e(x, y) - w e(x) \end{aligned}$$

At last $a = 1 \quad b = 2$ and $$\begin{array}{l} y_1 = a \\ y_2 = b \end{array}$$ hold, and $m = E[x] \left(a - b\right)$.
Treatment is ignorable, $(Y_1, Y_0) \perp\!\!\!\perp D \mid X$, the policy is $a^* = \underset{a}{\arg\max}\, Q(s, a)$,
its step $\theta \leftarrow \theta - \alpha \nabla J$ and the mean $\bar{v} = \frac{1}{J} \sum_{j=1}^{J} v_j$.
"""


@pytest.mark.parametrize("given, shown", [
    (r"\log p(x) \geq E_q[\log p(x|z)] - D(q(z|x) \| p(z)) \equiv \mathcal{L}(\theta, \phi)",          # the page repeats the sign at its line break
     r"\log p(x) \geq E_q[\log p(x|z)] - D(q(z|x) \| p(z)) \equiv \mathcal{L}(\theta, \phi)"),
    (r"\log p(x) \geq \mathcal{L}(\theta, \phi)",
     r"\log p(x) \geq E_q[\log p(x|z)] - D(q(z|x) \| p(z)) \equiv \mathcal{L}(\theta, \phi)"),
    (r"\log P(X) \geq F = E_q\left[\log \frac{P(X,Z)}{q(Z)}\right]", r"\log P(X) \geq E_q[\log \frac{P(X,Z)}{q(Z)}] = F"),
    (r"z = \mu + \sigma \odot \epsilon, \quad \epsilon \sim \mathcal{N}(0, I)",
     r"z = \mu + \sigma \odot \epsilon, \quad \epsilon \sim \mathcal{N}(0, I)"),
    (r"G(q) = E_q[\log p(y)] - K(q \| p)", r"G(q) = E_q[\log p(y)] - K(q \| p)"),                      # without the labels
    (r"p_{\theta}(x) = \int p_{\theta}(x|z)p(z)\,dz", r"p_{\theta}(x) = \int p_{\theta}(x|z)p(z)\,dz"),   # "Z" is the integral
    (r"p_{\theta}(x) = \sum p_{\theta}(x|z)p(z)\,dz", ""),
    (r"y = r + \gamma \max_{a'} Q(s', a'; \theta^*) - 2b", r"y = r + \gamma \max_{a'} Q(s', a'; \theta^*) - 2b"),    # notation only
    (r"\mathrm{KL}(q \| p) = \frac{a}{b}", r"{\rm KL}(q \parallel p) = {a \over b}"),                    # laid out otherwise: the page's own
    (r"\mathrm{KL}(q \| p) = a^b", r"{\rm KL}(q \parallel p) = {a \over b}"),
    (r"p(x) \geq E_q[\log p(x|z)] - D(q(z|x) \| p(z)) \equiv \mathcal{L}(\theta, \phi)",                # its first word lost
     r"\log p(x) \geq E_q[\log p(x|z)] - D(q(z|x) \| p(z)) \equiv \mathcal{L}(\theta, \phi)"),
    (r"\log p(X) \geq E_q[\log p(X|z)] - D(q(z|X) \| p(z)) \equiv \mathcal{L}(\theta, \phi)",           # other letters
     r"\log p(x) \geq E_q[\log p(x|z)] - D(q(z|x) \| p(z)) \equiv \mathcal{L}(\theta, \phi)"),
    (r"y = r + \gamma \max_{a'} Q(s', a'; \theta) - 2b",                                                # a star lost
     r"y = r + \gamma \max_{a^{\prime}} Q(s^{\prime}, a^{\prime}; \theta^{\star}) -2 b"),
    (r"f(x) dx = 1", r"\int f(x) d x = 1"), (r"e(x) = e(x, y) + w (e(x, y) - e(x))",                    # an integral, a bar
     r"\begin{aligned} \bar{e}(x) &= e(x, y) + w (e(x, y) - e(x)) \\ &= (w + 1) e(x, y) - w e(x) \end{aligned}"),
    (r"\epsilon \approx \mathcal{N}(0, I)", r"\begin{aligned} \text{where} \quad z &= \mu + \sigma \odot \epsilon \quad"
     r" \text{and} \quad \epsilon \sim \mathcal{N}(0, I) \end{aligned}"),
    (r"\int f(x)\,dx = 1", r"\int f(x)\,dx = 1"),
    (r"y = r - \gamma \max_{a'} Q(s', a'; \theta^*) - 2b", ""),                                         # a flipped sign
    (r"y = r + \gamma \max_{a} Q(s', a'; \theta^*) - 2b",                                               # a prime lost
     r"y = r + \gamma \max_{a^{\prime}} Q(s^{\prime}, a^{\prime}; \theta^{\star}) -2 b"),
    (r"G(q) = E_q[\log p(y)] + K(q \| p)", ""), (r"z = \mu - \sigma \odot \epsilon", ""),
    (r"\bar{e}(x) = (w+1) e(x, y) - w e(x)",
     r"\begin{aligned} \bar{e}(x) &= e(x, y) + w (e(x, y) - e(x)) \\ &= (w + 1) e(x, y) - w e(x) \end{aligned}"),
    (r"s(x) = - c (e(x, y) - e(x))", r"\begin{aligned} s(x) &= u(x) - v(x) \\ &= - c (e(x, y) - e(x)) \end{aligned}"),
    (r"y = r + \gamma \max_{a'} Q(s', a'; \theta^*)",                                                   # cut before its last term: whole
     r"y = r + \gamma \max_{a^{\prime}} Q(s^{\prime}, a^{\prime}; \theta^{\star}) -2 b"),
    (r"\frac{1}{2} \sum_j w_j = 0", ""), (r"\mathcal{L}(\phi) = E_q[r]", r"-\mathcal{L}(\phi) = E_q[r] + 1"),       # its first sign lost
    (r"D(q(z|x) \| p(z))", r"D(q(z|x) \| p(z))"),                                                       # a term may stand alone
    (r"z = \mu + \sigma \epsilon, \quad \epsilon \sim \mathcal{N}(0, I)", r"\begin{aligned} \text{where} \quad z"       # both parts of one: once
     r" &= \mu + \sigma \odot \epsilon \quad \text{and} \quad \epsilon \sim \mathcal{N}(0, I) \end{aligned}"),
    (r"a = 1, \quad b = 2", r"a = 1, \quad b = 2"), (r"a = 1", "a = 1"), (r"b = 2, \quad y_1 = a", r"b = 2, \quad y_1 = a"),
    (r"(Y_1, Y_0) \perp D \mid X", r"(Y_1, Y_0) \perp\!\!\!\perp D \mid X"),                             # one sign, one formula, spelled otherwise
    (r"a^* = \arg\max_a Q(s, a)", r"a^* = \underset{a}{\arg\max}\, Q(s, a)"), (r"a^* = \arg\min_a Q(s, a)", ""),
    (r"\theta \gets \theta - \alpha \nabla J", r"\theta \leftarrow \theta - \alpha \nabla J"),
    (r"\bar{v} \coloneqq \frac{1}{J} \sum^{J}_{j=1} v_j", r"\bar{v} = \frac{1}{J} \sum_{j=1}^{J} v_j"),
    (r"m = E[x](a - b)", r"m = E[x](a - b)"), (r"m = E[x](a + b)", ""),                                  # no Markdown link
    (r"s(x) = (w+1) e(x, y) - w e(x)", ""),                                                             # one's left, the other's right side
    (r"\log P(X) \leq F", ""), (r"F \leq E_q[\log \frac{P(X,Z)}{q(Z)}]", ""),                           # another sign
    (r"z = \mu + \sigma \odot \epsilon, \quad \epsilon \sim \mathcal{N}(1, I)", ""),                    # one of the two is not there
    (r"G(q) = E_q[\log p(y)] - \underbrace{K(q \| p)}_{\text{reward}}",                                 # a label of its own
     r"G(q) = \underbrace{E_q[\log p(y)]}_{\text{fit}} - \underbrace{K(q \| p)}_{\text{penalty}}"),
])
def test_a_formula_in_other_steps_than_the_documents(facade, tmp_path, given, shown):
    """What pages and models made of one formula in live runs: the claim is the page's formula, or refused."""
    by_system, _ = facade
    md = tmp_path / "bound.md"
    md.write_text(_PAGE + "More words follow. " * 20, encoding="utf-8")
    by_system[research_mod.DIGEST_SYSTEM] = lambda human: json.dumps(
        {"relevance": 5, "claims": [], "formulas": [{"says": "It", "latex": given}]})
    note, _, _ = research_mod.digest_one({"url": "https://p.example/b", "title": "B", "sub_qs": [0], "markdown_path": str(md)},
                                         1, BRIEF, "q", rc=RunConfig.model_validate(make_run_config("short")), rnd=1)
    claim, = note["claims"]
    assert (claim["text"], claim["quote_verified"]) == (f"It: ${shown or given}$", bool(shown))


_IN_PLAIN = """The latent is then sampled as

z = µ + σ ⊙ ϵ, ϵ ∼ N (0, I) (4)

and the loss that gradient descent minimises is the sum

L(θ, φ) = −Eq[log pθ(x|z)] + DKL(qφ(z|x)||p(z)). (5)

The value function is then V (s) = max
a
Q(s, a) − b and the rate is 0.5 there. The mean of the outcomes is

ȳ = 1
n
nX
i=1
yi. (6)

Given that (Y1, Y0) ⫫ D | X, the policy θ′ ← arg maxθ J(θ) is the best and p ≠ q.

It is *y*ˆ = θˆ + *x*<sub>1</sub>, which reads \\[\\hat{y} = \\hat{\\theta} + x_1\\]
"""


@pytest.mark.parametrize("given, quote, shown", [
    (r"z = \mu + \sigma \odot \epsilon, \quad \epsilon \sim \mathcal{N}(0, I)", "The latent is then sampled as", True),
    (r"z = \mu - \sigma^2 / \epsilon", "The latent is then sampled as", False),                              # a sentence of the page proves nothing
    (r"\mathcal{L}(\theta, \phi) = -\mathbb{E}_q[\log p_\theta(x|z)] + D_{KL}(q_\phi(z|x) \| p(z))", "", True),
    (r"\mathcal{L}(\theta, \phi) = -\mathbb{E}_q[\log p_\theta(z|x)] + D_{KL}(q_\phi(z|x) || p(z))", "the loss that gradient descent minimises", False),
    (r"\mathcal{L}(\theta, \phi) = -\mathbb{E}_q[\log p_\theta(x|z)] - D_{KL}(q_\phi(z|x) || p(z))", "the loss that gradient descent minimises", False),
    (r"V(s) = \max_a Q(s, a) - b", "", True), (r"V(s) = \max_a Q(s, a)", "The value function is then", False),        # its last term lost
    (r"V(s)) = \max_a Q(s, a) - b", "The value function is then", False),                                     # a bracket that nothing opens
    (r"V(s) = \min_a Q(s, a) - b", "The value function is then", False), (r"\eta = 5", "the rate is 0.5 there", False),
    (r"\bar{y} = \frac{1}{n} \sum_{i=1}^{n} y_i", "The mean of the outcomes is", True),
    (r"\bar{y} = \frac{1}{n} \prod_{i=1}^{n} y_i", "The mean of the outcomes is", False),
    (r"(Y_1, Y_0) \perp\!\!\!\perp D \mid X", "", True), (r"(Y_1, Y_0) \perp D", "Given that", False),       # its condition lost
    (r"\theta' \gets \underset{\theta}{\arg\max}\, J(\theta)", "", True), (r"\theta' = \arg\min_\theta J(\theta)", "the policy", False),
    (r"y = \theta + x_1", "", r"\hat{y} = \hat{\theta} + x_1"),                                              # its hats lost
])
def test_a_formula_in_plain_characters_is_looked_for_itself(facade, tmp_path, given, quote, shown):
    """The text of a PDF: what the model typeset from it stands for its letters, digits and signs, in its place."""
    by_system, _ = facade
    md = tmp_path / "plain.md"
    md.write_text(_IN_PLAIN + "More words follow. " * 20, encoding="utf-8")
    by_system[research_mod.DIGEST_SYSTEM] = lambda human: json.dumps(
        {"relevance": 5, "claims": [], "formulas": [{"says": "It", "latex": given, "quote": quote}]})
    note, _, _ = research_mod.digest_one({"url": "https://p.example/p", "title": "P", "sub_qs": [0], "markdown_path": str(md)},
                                         1, BRIEF, "q", rc=RunConfig.model_validate(make_run_config("short")), rnd=1)
    claim, = note["claims"]
    assert (claim["text"], claim["quote_verified"]) == (f"It: ${shown if isinstance(shown, str) else given}$", bool(shown))


def test_a_formula_is_found_by_the_place_it_was_copied_from(facade, tmp_path):
    """The model tidied the formula up, but the copy that came with it is the page's: the page's own is shown."""
    by_system, _ = facade
    md = tmp_path / "hazard.md"
    md.write_text(r"""The hazard function is \[\lambda(t)=\underset{\delta\rightarrow 0}{\lim}\>\frac{\Pr(t\leq T<t+\delta\>|\>T\geq t)}{\delta}. \tag{1}\]
The bound is a sum: $$\begin{aligned} L &= L_1 + L_0 \\ \text{where } L_1 &= K(q \parallel p) \text{ for } t \geq 1 \\ L_0 &= - \log p \end{aligned}$$
and the outcome is $Y=D\theta_{0}+X^{\prime}\beta_{0}+U$. """ + "More words follow. " * 20, encoding="utf-8")
    formulas = [{"says": "The hazard", "latex": r"\lambda(t)=\lim_{\delta\to 0}\frac{\Pr(t\leq T<t+\delta\,|\,T\geq t)}{\delta}",
                 "quote": r"\lambda(t)=\underset{\delta\rightarrow 0}{\lim}\>\frac{\Pr(t\leq T<t+\delta\>|\>T\geq t)}{\delta}"},
                {"says": "The bound", "latex": r"L = L_1 + L_0, \; \text{where } L_1 = K(q \| p), \; L_0 = - \log p", "quote": ""},
                {"says": "The outcome", "latex": r"Y=D\theta_0+g(X)", "quote": "Y=Dθ_0+X′β_0+U"},
                {"says": "Not on the page", "latex": r"\mu(t)=0", "quote": r"\lambda(t)"}]
    by_system[research_mod.DIGEST_SYSTEM] = lambda human: json.dumps({"relevance": 5, "claims": [], "formulas": formulas})
    note, _, _ = research_mod.digest_one({"url": "https://p.example/h", "title": "H", "sub_qs": [0], "markdown_path": str(md)},
                                         1, BRIEF, "q", rc=RunConfig.model_validate(make_run_config("short")), rnd=1)
    assert [(c["text"], c["quote_verified"]) for c in note["claims"]] == [
        (r"The hazard: $\lambda(t)=\underset{\delta\rightarrow 0}{\lim}\>\frac{\Pr(t\leq T<t+\delta\>|\>T\geq t)}{\delta}.$", True),
        (r"The bound: $L = L_1 + L_0, \quad \text{where } L_1 = K(q \| p), \quad L_0 = - \log p$", True),
        (r"The outcome: $Y=D\theta_{0}+X^{\prime}\beta_{0}+U$", True), (r"Not on the page: $\mu(t)=0$", False)]


def test_a_formula_that_a_page_repeats_is_looked_up_once(monkeypatch):
    """Each look goes over the whole page: 15,000 times "$x$" took 45 seconds."""
    looks = []
    monkeypatch.setattr(research_mod, "printed", lambda tex: looks.append(tex) or tex)
    assert [tex for tex, *_ in research_mod.QuoteIndex("where $x$ is " * 50).formulas] == ["x"] and len(looks) <= 2


@pytest.mark.parametrize("page, given, shown", [
    ("s = a/b", r"s = \frac{a}{b}", True), ("s = a/b", r"s = a \cdot b", False), ("s = a · b", r"s = \frac{a}{b}", False),
    ("z = a b", r"z = a \odot b", False), ("s = x1 + · · · + xn", r"s = x_1 + \cdots + x_n", True), ("V*(s) = c", "V^*(s) = c", True),
    # an old PDF's text has a mark for a sign that its font does not name, often a minus. Two codes that are a pair of brackets, and the box after a proof, are none
    ("s = a \0 b", "s = a b", False), ("s = a□b", "s = a b", False), ("s = a\ufffdb", "s = a b", False), ("s = a□b", r"s = a \pm b", False),
    ("s = f\0a\1", r"s = f\big(a\big)", True), ("s = a b □", "s = a b", True),
    # in LaTeX: a term is not one without its minus, and of two formulas with the same letters the one with the operator
    ("$s = a - b + c$", "b + c", False), ("$s = a + b + c$", "b + c", True), ("$s = ab$, or $s = a/b$", r"s = \frac{a}{b}", "s = a/b"),
    # a page whose converter lost all LaTeX between its dollars: text in plain characters, what the model typeset from it stays
    ("$Y=Dθ0+g0(X)+U,E[U∣X,D]=0,$", r"Y = D\theta_0 + g_0(X) + U", True), ("$Y=Dθ0+g0(X)+U$", r"Y = D\theta_0 - g_0(X) + U", False),
    ("$θ^=1n∑iYi$", r"\hat{\theta} = \frac{1}{\sqrt{n}} \sum_i Y_i", False), ("$y=θ1$, never $y=θ2$", r"y = \theta_1", True),
    ("$y=θ1$, never $y=θ2$", r"y = \theta_2", False), ("$y=D0$ for $x_1$", "y = D_0", "y=D0"),
    (r"$\text{with}\qquad E[u|X] = 0$", r"\text{with}\qquad E[u|X] = 0", r"\text{with}\ E[u|X] = 0"),
    (r"$z = b \quad\text{with}\quad b \sim p$", r"z = b \quad\text{with}\quad b \sim p", r"z = b \quad \text{with}\ b \sim p")])
def test_a_formula_has_the_pages_operators(facade, tmp_path, page, given, shown):
    by_system, _ = facade
    md = tmp_path / "typed.md"
    md.write_text(f"The score of a step is\n\n{page}\n\nfor every one of them. " + "More words follow. " * 20, encoding="utf-8")
    by_system[research_mod.DIGEST_SYSTEM] = lambda human: json.dumps(
        {"relevance": 5, "claims": [], "formulas": [{"says": "The score", "latex": given}]})
    note, _, _ = research_mod.digest_one({"url": "https://p.example/t", "title": "T", "sub_qs": [0], "markdown_path": str(md)},
                                         1, BRIEF, "q", rc=RunConfig.model_validate(make_run_config("short")), rnd=1)
    assert [(c["text"], c["quote_verified"]) for c in note["claims"]] == [
        (f"The score: ${shown if isinstance(shown, str) else given}$", bool(shown))]


@pytest.mark.parametrize("tex, stated", [("x = 1", False), ("x < 2", True), ("y = 3", False), ("a = b", True),
                                         (r"x < 2, \quad x = 1", False), (r"x < 2, \quad a = b", True), ("E = mc^2", False), ("L = c + d", False),
                                         ("f = g", False), (r"w \in [0,1]", False), ("u = v", True), ("p = q", True)])
@pytest.mark.parametrize("field", ["claims", "formulas"])
def test_a_formula_may_not_lose_the_not_before_it(facade, tmp_path, field, tex, stated):
    by_system, _ = facade
    md = tmp_path / "not.md"
    md.write_text("The solution is not $x = 1$ but the bound is $x < 2$. It is not y = 3 here, and we never use $a = b$ alone; still $a = b$ holds. "
                  "The energy is not E = m c² here, nor is it. The loss isn't\nL = c + d there. The gain is not\n$$f = g$$\nand the weights are not "
                  "$w \\in [0,1]$ in general. If not, $u = v$ is kept. Some do not:\n\n$$p = q$$\n\n"
                  + "More words follow. " * 20, encoding="utf-8")
    given = {"claims": {"text": f"The solution is ${tex}$.", "quote": f"${tex}$"}, "formulas": {"says": "The solution", "latex": tex}}
    by_system[research_mod.DIGEST_SYSTEM] = lambda human: json.dumps({"relevance": 5, "claims": [], field: [given[field]]})
    note, _, _ = research_mod.digest_one({"url": "https://p.example/n", "title": "N", "sub_qs": [0], "markdown_path": str(md)},
                                         1, BRIEF, "q", rc=RunConfig.model_validate(make_run_config("short")), rnd=1)
    assert [c["quote_verified"] for c in note["claims"]] == [stated]


def test_digest_verifies_quotes_against_the_document(facade, tmp_path):
    by_system, _ = facade
    by_system[research_mod.DIGEST_SYSTEM] = lambda human: json.dumps({
        "relevance": 4, "stance": "supports", "source_type": "blog",
        "claims": [{"text": "a", "quote": "“pauses THE run at a node”", "confidence": "high"},
                   {"text": "b", "quote": "LangGraph was released by the Vatican in 1802", "confidence": "low"},
                   {"text": "c", "quote": "", "confidence": "medium"}]})
    md = tmp_path / "short.md"
    md.write_text("LangGraph interrupt() pauses the run at a node. " * 20, encoding="utf-8")
    rc = RunConfig.model_validate(make_run_config("medium"))
    note, calls, errors = research_mod.digest_one(
        {"url": "https://b.example/p", "title": "B", "sub_qs": [0], "markdown_path": str(md)}, 1, BRIEF, "q",
        rc=rc, rnd=1)
    assert [c["quote_verified"] for c in note["claims"]] == [True, False, None]
    assert [c["item"] for c in calls] == ["https://b.example/p"], "a short document is one call"
    assert (note["source_type"], note["authority"]) == ("blog", 1)


def test_digest_skip_is_a_skip_line_with_the_attempts(monkeypatch, tmp_path):
    attempt = llm.CallRecord(role="research.digest", tier="cheap", profile="fake", provider="fake",
                             requested_model="m", served_model="", routed_via="", ok=False,
                             error="RateLimitError: 429")

    def complete(role, messages, **kw):
        raise llm.EngineSkipped("role research.digest: every engine failed after 1 attempt "
                                "(last: RateLimitError: 429)", role=role, attempts=[attempt])

    monkeypatch.setattr(research_mod.llm, "complete", complete)
    md = tmp_path / "d.md"
    md.write_text("Some document text about interrupts. " * 20, encoding="utf-8")
    rc = RunConfig.model_validate(make_run_config("medium"))
    note, calls, errors = research_mod.digest_one(
        {"url": "https://d.example/p", "title": "D", "sub_qs": [0], "markdown_path": str(md)}, 1, BRIEF, "q",
        rc=rc, rnd=2)
    assert note is None and calls == [attempt.model_dump()]
    assert errors == ["[r2] skip: research.digest https://d.example/p (role research.digest: every engine "
                      "failed after 1 attempt (last: RateLimitError: 429))"]


def _node_state(tmp_path, *, n_sources=3, evidence=None, length="medium", **overrides):
    return {"user_request": "langgraph interrupts", "brief": BRIEF.model_dump(), "length": length,
            "run_config": make_run_config(length, **{"research.rerank": False, **overrides}),
            "sources": [{"url": f"https://s{i}.example/p", "title": "langgraph interrupt", "snippet": "x",
                         "sub_qs": [i % 2]} for i in range(n_sources)],
            "fetched": [], "evidence": list(evidence or []), "queries": []}


def _fake_fetch(monkeypatch, tmp_path):
    from argus.graph.state import FetchedItem

    def fetch(src, **kw):
        md = tmp_path / (src["url"].split("//")[1].split(".")[0] + ".md")
        md.write_text("LangGraph interrupts pause runs. " * 20, encoding="utf-8")
        return FetchedItem(url=src["url"], title=src["title"], markdown_path=str(md),
                           sub_qs=src["sub_qs"]).model_dump(), []

    monkeypatch.setattr(research_mod, "fetch_one_source", fetch)
    monkeypatch.setattr(research_mod, "run_wave", lambda queries, **kw: ([], []))


def test_every_digest_skipped_with_no_evidence_raises(monkeypatch, tmp_path):
    _fake_fetch(monkeypatch, tmp_path)

    def skipped(item, source_id, brief, user_request, **kw):
        return None, [], [f"[r1] skip: research.digest {item['url']} (boom)"]

    monkeypatch.setattr(research_mod, "digest_one", skipped)
    monkeypatch.setattr(research_mod, "followup_queries", lambda *a, **kw: ([], [], []))
    with pytest.raises(llm.EngineError, match="digested 0 evidence notes") as e:
        research_mod.research_node(_node_state(tmp_path))
    assert e.value.role == "research.digest"


def test_skipped_digests_never_kill_a_run_that_holds_evidence(monkeypatch, tmp_path):
    _fake_fetch(monkeypatch, tmp_path)
    monkeypatch.setattr(research_mod, "digest_one", lambda item, *a, **kw: (
        None, [], [f"[r1] skip: research.digest {item['url']} (boom)"]))
    monkeypatch.setattr(research_mod, "followup_queries", lambda *a, **kw: ([], [], []))
    prior = [{"source_id": 1, "source_url": "https://old.example", "sub_qs": [0], "relevance": 4, "claims": []}]
    out = research_mod.research_node(_node_state(tmp_path, evidence=prior))
    assert out["evidence"] == prior
    assert sum(1 for e in out["errors"] if e.startswith("[r1] skip: research.digest")) == 3


def test_first_pass_respects_the_wave_and_total_caps(monkeypatch, tmp_path):
    _fake_fetch(monkeypatch, tmp_path)
    monkeypatch.setattr(research_mod, "digest_one", lambda item, source_id, *a, **kw: (
        {"source_id": source_id, "source_url": item["url"], "sub_qs": item["sub_qs"], "relevance": 1,
         "claims": []}, [], []))
    monkeypatch.setattr(research_mod, "followup_queries", lambda *a, **kw: ([], [], []))
    out = research_mod.research_node(_node_state(tmp_path, n_sources=20, length="short"))   # quick: 1 x 10, cap 12
    assert len(out["fetched"]) == 10
    assert out["search_spend"]["fetch_first"] == 10
    assert out["research_rounds"] == 1

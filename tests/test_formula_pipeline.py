r"""Formulas from the page to the report, end to end with a scripted model: the
fetch keeps a web page's MathML as LaTeX, the digest keeps that as evidence (its
quote verified whatever the notation), the writer is given it, every node after
it reads one form (``$x$`` / ``$$x$$``), the judge sees it whole, and report.md,
report.pdf, the console and the chat hold it.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pypdf
import pytest

from argus import config as config_mod
from argus.bot import rich
from argus.engines import fetchers
from argus.formulas import autoformat
from argus.graph import compose, insight, nodes, research
from argus.graph.panel import GROUNDING_SYSTEM, panel_node
from argus.graph.run_config import FetchConfig, RunConfig
from argus.graph.state import ResearchBrief
from argus.webapp import render
from helpers import as_stream, fake_llm, judge_reply, make_run_config

PAGE = r"""<html><head><title>Variational autoencoder</title></head><body><article><h1>Variational autoencoder</h1>
<p>A variational autoencoder learns an encoder and a decoder together. The evidence lower bound (ELBO) is
<math display="block"><semantics><mrow><mi>L</mi><mo>=</mo><mi>E</mi><mo>-</mo><mi>D</mi></mrow>
<annotation encoding="application/x-tex">
\mathcal{L}_{\theta,\phi}(x) = \mathbb{E}_{z \sim q_\phi(\cdot|x)}\left[\ln p_\theta(x|z)\right] - D_{KL}(q_\phi(\cdot|x) \parallel p(\cdot))
</annotation></semantics></math>
and it is maximised with stochastic gradients. The reparameterization trick writes the latent sample as
<math alttext="z = \mu + \sigma \epsilon"><mi>z</mi></math> with
<math alttext="\epsilon \sim \mathcal{N}(0, I)"><mi>e</mi></math>, so gradients reach the encoder.</p>
</article></body></html>"""
ELBO = r"\mathcal{L}_{\theta,\phi}(x) = \mathbb{E}_{z \sim q_\phi}\left[\ln p_\theta(x|z)\right] - D_{KL}(q_\phi \| p)"
WHOLE = r"\mathcal{L}_{\theta,\phi}(x) = \mathbb{E}_{z \sim q_\phi(\cdot|x)}[\ln p_\theta(x|z)] - D_{KL}(q_\phi(\cdot|x) \| p(\cdot))"
NOISE = r"$\epsilon \sim \mathcal{N}(0, I)$"
# as models reply: LaTeX with the backslashes JSON wants doubled left single, a quote retyped in Unicode, the
# page's formula in another notation, one the page does not have, and one typed in plain characters in the text
DIGEST = r"""{"relevance": 5, "stance": "supports", "source_type": "paper", "claims": [
 {"text": "The objective is the ELBO: \(%s\)", "quote": "The evidence lower bound (ELBO) is", "confidence": "high"},
 {"text": "The latent sample is \( z = \mu + \sigma \epsilon \)",
  "quote": "writes the latent sample as z = μ + σ ε with ε ∼ 𝒩(0, I)", "confidence": "high"}],
 "formulas": [{"says": "The whole bound", "latex": "%s", "quote": ""},
              {"says": "A bound of its own", "latex": "\mathcal{L}(x) \geq 2 D_{KL}(x)", "quote": ""}]}""" % (ELBO, WHOLE)
SECTION = r"""The encoder outputs a mean and a variance [1]. Training maximises the evidence lower bound:
\[
%s
\] [1]
where \( q_\phi \) is the encoder. Sampling is written \( z = \mu + \sigma \epsilon \) with ε ∼ 𝒩(0, I) [1].""" % ELBO
ANALYSIS = r"""### Key takeaways

- The bound \(\mathcal{L}\) trades reconstruction against the KL term [1].

### Open questions

- How tight is the bound?"""


@pytest.fixture
def run(monkeypatch, tmp_path):
    """One report over ``PAGE``: fetch, digest, compose, analyst, panel, report_builder."""
    def reply(system: str, human: str) -> str:
        if system.startswith(research.DIGEST_SYSTEM[:40]):
            return DIGEST
        if system.startswith(compose.SECTION_SYSTEM[:40]):
            return SECTION
        if system == insight.ANALYST_SYSTEM:
            return ANALYSIS
        if system == GROUNDING_SYSTEM:
            return judge_reply(human)
        if system == compose.EXTRACT_SYSTEM:
            body = human.split("\n\n", 1)[1]
            line = next(x for x in body.split("\n") if "[1]" in x and "$" in x)
            return json.dumps({"findings": [{"claim": line.replace(" [1]", ""), "sentence": line, "source_ids": [1],
                                             "confidence": "high"}]})
        raise AssertionError(f"unexpected call: {system[:80]}")

    calls = fake_llm(monkeypatch, reply)
    monkeypatch.setattr(config_mod, "get_settings", lambda: SimpleNamespace(reports_root=tmp_path / "reports"))
    monkeypatch.setattr(fetchers, "_http_client", lambda cfg, **_: httpx.Client(transport=httpx.MockTransport(
        lambda request: as_stream(httpx.Response(200, html=PAGE)))))
    monkeypatch.setattr(fetchers, "_resolve", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(fetchers, "_scratch_dir", lambda: tmp_path)
    page = fetchers.fetch({"url": "https://a.example/vae"}, cfg=FetchConfig(chain=["native"]), ledger=None, exa_enabled=False)
    assert page.ok, page.error
    item = {"url": "https://a.example/vae", "title": page.title, "markdown_path": page.markdown_path, "sub_qs": [0]}
    brief = {"sub_questions": [{"q": "What is the objective?", "kind": "web"}], "summary": "s"}
    state = {"thread_id": "tg:1:abcd1234", "user_request": "Explain VAEs", "length": "medium",
             "run_config": make_run_config("medium", **{"panel.coverage": False}),
             "brief": brief, "coverage": {"0": 5}, "fetched": [item], "errors": [], "model_calls": [],
             "outline": {"sections": [{"title": "Objective", "sub_qs": [0], "note_ids": [1]}],
                         "changed_sections": ["Objective"]}}
    note, _, errors = research.digest_one(item, 1, ResearchBrief.model_validate(brief), "Explain VAEs",
                                          rc=RunConfig.model_validate(state["run_config"]), rnd=0)
    assert not errors
    state["evidence"] = [note]
    for node in (compose.compose_node, insight.analyst_node, panel_node, nodes.report_builder_node):
        out = node(state)
        state.update({k: v for k, v in out.items() if k not in ("errors", "model_calls", "messages")})
        state["errors"] = state["errors"] + out.get("errors", [])
    return SimpleNamespace(state=state, calls=calls, note=note, page=Path(page.markdown_path).read_text(encoding="utf-8"))


def test_the_fetched_page_holds_its_formulas_as_latex(run):
    assert r"\[\mathcal{L}_{\theta,\phi}(x) = " in run.page and r"\parallel p(\cdot))\]" in run.page
    assert r"the latent sample as \(z = \mu + \sigma \epsilon\) with \(\epsilon \sim \mathcal{N}(0, I)\)" in " ".join(run.page.split())


def test_the_digest_keeps_the_formulas_and_verifies_their_quotes(run):
    texts = [c["text"] for c in run.note["claims"]]
    assert texts == [f"The objective is the ELBO: ${ELBO}$", r"The latent sample is $z = \mu + \sigma \epsilon$",
                     f"The whole bound: ${WHOLE}$", r"A bound of its own: $\mathcal{L}(x) \geq 2 D_{KL}(x)$"]
    assert [c["quote_verified"] for c in run.note["claims"]] == [True, True, True, False]


def test_every_prompt_asks_for_formulas_and_carries_them_whole(run):
    system = {s[:40]: s for s, *_ in run.calls}
    human = {s[:40]: h for s, h, *_ in run.calls}
    for prompt in (research.DIGEST_SYSTEM, compose.SECTION_SYSTEM, compose.FLAT_SYSTEM, compose.TLDR_SYSTEM,
                   insight.ANALYST_SYSTEM, nodes.QUICK_SYSTEM):
        assert "LaTeX" in prompt and "$" in prompt, prompt[:60]
    writer = human[compose.SECTION_SYSTEM[:40]]
    assert f"${ELBO}$" in writer and f"${WHOLE}$" in writer, "the writer reads the note's formulas"
    assert r"\geq 2" not in writer, "but not one that the page does not have"
    assert f"$${ELBO}$$ [1]" in human[GROUNDING_SYSTEM[:40]], "the judge reads the sentence's formula"
    assert "notation" in system[GROUNDING_SYSTEM[:40]]


def test_the_section_holds_one_form(run):
    assert run.state["sections"][0]["md"] == (
        "The encoder outputs a mean and a variance [1]. Training maximises the evidence lower bound:\n\n"
        f"$${ELBO}$$ [1]\n\n"
        r"where $q_\phi$ is the encoder. Sampling is written $z = \mu + \sigma \epsilon$ with " + NOISE + " [1].")


def test_the_report_holds_the_formulas(run):
    report = Path(run.state["report_paths"]["md"]).read_text(encoding="utf-8")
    assert f"\n\n$${ELBO}$$ [1]\n\n" in report and NOISE in report
    assert r"- The bound $\mathcal{L}$ trades reconstruction against the KL term [1]." in report
    assert autoformat(report) == report
    assert not [e for e in run.state["errors"] if "pdf:" in e]


def test_the_pdf_the_console_and_the_chat_show_the_formulas(run):
    paths = run.state["report_paths"]
    report, pdf = Path(paths["md"]).read_text(encoding="utf-8"), pypdf.PdfReader(paths["pdf"])
    assert pdf.metadata.keywords.startswith("formulas drawn")
    text = " ".join(" ".join(page.extract_text() for page in pdf.pages).split())
    assert f"$${ELBO}$$" in text and r"$z = \mu + \sigma \epsilon$" in text and NOISE in text, "each drawing's LaTeX, to search and copy"
    page = render.render_report(report)
    assert f'<span class="tex tex-d">{html.escape(ELBO)}</span>' in page and f'<span class="tex">{NOISE[1:-1]}</span>' in page
    assert "$" not in page
    message = rich.report_html(report)
    assert "<tg-math-block>" in message and r"<tg-math>\epsilon \sim" in message and "$" not in message
    assert r"D_{KL}(q_\phi" in message.partition("<tg-math-block>")[2].partition("</tg-math-block>")[0]

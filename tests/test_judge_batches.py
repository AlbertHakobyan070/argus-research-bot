"""v4 WP-C — batched grounding judging (spec §2.8 R1, Review Focus 6).

The grounding judge runs in batches of at most ``panel.judge_batch_size``
findings, grouped by section; each batch prompt carries exactly the notes
its findings cite (of each the two claims nearest to every finding, at
least 3, quotes in full up to 250 chars) and stays within a 24 000-char
budget — an oversized batch is halved.
Every finding gets a verdict of its own. ``judged/total`` counts them; a
batch that is skipped, fails or returns unparseable JSON leaves its
findings unjudged, and so does a reply the finding it says nothing about —
never passed — and the report says so in the "⚠ Not fact-checked" banner.
Of a batch that rejects more than half of its findings the rejected ones
are judged once more, and only what both passes reject is cut.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from argus import config as config_mod
from argus.engines.llm_openai import DriverError
from argus.graph import nodes as nodes_mod
from argus.graph.panel import GROUNDING_SYSTEM, panel_node
from helpers import fake_llm, judge_reply, make_run_config

BUDGET = 24_000
_FINDING = re.compile(r"^\[(f\d+)\] ", re.M)
_NOTE = re.compile(r"^\[(\d+)\] ", re.M)


def _note(i: int, claims: list[tuple[str, str]]) -> dict:
    return {"source_id": i, "source_url": f"https://s{i}.example/p", "title": f"Source {i}", "sub_qs": [0],
            "relevance": 4, "stance": "supports",
            "claims": [{"text": t, "quote": q, "confidence": "high", "quote_verified": True} for t, q in claims]}


def _findings(sizes: dict[str, int], n_notes: int) -> list[dict]:
    out, k = [], 0
    for section, n in sizes.items():
        for _ in range(n):
            ids = [k % n_notes + 1, (k + 3) % n_notes + 1]
            out.append({"id": f"f{k}", "claim": f"claim {k}", "citation_urls": [], "section": section,
                        "source_ids": ids, "sentence": f"Finding {k} about topic {k} " + "".join(f"[{i}]" for i in ids),
                        "status": "kept"})
            k += 1
    return out


def _state(findings, evidence, **overrides) -> dict:
    fetched = [{"url": f"https://s{i}.example/p", "title": f"Source {i}"} for i in range(1, len(evidence) + 1)]
    sections = list(dict.fromkeys(f["section"] for f in findings))
    return {"thread_id": "tg:1:abcd1234", "user_request": "topic", "length": "medium",
            "run_config": make_run_config("medium", **{"panel.coverage": False, **overrides}),
            "brief": {"sub_questions": [{"q": "q?", "kind": "web"}], "summary": "s"},
            "coverage": {"0": 5}, "fetched": fetched, "evidence": evidence,
            "outline": {"sections": [{"title": s, "sub_qs": [0], "note_ids": []} for s in sections],
                        "changed_sections": []},
            "sections": [{"title": s, "md": f"Body of {s} [1].", "note_ids": []} for s in sections],
            "findings": findings, "model_calls": [], "errors": []}


def _judge(flag=lambda fid: False):
    def reply(system, human):
        assert system == GROUNDING_SYSTEM
        return judge_reply(human, [i for i in _FINDING.findall(human) if flag(i)])
    return reply


def test_every_finding_judged_once_with_its_own_notes(monkeypatch):
    evidence = [_note(i, [(f"note {i} claim {j}", f"quote {i}.{j} " + "q" * 40) for j in range(4)])
                for i in range(1, 9)]
    findings = _findings({"Alpha": 12, "Beta": 7, "Gamma": 4}, n_notes=8)
    seen = fake_llm(monkeypatch, _judge(lambda fid: fid in {"f3", "f20"}))
    out = panel_node(_state(findings, evidence, **{"panel.judge_batch_size": 5}))

    prompts = [m[1] for m in seen]
    batches = [_FINDING.findall(p) for p in prompts]
    assert prompts.pop() and batches.pop() == ["f3", "f20"], "the second look at what was rejected"
    judged_ids = [i for b in batches for i in b]
    assert sorted(judged_ids, key=lambda i: int(i[1:])) == [f["id"] for f in findings], "each exactly once"
    assert all(len(b) <= 5 for b in batches), "batch size from run_config"
    by_id = {f["id"]: f for f in findings}
    for b in batches:
        secs = [by_id[i]["section"] for i in b]
        assert secs == sorted(secs, key=["Alpha", "Beta", "Gamma"].index), "grouped by section, in order"
    for prompt, b in zip(prompts, batches):
        cited = {n for i in b for n in by_id[i]["source_ids"]}
        assert {int(n) for n in _NOTE.findall(prompt)} == cited, "exactly the batch's cited notes"
        for n in cited:
            claims = [c for c in evidence[n - 1]["claims"] if c["text"] in prompt]
            assert len(claims) == 3, "three claims per cited note"
            assert all(f'"{c["quote"]}"' in prompt for c in claims), "quotes in full"
        assert len(GROUNDING_SYSTEM) + len(prompt) <= BUDGET
    pv = out["panel_verdict"]
    assert (pv["judged"], pv["total"]) == (23, 23)
    assert pv["flagged_finding_ids"] == ["f3", "f20"] and pv["skipped_judges"] == []


def test_the_judge_sees_the_claims_each_finding_rests_on(monkeypatch):
    """Three claims of a source match the batch better, but a sentence judged without its own claim is cut
    (a real report lost the ELBO that way): its formula is in LaTeX, the claim's in plain characters."""
    texts = ["The encoder network outputs the mean and the variance of a Gaussian posterior over the latent space",
             "The decoder network outputs the mean of a Gaussian over the data for each point of the latent space",
             "The latent space of a plain autoencoder has gaps, since the network puts no structure on the latent space",
             "Training maximizes log p_θ(x) ≥ E_qφ(z|x)[log p_θ(x|z)] − KL(q_φ(z|x)∥p(z)), by Jensen's inequality",
             "The bound is tight when both posteriors match"]
    sentences = texts[:3] + [r"The objective is $\mathbb{E}_{q_\phi(z|x)}[\log p_\theta(x|z)] - D_{KL}(q_\phi(z|x) \,\|\, p(z))$, "
                             "which is tight when the posteriors match"]
    findings = [{"id": f"f{k}", "claim": s, "citation_urls": [], "section": "Alpha", "source_ids": [1],
                 "sentence": f"{s} [1].", "status": "kept"} for k, s in enumerate(sentences)]
    seen = fake_llm(monkeypatch, _judge())
    panel_node(_state(findings, [_note(1, [(t, f"quote {k}") for k, t in enumerate(texts)])]))
    (_, prompt, *_), = seen
    shown = prompt[prompt.index("CITED SOURCES:"):]
    assert [k for k, t in enumerate(texts) if t in shown] == [0, 1, 2, 3, 4]


def test_the_judge_sees_the_claim_that_says_what_the_nearest_two_leave_open(monkeypatch):
    """The source says the second half too ("for Lion, the LLaMA architecture ..."), in a claim that shares fewer
    words with the sentence than two others: the judge never saw it and rejected the sentence."""
    texts = ["Lion showed rapid convergence and efficiency, ideal for resource-constrained scenarios or rapid experimentation",
             "Sophia reached better final losses, particularly in resource-rich scenarios with GPT architectures",
             "Repeating epochs can help downstream performance",
             "For Lion, the LLaMA architecture achieved better results",
             "The benchmark counts training time in GPU hours",
             "The authors thank two reviewers"]
    sentences = ["This makes Lion particularly suitable for resource-constrained scenarios or rapid experimentation, "
                 "especially with LLaMA architectures [1].",
                 "Repeating epochs can help downstream performance, and training time counts in GPU hours [1]."]
    findings = [{"id": f"f{k}", "claim": s, "citation_urls": [], "section": "Alpha", "source_ids": [1],
                 "sentence": s, "status": "kept"} for k, s in enumerate(sentences)]
    seen = fake_llm(monkeypatch, _judge())
    panel_node(_state(findings, [_note(1, [(t, f"quote {k}") for k, t in enumerate(texts)])]))
    shown = seen[0][1][seen[0][1].index("CITED SOURCES:"):]
    assert [k for k, t in enumerate(texts) if t in shown] == [0, 1, 2, 3, 4]


def test_the_judge_sees_the_claim_that_states_a_number_of_the_finding(monkeypatch):
    """Three claims share more words with the sentence than the one its figure is from: "the 23% figure is absent from
    all cited sources", said the judge of a real report, about a source that states it."""
    texts = ["Synthetic benchmarking overestimates the numbers by 23% compared with realistic inputs",
             "As batch size grows toward the compute-bound regime, throughput gains shrink",
             "Speedups reported at batch size 1 are often not representative of real serving throughput",
             "Verifying several tokens in one pass improves throughput when the batch size is small",
             "Longer drafts give better throughput at a low batch size", "The suite holds 1,200 requests"]
    sentence = ("Gains shrink as batch size grows, and benchmarks at batch size 1 overstate real serving throughput by about "
                "23% on 1200 prompts [1].")
    finding = {"id": "f0", "claim": sentence, "citation_urls": [], "section": "Alpha", "source_ids": [1], "sentence": sentence,
               "status": "kept"}
    seen = fake_llm(monkeypatch, _judge())
    panel_node(_state([finding], [_note(1, [(t, f"quote of claim {'abcdef'[k]}") for k, t in enumerate(texts)])]))
    shown = seen[0][1][seen[0][1].index("CITED SOURCES:"):]
    assert [k for k, t in enumerate(texts) if t in shown] == [0, 1, 2, 5]


def test_a_sentence_is_judged_on_every_source_it_cites(monkeypatch):
    """Split into two findings, one a source, the sentence was judged twice on half of its evidence and cut: "cites only
    [2], but the 6.89 s figure comes from [1]", said the judge of a real report."""
    sentence = "A Windows run measured 6.89 s for uv [1], and the vendor's figures put it 10x ahead on warm installs [2]."
    findings = [{"id": f"f{k}", "claim": c, "citation_urls": [], "section": "Alpha", "source_ids": [k + 1],
                 "sentence": sentence, "status": "kept"}
                for k, c in enumerate(("uv took 6.89 s on Windows", "uv is 10x ahead on warm installs"))]
    seen = fake_llm(monkeypatch, _judge())
    panel_node(_state(findings[1:], [_note(1, [("The Windows run took uv 6.89 s", "uv 6.89 s")]),
                                     _note(2, [("uv is 10x faster on warm installs", "10x faster, warm")])]))
    prompt = seen[0][1]
    assert "cites [1][2])" in prompt and "The Windows run took uv 6.89 s" in prompt and "uv is 10x faster on" in prompt


def test_function_words_do_not_choose_the_claims_the_judge_sees(monkeypatch):
    """A finding that restates a formula shares the most words with the claims that say the least."""
    texts = ["The method was the first that could be used with the data from all of the sites, and it has not been changed since",
             "The authors say that the code and the data are available, and that they will not be changed for this version",
             "This is the one of the two that has been used with the most of the data, and the other has not been used",
             "It is the case that the second of these was not as good as the first, which the authors did not expect",
             r"Latent sample: $z = \mu + \sigma \odot \epsilon$"]
    sentence = (r"With the trick the noise is drawn from a distribution that has not been changed by the parameters, and the "
                r"latent is $z = \mu + \sigma \odot \epsilon$ [1].")
    finding = {"id": "f0", "claim": sentence, "citation_urls": [], "section": "Alpha", "source_ids": [1], "sentence": sentence,
               "status": "kept"}
    seen = fake_llm(monkeypatch, _judge())
    panel_node(_state([finding], [_note(1, [(t, f"quote {k}") for k, t in enumerate(texts)])]))
    (_, prompt, *_), = seen
    assert texts[4] in prompt[prompt.index("CITED SOURCES:"):]


def test_an_oversized_batch_is_halved_until_it_fits(monkeypatch):
    evidence = [_note(i, [("long claim " + "x" * 1400, "q" * 250)] * 3) for i in range(1, 9)]
    findings = _findings({"Alpha": 10}, n_notes=8)
    seen = fake_llm(monkeypatch, _judge())
    out = panel_node(_state(findings, evidence))
    batches = [_FINDING.findall(m[1]) for m in seen]
    assert len(batches) > 1, "a 10-finding batch over the budget was split"
    assert all(len(GROUNDING_SYSTEM) + len(m[1]) <= BUDGET for m in seen)
    assert sorted(i for b in batches for i in b) == sorted(f["id"] for f in findings)
    assert (out["panel_verdict"]["judged"], out["panel_verdict"]["total"]) == (10, 10)


def test_a_single_finding_over_the_budget_is_unjudged(monkeypatch):
    evidence = [_note(1, [("c", "q")])]
    findings = _findings({"Alpha": 2}, n_notes=1)
    findings[1]["sentence"] = "An enormous sentence " + "y" * BUDGET + " [1]"
    seen = fake_llm(monkeypatch, _judge())
    out = panel_node(_state(findings, evidence))
    assert [_FINDING.findall(m[1]) for m in seen] == [["f0"]]
    pv = out["panel_verdict"]
    assert (pv["judged"], pv["total"]) == (1, 2)
    assert pv["skipped_judges"] == ["grounding batch 2: input over the 24000-char budget"]
    assert out["errors"] == ["[r1] skip: panel.grounding batch 2 (input over the 24000-char budget)"]


@pytest.mark.parametrize("failure", ["skipped", "unparseable"])
def test_a_failed_batch_is_unjudged_never_passed(monkeypatch, tmp_path, failure):
    evidence = [_note(i, [(f"claim {i}", f"quote {i}")]) for i in range(1, 5)]
    findings = _findings({"Alpha": 4, "Beta": 4}, n_notes=4)

    def reply(system, human):
        if "[f5]" in human:
            if failure == "skipped":                      # a 503, not a 429: an exhausted quota pauses the run
                raise DriverError("provider fake: 503 overloaded", code=503)
            return "the judge rambles without JSON"
        return _judge(lambda fid: True)(system, human)

    monkeypatch.setattr("argus.llm._sleep", lambda s: None)
    fake_llm(monkeypatch, reply)
    out = panel_node(_state(findings, evidence, **{"panel.judge_batch_size": 4}))
    pv = out["panel_verdict"]
    assert (pv["judged"], pv["total"]) == (4, 8)
    assert pv["flagged_finding_ids"] == ["f0", "f1", "f2", "f3"], "only the judged batch can flag"
    assert len(pv["skipped_judges"]) == 1 and pv["skipped_judges"][0].startswith("grounding batch 2: ")
    skip = [e for e in out["errors"] if e.startswith("[r1] skip: panel.grounding ")]
    assert len(skip) == 1 and "every engine failed" in skip[0]

    monkeypatch.setattr(config_mod, "get_settings", lambda: SimpleNamespace(reports_root=tmp_path))
    monkeypatch.setattr(nodes_mod, "markdown_to_pdf", lambda *a, **k: None)
    state = {**_state(findings, evidence, **{"panel.judge_batch_size": 4}), **out,
             "errors": out["errors"], "model_calls": out["model_calls"]}
    rb = nodes_mod.report_builder_node(state)
    md = Path(rb["report_paths"]["md"]).read_text(encoding="utf-8")
    reason = "503" if failure == "skipped" else "unparseable"
    assert f"> ⚠ Not fact-checked — 4 of 8 findings were not judged ({reason})" in md
    meta = json.loads((Path(rb["report_paths"]["folder"]) / "metadata.json").read_text(encoding="utf-8"))
    assert meta["degraded"] is True


def test_no_batch_judged_means_the_judge_failed(monkeypatch, tmp_path):
    evidence = [_note(1, [("c", "q")])]
    findings = _findings({"Alpha": 2}, n_notes=1)
    monkeypatch.setattr("argus.llm._sleep", lambda s: None)
    fake_llm(monkeypatch, lambda system, human: (_ for _ in ()).throw(
        DriverError("provider fake: 503 overloaded", code=503)))
    out = panel_node(_state(findings, evidence))
    pv = out["panel_verdict"]
    assert (pv["judged"], pv["total"]) == (0, 2)
    assert pv["flagged_finding_ids"] == [] and pv["judge_verdicts"]["grounding"] == "unjudged"

    monkeypatch.setattr(config_mod, "get_settings", lambda: SimpleNamespace(reports_root=tmp_path))
    monkeypatch.setattr(nodes_mod, "markdown_to_pdf", lambda *a, **k: None)
    rb = nodes_mod.report_builder_node({**_state(findings, evidence), **out})
    md = Path(rb["report_paths"]["md"]).read_text(encoding="utf-8")
    assert "> ⚠ Not fact-checked — the grounding judge failed (503)" in md


def test_grounding_off_judges_nothing_and_says_so(monkeypatch, tmp_path):
    seen = fake_llm(monkeypatch, _judge())
    evidence = [_note(1, [("c", "q")])]
    findings = _findings({"Alpha": 2}, n_notes=1)
    out = panel_node(_state(findings, evidence, **{"panel.grounding": False}))
    assert seen == [] and (out["panel_verdict"]["judged"], out["panel_verdict"]["total"]) == (0, 0)
    monkeypatch.setattr(config_mod, "get_settings", lambda: SimpleNamespace(reports_root=tmp_path))
    monkeypatch.setattr(nodes_mod, "markdown_to_pdf", lambda *a, **k: None)
    rb = nodes_mod.report_builder_node({**_state(findings, evidence, **{"panel.grounding": False}), **out})
    md = Path(rb["report_paths"]["md"]).read_text(encoding="utf-8")
    assert "> ⚠ Not fact-checked — the grounding judge is off" in md
    meta = json.loads((Path(rb["report_paths"]["folder"]) / "metadata.json").read_text(encoding="utf-8"))
    assert meta["degraded"] is False, "the judge was switched off, not lost"


@pytest.mark.parametrize("entry", [{"id": "[f1]"}, {"id": " f1 "}, {"id": "F1"}, {"id": 1}, {"id": "1"},
                                   {"finding_id": "f1"}])
@pytest.mark.parametrize("said", [False, "false", "no", "Unsupported"])
def test_the_judges_ids_and_words_are_normalised(monkeypatch, entry, said):
    evidence = [_note(1, [("c", "q")])]
    findings = _findings({"Alpha": 2}, n_notes=1)
    item = {**entry, "supported": said, "reason": "not in the quote"}
    fake_llm(monkeypatch, lambda system, human: json.dumps(
        {"verdicts": [{"id": "f0", "supported": "yes"}, item], "notes": []}))
    pv = panel_node(_state(findings, evidence))["panel_verdict"]
    assert pv["flagged_finding_ids"] == ["f1"] and (pv["judged"], pv["total"]) == (2, 2)


def test_a_reply_naming_no_finding_of_its_batch_is_unparseable_and_unjudged(monkeypatch, tmp_path):
    evidence = [_note(1, [("c", "q")])]
    findings = _findings({"Alpha": 2}, n_notes=1)
    seen = fake_llm(monkeypatch, lambda system, human: json.dumps(
        {"verdicts": [{"id": i, "supported": True} for i in ("f0", "f1", "f7")], "notes": []}))
    out = panel_node(_state(findings, evidence))
    pv = out["panel_verdict"]
    assert (pv["judged"], pv["total"]) == (0, 2) and pv["flagged_finding_ids"] == [], "never read as a pass"
    assert len(seen) == 2 and seen[1][-1] == "Reply with only the JSON object."
    monkeypatch.setattr(config_mod, "get_settings", lambda: SimpleNamespace(reports_root=tmp_path))
    monkeypatch.setattr(nodes_mod, "markdown_to_pdf", lambda *a, **k: None)
    rb = nodes_mod.report_builder_node({**_state(findings, evidence), **out})
    md = Path(rb["report_paths"]["md"]).read_text(encoding="utf-8")
    assert "> ⚠ Not fact-checked — the grounding judge failed (unparseable)" in md


def _said(verdicts: dict) -> str:
    return json.dumps({"verdicts": [{"id": i, "supported": v} for i, v in verdicts.items()], "notes": []})


def test_the_prompt_asks_for_a_verdict_on_each_finding_by_id(monkeypatch):
    seen = fake_llm(monkeypatch, _judge())
    panel_node(_state(_findings({"Alpha": 3}, n_notes=1), [_note(1, [("c", "q")])]))
    assert seen[0][1].rstrip().splitlines()[-1].endswith("f0, f1, f2.")


def test_the_old_reply_that_only_names_rejected_findings_is_no_verdict(monkeypatch):
    """A small model put the findings it had found support for into that list, and the report lost 43 of 49."""
    fake_llm(monkeypatch, lambda system, human: json.dumps({"flagged": [{"id": "f0", "reason": "x"}], "notes": []}))
    pv = panel_node(_state(_findings({"Alpha": 2}, n_notes=1), [_note(1, [("c", "q")])]))["panel_verdict"]
    assert (pv["judged"], pv["total"]) == (0, 2) and pv["flagged_finding_ids"] == []


def test_a_finding_without_a_verdict_is_asked_for_again_and_both_replies_count(monkeypatch):
    replies = iter([_said({"f0": True, "f1": False}), _said({"f2": True, "f3": True}), _said({"f1": False})])
    seen = fake_llm(monkeypatch, lambda system, human: next(replies))
    out = panel_node(_state(_findings({"Alpha": 4}, n_notes=1), [_note(1, [("c", "q")])]))
    pv = out["panel_verdict"]
    assert len(seen) == 3 and pv["flagged_finding_ids"] == ["f1"]
    assert (pv["judged"], pv["total"], pv["skipped_judges"], out["errors"]) == (4, 4, [], [])


def test_a_finding_that_never_gets_a_verdict_is_unjudged_the_others_count(monkeypatch, tmp_path):
    evidence = [_note(1, [("c", "q")])]
    findings = _findings({"Alpha": 4}, n_notes=1)
    fake_llm(monkeypatch, lambda system, human: _said({i: v for i, v in {"f0": True, "f1": False, "f2": "it depends"}.items()
                                                       if i in _FINDING.findall(human)}))
    out = panel_node(_state(findings, evidence))
    pv = out["panel_verdict"]
    assert (pv["judged"], pv["total"]) == (2, 4) and pv["flagged_finding_ids"] == ["f1"]
    assert out["errors"] == ["[r1] skip: panel.grounding batch 1 (no verdict on f2, f3)"]
    monkeypatch.setattr(config_mod, "get_settings", lambda: SimpleNamespace(reports_root=tmp_path))
    monkeypatch.setattr(nodes_mod, "markdown_to_pdf", lambda *a, **k: None)
    rb = nodes_mod.report_builder_node({**_state(findings, evidence), **out})
    md = Path(rb["report_paths"]["md"]).read_text(encoding="utf-8")
    assert "> ⚠ Not fact-checked — 2 of 4 findings were not judged (no verdict)" in md
    assert "⚠ Degraded run" not in md, "one batch, and it was judged"


def test_the_rejected_findings_get_a_second_look(monkeypatch):
    """Only what both looks reject is cut: f1 and f2 are cleared, f3 stays rejected with its first reason."""
    asked = []

    def reply(system, human):
        asked.append(_FINDING.findall(human))
        return judge_reply(human, ["f1", "f2", "f3"] if len(asked) == 1 else ["f3"], f"reason {len(asked)}")

    fake_llm(monkeypatch, reply)
    out = panel_node(_state(_findings({"Alpha": 5}, n_notes=1), [_note(1, [("c", "q")])]))
    pv = out["panel_verdict"]
    assert asked == [["f0", "f1", "f2", "f3", "f4"], ["f1", "f2", "f3"]]
    assert pv["flagged_finding_ids"] == ["f3"] and pv["judge_verdicts"]["flag_reasons"] == {"f3": "reason 1"}
    assert (pv["judged"], pv["total"], pv["skipped_judges"]) == (5, 5, [])
    assert pv["judge_verdicts"]["second_look"] == {"findings": 3, "cleared": 2}
    assert [c["retry_reason"] for c in out["model_calls"]] == ["", "second_look"]


def test_a_single_rejected_finding_gets_one_too_with_those_of_the_other_batches(monkeypatch):
    """Seen in a real run: four claims their sources state word for word were cut, one or two in a batch of ten."""
    asked = []

    def reply(system, human):
        asked.append(_FINDING.findall(human))
        return judge_reply(human, ["f2", "f7"] if len(asked[-1]) > 2 else ["f7"])

    fake_llm(monkeypatch, reply)
    pv = panel_node(_state(_findings({"Alpha": 5, "Beta": 5}, n_notes=1), [_note(1, [("c", "q")])],
                           **{"panel.judge_batch_size": 5}))["panel_verdict"]
    assert sorted(map(len, asked)) == [2, 5, 5] and asked[-1] == ["f2", "f7"]
    assert pv["flagged_finding_ids"] == ["f7"]


def test_nothing_rejected_needs_no_second_look(monkeypatch):
    seen = fake_llm(monkeypatch, _judge(lambda fid: False))
    pv = panel_node(_state(_findings({"Alpha": 4}, n_notes=1), [_note(1, [("c", "q")])]))["panel_verdict"]
    assert len(seen) == 1 and pv["flagged_finding_ids"] == [] and "second_look" not in pv["judge_verdicts"]


def test_the_first_verdict_stands_when_the_second_look_fails(monkeypatch):
    calls = []

    def reply(system, human):
        calls.append(1)
        return judge_reply(human, ["f0", "f1", "f2"]) if len(calls) == 1 else "the judge rambles without JSON"

    fake_llm(monkeypatch, reply)
    out = panel_node(_state(_findings({"Alpha": 4}, n_notes=1), [_note(1, [("c", "q")])]))
    pv = out["panel_verdict"]
    assert pv["flagged_finding_ids"] == ["f0", "f1", "f2"] and (pv["judged"], pv["skipped_judges"]) == (4, [])
    assert pv["judge_verdicts"]["second_look"] == {"findings": 3, "cleared": 0}
    assert any(e.startswith("[r1] skip: panel.grounding second look 1 (") for e in out["errors"])


def test_grounding_is_counted_over_its_last_panel_pass(monkeypatch, tmp_path):
    evidence = [_note(i, [(f"claim {i}", f"quote {i}")]) for i in range(1, 5)]
    findings = _findings({"Alpha": 4, "Beta": 4}, n_notes=4)
    down = {"on": True}

    def reply(system, human):
        if down["on"]:
            raise DriverError("provider fake: 503 overloaded", code=503)
        return _judge()(system, human)

    monkeypatch.setattr("argus.llm._sleep", lambda s: None)
    fake_llm(monkeypatch, reply)
    state = _state(findings, evidence, **{"panel.judge_batch_size": 4})
    first = panel_node(state)
    assert first["panel_verdict"]["judged"] == 0 and len(first["panel_verdict"]["skipped_judges"]) == 2
    down["on"] = False                                     # judged after a gap wave
    state = {**state, **first}
    second = panel_node(state)
    assert (second["panel_verdict"]["judged"], second["panel_verdict"]["total"]) == (8, 8)
    state = {**state, **second, "errors": first["errors"] + second["errors"],
             "model_calls": first["model_calls"] + second["model_calls"]}
    monkeypatch.setattr(config_mod, "get_settings", lambda: SimpleNamespace(reports_root=tmp_path))
    monkeypatch.setattr(nodes_mod, "markdown_to_pdf", lambda *a, **k: None)
    rb = nodes_mod.report_builder_node(state)
    md = Path(rb["report_paths"]["md"]).read_text(encoding="utf-8")
    assert "⚠ Degraded run" not in md and "⚠ Not fact-checked" not in md
    assert "skip: panel.grounding batch 1" in md.split("## Degradation notes")[1], "the first pass's skips: notes"


def test_the_judge_events(monkeypatch):
    from langgraph.runtime import Runtime
    evidence = [_note(1, [("c", "q")])]
    findings = _findings({"Alpha": 2}, n_notes=1)
    fake_llm(monkeypatch, _judge(lambda fid: fid == "f1"))
    events: list = []
    panel_node(_state(findings, evidence), Runtime(stream_writer=events.append))
    assert [e for e in events if e["kind"] == "judge"] == [
        {"kind": "judge", "node": "panel", "data": {"name": "grounding", "batch": 1, "verdict": "1 flagged",
                                                     "skipped": False}}]
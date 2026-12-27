# How it works

## Architecture

```
   Telegram chat (single user)            Mini App console (menu button)
              │                                        │  aiohttp on 127.0.0.1,
              ▼                                        ▼  cloudflared quick tunnel
   python-telegram-bot (async) ──► run driver (bot/runs.py) ◄── webapp/api.py
                                     one live drive per run · cancel by drain
                                     · event bus → progress card / console
                                          │
                                          ▼
   intake → brief → scout ══╣ PLAN GATE ╠══ research → content → outline → compose → analyst → panel
   content → research       (once: a search for the empty places of the table, then content again)
   panel → research         (a coverage gap: a targeted, bounded gap wave, then outline in extend mode)
   panel → compose          (a targeted, bounded rewrite of the weak sections)
   panel → report_builder ══╣ REPORT GATE ╠══ deliver → end
                                                     | Extend → extend_prep → research
                                                     | Revise → revise_prep → compose
                                                     |   (about the table or the code: → content → compose;
                                                     |    about the code alone: → content → report_builder)
   quick path (/ask):  intake → quick_answer → deliver
```

The two gates are LangGraph interrupts: after `scout` (plan approval over the
real sources live search found) and before `deliver` (report preview). The
run driver resumes them; it treats a gate as one only while no drive holds
the run.

At both gates the reader can leave sources out and add their own
(`bot/gate_sources.py`; a link or note of theirs is read and judged by
`bot/additions.py` before it counts). The choice is a list of keys in the state:
at the plan gate `research` skips what is on it; at the report gate
`graph/choice.py` sets aside the notes, entries and passages that rest on it,
and what is left without a base is written again. A source never leaves
`fetched` and never moves in it, so a citation's number stays the same.

### What each stage does

| Stage | Job |
|---|---|
| `intake` | classify quick vs deep, refine the request |
| `brief` | sub-questions, success criteria, archetype, time sensitivity, entities — no URLs, so hallucinated links are structurally impossible; the links *you* typed are read first (GitHub metadata, README or page text, and at a repo or site root up to three parts that fit the question: docs, releases, changelog, pricing…), excerpted into the brief and pinned as sources |
| `scout` | one live discovery wave per sub-question across the search providers; decides the recency window |
| **PLAN GATE** | Approve / Edit / Cancel over the real found sources (each can be left out, and the reader can add their own), with length, depth, engines-profile and recency knobs |
| `research` | waves of rerank → fetch (an SSRF-guarded native fetcher, Exa text, optional intel-stack rungs) → digest (an LLM reads each document into claims with verbatim-checked quotes) under one spend ledger; gap waves and Extend passes are targeted and budgeted |
| `content` | what the report shows besides prose, settled on the evidence: its format, the options and criteria (or the parts of a diagram) of the block under "At a glance", which answers are steps or bullets, whether code is needed. Each entry of the block names numbered evidence lines, is checked by code, then judged; places left empty are searched for once more |
| `outline` | sections with allocated evidence notes, shaped by the archetype; an Extend keeps the titles |
| `compose` | parallel section writers over their own notes (plain markdown), then finding extraction per section |
| `analyst` | takeaways with confidence labels, disagreements and scenarios, from the findings; for a question that asks for numbers, worked calculations — the model proposes formulas, the code checks each input against the finding it cites (or takes it as a labelled assumption) and evaluates them |
| `panel` | batched grounding judge (every finding gets a verdict of its own against its cited quotes; it sees every source its sentence cites, and the claim behind each number in it; a rejected finding is judged once more, and only what both looks reject is cut), coverage review, deterministic precision scan; routes to a gap wave, a targeted rewrite or the report |
| `report_builder` | cuts rejected claims, and entries of the block that say the same; draws the block and puts in the code samples; compiles the TL;DR from kept findings, banners and degradation notes, Sources, PDF, `metadata.json`, `evidence.json` |
| **REPORT GATE** | Send / Extend / Revise / Apply (the reader's choice of sources) / Cancel |
| `deliver` | ends the run, or routes to Extend / Revise |

Design documents, on GitHub:
[the v4 spec](https://github.com/AlbertHakobyan070/argus-research-bot/blob/main/docs/argus-v4-design.md),
[the v4 notes](https://github.com/AlbertHakobyan070/argus-research-bot/tree/main/docs/v4-notes)
(what each work package built and why) and
[the v3 engine](https://github.com/AlbertHakobyan070/argus-research-bot/blob/main/docs/research-engine-v3.md)
that v4 builds on.

## Engines

- `engines/roles.py` — the pipeline roles and their failure-policy classes.
- `engines/schema.py` / `argus_engines.json` — providers (base URL, key env
  var name, capabilities), profiles (tier engines + per-role bindings with
  fallbacks and `on_exhausted` = `raise` / `skip_item` / `degrade`), the
  transcriber block, dated prices.
- `engines/registry.py` — merges the defaults file, the optional
  `argus_engines.local.json` (gitignored) and the library's `/engines`
  choices; validates the schema at startup (no network) and the active
  profile at run start; resolves it into the snapshot every run carries.
- `llm.py` — the one facade, `complete(role, …)`: retries, fallbacks, the
  declared policy, and a `CallRecord` per attempt (requested vs served model,
  routing) in `state["model_calls"]` and `metadata.json["engines"]`.
- A declared fallback is never silent: it is a `degrade:` / `skip:` line in
  the report's degradation notes and, past a threshold, a "⚠ Degraded run"
  banner.

## Report formats

A format is data, not a prompt: `graph/archetypes.py` holds for each its sections
and the block it opens with, `report_formats.py` the names a user may give and the
formats they keep. The user's choice (`compose.format`) wins over the words of the
question, those over the brief's archetype, and that over the content step, which
may change the format only while nobody has chosen one.

- `graph/content.py` never lets a model write a table. A model names numbered
  evidence lines and words a short value; code checks that the lines are about that
  option and that every number stands in them, and the grounding judge reads each
  entry. What fails is asked for once more, then left empty. No failure here ends a
  run: the block steps down, a `format:` line in the report says why, and only an
  exhausted quota pauses the run, as everywhere.
- `graph/glance.py` draws what is left, last of all, after the panel's cuts: a
  table no wider than a phone shows, or lists, or nothing.
- `diagram.py` is the block for "how do the parts work together": numbered arrows
  between the parts of a system, written as a `mermaid` flowchart and drawn from
  it again in the PDF and the console. An arrow rests on a sentence that names
  both its ends; the saved pages are read once more for such sentences.
- `graph/samples.py` finds the blocks of code on the pages read, which the fetcher
  keeps line by line. A model names one and its lines by number; the lines are
  copied when they are whole statements.

What code guarantees for an entry: a known source, a quote that is on its page,
only numbers from there, and a visible gap where nothing was found. What it cannot
guarantee: that a source is right, or that the sources found speak for both sides
fairly.

## Formulas

A formula is LaTeX from the source to the reader, in the form Obsidian reads:
`$x$` inside a line, `$$x$$` on a line of its own. `formulas.py` is the one place
that finds, rewrites, masks and shortens them.

- **From the page.** The native fetcher keeps the LaTeX a web page has (MathJax,
  KaTeX, MathML with its LaTeX, arXiv's and Wikipedia's formulas). Where Exa's
  text has a page's formulas as loose letters, the page is read once more that
  way. With the `ocr` install group, the displayed formulas of a PDF are read from
  the page's picture (`engines/formula_reader.py`): a small image-to-LaTeX model
  on the CPU, in a process of its own, for up to a minute per PDF. A reading is
  kept only when it prints the letters and digits that the PDF has at that place,
  each of its numbers, point included, somewhere in that row, every relation, sum,
  root, bar or arrow the PDF has a name or one of TeX's codes for, no plus, minus or
  equals sign more, and another of those signs only where the PDF has one without a
  name; if not, the row gets two more looks. Not compared are dots, products and
  rarer operators, nor where in the row a number or a sign stands. It is then part
  of the source's text, for the quote check as well.
- **Into the notes.** A source's formulas have places of their own in its note,
  beside its claims. Each is looked for on the page itself; a sentence quoted with
  it proves nothing about it. Where the page has it in LaTeX, every letter, number,
  sign and prime counts, and one that a model laid out otherwise, shortened or
  reordered becomes the page's own. Where the page has plain characters (most PDFs,
  and web pages whose formulas a converter flattened), the model's LaTeX must print
  the same letters, digits and signs in the same order, the common operators too, as one
  stretch of the text that begins and ends where an expression does: `E = m` is not in
  `E = mc^2`, but `a = b` is in `a = b = c`. Only a letter's index and its power may
  change places, and a large sign and its limits. Brackets, accents, primes, rare operators
  (`\uplus`), what is an index and a fraction's bar that a PDF's text has lost are not
  compared there; a formula with more opening than closing brackets, or fewer, is refused.
  So is one that the page has only right after a "not". A quoted sentence may spell a formula otherwise than the page
  (LaTeX or plain characters), but its LaTeX not with another operator; an operator
  typed in plain characters is punctuation, and raised and lowered characters count
  alike. Of a long document the digest reads parts: its prompt also lists the
  displayed formulas of what it leaves out.
- **Into the report.** Writers and judge work with whole formulas in LaTeX, and
  the judge sees the claims nearest to each sentence it checks. Notes too long for
  one writer lose the least relevant sources; the formulas come on top of that
  limit and have one of their own, so that they cost no source its place.
  `autoformat` gives every other spelling the one form (`\(x\)`,
  `\[x\]`, a `math` fence, an `align` environment, a formula without delimiters)
  before the report is written; code, links and amounts of money stay as they are.
  A formula typed in plain characters (`z = μ + σ ⊙ ε`, `1/sqrt(n)`) becomes LaTeX
  too where it can be nothing else; a lone `θ` or `x_i` only in a text that has a
  formula. One whose index has no clear end (`β_1x`, `X^TX`) stays as typed.
- **To the reader.** The PDF draws them as vector outlines (`pdf_formulas.py`), and
  a sign beside them that its text font lacks (`β`, `≈`, `⊙`) too or from another
  font; the console has KaTeX, the chat as Telegram's own formulas, in the commands
  that both of its engines know (`bot/rich.py`). What a renderer refuses stays
  readable as its LaTeX.
- **Older reports.** Asking for a finished report's files (`/report`, or **Send to
  chat** in the console) first brings its `report.md` to the same form and draws
  the formulas in `report.pdf`. Whatever fails there is said, and the files go out
  as they are by then.

Not covered: in a PDF, a formula inside a line of text or in rows too long for the
model, a scanned page, and maths fonts without a name or under one of the
publisher's own; on a web page, MathML without its LaTeX; and a page that refuses the fetcher (Exa's
text stays). A page whose text lacks some of a formula's signs, often its minus or a root,
cannot confirm it: that formula is refused.

## Run configuration

Each run carries a `RunConfig` (`graph/run_config.py`): length, depth preset
(`quick` / `standard` / `deep` / `exhaustive`), recency, the research /
search / fetch / compose / panel knobs, and the engines snapshot. The
presets are the table in `PRESETS`; the console accepts dotted overrides.
What a run starts with when nothing else is said comes from `run_defaults.py`
(a library setting; the chat and the console's form read it, the API does not).
The console's Recipes pages (`webapp/recipes.py`) are worked out from
`RunConfig.from_preset` and the formats' own templates, so they show what a run
would do; a setting without its line of explanation fails a test.
Pre-v4 checkpoints resume with their length's legacy preset, recorded in the
run's errors and notes.

## The console's look

A look is a small checked record: a theme, up to five colours, a background, and
choices such as the kind of buttons, always from fixed lists or ranges
(`webapp/looks.py`, with the ready-made ones in `static/looks/looks.json`). An
import can therefore carry no styles and no addresses. `static/look.js` turns the
record into variables on the page, and moves a colour just far enough that text
stays readable on it. Without a look the pages are as they were.

## Project layout

```
argus/
├── README.md, handoff.md       (front page; operations and migration notes)
├── mkdocs.yml                  (this site)
├── pyproject.toml
├── argus_engines.json          (engine providers, profiles, transcriber, prices)
├── .env.example                (NEVER commit .env)
├── docs/
│   ├── index.md, how-it-works.md, stylesheets/   (site pages)
│   ├── help.md                 (the /help full command guide)
│   ├── argus-v4-design.md      (v4 build spec)
│   ├── v4-notes/               (one note per work package)
│   └── research-engine-v3.md   (the v3 engine design)
├── src/argus/
│   ├── config.py               (Settings, .env loader)
│   ├── llm.py                  (the LLM facade)
│   ├── engines/                (roles, schema, registry, driver, ledger,
│   │                            URLs, fetchers, search, transcribers)
│   ├── graph/                  (state, run_config, the nodes, assembly,
│   │                            evidence export, precision, quarantine)
│   ├── bot/                    (the Telegram package; run driver, progress)
│   ├── webapp/                 (Mini App: server, auth, API, render, tunnel, static/)
│   ├── library.py              (run + asset registry, aiosqlite)
│   ├── tools.py                (intel-stack wrappers, search, PDF and YouTube helpers)
│   ├── media.py, gallery.py    (downloads into the vault: videos and sound, a post's photos)
│   ├── transcribe.py           (transcription into the vault)
│   ├── places.py, helper.py    (which machine fetches a link; the program on the other one)
│   └── quarantine.py, citations.py, sources_block.py, cache_cleanup.py
├── bench/                      (runner, deterministic metrics, compare, queries)
├── scripts/
│   ├── run.sh / run_mac.sh     (pre-flight, then the bot)
│   ├── run_tests.sh, run_demo.sh, demo_run.py
│   ├── live_check.py, verify_live.sh   (live end-to-end checks)
│   ├── engines_probe.py        (probe a provider's request shapes)
│   ├── webapp_dev_url.py, sync_arsenal.py  (console dev URL, kit snapshot)
│   └── reconcile_vault.py
├── tests/                      (hermetic suite + live-proxy tests)
├── tools/bin/                  (gitignored: cloudflared)
├── argus_checkpoints.sqlite    (LangGraph checkpoints, one thread per run)
└── argus_library.sqlite        (run + asset registry)
```

## Tests

```bash
./scripts/run_tests.sh -q       # the whole suite; the live-proxy tests need the proxy
# hermetic only, as CI runs it: see the --ignore list in .github/workflows/ci.yml
```

`tests/test_llm.py` and `tests/test_graph.py` are the live-proxy tests
(the shipped engines config resolved against the live proxy; a
network-deterministic graph drive where the LLM reads a controlled source).
Shared test helpers live in `tests/helpers.py`.

**Verification rule:** green tests ≠ a working bot. For research changes,
drive the real graph end-to-end: `scripts/verify_live.sh` (proxy check, the
live tests, then `scripts/live_check.py`, which prints an acceptance table and
exits non-zero on any failed check). The proxy re-routes models, so also
check `served_model` in a run's `metadata.json`. `python -m bench.metrics` and
`python -m bench.compare` measure runs deterministically.

## Demo

```bash
./scripts/run_demo.sh
```

Drives the **full graph** on the active engines profile. The search wave and
page fetches are stubbed to a small controlled corpus so the run is
network-deterministic, but the LLM does the real work — it digests the corpus
into evidence notes, composes and analyses a sectioned report, and the panel
judges it. Output lands in `demo_output/`: the report folder (`report.md`,
`report.pdf`, `metadata.json`, `evidence.json`) and `demo_transcript.json`.
The demo prints, for every LLM call, the role, the **requested** model and
the **served** one.

## Operational notes

- See `handoff.md` in the repository for running the bot, the console and
  tunnel, migration, and troubleshooting.
- **Rate limits**: the free proxy throttles per IP and per key, and a run makes
  many per-source calls. Only one run researches at a time; depth presets and
  the per-run Exa budget bound the spend, and `/engines` shows this month's Exa
  cost.
- **Cancel** drains: the run finishes its current step, keeps its checkpoint,
  and `/continue` resumes it.
- **Source provenance**: every fetched item keeps its `markdown_path` on disk;
  `metadata.json` and `evidence.json` list the models, sources, quotes and
  verdicts.
- **Trust, not a guarantee**: the judge only sees the notes' quotes; a claim
  it cannot locate stays in the body and is listed as such, and an unjudged
  finding marks the report "⚠ Not fact-checked".

## Secret handling

- API keys (`FREELLMAPI_API_KEY`, the paid providers' keys, `EXA_API_KEY`) and
  `TELEGRAM_BOT_TOKEN` are read from the environment / `.env` only.
  `argus_engines.json` holds env var **names**, never values. Never logged,
  never hardcoded, never committed (`.env` is gitignored).
- `TELEGRAM_ALLOWED_USER_ID` gates the bot (and the console's signed
  `initData`) to a single Telegram user; unset, every user is refused.

## Where outputs live

Demo runs are written to `demo_output/` inside the project. Real Telegram
reports default to the vault research-history folder; override the
location with `ARGUS_REPORTS_ROOT` (and the vault root with
`ARGUS_VAULT_ROOT`) in `.env`. The run + asset registry and the LangGraph
checkpoints stay in the project dir (`argus_library.sqlite` /
`argus_checkpoints.sqlite`), never in a synced vault. The console's tunnel log
is `logs/cloudflared.log`.

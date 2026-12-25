# Report formats: content that fits the question (2026-12-25)

The request: reusable formats for recurring kinds of research (comparisons, pros and cons, evaluations), and research
that knows what its answer needs. An agent decides whether a report gets a table, a bullet list, a diagram, pictures from
the sources or a block of code, and how many rows and columns a table has, and it may change the chosen format in the
middle of a run when the evidence calls for another.

This is the design as built. Limits are named by their constants; the code holds the numbers.

## What was wrong
- A format was only a hint in a prompt. The comparison archetype asked its writers for "a markdown table"; none of the
  saved comparison runs has one.
- What a writer did put in a table was never checked: table lines hold no sentence, so no judge verdict can cut them.
- The grounding judge lost true claims, in four ways: it listed supported claims among the rejected ones; claims that
  differ only in the thing they are about counted as one; it was not shown the claim behind a number; and it judged a
  sentence with two sources on one of them.
- The first step of a run rewrote the question in its own words, and lost parts of it.

## The verdict
1. **A format is data, a table is data.** The model proposes, code decides, and only code writes a table, a scorecard
   or a list of pros and cons into the report.
2. **Nothing unchecked gets in.** Every entry rests on evidence claims whose quote was found on the page.
3. **A format can step down, never lie.** Too little evidence for a table gives lists, then prose, and the report says
   so and why.
4. **A run always ends with a report**, or a pause that can be resumed. No failure of this step may stop one.

## Formats
Every archetype is a format (`graph/archetypes.py`). Two are new: `tradeoffs` (pros and cons) and `evaluation`.

| Format | Block | Needs |
|---|---|---|
| comparison, decision | table: options and criteria | two options with evidence |
| tradeoffs | for and against, per option | points; a side without any is named |
| evaluation | scorecard: criterion, reading, evidence | one option, two criteria |
| all others | none of their own | – |

Who chooses, strongest first: the user (`compose.format`: `/research /format`, the plan card, the console, a Revise),
plain words in the request ("A vs B", "pros and cons", "evaluate"), the brief's archetype, and last the content step,
which may change the format only while nobody has chosen one. A chosen format is never swapped, it can only step down;
the one exception is a comparison left with a single option, which becomes an evaluation of it.

**Reusable templates.** A format of one's own is a built-in one with fixed criteria (exactly these, in this order), own
section titles, or both, kept under a name in the library (`report_formats.py`, `MAX_KEPT`). A run is given what the
name stands for, never the name, so changing or deleting a format touches no run. Titles the report uses itself
(`archetypes.OWN_HEADINGS`) are refused with a reason. Own sections apply to every length but the TL;DR.
One without evidence is left out, and the report names it; an Extend offers it to the notes it brought.

## The content step
`research → content → outline`. It is the agent that decides, and it has the evidence before it does.

1. **Plan** (one call, `content.plan`): the format, the options with their other names, the criteria, which answers are
   steps or bullets, whether code is needed. Code validates each part on its own, and what fails falls back to the
   brief. An option must be named by the evidence, as a whole word. The user's criteria stand as they are; those of the
   plan stay, and more may join up to `MAX_CRITERIA`. Steps and bullets are exceptions: a report is prose.
2. **Fill** (one small call per option, `content.fill`): the model names numbered evidence lines and words a short
   value. Code checks that the lines exist and are about that option, that every number stands in them by value (sign
   and unit are the judge's), that the value holds no link, markup or citation of its own, and that it is short. What
   fails is asked for once more with the reason, then left empty. A second value for a cell needs "differs": sources
   that disagree both stand there.
3. **Judge.** Every entry goes to the grounding judge as a claim of its own, with the second look every claim gets.
4. **Search again, once.** From standard depth on, in the first round, empty places become a pass of research of its
   own (mode `cells`: at most `_GAPS` places, twice as many pages) on the run's gap-wave budget, and the content step fills
   what it brought. It costs the panel one of its gap waves. A quick run has no wave to spend; Extend asks for the
   empty places at any depth.

A later pass fills only what is empty, from evidence that is new. The writers see the block, with the rule not to
repeat or contradict it; a table a writer makes on its own becomes list lines, whose sentences can be judged and cut.

### Revise
Words decide, in code (`brief.asked_block`, `brief.asked_code`; English only). A request about the block sends the plan
through the step again with the user's words, keeps every entry it does not name, and looks up the rest anew; one that
names a format sets it as the plan card does. A point for or against has no name of its own: a request means those that
share a word with it, unless it adds points or keeps some. One it removes stays away in every later pass, until another
request names it. A request about the code alone writes no text anew and keeps the verdict on it.

## The layout, decided last
`graph/glance.py` draws the block in the report builder, after the panel's cuts: an entry goes when a rejected claim, or
a near-duplicate of one, says the same as its evidence. What is left decides.

- Up to `_ACROSS` options stand across the top; more go down the side, the criteria beside them in groups. Never more
  columns than a phone can show.
- An option or criterion with no entry is dropped and named below the block. An empty cell shows "–", explained below.
- Readings are words (strong, mixed, weak), named as Argus's own. Two readings that differ make "mixed".
- The block stands right after the TL;DR as "At a glance", in the PDF, the Markdown, the Mini App and the chat. In a
  chat message too long for Telegram it is kept whole or left out, never cut in the middle of a row.

| What happens | What the reader gets |
|---|---|
| under half of the cells filled, or one option or criterion left | a list per option |
| fewer than `_MIN_ENTRIES` entries | prose only |
| no point on one side of an option | a line that says so, not silence |
| the plan call fails | the format from the brief |
| a fill call fails | that option's places stay empty |
| the judge fails | the block stays, and says how many of its entries were not checked |
| the finished Markdown does not hold the table as planned | a list per option |
| an engine's quota is empty | the run pauses, as at every other step |

Each of these is a `format:` note in the report and in `evidence.json`.

## Code samples
Only where the plan finds that the reader will write, call or install something, or a Revise asks. `graph/samples.py`
finds the blocks of code on the pages read, fenced or by the form of their lines; of an interactive session it takes what
was typed. One call names at most `MAX_SAMPLES` of them and their lines by number; code copies these lines when they are
whole statements (brackets closed, bodies complete), goes on to the end of a statement that was cut short, and refuses
the rest. So no model writes code. What a sample shows is a model's phrase, kept only where the judge finds it in the
lines. The code stands under "Code samples" with its page cited and the words "Argus has not run it".

This needed a repair of the page reader: the text extraction ran a block of code in a list together with the words around
it (all examples of a Sphinx reference are in one) and lost some blocks altogether, commands of an installation guide among
them. `fetchers._with_code` carries every block through it line by line, so the research reads them too.

On its way through the report builder it is a mark: `data[1]` is no citation, an address in a `curl` line no unknown
source, `$x$` no formula.

## What code can guarantee, and what it cannot
Guaranteed for every entry: a known source, a quote that is on that source's page, evidence about that option, only
numbers from that evidence, and a visible gap where nothing was found. Guaranteed for every run: a bounded number of
extra calls and searches, and a report or a pause. **Not** guaranteed: that a source is right, that the sources found
cover both sides fairly, that a small model picks the best line, or that copied code still runs.

## Repairs of the judge that came with it
Each was found in a real run and measured before and after.
- It gives **a verdict for every claim**, never a list of rejected ones. A missing verdict is asked for again; without
  one the claim counts as not judged, never as passed.
- **Every rejection is looked at twice.** Only what both looks reject is cut.
- It is shown **the claim behind each number** of a sentence, and **every source the sentence cites**.
- **Names make claims different**: two claims that each name a thing the other does not are no near-duplicates.
- **A sentence that leans on a cut one goes with it** ("This makes…" would speak of something else).

## Left out, and why
- **Pictures from the sources.** Whether a picture fits the answer cannot be judged by the text-only models a run may
  be served; a picture is somebody's work, and a report that prints it needs a licence nobody can check automatically;
  and it would put files of third parties into the PDF. The cited page is one tap away.
- **Numeric scores, weights, a "winner"**, and charts from numbers of different sources: they look exact and are not.
- **Tables wider than a phone.**

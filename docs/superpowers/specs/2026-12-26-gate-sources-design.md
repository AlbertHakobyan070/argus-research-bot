# Choosing and adding sources at the approval steps

2026-12-26. This is the design as built. Limits are named by their constants; the code holds the numbers.

## The request

A run stops twice for the reader: at the **plan step**, before anything is read, and at the **report step**, before
the report is sent. At both, the reader wants to

1. untick sources that are off topic or too many, so they do not end up in the research;
2. add sources of their own: a list of links, a Markdown or text file, a pasted note;
3. get each addition checked, and refused with a reason when it is off topic, untrustworthy, misleading or nonsense,
   with a way on every time: one bad item never stops the others, the step or the run;
4. leave all of this to an agent, through the same interface.

## What was missing

| Place | Before |
|---|---|
| Plan step | It showed the first found sources, none of which could be dropped. "Edit" takes words and drafts the whole plan again. |
| Report step | "Revise" takes words. The writer may then avoid a source, but its notes, its table entries, its place in the list of sources and in the evidence file stay. |
| Adding | `/append` queued a source, and only an Extend after the report read it: approving the plan left it waiting. |
| Checking | None: any address went in, and a page that could not be read was one line in the notes at the end of the report. |

## The verdict

- **A choice, not a deletion.** Two keys in the run's state: `left_out` holds the unticked sources, `evidence_out` the
  notes set aside because of them. A tick given back returns the notes without reading the source again.
- **The ticks wait in the library, not in the state.** Every write to the state is a saved step of the run and is kept, so
  the choice as the reader has it now is a column of the run's row (`runs.left_out_json`). It goes into the state once,
  with the action that takes the run on.
- **Nothing is renumbered.** `[n]` is the place of a source in `fetched`. Sources never leave that list and never move in
  it. In a text that is written anew, the number of one that is left out counts as unknown and is cut.
- **One function applies a choice** (`graph/choice.py`, `set_aside`), and both preparation steps call it: a Revise and an
  Extend cannot differ in what "left out" means.
- **Approving never waits** for a check. What is not checked yet goes in as it is.
- **The rails that exist are used**: the queue of `/append` (`run_sources`, with what a check found beside each), the
  Extend that reads only added sources, the free readers, the model role that ranks search hits.

A source is known by its key (`choice.key`, the address as the research compares it); a page, a chat button and the API
carry the key's short form, its id.

| Part | Where |
|---|---|
| what a source is known by, and what goes with one that is left out | `graph/choice.py` |
| telling links from a note, refusing what cannot be read, reading and judging one | `bot/additions.py` |
| one reading of the whole choice: state, library row, queue; what Apply would do | `bot/gate_sources.py` |
| holding the run while the choice changes, starting what follows | `bot/runs.py` |
| the chat card, the web API, the page | `bot/sources_card.py`, `webapp/sources_api.py`, `static/views/sources.js` |

## What happens to an unticked source

At the plan step it is never read: `research` counts it as tried already, `scout` gives its place to another one when the
plan is drafted again, and `brief` does not take it as background when it was a link in the question.

At the report step it was read, and texts rest on it:

| What rests on it | What happens |
|---|---|
| its evidence note | set aside; the coverage per sub-question is counted again |
| entries of the table, the diagram or the lists at the top, copied code | out, whole; the content step reads the remaining notes once more and may fill the place |
| the outline | the section loses the note; a section with no note left goes, and its question moves to its neighbour |
| a section that was given the note or cites the source | written anew. Its old text is never used again: when the rewrite fails, the section joins its neighbour as a failed first write does |
| the other sections | stay as they are |
| analysis, summary, worked numbers | made anew after every round, as before |
| the evidence file, the research line under the title | without the source; the line says how many the reader left out |

A choice alone is a Revise with a fixed note (`SOURCES_NOTE`) that asks nothing of the text. A Revise with words, an Extend
and `/continue` on a sent report apply it, too. A choice that touches nothing in the report takes no round.

## Added sources

An item is a link, a file or a pasted text. A text that is mostly links is a list of links (`additions.sort_out`); any other
is one note, whose links are not followed. A note becomes a text in the library, as a file sent to the bot does, and the run
reads it from there.

Each item goes through these, in order, and stops at the first that fails:

1. **At once:** the form of the address, a repeat of what the run has, the kind and size of a file, an empty text, the room
   left (`MAX_ADDED`). A source that was read and unticked is ticked again instead of being added twice. A link the search
   had found as well becomes the reader's own: it is read in any case, outside the budget.
2. **Reading,** with the free readers only: a private address is refused here. A page that they cannot open waits with a
   warning when the run has a paid reader, which tries again during the research; without one it is refused.
3. **A look by a model** (role `research.rerank`, with a prompt of its own): how well it fits the question, how far to
   trust it, what is wrong with it, and why, in one sentence. The text is data in that prompt, never an instruction.

| State | Meaning | Moves offered |
|---|---|---|
| `checking` | being read and judged; used as it is when the run goes on now | remove |
| `ok` | goes into the research | remove |
| `warned` | thin or only partly on topic, or a page only the paid reader may open; the report's own weighing decides | remove, or try again |
| `unchecked` | nobody could judge it, or the bot was restarted meanwhile; goes in as it is | check again, remove |
| `refused` | off topic, untrustworthy, misleading, nonsense, unreadable | use it anyway or try again, remove |
| `failed` | the research could not read it | try again, remove |
| `gone` | it is no longer in the library | remove |

"Use it anyway" is offered where a model refused it: that is an opinion. A private address or a page nobody can open cannot
be used; the reason then says to add its text as a note.

Reading and the look run behind the answer, a few at a time (`LOOKS_AT_ONCE`). Their model calls are counted with the run's.

- **At the plan step** Approve takes the queue into the research; added sources are always read. A note is read in full up to
  `note_chars`, where a page of the web is cut much sooner.
- **At the report step** "Apply" reads the added ones (an Extend that searches for nothing else) or only rewrites (when
  sources were unticked and none added).

## Where it can go wrong, and the way on

| Situation | Answer |
|---|---|
| Approve with every source unticked and none added | refused: tick one, add your own, or Edit the plan |
| Unticking so much at the report step that no usable note is left | refused before anything is written |
| No round left (`MAX_REVISE_ROUNDS`, `MAX_EXTEND_ROUNDS`) | Apply is refused before anything is written: Send, then `/continue` |
| Send while an unticked source is still cited | refused with the choice: Apply, or tick it again. With no Revise round left it is sent, and the answer says what it still rests on |
| The run is past the step | said so, with `/continue` where it helps |
| The list changed since it was drawn | refused; the page and the card then show the list as it is |
| An added source cannot be read during the research | its line says why; the others go on |
| The ticks cannot be saved from the page | nothing that takes the run on goes out; the page says why and keeps them |

## Who can do what

The console and the chat can do all of it. A service token (an agent) can do it for runs it started, at the plan step; at
the report step it may read the list. It gives links or texts, never a library item, a path or a finished source record.

| Request | What it does |
|---|---|
| `GET /api/runs/{id}/sources` | the whole picture, also while checks run |
| `PUT /api/runs/{id}/sources` | takes the complete set of unticked sources, so what the page shows is what counts |
| `POST /api/runs/{id}/sources` | adds and answers at once, with what became of each item |
| `POST /api/runs/{id}/sources/{source}` | one move of one source |
| `POST /api/runs/{id}/report` with `apply` | the console only |

Every change answers with the list as it is then. None of these answers holds a path of the machine Argus runs on. The
run's `evidence.json` does: it names a note by its file, as it always did for a file of the library.

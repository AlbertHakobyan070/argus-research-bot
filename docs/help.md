# Argus — full command guide

Argus is a single-user Telegram research + media bot. It runs a multi-agent
LangGraph engine for deep research (grounded in **live** Exa / web / arXiv /
GitHub search, not the model's memory — every source is fetched and read
into cited evidence notes, and every claim in the report is checked against
those notes), downloads real media from YouTube / X / Reddit / Instagram into
your vault, transcribes it, and keeps a resumable history of every run.

Send `/help` for the compact quick-reference; this file is what `/help full`
delivers.

---

## Research

### `/research <topic>`
Runs the full deep-research loop with two human-in-the-loop (HITL) gates. A
live progress card (stage, counts, last event) follows the run while it works.

1. **Plan gate** — Argus drafts a research brief *and runs a live discovery
   wave first* (Exa/DDGS/arXiv/GitHub), then shows you the sub-questions plus
   the **real sources it found** (title + URL). The brief carries no URLs at
   all, so hallucinated links are structurally impossible — you approve
   actual evidence. Links you put in the question itself (a GitHub repo, a
   product page, docs) are read before the brief, so the plan is about that
   project; the card lists them under **Read from your links** (or says why
   one could not be read), and research always reads them. A repo or a
   site's front page also brings up to three of its most fitting parts —
   for a repo its docs, releases, changelog or homepage; for a site the
   docs, pricing or feature pages it links to — picked by your question's
   words. A deep link, or "only the README" / "just this page" in the
   question, reads that page alone. The card also names the report's
   archetype, the recency window, the engines profile and an Exa cost
   estimate (when Exa is on).
   Buttons:
   - **Length** (TL;DR / Short / Medium / Long / Lecture) — the report's shape.
   - **Depth** (Quick / Standard / Deep / Exhaustive, or **Auto**, which
     follows the length) — how much research: waves, fetches, gap waves and
     rewrites. Deeper presets read more sources and take longer.
   - **📐 Format** — what opens the report: a table, pros and cons, a
     scorecard, a diagram, prose alone, or a format of your own (**Report
     formats**, below). The card says what Argus plans.
   - **⚙ profile** — cycles the engines profiles (see `/engines`); a profile
     that cannot run is marked ⚠ and Approve refuses it with the reason.
   - **🕒 recency** — cycles auto (the brief decides) / past day / week /
     month / year / any (no recency filter).
   - **🌐 web** — Exa or Free web (below). It switches the rest of the run —
     the research waves and every page read — not the search that drafted
     this plan, which ran in the mode the run started with.
   - **📚 Sources** — choose what the research reads: untick what is off
     topic, and add links or notes of your own (**Your choice of sources**,
     below).
   - **✅ Approve** — research the plan with these choices.
   - **✏️ Edit** — reply with changes; Argus redrafts the plan and re-searches.
   - **❌ Cancel** — drop the run.
2. **Report preview gate** — after deep research (every source is read and
   digested into evidence notes), the outline, the section writers, the
   analyst and the review panel, you see the report head. It opens with a
   quality line (how many findings were judged and how many claims were
   cut), any warning banner, and the run's degradation notes. When the
   question asks for numbers (costs, revenue, growth, "with calculations"),
   the report ends with **Worked numbers**: each calculation's formula, its
   inputs — a figure with the source that states it, or a labelled
   assumption — and the result, computed by code rather than the model.
   Buttons:
   - **📤 Send** — deliver the `.md` + `.pdf` (and finish the run).
   - **🔎 Extend** — another research pass to deepen it (capped rounds).
   - **🔁 Revise** — reply with what to change; Argus rewrites the report
     from the same evidence with your notes (capped rounds). The table, the
     diagram and the code samples follow plain English words: "make it a table", "add a column
     for the price", "only Lion and Sophia, please", "the memory cost of
     Sophia in the table is wrong", "turn it into pros and cons", "no table",
     "draw it as a diagram", "the arrow from the broker to the consumer is
     wrong", "add a code example". One about the code alone leaves the text as it is.
   - **📚 Sources** — take a source out of the report, or add one that is
     missing, then **Apply** (**Your choice of sources**, below).
   - **❌ Cancel** — drop the report.

Pre-pin the length without the keyboard: `/research /length long <topic>`.
What a run starts with when you say nothing is yours to set: **Settings → New
runs** in the console.

**Your choice of sources.** At both gates a run shows its sources: in the chat
under **📚 Sources**, in the console on the run's page.

- **Untick** what is off topic or too much. At the plan gate it is not read. At
  the preview gate, **Apply** takes it out of the report: what rests on it (a
  passage, an entry of the table, a citation) goes, and only the parts this
  changes are written again (a short report is one text: all of it). The numbers
  of the other sources stay. Nothing is deleted: tick it again, and it counts
  again.
- **Add your own**: links (one or many), a `.md` or `.txt` file, or a text you
  paste. In the chat, tap **➕ Add your own** and send them in one message; an
  album of files works, too. A text that is mostly links is a list of links; any
  other text is a note, which is read in full, but the links in it are not
  opened.
- **Each addition is looked at first**: can it be read, does it fit the
  question, can it be relied on? The list then says that it is used, used with
  care, or not used, with the reason and what you can do: use it anyway, try
  again, or remove it. When nobody can judge it just now, it is used and marked
  as not checked.
- **Nothing holds the run up.** One bad item never stops the others, and
  **Approve** does not wait: what is still being looked at is used as it is.
- At the preview gate, **Apply** reads what you added and searches for nothing
  else. **Extend** and **Revise** follow your choice, too.

**Report formats.** Some questions want more than prose. Such a report opens
with a block of its own under **At a glance**:

| Format | What opens the report | What it needs |
|---|---|---|
| `comparison`, `decision` | a table: the options and what they are judged by | evidence on two options or more |
| `pros-and-cons` | what speaks for and against each option | points on both sides |
| `evaluation` | a scorecard: criterion, reading (strong, mixed, weak), evidence | criteria the sources say something about |
| `system-map` | a diagram: the parts of a system, with a numbered arrow for each thing that passes between two of them | sentences on the pages that name two parts at once |
| `plain` | nothing: prose alone | – |

The other formats (an explainer, a how-to, a news update…) are prose with
sections of their own; `/formats` lists them all.

- **Argus decides**, unless you do. It takes the format from the question
  ("compare…", "pros and cons of…", "evaluate…", "is it good enough for…", "with a diagram"),
  then reads the evidence it found and settles the rows and columns, which parts read better as steps or
  bullets, and whether you need code. The evidence may change the plan: a
  comparison that finds only one thing to compare becomes an evaluation.
- **You decide**: `/research /format pros-and-cons <topic>`, **📐 Format** on
  the plan card, or the console's New research form. A format you chose stays,
  but steps down where the evidence is too thin: from a table to lists to
  prose, or from a comparison to an evaluation if only one option turns up.
  The report says so.
- **Keep your own**: `/formats save laptop evaluation by battery life, screen,
  weight sections What it costs; Who it is for` keeps a format with your
  criteria and section titles, and `/research /format laptop <topic>` uses it.
  Named there, your sections also guide the search. Chosen later, on the plan
  card, the plan's questions stay, and each is answered in one of your
  sections. Either part may be left out; `/formats delete laptop` forgets it.

Code draws the block, never a model. Every entry rests on a quote found on its
source's page, goes to the same judge as the text, and carries its citation.
Where the judge gave no answer, a line above the block says for how many.
Where sources disagree, both stand there. There are no scores, no weights and
no winner. A "–" means that the pages read say nothing about it, not that
there is nothing to say: from **Standard** depth on, Argus searches once more
for just these places, and **Extend** does so at any depth.

**The diagram** is drawn in `report.pdf` and in the console, and Obsidian draws
it from `report.md`. A chat message cannot hold one: there you get the list of
connections alone. It shows what the pages read say, each arrow with its source,
and not every connection there is; a part they say nothing checkable about is
named below it.

**Code samples.** When the answer is something to write, call or install, or
your question says "with code examples", the report also shows a sample or two
under **Code samples** ("without code" leaves them out). No model writes them:
the lines are copied from the pages read, with the page cited. Argus has not
run them.

**Free web mode (no Exa).** `/research /free <topic>` (with a length too:
`/research /free /length long <topic>`; in the console, **Web → Free web**)
searches DuckDuckGo, GitHub and arXiv, and reads every page with the free
fetchers, in order until one gives text: the built-in reader, then Scrapling
(a browser's fingerprint without a browser), Jina Reader (Jina's servers
render the page; it is sent the page address), the headless browser, and
intel-stack's Crawl4AI. Each one runs only when it is installed — `/engines`
lists them, and the plan card's Web line names the ones this run will use.
Nothing is spent on Exa; expect fewer pages read on sites that block bots or
build everything with scripts. Exa stays the default.

**Length modes**

| Mode | Shape |
|------|-------|
| `tldr` | one short paragraph |
| `short` | a compact answer (default) |
| `medium` | a few pages with sections |
| `long` | a longer sectioned report |
| `lecture` | Part I–IV + References + Appendix |

**What the report guarantees**
- **Cut, not flagged.** The grounding judge checks every finding against the
  quotes of the notes it cites, and looks again at each one it rejects. A claim
  rejected twice is removed from the body (whole sentences, and with them the
  next one where it speaks of nothing without them) and listed under "⚠ Flagged
  claims (removed from the body)"; one that cannot be located stays and is
  listed as such.
- **TL;DR from the report itself.** The TL;DR is compiled from the kept,
  judged takeaways (or each section's first kept finding), never written by a
  model on its own.
- **Analysis.** Every report but a TL;DR gets an "Analysis" section with
  takeaways labelled high / medium / low confidence (unless the run's config
  turns the analyst off).
- **Banners.** "⚠ Not fact-checked" means some findings were not judged (the
  judge failed, or a section cites sources but had no finding to check);
  "⚠ Degraded run" means a per-item step (digests, finding extraction,
  section writers, judge batches) skipped a large share of its items. Both
  say why, and the preview repeats them.
- **Degradation notes** list every declared fallback the run took (for
  example keyword triage instead of the reranker), by round.
- `evidence.json` next to the report holds every source, note, quote check,
  finding and verdict (the console's tap-to-verify reads it).

### `/ask <question>`
A quick, single-shot answer from the model's own knowledge. No search, no
plan, no gates — use it for fast look-ups, not for claims you need cited.

### `/read <link> [question]`
Reads a page now and answers from it — or summarises it when you ask
nothing. Several links in one message are read together. A GitHub
repository or a site's front page also reads a few of its parts (README,
docs, releases; a site's docs or pricing pages), picked by your question's
words; "only the README" or "just this page" keeps it on the link.
- It uses the free fetchers (Free web mode, above): no Exa, no budget, and
  it never waits for — or holds up — a research run.
- The answer cites the pages as [1], [2]… and names the fetcher that read
  them; the text read follows as a `.md` file.
- **🌐 Try with the browser** appears when a page could not be read, or came
  back thin, and the browser fetcher is installed: it reads the page again
  in headless Chromium.
- **🔎 Research this** starts `/research` on the same link and question.
- Paste an article or repository link (not a video) and you get **📖 Read**
  and **🔎 Research** buttons for it; the rest of your message is the
  question.

---

## The console (Mini App)

The **Argus** menu button next to the chat's text field opens the console:
the runs list, a run's live progress, its plan gate (with the same knobs as
the chat card), its sources at both gates (untick them, add your own), the
report with **tap-to-verify** citations (tap `[n]` to see the source and its
quotes) and **Send to chat**, a new-research form, and
the engines settings. On a phone, swipe sideways on
the page to move to the next or previous tab — the Media tabs, or the
console's sections on a page without tabs. A session that
is too old shows "Session expired — reopen from the menu button".

**Recipes** shows what a run can give you and which settings make it: the
report templates (your own included), the lengths, the depths, and the reports
you already have.
- **Search** by any word: a name, a section, a criterion, a topic. A setting is
  found by its name or by what it does.
- **Open one** to see a sample, the parts of the report in their order, and every
  setting behind it for the length, depth and web mode you pick. What differs
  from the usual stands first.
- **Use it** opens New research filled in. Nothing starts until you press Start.
- A run's own page has the same list under **Configuration**; **Use these
  settings** takes them over for a new question. (A run from before Argus kept
  them says so.)

**Settings** holds what is set once:
- **Look** — see below.
- **New runs** — the length, depth, format, web mode and recency a run starts
  with, in the chat and in the form. What a command or the form says wins. `/ask`
  and the runs other programs start do not follow it. **Reset** brings back
  Argus's own.
- **Media** — the same as Media → Settings.
- **Backend** — the packages that break when sites change, with **Update**.

**Look** changes how the console looks. **Looks** has ready-made ones to tap;
**Adjust** changes the colours, background, buttons, panels, text size and
motion of the one you wear, and warns when something would be hard to read;
**Mine** keeps your own, which you can rename, copy as text, send to the chat as
a file, or bring in from either. A light and a dark look can follow Telegram's
switch, and every change can be undone. **Colours only** has the plain themes
and the two styles, Classic (crisp and still) and Cozy (rounder, with small
animations). Backgrounds that move stop when nobody looks, and stay still when
your device asks for less motion.

The console is optional: if it is down, research and media in chat keep
working, and `/status` says why. With the default quick tunnel the console's
address changes on every restart; the menu button is always kept current.

---

## Media → vault

Downloads and transcripts are written into your DS vault:

```
…\Assets\Argus\media\<platform>\        (the .mp4 + .info.json)
…\Assets\Argus\transcripts\<platform>\  (.txt / .srt)
```

### `/find [yt|shorts|reddit] <query>`
Search for videos, then act on each result with buttons:
- **⬇** download to the vault (opens its video card, below)
- **🎵** the audio as mp3 (the same card, set to MP3)
- **📝** transcript (captions for YouTube, speech-to-text otherwise)
- **⬇+📝** both

**The video card.** ⬇ or 🎵 posts one card under Telegram's preview of the
link. Once Argus has read the link, the card offers **🎬 Video** or **🎵 MP3**,
the qualities that link really has (each with a size estimate when the site
says), **⬇️ Download** and **✖ Cancel**. After Download the same card shows the
progress: a bar, the stage (video, audio, merging…), percent, size and ETA,
with **✖ Cancel** (it stops the download and removes its partial files). It
ends as saved (with the item buttons), failed (the reason and **🔁 Try again**)
or cancelled.

Default scope is YouTube; `shorts` biases to Shorts, `reddit` searches Reddit
video posts. The result pool expires after a while; search again if a button
stops working.

### `/fetch <url> [url…]`
Download one or more media links straight into the vault — no search step. You
can also just **paste** any supported link into the chat and Argus offers the
same download / transcript menu. Supported: YouTube (incl. Shorts), X/Twitter
status links, Reddit posts / `v.redd.it`, Instagram reels/posts.

> Instagram (and some X) downloads need login cookies. Public content works out
> of the box; for the rest, set `ARGUS_YTDLP_COOKIES` (a cookies.txt) or
> `ARGUS_YTDLP_COOKIES_BROWSER` (e.g. `firefox`). A file over Telegram's bot
> upload cap (about 50 MB) comes as a private **download link**
> instead (it expires; see the media settings), with an **Open** button for
> the console.

Each saved item gets buttons: **🎵 MP3**, **📝 Transcribe**, **🏷 Tags**,
**🔎 Investigate** (the repos, tools and sites it mentions — below) and
**📱 Open** (its page in the console). The pasted-link menu has **🎵** too:
the link's audio straight to mp3.

### Which machine fetches a link
Some sites answer a server differently than a connection at home: YouTube, for
one, asks a server to sign in. So the bot can have **helpers**: a small Argus
program on another machine, such as a PC at home, that fetches a link over that
machine's own line and hands the file to the bot. Whoever fetched it, it ends up
in the same library, and the item's page says who it was.

**Settings → Downloads** in the console shows which machines answer, their
tools' versions, and who is asked for each site, in order. You can change the
order per site. When the first machine is refused, the next one is asked; a link
that is private or deleted ends the search. Without a helper, the bot's own
machine fetches everything.

To set one up:

1. On the helper's machine, install Argus as in the README's quick start. It
   needs no `.env` (the helper reads no settings), but YouTube needs a
   JavaScript runtime: `VIRTUAL_ENV=venv uv pip install "yt-dlp[default,deno]"`.
2. Start it there, with its own address and the bot's in a private network that
   both are in (Tailscale, WireGuard, a LAN):
   `venv/bin/python -m argus.helper --listen 100.64.0.2:8791 --allow 100.64.0.9`
   (on Windows `venv\Scripts\python`).
3. Set `ARGUS_HELPERS=home=http://100.64.0.2:8791` where the bot runs (a name,
   then the address; several with commas) and restart the bot.

A helper has no password. It answers only the addresses after `--allow`, takes
only links of the sites listed under Settings → Downloads, and keeps no files.
Give it a private address, never a public one. It works while its machine is on;
when it is off, the card says so.

### The photos of a post
yt-dlp, which fetches videos and sound, passes over photos. With **gallery-dl**
installed as well, a post that has no video brings its photos: on X, Pinterest,
Bluesky, Tumblr and Facebook. (Instagram and Reddit show a post's photos only to
somebody who is logged in.) They make one library item, with every file of the
post and at most 30; its page shows them one by one, and in the chat they arrive
as an album. Paste an X link in the chat, or any of these in the console's
**Get** tab.

- **To install it:** `VIRTUAL_ENV=venv uv pip install -e ".[photos]"`, or
  **Install** under Settings → Backend. Facebook shows its photos to a connection
  at home only, so those need gallery-dl in the helper's environment too:
  `VIRTUAL_ENV=venv uv pip install gallery-dl`.
- **A post with a video and photos** brings the video. To get all of it, put
  gallery-dl first for that site under Settings → Downloads. (Of a Facebook post
  it brings the photos only.)
- **A Facebook link** has to name the post or the photo itself (`…/posts/…`,
  `…/photo?fbid=…`). The Share button's `…/share/…` brings no photos.
- **If you set an order for a site before gallery-dl was there**, the order does
  not name it. Press **Usual order** for that site.
- **Bluesky and Tumblr** links are fetched by the bot's machine only: a post
  there can name any address for its files, and a helper would follow it into the
  network it stands in.

### `/quality [auto|min|max|<height>]`
Global download quality: the default on new video cards and for `/fetch`.
`auto` picks a sensible cap, `max`/`min` are the extremes, or give a pixel
height like `720`. With no argument it shows the current setting, whether
ffmpeg is available (needed to merge high-res video+audio), and buttons to
pick one.

### `/widgets [on|off]`
Sends video cards as Telegram **HTML widgets** (Bot API 10.4) instead of
regular buttons: the same choices and progress, drawn inside the message in
your chat's colours. Off by default. Telegram decides which bots may send
widgets; if it refuses one, Argus says so once in the chat, switches widgets
off and sends the regular card. Under a widget, **🔘 Regular buttons** brings
the regular card back (apps without widget support show only the caption
and that button).

### `/transcript <indices> [format=txt|srt]`
Fetch YouTube captions for videos picked from your last `/find` (or `/video`)
results. Index syntax: `2`, `2,4`, `2 4`, `1-3`, `all`. `format=srt` keeps
timestamps. Auto-caption line duplication (the "rolling window" repeat) is
collapsed automatically.

### `/transcripts`
Browse the latest transcripts saved in the vault, with **📤** buttons to
re-send any of them. Each line shows its `asset:<N>` id for `/append`.

### Sending files to the bot
Send a video, audio file, voice message, video note, or a transcript
(`.txt` `.md` `.srt` `.vtt`) and Argus saves it to the library with the item
buttons above. Telegram lets bots download files only up to 20 MB; for a
bigger one Argus answers with an **Upload in Argus** button (the console's
upload takes files up to `ARGUS_MEDIA_UPLOAD_MAX_MB`, 4096 by default).

### `/media` and the console's Media section
`/media` shows what the library holds and opens the console's **Media**
section, which has these tabs:
- **Library** — every saved video, audio file, photo and transcript, newest first:
  search titles, tags and gists; filter by type, group or tag.
- **Get** — paste a link, **Read link** to see what it offers (the real
  resolutions, the source audio bitrate), then save it as video at a chosen
  quality or as **mp3** (320 kbps is mp3's maximum; V0 is high-quality VBR).
  For a post without a video it says how many photos there are and saves those.
  Or upload a file from the device (sent in pieces; keep the console open),
  optionally transcribing it or making an mp3.
- **Review** — tag suggestions waiting for you (below).
- **Repos** — your bookmarked repos, tools and sites (see Investigate below).
- **Jobs** — downloads, conversions, transcripts and tagging in progress.
  The list is lost on a bot restart; the files are not.
- **Settings** — default video quality (shared with `/quality`), mp3
  quality, transcript language and timestamps, auto-tagging, link lifetime.

### `/rename <asset:N> <new title>`
Retitle a library item — or **Rename** on its console page. An item's parts
(its mp3s and transcripts) take the new title too. Downloads and files sent
to the chat are named after the title; the file in the vault keeps its name.

An item's page plays the file (seeking works), downloads it to the device,
sends it to the chat, makes an mp3, transcribes it (language, timestamps),
lists its parts (mp3s, transcripts) and can **add a transcript to a research
run** — then **Continue** ingests it (as `/append` + `/continue`).

### Tags and groups (you confirm them)
After each download, upload or transcript, Argus asks the cheap model tier
(role `media.tag`) for a few tags, one group, a two-line gist and the links it
saw; GitHub repos in the description or transcript are always picked up. A
suggestion is only a suggestion: it waits in **Review** (and in the chat, with
**✅ Accept**) until you keep, drop or add tags and pick a group. Turn the
automatic suggestion off in the media settings; **Suggest tags** on any item
(or for up to 20 untagged items at once on the Review tab) asks again.

Links to files are signed, expire, and only work through the console's
current address — the quick tunnel changes it on every restart, so make a
new link after one.

### Investigate: the repos, tools and sites a video mentions
**🔎 Investigate** on a saved item (in the chat, or **Investigate** in the
Repos section of its console page) finds the GitHub repos the video mentions
or clearly refers to — and the tools and websites it presents — and checks
every one before showing it:
- It reads the title (yours and the original), the description, the uploader's
  own comments, tags and chapters, and the transcript. With no transcript yet
  it transcribes first (YouTube: captions first, so usually seconds).
- Links are taken as they are: github.com/owner/repo, owner.github.io/repo, a
  bare `owner/repo` on its own line, and short links (t.co, bit.ly …), which
  are followed to where they land.
- The cheap model tier (role `media.investigate`) names what the video says
  out loud — "lang graph", "owner slash repo" — with its words; a name the
  video never says is dropped. A name without a link is looked up on GitHub,
  then on the web, and the model picks the repo whose description matches
  what the video says — a repo that only shares the name is not taken.
- Every repo is checked on GitHub: it must exist and be public; a renamed repo
  shows under its new name. Every tool or site must load. What could not be
  found or checked is listed under the results, never shown as a find.

The result lists each find with its stars, its GitHub description and where
the video says it (with the time in the transcript). Links found outright
start ticked, looked-up ones unticked: tick what fits, then **📎 Attach** (it
joins the item, like tags) or **⭐ Attach + bookmark**. A list from an older
investigation says so instead of acting.

GitHub allows 60 checks an hour and 10 searches a minute without a token
(shared by everything on the PC). To lift that, create a fine-grained token
with read-only access to public repositories and put it in `.env` as
`GITHUB_TOKEN=…` (5000 checks an hour); restart the bot.

### `/repos`
Your bookmarks, newest first, ten to a page: tap a number to open one — its
note, the project's own description, the videos that carry it — then
**📥 From GitHub** (a repo's description, or its README's first paragraph;
for a tool, the site's title) or **🗑 Remove**. In the console,
**Media → Repos** lists them with a search box and an editable note.

### `/swiss [on|off|all]`: sync to Swiss knife

Sends what you save to your Swiss knife knowledge base, so it is searchable
from Claude and your other projects. Set `SWISS_KNIFE_URL` and
`SWISS_KNIFE_TOKEN` in `.env` and restart, then turn it on with `/swiss on`
(or **Sync to Swiss knife** in the console's Media settings).

When on, Argus sends each new item that has a link, again when you accept its
tags (they go as tags, the group as the collection, the gist as the note),
every repo or tool you attach, and every bookmark. Files without a link stay
local. `/swiss` shows the last outcome; `/swiss all` (or **Sync all now**)
sends the whole library at once. Sending twice never duplicates anything.

### Transcription engines
- **YouTube** → caption extraction first (fast, no media download), then
  speech-to-text if the captions fail. The order is configurable.
- **X / Reddit / Instagram** (no caption tracks) → speech-to-text over the
  downloaded clip.
- The speech-to-text engine is local **faster-whisper** by default (CPU; the
  first run downloads its model), or an OpenAI-compatible audio API such as
  Groq's Whisper. `/engines transcriber` shows and switches it (below).
- The transcript header names the engine that produced it.

---

## Research history (resume & extend)

Every run is registered in a SQLite library and gets its own checkpoint thread,
so runs survive bot restarts and can be picked back up. Buttons on messages
sent before a restart keep working.

### `/runs`
List this chat's runs (newest first) with their short ids and status glyphs.
Use the ids with `/continue`, `/append` and `/report`. Runs other programs started with
the service token are hidden; `/runs all` lists them too.

### `/status`
Each tracked run's stage, elapsed time and last event (or the gate it waits
at), your recent runs and their report folders, and the console link with its
health.

### `/append <run-id> <url…|asset:N…>`
Queue extra sources onto an existing run — web URLs, or vault transcripts by
their `asset:<N>` id (see `/transcripts`). They are always ingested, outside
every budget, by the next step that reads: **Approve** at the plan gate,
**Apply** or Extend at the preview, or `/continue`. At a gate they stand under
**📚 Sources**, where you can have them checked or take them out again. One that
cannot be fetched is named to you with the reasons, and `/append`ing it again
queues it again.

### `/continue <run-id>`
- If the run **waits** at the plan or preview gate (even after a restart), it
  re-attaches and re-shows that gate.
- If the run **stopped** mid-way (cancelled, interrupted by a restart, or
  failed), it resumes from its last saved step.
- If the run **paused** (⏸) because every model engine ran out of quota, it
  reruns the step that paused once the quota resets — the run stops there
  rather than skipping item after item into an empty report. The pause
  message says exactly what `/continue` will do.
- If the run **finished**: with appended sources queued it does an *append-only*
  pass (ingests exactly your sources, no new searches); otherwise it runs a
  fresh search pass to deepen the report. Either way it ends at a new preview.

Appended local files are cited as `file:///…` sources and pinned through
ranking, so your own materials always make it into the report.

### `/report <run-id>`
Sends a run's report again: the message, `report.md` and `report.pdf`. A report
from before Argus drew formulas is brought up to date first: in `report.md` its
formulas are rewritten as `$…$` and `$$…$$` (nothing else changes, so your own
edits stay), and `report.pdf` is rendered again with the formulas drawn. That is
also how a formula you add to `report.md` gets into the PDF. A PDF with notes of
your own in it stays beside the new one, as `report-<when you saved it>.pdf`. The
console's **Send to chat** does the same. If the PDF is open in a program that
locks it, Argus says so and sends it as it is: close it and ask again.

### `/cancel [run-id|all]`
Stop a run. A run that is working **finishes its current step**, saves its
checkpoint and stops (the card says "cancelling — finishing the current
step"); `/continue <id>` resumes it later. Research stops between fetches and
keeps what it already read. A run waiting at a gate is cancelled at once.
With one run in flight the id is optional; with several, pass the id or `all`.

Only one run researches at a time (free-tier limits and the Exa budget): a
second start or approve while one runs answers "busy" and names it. Runs
waiting at a gate do not count.

---

## `/engines`
Which model serves each step of the pipeline. Engines are grouped in
**profiles** (the shipped ones are in `argus_engines.json`; the default uses
the FreeLLMAPI proxy). Each role (brief drafting, digest, section writing,
grounding judge, …) has a primary engine, optional fallbacks and a declared
failure policy.

- `/engines` — the active profile, every role's binding, validation problems,
  the last run's served models, the judge-diversity check, this month's
  Exa spend, and the page fetchers: each one's state (✅ ready, — off and
  what it needs) and the order each mode tries them in.
- `/engines use <profile>` — switch profiles (refused, with the reason, if the
  profile cannot run: a missing API key, an unchosen model).
- `/engines tier <cheap|strong|judge> <provider>/<model>` — change a tier;
  every role that follows the tier moves with it.
- `/engines set <role> <provider>/<model>`, `/engines fallback <role>
  <provider>/<model>` — pin or extend one role.
- `/engines reset [profile]` — drop your changes.
- `/engines models <provider>` — the models a provider serves.
- `/engines transcriber [faster_whisper|openai_audio [provider/model]]` —
  show or switch the speech-to-text engine.

Provider definitions (URLs, key names) are file-only. The console's Engines
page does the same, one change at a time, and lists the fetchers.

**Fetchers come in install groups** (in the bot's venv, then restart the bot):
- `uv pip install -e ".[web]"` — Scrapling and the headless browser, then
  `python -m playwright install chromium` for the browser's Chromium.
- `uv pip install -e ".[convert]"` — Word, PowerPoint and Excel pages, through
  MarkItDown.
- `uv pip install -e ".[ocr]"` — the displayed formulas of PDFs as LaTeX: a
  PDF's text has them only as loose letters, so a small model reads them from
  the page's picture (CPU only, one PDF at a time, up to a minute each). The first formula found
  downloads the model, about 120 MB. On a slow line the run waits five minutes
  for it; until it is there, PDFs come without their formulas.
- Jina Reader needs nothing; keyless it is rate-limited, so Argus spaces its
  requests — a `JINA_API_KEY` in `.env` lifts that.

---

## `/delete`
Free up disk space. Pick a category (Runs / Media / Transcripts), multi-select
items (each shows its size), confirm the total, and Argus removes the files, the
report folders, the checkpoint threads, and the registry rows. In-flight runs
are refused, and only files strictly inside the Argus vault roots are ever
touched.

---

## A bot for media only
`ARGUS_MEDIA_ONLY=true` makes a bot that saves and converts media and does
nothing else: no research, no templates, no engines, and nothing that asks a
model (tag suggestions, Investigate), so it needs no model key. Its console has
two pages, Media and Settings, and its `/help` lists what is left. A pasted link
of any site gets the download buttons.

It is meant for a second person. A bot answers one person
(`TELEGRAM_ALLOWED_USER_ID`) and has one library, so theirs runs beside yours,
from the same code, with its own:

- bot from @BotFather (`TELEGRAM_BOT_TOKEN`) and that person's numeric id;
- folders: `ARGUS_VAULT_ROOT`, `ARGUS_LIBRARY_DB`, `ARGUS_CHECKPOINT_DB`;
- port: `ARGUS_WEBAPP_PORT`;
- settings: with `PYTHON_DOTENV_DISABLED=true` in its environment it does not
  read the `.env` beside the code, which has your keys, logins and addresses.

Start both as services, or with `python -m argus.bot`. `scripts/run.sh` and
`scripts/run_mac.sh` first stop every Argus bot on the machine, so the other one
as well.

A link that leads into the bot's own network is refused. What a site does next
(a redirect, an address in its page) is not seen here, so on a machine with
other services run this bot as a system user of its own and let the firewall
keep that user out of them. With nftables, for a user `argus-media`, the port
8788 and a helper at 100.64.0.2:

```
table inet argus_media {
  chain output {
    type filter hook output priority filter; policy accept;
    meta skuid "argus-media" jump media_out
  }
  chain media_out {
    ct state established,related accept
    ip daddr 127.0.0.1 tcp dport 8788 accept
    ip daddr 127.0.0.53 meta l4proto { tcp, udp } th dport 53 accept
    ip daddr 100.64.0.2 tcp dport 8791 accept
    fib daddr type local reject
    ip daddr { 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16 } reject
    ip6 daddr { fc00::/7, fe80::/10 } reject
  }
}
```

systemd's `IPAddressDeny=` alone does not do it: the console needs
`IPAddressAllow=` for this machine, and that opens every service on it.

---

## Several people on one bot
`ARGUS_GUESTS` names a list of people who research through your bot. They find it
in Telegram by its name and press Start. Whoever is not on the list is refused,
as before, and so is what a guest writes in a group.

Telegram gives a bot's messages to one program only. So your Argus fetches all of
them and puts those of the people on the list into a folder of each. Each of them
has an Argus of their own, from the same code, which takes them from there
(`ARGUS_INBOX`) and answers through the same bot. It has its own runs and
settings and knows nothing of yours. The Argus button opens the same address for
everybody, and your Argus passes a guest's requests on to theirs.

Theirs does research and nothing else: no downloads, no transcripts, no
bookmarks, no updates of the packages. A link of any site can be read or
researched, and a file is a source for a run. While your Argus is down they get
no answer either; their messages wait at Telegram, as yours do.

The list has one line for each person: their numeric Telegram id, the port of
their console on this machine, and their folder. `#` starts a comment. It is read
for every message, so a new line counts at once:

```
700000001  8789  /var/lib/argus-inbox/anna
```

Their Argus runs beside yours, with these in its environment:

- `ARGUS_INBOX`: the folder. It has to exist, and both bots write to it: let it
  belong to their system user and to your bot's group, with mode 770;
- `TELEGRAM_BOT_TOKEN`: the same as yours; `TELEGRAM_ALLOWED_USER_ID`: their id;
- `ARGUS_WEBAPP_PORT`: the port in the list; `ARGUS_WEBAPP_TUNNEL=none` and
  `ARGUS_WEBAPP_PUBLIC_URL`: your address, which has to be a fixed one;
- `ARGUS_VAULT_ROOT`, `ARGUS_LIBRARY_DB`, `ARGUS_CHECKPOINT_DB`: their own;
- the keys of the engines, theirs or yours. With yours their runs use up your
  quotas and your money;
- `PYTHON_DOTENV_DISABLED=true`, so that it does not read your `.env`.

Give it a system user of its own, a firewall like the one above and a temporary
folder of its own (`PrivateTmp=yes`). It reads pages that a stranger may have
written, on your machine, and in a common `/tmp` your Argus and theirs would
store what they fetch under the same names.

None of that protects the bot itself. Their Argus holds its token, and a program
that has the token can write in the bot's name and open your console as you, at
its public address. So a page that takes over their Argus gets that far, just as
one that takes over yours does. If that is too much, give them a bot of their
own.

---

## Notes
- Reports are written to the vault research-history folder with a
  human-readable `run.md` sidecar, `metadata.json` and `evidence.json`, and
  registered in the library.
- The registry DB (`argus_library.sqlite`) and checkpoints
  (`argus_checkpoints.sqlite`) live in the project directory, **not** the synced
  vault, to avoid sync/lock corruption.
- Launch the bot from the desktop **Start Argus Bot** shortcut (it calls Git
  Bash + `scripts/run.sh`).

# Recipes and Settings in the console

Two tabs of the Mini App. **Recipes** answers "what can a run give me, and which settings make it": report templates,
lengths, depths and the user's own finished reports, searchable, each with the configuration behind it. **Settings**
is the one place for what is set once: the look, what a new run starts with, media, engines, updates.

## What was there

- A report format could be picked by its name in New research and at the plan step. What it looks like, which sections
  it has and what a length changes stood in the guides only.
- A run's configuration (some fifty values) was kept in the library and shown nowhere.
- Settings were spread over several pages, and what `/research` starts with could not be changed.

## Recipes

`#/recipes` — a search field, a row of filters and the list:

| Group | One entry is | Comes from |
|---|---|---|
| Templates | a report format, the user's own included | `report_formats.listed`, `archetypes.TEMPLATES` |
| Lengths | TL;DR … Lecture | `synthesis_modes.SYNTHESIS_MODES`, `outline._MODE_SECTIONS` |
| Depths | quick … exhaustive | `run_config.PRESETS` |
| Your reports | a finished run | the library |
| Settings | one value of the configuration, at each depth | `RunConfig.from_preset` |

- The search looks at everything an entry says: names, section titles and what they are about, analysis headings,
  criteria, topics, names and explanations of settings. Every word must be found. An entry found by something its card
  does not show says what it was. Settings are listed when they are asked for: by the filter, or by a word that fits.
- `#/recipes/<format>` — what it shows; a sample of its block; the parts of the report in order for the chosen length;
  the configuration for the chosen length, depth and web mode; the user's finished reports made with it.
- `#/recipes/depth/<depth>` — its facts and the values that differ between the depths, side by side.
- **Use it** opens New research filled in. The same for "Use these settings" of a finished run.
- On a run's page: a closed block "Configuration" with the same table for that run.

Nothing on these pages is written by hand where the program knows it:

- The **configuration** is what `RunConfig.from_preset` makes of the choice, flattened. Each value has a line that says
  what it does (`webapp/recipes.py: ABOUT`; a test fails when a setting has none or a line has no setting), and
  "usually …" where it differs from the usual depth of that length, Exa and no format.
- The **parts** of a report come from the format's template, the length's budget and the analysis headings.
- The **sample** is one small invented case per kind of block, drawn by `glance.draw` and `render_report` as a report's
  own is, and labelled as a sample. A format in prose has no block; its sections are its sample.
- Only the overridable groups are shown (`research`, `search`, `fetch`, `compose`, `panel`, `recency`): never the
  engines of a run, which name hosts and models.

## Settings

`#/settings`: Look (link to `#/look`) · New runs · Media (the form of the Media tab, the same code) · Report formats
(link to the user's own) · Engines (link) · Backend (the updates, as before).

**New runs**: length, depth, format, web and recency a run starts with when nothing else is said
(`run_defaults.py`, library setting `runs.defaults`).

- Read by `/research` and the 🔎 button under a link in the chat (words in the command win), and by the console's form
  as its starting values.
- Not read by `/ask` (a quick answer has its own settings), nor by `POST /api/runs`: there an absent field means what
  the API says it means, so a program that starts runs is not changed by a setting of the console.
- Saving replaces the whole setting; saving nothing brings back Argus's own values. A kept value that no longer fits
  (a format that was deleted) counts as Argus's own, and the page says so.

## API

| Route | Answer |
|---|---|
| `GET /api/recipes` | the five groups |
| `GET /api/recipes/config?format=&length=&depth=&web=` | parts, sample, configuration, Exa estimate, chat command of one choice |
| `GET /api/runs/{id}/config` | the configuration a run was given, from the library |
| `PUT /api/settings/runs` | the defaults for new runs; `GET /api/config/presets` carries them |

None of them is open to the service token.

## The address of a page

The router takes a query part (`#/new?format=comparison&length=long`), given to a view as `ctx.query`. A word in it
that fits nothing is left out and named on the page; a link never starts a run by itself.

## Left out

- Keeping whole recipes under a name: a format of one's own, the defaults and "use these settings" of a finished run
  cover it.
- Switches for things that cannot be changed while the bot runs (they live in the environment), and one for chat
  widgets, which Telegram refuses at present.

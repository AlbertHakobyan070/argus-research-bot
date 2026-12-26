# Looks: the console's appearance as data (2026-12-26)

The request: useful themes with a lot to customize, moving backgrounds, gradients and better buttons, and saving,
presets, export and import of one's own.

This is the design as built. Limits are named by their constants; the code holds the numbers.

## What a look is
One small JSON object: a colour theme, and everything in which the console differs from its plain self.

```json
{"name": "Quiet harbour", "theme": "shore",
 "colors": {"accent": "#0A6B5E"},
 "style": "cozy",
 "backdrop": {"kind": "waves", "strength": 70, "speed": "slow", "colors": []},
 "buttons": "gradient", "surface": "raised", "radius": 12,
 "density": "normal", "text": 100, "heading": "sans", "title": "plain",
 "motion": "calm", "haptics": false}
```

| Key | Holds |
|---|---|
| `name` | up to `MAX_NAME` visible characters; empty while a look is only tried on |
| `theme` | the id of any theme of the console: the kit's, the looks' own (`static/looks/themes.css`), the imported ones |
| `colors` | any of `ground`, `panel`, `ink`, `accent`, `accent2` as `#RRGGBB`; the rest follows from them |
| `backdrop` | `kind`, `strength` (a percentage), `speed`, and up to three `colors` (none: the theme's own) |
| `buttons`, `surface`, `heading`, `title`, `density`, `motion`, `style` | one value from a list |
| `radius`, `text` | a whole number in a range: corners in pixels, text size in percent |
| `haptics` | true or false |

`static/looks/looks.json` is the one place that lists the themes, values, ranges and ready-made looks. The bot checks
against it, the studio draws its controls from it, and the tests walk through it: a value without styles, or a theme
without a block, fails a test. `looks.check` fills up what a look leaves out and refuses what it does not know, with every
problem named at once.

**A look can never carry CSS, an address or markup.** The names of the properties set on the page come from the code; a
look only supplies checked values. Names are escaped wherever they show.

## Where it lives
- `console.appearance` keeps its four keys (`mode`, `light`, `dark`, `style`). A `looks` object joins them only when a
  look is on: one for `light`, one for `dark`. A value stored before this looks exactly as it did.
- A look is stored there **whole, not by name**. Deleting or changing a kept look never changes what the console wears.
- `console.looks` holds the user's own, up to `MAX_KEPT`, on the bot, so every device has them.
- A look belongs in the place its theme is made for. That makes the pair that follows Telegram's switch. Tapping one for
  the other place also pins the console there, because a tap has to show something; the toast says so and Undo takes both
  back.
- `GET /api/me` carries the looks in use. The page also keeps a copy of them in `localStorage`, to open in them before the
  bot has answered.
- A tap counts at once. `looks/change.js` works out what the bot will make of it (one test holds the two together), and
  the answer confirms it. When the bot refuses, its last answer shows again and the page says why.

## How it gets on the page
`looks/colour.js` works out every colour token from the few choices, `look.js` sets them on `<html>` and the parts as data
attributes, and `look.css` reads both. Each part only sets variables there, and one set of rules uses them, so the same
rules draw the page, a miniature in the gallery and a sample in the editor. A page without a look gets no attribute, no
layer, no listener and no timer. The studio's own code and styles load on `#/look` only.

## Readable always
- **Strength is a share of what is safe.** `strongest` finds how far a backdrop may go before any text on its worst point
  drops below its limit; 100 % means that, not "opaque". The layer fades as a whole, so its colours cannot add up to more
  than was reckoned with.
- The page, panel and text colours a person picks stay as picked. The editor shows how they read and `repair` moves them
  as little as it takes. An accent fills buttons as chosen and is pulled only where it is text.
- Filled buttons are measured along their whole gradient and under a passing shine.
- `tests/test_looks.py` runs the page's own colour code in node and measures the outcome in Python: every theme with
  several kinds of button and backdrop, every ready-made look, palettes from many single colours, looks by chance, and
  repaired choices.
- Some older themes miss these limits in the plain console. They stay as they were, the test names them, and inside a look
  they are lifted to the limits.

## A calm phone
Backgrounds move by `transform` and `opacity` only: no canvas, no script per frame. Soft ones are drawn small and scaled
up. All of it rests when the page or Telegram is hidden and after `IDLE_MS` without a touch, and nothing moves at all when
the device asks for less motion. Miniatures never move.

## Keeping and passing on
An export is `{"format": "argus-looks", "version": …, "looks": […]}`. The share code is the same for one look on one line,
without what every look has anyway. An import is read and checked as a whole, up to `MAX_TEXT`. It first shows what it
holds, then adds all of it in one write, or nothing. For a name that is in use the user chooses: keep both, replace, or
leave out. Text comes first (copy and paste) and a file to the chat second, because inside Telegram on a phone a page
cannot start a download reliably; for the same reason there is no download button.

## Known limits
- The first paint of a cold start is the default theme, until the page's scripts run.
- The effects were looked at in Chromium. Safari's engine, which Telegram uses on an iPhone, was not available here.

// The console's look (views/look.js changes it, the bot keeps it): Telegram's light/dark or a pinned one, then
// which theme, and the style (classic or cozy: shape and motion). A look (webapp/looks.py) goes further: looks/colour.js
// works out its colours, this file puts them on <html> with its other parts as data attributes, which look.css reads,
// and lays its backdrop behind the page. Without a look there is no layer, no listener and no timer. Telegram's own
// header and background take the ground colour.
import { tg } from "./views/common.js";
import { dress, isLight } from "./looks/colour.js";

export const DEFAULT = { mode: "telegram", light: "ledger", dark: "dark", style: "classic" };
const CACHE = "argus.look";                // what the bot sent last: the page opens in it, before the bot answers
const IDLE_MS = 45_000;                    // what moves by itself rests when nothing was touched for this long
const page = document.documentElement;

let worn = null;                           // what the bot keeps
let draft = null;                          // the look being made on #/look, not saved
let put = [];                              // the tokens on <html> that are a look's
let ground = "";                           // the colour Telegram's header has
let attending = null;                      // an AbortController, while a look needs listeners

export const darkNow = () => worn.mode === "dark" || (worn.mode === "telegram" && tg()?.colorScheme === "dark");

let themes = null;                         // read once, when the first look needs them
/** A theme's own tokens, from the stylesheets: {ground: "#F2ECDF", …}. */
export function themeTokens(id) {
  if (!themes) {
    themes = {};
    const status = {};
    const read = (rule) => Object.fromEntries([...rule.style].filter((name) => name.startsWith("--"))
      .map((name) => [name.slice(2), rule.style.getPropertyValue(name).trim()]));
    const walk = (sheet) => {
      for (const rule of sheet.cssRules) {
        if (rule.styleSheet) walk(rule.styleSheet);
        else if (rule.selectorText === ":root") {
          for (const [name, value] of Object.entries(read(rule))) if (name.startsWith("status-")) status[name] = value;
        } else for (const [, theme] of rule.selectorText?.matchAll(/:root\[data-theme="([\w-]+)"\]/g) ?? []) {
          themes[theme] = { ...status, ...themes[theme], ...read(rule) };
        }
      }
    };
    [...document.styleSheets].forEach(walk);
  }
  return themes[id];
}

/** Put a look on `el` (the page, or a miniature `scale` times its size); returns the names of the tokens set. */
export function wear(el, look, scale = 1) {
  const radius = Math.round(look.radius * scale);
  const tokens = { ...dress(look, themeTokens(look.theme)), r: `${radius}px`, "r-sm": `${Math.round(radius * 0.6)}px`,
    "r-pill": look.radius < 4 ? `${radius}px` : "999px", tx: String(look.text / 100), k: String(scale) };
  for (const [name, value] of Object.entries(tokens)) el.style.setProperty(`--${name}`, value);
  el.style.setProperty("color-scheme", isLight(tokens.ground) ? "light" : "dark");
  Object.assign(el.dataset, { look: "", buttons: look.buttons, surface: look.surface, heading: look.heading, title: look.title, motion: look.motion });
  if (look.density !== "normal") el.dataset.density = look.density;
  if (look.text !== 100 && scale === 1) el.dataset.text = "";
  return [...Object.keys(tokens).map((name) => `--${name}`), "color-scheme"];
}
const PARTS = ["look", "buttons", "surface", "heading", "title", "motion", "density", "text"];

/** Lay a look's backdrop (look.css draws it) behind what `el` holds; the same one goes on moving where it is. */
export function lay(el, look) {
  const { kind, speed } = look?.backdrop ?? { kind: "none" };
  const layer = el.querySelector(":scope > .bd");
  if (layer?.dataset.bd === kind && layer.dataset.speed === speed) return;
  layer?.remove();
  if (kind !== "none") el.insertAdjacentHTML("afterbegin", `<span class="bd" data-bd="${kind}" data-speed="${speed}" aria-hidden="true"><i></i><i></i><i></i></span>`);
}

function draw() {
  const webApp = tg();
  const dark = darkNow();
  const own = draft || worn.looks?.[dark ? "dark" : "light"];
  const look = own && themeTokens(own.theme) && own;   // the looks' stylesheet can fail to arrive: the console works without
  put.forEach((name) => page.style.removeProperty(name));
  PARTS.forEach((name) => delete page.dataset[name]);
  page.setAttribute("data-theme", look ? look.theme : dark ? worn.dark : worn.light);
  page.setAttribute("data-style", look ? look.style : worn.style);
  put = look ? wear(page, look) : [];
  lay(document.body, look);
  attend(look);
  const now = getComputedStyle(page).getPropertyValue("--ground").trim();
  if (now !== ground && /^#[0-9a-f]{6}$/i.test(now) && webApp?.isVersionAtLeast?.("6.9")) {
    webApp.setHeaderColor(now);
    webApp.setBackgroundColor(now);
    ground = now;
  }
}

/** What a look needs beyond CSS, while it is on: what moves by itself rests when nobody looks (the page or Telegram is
 *  hidden, nothing was touched for a while), and a tap is felt. */
function attend(look) {
  attending?.abort();
  attending = null;
  if (!look) return;
  const { kind, speed } = look.backdrop;
  const moves = look.motion !== "off" && (["shimmer", "glow", "beam"].includes(look.buttons) || !["none", "grain"].includes(kind) && speed !== "still");
  const felt = look.haptics && tg()?.isVersionAtLeast?.("6.1") && tg().HapticFeedback;
  if (!moves && !felt) return;
  attending = new AbortController();
  const { signal } = attending;
  const on = (types, fn) => types.forEach((type) => document.addEventListener(type, fn, { signal, passive: true, capture: true }));
  if (moves) {
    let idle = 0;
    const rest = () => { clearTimeout(idle); page.dataset.rest = ""; };
    const stir = () => { clearTimeout(idle); delete page.dataset.rest; idle = setTimeout(rest, IDLE_MS); };
    const seen = () => (document.hidden ? rest() : stir());
    on(["pointerdown", "scroll", "keydown"], stir);
    on(["visibilitychange"], seen);
    tg()?.onEvent?.("activated", stir);
    tg()?.onEvent?.("deactivated", rest);
    signal.addEventListener("abort", () => {
      clearTimeout(idle);
      delete page.dataset.rest;
      tg()?.offEvent?.("activated", stir);
      tg()?.offEvent?.("deactivated", rest);
    });
    seen();
  }
  if (felt) {
    on(["change"], () => felt.selectionChanged());
    on(["click"], (e) => {
      const hit = e.target.closest?.("button,a[href],summary");
      if (hit) felt.impactOccurred(hit.matches(".btn-a,.btn-danger") ? "medium" : "light");
    });
  }
}

/** Put what the bot keeps on the page (and over it a look still `unsaved`); without it, the last one again (Telegram
 *  switched between light and dark, or the page has only just opened). */
export function applyLook(next, unsaved = null) {
  if (next) {
    worn = next;
    draft = unsaved;
    try { localStorage.setItem(CACHE, JSON.stringify(next)); } catch { /* private mode or full: the page opens in the default */ }
  } else if (!worn) {
    try {
      worn = JSON.parse(localStorage.getItem(CACHE)) || DEFAULT;
      draw();
      return;
    } catch { worn = DEFAULT; }              // no storage, or an older version's look
  }
  draw();
}

/** Show a look that is not saved; `null` for the saved one again. */
export function preview(look) {
  draft = look;
  draw();
}

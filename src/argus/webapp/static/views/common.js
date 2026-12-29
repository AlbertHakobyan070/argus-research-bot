// Shared view helpers: escaping, labels, the problem panel, Telegram buttons, a confirm dialog.
import { ApiError, network } from "../api.js";

export const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
export const tg = () => window.Telegram?.WebApp;
/** The bot only saves and converts media (ARGUS_MEDIA_ONLY): nothing of research is there, nothing asks a model. */
export const MEDIA_ONLY = globalThis.document?.documentElement?.dataset.bot === "media";
/** The bot is a guest's (ARGUS_INBOX): research alone. The page is the same for all; app.js marks it once it knows who asks. */
export const isGuest = () => globalThis.document?.documentElement?.dataset.bot === "guest";
const tgAtLeast = (v) => Boolean(tg()?.isVersionAtLeast?.(v));

export const LENGTHS = { tldr: "TL;DR", short: "Short", medium: "Medium", long: "Long", lecture: "Lecture" };
export const RECENCY = { "": "Auto (the brief decides)", d: "Past day", w: "Past week", m: "Past month", y: "Past year", any: "Any date" };

/** A segmented choice of one: `options` are [value, label] pairs. */
export const radios = (name, label, options, picked) => `<div class="seg seg-s" role="radiogroup" aria-label="${esc(label)}">${options.map(([v, text]) =>
  `<label><input type="radio" name="${esc(name)}" value="${esc(v)}"${v === picked ? " checked" : ""}><span>${esc(text)}</span></label>`).join("")}</div>`;
export const WEBS = [["exa", "Exa"], ["free", "Free web"]];
/** The options of a depth select; the first is Auto. */
export const depthOptions = (depths, picked) => ['<option value="">Auto</option>', ...depths.map((d) =>
  `<option value="${esc(d)}"${d === picked ? " selected" : ""}>${esc(d)}</option>`)].join("");
export const recencyOptions = (picked) => Object.entries(RECENCY).map(([v, label]) =>
  `<option value="${v}"${v === picked && v ? " selected" : ""}>${esc(label)}</option>`).join("");

const isBase = (f) => f.name === "auto" || f.name === "plain";
const FORMAT_GROUPS = [["", (f) => !f.own && isBase(f)], ["With a table or lists", (f) => !f.own && !isBase(f) && f.block],
  ["Prose with sections", (f) => !f.own && !isBase(f) && !f.block], ["Yours", (f) => f.own]];

/** The options of a report format select, in groups; `selected` is a format's name. */
export function formatOptions(formats, selected) {
  const option = (f) => `<option value="${esc(f.name)}"${f.name === selected ? " selected" : ""}>${esc(f.label)}</option>`;
  return FORMAT_GROUPS.map(([label, of]) => [label, formats.filter(of).map(option).join("")]).filter(([, html]) => html)
    .map(([label, html]) => (label ? `<optgroup label="${label}">${html}</optgroup>` : html)).join("");
}

export const parts = (text, by) => text.split(by).map((x) => x.trim()).filter(Boolean);

/** What the API takes for the format `f` with the criteria and sections typed: its name, or its parts once they differ. */
export function formatChoice(f, criteria, sections) {
  const typed = { format: f.format, criteria: parts(criteria, ","), sections: parts(sections, "\n") };
  const same = JSON.stringify(typed) === JSON.stringify({ format: f.format, criteria: f.criteria, sections: f.sections });
  return same ? f.name : typed;
}

export function when(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** The Exa upper bound for a depth (RunConfig.exa_cost_estimate_usd): searches at the search price plus
 *  /contents pages at the page price; dotted overrides of the two caps apply. null without prices. */
export function exaEstimate(presets, depth, overrides, prices) {
  if (!prices) return null;
  const exa = presets.presets[depth]?.search?.exa || {};
  const searches = overrides?.["search.exa.max_searches"] ?? exa.max_searches ?? 0;
  const pages = overrides?.["search.exa.max_contents_pages"] ?? exa.max_contents_pages ?? 0;
  return searches * prices.price_per_search_usd + pages * prices.price_per_page_usd;
}

export const usd = (x, digits = 3) => (x === null || x === undefined ? "n/a" : `$${Number(x).toFixed(digits)}`);

/** A run's status as a kit `.status` (shape + label, never colour alone). */
export function runStatus(run) {
  if (run.in_flight) return { s: "warning", label: `Running${run.stage ? ` · ${run.stage}` : ""}` };
  if (run.awaiting === "plan") return { s: "serious", label: "Plan waiting for you" };
  if (run.awaiting === "report") return { s: "serious", label: "Report waiting for you" };
  const s = run.status || "";
  if (s === "done") return { s: "good", label: "Done" };
  if (s === "error") return { s: "critical", label: "Error" };
  if (s === "cancelled") return { s: "idle", label: "Cancelled" };
  return { s: "idle", label: s.replace(/_/g, " ") || "unknown" };
}
export const statusHtml = (run) => { const st = runStatus(run); return `<span class="status" data-s="${st.s}">${esc(st.label)}</span>`; };

const PROBLEMS = {
  expired: ["Session", "Session expired"],
  missing_field: ["Sign-in", "Open the console from Telegram"],
  hash_mismatch: ["Sign-in", "This sign-in could not be verified"],
  wrong_user: ["Sign-in", "This console belongs to someone else"],
  busy: ["Busy", "Another run is executing"],
  already_running: ["Already running", "This run is being driven right now"],
  refused: ["Refused", "The bot refused this action"],
  not_found: ["Not found", "Nothing here"],
  taken: ["Name in use", "You have a look of this name"],
  engine_config: ["Engines", "The engines configuration refused this"],
  bad_request: ["Request", "The console sent something the server refused"],
  send_failed: ["Send to chat", "Sending to the chat failed"],
  internal: ["Server", "The server hit an error"],
  network: ["Connection", "The console cannot reach the bot"],
};

/** The explicit panel for an API failure: what went wrong, the server's own message. */
export function problemHtml(err, { dismiss = true } = {}) {
  const [kicker, title] = PROBLEMS[err.code] || [`Error ${err.status ?? ""}`.trim(), err.code || "Request failed"];
  return `<aside class="callout problem" data-kind="trap" role="alert"><h4>${esc(kicker)}<i>${esc(title)}</i></h4>`
    + `<p>${esc(err.message)}</p><p class="meta">${esc(err.code)}${err.status ? ` · HTTP ${esc(err.status)}` : ""}</p>`
    + (dismiss ? '<div class="btn-row"><button class="btn btn-s" type="button" data-dismiss>Dismiss</button></div>' : "")
    + "</aside>";
}

/** Show `err` in `slot` (an action's inline problem panel). Auth failures are the app's (it swaps the view). */
export function showProblem(slot, err) {
  if (!(err instanceof ApiError)) throw err;
  if (err.status === 401 || err.status === 403) {
    window.dispatchEvent(new CustomEvent("argus:auth", { detail: err }));
    return;
  }
  slot.innerHTML = problemHtml(err);
  slot.hidden = false;
  $("[data-dismiss]", slot).addEventListener("click", () => { slot.hidden = true; slot.innerHTML = ""; });
  slot.scrollIntoView({ block: "nearest" });
}

/** Run an action: disables `button` meanwhile; a failure goes to `slot`. Returns the result, or null. */
export async function act(button, slot, fn) {
  if (button) button.disabled = true;
  slot.hidden = true;
  try {
    return await fn();
  } catch (e) {
    showProblem(slot, e);
    return null;
  } finally {
    if (button) button.disabled = false;
  }
}

export const toast = (message, kind = "cost", title) => window.UI.toast(message, { kind, title });

// ---- Telegram buttons (guarded: the SDK may be absent, e.g. in a local preview) -------------------
let mainHandler = null;
export function mainButton(text, handler) {
  clearMainButton();
  const mb = tg()?.MainButton;
  if (!mb || !tgAtLeast("6.0")) return;
  let busy = false;                              // a second tap while the action runs is ignored
  mainHandler = async () => {
    if (busy) return;
    busy = true;
    mb.showProgress?.(false);
    mb.disable?.();
    try {
      await handler();
    } finally {
      busy = false;
      mb.hideProgress?.();
      mb.enable?.();
    }
  };
  mb.setText(text);
  mb.onClick(mainHandler);
  mb.show();
}
export function clearMainButton() {
  const mb = tg()?.MainButton;
  if (mb && mainHandler) { mb.offClick(mainHandler); mb.hide(); }
  mainHandler = null;
}
export function backButton(visible, handler) {
  const bb = tg()?.BackButton;
  if (!bb || !tgAtLeast("6.1")) return;
  bb.offClick(handler);
  if (visible) { bb.onClick(handler); bb.show(); } else bb.hide();
}
/** Links open through Telegram when it is there (external browser), else in a new tab. */
export function openLink(href) {
  if (tg()?.openLink) tg().openLink(href); else window.open(href, "_blank", "noopener,noreferrer");
}

// ---- formulas: the server marks them (webapp/render.py), KaTeX draws them --------------------------
const KATEX = "/static/vendor/arsenal/vendor/js/katex@0.19.0/";
/** `trust` stays off: the formulas come from web pages, so none may link, load a picture or add HTML. */
export const katexOptions = (displayMode) => ({ displayMode, throwOnError: true, strict: "ignore", maxSize: 20 });

let katexLoad = null;                      // loaded once, when a formula is first shown; a failed load is tried again
function loadKatex() {
  const add = (tag, props) => new Promise((resolve, reject) => {
    const el = Object.assign(document.createElement(tag), props);
    el.onload = resolve;
    el.onerror = () => { el.remove(); reject(network("the formulas are shown as LaTeX, their renderer did not load")); };
    document.head.append(el);
  });
  katexLoad ??= Promise.all([add("link", { rel: "stylesheet", href: `${KATEX}katex.woff2.min.css` }),
                             add("script", { src: `${KATEX}katex.min.js` })]).catch((e) => { katexLoad = null; throw e; });
  return katexLoad;
}

/** Draw each `.tex` in `root` (its text is LaTeX; `.tex-d`: a displayed one). One that KaTeX refuses stays
 *  LaTeX. Returns how many there were. */
export async function drawFormulas(root) {
  const found = $$(".tex", root);
  if (!found.length) return 0;
  await loadKatex();
  for (const el of found) {
    const tex = el.textContent;
    try {
      window.katex.render(tex, el, katexOptions(el.classList.contains("tex-d")));
      // the only places where a formula's line may break (app.css: nowrap), so never before a comma after it
      $$(".katex-html > .katex-base + .katex-base", el).forEach((box) => box.before(document.createElement("wbr")));
    } catch (e) {
      el.textContent = tex;                // render() had emptied it
      if (!(e instanceof window.katex.ParseError)) throw e;
      el.classList.add("tex-raw");
    }
  }
  return found.length;
}

// ---- confirm dialog (the kit's .dlg; no window.confirm) -------------------------------------------
export function confirmDialog({ title, body, ok, danger = true }) {
  const d = document.createElement("dialog");
  d.className = `dlg${danger ? " danger" : ""}`;
  d.innerHTML = `<form method="dialog"><div class="dlg-h"><span class="kicker">Confirm</span><h2>${esc(title)}</h2></div>`
    + `<div class="dlg-b"><p>${esc(body)}</p></div><div class="dlg-f"><button class="btn" value="cancel">Keep it</button>`
    + `<button class="btn ${danger ? "btn-danger" : "btn-a"}" value="ok">${esc(ok)}</button></div></form>`;
  document.body.append(d);
  window.UI.init(d);
  return new Promise((resolve) => {
    d.addEventListener("close", () => { resolve(d.returnValue === "ok"); d.remove(); }, { once: true });
    d.showModal();
  });
}

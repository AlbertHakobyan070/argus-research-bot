// The studio's editor: a draft of a look, every part of it with its control, on the whole page while it is made. The
// controls are named after the look's keys ("look.backdrop.kind"), and one listener serves them all.
import { lay, preview, themeTokens, wear } from "../look.js";
import { $, $$, esc } from "../views/common.js";
import { audit, COLOURS, dress, repair } from "./colour.js";
import { fromSeed, surprise } from "./palette.js";

const PAINTS = { accent: ["Accent", "accent"], accent2: ["Second accent", "accent-2"], ground: ["Page", "ground"], panel: ["Panels", "panel"], ink: ["Text", "ink"] };
const HEX = /^#?([0-9a-f]{6})$/i;
const icon = (name) => `<i data-icon="${name}"></i>`;
const read = (look, path) => path.split(".").reduce((at, key) => at[key], look);
const write = (look, path, value) => { const keys = path.split("."); const last = keys.pop(); keys.reduce((at, key) => at[key], look)[last] = value; };

const STAGE = `<div class="st-stage" role="group" aria-label="Preview; its buttons do nothing">
  <div class="st-stage-a"><b class="mini-h">Report ready</b><p>Text, <a href="#/look">a link</a>, <span class="faint">quiet text</span></p>
    <div class="row"><span class="status" data-s="good">Done</span><span class="status" data-s="warning">Running</span><span class="status" data-s="critical">Error</span></div>
    <div class="row"><button class="chip" type="button" aria-pressed="true">Video</button><button class="chip" type="button" aria-pressed="false">Audio</button></div></div>
  <div class="st-stage-b"><div class="tw dense"><table><thead><tr><th>Source</th><th class="n">Quotes</th></tr></thead>
    <tbody><tr><td>First</td><td class="n">12</td></tr><tr><td>Second</td><td class="n">8</td></tr></tbody></table></div><pre><code>/research</code></pre></div>
  <div class="btn-row"><button class="btn btn-a" type="button">Deliver</button><button class="btn" type="button">Extend</button><button class="btn btn-danger" type="button">Cancel</button><button class="btn" type="button" disabled>Wait</button></div></div>`;

export function editor(el, bar, { all, worn, use, save }) {
  const theme = Object.fromEntries(all.themes.map((t) => [t.id, t]));
  let draft = null;                        // the look being made
  let changed = false;                     // it differs from what the bot keeps
  let open = false;                        // the tab is open
  let frame = 0;

  // ---- the controls ------------------------------------------------------------------------------------------------
  const part = (id, label, body) => `<details class="acc" name="st-part" data-part="${id}"><summary><span class="acc-t">${label}</span><small class="meta"></small></summary><div class="acc-b">${body}</div></details>`;
  const row = (label, body, note = "", tag = "div") => `<${tag} class="st-row"><span class="set-l"><b>${label}</b>${note && `<small>${note}</small>`}</span>${body}</${tag}>`;
  const seg = (path, label) => `<div class="seg seg-s" role="radiogroup" aria-label="${label}">${Object.entries(all.parts[path])
    .map(([value, text]) => `<label><input type="radio" name="look.${path}" value="${value}"><span>${esc(text)}</span></label>`).join("")}</div>`;
  const tiles = (path, label, sample) => `<div class="st-tiles" role="radiogroup" aria-label="${label}">${Object.entries(all.parts[path])
    .map(([value, text]) => `<label class="st-tile"><input type="radio" name="look.${path}" value="${value}">${sample(value)}<span>${esc(text)}</span></label>`).join("")}</div>`;
  const slider = (path, label, unit, step) => `<div class="st-slider"><label for="look.${path}">${label}</label><output for="look.${path}" data-unit="${unit}"></output>
    <input type="range" id="look.${path}" name="look.${path}" min="${all.ranges[path][0]}" max="${all.ranges[path][1]}" step="${step}"></div>`;
  const colour = (key, label, own) => `<div class="st-colour" data-colour="${key}"><input type="color" aria-label="${label}"><span>${label}</span>
    <input class="input mono" type="text" maxlength="7" spellcheck="false" autocapitalize="characters" autocomplete="off" aria-label="${label}, six digits like #1A2B3C">
    ${own ? `<button class="ib" type="button" data-back="${key}" aria-label="${label}: back to the theme's">${icon("rotate-ccw")}</button>` : ""}</div>`;
  const names = (mode, noetrix) => all.themes.filter((t) => t.mode === mode && !t.note === noetrix).map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("");

  el.innerHTML = `<div class="st-desk"><div class="st-side">${STAGE}</div><div class="st-parts">
    <div class="btn-row st-start"><button class="btn" type="button" data-surprise>${icon("sparkles")}Surprise me</button><span class="hint" id="st-from"></span></div>
    ${part("colours", "Colours", `
      ${row("Theme", `<select class="input" name="look.theme" aria-label="Theme"><optgroup label="Light">${names("light", false)}</optgroup><optgroup label="Dark">${names("dark", false)}</optgroup>
        <optgroup label="Noetrix, light">${names("light", true)}</optgroup><optgroup label="Noetrix, dark">${names("dark", true)}</optgroup></select>`)}
      <div class="st-colours">${Object.entries(PAINTS).map(([key, [label]]) => colour(`colors.${key}`, label, true)).join("")}</div>
      <ul class="st-reads" aria-label="How it reads"></ul><button class="btn btn-a" type="button" data-repair hidden>${icon("eye")}Make it readable</button>
      ${row("From one colour", `<div class="st-seed"><input type="color" id="st-seed" aria-label="The colour to start from"><button class="btn" type="button" data-seed="light">${icon("sun")}Light page</button>
        <button class="btn" type="button" data-seed="dark">${icon("moon")}Dark page</button></div>`, "Pick one, and the rest is worked out so that it reads.")}`)}
    ${part("background", "Background", `${tiles("backdrop.kind", "Background", (kind) => `<span class="st-s" data-kind="${kind}"></span>`)}
      <div data-for="backdrop">${slider("backdrop.strength", "Strength", "%", 5)}<p class="hint">The full strength is the most that leaves every text readable.</p>
        <div data-for="speed">${row("Movement", seg("backdrop.speed", "Movement"), "It rests when nobody looks, and never moves when your device asks for less motion.")}</div>
        ${row("Its colours", `<div class="seg seg-s" role="radiogroup" aria-label="Its colours"><label><input type="radio" name="st-own" value=""><span>From the theme</span></label><label><input type="radio" name="st-own" value="1"><span>My own</span></label></div>`)}
        <div class="st-colours" data-for="own">${[1, 2, 3].map((n) => colour(`backdrop.colors.${n - 1}`, `Colour ${n}`)).join("")}</div></div>`)}
    ${part("buttons", "Buttons", tiles("buttons", "Buttons", (kind) => `<span class="st-s" data-look data-buttons="${kind}"><span class="btn btn-a">Send</span><span class="btn">Edit</span></span>`))}
    ${part("panels", "Panels", tiles("surface", "Panels", (kind) => `<span class="st-s st-s-panel" data-look data-surface="${kind}"><span class="mini-c"><span class="status" data-s="good"></span><i></i></span></span>`))}
    ${part("shape", "Shape and type", `${slider("radius", "Corners", " px", 1)}${slider("text", "Text size", "%", 5)}${row("Rows", seg("density", "Rows"))}
      <span class="set-l"><b>Headings</b></span>${tiles("heading", "Headings", (kind) => `<span class="st-s" data-look data-heading="${kind}"><b class="mini-h">Aa</b></span>`)}
      ${row("Page titles", seg("title", "Page titles"))}${row("Controls", seg("style", "Controls"), "Cozy has softer tabs and switches.")}`)}
    ${part("motion", "Motion and touch", `${row("Motion", seg("motion", "Motion"), "How pages arrive, how buttons answer, and whether anything moves by itself.")}
      ${row("Haptic feedback", '<input type="checkbox" role="switch" class="switch" name="look.haptics" aria-label="Haptic feedback">', "A light tap in the hand, inside Telegram on a phone.", "label")}`)}
  </div></div>`;
  bar.innerHTML = `<b role="status">Not saved</b><button class="btn" type="button" data-discard>Discard</button><button class="btn" type="button" data-use>Use</button><button class="btn btn-a" type="button" data-save>Save…</button>`;

  // ---- the draft on the page ---------------------------------------------------------------------------------------
  const label = (path) => all.parts[path][read(draft, path)];
  /** The samples of the backgrounds, in the draft's colours: when their part opens, and when something in it has changed. */
  const kinds = () => {
    if ($("[data-part=background]", el).open) $$("[data-kind]", el).forEach((s) => {
      const look = { ...draft, backdrop: { ...draft.backdrop, kind: s.dataset.kind, speed: "still" } };
      wear(s, look, 0.4);
      lay(s, look);
    });
  };
  const paint = () => {
    const t = dress(draft, themeTokens(draft.theme));
    const { kind, colors, speed } = draft.backdrop;
    $$("[name^='look.']", el).forEach((c) => {
      const value = read(draft, c.name.slice(5));
      if (c.type === "radio") c.checked = c.value === value;
      else if (c.type === "checkbox") c.checked = value;
      else c.value = value;
    });
    $$("output", el).forEach((o) => { o.textContent = `${read(draft, o.htmlFor.value.slice(5))}${o.dataset.unit}`; });
    $$("[name=st-own]", el).forEach((c) => { c.checked = Boolean(c.value) === colors.length > 0; });
    $$("[data-colour]", el).forEach((box) => {
      const [part_, key] = [box.dataset.colour.split(".")[0], box.dataset.colour.split(".").at(-1)];
      const own = part_ === "colors" ? draft.colors[key] : colors[key];
      const shown = own || (part_ === "colors" ? t[PAINTS[key][1]] : t[`bd-${Number(key) + 1}`]);
      const [pick, typed] = $$("input", box);
      pick.value = shown.toLowerCase();
      if (typed !== document.activeElement) { typed.value = shown; typed.removeAttribute("aria-invalid"); }
      const back = $("button", box);
      if (back) back.disabled = !own;
      else box.hidden = Number(key) >= COLOURS[kind];
    });
    for (const [id, shown] of [["backdrop", kind !== "none"], ["speed", kind !== "grain"], ["own", colors.length > 0]]) $(`[data-for=${id}]`, el).hidden = !shown;
    const reads = audit(draft, themeTokens(draft.theme));
    $(".st-reads", el).innerHTML = reads.map(([what, ratio, least]) => {
      const fine = ratio >= least;
      return `<li data-ok="${fine}">${window.UI.icon(fine ? "check" : "triangle-alert")}<span>${what}</span><b class="mono">${ratio.toFixed(1)}</b><small>${fine ? "reads well" : `too weak, needs ${least}`}</small></li>`;
    }).join("");
    $("[data-repair]", el).hidden = reads.every(([, ratio, least]) => ratio >= least);
    const says = { colours: `${theme[draft.theme].name}${Object.keys(draft.colors).length ? ", changed" : ""}`,
      background: `${label("backdrop.kind")}${["none", "grain"].includes(kind) ? "" : `, ${all.parts["backdrop.speed"][speed].toLowerCase()}`}`,
      buttons: label("buttons"), panels: label("surface"), shape: `${draft.radius} px, ${label("heading").toLowerCase()}`, motion: label("motion") };
    for (const [id, text] of Object.entries(says)) $(`[data-part=${id}] summary small`, el).textContent = text;
    $("#st-from", el).textContent = draft.name ? `You are changing ${draft.name}.` : "";
    lay($(".st-stage", el), draft);
    bar.hidden = !changed;
  };
  const show = () => {                     // once a frame, however fast a slider goes
    frame ||= requestAnimationFrame(() => { frame = 0; if (draft) { preview(draft); paint(); } });
  };
  const change = (next) => { draft = next; changed = true; show(); };
  /** The colours of the background as they show: the user's own, and the theme's where there is none. */
  const backs = () => {
    const t = dress(draft, themeTokens(draft.theme));
    return [1, 2, 3].slice(0, COLOURS[draft.backdrop.kind]).map((n) => draft.backdrop.colors[n - 1] || t[`bd-${n}`]);
  };
  const set = (path, value) => { const next = structuredClone(draft); write(next, path, value); change(next); };
  const recolour = (path, value) => {
    const [where, key] = [path.split(".")[0], path.split(".").at(-1)];
    const next = structuredClone(draft);
    if (where === "backdrop") next.backdrop.colors = backs().map((was, i) => (i === Number(key) ? value : was));
    else if (value) next.colors[key] = value;
    else delete next.colors[key];
    change(next);
  };

  el.addEventListener("input", (e) => {
    const box = e.target.closest("[data-colour]");
    if (box && e.target.type === "color") recolour(box.dataset.colour, e.target.value.toUpperCase());
    else if (e.target.type === "range") set(e.target.name.slice(5), Number(e.target.value));
  });
  el.addEventListener("change", (e) => {
    const { name, type, value } = e.target;
    const box = e.target.closest("[data-colour]");
    if (box && type === "text") {
      const hex = value.trim().match(HEX);
      if (hex) recolour(box.dataset.colour, `#${hex[1].toUpperCase()}`);
      else { e.target.setAttribute("aria-invalid", "true"); return; }
    } else if (name === "look.theme") change({ ...structuredClone(draft), theme: value, colors: {} });
    else if (name === "st-own") set("backdrop.colors", value ? backs() : []);
    else if (type === "checkbox") set("haptics", e.target.checked);
    else if (type === "radio") set(name.slice(5), value);
    kinds();
  });
  el.addEventListener("click", (e) => {
    const hit = e.target.closest("button,a");
    if (!hit) return;
    if (hit.closest(".st-stage")) { e.preventDefault(); return; }
    const { back, seed } = hit.dataset;
    if (back) recolour(back, null);
    else if (seed) change({ ...structuredClone(draft), ...fromSeed($("#st-seed", el).value.toUpperCase(), seed === "dark") });
    else if ("repair" in hit.dataset) change(repair(draft, themeTokens(draft.theme)));
    else if ("surprise" in hit.dataset) {              // what a person needs to read and to feel well stays as it is
      const { text, density, motion, haptics, style } = draft;
      change({ ...surprise(all.plain), text, density, motion, haptics, style });
    }
    kinds();
  });
  $("[data-part=background]", el).addEventListener("toggle", kinds);

  $(".st-side", el).style.setProperty("--st-top", `${$(".topbar").offsetHeight}px`);

  const start = (look, unsaved = false) => {
    draft = structuredClone(look);
    changed = unsaved;
    $("#st-seed", el).value = dress(draft, themeTokens(draft.theme)).accent.toLowerCase();
    preview(draft);
    paint();
    kinds();
  };
  /** Give the draft up: what the console wears shows again. Returns it when it held changes. */
  const drop = () => {
    const held = changed ? draft : null;
    if (draft) {
      draft = null;
      changed = false;
      bar.hidden = true;
      preview(null);
    }
    return held;
  };
  /** What the console wears is another look now: start from that one, unless there are changes to lose. */
  const follow = () => { if (open && !changed) start(worn()); };
  bar.addEventListener("click", (e) => {
    const { dataset } = e.target.closest("button") ?? { dataset: {} };
    if ("discard" in dataset) { drop(); follow(); }
    else if ("use" in dataset) use(draft);
    else if ("save" in dataset) save(draft);
  });
  return {
    start, drop, follow, changed: () => changed, unsaved: () => draft,
    show(on) {
      open = on;
      if (on && !draft) start(worn());
      else if (!on && !changed) drop();
    },
  };
}

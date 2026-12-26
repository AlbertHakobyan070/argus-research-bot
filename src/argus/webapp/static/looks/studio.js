// The studio on #/look: the gallery of looks, the editor (editor.js) and the user's own looks. A look goes on at once
// (change.js) and the bot is told after (PUT /api/appearance); a toast takes it back. Looks are plain data
// (webapp/looks.py): what a person typed is escaped, and no colour or name ever becomes CSS or markup.
import { api, get, saveAppearance } from "../api.js";
import { applyLook, darkNow, DEFAULT, lay, wear } from "../look.js";
import { $, $$, act, confirmDialog, esc, showProblem, tg } from "../views/common.js";
import { change } from "./change.js";
import { editor } from "./editor.js";

const MODES = { telegram: "Follow Telegram", light: "Always light", dark: "Always dark" };
const SIDES = { all: "All", light: "Light", dark: "Dark" };
const CLASHES = { both: "Keep both", replace: "Replace mine", skip: "Leave it out" };
const STATES = { new: "new", taken: "you have another look of this name", same: "you have it already" };
const MAX_FILE = 256 * 1024;               // more than any export: such a file is not worth reading in
const icon = (name) => `<i data-icon="${name}"></i>`;
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const looksApi = (method, body, at = "") => api(`/api/looks${at}`, { method, body });
const named = (name) => `?name=${encodeURIComponent(name)}`;

/** A segmented control of radio buttons: `options` is {value: label}. */
const seg = (name, label, options, picked) => `<div class="seg seg-s" role="radiogroup" aria-label="${esc(label)}">${Object.entries(options)
  .map(([value, text]) => `<label><input type="radio" name="${name}" value="${value}"${value === picked ? " checked" : ""}><span>${esc(text)}</span></label>`).join("")}</div>`;

/** A card that puts a look on: a page in miniature, which `dress` gives the look's own tokens. */
const card = (look, note, data) => `<button class="st-card" type="button" ${data}><span class="mini" data-still>
    <span class="mini-top" aria-hidden="true"><b>Argus</b><i></i></span><b class="mini-h">${esc(look.name)}</b>
    <span class="mini-p" aria-hidden="true"><i></i><i></i></span>
    <span class="mini-c" aria-hidden="true"><span class="status" data-s="good"></span><i></i></span>
    <span class="mini-r" aria-hidden="true"><span class="btn btn-a">Send</span><span class="btn">Edit</span></span></span>
  <span class="st-note">${esc(note)}</span><span class="st-on" hidden></span></button>`;
const dress = (el, looks) => $$(".mini", el).forEach((m, i) => { wear(m, looks[i], 0.5); lay(m, looks[i]); });

let line = Promise.resolve();              // what is on its way to the bot, also from an earlier visit to this page

export async function render(root) {
  await line.catch(() => {});              // what the bot keeps is asked for after that; a failure was told where it was
  const [me, all] = await Promise.all([get.me(), api("/api/looks")]);
  let { appearance: a } = me;
  let { mine } = all;
  const theme = Object.fromEntries(all.themes.map((t) => [t.id, t]));
  const ready = Object.fromEntries(all.ready.map((r) => [r.id, r]));
  const side = (look) => theme[look.theme].mode;
  const now = () => (darkNow() ? "dark" : "light");
  const isOn = (look) => same(look, a.looks?.[side(look)]);
  const called = (look) => (!look.name ? "a look without a name" : [...all.ready.map((r) => r.look), ...mine].some((l) => same(l, look)) ? look.name : `${look.name}, not saved`);

  root.innerHTML = `<div class="page-head"><div><span class="kicker">Settings</span><h1>Look</h1>
      <p>Kept on the bot, so every device looks the same.</p></div></div>
    <section class="sec studio" aria-live="off">
      <div class="sec-notice" hidden></div>
      <div class="set-panel st-now">${seg("mode", "Light or dark", MODES)}<p id="st-worn"></p><button class="btn" type="button" id="st-reset">Reset</button></div>
      <div class="tabs" data-ui="tabs"><div class="tablist" aria-label="Look"><button>Looks</button><button>Adjust</button><button>Mine</button></div>
        <div class="tabpanel" id="st-looks"></div><div class="tabpanel" id="st-adjust"></div><div class="tabpanel" id="st-mine"></div></div>
      <div class="st-bar" id="st-bar" hidden></div>
    </section>`;
  const studio = $(".studio", root);
  const notice = $(".sec-notice", studio);
  const gallery = $("#st-looks", root);
  const own = $("#st-mine", root);

  // ---- a tap counts at once; the bot is told of one after the other ------------------------------------------------
  let answered = a;                                    // what the bot keeps, by its last answer
  let turns = 0;
  let told = null;
  let dropped = null;                                  // a look still being made that gave way to one the bot then refused
  let gone = false;                                    // the page was left; an answer may still be on its way
  const tell = (title, text, undo) => {
    if (gone) return;
    told?.close();
    told = window.UI.toast(text, { title, kind: "cost", timeout: 7000, action: undo && { label: "Undo", run: undo } });
  };
  const show = (next) => {
    a = next;
    applyLook(a, edit.unsaved());
    if (gone) return;
    paint();
    edit.follow();
  };
  /** Save `body` (PUT /api/appearance). One with a `title` puts something else on the page: a look still being made gives
   *  way to it, and comes back when the bot refuses and with Undo. */
  const put = (body, title, text) => {
    const before = a;
    const draft = title ? edit.drop() : null;
    const back = () => {
      const again = draft ?? dropped;
      dropped = null;
      if (again && !gone && !edit.changed()) edit.start(again, true);
    };
    const turn = ++turns;
    show(change(a, body, ready));
    const send = async () => {
      const r = await act(null, notice, () => saveAppearance(body));
      if (r) answered = r.appearance;
      if (turn !== turns) { if (!r) dropped ??= draft; return; }        // the newer tap decides whether it comes back
      if (!same(a, answered)) show(answered);
      if (!r) back();
      else if (title) tell(title, text, () => put(before).then(back));
      if (!r && gone) window.UI.toast("The bot did not take it. Open Look and try again.", { title: "The look was not saved", kind: "trap" });
    };
    line = line.then(send, send);
    return line;
  };
  /** Put a look on in the place its theme is for. One for the other place pins the console there: a tap must show. */
  const use = (look, given = look) => {
    const at = side(look);
    const pin = at !== now();
    return put({ looks: { [at]: given }, ...(pin && { mode: at }) }, `${look.name || "Your look"} is on`,
      pin ? `It is a ${at} look, so the console stays ${at} now. Follow Telegram, above, switches that back.` : `It is your ${at} look now.`);
  };

  // ---- the gallery ---------------------------------------------------------------------------------------------------
  const swatches = (key, label) => `<div class="set-row stack"><span class="set-l"><b>${label}</b><small id="st-${key}"></small></span>
    <div class="themes" role="radiogroup" aria-label="${label}">${all.themes.filter((t) => t.mode === key).map((t) => `<label class="tsw" data-theme-id="${t.id}">
      <input type="radio" name="${key}" value="${t.id}"><i></i><span>${esc(t.name)}</span></label>`).join("")}</div></div>`;
  const shelves = Object.entries(all.groups).map(([id, label]) => [label, all.ready.filter((r) => r.group === id)]);
  gallery.innerHTML = `${seg("side", "Which looks to show", SIDES, "all")}
    ${shelves.map(([label, held]) => `<section class="st-shelf"><h2>${esc(label)}</h2><div class="st-grid">
      ${held.map((r) => card(r.look, r.note, `data-ready="${r.id}" data-side="${side(r.look)}"`)).join("")}</div></section>`).join("")}
    <details class="acc st-plain"><summary><span class="acc-t">Colours only</span></summary><div class="acc-b">
      <p>The console in its usual shape, in other colours. A theme or a style picked here takes the look in its place off.</p>
      <div class="set-panel"><div class="set-row"><span class="set-l"><b>Style</b><small>Classic is crisp and still; Cozy is rounder and softer, with small animations.</small></span>
        ${seg("style", "Style", all.parts.style)}</div>${swatches("light", "Light theme")}${swatches("dark", "Dark theme")}</div></div></details>`;
  dress(gallery, shelves.flatMap(([, held]) => held.map((r) => r.look)));
  gallery.addEventListener("click", (e) => {
    const id = e.target.closest("[data-ready]")?.dataset.ready;
    if (id) use(ready[id].look, id);
  });

  // ---- the user's own ------------------------------------------------------------------------------------------------
  const dialog = (html) => {
    const d = document.createElement("dialog");
    d.className = "dlg";
    d.innerHTML = `<form method="dialog">${html}</form>`;
    studio.append(d);                                  // it goes with the page
    window.UI.init(d);
    d.addEventListener("close", () => d.remove(), { once: true });
    $("[data-close]", d).addEventListener("click", () => d.close());
    d.showModal();
    return d;
  };
  const holder = (name) => mine.find((l) => l.name.toLowerCase() === name.trim().replace(/\s+/g, " ").toLowerCase());
  const keep = async (change) => { ({ mine } = await change); paintMine(); return mine; };

  /** Ask for a name; `run(name)` does the work, and what the bot refuses shows in the dialog. A name in use is replaced,
   *  or, when a look is to be called something else (`was`), refused. */
  const askName = ({ title, name, ok, was, run }) => {
    const d = dialog(`<div class="dlg-h"><h2>${esc(title)}</h2></div><div class="dlg-b"><div class="field"><label for="st-name">Name</label>
        <input class="input" id="st-name" maxlength="40" required autocomplete="off" enterkeyhint="done"><p class="hint" role="status"></p></div><div class="sec-notice" hidden></div></div>
      <div class="dlg-f"><button class="btn" type="button" data-close>Cancel</button><button class="btn btn-a" type="submit"></button></div>`);
    const field = $("#st-name", d);
    const button = $("[type=submit]", d);
    const check = () => {
      const taken = holder(field.value);
      const clash = taken && taken.name !== was;
      $(".hint", d).textContent = !clash ? "" : was ? "You have a look of this name already." : "You have a look of this name; this one takes its place.";
      button.textContent = clash && !was ? "Replace" : ok;
      button.disabled = Boolean(clash && was);
    };
    field.value = name;
    field.addEventListener("input", check);
    check();
    field.select();
    $("form", d).addEventListener("submit", async (e) => {
      e.preventDefault();
      if (await act(button, $(".sec-notice", d), () => run(field.value, Boolean(holder(field.value))))) d.close();
    });
  };
  const save = (look) => askName({ title: "Save this look", name: look.name, ok: "Save", run: async (name, replace) => {
    await keep(looksApi("PUT", { look: { ...look, name }, replace }));
    return use(holder(name)).then(() => true);
  } });

  /** The text of some looks, to copy or to send to the chat: inside Telegram a page cannot save a file everywhere. */
  const share = async (looks, title, button) => {
    const r = await act(button, notice, () => looksApi("POST", { looks }, "/export"));
    if (!r) return;
    const area = (id, label, text, rows) => `<div class="field"><label for="${id}">${label}</label>
      <textarea class="input mono" id="${id}" rows="${rows}" readonly spellcheck="false">${esc(text)}</textarea>
      <button class="btn" type="button" data-copy="${id}">${icon("copy")}Copy</button></div>`;
    const d = dialog(`<div class="dlg-h"><h2>${esc(title)}</h2></div><div class="dlg-b st-share"><p class="hint" role="status">Paste it under Mine on any Argus console.</p>
        ${r.code ? area("st-code", "Share code, one line", r.code, 3) : ""}${area("st-text", "As text", r.text, r.code ? 3 : 7)}<div class="sec-notice" hidden></div></div>
      <div class="dlg-f"><button class="btn" type="button" data-send>${icon("message-square")}Send to my chat</button><button class="btn btn-a" type="button" data-close>Done</button></div>`);
    const says = $(".hint", d);
    $$("[data-copy]", d).forEach((b) => b.addEventListener("click", async () => {
      const text = $(`#${b.dataset.copy}`, d);
      try {
        await navigator.clipboard.writeText(text.value);
        says.textContent = "Copied.";
      } catch {                                        // no clipboard for a page here: the text is selected instead
        text.focus();
        text.setSelectionRange(0, text.value.length);
        says.textContent = "This app does not let a page copy. The text is selected: copy it by hand.";
      }
    }));
    $("[data-send]", d).addEventListener("click", async (e) => {
      const sent = await act(e.currentTarget, $(".sec-notice", d), () => looksApi("POST", { looks }, "/send"));
      if (sent) says.textContent = `Sent to your chat as ${sent.sent}.`;
    });
  };

  const double = async (look) => {
    let n = 2;
    while (holder(`${look.name.slice(0, 36)} ${n}`)) n += 1;
    const name = `${look.name.slice(0, 36)} ${n}`;
    if (await act(null, notice, () => keep(looksApi("PUT", { look: { ...look, name } })))) tell("Duplicated", `The copy is called “${name}”.`);
  };
  const rename = (look) => askName({ title: `Rename “${look.name}”`, name: look.name, ok: "Rename", was: look.name, run: async (name) => {
    const on = isOn(look);
    await keep(looksApi("PATCH", { name }, named(look.name)));
    if (on) put({ looks: { [side(look)]: holder(name) } });
    return true;
  } });
  const drop = async (look) => {
    const body = `It is gone from every device.${isOn(look) ? " The console wears it until you pick another." : ""}`;
    if (!await confirmDialog({ title: `Delete “${look.name}”?`, body, ok: "Delete" })) return;
    if (await act(null, notice, () => keep(looksApi("DELETE", undefined, named(look.name))))) tell("Deleted", `“${look.name}” is gone.`);
  };
  const more = (look) => {
    const item = (id, name, label, cls = "") => `<button class="btn btn-ghost${cls}" type="submit" value="${id}">${icon(name)}${label}</button>`;
    const d = dialog(`<div class="dlg-h"><h2>${esc(look.name)}</h2></div><div class="dlg-b st-menu">${item("adjust", "sliders-horizontal", "Adjust")}${item("rename", "pencil", "Rename")}
        ${item("double", "plus", "Duplicate")}${item("share", "share-2", "Copy or send")}${item("drop", "trash-2", "Delete", " st-drop")}</div>
      <div class="dlg-f"><button class="btn" type="button" data-close>Close</button></div>`);
    d.addEventListener("close", () => {
      const what = d.returnValue;
      if (what === "adjust") {
        const draft = edit.drop();
        edit.start(look);
        $$("[role=tab]", studio)[1].click();
        if (draft) tell(`You are changing “${look.name}”`, "Your unsaved changes were put aside.", () => edit.start(draft, true));
      } else if (what === "share") share([look], look.name);
      else ({ rename, double, drop })[what]?.(look);
    }, { once: true });
  };

  own.innerHTML = `<div id="st-kept" tabindex="-1"></div>
    <div class="set-panel"><div class="set-row stack"><span class="set-l"><b>Bring looks in</b><small>Paste a share code or an exported text. You see what it holds before anything is added.</small></span>
      <textarea class="input mono" id="st-in" rows="4" aria-label="Share code or exported text" spellcheck="false" autocapitalize="off" autocomplete="off"></textarea>
      <div class="btn-row"><button class="btn" type="button" id="st-read">Look inside</button>
        <label class="btn st-file">${icon("upload")}Choose a file<input type="file" accept=".json,.txt,application/json,text/plain"></label></div>
      <div id="st-found" aria-live="polite"></div></div></div>`;
  const kept = $("#st-kept", own);
  const paintMine = () => {
    const held = kept.contains(document.activeElement);
    kept.innerHTML = mine.length ? `<div class="st-grid">${mine.map((look, i) => `<div class="st-own">${card(look, "", `data-mine="${i}"`)}
        <button class="ib" type="button" data-more="${i}" aria-label="More for ${esc(look.name)}">${icon("more-horizontal")}</button></div>`).join("")}</div>
      <div class="btn-row"><button class="btn" type="button" data-all>${icon("copy")}Copy or send all</button><span class="meta">${mine.length} of ${all.max}</span></div>`
      : '<p class="hint">Nothing kept yet. Change a look under Adjust and save it, or bring one in below.</p>';
    window.UI.init(kept);
    dress(kept, mine);
    paint();
    if (held) kept.focus();                            // what had the focus went with the old list
  };

  const text = $("#st-in", own);
  const found = $("#st-found", own);
  const refused = (lines) => {
    found.innerHTML = `<aside class="callout" data-kind="trap"><h4>Import<i>Nothing was added</i></h4><ul>${lines.map((l) => `<li>${esc(l)}</li>`).join("")}</ul></aside>`;
  };
  const looks = (n) => `${n} ${n === 1 ? "look" : "looks"}`;
  let seen = "";                                       // the text of what is listed: that is what "Add" adds
  const bring = async (clash, add) => {
    const given = add ? seen : text.value;
    let r;
    try {
      r = await looksApi("POST", { text: given, clash, add }, "/import");
    } catch (e) {
      if (e.code === "bad_request") refused(e.message.split("\n")); else showProblem(notice, e);
      return;
    }
    const count = r.found.filter((f) => f.as !== null).length;
    if (add) {
      ({ mine } = r);
      text.value = "";
      found.innerHTML = "";
      paintMine();
      kept.focus();
      tell(`${looks(count)} added`, "In the list above.");
      return;
    }
    const held = found.contains(document.activeElement);
    seen = given;
    found.innerHTML = `<div class="st-grid">${r.found.map((f) => `<div>${card(f.look, "", "disabled")}
        <p class="hint"><b>${esc(f.look.name)}</b>: ${STATES[f.state]}${f.as === null ? ", left out" : f.as !== f.look.name ? `, added as “${esc(f.as)}”` : ""}</p></div>`).join("")}</div>
      ${r.found.some((f) => f.state === "taken") ? seg("clash", "Looks whose name you have already", CLASHES, clash) : ""}
      ${r.problem ? `<p class="err">${esc(r.problem)}</p>` : ""}
      <div class="btn-row"><button class="btn btn-a" type="button" data-add="${clash}"${count && !r.problem ? "" : " disabled"}>Add ${looks(count)}</button></div>`;
    dress(found, r.found.map((f) => f.look));
    if (held) $("[name=clash]:checked", found)?.focus();
  };
  $("#st-read", own).addEventListener("click", () => bring("both", false));
  text.addEventListener("input", () => { found.innerHTML = ""; });
  $("input[type=file]", own).addEventListener("change", async (e) => {
    const [file] = e.target.files;
    if (!file) return;
    if (file.size > MAX_FILE) { refused([`${file.name} is too big for an export of looks`]); return; }
    try {
      text.value = await file.text();
    } catch {                                          // moved since, or still in the cloud
      refused([`${file.name} could not be read`]);
      return;
    } finally {
      e.target.value = "";                             // the same file can be picked again
    }
    bring("both", false);
  });
  own.addEventListener("click", (e) => {
    const hit = e.target.closest("[data-mine],[data-more],[data-all],[data-add]");
    if (!hit) return;
    if (hit.dataset.mine) use(mine[hit.dataset.mine]);
    else if (hit.dataset.more) more(mine[hit.dataset.more]);
    else if (hit.dataset.add) {
      hit.disabled = true;                             // a second tap would find them all there already
      bring(hit.dataset.add, true).finally(() => { hit.disabled = false; });
    } else share(mine, "All your looks", hit);
  });

  // ---- the state of it all -------------------------------------------------------------------------------------------
  const paint = () => {
    const names = ["light", "dark"].map((at) => (a.looks?.[at] ? called(a.looks[at]) : theme[a[at]].name));
    $("#st-worn", studio).innerHTML = `Light: <b>${esc(names[0])}</b><br>Dark: <b>${esc(names[1])}</b>`;
    $("#st-reset", studio).disabled = same(a, DEFAULT);
    $$("input[name=mode]", studio).forEach((r) => { r.checked = r.value === a.mode; });
    for (const at of ["light", "dark"]) {
      $$(`input[name=${at}]`, gallery).forEach((r) => { r.checked = !a.looks?.[at] && r.value === a[at]; });
      $(`#st-${at}`, gallery).textContent = a.looks?.[at] ? "A look is on in its place." : `${theme[a[at]].name}: ${theme[a[at]].note || "Noetrix"}`;
    }
    $$("input[name=style]", gallery).forEach((r) => { r.checked = !a.looks && r.value === a.style; });
    $$("[data-ready],[data-mine]", studio).forEach((b) => {
      const look = b.dataset.ready ? ready[b.dataset.ready].look : mine[b.dataset.mine];
      const on = isOn(look);
      b.setAttribute("aria-pressed", String(on));
      $(".st-on", b).hidden = !on;
      $(".st-on", b).textContent = `Your ${side(look)} look`;
    });
  };
  studio.addEventListener("change", (e) => {
    const { name, value } = e.target;
    if (name === "side") {
      $$("[data-ready]", gallery).forEach((b) => { b.hidden = value !== "all" && b.dataset.side !== value; });
      $$(".st-shelf", gallery).forEach((shelf) => { shelf.hidden = !$("[data-ready]:not([hidden])", shelf); });
    } else if (name === "clash") bring(value, false);
    else if (name === "mode") put({ mode: value });
    else if (name === "style") put({ style: value }, all.parts.style[value], "The console in its usual shape.");
    else if (name === "light" || name === "dark") {
      // picking a light theme while pinned dark (or the reverse) shows it: the pin follows the pick
      put({ [name]: value, ...(a.mode !== "telegram" && a.mode !== name && { mode: name }) }, theme[value].name, `It is your ${name} theme now.`);
    }
  });
  $("#st-reset", studio).addEventListener("click", () => put(DEFAULT, "Back to the default", "Your own looks are still under Mine."));

  const edit = editor($("#st-adjust", root), $("#st-bar", root), { all, use, save,
    worn: () => a.looks?.[now()] || { ...all.plain, theme: a[now()], style: a.style } });
  studio.addEventListener("tabchange", (e) => edit.show(e.detail.index === 1));
  tg()?.onEvent?.("themeChanged", edit.follow);        // the other look of the pair is on: the editor goes with it
  applyLook(a);
  paintMine();
  return () => {
    gone = true;
    tg()?.offEvent?.("themeChanged", edit.follow);
    edit.drop();
    told?.close();
  };
}

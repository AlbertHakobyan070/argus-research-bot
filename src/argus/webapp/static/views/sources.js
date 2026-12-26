// The sources of a run that waits at an approval step: a tick for each, links and notes of the reader's own, and what
// became of them (webapp/sources_api.py). Ticks are saved a moment after the last tap, and before the run goes on.
import { ApiError, post, sources as api } from "../api.js";
import { $, act, esc, showProblem, toast } from "./common.js";

const PAUSE_MS = 800;            // after the last tap: each save also brings the chat's plan card up to date
const POLL_MS = 2500;            // while something is being checked
const FIRST = 10;                // rows shown before "Show the other …"
const NOTE = /\.(md|markdown|txt)$/i;      // what the server reads as a note (additions.note)
const ROOM = 4_000_000;          // bytes of files in one request: the server takes 8 MB, and a note of a million characters

const STATES = { checking: ["mech", "Being checked"], ok: ["cost", "Checked"], warned: ["why", "Used with care"],
                 unchecked: ["", "Not checked"], refused: ["trap", "Not used"], failed: ["trap", "Not read"], gone: ["trap", "Gone"] };
const MOVES = { use: "Use anyway", retry: "Try again", read: "Read it", remove: "Remove" };

// ---- what is shown -------------------------------------------------------------------------------
/** What the reader added and the next pass reads. */
const mine = (view) => view.added.filter((x) => !["refused", "failed", "gone"].includes(x.state));

const cited = (x) => (!x.n ? "" : !x.cited ? "not cited" : x.cited === 1 ? "cited once" : `cited ${x.cited} times`);
const facts = (x) => [x.domain, cited(x), x.relevance == null ? "" : `relevance ${x.relevance}/5`].filter(Boolean).join(" · ");
/** Only a web address becomes a link: titles and addresses come from the search. */
const opens = (x) => (/^https?:\/\//i.test(x.url || "")
  ? `<a class="src-open" href="${esc(x.url)}" data-ext aria-label="Open ${esc(x.title)}"><i data-icon="external-link"></i></a>` : "");

function noneHtml(view) {
  if (mine(view).length) return '<p class="meta">Only what you added is read.</p>';
  const [title, text] = view.gate === "plan" ? ["Live search found no sources", "Approving would read nothing. Add your own below, edit the plan, or cancel it."]
    : ["No source could be read", "Add your own below."];
  return `<aside class="callout" data-kind="trap"><h4>trap<i>${title}</i></h4><p>${text}</p></aside>`;
}

/** What the search found or the research read, each with its tick; `all`: the rows after the first ones, too. */
export function listHtml(view, all) {
  if (!view.sources.length) return noneHtml(view);
  const rows = all ? view.sources : view.sources.slice(0, FIRST);
  const more = view.sources.length - rows.length;
  return `<ul class="src-list">${rows.map((x) => `<li class="src"><label class="src-l"><input type="checkbox" value="${esc(x.id)}"${x.on ? " checked" : ""}>
      <span class="src-t"><span class="src-title">${x.n ? `<b class="mono">[${esc(x.n)}]</b> ` : ""}${esc(x.title)}${x.own ? ' <span class="tag">yours</span>' : ""}</span>
      <small>${esc(facts(x))}</small>${x.about ? `<small class="src-about">${esc(x.about)}</small>` : ""}</span></label>${opens(x)}</li>`).join("")}</ul>`
    + (more ? `<div class="btn-row"><button class="btn btn-s" type="button" data-all>Show the other ${more}</button></div>` : "");
}

/** What the reader added and, at the report step, what was left out before the research; each with what can be done. */
export function ownHtml(view) {
  const items = [...view.added, ...view.unread];
  if (!items.length) return "";
  return `<h4 class="src-h">${view.gate === "plan" ? "Added by you" : "Not read yet"}</h4><ul class="src-list">${items.map((x) => {
    const [kind, label] = STATES[x.state] || ["", "Left out before the research"];
    return `<li class="src"><div class="src-t"><span class="src-title">${esc(x.title)}</span><small>${esc(x.domain || "Your note")}</small>
      <p class="src-why"><span class="tag"${kind ? ` data-kind="${kind}"` : ""}>${label}</span> ${esc(x.why || "")}</p>
      <div class="btn-row">${x.moves.map((m) => `<button class="btn btn-s" type="button" data-move="${esc(m)}" data-id="${esc(x.id)}" aria-label="${esc(`${MOVES[m]}: ${x.title}`)}">${esc(MOVES[m])}</button>`).join("")}</div></div>${opens(x)}</li>`;
  }).join("")}</ul>`;
}

/** At the report step: what applying the choice does, or why it cannot be done. */
export function applyHtml(does) {
  if (!does) return "";
  if (does.problem) {
    return `<aside class="callout" data-kind="trap"><h4>trap<i>This choice cannot be applied</i></h4><p>${esc(does.problem)}</p></aside>`;
  }
  return `<p class="hint">${esc(does.text)}</p>${does.action ? `<div class="btn-row"><button class="btn btn-a" type="button" data-apply>
      <i data-icon="refresh-cw"></i>Apply to the report</button></div>` : ""}`;
}

const ADD = `<form class="src-add" novalidate><div class="field"><label for="src-text">Add your own</label>
      <textarea class="input" id="src-text" name="text" rows="3" placeholder="Links, one or many, or a text of your own"></textarea>
      <p class="hint">Each one is checked, and you see what was found. A note of yours is read in full.</p></div>
    <div class="field"><label for="src-files">Or files (.md, .txt)</label><input class="input" id="src-files" name="files" type="file" multiple></div>
    <div class="btn-row"><button class="btn" type="submit"><i data-icon="plus"></i>Add</button></div>
    <p class="src-said" data-src="said" role="status"></p></form>`;

// ---- the reader's files --------------------------------------------------------------------------
/** The text of a file as the chat reads it (additions.py): UTF-16 by its mark, else UTF-8. Throws a TypeError if it is neither. */
function decode(bytes) {
  const mark = bytes[0] * 256 + bytes[1];
  return new TextDecoder(mark === 0xfffe ? "utf-16le" : mark === 0xfeff ? "utf-16be" : "utf-8", { fatal: true }).decode(bytes);
}

/** Files as `items` for the API, and `why` the others are not sent. Another kind goes by its name alone: the server says
 *  what to do instead. */
export async function notesOf(files) {
  let room = ROOM;
  const read = async (file) => {
    if (!NOTE.test(file.name)) return { item: { name: file.name, text: "" } };
    if (file.size > room) return { why: "it is too much at once. A note may have at most 1 MB: add it on its own, or only the part that matters." };
    room -= file.size;
    try {
      return { item: { name: file.name, text: decode(new Uint8Array(await file.arrayBuffer())) } };
    } catch (e) {
      return { why: e instanceof TypeError ? "its text is not in UTF-8; save it as UTF-8 and add it again."
        : `this device could not open it (${e.message}); choose it again, or paste its text.` };
    }
  };
  const got = await Promise.all(files.map(read));
  return { items: got.filter((g) => g.item).map((g) => g.item),
           why: got.flatMap((g, i) => (g.why ? [`${files[i].name}: ${g.why}`] : [])) };
}

// ---- saving the ticks ----------------------------------------------------------------------------
/** Saves with `send` (it gives false when it failed and said why): a moment after the last `tap`, or at once with `flush`.
 *  One request at a time; a tap during one is saved by the next. `flush` gives true when nothing is left to save. `turn`
 *  goes on when a save begins and when it ends: a list asked for at another turn may hold the ticks from before it. */
export function saver(send, pause = PAUSE_MS) {
  let timer = null;
  let waiting = false;
  let going = null;
  let turn = 0;
  const run = async () => {
    while (waiting) {
      waiting = false;
      turn += 1;
      const saved = await send();
      turn += 1;
      if (!saved) { waiting = true; return false; }
    }
    return true;
  };
  const flush = () => {
    clearTimeout(timer);
    going ??= run().finally(() => { going = null; });
    return going;
  };
  return { flush, get waiting() { return waiting; }, get turn() { return turn; },
           tap() { waiting = true; clearTimeout(timer); timer = setTimeout(flush, pause); } };
}

// ---- the block on the page -----------------------------------------------------------------------
const at = (src, name) => $(`[data-src="${name}"]`, src.slot);
const here = (s, src) => s.src === src && src.slot.isConnected;

/** Show the sources of the run `s` in `slot`; `again` re-reads the run, when it goes on. */
export async function showSources(s, slot, again) {
  leaveSources(s);
  const src = s.src = { slot, again, view: null, all: false, poll: null, html: {} };
  src.ticks = saver(() => save(s, src));
  src.hidden = () => { if (document.hidden) src.ticks.flush(); };        // a Mini App may not come back
  document.addEventListener("visibilitychange", src.hidden);
  const plan = s.data.run.awaiting === "plan";
  const inner = `<p class="hint">${plan ? "What has no tick is not read."
    : "Untick what the report should not rest on, or add what is missing. Then apply it."}</p>
    <div class="btn-row" data-src="tools" hidden><button class="btn btn-s" type="button" data-tick="all">Tick all</button>
      <button class="btn btn-s" type="button" data-tick="none">Untick all</button><span class="meta" data-src="saved" role="status"></span></div>
    <div data-src="list"><span class="skel w80"></span><span class="skel w60"></span></div>
    <div data-src="own" tabindex="-1"></div><div data-src="apply"></div><div data-src="notice" hidden></div>${ADD}`;
  const count = '<span class="meta" data-src="count"></span>';
  slot.innerHTML = plan ? `<h3>Sources ${count}</h3>${inner}`
    : `<details class="acc"><summary><span class="acc-t">Sources ${count}</span></summary><div class="acc-b">${inner}</div></details>`;
  wire(s, src);
  await load(s, src);
}

/** Save the ticks that are not saved yet. False: that failed, and the page says why. */
export const flushSources = (s) => (s.src ? s.src.ticks.flush() : Promise.resolve(true));

/** The block goes away: its last ticks are saved, and nothing is asked any more. */
export function leaveSources(s) {
  const { src } = s;
  if (!src) return;
  s.src = null;
  clearTimeout(src.poll);
  document.removeEventListener("visibilitychange", src.hidden);
  src.ticks.flush();
}

function put(src, name, html) {
  if (src.html[name] === html) return;                 // a poll changes nothing: the reader's place and focus stay
  src.html[name] = html;
  const el = at(src, name);
  el.innerHTML = html;
  window.UI.init(el);
}

function paint(src) {
  const { view } = src;
  const own = mine(view).length;
  at(src, "count").textContent = `${view.sources.filter((x) => x.on).length} of ${view.sources.length} ticked${own ? ` · ${own} of yours` : ""}`;
  at(src, "tools").hidden = view.sources.length < 2;
  put(src, "list", listHtml(view, src.all));
  put(src, "own", ownHtml(view));
  put(src, "apply", applyHtml(view.apply));
}

/** The server's list becomes the page's; only a tick that is not saved yet stays as it was tapped. */
function take(s, src, view) {
  if (!here(s, src)) return;
  if (!view) { src.again(); return; }                   // the run went on meanwhile
  if (src.ticks.waiting) {
    const on = new Map(src.view.sources.map((x) => [x.id, x.on]));
    view.sources.forEach((x) => { x.on = on.get(x.id) ?? x.on; });
  }
  src.view = view;
  paint(src);
  clearTimeout(src.poll);
  if (view.added.some((x) => x.state === "checking")) poll(s, src);
}

function poll(s, src) {
  clearTimeout(src.poll);
  src.poll = setTimeout(() => load(s, src), POLL_MS);
}

async function load(s, src) {
  if (!here(s, src)) return;
  const { turn } = src.ticks;
  try {
    const view = await api.list(s.id);
    if (turn === src.ticks.turn) take(s, src, view); else poll(s, src);
  } catch (e) {
    if (!here(s, src)) return;
    if (e.code !== "refused") { showProblem(at(src, "notice"), e); return; }
    leaveSources(s);
    src.slot.innerHTML = `<p class="meta">${esc(e.message)}</p>`;
    src.again();
  }
}

async function save(s, src) {
  const said = at(src, "saved");
  said.textContent = "Saving…";
  try {
    const r = await api.choose(s.id, src.view.sources.filter((x) => !x.on).map((x) => x.id));
    said.textContent = "Saved";
    take(s, src, r.sources);
    return true;
  } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    said.textContent = "Not saved";
    if (!here(s, src)) { toast(e.message, "trap", "Sources not saved"); return false; }
    $("details", src.slot)?.setAttribute("open", "");
    showProblem(at(src, "notice"), e);
    if (e.code === "refused") await load(s, src);       // the list or the run is another one now
    return false;
  }
}

/** Tick or untick the sources `ids`. */
function tick(src, on, ids) {
  src.view.sources.forEach((x) => { if (ids.has(x.id)) x.on = on; });
  if (ids.size === 1) src.html.list = listHtml(src.view, src.all);      // a tapped box shows it already
  paint(src);
  src.ticks.tap();
}

function wire(s, src) {
  const { slot } = src;
  const step = (button, fn) => act(button, at(src, "notice"), async () => ((await src.ticks.flush()) ? fn() : null));
  slot.addEventListener("change", (e) => {
    if (e.target.matches('.src-l input[type="checkbox"]')) tick(src, e.target.checked, new Set([e.target.value]));
  });
  slot.addEventListener("click", async (e) => {
    const button = e.target.closest("button");
    if (!button || !src.view) return;
    const { tick: which, move, id } = button.dataset;
    if (which) tick(src, which === "all", new Set(src.view.sources.map((x) => x.id)));
    else if ("all" in button.dataset) { src.all = true; paint(src); }
    else if (move) {
      const r = await step(button, () => api.act(s.id, id, move));
      if (r) { take(s, src, r.sources); if (here(s, src)) at(src, "own").focus({ preventScroll: true }); }
    } else if ("apply" in button.dataset) {
      const r = await step(button, () => post.report(s.id, { action: "apply" }));
      if (r) { toast(r.message || "The report follows your choice of sources now.", "cost", "Sources"); src.again(); }
    }
  });
  const form = $("form", slot);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const said = at(src, "said");
    const text = form.elements.namedItem("text");
    const { items, why } = await notesOf(Array.from(form.elements.namedItem("files").files));
    if (text.value.trim()) items.unshift({ text: text.value });
    text.setAttribute("aria-invalid", String(!items.length && !why.length));
    if (!items.length && !why.length) { text.focus(); return; }
    said.textContent = "Adding…";
    const r = items.length ? await step($('button[type="submit"]', form), () => api.add(s.id, items)) : null;
    said.textContent = [...(r ? [r.message] : []), ...(why.length ? ["Not sent:"] : []), ...why.map((w) => `• ${w}`)].join("\n");
    if (r) { form.reset(); take(s, src, r.sources); }
  });
}

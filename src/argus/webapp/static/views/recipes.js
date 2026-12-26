// #/recipes: what Argus can make of a question. The report templates, lengths, depths, finished reports and settings,
// searched together; #/recipes/<name>: one template with a sample, its parts and the settings behind it;
// #/recipes/depth/<name>: a depth beside the others. All of it is said by webapp/recipes.py.
import { ApiError, get } from "../api.js";
import { $, $$, depthOptions, esc, LENGTHS, radios, showProblem, usd, WEBS, when } from "./common.js";
import { keyHtml, newRunLink, settingsHtml, valueText, wireSettings } from "./config.js";

const enc = encodeURIComponent;
const GROUPS = { formats: "Templates", lengths: "Lengths", depths: "Depths", reports: "Your reports", settings: "Settings" };
const KINDS = { table: ["table-2", "Table"], sides: ["columns-3", "Pros and cons"], scorecard: ["list-checks", "Scorecard"],
                diagram: ["workflow", "Diagram"] };
const FIELDS = ["recency", "compose.format", "compose.criteria", "compose.sections"];   // settings with a field of their own in the form
const NEWEST = 5;                          // of the user's reports, until they are asked for
const cap = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const webText = (web) => (web === "free" ? "free web" : "Exa");
const kind = (f) => KINDS[f.block] || (f.format === "auto" ? ["sparkles", "Argus decides"] : ["file-text", "Prose"]);
const reportFacts = (r) => `${r.label} · ${LENGTHS[r.length] || r.length} · ${r.depth} · ${webText(r.web)} · ${when(r.updated_at)}`;
const reportLink = (r) => `#/run/${enc(r.run_id)}?show=config`;
const sameAtAll = (s) => new Set(s.values.map((v) => JSON.stringify(v))).size === 1;

// ---- the list ------------------------------------------------------------------------------------

/** Everything the list holds: `seen` is what an entry shows, `inside` what a report of it holds beside that. */
export function entries(c) {
  return [
    ...c.formats.map((f) => ({ group: "formats", href: `#/recipes/${enc(f.name)}`, item: f, seen: [f.label, f.shows, kind(f)[1]],
      inside: [...f.parts.map((p) => `Section “${p.title}”${p.about ? `: ${p.about}` : ""}`), ...f.analysis.map((a) => `Analysis: ${a}`)] })),
    ...c.lengths.map((x) => ({ group: "lengths", href: `#/recipes/auto?length=${x.name}`, item: x, seen: [x.label, x.about], inside: [] })),
    ...c.depths.map((x) => ({ group: "depths", href: `#/recipes/depth/${x.name}`, item: x, seen: [x.name, x.about], inside: [] })),
    ...c.reports.map((r) => ({ group: "reports", href: reportLink(r), item: r, seen: [r.topic, reportFacts(r)], inside: [] })),
    ...c.settings.map((s) => ({ group: "settings", href: "", item: s, seen: [s.key, s.about], inside: [] })),
  ];
}

/** The entries that hold every word of `query`; `because`: where the words stand that an entry does not show. */
export function found(all, query) {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const has = (text, w) => text.toLowerCase().includes(w);
  return all.flatMap((e) => {
    const shown = e.seen.join(" ");
    const hidden = words.filter((w) => !has(shown, w));
    if (!hidden.every((w) => e.inside.some((t) => has(t, w)))) return [];
    const one = hidden.length && e.inside.find((t) => hidden.every((w) => has(t, w)));
    return [{ ...e, because: one ? [one] : [...new Set(hidden.map((w) => e.inside.find((t) => has(t, w))))] }];
  });
}

const line = (href, title, facts) => `<li><a class="run-row" href="${esc(href)}"><span class="run-t">${esc(title)}</span>
    <span class="run-m rc-about">${esc(facts)}</span></a></li>`;
const SHOWN = {
  formats: ({ item: f, href, because }) => {
    const [icon, name] = kind(f);
    return `<a class="card rc-card" href="${esc(href)}"><span class="rc-kind"><i data-icon="${icon}"></i>${name}${f.own ? '<span class="chip">yours</span>' : ""}</span>
      <h3>${esc(f.label)}</h3><p>${esc(cap(f.shows.replace(/^prose: /, "")))}</p>${because.length ? `<small class="rc-why">${because.map(esc).join("<br>")}</small>` : ""}</a>`;
  },
  lengths: ({ item: x, href }) => line(href, x.label, x.about),
  depths: ({ item: x, href }) => line(href, cap(x.name), x.about),
  reports: ({ item: r, href }) => line(href, r.topic, reportFacts(r)),
  settings: ({ item: s }) => {
    const link = FIELDS.includes(s.key) ? "#/new" : `#/new?${new URLSearchParams({ overrides: `${s.key}=${JSON.stringify(s.values[1])}` })}`;
    return `<div class="cfg-row"><dt>${keyHtml(s.key)}</dt>
      <dd class="cfg-v">${esc((sameAtAll(s) ? s.values.slice(0, 1) : s.values).map(valueText).join(" · "))}${sameAtAll(s) ? "" : " <small>quick · standard · deep · exhaustive</small>"}</dd>
      <dd class="cfg-a">${esc(s.about)} <a href="${esc(link)}">Set it for a new run</a></dd></div>`;
  },
};
const BOX = { formats: ["div", "rc-grid"], settings: ["dl", "cfg"] };

/** What was found, in groups; `show`: only this one. The settings come when they are asked for, or with a word. */
export function listHtml(hits, show, query) {
  const said = query.trim();
  const groups = Object.entries(GROUPS).filter(([g]) => (show ? g === show : said || g !== "settings"))
    .map(([g, title]) => [g, title, hits.filter((e) => e.group === g)]).filter(([, , all]) => all.length);
  if (!groups.length) {
    const none = said ? `Nothing ${show ? `in ${GROUPS[show]} ` : ""}fits “${esc(said)}”.` : "No report yet: a finished one is listed here with its settings.";
    return `<p class="rc-none">${none}</p><div class="btn-row"><button class="btn" type="button" data-clear>Show everything</button></div>`;
  }
  return groups.map(([g, title, all]) => {
    const some = g === "reports" && !show && !said ? all.slice(0, NEWEST) : all;
    const [tag, cls] = BOX[g] || ["ul", "runlist"];
    return `<section class="rc-group"><h2>${title} <span class="faint">${all.length}</span></h2><${tag} class="${cls}">${some.map(SHOWN[g]).join("")}</${tag}>
      ${some.length < all.length ? `<div class="btn-row"><button class="btn btn-s" type="button" data-show="${g}">Show the other ${all.length - some.length}</button></div>` : ""}</section>`;
  }).join("");
}

async function listPage(el, ctx) {
  ctx.crumbs([["", "Recipes"]]);
  const all = entries(await get.recipes());
  if (!el.isConnected) return;                                 // left meanwhile: the address is the newer page's
  let show = Object.hasOwn(GROUPS, ctx.query.get("show") ?? "") ? ctx.query.get("show") : "";
  el.innerHTML = `<div class="page-head"><div><span class="kicker">Recipes</span><h1>What a report can look like</h1>
      <p>Templates, lengths and depths, each with what comes out and the settings behind it. Your finished reports are here too, with the settings they were made with.</p></div></div>
    <section class="sec"><form class="rc-find" role="search">
        <input class="input" type="search" name="q" value="${esc(ctx.query.get("q"))}" placeholder="Search recipes and settings" aria-label="Search the recipes">
        <div class="chips" role="group" aria-label="Show only">${[["", "All"], ...Object.entries(GROUPS)].map(([g, title]) => `<button class="chip" type="button" data-show="${g}">${title}</button>`).join("")}</div>
      </form><div id="rc-list"></div></section>`;
  const input = $("input", el), out = $("#rc-list", el);
  const paint = () => {
    out.innerHTML = listHtml(found(all, input.value), show, input.value);
    $$(".rc-find [data-show]", el).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.show === show)));
    const kept = String(new URLSearchParams(Object.entries({ q: input.value.trim(), show }).filter(([, v]) => v)));
    history.replaceState(null, "", `#/recipes${kept && `?${kept}`}`);                  // so that Back from a recipe finds the search again
    window.UI.init(out);
  };
  input.addEventListener("input", paint);
  $("form", el).addEventListener("submit", (e) => { e.preventDefault(); input.blur(); });
  el.addEventListener("click", (e) => {
    const b = e.target.closest("[data-show], [data-clear]");
    if (!b) return;
    if ("clear" in b.dataset) input.value = "";
    show = b.dataset.show ?? "";
    paint();
  });
  paint();
}

// ---- one template --------------------------------------------------------------------------------

/** The parts of a report in their order, the sample where the report has its table, scorecard or diagram. */
export function partsHtml(r) {
  const sample = `<figure class="rc-sample"><figcaption><span class="sample">Sample</span> Invented, to show the shape. In a report each entry names its source.</figcaption>
      <div class="report">${r.sample}</div></figure>`;
  return `<ol class="rc-parts">${r.parts.map((p) => `<li><b>${esc(p.title)}</b><p>${esc(p.about)}</p>${r.sample && p.title === "At a glance" ? sample : ""}
      ${p.inside ? `<ul>${p.inside.map((i) => `<li><b>${esc(i.title)}:</b> <span>${esc(i.about)}</span></li>`).join("")}</ul>` : ""}</li>`).join("")}</ol>`;
}

/** How far a run of this configuration goes, and what Exa costs at most. */
export function factsText(r) {
  const at = Object.fromEntries(r.settings.map((s) => [s.key, s.value]));
  const waves = at["research.waves"];
  return [waves === 1 ? "One round of searching" : `Up to ${waves} rounds of searching`, `up to ${at["research.total_fetch_cap"]} pages`,
    r.web === "free" ? "no Exa" : r.exa_usd === null ? "Exa: no price set" : `Exa: ${usd(r.exa_usd)} at most`].join(" · ");
}

const head = (kicker, title, about = "") => `<div class="sec-head"><span class="kicker">${kicker}</span><h2>${title}</h2>${about ? `<p>${about}</p>` : ""}</div>`;

async function recipePage(el, name, ctx) {
  const c = await get.recipes();
  const f = c.formats.find((x) => x.name === name);
  if (!f) throw new ApiError(404, "not_found", `There is no template called “${name}”. It may have been one of your own that is deleted now.`);
  ctx.crumbs([["#/recipes", "Recipes"], ["", f.label]]);
  const asked = (key, known, other) => (known.includes(ctx.query.get(key)) ? ctx.query.get(key) : other);
  const state = { length: asked("length", Object.keys(LENGTHS), "short"), depth: asked("depth", c.depths.map((d) => d.name), ""),
                  web: asked("web", ["exa", "free"], "exa") };
  const reports = c.reports.filter((r) => r.name === f.name);
  el.innerHTML = `<div class="page-head"><div><span class="kicker">${f.own ? "Your template" : "Template"}</span><h1>${esc(f.label)}</h1><p>${esc(cap(f.shows))}.${
      f.own ? ` Change or delete it in <a href="#/new?format=${enc(f.name)}">New research</a>.` : ""}</p></div></div>
    <div id="notice" hidden></div>
    <section class="sec set-sec"><div class="set-intro"><h2>Choose</h2><p>What comes out, and the settings behind it, follow your choice.</p></div>
      <form class="set-panel" id="rc-form">
        <div class="set-row"><span class="set-l"><b>Length</b><small>How long the report is.</small></span>${radios("length", "Length", Object.entries(LENGTHS), state.length)}</div>
        <div class="set-row"><label class="set-l" for="rc-depth"><b>Depth</b><small>How much it searches and reads.</small></label>
          <select class="input" id="rc-depth" name="depth">${depthOptions(c.depths.map((d) => d.name), state.depth)}</select></div>
        <div class="set-row"><span class="set-l"><b>Web</b><small>Exa, or free search without it.</small></span>${radios("web", "Web", WEBS, state.web)}</div>
        <div class="set-panel-f"><span class="hint" id="rc-facts" role="status"></span><a class="btn btn-a" id="rc-use" href="#/new"><i data-icon="play"></i>Use it</a></div>
      </form></section>
    <div id="rc-out"></div>
    ${reports.length ? `<section class="sec">${head("Your reports", "Made with it")}<ul class="runlist">${reports.map((r) => line(reportLink(r), r.topic, reportFacts(r))).join("")}</ul></section>` : ""}`;
  const form = $("#rc-form", el), out = $("#rc-out", el), notice = $("#notice", el);
  let asks = 0;
  const load = async () => {
    const ask = ++asks;
    $("#rc-use", form).href = newRunLink({ format: name, ...state });
    let r, problem;
    try {
      r = await get.recipe({ format: name, ...state });
    } catch (e) { problem = e; }
    if (ask !== asks) return;                                  // a newer choice was made meanwhile
    if (problem) { showProblem(notice, problem); return; }
    notice.hidden = true;
    const open = Boolean($(".cfg-all", out)?.open);
    $("#rc-facts", form).textContent = factsText(r);
    out.innerHTML = `<section class="sec">${head("What comes out", "The report, part by part")}${partsHtml(r)}</section>
      <section class="sec">${head("Configuration", "The settings behind it")}${settingsHtml(r.settings)}</section>
      <section class="sec rc-copy">${head("Elsewhere", "The same run from the chat or a program")}
        <h3 class="cfg-h">In the chat</h3><p class="hint">Write your question after it. ${esc(r.command_lacks)}</p><pre data-copy><code>${esc(r.command)} </code></pre>
        <h3 class="cfg-h">For a program</h3><p class="hint">The body of <code>POST /api/runs</code>.</p><pre data-copy><code>${esc(JSON.stringify({ topic: "your question", ...r.use }, null, 2))}</code></pre></section>`;
    $(".cfg-all", out).open = open;
    wireSettings(out);
    window.UI.init(out);
  };
  form.addEventListener("change", () => {
    Object.assign(state, { length: form.elements.namedItem("length").value, depth: form.depth.value, web: form.elements.namedItem("web").value });
    history.replaceState(null, "", `#/recipes/${enc(name)}?${new URLSearchParams(Object.entries(state).filter(([, v]) => v))}`);
    load();
  });
  form.addEventListener("submit", (e) => e.preventDefault());
  await load();
}

// ---- one depth -----------------------------------------------------------------------------------

/** The settings that are not the same at every depth, the depths side by side. */
export function depthsHtml(c, name) {
  const cells = (tag, values) => values.map((v, k) => `<${tag}${tag === "th" ? ' scope="col"' : ""}${c.depths[k].name === name ? ' class="on" aria-current="true"' : ""}>${esc(v)}</${tag}>`).join("");
  return `<table class="rc-depths"><thead><tr>${cells("th", c.depths.map((d) => d.name))}</tr></thead>${c.settings.filter((s) => !sameAtAll(s)).map((s) => `<tbody>
      <tr><th colspan="${c.depths.length}" scope="rowgroup">${keyHtml(s.key)} <span>${esc(s.about)}</span></th></tr>
      <tr>${cells("td", s.values.map(valueText))}</tr></tbody>`).join("")}</table>`;
}

async function depthPage(el, name, ctx) {
  const c = await get.recipes();
  const d = c.depths.find((x) => x.name === name);
  if (!d) throw new ApiError(404, "not_found", `There is no depth called “${name}”.`);
  ctx.crumbs([["#/recipes", "Recipes"], ["", cap(name)]]);
  el.innerHTML = `<div class="page-head"><div><span class="kicker">Depth</span><h1>${esc(cap(name))}</h1><p>${esc(d.about)}
      ${d.lengths.length ? `Auto takes it for ${esc(d.lengths.join(" and "))}.` : "Auto never takes it: choose it yourself."}</p></div>
      <div class="btn-row"><a class="btn btn-a" href="#/new?depth=${enc(name)}"><i data-icon="play"></i>Use it</a></div></div>
    <section class="sec">${head("Side by side", "What a depth changes", "All other settings are the same at every depth.")}
      <nav class="chips rc-switch" aria-label="Depths">${c.depths.map((x) => `<a class="chip" href="#/recipes/depth/${x.name}"${x.name === name ? ' aria-current="page"' : ""}>${cap(x.name)}</a>`).join("")}</nav>
      ${depthsHtml(c, name)}</section>`;
}

export async function render(el, [depth, name], ctx) {
  if (depth) await depthPage(el, depth, ctx);
  else if (name) await recipePage(el, name, ctx);
  else await listPage(el, ctx);
}

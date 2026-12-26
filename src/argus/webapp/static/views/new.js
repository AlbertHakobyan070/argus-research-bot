// #/new — start a research run (POST /api/runs): topic, length, report format (and keeping one of your own),
// web mode (Exa or free), depth, recency, engines profile, dotted RunConfig overrides, and the Exa upper-bound
// estimate for those settings. It starts with the user's own defaults, or with what the address says after "?".
import { ApiError, get, ownFormats, post } from "../api.js";
import { $, act, confirmDialog, depthOptions, esc, exaEstimate, formatChoice, formatOptions, LENGTHS, mainButton, radios, RECENCY, recencyOptions,
  toast, usd, WEBS } from "./common.js";

/** "research.waves=2" lines → {"research.waves": 2}; a value is JSON when it parses, else a string. */
export function parseOverrides(text) {
  const out = {};
  for (const [i, raw] of text.split("\n").entries()) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const eq = line.indexOf("=");
    if (eq < 1) throw new Error(`line ${i + 1}: expected dotted.key=value, got “${line}”`);
    const value = line.slice(eq + 1).trim();
    let parsed;
    try { parsed = JSON.parse(value); } catch { parsed = value; }
    out[line.slice(0, eq).trim()] = parsed;
  }
  return out;
}

/** What the form starts with: what the link says (config.js `newRunLink`), else the user's own defaults. `unknown`: what
 *  the link says and nothing here knows. */
export function prefill(query, { presets, formats, defaults }) {
  const known = { length: Object.keys(LENGTHS), depth: ["auto", ...Object.keys(presets)], web: WEBS.map(([v]) => v),
                  recency: ["auto", ...Object.keys(RECENCY)], format: formats.map((f) => f.name) };
  const said = { ...defaults }, unknown = [];
  for (const [key, value] of query) {
    const fits = ["topic", "criteria", "sections", "overrides"].includes(key) || (Object.hasOwn(known, key) && known[key].includes(value));
    if (fits) said[key] = value; else unknown.push(`${key} “${value}”`);
  }
  const own = formats.find((f) => f.name === said.format);
  const orAuto = (v) => (v === "auto" ? "" : v ?? "");
  return { topic: said.topic ?? "", length: said.length, depth: orAuto(said.depth), web: said.web, recency: orAuto(said.recency), format: own.name,
           criteria: said.criteria ?? own.criteria.join(", "), sections: said.sections ?? own.sections.join("\n"),
           overrides: said.overrides ?? "", unknown };
}

/** What the API takes for the format a form says (its name, its criteria and sections as typed). */
export const typed = (formats, { format, criteria, sections }) => formatChoice(formats.find((f) => f.name === format), criteria, sections);

export async function render(el, _params, ctx) {
  ctx.crumbs([["", "New research"]]);
  const [presets, engines] = await Promise.all([get.presets(), get.engines().catch((e) => {
    if (e instanceof ApiError && e.code === "engine_config") return { problem: e.message };
    throw e;
  })]);
  const profiles = engines.config ? Object.keys(engines.config.profiles) : [];
  const said = prefill(ctx.query, presets);
  const freeChain = (engines.fetch?.chains?.free || []).filter((r) => r !== "exa_text").join(" → ");
  el.innerHTML = `<div class="page-head"><div><span class="kicker">New research</span><h1>Start a research run</h1>
      <p>The bot drafts a plan from live search first; nothing is fetched until you approve it. Progress shows here and in the chat.</p></div></div>
    <div id="notice" hidden></div>
    <section class="sec set-sec" id="new-run">
      <div class="set-intro"><h2>The question</h2><p>Ask it the way you would in the chat with <code>/research</code>. Length and depth can still change at the plan gate.</p>
        <p>What each choice gives: <a href="#/recipes">Recipes</a>. What the form starts with: <a href="#/settings">Settings</a>.</p></div>
      <form class="set-panel" id="new-form" novalidate>
        <div class="fields">
          <div class="field"><label for="topic">Topic</label>
            <textarea class="input" id="topic" name="topic" required placeholder="What should Argus research?">${esc(said.topic)}</textarea>
            <p class="err" id="topic-err" hidden>Write the topic first.</p></div>
        </div>
        <div class="set-row"><span class="set-l"><b>Length</b><small>How long the report is.</small></span>
          ${radios("length", "Length", Object.entries(LENGTHS), said.length)}</div>
        <div class="set-row"><label class="set-l" for="format"><b>Format</b><small id="format-shows"></small></label>
          <select class="input" id="format" name="format">${formatOptions(presets.formats, said.format)}</select></div>
        <details class="acc" id="format-own"><summary><span class="acc-t">Criteria, sections, formats of your own</span></summary>
          <div class="acc-b fields">
            <div class="field"><label for="criteria">Criteria <span class="faint">(for a table or a scorecard)</span></label>
              <input class="input" id="criteria" name="criteria" autocomplete="off" placeholder="price, battery life, support">
              <p class="hint">Separated by commas. The report compares or judges by exactly these.</p></div>
            <div class="field"><label for="sections">Sections</label>
              <textarea class="input" id="sections" name="sections" placeholder="What it is&#10;Risks"></textarea>
              <p class="hint">One title per line, in this order. A TL;DR has none.</p></div>
            <div class="field"><label for="format-name">Keep it as</label>
              <div class="btn-row"><input class="input" id="format-name" autocomplete="off" placeholder="laptop-check">
                <button class="btn" type="button" id="format-keep">Keep</button>
                <button class="btn btn-danger" type="button" id="format-drop" hidden>Delete…</button></div>
              <p class="hint">Then it is in this list, on the plan card's button and at <code>/research /format</code>.</p></div>
          </div></details>
        <div class="set-row"><span class="set-l"><b>Web</b><small>Exa, or free: DuckDuckGo, GitHub and arXiv, with pages read by ${freeChain ? esc(freeChain) : "the free fetchers"}. No Exa spend.</small></span>
          ${radios("web", "Web", WEBS, said.web)}</div>
        <div class="set-row"><label class="set-l" for="depth"><b>Depth</b><small>How much it searches and fetches.</small></label>
          <select class="input" id="depth" name="depth">${depthOptions(Object.keys(presets.presets), said.depth)}</select></div>
        <div class="set-row"><label class="set-l" for="recency"><b>Recency</b><small>Limit sources to a recent window.</small></label>
          <select class="input" id="recency" name="recency">${recencyOptions(said.recency)}</select></div>
        <div class="set-row"><label class="set-l" for="profile"><b>Engines profile</b><small>${engines.problem ? `<span class="err">${esc(engines.problem)}</span>` : "Which models run each role."}</small></label>
          <select class="input" id="profile" name="profile"${profiles.length ? "" : " disabled"}>${profiles.map((n) => `<option${n === engines.active_profile ? " selected" : ""}>${esc(n)}</option>`).join("")}</select></div>
        <div class="fields">
          <div class="field"><label for="overrides">Overrides <span class="faint">(optional)</span></label>
            <textarea class="input mono" id="overrides" name="overrides" placeholder="research.waves=2&#10;search.exa.max_searches=8">${esc(said.overrides)}</textarea>
            <p class="hint">One <code>dotted.key=value</code> per line on the run configuration (research, search, fetch, compose, panel, recency).</p>
            <p class="err" id="overrides-err" hidden></p></div>
        </div>
        <div class="set-panel-f"><span class="hint" id="estimate"></span><button class="btn btn-a" type="submit"><i data-icon="play"></i>Start research</button></div>
      </form>
    </section>`;
  const form = $("#new-form", el);
  const notice = $("#notice", el);
  const read = () => {
    const length = form.elements.namedItem("length").value;
    const depth = form.depth.value || presets.default_depth[length];
    let overrides = {};
    const err = $("#overrides-err", form);
    try {
      overrides = parseOverrides(form.overrides.value);
      err.hidden = true;
      form.overrides.removeAttribute("aria-invalid");
    } catch (e) {
      err.textContent = e.message;
      err.hidden = false;
      form.overrides.setAttribute("aria-invalid", "true");
      overrides = null;
    }
    return { length, depth, overrides };
  };
  const estimate = () => {
    const { length, depth, overrides } = read();
    if (form.elements.namedItem("web").value === "free") {
      $("#estimate", form).textContent = "Exa: off — free web mode";
      return;
    }
    const est = exaEstimate(presets, depth, overrides || {}, presets.exa_prices);
    $("#estimate", form).textContent = est === null ? "Exa estimate: n/a (no Exa prices configured)"
      : `Exa estimate ≈ ${usd(est)} upper bound (${LENGTHS[length]}, ${depth}${presets.exa_prices.prices_as_of ? `, prices as of ${presets.exa_prices.prices_as_of}` : ""}) — when Exa is enabled`;
  };
  form.addEventListener("input", estimate);
  form.addEventListener("change", estimate);
  estimate();
  const picked = () => presets.formats.find((f) => f.name === form.format.value);
  const typedFormat = () => typed(presets.formats, { format: form.format.value, criteria: form.criteria.value, sections: form.sections.value });
  const showFormat = () => {
    const f = picked();
    $("#format-shows", form).textContent = f.shows;
    form.criteria.disabled = !["table", "scorecard"].includes(f.block);
    form.criteria.value = f.criteria.join(", ");
    form.sections.value = f.sections.join("\n");
    $("#format-name", form).value = f.own ? f.name : "";
    $("#format-drop", form).hidden = !f.own;
  };
  const relist = (formats, name) => {
    presets.formats = formats;
    form.format.innerHTML = formatOptions(formats, name);
    showFormat();
  };
  form.format.addEventListener("change", showFormat);
  showFormat();
  form.criteria.value = said.criteria;
  form.sections.value = said.sections;
  $("#format-own", form).open = typeof typedFormat() !== "string";          // what the link adds to the format is in sight
  if (said.unknown.length) {
    notice.innerHTML = `<aside class="callout problem" data-kind="trap" role="alert"><h4>Link<i>Not all of it fits here</i></h4>
      <p>There is no ${esc(said.unknown.join(", no "))}. Your usual choice stands there; the rest is filled in.</p></aside>`;
    notice.hidden = false;
  }
  $("#format-name", form).addEventListener("keydown", (e) => {      // Enter would submit the form: a run nobody asked for
    if (e.key === "Enter") { e.preventDefault(); $("#format-keep", form).click(); }
  });
  $("#format-keep", form).addEventListener("click", async (e) => {
    const name = $("#format-name", form).value.trim();
    const { format, criteria, sections } = picked();
    const typed = typedFormat();
    const r = await act(e.currentTarget, notice, () => ownFormats.keep(name || " ", typeof typed === "string" ? { format, criteria, sections } : typed));
    if (r) { relist(r.formats, r.name); toast(`It is in the list as “${r.name}”.`, "cost", "Format kept"); }
  });
  $("#format-drop", form).addEventListener("click", async (e) => {
    const button = e.currentTarget;
    const { name } = picked();
    if (!await confirmDialog({ title: `Delete the format “${name}”?`, body: "Runs that used it keep what they were given.", ok: "Delete" })) return;
    const r = await act(button, notice, () => ownFormats.remove(name));
    if (r) relist(r.formats, "auto");
  });
  const submit = $('button[type="submit"]', form);
  const start = async () => {
    const topic = form.topic.value.trim();
    $("#topic-err", form).hidden = Boolean(topic);
    form.topic.setAttribute("aria-invalid", String(!topic));
    const { length, overrides } = read();
    if (!topic) { form.topic.focus(); return; }
    if (overrides === null) { form.overrides.focus(); return; }
    const body = { topic, length };
    if (form.elements.namedItem("web").value === "free") body.web = "free";
    if (typedFormat() !== "auto") body.format = typedFormat();
    if (form.depth.value) body.depth = form.depth.value;
    if (form.recency.value) body.recency = form.recency.value;
    if (profiles.length && form.profile.value !== engines.active_profile) body.engines_profile = form.profile.value;
    if (Object.keys(overrides).length) body.overrides = overrides;
    const r = await act(submit, notice, () => post.start(body));
    if (r) {
      toast(r.message || "The plan is being drafted.", "cost", `Run ${r.run_id} started`);
      location.hash = `#/run/${r.run_id}`;
    }
  };
  form.addEventListener("submit", (e) => { e.preventDefault(); start(); });
  mainButton("Start research", start);
}

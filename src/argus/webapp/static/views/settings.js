// #/settings — what is set once: the look (#/look), what new runs start with (run_defaults.py), the media defaults, the
// machines that fetch links and each site's order (places.py), the ways to the templates and the engines, and the
// backend: the site-dependent packages (updates.py), their versions and an Update button each.
import { get, media, saveDefaults, updates } from "../api.js";
import { $, $$, act, depthOptions, esc, formatOptions, isGuest, LENGTHS, MEDIA_ONLY, radios, recencyOptions, showProblem, toast, WEBS } from "./common.js";
import { settings as mediaSettings } from "./media.js";

const way = (title, about, href) => `<div class="set-row"><span class="set-l"><b>${title}</b><small>${about}</small></span>
    <a class="btn btn-s" href="${href}" aria-label="Open: ${title}">Open</a></div>`;

export async function render(el, _params, ctx) {
  const guest = isGuest();                                   // theirs are the settings of their research
  ctx.crumbs([["", "Settings"]]);
  el.innerHTML = `<div class="page-head"><div><span class="kicker">Settings</span><h1>All that is set once</h1>
      <p>Kept on the bot, so it is the same on every device you open the console from.</p></div></div>
    <section class="sec set-sec"><div class="set-intro"><h2>Look</h2><p>How the console looks and moves.</p></div>
      <div class="set-panel">${way("Themes and style", "Colours, shapes and motion, light and dark.", "#/look")}</div></section>
    ${MEDIA_ONLY ? "" : `<section class="sec set-sec"><div class="set-intro"><h2>New runs</h2>
        <p>What a run starts with when you say nothing else, in the chat and here. A word in the command or a choice in the form wins.</p>
        <div class="sec-notice" id="runs-notice" hidden></div></div>
      <form class="set-panel" id="run-defaults" novalidate><p class="meta">Loading…</p></form></section>`}
    ${guest ? "" : `<div class="sec-notice" id="media-notice" hidden></div><div id="media-set"></div>
    <section class="sec set-sec"><div class="set-intro"><h2>Downloads</h2>
        <p>Which machine fetches a site's links. When the site refuses the first, the next one is asked. Every file ends up in the same library.</p>
        <div class="sec-notice" id="dl-notice" hidden></div></div>
      <div class="set-panel" id="dl"><p class="meta">Asking the machines…</p></div></section>`}
    ${MEDIA_ONLY ? "" : `<section class="sec set-sec"><div class="set-intro"><h2>Templates and engines</h2><p>They have pages of their own.</p></div>
      <div class="set-panel">${way("Report templates", "What each gives. One of your own is kept in New research.", "#/recipes")}
        ${way("Engines", `The models behind each role, their providers and fallbacks,${guest ? "" : " speech to text,"} search and pages.`, "#/engines")}</div></section>`}
    ${MEDIA_ONLY || guest ? "" : `<section class="sec set-sec" data-kicker="Backend">
      <div class="set-intro"><h2>Backend</h2><p>The packages that break when sites change. Update installs the latest release into the bot's own environment.</p>
        <div class="sec-notice" id="upd-notice" hidden></div></div>
      <div class="set-panel" id="upd"><p class="meta">Checking versions…</p></div>
    </section>`}`;
  await Promise.all([...(guest ? [] : [mediaDefaults(el), downloads(el)]), ...(MEDIA_ONLY ? [] : [runDefaults(el)]),
                     ...(MEDIA_ONLY || guest ? [] : [backend(el)])]);
}

/** The defaults for new runs as a form; `p`: what `GET /api/config/presets` says. */
export function defaultsHtml({ presets, formats, defaults, defaults_lost: lost }) {
  const gone = Object.entries(lost).map(([key, value]) => `${key} “${value}”`).join(", ");
  return `${gone ? `<div class="set-row stack"><p class="err">What you had kept is no longer there: ${esc(gone)}. Argus's own choice stands in for it.</p></div>` : ""}
    <div class="set-row"><span class="set-l"><b>Length</b><small>How long the report is.</small></span>${radios("length", "Length", Object.entries(LENGTHS), defaults.length)}</div>
    <div class="set-row"><label class="set-l" for="d-format"><b>Format</b><small>What each gives: <a href="#/recipes">Recipes</a>.</small></label>
      <select class="input" id="d-format" name="format">${formatOptions(formats, defaults.format)}</select></div>
    <div class="set-row"><label class="set-l" for="d-depth"><b>Depth</b><small>How much it searches and reads. Auto follows the length.</small></label>
      <select class="input" id="d-depth" name="depth">${depthOptions(Object.keys(presets), defaults.depth)}</select></div>
    <div class="set-row"><span class="set-l"><b>Web</b><small>Exa, or free search without it.</small></span>${radios("web", "Web", WEBS, defaults.web)}</div>
    <div class="set-row"><label class="set-l" for="d-recency"><b>Recency</b><small>Limit sources to a recent window.</small></label>
      <select class="input" id="d-recency" name="recency">${recencyOptions(defaults.recency)}</select></div>
    <div class="set-panel-f"><button class="btn" type="button" data-do="reset">Reset</button>
      <button class="btn btn-a" type="submit" data-do="save"><i data-icon="check"></i>Save</button></div>`;
}

async function runDefaults(el) {
  const form = $("#run-defaults", el), notice = $("#runs-notice", el);
  const p = await act(null, notice, () => get.presets());
  if (!p) { form.innerHTML = '<p class="meta">What new runs start with could not be read.</p>'; return; }
  const paint = () => { form.innerHTML = defaultsHtml(p); window.UI.init(form); };
  const save = async (name, body, said) => {
    const r = await act($(`[data-do="${name}"]`, form), notice, () => saveDefaults(body));
    if (!r) return;
    Object.assign(p, { defaults: r.defaults, defaults_lost: {} });
    paint();
    $(`[data-do="${name}"]`, form).focus();                  // the button pressed was drawn anew
    toast(said, "cost", "New runs");
  };
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const of = (name) => form.elements.namedItem(name).value;
    save("save", { length: of("length"), depth: of("depth") || null, format: of("format"), web: of("web"), recency: of("recency") || null },
      "They start with this from now on.");
  });
  form.addEventListener("click", (e) => {
    if (e.target.closest('[data-do="reset"]')) save("reset", {}, "They start with Argus's own values again.");
  });
  paint();
}

async function mediaDefaults(el) {
  const root = $("#media-set", el), notice = $("#media-notice", el);
  try {
    await mediaSettings({ root, notice });
    window.UI.init(root);
  } catch (e) { showProblem(notice, e); }
}

/** Who fetches links, in which order; `p`: what `GET /api/media/places` says, `site`: the one to change. */
export function placesHtml(p, site) {
  const tools = new Set(p.sites.flatMap((s) => s.choices).map((c) => c.split("@")[0]));
  const words = (entry) => {
    const [tool, name] = entry.split("@"), place = name === "here" ? "the bot's machine" : name;
    return tools.size > 1 ? `${place} (${tool})` : place;
  };
  const versions = (m) => Object.entries(m.tools).map(([t, v]) => `${esc(t)} <span class="mono">${esc(v || "not installed")}</span>`).join(" · ");
  const machines = p.machines.map((m) => `<div class="set-row"><span class="set-l"><b>${m.name === "here" ? "The bot's machine" : esc(m.name)}
        <span class="status" data-s="${m.ok ? "good" : "critical"}">${m.ok ? "answers" : "does not answer"}</span></b>
      <small>${m.ok ? versions(m) : esc(m.error)}</small></span></div>`).join("");
  const hint = p.machines.length > 1 ? "" : `<div class="set-row stack"><p class="hint">Some sites, YouTube above all, refuse servers.
      A helper on a machine at home fetches those links for the bot, which finds it by <code>ARGUS_HELPERS</code> (see the help).</p></div>`;
  if (!p.sites.some((s) => s.choices.length > 1)) return machines + hint;
  const groups = new Map();
  [...p.sites, { name: "every other link", order: ["yt-dlp@here"] }].forEach((s) => { const who = s.order.map(words).join(", then "); groups.set(who, [...(groups.get(who) || []), s.name]); });
  const now = p.sites.find((s) => s.id === site);
  const option = (value, text, on) => `<option value="${esc(value)}"${on ? " selected" : ""}>${esc(text)}</option>`;
  const step = (_, i) => `<li><select class="input" aria-label="Step ${i + 1}">${i ? option("", "nobody else", !now.order[i]) : ""}${
    now.choices.map((c) => option(c, words(c), c === now.order[i])).join("")}</select></li>`;
  return `${machines}${hint}
    <div class="set-row stack"><span class="set-l"><b>Who is asked, in order</b>${tools.size > 1
    ? "<small>yt-dlp fetches videos and sound, gallery-dl the photos of a post.</small>" : ""}</span>
      <ul class="dl-now">${[...groups].map(([who, names]) => `<li><b>${esc(who)}</b>: ${esc(names.join(", "))}</li>`).join("")}</ul></div>
    <div class="set-row"><label class="set-l" for="dl-site"><b>Change a site</b><small>It counts from the next link on.</small></label>
      <select class="input" id="dl-site">${p.sites.map((s) => option(s.id, s.name, s.id === site)).join("")}</select></div>
    <form class="set-row stack" id="dl-order"><ol class="fallbacks">${now.choices.map(step).join("")}</ol>
      <div class="btn-row"><button class="btn btn-a btn-s" type="submit" data-do="save"><i data-icon="check"></i>Save</button>${
    now.order.join() === now.usual.join() ? "" : '<button class="btn btn-s btn-ghost" type="button" data-do="usual">Usual order</button>'}</div></form>`;
}

/** What the steps of the form say, as an order: without the empty ones, each once. */
export const orderOf = (steps) => [...new Set(steps.filter(Boolean))];

async function downloads(el) {
  const panel = $("#dl", el), notice = $("#dl-notice", el);
  const p = await act(null, notice, () => media.places());
  if (!p) { panel.innerHTML = '<p class="meta">Who fetches links could not be read.</p>'; return; }
  let site = p.sites[0].id;
  const paint = () => { panel.innerHTML = placesHtml(p, site); window.UI.init(panel); };
  const save = async (name, order, said) => {
    const r = await act($(`[data-do="${name}"]`, panel), notice, () => media.savePlaces(site, order));
    if (!r) return;
    p.sites = r.sites;
    paint();
    $('[data-do="save"]', panel).focus();                     // the button pressed was drawn anew
    toast(said, "cost", "Downloads");
  };
  panel.addEventListener("change", (e) => {
    if (e.target.id === "dl-site") { site = e.target.value; paint(); $("#dl-site", panel).focus(); }
  });
  panel.addEventListener("submit", (e) => {
    e.preventDefault();
    save("save", orderOf($$("#dl-order select", panel).map((s) => s.value)), "The next link is asked for in this order.");
  });
  panel.addEventListener("click", (e) => {
    if (e.target.closest('[data-do="usual"]')) save("usual", null, "The usual order counts again.");
  });
  paint();
}

export function componentRow(c) {
  const versions = c.packages.map((p) => `${esc(p.name)} <span class="mono">${esc(p.installed || "not installed")}</span>`).join(" · ");
  const current = !!c.latest && c.packages[0].installed === c.latest;
  const st = c.restart_pending ? '<span class="status" data-s="serious">restart to apply</span>'
    : c.latest_error ? '<span class="status" data-s="critical">latest unknown</span>'
      : current ? '<span class="status" data-s="good">up to date</span>'
        : `<span class="status" data-s="idle">${esc(c.latest)} available</span>`;
  return `<div class="set-row"><span class="set-l"><b>${esc(c.name)} ${st}</b>
      <small>${versions}${c.latest ? ` · latest <span class="mono">${esc(c.latest)}</span>` : ""}</small>
      <small>${esc(c.latest_error ? `PyPI: ${c.latest_error}` : c.note)}</small></span>
    <button class="btn btn-s" type="button" data-update="${esc(c.name)}"${current ? " disabled" : ""}>${current ? "Up to date" : c.packages[0].installed ? "Update" : "Install"}</button></div>`;
}

async function backend(el) {
  const panel = $("#upd", el), notice = $("#upd-notice", el);
  let last = [];
  const paint = (components) => {
    last = components;
    panel.innerHTML = components.map(componentRow).join("");
    $$("[data-update]", panel).forEach((b) => b.addEventListener("click", async () => {
      $$("[data-update]", panel).forEach((x) => { x.disabled = true; });
      b.textContent = "Updating…";
      const r = await act(b, notice, () => updates.run(b.dataset.update));
      if (r) {
        paint(r.components);
        const what = r.changes.filter((ch) => ch.op === "install").map((ch) => `${ch.package} ${ch.version}`).join(", ");
        toast(what ? `Installed ${what}.${r.restart_needed ? " Restart the bot to load it." : ""}` : "Already up to date.",
          "cost", `${r.name} update`);
      } else {
        paint(last);                               // a failed update repaints the state it started from
      }
    }));
  };
  const r = await act(null, notice, () => updates.list());
  if (r) paint(r.components);
  else panel.innerHTML = '<p class="meta">Versions could not be read.</p>';
}

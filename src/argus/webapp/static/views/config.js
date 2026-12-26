// A run's configuration on a page: its settings in words, those that differ from the usual first, and the link that
// fills the New research form with it (webapp/recipes.py says what each setting does).
import { $, $$, esc, LENGTHS } from "./common.js";

const GROUPS = { recency: "Time window", research: "Reading", search: "Searching", fetch: "Opening pages",
                 compose: "Writing", panel: "Checking" };

/** A setting's value in words. */
export function valueText(v) {
  if (v === null || v === undefined) return "not set";
  if (typeof v === "boolean") return v ? "on" : "off";
  if (typeof v === "number") return v.toLocaleString("en-US");
  if (Array.isArray(v)) return v.map(valueText).join(", ") || "none";
  return typeof v === "object" ? JSON.stringify(v) : v || "none";
}

/** A setting's name; a long one breaks at its dots and underscores. */
export const keyHtml = (key) => `<code>${esc(key).replace(/[._]/g, "$&<wbr>")}</code>`;

const row = (s) => `<div class="cfg-row"><dt>${keyHtml(s.key)}</dt>
    <dd class="cfg-v">${esc(valueText(s.value))}${"usual" in s ? ` <small>usually ${esc(valueText(s.usual))}</small>` : ""}</dd>
    ${s.about ? `<dd class="cfg-a">${esc(s.about)}</dd>` : ""}</div>`;
const list = (settings) => `<dl class="cfg">${settings.map(row).join("")}</dl>`;

/** The settings of a configuration: what differs from the usual, then all of them behind a disclosure. */
export function settingsHtml(settings) {
  const changed = settings.filter((s) => "usual" in s);
  const groups = Object.entries(GROUPS).map(([key, title]) => [title, settings.filter((s) => s.group === key)]);
  return `<h3 class="cfg-h">What differs from the usual</h3>
    ${changed.length ? list(changed) : '<p class="hint">Nothing: every setting is as usual for this length.</p>'}
    <details class="acc cfg-all"><summary><span class="acc-t">All ${settings.length} settings</span></summary><div class="acc-b">
      <input class="input" type="search" placeholder="Find a setting" aria-label="Find a setting">
      <p class="hint" data-none hidden>No setting fits.</p>
      ${groups.filter(([, rows]) => rows.length).map(([title, rows]) => `<section><h4>${title}</h4>${list(rows)}</section>`).join("")}
    </div></details>`;
}

/** Let the field above all settings in `root` narrow them down: every word must be found in a setting's line. */
export function wireSettings(root) {
  $(".cfg-all input", root).addEventListener("input", (e) => {
    const words = e.target.value.toLowerCase().split(/\s+/);
    $$(".cfg-all section", root).forEach((sec) => {
      $$(".cfg-row", sec).forEach((r) => { r.hidden = !words.every((w) => r.textContent.toLowerCase().includes(w)); });
      sec.hidden = !$(".cfg-row:not([hidden])", sec);
    });
    $("[data-none]", root).hidden = Boolean($(".cfg-all section:not([hidden])", root));
  });
}

/** What a run was told (`GET /api/runs/{id}/config`), and the way to another like it. */
export const runConfigHtml = (c) => `<p class="meta">${esc([c.label, LENGTHS[c.length] || c.length, c.depth, c.web === "free" ? "free web" : "Exa"].join(" · "))}</p>
  <div class="btn-row"><a class="btn btn-s" href="${esc(newRunLink(c.use))}"><i data-icon="play"></i>Use these settings</a></div>${settingsHtml(c.settings)}`;

/** The New research form filled in like this (`use`: what the API takes beside the topic). The link says everything, so
 *  that the user's own defaults do not slip in. */
export function newRunLink(use) {
  const f = typeof use.format === "object" ? use.format : { format: use.format || "auto" };
  const q = new URLSearchParams({ length: use.length, depth: use.depth || "auto", web: use.web || "exa",
                                  recency: use.recency || "auto", format: f.format });
  if (f.criteria?.length) q.set("criteria", f.criteria.join(", "));
  if (f.sections?.length) q.set("sections", f.sections.join("\n"));
  const lines = Object.entries(use.overrides || {}).map(([key, value]) => `${key}=${JSON.stringify(value)}`);
  if (lines.length) q.set("overrides", lines.join("\n"));
  return `#/new?${q}`;
}

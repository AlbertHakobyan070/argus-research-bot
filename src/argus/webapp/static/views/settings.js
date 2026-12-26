// #/settings — the way to the look (#/look) and the backend: the site-dependent packages (updates.py), their versions
// and an Update button each.
import { updates } from "../api.js";
import { $, $$, act, esc, toast } from "./common.js";

export async function render(el, _params, ctx) {
  ctx.crumbs([["", "Settings"]]);
  el.innerHTML = `<div class="page-head"><div><span class="kicker">Settings</span><h1>Look and backend</h1></div></div>
    <section class="sec set-sec" data-kicker="Look">
      <div class="set-intro"><h2>Look</h2><p>Saved on the bot, so every device you open the console from looks the same.</p></div>
      <div class="set-panel"><div class="set-row"><span class="set-l"><b>Themes and style</b><small>Colours, shapes and motion, light and dark.</small></span>
        <a class="btn btn-s" href="#/look">Open</a></div></div>
    </section>
    <section class="sec set-sec" data-kicker="Backend">
      <div class="set-intro"><h2>Backend</h2><p>The packages that break when sites change. Update installs the latest release into the bot's own environment.</p>
        <div class="sec-notice" id="upd-notice" hidden></div></div>
      <div class="set-panel" id="upd"><p class="meta">Checking versions…</p></div>
    </section>`;
  await backend(el);
}

function componentRow(c) {
  const versions = c.packages.map((p) => `${esc(p.name)} <span class="mono">${esc(p.installed || "not installed")}</span>`).join(" · ");
  const current = c.packages[0].installed === c.latest;
  const st = c.restart_pending ? '<span class="status" data-s="serious">restart to apply</span>'
    : c.latest_error ? '<span class="status" data-s="critical">latest unknown</span>'
      : current ? '<span class="status" data-s="good">up to date</span>'
        : `<span class="status" data-s="idle">${esc(c.latest)} available</span>`;
  return `<div class="set-row"><span class="set-l"><b>${esc(c.name)} ${st}</b>
      <small>${versions}${c.latest ? ` · latest <span class="mono">${esc(c.latest)}</span>` : ""}</small>
      <small>${esc(c.latest_error ? `PyPI: ${c.latest_error}` : c.note)}</small></span>
    <button class="btn btn-s" type="button" data-update="${esc(c.name)}"${current ? " disabled" : ""}>${current ? "Up to date" : "Update"}</button></div>`;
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

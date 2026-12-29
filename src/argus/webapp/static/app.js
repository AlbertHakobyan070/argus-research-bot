// The console's hash router: #/runs, #/run/<id>, #/new, #/recipes, #/engines… Each view module exports
// render(el, params, ctx) and may return a cleanup function (polling, Telegram buttons). What stands behind a "?" in
// the address is ctx.query.
import { ApiError, get } from "./api.js";
import { takeLaunchParams } from "./auth.js";
import { $, $$, backButton, clearMainButton, esc, MEDIA_ONLY, problemHtml, tg } from "./views/common.js";
import * as engines from "./views/engines.js";
import * as look from "./views/look.js";
import * as media from "./views/media.js";
import * as mediaItem from "./views/media_item.js";
import * as newRun from "./views/new.js";
import * as recipes from "./views/recipes.js";
import * as run from "./views/run.js";
import * as runs from "./views/runs.js";
import * as settings from "./views/settings.js";
import { applyLook } from "./look.js";
import { initSwipe } from "./swipe.js";

const ROUTES = [
  [/^\/runs$/, runs, "runs"],
  [/^\/run\/([A-Za-z0-9_-]+)$/, run, "runs"],
  [/^\/new$/, newRun, "new"],
  [/^\/recipes(?:\/depth\/([a-z]+)|\/([a-z0-9_-]+))?$/, recipes, "recipes"],
  [/^\/engines$/, engines, "engines"],
  [/^\/media(?:\/(library|get|review|repos|jobs|settings))?$/, media, "media"],
  [/^\/media\/item\/(\d+)$/, mediaItem, "media"],
  [/^\/settings$/, settings, "settings"],
  [/^\/look$/, look, "settings"],
];
const HOME = MEDIA_ONLY ? "#/media" : "#/runs";
if (MEDIA_ONLY) {                          // the other pages go, with their tabs
  $$("#nav [data-research]").forEach((li) => li.remove());
  $(".mark-word").href = HOME;
}
const view = $("#view");
let cleanup = null;
let authFailed = false;
let known = false;                         // who is signed in
let shownPath = null;                      // a new view opens at the top; a refresh keeps the place
let routeSeq = 0;                          // the latest route; an older view still loading is stale
// painted while a view fetches; the view's own markup replaces it
const SKELETON = `<div class="page-head"><div class="skel-head"><span class="skel w40"></span><span class="skel h"></span><span class="skel w60"></span></div></div>
  <section class="sec skel-sec">${'<div class="skel-row"><span class="skel w80"></span><span class="skel w40"></span></div>'.repeat(5)}</section>`;

function crumbs(items) {
  $("#crumbs").innerHTML = [[HOME, "Argus"], ...items].map(([href, label], i, all) => (i === all.length - 1
    ? `<li><span aria-current="page">${esc(label)}</span></li>`
    : `<li><a href="${esc(href)}">${esc(label)}</a></li>`)).join("");
}

function showAuth(err) {
  authFailed = true;
  if (cleanup) { cleanup(); cleanup = null; }
  clearMainButton();
  crumbs([["", "Sign-in"]]);
  view.innerHTML = `<div class="page-head"><div><span class="kicker">Argus console</span><h1>${esc(err.code === "expired"
    ? "Session expired — reopen from the menu button" : "The console could not sign you in")}</h1>`
    + "<p>Close this window and tap the <b>Argus</b> menu button in your chat with the bot.</p></div></div>"
    + `<section class="sec">${problemHtml(err, { dismiss: false })}</section>`;
  $("#who").textContent = "not signed in";
}
window.addEventListener("argus:auth", (e) => showAuth(e.detail));

/** A view (or the sign-in check) that could not load: the explicit problem view, with the API's message. */
function showLoadProblem(e) {
  crumbs([["", "Problem"]]);
  view.innerHTML = `<div class="page-head"><div><span class="kicker">Argus console</span><h1>This view could not load</h1>`
    + "<p>Use the refresh button above to try again.</p></div></div>"
    + `<section class="sec">${problemHtml(e, { dismiss: false })}<div class="btn-row"><a class="btn" href="${HOME}">Back to ${MEDIA_ONLY ? "the library" : "runs"}</a></div></section>`;
}

const goBack = () => { if (history.length > 1) history.back(); else location.hash = HOME; };

async function route() {
  const seq = ++routeSeq;
  const current = () => seq === routeSeq;
  if (cleanup) { cleanup(); cleanup = null; }
  clearMainButton();
  const [path, query] = (location.hash || HOME).replace(/^#/, "").split("?");
  const hit = ROUTES.map(([re, mod, nav]) => [path.match(re), mod, nav]).find(([m, , nav]) => m && $(`#nav [data-route="${nav}"]`));
  if (!hit) { location.replace(HOME); return; }
  const [m, mod, nav] = hit;
  if (path !== shownPath) { window.scrollTo(0, 0); shownPath = path; }
  $$("#nav a").forEach((a) => {
    const on = a.dataset.route === nav;
    a.classList.toggle("on", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  backButton(`#${path}` !== HOME, goBack);
  // Each view paints its own box: one that answers after a newer route paints a detached box nobody sees,
  // and its cleanup (polling, buttons) runs at once.
  const box = document.createElement("div");
  box.innerHTML = SKELETON;
  view.replaceChildren(box);
  view.setAttribute("aria-busy", "true");
  try {
    const done = (await mod.render(box, m.slice(1), { crumbs: (items) => { if (current()) crumbs(items); },
                                                      query: new URLSearchParams(query) })) || null;
    if (!current()) { done?.(); return; }
    cleanup = done;
  } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    if (!current()) return;                // the newer view shows; this one's load failure is moot
    if (e.status === 401 || e.status === 403) { showAuth(e); return; }
    showLoadProblem(e);
  } finally {
    if (current()) view.removeAttribute("aria-busy");
  }
  window.UI.init(view);
}

/** The view of the address, once the console has said who is signed in: that decides which pages there are. */
async function show() {
  if (authFailed) return;
  if (!known) {
    try {
      const me = await get.me();
      if (me.bot.guest) {
        document.documentElement.dataset.bot = "guest";
        $$("#nav [data-media]").forEach((li) => li.remove());
      }
      applyLook(me.appearance);
      $("#who").textContent = `Signed in as ${me.user.first_name || me.user.id} · Argus ${me.bot.version}`;
      known = true;
    } catch (e) {
      if (!(e instanceof ApiError)) throw e;
      if (e.status === 401 || e.status === 403) { showAuth(e); return; }
      $("#who").textContent = "not reachable";
      showLoadProblem(e);                  // e.g. the network view; the refresh button retries
      return;
    }
  }
  await route();
}

async function start() {
  takeLaunchParams();
  applyLook();
  const webApp = tg();
  if (webApp) {
    webApp.ready?.();
    webApp.expand?.();
    webApp.onEvent?.("themeChanged", () => applyLook());
  }
  $("#refresh").addEventListener("click", () => show());
  const toTop = $("#to-top");                // shown once the page is scrolled past one screen
  window.addEventListener("scroll", () => { toTop.hidden = window.scrollY < innerHeight; }, { passive: true });
  toTop.addEventListener("click", () => window.scrollTo({ top: 0,
    behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" }));
  window.addEventListener("hashchange", () => show());
  initSwipe(view);
  await show();
}

start();

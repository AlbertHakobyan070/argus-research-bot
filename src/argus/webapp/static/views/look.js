// #/look (opened from Settings): the gallery of looks, the editor and the user's own (looks/studio.js). The studio's
// code and styles load here, on its own page only.
import { network } from "../api.js";
import { $ } from "./common.js";

const STYLES = "/static/looks/studio.css";

const styles = () => new Promise((resolve, reject) => {
  if ($(`link[href="${STYLES}"]`)) { resolve(); return; }
  const link = Object.assign(document.createElement("link"), { rel: "stylesheet", href: STYLES, onload: resolve,
    onerror: () => { link.remove(); reject(new Error("its styles did not load")); } });
  document.head.append(link);
});

export async function render(root, _params, ctx) {
  ctx.crumbs([["#/settings", "Settings"], ["", "Look"]]);
  let studio;
  try {
    [studio] = await Promise.all([import("../looks/studio.js"), styles()]);
  } catch (e) {
    throw network(`the page for looks could not be loaded (${e.message})`);   // the console shows it, with a way to try again
  }
  return studio.render(root);
}

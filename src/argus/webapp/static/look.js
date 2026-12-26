// The console's look (views/look.js changes it, the bot keeps it): Telegram's light/dark or a pinned one, then
// which theme, and the style (classic or cozy: shape and motion). Telegram's own header and background take the
// theme's ground colour.
import { tg } from "./views/common.js";

let look = { mode: "telegram", light: "ledger", dark: "dark", style: "classic" };

/** Put a look on the page; without one, the last one again (Telegram switched between light and dark). */
export function applyLook(next = look) {
  look = next;
  const webApp = tg();
  const dark = look.mode === "dark" || (look.mode === "telegram" && webApp?.colorScheme === "dark");
  document.documentElement.setAttribute("data-theme", dark ? look.dark : look.light);
  document.documentElement.setAttribute("data-style", look.style);
  const ground = getComputedStyle(document.documentElement).getPropertyValue("--ground").trim();
  if (/^#[0-9a-f]{6}$/i.test(ground) && webApp?.isVersionAtLeast?.("6.9")) {
    webApp.setHeaderColor(ground);
    webApp.setBackgroundColor(ground);
  }
}

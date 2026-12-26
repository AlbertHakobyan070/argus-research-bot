// What the bot makes of a change to the appearance (webapp/looks.py, change). The studio shows it at once and tells the
// bot after: over a slow line the page would otherwise not know what it wears until the answer is there.

/** The appearance `now` with `body`'s keys changed; `ready` is {id: {look}}, for a look named by its id. */
export function change(now, { looks = {}, ...plain }, ready) {
  const { looks: on, ...was } = now;
  const next = { ...was, ...plain };
  const worn = "style" in plain ? {} : { ...on };
  for (const at of ["light", "dark"]) {
    if (at in plain || at in looks) delete worn[at];
    const look = ready[looks[at]]?.look ?? looks[at];
    if (look) { worn[at] = look; next[at] = look.theme; }
  }
  return Object.keys(worn).length ? { ...next, looks: worn } : next;
}

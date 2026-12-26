// The looks' colour maths: contrast, mixing, and what a look's few choices mean for every colour the pages use.
// Nothing here touches a page: tests/test_looks.py runs it in node and measures what comes out.

const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
const toHex = (c) => `#${c.map((v) => Math.round(v).toString(16).padStart(2, "0")).join("").toUpperCase()}`;
const linear = (v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
const encoded = (v) => (v <= 0.0031308 ? 12.92 * v : 1.055 * v ** (1 / 2.4) - 0.055);
const luminance = (c) => c.reduce((sum, v, i) => sum + [0.2126, 0.7152, 0.0722][i] * linear(v / 255), 0);
const ratio = (a, b) => (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);

/** WCAG's relative luminance and contrast of `#RRGGBB` colours. */
export const lum = (hex) => luminance(rgb(hex));
export const contrast = (a, b) => ratio(lum(a), lum(b));
export const isLight = (hex) => lum(hex) > 0.18;      // black reads better on it than white
export const mix = (a, b, t) => { const to = rgb(b); return toHex(rgb(a).map((v, i) => v + (to[i] - v) * t)); };
const clear = (hex, alpha) => `rgba(${rgb(hex).join(",")},${alpha})`;

/** `colour` pulled toward black or white until it reads on each of `grounds`: `min` to 1 or better. */
export function firm(colour, grounds, min) {
  const end = isLight(grounds[0]) ? "#000000" : "#FFFFFF";
  for (let t = 0; t < 1; t += 0.02) {
    const out = mix(colour, end, t);
    if (grounds.every((g) => contrast(out, g) >= min)) return out;
  }
  return end;
}

/** `colour` as it is where it reads on each of `grounds`, else pulled until it reads with a little to spare. */
const settle = (colour, grounds, min) => (grounds.every((g) => contrast(colour, g) >= min) ? colour : firm(colour, grounds, min * 1.2));

/** A colour as OKLCH (lightness, chroma, hue in degrees), where equal steps look equal; and back, less vivid where
 *  the screen cannot show it. */
export function lch(hex) {
  const [r, g, b] = rgb(hex).map((v) => linear(v / 255));
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  const A = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
  const B = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
  return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, Math.hypot(A, B), (Math.atan2(B, A) * 180) / Math.PI];
}
export function fromLch([light, chroma, hue]) {
  const h = (hue * Math.PI) / 180;
  for (let c = chroma; ; c -= 0.004) {
    const A = Math.max(c, 0) * Math.cos(h);
    const B = Math.max(c, 0) * Math.sin(h);
    const l = (light + 0.3963377774 * A + 0.2158037573 * B) ** 3;
    const m = (light - 0.1055613458 * A - 0.0638541728 * B) ** 3;
    const s = (light - 0.0894841775 * A - 1.291485548 * B) ** 3;
    const out = [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
      -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s];
    if (!(c > 0) || out.every((v) => v > -0.001 && v < 1.001)) return toHex(out.map((v) => 255 * encoded(Math.min(1, Math.max(0, v)))));
  }
}
/** A companion for an accent, a step round the colour wheel: amber to red, blue to teal, green to yellow. */
export const companion = (hex) => { const [l, c, h] = lch(hex); return fromLch([l, c, h - 40]); };

/** The luminance hardest to read on when `colours`, blended with each other in any way, lie over `ground` at `alpha`.
 *  Luminance is convex in a colour's parts: the lightest point is one of the colours; the darkest is no darker than
 *  their least red, green and blue together. */
function worst(ground, colours, alpha) {
  const points = [ground, ...colours.map((c) => mix(ground, c, alpha))];
  if (!isLight(ground)) return Math.max(...points.map(lum));
  return luminance([0, 1, 2].map((i) => Math.min(...points.map((p) => rgb(p)[i]))));
}
/** How many colours each backdrop is drawn with. */
export const COLOURS = { none: 0, gradient: 3, mesh: 3, aurora: 3, beams: 3, waves: 3, stars: 3, eyes: 3, dots: 2, grid: 2, grain: 1 };

const TEXTS = [["ink", 7], ["ink-dim", 4.5], ["ink-faint", 3], ["accent", 4.5], ["trap", 4.5]];

/** The strongest a backdrop may be with every text that reads on the bare page still reading on its worst point. */
function strongest(t, colours) {
  const texts = TEXTS.map(([name, min]) => [lum(t[name]), min]).filter(([l, min]) => ratio(l, lum(t.ground)) >= min);
  let [low, high] = [0, 1];
  for (let i = 0; i < 9; i++) {
    const alpha = (low + high) / 2;
    const under = worst(t.ground, colours, alpha);
    if (texts.every(([l, min]) => ratio(l, under) >= min + 0.04)) low = alpha; else high = alpha;
  }
  return low;
}

/** Every token of a look, by name without the dashes. `theme` holds its theme's own. A ground, a panel and a text
 *  colour of the user's stay as chosen (`audit` says how they read, `repair` helps); everything else is pulled until it
 *  reads: their accent fills buttons as chosen, and is as much darker or lighter as it takes where it is text. */
export function dress(look, theme) {
  const own = look.colors;
  const t = { ...theme };
  const light = isLight(own.ground || theme.ground);
  const white = "#FFFFFF";
  const black = "#000000";
  if (own.ground || own.panel || own.ink) {            // the page's own neutrals, between its ground and its ink
    t.ground = own.ground || theme.ground;
    t.panel = own.panel || (own.ground ? mix(t.ground, white, light ? 0.45 : 0.055) : theme.panel);
    t.ink = own.ink || firm(theme.ink, [t.ground, t.panel], 11);
    t["panel-2"] = mix(t.panel, t.ink, light ? 0.05 : 0.07);
    t.sunk = light ? mix(t.ground, t.ink, 0.06) : mix(t.ground, black, 0.25);
    t.line = mix(light ? t.ground : t.panel, t.ink, 0.18);
    t["line-soft"] = t["code-line"] = mix(light ? t.ground : t.panel, t.ink, 0.1);
    t["ink-dim"] = mix(t.ink, t.ground, 0.24);
    t["ink-faint"] = mix(t.ink, t.ground, 0.4);
    t["code-bg"] = mix(t.panel, light ? white : black, 0.35);
  }
  const on = [t.ground, t.panel, t["panel-2"]];
  if (!own.ink) t.ink = settle(t.ink, on, 7);
  t["ink-dim"] = settle(t["ink-dim"], on, 4.5);
  t["ink-faint"] = firm(t["ink-faint"], on, 4.5);        // hints are small; a backdrop may take it down to 3 (TEXTS)
  for (const kind of ["why", "trap", "mech", "cost"]) t[kind] = settle(t[kind], [...on, t["code-bg"]], 4.5);
  t.edge = firm(t.line, on, 3.1);                      // the outline of a field, a switch, an outlined button

  const accent = own.accent || theme.accent;
  const tinted = (c) => [...on, mix(t.ground, c, 0.12), mix(t.panel, c, 0.12)];
  t.accent = settle(accent, tinted(accent), 4.52);
  t.accent = settle(t.accent, tinted(t.accent), 4.52);  // pulled far, it leaves another tint under itself
  if (t.accent !== theme.accent) {
    Object.assign(t, { "accent-soft": clear(t.accent, 0.11), "accent-line": clear(t.accent, 0.42), sel: clear(t.accent, 0.18), mark: clear(t.accent, 0.3) });
  }
  t["accent-2"] = own.accent2 || (!own.accent && theme["accent-2"]) || companion(t.accent);
  t.soft = mix(t.panel, t.accent, 0.16);
  t["soft-ink"] = firm(t.accent, [t.soft], 4.5);

  // filled buttons: the text reads on the fill, all along its gradient and under a passing shine
  const text = (fill) => [theme["on-fill"], white, black].find((c) => contrast(c, fill) >= 4.5);
  const near = !own.accent && contrast(theme["on-fill"], accent) >= 3;     // a theme's own button keeps its text and gets a
  const base = near ? firm(accent, [theme["on-fill"]], 4.55) : accent;      // little deeper; a colour of the user's stays
  t["on-fill"] = text(base);
  t["on-trap"] = text(t.trap);
  const dark = isLight(t["on-fill"]) === false;        // dark text: a white shine only helps it
  const shine = ["shimmer", "glass"].includes(look.buttons) ? (dark ? 0.5 : 0.2) : 0;
  // a little to spare: colours are rounded to whole steps here, and the screen blends finer than that
  const reads = (fill) => contrast(t["on-fill"], mix(fill, white, dark ? 0 : shine)) >= 4.54;
  const held = (fill) => { let f = fill; for (let i = 0; i < 40 && !reads(f); i++) f = mix(f, dark ? white : black, 0.05); return f; };
  t.shine = String(shine);
  t.fill = held(base);
  t["fill-2"] = held(t["accent-2"]);
  const along = () => Array.from({ length: 16 }, (_, i) => mix(t.fill, t["fill-2"], (i + 1) / 16)).every(reads);
  for (let i = 0; i < 12 && !along(); i++) t["fill-2"] = mix(t["fill-2"], t.fill, 0.2);
  if (!along()) t["fill-2"] = t.fill;                  // whole steps can keep the two a hair apart for ever

  const chosen = look.backdrop.colors;
  const colours = (chosen.length ? chosen
    : theme["bd-1"] && !own.accent && !own.accent2 ? [theme["bd-1"], theme["bd-2"], theme["bd-3"]] : [t.accent, t["accent-2"]])
    .slice(0, COLOURS[look.backdrop.kind] || 1);
  t["bd-a"] = (strongest(t, colours) * (look.backdrop.strength / 100)).toFixed(3);
  for (const i of [0, 1, 2]) t[`bd-${i + 1}`] = colours[i % colours.length];
  return t;
}

/** How well a look reads: `[what, ratio, the least it needs]`, on the worst point of the page and on the panels. */
export function audit(look, theme) {
  const t = dress(look, theme);
  const under = [worst(t.ground, look.backdrop.kind === "none" ? [] : [t["bd-1"], t["bd-2"], t["bd-3"]], Number(t["bd-a"])), lum(t.panel)];
  const least = (name) => Math.min(...under.map((g) => ratio(lum(t[name]), g)));
  return [["Text", least("ink"), 7], ["Quiet text", least("ink-dim"), 4.5], ["Links and labels", least("accent"), 4.5],
    ["Text on buttons", contrast(t["on-fill"], t.fill), 4.5]];
}

/** The same look with the colours the user chose pulled as far as it takes to read. */
export function repair(look, theme) {
  const own = { ...look.colors };
  const side = isLight(own.ground || theme.ground);
  const end = side ? "#000000" : "#FFFFFF";            // a middling page leaves no text enough contrast
  if (own.ground) own.ground = firm(own.ground, [end], 11);
  if (own.panel && isLight(own.panel) === side) own.panel = firm(own.panel, [end], 11); else delete own.panel;
  if (own.ink) {
    const t = dress({ ...look, colors: { ...own, ink: end } }, theme);   // the text tints the inset panel: this is the most
    own.ink = firm(own.ink, [t.ground, t.panel, t["panel-2"]], 7.1);
  }
  return { ...look, colors: own };
}

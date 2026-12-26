// Palettes for the studio: one from a single colour, and a whole look by chance. Both come out readable:
// tests/test_looks.py measures them over many colours and many chances.
import { companion, fromLch, lch } from "./colour.js";

/** The colours of a look from one: a light or a dark page with a breath of its hue, and the colour itself on what matters. */
export function fromSeed(hex, dark) {
  const [, chroma, hue] = lch(hex);
  const breath = Math.min(chroma, 0.12) / 0.12;        // a grey gives a grey page
  const [ground, panel, ink] = (dark ? [[0.19, 0.03], [0.24, 0.034], [0.94, 0.014]] : [[0.95, 0.02], [0.985, 0.01], [0.25, 0.04]])
    .map(([light, colour]) => fromLch([light, colour * breath, hue]));
  return { theme: dark ? "oled" : "stone", colors: { ground, panel, ink, accent: hex, accent2: companion(hex) } };
}

// what goes together: drawn, soft, lit
const MOODS = [
  { radius: [0, 2, 4], buttons: ["solid", "outline", "raised"], surface: ["line", "block", "flat"], heading: ["condensed", "mono", "sans"], kind: ["none", "grid", "dots", "grain", "beams"] },
  { radius: [8, 12, 16, 20], buttons: ["solid", "soft", "gradient", "raised"], surface: ["raised", "flat", "edge"], heading: ["serif", "sans"], kind: ["gradient", "mesh", "waves", "eyes"] },
  { radius: [6, 10, 14], buttons: ["glow", "shimmer", "glass", "beam"], surface: ["glass", "edge", "line"], heading: ["sans", "condensed", "serif"], kind: ["aurora", "stars", "mesh", "eyes", "beams"] },
];

/** A look by chance: colours in harmony and parts of one mood. `plain` is a look that adds nothing (looks.json). */
export function surprise(plain, random = Math.random) {
  const pick = (list) => list[Math.floor(random() * list.length)];
  const dark = random() < 0.5;
  const turn = random() * 290;
  const hue = turn < 270 ? turn : turn + 70;           // every hue but violet and neon pink, which every generated page has
  const chroma = 0.08 + random() * 0.1;
  const accent = fromLch([dark ? 0.8 : 0.48, chroma, hue]);
  const palette = fromSeed(accent, dark);
  palette.colors.accent2 = fromLch([dark ? 0.76 : 0.46, chroma, hue + pick([-45, 40, 150, 180])]);
  const { kind, radius, ...parts } = pick(MOODS);
  const chosen = Object.fromEntries(Object.entries(parts).map(([part, options]) => [part, pick(options)]));
  return { ...plain, ...palette, ...chosen, radius: pick(radius), title: random() < 0.25 ? "gradient" : "plain",
    backdrop: { ...plain.backdrop, kind: pick(kind), strength: 60 + 10 * Math.floor(random() * 5) } };
}

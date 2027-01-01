// The colours of the cloud: one function for the WebGL points and the HTML legend, so a
// value has the same colour in both. Colour has to encode: the first values of a legend are the
// ones a person tells apart, so the first seven get clearly different colours that go
// together on black (white, violet, magenta, cyan, lavender, pink, indigo-violet). Green and cobalt
// blue only come from the eighth value on (they read as a different picture), then pale variants
// for the long tail, and the catch-alls are a muted grey. Never a rainbow: no reds, oranges or
// yellows, which on black read as alarms or noise.
import { hashString } from './random.js';

// The cycle, as [r, g, b] in 0..1: the seven first colours, mint green and cobalt, then pale variants.
const CYCLE = [
  [0.96, 0.95, 1.0], // white
  [0.72, 0.32, 1.0], // violet
  [1.0, 0.36, 0.8], // magenta
  [0.34, 0.86, 1.0], // cyan
  [0.74, 0.7, 1.0], // lavender
  [1.0, 0.66, 0.88], // pink
  [0.5, 0.46, 1.0], // indigo-violet
  [0.46, 1.0, 0.74], // mint green
  [0.34, 0.5, 1.0], // cobalt blue
  [0.86, 0.84, 0.98], // silver-lavender
  [0.94, 0.76, 0.94], // pale lilac
  [0.74, 0.9, 0.98], // pale cyan
  [0.78, 0.94, 0.88], // pale mint
  [0.76, 0.8, 0.98], // pale periwinkle
];

/** How many values get one of the first colours before green, cobalt and the pale variants. */
export const DISTINCT_HUES = 7;

// The colour of a catch-all value: "Other", "(no group)", "(none)"... a dim grey with a hint of
// lavender, so it recedes behind the named values instead of competing with them.
export const MUTED = [0.34, 0.33, 0.4];

const clamp01 = (x) => Math.min(1, Math.max(0, x));

/**
 * The colour of value `key`, the `index`-th of `n` values in display order.
 * `muted` values (the fold's Other bucket and the "(no …)" sentinels) get MUTED.
 * @param {string} key
 * @param {number} index  0-based position of the value in its (folded) order; < 0 = by hash of key
 * @param {number} [n]    how many values there are (unused for now; part of the contract)
 * @param {{ muted?: boolean }} [opts]
 * @returns {[number, number, number]}
 */
export function colorFor(key, index, n, { muted = false } = {}) {
  if (muted) return [...MUTED];
  const i = Number.isInteger(index) && index >= 0 ? index : hashString(key) % CYCLE.length;
  const base = CYCLE[i % CYCLE.length];
  // Each lap of the cycle a little darker, so value 0 and value 14 can still be told apart.
  const lap = Math.floor(i / CYCLE.length) % 3;
  const k = 1 - 0.16 * lap;
  return [clamp01(base[0] * k), clamp01(base[1] * k), clamp01(base[2] * k)];
}

/** A colour for a position t in 0..1 along an ordered dimension (time): violet → lavender → cyan. */
export function rampColor(t) {
  const x = clamp01(Number.isFinite(t) ? t : 0);
  const stops = [
    [0.55, 0.36, 1.0],
    [0.93, 0.92, 1.0],
    [0.35, 0.88, 1.0],
  ];
  const seg = x < 0.5 ? 0 : 1;
  const f = x < 0.5 ? x * 2 : (x - 0.5) * 2;
  const a = stops[seg];
  const b = stops[seg + 1];
  return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];
}

/** `rgb(…)` for CSS from a [r, g, b] in 0..1. */
export function cssColor([r, g, b], alpha = 1) {
  const c = (x) => Math.round(clamp01(x) * 255);
  return alpha >= 1 ? `rgb(${c(r)}, ${c(g)}, ${c(b)})` : `rgba(${c(r)}, ${c(g)}, ${c(b)}, ${alpha})`;
}

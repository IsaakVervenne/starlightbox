// The size of each dot: from a SIZE_BY measure (contracts.js sizeValue) and the "Size contrast", the ratio between the
// largest and the smallest dot's diameter. Every measure but `uniform` takes its geometric branch.
//
// Why a contrast of its own: below about size 0.7 the scene's core floor (1.5 px, scene.js
// CORE.minPx) draws every dot alike, so "not much difference in size" was all a person saw. Every dot starts at
// SIZE_MIN, which the floor does not flatten at the default distance, and the largest is `contrast` times wider.
//
//   people, favourite  the diameter goes geometrically from SIZE_MIN (measure 0) to SIZE_MIN × contrast (the largest
//                      measure): log1p(people) keeps the usual one or two faces calm, and a favourite takes the full
//                      contrast.
//   uniform            every dot 1, whatever the contrast.

export const SIZE_CONTRAST = Object.freeze({ min: 1, max: 12, default: 8 });
// The smallest dot. At the default distance on a laptop screen its core is about the 1.5 px floor, so a photo with
// measure 0 is still a visible dot and the ratio to the largest is about `contrast`.
export const SIZE_MIN = 0.7;

/** A contrast from a URL parameter or a control: a whole number in range, else the default. */
export function parseContrast(value) {
  const n = typeof value === 'number' ? value : value === null || value === undefined || value === '' ? NaN : Number(value);
  if (!Number.isFinite(n)) return SIZE_CONTRAST.default;
  return Math.min(SIZE_CONTRAST.max, Math.max(SIZE_CONTRAST.min, Math.round(n)));
}

/**
 * Per-point sizes for the scene (scene.js: the core's diameter is proportional to the size).
 * @param {ArrayLike<number>} values sizeValue() per point, ≥ 0
 * @param {string} sizeBy a SIZE_BY id
 * @param {number} contrast largest ÷ smallest diameter (SIZE_CONTRAST)
 * @returns {Float32Array}
 */
export function sizesFor(values, sizeBy, contrast = SIZE_CONTRAST.default) {
  const n = values.length;
  const out = new Float32Array(n);
  if (sizeBy === 'uniform') return out.fill(1);
  const ratio = parseContrast(contrast);
  let top = 0;
  for (let k = 0; k < n; k += 1) top = Math.max(top, values[k] || 0);
  for (let k = 0; k < n; k += 1) {
    const f = top > 0 ? Math.min(1, Math.max(0, values[k] || 0) / top) : 0;
    out[k] = SIZE_MIN * ratio ** f;
  }
  return out;
}

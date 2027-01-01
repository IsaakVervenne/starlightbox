// One 128 px cell (docs/specs/cell-cache.md §3) as the pixels of one texture layer: a 128 × 128 RGBA square with the
// picture in its top-left corner, and the mipmap chain below it. Pure, so Node tests it; photo.worker.js runs it.

/** The side of a layer; a cell's long side is exactly this. */
export const CELL_SIZE = 128;
/** 128, 64, … 1. */
export const LEVELS = Math.log2(CELL_SIZE) + 1;

const sideOf = (level) => CELL_SIZE >> level;
const offsets = Array.from({ length: LEVELS + 1 }, () => 0);
for (let l = 0; l < LEVELS; l += 1) offsets[l + 1] = offsets[l] + sideOf(l) ** 2 * 4;

/** The bytes of one mipmap level inside a chain, as a view. */
export const levelOf = (chain, level) => chain.subarray(offsets[level], offsets[level + 1]);

/** The size a picture of w × h gets in its layer: the long side CELL_SIZE, the aspect ratio kept. */
export function fitCell(w, h) {
  const k = CELL_SIZE / Math.max(w, h);
  return { w: Math.max(1, Math.round(w * k)), h: Math.max(1, Math.round(h * k)) };
}

// Pixels are averaged as light, not as sRGB numbers (which would darken fine detail the further a photo is zoomed
// out): the same average the GPU would make from an sRGB texture.
const TO_LINEAR = Float32Array.from({ length: 256 }, (_, v) => {
  const c = v / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
});
const STEPS = 8192;
const TO_SRGB = Uint8Array.from({ length: STEPS + 1 }, (_, k) => {
  const c = k / STEPS;
  return Math.round(255 * (c <= 0.0031308 ? c * 12.92 : 1.055 * c ** (1 / 2.4) - 0.055));
});

/**
 * The mipmap chain of a layer whose top-left w × h pixels are the picture. The rest of the square repeats the
 * picture's last column and row, so neither the smaller levels nor the filter at its edge mix in another colour.
 * @param {ArrayLike<number>} rgba  CELL_SIZE² × 4, rows from the top
 * @returns {Uint8Array} every level, largest first (levelOf)
 */
export function mipChain(rgba, w, h) {
  const chain = new Uint8Array(offsets[LEVELS]);
  chain.set(rgba);
  for (let y = 0; y < CELL_SIZE; y += 1) {
    for (let x = y < h ? w : 0; x < CELL_SIZE; x += 1) {
      const from = (Math.min(y, h - 1) * CELL_SIZE + Math.min(x, w - 1)) * 4;
      chain.copyWithin((y * CELL_SIZE + x) * 4, from, from + 4);
    }
  }
  for (let l = 1; l < LEVELS; l += 1) {
    const src = levelOf(chain, l - 1);
    const dst = levelOf(chain, l);
    const side = sideOf(l);
    const row = side * 2 * 4;
    for (let y = 0; y < side; y += 1) {
      for (let x = 0; x < side; x += 1) {
        const a = y * 2 * row + x * 8;
        const to = (y * side + x) * 4;
        for (let c = 0; c < 3; c += 1) {
          const sum = TO_LINEAR[src[a + c]] + TO_LINEAR[src[a + 4 + c]] + TO_LINEAR[src[a + row + c]] + TO_LINEAR[src[a + row + 4 + c]];
          dst[to + c] = TO_SRGB[Math.round((sum / 4) * STEPS)];
        }
        dst[to + 3] = 255;
      }
    }
  }
  return chain;
}

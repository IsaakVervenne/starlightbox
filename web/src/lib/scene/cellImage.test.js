import { describe, expect, it } from 'vitest';
import { CELL_SIZE, LEVELS, fitCell, levelOf, mipChain } from './cellImage.js';

/** A layer whose pixel (x, y) is `at(x, y)`. */
const layer = (at) => {
  const out = new Uint8ClampedArray(CELL_SIZE * CELL_SIZE * 4);
  for (let y = 0; y < CELL_SIZE; y += 1) for (let x = 0; x < CELL_SIZE; x += 1) out.set([...at(x, y), 255], (y * CELL_SIZE + x) * 4);
  return out;
};

describe('fitCell', () => {
  it('keeps the aspect ratio with a long side of 128', () => {
    expect(fitCell(128, 85)).toEqual({ w: 128, h: 85 });
    expect(fitCell(72, 128)).toEqual({ w: 72, h: 128 });
    expect(fitCell(256, 128)).toEqual({ w: 128, h: 64 });
    expect(fitCell(4000, 1)).toEqual({ w: 128, h: 1 });
  });
});

describe('mipChain', () => {
  it('has eight levels from 128 to 1 and leaves the picture as it is', () => {
    const rgba = layer((x, y) => [x, y, 7]);
    const chain = mipChain(rgba, CELL_SIZE, CELL_SIZE);
    expect(LEVELS).toBe(8);
    expect(Array.from({ length: LEVELS }, (_, l) => Math.sqrt(levelOf(chain, l).length / 4))).toEqual([128, 64, 32, 16, 8, 4, 2, 1]);
    expect(levelOf(chain, 0)).toEqual(new Uint8Array(rgba));
  });

  it('repeats the picture\'s edge, so no level mixes in what lies outside it', () => {
    // A green picture of 128 x 85 in a red square.
    const chain = mipChain(layer((x, y) => (y < 85 ? [0, 200, 0] : [255, 0, 0])), 128, 85);
    for (let l = 0; l < LEVELS; l += 1) {
      const px = levelOf(chain, l);
      for (let k = 0; k < px.length; k += 4) expect([px[k], px[k + 1], px[k + 2], px[k + 3]]).toEqual([0, 200, 0, 255]);
    }
  });

  it('averages light: a fine black and white pattern becomes sRGB 188, not 128', () => {
    const chain = mipChain(layer((x, y) => ((x + y) % 2 ? [255, 255, 255] : [0, 0, 0])), CELL_SIZE, CELL_SIZE);
    for (let l = 1; l < LEVELS; l += 1) expect(levelOf(chain, l)[0]).toBe(188);
  });
});

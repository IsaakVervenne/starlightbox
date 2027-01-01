import { describe, expect, it } from 'vitest';
import { SIZE_CONTRAST, SIZE_MIN, parseContrast, sizesFor } from './sizes.js';

const close = (actual, expected) => actual.forEach((v, k) => expect(v).toBeCloseTo(expected[k], 5));

describe('sizesFor', () => {
  it('draws every dot 1 for uniform, whatever the contrast', () => {
    const out = sizesFor([0, 3, 9], 'uniform', 12);
    expect(out).toBeInstanceOf(Float32Array);
    expect([...out]).toEqual([1, 1, 1]);
  });

  it('goes geometrically from SIZE_MIN to SIZE_MIN × contrast for people', () => {
    const values = [0, Math.log1p(1), Math.log1p(3)];
    const top = Math.log1p(3);
    close(sizesFor(values, 'people', 8), values.map((v) => SIZE_MIN * 8 ** (v / top)));
    const out = sizesFor(values, 'people', 8);
    expect(out[0]).toBeCloseTo(SIZE_MIN, 5);
    expect(out[2]).toBeCloseTo(SIZE_MIN * 8, 5);
  });

  it('gives a favourite the full contrast and the rest SIZE_MIN', () => {
    close(sizesFor([0, 1, 0], 'favourite', 4), [SIZE_MIN, SIZE_MIN * 4, SIZE_MIN]);
  });

  it('scales to the largest value, not to a percentile', () => {
    // A scale to a percentile would give many dots below a rare outlier the largest size too.
    // Here 98 of 100 dots at the same small measure stay small: only the largest reaches the full contrast.
    const values = [...Array(98).fill(1), 2, 4];
    const out = sizesFor(values, 'people', 8);
    expect(out[0]).toBeCloseTo(SIZE_MIN * 8 ** 0.25, 5);
    expect(out[99]).toBeCloseTo(SIZE_MIN * 8, 5);
  });

  it('draws every dot SIZE_MIN when no point has a measure', () => {
    close(sizesFor([0, 0, 0], 'people', 8), [SIZE_MIN, SIZE_MIN, SIZE_MIN]);
    expect(sizesFor([], 'people')).toHaveLength(0);
  });

  it('reads a contrast as parseContrast does', () => {
    close(sizesFor([0, 1], 'favourite', '3'), [SIZE_MIN, SIZE_MIN * 3]);
    close(sizesFor([0, 1], 'favourite', 50), [SIZE_MIN, SIZE_MIN * SIZE_CONTRAST.max]);
    close(sizesFor([0, 1], 'favourite'), [SIZE_MIN, SIZE_MIN * SIZE_CONTRAST.default]);
  });
});

describe('parseContrast', () => {
  it('takes a whole number in range, else the default', () => {
    expect(parseContrast(5)).toBe(5);
    expect(parseContrast('4.6')).toBe(5);
    expect(parseContrast(0)).toBe(SIZE_CONTRAST.min);
    expect(parseContrast(99)).toBe(SIZE_CONTRAST.max);
    expect(parseContrast('')).toBe(SIZE_CONTRAST.default);
    expect(parseContrast(null)).toBe(SIZE_CONTRAST.default);
    expect(parseContrast('abc')).toBe(SIZE_CONTRAST.default);
  });
});

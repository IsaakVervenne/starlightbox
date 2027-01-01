import { describe, expect, it } from 'vitest';
import { LayerPool } from './layerPool.js';

const none = () => false;

describe('LayerPool', () => {
  it('gives every point a layer of its own until it is full, then the least recently used one', () => {
    const pool = new LayerPool(3);
    expect([10, 11, 12].map((i) => pool.take(i, none))).toEqual([
      { layer: 0, evicted: null },
      { layer: 1, evicted: null },
      { layer: 2, evicted: null },
    ]);
    pool.touch(10);
    expect(pool.take(13, none)).toEqual({ layer: 1, evicted: 11 });
    expect(pool.size).toBe(3);
    expect(pool.has(11)).toBe(false);
    expect([10, 12, 13].map((i) => pool.get(i))).toEqual([0, 2, 1]);
  });

  it('never gives away a layer to keep, and says so when all are', () => {
    const pool = new LayerPool(2);
    pool.take(1, none);
    pool.take(2, none);
    expect(pool.take(3, (i) => i === 1)).toEqual({ layer: 1, evicted: 2 });
    expect(pool.take(4, () => true)).toBe(null);
    expect(pool.size).toBe(2);
  });

  it('starts over after clear()', () => {
    const pool = new LayerPool(2);
    pool.take(1, none);
    pool.clear();
    expect(pool.take(5, none)).toEqual({ layer: 0, evicted: null });
  });
});

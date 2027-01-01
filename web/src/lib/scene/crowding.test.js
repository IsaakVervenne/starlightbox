import { describe, expect, it } from 'vitest';
import { CROWD_RADIUS, NEAR_CAP, computeCrowding, densityOf } from './crowding.js';
import { crowdingOf, makeCloud } from './reference.fixture.js';

const maxDiff = (a, b) => {
  let d = 0;
  for (let i = 0; i < a.length; i += 1) d = Math.max(d, Math.abs(a[i] - b[i]));
  return d;
};

describe('computeCrowding against every pair of stars', () => {
  // Under some 9,400 stars the reach follows the layout's spacing, over it no longer. A loose cloud gives a spacing
  // between the two ends of that rule; a dense one reaches the cap.
  it.each([
    [3000, 2.2, 0],
    [12000, 1, 600],
  ])('%i stars: within the cap of the full sum, and the same without it', (n, spread, capped) => {
    const cloud = makeCloud(n, { spread });
    const mask = Uint8Array.from({ length: n }, (_, i) => (i % 11 ? 1 : 0));
    const want = crowdingOf(cloud, mask);
    const ours = computeCrowding(cloud.positions, mask, cloud.sizes);
    expect(ours.length).toBe(n);
    expect(maxDiff(ours, want)).toBeLessThanOrEqual(0.002);
    expect(ours.filter((c) => c > 0.99).length).toBeGreaterThanOrEqual(capped);
    // Without it only the order of the sum differs.
    const exact = computeCrowding(cloud.positions, mask, cloud.sizes, { cap: Infinity });
    expect(maxDiff(exact, want)).toBeLessThanOrEqual(1e-5);
  }, 60000);
});

describe('computeCrowding', () => {
  it('stops counting at NEAR_CAP: a pile of 200 points on one spot', () => {
    // Every twin on the same spot counts 1, so the count stops at exactly NEAR_CAP; without the cap it would be
    // 199 and the value 1.0.
    const to = new Float32Array(200 * 3);
    const crowd = computeCrowding(to, null, null);
    expect(crowd[0]).toBeCloseTo(1 - Math.exp(-NEAR_CAP / 3), 6);
    expect(crowd[0]).toBeLessThan(0.999);
    expect(computeCrowding(to, null, null, { cap: Infinity })[0]).toBeCloseTo(1, 6);
  });

  it('a lone point is 0, a twin on the same spot is 1 − e^(−1/3), hidden points are 0', () => {
    const to = new Float32Array([0, 0, 0, 50, 50, 50, 50, 50, 50, 0, 0, 0.1]);
    const mask = new Uint8Array([1, 1, 1, 0]);
    const crowd = computeCrowding(to, mask, null);
    expect(crowd[0]).toBe(0); // its only neighbour is hidden
    expect(crowd[1]).toBeCloseTo(1 - Math.exp(-1 / 3), 6);
    expect(crowd[2]).toBeCloseTo(1 - Math.exp(-1 / 3), 6);
    expect(crowd[3]).toBe(0);
  });

  it('counts neighbours across cell borders and none beyond CROWD_RADIUS', () => {
    // Two points 0.2 apart straddling a cell border (cells start at the box's corner), and one 3 units away.
    const to = new Float32Array([CROWD_RADIUS - 0.1, 0, 0, CROWD_RADIUS + 0.1, 0, 0, 0, 0, 0]);
    const crowd = computeCrowding(to, null, null);
    expect(crowd[0]).toBeGreaterThan(0);
    expect(crowd[0]).toBeCloseTo(crowd[1], 6);
    const far = computeCrowding(new Float32Array([0, 0, 0, CROWD_RADIUS + 0.01, 0, 0]), null, null);
    expect(far[0]).toBe(0);
  });

  it('writes into `out` when it has the right length, and handles nothing shown', () => {
    const out = new Float32Array(2).fill(0.5);
    const got = computeCrowding(new Float32Array(6), new Uint8Array(2), null, { out });
    expect(got).toBe(out);
    expect([...got]).toEqual([0, 0]);
  });

  it('densityOf falls with the root of the count, between 1 and 0.35', () => {
    expect(densityOf(1000)).toBe(1);
    expect(densityOf(10000)).toBeCloseTo(Math.sqrt(0.15), 6);
    expect(densityOf(1e6)).toBe(0.35);
  });

  it('uniform Float32Array sizes match null sizes, and mixed large sizes match the reference sum', () => {
    // Three points close enough to interact in the same cell and one across a cell border, plus one hidden point.
    const to = new Float32Array([0, 0, 0, 0.5, 0, 0, 1.0, 0, 0, 2.3, 0, 0, 0.1, 0, 0]);
    const mask = new Uint8Array([1, 1, 1, 1, 0]);
    const ones = new Float32Array(5).fill(1);
    expect([...computeCrowding(to, mask, ones)]).toEqual([...computeCrowding(to, mask, null)]);

    // One large visible point (size 2.5) activates the sized path; point 4 is hidden and even larger.
    const sizes = new Float32Array([0.7, 1.0, 2.5, 1.8, 5.0]);
    const got = computeCrowding(to, mask, sizes);
    const h = CROWD_RADIUS;
    const dists = [0, 1, 2, 3].map((i) =>
      Math.min(
        h,
        ...[0, 1, 2, 3].filter((j) => j !== i).map((j) => Math.hypot(to[i * 3] - to[j * 3], to[i * 3 + 1] - to[j * 3 + 1], to[i * 3 + 2] - to[j * 3 + 2])),
      ),
    );
    dists.sort((a, b) => a - b);
    const spacing = dists[dists.length >> 1];
    const scaled = Math.min(1, Math.max(0.55, spacing / 1.8));
    const effH = CROWD_RADIUS * (1 - 1 * (1 - scaled));
    const r2 = CROWD_RADIUS * CROWD_RADIUS;
    const h2 = effH * effH;
    for (let i = 0; i < 4; i += 1) {
      let near = 0;
      for (let j = 0; j < 4; j += 1) {
        if (i === j) continue;
        const dx = to[j * 3] - to[i * 3];
        const d2 = dx * dx;
        const w = Math.max(1, (sizes[i] + sizes[j]) / 2);
        const reach2 = w > 1 ? Math.min(r2, h2 * w * w) : h2;
        if (d2 < reach2) near += (1 - d2 / reach2) * w * w;
      }
      expect(got[i]).toBeCloseTo(1 - Math.exp(-Math.min(NEAR_CAP, near) / 3), 6);
    }
    expect(got[4]).toBe(0);
  });

  it('a hidden large point does not distort the uniform fast path', () => {
    const to = new Float32Array([0, 0, 0, 0.4, 0, 0, 0.2, 0, 0]);
    const mask = new Uint8Array([1, 1, 0]);
    const sizes = new Float32Array([1, 0.7, 4]);
    expect([...computeCrowding(to, mask, sizes)]).toEqual([...computeCrowding(to, mask, null)]);
  });
});

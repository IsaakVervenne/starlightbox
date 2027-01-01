import { describe, expect, it } from 'vitest';
import { PointGrid, SphereGrid } from './pickGrid.js';

/** mulberry32: the same numbers on every run. */
function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), a | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** n points: a few dense balls and a sparse field, like a clustered layout. */
function cloud(n, seed = 1, flat = false) {
  const r = rng(seed);
  const pos = new Float32Array(n * 3);
  const balls = Array.from({ length: 6 }, () => [r() * 160 - 80, r() * 160 - 80, flat ? 0 : r() * 160 - 80, 4 + r() * 20]);
  for (let i = 0; i < n; i += 1) {
    if (i % 5 === 0) {
      pos.set([r() * 200 - 100, r() * 200 - 100, flat ? 0 : r() * 200 - 100], i * 3);
    } else {
      const [x, y, z, rad] = balls[i % balls.length];
      pos.set([x + (r() - 0.5) * rad, y + (r() - 0.5) * rad, flat ? 0 : z + (r() - 0.5) * rad], i * 3);
    }
  }
  return pos;
}

const d2 = (pos, i, x, y, z) => (pos[i * 3] - x) ** 2 + (pos[i * 3 + 1] - y) ** 2 + (pos[i * 3 + 2] - z) ** 2;

describe('PointGrid', () => {
  it('holds every finite point exactly once and leaves non-finite ones out', () => {
    const pos = cloud(3000, 2);
    pos[7 * 3] = NaN;
    pos[9 * 3 + 2] = Infinity;
    const g = new PointGrid(pos);
    expect(g.count).toBe(2998);
    const seen = new Uint8Array(3000);
    for (const i of g.items) seen[i] += 1;
    expect(seen[7]).toBe(0);
    expect(seen[9]).toBe(0);
    expect(seen.reduce((a, b) => a + b, 0)).toBe(2998);
    expect(Math.max(...seen)).toBe(1);
  });

  it('nearest2 equals the brute-force nearest distance, inside and outside the grid', () => {
    for (const flat of [false, true]) {
      const pos = cloud(4000, 3, flat);
      const g = new PointGrid(pos);
      const r = rng(4);
      for (let q = 0; q < 300; q += 1) {
        // Some spots well outside the box (labels sit above their clusters).
        const s = q % 3 === 0 ? 400 : 220;
        const x = r() * s - s / 2;
        const y = r() * s - s / 2;
        const z = flat && q % 2 ? 0 : r() * s - s / 2;
        let best = Infinity;
        for (let i = 0; i < 4000; i += 1) best = Math.min(best, d2(pos, i, x, y, z));
        expect(g.nearest2(x, y, z)).toBe(best);
      }
    }
  });

  it('anyWithin equals a brute-force scan of the masked points', () => {
    const pos = cloud(4000, 5);
    const g = new PointGrid(pos);
    const r = rng(6);
    const mask = Uint8Array.from({ length: 4000 }, () => (r() < 0.2 ? 1 : 0));
    for (let q = 0; q < 300; q += 1) {
      const [x, y, z] = [r() * 240 - 120, r() * 240 - 120, r() * 240 - 120];
      const r2 = (r() * 30) ** 2;
      let any = false;
      for (let i = 0; i < 4000 && !any; i += 1) any = Boolean(mask[i]) && d2(pos, i, x, y, z) <= r2;
      expect(g.anyWithin(x, y, z, r2, mask)).toBe(any);
    }
  });

  it('forEachCellNearRay visits the cell of every point within r of the ray (t ≥ 0)', () => {
    for (const flat of [false, true]) {
      const pos = cloud(5000, 7, flat);
      const g = new PointGrid(pos);
      const r = rng(8);
      for (let q = 0; q < 200; q += 1) {
        // A camera outside the cloud looking roughly at it, as the scene's.
        const o = [r() * 600 - 300, r() * 600 - 300, r() * 600 - 300];
        const aim = [r() * 160 - 80, r() * 160 - 80, flat ? 0 : r() * 160 - 80];
        const u = aim.map((v, a) => v - o[a]);
        const len = Math.hypot(...u);
        u.forEach((v, a) => {
          u[a] = v / len;
        });
        const radius = 0.5 + r() * 8;
        const visited = new Uint8Array(5000);
        g.forEachCellNearRay(o[0], o[1], o[2], u[0], u[1], u[2], radius, (s, e) => {
          for (let p = s; p < e; p += 1) visited[g.items[p]] = 1;
        });
        for (let i = 0; i < 5000; i += 1) {
          const w = [pos[i * 3] - o[0], pos[i * 3 + 1] - o[1], pos[i * 3 + 2] - o[2]];
          const t = w[0] * u[0] + w[1] * u[1] + w[2] * u[2];
          const dist = t >= 0 ? Math.sqrt(Math.max(0, w[0] ** 2 + w[1] ** 2 + w[2] ** 2 - t * t)) : Math.hypot(...w);
          if (dist <= radius) expect(visited[i], `point ${i}, ray ${q}`).toBe(1);
        }
      }
    }
  });

  it('a ray that passes the cloud visits nothing near it', () => {
    const pos = cloud(2000, 9);
    const g = new PointGrid(pos);
    let cells = 0;
    g.forEachCellNearRay(0, 500, 0, 1, 0, 0, 3, () => {
      cells += 1;
    });
    expect(cells).toBe(0);
  });
});

describe('SphereGrid', () => {
  it('first() is the lowest-index sphere that holds the point, as trying them in order', () => {
    const r = rng(10);
    const m = 204;
    const centre = new Float32Array(m * 3);
    const radius = new Float32Array(m);
    for (let k = 0; k < m; k += 1) {
      centre.set([r() * 200 - 100, r() * 200 - 100, r() * 200 - 100], k * 3);
      radius[k] = 2 + r() * 25;
    }
    const g = new SphereGrid(centre, radius);
    const pos = cloud(6000, 11);
    for (let i = 0; i < 6000; i += 1) {
      const [x, y, z] = [pos[i * 3], pos[i * 3 + 1], pos[i * 3 + 2]];
      let want = -1;
      for (let k = 0; k < m; k += 1) {
        const dx = x - centre[k * 3];
        const dy = y - centre[k * 3 + 1];
        const dz = z - centre[k * 3 + 2];
        if (dx * dx + dy * dy + dz * dz <= radius[k] * radius[k]) {
          want = k;
          break;
        }
      }
      expect(g.first(x, y, z)).toBe(want);
    }
  });

  it('with no usable sphere finds nothing', () => {
    const g = new SphereGrid(new Float32Array([NaN, 0, 0]), new Float32Array([5]));
    expect(g.first(0, 0, 0)).toBe(-1);
  });
});

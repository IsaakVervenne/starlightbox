import { describe, expect, it } from 'vitest';
import { isOnMap, xOfLon, yOfLat } from '../layouts/map.js';
import { feed, headlessScene } from './headless.js';
import {
  MAP_CLUSTER_CELL_PX,
  MAP_CLUSTER_MERGE_PX,
  MAP_CLUSTER_PHOTO_PX,
  MAP_SINGLE_PHOTO_PX,
  SAME_SPOT_WORLD,
  buildMapClusters,
  snapCellSize,
} from './mapClusters.js';
import { MAP_MIN_DISTANCE, MIN_DISTANCE } from './scene.js';

function makeRng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), a | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function viewMatrixFor(scene, x, y, dist) {
  scene.camera.position.set(x, y, dist);
  scene.controls.target.set(x, y, 0);
  scene.camera.lookAt(x, y, 0);
  scene.camera.updateMatrixWorld();
  return scene.camera.projectionMatrix.clone().multiply(scene.camera.matrixWorldInverse).elements;
}

describe('buildMapClusters', () => {
  it('snaps world cell sizes to deterministic √2 steps', () => {
    expect(snapCellSize(1)).toBe(1);
    expect(snapCellSize(2)).toBe(2);
    expect(snapCellSize(1.4)).toBeCloseTo(Math.SQRT2, 6);
  });

  it('numbers add up to visible on-map photos, including with filters and opened-spot skip', () => {
    const rand = makeRng(115);
    const n = 8100;
    const pos = new Float32Array(n * 3);
    const mask = new Uint8Array(n);
    const baseLon = -38.4;
    const baseLat = 35.2;
    // 5,000 on one exact coordinate, 3,000 within 20 km, 100 in the outer "No location" ring.
    for (let i = 0; i < 5000; i += 1) {
      pos[i * 3] = xOfLon(baseLon);
      pos[i * 3 + 1] = yOfLat(baseLat);
      mask[i] = 1;
    }
    for (let i = 5000; i < 8000; i += 1) {
      pos[i * 3] = xOfLon(baseLon + (rand() - 0.5) * 0.3);
      pos[i * 3 + 1] = yOfLat(baseLat + (rand() - 0.5) * 0.25);
      mask[i] = 1;
    }
    for (let i = 8000; i < n; i += 1) {
      const a = (i / 100) * Math.PI * 2;
      pos[i * 3] = Math.cos(a) * 100;
      pos[i * 3 + 1] = Math.sin(a) * 100;
      mask[i] = 1;
    }

    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    const cx = xOfLon(baseLon);
    const cy = yOfLat(baseLat);
    const m = viewMatrixFor(s, cx, cy, 0.5);

    // Unfiltered: sums to exactly 8,000 on-map photos (excludes the 100 ring photos).
    const all = buildMapClusters({
      pos,
      mask,
      matrix: m,
      proj: s.projection(),
      dist: 0.5,
      width: s.width,
      height: s.height,
      allOnMap: true,
    });
    expect(all.clusters.reduce((acc, c) => acc + c.count, 0)).toBe(8000);
    expect(all.clusters.some((c) => c.count >= 5000)).toBe(true);

    // With a filter hiding every third photo: sums exactly to the visible on-map count.
    let expected = 0;
    const filtered = new Uint8Array(n);
    for (let i = 0; i < n; i += 1) {
      filtered[i] = i % 3 === 0 ? 0 : 1;
      if (filtered[i] && isOnMap(pos[i * 3], pos[i * 3 + 1])) expected += 1;
    }
    const fRes = buildMapClusters({
      pos,
      mask: filtered,
      matrix: m,
      proj: s.projection(),
      dist: 0.5,
      width: s.width,
      height: s.height,
      allOnMap: true,
    });
    expect(fRes.clusters.reduce((acc, c) => acc + c.count, 0)).toBe(expected);

    // With an opened spot skipping the 5,000 exact-spot photos: sums to the remaining 3,000.
    const skip = new Set(Array.from({ length: 5000 }, (_, i) => i));
    const skipped = buildMapClusters({
      pos,
      mask,
      matrix: m,
      proj: s.projection(),
      dist: 0.5,
      width: s.width,
      height: s.height,
      skip,
      allOnMap: true,
    });
    expect(skipped.clusters.reduce((acc, c) => acc + c.count, 0)).toBe(3000);
  });

  it('anchors a cluster at its densest real photo spot (never pulled into the sea) and prioritises search hits', () => {
    const n = 103;
    const pos = new Float32Array(n * 3);
    const mask = new Uint8Array(n).fill(1);
    const landX = xOfLon(20.0);
    const landY = yOfLat(30.0);
    const edgeX = xOfLon(20.04);
    const edgeY = yOfLat(29.99);
    for (let i = 0; i < 100; i += 1) {
      pos[i * 3] = landX;
      pos[i * 3 + 1] = landY;
    }
    for (let i = 100; i < 103; i += 1) {
      pos[i * 3] = edgeX;
      pos[i * 3 + 1] = edgeY;
    }
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    const m = viewMatrixFor(s, landX, landY, 2);

    const res = buildMapClusters({
      pos,
      mask,
      matrix: m,
      proj: s.projection(),
      dist: 2,
      width: s.width,
      height: s.height,
    });
    expect(res.clusters).toHaveLength(1);
    expect(res.clusters[0].count).toBe(103);
    expect(res.clusters[0].wx).toBeCloseTo(landX, 5);
    expect(res.clusters[0].wy).toBeCloseTo(landY, 5);
    expect(res.clusters[0].singleSpot).toBe(false);

    // A search hit inside the cluster is selected as the representative photo and flagged `hit: true`.
    const emphasis = new Uint8Array(n);
    emphasis[102] = 1;
    const hitRes = buildMapClusters({
      pos,
      mask,
      matrix: m,
      proj: s.projection(),
      dist: 2,
      width: s.width,
      height: s.height,
      emphasis,
    });
    expect(hitRes.clusters[0].hit).toBe(true);
    expect(hitRes.clusters[0].index).toBe(102);
  });

  it('marks a cluster on one exact coordinate as singleSpot', () => {
    const n = 50;
    const pos = new Float32Array(n * 3);
    const mask = new Uint8Array(n).fill(1);
    const cx = xOfLon(20.0);
    const cy = yOfLat(30.0);
    for (let i = 0; i < n; i += 1) {
      pos[i * 3] = cx;
      pos[i * 3 + 1] = cy;
    }
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    const m = viewMatrixFor(s, cx, cy, 0.002);
    const res = buildMapClusters({
      pos,
      mask,
      matrix: m,
      proj: s.projection(),
      dist: 0.002,
      width: s.width,
      height: s.height,
    });
    expect(res.clusters).toHaveLength(1);
    expect(res.clusters[0].count).toBe(50);
    expect(res.clusters[0].singleSpot).toBe(true);
  });
});

describe('CloudScene mapMode', () => {
  it('allows deeper zoom on Map (MAP_MIN_DISTANCE < MIN_DISTANCE) and restores MIN_DISTANCE off Map', () => {
    const s = headlessScene({ dims: 2, reducedMotion: true });
    expect(MAP_MIN_DISTANCE).toBeLessThan(0.01);
    expect(s.controls.minDistance).toBe(MIN_DISTANCE);
    s.setOptions({ mapMode: true });
    expect(s.controls.minDistance).toBe(MAP_MIN_DISTANCE);
    s.setOptions({ mapMode: false });
    expect(s.controls.minDistance).toBe(MIN_DISTANCE);
  });

  it('hides folded cluster stars while keeping representative & ring stars visible, and opens/closes a spot of 5,000', () => {
    const n = 5001;
    const pos = new Float32Array(n * 3);
    const cx = xOfLon(20.0);
    const cy = yOfLat(30.0);
    for (let i = 0; i < 5000; i += 1) {
      pos[i * 3] = cx;
      pos[i * 3 + 1] = cy;
    }
    // One ring photo outside the map.
    pos[5000 * 3] = 100;
    pos[5000 * 3 + 1] = 0;

    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    feed(s, { positions: pos, colors: new Float32Array(n * 3).fill(1), sizes: new Float32Array(n).fill(1) });
    s.camera.position.set(cx, cy, 0.5);
    s.controls.target.set(cx, cy, 0);
    s.camera.lookAt(cx, cy, 0);
    s.stepMap();
    s.stepAlpha(1 / 60);

    expect(s.mapClusters.clusters).toHaveLength(1);
    const cl = s.mapClusters.clusters[0];
    expect(cl.count).toBe(5000);
    expect(s.alpha[cl.index]).toBe(1); // representative star stays visible until its photo arrives
    expect(s.alpha[5000]).toBe(1); // ring photo stays bright at alpha 1 (not dimmed to DIM_ALPHA!)
    const other = cl.index === 0 ? 1 : 0;
    expect(s.alpha[other]).toBe(0); // folded stars hidden (no white additive blob!)

    // Open the 5,000-photo spot: every member gets a unique fanned-out coordinate.
    const events = [];
    s.onOpenedSpot((c) => events.push(c));
    const opened = s.openMapSpot(cl.members, cl.wx, cl.wy);
    expect(opened).toBe(5000);
    expect(events).toEqual([5000]);
    const unique = new Set();
    for (let i = 0; i < 5000; i += 1) unique.add(`${s.to[i * 3]},${s.to[i * 3 + 1]}`);
    expect(unique.size).toBe(5000);

    // Close the spot: every photo returns to its exact true coordinate.
    s.closeMapSpot();
    expect(events).toEqual([5000, 0]);
    for (let i = 0; i < 5000; i += 1) {
      expect(s.to[i * 3]).toBeCloseTo(cx, 5);
      expect(s.to[i * 3 + 1]).toBeCloseTo(cy, 5);
    }
  });

  /** A map scene with `n` photos scattered `spread` world units around one town, the camera `dist` above it. */
  function townScene(n, spread, dist) {
    const pos = new Float32Array(n * 3);
    const cx = xOfLon(10.0);
    const cy = yOfLat(20.0);
    const r = makeRng(5);
    for (let i = 0; i < n; i += 1) {
      pos[i * 3] = cx + (r() - 0.5) * spread;
      pos[i * 3 + 1] = cy + (r() - 0.5) * spread;
    }
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    feed(s, { positions: pos, colors: new Float32Array(n * 3).fill(1), sizes: new Float32Array(n).fill(1) });
    viewMatrixFor(s, cx, cy, dist);
    s.stepMap();
    return s;
  }

  it('a cluster click zooms in from a close view, never out', () => {
    const s = townScene(60, 0.02, 3);
    const cl = s.mapClusters.clusters.find((c) => c.count >= 2);
    expect(cl).toBeTruthy();
    expect(cl.singleSpot).toBeFalsy();
    s.zoomToMapCluster(cl.members);
    const d = s.cameraDistance();
    expect(d).toBeLessThanOrEqual(1);
    expect(d).toBeGreaterThanOrEqual(MAP_MIN_DISTANCE * 2 - 1e-12);
  });

  it('pick() never returns a photo that a cluster stands in for', () => {
    const s = townScene(10, 0.03, 3);
    const { hiddenSet } = s.mapClusters;
    const hidden = [];
    for (let i = 0; i < 10; i += 1) if (hiddenSet[i]) hidden.push(i);
    expect(hidden.length).toBeGreaterThan(0);
    for (const h of hidden) {
      const p = s.project(s.positionOf(h));
      const got = s.pick(p.x, p.y);
      expect(got === null || !hiddenSet[got]).toBe(true);
      const brute = s.pickBrute(p.x, p.y);
      expect(brute === null || !hiddenSet[brute]).toBe(true);
    }
  });

  it('selects cluster & single photo quads directly in mapMode', async () => {
    const n = 5;
    const pos = new Float32Array(n * 3);
    const cx = xOfLon(20.0);
    const cy = yOfLat(30.0);
    for (let i = 0; i < 4; i += 1) {
      pos[i * 3] = cx;
      pos[i * 3 + 1] = cy;
    }
    pos[4 * 3] = xOfLon(36);
    pos[4 * 3 + 1] = yOfLat(30.0);
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    feed(s, { positions: pos, colors: new Float32Array(n * 3).fill(1), sizes: new Float32Array(n).fill(1) });
    s.setPhotos('20260101T000000Z-abcdef', {
      decoder: { decode: async () => ({ w: 128, h: 128, data: new Uint8Array(87380) }), close() {} },
      fetch: async (_url, init) => {
        const { indices } = JSON.parse(init.body);
        const out = new DataView(new ArrayBuffer(8 + indices.length * 13));
        [0x43, 0x45, 0x4c, 0x4c].forEach((b, k) => out.setUint8(k, b));
        out.setUint16(4, 1, true);
        out.setUint16(6, indices.length, true);
        indices.forEach((index, k) => {
          out.setUint32(8 + k * 13, index, true);
          out.setUint32(16 + k * 13, 1, true);
        });
        return new Response(out.buffer);
      },
    });
    s.camera.position.set(xOfLon(28), cy, 100);
    s.controls.target.set(xOfLon(28), cy, 0);
    s.camera.lookAt(xOfLon(28), cy, 0);
    s.stepMap();
    s.photos.look(s);
    expect(s.photos.wanted.size).toBe(2);
    const sizes = [...s.photos.wanted.values()].sort((a, b) => a - b);
    expect(sizes).toEqual([MAP_SINGLE_PHOTO_PX, MAP_CLUSTER_PHOTO_PX]);
  });

  it('still selects opened-spot photo quads at MAP_MIN_DISTANCE (d < 0.01)', () => {
    const n = 200;
    const pos = new Float32Array(n * 3);
    const cx = xOfLon(20.0);
    const cy = yOfLat(30.0);
    for (let i = 0; i < n; i += 1) {
      pos[i * 3] = cx;
      pos[i * 3 + 1] = cy;
    }
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    feed(s, { positions: pos, colors: new Float32Array(n * 3).fill(1), sizes: new Float32Array(n).fill(1) });
    s.setPhotos('20260101T000000Z-abcdef', {
      decoder: { decode: async () => ({ w: 128, h: 128, data: new Uint8Array(87380) }), close() {} },
      fetch: async () => new Response(new ArrayBuffer(8)),
    });
    s.camera.position.set(cx, cy, MAP_MIN_DISTANCE);
    s.controls.target.set(cx, cy, 0);
    s.camera.lookAt(cx, cy, 0);
    s.updateDepthRange();
    s.stepMap();
    const cl = s.mapClusters.clusters[0];
    s.openMapSpot(cl.members, cl.wx, cl.wy);
    s.stepMap();
    s.photos.look(s);
    expect(s.photos.wanted.size).toBeGreaterThan(50);
  });
});

describe('Map: zooming on into a crowded spot', () => {
  /** 1,200 photos within GPS noise (about ±1 m) of one spot, 300 around the town, the camera at the closest zoom. */
  function homeScene() {
    const home = 1200;
    const n = home + 300;
    const cx = xOfLon(10.0);
    const cy = yOfLat(20.0);
    const r = makeRng(128);
    const pos = new Float32Array(n * 3);
    for (let i = 0; i < n; i += 1) {
      const spread = i < home ? 0.00001 : 0.05;
      pos[i * 3] = cx + (r() - 0.5) * spread;
      pos[i * 3 + 1] = cy + (r() - 0.5) * spread;
    }
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    feed(s, { positions: pos, colors: new Float32Array(n * 3).fill(1), sizes: new Float32Array(n).fill(1) });
    viewMatrixFor(s, cx, cy, MAP_MIN_DISTANCE);
    s.updateDepthRange();
    s.stepMap();
    const cl = s.mapClusters.clusters.find((c) => c.count >= home);
    return { s, cl, home, true: pos.slice(0, home * 3) };
  }

  /** The median screen distance (CSS px) from each of the first 50 members to its nearest member. */
  function spacingPx(s) {
    const order = s.openedSpot.order;
    const at = order.map((i) => s.project(s.positionOf(i)));
    const out = [];
    for (let a = 0; a < 50; a += 1) {
      let best = Infinity;
      for (let b = 0; b < at.length; b += 1) if (a !== b) best = Math.min(best, Math.hypot(at[a].x - at[b].x, at[a].y - at[b].y));
      out.push(best);
    }
    return out.sort((x, y) => x - y)[25];
  }

  it('at the closest zoom, wheel-in opens the spot without a click, and more wheel-in keeps spreading it', () => {
    const { s, cl, home } = homeScene();
    expect(cl).toBeTruthy();
    expect(s.cameraDistance()).toBeCloseTo(MAP_MIN_DISTANCE, 9);
    const events = [];
    s.onOpenedSpot((c) => events.push(c));
    const x = cl.x + 12;
    const y = cl.y - 8;
    s.zoomByWheel(x, y, -100);
    expect(events).toEqual([home]);
    expect(s.openedSpot.members.size).toBe(home);
    expect(s.cameraDistance()).toBeCloseTo(MAP_MIN_DISTANCE, 9); // the camera stays: the spot opens around the pointer
    const first = spacingPx(s);
    expect(first).toBeGreaterThan(15);
    expect(first).toBeLessThan(40);
    // The sunflower's centre is under the pointer.
    const centre = s.project([s.openedSpot.cx, s.openedSpot.cy, 0]);
    expect(Math.hypot(centre.x - x, centre.y - y)).toBeLessThan(1);

    // Three more notches: the photos move apart (and grow with their spacing), the point under the pointer stays.
    const under = s.planePoint(x, y);
    for (let k = 0; k < 3; k += 1) s.zoomByWheel(x, y, -100);
    const after3 = spacingPx(s);
    expect(after3).toBeGreaterThan(first * 1.8);
    const still = s.project([under.x, under.y, 0]);
    expect(Math.hypot(still.x - x, still.y - y)).toBeLessThan(1);
    expect(s.cameraDistance()).toBeCloseTo(MAP_MIN_DISTANCE, 9);
    // Enough notches: neighbours sit well apart, easy to hover and click one by one.
    for (let k = 0; k < 20; k += 1) s.zoomByWheel(x, y, -100);
    expect(spacingPx(s)).toBeGreaterThan(150);
    const unique = new Set(s.openedSpot.order.map((i) => `${s.to[i * 3]},${s.to[i * 3 + 1]}`));
    expect(unique.size).toBe(home);
    expect(events).toEqual([home]); // opened once
  });

  it('wheel-out shrinks the spot back first, then closes it once the view is twice as wide, photos at their place', () => {
    const { s, cl, home, true: truth } = homeScene();
    const events = [];
    s.onOpenedSpot((c) => events.push(c));
    for (let k = 0; k < 6; k += 1) s.zoomByWheel(cl.x, cl.y, -100);
    expect(s.openedSpot.spread).toBeGreaterThan(2);
    // Out: the spread goes back before the camera moves.
    s.zoomByWheel(cl.x, cl.y, 100);
    expect(s.cameraDistance()).toBeCloseTo(MAP_MIN_DISTANCE, 9);
    // Four notches undo the other four spreads, the fifth moves the camera.
    for (let k = 0; k < 5; k += 1) s.zoomByWheel(cl.x, cl.y, 100);
    expect(s.openedSpot.spread).toBe(1);
    expect(s.cameraDistance()).toBeGreaterThan(MAP_MIN_DISTANCE);
    s.stepMap();
    expect(s.openedSpot).not.toBe(null); // still smaller than twice the opening distance
    for (let k = 0; k < 6 && s.openedSpot; k += 1) {
      s.zoomByWheel(cl.x, cl.y, 100);
      s.stepMap();
    }
    expect(s.openedSpot).toBe(null);
    expect(s.cameraDistance()).toBeGreaterThan(MAP_MIN_DISTANCE * 2);
    expect(events).toEqual([home, 0]);
    for (let i = 0; i < home; i += 1) {
      expect(s.to[i * 3]).toBe(truth[i * 3]);
      expect(s.to[i * 3 + 1]).toBe(truth[i * 3 + 1]);
    }
    // Back in to the closest zoom and on: it opens again.
    for (let k = 0; k < 12; k += 1) {
      s.zoomByWheel(cl.x, cl.y, -100);
      s.stepMap();
    }
    expect(events).toEqual([home, 0, home]);
  });

  it('above the closest zoom the wheel zooms the camera and opens nothing', () => {
    const { s, cl } = homeScene();
    viewMatrixFor(s, cl.wx, cl.wy, MAP_MIN_DISTANCE * 20);
    s.stepMap();
    const c = s.mapClusters.clusters.find((q) => q.count >= 1200);
    s.zoomByWheel(c.x, c.y, -100);
    expect(s.openedSpot).toBe(null);
    expect(s.cameraDistance()).toBeLessThan(MAP_MIN_DISTANCE * 20);
  });

  it('a cluster that holds a search hit shows that hit as its photo, larger', () => {
    const { s, cl } = homeScene();
    const hit = cl.members[37];
    s.setEmphasis([hit], { photos: true });
    s.stepMap();
    s.photos.cells = { want() {} };
    s.photos.look(s);
    const c = s.mapClusters.clusters.find((q) => q.count >= 1200);
    expect(c.index).toBe(hit);
    expect(s.photos.wanted.get(hit)).toBeGreaterThan(MAP_CLUSTER_PHOTO_PX * 1.5);
    s.setEmphasis([hit]);
    s.stepMap();
    s.photos.look(s);
    expect(s.photos.wanted.get(hit)).toBe(MAP_CLUSTER_PHOTO_PX);
  });
});

describe('clustering equivalence and stepMap throttling', () => {
  function refHash01(i) {
    let h = Math.imul(i + 1, 0x9e3779b1) ^ 0x85ebca6b;
    h ^= h >>> 15;
    h = Math.imul(h, 0x2c1b3c6d);
    h ^= h >>> 12;
    return (h >>> 0) / 4294967296;
  }

  /** Original template-string/Map implementation kept in the test to verify exact equivalence. */
  function referenceBuildMapClusters({
    pos,
    mask,
    matrix: m,
    proj,
    dist,
    width,
    height,
    emphasis = null,
    skip = null,
    cellPx = MAP_CLUSTER_CELL_PX,
    mergePx = MAP_CLUSTER_MERGE_PX,
    allOnMap = false,
  }) {
    const n = mask.length;
    const memberSet = new Uint8Array(n);
    const pxPerWorld = proj / Math.max(0.0001, dist);
    const cellWorld = snapCellSize(cellPx / pxPerWorld);
    const invCell = 1 / cellWorld;
    const pad = Math.max(cellPx, MAP_CLUSTER_PHOTO_PX);
    const buckets = new Map();
    for (let i = 0; i < n; i += 1) {
      if (!mask[i]) continue;
      if (skip && skip.has(i)) continue;
      const x = pos[i * 3];
      const y = pos[i * 3 + 1];
      if (!isOnMap(x, y)) continue;
      if (!allOnMap) {
        const z = pos[i * 3 + 2];
        const d = m[3] * x + m[7] * y + m[11] * z + m[15];
        if (!(d > 0)) continue;
        const sx = (((m[0] * x + m[4] * y + m[8] * z + m[12]) / d) * 0.5 + 0.5) * width;
        const sy = ((-(m[1] * x + m[5] * y + m[9] * z + m[13]) / d) * 0.5 + 0.5) * height;
        if (sx < -pad || sy < -pad || sx > width + pad || sy > height + pad) continue;
      }
      const key = `${Math.floor(x * invCell)},${Math.floor(y * invCell)}`;
      let b = buckets.get(key);
      if (!b) {
        b = { members: [], hits: 0, minX: x, maxX: x, minY: y, maxY: y, spots: new Map() };
        buckets.set(key, b);
      }
      b.members.push(i);
      if (x < b.minX) b.minX = x;
      if (x > b.maxX) b.maxX = x;
      if (y < b.minY) b.minY = y;
      if (y > b.maxY) b.maxY = y;
      const isHit = emphasis !== null && emphasis[i] === 1;
      if (isHit) b.hits += 1;
      const sxKey = `${Math.round(x / SAME_SPOT_WORLD)},${Math.round(y / SAME_SPOT_WORLD)}`;
      let sp = b.spots.get(sxKey);
      if (!sp) {
        sp = { count: 0, rep: i, hitRep: isHit ? i : -1 };
        b.spots.set(sxKey, sp);
      } else {
        if (refHash01(i) < refHash01(sp.rep)) sp.rep = i;
        if (isHit && (sp.hitRep < 0 || refHash01(i) < refHash01(sp.hitRep))) sp.hitRep = i;
      }
      sp.count += 1;
    }
    const raw = [];
    for (const [key, b] of buckets) {
      let bestSpot = null;
      let bestHitSpot = null;
      for (const sp of b.spots.values()) {
        if (!bestSpot || sp.count > bestSpot.count || (sp.count === bestSpot.count && sp.rep < bestSpot.rep)) {
          bestSpot = sp;
        }
        if (sp.hitRep >= 0) {
          if (!bestHitSpot || sp.count > bestHitSpot.count || (sp.count === bestHitSpot.count && sp.hitRep < bestHitSpot.hitRep)) {
            bestHitSpot = sp;
          }
        }
      }
      const chosen = bestHitSpot ?? bestSpot;
      const rep = chosen.hitRep >= 0 ? chosen.hitRep : chosen.rep;
      const wx = pos[rep * 3];
      const wy = pos[rep * 3 + 1];
      const wz = pos[rep * 3 + 2];
      const d = m[3] * wx + m[7] * wy + m[11] * wz + m[15];
      const x = (((m[0] * wx + m[4] * wy + m[8] * wz + m[12]) / d) * 0.5 + 0.5) * width;
      const y = ((-(m[1] * wx + m[5] * wy + m[9] * wz + m[13]) / d) * 0.5 + 0.5) * height;
      raw.push({
        key,
        index: rep,
        count: b.members.length,
        members: b.members,
        hits: b.hits,
        hit: b.hits > 0,
        wx,
        wy,
        wz,
        x,
        y,
        minX: b.minX,
        maxX: b.maxX,
        minY: b.minY,
        maxY: b.maxY,
      });
    }
    raw.sort((a, b) => (b.hit ? 1 : 0) - (a.hit ? 1 : 0) || b.count - a.count || a.index - b.index);
    const merge2 = mergePx * mergePx;
    const clusters = [];
    if (mergePx > 0 && raw.length > 1) {
      const binSize = Math.max(1, mergePx);
      const grid = new Map();
      const gKey = (gx, gy) => (gx + 32768) * 65536 + (gy + 32768);
      for (const c of raw) {
        const gx = Math.floor(c.x / binSize);
        const gy = Math.floor(c.y / binSize);
        let target = null;
        let bestD2 = merge2;
        for (let dy = -1; dy <= 1; dy += 1) {
          for (let dx = -1; dx <= 1; dx += 1) {
            const list = grid.get(gKey(gx + dx, gy + dy));
            if (!list) continue;
            for (const idx of list) {
              const o = clusters[idx];
              const ddx = o.x - c.x;
              const ddy = o.y - c.y;
              const d2 = ddx * ddx + ddy * ddy;
              if (d2 < bestD2) {
                bestD2 = d2;
                target = o;
              }
            }
          }
        }
        if (target) {
          target.count += c.count;
          target.hits += c.hits;
          target.hit = target.hit || c.hit;
          for (let k = 0; k < c.members.length; k += 1) target.members.push(c.members[k]);
          if (c.minX < target.minX) target.minX = c.minX;
          if (c.maxX > target.maxX) target.maxX = c.maxX;
          if (c.minY < target.minY) target.minY = c.minY;
          if (c.maxY > target.maxY) target.maxY = c.maxY;
        } else {
          const idx = clusters.length;
          clusters.push(c);
          const k = gKey(gx, gy);
          let list = grid.get(k);
          if (!list) grid.set(k, (list = []));
          list.push(idx);
        }
      }
    } else {
      clusters.push(...raw);
    }
    for (const c of clusters) {
      c.singleSpot = Math.hypot(c.maxX - c.minX, c.maxY - c.minY) <= SAME_SPOT_WORLD * 1.5;
      if (c.count >= 2) {
        for (let k = 0; k < c.members.length; k += 1) memberSet[c.members[k]] = 1;
      }
    }
    return { clusters, memberSet, cellWorld };
  }

  it('produces identical clusters to the reference algorithm across zooms, hits, filters and skips', () => {
    const rand = makeRng(122);
    const n = 4500;
    const pos = new Float32Array(n * 3);
    const mask = new Uint8Array(n);
    const emphasis = new Uint8Array(n);
    const skip = new Set();
    const hubs = [
      [10.0, 20.0],
      [-73.98, 40.75],
      [13.4, 52.52],
      [-3.7, 40.42],
    ];
    for (let i = 0; i < n; i += 1) {
      mask[i] = i % 7 === 0 ? 0 : 1;
      if (i % 53 === 0) emphasis[i] = 1;
      if (i < 40) skip.add(i);
      if (i < 1500) {
        const [lon, lat] = hubs[i % hubs.length];
        pos[i * 3] = xOfLon(lon);
        pos[i * 3 + 1] = yOfLat(lat);
      } else if (i < 1700) {
        // Points right around cell boundaries (including negative coordinates).
        pos[i * 3] = (i % 2 === 0 ? 1 : -1) * (i % 3 === 0 ? 1e-6 : 0.00005);
        pos[i * 3 + 1] = (i % 4 < 2 ? 1 : -1) * 0.00005;
      } else if (i < 4200) {
        pos[i * 3] = xOfLon((rand() - 0.5) * 340);
        pos[i * 3 + 1] = yOfLat((rand() - 0.5) * 140);
      } else {
        const a = rand() * Math.PI * 2;
        pos[i * 3] = Math.cos(a) * 100;
        pos[i * 3 + 1] = Math.sin(a) * 100;
      }
    }
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    const views = [
      [xOfLon(10), yOfLat(25), 110],
      [xOfLon(8), yOfLat(49), 22],
      [xOfLon(10.0), yOfLat(20.0), 0.15],
      [xOfLon(10.0), yOfLat(20.0), 0.002],
      [xOfLon(10.0), yOfLat(20.0), 1e-8], // exercises overflow bucket keys
    ];
    for (const [x, y, dist] of views) {
      const matrix = viewMatrixFor(s, x, y, dist);
      const args = {
        pos,
        mask,
        matrix,
        proj: s.projection(),
        dist,
        width: s.width,
        height: s.height,
        emphasis,
        skip,
      };
      const got = buildMapClusters(args);
      const expected = referenceBuildMapClusters(args);
      expect(got.cellWorld).toBe(expected.cellWorld);
      expect(got.memberSet).toEqual(expected.memberSet);
      expect(got.clusters).toEqual(expected.clusters);
    }
    // Check that returned memberSet/members are not aliased across consecutive calls.
    const m = viewMatrixFor(s, xOfLon(10), yOfLat(25), 110);
    const first = buildMapClusters({ pos, mask, matrix: m, proj: s.projection(), dist: 110, width: s.width, height: s.height });
    const firstMembers = first.clusters[0].members.slice();
    const firstSet = first.memberSet.slice();
    const second = buildMapClusters({ pos, mask, matrix: m, proj: s.projection(), dist: 110, width: s.width, height: s.height, emphasis });
    expect(first.clusters[0].members).toEqual(firstMembers);
    expect(first.memberSet).toEqual(firstSet);
    expect(second.memberSet).not.toBe(first.memberSet);
  });

  it('throttles stepMap rebuilds while moving, flushes on stop, and rebuilds immediately on zoom/filter/jump', () => {
    const n = 200;
    const pos = new Float32Array(n * 3);
    const cx = xOfLon(10.0);
    const cy = yOfLat(20.0);
    for (let i = 0; i < n; i += 1) {
      pos[i * 3] = cx + ((i % 20) - 10) * 0.05;
      pos[i * 3 + 1] = cy + (Math.floor(i / 20) - 5) * 0.05;
    }
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    feed(s, { positions: pos, colors: new Float32Array(n * 3).fill(1), sizes: new Float32Array(n).fill(1) });

    // Initial build at t = 1000.
    viewMatrixFor(s, cx, cy, 10);
    s.stepMap(1000);
    const v0 = s.mapClustersVersion;
    expect(v0).toBe(1);

    // Small pan (~10 px) 16 ms later at the same zoom step: throttled (no rebuild).
    const pxPerWorld = s.projection() / 10;
    const dxSmall = 10 / pxPerWorld;
    viewMatrixFor(s, cx + dxSmall, cy, 10);
    s.stepMap(1016);
    expect(s.mapClustersVersion).toBe(v0);

    // Another small pan at t = 32 ms: still throttled.
    viewMatrixFor(s, cx + dxSmall * 2, cy, 10);
    s.stepMap(1032);
    expect(s.mapClustersVersion).toBe(v0);

    // Camera stops at that position at t = 48 ms: flushed immediately.
    s.stepMap(1048);
    expect(s.mapClustersVersion).toBe(v0 + 1);

    // Steady frame after flush: no extra rebuild.
    s.stepMap(1064);
    expect(s.mapClustersVersion).toBe(v0 + 1);

    // Moving continuously past 100 ms rebuilds once the interval elapses.
    viewMatrixFor(s, cx + dxSmall * 3, cy, 10);
    s.stepMap(1100);
    expect(s.mapClustersVersion).toBe(v0 + 1);
    viewMatrixFor(s, cx + dxSmall * 4, cy, 10);
    s.stepMap(1150);
    expect(s.mapClustersVersion).toBe(v0 + 2);

    // Zoom step changing cellWorld rebuilds immediately even 10 ms later.
    viewMatrixFor(s, cx + dxSmall * 4, cy, 5);
    s.stepMap(1160);
    expect(s.mapClustersVersion).toBe(v0 + 3);

    // Large pan (>= 25% viewport) at the same zoom step rebuilds immediately even 10 ms later.
    const dxLarge = (s.width * 0.3) / (s.projection() / 5);
    viewMatrixFor(s, cx + dxSmall * 4 + dxLarge, cy, 5);
    s.stepMap(1170);
    expect(s.mapClustersVersion).toBe(v0 + 4);

    // Filter change rebuilds immediately even 1 ms later.
    const nextMask = s.mask.slice();
    nextMask[0] = 0;
    s.setMask(nextMask);
    s.stepMap(1171);
    expect(s.mapClustersVersion).toBe(v0 + 5);
  });

  it('rejects NaN coordinates as off-map', () => {
    const pos = new Float32Array([
      NaN, yOfLat(20.0), 0,
      xOfLon(10.0), NaN, 0,
      xOfLon(10.0), yOfLat(20.0), 0,
    ]);
    const mask = new Uint8Array([1, 1, 1]);
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    const m = viewMatrixFor(s, xOfLon(10.0), yOfLat(20.0), 2);
    const res = buildMapClusters({
      pos,
      mask,
      matrix: m,
      proj: s.projection(),
      dist: 2,
      width: s.width,
      height: s.height,
      allOnMap: true,
    });
    expect(res.clusters).toHaveLength(1);
    expect(res.clusters[0].count).toBe(1);
    expect(res.clusters[0].index).toBe(2);
  });

  it('reprojects cached cluster screen coords while stepMap throttles rebuilds', () => {
    const n = 20;
    const pos = new Float32Array(n * 3);
    const cx = xOfLon(10.0);
    const cy = yOfLat(20.0);
    for (let i = 0; i < n; i += 1) {
      pos[i * 3] = cx;
      pos[i * 3 + 1] = cy;
    }
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    feed(s, { positions: pos, colors: new Float32Array(n * 3).fill(1), sizes: new Float32Array(n).fill(1) });
    viewMatrixFor(s, cx, cy, 10);
    s.stepMap(1000);
    const v0 = s.mapClustersVersion;
    const c0 = s.mapClusters.clusters[0];
    const c0x = c0.x;
    const c0y = c0.y;
    expect(c0x).toBeCloseTo(s.width / 2, 1);

    // Small pan (70 px right, > SPOT_WHEEL_REACH_PX) 16 ms later: throttled (no rebuild),
    // yet c.x/c.y and mapClusterNear reflect the new camera position immediately.
    const pxPerWorld = s.projection() / 10;
    const dx = 70 / pxPerWorld;
    viewMatrixFor(s, cx + dx, cy, 10);
    s.stepMap(1016);
    expect(s.mapClustersVersion).toBe(v0);
    const c1 = s.mapClusters.clusters[0];
    expect(c1.x).toBeCloseTo(c0x - 70, 1);
    expect(c1.y).toBeCloseTo(c0y, 1);
    expect(s.mapClusterNear(c0x, c0y)).toBe(null);
    expect(s.mapClusterNear(c1.x, c1.y)).toBe(c1);
  });
});

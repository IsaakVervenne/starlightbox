import { describe, expect, it } from 'vitest';
import { feed, headlessScene } from './headless.js';
import {
  MAP_CLUSTER_HIDE_SHOW,
  MAX_QUADS,
  QUAD_ABS_MAX_PX,
  QUAD_KEEP_PX,
  QUAD_MAX_PX,
  QUAD_MIN_PX,
  QUAD_WORLD,
  UPLOAD_BUDGET_MS,
  photoLight,
  selectQuads,
} from './photoQuads.js';
import { DIM_ALPHA, DRIFT, PHOTO_PIXEL_RATIO } from './scene.js';

const VERSION = '20260101T000000Z-abcdef';
const flush = () => new Promise((done) => setTimeout(done, 0));

function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), a | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** The api.md §8.2 answer with one byte per cell: the fake decoder below does not read it. */
function okBody(indices) {
  const out = new DataView(new ArrayBuffer(8 + indices.length * 13));
  [0x43, 0x45, 0x4c, 0x4c].forEach((b, k) => out.setUint8(k, b));
  out.setUint16(4, 1, true);
  out.setUint16(6, indices.length, true);
  indices.forEach((index, k) => {
    out.setUint32(8 + k * 13, index, true);
    out.setUint32(16 + k * 13, 1, true);
  });
  return out.buffer;
}

/** A scene with `positions` ([x, y, z] each), photos of w × h from a fake API, and the camera at `eye` looking at `at`. */
function photoScene(positions, { w = 128, h = 128, eye, at = [0, 0, 0], ...options } = {}) {
  const s = headlessScene({ reducedMotion: true, ...options });
  const n = positions.length;
  feed(s, { positions: Float32Array.from(positions.flat()), colors: new Float32Array(n * 3).fill(1), sizes: new Float32Array(n).fill(1) });
  const log = { fetched: [], uploads: 0, ratio: 1 };
  s.renderer.copyTextureToTexture = () => {
    log.uploads += 1;
  };
  s.renderer.getPixelRatio = () => log.ratio;
  s.renderer.setPixelRatio = (r) => {
    log.ratio = r;
  };
  const data = new Uint8Array(87380);
  s.setPhotos(VERSION, {
    decoder: { decode: async () => ({ w, h, data }), close() {} },
    fetch: async (_url, init) => {
      const { indices } = JSON.parse(init.body);
      log.fetched.push(...indices);
      return new Response(okBody(indices));
    },
  });
  const look = (from, to = at) => {
    s.camera.position.set(...from);
    s.controls.target.set(...to);
    s.camera.lookAt(...to);
    s.updateDepthRange();
    s.dirty = true;
  };
  const frames = async (count = 1, dt = 1 / 60) => {
    for (let k = 0; k < count; k += 1) {
      s.stepPhotos(dt);
      s.stepAlpha(dt);
      await flush();
    }
  };
  look(eye);
  return { s, log, look, frames };
}

const drawn = (s) => s.photos.rects.map((r) => r.index);

describe('selectQuads', () => {
  const cloud = (n, seed, flat, spread) => {
    const r = rng(seed);
    const pos = new Float32Array(n * 3);
    for (let i = 0; i < n; i += 1) pos.set([(r() - 0.5) * spread, (r() - 0.5) * spread, flat ? 0 : (r() - 0.5) * spread], i * 3);
    return pos;
  };
  const viewOf = (s, pos, mask, covered = new Uint8Array(mask.length)) => {
    s.camera.updateMatrixWorld();
    const matrix = s.camera.projectionMatrix.clone().multiply(s.camera.matrixWorldInverse);
    return { pos, mask, covered, matrix: matrix.elements, eye: s.camera.position, proj: s.projection(), width: s.width, height: s.height };
  };

  /** A 2D sunflower matching clusters.js fillBall (f^0.8 + radial/angle jitter), radius `r` around origin. */
  const sunflower = (count, radius, seed = 42) => {
    const r = rng(seed);
    const golden = Math.PI * (3 - Math.sqrt(5));
    const pos = new Float32Array(count * 3);
    for (let k = 0; k < count; k += 1) {
      const f = (k + 0.5) / count;
      const rad = radius * Math.pow(f, 0.8) * (0.94 + r() * 0.12);
      const a = k * golden + (r() - 0.5) * 0.35;
      pos.set([Math.cos(a) * rad, Math.sin(a) * rad, 0], k * 3);
    }
    return pos;
  };

  it.each([
    [1500, 1000],
    [2560, 1440],
  ])('Clusters 2D: >= 95 %% of a 400-photo sunflower filling view height are thumbnails, including the middle (%ix%i)', (width, height) => {
    const count = 400;
    const radius = 4.6; // ~radius of a 400-photo cluster in a 50k Clusters 2D layout
    const pos = sunflower(count, radius, 11);
    const mask = new Uint8Array(count).fill(1);
    const s = headlessScene({ width, height, dims: 2, reducedMotion: true });
    // Cluster fills 82 % of viewport height (FOV 45°).
    const dist = (radius * 2 * 1.2071) / 0.82;
    s.camera.position.set(0, 0, dist);
    s.camera.lookAt(0, 0, 0);
    const got = selectQuads(viewOf(s, pos, mask));
    expect(got.length / count).toBeGreaterThanOrEqual(0.95);
    const chosen = new Set(got.map((q) => q.index));
    const innerHits = Array.from({ length: 50 }, (_, k) => (chosen.has(k) ? 1 : 0)).reduce((a, b) => a + b, 0);
    expect(innerHits / 50).toBeGreaterThanOrEqual(0.95);
  });

  it('gives no photo from afar at default, and spreads > 1,024 candidates evenly across the view at every slider value', () => {
    const s = headlessScene({ dims: 2, reducedMotion: true });
    const pos = cloud(5000, 3, true, 40);
    const mask = new Uint8Array(5000).fill(1);
    s.camera.position.set(0, 0, 300);
    s.camera.lookAt(0, 0, 0);
    expect(selectQuads(viewOf(s, pos, mask))).toEqual([]);

    // 60 × 40 grid = 2,400 points spread across the entire canvas (spacing ~25 px).
    const grid = new Float32Array(2400 * 3);
    for (let i = 0; i < 2400; i += 1) grid.set([(i % 60) - 29.5, Math.floor(i / 60) - 19.5, 0], i * 3);
    s.camera.position.set(0, 0, s.projection() / 25);
    const view = viewOf(s, grid, new Uint8Array(2400).fill(1));

    // Cap holds across all slider extremes.
    for (const show of [0.4, 1.0, 2.8]) {
      for (const sizeScale of [0.5, 1.0, 2.0]) {
        const got = selectQuads(view, MAX_QUADS, { show, sizeScale });
        expect(got.length).toBeLessThanOrEqual(MAX_QUADS);
        if (show >= 1.0) expect(got).toHaveLength(MAX_QUADS);
      }
    }

    // At default, 1,024 selected photos cover every cell of a 4×4 viewport grid (not clustered at center or edge).
    const got = selectQuads(view);
    const cells = new Array(16).fill(0);
    for (const { index } of got) {
      const p = s.project([grid[index * 3], grid[index * 3 + 1], 0]);
      const cx = Math.min(3, Math.max(0, Math.floor((p.x / s.width) * 4)));
      const cy = Math.min(3, Math.max(0, Math.floor((p.y / s.height) * 4)));
      cells[cy * 4 + cx] += 1;
    }
    expect(Math.min(...cells)).toBeGreaterThan(25);
    expect(Math.max(...cells)).toBeLessThan(110);
  });

  it('does not flicker when zooming or panning slowly back and forth at the limit', () => {
    const s = headlessScene({ dims: 2, reducedMotion: true });
    // Zoom hysteresis: cross the world-size threshold (QUAD_MIN_PX = 22 px) then nudge back out slightly.
    const pairPos = new Float32Array([0, 0, 0, 3, 0, 0]);
    const pairMask = new Uint8Array([1, 1]);
    const enterDist = (QUAD_WORLD * s.projection()) / (QUAD_MIN_PX + 0.5);
    const nudgeOutDist = (QUAD_WORLD * s.projection()) / (QUAD_KEEP_PX + 1.0);
    const covered = new Uint8Array(2);
    s.camera.position.set(0, 0, enterDist);
    s.camera.lookAt(0, 0, 0);
    const entered = selectQuads(viewOf(s, pairPos, pairMask, covered));
    expect(entered.length).toBeGreaterThan(0);
    for (const q of entered) covered[q.index] = 1;
    // Oscillate gently between enterDist and nudgeOutDist: covered photos stay selected every step.
    for (let step = 0; step < 6; step += 1) {
      s.camera.position.set(0, 0, step % 2 === 0 ? nudgeOutDist : enterDist);
      const now = selectQuads(viewOf(s, pairPos, pairMask, covered));
      const set = new Set(now.map((q) => q.index));
      for (const q of entered) expect(set.has(q.index)).toBe(true);
    }

    // Pan stability over > 1,024 candidates: small pan back and forth keeps covered photos in place.
    const grid = new Float32Array(2400 * 3);
    for (let i = 0; i < 2400; i += 1) grid.set([(i % 60) - 29.5, Math.floor(i / 60) - 19.5, 0], i * 3);
    const gridMask = new Uint8Array(2400).fill(1);
    const cov = new Uint8Array(2400);
    const z = s.projection() / 25;
    s.camera.position.set(0, 0, z);
    s.camera.lookAt(0, 0, 0);
    const initial = selectQuads(viewOf(s, grid, gridMask, cov));
    expect(initial).toHaveLength(MAX_QUADS);
    for (const q of initial) cov[q.index] = 1;
    const initialSet = new Set(initial.map((q) => q.index));
    for (const dx of [0.3, -0.3, 0.3, 0]) {
      s.camera.position.set(dx, 0, z);
      s.controls.target.set(dx, 0, 0);
      s.camera.lookAt(dx, 0, 0);
      const now = new Set(selectQuads(viewOf(s, grid, gridMask, cov)).map((q) => q.index));
      let kept = 0;
      for (const idx of initialSet) if (now.has(idx)) kept += 1;
      expect(kept / MAX_QUADS).toBeGreaterThanOrEqual(0.98);
    }
  });

  it('photoShow and photoSize sliders change selection and quad sizes at both ends', () => {
    const s = headlessScene({ dims: 2, reducedMotion: true });
    const pos = sunflower(400, 4.6, 5);
    const mask = new Uint8Array(400).fill(1);
    // Mid distance (disc ~275 px wide): show scales monotonically from very few ("Very late") to many ("Very early").
    s.camera.position.set(0, 0, 40);
    s.camera.lookAt(0, 0, 0);
    const viewMid = viewOf(s, pos, mask);
    const late = selectQuads(viewMid, MAX_QUADS, { show: 0.4 });
    const mid = selectQuads(viewMid, MAX_QUADS, { show: 1.0 });
    const early = selectQuads(viewMid, MAX_QUADS, { show: 2.8 });
    expect(late.length).toBeLessThan(mid.length);
    expect(mid.length).toBeLessThan(early.length);
    expect(early.length).toBeGreaterThan(20);

    // Close up: sizeScale scales quad sizes cleanly at both ends (and above 128 px for isolated photos).
    const pair = new Float32Array([0, 0, 0, 5, 0, 0]);
    const pairMask = new Uint8Array([1, 1]);
    s.camera.position.set(0, 0, 10);
    s.camera.lookAt(0, 0, 0);
    const viewClose = viewOf(s, pair, pairMask);
    const small = selectQuads(viewClose, MAX_QUADS, { sizeScale: 0.5 })[0].size;
    const normal = selectQuads(viewClose, MAX_QUADS, { sizeScale: 1.0 })[0].size;
    const large = selectQuads(viewClose, MAX_QUADS, { sizeScale: 2.0 })[0].size;
    expect(small).toBeLessThan(normal);
    expect(large).toBeGreaterThan(normal);
    expect(large).toBeLessThanOrEqual(QUAD_ABS_MAX_PX);
  });
});

describe('photos instead of stars', () => {
  // Two photos 1 unit apart: 120.7 px in a window 1000 px high from 10 units away.
  const pair = [[0, 0, 0], [1, 0, 0]];

  it('a star stays a star until its picture is there; zooming out gives it back', async () => {
    const { s, log, look, frames } = photoScene(pair, { dims: 2, eye: [0, 0, 10] });
    s.stepPhotos(1 / 60);
    s.stepAlpha(1 / 60);
    expect(drawn(s)).toEqual([]);
    expect([...s.alpha]).toEqual([1, 1]);
    await frames(3);
    expect(drawn(s)).toEqual([0, 1]);
    expect([...s.alpha]).toEqual([0, 0]);
    expect(s.photos.rects[0].size).toBeCloseTo(QUAD_MAX_PX, 3);
    expect(log.uploads).toBe(16); // two photos, eight levels each
    look([0, 0, 200]);
    await frames(2);
    expect(drawn(s)).toEqual([]);
    expect([...s.alpha]).toEqual([1, 1]);
  });

  it('crossfades with normal motion: the star goes as the photo comes', async () => {
    const { s, look, frames } = photoScene(pair, { dims: 2, eye: [0, 0, 10], reducedMotion: false });
    await frames(6);
    const half = s.photos.rects[0].fade;
    expect(half).toBeGreaterThan(0);
    expect(half).toBeLessThan(1);
    expect(s.alpha[0]).toBeLessThan(1);
    await frames(90);
    expect(s.photos.rects[0].fade).toBe(1);
    expect(s.alpha[0]).toBe(0);
    expect(s.photos.active).toBe(false); // nothing left to draw for
    look([0, 0, 200]);
    await frames(1);
    expect(s.pick(s.photos.rects[0].x, s.photos.rects[0].y)).not.toBe(null);
    await frames(90);
    expect(s.photos.count).toBe(0);
  });

  it('draws each photo in its own aspect ratio', async () => {
    const { s, frames } = photoScene(pair, { dims: 2, eye: [0, 0, 10], w: 128, h: 72 });
    await frames(3);
    const { w, h, size } = s.photos.rects[0];
    expect(w).toBeCloseTo(size, 6);
    expect(w / h).toBeCloseTo(128 / 72, 6);
    const [sx, sy] = [s.photos.mesh.instanceMatrix.array[0], s.photos.mesh.instanceMatrix.array[5]];
    expect(sx / sy).toBeCloseTo(128 / 72, 5);
  });

  it('a hidden star has no photo, and stars are stars while they fly to another form', async () => {
    const { s, frames } = photoScene(pair, { dims: 2, eye: [0, 0, 10] });
    await frames(3);
    s.setMask(Uint8Array.from([1, 0]));
    await frames(1);
    expect(drawn(s)).toEqual([0]);
    s.transition = { start: 0, duration: 1000, stagger: 0 };
    s.dirty = true;
    await frames(1);
    expect(drawn(s)).toEqual([]);
  });

  it('settles the drift and the breathing while photos are drawn', async () => {
    const { s, frames } = photoScene(pair, { dims: 2, eye: [0, 0, 10], reducedMotion: false });
    expect(s.driftAmp()).toBe(DRIFT);
    await frames(3);
    for (let t = 0; t < 4000; t += 16) s.stepTime(s.t0 + t, 0.016);
    expect(s.driftAmp()).toBeLessThan(DRIFT * 0.001);
    expect(Math.abs(s.breath - 1)).toBeLessThan(1e-5);
  });

  it('caps the pixel ratio at 1.5 only while photos are drawn', async () => {
    const { s, log, look, frames } = photoScene(pair, { dims: 2, eye: [0, 0, 200] });
    log.ratio = 2;
    s.pixelRatio = 2;
    await frames(2);
    expect(log.ratio).toBe(2);
    look([0, 0, 10]);
    await frames(3);
    expect(log.ratio).toBe(PHOTO_PIXEL_RATIO);
    expect(s.material.uniforms.uPixelRatio.value).toBe(PHOTO_PIXEL_RATIO);
    look([0, 0, 200]);
    await frames(2);
    expect(log.ratio).toBe(2);
  });
});

describe('the pictures in the pool', () => {
  it('holds at most 1,024, and fetches nothing again that is still there', async () => {
    // 120 × 40 photos, 2 units apart: the camera sees about 30 × 20 of them at a time and slides along.
    const n = 4800;
    const places = Array.from({ length: n }, (_, i) => [(i % 120) * 2, Math.floor(i / 120) * 2, 0]);
    const { s, log, look, frames } = photoScene(places, { dims: 2, eye: [20, 40, 45], at: [20, 40, 0] });
    const { pool } = s.photos;
    let most = 0;
    const visit = async (x) => {
      look([x, 40, 45], [x, 40, 0]);
      for (let k = 0; k < 60; k += 1) {
        const had = new Set(pool.layers.keys());
        const before = log.fetched.length;
        await frames(1);
        for (const i of log.fetched.slice(before)) expect(had.has(i)).toBe(false);
        most = Math.max(most, pool.size);
        expect(new Set(pool.layers.values()).size).toBe(pool.size); // no two photos in one layer
      }
      expect(s.photos.count).toBe(s.photos.wanted.size); // every wanted photo is there
    };
    await visit(20);
    const first = log.fetched.length;
    expect(first).toBeGreaterThan(300);
    expect(new Set(log.fetched).size).toBe(first);
    await visit(22);
    await visit(20); // back: all of it is still in the pool
    const again = log.fetched.length;
    await visit(22);
    expect(log.fetched).toHaveLength(again);
    for (const x of [80, 140, 200]) await visit(x);
    expect(log.fetched.length).toBeGreaterThan(1024);
    expect(most).toBe(1024);
    const gone = log.fetched.length;
    await visit(20); // the first ones were the least recently used
    expect(log.fetched.length).toBeGreaterThan(gone);
  });

  it('starts empty again after a lost WebGL context or another snapshot', async () => {
    const { s, log, frames } = photoScene([[0, 0, 0]], { dims: 2, eye: [0, 0, 10] });
    await frames(3);
    s.photos.contextRestored();
    expect(drawn(s)).toEqual([]);
    await frames(3);
    expect(drawn(s)).toEqual([0]);
    expect(log.fetched).toEqual([0, 0]);
    s.setPhotos(null);
    await frames(2);
    expect(drawn(s)).toEqual([]);
    expect([...s.alpha]).toEqual([1]);
  });
});

describe('picking', () => {
  it('a photo wins over the stars, over its whole rectangle and not beyond it', async () => {
    // Point 2 is a star far behind photo 0 (d = 160 so it stays a star), projected under photo 0's corner.
    const { s, frames } = photoScene([[0, 0, 0], [1.2, 0, 0], [4.8, 4.8, -150]], { eye: [0, 0, 10], w: 128, h: 96 });
    const star = s.project([4.8, 4.8, -150]);
    expect(s.pick(star.x, star.y)).toBe(2); // before the pictures came
    await frames(3);
    const photo = s.photos.rects.find((r) => r.index === 0);
    expect(Math.abs(star.x - photo.x)).toBeLessThan(photo.w / 2);
    expect(Math.abs(star.y - photo.y)).toBeLessThan(photo.h / 2);
    expect(s.pick(star.x, star.y)).toBe(0);
    for (const [fx, fy, want] of [[-0.49, -0.49, 0], [0.49, 0.49, 0], [0, 0.51, null], [0, -0.51, null]]) {
      expect(s.pick(photo.x + fx * photo.w, photo.y + fy * photo.h)).toBe(want);
    }
  });

  it('a photo the legend hides, or one whose points start to fly, is not picked before the next frame', async () => {
    const { s, frames } = photoScene([[0, 0, 0], [1, 0, 0]], { dims: 2, eye: [0, 0, 10] });
    await frames(3);
    const photo = s.photos.rects.find((r) => r.index === 1);
    const corner = [photo.x + 0.45 * photo.w, photo.y + 0.45 * photo.h]; // inside the photo, beyond its star's reach
    expect(s.pick(...corner)).toBe(1);
    s.setMask(Uint8Array.from([1, 0]));
    expect(s.pick(...corner)).toBe(null);
    s.setMask(Uint8Array.from([1, 1]));
    s.transition = { start: 0, duration: 1000, stagger: 0 };
    expect(s.pick(...corner)).toBe(null);
  });

  it('in 3D the nearer photo wins where two overlap, whatever their order', async () => {
    // 0.5 units apart on screen; the one behind is 1.5 times as far, so it does not limit the nearer one.
    for (const order of [[0, 1], [1, 0]]) {
      const places = [[0, 0, 2], [0.75, 0, -2]];
      const { s, frames } = photoScene(order.map((k) => places[k]), { eye: [0, 0, 10] });
      await frames(3);
      const near = order.indexOf(0);
      expect(drawn(s)).toEqual([1 - near, near]); // painted back to front
      const [back, front] = s.photos.rects;
      const x = (Math.max(front.x - front.w / 2, back.x - back.w / 2) + front.x + front.w / 2) / 2;
      expect(Math.abs(x - back.x)).toBeLessThan(back.w / 2); // both are under this spot
      expect(s.pick(x, front.y)).toBe(near);
      expect(s.pick(back.x + back.w / 2 - 1, back.y)).toBe(1 - near);
    }
  });

  it('on a flat form the smaller photo lies on top', async () => {
    // 0 and 1 are close together (small); 2 is further away (large) and overlaps 1 at its corner.
    const { s, frames } = photoScene([[0, 0, 0], [0.5, 0, 0], [1.15, 0.65, 0]], { dims: 2, eye: [0, 0, 10] });
    await frames(3);
    const [large, ...small] = s.photos.rects;
    expect(large.index).toBe(2);
    expect(small.map((r) => r.index)).toEqual([0, 1]);
    const one = small[1];
    const x = (large.x - large.w / 2 + one.x + one.w / 2) / 2;
    const y = (large.y + large.h / 2 + one.y - one.h / 2) / 2;
    expect(x).toBeLessThan(one.x + one.w / 2);
    expect(y).toBeGreaterThan(one.y - one.h / 2);
    expect(s.pick(x, y)).toBe(1);
  });

  it('hover and click on a photo report its point', async () => {
    const { s, frames } = photoScene([[0, 0, 0], [1, 0, 0]], { dims: 2, eye: [0, 0, 10] });
    await frames(3);
    s.renderer.domElement.getBoundingClientRect = () => ({ left: 10, top: 20 });
    const got = [];
    s.onHover((i, at, how) => got.push(['hover', i, how]));
    s.onClick((i) => got.push(['click', i]));
    const r = s.photos.rects.find((q) => q.index === 1);
    const spot = { clientX: r.x + r.w * 0.45 + 10, clientY: r.y - r.h * 0.45 + 20, buttons: 0 }; // near a corner: no star there
    s.pointerMove(spot);
    s.down = { x: spot.clientX, y: spot.clientY };
    s.pointerUp(spot);
    expect(got).toEqual([['hover', 1, 'pointer'], ['click', 1]]);
  });

  it('a highlighted photo gets a frame and no star on top; an emphasis dims the other photos', async () => {
    const { s, frames } = photoScene([[0, 0, 0], [1, 0, 0]], { dims: 2, eye: [0, 0, 10] });
    await frames(3);
    s.highlight(1);
    await frames(1);
    const look = s.photos.geometry.attributes.aLook.array;
    expect([look[2], look[3], look[6], look[7]]).toEqual([1, 0, 1, 1]);
    expect(s.hiMesh.visible).toBe(false);
    s.highlight(null);
    s.setEmphasis([0]);
    await frames(1);
    expect(look[2]).toBe(1);
    expect(look[6]).toBeLessThan(DIM_ALPHA);
  });
});

describe('search hits zoomed in', () => {
  /** Nine photos on a flat 3 × 3 grid, 0.9 units (about 130 px) apart, seen from 10 units: all of them photos. */
  const grid = () => {
    const out = [];
    for (let y = -1; y <= 1; y += 1) for (let x = -1; x <= 1; x += 1) out.push([x * 0.9, y * 0.9, 0]);
    return out;
  };
  const rectOf = (s, i) => s.photos.rects.find((r) => r.index === i);

  for (const dims of [2, 3]) {
    it(`a hit's photo is larger than its neighbours and painted after them (${dims}D)`, async () => {
      const { s, frames } = photoScene(grid(), { dims, autoRotate: false, eye: [0, 0, 10] });
      await frames(3);
      const plain = rectOf(s, 4).w;
      expect(s.photos.rects).toHaveLength(9);
      s.setEmphasis([4, 0], { dim: 0.06, photos: true });
      await frames(3);
      const hit = rectOf(s, 4);
      expect(hit.w).toBeGreaterThan(plain * 1.5);
      for (const i of [1, 2, 3, 5, 6, 7, 8]) expect(hit.w).toBeGreaterThan(rectOf(s, i).w * 1.5);
      const order = drawn(s);
      // Hits last (on top), every non-hit before them.
      expect(order.slice(-2).sort()).toEqual([0, 4]);
      // The rest dims as far as the stars: the look's `dim` on screen, which is about 0.005 in linear light.
      const look = s.photos.geometry.attributes.aLook.array;
      const k = order.indexOf(1);
      expect(look[k * 4 + 2]).toBeCloseTo(photoLight(0.06), 9);
      expect(photoLight(0.06)).toBeGreaterThan(0.004);
      expect(photoLight(0.06)).toBeLessThan(0.006);
      expect(look[order.indexOf(4) * 4 + 2]).toBe(1);
      // Over a hit's photo where it covers a neighbour, the hit is picked.
      const n5 = rectOf(s, 5);
      expect(s.pick(hit.x + hit.w / 2 - 2, hit.y)).toBe(4);
      expect(Math.abs(hit.x + hit.w / 2 - 2 - n5.x)).toBeLessThan(n5.w / 2);
    });
  }

  it('the hit stepped to is the largest even in a crowd where a lone hit is larger', async () => {
    // Hit 0 has two close neighbours (small); hit 3 stands alone (large).
    const { s, frames } = photoScene([[0, 0, 0], [0.3, 0, 0], [0, 0.3, 0], [3, 2, 0]], { dims: 2, eye: [0, 0, 10] });
    await frames(3);
    s.setEmphasis([0, 3], { photos: true });
    await frames(3);
    expect(rectOf(s, 0).w).toBeLessThan(rectOf(s, 3).w);
    s.focused = 0;
    s.dirty = true;
    await frames(3);
    expect(rectOf(s, 0).w).toBeGreaterThan(rectOf(s, 3).w * 1.2);
    expect(drawn(s).at(-1)).toBe(0);
  });

  it('the hit stepped to is the largest and the last painted; switched off, every photo is as before', async () => {
    const { s, frames } = photoScene(grid(), { dims: 2, eye: [0, 0, 10] });
    await frames(3);
    const plain = rectOf(s, 4).w;
    s.setEmphasis([4, 0], { photos: true });
    s.focused = 0;
    s.dirty = true;
    await frames(3);
    expect(rectOf(s, 0).w).toBeGreaterThan(rectOf(s, 4).w * 1.2);
    expect(drawn(s).at(-1)).toBe(0);
    s.focused = null;
    s.setEmphasis([4, 0]);
    await frames(3);
    expect(rectOf(s, 4).w).toBeCloseTo(plain, 6);
    const look = s.photos.geometry.attributes.aLook.array;
    expect(look[drawn(s).indexOf(1) * 4 + 2]).toBeLessThan(DIM_ALPHA); // DIM_LIGHT
  });

  it('with `only`, the photo of a non-hit is passed over by pick()', async () => {
    const { s, frames } = photoScene([[0, 0, 0], [1, 0, 0]], { dims: 2, eye: [0, 0, 10] });
    await frames(3);
    const r = rectOf(s, 1);
    const corner = [r.x + 0.45 * r.w, r.y + 0.45 * r.h];
    expect(s.pick(...corner)).toBe(1);
    s.setEmphasis([0], { only: true });
    expect(s.pick(...corner)).toBe(null);
    expect(s.photos.pick(...corner)).toBe(1); // without the filter the photo is there
  });
});

describe('Show photos on Map clusters', () => {
  it('hides cluster photos at the lowest setting, scales them up to Normal, and does not let selectQuads re-add them', () => {
    const clustersCount = 10;
    const n = clustersCount * 3;
    const pos = new Float32Array(n * 3);
    // Spread 10 small clusters across the map so they stay distinct at close zoom.
    for (let c = 0; c < clustersCount; c += 1) {
      const cx = (c - 4.5) * 4;
      for (let k = 0; k < 3; k += 1) {
        const i = c * 3 + k;
        pos[i * 3] = cx;
        pos[i * 3 + 1] = 0;
      }
    }
    const s = headlessScene({ width: 1500, height: 1000, dims: 2, reducedMotion: true, mapMode: true });
    feed(s, { positions: pos, colors: new Float32Array(n * 3).fill(1), sizes: new Float32Array(n).fill(1) });
    s.photos.cells = { want() {} };
    s.camera.position.set(0, 0, 20);
    s.controls.target.set(0, 0, 0);
    s.camera.lookAt(0, 0, 0);
    s.updateDepthRange();
    s.stepMap();
    const visible = s.mapClusters.clusters.length;
    expect(visible).toBeGreaterThanOrEqual(5);

    // Lowest ("Very late"): zero cluster photos (even close enough that selectQuads would otherwise pick them).
    s.setOptions({ photoShow: MAP_CLUSTER_HIDE_SHOW });
    s.photos.look(s);
    expect(s.photos.wanted.size).toBe(0);

    // Intermediate ("Late" = 0.6, "A bit later" = 0.8): strictly more cluster photos as slider rises.
    s.setOptions({ photoShow: 0.6 });
    s.photos.look(s);
    const atLowMid = s.photos.wanted.size;
    s.setOptions({ photoShow: 0.8 });
    s.photos.look(s);
    const atHighMid = s.photos.wanted.size;
    expect(atLowMid).toBeGreaterThan(0);
    expect(atLowMid).toBeLessThan(atHighMid);
    expect(atHighMid).toBeLessThan(visible);

    // "Normal" (1.0) and above show every cluster photo.
    s.setOptions({ photoShow: 1.0 });
    s.photos.look(s);
    expect(s.photos.wanted.size).toBe(visible);
    s.setOptions({ photoShow: 2.8 });
    s.photos.look(s);
    expect(s.photos.wanted.size).toBe(visible);
  });
});

describe('startup warmup and upload budget', () => {
  it('warmup() allocates the texture array, compiles and renders one invisible instance, then restores count to 0', () => {
    const s = headlessScene({ dims: 2, reducedMotion: true });
    // Headless renderer without copyTextureToTexture is a safe no-op.
    expect(() => s.photos.warmup(s.renderer, s.camera)).not.toThrow();
    expect(s.photos.warmed).toBe(false);

    const calls = [];
    let compiledCount = null;
    let renderedCount = null;
    let renderedAutoClear = null;
    const renderer = {
      autoClear: true,
      initTexture: (tex) => {
        calls.push(['initTexture', tex === s.photos.texture]);
      },
      copyTextureToTexture: (src, dst, _box, pos, _srcLevel, dstLevel) => {
        calls.push(['copy', src.image.width, src.image.height, dst === s.photos.texture, pos.z, dstLevel]);
      },
      compile: (sc, cam) => {
        calls.push(['compile', sc === s.photos.scene, cam === s.camera]);
        compiledCount = s.photos.mesh.count;
      },
      render: (sc, cam) => {
        calls.push(['render', sc === s.photos.scene, cam === s.camera]);
        renderedCount = s.photos.mesh.count;
        renderedAutoClear = renderer.autoClear;
      },
    };
    s.photos.warmup(renderer, s.camera);
    expect(calls).toEqual([
      ['initTexture', true],
      ['copy', 1, 1, true, 0, 0],
      ['compile', true, true],
      ['render', true, true],
    ]);
    expect(compiledCount).toBe(1);
    expect(renderedCount).toBe(1);
    expect(renderedAutoClear).toBe(false);
    expect(renderer.autoClear).toBe(true);
    expect(s.photos.mesh.count).toBe(0);
    // Calling warmup() a second time is a no-op until contextRestored().
    s.photos.warmup(renderer, s.camera);
    expect(calls).toHaveLength(4);
    s.photos.contextRestored();
    s.photos.warmup(renderer, s.camera);
    expect(calls).toHaveLength(8);
  });

  it('upload() stops after UPLOAD_BUDGET_MS while always uploading at least 1 cell and keeping active = true', () => {
    const s = headlessScene({ dims: 2, reducedMotion: true });
    s.photos.reset(10);
    const data = new Uint8Array(87380);
    for (let i = 0; i < 6; i += 1) {
      s.photos.wanted.set(i, 64);
      s.photos.arrived.set(i, { w: 128, h: 128, data });
    }
    let now = 0;
    let cellUploads = 0;
    const renderer = {
      copyTextureToTexture: (_src, _dst, _box, _pos, _sl, dstLevel) => {
        if (dstLevel === 0) {
          cellUploads += 1;
          // Each cell takes 3 ms: after 2 cells (6 ms >= UPLOAD_BUDGET_MS) the loop stops.
          now += 3;
        }
      },
    };
    s.photos.upload(renderer, () => now);
    expect(UPLOAD_BUDGET_MS).toBe(4);
    expect(cellUploads).toBe(2);
    expect(s.photos.arrived.size).toBe(4);
    expect(s.photos.active).toBe(true);

    // Even when the first cell exceeds the budget on its own, at least 1 cell is uploaded.
    const slowRenderer = {
      copyTextureToTexture: (_src, _dst, _box, _pos, _sl, dstLevel) => {
        if (dstLevel === 0) {
          cellUploads += 1;
          now += UPLOAD_BUDGET_MS + 10;
        }
      },
    };
    cellUploads = 0;
    s.photos.active = false;
    s.photos.upload(slowRenderer, () => now);
    expect(cellUploads).toBe(1);
    expect(s.photos.arrived.size).toBe(3);
    expect(s.photos.active).toBe(true);
  });

  it('discards unwanted arrived cells in onCell and look(), and caps arrived at cap', async () => {
    const s = headlessScene({ dims: 2, reducedMotion: true });
    s.photos.cap = 2;
    s.photos.reset(10);
    const data = new Uint8Array(87380);
    let resolveFetch;
    s.photos.load(VERSION, {
      decoder: { decode: async () => ({ w: 128, h: 128, data }), close() {} },
      fetch: () => new Promise((resolve) => { resolveFetch = resolve; }),
    });
    s.photos.wanted.set(0, 64);
    s.photos.cells.want([0]);
    await Promise.resolve();
    // Move away before the response arrives: index 0 is no longer wanted.
    s.photos.wanted.clear();
    resolveFetch(new Response(okBody([0])));
    await flush();
    await flush();
    expect(s.photos.arrived.has(0)).toBe(false);

    // Non-wanted entries already in arrived are pruned when look() updates wanted.
    s.photos.arrived.set(5, { w: 128, h: 128, data });
    s.photos.arrived.set(6, { w: 128, h: 128, data });
    s.photos.arrived.set(7, { w: 128, h: 128, data });
    s.photos.look(s);
    expect(s.photos.arrived.size).toBe(0);

    // Keep arrived capped at this.cap even if more wanted cells arrive before upload runs.
    let resolveBatch;
    s.photos.load(VERSION, {
      decoder: { decode: async () => ({ w: 128, h: 128, data }), close() {} },
      fetch: () => new Promise((resolve) => { resolveBatch = resolve; }),
    });
    s.photos.wanted.set(1, 64);
    s.photos.wanted.set(2, 64);
    s.photos.wanted.set(3, 64);
    s.photos.cells.want([1, 2, 3]);
    await Promise.resolve();
    resolveBatch(new Response(okBody([1, 2, 3])));
    await flush();
    await flush();
    expect(s.photos.arrived.size).toBeLessThanOrEqual(s.photos.cap);
  });
});

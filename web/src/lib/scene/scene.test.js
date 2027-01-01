import { beforeAll, describe, expect, it } from 'vitest';
import { MAP_HALF_WIDTH, RING_OUTER } from '../layouts/map.js';
import { feed, headlessScene } from './headless.js';
import { fullFit, labelledSpots, makeCloud, nebulaStrengths, pickerOf } from './reference.fixture.js';
import {
  CloudScene,
  DEFAULT_ZOOM_SPEED,
  DIM_ALPHA,
  DRIFT,
  DRIFT_MAX_SHOWN,
  EMPHASIS_ALPHA,
  FIT_SAMPLE,
  FpsMeter,
  MIN_DISTANCE,
  NEBULA_DIM,
} from './scene.js';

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

/** Picks at `spots` with the scene's pick() and by looking at every star (reference.fixture.js); the spots that differ. */
function pickMismatches(s, spots) {
  const bad = [];
  let hits = 0;
  const reference = pickerOf(s);
  for (const [x, y] of spots) {
    const got = s.pick(x, y);
    const want = reference(x, y);
    if (want !== null) hits += 1;
    if (got !== want) bad.push({ x, y, got, want });
  }
  return { bad, hits };
}

const seededSpots = (s, count, seed) => {
  const r = rng(seed);
  return Array.from({ length: count }, () => [r() * s.width, r() * s.height]);
};

/** Spots within ±10 px of where seeded random shown stars are drawn now: mostly hits, many near a reach's edge. */
const starSpots = (s, count, seed) => {
  const r = rng(seed);
  const out = [];
  while (out.length < count) {
    const i = Math.floor(r() * s.n);
    if (!s.mask[i]) continue;
    const p = s.project(s.positionOf(i)); // with the breathing, without the drift (the jitter covers it)
    out.push([p.x + (r() - 0.5) * 20, p.y + (r() - 0.5) * 20]);
  }
  return out;
};

describe('pick() on 20,000 stars, drift on', () => {
  let s;
  beforeAll(() => {
    s = headlessScene();
    feed(s, makeCloud(20000));
    // A moment of the drift and the breathing, as the page has them.
    s.time = 12.34;
    s.breath = 1.003;
  }, 120000);

  it('drifts (20,000 shown ≤ DRIFT_MAX_SHOWN)', () => {
    expect(s.driftActive()).toBe(true);
    expect(s.material.uniforms.uDrift.value).toBe(DRIFT);
  });

  it('returns the same star as looking at every one, for 1,000 seeded spots', () => {
    // Uniform over the canvas: most fall between the clusters.
    const uniform = pickMismatches(s, seededSpots(s, 1000, 17));
    expect(uniform.bad).toEqual([]);
    expect(uniform.hits).toBeGreaterThan(20);
    // And 1,000 around stars, so most comparisons are hits and many sit near the edge of a star's reach.
    const near = pickMismatches(s, starSpots(s, 1000, 24));
    expect(near.bad).toEqual([]);
    expect(near.hits).toBeGreaterThan(700);
  }, 60000);

  it('also from another direction, after a zoom, and with points hidden', () => {
    s.camera.position.set(260, -40, -120);
    s.controls.target.set(10, 5, 0);
    s.camera.lookAt(s.controls.target);
    s.updateDepthRange();
    expect(pickMismatches(s, starSpots(s, 300, 18)).bad).toEqual([]);
    s.camera.position.set(12, 8, 25);
    s.updateDepthRange();
    // Zoomed in, where the discs grow.
    expect(pickMismatches(s, [...seededSpots(s, 300, 19), ...starSpots(s, 300, 26)]).bad).toEqual([]);
    const mask = Uint8Array.from({ length: s.n }, (_, i) => (i % 3 ? 1 : 0));
    s.setMask(mask);
    expect(pickMismatches(s, starSpots(s, 300, 20)).bad).toEqual([]);
    s.setMask(null);
    s.resetCamera();
  }, 60000);

  it('looks at every star while the points move', () => {
    s.transition = { start: 0, duration: 1000, stagger: 0 };
    let brute = 0;
    const own = s.pickBrute;
    s.pickBrute = (x, y) => {
      brute += 1;
      return own.call(s, x, y);
    };
    s.pick(700, 500);
    s.pickBrute = own;
    s.transition = null;
    expect(brute).toBe(1);
  });
});

describe('pick() on a flat cloud, all at one depth', () => {
  // Every point at the same depth: the reach at the deepest point is no wider than any point's own, so the drift
  // and the breathing must be in the grid's search radius or hits near the edge of their reach are lost.
  it('returns the same star as looking at every one, for 1,000 seeded spots', () => {
    const n = 20000;
    const r = rng(21);
    const positions = new Float32Array(n * 3);
    for (let i = 0; i < n; i += 1) {
      const a = r() * Math.PI * 2;
      const rad = Math.sqrt(r()) * 90;
      positions.set([Math.cos(a) * rad, Math.sin(a) * rad, 0], i * 3);
    }
    const s = headlessScene({ dims: 2, autoRotate: false });
    feed(s, { positions, colors: new Float32Array(n * 3).fill(1), sizes: new Float32Array(n).fill(0.7) });
    s.time = 3.21;
    s.breath = 1.006;
    const uniform = pickMismatches(s, seededSpots(s, 1000, 22));
    expect(uniform.bad).toEqual([]);
    expect(uniform.hits).toBeGreaterThan(200);
    const near = pickMismatches(s, starSpots(s, 1000, 25));
    expect(near.bad).toEqual([]);
    expect(near.hits).toBeGreaterThan(700);
    // Cells far finer than the drift: the default cells (≈ 2.5 units here) are wider than the drift and would hide a
    // search radius that leaves it out; these do not.
    s.gridOptions = { perCell: 0.05 };
    s.grid = null;
    expect(s.gridFor(s.to).cell).toBeLessThan(0.5);
    expect(pickMismatches(s, starSpots(s, 1000, 27)).bad).toEqual([]);
  }, 60000);
});

describe('drift and the shown count', () => {
  const flat = (n) => ({
    positions: Float32Array.from({ length: n * 3 }, (_, k) => ((k * 7919) % 2000) / 10 - 100),
    colors: new Float32Array(n * 3).fill(1),
    sizes: new Float32Array(n).fill(1),
  });

  it('is on with 30,000 shown points and off with 30,001', () => {
    expect(DRIFT_MAX_SHOWN).toBe(30000);
    const on = headlessScene();
    feed(on, flat(30000));
    expect(on.driftActive()).toBe(true);
    expect(on.material.uniforms.uDrift.value).toBe(DRIFT);

    const off = headlessScene();
    feed(off, flat(30001));
    expect(off.driftActive()).toBe(false);
    expect(off.material.uniforms.uDrift.value).toBe(0);
    expect(off.breath).toBe(1);
    off.stepTime(5000); // the breathing stays still too
    expect(off.material.uniforms.uTime.value).toBe(0);
    expect(off.breath).toBe(1);

    // Hiding one point brings it back; showing it again turns it off.
    const mask = new Uint8Array(30001).fill(1);
    mask[0] = 0;
    off.setMask(mask);
    expect(off.material.uniforms.uDrift.value).toBe(DRIFT);
    off.setMask(null);
    expect(off.material.uniforms.uDrift.value).toBe(0);
  });

  it('stays off when the option is off or motion is reduced', () => {
    const s = headlessScene({ drift: false });
    feed(s, flat(100));
    expect(s.material.uniforms.uDrift.value).toBe(0);
    const r = headlessScene({ reducedMotion: true });
    feed(r, flat(100));
    expect(r.material.uniforms.uDrift.value).toBe(0);
  });
});

describe('per-nebula loops on 200 clusters', () => {
  let s;
  let cloud;
  let mask;
  beforeAll(() => {
    cloud = makeCloud(8000, { clusters: 200, spread: 4 });
    s = headlessScene();
    feed(s, cloud);
    // Hide whole clusters (every point inside a hidden anchor's ball) and scattered points, so some nebulae and
    // label spots lose their points.
    const r = rng(23);
    const hidden = cloud.anchors.filter(() => r() < 0.4);
    const to = cloud.positions;
    mask = Uint8Array.from({ length: s.n }, (_, i) => {
      if (i % 7 === 0) return 0;
      const inside = hidden.some((a) => {
        const c = a.center;
        return Math.hypot(to[i * 3] - c[0], to[i * 3 + 1] - c[1], to[i * 3 + 2] - c[2]) <= a.radius * 1.05;
      });
      return inside ? 0 : 1;
    });
    expect(s.nebulaInfo.alpha.length).toBeGreaterThan(150);
  }, 120000);

  it('updateNebulaVisibility() gives each nebula the share of its stars that shows, all shown and filtered', () => {
    for (const m of [new Uint8Array(s.n).fill(1), mask]) {
      s.setMask(m);
      const want = nebulaStrengths(cloud, m, s.nebulaInfo.alpha);
      s.nebulaMesh.geometry.attributes.aAlpha.array.forEach((a, k) => expect(a).toBeCloseTo(want[k], 6));
      // Clusters that run into each other are in the test: some stars lie in more than one.
      expect(want.some((a, k) => a < s.nebulaInfo.alpha[k] * 0.99)).toBe(true);
    }
    s.setMask(null);
  });

  it('labelSpots() keeps the labels with a shown star near them, all shown and filtered', () => {
    for (const m of [new Uint8Array(s.n).fill(1), mask]) {
      expect(s.labelSpots(s.to, m).map((x) => x.pos)).toEqual(labelledSpots(cloud, m));
    }
    const filtered = s.labelSpots(s.to, mask).length;
    expect(filtered).toBeLessThan(s.labelSpots(s.to, null).length);
    expect(filtered).toBeGreaterThan(0);
  });

  it('measureFit() frames at most FIT_SAMPLE points and fitCamera() stays within 2 % of framing every star', () => {
    s.setMask(null);
    const fit = s.measureFit(s.to, s.mask);
    const spots = s.labelSpots(s.to, s.mask).length;
    expect(fit.rel.length / 3).toBeLessThanOrEqual(FIT_SAMPLE + spots);
    const full = fullFit(cloud);
    expect(full.rel.length / 3).toBe(s.n + spots);
    fit.centre.forEach((v, axis) => expect(v).toBeCloseTo(full.centre[axis], 6));
    expect(fit.radius).toBeCloseTo(full.radius, 6);
    s.fit = full;
    s.fitCamera();
    const want = s.camera.position.distanceTo(s.controls.target);
    s.fit = fit;
    s.fitCamera();
    const got = s.camera.position.distanceTo(s.controls.target);
    expect(got).toBeLessThanOrEqual(want * 1.0001);
    expect(got).toBeGreaterThan(want * 0.98);
  });
});

describe('the scene API', () => {
  const small = (n = 400) => {
    const r = rng(31);
    return {
      positions: Float32Array.from({ length: n * 3 }, () => r() * 120 - 60),
      colors: new Float32Array(n * 3).fill(1),
      sizes: new Float32Array(n).fill(1),
    };
  };

  it('setPoints takes an index array; the same array again keeps positions and crowd', () => {
    const s = headlessScene({ reducedMotion: true });
    const d = small();
    const indices = feed(s, d);
    expect(s.n).toBe(400);
    const crowd = s.crowd.slice();
    const at = s.current.slice();
    s.setPoints(indices, new Float32Array(400 * 3).fill(0.5), new Float32Array(400).fill(2));
    expect(s.current).toEqual(at);
    expect(s.crowd).toEqual(crowd);
    expect(s.maxSize).toBe(2);
  });

  it('setCrowd() fills the density attribute; a wrong length is ignored', () => {
    const s = headlessScene();
    feed(s, small());
    const c = Float32Array.from({ length: 400 }, (_, i) => i / 400);
    const version = s.geometry.attributes.aDensity.version;
    s.setCrowd(c);
    expect(s.geometry.attributes.aDensity.array).toEqual(c);
    expect(s.geometry.attributes.aDensity.version).toBeGreaterThan(version);
    s.setCrowd(new Float32Array(3));
    expect(s.crowd).toEqual(c);
  });

  it('setTargets() leaves the crowd values alone (the Worker sends them)', () => {
    const s = headlessScene();
    const d = small();
    feed(s, d);
    s.setCrowd(new Float32Array(400).fill(0.25));
    s.setTargets(d.positions.map((v) => v * 0.5), { duration: 0 });
    s.setMask(new Uint8Array(400).fill(1));
    expect(s.crowd.every((v) => v === 0.25)).toBe(true);
  });

  it('setEmphasis() keeps the given points bright and dims the rest', () => {
    const s = headlessScene({ reducedMotion: true });
    feed(s, small());
    const mask = new Uint8Array(400).fill(1);
    mask[3] = 0;
    s.setMask(mask);
    s.setEmphasis([1, 2, 3, 999, -1, 2.5]);
    expect(s.alpha[1]).toBe(1);
    expect(s.alpha[2]).toBe(1);
    expect(s.alpha[3]).toBe(0); // hidden stays hidden
    expect(s.alpha[0]).toBeCloseTo(DIM_ALPHA, 6);
    s.highlight(5);
    s.applyAlphaTargets(true);
    expect(s.alpha[5]).toBe(1);
    expect(s.alpha[1]).toBeCloseTo(EMPHASIS_ALPHA, 6);
    expect(s.alpha[0]).toBeCloseTo(DIM_ALPHA, 6);
    s.highlight(null);
    s.setEmphasis(null);
    expect(s.alpha[0]).toBe(1);
    s.setEmphasis([]);
    expect(s.alpha[1]).toBeCloseTo(DIM_ALPHA, 6);
  });

  it('setEmphasis() dims the nebulae like a highlight', () => {
    const s = headlessScene({ reducedMotion: true });
    feed(s, { ...small(), anchors: [{ key: 'a', label: 'a', pos: [0, 0, 0], radius: 30, count: 400, glow: true }] });
    s.stepNebula(1 / 60);
    expect(s.nebulaOpacity).toBe(1);
    s.setEmphasis([1]);
    s.stepNebula(1 / 60);
    expect(s.nebulaOpacity).toBe(0.35);
  });

  // The search settings' look, the markers, and centring on one hit.
  const glowing = (d) => ({ ...d, anchors: [{ key: 'a', label: 'a', pos: [0, 0, 0], radius: 30, count: 400, glow: true }] });

  it('setEmphasis() with a look dims the rest and the nebulae as asked, and marks each shown hit once', () => {
    const s = headlessScene({ reducedMotion: true });
    feed(s, glowing(small()));
    const mask = new Uint8Array(400).fill(1);
    mask[3] = 0;
    s.setMask(mask);
    s.setEmphasis([1, 2, 2, 3, 999, -1], { dim: 0.05, nebula: 0.08, mark: 18 });
    expect(s.alpha[0]).toBeCloseTo(0.05, 6);
    expect(s.alpha[1]).toBe(1);
    s.stepNebula(1 / 60);
    expect(s.nebulaOpacity).toBeCloseTo(0.08, 6);
    // One marker per valid hit (the duplicate once), the hidden one there but invisible.
    expect([...s.marked]).toEqual([1, 2, 3]);
    expect(s.markMesh.geometry.attributes.aAlpha.array[0]).toBe(1);
    expect(s.markMesh.geometry.attributes.aAlpha.array[2]).toBe(0);
    expect(s.markMaterial.uniforms.uMarkPx.value).toBe(18);
    const p = s.markMesh.geometry.attributes.position.array;
    expect([p[3], p[4], p[5]]).toEqual(s.positionOf(2));
    // The filter shows the hidden hit again: its marker follows its star.
    s.setMask(new Uint8Array(400).fill(1));
    expect(s.markMesh.geometry.attributes.aAlpha.array[2]).toBe(1);
    // A highlighted point on top: the darker of the two dims wins, the nebulae stay as dark as the look asks.
    s.highlight(5);
    s.applyAlphaTargets(true);
    expect(s.alpha[0]).toBeCloseTo(0.05, 6);
    expect(s.alpha[1]).toBeCloseTo(EMPHASIS_ALPHA, 6);
    s.stepNebula(1 / 60);
    expect(s.nebulaOpacity).toBeCloseTo(0.08, 6);
    s.highlight(null);
  });

  it('setEmphasis() without a look takes the defaults: DIM_ALPHA, NEBULA_DIM and no markers', () => {
    const s = headlessScene({ reducedMotion: true });
    feed(s, glowing(small()));
    s.setEmphasis([1], { dim: 0.02, mark: 30 });
    s.setEmphasis([1]);
    expect(s.alpha[0]).toBeCloseTo(DIM_ALPHA, 6);
    expect(s.markMesh).toBe(null);
    s.stepNebula(1 / 60);
    expect(s.nebulaOpacity).toBe(NEBULA_DIM);
    // Garbage in the look takes the defaults.
    s.setEmphasis([1], { dim: 'x', nebula: Number.NaN, mark: -4, only: 'yes', photos: 1 });
    expect(s.emphasisLook).toEqual({ dim: DIM_ALPHA, nebula: NEBULA_DIM, mark: 0, only: false, photos: false });
  });

  it('ending the emphasis restores the stars, the nebulae and drops the markers at once', () => {
    const s = headlessScene({ reducedMotion: true });
    feed(s, glowing(small()));
    s.setEmphasis([1, 2], { dim: 0.02, nebula: 0.03, mark: 26 });
    s.stepNebula(1 / 60);
    expect(s.markMesh).not.toBe(null);
    s.setEmphasis(null);
    expect(s.markMesh).toBe(null);
    expect(s.marked).toBe(null);
    expect(s.alpha.every((a) => a === 1)).toBe(true);
    s.stepNebula(1 / 60);
    expect(s.nebulaOpacity).toBe(1);
  });

  it('the markers follow their stars through a transition and take new colours', () => {
    const s = headlessScene({ autoRotate: false });
    const d = small();
    const indices = feed(s, d);
    s.setEmphasis([7], { mark: 18 });
    const next = d.positions.map((v) => v + 10);
    s.setTargets(next, { duration: 100, stagger: 0 });
    s.stepTransition(0);
    s.stepTransition(1000);
    const p = s.markMesh.geometry.attributes.position.array;
    expect([p[0], p[1], p[2]]).toEqual([next[21], next[22], next[23]]);
    s.setPoints(indices, new Float32Array(400 * 3).fill(0.25), d.sizes);
    expect(s.markMesh.geometry.attributes.aColor.array[0]).toBe(0.25);
  });

  it('centerOn() glides the target to a hit at the same distance and leaves the view as the person\'s', () => {
    const s = headlessScene({ autoRotate: false });
    const d = small();
    feed(s, d);
    const dist = s.cameraDistance();
    expect(s.centerOn(9)).toBe(true);
    expect(s.camTween).not.toBe(null);
    s.stepCamera(0);
    s.stepCamera(10000);
    expect(s.camTween).toBe(null);
    s.controls.target.toArray().forEach((v, a) => expect(v).toBeCloseTo(d.positions[27 + a], 4));
    expect(s.cameraDistance()).toBeCloseTo(dist, 4);
    expect(s.userMoved).toBe(true); // a panel that opens does not reframe away from it
    // Hidden or unknown: nothing moves.
    const mask = new Uint8Array(400).fill(1);
    mask[4] = 0;
    s.setMask(mask);
    expect(s.centerOn(4)).toBe(false);
    expect(s.centerOn(400)).toBe(false);
    expect(s.camTween).toBe(null);
    // With reduced motion it jumps.
    const r = headlessScene({ reducedMotion: true, autoRotate: false });
    feed(r, d);
    r.centerOn(2);
    expect(r.camTween).toBe(null);
    r.controls.target.toArray().forEach((v, a) => expect(v).toBeCloseTo(d.positions[6 + a], 4));
  });

  it('focusHit() pins the hit\'s card over a resting pointer, and null takes only its own card away', () => {
    const s = headlessScene({ reducedMotion: true, autoRotate: false });
    feed(s, small());
    const seen = [];
    s.onHover((index, at, how) => seen.push([index, how]));
    s.pointer = { x: 1, y: 1 };
    s.focusHit(12);
    expect(seen.at(-1)).toEqual([12, 'pin']);
    expect(s.pointer).toBe(null); // repick() leaves the card until the pointer moves
    s.focusHit(null);
    expect(seen.at(-1)).toEqual([null, 'pin']);
    // A card the pointer opened since is not the hit's: it stays.
    s.focusHit(12);
    s.setHovered(30, { x: 5, y: 5 });
    const count = seen.length;
    s.focusHit(null);
    expect(seen.length).toBe(count);
    expect(s.hovered).toBe(30);
  });

  it('fitTo() frames the given points: at once with reduced motion, animated otherwise', () => {
    const s = headlessScene({ reducedMotion: true, autoRotate: false });
    const d = small();
    feed(s, d);
    const before = s.camera.position.distanceTo(s.controls.target);
    // The 8 points nearest one corner of the cube: a small group to fly to.
    const near = (i) => Math.hypot(d.positions[i * 3] - 40, d.positions[i * 3 + 1] - 40, d.positions[i * 3 + 2] - 40);
    const sel = Array.from({ length: 400 }, (_, i) => i)
      .sort((a, b) => near(a) - near(b))
      .slice(0, 8);
    s.fitTo(sel);
    expect(s.camTween).toBe(null);
    expect(s.camera.position.distanceTo(s.controls.target)).toBeLessThan(before);
    for (const i of sel) {
      const p = s.project(s.positionOf(i));
      expect(p.visible).toBe(true);
    }
    const a = headlessScene({ autoRotate: false });
    feed(a, d);
    a.fitTo(sel);
    expect(a.camTween).not.toBe(null);
    a.fitTo([-1, 1e9]); // nothing valid: no change
    expect(a.camTween).not.toBe(null);
  });

  it('lets the camera come to MIN_DISTANCE and moves the near plane with it', () => {
    const s = headlessScene();
    feed(s, small());
    expect(s.controls.minDistance).toBe(MIN_DISTANCE);
    expect(MIN_DISTANCE).toBeLessThan(20);
    s.camera.position.copy(s.controls.target).add({ x: 0, y: 0, z: MIN_DISTANCE });
    s.updateDepthRange();
    expect(s.camera.near).toBeCloseTo(0.01, 6);
    s.camera.position.copy(s.controls.target).add({ x: 0, y: 0, z: 400 });
    s.updateDepthRange();
    expect(s.camera.near).toBeCloseTo(2, 6);
  });

  /** The view's azimuth (degrees) after `seconds` of the render loop's controls.update(). */
  const azimuthAfter = (s, seconds) => {
    for (let k = 0; k < seconds * 60; k += 1) s.controls.update(1 / 60);
    return (s.controls.getAzimuthalAngle() * 180) / Math.PI;
  };

  it('a flat form keeps its azimuth with normal motion; a 3D one turns', () => {
    const flat = headlessScene({ dims: 2 });
    feed(flat, small());
    expect(azimuthAfter(flat, 45)).toBeCloseTo(0, 6);
    flat.setOptions({ autoRotate: true }); // asking for it again does not turn a flat form either
    expect(azimuthAfter(flat, 5)).toBeCloseTo(0, 6);

    const deep = headlessScene();
    feed(deep, small());
    const from = azimuthAfter(deep, 0);
    expect(Math.abs(azimuthAfter(deep, 10) - from)).toBeGreaterThan(15); // 2.1 degrees a second
  });

  it('3D to 2D stops the turning, 2D to 3D starts it again unless motion is reduced', () => {
    const s = headlessScene();
    feed(s, small());
    azimuthAfter(s, 5);
    s.setOptions({ dims: 2 });
    azimuthAfter(s, 2); // what the damping still had
    const rest = azimuthAfter(s, 0);
    expect(azimuthAfter(s, 20)).toBeCloseTo(rest, 3);
    s.setOptions({ dims: 3 });
    const from = azimuthAfter(s, 0);
    expect(Math.abs(azimuthAfter(s, 10) - from)).toBeGreaterThan(15);

    const still = headlessScene({ dims: 2, reducedMotion: true });
    feed(still, small());
    still.setOptions({ dims: 3 });
    const before = azimuthAfter(still, 0);
    expect(azimuthAfter(still, 10)).toBeCloseTo(before, 6);
  });

  it('"Rotate" off stops a 3D view where it is: same angle, same distance, no flight', () => {
    const s = headlessScene();
    feed(s, small());
    azimuthAfter(s, 5);
    s.firstFrameDone = true;
    const at = s.camera.position.clone();
    s.setOptions({ autoRotate: false });
    expect(s.camTween).toBeNull();
    expect(s.camera.position.distanceTo(at)).toBe(0);
    azimuthAfter(s, 2); // what the damping still had
    const rest = azimuthAfter(s, 0);
    expect(azimuthAfter(s, 20)).toBeCloseTo(rest, 3);
    expect(s.camera.position.distanceTo(s.controls.target)).toBeCloseTo(at.distanceTo(s.controls.target), 6);
    // On again: it turns, framed for the whole turn.
    s.setOptions({ autoRotate: true });
    const from = azimuthAfter(s, 0);
    expect(Math.abs(azimuthAfter(s, 10) - from)).toBeGreaterThan(15);
    // Reduced motion: asking for the turning does not turn the view.
    const still = headlessScene({ reducedMotion: true });
    feed(still, small());
    still.setOptions({ autoRotate: true });
    const before = azimuthAfter(still, 0);
    expect(azimuthAfter(still, 10)).toBeCloseTo(before, 6);
  });

  it('a still flat form is drawn again after the controls moved the camera between two frames', () => {
    const s = headlessScene({ dims: 2, reducedMotion: true });
    feed(s, small());
    s.controls.update(1 / 60);
    s.dirty = false;
    s.camera.position.z *= 0.5; // what the wheel does: move, then update(), outside the render loop
    s.controls.update();
    expect(s.controls.update(1 / 60)).toBe(false); // the render loop's own update() has nothing to report
    expect(s.dirty).toBe(true);
  });

  it('keeps bloom off by default', () => {
    const s = headlessScene();
    expect(s.options.bloom).toBe(false);
    expect(s.bloomActive()).toBe(false);
  });

  it('applies and clamps brightness, pointScale, photoShow and photoSize options', () => {
    const s = headlessScene({ brightness: 1.4, pointScale: 1.5, photoShow: 2.0, photoSize: 1.3 });
    expect(s.material.uniforms.uBrightness.value).toBeCloseTo(1.4, 6);
    expect(s.material.uniforms.uStarScale.value).toBeCloseTo(1.5, 6);
    expect(s.photos.show).toBeCloseTo(2.0, 6);
    expect(s.photos.sizeScale).toBeCloseTo(1.3, 6);

    s.setOptions({ brightness: 99, pointScale: 0.01, photoShow: 0.01, photoSize: 99 });
    expect(s.material.uniforms.uBrightness.value).toBeCloseTo(2.4, 6);
    expect(s.material.uniforms.uStarScale.value).toBeCloseTo(0.2, 6);
    expect(s.photos.show).toBeCloseTo(0.25, 6);
    expect(s.photos.sizeScale).toBeCloseTo(2.0, 6);
    // Setting photo tuning invalidates cached selection so dragging updates live.
    s.photos.seen = { dummy: true };
    s.setOptions({ photoShow: 1.2 });
    expect(s.photos.seen).toBeNull();
  });
});

describe('zoom to pointer, 2D drag lock and double click', () => {
  /** Minimal DOM event target so OrbitControls binds real pointer listeners in Node. */
  function fakeCanvas(width, height) {
    const handlers = new Map();
    const docHandlers = new Map();
    const emit = (map, type, event) => {
      for (const fn of [...(map.get(type) ?? [])]) fn(event);
    };
    const ownerDocument = {
      addEventListener: (t, fn) => docHandlers.set(t, [...(docHandlers.get(t) ?? []), fn]),
      removeEventListener: (t, fn) => docHandlers.set(t, (docHandlers.get(t) ?? []).filter((f) => f !== fn)),
      emit: (t, e) => emit(docHandlers, t, e),
    };
    const canvas = {
      style: {},
      clientWidth: width,
      clientHeight: height,
      ownerDocument,
      addEventListener: (t, fn) => handlers.set(t, [...(handlers.get(t) ?? []), fn]),
      removeEventListener: (t, fn) => handlers.set(t, (handlers.get(t) ?? []).filter((f) => f !== fn)),
      getBoundingClientRect: () => ({ left: 0, top: 0, width, height }),
      getRootNode: () => ownerDocument,
      setPointerCapture: () => {},
      releasePointerCapture: () => {},
      emit: (t, e) => {
        emit(handlers, t, e);
        emit(docHandlers, t, e); // bubble to ownerDocument (OrbitControls tracks pointermove/up there)
      },
    };
    return canvas;
  }

  /** A headless scene whose OrbitControls listens on a fake canvas (so real pointer events drive it). */
  function wiredScene({ width = 1500, height = 1000, ...options } = {}) {
    const canvas = fakeCanvas(width, height);
    const s = Object.create(CloudScene.prototype);
    const renderer = { getPixelRatio: () => 1, domElement: canvas };
    s.setup(null, options, renderer, canvas, false);
    s.sized = true;
    s.width = width;
    s.height = height;
    s.camera.aspect = width / height;
    s.applyViewOffset();
    s.updateScale();
    s.fitCamera();
    s.applyMotionUniforms();
    return { s, canvas };
  }

  /** Simulate a pointer drag with the given mouse button (0 left, 1 middle, 2 right). */
  function drag(canvas, button, x0, y0, x1, y1) {
    const base = { pointerId: 1, pointerType: 'mouse', button, buttons: 1 << button, preventDefault: () => {}, stopPropagation: () => {} };
    canvas.emit('pointerdown', { ...base, clientX: x0, clientY: y0 });
    canvas.emit('pointermove', { ...base, clientX: x1, clientY: y1 });
    canvas.emit('pointerup', { ...base, clientX: x1, clientY: y1 });
  }

  /** A synthetic Map layout: the four corners of the map plus the ring outer bounds, all at z = 0. */
  function mapScene(width, height) {
    const s = headlessScene({
      width,
      height,
      dims: 2,
      autoRotate: false,
      insets: { left: 316, right: 296, top: 16, bottom: 16 },
    });
    const positions = new Float32Array([
      -MAP_HALF_WIDTH, -MAP_HALF_WIDTH / 2, 0,
      MAP_HALF_WIDTH, -MAP_HALF_WIDTH / 2, 0,
      MAP_HALF_WIDTH, MAP_HALF_WIDTH / 2, 0,
      -MAP_HALF_WIDTH, MAP_HALF_WIDTH / 2, 0,
      0, RING_OUTER, 0,
      0, -RING_OUTER, 0,
      RING_OUTER, 0, 0,
      -RING_OUTER, 0, 0,
    ]);
    feed(s, { positions, colors: new Float32Array(24).fill(1), sizes: new Float32Array(8).fill(1) });
    s.camera.updateMatrixWorld();
    return s;
  }

  for (const [width, height] of [
    [1500, 1000],
    [2560, 1440],
  ]) {
    it(`Map (${width}×${height}): 3 strokes of 8 wheel steps reach ≤ 5° wide near the canvas edge, pinning the point`, () => {
      const s = mapScene(width, height);
      expect(s.options.zoomSpeed).toBe(DEFAULT_ZOOM_SPEED);
      // A point near the upper-right edge of the visible free area.
      const point = [MAP_HALF_WIDTH * 0.85, MAP_HALF_WIDTH * 0.35, 0];
      const before = s.project(point);
      expect(before.visible).toBe(true);
      const px = before.x;
      const py = before.y;

      for (let stroke = 0; stroke < 3; stroke += 1) {
        for (let step = 0; step < 8; step += 1) s.zoomByWheel(px, py, -100);
        for (let k = 0; k < 40; k += 1) s.stepZoom(1 / 60);
        const mid = s.project(point);
        expect(Math.hypot(mid.x - px, mid.y - py)).toBeLessThan(1);
      }
      // Visible longitude width across the free area (not just the centre).
      const { left, right } = s.frameInsets();
      const { freeW } = s.freeArea();
      const dist = s.camera.position.z;
      const worldPerPx = (2 * dist * Math.tan((45 * Math.PI) / 360)) / height;
      const degWide = ((freeW * worldPerPx) / (2 * MAP_HALF_WIDTH)) * 360;
      expect(degWide).toBeLessThanOrEqual(5);
      expect(left + right).toBeGreaterThan(0);

      // Zooming back out keeps the point pinned under the pointer too.
      for (let step = 0; step < 8; step += 1) s.zoomByWheel(px, py, 100);
      for (let k = 0; k < 40; k += 1) s.stepZoom(1 / 60);
      const out = s.project(point);
      expect(Math.hypot(out.x - px, out.y - py)).toBeLessThan(1);
      expect(s.camera.position.z).toBeGreaterThan(dist * 3);
    });
  }

  it('smooths a single wheel notch over multiple frames and treats 10 trackpad steps like 1 notch', () => {
    const a = mapScene(1500, 1000);
    const z0 = a.camera.position.z;
    a.zoomByWheel(900, 300, -100);
    expect(a.stepZoom(1 / 60)).toBe(true);
    const z1 = a.camera.position.z;
    expect(z1).toBeLessThan(z0);
    for (let k = 0; k < 60; k += 1) a.stepZoom(1 / 60);
    const zEnd = a.camera.position.z;
    // The first frame covers part of the step, not all of it (smooth, not snappy).
    expect(z1).toBeGreaterThan(zEnd + (z0 - zEnd) * 0.3);

    const b = mapScene(1500, 1000);
    for (let k = 0; k < 10; k += 1) b.zoomByWheel(900, 300, -10);
    for (let k = 0; k < 60; k += 1) b.stepZoom(1 / 60);
    expect(b.camera.position.z).toBeCloseTo(zEnd, 3);
  });

  it('pins a foreground star under the pointer when zooming in and out in 3D', () => {
    const s = headlessScene({ autoRotate: false, drift: false });
    const positions = new Float32Array([
      -40, -10, 60,
      40, 20, -60,
      0, 0, 0,
    ]);
    feed(s, { positions, colors: new Float32Array(9).fill(1), sizes: new Float32Array(3).fill(1.5) });
    const star = [positions[0], positions[1], positions[2]];
    const start = s.project(star);
    expect(s.pick(start.x, start.y)).toBe(0);
    s.zoomByWheel(start.x, start.y, -100);
    s.zoomByWheel(start.x, start.y, -100);
    for (let k = 0; k < 40; k += 1) s.stepZoom(1 / 60);
    const zoomedIn = s.project(star);
    expect(Math.hypot(zoomedIn.x - start.x, zoomedIn.y - start.y)).toBeLessThan(1);
    s.zoomByWheel(start.x, start.y, 100);
    for (let k = 0; k < 40; k += 1) s.stepZoom(1 / 60);
    const zoomedOut = s.project(star);
    expect(Math.hypot(zoomedOut.x - start.x, zoomedOut.y - start.y)).toBeLessThan(1);
  });

  it('in 2D, dragging with any button leaves the camera angle unchanged and left drags pan; in 3D left still turns', () => {
    const { s: flat, canvas: c2 } = wiredScene({ dims: 2, autoRotate: false });
    const d = makeCloud(100);
    feed(flat, d);
    const polar0 = flat.controls.getPolarAngle();
    const az0 = flat.controls.getAzimuthalAngle();
    const tx0 = flat.controls.target.x;
    const tz0 = flat.controls.target.z;

    // Left drag (0): pans, does NOT rotate.
    drag(c2, 0, 750, 500, 900, 420);
    for (let k = 0; k < 40; k += 1) flat.controls.update(1 / 60);
    expect(flat.controls.getPolarAngle()).toBeCloseTo(polar0, 6);
    expect(flat.controls.getAzimuthalAngle()).toBeCloseTo(az0, 6);
    expect(flat.controls.target.x).not.toBeCloseTo(tx0, 1);
    expect(flat.controls.target.z).toBeCloseTo(tz0, 6);

    // Middle drag (1) and right drag (2): never rotate either.
    drag(c2, 1, 750, 500, 880, 380);
    drag(c2, 2, 750, 500, 620, 620);
    for (let k = 0; k < 40; k += 1) flat.controls.update(1 / 60);
    expect(flat.controls.getPolarAngle()).toBeCloseTo(polar0, 6);
    expect(flat.controls.getAzimuthalAngle()).toBeCloseTo(az0, 6);

    // In 3D, left drag still turns.
    const { s: deep, canvas: c3 } = wiredScene({ dims: 3, autoRotate: false });
    feed(deep, d);
    const az3 = deep.controls.getAzimuthalAngle();
    drag(c3, 0, 750, 500, 920, 440);
    for (let k = 0; k < 40; k += 1) deep.controls.update(1 / 60);
    expect(Math.abs(deep.controls.getAzimuthalAngle() - az3)).toBeGreaterThan(0.05);

    flat.controls.dispose();
    deep.controls.dispose();
  });

  it('switching 3D → 2D glides smoothly before locking angles, and 2D → 3D restores rotation', () => {
    const { s, canvas } = wiredScene({ dims: 3, autoRotate: false });
    const d = makeCloud(100);
    feed(s, d);
    drag(canvas, 0, 750, 500, 900, 450);
    for (let k = 0; k < 40; k += 1) s.controls.update(1 / 60);
    expect(Math.abs(s.controls.getAzimuthalAngle())).toBeGreaterThan(0.05);

    s.firstFrameDone = true;
    s.setOptions({ dims: 2 });
    s.refit({ animate: true, duration: 400 });
    expect(s.camTween).not.toBeNull();
    // Mid-tween: still angled (did not snap on frame 1).
    s.stepCamera(0);
    s.stepCamera(200);
    s.controls.update(1 / 60);
    expect(Math.abs(s.controls.getAzimuthalAngle())).toBeGreaterThan(0.01);
    // End of tween: flat and locked.
    s.stepCamera(450);
    s.controls.update(1 / 60);
    expect(s.camTween).toBeNull();
    expect(s.controls.getAzimuthalAngle()).toBeCloseTo(0, 5);
    expect(s.controls.getPolarAngle()).toBeCloseTo(Math.PI / 2, 5);
    expect(s.controls.enableRotate).toBe(false);

    // Back to 3D: rotation works again.
    s.setOptions({ dims: 3 });
    expect(s.controls.enableRotate).toBe(true);
    drag(canvas, 0, 750, 500, 900, 450);
    for (let k = 0; k < 40; k += 1) s.controls.update(1 / 60);
    expect(Math.abs(s.controls.getAzimuthalAngle())).toBeGreaterThan(0.05);
    s.controls.dispose();
  });

  it('a wheel or drag during the glide to 2D still ends flat and locked', () => {
    for (const takeOver of ['wheel', 'drag']) {
      const { s, canvas } = wiredScene({ dims: 3, autoRotate: false });
      feed(s, makeCloud(100));
      drag(canvas, 0, 750, 500, 900, 450);
      for (let k = 0; k < 40; k += 1) s.controls.update(1 / 60);
      expect(Math.abs(s.controls.getAzimuthalAngle())).toBeGreaterThan(0.05);
      s.firstFrameDone = true;
      s.setOptions({ dims: 2 });
      s.refit({ animate: true, duration: 400 });
      s.stepCamera(0);
      s.stepCamera(200);
      // The user takes over halfway: the glide stops where it is.
      if (takeOver === 'wheel') s.zoomByWheel(750, 500, -100);
      else {
        s.userMoved = true;
        s.stepCamera(250);
      }
      expect(s.camTween).toBeNull();
      s.controls.update(1 / 60);
      expect(s.controls.getAzimuthalAngle()).toBeCloseTo(0, 5);
      expect(s.controls.getPolarAngle()).toBeCloseTo(Math.PI / 2, 5);
      s.controls.dispose();
    }
  });

  it('setOptions({ zoomSpeed }) changes the zoom step size, and reset/fitVisible cancel pending zoom', () => {
    const s = mapScene(1500, 1000);
    s.setOptions({ zoomSpeed: 0.8 });
    const z0 = s.camera.position.z;
    s.zoomByWheel(750, 500, -100);
    for (let k = 0; k < 40; k += 1) s.stepZoom(1 / 60);
    const zSlow = s.camera.position.z;

    s.resetCamera();
    s.setOptions({ zoomSpeed: 4.5 });
    s.zoomByWheel(750, 500, -100);
    for (let k = 0; k < 40; k += 1) s.stepZoom(1 / 60);
    const zFast = s.camera.position.z;
    expect(z0 - zFast).toBeGreaterThan((z0 - zSlow) * 3);

    s.zoomByWheel(750, 500, -100);
    expect(s.zoomPending).not.toBeNull();
    s.fitVisible({ animate: false });
    expect(s.zoomPending).toBeNull();
  });

  it('does not drift target when zooming past MIN_DISTANCE or MAX_DISTANCE', () => {
    const s = mapScene(1500, 1000);
    s.zoomByWheel(1100, 300, -100);
    for (let k = 0; k < 200; k += 1) s.zoomByWheel(1100, 300, -100);
    for (let k = 0; k < 200; k += 1) s.stepZoom(1 / 60);
    expect(s.camera.position.z).toBeCloseTo(MIN_DISTANCE, 5);
    const tAtMin = s.controls.target.clone();
    s.zoomByWheel(200, 800, -100);
    for (let k = 0; k < 40; k += 1) s.stepZoom(1 / 60);
    expect(s.controls.target.distanceTo(tAtMin)).toBe(0);
    expect(s.camera.position.z).toBeCloseTo(MIN_DISTANCE, 5);
  });

  it('dblClick notifies listeners with container-local CSS px', () => {
    const { s } = wiredScene({ dims: 2, autoRotate: false });
    const seen = [];
    s.onDoubleClick((at) => seen.push(at));
    s.dblClick({ clientX: 412, clientY: 288 });
    expect(seen).toEqual([{ x: 412, y: 288 }]);
    s.controls.dispose();
  });
});

describe('FpsMeter', () => {
  it('reports a steady 60 fps about twice a second', () => {
    const m = new FpsMeter();
    const reports = [];
    for (let k = 0; k <= 180; k += 1) {
      const fps = m.tick(k * (1000 / 60));
      if (fps !== null) reports.push(fps);
    }
    expect(reports.length).toBeGreaterThanOrEqual(5);
    expect(reports.length).toBeLessThanOrEqual(7);
    expect(reports.at(-1)).toBeCloseTo(60, 3);
  });

  it('follows a drop to 30 fps within about three seconds, and reset() skips a gap', () => {
    const m = new FpsMeter();
    let t = 0;
    for (let k = 0; k < 120; k += 1) m.tick((t += 1000 / 60));
    for (let k = 0; k < 90; k += 1) m.tick((t += 1000 / 30));
    expect(m.fps).toBeLessThan(33);
    expect(m.fps).toBeGreaterThan(30);
    m.reset();
    expect(m.tick(t + 60000)).toBe(null); // a hidden tab: no 0.02 fps frame
    expect(m.fps).toBe(null);
  });
});

describe('a search that shows only its hits', () => {
  /** 3,000 stars in a 3D cloud (no drift), every 25th one a hit. */
  function hitScene() {
    const n = 3000;
    const r = rng(127);
    const s = headlessScene({ reducedMotion: true, autoRotate: false, drift: false });
    feed(s, {
      positions: Float32Array.from({ length: n * 3 }, () => r() * 160 - 80),
      colors: new Float32Array(n * 3).fill(1),
      sizes: Float32Array.from({ length: n }, () => 0.7 + r() * 2),
    });
    const hits = [];
    for (let i = 0; i < n; i += 25) hits.push(i);
    return { s, hits, isHit: (i) => i % 25 === 0 };
  }

  it('pick() and pickBrute() never return a non-hit, and still find the hits', () => {
    const { s, hits, isHit } = hitScene();
    const spots = [...starSpots(s, 600, 7), ...seededSpots(s, 400, 8)];
    // Without the switch the non-hits are hovered as before: the spots are not empty of them.
    s.setEmphasis(hits, { only: false });
    const before = spots.map(([x, y]) => s.pick(x, y)).filter((i) => i !== null && !isHit(i)).length;
    expect(before).toBeGreaterThan(100);
    s.setEmphasis(hits, { only: true });
    let found = 0;
    for (const [x, y] of spots) {
      const got = s.pick(x, y);
      expect(got === null || isHit(got), `pick at ${x},${y}`).toBe(true);
      const brute = s.pickBrute(x, y);
      expect(brute === null || isHit(brute), `pickBrute at ${x},${y}`).toBe(true);
      if (got !== null) found += 1;
    }
    // Every hit under its own star is still found.
    for (const h of hits.slice(0, 40)) {
      const p = s.project(s.positionOf(h));
      if (!p.visible) continue;
      const got = s.pick(p.x, p.y);
      expect(got).not.toBe(null);
      expect(isHit(got)).toBe(true);
    }
    expect(found).toBeGreaterThan(0);
    // The end of the search: every point is hovered again.
    s.setEmphasis(null);
    expect(spots.map(([x, y]) => s.pick(x, y)).filter((i) => i !== null && !isHit(i)).length).toBe(before);
  });

  it('a non-hit under a resting pointer loses its card when the hits come', () => {
    const { s, hits, isHit } = hitScene();
    const other = 1;
    expect(isHit(other)).toBe(false);
    s.setHovered(other, { x: 10, y: 10 });
    s.setEmphasis(hits, { only: true });
    expect(s.hovered).toBe(null);
  });
});

describe('warmup and diagnostics', () => {
  it('setTargets() builds PointGrid eagerly instead of lazily on first pick()', () => {
    const s = headlessScene({ reducedMotion: true, autoRotate: false, drift: false });
    expect(s.grid).toBe(null);
    feed(s, {
      positions: Float32Array.from([0, 0, 0, 5, 0, 0, 0, 5, 0]),
      colors: new Float32Array(9).fill(1),
      sizes: new Float32Array(3).fill(1),
    });
    expect(s.grid).not.toBe(null);
    expect(s.grid.count).toBe(3);
  });

  it('warmup() compiles the scene and warms up PhotoQuads', () => {
    const s = headlessScene({ reducedMotion: true, autoRotate: false, drift: false });
    feed(s, {
      positions: Float32Array.from([0, 0, 0, 5, 0, 0]),
      colors: new Float32Array(6).fill(1),
      sizes: new Float32Array(2).fill(1),
    });
    const compiled = [];
    let photoWarmupCalled = false;
    s.renderer.compile = (sc) => compiled.push(sc);
    s.photos.warmup = () => {
      photoWarmupCalled = true;
    };
    s.warmup();
    expect(compiled).toEqual([s.scene]);
    expect(photoWarmupCalled).toBe(true);
  });

  it('frame() records phase timings only when setDiagnostics() is active', () => {
    const s = headlessScene({ reducedMotion: true, autoRotate: false, drift: false });
    feed(s, {
      positions: Float32Array.from([0, 0, 0, 5, 0, 0]),
      colors: new Float32Array(6).fill(1),
      sizes: new Float32Array(2).fill(1),
    });
    s.renderer.render = () => {};
    s.raf = 0;
    const prevRaf = globalThis.requestAnimationFrame;
    globalThis.requestAnimationFrame = () => 1;
    try {
      const samples = [];
      const stop = s.setDiagnostics((sample) => samples.push(sample));
      s.dirty = true;
      s.frame(100);
      s.dirty = true;
      s.frame(180);
      expect(samples).toHaveLength(2);
      expect(samples[1].frameGap).toBe(80);
      for (const k of ['controls', 'map', 'photosLook', 'photosUpload', 'photosPlace', 'pixelRatio', 'pick', 'render', 'total']) {
        expect(typeof samples[1][k]).toBe('number');
      }
      expect(samples[1].quadsBefore).toBe(0);
      expect(samples[1].quadsAfter).toBe(0);
      stop();
      s.dirty = true;
      s.frame(200);
      expect(samples).toHaveLength(2);
      expect(s.diagnosticsInfo()).toEqual({
        quadCount: 0,
        viewport: { width: s.width, height: s.height },
        dpr: 1,
        renderer: 'unknown',
      });
    } finally {
      globalThis.requestAnimationFrame = prevRaf;
    }
  });

  it('restoreContext() still marks dirty, notifies listeners, and restarts when warmup() throws', () => {
    const s = headlessScene({ reducedMotion: true, autoRotate: false, drift: false });
    const events = [];
    const warns = [];
    const origWarn = console.warn;
    console.warn = (...args) => warns.push(args);
    s.contextLost = true;
    s.disposeComposer = () => events.push('disposeComposer');
    s.photos.contextRestored = () => events.push('photos.contextRestored');
    s.applyBloom = () => events.push('applyBloom');
    s.warmup = () => {
      events.push('warmup');
      throw new Error('simulated gpu restore failure');
    };
    s.markAllDirty = () => events.push('markAllDirty');
    s.onContextLost((lost) => events.push(['contextLost', lost]));
    s.start = () => events.push('start');
    try {
      expect(() => s.restoreContext()).not.toThrow();
    } finally {
      console.warn = origWarn;
    }
    expect(s.contextLost).toBe(false);
    expect(warns).toHaveLength(1);
    expect(events).toEqual([
      'disposeComposer',
      'photos.contextRestored',
      'applyBloom',
      'warmup',
      'markAllDirty',
      ['contextLost', false],
      'start',
    ]);
  });
});

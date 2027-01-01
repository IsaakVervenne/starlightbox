// What the scene tests compare with: a made-up cloud of stars, and the slow, plain version of what the scene does with
// grids and samples. Each function here says what the answer means and looks at every point; none shares code with
// scene.js, crowding.js or pickGrid.js, so a mistake there cannot hide here too. For tests only.
import * as THREE from 'three';
import { seeded } from '../random.js';

const FOV = 45;
const LAYOUT_RADIUS = 100;
const SPRITE = 4.2; // world units a star of size 1 is drawn wide, halo included

/**
 * `n` stars in `clusters` balls of very different sizes, the first with the most stars, plus one star in ten loose in
 * between. What feed() (headless.js) takes. `spread` 1 packs a ball so tight that stars overlap; more makes it looser
 * and lets the balls run into each other.
 */
export function makeCloud(n, { clusters = 12, spread = 1, seed = 17 } = {}) {
  const r = seeded(seed);
  const inBall = (radius) => {
    const at = [r.normal(), r.normal(), r.normal()];
    const scale = (radius * Math.cbrt(r.next())) / Math.hypot(...at);
    return at.map((v) => v * scale);
  };
  const share = Array.from({ length: clusters }, (_, k) => 1 / (k + 2));
  const total = share.reduce((a, b) => a + b, 0);
  const balls = share.map((part, k) => {
    const radius = spread * Math.max(1, 0.55 * Math.cbrt((part / total) * n));
    // Around the middle in a spiral, so the balls lie apart and at every depth.
    const y = clusters > 1 ? 1 - (2 * k) / (clusters - 1) : 0;
    const turn = k * 2.399963;
    const wide = Math.sqrt(1 - y * y);
    const far = LAYOUT_RADIUS * (0.55 + 0.35 * r.next());
    const center = [Math.cos(turn) * wide * far, y * far, Math.sin(turn) * wide * far];
    return { key: `ball ${k}`, label: `Ball ${k}`, center, radius, color: [r.next(), r.next(), r.next()], count: 0 };
  });
  const positions = new Float32Array(n * 3);
  const colors = new Float32Array(n * 3);
  const sizes = new Float32Array(n);
  for (let i = 0; i < n; i += 1) {
    let at = r.next() * total;
    const k = share.findIndex((part) => (at -= part) < 0);
    const ball = i % 10 === 0 ? null : balls[k < 0 ? 0 : k];
    if (ball) ball.count += 1;
    const [x, y, z] = inBall(ball ? ball.radius : LAYOUT_RADIUS);
    const [cx, cy, cz] = ball ? ball.center : [0, 0, 0];
    positions.set([x + cx, y + cy, z + cz], i * 3);
    colors.set(ball ? ball.color : [0.5, 0.5, 0.5], i * 3);
    sizes[i] = 0.7 * 8 ** (r.next() ** 4); // 0.7 to 5.6, most of them small
  }
  const anchors = balls.map(({ key, label, center, radius, count }) => ({
    key,
    label,
    pos: [center[0], center[1] + radius * 1.15, center[2]],
    center,
    radius,
    count,
    glow: true,
  }));
  return { positions, colors, sizes, anchors, anchorColors: new Map(balls.map((b) => [b.key, b.color])) };
}

/** Halo strength for this many visible stars: full up to 1500, then falling with the square root, never under 0.35. */
const haloStrength = (visible) => Math.min(1, Math.max(0.35, Math.sqrt(1500 / visible)));

/**
 * How crowded each star is, by comparing every pair of shown stars. A neighbour on the same spot counts 1 and one at
 * the reach counts 0; a pair whose mean size w is above 1 counts w² and reaches w times as far, 2.4 at most. The reach
 * is 2.4, or less in a layout whose stars lie evenly closer together than 1.8, as long as there are few of them.
 */
export function crowdingOf({ positions: p, sizes }, mask) {
  const n = p.length / 3;
  const shown = [];
  for (let i = 0; i < n; i += 1) if (mask[i]) shown.push(i);
  const gap2 = (i, j) => (p[i * 3] - p[j * 3]) ** 2 + (p[i * 3 + 1] - p[j * 3 + 1]) ** 2 + (p[i * 3 + 2] - p[j * 3 + 2]) ** 2;
  // The spacing: the median distance to the nearest neighbour, over every step-th shown star.
  const step = Math.ceil(shown.length / 800);
  const nearest = [];
  for (let k = step - 1; k < shown.length; k += step) {
    let best = 2.4 ** 2;
    for (const j of shown) if (j !== shown[k]) best = Math.min(best, gap2(shown[k], j));
    nearest.push(best);
  }
  nearest.sort((a, b) => a - b);
  const even = Math.min(1, Math.max(0.55, Math.sqrt(nearest[Math.floor(nearest.length / 2)]) / 1.8));
  const few = Math.min(1, Math.max(0, (haloStrength(shown.length) - 0.4) / 0.6));
  const reach = 2.4 * (1 - few * (1 - even));

  const near = new Float64Array(n);
  for (let a = 0; a < shown.length; a += 1) {
    const i = shown[a];
    for (let b = a + 1; b < shown.length; b += 1) {
      const j = shown[b];
      const d2 = gap2(i, j);
      if (d2 < 2.4 ** 2) {
        const w = Math.max(1, (sizes[i] + sizes[j]) / 2);
        const reach2 = Math.min(2.4, reach * w) ** 2;
        const weight = d2 < reach2 ? (1 - d2 / reach2) * w * w : 0;
        near[i] += weight;
        near[j] += weight;
      }
    }
  }
  return Float32Array.from(near, (sum) => 1 - Math.exp(-sum / 3));
}

/**
 * What lies under the pointer, for the camera as it stands now: returns (x, y) => the star drawn nearest to that spot
 * whose disc, with 4 px of slack and 6 px at least, reaches it; null when none does. three.js projects the stars, each
 * at its place × the breathing + its drift.
 */
export function pickerOf(scene) {
  const { camera, width, height, current, mask, sizes, seeds, n, time, breath } = scene;
  camera.updateMatrixWorld();
  const pxPerUnit = height / 2 / Math.tan(THREE.MathUtils.degToRad(FOV / 2)); // at distance 1
  const focus = camera.position.distanceTo(scene.controls.target);
  const drift = scene.driftActive() ? 0.55 : 0;
  const halo = haloStrength(mask.reduce((sum, m) => sum + m, 0));
  const drawn = [];
  const v = new THREE.Vector3();
  for (let i = 0; i < n; i += 1) {
    if (!mask[i]) continue;
    const phase = seeds[i] * 2 * Math.PI;
    v.fromArray(current, i * 3).multiplyScalar(breath);
    v.x += drift * Math.sin(time * 0.53 + phase * 3);
    v.y += drift * Math.sin(time * 0.41 + phase * 5 + 1.3);
    v.z += drift * Math.sin(time * 0.47 + phase * 7 + 2.1);
    const depth = -v.applyMatrix4(camera.matrixWorldInverse).z;
    if (depth <= 0) continue;
    v.applyMatrix4(camera.projectionMatrix);
    // The disc: 13 % of the sprite at the focus, 1.2 to 3 px per unit of size; up to 5.2 px, and no longer fainter for
    // the number of stars, once 2.4 units fill 150 px on the screen (from 48 px on, smoothly).
    const t = Math.min(1, Math.max(0, ((2.4 * pxPerUnit) / depth - 48) / (150 - 48)));
    const close = t * t * (3 - 2 * t);
    const unit = Math.min(3 + 2.2 * close, Math.max(1.2, ((SPRITE * pxPerUnit) / focus) * 0.13));
    const disc = Math.max(1, unit * Math.sqrt(focus / depth) * (0.88 + 0.12 * (halo + (1 - halo) * close)) * sizes[i]);
    drawn.push({ i, x: ((v.x + 1) / 2) * width, y: ((1 - v.y) / 2) * height, depth, reach: Math.max(6, disc / 2 + 4) });
  }
  return (x, y) => {
    let best = null;
    let bestScore = Infinity;
    for (const star of drawn) {
      const d2 = (star.x - x) ** 2 + (star.y - y) ** 2;
      const score = d2 + star.depth * 1e-4; // at the same spot, the star in front
      if (d2 <= star.reach ** 2 && score < bestScore) {
        best = star.i;
        bestScore = score;
      }
    }
    return best;
  };
}

/** Each nebula's strength: its own, times the root of the share of its stars that shows. A star counts for the first
 *  nebula it lies in (within 1.05 × its radius). */
export function nebulaStrengths({ positions: p, anchors }, mask, full) {
  const seen = anchors.map(() => 0);
  for (let i = 0; i < p.length / 3; i += 1) {
    if (!mask[i]) continue;
    const k = anchors.findIndex(({ center: [x, y, z], radius }) =>
      Math.hypot(p[i * 3] - x, p[i * 3 + 1] - y, p[i * 3 + 2] - z) <= radius * 1.05);
    if (k >= 0) seen[k] += 1;
  }
  return anchors.map((a, k) => full[k] * Math.sqrt(Math.min(1, seen[k] / a.count)));
}

/** The labels that keep a place: those with a shown star at most 1.5 × as far away as the nearest star of all, plus a
 *  little slack (squared: 6 % of the layout's radius) for a label that sits on a star. */
export function labelledSpots({ positions: p, anchors }, mask) {
  const spots = [];
  for (const { pos } of anchors) {
    let nearest = Infinity;
    let nearestShown = Infinity;
    for (let i = 0; i < p.length / 3; i += 1) {
      const d = Math.hypot(p[i * 3] - pos[0], p[i * 3 + 1] - pos[1], p[i * 3 + 2] - pos[2]);
      nearest = Math.min(nearest, d);
      if (mask[i]) nearestShown = Math.min(nearestShown, d);
    }
    if (nearestShown ** 2 <= (1.5 * nearest) ** 2 + (0.06 * LAYOUT_RADIUS) ** 2) spots.push(pos);
  }
  return spots;
}

/** What the camera frames when it looks at everything: every star and label, from the middle of the box around them. */
export function fullFit({ positions: p, anchors }) {
  const all = [];
  for (let i = 0; i < p.length; i += 3) all.push([p[i], p[i + 1], p[i + 2]]);
  for (const { pos } of anchors) all.push(pos);
  const centre = [0, 1, 2].map((axis) => {
    let lo = Infinity;
    let hi = -Infinity;
    for (const at of all) {
      lo = Math.min(lo, at[axis]);
      hi = Math.max(hi, at[axis]);
    }
    return (lo + hi) / 2;
  });
  let radius = 0;
  for (const at of all) radius = Math.max(radius, Math.hypot(at[0] - centre[0], at[1] - centre[1], at[2] - centre[2]));
  const rel = Float32Array.from(all.flatMap((at) => at.map((v, axis) => v - centre[axis])));
  return { centre, radius, rel, room: new Float32Array(all.length) };
}

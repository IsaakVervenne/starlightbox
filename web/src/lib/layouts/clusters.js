// The "clusters" form: one packed ball of points per value of the primary axis, its size growing
// with the number of points in it, the balls spread around the middle with a small gap; with
// a secondary axis, each ball holds smaller balls, one per value of that axis. In 2D the balls are
// discs on the plane z = 0. A Layout as described in ../contracts.js; it reads points only through
// `fold`, `pointOrder` and `timeScale`.
//
// In 3D the balls are spheres, and their centres are packed side by side facing the camera, then
// set in depth by time: the cluster whose points are the newest (by their median date)
// in front, the oldest at the back, evenly spaced by that rank over DEPTH_SHARE of the picture's
// width. Packed in depth as well, one cluster would hide behind another on screen; flat, the
// clusters stacked into one column side-on. The catch-all values ("Other", "(no place)", ...) go to
// the rim, so the biggest bucket of leftovers does not sit in the middle of the picture.
import { fold, valueLabel, pointOrder, isMuted, OTHER, LAYOUT_RADIUS, DEFAULT_TOP_N } from '../contracts.js';
import { hashString, mulberry32 } from '../random.js';
import { timeScale } from './common.js';

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));
/** How much of its packed radius a ball's points fill. */
const FILL = 0.78;
/**
 * How far above a ball's topmost point its label sits: a small share of the ball, at most this
 * many world units. Relative, so it stays small when the camera zooms in on one cluster (a solo);
 * the label layer adds its own pixel gap on top.
 */
const LABEL_LIFT = 0.02 * LAYOUT_RADIUS;
const LABEL_LIFT_SHARE = 0.04;
/** In 3D, how deep the clusters reach as a share of the packed picture's width (front to back). */
export const DEPTH_SHARE = 0.6;
/** Clusters with fewer points than this get no label. */
export const MIN_LABELLED = 3;

/**
 * Centres for circles/balls of the given radii, packed around the origin: largest in the middle,
 * then relaxed so they keep `gap` (a fraction of the radii) between them, pulled gently inward.
 * Balls flagged in `outer` are left out of that and set around the rim afterwards.
 * Deterministic for the same radii and seed.
 * @param {number[]} radii
 * @param {2|3} dims
 * @param {() => number} rand
 * @param {number} gap   1.0 = touching; 0.95 a light overlap; 1.1 a visible gap
 * @param {{ outer?: boolean[] }} [opts]
 * @returns {number[][]} [x, y, z] per radius, same order as `radii`
 */
export function packBalls(radii, dims, rand, gap = 1.08, { outer = null } = {}) {
  const m = radii.length;
  if (m === 0) return [];
  if (outer && outer.some(Boolean) && !outer.every(Boolean)) return packWithRim(radii, dims, rand, gap, outer);
  if (m === 1) return [[0, 0, 0]];
  const is3D = dims === 3;
  const order = Array.from({ length: m }, (_, i) => i).sort((a, b) => radii[b] - radii[a] || a - b);
  let rSum = 0;
  for (let i = 0; i < m; i += 1) rSum += is3D ? radii[i] ** 3 : radii[i] ** 2;
  const total = is3D ? Math.cbrt(rSum) : Math.sqrt(rSum);
  const px = new Float64Array(m);
  const py = new Float64Array(m);
  const pz = new Float64Array(m);
  const rArr = new Float64Array(m);
  const mass = new Float64Array(m);
  for (let i = 0; i < m; i += 1) {
    const r = radii[i];
    rArr[i] = r;
    mass[i] = Math.max(1e-6, is3D ? r ** 3 : r ** 2);
  }
  // Start: a sunflower (2D) or Fibonacci sphere (3D) of directions, the largest ball nearest the middle.
  for (let k = 0; k < m; k += 1) {
    const idx = order[k];
    const f = (k + 0.5) / m;
    const spread = total * 1.3 * (is3D ? Math.cbrt(f) : Math.sqrt(f));
    const theta = k * GOLDEN_ANGLE + rand() * 0.3;
    if (is3D) {
      const y = 1 - 2 * f;
      const s = Math.sqrt(Math.max(0, 1 - y * y));
      px[idx] = Math.cos(theta) * s * spread;
      py[idx] = y * spread;
      pz[idx] = Math.sin(theta) * s * spread;
    } else {
      px[idx] = Math.cos(theta) * spread;
      py[idx] = Math.sin(theta) * spread;
    }
  }
  const ITER = 220;
  const gap2 = gap * gap;
  // Flat typed arrays + squared-distance rejection avoid 1.7M Math.hypot calls and per-ball array indirection.
  for (let it = 0; it < ITER; it += 1) {
    // Gravity toward the middle, fading out so the last rounds only separate.
    if (it < ITER - 40) {
      const keep = 0.96;
      for (let i = 0; i < m; i += 1) {
        px[i] *= keep;
        py[i] *= keep;
        if (is3D) pz[i] *= keep;
      }
    }
    if (is3D) {
      for (let i = 0; i < m; i += 1) {
        let pxi = px[i];
        let pyi = py[i];
        let pzi = pz[i];
        const ri = rArr[i];
        const mi = mass[i];
        for (let j = i + 1; j < m; j += 1) {
          const dx = px[j] - pxi;
          const dy = py[j] - pyi;
          const dz = pz[j] - pzi;
          const d2 = dx * dx + dy * dy + dz * dz;
          const rSumIJ = ri + rArr[j];
          if (d2 >= rSumIJ * rSumIJ * gap2) continue;
          const want = rSumIJ * gap;
          let ux = dx;
          let uy = dy;
          let uz = dz;
          let d = Math.sqrt(d2);
          if (d < 1e-9) {
            // On top of each other: split along a seeded direction.
            const a = rand() * Math.PI * 2;
            ux = Math.cos(a);
            uy = Math.sin(a);
            uz = rand() - 0.5;
            d = Math.sqrt(ux * ux + uy * uy + uz * uz);
          }
          const push = (want - d) / d;
          const mj = mass[j];
          const wi = mj / (mi + mj);
          const wj = 1 - wi;
          pxi -= ux * push * wi;
          pyi -= uy * push * wi;
          pzi -= uz * push * wi;
          px[j] += ux * push * wj;
          py[j] += uy * push * wj;
          pz[j] += uz * push * wj;
        }
        px[i] = pxi;
        py[i] = pyi;
        pz[i] = pzi;
      }
    } else {
      for (let i = 0; i < m; i += 1) {
        let pxi = px[i];
        let pyi = py[i];
        const ri = rArr[i];
        const mi = mass[i];
        for (let j = i + 1; j < m; j += 1) {
          const dx = px[j] - pxi;
          const dy = py[j] - pyi;
          const d2 = dx * dx + dy * dy;
          const rSumIJ = ri + rArr[j];
          if (d2 >= rSumIJ * rSumIJ * gap2) continue;
          const want = rSumIJ * gap;
          let ux = dx;
          let uy = dy;
          let d = Math.sqrt(d2);
          if (d < 1e-9) {
            const a = rand() * Math.PI * 2;
            ux = Math.cos(a);
            uy = Math.sin(a);
            d = Math.sqrt(ux * ux + uy * uy);
          }
          const push = (want - d) / d;
          const mj = mass[j];
          const wi = mj / (mi + mj);
          const wj = 1 - wi;
          pxi -= ux * push * wi;
          pyi -= uy * push * wi;
          px[j] += ux * push * wj;
          py[j] += uy * push * wj;
        }
        px[i] = pxi;
        py[i] = pyi;
      }
    }
  }
  // Centre the whole group on the origin.
  let cx = 0;
  let cy = 0;
  let cz = 0;
  let w = 0;
  for (let i = 0; i < m; i += 1) {
    const mi = mass[i];
    cx += px[i] * mi;
    cy += py[i] * mi;
    if (is3D) cz += pz[i] * mi;
    w += mi;
  }
  const ox = cx / w;
  const oy = cy / w;
  const oz = is3D ? cz / w : 0;
  const out = new Array(m);
  for (let i = 0; i < m; i += 1) out[i] = [px[i] - ox, py[i] - oy, is3D ? pz[i] - oz : 0];
  return out;
}

/**
 * The named balls packed in the middle, then each `outer` ball (largest first) on the rim: the
 * first free spot just outside the packed group, searched from the lower right (away from the
 * panel) both ways round. Centred on the named balls, so they stay in the middle of the view.
 */
function packWithRim(radii, dims, rand, gap, outer) {
  const inner = [];
  const rim = [];
  radii.forEach((r, i) => (outer[i] ? rim : inner).push(i));
  const pos = radii.map(() => [0, 0, 0]);
  packBalls(inner.map((i) => radii[i]), dims, rand, gap).forEach((p, k) => {
    pos[inner[k]] = p;
  });
  const placed = [...inner];
  const ext = extentOf(inner.map((i) => pos[i]), inner.map((i) => radii[i]));
  rim.sort((a, b) => radii[b] - radii[a] || a - b);
  const gap2 = gap * gap;
  const free = (px, py, r) => {
    for (let k = 0; k < placed.length; k += 1) {
      const j = placed[k];
      const dx = px - pos[j][0];
      const dy = py - pos[j][1];
      const dz = pos[j][2];
      const want = r + radii[j];
      if (dx * dx + dy * dy + dz * dz < want * want * gap2) return false;
    }
    return true;
  };
  const START = -Math.PI / 4;
  for (const i of rim) {
    const r = radii[i];
    let found = null;
    for (let ring = 0; ring < 6 && !found; ring += 1) {
      const dist = ext + r * gap + ring * r;
      const step = Math.min(0.5, (r * 0.5) / dist);
      for (let s = 0; s < Math.ceil(Math.PI / step) && !found; s += 1) {
        for (const sign of s ? [1, -1] : [1]) {
          const a = START + sign * s * step;
          const px = Math.cos(a) * dist;
          const py = Math.sin(a) * dist;
          if (free(px, py, r)) {
            found = [px, py, 0];
            break;
          }
        }
      }
    }
    pos[i] = found || [Math.cos(START) * (ext + r * 3), Math.sin(START) * (ext + r * 3), 0];
    placed.push(i);
  }
  return pos;
}

/** How far the packed balls reach from the origin. */
function extentOf(centres, radii) {
  let e = 0;
  centres.forEach((c, i) => {
    e = Math.max(e, Math.hypot(c[0], c[1], c[2]) + radii[i]);
  });
  return e || 1;
}

/** The median date (0..1 on the scale) of each primary value's points, 0.5 for an empty one. */
function medianTimes(points, groups, scale) {
  const { t0, t1 } = scale;
  const span = t1 - t0;
  return groups.map((subs) => {
    let total = 0;
    for (let s = 0; s < subs.length; s += 1) total += subs[s].length;
    if (!total) return 0.5;
    // Float64Array.sort() uses native numeric ordering without JS comparator callbacks.
    const ts = new Float64Array(total);
    let w = 0;
    for (let s = 0; s < subs.length; s += 1) {
      const list = subs[s];
      for (let j = 0; j < list.length; j += 1) {
        const p = points[list[j]];
        const d = p.date;
        if (typeof d === 'number' && Number.isFinite(d)) {
          ts[w] = span > 0 ? Math.min(1, Math.max(0, (d - t0) / span)) : 0.5;
        } else {
          ts[w] = scale.frac(p);
        }
        w += 1;
      }
    }
    ts.sort();
    return ts[total >> 1];
  });
}

/** A ball's radius for `count` points: volume (3D) or area (2D) grows with the count. */
const ballRadius = (count, dims) => (dims === 3 ? Math.cbrt(Math.max(1, count)) : Math.sqrt(Math.max(1, count)));

/**
 * Put `list` (indices into the points array, already in order) into a ball at `centre` of radius `r`: the first point
 * in the middle, the last at the rim, each in a seeded direction. 2D: a sunflower disc.
 */
function fillBall(list, centre, r, dims, rand, out) {
  const c = list.length;
  const cx = centre[0];
  const cy = centre[1];
  const cz = centre[2];
  if (c === 1) {
    rand();
    if (dims === 3) {
      rand();
      rand();
    } else {
      rand();
    }
    const i3 = list[0] * 3;
    out[i3] = cx;
    out[i3 + 1] = cy;
    out[i3 + 2] = dims === 3 ? cz : 0;
    return;
  }
  const exp = dims === 3 ? 0.62 : 0.8;
  for (let k = 0; k < c; k += 1) {
    const i3 = list[k] * 3;
    const f = (k + 0.5) / c;
    // Denser in the middle than uniform (f^(1/3) in 3D, f^(1/2) in 2D), so a ball has a bright core
    // and a soft, thinning edge.
    const rad = r * Math.pow(f, exp) * (0.94 + rand() * 0.12);
    if (dims === 3) {
      const u = rand() * 2 - 1;
      const a = rand() * Math.PI * 2;
      const s = Math.sqrt(1 - u * u);
      out[i3] = cx + Math.cos(a) * s * rad;
      out[i3 + 1] = cy + u * rad;
      out[i3 + 2] = cz + Math.sin(a) * s * rad;
    } else {
      const a = k * GOLDEN_ANGLE + (rand() - 0.5) * 0.35;
      out[i3] = cx + Math.cos(a) * rad;
      out[i3 + 1] = cy + Math.sin(a) * rad;
      out[i3 + 2] = 0;
    }
  }
}

/**
 * @param {import('../contracts.js').Point[]} points
 * @param {import('../contracts.js').LayoutOptions} opts
 */
export function clusters(points, opts) {
  const { primary, secondary, orderBy = 'date', seed = 1 } = opts;
  const dims = opts.dims === 2 ? 2 : 3;
  const topN = opts.fold ?? DEFAULT_TOP_N;
  const n = points.length;
  const positions = new Float32Array(n * 3);
  if (n === 0) return { positions, anchors: [] };

  // A value with fewer than opts.minCount points (FormMeta.minCount: 3) joins Other, so the
  // picture has no unlabelled specks; the page folds its legend the same way (foldFor).
  const outer = fold(points, primary, topN, OTHER, { minCount: opts.minCount ?? 1 });
  const inner = secondary && secondary.key !== outer.dim.key ? fold(points, secondary, topN) : null;
  const cmp = pointOrder(orderBy, seed);

  // Points per primary value, then per secondary value inside it (display order of the folds).
  const groups = outer.values.map(() => (inner ? inner.values.map(() => []) : [[]]));
  // Indices into `points` (not p.i): a layout of a filtered subset writes at the subset's positions.
  const outerIdx = outer.indexOf;
  if (inner) {
    const innerIdx = inner.indexOf;
    for (let k = 0; k < n; k += 1) {
      const p = points[k];
      groups[outerIdx(p)][innerIdx(p)].push(k);
    }
  } else {
    for (let k = 0; k < n; k += 1) groups[outerIdx(points[k])][0].push(k);
  }

  // Inside each ball: the sub-balls packed in a unit layout, then scaled to the ball.
  const balls = groups.map((subs, gi) => {
    const rand = mulberry32(hashString(`${seed}|clusters|${outer.dim.key}|${outer.values[gi]}`));
    const filled = subs.map((list, si) => ({ list, si })).filter((s) => s.list.length > 0);
    const subR = filled.map((s) => ballRadius(s.list.length, dims));
    // A clear gap between the sub-balls, so the second axis reads as separate small clouds.
    const centres = packBalls(subR, dims, rand, 1.32);
    const ext = extentOf(centres, subR);
    const count = filled.reduce((s, x) => s + x.list.length, 0);
    return { filled, subR, centres, ext, count, rand, r: ballRadius(count, dims) * (filled.length > 1 ? 1.12 : 1) };
  });

  const radii = balls.map((b) => b.r);
  const rand = mulberry32(hashString(`${seed}|clusters|${outer.dim.key}|${outer.values.length}`));
  const rim = outer.values.map((v) => isMuted(v));
  // Packed flat in both cases (see the top of the file); in 3D each centre then gets its depth from
  // its rank by median date: newest in front. Ties (and empty balls) keep the fold's order.
  const centres = packBalls(radii, 2, rand, 1.16, { outer: rim });
  if (dims === 3 && centres.length > 1) {
    let x0 = Infinity;
    let x1 = -Infinity;
    centres.forEach((c, i) => {
      x0 = Math.min(x0, c[0] - radii[i]);
      x1 = Math.max(x1, c[0] + radii[i]);
    });
    const depth = DEPTH_SHARE * (x1 - x0);
    const when = medianTimes(points, groups, timeScale(points));
    const rank = when
      .map((t, i) => ({ t, i }))
      .sort((a, b) => a.t - b.t || a.i - b.i)
      .reduce((out, { i }, r) => out.set(i, r), new Map());
    const m = centres.length;
    centres.forEach((c, i) => {
      c[2] = depth * (rank.get(i) / (m - 1) - 0.5);
    });
  }
  // Centre the box around all balls (the rim ones included) on the origin, so the picture is
  // balanced in the view and fills LAYOUT_RADIUS.
  const lo = [Infinity, Infinity, Infinity];
  const hi = [-Infinity, -Infinity, -Infinity];
  centres.forEach((c, i) => {
    for (let a = 0; a < 3; a += 1) {
      lo[a] = Math.min(lo[a], c[a] - radii[i]);
      hi[a] = Math.max(hi[a], c[a] + radii[i]);
    }
  });
  centres.forEach((c) => {
    for (let a = 0; a < 3; a += 1) c[a] -= (lo[a] + hi[a]) / 2;
  });
  if (dims === 2) centres.forEach((c) => (c[2] = 0));
  const scale = (LAYOUT_RADIUS * 0.95) / extentOf(centres, radii);

  const anchors = [];
  balls.forEach((b, gi) => {
    if (b.count === 0) return;
    const c = centres[gi].map((x) => x * scale);
    const r = b.r * scale;
    // Points fill only the inner part of the packed ball: the dark space left between balls is what
    // makes them read as separate clusters, also where 3D projection puts one behind another.
    const k = (r * FILL) / b.ext; // sub layout → this ball
    let top = -Infinity;
    b.filled.forEach((s, j) => {
      const sc = [c[0] + b.centres[j][0] * k, c[1] + b.centres[j][1] * k, c[2] + b.centres[j][2] * k];
      const list = s.list;
      if (list.length > 1) {
        let sorted = true;
        for (let m = 1; m < list.length; m += 1) {
          if (cmp(points[list[m - 1]], points[list[m]]) > 0) {
            sorted = false;
            break;
          }
        }
        if (!sorted) list.sort((a, b) => cmp(points[a], points[b]));
      }
      fillBall(list, sc, b.subR[j] * k, dims, b.rand, positions);
      for (let m = 0; m < list.length; m += 1) {
        const y = positions[list[m] * 3 + 1];
        if (y > top) top = y;
      }
    });
    const key = outer.values[gi];
    anchors.push({
      key,
      label: valueLabel(outer.dim, key),
      // The label sits just above the ball's topmost point (a thin ball's points stay well under
      // r × FILL, and a label there floats over nothing); the nebula at its centre.
      pos: /** @type {[number, number, number]} */ ([c[0], Math.max(top, c[1]) + Math.min(LABEL_LIFT, LABEL_LIFT_SHARE * r), c[2]]),
      center: /** @type {[number, number, number]} */ (c),
      radius: r,
      count: outer.counts[gi],
      // A cluster, not a label spot: the scene may put a faint nebula behind it.
      glow: true,
      // A label over one or two dots reads as floating over nothing; the legend still names it.
      // (Only Other or an ordered value can still be this small: minCount folds the rest.)
      ...(b.count < MIN_LABELLED ? { hideLabel: true } : {}),
    });
  });
  return { positions, anchors };
}

export default clusters;

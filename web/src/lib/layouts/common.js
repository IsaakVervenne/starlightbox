// Shared pieces of the cloud's layouts (layouts/*.js): folding the axes, grouping and ordering the points of a
// value, per-point jitter, the time scale and its ticks (`timeTicks` uses `Date.UTC(y, m − 1, 1)` because a photo's
// date is UTC midnight of its calendar day, contracts.md §2), anchors, guides, and the final fit inside LAYOUT_RADIUS.
// Pure functions: no DOM, no three.js.
//
// Jitter is seeded per point (its id and the layout seed), never by the order of calls, so a point
// keeps its little offset when a filter removes its neighbours and the transition stays calm.
import { fold, dimension, valueLabel, pointOrder, LAYOUT_RADIUS, DEFAULT_TOP_N } from '../contracts.js';
import { hashString, mulberry32 } from '../random.js';

export const R = LAYOUT_RADIUS;
export const TAU = Math.PI * 2;

/**
 * How deep a form is in 3D. A form gets about this much depth, so seen side-on (the camera yawed 90°) it is at least
 * half as deep as it is wide. Depth always means something, never noise: newer is nearer the camera.
 * 2D stays flat.
 */
export const DEPTH = 1.0 * R;

/** The depth of row j of k on a stair: the first row at the back (−depth / 2), the last in front. */
export const stairZ = (j, k, depth = DEPTH) => (k > 1 ? depth * (j / (k - 1) - 0.5) : 0);

/** The calendar dimensions an axis reads as a continuous time scale rather than as columns. */
export const CONTINUOUS_TIME = new Set(['year', 'quarter', 'month']);

/** An empty layout (no points). */
export function emptyLayout(withGuides = false) {
  const out = { positions: new Float32Array(0), anchors: [] };
  if (withGuides) out.guides = { lines: new Float32Array(0), labels: [] };
  return out;
}

/** The folded primary axis and, when given, the folded secondary axis. */
export function foldAxes(points, opts) {
  const topN = Number.isFinite(opts.fold) ? opts.fold : DEFAULT_TOP_N;
  const P = fold(points, dimension(opts.primary), topN);
  const secondary = opts.secondary ? dimension(opts.secondary) : null;
  const S = secondary ? fold(points, secondary, topN) : null;
  return { P, S };
}

/**
 * The point indices per value of a folded dimension, each list in `orderBy` order.
 * @returns {number[][]} one list per F.values entry
 */
export function groupIndices(points, F, orderBy = 'date', seed = 1) {
  const groups = F.values.map(() => []);
  for (let k = 0; k < points.length; k += 1) groups[F.indexOf(points[k])].push(k);
  const cmp = pointOrder(orderBy, seed);
  for (const g of groups) g.sort((a, b) => cmp(points[a], points[b]));
  return groups;
}

/** Point indices per (row value, column value) cell: cells[row][col] = [k...], in `orderBy` order. */
export function cellIndices(points, rows, cols, orderBy = 'date', seed = 1) {
  const cells = rows.values.map(() => cols.values.map(() => []));
  for (let k = 0; k < points.length; k += 1) cells[rows.indexOf(points[k])][cols.indexOf(points[k])].push(k);
  const cmp = pointOrder(orderBy, seed);
  for (const row of cells) for (const c of row) c.sort((a, b) => cmp(points[a], points[b]));
  return cells;
}

/** A generator for one point: the same numbers for the same point and seed, whatever else is drawn. */
export function pointRng(p, seed = 1, salt = 0) {
  const key = hashString(p && p.id != null ? p.id : String(p ? p.i : 0));
  const next = mulberry32((key ^ Math.imul((seed | 0) + 1, 0x9e3779b1) ^ Math.imul(salt + 1, 0x85ebca6b)) >>> 0);
  return {
    next,
    /** Uniform in [-1, 1). */
    sym: () => next() * 2 - 1,
    /** Standard normal, clipped to ±3 so a rare draw cannot fly out of its band. */
    gauss() {
      let u = 0;
      while (u === 0) u = next();
      const g = Math.sqrt(-2 * Math.log(u)) * Math.cos(TAU * next());
      return Math.max(-3, Math.min(3, g));
    },
  };
}

const ms = (p) => {
  const v = p && p.date instanceof Date ? p.date.getTime() : Number(p && p.date);
  return Number.isFinite(v) ? v : NaN;
};

/**
 * The time scale of these points: frac(p) in 0..1 between the first and the last date (0.5 when
 * they share one day), and x(ms) for any instant.
 */
export function timeScale(points) {
  let t0 = Infinity;
  let t1 = -Infinity;
  for (const p of points) {
    const v = ms(p);
    if (Number.isFinite(v)) {
      if (v < t0) t0 = v;
      if (v > t1) t1 = v;
    }
  }
  if (!Number.isFinite(t0)) {
    t0 = 0;
    t1 = 0;
  }
  const span = t1 - t0;
  const at = (v) => (span > 0 ? Math.min(1, Math.max(0, (v - t0) / span)) : 0.5);
  return {
    t0,
    t1,
    at,
    frac: (p) => {
      const v = ms(p);
      return Number.isFinite(v) ? at(v) : Number.isFinite(p && p.t) ? p.t : 0.5;
    },
  };
}

/**
 * Year starts and month starts (UTC calendar days) inside [t0, t1], as fractions of the scale.
 * Months only when the span is short enough for them to read (≤ 6 years).
 * @returns {{ years: { f: number, text: string }[], months: { f: number }[] }}
 */
export function timeTicks(scale) {
  const years = [];
  const months = [];
  if (!(scale.t1 > scale.t0)) return { years, months };
  const y0 = new Date(scale.t0).getUTCFullYear() - 1;
  const y1 = new Date(scale.t1).getUTCFullYear() + 1;
  const withMonths = y1 - y0 <= 8;
  for (let y = y0; y <= y1; y += 1) {
    for (let m = 1; m <= 12; m += 1) {
      if (m > 1 && !withMonths) break;
      const v = Date.UTC(y, m - 1, 1);
      if (v < scale.t0 || v > scale.t1) continue;
      const f = scale.at(v);
      if (m === 1) years.push({ f, text: String(y) });
      else months.push({ f });
    }
  }
  return { years, months };
}

/**
 * Collects guide segments and labels. A segment may carry the value key it belongs to (a line per value): `done()`
 * then adds `lineKeys`, one key or null per segment, so a scene that colours guides per value can; one that does not
 * draws them in the neutral guide colour.
 * @returns {{ line: Function, polyline: Function, circle: Function, label: Function, done: Function }}
 */
export function guideBuilder() {
  const lines = [];
  const keys = [];
  const labels = [];
  const api = {
    line(a, b, key = null) {
      lines.push(a[0], a[1], a[2], b[0], b[1], b[2]);
      keys.push(key);
      return api;
    },
    polyline(pts, key = null) {
      for (let k = 1; k < pts.length; k += 1) api.line(pts[k - 1], pts[k], key);
      return api;
    },
    /** A circle of radius r around the z axis; `zAt(r)` lifts it. */
    circle(r, z = 0, segments = 96) {
      const pts = [];
      for (let s = 0; s <= segments; s += 1) {
        const a = (TAU * s) / segments;
        pts.push([r * Math.cos(a), r * Math.sin(a), z]);
      }
      return api.polyline(pts);
    },
    /** `align`: 'right' = the label ends at pos, 'left' = it starts there; centred by default. */
    label(text, pos, align) {
      const l = { text: String(text), pos: [pos[0], pos[1], pos[2]] };
      if (align === 'left' || align === 'right') l.align = align;
      labels.push(l);
      return api;
    },
    done() {
      const out = { lines: new Float32Array(lines), labels };
      if (keys.some((k) => k !== null)) out.lineKeys = keys;
      return out;
    },
  };
  return api;
}

/** An anchor for value index j of F. */
export function anchorOf(F, j, pos, radius) {
  const key = F.values[j];
  return {
    key,
    label: valueLabel(F.dim, key),
    pos: [pos[0], pos[1], pos[2]],
    radius: Math.max(0, radius),
    count: F.counts[j],
  };
}

/** Anchors at the centre of each group's points, radius = 1.5 × their RMS distance from it. */
export function centroidAnchors(F, groups, positions) {
  return groups.map((g, j) => {
    let x = 0;
    let y = 0;
    let z = 0;
    for (const k of g) {
      x += positions[k * 3];
      y += positions[k * 3 + 1];
      z += positions[k * 3 + 2];
    }
    const c = g.length || 1;
    x /= c;
    y /= c;
    z /= c;
    let s = 0;
    for (const k of g) {
      const dx = positions[k * 3] - x;
      const dy = positions[k * 3 + 1] - y;
      const dz = positions[k * 3 + 2] - z;
      s += dx * dx + dy * dy + dz * dz;
    }
    return anchorOf(F, j, [x, y, z], 1.5 * Math.sqrt(s / c));
  });
}

/**
 * The last safety net: when positions or guide lines reach beyond 1.1 × LAYOUT_RADIUS, scale the
 * whole result (positions, anchors, guides) down around the origin. Layouts are designed to fit,
 * so this only bites on odd input; it keeps the contract either way.
 */
export function fitInside(result, limit = R * 1.1) {
  let max = 0;
  const scan = (arr) => {
    for (let k = 0; k < arr.length; k += 1) {
      const a = Math.abs(arr[k]);
      if (Number.isFinite(a) && a > max) max = a;
    }
  };
  scan(result.positions);
  if (result.guides) scan(result.guides.lines);
  if (!(max > limit)) return result;
  const f = limit / max;
  for (let k = 0; k < result.positions.length; k += 1) result.positions[k] *= f;
  for (const a of result.anchors) {
    a.pos = a.pos.map((v) => v * f);
    if (Array.isArray(a.center)) a.center = a.center.map((v) => v * f);
    a.radius *= f;
  }
  if (result.guides) {
    for (let k = 0; k < result.guides.lines.length; k += 1) result.guides.lines[k] *= f;
    for (const l of result.guides.labels) l.pos = l.pos.map((v) => v * f);
  }
  return result;
}

/** How far along its group a point is (0..1): its date on the scale for `date`, else its rank. */
export function alongFn(points, groups, orderBy, scale) {
  const u = new Float32Array(points.length);
  for (const g of groups) {
    for (let r = 0; r < g.length; r += 1) {
      const k = g[r];
      u[k] = orderBy === 'date' ? scale.frac(points[k]) : g.length > 1 ? r / (g.length - 1) : 0.5;
    }
  }
  return u;
}

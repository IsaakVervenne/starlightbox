// Meaning: the photos where the UMAP fit put them, so similar photos lie close together and every constellation is a
// glowing, named nebula. A Layout as described in docs/specs/contracts.md §6: points in, `positions` (n × 3) and
// `anchors` out, deterministic, inside about LAYOUT_RADIUS.
//
// Coordinates: `opts.columns.umap2` (2D, z = 0) or `.umap3` (3D), read by `p.i` (contracts.md §6.1). They are the raw
// numbers of the fit (snapshot.md §11.1), so the layout fits them itself: the median of each axis to the origin, and
// one scale for all axes (the map keeps its shape) that puts the FIT_SHARE quantile of the distances from the centre
// at FIT_RADIUS. The few points past that radius are pulled in smoothly towards SOFT_EDGE, so one far outlier cannot
// shrink the whole map into a dot and nothing ever leaves fitInside's 1.1 × R.
//
// Anchors: one per constellation that has points here, whatever the colour axis is (contracts.md §6.2): the nebula
// sits on the centroid of its stars (`center`), the name above it (`pos`, so the label does not cover the stars), and
// `glow` asks the scene for the nebula. Noise (NO_CONSTELLATION) gets no anchor: those are the faint grey field stars
// between the nebulae, coloured by the page (palette.js MUTED). A muted constellation keeps its anchor and its name;
// the scene draws its nebula faint (isMuted) and the page its stars grey.
import { NO_CONSTELLATION, fold, valueLabel } from '../contracts.js';
import { R, emptyLayout, fitInside } from './common.js';

/** The share of the points that the fit places inside FIT_RADIUS. */
export const FIT_SHARE = 0.98;
/** Where the FIT_SHARE quantile of the distances lands (world units). */
export const FIT_RADIUS = 0.85 * R;
/** The points beyond FIT_RADIUS approach this radius; a far outlier lands on it. */
export const SOFT_EDGE = 1.08 * R;
/** A nebula's radius is this many times the RMS distance of its stars from their centroid. */
const NEBULA_RMS = 1.4;
/** The label sits this many RMS distances above the centroid (world +y; the scene keeps +y up). */
const LABEL_LIFT = 0.8;

/** The median of `count` values read by `at(k)` (a copy is sorted; the input is left as it is). */
function median(count, at) {
  const v = new Float64Array(count);
  for (let k = 0; k < count; k += 1) v[k] = at(k);
  v.sort();
  const h = count >> 1;
  return count % 2 ? v[h] : (v[h - 1] + v[h]) / 2;
}

/** The q-quantile of `values` (sorted in place). */
function quantile(values, q) {
  values.sort();
  const at = Math.min(values.length - 1, Math.max(0, Math.round(q * (values.length - 1))));
  return values[at];
}

/** The UMAP column and its component count for `dims`, or null when the snapshot has none. */
function coordinates(opts) {
  const c = opts && opts.columns;
  if (opts.dims === 2) return c && c.umap2 ? { col: c.umap2, k: 2 } : null;
  return c && c.umap3 ? { col: c.umap3, k: 3 } : null;
}

/** @type {import('../contracts.js').Layout} */
export function meaning(points, opts) {
  const n = points.length;
  if (!n) return emptyLayout();
  const src = coordinates(opts);
  // Programming error (the Worker always passes the columns), for the console.
  if (!src) throw new Error('meaning: no UMAP columns');
  const { col, k: comps } = src;
  const raw = (p, axis) => (axis < comps ? col[p.i * comps + axis] : 0);

  // Centre: the median of each axis, so a cluster of outliers on one side does not pull the map off centre.
  const centre = [0, 1, 2].map((axis) => (axis < comps ? median(n, (k) => raw(points[k], axis)) : 0));
  const dist = new Float64Array(n);
  for (let k = 0; k < n; k += 1) {
    const p = points[k];
    dist[k] = Math.hypot(raw(p, 0) - centre[0], raw(p, 1) - centre[1], raw(p, 2) - centre[2]);
  }
  const reach = quantile(dist.slice(), FIT_SHARE);
  const scale = reach > 0 ? FIT_RADIUS / reach : 1;
  const band = SOFT_EDGE - FIT_RADIUS;

  const positions = new Float32Array(n * 3);
  for (let k = 0; k < n; k += 1) {
    const p = points[k];
    const r = dist[k] * scale;
    // Beyond FIT_RADIUS the distance is eased in (tanh), keeping the direction: an outlier stays on its side.
    const f = r > FIT_RADIUS ? (FIT_RADIUS + band * Math.tanh((r - FIT_RADIUS) / band)) / r : 1;
    for (let axis = 0; axis < 3; axis += 1) {
      positions[k * 3 + axis] = axis < comps ? (raw(p, axis) - centre[axis]) * scale * f : 0;
    }
  }

  return fitInside({ positions, anchors: nebulae(points, positions) });
}

/**
 * One anchor per constellation of `points`, in the fold's display order (largest first, muted last), whatever the
 * colour axis is: Meaning names its nebulae.
 */
function nebulae(points, positions) {
  const C = fold(points, 'constellation');
  const m = C.values.length;
  const sum = new Float64Array(m * 4); // x, y, z, Σ|p|²
  for (let k = 0; k < points.length; k += 1) {
    const j = C.indexOf(points[k]);
    const x = positions[k * 3];
    const y = positions[k * 3 + 1];
    const z = positions[k * 3 + 2];
    sum[j * 4] += x;
    sum[j * 4 + 1] += y;
    sum[j * 4 + 2] += z;
    sum[j * 4 + 3] += x * x + y * y + z * z;
  }
  const anchors = [];
  for (let j = 0; j < m; j += 1) {
    const key = C.values[j];
    const count = C.counts[j];
    if (key === NO_CONSTELLATION || !count) continue;
    const c = [sum[j * 4] / count, sum[j * 4 + 1] / count, sum[j * 4 + 2] / count];
    // RMS distance from the centroid: E|p|² − |c|², never below 0 through rounding.
    const rms = Math.sqrt(Math.max(0, sum[j * 4 + 3] / count - (c[0] * c[0] + c[1] * c[1] + c[2] * c[2])));
    anchors.push({
      key,
      label: valueLabel('constellation', key),
      pos: [c[0], c[1] + LABEL_LIFT * rms, c[2]],
      center: c,
      radius: NEBULA_RMS * rms,
      count,
      align: 'center',
      glow: true,
    });
  }
  return anchors;
}

export default meaning;

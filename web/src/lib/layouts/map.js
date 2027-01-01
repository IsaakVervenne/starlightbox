// Map: the photos with a location on an equirectangular world map, the others in a faint ring around it.
// A Layout as described in docs/specs/contracts.md §6.
//
// Longitude runs left to right and latitude bottom to top, both linear, so lon 0 / lat 0 is the centre and lon ±180
// the left and right edges. The map is twice as wide as high (360° × 180°) and its corners stay inside the ring, so
// every photo without GPS sits outside the map's box. *Map* is 2D only (contracts.md §5.7): with `dims: 3` the
// layout is the same flat map.
//
// Photos with a location sit at their exact projected coordinates (no giant sunflower disc). Crowded
// spots are grouped on screen by scene/mapClusters.js with a count badge, and opening a spot spreads its photos out
// temporarily with `spreadSpot()`.
//
// Points read their coordinates from `opts.columns.lat` / `.lon` by `p.i` (contracts.md §6.1); `positions` are written
// at the index in `points`, so a layout of a subset works as in the other forms. Like *Calendar*, the anchors are the
// colour axis's centroids with hideLabel: the legend names the values. The guides are the map's frame and the Natural
// Earth 1:110m coastline (scene/mapLines.js upgrades the rendering with borders and 1:50m / 1:10m Europe detail), and
// one label over the ring.
import { pointOrder } from '../contracts.js';
import { t } from '../i18n.js';
import { R, TAU, foldAxes, groupIndices, centroidAnchors, fitInside, pointRng } from './common.js';
import { coastline, LINE_LENGTHS } from './coastline.js';

/** Half the map's width: lon 180 lands at x = MAP_HALF_WIDTH. */
export const MAP_HALF_WIDTH = 0.82 * R;
/** Half the map's height: lat 90 lands at y = MAP_HALF_HEIGHT. */
export const MAP_HALF_HEIGHT = MAP_HALF_WIDTH / 2;
/**
 * The ring of photos without GPS, between these radii. Its inner edge clears the map's corners (≈ 0.917 R) and its
 * outer edge stays under fitInside's 1.1 R, so the map is never scaled and its edges stay where they are.
 */
export const RING_INNER = 0.95 * R;
export const RING_OUTER = 1.07 * R;

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));
/** Default spacing step when opening a crowded place (world units; ≈ 25 m at the equator). */
export const SPOT_SPREAD_STEP = 0.0001;

export const xOfLon = (lon) => (lon / 180) * MAP_HALF_WIDTH;
export const yOfLat = (lat) => (lat / 90) * MAP_HALF_HEIGHT;
export const lonOfX = (x) => (x / MAP_HALF_WIDTH) * 180;
export const latOfY = (y) => (y / MAP_HALF_HEIGHT) * 90;
/** True when (x, y) lies on the world map rectangle (and not in the outer "No location" ring). */
export const isOnMap = (x, y) => Math.abs(x) <= MAP_HALF_WIDTH + 1e-3 && Math.abs(y) <= MAP_HALF_HEIGHT + 1e-3;

/**
 * Spread `count` photos of one crowded place into a deterministic golden-angle sunflower around `(cx, cy)`.
 * Photo 0 stays on `(cx, cy)` and every photo gets a unique position so every photo in a spot of 5,000 can be reached.
 * @param {number} count
 * @param {number} cx  world x of the place
 * @param {number} cy  world y of the place
 * @param {number} [step]  spacing scale in world units (distance between neighbouring photos ≈ step * √π)
 * @returns {{ positions: Float32Array, radius: number }}
 */
export function spreadSpot(count, cx, cy, step = SPOT_SPREAD_STEP) {
  const n = Math.max(0, Math.floor(count));
  const s = Number.isFinite(step) && step > 0 ? step : SPOT_SPREAD_STEP;
  const positions = new Float32Array(n * 3);
  let radius = 0;
  for (let k = 0; k < n; k += 1) {
    const r = s * Math.sqrt(k);
    const a = k * GOLDEN_ANGLE;
    positions[k * 3] = cx + r * Math.cos(a);
    positions[k * 3 + 1] = cy + r * Math.sin(a);
    if (r > radius) radius = r;
  }
  return { positions, radius };
}

/** The coordinates of point p, or null without a usable location (NaN, missing columns, out of range). */
function lonLatOf(p, columns) {
  if (!columns || !columns.lat || !columns.lon) return null;
  const lat = columns.lat[p.i];
  const lon = columns.lon[p.i];
  if (!Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) return null;
  return [lon, lat];
}

let coastSegments = null;

/** The coastline as line segments in world units (x, y, z per end), built once. */
function coastlineSegments() {
  if (coastSegments) return coastSegments;
  const ll = coastline();
  let nSeg = 0;
  for (const len of LINE_LENGTHS) nSeg += Math.max(0, len - 1);
  coastSegments = new Float32Array(nSeg * 6);
  let v = 0;
  let o = 0;
  for (const len of LINE_LENGTHS) {
    for (let k = 1; k < len; k += 1) {
      const a = (v + k - 1) * 2;
      const b = (v + k) * 2;
      coastSegments.set([xOfLon(ll[a]), yOfLat(ll[a + 1]), 0, xOfLon(ll[b]), yOfLat(ll[b + 1]), 0], o);
      o += 6;
    }
    v += len;
  }
  return coastSegments;
}

/** The map's frame: four segments around lon ±180, lat ±90. */
function frameSegments() {
  const w = MAP_HALF_WIDTH;
  const h = MAP_HALF_HEIGHT;
  const c = [
    [-w, h],
    [w, h],
    [w, -h],
    [-w, -h],
  ];
  const out = [];
  for (let k = 0; k < 4; k += 1) {
    const a = c[k];
    const b = c[(k + 1) % 4];
    out.push(a[0], a[1], 0, b[0], b[1], 0);
  }
  return out;
}

/**
 * Fresh guide lines on every call: the Worker transfers `guides.lines` to the main thread (contracts.md §7), which
 * detaches the buffer, so the cached coastline is copied, never handed out.
 */
function mapGuides(withRingLabel) {
  const coast = coastlineSegments();
  const frame = frameSegments();
  const lines = new Float32Array(frame.length + coast.length);
  lines.set(frame, 0);
  lines.set(coast, frame.length);
  const labels = withRingLabel ? [{ text: t('value.gps.no'), pos: [0, RING_OUTER + 0.015 * R, 0] }] : [];
  return { lines, labels };
}

/** @type {import('../contracts.js').Layout} */
export function map(points, opts) {
  const n = points.length;
  const positions = new Float32Array(n * 3);
  if (!n) return { positions, anchors: [], guides: mapGuides(false) };
  const { P } = foldAxes(points, opts);
  const seed = opts.seed ?? 1;
  const cmp = pointOrder(opts.orderBy, seed);
  // Colour first, then orderBy: a spot's sunflower and the ring read as arcs of one colour.
  const byColour = (a, b) => P.indexOf(points[a]) - P.indexOf(points[b]) || cmp(points[a], points[b]);

  const ring = [];
  for (let k = 0; k < n; k += 1) {
    const ll = lonLatOf(points[k], opts.columns);
    if (!ll) {
      ring.push(k);
      continue;
    }
    positions[k * 3] = xOfLon(ll[0]);
    positions[k * 3 + 1] = yOfLat(ll[1]);
  }

  // The ring: evenly round the circle clockwise from the top, each photo at its own seeded radius in the band.
  ring.sort(byColour);
  const m = ring.length;
  ring.forEach((k, s) => {
    const rng = pointRng(points[k], seed, 7);
    const a = Math.PI / 2 - (TAU * (s + 0.5 + 0.4 * rng.sym())) / m;
    const r = RING_INNER + (RING_OUTER - RING_INNER) * rng.next();
    positions[k * 3] = r * Math.cos(a);
    positions[k * 3 + 1] = r * Math.sin(a);
  });

  const anchors = centroidAnchors(P, groupIndices(points, P, opts.orderBy, seed), positions).map((a) => ({
    ...a,
    hideLabel: true,
  }));
  return fitInside({ positions, anchors, guides: mapGuides(m > 0) });
}

export default map;

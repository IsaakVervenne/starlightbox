// The street-level map of *Map* (ADR 0008): from one decoded vector tile to buffers three.js can draw, in
// *Map*'s own equirectangular world units (layouts/map.js). Pure functions, so the Worker runs them and the tests
// check them without WebGL.
//
// Every vertex goes tile units → Web Mercator → longitude / latitude → xOfLon / yOfLat, the same functions that place
// the photos, so a photo and the map under it can only differ by the photo's Float32 rounding (< 2 m). Positions are
// stored relative to the tile's centre (`origin`, a float64 pair): the mesh sits at the origin and the GPU only works
// with small numbers, which keeps street level free of Float32 wobble.
import { Earcut } from 'three/src/extras/Earcut.js';
import { MAP_HALF_WIDTH, xOfLon, yOfLat } from '../layouts/map.js';
import { classifyRings } from './mvt.js';

/** The layers the map reads; the others (pois, boundaries, landcover) are skipped unread. */
export const MAP_LAYERS = new Set(['earth', 'landuse', 'water', 'buildings', 'roads', 'places']);

export const lonOfTileX = (x, z) => (x / 2 ** z) * 360 - 180;
export const latOfTileY = (y, z) => (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / 2 ** z))) * 180) / Math.PI;
/** Fractional tile coordinates of a place: Math.floor() of them is the tile that holds it. */
export const tileXOfLon = (lon, z) => ((lon + 180) / 360) * 2 ** z;
export function tileYOfLat(lat, z) {
  const c = Math.max(-85.0511, Math.min(85.0511, lat));
  const r = (c * Math.PI) / 180;
  return ((1 - Math.asinh(Math.tan(r)) / Math.PI) / 2) * 2 ** z;
}

/** A tile's box in degrees and in world units, and its centre: the origin its vertices are relative to. */
export function tileBox(z, x, y) {
  const west = lonOfTileX(x, z);
  const east = lonOfTileX(x + 1, z);
  const north = latOfTileY(y, z);
  const south = latOfTileY(y + 1, z);
  const x0 = xOfLon(west);
  const x1 = xOfLon(east);
  const y0 = yOfLat(south);
  const y1 = yOfLat(north);
  return { west, east, north, south, x0, x1, y0, y1, origin: [(x0 + x1) / 2, (y0 + y1) / 2] };
}

/** World coordinates (float64) of a point in tile units. */
export function tilePointToWorld(z, x, y, px, py, extent = 4096) {
  return [xOfLon(lonOfTileX(x + px / extent, z)), yOfLat(latOfTileY(y + py / extent, z))];
}

// ---- The look: a dark, muted map under the stars, never brighter than the photos -----------------

/** sRGB colours, 0–255. The shader turns them linear, so "Glow" and the plain path show the same colour. */
const C = (hex) => [(hex >> 16) & 255, (hex >> 8) & 255, hex & 255];
export const MAP_COLORS = {
  earth: C(0x0e1119),
  green: C(0x0f1813),
  industrial: C(0x131320),
  civic: C(0x15131c),
  paved: C(0x161a24),
  water: C(0x08142a),
  building: C(0x1b1f2c),
  highway: C(0x3d4462),
  major: C(0x323850),
  minor: C(0x272c3e),
  service: C(0x212536),
  path: C(0x1d2130),
  rail: C(0x282b39),
  river: C(0x0b1a36),
};

const LANDUSE = {
  park: 'green', grass: 'green', forest: 'green', wood: 'green', nature_reserve: 'green', meadow: 'green',
  garden: 'green', cemetery: 'green', golf_course: 'green', pitch: 'green', playground: 'green', scrub: 'green',
  allotments: 'green', village_green: 'green', recreation_ground: 'green', national_park: 'green',
  industrial: 'industrial', commercial: 'industrial', retail: 'industrial', railway: 'industrial',
  military: 'industrial', quarry: 'industrial', landfill: 'industrial',
  hospital: 'civic', school: 'civic', university: 'civic', college: 'civic', kindergarten: 'civic',
  pedestrian: 'paved', platform: 'paved', parking: 'paved',
};

/**
 * Line styles: [colour, width in metres, least width in px, draw rank]. A road is as wide as it is in metres when
 * that is more than its least width, so it grows with the zoom like on a paper map and never vanishes.
 */
export const LINE_STYLES = {
  path: ['path', 1.6, 0.6, 1],
  other: ['service', 4, 0.7, 2],
  rail: ['rail', 2, 0.8, 3],
  minor_road: ['minor', 6, 0.9, 4],
  major_road: ['major', 9, 1.2, 5],
  highway: ['highway', 14, 1.6, 6],
  river: ['river', 12, 1, 0],
  canal: ['river', 9, 0.9, 0],
  stream: ['river', 2.5, 0.6, 0],
};

/** Fill order: what is drawn later covers what came before, inside one tile. */
const FILL_ORDER = ['earth', 'landuse', 'water', 'buildings'];

/** Places that get a label, and how much each kind counts when labels collide (lower first). */
const PLACE_RANK = { country: 0, region: 1, locality: 2, macrohood: 3, neighbourhood: 4 };

/** The fill colour of a polygon feature, or null for one that is not drawn. */
function fillColor(layer, props) {
  if (layer === 'earth') return MAP_COLORS.earth;
  if (layer === 'water') return MAP_COLORS.water;
  if (layer === 'buildings') return MAP_COLORS.building;
  if (layer === 'landuse') {
    const name = LANDUSE[props.kind];
    return name ? MAP_COLORS[name] : null;
  }
  return null;
}

/** The line style of a line feature, or null. */
function lineStyle(layer, props) {
  if (layer === 'roads') return LINE_STYLES[props.kind] ?? null;
  if (layer === 'water') return LINE_STYLES[props.kind] ?? null;
  return null;
}

/**
 * A ring clipped to the square [0, size] (Sutherland–Hodgman; the square is convex, so one pass per edge is exact).
 * In: flat [x0, y0, …] without the closing point; out: the same, possibly empty. Clipping in the Worker, and not in the
 * shader, keeps the fragment shader free of `discard`: under a software renderer that alone cost a fifth of a frame.
 */
export function clipRing(ring, size) {
  let pts = ring;
  const edges = [
    (x) => x >= 0,
    (x) => x <= size,
  ];
  for (let axis = 0; axis < 2; axis += 1) {
    for (const inside of edges) {
      const bound = inside(-1) ? size : 0;
      const out = [];
      const n = pts.length / 2;
      for (let k = 0; k < n; k += 1) {
        const ax = pts[k * 2];
        const ay = pts[k * 2 + 1];
        const j = (k + n - 1) % n;
        const bx = pts[j * 2];
        const by = pts[j * 2 + 1];
        const a = axis === 0 ? ax : ay;
        const b = axis === 0 ? bx : by;
        const aIn = inside(a);
        const bIn = inside(b);
        if (aIn !== bIn) {
          const t = (bound - b) / (a - b);
          out.push(bx + (ax - bx) * t, by + (ay - by) * t);
        }
        if (aIn) out.push(ax, ay);
      }
      pts = out;
      if (pts.length < 6) return [];
    }
  }
  return pts;
}

/** A segment clipped to the square [0, size] (Liang–Barsky), or null when it lies outside. */
export function clipSegment(x0, y0, x1, y1, size) {
  let t0 = 0;
  let t1 = 1;
  const dx = x1 - x0;
  const dy = y1 - y0;
  for (const [p, q] of [
    [-dx, x0],
    [dx, size - x0],
    [-dy, y0],
    [dy, size - y0],
  ]) {
    if (p === 0) {
      if (q < 0) return null;
    } else {
      const r = q / p;
      if (p < 0) t0 = Math.max(t0, r);
      else t1 = Math.min(t1, r);
      if (t0 > t1) return null;
    }
  }
  return [x0 + dx * t0, y0 + dy * t0, x0 + dx * t1, y0 + dy * t1];
}

class Growable {
  constructor(Type, size = 1024) {
    this.Type = Type;
    this.a = new Type(size);
    this.n = 0;
  }

  reserve(k) {
    if (this.n + k <= this.a.length) return;
    let size = this.a.length * 2;
    while (size < this.n + k) size *= 2;
    const b = new this.Type(size);
    b.set(this.a.subarray(0, this.n));
    this.a = b;
  }

  push(...v) {
    this.reserve(v.length);
    for (const x of v) this.a[this.n++] = x;
  }

  done() {
    return this.a.slice(0, this.n);
  }
}

/**
 * Buffers for one tile.
 * @param {Array<{name: string, extent: number, features: Array}>} layers  decodeTile()'s answer
 * @returns {{ origin: number[], clip: number[], fill: {positions: Float32Array, colors: Uint8Array, indices:
 * Uint32Array},
 *   lines: {positions: Float32Array, offsets: Float32Array, styles: Float32Array, colors: Uint8Array, indices: Uint32Array},
 *   labels: Array<{text: string, x: number, y: number, rank: number}> }}
 */
export function buildTileGeometry(layers, z, x, y) {
  const box = tileBox(z, x, y);
  const [ox, oy] = box.origin;
  const n = 2 ** z;
  const byName = new Map(layers.map((l) => [l.name, l]));

  // A vertex in tile units → relative world units. Latitude per row is the costly part, so rows are cached.
  const project = (extent) => {
    const latCache = new Map();
    const kx = (360 / n / extent) * (MAP_HALF_WIDTH / 180);
    const bx = xOfLon(lonOfTileX(x, z)) - ox;
    return (px, py) => {
      let wy = latCache.get(py);
      if (wy === undefined) {
        wy = yOfLat(latOfTileY(y + py / extent, z)) - oy;
        latCache.set(py, wy);
      }
      return [bx + px * kx, wy];
    };
  };

  // ---- fills ----
  const fp = new Growable(Float32Array);
  const fc = new Growable(Uint8Array);
  const fi = new Growable(Uint32Array);
  for (const name of FILL_ORDER) {
    const layer = byName.get(name);
    if (!layer) continue;
    const toWorld = project(layer.extent);
    const features = layer.features.filter((f) => f.type === 3);
    // Landuse: big areas first, so a park inside a residential block stays on top.
    if (name === 'landuse') features.sort((a, b) => (a.props.sort_rank ?? 0) - (b.props.sort_rank ?? 0));
    for (const f of features) {
      const color = fillColor(name, f.props);
      if (!color) continue;
      for (const polygon of classifyRings(f.geometry)) {
        const flat = [];
        const holes = [];
        for (const ring of polygon) {
          // The ring's closing point is its first again; earcut wants each point once.
          const clipped = clipRing(ring.slice(0, -2), layer.extent);
          if (!clipped.length) {
            if (!flat.length) break; // the exterior ring is outside the tile: so is the polygon
            continue;
          }
          if (flat.length) holes.push(flat.length / 2);
          for (const v of clipped) flat.push(v);
        }
        if (!flat.length) continue;
        const tris = Earcut.triangulate(flat, holes, 2);
        if (!tris.length) continue;
        const base = fp.n / 2;
        fp.reserve(flat.length);
        fc.reserve((flat.length / 2) * 3);
        for (let k = 0; k < flat.length; k += 2) {
          const [wx, wy] = toWorld(flat[k], flat[k + 1]);
          fp.a[fp.n++] = wx;
          fp.a[fp.n++] = wy;
          fc.a[fc.n++] = color[0];
          fc.a[fc.n++] = color[1];
          fc.a[fc.n++] = color[2];
        }
        fi.reserve(tris.length);
        for (const t of tris) fi.a[fi.n++] = base + t;
      }
    }
  }

  // ---- lines: one quad per segment, widened in the shader ----
  const segs = [];
  for (const name of ['water', 'roads']) {
    const layer = byName.get(name);
    if (!layer) continue;
    const toWorld = project(layer.extent);
    for (const f of layer.features) {
      if (f.type !== 2) continue;
      const style = lineStyle(name, f.props);
      if (!style) continue;
      segs.push({ f, style, toWorld, layer, tunnel: Boolean(f.props.is_tunnel) });
    }
  }
  segs.sort((a, b) => a.style[3] - b.style[3]);
  const lp = new Growable(Float32Array);
  const lo = new Growable(Float32Array);
  const ls = new Growable(Float32Array);
  const lc = new Growable(Uint8Array);
  const li = new Growable(Uint32Array);
  for (const { f, style, toWorld, layer, tunnel } of segs) {
    const [colorName, metres, minPx] = style;
    const base = MAP_COLORS[colorName];
    // A tunnel is drawn fainter: it runs under what is drawn around it.
    const color = tunnel ? base.map((c) => Math.round(c * 0.7)) : base;
    for (const line of f.geometry) {
      for (let k = 2; k + 1 < line.length; k += 2) {
        const seg = clipSegment(line[k - 2], line[k - 1], line[k], line[k + 1], layer.extent);
        if (!seg) continue;
        const prev = toWorld(seg[0], seg[1]);
        const p = toWorld(seg[2], seg[3]);
        {
          const dx = p[0] - prev[0];
          const dy = p[1] - prev[1];
          const len = Math.hypot(dx, dy);
          if (len > 0) {
            const ux = dx / len;
            const uy = dy / len;
            const v = lp.n / 2;
            // Four corners: (end, side). Each moves out by half the width across, and past its end by half the
            // width along (a square cap), so the joins of a bending road have no notches.
            for (const [q, along] of [
              [prev, -1],
              [p, 1],
            ]) {
              for (const side of [-1, 1]) {
                lp.push(q[0], q[1]);
                lo.push(-uy * side + ux * along, ux * side + uy * along);
                ls.push(metres, minPx);
                lc.push(color[0], color[1], color[2]);
              }
            }
            li.push(v, v + 1, v + 2, v + 1, v + 3, v + 2);
          }
        }
      }
    }
  }

  // ---- labels ----
  const labels = [];
  const places = byName.get('places');
  if (places) {
    for (const f of places.features) {
      const rank = PLACE_RANK[f.props.kind];
      const text = typeof f.props.name === 'string' ? f.props.name.trim() : '';
      if (rank === undefined || !text || f.type !== 1 || !f.geometry.length) continue;
      const [px, py] = f.geometry[0];
      // Only labels inside the tile itself: its buffer repeats the neighbours' places.
      if (px < 0 || py < 0 || px >= places.extent || py >= places.extent) continue;
      const [wx, wy] = tilePointToWorld(z, x, y, px, py, places.extent);
      const minZoom = Number.isFinite(f.props.min_zoom) ? f.props.min_zoom : 99;
      const pop = Number.isFinite(f.props.population_rank) ? f.props.population_rank : 0;
      labels.push({ text: text.slice(0, 48), x: wx, y: wy, rank: rank * 100 + minZoom * 4 - pop * 0.1 });
    }
  }

  return {
    origin: [ox, oy],
    clip: [box.x0 - ox, box.y0 - oy, box.x1 - ox, box.y1 - oy],
    fill: { positions: fp.done(), colors: fc.done(), indices: fi.done() },
    lines: { positions: lp.done(), offsets: lo.done(), styles: ls.done(), colors: lc.done(), indices: li.done() },
    labels,
  };
}

/** The buffers of a tile result that a postMessage can hand over without copying. */
export function transferables(geo) {
  return [geo.fill.positions, geo.fill.colors, geo.fill.indices, ...Object.values(geo.lines)].map((a) => a.buffer);
}

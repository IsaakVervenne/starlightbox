// A small Mapbox Vector Tile reader (spec 2.1, https://github.com/mapbox/vector-tile-spec) for the street-level map of
// *Map* (ADR 0008). Written here instead of adding @mapbox/vector-tile and pbf: the map needs only the
// geometry and a few tags of six layers, and the whole reader is smaller than the two packages' glue.
//
// decodeTile(bytes, wanted) → [{ name, extent, features: [{ type, props, geometry }] }]
//   type      1 point, 2 line, 3 polygon
//   props     the feature's tags as an object (strings, numbers, booleans)
//   geometry  an array of parts, each a flat [x0, y0, x1, y1, …] in tile units (0 … extent, y down). Points: one part
//             per point; lines: one part per line; polygons: one part per ring, exterior rings first in each polygon,
//             their order as in the tile (classifyRings() groups them).

const WIRE_VARINT = 0;
const WIRE_64 = 1;
const WIRE_BYTES = 2;
const WIRE_32 = 5;

const textDecoder = new TextDecoder();

class Reader {
  constructor(bytes, start = 0, end = bytes.length) {
    this.buf = bytes;
    this.pos = start;
    this.end = end;
    this.view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  }

  varint() {
    let result = 0;
    let shift = 0;
    let byte;
    do {
      if (this.pos >= this.end) throw new Error('mvt: cut off');
      byte = this.buf[this.pos++];
      // Multiplication, not <<: a shift wraps at 32 bits, and int64 values (population, ids) use more.
      result += (byte & 0x7f) * 2 ** shift;
      shift += 7;
    } while (byte & 0x80 && shift < 70);
    return result;
  }

  zigzag() {
    const v = this.varint();
    return v % 2 === 1 ? -(v + 1) / 2 : v / 2;
  }

  /** The bounds of a length-delimited field. */
  sub() {
    const len = this.varint();
    const start = this.pos;
    this.pos += len;
    if (this.pos > this.end) throw new Error('mvt: cut off');
    return [start, this.pos];
  }

  string() {
    const [a, b] = this.sub();
    return textDecoder.decode(this.buf.subarray(a, b));
  }

  skip(wire) {
    if (wire === WIRE_VARINT) this.varint();
    else if (wire === WIRE_64) this.pos += 8;
    else if (wire === WIRE_BYTES) this.sub();
    else if (wire === WIRE_32) this.pos += 4;
    else throw new Error('mvt: unknown wire type');
    if (this.pos > this.end) throw new Error('mvt: cut off');
  }

  /** Packed uint32s of a length-delimited field, appended to `out`. */
  packed(out) {
    const [a, b] = this.sub();
    const saved = this.end;
    this.pos = a;
    this.end = b;
    while (this.pos < b) out.push(this.varint());
    this.pos = b;
    this.end = saved;
    return out;
  }
}

function readValue(r, end) {
  let value = null;
  while (r.pos < end) {
    const key = r.varint();
    const field = Math.floor(key / 8);
    const wire = key & 7;
    if (field === 1) value = r.string();
    else if (field === 2) {
      value = r.view.getFloat32(r.pos, true);
      r.pos += 4;
    } else if (field === 3) {
      value = r.view.getFloat64(r.pos, true);
      r.pos += 8;
    } else if (field === 4 || field === 5) value = r.varint();
    else if (field === 6) value = r.zigzag();
    else if (field === 7) value = r.varint() !== 0;
    else r.skip(wire);
  }
  return value;
}

/** Geometry commands (spec 4.3) to parts in tile units. */
export function decodeGeometry(cmds, type) {
  const parts = [];
  let part = null;
  let x = 0;
  let y = 0;
  let i = 0;
  while (i < cmds.length) {
    const ci = cmds[i++];
    const id = ci & 7;
    const count = ci >>> 3;
    if (id === 1 || id === 2) {
      for (let k = 0; k < count; k += 1) {
        if (i + 1 >= cmds.length) break;
        const dx = cmds[i++];
        const dy = cmds[i++];
        x += (dx >>> 1) ^ -(dx & 1);
        y += (dy >>> 1) ^ -(dy & 1);
        if (id === 1 || type === 1) {
          part = [x, y];
          parts.push(part);
        } else if (part) part.push(x, y);
      }
    } else if (id === 7) {
      // ClosePath: the ring's first point again, so every ring is closed in the output.
      if (part && part.length >= 2) part.push(part[0], part[1]);
    } else break;
  }
  return parts;
}

function readFeature(r, end, keys, values, type0) {
  const f = { type: type0, props: {}, geometry: null };
  let tags = null;
  let cmds = null;
  while (r.pos < end) {
    const key = r.varint();
    const field = Math.floor(key / 8);
    const wire = key & 7;
    if (field === 2 && wire === WIRE_BYTES) tags = r.packed([]);
    else if (field === 3) f.type = r.varint();
    else if (field === 4 && wire === WIRE_BYTES) cmds = r.packed([]);
    else r.skip(wire);
  }
  if (tags) {
    for (let k = 0; k + 1 < tags.length; k += 2) {
      const name = keys[tags[k]];
      if (name !== undefined && tags[k + 1] < values.length) f.props[name] = values[tags[k + 1]];
    }
  }
  f.geometry = cmds ? decodeGeometry(cmds, f.type) : [];
  return f;
}

function readLayer(r, end, wanted) {
  const layer = { name: '', extent: 4096, features: [] };
  const keys = [];
  const values = [];
  const featureSpans = [];
  // Keys and values can come after the features in a layer, so the features are read last.
  while (r.pos < end) {
    const key = r.varint();
    const field = Math.floor(key / 8);
    const wire = key & 7;
    if (field === 1) layer.name = r.string();
    else if (field === 2 && wire === WIRE_BYTES) featureSpans.push(r.sub());
    else if (field === 3) keys.push(r.string());
    else if (field === 4 && wire === WIRE_BYTES) {
      const [a, b] = r.sub();
      const v = new Reader(r.buf, a, b);
      values.push(readValue(v, b));
    } else if (field === 5) layer.extent = r.varint();
    else r.skip(wire);
  }
  if (wanted && !wanted.has(layer.name)) return null;
  for (const [a, b] of featureSpans) {
    const fr = new Reader(r.buf, a, b);
    layer.features.push(readFeature(fr, b, keys, values, 0));
  }
  return layer;
}

/**
 * The layers of one tile.
 * @param {Uint8Array} bytes  the tile, not compressed
 * @param {Set<string>} [wanted]  only these layers (the others are skipped without reading their features)
 */
export function decodeTile(bytes, wanted = null) {
  const r = new Reader(bytes);
  const layers = [];
  while (r.pos < r.end) {
    const key = r.varint();
    const field = Math.floor(key / 8);
    const wire = key & 7;
    if (field === 3 && wire === WIRE_BYTES) {
      const [a, b] = r.sub();
      const layer = readLayer(new Reader(bytes, a, b), b, wanted);
      if (layer) layers.push(layer);
    } else r.skip(wire);
  }
  return layers;
}

/** Twice the signed area of a ring in tile units (y down): > 0 for an exterior ring (the spec's rules for geometry). */
export function ringArea(ring) {
  let sum = 0;
  for (let k = 0; k + 3 < ring.length; k += 2) sum += ring[k] * ring[k + 3] - ring[k + 2] * ring[k + 1];
  return sum;
}

/** Polygon rings grouped into polygons: [[exterior, ...holes], …]. Rings of zero area are dropped. */
export function classifyRings(rings) {
  const polygons = [];
  let current = null;
  for (const ring of rings) {
    const area = ringArea(ring);
    if (area === 0) continue;
    if (area > 0) {
      current = [ring];
      polygons.push(current);
    } else if (current) current.push(ring);
  }
  return polygons;
}

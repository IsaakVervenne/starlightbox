// A tiny Mapbox Vector Tile writer, for the tests of the street-level map only: synthetic tiles at real public
// coordinates, so no test needs a real tile file. Not imported by the app.
//
// encodeTile([{ name, extent?, features: [{ type, props?, geometry }] }]) → Uint8Array
//   geometry: points [[x, y], …]; lines [[x0, y0, x1, y1, …], …]; polygons: rings [[x0, y0, …], …] without the
//   closing point, exterior rings clockwise on screen (y down), holes the other way.

class Writer {
  constructor() {
    this.bytes = [];
  }

  varint(v) {
    let n = v;
    while (n >= 0x80) {
      this.bytes.push((n % 0x80) | 0x80);
      n = Math.floor(n / 0x80);
    }
    this.bytes.push(n);
  }

  tag(field, wire) {
    this.varint(field * 8 + wire);
  }

  message(field, inner) {
    this.tag(field, 2);
    this.varint(inner.length);
    for (const b of inner) this.bytes.push(b);
  }

  string(field, s) {
    this.message(field, [...new TextEncoder().encode(s)]);
  }

  packed(field, values) {
    const w = new Writer();
    for (const v of values) w.varint(v);
    this.message(field, w.bytes);
  }
}

const zig = (n) => (n < 0 ? -2 * n - 1 : 2 * n);

function geometry(type, parts) {
  const out = [];
  let x = 0;
  let y = 0;
  const move = (px, py) => {
    out.push(zig(px - x), zig(py - y));
    x = px;
    y = py;
  };
  if (type === 1) {
    out.push(1 | (parts.length << 3));
    for (const [px, py] of parts) move(px, py);
    return out;
  }
  for (const part of parts) {
    out.push(1 | (1 << 3));
    move(part[0], part[1]);
    const n = part.length / 2 - 1;
    out.push(2 | (n << 3));
    for (let k = 2; k < part.length; k += 2) move(part[k], part[k + 1]);
    if (type === 3) out.push(7 | (1 << 3));
  }
  return out;
}

function value(v) {
  const w = new Writer();
  if (typeof v === 'string') w.string(1, v);
  else if (typeof v === 'boolean') {
    w.tag(7, 0);
    w.varint(v ? 1 : 0);
  } else if (Number.isInteger(v) && v >= 0) {
    w.tag(5, 0);
    w.varint(v);
  } else if (Number.isInteger(v)) {
    w.tag(6, 0);
    w.varint(zig(v));
  } else {
    w.tag(3, 1);
    const b = new Uint8Array(8);
    new DataView(b.buffer).setFloat64(0, v, true);
    w.bytes.push(...b);
  }
  return w.bytes;
}

export function encodeTile(layers) {
  const tile = new Writer();
  for (const layer of layers) {
    const w = new Writer();
    w.tag(15, 0);
    w.varint(2);
    w.string(1, layer.name);
    const keys = [];
    const values = [];
    const index = (list, v) => {
      const k = list.findIndex((x) => x === v);
      if (k >= 0) return k;
      list.push(v);
      return list.length - 1;
    };
    for (const f of layer.features) {
      const fw = new Writer();
      const tags = [];
      for (const [k, v] of Object.entries(f.props ?? {})) tags.push(index(keys, k), index(values, v));
      if (tags.length) fw.packed(2, tags);
      fw.tag(3, 0);
      fw.varint(f.type);
      fw.packed(4, geometry(f.type, f.geometry));
      w.message(2, fw.bytes);
    }
    for (const k of keys) w.string(3, k);
    for (const v of values) w.message(4, value(v));
    w.tag(5, 0);
    w.varint(layer.extent ?? 4096);
    tile.message(3, w.bytes);
  }
  return new Uint8Array(tile.bytes);
}

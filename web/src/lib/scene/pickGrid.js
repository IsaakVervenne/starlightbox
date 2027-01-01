// Spatial indexes for the scene. Looping over every point for picking, label spots and
// nebula counts get slow per pick() and per layout change on tens of thousands of points. Pure: no three.js, no DOM.
//
// - PointGrid: a uniform grid over a layout's target positions, stored as one sorted index array (CSR). It answers
//   "which cells can hold a point within r of this ray" (pick), "how near is the nearest point" and "is a shown point
//   within r" (label spots). Every query is exact: it only narrows down the points the caller then tests itself.
// - SphereGrid: a grid over the nebula spheres, so a point finds the first sphere it is in without trying all of them.

const EPS = 1e-9;

/**
 * A uniform grid over the points of `pos` (n × 3). Points with a non-finite coordinate are left out (they can never
 * be picked or be nearest: every comparison with NaN is false).
 */
export class PointGrid {
  /**
   * @param {Float32Array|Float64Array} pos  n × 3
   * @param {{ perCell?: number, maxCells?: number }} [opts]  the average number of points per cell the size aims
   *   for (over the whole box: dense clusters hold more), and the most cells
   */
  constructor(pos, { perCell = 4, maxCells = 1 << 18 } = {}) {
    const n = Math.floor(pos.length / 3);
    this.n = n;
    const lo = [Infinity, Infinity, Infinity];
    const hi = [-Infinity, -Infinity, -Infinity];
    let maxNorm2 = 0;
    let count = 0;
    for (let i = 0; i < n; i += 1) {
      const x = pos[i * 3];
      const y = pos[i * 3 + 1];
      const z = pos[i * 3 + 2];
      if (!(Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z))) continue;
      count += 1;
      if (x < lo[0]) lo[0] = x;
      if (x > hi[0]) hi[0] = x;
      if (y < lo[1]) lo[1] = y;
      if (y > hi[1]) hi[1] = y;
      if (z < lo[2]) lo[2] = z;
      if (z > hi[2]) hi[2] = z;
      const r2 = x * x + y * y + z * z;
      if (r2 > maxNorm2) maxNorm2 = r2;
    }
    this.count = count;
    if (!count) {
      lo.fill(0);
      hi.fill(0);
    }
    this.lo = lo;
    this.hi = hi;
    /** The largest distance of a point from the origin (the breathing scales positions about the origin). */
    this.maxNorm = Math.sqrt(maxNorm2);
    const ext = [hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]];
    const big = Math.max(ext[0], ext[1], ext[2]);
    // The cell side: the box (only its non-flat axes: a 2D layout has z = 0) cut into about count / perCell cells.
    const target = Math.max(1, Math.min(maxCells, count / perCell));
    let vol = 1;
    let axes = 0;
    for (const e of ext) {
      if (e > big * 1e-6 && e > 0) {
        vol *= e;
        axes += 1;
      }
    }
    let cell = axes ? Math.pow(vol / target, 1 / axes) : 1;
    if (!(cell > 0)) cell = 1;
    const dimsFor = (s) => ext.map((e) => Math.floor(e / s) + 1);
    let dims = dimsFor(cell);
    while (dims[0] * dims[1] * dims[2] > maxCells) {
      cell *= 1.26;
      dims = dimsFor(cell);
    }
    this.cell = cell;
    this.dims = dims;
    const [X, Y, Z] = dims;
    const cells = X * Y * Z;
    // Counting sort into cells: start[c]..start[c + 1] in `items` are the points of cell c.
    const cellOf = new Int32Array(n).fill(-1);
    const start = new Uint32Array(cells + 1);
    for (let i = 0; i < n; i += 1) {
      const x = pos[i * 3];
      const y = pos[i * 3 + 1];
      const z = pos[i * 3 + 2];
      if (!(Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z))) continue;
      const c = this.index(x, y, z);
      cellOf[i] = c;
      start[c + 1] += 1;
    }
    for (let c = 0; c < cells; c += 1) start[c + 1] += start[c];
    const fill = start.slice(0, cells);
    const items = new Uint32Array(count);
    for (let i = 0; i < n; i += 1) {
      const c = cellOf[i];
      if (c >= 0) {
        items[fill[c]] = i;
        fill[c] += 1;
      }
    }
    this.start = start;
    this.items = items;
    this.pos = pos;
  }

  /** The cell coordinate along `axis` of world coordinate v, clamped to the grid. */
  coord(v, axis) {
    const k = Math.floor((v - this.lo[axis]) / this.cell);
    return k < 0 ? 0 : k >= this.dims[axis] ? this.dims[axis] - 1 : k;
  }

  /** The cell index of a world point (clamped to the grid). */
  index(x, y, z) {
    const [X, Y] = this.dims;
    return this.coord(x, 0) + X * (this.coord(y, 1) + Y * this.coord(z, 2));
  }

  /**
   * Calls fn(start, end) for every non-empty cell that can hold a point within `r` of the half-line o + t·u (t ≥ 0,
   * u a unit vector); the cell's points are items[start..end). A superset: the caller tests each point. Cost: one slab
   * of cells per grid layer along the ray's main axis, each only as wide as the ray's reach.
   */
  forEachCellNearRay(ox, oy, oz, ux, uy, uz, r, fn) {
    if (!this.count) return;
    const o = [ox, oy, oz];
    const u = [ux, uy, uz];
    let a = 0;
    if (Math.abs(u[1]) > Math.abs(u[a])) a = 1;
    if (Math.abs(u[2]) > Math.abs(u[a])) a = 2;
    if (Math.abs(u[a]) < EPS) return;
    const b = (a + 1) % 3;
    const c = (a + 2) % 3;
    const { lo, cell, dims, start } = this;
    const stride = [1, dims[0], dims[0] * dims[1]];
    const rr = r + cell * 1e-6 + EPS;
    for (let k = 0; k < dims[a]; k += 1) {
      // The ray's stretch whose a-coordinate is within rr of this slab of cells.
      let t0 = (lo[a] + k * cell - rr - o[a]) / u[a];
      let t1 = (lo[a] + (k + 1) * cell + rr - o[a]) / u[a];
      if (t0 > t1) [t0, t1] = [t1, t0];
      if (t1 < 0) continue;
      if (t0 < 0) t0 = 0;
      const b0 = o[b] + t0 * u[b];
      const b1 = o[b] + t1 * u[b];
      const ib0 = Math.max(0, Math.floor((Math.min(b0, b1) - rr - lo[b]) / cell));
      const ib1 = Math.min(dims[b] - 1, Math.floor((Math.max(b0, b1) + rr - lo[b]) / cell));
      if (ib0 > ib1) continue;
      const c0 = o[c] + t0 * u[c];
      const c1 = o[c] + t1 * u[c];
      const ic0 = Math.max(0, Math.floor((Math.min(c0, c1) - rr - lo[c]) / cell));
      const ic1 = Math.min(dims[c] - 1, Math.floor((Math.max(c0, c1) + rr - lo[c]) / cell));
      if (ic0 > ic1) continue;
      const base = k * stride[a];
      for (let ic = ic0; ic <= ic1; ic += 1) {
        const rowBase = base + ic * stride[c];
        for (let ib = ib0; ib <= ib1; ib += 1) {
          const id = rowBase + ib * stride[b];
          const s = start[id];
          const e = start[id + 1];
          if (e > s) fn(s, e);
        }
      }
    }
  }

  /** The squared distance from (x, y, z) to the nearest point of the grid (Infinity when it has none). */
  nearest2(x, y, z) {
    if (!this.count) return Infinity;
    const { dims, cell, start, items, pos } = this;
    const [X, Y, Z] = dims;
    const cx = this.coord(x, 0);
    const cy = this.coord(y, 1);
    const cz = this.coord(z, 2);
    let best = Infinity;
    const scan = (ix, iy, iz) => {
      const id = ix + X * (iy + Y * iz);
      for (let p = start[id]; p < start[id + 1]; p += 1) {
        const i = items[p];
        const dx = pos[i * 3] - x;
        const dy = pos[i * 3 + 1] - y;
        const dz = pos[i * 3 + 2] - z;
        const d2 = dx * dx + dy * dy + dz * dz;
        if (d2 < best) best = d2;
      }
    };
    const maxK = Math.max(X, Y, Z);
    for (let k = 0; k <= maxK; k += 1) {
      // The cells at Chebyshev distance exactly k from the start cell.
      for (let dz = -k; dz <= k; dz += 1) {
        const iz = cz + dz;
        if (iz < 0 || iz >= Z) continue;
        for (let dy = -k; dy <= k; dy += 1) {
          const iy = cy + dy;
          if (iy < 0 || iy >= Y) continue;
          if (Math.abs(dz) === k || Math.abs(dy) === k) {
            for (let dx = -k; dx <= k; dx += 1) {
              const ix = cx + dx;
              if (ix >= 0 && ix < X) scan(ix, iy, iz);
            }
          } else {
            if (cx - k >= 0) scan(cx - k, iy, iz);
            if (k > 0 && cx + k < X) scan(cx + k, iy, iz);
          }
        }
      }
      // Every point not seen yet is in a ring ≥ k + 1, so at least k cells away.
      if (best <= (k * cell) ** 2) break;
    }
    return best;
  }

  /** Whether a point with mask[i] set lies within squared distance r2 of (x, y, z). */
  anyWithin(x, y, z, r2, mask) {
    if (!this.count || !(r2 >= 0)) return false;
    const { dims, start, items, pos } = this;
    const [X, Y] = dims;
    const r = Math.sqrt(r2);
    const ix0 = this.coord(x - r, 0);
    const ix1 = this.coord(x + r, 0);
    const iy0 = this.coord(y - r, 1);
    const iy1 = this.coord(y + r, 1);
    const iz0 = this.coord(z - r, 2);
    const iz1 = this.coord(z + r, 2);
    for (let iz = iz0; iz <= iz1; iz += 1) {
      for (let iy = iy0; iy <= iy1; iy += 1) {
        const row = X * (iy + Y * iz);
        for (let ix = ix0; ix <= ix1; ix += 1) {
          const id = row + ix;
          for (let p = start[id]; p < start[id + 1]; p += 1) {
            const i = items[p];
            if (!mask[i]) continue;
            const dx = pos[i * 3] - x;
            const dy = pos[i * 3 + 1] - y;
            const dz = pos[i * 3 + 2] - z;
            if (dx * dx + dy * dy + dz * dz <= r2) return true;
          }
        }
      }
    }
    return false;
  }
}

/**
 * A grid over m spheres (centres `centre`, m × 3; radii `radius`, m). first() gives the lowest sphere index that holds
 * a point, the same answer as trying the spheres in order, with the same
 * comparison `dx² + dy² + dz² ≤ r²`.
 */
export class SphereGrid {
  /**
   * @param {Float32Array} centre  m × 3
   * @param {Float32Array} radius  m
   * @param {{ perAxis?: number }} [opts]  the most cells along the longest axis
   */
  constructor(centre, radius, { perAxis = 32 } = {}) {
    const m = radius.length;
    this.m = m;
    this.centre = centre;
    this.radius = radius;
    const lo = [Infinity, Infinity, Infinity];
    const hi = [-Infinity, -Infinity, -Infinity];
    const ok = new Uint8Array(m);
    for (let k = 0; k < m; k += 1) {
      const r = radius[k];
      const c = [centre[k * 3], centre[k * 3 + 1], centre[k * 3 + 2]];
      if (!(r >= 0) || !c.every(Number.isFinite)) continue;
      ok[k] = 1;
      for (let a = 0; a < 3; a += 1) {
        lo[a] = Math.min(lo[a], c[a] - r);
        hi[a] = Math.max(hi[a], c[a] + r);
      }
    }
    if (!ok.some(Boolean)) {
      this.empty = true;
      return;
    }
    const big = Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]);
    const cell = big > 0 ? big / perAxis : 1;
    const dims = [0, 1, 2].map((a) => Math.floor((hi[a] - lo[a]) / cell) + 1);
    this.lo = lo;
    this.cell = cell;
    this.dims = dims;
    const [X, Y] = dims;
    const cells = dims[0] * dims[1] * dims[2];
    // A sphere goes into every cell its box touches (a little wider, so float rounding never loses one).
    const pad = cell * 1e-6 + EPS;
    const range = (k, a) => {
      const c = centre[k * 3 + a];
      const r = radius[k];
      const i0 = Math.max(0, Math.floor((c - r - pad - lo[a]) / cell));
      const i1 = Math.min(dims[a] - 1, Math.floor((c + r + pad - lo[a]) / cell));
      return [i0, i1];
    };
    const start = new Uint32Array(cells + 1);
    const each = (fn) => {
      for (let k = 0; k < m; k += 1) {
        if (!ok[k]) continue;
        const [x0, x1] = range(k, 0);
        const [y0, y1] = range(k, 1);
        const [z0, z1] = range(k, 2);
        for (let iz = z0; iz <= z1; iz += 1) {
          for (let iy = y0; iy <= y1; iy += 1) {
            for (let ix = x0; ix <= x1; ix += 1) fn(ix + X * (iy + Y * iz), k);
          }
        }
      }
    };
    each((id) => {
      start[id + 1] += 1;
    });
    for (let c = 0; c < cells; c += 1) start[c + 1] += start[c];
    const fill = start.slice(0, cells);
    const items = new Uint32Array(start[cells]);
    // k ascending, so every cell's list is in sphere order.
    each((id, k) => {
      items[fill[id]] = k;
      fill[id] += 1;
    });
    this.start = start;
    this.items = items;
  }

  /** The lowest index of a sphere that holds (x, y, z), or −1. */
  first(x, y, z) {
    if (this.empty) return -1;
    const { lo, cell, dims, start, items, centre, radius } = this;
    const ix = Math.floor((x - lo[0]) / cell);
    const iy = Math.floor((y - lo[1]) / cell);
    const iz = Math.floor((z - lo[2]) / cell);
    if (!(ix >= 0 && iy >= 0 && iz >= 0 && ix < dims[0] && iy < dims[1] && iz < dims[2])) return -1;
    const id = ix + dims[0] * (iy + dims[1] * iz);
    for (let p = start[id]; p < start[id + 1]; p += 1) {
      const k = items[p];
      const dx = x - centre[k * 3];
      const dy = y - centre[k * 3 + 1];
      const dz = z - centre[k * 3 + 2];
      if (dx * dx + dy * dy + dz * dz <= radius[k] * radius[k]) return k;
    }
    return -1;
  }
}

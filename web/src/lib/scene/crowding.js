// How crowded each star's spot is (0 alone .. 1 packed): the per-point value the star shader dims halos and cores
// with, fast enough for tens of thousands of points.
//
// - Pure: positions, mask and sizes in, a Float32Array out. The Worker runs it and the scene only gets the result
//   (scene.setCrowd, contracts.md §7).
// - Integer cell keys in an open-addressing table instead of `${x},${y},${z}` strings in a Map, and each cell's
//   27 neighbour cells looked up once per cell instead of once per point.
// - A point stops counting its neighbours once its weighted count reaches NEAR_CAP (20): 1 − e^(−20/3) = 0.9987, so
//   the value moves by at most 0.0013. Dense balls (hundreds of neighbours each) were the whole cost. A point's own
//   cell is counted first, where the nearest neighbours are.
// So the values are those of comparing every pair of points, to within the cap (a test checks ≤ 0.002).

// Neighbours closer than this (world units, about one halo) make a point's halo fainter.
export const CROWD_RADIUS = 2.4;
// A layout whose points sit this far apart or more (median nearest neighbour, world units: the calendar's days)
// counts crowding within the full CROWD_RADIUS. A tighter one (even sunflowers, about 1.1) counts it
// within a radius scaled to its spacing, down to CROWD_MIN of it: an even field of dots one pitch apart is not a
// pile, and should read as bright as the calendar.
export const CROWD_SPACING = 1.8;
export const CROWD_MIN = 0.55;
// Past this weighted neighbour count the crowd value is saturated (see the header).
export const NEAR_CAP = 20;

/** The halo strength for this many visible points: 1 up to 1500, 0.39 at 10k, never below 0.35. */
export function densityOf(visible) {
  return Math.max(0.35, Math.min(1, Math.sqrt(1500 / Math.max(1, visible))));
}

/** A small mix of three cell coordinates, for the hash table. */
const hash3 = (x, y, z) => (Math.imul(x, 73856093) ^ Math.imul(y, 19349663) ^ Math.imul(z, 83492791)) >>> 0;

/**
 * Scan points [from, to) in contiguous CSR coordinate arrays, accumulating weighted neighbour counts up to `cap`.
 * Kept flat and free of `continue`/labelled `break` so esbuild's syntax minification does not trigger the V8 Maglev
 * slowdown that was measured here.
 */
function scanUniform(xs, ys, zs, from, to, x, y, z, h2, invH2, near, cap) {
  for (let p = from; p < to; p += 1) {
    const ex = xs[p] - x;
    const ey = ys[p] - y;
    const ez = zs[p] - z;
    const d2 = ex * ex + ey * ey + ez * ez;
    if (d2 < h2) {
      near += 1 - d2 * invH2;
      if (near >= cap) return near;
    }
  }
  return near;
}

/** Sized variant of scanUniform: pairs whose mean size exceeds 1 scale both reach and weight by w². */
function scanSized(xs, ys, zs, ss, from, to, x, y, z, si, r2, h2, invH2, near, cap) {
  for (let p = from; p < to; p += 1) {
    const ex = xs[p] - x;
    const ey = ys[p] - y;
    const ez = zs[p] - z;
    const d2 = ex * ex + ey * ey + ez * ez;
    if (d2 < r2) {
      const sum = si + ss[p];
      if (sum > 2) {
        const w = sum * 0.5;
        const w2 = w * w;
        const hw2 = h2 * w2;
        const reach2 = hw2 < r2 ? hw2 : r2;
        if (d2 < reach2) {
          near += (1 - d2 / reach2) * w2;
          if (near >= cap) return near;
        }
      } else if (d2 < h2) {
        near += 1 - d2 * invH2;
        if (near >= cap) return near;
      }
    }
  }
  return near;
}

/**
 * The crowd value of every point in the target layout `to` (n × 3), from the visible neighbours within a radius:
 * CROWD_RADIUS, or less for a layout whose points sit evenly closer (see CROWD_SPACING). Hidden points get 0.
 * @param {Float32Array} to  n × 3 target positions
 * @param {Uint8Array|null} mask  n, 1 = shown (null: all shown)
 * @param {Float32Array|null} sizes  n, the page's point sizes (null or another length: all 1)
 * @param {{ out?: Float32Array, cap?: number }} [opts]  `cap`: Infinity counts every neighbour
 * @returns {Float32Array} n values in 0..1
 */
export function computeCrowding(to, mask, sizes, { out, cap = NEAR_CAP } = {}) {
  const n = Math.floor(to.length / 3);
  const crowd = out && out.length === n ? out : new Float32Array(n);
  crowd.fill(0);
  const shown = mask && mask.length === n ? mask : null;
  const size = sizes && sizes.length === n ? sizes : null;
  const cs = CROWD_RADIUS;

  // The visible points, their box, and whether any visible point is larger than 1 (when none is, the default
  // uniform path skips per-neighbour size reads and divisions).
  let visible = 0;
  let hasLarge = false;
  let minX = Infinity;
  let minY = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let maxZ = -Infinity;
  for (let i = 0; i < n; i += 1) {
    if (shown !== null && !shown[i]) continue;
    visible += 1;
    const i3 = i * 3;
    const x = to[i3];
    const y = to[i3 + 1];
    const z = to[i3 + 2];
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
    if (z < minZ) minZ = z;
    if (z > maxZ) maxZ = z;
    if (size !== null && size[i] > 1) hasLarge = true;
  }
  if (!visible || !Number.isFinite(minX + minY + minZ + maxX + maxY + maxZ)) return crowd;
  const X = Math.floor((maxX - minX) / cs) + 1;
  const Y = Math.floor((maxY - minY) / cs) + 1;
  const Z = Math.floor((maxZ - minZ) / cs) + 1;

  // Open addressing: cell coordinates → a dense cell id 0..m−1.
  // Checking cx/cy/cz directly avoids a Float64 key table (half the memory and no precision limit on X*Y*Z).
  let cap2 = 1;
  while (cap2 < visible * 2) cap2 <<= 1;
  const tableMask = cap2 - 1;
  const tId = new Int32Array(cap2).fill(-1);
  const cellOf = new Int32Array(n).fill(-1);
  const cx = new Int32Array(visible);
  const cy = new Int32Array(visible);
  const cz = new Int32Array(visible);
  let m = 0;
  for (let i = 0; i < n; i += 1) {
    if (shown !== null && !shown[i]) continue;
    const i3 = i * 3;
    const ix = Math.floor((to[i3] - minX) / cs);
    const iy = Math.floor((to[i3 + 1] - minY) / cs);
    const iz = Math.floor((to[i3 + 2] - minZ) / cs);
    let h = hash3(ix, iy, iz) & tableMask;
    let id = tId[h];
    while (id !== -1 && (cx[id] !== ix || cy[id] !== iy || cz[id] !== iz)) {
      h = (h + 1) & tableMask;
      id = tId[h];
    }
    if (id === -1) {
      id = m;
      tId[h] = id;
      cx[id] = ix;
      cy[id] = iy;
      cz[id] = iz;
      m += 1;
    }
    cellOf[i] = id;
  }

  // CSR: the points of cell c are items[start[c]..start[c + 1]), in index order, with coordinates packed
  // contiguously so neighbour scans read sequentially instead of gathering from `to`.
  const start = new Int32Array(m + 1);
  for (let i = 0; i < n; i += 1) {
    const c = cellOf[i];
    if (c >= 0) start[c + 1] += 1;
  }
  for (let c = 0; c < m; c += 1) start[c + 1] += start[c];
  const fill = start.slice(0, m);
  const items = new Int32Array(visible);
  const itemsX = new Float32Array(visible);
  const itemsY = new Float32Array(visible);
  const itemsZ = new Float32Array(visible);
  const itemsSize = hasLarge ? new Float32Array(visible) : null;
  for (let i = 0; i < n; i += 1) {
    const c = cellOf[i];
    if (c >= 0) {
      const slot = fill[c];
      fill[c] = slot + 1;
      items[slot] = i;
      const i3 = i * 3;
      itemsX[slot] = to[i3];
      itemsY[slot] = to[i3 + 1];
      itemsZ[slot] = to[i3 + 2];
      if (itemsSize !== null) itemsSize[slot] = size[i] || 1;
    }
  }

  const lookupCell = (ix, iy, iz) => {
    if (ix < 0 || iy < 0 || iz < 0 || ix >= X || iy >= Y || iz >= Z) return -1;
    let h = hash3(ix, iy, iz) & tableMask;
    let id = tId[h];
    while (id !== -1 && (cx[id] !== ix || cy[id] !== iy || cz[id] !== iz)) {
      h = (h + 1) & tableMask;
      id = tId[h];
    }
    return id;
  };

  // The layout's spacing: the median nearest-neighbour distance of a sample (capped at CROWD_RADIUS, past which it
  // no longer matters), from at most some 800 sample points. Towards 10k points the scaling fades out with the
  // gain floors: there a tight cluster is a real pile, and a white disc is the risk.
  const r2 = CROWD_RADIUS * CROWD_RADIUS;
  const step = Math.max(1, Math.ceil(visible / 800));
  const nearest = [];
  let seen = 0;
  for (let i = 0; i < n; i += 1) {
    if (shown !== null && !shown[i]) continue;
    seen += 1;
    if (seen % step !== 0) continue;
    const i3 = i * 3;
    const x = to[i3];
    const y = to[i3 + 1];
    const z = to[i3 + 2];
    const c0 = cellOf[i];
    const cxc = cx[c0];
    const cyc = cy[c0];
    const czc = cz[c0];
    let best = r2;
    for (let dx = -1; dx <= 1; dx += 1) {
      const nx = cxc + dx;
      if (nx < 0 || nx >= X) continue;
      for (let dy = -1; dy <= 1; dy += 1) {
        const ny = cyc + dy;
        if (ny < 0 || ny >= Y) continue;
        for (let dz = -1; dz <= 1; dz += 1) {
          const nz = czc + dz;
          if (nz < 0 || nz >= Z) continue;
          const c = lookupCell(nx, ny, nz);
          if (c < 0) continue;
          for (let p = start[c]; p < start[c + 1]; p += 1) {
            if (items[p] === i) continue;
            const ex = itemsX[p] - x;
            const ey = itemsY[p] - y;
            const ez = itemsZ[p] - z;
            const d2 = ex * ex + ey * ey + ez * ez;
            if (d2 < best) best = d2;
          }
        }
      }
    }
    nearest.push(best);
  }
  nearest.sort((a, b) => a - b);
  const spacing = nearest.length ? Math.sqrt(nearest[nearest.length >> 1]) : CROWD_RADIUS;
  const scaled = Math.min(1, Math.max(CROWD_MIN, spacing / CROWD_SPACING));
  const hold = Math.min(1, Math.max(0, (densityOf(visible) - 0.4) / 0.6));
  const h = CROWD_RADIUS * (1 - hold * (1 - scaled));
  const h2 = h * h;
  const invH2 = 1 / h2;

  // Iterate cell by cell, gathering each cell's occupied neighbour ranges once into scratch arrays.
  // The cell's own points are split around selfP so neither the self cell nor the 26 neighbours need a j === i check.
  const nStart = new Int32Array(26);
  const nEnd = new Int32Array(26);
  for (let c = 0; c < m; c += 1) {
    const s0 = start[c];
    const e0 = start[c + 1];
    const cxc = cx[c];
    const cyc = cy[c];
    const czc = cz[c];
    let nCount = 0;
    for (let dx = -1; dx <= 1; dx += 1) {
      const nx = cxc + dx;
      if (nx < 0 || nx >= X) continue;
      for (let dy = -1; dy <= 1; dy += 1) {
        const ny = cyc + dy;
        if (ny < 0 || ny >= Y) continue;
        for (let dz = -1; dz <= 1; dz += 1) {
          if (dx === 0 && dy === 0 && dz === 0) continue;
          const nz = czc + dz;
          if (nz < 0 || nz >= Z) continue;
          let hh = hash3(nx, ny, nz) & tableMask;
          let id = tId[hh];
          while (id !== -1 && (cx[id] !== nx || cy[id] !== ny || cz[id] !== nz)) {
            hh = (hh + 1) & tableMask;
            id = tId[hh];
          }
          if (id !== -1) {
            nStart[nCount] = start[id];
            nEnd[nCount] = start[id + 1];
            nCount += 1;
          }
        }
      }
    }
    if (!hasLarge) {
      for (let selfP = s0; selfP < e0; selfP += 1) {
        const x = itemsX[selfP];
        const y = itemsY[selfP];
        const z = itemsZ[selfP];
        let near = scanUniform(itemsX, itemsY, itemsZ, s0, selfP, x, y, z, h2, invH2, 0, cap);
        if (near < cap) {
          near = scanUniform(itemsX, itemsY, itemsZ, selfP + 1, e0, x, y, z, h2, invH2, near, cap);
        }
        for (let q = 0; q < nCount && near < cap; q += 1) {
          near = scanUniform(itemsX, itemsY, itemsZ, nStart[q], nEnd[q], x, y, z, h2, invH2, near, cap);
        }
        crowd[items[selfP]] = 1 - Math.exp(-near / 3);
      }
    } else {
      for (let selfP = s0; selfP < e0; selfP += 1) {
        const x = itemsX[selfP];
        const y = itemsY[selfP];
        const z = itemsZ[selfP];
        const si = itemsSize[selfP];
        let near = scanSized(itemsX, itemsY, itemsZ, itemsSize, s0, selfP, x, y, z, si, r2, h2, invH2, 0, cap);
        if (near < cap) {
          near = scanSized(itemsX, itemsY, itemsZ, itemsSize, selfP + 1, e0, x, y, z, si, r2, h2, invH2, near, cap);
        }
        for (let q = 0; q < nCount && near < cap; q += 1) {
          near = scanSized(itemsX, itemsY, itemsZ, itemsSize, nStart[q], nEnd[q], x, y, z, si, r2, h2, invH2, near, cap);
        }
        crowd[items[selfP]] = 1 - Math.exp(-near / 3);
      }
    }
  }
  return crowd;
}

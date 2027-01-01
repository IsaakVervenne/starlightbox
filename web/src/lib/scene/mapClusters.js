// Screen-density clustering for *Map*. Pure: no DOM, no three.js.
//
// Every photo with GPS sits at its true coordinate in map.js (no giant sunflower disc). At any zoom level, photos
// that fall in the same world-space grid cell (about MAP_CLUSTER_CELL_PX CSS px wide, snapped to power-of-2 steps so
// clusters stay glued to their geographic spot and do not jump when panning) merge into one cluster showing:
//   - a single representative photo at the exact coordinate of its densest member (never pulled into the sea);
//   - the count of visible photos represented there;
//   - its geographic bounds and member indices, so clicking splits it by zooming in or opens a single-spot crowd.
//
// A second pass merges adjacent cluster icons that sit closer than MAP_CLUSTER_MERGE_PX on screen (keeping the larger
// cluster's exact photo coordinate and summing counts), so thumbnails never pile up into an unreadable mess.
// Invariant: summing `count` across all returned clusters equals the exact number of visible on-map points included
// (excluding any points in `skip`, e.g. an opened place whose photos are currently fanned out individually).
import { MAP_HALF_HEIGHT, MAP_HALF_WIDTH } from '../layouts/map.js';

const MAP_LIMIT_X = MAP_HALF_WIDTH + 1e-3;
const MAP_LIMIT_Y = MAP_HALF_HEIGHT + 1e-3;

/** Target screen spacing between cluster thumbnails (CSS px; 60–80 px reads well). */
export const MAP_CLUSTER_CELL_PX = 72;
/** Two neighbouring cluster centroids closer than this (CSS px) merge so icons never overlap. */
export const MAP_CLUSTER_MERGE_PX = 68;
/** Drawn size of a cluster photo thumbnail (CSS px, long side). */
export const MAP_CLUSTER_PHOTO_PX = 54;
/** Drawn size of an isolated single photo thumbnail on *Map* (CSS px, long side). */
export const MAP_SINGLE_PHOTO_PX = 48;
/** Two points closer than this (world units; ≈ 22 m at equator) count as the same exact spot. */
export const SAME_SPOT_WORLD = 0.0001;
const INV_SPOT = 1 / SAME_SPOT_WORLD;
// Offset guarantees positive 21-bit values on the map so bitwise truncation matches Math.round
// and packs (qx, qy) into a single exact non-negative Float64 key (qx * 2^21 + qy < 2^42).
const SPOT_ROUND_OFFSET = 1048576.5;
const SPOT_KEY_STRIDE = 2097152;

/**
 * Snap a desired world cell size to a power-of-2 (or √2) step so grid boundaries stay anchored during panning
 * and split smoothly when zooming in.
 */
export function snapCellSize(rawWorldCell) {
  if (!(rawWorldCell > 0) || !Number.isFinite(rawWorldCell)) return 1;
  const k = Math.round(Math.log2(rawWorldCell) * 2);
  return Math.pow(2, k / 2);
}

// Module-level scratch buffers reused across synchronous calls to avoid per-frame allocations/GC.
// The returned `memberSet` and `members` arrays are always fresh because callers retain them.
let scratchPointCap = 0;
let keptIdx = new Int32Array(0);
let keptBucket = new Int32Array(0);
let packedMembers = new Int32Array(0);

// Per-bucket spot table (reused for each bucket, staying L1-resident for normal viewport buckets).
let spCap = 0;
let spKey = new Float64Array(0);
let spCount = new Int32Array(0);
let spRep = new Int32Array(0);
let spRepHash = new Uint32Array(0);
let spHitRep = new Int32Array(0);
let spHitHash = new Uint32Array(0);

// Open-addressing hash table for (gx, gy) → bucketId + 1 (0 = empty).
// Float64Array stores gx/gy exactly up to ±2^53 (covers even extreme synthetic zooms with no string fallback).
let bTabCap = 0;
let bTable = new Int32Array(0);
let bucketCap = 0;
let bGx = new Float64Array(0);
let bGy = new Float64Array(0);
let bCount = new Int32Array(0);
let bStart = new Int32Array(0);
let bWrite = new Int32Array(0);
let bTail = new Int32Array(0);
let bNext = new Int32Array(0);
let bHits = new Int32Array(0);
let bMinX = new Float64Array(0);
let bMaxX = new Float64Array(0);
let bMinY = new Float64Array(0);
let bMaxY = new Float64Array(0);

function ensurePointScratch(n) {
  if (n <= scratchPointCap) return;
  let cap = Math.max(1024, scratchPointCap || 1024);
  while (cap < n) cap *= 2;
  scratchPointCap = cap;
  keptIdx = new Int32Array(cap);
  keptBucket = new Int32Array(cap);
  packedMembers = new Int32Array(cap);
}

function ensureBucketTabCap(needed) {
  if (needed <= bTabCap) return;
  let cap = Math.max(1024, bTabCap || 1024);
  while (cap < needed) cap *= 2;
  bTabCap = cap;
  bTable = new Int32Array(cap);
}

function ensureBucketScratch(needed) {
  if (needed <= bucketCap) return;
  const next = Math.max(256, bucketCap * 2, needed);
  const growI = (old) => {
    const a = new Int32Array(next);
    a.set(old);
    return a;
  };
  const growF = (old) => {
    const a = new Float64Array(next);
    a.set(old);
    return a;
  };
  bGx = growF(bGx);
  bGy = growF(bGy);
  bCount = growI(bCount);
  bStart = growI(bStart);
  bWrite = growI(bWrite);
  bTail = growI(bTail);
  bNext = growI(bNext);
  bHits = growI(bHits);
  bMinX = growF(bMinX);
  bMaxX = growF(bMaxX);
  bMinY = growF(bMinY);
  bMaxY = growF(bMaxY);
  bucketCap = next;
}

function rehashBuckets(nBuckets, newCap) {
  ensureBucketTabCap(newCap);
  bTable.fill(0, 0, newCap);
  const mask = newCap - 1;
  for (let b = 0; b < nBuckets; b += 1) {
    let slot = ((Math.imul(bGx[b] | 0, 0x9e3779b1) ^ Math.imul(bGy[b] | 0, 0x85ebca6b)) >>> 0) & mask;
    while (bTable[slot] !== 0) slot = (slot + 1) & mask;
    bTable[slot] = b + 1;
  }
}

function ensureSpotTableCap(needed) {
  if (needed <= spCap) return;
  let cap = Math.max(1024, spCap || 1024);
  while (cap < needed) cap *= 2;
  spCap = cap;
  spKey = new Float64Array(cap);
  spCount = new Int32Array(cap);
  spRep = new Int32Array(cap);
  spRepHash = new Uint32Array(cap);
  spHitRep = new Int32Array(cap);
  spHitHash = new Uint32Array(cap);
}

/** Deterministic uint32 tie-breaker per point index (same ordering as the previous [0, 1) hash01). */
function hashU32(i) {
  let h = Math.imul(i + 1, 0x9e3779b1) ^ 0x85ebca6b;
  h ^= h >>> 15;
  h = Math.imul(h, 0x2c1b3c6d);
  h ^= h >>> 12;
  return h >>> 0;
}

/**
 * Group visible on-map points into geographic clusters for the current view.
 *
 * @param {object} input
 * @param {Float32Array} input.pos       n × 3 resting layout positions
 * @param {Uint8Array} input.mask        n, 1 = visible (archive + legend filters already applied)
 * @param {ArrayLike<number>} input.matrix  projection × view matrix (column-major)
 * @param {number} input.proj            CSS px per world unit at distance 1
 * @param {number} input.dist            camera distance to target (z = 0 plane in 2D)
 * @param {number} input.width           canvas width (CSS px)
 * @param {number} input.height          canvas height (CSS px)
 * @param {Uint8Array|null} [input.emphasis]  optional search/similar highlight mask (n)
 * @param {Set<number>|null} [input.skip]     optional indices excluded from clustering (opened spot photos)
 * @param {number} [input.cellPx]        target spacing (CSS px), default MAP_CLUSTER_CELL_PX
 * @param {number} [input.mergePx]       minimum icon separation (CSS px), default MAP_CLUSTER_MERGE_PX
 * @param {boolean} [input.allOnMap]     if true, skip viewport clipping (used by tests checking global sum)
 * @returns {{ clusters: object[], memberSet: Uint8Array, cellWorld: number }}
 */
export function buildMapClusters({
  pos,
  mask,
  matrix: m,
  proj,
  dist,
  width,
  height,
  emphasis = null,
  skip = null,
  cellPx = MAP_CLUSTER_CELL_PX,
  mergePx = MAP_CLUSTER_MERGE_PX,
  allOnMap = false,
}) {
  const n = mask.length;
  const memberSet = new Uint8Array(n); // 1 for every point folded into a cluster with count >= 2
  const pxPerWorld = proj / Math.max(0.0001, dist);
  const cellWorld = snapCellSize(cellPx / pxPerWorld);
  const invCell = 1 / cellWorld;
  const pad = Math.max(cellPx, MAP_CLUSTER_PHOTO_PX);
  const m0 = m[0];
  const m1 = m[1];
  const m3 = m[3];
  const m4 = m[4];
  const m5 = m[5];
  const m7 = m[7];
  const m8 = m[8];
  const m9 = m[9];
  const m11 = m[11];
  const m12 = m[12];
  const m13 = m[13];
  const m15 = m[15];
  const clipMaxX = width + pad;
  const clipMaxY = height + pad;
  const hasSkip = skip !== null && skip.size > 0;
  const hasEmphasis = emphasis !== null;

  ensurePointScratch(n);
  let curBTabCap = 1024;
  ensureBucketTabCap(curBTabCap);
  bTable.fill(0, 0, curBTabCap);
  let bMask = curBTabCap - 1;
  let bGrowAt = (curBTabCap * 5) >> 3;

  // First pass: group visible on-map points by snapped world grid cell using a flat typed-array hash table.
  let nBuckets = 0;
  let kept = 0;

  for (let i = 0; i < n; i += 1) {
    if (!mask[i]) continue;
    if (hasSkip && skip.has(i)) continue;
    const i3 = i * 3;
    const x = pos[i3];
    const y = pos[i3 + 1];
    if (!(x <= MAP_LIMIT_X && x >= -MAP_LIMIT_X && y <= MAP_LIMIT_Y && y >= -MAP_LIMIT_Y)) continue;

    if (!allOnMap) {
      const z = pos[i3 + 2];
      const d = m3 * x + m7 * y + m11 * z + m15;
      if (!(d > 0)) continue;
      const sx = (((m0 * x + m4 * y + m8 * z + m12) / d) * 0.5 + 0.5) * width;
      const sy = ((-(m1 * x + m5 * y + m9 * z + m13) / d) * 0.5 + 0.5) * height;
      if (sx < -pad || sy < -pad || sx > clipMaxX || sy > clipMaxY) continue;
    }

    const gx = Math.floor(x * invCell);
    const gy = Math.floor(y * invCell);
    let bSlot = ((Math.imul(gx | 0, 0x9e3779b1) ^ Math.imul(gy | 0, 0x85ebca6b)) >>> 0) & bMask;
    let bEntry;
    while ((bEntry = bTable[bSlot]) !== 0) {
      const b = bEntry - 1;
      if (bGx[b] === gx && bGy[b] === gy) break;
      bSlot = (bSlot + 1) & bMask;
    }
    let bid;
    if (bEntry === 0) {
      if (nBuckets >= bGrowAt) {
        curBTabCap *= 2;
        bMask = curBTabCap - 1;
        bGrowAt = (curBTabCap * 5) >> 3;
        rehashBuckets(nBuckets, curBTabCap);
        bSlot = ((Math.imul(gx | 0, 0x9e3779b1) ^ Math.imul(gy | 0, 0x85ebca6b)) >>> 0) & bMask;
        while (bTable[bSlot] !== 0) bSlot = (bSlot + 1) & bMask;
      }
      bid = nBuckets;
      nBuckets += 1;
      ensureBucketScratch(nBuckets);
      bTable[bSlot] = bid + 1;
      bGx[bid] = gx;
      bGy[bid] = gy;
      bCount[bid] = 1;
      bHits[bid] = 0;
      bMinX[bid] = x;
      bMaxX[bid] = x;
      bMinY[bid] = y;
      bMaxY[bid] = y;
    } else {
      bid = bEntry - 1;
      bCount[bid] += 1;
      if (x < bMinX[bid]) bMinX[bid] = x;
      if (x > bMaxX[bid]) bMaxX[bid] = x;
      if (y < bMinY[bid]) bMinY[bid] = y;
      if (y > bMaxY[bid]) bMaxY[bid] = y;
    }

    keptIdx[kept] = i;
    keptBucket[kept] = bid;
    kept += 1;
    if (hasEmphasis && emphasis[i] === 1) bHits[bid] += 1;
  }

  // Build CSR slices in packedMembers so spot selection stays L1-local and pass-2 merging avoids copying JS arrays.
  let offset = 0;
  for (let bid = 0; bid < nBuckets; bid += 1) {
    bStart[bid] = offset;
    bWrite[bid] = offset;
    bTail[bid] = bid;
    bNext[bid] = -1;
    offset += bCount[bid];
  }
  for (let k = 0; k < kept; k += 1) {
    const bid = keptBucket[k];
    packedMembers[bWrite[bid]++] = keptIdx[k];
  }

  // Turn each bucket into a cluster record placed at its densest real photo spot (never the sea).
  const raw = new Array(nBuckets);
  const rawRoot = new Int32Array(nBuckets);
  for (let bid = 0; bid < nBuckets; bid += 1) {
    const sStart = bStart[bid];
    const sEnd = bWrite[bid];
    const len = sEnd - sStart;
    const hits = bHits[bid];
    let rep;
    if (len === 1) {
      rep = packedMembers[sStart];
    } else {
      let cap = 64;
      const needed = len * 2;
      while (cap < needed) cap *= 2;
      ensureSpotTableCap(cap);
      spKey.fill(-1, 0, cap);
      const maskS = cap - 1;
      // Updating bestC/bestR inline is exact: each spot reaches its final (count, rep) on its last point,
      // and any intermediate tie with smaller rep only matters if the spot never grows (if it grows, its
      // higher final count wins anyway).
      let bestC = 0;
      let bestR = -1;
      let bestHC = 0;
      let bestHR = -1;
      if (!hasEmphasis) {
        for (let k = sStart; k < sEnd; k += 1) {
          const i = packedMembers[k];
          const i3 = i * 3;
          const qx = (pos[i3] * INV_SPOT + SPOT_ROUND_OFFSET) | 0;
          const qy = (pos[i3 + 1] * INV_SPOT + SPOT_ROUND_OFFSET) | 0;
          const key = qx * SPOT_KEY_STRIDE + qy;
          let slot = ((Math.imul(qx, 0x85ebca6b) ^ Math.imul(qy, 0xc2b2ae35)) >>> 0) & maskS;
          while (spKey[slot] !== -1 && spKey[slot] !== key) slot = (slot + 1) & maskS;
          let cnt;
          let r;
          if (spKey[slot] === -1) {
            spKey[slot] = key;
            cnt = 1;
            r = i;
            spCount[slot] = 1;
            spRep[slot] = i;
            spRepHash[slot] = 0xffffffff;
          } else {
            cnt = spCount[slot] + 1;
            spCount[slot] = cnt;
            r = spRep[slot];
            let hi = spRepHash[slot];
            if (hi === 0xffffffff) {
              hi = hashU32(r);
              spRepHash[slot] = hi;
            }
            const curH = hashU32(i);
            if (curH < hi) {
              r = i;
              spRep[slot] = i;
              spRepHash[slot] = curH;
            }
          }
          if (cnt > bestC || (cnt === bestC && r < bestR)) {
            bestC = cnt;
            bestR = r;
          }
        }
      } else {
        for (let k = sStart; k < sEnd; k += 1) {
          const i = packedMembers[k];
          const i3 = i * 3;
          const qx = (pos[i3] * INV_SPOT + SPOT_ROUND_OFFSET) | 0;
          const qy = (pos[i3 + 1] * INV_SPOT + SPOT_ROUND_OFFSET) | 0;
          const key = qx * SPOT_KEY_STRIDE + qy;
          let slot = ((Math.imul(qx, 0x85ebca6b) ^ Math.imul(qy, 0xc2b2ae35)) >>> 0) & maskS;
          while (spKey[slot] !== -1 && spKey[slot] !== key) slot = (slot + 1) & maskS;
          const isHit = emphasis[i] === 1;
          let cnt;
          let r;
          let hr;
          if (spKey[slot] === -1) {
            spKey[slot] = key;
            cnt = 1;
            r = i;
            spCount[slot] = 1;
            spRep[slot] = i;
            spRepHash[slot] = 0xffffffff;
            if (isHit) {
              hr = i;
              spHitRep[slot] = i;
              spHitHash[slot] = 0xffffffff;
            } else {
              hr = -1;
              spHitRep[slot] = -1;
            }
          } else {
            cnt = spCount[slot] + 1;
            spCount[slot] = cnt;
            r = spRep[slot];
            let hi = spRepHash[slot];
            if (hi === 0xffffffff) {
              hi = hashU32(r);
              spRepHash[slot] = hi;
            }
            const curH = hashU32(i);
            if (curH < hi) {
              r = i;
              spRep[slot] = i;
              spRepHash[slot] = curH;
            }
            hr = spHitRep[slot];
            if (isHit) {
              if (hr < 0) {
                hr = i;
                spHitRep[slot] = i;
                spHitHash[slot] = curH;
              } else {
                let hh = spHitHash[slot];
                if (hh === 0xffffffff) {
                  hh = hashU32(hr);
                  spHitHash[slot] = hh;
                }
                if (curH < hh) {
                  hr = i;
                  spHitRep[slot] = i;
                  spHitHash[slot] = curH;
                }
              }
            }
          }
          if (cnt > bestC || (cnt === bestC && r < bestR)) {
            bestC = cnt;
            bestR = r;
          }
          if (hr >= 0 && (cnt > bestHC || (cnt === bestHC && hr < bestHR))) {
            bestHC = cnt;
            bestHR = hr;
          }
        }
      }
      rep = bestHR >= 0 ? bestHR : bestR;
    }
    const r3 = rep * 3;
    const wx = pos[r3];
    const wy = pos[r3 + 1];
    const wz = pos[r3 + 2];
    const d = m3 * wx + m7 * wy + m11 * wz + m15;
    const x = (((m0 * wx + m4 * wy + m8 * wz + m12) / d) * 0.5 + 0.5) * width;
    const y = ((-(m1 * wx + m5 * wy + m9 * wz + m13) / d) * 0.5 + 0.5) * height;
    raw[bid] = {
      key: `${bGx[bid]},${bGy[bid]}`,
      index: rep,
      count: len,
      members: null,
      hits,
      hit: hits > 0,
      wx,
      wy,
      wz,
      x,
      y,
      minX: bMinX[bid],
      maxX: bMaxX[bid],
      minY: bMinY[bid],
      maxY: bMaxY[bid],
    };
    rawRoot[bid] = bid;
  }

  // Largest clusters first so big places absorb tiny neighbours when closer than `mergePx`.
  // Sort indices so `rawRoot` tracks each cluster's linked list of merged buckets.
  const order = new Array(nBuckets);
  for (let k = 0; k < nBuckets; k += 1) order[k] = k;
  order.sort((ia, ib) => {
    const a = raw[ia];
    const b = raw[ib];
    return (b.hit ? 1 : 0) - (a.hit ? 1 : 0) || b.count - a.count || a.index - b.index;
  });

  const merge2 = mergePx * mergePx;
  const clusters = [];
  const clusterRoots = [];
  if (mergePx > 0 && nBuckets > 1) {
    const binSize = Math.max(1, mergePx);
    /** @type {Map<number, number[]>} */
    const grid = new Map();
    const gKey = (gx, gy) => (gx + 32768) * 65536 + (gy + 32768);
    for (let oi = 0; oi < nBuckets; oi += 1) {
      const rIdx = order[oi];
      const c = raw[rIdx];
      const gx = Math.floor(c.x / binSize);
      const gy = Math.floor(c.y / binSize);
      let targetIdx = -1;
      let bestD2 = merge2;
      for (let dy = -1; dy <= 1; dy += 1) {
        for (let dx = -1; dx <= 1; dx += 1) {
          const list = grid.get(gKey(gx + dx, gy + dy));
          if (!list) continue;
          for (const idx of list) {
            const o = clusters[idx];
            const ddx = o.x - c.x;
            const ddy = o.y - c.y;
            const d2 = ddx * ddx + ddy * ddy;
            if (d2 < bestD2) {
              bestD2 = d2;
              targetIdx = idx;
            }
          }
        }
      }
      if (targetIdx >= 0) {
        const target = clusters[targetIdx];
        const tRoot = clusterRoots[targetIdx];
        const cRoot = rawRoot[rIdx];
        // Larger (or hit-carrying) cluster keeps its exact true photo coordinate; only counts/members/bounds merge.
        target.count += c.count;
        target.hits += c.hits;
        target.hit = target.hit || c.hit;
        bNext[bTail[tRoot]] = cRoot;
        bTail[tRoot] = bTail[cRoot];
        if (c.minX < target.minX) target.minX = c.minX;
        if (c.maxX > target.maxX) target.maxX = c.maxX;
        if (c.minY < target.minY) target.minY = c.minY;
        if (c.maxY > target.maxY) target.maxY = c.maxY;
      } else {
        const idx = clusters.length;
        clusters.push(c);
        clusterRoots.push(rawRoot[rIdx]);
        const k = gKey(gx, gy);
        let list = grid.get(k);
        if (!list) grid.set(k, (list = []));
        list.push(idx);
      }
    }
  } else {
    for (let oi = 0; oi < nBuckets; oi += 1) {
      const rIdx = order[oi];
      clusters.push(raw[rIdx]);
      clusterRoots.push(rawRoot[rIdx]);
    }
  }

  for (let ci = 0; ci < clusters.length; ci += 1) {
    const c = clusters[ci];
    c.singleSpot = Math.hypot(c.maxX - c.minX, c.maxY - c.minY) <= SAME_SPOT_WORLD * 1.5;
    const members = new Array(c.count);
    let mPos = 0;
    const multi = c.count >= 2;
    let b = clusterRoots[ci];
    while (b !== -1) {
      const s = bStart[b];
      const e = bWrite[b];
      if (multi) {
        for (let k = s; k < e; k += 1) {
          const idx = packedMembers[k];
          members[mPos] = idx;
          mPos += 1;
          memberSet[idx] = 1;
        }
      } else {
        for (let k = s; k < e; k += 1) {
          members[mPos] = packedMembers[k];
          mPos += 1;
        }
      }
      b = bNext[b];
    }
    c.members = members;
  }

  return { clusters, memberSet, cellWorld };
}

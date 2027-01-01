#!/usr/bin/env node
// Generates the bundled Natural Earth map data modules for *Map*:
// - src/lib/layouts/mapBorders110m.js   (1:110m country borders, world overview)
// - src/lib/layouts/mapDetail.js       (1:50m coastline + country borders, world zoomed in)
// - src/lib/layouts/mapEurope10m.js    (1:10m coastline + country borders, clipped to Europe)
//
// Usage:
//   node scripts/mapData.mjs <dir-with-natural-earth-geojsons> [version]
//
// Expected files in <dir>:
//   ne_110m_admin_0_boundary_lines_land.geojson
//   ne_50m_coastline.geojson
//   ne_50m_admin_0_boundary_lines_land.geojson
//   ne_10m_coastline.geojson
//   ne_10m_admin_0_boundary_lines_land.geojson
//
// Source: https://github.com/nvkelso/natural-earth-vector (tag v5.1.2). Public domain
// (see src/lib/layouts/NATURAL_EARTH_LICENSE.md). Nothing is fetched at build or runtime.
//
// Encoding: zigzag delta-varint of quantized coordinates (0.01° = ~1 km at equator, ~0.7 km lon
// at 50°N), base64 encoded. Cuts file size roughly in half vs raw Int16 pairs.

import { Buffer } from 'node:buffer';
import console from 'node:console';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import process from 'node:process';
import { URL } from 'node:url';

const SOURCE_URL = 'https://github.com/nvkelso/natural-earth-vector';
const SCALE = 100; // 0.01°
export const EUROPE_BOX = [-25, 34, 45, 72]; // [minLon, minLat, maxLon, maxLat]

const [dir, version = 'v5.1.2'] = process.argv.slice(2);
if (!dir) {
  console.error('usage: node scripts/mapData.mjs <dir-with-ne-geojsons> [version]');
  process.exit(2);
}

const zig = (n) => (n << 1) ^ (n >> 31);
function putVarint(out, u) {
  let v = u >>> 0;
  while (v >= 0x80) {
    out.push((v & 0x7f) | 0x80);
    v >>>= 7;
  }
  out.push(v);
}

/**
 * Liang-Barsky line segment clip to [minX, minY, maxX, maxY].
 * Returns [[x0, y0], [x1, y1]] or null if fully outside.
 */
function clipSegment(x0, y0, x1, y1, [minX, minY, maxX, maxY]) {
  const dx = x1 - x0;
  const dy = y1 - y0;
  let t0 = 0;
  let t1 = 1;
  const checks = [
    [-dx, x0 - minX],
    [dx, maxX - x0],
    [-dy, y0 - minY],
    [dy, maxY - y0],
  ];
  for (const [p, q] of checks) {
    if (p === 0) {
      if (q < 0) return null;
      continue;
    }
    const r = q / p;
    if (p < 0) {
      if (r > t1) return null;
      if (r > t0) t0 = r;
    } else {
      if (r < t0) return null;
      if (r < t1) t1 = r;
    }
  }
  return [
    [x0 + t0 * dx, y0 + t0 * dy],
    [x0 + t1 * dx, y0 + t1 * dy],
  ];
}

/** Extract polylines from a GeoJSON FeatureCollection, optionally clipped to a bbox. */
function readPolylines(filePath, clip = null) {
  const geo = JSON.parse(readFileSync(filePath, 'utf8'));
  const lines = [];
  for (const f of geo.features) {
    const g = f.geometry;
    if (!g) continue;
    const raw =
      g.type === 'LineString'
        ? [g.coordinates]
        : g.type === 'MultiLineString'
          ? g.coordinates
          : g.type === 'Polygon'
            ? g.coordinates
            : [];
    for (const line of raw) {
      if (!clip) {
        if (line.length >= 2) lines.push(line);
        continue;
      }
      let cur = [];
      for (let k = 1; k < line.length; k += 1) {
        const a = line[k - 1];
        const b = line[k];
        // Never clip across the antimeridian.
        if (Math.abs(a[0] - b[0]) > 180) {
          if (cur.length >= 2) lines.push(cur);
          cur = [];
          continue;
        }
        const seg = clipSegment(a[0], a[1], b[0], b[1], clip);
        if (!seg) {
          if (cur.length >= 2) lines.push(cur);
          cur = [];
          continue;
        }
        if (cur.length === 0) {
          cur.push(seg[0], seg[1]);
        } else {
          const prev = cur[cur.length - 1];
          if (Math.abs(prev[0] - seg[0][0]) < 1e-6 && Math.abs(prev[1] - seg[0][1]) < 1e-6) {
            cur.push(seg[1]);
          } else {
            if (cur.length >= 2) lines.push(cur);
            cur = [seg[0], seg[1]];
          }
        }
      }
      if (cur.length >= 2) lines.push(cur);
    }
  }
  return lines;
}

function encodePolylines(lines) {
  const bytes = [];
  let nLines = 0;
  let nVerts = 0;
  for (const line of lines) {
    const pts = line.map(([lon, lat]) => [Math.round(lon * SCALE), Math.round(lat * SCALE)]);
    // Drop repeated consecutive points and split across the antimeridian.
    let run = [];
    const flush = () => {
      if (run.length < 2) {
        run = [];
        return;
      }
      nLines += 1;
      nVerts += run.length;
      putVarint(bytes, run.length);
      let px = 0;
      let py = 0;
      for (const [x, y] of run) {
        if (Math.abs(x) > 18000 || Math.abs(y) > 9000) throw new Error(`vertex out of range: ${x}, ${y}`);
        putVarint(bytes, zig(x - px));
        putVarint(bytes, zig(y - py));
        px = x;
        py = y;
      }
      run = [];
    };
    for (const p of pts) {
      if (run.length > 0) {
        const prev = run[run.length - 1];
        if (p[0] === prev[0] && p[1] === prev[1]) continue;
        if (Math.abs(p[0] - prev[0]) > 18000) flush();
      }
      run.push(p);
    }
    flush();
  }
  const b64 = Buffer.from(bytes).toString('base64');
  const wrapped = b64.match(/.{1,116}/g).join('\\\n');
  return { nLines, nVerts, byteLen: bytes.length, b64Len: b64.length, wrapped };
}

const DECODER = `function decodeVarintLines(b64) {
  const bin = atob(b64);
  const len = bin.length;
  let pos = 0;
  const readVar = () => {
    let res = 0;
    let shift = 0;
    while (pos < len) {
      const b = bin.charCodeAt(pos);
      pos += 1;
      res |= (b & 0x7f) << shift;
      if ((b & 0x80) === 0) return res >>> 0;
      shift += 7;
    }
    return res >>> 0;
  };
  const unzig = (u) => (u >>> 1) ^ -(u & 1);
  const lines = [];
  while (pos < len) {
    const count = readVar();
    const arr = new Float32Array(count * 2);
    let x = 0;
    let y = 0;
    for (let k = 0; k < count; k += 1) {
      x += unzig(readVar());
      y += unzig(readVar());
      arr[k * 2] = x / ${SCALE};
      arr[k * 2 + 1] = y / ${SCALE};
    }
    lines.push(arr);
  }
  return lines;
}`;

function writeModule(outName, headerLines, exports) {
  const outUrl = new URL(`../src/lib/layouts/${outName}`, import.meta.url);
  const parts = [
    `// GENERATED by web/scripts/mapData.mjs: do not edit by hand.`,
    `// ${headerLines.join('\n// ')}`,
    `// Source: ${SOURCE_URL} (tag ${version}). Public domain (NATURAL_EARTH_LICENSE.md).`,
    `// Encoding: zigzag delta-varint of 0.01° lon/lat pairs, base64. Decoded lazily on first use.`,
    '',
  ];
  for (const ex of exports) {
    parts.push(`// ${ex.name}: ${ex.stats.nLines} lines, ${ex.stats.nVerts} vertices (${ex.stats.byteLen} B raw, ${ex.stats.b64Len} B b64)`);
    parts.push(`const ${ex.constName} =\n  '${ex.stats.wrapped}';`);
    parts.push('');
  }
  if (exports.some((ex) => ex.extraConst)) {
    for (const ex of exports) if (ex.extraConst) parts.push(ex.extraConst);
    parts.push('');
  }
  parts.push(DECODER);
  parts.push('');
  for (const ex of exports) {
    const cacheName = `cache_${ex.name}`;
    parts.push(`let ${cacheName} = null;`);
    parts.push(`/** @returns {Float32Array[]} array of polylines (lon, lat degree pairs) */`);
    parts.push(`export function ${ex.name}() {\n  if (!${cacheName}) ${cacheName} = decodeVarintLines(${ex.constName});\n  return ${cacheName};\n}`);
    parts.push('');
  }
  const body = parts.join('\n');
  writeFileSync(outUrl, body);
  console.log(`wrote ${outName}: ${(Buffer.byteLength(body) / 1024).toFixed(1)} KB`);
}

// 1) 1:110m world country borders (small, loaded with Map at frame 1)
const b110 = encodePolylines(readPolylines(join(dir, 'ne_110m_admin_0_boundary_lines_land.geojson')));
writeModule(
  'mapBorders110m.js',
  ['Natural Earth 1:110m country borders (ne_110m_admin_0_boundary_lines_land).'],
  [{ name: 'borders110m', constName: 'BORDERS_110M', stats: b110 }],
);

// 2) 1:50m world coastline + country borders (lazy chunk loaded when Map opens / zooms in)
const c50 = encodePolylines(readPolylines(join(dir, 'ne_50m_coastline.geojson')));
const b50 = encodePolylines(readPolylines(join(dir, 'ne_50m_admin_0_boundary_lines_land.geojson')));
writeModule(
  'mapDetail.js',
  ['Natural Earth 1:50m coastline + country borders (world).'],
  [
    { name: 'coastline50m', constName: 'COAST_50M', stats: c50 },
    { name: 'borders50m', constName: 'BORDERS_50M', stats: b50 },
  ],
);

// 3) 1:10m Europe coastline + country borders (lazy chunk loaded when zooming into Europe)
const c10e = encodePolylines(readPolylines(join(dir, 'ne_10m_coastline.geojson'), EUROPE_BOX));
const b10e = encodePolylines(readPolylines(join(dir, 'ne_10m_admin_0_boundary_lines_land.geojson'), EUROPE_BOX));
writeModule(
  'mapEurope10m.js',
  [`Natural Earth 1:10m coastline + country borders clipped to Europe [${EUROPE_BOX.join(', ')}].`],
  [
    {
      name: 'coastlineEurope10m',
      constName: 'COAST_EU_10M',
      stats: c10e,
      extraConst: `export const EUROPE_BOX = Object.freeze([${EUROPE_BOX.join(', ')}]);`,
    },
    { name: 'bordersEurope10m', constName: 'BORDERS_EU_10M', stats: b10e },
  ],
);

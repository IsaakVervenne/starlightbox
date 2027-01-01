// Dev-only stand-in for the API routes the front end calls (docs/specs/api.md §7–§10, §14), served from a fixture
// folder, so the front end loads a snapshot, its cells and thumbnails and runs search and "similar" through the
// production URLs without an API or an Immich. `apply: 'serve'` keeps it out of `vite build`; nothing under src/
// imports it, so neither it nor the fixture data can end up in web/dist/ (dev/fixtureApi.test.js checks that).
import { createHash } from 'node:crypto';
import { readdir, readFile, readlink } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { crc32, deflateSync, gunzipSync } from 'node:zlib';
import { APP_NAME } from '../scripts/links.mjs';
import { readSections, uuidAt } from '../src/lib/snapshot.js';
import { thumbHashAt, thumbHashToRGBA } from '../src/lib/thumbhash.js';

/** The one video of the dev server: drawn frames, 4 s, 360 × 640, no sound. */
export const VIDEO_FILE = fileURLToPath(new URL('./video.webm', import.meta.url));
const REPO = fileURLToPath(new URL('../../', import.meta.url));
export const DEFAULT_FIXTURE_DIR = 'fixtures/snapshot-2000';
/** `immich` in `/api/current`: a reserved name (RFC 6761), so a dev "Open in Immich" link can never reach a server. */
export const DEV_IMMICH = 'http://immich.invalid';

const VERSION = /^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$/;
const VIDEO = 0x01; // the bit of `flags` in points.bin (snapshot.md §5)
const SERVED = 3; // api.md §7.2: current's target plus the newest 2 others

// api.md §2: the codes this stand-in can answer, with their status and Dutch message, word for word.
export const ERRORS = {
  bad_request: [400, 'Dit verzoek klopt niet. Herlaad de pagina en probeer het opnieuw.'],
  bad_index: [400, "Een of meer foto's bestaan niet in deze versie. Herlaad de pagina."],
  too_many_indices: [400, "Te veel foto's in één keer gevraagd (maximaal 256)."],
  bad_query: [400, 'Typ een zoekterm van 1 tot 200 tekens.'],
  bad_k: [400, 'Het aantal resultaten moet tussen 1 en 500 liggen.'],
  bad_size: [400, 'Onbekend formaat. Gebruik thumbnail of preview.'],
  bad_version: [400, 'Het versienummer van deze miniatuur ontbreekt of klopt niet. Herlaad de pagina.'],
  bad_origin: [403, `Dit verzoek komt niet van ${APP_NAME} zelf en is geweigerd.`],
  not_found: [404, 'Deze pagina bestaat niet.'],
  snapshot_gone: [404, 'Deze versie van de sterrenkaart bestaat niet meer. Herlaad de pagina.'],
  unknown_asset: [404, 'Deze foto staat niet in de sterrenkaart. Herlaad de pagina.'],
  asset_gone: [404, 'Deze foto bestaat niet meer in Immich.'],
  method_not_allowed: [405, 'Deze actie kan hier niet.'],
  too_large: [413, 'Dit verzoek is te groot.'],
  bad_content_type: [415, 'Dit verzoek heeft een verkeerd formaat. Herlaad de pagina.'],
  internal: [500, `Er ging iets mis in ${APP_NAME}. Probeer het opnieuw; blijft het, kijk in de log van de API.`],
  immich_unavailable: [502, 'Immich is niet bereikbaar. Probeer het over een minuut opnieuw.'],
  no_snapshot: [
    503,
    'De sterrenkaart wordt nog voor het eerst gebouwd. Probeer het over een paar minuten opnieuw.',
  ],
};

// api.md §1: on every response.
const SECURITY = {
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
  'X-Frame-Options': 'DENY',
};
const IMMUTABLE = 'private, max-age=31536000, immutable';

/** The fixture folder: `STARLIGHTBOX_FIXTURE_DIR`, a relative path taken from the repository root. */
export function fixtureDir(env = process.env) {
  return path.resolve(REPO, env.STARLIGHTBOX_FIXTURE_DIR || env.CONSTELLATION_FIXTURE_DIR || DEFAULT_FIXTURE_DIR);
}

function response(status, headers, body) {
  return { status, headers: { ...SECURITY, ...headers, 'Content-Length': String(body.length) }, body };
}

function json(status, value, headers = {}) {
  const body = Buffer.from(JSON.stringify(value));
  return response(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...headers }, body);
}

function error(code, headers = {}) {
  const [status, message] = ERRORS[code];
  return json(status, { error: { code, message } }, headers);
}

/** A version folder's manifest, or null when it is not one the API would serve (snapshot.md §2.4, format only). */
async function readManifest(dir, version) {
  try {
    const manifest = JSON.parse(await readFile(path.join(dir, version, 'manifest.json'), 'utf8'));
    return manifest?.format === 1 && manifest.version === version ? manifest : null;
  } catch {
    return null;
  }
}

/** The versions served, `current`'s target first, then the newest others by name; null without a usable `current`. */
async function servedVersions(dir) {
  let target;
  try {
    target = await readlink(path.join(dir, 'current'));
  } catch {
    return null;
  }
  if (!VERSION.test(target) || !(await readManifest(dir, target))) return null;
  const others = (await readdir(dir))
    .filter((name) => VERSION.test(name) && name !== target)
    .sort()
    .reverse();
  const versions = [target];
  for (const name of others) {
    if (versions.length === SERVED) break;
    if (await readManifest(dir, name)) versions.push(name);
  }
  return versions;
}

function contentType(file) {
  if (file.endsWith('.json.gz')) return { 'Content-Type': 'application/json', 'Content-Encoding': 'gzip' };
  if (file.endsWith('.json')) return { 'Content-Type': 'application/json' };
  return { 'Content-Type': 'application/octet-stream' };
}

function etagMatches(header, etag) {
  if (!header) return false;
  return header.split(',').some((tag) => {
    const t = tag.trim();
    return t === '*' || t === etag || t === `W/${etag}`;
  });
}

async function current(dir, immich) {
  const versions = await servedVersions(dir);
  if (!versions) return error('no_snapshot', { 'Retry-After': '60' });
  const [version] = versions;
  return json(200, { version, manifest: `/snapshots/${version}/manifest.json`, versions, immich });
}

async function snapshotFile(dir, rest, headers) {
  let parts;
  try {
    parts = rest.split('/').map(decodeURIComponent);
  } catch {
    return error('not_found');
  }
  // api.md §7.1: a plain file name, no `/`, no `..`. Checked before the version, and only listed names ever reach the
  // file system, so no path can leave the fixture folder.
  if (parts.length !== 2 || parts.some((p) => p === '' || p.includes('..') || p.includes('/'))) {
    return error('not_found');
  }
  const [version, file] = parts;
  const versions = await servedVersions(dir);
  if (!versions?.includes(version)) return error('snapshot_gone');
  const manifest = await readManifest(dir, version);
  if (!manifest) return error('snapshot_gone');
  if (file !== 'manifest.json' && !Object.hasOwn(manifest.files ?? {}, file)) return error('not_found');
  let body;
  try {
    body = await readFile(path.join(dir, version, file));
  } catch {
    return error('not_found');
  }
  const etag = `"${createHash('sha256').update(body).digest('hex').slice(0, 32)}"`;
  const fileHeaders = { ...contentType(file), 'Cache-Control': IMMUTABLE, ETag: etag };
  if (etagMatches(headers['if-none-match'], etag)) {
    return { status: 304, headers: { ...SECURITY, 'Cache-Control': IMMUTABLE, ETag: etag }, body: Buffer.alloc(0) };
  }
  return response(200, fileHeaders, body);
}

// ---- api.md §8–§10: the routes the front end calls after loading ------------------------------------------------

export const CELLS_BODY_LIMIT = 16 * 1024; // api.md §8.1, §11
const MAX_INDICES = 256;
const MAX_CELL = 64 * 1024; // api.md §8.2: a larger cell answers status 3
const CELL_DIR = 'cell-cache'; // fixtures/snapshot-2000/README.md: the cells sit next to the version folders
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const U32_MAX = 4294967295;
const DEFAULT_K = 50;

// What the §8–§10 routes need of one version, read once per (folder, version): a version folder never changes
// (snapshot.md §2.3). A failed read is forgotten, so the next request tries again.
const loaded = new Map();

function versionData(dir, version) {
  const key = `${dir}\0${version}`;
  let promise = loaded.get(key);
  if (!promise) {
    promise = readVersion(dir, version);
    promise.catch(() => {
      if (loaded.get(key) === promise) loaded.delete(key);
    });
    loaded.set(key, promise);
  }
  return promise;
}

async function readVersion(dir, version) {
  const manifest = await readManifest(dir, version);
  if (!manifest) throw new Error('fixture API: no manifest');
  const read = async (file) => {
    const b = await readFile(path.join(dir, version, file));
    return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
  };
  const { umap3, thumbVersion, aspect, flags } = readSections(await read('points.bin'), manifest.files['points.bin']);
  const { ids } = readSections(await read('ids.bin'), manifest.files['ids.bin']);
  const thumbhash = readSections(await read('thumbhash.bin'), manifest.files['thumbhash.bin']);
  const n = thumbVersion.length;
  const uuids = Array.from({ length: n }, (_, i) => uuidAt(ids, i));
  const indexOf = new Map(uuids.map((uuid, i) => [uuid, i]));
  const captions = JSON.parse(gunzipSync(await readFile(path.join(dir, version, 'captions.json.gz'))).toString('utf8'));
  return { n, umap3, thumbVersion, aspect, flags, thumbhash, uuids, indexOf, captions };
}

/** The first served version that holds `uuid` (api.md §1 "known"), current's target first; null when none does. */
async function findAsset(dir, versions, uuid) {
  for (const version of versions) {
    const data = await versionData(dir, version);
    const i = data.indexOf.get(uuid);
    if (i !== undefined) return { data, i };
  }
  return null;
}

/** A cell file of the fixture's cell cache, or null when it has none. */
async function readCell(dir, uuid) {
  try {
    return await readFile(path.join(dir, CELL_DIR, `${uuid}.webp`));
  } catch (err) {
    if (err.code === 'ENOENT') return null;
    throw err;
  }
}

/** The long side of a drawn cell, as of a real one (docs/specs/cell-cache.md §3). */
const CELL_SIDE = 128;
/** Four flat sRGB colours at the bottom of every drawn cell, so a screenshot shows whether the colours are right. */
export const SWATCHES = [
  [200, 60, 60],
  [60, 160, 60],
  [60, 90, 200],
  [128, 128, 128],
];
const LETTER = ['####', '#...', '###.', '#...', '#...']; // an F: no turn and no mirror image of it looks the same

/** An RGB PNG (the dev server has no WebP encoder; the client does not care which of the two it gets). */
function png(w, h, pixel) {
  const raw = Buffer.alloc(h * (1 + w * 3));
  for (let y = 0; y < h; y += 1) for (let x = 0; x < w; x += 1) raw.set(pixel(x, y), y * (1 + w * 3) + 1 + x * 3);
  const chunk = (type, data) => {
    const body = Buffer.concat([Buffer.from(type, 'latin1'), data]);
    const out = Buffer.alloc(body.length + 8);
    out.writeUInt32BE(data.length, 0);
    body.copy(out, 4);
    out.writeUInt32BE(crc32(body), body.length + 4);
    return out;
  };
  const head = Buffer.alloc(13);
  head.writeUInt32BE(w, 0);
  head.writeUInt32BE(h, 4);
  head.set([8, 2, 0, 0, 0], 8); // 8 bits, RGB
  const signature = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  return Buffer.concat([signature, chunk('IHDR', head), chunk('IDAT', deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]);
}

/**
 * A made-up cell for a point the fixture has none for, so the dev server has a picture for every photo of a zoomed-in
 * view: the point's own thumbhash at its aspect ratio, an F in the top-left corner and the SWATCHES.
 */
function drawCell(data, i) {
  const a = data.aspect[i];
  const w = Math.max(1, Math.round(a >= 1 ? CELL_SIDE : CELL_SIDE * a));
  const h = Math.max(1, Math.round(a >= 1 ? CELL_SIDE / a : CELL_SIDE));
  const hash = thumbHashAt(data.thumbhash, i);
  const base = hash ? thumbHashToRGBA(hash) : { w: 1, h: 1, rgba: [90, 90, 110, 255] };
  return png(w, h, (x, y) => {
    const letter = LETTER[Math.floor((y - 8) / 6)]?.[Math.floor((x - 8) / 6)];
    if (letter === '#') return [255, 255, 255];
    if (y >= h - 20 && y < h - 6 && x >= 8 && x < 8 + 14 * SWATCHES.length) return SWATCHES[Math.floor((x - 8) / 14)];
    const p = (Math.floor((y * base.h) / h) * base.w + Math.floor((x * base.w) / w)) * 4;
    return [base.rgba[p], base.rgba[p + 1], base.rgba[p + 2]];
  });
}

/** The cell of point `i`: the fixture's own, else with `draw` a made-up one when the point has a thumbnail row. */
async function cellOf(dir, data, i, draw) {
  const own = await readCell(dir, data.uuids[i]);
  return own ?? (draw && data.thumbVersion[i] !== 0 ? drawCell(data, i) : null);
}

const query = (url) => new URLSearchParams(url.includes('?') ? url.slice(url.indexOf('?') + 1) : '');
const round4 = (x) => Math.round(x * 1e4) / 1e4;

/** `k` of api.md §10.2 and §10.3: absent → 50; otherwise an integer 1 … 500, else null (`bad_k`). */
function readK(params) {
  if (!params.has('k')) return DEFAULT_K;
  const text = params.get('k');
  if (!/^[0-9]+$/.test(text)) return null;
  const k = Number(text);
  return k >= 1 && k <= 500 ? k : null;
}

/** The UUID in a path segment, in canonical lower case (api.md §1 accepts upper case), or null. */
function readUuid(segment) {
  let text;
  try {
    text = decodeURIComponent(segment).toLowerCase();
  } catch {
    return null;
  }
  return UUID.test(text) ? text : null;
}

/** The media type of a `Content-Type` header, lower case, without parameters (api.md §3.5). */
const mediaType = (value) => (value ?? '').split(';')[0].trim().toLowerCase();

// api.md §8.1: `7.0` and `7e0` are not integers, but JSON.parse turns them into 7. So the raw body is checked for a
// number written with a fraction or an exponent, after blanking out the strings (a version may hold an `e`).
const hasNonIntegerNumber = (text) => /[0-9][.eE]/.test(text.replace(/"(?:[^"\\]|\\.)*"/g, '""'));

/** The JSON body of `POST /api/cells` as api.md §8.1 allows it: `{ version, indices }`, or an error code. */
function readCellsRequest(text) {
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    return { code: 'bad_request' };
  }
  if (typeof body !== 'object' || body === null || Array.isArray(body)) return { code: 'bad_request' };
  const keys = Object.keys(body).sort();
  if (keys.length !== 2 || keys[0] !== 'indices' || keys[1] !== 'version') return { code: 'bad_request' };
  const { version, indices } = body;
  if (typeof version !== 'string' || !Array.isArray(indices) || indices.length === 0) return { code: 'bad_request' };
  if (!indices.every((i) => typeof i === 'number' && Number.isInteger(i)) || hasNonIntegerNumber(text)) {
    return { code: 'bad_request' };
  }
  if (indices.length > MAX_INDICES) return { code: 'too_many_indices' };
  return { version, indices };
}

/** The api.md §8.2 body: one record per index, in request order. */
function cellsBody(records) {
  const size = 8 + records.reduce((sum, r) => sum + 12 + r.bytes.length, 0);
  const out = Buffer.alloc(size);
  out.write('CELL', 0, 'latin1');
  out.writeUInt16LE(1, 4);
  out.writeUInt16LE(records.length, 6);
  let p = 8;
  for (const { index, status, bytes } of records) {
    out.writeUInt32LE(index, p);
    out.writeUInt8(status, p + 4);
    out.writeUInt32LE(bytes.length, p + 8);
    bytes.copy(out, p + 12);
    p += 12 + bytes.length;
  }
  return out;
}

/**
 * `POST /api/cells` (api.md §8): the fixture's cells from `cell-cache/`; `none` for a point whose `thumbVersion` is 0,
 * `pending` for every other point without a cell (with `draw` a made-up cell instead). Checks in the order the API runs
 * them: origin (§3.5), media type, body size, then the body (§8.1).
 */
async function cells(dir, req, draw) {
  const headers = req.headers ?? {};
  if (headers.origin !== undefined && headers.origin !== `http://${headers.host}`) return error('bad_origin');
  if (mediaType(headers['content-type']) !== 'application/json') return error('bad_content_type');
  const raw = Buffer.from(req.body ?? '');
  if (raw.length > CELLS_BODY_LIMIT) return error('too_large');
  const versions = await servedVersions(dir);
  if (!versions) return error('no_snapshot', { 'Retry-After': '60' });
  const asked = readCellsRequest(raw.toString('utf8'));
  if (asked.code) return error(asked.code);
  if (!versions.includes(asked.version)) return error('snapshot_gone');
  const data = await versionData(dir, asked.version);
  const seen = new Set();
  for (const i of asked.indices) {
    if (i < 0 || i >= data.n || seen.has(i)) return error('bad_index');
    seen.add(i);
  }
  const records = await Promise.all(
    asked.indices.map(async (index) => {
      let bytes;
      try {
        bytes = await cellOf(dir, data, index, draw);
      } catch {
        // §8.2: a cell that exists but cannot be read is status 3.
        return { index, status: 3, bytes: Buffer.alloc(0) };
      }
      if (bytes === null) return { index, status: data.thumbVersion[index] === 0 ? 1 : 2, bytes: Buffer.alloc(0) };
      if (bytes.length === 0 || bytes.length > MAX_CELL) return { index, status: 3, bytes: Buffer.alloc(0) };
      return { index, status: 0, bytes };
    }),
  );
  return response(200, { 'Content-Type': 'application/octet-stream', 'Cache-Control': 'no-store' }, cellsBody(records));
}

/**
 * `GET /api/thumb/{uuid}` (api.md §9). The fixture has no thumbnails, so the point's 128 px cell stands in for both
 * sizes. A point without a cell answers the way the API would without Immich: `404 asset_gone` when it has no
 * thumbnail row (`thumbVersion` 0), else `502 immich_unavailable`. The query is checked before the asset, as FastAPI
 * validates parameters before the handler runs.
 */
async function thumb(dir, segment, url, headers, draw) {
  const params = query(url);
  if (params.has('size') && !['thumbnail', 'preview'].includes(params.get('size'))) return error('bad_size');
  const v = params.get('v');
  if (v === null || !/^[0-9]+$/.test(v) || Number(v) > U32_MAX) return error('bad_version');
  const uuid = readUuid(segment);
  const versions = await servedVersions(dir);
  const found = uuid && versions ? await findAsset(dir, versions, uuid) : null;
  if (!found) return error('unknown_asset');
  const body = await cellOf(dir, found.data, found.i, draw);
  if (!body) {
    if (found.data.thumbVersion[found.i] === 0) return error('asset_gone');
    return error('immich_unavailable', { 'Retry-After': '30' });
  }
  const etag = `"${createHash('sha256').update(body).digest('hex').slice(0, 32)}"`;
  if (etagMatches(headers['if-none-match'], etag)) {
    return { status: 304, headers: { ...SECURITY, 'Cache-Control': IMMUTABLE, ETag: etag }, body: Buffer.alloc(0) };
  }
  const type = body[0] === 0x89 ? 'image/png' : 'image/webp'; // a drawn cell is a PNG
  return response(200, { 'Content-Type': type, 'Cache-Control': IMMUTABLE, ETag: etag }, body);
}

/**
 * `GET /api/video/{uuid}` (api.md §14): the same small synthetic video for every point that is one, whole or the part
 * that `Range` asks for. The API leaves a header that is not one plain range out, and so does this.
 */
async function video(dir, segment, headers) {
  const uuid = readUuid(segment);
  const versions = await servedVersions(dir);
  const found = uuid && versions ? await findAsset(dir, versions, uuid) : null;
  if (!found || (found.data.flags[found.i] & VIDEO) === 0) return error('unknown_asset');
  const file = await readFile(VIDEO_FILE);
  const common = { 'Cache-Control': 'no-store', 'Accept-Ranges': 'bytes', 'Content-Type': 'video/webm' };
  const range = /^bytes=(?:([0-9]{1,15})-([0-9]{0,15})|-([0-9]{1,15}))$/.exec(headers.range ?? '');
  if (!range) return response(200, common, file);
  const [, first, last, tail] = range;
  const start = tail === undefined ? Number(first) : Math.max(0, file.length - Number(tail));
  const end = tail === undefined && last !== '' ? Math.min(Number(last), file.length - 1) : file.length - 1;
  if (start > end) {
    return response(416, { 'Cache-Control': 'no-store', 'Content-Range': `bytes */${file.length}` }, Buffer.alloc(0));
  }
  const part = file.subarray(start, end + 1);
  return response(206, { ...common, 'Content-Range': `bytes ${start}-${end}/${file.length}` }, part);
}

/** The lower-case words of a text, letters and digits in any script. */
const words = (text) => new Set(text.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? []);

/** The api.md §10.1 answer, with a `Server-Timing` of durations only (never the query). */
function results(k, ranked, uuids, started) {
  const out = ranked.slice(0, k).map(({ i, score }) => ({ id: uuids[i], score: round4(score) }));
  const dur = (performance.now() - started).toFixed(1);
  return json(200, { k, results: out }, { 'Server-Timing': `db;dur=${dur}` });
}

/**
 * `GET /api/search` (api.md §10.2), deterministic and without a model: the captions of `current`'s version that share
 * a word with `q`, ranked by the cosine of the two word sets (shared / √(|q| × |caption|)), ties by point order.
 */
async function searchRoute(dir, url) {
  const started = performance.now();
  const params = query(url);
  const q = (params.get('q') ?? '').trim();
  const length = [...q].length; // characters, not UTF-16 units, as Python's len()
  if (length < 1 || length > 200) return error('bad_query');
  const k = readK(params);
  if (k === null) return error('bad_k');
  const versions = await servedVersions(dir);
  if (!versions) return error('no_snapshot', { 'Retry-After': '60' });
  const { captions, uuids } = await versionData(dir, versions[0]);
  const asked = words(q);
  const ranked = [];
  captions.forEach((caption, i) => {
    if (typeof caption !== 'string' || asked.size === 0) return;
    const own = words(caption);
    let shared = 0;
    for (const w of asked) if (own.has(w)) shared += 1;
    if (shared > 0) ranked.push({ i, score: shared / Math.sqrt(asked.size * own.size) });
  });
  ranked.sort((a, b) => b.score - a.score || a.i - b.i);
  return results(k, ranked, uuids, started);
}

/**
 * `GET /api/similar/{uuid}` (api.md §10.3): the points nearest to this one by `umap3` distance in the first served
 * version that holds it, the point itself left out. Score `1 / (1 + distance)`: higher is closer, inside [-1, 1].
 */
async function similarRoute(dir, segment, url) {
  const started = performance.now();
  const k = readK(query(url));
  if (k === null) return error('bad_k');
  const uuid = readUuid(segment);
  const versions = await servedVersions(dir);
  const found = uuid && versions ? await findAsset(dir, versions, uuid) : null;
  if (!found) return error('unknown_asset');
  const { data, i: self } = found;
  const { umap3, uuids, n } = data;
  const [x, y, z] = umap3.subarray(3 * self, 3 * self + 3);
  const ranked = [];
  for (let i = 0; i < n; i++) {
    if (i === self) continue;
    const d = Math.hypot(umap3[3 * i] - x, umap3[3 * i + 1] - y, umap3[3 * i + 2] - z);
    if (Number.isFinite(d)) ranked.push({ i, d, score: 1 / (1 + d) });
  }
  ranked.sort((a, b) => a.d - b.d || a.i - b.i);
  return results(k, ranked, uuids, started);
}

// The routes, by path: the methods each allows (api.md §1: every GET route also answers HEAD).
const GET = ['GET', 'HEAD'];
const ROUTES = [
  [/^\/api\/current$/, GET, (ctx) => current(ctx.dir, ctx.immich)],
  [/^\/api\/cells$/, ['POST'], (ctx) => cells(ctx.dir, ctx.req, ctx.draw)],
  [/^\/api\/thumb\/([^/]+)$/, GET, (ctx, m) => thumb(ctx.dir, m[1], ctx.url, ctx.headers, ctx.draw)],
  [/^\/api\/video\/([^/]+)$/, GET, (ctx, m) => video(ctx.dir, m[1], ctx.headers)],
  [/^\/api\/search$/, GET, (ctx) => searchRoute(ctx.dir, ctx.url)],
  [/^\/api\/similar\/([^/]+)$/, GET, (ctx, m) => similarRoute(ctx.dir, m[1], ctx.url)],
  [/^\/snapshots\/(.*)$/, GET, (ctx, m) => snapshotFile(ctx.dir, m[1], ctx.headers)],
];

/** Whether a path belongs to the API: `/api`, `/snapshots` and everything under them. */
const isApiPath = (pathname) => /^\/(api|snapshots)(\/|$)/.test(pathname);

/**
 * Answers one request the way api.md §7–§10 and §14 say, or returns null for a path that is not the API's (Vite serves
 * it). `req` needs `method`, `url` and `headers` (lower-case names, as Node gives them); a `POST` also `body` (a
 * Buffer or a string; the middleware reads it). `draw` gives every point with a thumbnail row a picture (drawCell):
 * the dev server's setting. Without it only the fixture's 32 cells exist, as for an API whose cell cache is still
 * filling.
 * @returns {Promise<{status: number, headers: Record<string, string>, body: Buffer} | null>}
 */
export async function handle(req, { dir = fixtureDir(), immich = DEV_IMMICH, draw = false } = {}) {
  const url = req.url ?? '';
  const pathname = url.split('?')[0];
  if (!isApiPath(pathname)) return null;
  for (const [pattern, methods, answer] of ROUTES) {
    const m = pattern.exec(pathname);
    if (!m) continue;
    if (!methods.includes(req.method)) return error('method_not_allowed', { Allow: methods.join(', ') });
    return answer({ dir, immich, draw, req, url, headers: req.headers ?? {} }, m);
  }
  return error('not_found');
}

/**
 * A request body, at most `limit + 1` bytes of it: enough to tell a body over the limit (api.md §11 `too_large`)
 * without keeping it. The rest is read and dropped, so the client is not left writing into a closed socket.
 */
export async function readRequestBody(req, limit = CELLS_BODY_LIMIT) {
  const chunks = [];
  let kept = 0;
  for await (const chunk of req) {
    if (kept > limit) continue;
    chunks.push(chunk);
    kept += chunk.length;
  }
  return Buffer.concat(chunks).subarray(0, limit + 1);
}

/** The connect middleware: `handle`'s answer, without a body for `HEAD`; anything else goes on to Vite. */
export function middleware(options = {}) {
  return (req, res, next) => {
    const pathname = (req.url ?? '').split('?')[0];
    const body = req.method === 'POST' && isApiPath(pathname) ? readRequestBody(req) : Promise.resolve(undefined);
    body
      .then((bytes) => handle({ method: req.method, url: req.url, headers: req.headers, body: bytes }, options))
      .catch((err) => {
        // An unexpected failure answers like the API would (api.md §2 `internal`), not with Vite's HTML error page.
        console.error('fixture API:', err);
        return error('internal');
      })
      .then((out) => {
        if (!out) {
          next();
          return;
        }
        res.statusCode = out.status;
        for (const [name, value] of Object.entries(out.headers)) res.setHeader(name, value);
        res.end(req.method === 'HEAD' ? undefined : out.body);
      });
  };
}

/** The Vite plugin: only in the dev server (`apply: 'serve'`), never in a build. */
export function fixtureApi() {
  return {
    name: 'constellation-fixture-api',
    apply: 'serve',
    configureServer(server) {
      // Added before Vite's own middlewares, so `/api/…` never falls through to the SPA's index.html.
      server.middlewares.use(middleware({ dir: fixtureDir(), draw: true }));
    },
  };
}

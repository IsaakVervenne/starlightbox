// Reader for snapshot format 1 (docs/specs/snapshot.md) as the API serves it (docs/specs/api.md §7).
// readSections and uuidAt are the reference reader of snapshot.md §15; the rest runs the checks that §13.2 marks
// *web* and turns every failure into one error type the UI can show as is.
import { errorText, liveMessage, t } from './i18n.js';

/** The only snapshot format this build reads (snapshot.md §3). */
export const FORMAT = 1;

const DTYPES = {
  float32: [Float32Array, 4],
  int32: [Int32Array, 4],
  uint32: [Uint32Array, 4],
  uint16: [Uint16Array, 2],
  uint8: [Uint8Array, 1],
};

// snapshot.md §4.2: [name, dtype, components, count] per section, in file order. A count of null is checked later,
// against data (rule 6), because the manifest alone cannot say what it must be.
const LAYOUT = {
  'points.bin': [
    ['umap2', 'float32', 2, 'n'],
    ['umap3', 'float32', 3, 'n'],
    ['lat', 'float32', 1, 'n'],
    ['lon', 'float32', 1, 'n'],
    ['aspect', 'float32', 1, 'n'],
    ['date', 'int32', 1, 'n'],
    ['thumbVersion', 'uint32', 1, 'n'],
    ['primaryPerson', 'uint16', 1, 'n'],
    ['city', 'uint16', 1, 'n'],
    ['country', 'uint16', 1, 'n'],
    ['camera', 'uint16', 1, 'n'],
    ['constellation', 'uint16', 1, 'n'],
    ['strength', 'uint8', 1, 'n'],
    ['copies', 'uint8', 1, 'n'],
    ['flags', 'uint8', 1, 'n'],
  ],
  'people.bin': [
    ['offsets', 'uint32', 1, 'n+1'],
    ['indices', 'uint16', 1, null],
  ],
  'ids.bin': [['ids', 'uint8', 16, 'n']],
  'thumbhash.bin': [
    ['offsets', 'uint32', 1, 'n+1'],
    ['bytes', 'uint8', 1, null],
  ],
  'copies.bin': [
    ['folded', 'uint8', 16, 'folded'],
    ['winner', 'uint32', 1, 'folded'],
  ],
};
const FILES = [...Object.keys(LAYOUT), 'captions.json.gz'];

/** The files loadSnapshot downloads, by their key in `sections`. copies.bin only serves the API (snapshot.md §9). */
const LOADED = { points: 'points.bin', people: 'people.bin', ids: 'ids.bin', thumbhash: 'thumbhash.bin' };

/**
 * The texts of the failures that have no api.md code (i18n.js), where they differ from api.js's: the API was not
 * reached, or what it sent is not a snapshot this build can read.
 */
const TEXTS = { network: 'snapshot.network', bad_snapshot: 'snapshot.broken' };

/**
 * Every failure of the reader. `code` is the api.md §2 code when the API sent one, else `network`, `bad_snapshot` or
 * `bad_response`; `message` may be shown as is and follows the language, like api.js ApiError's. `rule` names the
 * failed check in English for the console: never a value from the data (AGENTS.md, Limits).
 */
export class SnapshotError extends Error {
  constructor(code, { sent = null, status = 0, rule = null, retryAfter = null, cause } = {}) {
    super(undefined, cause === undefined ? undefined : { cause });
    liveMessage(this, () => (Object.hasOwn(TEXTS, code) ? t(TEXTS[code]) : (errorText(code, sent) ?? t('error.bad_response'))));
    this.name = 'SnapshotError';
    this.code = code;
    this.status = status;
    this.rule = rule;
    this.retryAfter = retryAfter;
  }
}

const broken = (rule) => new SnapshotError('bad_snapshot', { rule });

/**
 * Checks the byte layout of one `.bin` file against its manifest entry (the file size, the offset rule, no section
 * past the end) and returns one typed-array view per section, by name, without copying (snapshot.md §15).
 * @param {ArrayBuffer} buf
 * @returns {Record<string, ArrayBufferView>}
 */
export function readSections(buf, entry) {
  if (buf.byteLength !== entry.bytes) throw broken('wrong file size');
  const out = {};
  let end = 0;
  for (const s of entry.sections) {
    const [Type, size] = DTYPES[s.dtype] ?? [];
    if (!Type) throw broken('unknown dtype');
    if (s.offset !== ((end + 7) & ~7)) throw broken('bad offset');
    const length = s.count * s.components;
    end = s.offset + length * size;
    if (end > buf.byteLength) throw broken('section past the end');
    out[s.name] = new Type(buf, s.offset, length);
  }
  if (end !== buf.byteLength) throw broken('trailing bytes');
  return out;
}

/** The canonical lower-case UUID of point `i`, from the `ids` section of `ids.bin` (snapshot.md §7). */
export function uuidAt(ids, i) {
  let h = '';
  for (let k = 16 * i; k < 16 * i + 16; k++) h += ids[k].toString(16).padStart(2, '0');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

const isCount = (v) => Number.isInteger(v) && v >= 0;

/**
 * The manifest checks marked *web* in snapshot.md §13.2: `format` (rule 1 and 2) and the file and section table
 * (rule 3). Throws a SnapshotError; returns `n`.
 */
export function checkManifest(manifest) {
  if (manifest?.format !== FORMAT) throw broken('unknown format');
  const { counts, files } = manifest;
  const n = counts?.points;
  if (!Number.isInteger(n) || n < 1 || !isCount(counts.folded)) throw broken('bad counts');
  const expected = { n, 'n+1': n + 1, folded: counts.folded };
  if (typeof files !== 'object' || files === null) throw broken('no file table');
  const names = Object.keys(files);
  if (names.length !== FILES.length || !FILES.every((f) => names.includes(f))) throw broken('wrong file list');
  for (const [file, layout] of Object.entries(LAYOUT)) {
    // `?? {}`: a null entry must fail as a broken snapshot, not as a TypeError from the destructuring.
    const { sections, bytes } = files[file] ?? {};
    if (!Array.isArray(sections) || sections.length !== layout.length) throw broken('wrong sections');
    let end = 0;
    layout.forEach(([name, dtype, components, count], k) => {
      const s = sections[k];
      if (s?.name !== name || s.dtype !== dtype || s.components !== components) throw broken('wrong sections');
      if (!isCount(s.count) || (count !== null && s.count !== expected[count])) throw broken('wrong count');
      if (s.offset !== ((end + 7) & ~7)) throw broken('bad offset');
      end = s.offset + s.count * components * DTYPES[dtype][1];
    });
    if (bytes !== end) throw broken('wrong file size');
  }
  return n;
}

/**
 * Rule 6 of snapshot.md §13.2 for a CSR table (`people.bin`, `thumbhash.bin`): `offsets[0] == 0`, non-decreasing,
 * and `offsets[n]` equals the length of the second section.
 */
export function checkOffsets(offsets, valuesLength) {
  if (offsets[0] !== 0) throw broken('offsets do not start at 0');
  for (let i = 1; i < offsets.length; i++) {
    if (offsets[i] < offsets[i - 1]) throw broken('offsets decrease');
  }
  if (offsets[offsets.length - 1] !== valuesLength) throw broken('offsets do not end at the section length');
}

function goToLogin() {
  // api.md §3.1: after a 401 the client navigates to the login page and comes back to where it was.
  if (typeof location === 'undefined') return;
  location.assign(`/login?next=${encodeURIComponent(location.pathname + location.search)}`);
}

async function errorFrom(res) {
  const retry = Number.parseInt(res.headers.get('Retry-After') ?? '', 10);
  const retryAfter = Number.isFinite(retry) ? retry : null;
  let body = null;
  try {
    body = await res.json();
  } catch {
    // Not the api.md shape (a proxy page, a dev server's 404): handled below.
  }
  const { code, message } = body?.error ?? {};
  if (typeof code === 'string' && typeof message === 'string') {
    return new SnapshotError(code, { sent: message, status: res.status, retryAfter });
  }
  return new SnapshotError('bad_response', {
    status: res.status,
    rule: `HTTP ${res.status} without an error body`,
    retryAfter,
  });
}

async function get(url, { fetch: fetchFn = globalThis.fetch, onUnauthenticated = goToLogin } = {}) {
  let res;
  try {
    res = await fetchFn(url, { credentials: 'same-origin' });
  } catch (cause) {
    throw new SnapshotError('network', { rule: 'fetch failed', cause });
  }
  if (res.status === 401) {
    onUnauthenticated();
    throw new SnapshotError('unauthenticated', { status: 401 });
  }
  if (!res.ok) throw await errorFrom(res);
  return res;
}

async function getJson(url, options) {
  const res = await get(url, options);
  try {
    return await res.json();
  } catch (cause) {
    if (cause instanceof TypeError) {
      throw new SnapshotError('network', { rule: 'body failed', cause });
    }
    throw new SnapshotError('bad_snapshot', { rule: 'not JSON', cause });
  }
}

/** Reads a response body of `expected` bytes into one ArrayBuffer, reporting each chunk to `onChunk`. */
async function readBody(res, expected, onChunk) {
  const reader = res.body?.getReader?.();
  try {
    if (!reader) {
      const buf = await res.arrayBuffer();
      onChunk(buf.byteLength);
      return buf;
    }
    // Stream into one buffer of the size the manifest promises: progress for a slow connection, and no second copy.
    const out = new Uint8Array(expected);
    let at = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (at + value.byteLength > expected) {
        reader.cancel().catch(() => {});
        throw broken('wrong file size');
      }
      out.set(value, at);
      at += value.byteLength;
      onChunk(value.byteLength);
    }
    if (at !== expected) throw broken('wrong file size');
    return out.buffer;
  } catch (cause) {
    if (cause instanceof SnapshotError) throw cause;
    throw new SnapshotError('network', { rule: 'body failed', cause });
  }
}

const VERSION = /^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$/;
const fileUrl = (version, file) => `/snapshots/${encodeURIComponent(version)}/${file}`;

/**
 * Loads the current snapshot as production will: `GET /api/current`, its manifest, then `points.bin`, `people.bin`,
 * `ids.bin` and `thumbhash.bin` in parallel, all through relative URLs.
 *
 * `onProgress({ loaded, total })` reports bytes of the four binaries (total from the manifest) after the manifest and
 * after every chunk. `onUnauthenticated` replaces the navigation to `/login` on a 401 (tests).
 *
 * @returns {Promise<{version: string, versions: string[], immich: string, manifest: object, n: number,
 *   sections: {points: object, people: object, ids: object, thumbhash: object}}>} `sections` holds the typed-array
 *   views of each file by section name (`sections.points.umap2`, `sections.people.offsets`, …).
 * @throws {SnapshotError}
 */
export async function loadSnapshot({ fetch, onProgress = () => {}, onUnauthenticated } = {}) {
  const options = { fetch, onUnauthenticated };
  const current = await getJson('/api/current', options);
  const { version, versions, immich } = current ?? {};
  if (typeof version !== 'string' || !VERSION.test(version)) throw broken('bad current version');
  if (!Array.isArray(versions) || versions[0] !== version || typeof immich !== 'string') {
    throw broken('bad current answer');
  }
  const manifest = await getJson(fileUrl(version, 'manifest.json'), options);
  const n = checkManifest(manifest);
  if (manifest.version !== version) throw broken('manifest of another version');

  const total = Object.values(LOADED).reduce((sum, file) => sum + manifest.files[file].bytes, 0);
  let loaded = 0;
  onProgress({ loaded, total });
  const count = (bytes) => {
    loaded += bytes;
    onProgress({ loaded, total });
  };
  const entries = await Promise.all(
    Object.entries(LOADED).map(async ([key, file]) => {
      const entry = manifest.files[file];
      const res = await get(fileUrl(version, file), options);
      return [key, readSections(await readBody(res, entry.bytes, count), entry)];
    }),
  );
  const sections = Object.fromEntries(entries);
  checkOffsets(sections.people.offsets, sections.people.indices.length);
  checkOffsets(sections.thumbhash.offsets, sections.thumbhash.bytes.length);
  return { version, versions, immich, manifest, n, sections };
}

// One captions download per version for the page's lifetime, keyed by the fetch in use so a test's fake fetch never
// sees another test's cache. A failed load is forgotten, so the next call tries again.
const captionCache = new WeakMap();

/**
 * The captions of `version`: an array of `n` strings or nulls, in point order. Fetched once per version (snapshot.md
 * §10: loaded after first paint); the browser undoes the gzip because the API sends `Content-Encoding: gzip`.
 * @returns {Promise<(string|null)[]>}
 * @throws {SnapshotError}
 */
export function loadCaptions(version, n, { fetch = globalThis.fetch, onUnauthenticated } = {}) {
  let byVersion = captionCache.get(fetch);
  if (!byVersion) captionCache.set(fetch, (byVersion = new Map()));
  let promise = byVersion.get(version);
  if (!promise) {
    promise = getJson(fileUrl(version, 'captions.json.gz'), { fetch, onUnauthenticated }).then((captions) => {
      // Rule 12 (web): the length. The gzip size and hash in the manifest describe bytes the browser never sees.
      if (!Array.isArray(captions) || captions.length !== n) throw broken('captions of the wrong length');
      return captions;
    });
    promise.catch(() => {
      if (byVersion.get(version) === promise) byVersion.delete(version);
    });
    byVersion.set(version, promise);
  }
  return promise;
}

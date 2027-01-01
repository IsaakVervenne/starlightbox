import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  readlinkSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { Readable } from 'node:stream';
import { fileURLToPath } from 'node:url';
import { gunzipSync, inflateSync } from 'node:zlib';
import { afterAll, describe, expect, it, vi } from 'vitest';
import { CELL, readCells } from '../src/lib/cells.js';
import { readSections, uuidAt } from '../src/lib/snapshot.js';
import {
  DEFAULT_FIXTURE_DIR,
  SWATCHES,
  VIDEO_FILE,
  fixtureApi,
  fixtureDir,
  handle,
  middleware,
  readRequestBody,
} from './fixtureApi.js';

// No test here starts a server or opens a socket: the handler and the middleware get fake requests.
const WEB = fileURLToPath(new URL('../', import.meta.url));
const REPO = path.resolve(WEB, '..');
const DIR = path.join(REPO, 'fixtures/snapshot-2000');
const VERSION = readlinkSync(path.join(DIR, 'current'));
const FILES = [
  'manifest.json',
  'points.bin',
  'people.bin',
  'ids.bin',
  'thumbhash.bin',
  'copies.bin',
  'captions.json.gz',
];
const IMMUTABLE = 'private, max-age=31536000, immutable';
const SECURITY = { 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY' };

const get = (url, extra = {}) => handle({ method: 'GET', url, headers: {}, ...extra }, { dir: DIR });
const parse = (out) => JSON.parse(out.body.toString('utf8'));

function expectError(out, status, code) {
  expect(out.status).toBe(status);
  expect(out.headers).toMatchObject({ 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...SECURITY });
  const body = parse(out);
  // api.md §2: exactly { error: { code, message } }, the message a Dutch sentence.
  expect(Object.keys(body)).toEqual(['error']);
  expect(Object.keys(body.error).sort()).toEqual(['code', 'message']);
  expect(body.error.code).toBe(code);
  expect(body.error.message).toMatch(/^[A-Z].+\.$/);
  expect(out.headers['Content-Length']).toBe(String(out.body.length));
}

describe('GET /api/current', () => {
  it('names the current version, its manifest, the served versions and the dev Immich URL', async () => {
    const out = await get('/api/current');
    expect(out.status).toBe(200);
    expect(out.headers).toMatchObject({ 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...SECURITY });
    expect(parse(out)).toEqual({
      version: VERSION,
      manifest: `/snapshots/${VERSION}/manifest.json`,
      versions: [VERSION],
      immich: 'http://immich.invalid',
    });
  });

  it('answers 503 no_snapshot with Retry-After: 60 when the folder has no current', async () => {
    const out = await handle({ method: 'GET', url: '/api/current', headers: {} }, { dir: path.join(DIR, 'nope') });
    expectError(out, 503, 'no_snapshot');
    expect(out.headers['Retry-After']).toBe('60');
  });

  it('answers 405 with an Allow header for another method', async () => {
    const out = await handle({ method: 'POST', url: '/api/current', headers: {} }, { dir: DIR });
    expectError(out, 405, 'method_not_allowed');
    expect(out.headers.Allow).toBe('GET, HEAD');
  });
});

describe('GET /snapshots/{version}/{file}', () => {
  for (const file of FILES) {
    it(`serves ${file} with the api.md §7.1 headers`, async () => {
      const bytes = readFileSync(path.join(DIR, VERSION, file));
      const out = await get(`/snapshots/${VERSION}/${file}`);
      expect(out.status).toBe(200);
      expect(Buffer.compare(out.body, bytes)).toBe(0);
      const type = file.endsWith('.bin') ? 'application/octet-stream' : 'application/json';
      expect(out.headers).toMatchObject({
        'Content-Type': type,
        'Cache-Control': IMMUTABLE,
        'Content-Length': String(bytes.length),
        ...SECURITY,
      });
      expect(out.headers.ETag).toMatch(/^"[0-9a-f]{32}"$/);
      // Only the captions are gzip on disk; the browser undoes it because of this header (snapshot.md §10).
      if (file === 'captions.json.gz') expect(out.headers['Content-Encoding']).toBe('gzip');
      else expect(out.headers).not.toHaveProperty('Content-Encoding');
    });
  }

  it('answers 304 to a matching If-None-Match', async () => {
    const { headers } = await get(`/snapshots/${VERSION}/points.bin`);
    const out = await get(`/snapshots/${VERSION}/points.bin`, { headers: { 'if-none-match': `"x", ${headers.ETag}` } });
    expect(out.status).toBe(304);
    expect(out.body).toHaveLength(0);
    expect(out.headers).toMatchObject({ ETag: headers.ETag, 'Cache-Control': IMMUTABLE });
    expect((await get(`/snapshots/${VERSION}/points.bin`, { headers: { 'if-none-match': '"x"' } })).status).toBe(200);
  });

  it('answers 404 snapshot_gone for an unknown or malformed version', async () => {
    expectError(await get('/snapshots/20991231T235959Z-abcdef/manifest.json'), 404, 'snapshot_gone');
    expectError(await get('/snapshots/latest/manifest.json'), 404, 'snapshot_gone');
    expectError(await get('/snapshots/cell-cache/manifest.json'), 404, 'snapshot_gone');
  });

  it('answers 404 not_found for a file that is not in the manifest', async () => {
    expectError(await get(`/snapshots/${VERSION}/README.md`), 404, 'not_found');
    expectError(await get(`/snapshots/${VERSION}/files`), 404, 'not_found');
    expectError(await get(`/snapshots/${VERSION}/`), 404, 'not_found');
    expectError(await get(`/snapshots/${VERSION}`), 404, 'not_found');
  });

  it('answers 404 not_found for a path with .. or an extra /, encoded or not', async () => {
    for (const url of [
      `/snapshots/${VERSION}/..`,
      `/snapshots/${VERSION}/../current`,
      `/snapshots/${VERSION}/%2e%2e`,
      `/snapshots/${VERSION}/..%2FREADME.md`,
      `/snapshots/${VERSION}/sub/points.bin`,
      `/snapshots/${VERSION}/sub%2Fpoints.bin`,
      '/snapshots/../README.md',
      `/snapshots/..%2F${VERSION}/points.bin`,
      `/snapshots/${VERSION}/%E0%A4%A`,
      `/snapshots/${VERSION}/%2E%2E%2Fcurrent`,
      `/snapshots/%2e%2e/${VERSION}`,
      `/snapshots/${VERSION}/..%5C..%5Cetc`,
    ]) {
      expectError(await get(url), 404, 'not_found');
    }
  });

  it('answers 404 not_found for a NUL byte in the file name', async () => {
    for (const file of ['%00', 'points.bin%00', '%00..']) {
      expectError(await get(`/snapshots/${VERSION}/${file}`), 404, 'not_found');
    }
  });

  it('answers 405 for a POST', async () => {
    const out = await handle({ method: 'POST', url: `/snapshots/${VERSION}/ids.bin`, headers: {} }, { dir: DIR });
    expectError(out, 405, 'method_not_allowed');
  });
});

describe('other paths', () => {
  it('answers 404 not_found for any other /api/ path, and for /api and /snapshots themselves', async () => {
    for (const url of [
      '/api',
      '/api?x=1',
      '/snapshots',
      '/api/',
      '/api/nope',
      '/api/current/x',
      '/api/cells/x',
      '/api/thumb',
      '/api/thumb/',
      '/api/thumb/a/b',
      '/api/search/x',
      '/api/similar',
      '/api/similar/a/b',
    ]) {
      expectError(await get(url), 404, 'not_found');
    }
  });

  it('leaves every path outside /api and /snapshots to Vite', async () => {
    for (const url of ['/', '/index.html', '/src/main.jsx', '/apiary', '/snapshotsx', '/login']) {
      expect(await get(url)).toBeNull();
    }
  });
});

describe('the served versions (snapshot.md §2.4)', () => {
  const tmp = mkdtempSync(path.join(tmpdir(), 'fixture-api-'));
  afterAll(() => rmSync(tmp, { recursive: true, force: true }));

  const version = (name, format = 1) => {
    mkdirSync(path.join(tmp, name));
    writeFileSync(path.join(tmp, name, 'manifest.json'), JSON.stringify({ format, version: name, files: {} }));
  };

  it("lists current's target first, then the newest 2 others that are format 1", async () => {
    // current points at an older version (a rollback); a .tmp build and a format 2 folder never count.
    version('20261201T000000Z-000001');
    version('20261202T000000Z-000002');
    version('20261203T000000Z-000003');
    version('20261204T000000Z-000004');
    version('20261205T000000Z-000005', 2);
    mkdirSync(path.join(tmp, '20261206T000000Z-000006.tmp'));
    symlinkSync('20261202T000000Z-000002', path.join(tmp, 'current'));
    const out = await handle({ method: 'GET', url: '/api/current', headers: {} }, { dir: tmp });
    expect(parse(out).versions).toEqual([
      '20261202T000000Z-000002',
      '20261204T000000Z-000004',
      '20261203T000000Z-000003',
    ]);
    // The oldest one is no longer served.
    const gone = await handle({ method: 'GET', url: '/snapshots/20261201T000000Z-000001/manifest.json' }, { dir: tmp });
    expectError(gone, 404, 'snapshot_gone');
  });
});

describe('the middleware', () => {
  function fakeRes() {
    const res = { statusCode: 0, headers: {}, ended: false, body: undefined };
    res.setHeader = (name, value) => (res.headers[name] = value);
    res.end = (body) => {
      res.ended = true;
      res.body = body;
    };
    return res;
  }

  async function run(req) {
    const res = fakeRes();
    const next = vi.fn();
    middleware({ dir: DIR })({ headers: {}, ...req }, res, next);
    await vi.waitFor(() => expect(res.ended || next.mock.calls.length > 0).toBe(true));
    return { res, next };
  }

  it('answers HEAD with the GET headers and no body', async () => {
    const { res } = await run({ method: 'HEAD', url: `/snapshots/${VERSION}/captions.json.gz` });
    expect(res.statusCode).toBe(200);
    expect(res.body).toBeUndefined();
    const size = readFileSync(path.join(DIR, VERSION, 'captions.json.gz')).length;
    expect(res.headers).toMatchObject({
      'Content-Length': String(size),
      'Content-Encoding': 'gzip',
      'Content-Type': 'application/json',
      'Cache-Control': IMMUTABLE,
    });
    const current = await run({ method: 'HEAD', url: '/api/current' });
    expect(current.res.statusCode).toBe(200);
    expect(current.res.body).toBeUndefined();
    expect(current.res.headers['Cache-Control']).toBe('no-store');
  });

  it('writes a GET answer and passes other paths on', async () => {
    const { res, next } = await run({ method: 'GET', url: `/snapshots/${VERSION}/ids.bin` });
    expect(res.statusCode).toBe(200);
    expect(res.body).toHaveLength(32000);
    expect(next).not.toHaveBeenCalled();
    const other = await run({ method: 'GET', url: '/src/main.jsx' });
    expect(other.next).toHaveBeenCalledTimes(1);
    expect(other.res.ended).toBe(false);
  });
});

describe('fixtureDir and the plugin', () => {
  it('takes STARLIGHTBOX_FIXTURE_DIR from the repository root, fixtures/snapshot-2000 by default', () => {
    expect(DEFAULT_FIXTURE_DIR).toBe('fixtures/snapshot-2000');
    expect(fixtureDir({})).toBe(DIR);
    expect(fixtureDir({ CONSTELLATION_FIXTURE_DIR: 'big/snap' })).toBe(path.join(REPO, 'big/snap'));
    expect(fixtureDir({ STARLIGHTBOX_FIXTURE_DIR: '/srv/snap', CONSTELLATION_FIXTURE_DIR: 'old' })).toBe('/srv/snap');
    expect(fixtureDir({ STARLIGHTBOX_FIXTURE_DIR: '', CONSTELLATION_FIXTURE_DIR: '/old' })).toBe('/old');
  });

  it('applies to the dev server only', () => {
    expect(fixtureApi()).toMatchObject({ name: 'constellation-fixture-api', apply: 'serve' });
  });
});

describe('vite build', () => {
  const out = mkdtempSync(path.join(tmpdir(), 'web-dist-'));
  afterAll(() => rmSync(out, { recursive: true, force: true }));

  function filesIn(dir) {
    return readdirSync(dir, { withFileTypes: true, recursive: true })
      .filter((e) => e.isFile())
      .map((e) => path.join(e.parentPath, e.name));
  }
  const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex');

  it('ships neither the plugin nor fixture data', () => {
    // The real `npm run build` (same config, same mode), only into a temporary folder instead of web/dist/.
    const env = Object.fromEntries(
      Object.entries(process.env).filter(([k]) => k !== 'NODE_ENV' && !k.startsWith('VITEST')),
    );
    const vite = path.join(WEB, 'node_modules/vite/bin/vite.js');
    execFileSync(process.execPath, [vite, 'build', '--outDir', out, '--emptyOutDir'], { cwd: WEB, env, stdio: 'pipe' });
    expect(readFileSync(path.join(out, 'index.html'), 'utf8')).toContain('<title>Starlightbox</title>');
    const built = filesIn(out);
    expect(built.some((f) => f.endsWith('.html'))).toBe(true);
    expect(built.some((f) => f.endsWith('.webm'))).toBe(false); // the dev server's video (dev/video.webm)

    const fixtures = filesIn(path.join(REPO, 'fixtures'));
    const fixtureNames = new Set(fixtures.map((f) => path.basename(f)));
    const fixtureHashes = new Set(fixtures.map(sha));
    const banned = ['fixtureApi', 'constellation-fixture-api', 'immich.invalid', 'snapshot-2000', VERSION, '/api/searches', 'demo-label'];
    for (const file of built) {
      expect(fixtureNames.has(path.basename(file)), path.basename(file)).toBe(false);
      expect(fixtureHashes.has(sha(file)), path.basename(file)).toBe(false);
      const text = readFileSync(file, 'latin1');
      for (const word of banned) expect(text.includes(word), `${word} in ${path.basename(file)}`).toBe(false);
    }
  }, 120_000);
});

// ---- api.md §8–§10 ------------------------------------------------------------------------------------------------

function sectionsOf(name) {
  const manifest = JSON.parse(readFileSync(path.join(DIR, VERSION, 'manifest.json'), 'utf8'));
  const b = readFileSync(path.join(DIR, VERSION, name));
  return readSections(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength), manifest.files[name]);
}
const { thumbVersion, umap3, aspect, flags } = sectionsOf('points.bin');
const { ids } = sectionsOf('ids.bin');
const N = thumbVersion.length;
const UUIDS = Array.from({ length: N }, (_, i) => uuidAt(ids, i));
const CELLS = new Set(readdirSync(path.join(DIR, 'cell-cache')).map((f) => f.replace(/\.webp$/, '')));
const WITH_CELL = UUIDS.findIndex((u) => CELLS.has(u));
const NO_THUMB = UUIDS.findIndex((u, i) => thumbVersion[i] === 0 && !CELLS.has(u));
const NO_CELL = UUIDS.findIndex((u, i) => thumbVersion[i] !== 0 && !CELLS.has(u));
const STRANGER = '00000000-0000-4000-8000-000000000000';
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

const JSON_TYPE = { 'content-type': 'application/json' };
const postCells = (body, headers = JSON_TYPE, dir = DIR) =>
  handle(
    { method: 'POST', url: '/api/cells', headers, body: typeof body === 'string' ? body : JSON.stringify(body) },
    { dir },
  );
const toArrayBuffer = (b) => b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);

describe('POST /api/cells', () => {
  it('has the fixture points these tests need', () => {
    expect([WITH_CELL, NO_THUMB, NO_CELL].every((i) => i >= 0)).toBe(true);
  });

  it('answers the §8.2 body: cells from cell-cache, none for thumbVersion 0, pending for the rest', async () => {
    const indices = [NO_CELL, WITH_CELL, NO_THUMB];
    const out = await postCells({ version: VERSION, indices });
    expect(out.status).toBe(200);
    expect(out.headers).toMatchObject({
      'Content-Type': 'application/octet-stream',
      'Cache-Control': 'no-store',
      'Content-Length': String(out.body.length),
      ...SECURITY,
    });
    const records = readCells(toArrayBuffer(out.body), indices);
    expect(records.map((r) => r.status)).toEqual([CELL.PENDING, CELL.OK, CELL.NONE]);
    const cell = readFileSync(path.join(DIR, 'cell-cache', `${UUIDS[WITH_CELL]}.webp`));
    expect(Buffer.compare(Buffer.from(records[1].bytes), cell)).toBe(0);
  });

  it('answers all 32 cells of the fixture in one request, in request order', async () => {
    const indices = UUIDS.map((u, i) => (CELLS.has(u) ? i : -1))
      .filter((i) => i >= 0)
      .reverse();
    expect(indices).toHaveLength(32);
    const out = await postCells({ version: VERSION, indices });
    const records = readCells(toArrayBuffer(out.body), indices);
    expect(records.every((r) => r.status === CELL.OK && r.bytes.length > 0)).toBe(true);
  });

  it('accepts 256 indices, a charset parameter, an upper-case media type and its own Origin', async () => {
    const indices = Array.from({ length: 256 }, (_, i) => N - 1 - i);
    const headers = { 'content-type': 'Application/JSON; charset=utf-8', origin: 'http://localhost:5173', host: 'localhost:5173' };
    const out = await postCells({ indices, version: VERSION }, headers);
    expect(out.status).toBe(200);
    expect(readCells(toArrayBuffer(out.body), indices)).toHaveLength(256);
  });

  it('refuses another origin with 403 bad_origin (api.md §3.5)', async () => {
    const headers = { ...JSON_TYPE, origin: 'http://evil.invalid', host: 'localhost:5173' };
    expectError(await postCells({ version: VERSION, indices: [0] }, headers), 403, 'bad_origin');
    const https = { ...JSON_TYPE, origin: 'https://localhost:5173', host: 'localhost:5173' };
    expectError(await postCells({ version: VERSION, indices: [0] }, https), 403, 'bad_origin');
  });

  it('refuses another media type with 415 bad_content_type', async () => {
    for (const headers of [{}, { 'content-type': 'text/plain' }, { 'content-type': 'application/jsonx' }]) {
      expectError(await postCells({ version: VERSION, indices: [0] }, headers), 415, 'bad_content_type');
    }
  });

  it('refuses a body over 16 KiB with 413 too_large', async () => {
    const big = JSON.stringify({ version: VERSION, indices: [0] }).padEnd(16 * 1024 + 1, ' ');
    expectError(await postCells(big), 413, 'too_large');
    // Exactly 16 KiB is still allowed.
    expect((await postCells(big.slice(0, 16 * 1024))).status).toBe(200);
  });

  it('answers 503 no_snapshot without a current version', async () => {
    const out = await postCells({ version: VERSION, indices: [0] }, JSON_TYPE, path.join(DIR, 'nope'));
    expectError(out, 503, 'no_snapshot');
  });

  it('answers 400 bad_request for every malformed body of api.md §8.1', async () => {
    for (const body of [
      'not json',
      '',
      'null',
      '[]',
      '"x"',
      JSON.stringify({ version: VERSION }),
      JSON.stringify({ indices: [0] }),
      JSON.stringify({ version: VERSION, indices: [0], extra: 1 }),
      JSON.stringify({ version: 7, indices: [0] }),
      JSON.stringify({ version: VERSION, indices: 0 }),
      JSON.stringify({ version: VERSION, indices: [] }),
      JSON.stringify({ version: VERSION, indices: [true] }),
      JSON.stringify({ version: VERSION, indices: ['7'] }),
      JSON.stringify({ version: VERSION, indices: [1.5] }),
      JSON.stringify({ version: VERSION, indices: [null] }),
      `{"version": "${VERSION}", "indices": [7.0]}`,
      `{"version": "${VERSION}", "indices": [7e0]}`,
      `{"version": "${VERSION}", "indices": [1, 2E1]}`,
    ]) {
      expectError(await postCells(body), 400, 'bad_request');
    }
  });

  it('answers 400 too_many_indices for 257', async () => {
    const indices = Array.from({ length: 257 }, (_, i) => i);
    expectError(await postCells({ version: VERSION, indices }), 400, 'too_many_indices');
  });

  it('answers 404 snapshot_gone for a version it does not serve', async () => {
    for (const version of ['20991231T235959Z-abcdef', 'latest', '', `${VERSION}x`]) {
      expectError(await postCells({ version, indices: [0] }), 404, 'snapshot_gone');
    }
  });

  it('answers 400 bad_index for an index out of range or repeated', async () => {
    for (const indices of [[N], [-1], [0, N + 5], [3, 4, 3], [2 ** 32]]) {
      expectError(await postCells({ version: VERSION, indices }), 400, 'bad_index');
    }
  });

  it('answers 405 to a GET with Allow: POST', async () => {
    const out = await get('/api/cells');
    expectError(out, 405, 'method_not_allowed');
    expect(out.headers.Allow).toBe('POST');
  });
});

describe('GET /api/thumb/{uuid}', () => {
  const thumbUrl = (i, query) => `/api/thumb/${UUIDS[i]}?${query}`;

  it("serves the point's cell for both sizes, with the api.md §9 headers and 304", async () => {
    const cell = readFileSync(path.join(DIR, 'cell-cache', `${UUIDS[WITH_CELL]}.webp`));
    for (const query of [`v=${thumbVersion[WITH_CELL]}`, `size=thumbnail&v=1`, `size=preview&v=4294967295`]) {
      const out = await get(thumbUrl(WITH_CELL, query));
      expect(out.status).toBe(200);
      expect(Buffer.compare(out.body, cell)).toBe(0);
      expect(out.headers).toMatchObject({
        'Content-Type': 'image/webp',
        'Cache-Control': IMMUTABLE,
        'Content-Length': String(cell.length),
        ...SECURITY,
      });
      const again = await get(thumbUrl(WITH_CELL, query), { headers: { 'if-none-match': out.headers.ETag } });
      expect(again.status).toBe(304);
    }
  });

  it('accepts an upper-case UUID', async () => {
    const out = await get(`/api/thumb/${UUIDS[WITH_CELL].toUpperCase()}?v=1`);
    expect(out.status).toBe(200);
  });

  it('answers 400 bad_size and bad_version', async () => {
    for (const size of ['original', '', 'THUMBNAIL']) {
      expectError(await get(thumbUrl(WITH_CELL, `size=${size}&v=1`)), 400, 'bad_size');
    }
    for (const query of ['', 'v=', 'v=x', 'v=-1', 'v=1.0', 'v=4294967296', 'v=1e3', 'size=preview']) {
      expectError(await get(thumbUrl(WITH_CELL, query)), 400, 'bad_version');
    }
  });

  it('answers 404 unknown_asset for an id outside the snapshot or not a UUID', async () => {
    for (const id of [STRANGER, 'abc', '..', '%2e%2e', `${UUIDS[0]}x`, '%E0%A4%A']) {
      expectError(await get(`/api/thumb/${id}?v=1`), 404, 'unknown_asset');
    }
  });

  it('answers like the API without Immich for a point without a cell', async () => {
    expectError(await get(thumbUrl(NO_THUMB, 'v=1')), 404, 'asset_gone');
    const out = await get(thumbUrl(NO_CELL, `v=${thumbVersion[NO_CELL]}`));
    expectError(out, 502, 'immich_unavailable');
    expect(out.headers['Retry-After']).toBe('30');
  });

  it('answers 405 to a POST with Allow: GET, HEAD', async () => {
    const out = await handle({ method: 'POST', url: thumbUrl(WITH_CELL, 'v=1'), headers: {} }, { dir: DIR });
    expectError(out, 405, 'method_not_allowed');
    expect(out.headers.Allow).toBe('GET, HEAD');
  });
});

describe('GET /api/video/{uuid}', () => {
  const FILM = readFileSync(VIDEO_FILE);
  const url = `/api/video/${UUIDS[flags.findIndex((f) => f & 1)]}`;
  const ask = (range) => get(url, { headers: { range } });

  it('serves the synthetic video whole, with the api.md §14 headers', async () => {
    const out = await get(url);
    expect(out.status).toBe(200);
    expect(Buffer.compare(out.body, FILM)).toBe(0);
    expect(out.headers).toEqual({
      ...SECURITY,
      'Accept-Ranges': 'bytes',
      'Cache-Control': 'no-store',
      'Content-Length': String(FILM.length),
      'Content-Type': 'video/webm',
    });
    // Two ranges, or another unit: the whole file, as the API answers.
    for (const range of ['bytes=0-1,5-9', 'items=0-1', 'bytes=-', '']) expect((await ask(range)).status).toBe(200);
  });

  it('answers a range with 206, and 416 past the end', async () => {
    const size = FILM.length;
    for (const [range, start, end] of [
      ['bytes=0-0', 0, 0],
      ['bytes=100-', 100, size - 1],
      [`bytes=5-${size + 9}`, 5, size - 1],
      ['bytes=-7', size - 7, size - 1],
      [`bytes=-${size + 7}`, 0, size - 1],
    ]) {
      const out = await ask(range);
      expect([range, out.status]).toEqual([range, 206]);
      expect(out.headers['Content-Range']).toBe(`bytes ${start}-${end}/${size}`);
      expect(out.headers['Content-Length']).toBe(String(end - start + 1));
      expect(Buffer.compare(out.body, FILM.subarray(start, end + 1))).toBe(0);
    }
    const past = await ask(`bytes=${size}-`);
    expect([past.status, past.headers['Content-Range'], past.body.length]).toEqual([416, `bytes */${size}`, 0]);
  });

  it('answers 404 unknown_asset for a photo or an id outside the snapshot', async () => {
    const photo = UUIDS[flags.findIndex((f) => !(f & 1))];
    for (const id of [photo, STRANGER, 'abc', '%E0%A4%A']) expectError(await get(`/api/video/${id}`), 404, 'unknown_asset');
  });
});

describe('the dev server\'s drawn cells', () => {
  const drawn = (method, url, body) => handle({ method, url, headers: JSON_TYPE, body: body && JSON.stringify(body) }, { dir: DIR, draw: true });

  it('gives a point without a cell a PNG of its aspect ratio with the swatches; the rest answers as without it', async () => {
    const indices = [NO_CELL, WITH_CELL, NO_THUMB];
    const out = await drawn('POST', '/api/cells', { version: VERSION, indices });
    const records = readCells(toArrayBuffer(out.body), indices);
    expect(records.map((r) => r.status)).toEqual([CELL.OK, CELL.OK, CELL.NONE]);
    const cell = readFileSync(path.join(DIR, 'cell-cache', `${UUIDS[WITH_CELL]}.webp`));
    expect(Buffer.compare(Buffer.from(records[1].bytes), cell)).toBe(0);

    const image = Buffer.from(records[0].bytes);
    expect(image.subarray(1, 4).toString('latin1')).toBe('PNG');
    const [w, h] = [image.readUInt32BE(16), image.readUInt32BE(20)];
    expect(Math.max(w, h)).toBe(128);
    expect(Math.abs(w / h - aspect[NO_CELL])).toBeLessThan(0.02);
    const length = image.readUInt32BE(33); // IDAT, right after the header chunk
    const raw = inflateSync(image.subarray(41, 41 + length));
    const pixel = (x, y) => [...raw.subarray(y * (1 + w * 3) + 1 + x * 3).subarray(0, 3)];
    expect(pixel(10, 10)).toEqual([255, 255, 255]); // the F
    SWATCHES.forEach((rgb, k) => expect(pixel(15 + 14 * k, h - 12)).toEqual(rgb));

    const thumb = await drawn('GET', `/api/thumb/${UUIDS[NO_CELL]}?v=1`);
    expect(thumb.headers['Content-Type']).toBe('image/png');
    expect(Buffer.compare(thumb.body, image)).toBe(0);
    expectError(await drawn('GET', `/api/thumb/${UUIDS[NO_THUMB]}?v=1`), 404, 'asset_gone');
  });
});

/** The api.md §10.1 shape, checked strictly. */
function expectResults(out, k) {
  expect(out.status).toBe(200);
  expect(out.headers).toMatchObject({ 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...SECURITY });
  expect(out.headers['Server-Timing']).toMatch(/^db;dur=[0-9.]+$/);
  const body = parse(out);
  expect(Object.keys(body).sort()).toEqual(['k', 'results']);
  expect(body.k).toBe(k);
  expect(body.results.length).toBeLessThanOrEqual(k);
  for (const r of body.results) {
    expect(Object.keys(r).sort()).toEqual(['id', 'score']);
    expect(r.id).toMatch(UUID);
    expect(r.score).toBeGreaterThanOrEqual(-1);
    expect(r.score).toBeLessThanOrEqual(1);
    expect(Math.round(r.score * 1e4) / 1e4).toBe(r.score);
  }
  const scores = body.results.map((r) => r.score);
  expect(scores).toEqual([...scores].sort((a, b) => b - a));
  return body.results;
}

describe('GET /api/search', () => {
  const captions = JSON.parse(gunzipSync(readFileSync(path.join(DIR, VERSION, 'captions.json.gz'))).toString('utf8'));
  const words = (text) => new Set(text.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? []);

  it('ranks captions by the words they share with q, deterministically', async () => {
    const q = 'Dog on the beach';
    const results = expectResults(await get(`/api/search?q=${encodeURIComponent(q)}&k=20`), 20);
    expect(results).toHaveLength(20);
    // Recomputed here: the cosine of the two word sets, ties by point order.
    const asked = words(q);
    const expected = captions
      .map((c, i) => {
        if (typeof c !== 'string') return null;
        const own = words(c);
        const shared = [...asked].filter((w) => own.has(w)).length;
        return shared ? { i, score: shared / Math.sqrt(asked.size * own.size) } : null;
      })
      .filter(Boolean)
      .sort((a, b) => b.score - a.score || a.i - b.i)
      .slice(0, 20);
    expect(results.map((r) => r.id)).toEqual(expected.map((e) => UUIDS[e.i]));
    expect(parse(await get(`/api/search?q=${encodeURIComponent(q)}&k=20`)).results).toEqual(results);
  });

  it('uses k = 50 by default and answers an empty list when nothing matches', async () => {
    expectResults(await get('/api/search?q=the'), 50);
    expect(expectResults(await get('/api/search?q=zzzzqqq'), 50)).toEqual([]);
  });

  it('keeps the query out of Server-Timing', async () => {
    const out = await get('/api/search?q=beach');
    expect(out.headers['Server-Timing']).not.toContain('beach');
  });

  it('answers 400 bad_query outside 1 to 200 characters after trimming', async () => {
    for (const q of [null, '', '   ', '%20%09', 'x'.repeat(201)]) {
      const url = q === null ? '/api/search' : `/api/search?q=${q}`;
      expectError(await get(url), 400, 'bad_query');
    }
    // 200 characters is fine, counted as characters, not UTF-16 units.
    expectResults(await get(`/api/search?q=${encodeURIComponent('😀'.repeat(200))}`), 50);
    expectResults(await get(`/api/search?q=${encodeURIComponent(` ${'x'.repeat(200)} `)}`), 50);
  });

  it('answers 400 bad_k outside 1 to 500', async () => {
    for (const k of ['0', '501', '-1', '1.5', 'x', '', '1e2']) {
      expectError(await get(`/api/search?q=beach&k=${k}`), 400, 'bad_k');
    }
    expectResults(await get('/api/search?q=beach&k=500'), 500);
    expectResults(await get('/api/search?q=beach&k=1'), 1);
  });
});

describe('GET /api/similar/{uuid}', () => {
  it('answers the nearest points by umap3 distance, the point itself left out', async () => {
    const self = WITH_CELL;
    const results = expectResults(await get(`/api/similar/${UUIDS[self]}?k=10`), 10);
    expect(results).toHaveLength(10);
    const dist = (i) =>
      Math.hypot(umap3[3 * i] - umap3[3 * self], umap3[3 * i + 1] - umap3[3 * self + 1], umap3[3 * i + 2] - umap3[3 * self + 2]);
    const expected = [...Array(N).keys()]
      .filter((i) => i !== self)
      .sort((a, b) => dist(a) - dist(b) || a - b)
      .slice(0, 10);
    expect(results.map((r) => r.id)).toEqual(expected.map((i) => UUIDS[i]));
    expect(results.some((r) => r.id === UUIDS[self])).toBe(false);
  });

  it('uses k = 50 by default and accepts an upper-case UUID', async () => {
    expect(expectResults(await get(`/api/similar/${UUIDS[0].toUpperCase()}`), 50)).toHaveLength(50);
  });

  it('answers 404 unknown_asset and 400 bad_k', async () => {
    for (const id of [STRANGER, 'abc']) expectError(await get(`/api/similar/${id}`), 404, 'unknown_asset');
    for (const k of ['0', '501', 'x']) expectError(await get(`/api/similar/${UUIDS[0]}?k=${k}`), 400, 'bad_k');
  });
});

describe('the middleware with a request body', () => {
  /** A request as Node gives it: a readable stream with method, url and headers, and no socket. */
  function streamRequest(method, url, headers, chunks) {
    return Object.assign(Readable.from(chunks), { method, url, headers });
  }

  async function run(req) {
    const res = { statusCode: 0, headers: {}, ended: false };
    res.setHeader = (name, value) => (res.headers[name] = value);
    res.end = (body) => Object.assign(res, { ended: true, body });
    const next = vi.fn();
    middleware({ dir: DIR })(req, res, next);
    await vi.waitFor(() => expect(res.ended || next.mock.calls.length > 0).toBe(true));
    return res;
  }

  it('reads a POST body in chunks and answers /api/cells', async () => {
    const text = JSON.stringify({ version: VERSION, indices: [WITH_CELL, NO_THUMB] });
    const half = Math.floor(text.length / 2);
    const res = await run(
      streamRequest('POST', '/api/cells', JSON_TYPE, [Buffer.from(text.slice(0, half)), Buffer.from(text.slice(half))]),
    );
    expect(res.statusCode).toBe(200);
    const records = readCells(toArrayBuffer(res.body), [WITH_CELL, NO_THUMB]);
    expect(records.map((r) => r.status)).toEqual([CELL.OK, CELL.NONE]);
  });

  it('answers 413 to a body over 16 KiB without keeping it', async () => {
    const chunks = Array.from({ length: 40 }, () => Buffer.alloc(1024, 0x20));
    const res = await run(streamRequest('POST', '/api/cells', JSON_TYPE, chunks));
    expect(res.statusCode).toBe(413);
    expect(JSON.parse(res.body.toString('utf8')).error.code).toBe('too_large');
    expect((await readRequestBody(Readable.from(chunks), 16 * 1024)).length).toBe(16 * 1024 + 1);
  });

  it('answers HEAD on the search route without a body', async () => {
    const res = await run(streamRequest('HEAD', '/api/search?q=beach', {}, []));
    expect(res.statusCode).toBe(200);
    expect(res.body).toBeUndefined();
  });
});

import { readdirSync, readFileSync, readlinkSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { gunzipSync } from 'node:zlib';
import { describe, expect, it, vi } from 'vitest';
import { setLanguage } from './i18n.js';
import { handle } from '../../dev/fixtureApi.js';
import {
  checkManifest,
  checkOffsets,
  loadCaptions,
  loadSnapshot,
  readSections,
  SnapshotError,
  uuidAt,
} from './snapshot.js';

// The Dutch texts, word for word; i18n.test.js covers English.
setLanguage('nl');

// The committed synthetic fixture (fixtures/snapshot-2000/README.md): 2,000 points, 32 cells.
const FIXTURE = new URL('../../../fixtures/snapshot-2000/', import.meta.url);
const DIR = fileURLToPath(FIXTURE);
const VERSION = readlinkSync(new URL('current', FIXTURE));
const MANIFEST = JSON.parse(readFileSync(new URL(`${VERSION}/manifest.json`, FIXTURE), 'utf8'));
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** A file of the fixture as its own ArrayBuffer (a small Buffer can share Node's pool). */
function bytesOf(name) {
  const b = readFileSync(new URL(`${VERSION}/${name}`, FIXTURE));
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
}

const copy = (value) => structuredClone(value);

/**
 * A fetch that answers through the dev plugin's handler on the fixture, then undoes `Content-Encoding: gzip` as a
 * browser does. `edit` may change a body by file name: `manifest.json` and `captions.json.gz` get the parsed JSON,
 * a `.bin` gets a Uint8Array copy. Records the URLs it was asked for in `fetch.calls`.
 */
function fixtureFetch(edit = {}, dir = DIR) {
  const fetch = vi.fn(async (url) => {
    const out = await handle({ method: 'GET', url, headers: {} }, { dir });
    let body = out.body;
    if (out.headers['Content-Encoding'] === 'gzip') body = gunzipSync(body);
    const name = url.split('/').pop();
    if (out.status === 200 && edit[name]) {
      body = name.endsWith('.bin')
        ? edit[name](Uint8Array.from(body))
        : Buffer.from(JSON.stringify(edit[name](JSON.parse(body.toString('utf8')))));
    }
    return new Response(body, {
      status: out.status,
      headers: { 'Content-Type': out.headers['Content-Type'], ...pick(out.headers, 'Retry-After') },
    });
  });
  return fetch;
}

const pick = (headers, name) => (name in headers ? { [name]: headers[name] } : {});

async function rejection(promiseOrFn) {
  try {
    await (typeof promiseOrFn === 'function' ? promiseOrFn() : promiseOrFn);
  } catch (err) {
    return err;
  }
  throw new Error('expected a rejection');
}

describe('loadSnapshot on the committed fixture', () => {
  it('reads every section with the length the manifest gives', async () => {
    const fetch = fixtureFetch();
    const progress = [];
    const snap = await loadSnapshot({ fetch, onProgress: (p) => progress.push(p) });

    expect(snap.n).toBe(2000);
    expect(snap.version).toBe(VERSION);
    expect(snap.versions).toEqual([VERSION]);
    expect(snap.immich).toBe('http://immich.invalid');
    expect(snap.manifest).toEqual(MANIFEST);
    const files = { points: 'points.bin', people: 'people.bin', ids: 'ids.bin', thumbhash: 'thumbhash.bin' };
    expect(Object.keys(snap.sections).sort()).toEqual(Object.keys(files).sort());
    for (const [key, file] of Object.entries(files)) {
      const { sections } = MANIFEST.files[file];
      expect(Object.keys(snap.sections[key])).toEqual(sections.map((s) => s.name));
      for (const s of sections) expect(snap.sections[key][s.name].length).toBe(s.count * s.components);
    }
    expect(snap.sections.points.umap3).toBeInstanceOf(Float32Array);
    expect(snap.sections.people.indices).toBeInstanceOf(Uint16Array);

    // Production URLs, all relative; copies.bin and the captions are not part of the first load.
    const urls = fetch.mock.calls.map(([url]) => url);
    expect(urls[0]).toBe('/api/current');
    expect(urls[1]).toBe(`/snapshots/${VERSION}/manifest.json`);
    expect(urls.slice(2).sort()).toEqual(
      ['ids.bin', 'people.bin', 'points.bin', 'thumbhash.bin'].map((f) => `/snapshots/${VERSION}/${f}`),
    );

    const total = Object.values(files).reduce((sum, f) => sum + MANIFEST.files[f].bytes, 0);
    expect(progress[0]).toEqual({ loaded: 0, total });
    expect(progress.at(-1)).toEqual({ loaded: total, total });
  });

  it('gives a UUID from ids.bin for each of the 32 cells in cell-cache/', async () => {
    const { n, sections } = await loadSnapshot({ fetch: fixtureFetch() });
    const uuids = new Set();
    for (let i = 0; i < n; i++) uuids.add(uuidAt(sections.ids.ids, i));
    expect(uuids.size).toBe(n);
    for (const uuid of uuids) expect(uuid).toMatch(UUID);

    const cells = readdirSync(new URL('cell-cache/', FIXTURE)).filter((f) => f.endsWith('.webp'));
    expect(cells).toHaveLength(32);
    for (const cell of cells) expect(uuids.has(cell.replace(/\.webp$/, ''))).toBe(true);
  });
});

describe('uuidAt', () => {
  it('writes the 16 bytes in RFC 9562 order, lower case (snapshot.md §14)', () => {
    const ids = new Uint8Array(32);
    ids.set([0, 0, 0, 0, 0, 0, 0x40, 0, 0x80, 0, 0, 0, 0, 0, 0, 0x01], 0);
    ids.set([0xab, 0xcd, 0xef, 0x01, 0x23, 0x45, 0x67, 0x89, 0xfe, 0xdc, 0xba, 0x98, 0x76, 0x54, 0x32, 0x10], 16);
    expect(uuidAt(ids, 0)).toBe('00000000-0000-4000-8000-000000000001');
    expect(uuidAt(ids, 1)).toBe('abcdef01-2345-6789-fedc-ba9876543210');
  });
});

describe('readSections rejects a broken layout', () => {
  const entry = MANIFEST.files['points.bin'];
  const buf = bytesOf('points.bin');
  const rule = (fn) => {
    try {
      fn();
    } catch (err) {
      expect(err).toBeInstanceOf(SnapshotError);
      expect(err.code).toBe('bad_snapshot');
      return err.rule;
    }
    throw new Error('expected a throw');
  };

  it('accepts the fixture as it is', () => {
    expect(Object.keys(readSections(buf, entry))).toHaveLength(15);
  });

  it('a wrong file size', () => {
    expect(rule(() => readSections(buf.slice(0, buf.byteLength - 1), entry))).toBe('wrong file size');
  });

  it('a bad offset', () => {
    const bad = copy(entry);
    bad.sections[3].offset += 8;
    expect(rule(() => readSections(buf, bad))).toBe('bad offset');
  });

  it('trailing bytes', () => {
    const longer = new Uint8Array(buf.byteLength + 8);
    longer.set(new Uint8Array(buf));
    expect(rule(() => readSections(longer.buffer, { ...entry, bytes: longer.byteLength }))).toBe('trailing bytes');
  });

  it('a section past the end', () => {
    const shorter = buf.slice(0, buf.byteLength - 8);
    expect(rule(() => readSections(shorter, { ...entry, bytes: shorter.byteLength }))).toBe('section past the end');
  });

  it('an unknown dtype', () => {
    const bad = copy(entry);
    bad.sections[0].dtype = 'float64';
    expect(rule(() => readSections(buf, bad))).toBe('unknown dtype');
  });
});

describe('checkManifest (snapshot.md §13.2 rules 1–3, web)', () => {
  const rule = (edit) => {
    const m = copy(MANIFEST);
    edit(m);
    try {
      checkManifest(m);
    } catch (err) {
      expect(err).toBeInstanceOf(SnapshotError);
      return err.rule;
    }
    throw new Error('expected a throw');
  };

  it('accepts the fixture and returns n', () => {
    expect(checkManifest(MANIFEST)).toBe(2000);
  });

  it('refuses format 2', () => {
    expect(rule((m) => (m.format = 2))).toBe('unknown format');
  });

  it('refuses a missing or an extra file', () => {
    expect(rule((m) => delete m.files['copies.bin'])).toBe('wrong file list');
    expect(rule((m) => (m.files['extra.bin'] = m.files['ids.bin']))).toBe('wrong file list');
    expect(rule((m) => (m.files['points.bin'] = null))).toBe('wrong sections');
  });

  it('refuses a renamed section, another dtype or other components', () => {
    expect(rule((m) => (m.files['points.bin'].sections[2].name = 'lon'))).toBe('wrong sections');
    expect(rule((m) => (m.files['ids.bin'].sections[0].dtype = 'uint16'))).toBe('wrong sections');
    expect(rule((m) => (m.files['points.bin'].sections[1].components = 2))).toBe('wrong sections');
    expect(rule((m) => m.files['people.bin'].sections.pop())).toBe('wrong sections');
  });

  it('refuses a count that does not follow n, n + 1 or counts.folded', () => {
    expect(rule((m) => (m.files['points.bin'].sections[14].count = 1999))).toBe('wrong count');
    expect(rule((m) => (m.files['thumbhash.bin'].sections[0].count = 2000))).toBe('wrong count');
    expect(rule((m) => (m.files['copies.bin'].sections[1].count += 1))).toBe('wrong count');
  });

  it('refuses an offset off the 8-byte rule and a size that is not the end of the last section', () => {
    expect(rule((m) => (m.files['people.bin'].sections[1].offset += 8))).toBe('bad offset');
    expect(rule((m) => (m.files['ids.bin'].bytes += 1))).toBe('wrong file size');
  });
});

describe('loadSnapshot rejects', () => {
  it('format 2', async () => {
    const fetch = fixtureFetch({ 'manifest.json': (m) => ({ ...m, format: 2 }) });
    const err = await rejection(loadSnapshot({ fetch }));
    expect(err).toBeInstanceOf(SnapshotError);
    expect(err.code).toBe('bad_snapshot');
    expect(err.rule).toBe('unknown format');
    expect(err.message).toMatch(/sterrenkaart/);
  });

  it('a manifest of another version', async () => {
    const fetch = fixtureFetch({ 'manifest.json': (m) => ({ ...m, version: '20200101T000000Z-000000' }) });
    expect((await rejection(loadSnapshot({ fetch }))).rule).toBe('manifest of another version');
  });

  it('a file whose size differs from the manifest', async () => {
    const fetch = fixtureFetch({ 'ids.bin': (b) => b.subarray(0, b.length - 16) });
    expect((await rejection(loadSnapshot({ fetch }))).rule).toBe('wrong file size');
  });

  // Rule 6 (web): a CSR offsets array that decreases, in each of the two CSR files.
  for (const file of ['people.bin', 'thumbhash.bin']) {
    it(`a decreasing offsets array in ${file}`, async () => {
      const fetch = fixtureFetch({
        [file]: (bytes) => {
          const offsets = new Uint32Array(bytes.buffer, 0, 2001);
          const k = offsets.findIndex((v, i) => i > 0 && i < 2000 && v > 0);
          offsets[k] = offsets[k + 1] + 1;
          return bytes;
        },
      });
      const err = await rejection(loadSnapshot({ fetch }));
      expect(err.code).toBe('bad_snapshot');
      expect(err.rule).toBe('offsets decrease');
    });
  }
});

describe('checkOffsets (rule 6)', () => {
  it('accepts a CSR table and refuses a bad start, a decrease or a wrong end', () => {
    expect(() => checkOffsets(new Uint32Array([0, 1, 1, 3]), 3)).not.toThrow();
    expect(() => checkOffsets(new Uint32Array([1, 1, 3]), 3)).toThrow(/sterrenkaart/);
    expect(() => checkOffsets(new Uint32Array([0, 2, 1, 3]), 3)).toThrow(SnapshotError);
    expect(() => checkOffsets(new Uint32Array([0, 1, 2]), 3)).toThrow(SnapshotError);
  });
});

describe('loadCaptions', () => {
  it('fetches the captions of a version once and checks their length', async () => {
    const fetch = fixtureFetch();
    const [a, b] = await Promise.all([loadCaptions(VERSION, 2000, { fetch }), loadCaptions(VERSION, 2000, { fetch })]);
    const c = await loadCaptions(VERSION, 2000, { fetch });
    expect(a).toHaveLength(2000);
    expect(a).toBe(b);
    expect(a).toBe(c);
    expect(a.every((x) => x === null || (typeof x === 'string' && x !== ''))).toBe(true);
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch).toHaveBeenCalledWith(`/snapshots/${VERSION}/captions.json.gz`, expect.anything());
  });

  it('rejects a captions array of the wrong length, and tries again on the next call', async () => {
    const fetch = fixtureFetch({ 'captions.json.gz': (captions) => captions.slice(1) });
    const err = await rejection(loadCaptions(VERSION, 2000, { fetch }));
    expect(err).toBeInstanceOf(SnapshotError);
    expect(err.rule).toBe('captions of the wrong length');
    await rejection(loadCaptions(VERSION, 2000, { fetch }));
    expect(fetch).toHaveBeenCalledTimes(2);
  });
});

describe('errors from the API and the network', () => {
  it('passes on the api.md code, Dutch message and Retry-After', async () => {
    const fetch = fixtureFetch({}, fileURLToPath(new URL('no-such-folder/', FIXTURE)));
    const err = await rejection(loadSnapshot({ fetch }));
    expect(err).toBeInstanceOf(SnapshotError);
    expect(err.code).toBe('no_snapshot');
    expect(err.status).toBe(503);
    expect(err.retryAfter).toBe(60);
    expect(err.message).toBe(
      'De sterrenkaart wordt nog voor het eerst gebouwd. Probeer het over een paar minuten opnieuw.',
    );
  });

  it('sends the browser to /login on a 401', async () => {
    const onUnauthenticated = vi.fn();
    const fetch = async () =>
      Response.json({ error: { code: 'unauthenticated', message: 'Je sessie is verlopen. Log opnieuw in.' } }, {
        status: 401,
      });
    const err = await rejection(loadSnapshot({ fetch, onUnauthenticated }));
    expect(onUnauthenticated).toHaveBeenCalledTimes(1);
    expect(err.code).toBe('unauthenticated');
  });

  it('turns a failed fetch into a Dutch network error', async () => {
    const err = await rejection(
      loadSnapshot({
        fetch: async () => {
          throw new TypeError('fetch failed');
        },
      }),
    );
    expect(err.code).toBe('network');
    expect(err.message).toMatch(/niet bereikbaar/);
  });

  it('turns an error without the api.md body into bad_response', async () => {
    const fetch = async () => new Response('<html>Bad Gateway</html>', { status: 502 });
    const err = await rejection(loadSnapshot({ fetch }));
    expect(err.code).toBe('bad_response');
    expect(err.status).toBe(502);
  });

  it('refuses an /api/current answer that is not the api.md shape', async () => {
    const fetch = async () => Response.json({ version: 'latest' });
    expect((await rejection(loadSnapshot({ fetch }))).rule).toBe('bad current version');
  });
});

// The demo's files answer as the API does: checked with the readers the app itself uses.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { getJson, loadFeatures, postBinary, search, similar } from './api.js';
import { CELL, readCells } from './cells.js';
import { SEARCHES, createStaticFetch, photoUrl } from './staticSource.js';

const A = '11111111-1111-4111-8111-111111111111';
const B = '22222222-2222-4222-8222-222222222222';
const FEATURES = { search: true, similar: true, sources: false, map: false };
const FILES = {
  'data/current.json': JSON.stringify({ version: 'v', versions: ['v'], immich: '', features: FEATURES }),
  'data/searches.json': JSON.stringify({ 'Yellow flowers': [B, A], cats: [A] }),
  [`data/similar/${A}.json`]: JSON.stringify({ k: 50, results: [{ id: B, score: 0.5 }] }),
  'data/snapshot/captions.json': '["one",null]',
  'data/snapshot/points.bin': 'points',
  'data/cells/7.webp': 'RIFF7',
  'data/cells/9.webp': 'RIFF-nine',
};

/** A static host with FILES: what was asked for, and an error for `broken`. */
function host(broken = null) {
  const asked = [];
  const real = vi.fn(async (url) => {
    asked.push(url);
    if (url === broken) throw new TypeError('no connection');
    return Object.hasOwn(FILES, url) ? new Response(FILES[url]) : new Response('<h1>Not found</h1>', { status: 404 });
  });
  return { asked, fetch: createStaticFetch('data/', real) };
}

afterEach(() => vi.restoreAllMocks());

describe('the static source', () => {
  it('says what this map can do, and reads that file once however often the page asks', async () => {
    const { asked, fetch } = host();
    expect(await loadFeatures({ fetch })).toEqual(FEATURES);
    expect((await getJson('/api/current', { fetch })).version).toBe('v');
    expect(asked).toEqual(['data/current.json']);
  });

  it('tries a small file again after a failure', async () => {
    const real = vi.fn().mockRejectedValueOnce(new TypeError('no connection')).mockResolvedValue(new Response(FILES['data/current.json']));
    const fetch = createStaticFetch('data/', real);
    await expect(getJson('/api/current', { fetch })).rejects.toMatchObject({ code: 'network' });
    expect((await getJson('/api/current', { fetch })).version).toBe('v');
  });

  it('serves the files of the snapshot, the captions unpacked', async () => {
    const { fetch } = host();
    expect(await (await fetch('/snapshots/v/points.bin')).text()).toBe('points');
    expect(await (await fetch('/snapshots/v/captions.json.gz')).json()).toEqual(['one', null]);
  });

  it('makes the binary answer of the cells in the order asked, with a missing and an unreachable one', async () => {
    const { fetch } = host('data/cells/8.webp');
    const indices = [9, 8, 7, 5];
    const records = readCells(await postBinary('/api/cells', { version: 'v', indices }, { fetch }), indices);
    expect(records.map((r) => r.status)).toEqual([CELL.OK, CELL.PENDING, CELL.OK, CELL.ERROR]);
    expect(records.map((r) => new TextDecoder().decode(r.bytes))).toEqual(['RIFF-nine', '', 'RIFF7', '']);
  });

  it('knows the prepared searches, however they are typed, best photo first', async () => {
    const { fetch } = host();
    expect(await getJson(SEARCHES, { fetch })).toEqual(['Yellow flowers', 'cats']);
    expect((await search('  Yellow   FLOWERS ', { fetch })).results.map((r) => r.id)).toEqual([B, A]);
  });

  it('refuses any other search, also a word every object has, with the code that offers no second try', async () => {
    const { fetch } = host();
    for (const q of ['dogs', 'constructor']) await expect(search(q, { fetch }), q).rejects.toMatchObject({ code: 'bad_query', status: 400 });
  });

  it('has the similar photos of every photo', async () => {
    const { fetch } = host();
    expect((await similar(A, { k: 50, fetch })).results).toEqual([{ id: B, score: 0.5 }]);
  });

  it('answers a route it does not have as the API does, without asking the host', async () => {
    const { asked, fetch } = host();
    await expect(getJson('/api/sources', { fetch })).rejects.toMatchObject({ code: 'not_found' });
    await expect(getJson('/logout', { fetch })).rejects.toMatchObject({ code: 'not_found' });
    expect(asked).toEqual([]);
  });

  it('lets a file of the demo itself through', async () => {
    const { asked, fetch } = host();
    await fetch(photoUrl('data/', A));
    expect(asked).toEqual([`data/photos/${A}.webp`]);
  });
});

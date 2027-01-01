// Caption search on the committed synthetic fixture (fixtures/snapshot-2000/README.md: no real captions),
// and its two Worker messages through handler.js and client.js.
import { readFileSync, readlinkSync } from 'node:fs';
import { gunzipSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { buildCaptionIndex, foldText, searchCaptions } from './captionSearch.js';
import { createCloudClient } from './client.js';
import { WORKER_FILES, createHandler } from './handler.js';
import { readSections } from '../lib/snapshot.js';

const FIXTURE = new URL('../../../fixtures/snapshot-2000/', import.meta.url);
const VERSION = readlinkSync(new URL('current', FIXTURE));
const MANIFEST = JSON.parse(readFileSync(new URL(`${VERSION}/manifest.json`, FIXTURE), 'utf8'));
const N = MANIFEST.counts.points;
const CAPTIONS = JSON.parse(gunzipSync(readFileSync(new URL(`${VERSION}/captions.json.gz`, FIXTURE))).toString('utf8'));
const INDEX = buildCaptionIndex(CAPTIONS);

/** The points whose caption holds `q`, by brute force: the reference the index must agree with. */
const expected = (q) => {
  const f = foldText(q);
  const out = [];
  CAPTIONS.forEach((c, i) => typeof c === 'string' && f !== '' && foldText(c).includes(f) && out.push(i));
  return out;
};

describe('the fixture has what these tests need', () => {
  it('captions with and without text, and some with accents', () => {
    expect(CAPTIONS).toHaveLength(N);
    expect(CAPTIONS.some((c) => c === null)).toBe(true);
    expect(CAPTIONS.some((c) => typeof c === 'string' && c.normalize('NFD') !== c)).toBe(true);
  });
});

describe('foldText', () => {
  it('drops accents and case and folds white space', () => {
    expect(foldText('  Café   ZÜRICH\tnaïve ')).toBe('cafe zurich naive');
    expect(foldText('É')).toBe(foldText('e'));
  });
});

describe('searchCaptions on the fixture', () => {
  it('finds a point by a word from its caption, and only points whose caption holds it', () => {
    const i = CAPTIONS.findIndex((c) => typeof c === 'string' && c.split(' ').some((w) => w.length >= 5));
    const word = CAPTIONS[i].split(' ').find((w) => w.length >= 5).replace(/[^\p{L}]/gu, '');
    const hits = [...searchCaptions(INDEX, word)];
    expect(hits).toContain(i);
    expect(hits).toEqual(expected(word));
  });

  it('ignores case and accents in the caption and in the query', () => {
    const i = CAPTIONS.findIndex((c) => typeof c === 'string' && c.normalize('NFD') !== c);
    // The accented word of that caption, its accents stripped and upper-cased; and the reverse.
    const word = CAPTIONS[i].split(/\s+/).find((w) => w.normalize('NFD') !== w).replace(/[^\p{L}]/gu, '');
    const plain = word.normalize('NFD').replace(/\p{M}/gu, '');
    expect(plain).not.toBe(word);
    expect([...searchCaptions(INDEX, plain.toUpperCase())]).toContain(i);
    expect([...searchCaptions(INDEX, word)]).toEqual([...searchCaptions(INDEX, plain.toLowerCase())]);
  });

  it('never matches a point without a caption', () => {
    const none = new Set(CAPTIONS.flatMap((c, i) => (c === null ? [i] : [])));
    // " " folds to nothing and matches nothing; "a" is in nearly every caption.
    expect(searchCaptions(INDEX, ' ')).toHaveLength(0);
    const broad = [...searchCaptions(INDEX, 'a')];
    expect(broad.length).toBeGreaterThan(N / 2);
    expect(broad.filter((i) => none.has(i))).toEqual([]);
    expect(broad).toEqual(expected('a'));
  });

  it('agrees with a brute-force scan for several queries', () => {
    for (const q of ['dusk', 'A QUIET', 'cafe', 'by a', 'xyzzy']) expect([...searchCaptions(INDEX, q)]).toEqual(expected(q));
  });
});

describe('searchCaptions on synthetic captions', () => {
  const index = buildCaptionIndex(['Un Café à Zürich', null, 'CAFE cafe café', 'ab', 'cd', '']);

  it('counts a caption once, ascending', () => {
    expect([...searchCaptions(index, 'cafe')]).toEqual([0, 2]);
    expect([...searchCaptions(index, 'zurich')]).toEqual([0]);
  });

  it('never matches across two captions', () => {
    expect([...searchCaptions(index, 'bc')]).toEqual([]);
    expect([...searchCaptions(index, 'b c')]).toEqual([]);
    expect([...searchCaptions(index, 'b\u0000c')]).toEqual([]);
  });

  it('leaves out null and empty captions', () => {
    expect([...index.points]).toEqual([0, 2, 3, 4]);
  });
});

function bufferOf(file) {
  const b = readFileSync(new URL(`${VERSION}/${file}`, FIXTURE));
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
}
const buffers = () => Object.fromEntries(Object.entries(WORKER_FILES).map(([k, f]) => [k, bufferOf(f)]));

describe('handler.js: captions and captionSearch', () => {
  it('answers a caption search after the captions came, with a transferred Uint32Array', () => {
    const handle = createHandler();
    handle({ type: 'init', id: 1, manifest: MANIFEST, buffers: buffers() });
    expect(handle({ type: 'captionSearch', id: 2, query: 'dusk' }).message).toMatchObject({ type: 'error', id: 2 });
    const ready = handle({ type: 'captions', id: 3, captions: CAPTIONS }).message;
    expect(ready).toEqual({ type: 'captionsReady', id: 3, count: INDEX.points.length });
    const { message, transfer } = handle({ type: 'captionSearch', id: 4, query: 'Dusk' });
    expect(message.type).toBe('captionHits');
    expect(message.indices).toBeInstanceOf(Uint32Array);
    expect([...message.indices]).toEqual(expected('dusk'));
    expect(transfer).toEqual([message.indices.buffer]);
  });

  it('refuses captions of the wrong length, and forgets them on a new init', () => {
    const handle = createHandler();
    handle({ type: 'init', id: 1, manifest: MANIFEST, buffers: buffers() });
    expect(handle({ type: 'captions', id: 2, captions: CAPTIONS.slice(1) }).message.type).toBe('error');
    handle({ type: 'captions', id: 3, captions: CAPTIONS });
    handle({ type: 'init', id: 4, manifest: MANIFEST, buffers: buffers() });
    expect(handle({ type: 'captionSearch', id: 5, query: 'dusk' }).message.type).toBe('error');
  });
});

/** A Worker stand-in that runs the handler on the next tick, cloning both ways like postMessage. */
function fakeWorker() {
  const handle = createHandler();
  const w = {
    onmessage: null,
    onerror: null,
    postMessage(msg, transfer = []) {
      const copy = structuredClone(msg, { transfer });
      setTimeout(() => {
        const { message, transfer: back } = handle(copy);
        w.onmessage?.({ data: structuredClone(message, { transfer: back }) });
      }, 0);
    },
    terminate() {},
  };
  return w;
}

describe('client.js: captions and captionSearch', () => {
  it('drops the answer to an older caption search and delivers the newest', async () => {
    const client = createCloudClient(fakeWorker());
    const sections = Object.fromEntries(
      Object.entries(WORKER_FILES).map(([k, f]) => [k, readSections(bufferOf(f), MANIFEST.files[f])]),
    );
    await client.init({ manifest: MANIFEST, sections });
    await expect(client.captions(CAPTIONS)).resolves.toMatchObject({ count: INDEX.points.length });
    const older = client.captionSearch('dusk');
    const newer = client.captionSearch('lake');
    const [a, b] = await Promise.all([older, newer]);
    expect(a).toBeNull();
    expect([...b.indices]).toEqual(expected('lake'));
  });
});

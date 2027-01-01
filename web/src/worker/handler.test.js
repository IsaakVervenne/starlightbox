import { readFileSync, readlinkSync } from 'node:fs';
import { beforeAll, describe, expect, it } from 'vitest';
import { FORMS, NO_CONSTELLATION, foldFor, isMuted, layoutProblems } from '../lib/contracts.js';
import { language, setLanguage } from '../lib/i18n.js';
import { computeLayout, dimsFor } from '../lib/layouts/index.js';
import { buildPoints, columnsOf } from '../lib/points.js';
import { readSections } from '../lib/snapshot.js';
import { createCloudClient } from './client.js';
import { LEFT_OUT, WORKER_FILES, createHandler } from './handler.js';

// The committed synthetic fixture (fixtures/snapshot-2000/README.md); no real data.
const FIXTURE = new URL('../../../fixtures/snapshot-2000/', import.meta.url);
const VERSION = readlinkSync(new URL('current', FIXTURE));
const MANIFEST = JSON.parse(readFileSync(new URL(`${VERSION}/manifest.json`, FIXTURE), 'utf8'));
const N = MANIFEST.counts.points;

function bufferOf(file) {
  const b = readFileSync(new URL(`${VERSION}/${file}`, FIXTURE));
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
}

const buffers = () => Object.fromEntries(Object.entries(WORKER_FILES).map(([k, f]) => [k, bufferOf(f)]));
/** What loadSnapshot() hands the page: the typed-array views of each file by section name. */
const loaded = () =>
  Object.fromEntries(Object.entries(WORKER_FILES).map(([k, f]) => [k, readSections(bufferOf(f), MANIFEST.files[f])]));

/** The fixture's points, built outside the handler, and which of them are archived. */
const SECTIONS = loaded();
const POINTS = buildPoints(MANIFEST, SECTIONS, N);
const COLUMNS = columnsOf(SECTIONS);
const ARCHIVED = POINTS.filter((p) => p.archived).map((p) => p.i);

/** The constellations that have points among `points` (by the raw column, not through the handler). */
function constellationsWithPoints(points) {
  const col = SECTIONS.points.constellation;
  const keys = new Set();
  for (const p of points) if (col[p.i] !== 0xffff) keys.add(MANIFEST.dictionaries.constellations[col[p.i]].key);
  return keys;
}

function ready(handle) {
  const out = handle({ type: 'init', id: 1, manifest: MANIFEST, buffers: buffers() });
  expect(out.message).toEqual({ type: 'ready', id: 1, n: N });
  return handle;
}

describe('handler: init then layout on the fixture', () => {
  let handle;
  beforeAll(() => {
    handle = ready(createHandler());
  });

  it('has archived photos to leave out (the fixture covers the flag)', () => {
    expect(ARCHIVED.length).toBeGreaterThan(0);
    expect(ARCHIVED.length).toBeLessThan(N);
  });

  for (const dims of [2, 3]) {
    it(`lays out Meaning in ${dims}D within the contract, with crowd, sizes, anchors and the fold`, () => {
      const { message: m, transfer } = handle({ type: 'layout', id: 2, form: 'meaning', dims, primary: 'constellation', showArchived: true });
      expect(m.type).toBe('positions');
      expect(m.id).toBe(2);
      expect(m.dims).toBe(dims);
      expect(m.primary).toBe('constellation');
      expect(layoutProblems(m, N)).toEqual([]);
      if (dims === 2) for (let k = 0; k < N; k += 1) expect(m.positions[k * 3 + 2]).toBe(0);

      // One anchor per constellation that has points; noise has none.
      const keys = m.anchors.map((a) => a.key);
      expect(new Set(keys).size).toBe(keys.length);
      expect(new Set(keys)).toEqual(constellationsWithPoints(POINTS));
      expect(keys).not.toContain(NO_CONSTELLATION);

      // Crowd: one value per point, in [0, 1], and not all the same (the fixture's clusters are crowded).
      expect(m.crowd).toBeInstanceOf(Float32Array);
      expect(m.crowd).toHaveLength(N);
      let lo = Infinity;
      let hi = -Infinity;
      for (const c of m.crowd) {
        lo = Math.min(lo, c);
        hi = Math.max(hi, c);
      }
      expect(lo).toBeGreaterThanOrEqual(0);
      expect(hi).toBeLessThanOrEqual(1);
      expect(hi).toBeGreaterThan(lo);
      // Uniform sizes by default.
      expect(m.sizes).toHaveLength(N);
      expect(m.sizes.every((v) => v === 1)).toBe(true);

      // The fold: every constellation unfolded, the muted values (the muted constellation, noise) last.
      const f = m.fold;
      expect(f.dim).toBe('constellation');
      expect(f.folded).toBe(false);
      expect(new Set(f.values.slice(-2))).toEqual(new Set([NO_CONSTELLATION, 'k:12']));
      expect(isMuted('k:12')).toBe(true); // set by init from the manifest, in this thread
      expect(f.values.slice(0, -2).some(isMuted)).toBe(false);
      expect(f.counts.reduce((a, b) => a + b, 0)).toBe(N);
      expect(f.valueIndex).toHaveLength(N);
      expect(f.valueIndex.every((v) => v < f.values.length)).toBe(true);

      // What the shell transfers: the fresh buffers, nothing the handler keeps.
      expect(transfer).toEqual([m.positions.buffer, m.crowd.buffer, m.sizes.buffer, f.valueIndex.buffer]);
      expect(() => structuredClone(m, { transfer })).not.toThrow();
    });
  }

  for (const f of FORMS) {
    for (const dims of [2, 3]) {
      for (const showArchived of [false, true]) {
        it(`lays out ${f.id} in ${dims}D (archived ${showArchived ? 'shown' : 'hidden'}) within the contract`, () => {
          const { message: m, transfer } = handle({ type: 'layout', id: 3, form: f.id, dims, primary: f.defaultPrimary, showArchived });
          expect(m.type).toBe('positions');
          expect(m.form).toBe(f.id);
          expect(m.dims).toBe(dimsFor(f.id, dims));
          expect(layoutProblems(m, N)).toEqual([]);
          expect(m.crowd).toHaveLength(N);
          expect(m.fold.valueIndex).toHaveLength(N);
          if (m.guides) expect(transfer).toContain(m.guides.lines.buffer);
          expect(() => structuredClone(m, { transfer })).not.toThrow();
        });
      }
    }
  }

  it('lays out Clusters by two axes, and Map stays flat when 3D is asked', () => {
    const c = handle({ type: 'layout', id: 4, form: 'clusters', dims: 3, primary: 'constellation', secondary: 'year' }).message;
    expect(c.secondary).toBe('year');
    expect(layoutProblems(c, N)).toEqual([]);
    const m = handle({ type: 'layout', id: 5, form: 'map', dims: 3, primary: 'constellation' }).message;
    expect(m.dims).toBe(2);
    for (let k = 0; k < N; k += 1) expect(m.positions[k * 3 + 2]).toBe(0);
  });

  for (const f of FORMS) {
    it(`leaves every archived photo out of ${f.id} when they are hidden`, () => {
      const m = handle({ type: 'layout', id: 6, form: f.id, primary: f.defaultPrimary, showArchived: false }).message;
      // The laid-out photos stand exactly where a layout of the timeline alone puts them: the archived ones did not
      // take a place or shift anyone.
      const timeline = POINTS.filter((p) => !p.archived);
      const own = computeLayout(f.id, timeline, { primary: f.defaultPrimary, columns: COLUMNS });
      timeline.forEach((p, k) => {
        for (let a = 0; a < 3; a += 1) expect(m.positions[p.i * 3 + a]).toBe(own.positions[k * 3 + a]);
      });
      // In the fold they are 0xFFFF, the counts are the timeline's, and the crowd values ignore them.
      for (const i of ARCHIVED) {
        expect(m.fold.valueIndex[i]).toBe(LEFT_OUT);
        expect(m.crowd[i]).toBe(0);
      }
      expect(m.fold.counts.reduce((a, b) => a + b, 0)).toBe(timeline.length);
      const want = foldFor(f.id, timeline, f.defaultPrimary);
      expect(m.fold.values).toEqual(want.values);
      const shown = handle({ type: 'layout', id: 7, form: f.id, primary: f.defaultPrimary, showArchived: true }).message;
      expect(shown.fold.valueIndex.some((v) => v === LEFT_OUT)).toBe(false);
      expect(shown.fold.counts.reduce((a, b) => a + b, 0)).toBe(N);
    });
  }

  it('leaves every hidden photo out of the layout, re-packing Clusters and Calendar and keeping Map GPS spots', () => {
    // Hide the oldest half of the largest constellation (with orderBy: 'date', those sit at the ball's core).
    const counts = new Map();
    for (const p of POINTS) {
      if (p.constellation === NO_CONSTELLATION || isMuted(p.constellation)) continue;
      counts.set(p.constellation, (counts.get(p.constellation) || 0) + 1);
    }
    const [targetKey] = [...counts.entries()].sort((a, b) => b[1] - a[1])[0];
    const members = POINTS.filter((p) => p.constellation === targetKey).sort((a, b) => a.date - b.date || a.i - b.i);
    const half = Math.floor(members.length / 2);
    expect(half).toBeGreaterThan(5);
    const hidden = new Uint8Array(N);
    for (const p of members.slice(0, half)) hidden[p.i] = 1;
    const kept = POINTS.filter((p) => !hidden[p.i]);
    const remaining = members.slice(half);

    const base = handle({
      type: 'layout',
      id: 30,
      form: 'clusters',
      dims: 3,
      primary: 'constellation',
      orderBy: 'date',
      showArchived: true,
    }).message;
    const packed = handle({
      type: 'layout',
      id: 31,
      form: 'clusters',
      dims: 3,
      primary: 'constellation',
      orderBy: 'date',
      showArchived: true,
      hidden,
    }).message;
    expect(layoutProblems(packed, N)).toEqual([]);

    // The remaining photos sit closer to their cluster's centre than before: no hollow ring left in the middle.
    const dists = (msg, pts) => {
      const a = msg.anchors.find((x) => x.key === targetKey);
      return pts.map((p) =>
        Math.hypot(
          msg.positions[p.i * 3] - a.center[0],
          msg.positions[p.i * 3 + 1] - a.center[1],
          msg.positions[p.i * 3 + 2] - a.center[2],
        ),
      );
    };
    expect(Math.min(...dists(packed, remaining))).toBeLessThan(Math.min(...dists(base, remaining)));
    expect(packed.anchors.find((x) => x.key === targetKey).count).toBe(remaining.length);

    // Every form matches a layout of `kept` alone, hides the flagged points in fold/crowd, and drops them from
    // last.laidOut.
    for (const f of FORMS) {
      const m = handle({ type: 'layout', id: 32, form: f.id, primary: f.defaultPrimary, showArchived: true, hidden }).message;
      const own = computeLayout(f.id, kept, { primary: f.defaultPrimary, columns: COLUMNS });
      kept.forEach((p, k) => {
        for (let a = 0; a < 3; a += 1) expect(m.positions[p.i * 3 + a]).toBe(own.positions[k * 3 + a]);
      });
      for (const p of members.slice(0, half)) {
        expect(m.fold.valueIndex[p.i]).toBe(LEFT_OUT);
        expect(m.crowd[p.i]).toBe(0);
      }
      expect(m.fold.counts.reduce((a, b) => a + b, 0)).toBe(kept.length);
      expect(m.fold.values).toEqual(foldFor(f.id, kept, f.defaultPrimary).values);
    }
    const allCrowd = handle({ type: 'crowd', id: 33, mask: new Uint8Array(N).fill(1) }).message;
    for (const p of members.slice(0, half)) expect(allCrowd.crowd[p.i]).toBe(0);

    // On Map, GPS-located unhidden points keep their exact coordinates.
    const mapBase = handle({ type: 'layout', id: 34, form: 'map', primary: 'constellation', showArchived: true }).message;
    const mapHidden = handle({ type: 'layout', id: 35, form: 'map', primary: 'constellation', showArchived: true, hidden }).message;
    const located = kept.filter((p) => Number.isFinite(COLUMNS.lat[p.i]) && Number.isFinite(COLUMNS.lon[p.i]));
    expect(located.length).toBeGreaterThan(0);
    for (const p of located) {
      for (let a = 0; a < 3; a += 1) expect(mapHidden.positions[p.i * 3 + a]).toBe(mapBase.positions[p.i * 3 + a]);
    }

    // Combined with showArchived: false, both archived and hidden points are excluded.
    const timelineKept = POINTS.filter((p) => !p.archived && !hidden[p.i]);
    const both = handle({ type: 'layout', id: 36, form: 'clusters', primary: 'constellation', showArchived: false, hidden }).message;
    expect(both.fold.counts.reduce((a, b) => a + b, 0)).toBe(timelineKept.length);
    for (const i of ARCHIVED) expect(both.fold.valueIndex[i]).toBe(LEFT_OUT);
    for (const p of members.slice(0, half)) expect(both.fold.valueIndex[p.i]).toBe(LEFT_OUT);

    // Clearing `hidden` restores the exact original layout.
    const restored = handle({
      type: 'layout',
      id: 37,
      form: 'clusters',
      dims: 3,
      primary: 'constellation',
      orderBy: 'date',
      showArchived: true,
      hidden: null,
    }).message;
    expect(Buffer.from(restored.positions.buffer).equals(Buffer.from(base.positions.buffer))).toBe(true);
    expect(Buffer.from(restored.crowd.buffer).equals(Buffer.from(base.crowd.buffer))).toBe(true);
    expect(restored.fold.valueIndex.some((v) => v === LEFT_OUT)).toBe(false);
  });

  it('tightens Calendar when all photos of a year are hidden', () => {
    const years = [...new Set(POINTS.map((p) => p.year))].sort((a, b) => a - b);
    const hideYear = years[0];
    const hidden = new Uint8Array(N);
    for (const p of POINTS) if (p.year === hideYear) hidden[p.i] = 1;
    const kept = POINTS.filter((p) => !hidden[p.i]);

    const calBase = handle({ type: 'layout', id: 38, form: 'calendar', primary: 'constellation', showArchived: true }).message;
    const calHidden = handle({ type: 'layout', id: 39, form: 'calendar', primary: 'constellation', showArchived: true, hidden }).message;
    const own = computeLayout('calendar', kept, { primary: 'constellation', columns: COLUMNS });
    kept.forEach((p, k) => {
      for (let a = 0; a < 3; a += 1) expect(calHidden.positions[p.i * 3 + a]).toBe(own.positions[k * 3 + a]);
    });
    expect(calBase.guides.labels.some((l) => l.text === String(hideYear))).toBe(true);
    expect(calHidden.guides.labels.some((l) => l.text === String(hideYear))).toBe(false);
  });

  it('handles null, all-zero, wrong-length, and all-hidden Sources masks cleanly', () => {
    const base = handle({ type: 'layout', id: 40, form: 'clusters', showArchived: true }).message;
    for (const h of [null, new Uint8Array(N), new Uint8Array(N - 1)]) {
      const m = handle({ type: 'layout', id: 41, form: 'clusters', showArchived: true, hidden: h }).message;
      expect(Buffer.from(m.positions.buffer).equals(Buffer.from(base.positions.buffer))).toBe(true);
      expect(m.fold.counts).toEqual(base.fold.counts);
    }
    const allHidden = new Uint8Array(N).fill(1);
    for (const f of FORMS) {
      const empty = handle({ type: 'layout', id: 42, form: f.id, primary: f.defaultPrimary, showArchived: true, hidden: allHidden }).message;
      expect(layoutProblems(empty, N)).toEqual([]);
      expect(empty.anchors).toEqual([]);
      expect(empty.fold.counts.reduce((a, b) => a + b, 0)).toBe(0);
      expect(empty.fold.valueIndex.every((v) => v === LEFT_OUT)).toBe(true);
      expect(empty.crowd.every((c) => c === 0)).toBe(true);
    }
  });

  it('sizes the points by SIZE_BY, and an unknown sizeBy is uniform', () => {
    const fav = handle({ type: 'layout', id: 8, form: 'meaning', sizeBy: 'favourite', showArchived: true }).message;
    const favourites = POINTS.filter((p) => p.favourite).map((p) => p.i);
    expect(favourites.length).toBeGreaterThan(0);
    const big = Math.max(...fav.sizes);
    for (const i of favourites) expect(fav.sizes[i]).toBe(big);
    expect(Math.min(...fav.sizes)).toBeLessThan(big);
    const odd = handle({ type: 'layout', id: 9, form: 'meaning', sizeBy: 'log' }).message;
    expect(odd.sizes.every((v) => v === 1)).toBe(true);
  });

  it('gives 0 crowd to every point the legend hides, in a crowd request and in a layout with a mask', () => {
    const base = handle({ type: 'layout', id: 10, form: 'meaning', dims: 3, showArchived: true }).message;
    const mask = new Uint8Array(N);
    for (let i = 0; i < N; i += 1) mask[i] = i % 3 === 0 ? 0 : 1;
    const { message: c, transfer } = handle({ type: 'crowd', id: 11, mask });
    expect(c.type).toBe('crowd');
    expect(c.id).toBe(11);
    expect(c.crowd).toHaveLength(N);
    for (let i = 0; i < N; i += 3) expect(c.crowd[i]).toBe(0);
    expect(transfer).toEqual([c.crowd.buffer]);
    // The hidden neighbours no longer count: the shown points' values change.
    let changed = 0;
    for (let i = 1; i < N; i += 3) if (Math.abs(c.crowd[i] - base.crowd[i]) > 1e-6) changed += 1;
    expect(changed).toBeGreaterThan(0);
    // No mask: the layout's own values again. The handler's copy was not changed by the transfer above.
    expect(Array.from(handle({ type: 'crowd', id: 12, mask: null }).message.crowd)).toEqual(Array.from(base.crowd));
    // The same mask with the layout request gives the same values.
    const withMask = handle({ type: 'layout', id: 13, form: 'meaning', dims: 3, showArchived: true, mask }).message;
    expect(Array.from(withMask.crowd)).toEqual(Array.from(c.crowd));
    // Archived photos hidden: they count as hidden whatever the mask says.
    handle({ type: 'layout', id: 14, form: 'meaning', dims: 3, showArchived: false });
    const all = handle({ type: 'crowd', id: 15, mask: new Uint8Array(N).fill(1) }).message;
    for (const i of ARCHIVED) expect(all.crowd[i]).toBe(0);
  });

  it('gives the same answer for the same request (deterministic)', () => {
    for (const f of FORMS) {
      const a = handle({ type: 'layout', id: 16, form: f.id, dims: 3 }).message;
      const b = handle({ type: 'layout', id: 17, form: f.id, dims: 3 }).message;
      expect(Buffer.from(a.positions.buffer).equals(Buffer.from(b.positions.buffer))).toBe(true);
      expect(Buffer.from(a.crowd.buffer).equals(Buffer.from(b.crowd.buffer))).toBe(true);
    }
  });

  it('writes the names in the scene in the language of the request, and moves nothing for it', () => {
    const ask = (language, form, primary) => handle({ type: 'layout', id: 10, language, form, primary, dims: 2, showArchived: true }).message;
    const guides = (m) => m.guides.labels.map((l) => l.text);
    const nl = { calendar: ask('nl', 'calendar', 'constellation'), map: ask('nl', 'map', 'constellation'), clusters: ask('nl', 'clusters', 'mediaType') };
    const en = { calendar: ask('en', 'calendar', 'constellation'), map: ask('en', 'map', 'constellation'), clusters: ask('en', 'clusters', 'mediaType') };
    expect(guides(nl.calendar)).toEqual(expect.arrayContaining(['mrt', 'mei', 'okt']));
    expect(guides(en.calendar)).toEqual(expect.arrayContaining(['Mar', 'May', 'Oct']));
    expect([guides(nl.map), guides(en.map)]).toEqual([['Zonder locatie'], ['No location']]);
    expect([nl.clusters, en.clusters].map((m) => m.anchors.find((a) => a.key === 'photo').label)).toEqual(['Foto', 'Photo']);
    for (const f of ['calendar', 'map', 'clusters']) {
      expect(en[f].positions).toEqual(nl[f].positions);
      expect(en[f].fold).toEqual(nl[f].fold); // the keys, so the legend's choice and the colours stay too
    }
    // A request without a language, or with one nobody has, keeps the last.
    expect(guides(ask(undefined, 'map', 'constellation'))).toEqual(['No location']);
    expect(guides(ask('xx', 'map', 'constellation'))).toEqual(['No location']);
  });

  it('answers a broken request with an error message carrying its id', () => {
    expect(handle({ type: 'layout', id: 18, form: 'galaxy' }).message).toEqual({
      type: 'error',
      id: 18,
      message: 'layout: unknown form galaxy',
    });
    expect(handle({ type: 'layout', id: 19, color: 'person' }).message.type).toBe('error');
    expect(handle({ type: 'layout', id: 20, form: 'clusters', secondary: 'person' }).message.type).toBe('error');
    expect(handle({ type: 'nonsense', id: 21 }).message).toMatchObject({ type: 'error', id: 21 });
    expect(createHandler()({ type: 'layout', id: 22 }).message).toMatchObject({ type: 'error', message: 'layout before init' });
    const fresh = ready(createHandler());
    expect(fresh({ type: 'crowd', id: 23, mask: null }).message).toMatchObject({ type: 'error', message: 'crowd before layout' });
    const short = buffers();
    short.points = short.points.slice(0, 100);
    expect(createHandler()({ type: 'init', id: 24, manifest: MANIFEST, buffers: short }).message.type).toBe('error');
  });
});

/**
 * A stand-in for a Worker: the handler in this thread, answering on a later macrotask with a structured clone (as
 * postMessage does), so requests overtake answers the way they do across a real Worker boundary.
 */
function fakeWorker() {
  const handle = createHandler();
  const w = {
    posted: [],
    terminated: false,
    onmessage: null,
    onerror: null,
    postMessage(msg, transfer = []) {
      w.posted.push({ type: msg.type, id: msg.id, transfer: transfer.length });
      const copy = structuredClone(msg, { transfer });
      setTimeout(() => {
        const { message, transfer: back } = handle(copy);
        w.onmessage?.({ data: structuredClone(message, { transfer: back }) });
      }, 0);
    },
    terminate() {
      w.terminated = true;
    },
  };
  return w;
}

describe('client.js over a stand-in Worker', () => {
  it('posts copies of the snapshot buffers and keeps its own', async () => {
    const worker = fakeWorker();
    const client = createCloudClient(worker);
    const sections = loaded();
    const before = sections.points.umap2.buffer.byteLength;
    await expect(client.init({ manifest: MANIFEST, sections })).resolves.toMatchObject({ type: 'ready', n: N });
    expect(worker.posted[0]).toEqual({ type: 'init', id: 1, transfer: 3 });
    // The page's own views still work: only the copies were transferred.
    expect(sections.points.umap2.buffer.byteLength).toBe(before);
    expect(sections.points.umap2.length).toBe(N * 2);
  });

  it('drops the answer to a stale layout request and delivers the newest', async () => {
    const client = createCloudClient(fakeWorker());
    await client.init({ manifest: MANIFEST, sections: loaded() });
    const older = client.layout({ dims: 3 });
    const newer = client.layout({ dims: 2 });
    const [a, b] = await Promise.all([older, newer]);
    expect(a).toBeNull();
    expect(b.type).toBe('positions');
    expect(b.dims).toBe(2);
    expect(layoutProblems(b, N)).toEqual([]);
  });

  it('drops a layout answer once a new snapshot was sent', async () => {
    const client = createCloudClient(fakeWorker());
    await client.init({ manifest: MANIFEST, sections: loaded() });
    const before = client.layout({ dims: 3 });
    const again = client.init({ manifest: MANIFEST, sections: loaded() });
    expect(await before).toBeNull();
    expect(await again).toMatchObject({ type: 'ready' });
    expect(await client.layout({ dims: 3 })).toMatchObject({ type: 'positions' });
  });

  it('drops a crowd answer once a newer crowd or layout was sent', async () => {
    const client = createCloudClient(fakeWorker());
    await client.init({ manifest: MANIFEST, sections: loaded() });
    await client.layout({ dims: 3 });
    const mask = new Uint8Array(N).fill(1);
    const older = client.crowd(mask);
    const newer = client.crowd(null);
    expect(await older).toBeNull();
    expect((await newer).crowd).toHaveLength(N);
    // The page keeps its mask: it is copied, never transferred.
    expect(mask).toHaveLength(N);
    const before = client.crowd(mask);
    const relaid = client.layout({ form: 'calendar' });
    expect(await before).toBeNull();
    expect(await relaid).toMatchObject({ type: 'positions', form: 'calendar' });
  });

  it('sends the language on screen with every layout request', async () => {
    const sent = [];
    const client = createCloudClient({ postMessage: (m) => sent.push(m), terminate() {} });
    const before = language();
    for (const code of ['nl', 'en']) {
      setLanguage(code);
      client.layout().catch(() => {}); // rejected by dispose() below
    }
    setLanguage(before);
    expect(sent.map((m) => m.language)).toEqual(['nl', 'en']);
    client.dispose();
  });

  it('copies hidden into layout requests without transferring the page buffer', async () => {
    const client = createCloudClient(fakeWorker());
    await client.init({ manifest: MANIFEST, sections: loaded() });
    const hidden = new Uint8Array(N);
    hidden[0] = 1;
    hidden[1] = 1;
    const answer = await client.layout({ form: 'clusters', showArchived: true, hidden });
    expect(hidden).toHaveLength(N);
    expect(answer.fold.valueIndex[0]).toBe(LEFT_OUT);
    expect(answer.fold.valueIndex[1]).toBe(LEFT_OUT);
    expect(answer.crowd[0]).toBe(0);
    expect(answer.crowd[1]).toBe(0);
    expect(answer.fold.counts.reduce((a, b) => a + b, 0)).toBe(N - 2);
  });

  it('rejects with the Worker’s message, and rejects everything still waiting when it stops', async () => {
    const worker = fakeWorker();
    const client = createCloudClient(worker);
    await expect(client.layout()).rejects.toThrow('layout before init');
    const waiting = client.init({ manifest: MANIFEST, sections: loaded() });
    client.dispose();
    await expect(waiting).rejects.toThrow('cloud worker closed');
    expect(worker.terminated).toBe(true);
    await expect(client.layout()).rejects.toThrow('cloud worker closed');
  });

  it('rejects what it still owes when the Worker fails to start', async () => {
    const worker = fakeWorker();
    worker.postMessage = () => {};
    const client = createCloudClient(worker);
    const waiting = client.layout();
    worker.onerror({ message: 'import failed', preventDefault() {} });
    await expect(waiting).rejects.toThrow('cloud worker failed: import failed');
  });
});

// The screenshots check the requests of a rendered page, this
// checks the entry HTML itself in every vitest run.
describe('the page shell (index.html)', () => {
  it('loads nothing from another host (no CDN, no external font)', () => {
    // A request to a third party tells it who uses the app, and fails on a network without internet (AGENTS.md, Limits).
    const html = readFileSync(new URL('../../index.html', import.meta.url), 'utf8');
    expect(html).toMatch(/<script type="module" src="\/src\/main\.jsx">/); // the file read is the real entry
    expect(html).not.toMatch(/(?:src|href)\s*=\s*["']?(?:https?:)?\/\//i);
  });
});

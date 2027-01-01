import { readFileSync, readlinkSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { NO_CAMERA, NO_CONSTELLATION, NO_COUNTRY, NO_PERSON, NO_PLACE } from './contracts.js';
import { buildPoints, columnsOf, NO_PEOPLE } from './points.js';
import { readSections } from './snapshot.js';

// The committed synthetic fixture (fixtures/snapshot-2000/README.md): every sentinel and flag of the spec.
const FIXTURE = new URL('../../../fixtures/snapshot-2000/', import.meta.url);
const VERSION = readlinkSync(new URL('current', FIXTURE));
const MANIFEST = JSON.parse(readFileSync(new URL(`${VERSION}/manifest.json`, FIXTURE), 'utf8'));
const N = MANIFEST.counts.points;
const DICT = MANIFEST.dictionaries;

function bytesOf(name) {
  const b = readFileSync(new URL(`${VERSION}/${name}`, FIXTURE));
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
}

const FILES = { points: 'points.bin', people: 'people.bin', ids: 'ids.bin' };
const sections = Object.fromEntries(
  Object.entries(FILES).map(([key, file]) => [key, readSections(bytesOf(file), MANIFEST.files[file])]),
);

/**
 * A second, independent read of the raw columns: a DataView over the file bytes at the manifest's offsets (no typed
 * array views, no shared helper), and every rule of contracts.md §3.1 written out again in another way.
 */
function rawReader(file) {
  const buf = bytesOf(file);
  const view = new DataView(buf);
  const at = Object.fromEntries(MANIFEST.files[file].sections.map((s) => [s.name, s.offset]));
  return {
    u8: (name, k) => view.getUint8(at[name] + k),
    u16: (name, k) => view.getUint16(at[name] + 2 * k, true),
    u32: (name, k) => view.getUint32(at[name] + 4 * k, true),
    i32: (name, k) => view.getInt32(at[name] + 4 * k, true),
  };
}

const P = rawReader('points.bin');
const PEOPLE = rawReader('people.bin');
const IDS = rawReader('ids.bin');

const WEEKDAY_MON0 = [6, 0, 1, 2, 3, 4, 5]; // getUTCDay(): Sunday = 0 → Monday = 0

function expected(i, minDay, maxDay) {
  const day = P.i32('date', i);
  const iso = new Date(Date.UTC(1970, 0, 1 + day)).toISOString(); // 'YYYY-MM-DDT…', also before 1970
  const flags = P.u8('flags', i);
  const dict = (name, v, none) => (v === 0xffff ? none : DICT[name][v].key);
  const people = [];
  for (let k = PEOPLE.u32('offsets', i); k < PEOPLE.u32('offsets', i + 1); k += 1) {
    people.push(DICT.people[PEOPLE.u16('indices', k)].key);
  }
  let hex = '';
  for (let k = 0; k < 16; k += 1) hex += IDS.u8('ids', 16 * i + k).toString(16).padStart(2, '0');
  const copies = P.u8('copies', i);
  return {
    i,
    id: [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-'),
    date: Date.UTC(1970, 0, 1 + day),
    t: maxDay === minDay ? 0.5 : (day - minDay) / (maxDay - minDay),
    ymd: iso.slice(0, 10),
    month: iso.slice(0, 7),
    year: iso.slice(0, 4),
    weekday: WEEKDAY_MON0[new Date(Date.UTC(1970, 0, 1 + day)).getUTCDay()],
    dayOfMonth: Number(iso.slice(8, 10)),
    constellation: dict('constellations', P.u16('constellation', i), NO_CONSTELLATION),
    strength: P.u8('strength', i) / 255,
    primaryPerson: dict('people', P.u16('primaryPerson', i), NO_PERSON),
    people,
    city: dict('cities', P.u16('city', i), NO_PLACE),
    country: dict('countries', P.u16('country', i), NO_COUNTRY),
    camera: dict('cameras', P.u16('camera', i), NO_CAMERA),
    isVideo: Boolean(flags & 1),
    favourite: Boolean(flags & 2),
    archived: Boolean(flags & 16),
    hasGps: Boolean(flags & 4),
    inDuplicateGroup: Boolean(flags & 8),
    copies: copies === 0 ? 1 : copies,
  };
}

describe('buildPoints on the fixture', () => {
  const points = buildPoints(MANIFEST, sections, N);
  let minDay = Infinity;
  let maxDay = -Infinity;
  for (let i = 0; i < N; i += 1) {
    minDay = Math.min(minDay, P.i32('date', i));
    maxDay = Math.max(maxDay, P.i32('date', i));
  }
  const want = Array.from({ length: N }, (_, i) => expected(i, minDay, maxDay));

  it('builds one point per snapshot point, every field as an independent read of the raw columns gives it', () => {
    expect(points).toHaveLength(N);
    const wrong = [];
    for (let i = 0; i < N; i += 1) {
      const got = points[i];
      for (const [field, value] of Object.entries(want[i])) {
        const same = field === 't' ? Math.abs(got.t - value) < 1e-12 : Object.is(got[field], value) || (field === 'people' && JSON.stringify(got.people) === JSON.stringify(value));
        if (!same) wrong.push(`${i}.${field}`);
      }
      if (Object.keys(got).length !== Object.keys(want[i]).length) wrong.push(`${i}: fields`);
    }
    expect(wrong.slice(0, 10)).toEqual([]);
  });

  it('covers the hard cases the fixture holds (so the comparison above is not vacuous)', () => {
    // Every one of these must occur at least once, or the field-by-field check proves less than it claims.
    const has = (f) => want.some(f);
    expect(has((p) => p.date < 0)).toBe(true); // dates before 1970: the weekday formula's negative branch
    expect(has((p) => p.constellation === NO_CONSTELLATION)).toBe(true);
    expect(has((p) => p.primaryPerson === NO_PERSON)).toBe(true);
    expect(has((p) => p.city === NO_PLACE)).toBe(true);
    expect(has((p) => p.country === NO_COUNTRY)).toBe(true);
    expect(has((p) => p.camera === NO_CAMERA)).toBe(true);
    expect(has((p) => p.copies === 255)).toBe(true); // the cap: "255 or more"
    expect(has((p) => p.people.length > 1)).toBe(true); // order within a point matters
    for (const flag of ['isVideo', 'favourite', 'archived', 'hasGps', 'inDuplicateGroup']) {
      expect(has((p) => p[flag]) && has((p) => !p[flag])).toBe(true);
    }
    expect(has((p) => p.strength === 0) || has((p) => p.strength === 1)).toBe(true);
  });

  it('keeps people in people.bin order, which is not the dictionary order', () => {
    // A point whose people are not sorted by key proves the order comes from people.bin, not from a sort.
    const unsorted = points.find((p) => p.people.some((k, j) => j > 0 && p.people[j - 1] > k));
    expect(unsorted).toBeDefined();
  });

  it('shares one frozen empty array between all points without people', () => {
    const none = points.filter((p) => p.people.length === 0);
    expect(none.length).toBeGreaterThan(1);
    for (const p of none) expect(p.people).toBe(NO_PEOPLE);
    expect(Object.isFrozen(NO_PEOPLE)).toBe(true);
    expect(() => NO_PEOPLE.push('x')).toThrow(TypeError);
  });

  it('hands the dictionary key strings through rather than copies of them', () => {
    // Interning: the value is the manifest entry's key (a string is compared by value in JS, so check the source).
    const keys = new Set(DICT.constellations.map((c) => c.key));
    for (const p of points) if (p.constellation !== NO_CONSTELLATION) expect(keys.has(p.constellation)).toBe(true);
  });

  it('gives t = 0.5 when every point has the same day', () => {
    const date = new Int32Array(N).fill(-3);
    const one = buildPoints(MANIFEST, { ...sections, points: { ...sections.points, date } }, N);
    expect(one.every((p) => p.t === 0.5 && p.ymd === '1969-12-29' && p.weekday === 0)).toBe(true);
  });

  it('refuses a dictionary index past the end of its dictionary', () => {
    const camera = Uint16Array.from(sections.points.camera);
    camera[0] = DICT.cameras.length;
    expect(() => buildPoints(MANIFEST, { ...sections, points: { ...sections.points, camera } }, N)).toThrow(
      /camera: dictionary index out of range/,
    );
  });

  it('gives the coordinate columns as the points.bin views, without a copy', () => {
    const c = columnsOf(sections);
    expect(c.umap2).toBe(sections.points.umap2);
    expect(c.umap3).toBe(sections.points.umap3);
    expect(c.lat.length).toBe(N);
    expect(c.lon.length).toBe(N);
  });
});

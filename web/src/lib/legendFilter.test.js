import { readFileSync, readlinkSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { NO_CONSTELLATION, NO_PERSON, OTHER, fold, setDictionaries, summarizeFold, valueLabel } from './contracts.js';
import {
  LEFT_OUT,
  NOBODY,
  UNNAMED,
  countsPerValue,
  isOnly,
  legendMask,
  legendRows,
  matches,
  normalize,
  onlyThis,
  personMask,
  personOptions,
  sameMask,
  toggleHidden,
  unnamedFlags,
  valueMask,
} from './legendFilter.js';
import { buildPoints } from './points.js';
import { readSections } from './snapshot.js';

// The committed synthetic fixture (fixtures/snapshot-2000/README.md): no real data.
const FIXTURE = new URL('../../../fixtures/snapshot-2000/', import.meta.url);
const VERSION = readlinkSync(new URL('current', FIXTURE));
const MANIFEST = JSON.parse(readFileSync(new URL(`${VERSION}/manifest.json`, FIXTURE), 'utf8'));
const N = MANIFEST.counts.points;
const PEOPLE_DICT = MANIFEST.dictionaries.people;

function bytesOf(name) {
  const b = readFileSync(new URL(`${VERSION}/${name}`, FIXTURE));
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
}
const FILES = { points: 'points.bin', people: 'people.bin', ids: 'ids.bin' };
const sections = Object.fromEntries(
  Object.entries(FILES).map(([key, file]) => [key, readSections(bytesOf(file), MANIFEST.files[file])]),
);
setDictionaries(MANIFEST.dictionaries);
// The points as the Worker builds them: the independent side of every check below reads their fields, never the
// typed arrays the functions under test read.
const points = buildPoints(MANIFEST, sections, N);
const constellationFold = summarizeFold(fold(points, 'constellation'), points, N);
const people = sections.people;

describe('the fixture covers the cases (so the checks below are not vacuous)', () => {
  it('has a muted constellation, noise, photos without people and people who are not the primary person', () => {
    expect(constellationFold.values).toContain(NO_CONSTELLATION);
    expect(constellationFold.values.some((v) => MANIFEST.dictionaries.constellations.some((c) => c.key === v && c.muted))).toBe(true);
    expect(points.some((p) => p.people.length === 0)).toBe(true);
    expect(points.some((p) => p.people.length > 1)).toBe(true);
    expect(PEOPLE_DICT.some((e) => e.name === null)).toBe(true);
  });
});

describe('valueMask: hiding values', () => {
  it('hiding a value masks exactly its points', () => {
    for (const v of constellationFold.values) {
      const m = valueMask(constellationFold, new Set([v]));
      const wrong = points.filter((p) => (m[p.i] === 0) !== (p.constellation === v));
      expect(wrong.map((p) => p.i).slice(0, 5), v).toEqual([]);
    }
  });

  it('"only this value" masks every other point', () => {
    const v = constellationFold.values[2];
    const hidden = onlyThis(constellationFold.values, new Set(), v);
    expect(isOnly(constellationFold.values, hidden, v)).toBe(true);
    const m = valueMask(constellationFold, hidden);
    const wrong = points.filter((p) => (m[p.i] === 1) !== (p.constellation === v));
    expect(wrong).toEqual([]);
    expect(m.reduce((s, x) => s + x, 0)).toBe(constellationFold.counts[2]);
  });

  it('"only this value" again on the same value shows everything; a click toggles one value', () => {
    const values = constellationFold.values;
    const only = onlyThis(values, new Set(), values[0]);
    expect(onlyThis(values, only, values[0]).size).toBe(0);
    expect(onlyThis(values, only, values[1])).toEqual(new Set(values.filter((v) => v !== values[1])));
    const one = toggleHidden(new Set(), values[3]);
    expect([...one]).toEqual([values[3]]);
    expect(toggleHidden(one, values[3]).size).toBe(0);
  });

  it('leaves a point that the layout left out to the page (1)', () => {
    const f = { values: ['a', 'b'], valueIndex: Uint16Array.from([0, 1, LEFT_OUT]) };
    expect([...valueMask(f, new Set(['a', 'b']))]).toEqual([0, 0, 1]);
  });
});

describe('personMask: the person filter', () => {
  // A person who is in some photos but not as their primary person: the filter must keep those photos too.
  const secondKey = (() => {
    for (const p of points) if (p.people.length > 1 && p.people[1] !== p.primaryPerson) return p.people[1];
    return null;
  })();

  it('keeps exactly the points whose people contain that person, not only the primary person', () => {
    expect(secondKey).not.toBeNull();
    const k = PEOPLE_DICT.findIndex((e) => e.key === secondKey);
    const m = personMask(people, N, k);
    const wrong = points.filter((p) => (m[p.i] === 1) !== p.people.includes(secondKey));
    expect(wrong).toEqual([]);
    // More than the primary-person points: the photos where they are second count too.
    const primaryOnly = points.filter((p) => p.primaryPerson === secondKey).length;
    expect(m.reduce((s, x) => s + x, 0)).toBeGreaterThan(primaryOnly);
  });

  it('keeps exactly the points of every person in the dictionary', () => {
    PEOPLE_DICT.forEach((entry, k) => {
      const m = personMask(people, N, k);
      const wrong = points.filter((p) => (m[p.i] === 1) !== p.people.includes(entry.key));
      expect(wrong.length, entry.key.slice(0, 8)).toBe(0);
    });
  });

  it('"Nobody recognized" keeps exactly the points without people', () => {
    const m = personMask(people, N, NOBODY);
    const wrong = points.filter((p) => (m[p.i] === 1) !== (p.people.length === 0));
    expect(wrong).toEqual([]);
    expect(points.filter((p) => p.primaryPerson === NO_PERSON).length).toBe(m.reduce((s, x) => s + x, 0));
  });

  it('"Unnamed person" keeps exactly the points with at least one unnamed person', () => {
    const unnamedKeys = new Set(PEOPLE_DICT.filter((e) => e.name === null).map((e) => e.key));
    const m = personMask(people, N, UNNAMED, unnamedFlags(PEOPLE_DICT));
    const wrong = points.filter((p) => (m[p.i] === 1) !== p.people.some((k) => unnamedKeys.has(k)));
    expect(wrong).toEqual([]);
    expect(m.some((x) => x === 1)).toBe(true);
  });
});

describe('legendMask', () => {
  it('is null when nothing is hidden and no person is picked', () => {
    expect(legendMask({ fold: constellationFold, hidden: new Set(), person: null, people })).toBeNull();
  });

  it('shows a point only when its value is shown and it passes the person filter', () => {
    const v = constellationFold.values[0];
    const m = legendMask({ fold: constellationFold, hidden: new Set([v]), person: NOBODY, people });
    const wrong = points.filter((p) => (m[p.i] === 1) !== (p.constellation !== v && p.people.length === 0));
    expect(wrong).toEqual([]);
  });

  it('sameMask compares bytes', () => {
    expect(sameMask(null, null)).toBe(true);
    expect(sameMask(Uint8Array.from([1, 0]), Uint8Array.from([1, 0]))).toBe(true);
    expect(sameMask(Uint8Array.from([1, 0]), Uint8Array.from([1, 1]))).toBe(false);
    expect(sameMask(Uint8Array.from([1]), null)).toBe(false);
  });
});

describe('the row search', () => {
  it('finds "Ecole" for "école", case-insensitive', () => {
    expect(matches('Ecole', 'école')).toBe(true);
    expect(matches('École du soir', 'ECOLE')).toBe(true);
    expect(matches('Dog & Beach', 'dog & b')).toBe(true);
    expect(matches('Dog & Beach', 'cat')).toBe(false);
    expect(normalize('  Ça   Va ')).toBe('ca va');
  });

  it('filters the rows by label', () => {
    const f = { values: ['k:1', 'k:2', 'k:3'] };
    const labels = { 'k:1': 'Ecole', 'k:2': 'Forest walks', 'k:3': 'école primaire' };
    const rows = legendRows(f, { labelOf: (v) => labels[v], query: 'école', isMuted: () => false });
    expect(rows.map((r) => r.label)).toEqual(['Ecole', 'école primaire']);
    expect(rows.map((r) => r.index)).toEqual([0, 2]);
  });
});

describe('the row order', () => {
  const labelOf = (v) => valueLabel('constellation', v);
  const mutedKey = MANIFEST.dictionaries.constellations.find((c) => c.muted).key;

  it('puts the muted constellation and then the sentinels last', () => {
    const rows = legendRows(constellationFold, { labelOf });
    expect(rows).toHaveLength(constellationFold.values.length);
    expect(rows.slice(-2).map((r) => r.value)).toEqual([mutedKey, NO_CONSTELLATION]);
    expect(rows.slice(-2).every((r) => r.muted)).toBe(true);
    expect(rows.slice(0, -2).every((r) => !r.muted)).toBe(true);
  });

  it('keeps them last after a search', () => {
    // "e" matches both of them and several plain constellations.
    const rows = legendRows(constellationFold, { labelOf, query: 'E' });
    expect(rows.length).toBeGreaterThan(3);
    expect(rows.length).toBeLessThan(constellationFold.values.length + 1);
    expect(rows.slice(-2).map((r) => r.value)).toEqual([mutedKey, NO_CONSTELLATION]);
  });

  it('partitions any order: plain values, then muted ones, then sentinels', () => {
    const f = { values: [NO_PERSON, 'm', 'a', OTHER, 'b'] };
    const rows = legendRows(f, { labelOf: (v) => v, isMuted: (v) => v === 'm' || v === NO_PERSON || v === OTHER });
    expect(rows.map((r) => r.value)).toEqual(['a', 'b', 'm', NO_PERSON, OTHER]);
    expect(rows.map((r) => r.index)).toEqual([2, 4, 1, 0, 3]);
  });
});

describe('counts and the person choices', () => {
  it('counts per value only the points that pass', () => {
    expect(countsPerValue(constellationFold, null)).toEqual(constellationFold.counts);
    const keep = personMask(people, N, NOBODY);
    const want = constellationFold.values.map((v) => points.filter((p) => p.constellation === v && p.people.length === 0).length);
    expect(countsPerValue(constellationFold, keep)).toEqual(want);
  });

  it('lists named people first (most photos first), then "Unnamed person" and "Nobody recognized"', () => {
    const options = personOptions(PEOPLE_DICT, people, constellationFold.valueIndex);
    const named = options.filter((o) => o.named);
    expect(named.length).toBe(PEOPLE_DICT.filter((e) => e.name !== null).length);
    expect(options.slice(-2).map((o) => o.id)).toEqual([UNNAMED, NOBODY]);
    for (let k = 1; k < named.length; k += 1) expect(named[k - 1].count).toBeGreaterThanOrEqual(named[k].count);
    for (const o of named) {
      const key = PEOPLE_DICT[o.id].key;
      expect(o.count).toBe(points.filter((p) => p.people.includes(key)).length);
    }
    expect(options.at(-1).count).toBe(points.filter((p) => p.people.length === 0).length);
  });

  it('counts only the points in the layout', () => {
    const vi = Uint16Array.from(constellationFold.valueIndex);
    vi.fill(LEFT_OUT);
    expect(personOptions(PEOPLE_DICT, people, vi)).toEqual([]);
  });

  it('keeps the picked choice listed (with 0) when the layout holds none of its photos', () => {
    const vi = Uint16Array.from(constellationFold.valueIndex);
    vi.fill(LEFT_OUT);
    const k = PEOPLE_DICT.findIndex((e) => e.name !== null);
    expect(personOptions(PEOPLE_DICT, people, vi, k)).toEqual([{ id: k, label: PEOPLE_DICT[k].name, count: 0, named: true }]);
    expect(personOptions(PEOPLE_DICT, people, vi, UNNAMED).map((o) => [o.id, o.count])).toEqual([[UNNAMED, 0]]);
    expect(personOptions(PEOPLE_DICT, people, vi, NOBODY).map((o) => [o.id, o.count])).toEqual([[NOBODY, 0]]);
  });
});

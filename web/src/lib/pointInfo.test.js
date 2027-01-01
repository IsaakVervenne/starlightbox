// The text fields of a point on the committed synthetic fixture (fixtures/snapshot-2000/README.md):
// made-up names ("Person 7", "Place 3"), no real data.
import { readFileSync, readlinkSync } from 'node:fs';
import { gunzipSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { readSections } from './snapshot.js';
import { setLanguage } from './i18n.js';
import { COPIES_CAP, FLAG, NONE, badgesOf, copiesText, dateText, peopleText, placeText, pointInfo } from './pointInfo.js';

// The Dutch texts, word for word; i18n.test.js covers English.
setLanguage('nl');

const FIXTURE = new URL('../../../fixtures/snapshot-2000/', import.meta.url);
const VERSION = readlinkSync(new URL('current', FIXTURE));
const MANIFEST = JSON.parse(readFileSync(new URL(`${VERSION}/manifest.json`, FIXTURE), 'utf8'));
const sectionsOf = (file) => {
  const b = readFileSync(new URL(`${VERSION}/${file}`, FIXTURE));
  return readSections(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength), MANIFEST.files[file]);
};
const SNAPSHOT = {
  manifest: MANIFEST,
  sections: { points: sectionsOf('points.bin'), people: sectionsOf('people.bin') },
};
const CAPTIONS = JSON.parse(gunzipSync(readFileSync(new URL(`${VERSION}/captions.json.gz`, FIXTURE))).toString('utf8'));
const { points, people } = SNAPSHOT.sections;
const n = MANIFEST.counts.points;

/** The first point of the fixture that `test` accepts; fails the test when there is none. */
function first(test) {
  for (let i = 0; i < n; i++) if (test(i)) return i;
  throw new Error('the fixture has no such point');
}
const peopleOf = (i) => [...people.indices.subarray(people.offsets[i], people.offsets[i + 1])];
const nameOf = (k) => MANIFEST.dictionaries.people[k].name;

describe('pointInfo on the fixture', () => {
  it('writes a date before 1970 in words', () => {
    const i = first((k) => points.date[k] < 0);
    // Day −1197 is 22 September 1966; the fixture's first day.
    expect(points.date[i]).toBe(-1197);
    expect(pointInfo(SNAPSHOT, i).date).toBe('donderdag 22 september 1966');
    expect(dateText(-1)).toBe('woensdag 31 december 1969');
    expect(dateText(16508)).toBe('zaterdag 14 maart 2015');
  });

  it('has no place for a point without city and country, and the country alone without a city', () => {
    const none = first((k) => points.city[k] === NONE && points.country[k] === NONE);
    expect(pointInfo(SNAPSHOT, none).place).toBeNull();
    const countryOnly = first((k) => points.city[k] === NONE && points.country[k] !== NONE);
    expect(pointInfo(SNAPSHOT, countryOnly).place).toBe(MANIFEST.dictionaries.countries[points.country[countryOnly]].name);
    const both = first((k) => points.city[k] !== NONE && points.country[k] !== NONE);
    expect(pointInfo(SNAPSHOT, both).place).toMatch(/^Place \d+, Country \d+$/);
  });

  it('names an unnamed person "Unnamed person"', () => {
    const alone = first((k) => peopleOf(k).length === 1 && nameOf(peopleOf(k)[0]) === null);
    expect(pointInfo(SNAPSHOT, alone).people).toBe('Persoon zonder naam');
    const mixed = first((k) => peopleOf(k).length === 2 && nameOf(peopleOf(k)[0]) === null && nameOf(peopleOf(k)[1]) !== null);
    expect(pointInfo(SNAPSHOT, mixed).people).toBe(`${nameOf(peopleOf(mixed)[1])} en Persoon zonder naam`);
  });

  it('names five people at most and counts the rest', () => {
    const crowd = first((k) => peopleOf(k).length === 6 && peopleOf(k).filter((p) => nameOf(p) === null).length === 1);
    const named = peopleOf(crowd).map(nameOf).filter((s) => s !== null);
    expect(pointInfo(SNAPSHOT, crowd).people).toBe(`${named.join(', ')} en 1 andere`);
    expect(peopleText(['A', 'B', 'C', 'D', 'E', 'F', 'G'])).toBe('A, B, C, D, E en 2 anderen');
    expect(peopleText([null, null, 'A'])).toBe('A en 2 personen zonder naam');
  });

  it('has no people line for a point without people', () => {
    const i = first((k) => peopleOf(k).length === 0);
    expect(pointInfo(SNAPSHOT, i).people).toBeNull();
  });

  it('gives a video its badge', () => {
    const i = first((k) => points.flags[k] & FLAG.VIDEO);
    expect(pointInfo(SNAPSHOT, i).badges.map((b) => b.key)).toContain('video');
    expect(pointInfo(SNAPSHOT, i).badges.find((b) => b.key === 'video').text).toBe('Video');
  });

  it('says "255 of meer" for a point standing for 255 or more copies', () => {
    const i = first((k) => points.copies[k] === COPIES_CAP);
    expect(pointInfo(SNAPSHOT, i).badges.find((b) => b.key === 'copies').text).toBe('255 of meer exacte kopieën');
    const few = first((k) => points.copies[k] > 1 && points.copies[k] < COPIES_CAP);
    expect(pointInfo(SNAPSHOT, few).badges.find((b) => b.key === 'copies').text).toBe(`${points.copies[few]} exacte kopieën`);
    const one = first((k) => points.copies[k] === 1 && points.flags[k] === 0);
    expect(pointInfo(SNAPSHOT, one).badges).toEqual([]);
  });

  it('reads the caption: undefined while loading, null when the photo has none', () => {
    const withCaption = first((k) => typeof CAPTIONS[k] === 'string');
    const without = first((k) => CAPTIONS[k] === null);
    expect(pointInfo(SNAPSHOT, withCaption).caption).toBeUndefined();
    expect(pointInfo(SNAPSHOT, withCaption, CAPTIONS).caption).toBe(CAPTIONS[withCaption]);
    expect(pointInfo(SNAPSHOT, without, CAPTIONS).caption).toBeNull();
  });
});

describe('the field helpers', () => {
  it('orders the badges and leaves out what is not set', () => {
    const all = FLAG.VIDEO | FLAG.FAVOURITE | FLAG.GPS | FLAG.DUPLICATE | FLAG.ARCHIVED;
    expect(badgesOf(all, 3).map((b) => b.text)).toEqual(['Video', 'Favoriet', 'Gearchiveerd', '3 exacte kopieën']);
    expect(badgesOf(FLAG.GPS | FLAG.DUPLICATE, 1)).toEqual([]);
  });

  it('has no copies text for a point that stands for itself', () => {
    expect(copiesText(1)).toBeNull();
    expect(copiesText(2)).toBe('2 exacte kopieën');
  });

  it('skips a dictionary entry without a name and an index past the dictionary', () => {
    const dicts = { cities: [{ key: 'ci:0', name: null }], countries: [{ key: 'co:0', name: 'Land' }] };
    expect(placeText(dicts, 0, 0)).toBe('Land');
    expect(placeText(dicts, 5, NONE)).toBeNull();
  });
});

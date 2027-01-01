import { readFileSync } from 'node:fs';
import { afterEach, describe, expect, it } from 'vitest';
import {
  DEFAULT_FILTERS,
  DEFAULT_TOP_N,
  DIMENSIONS,
  FORMS,
  LAYOUT_RADIUS,
  NO_CAMERA,
  NO_CONSTELLATION,
  NO_COUNTRY,
  NO_PERSON,
  NO_PLACE,
  ORDER_BY,
  OTHER,
  SENTINELS,
  SIZE_BY,
  availableDimensions,
  axisLabelsFor,
  dimension,
  fold,
  foldFor,
  form,
  formForShortcut,
  hiddenAsArchived,
  hintFor,
  isMuted,
  layoutProblems,
  minCountFor,
  pointOrder,
  setDictionaries,
  sizeValue,
  summarizeFold,
  topNFor,
  valueLabel,
} from './contracts.js';
import { setLanguage } from './i18n.js';

// The Dutch texts, word for word; i18n.test.js covers English.
setLanguage('nl');

// Synthetic points only: every field of §3 with a harmless default.
const DAY = 86_400_000;
const NO_PEOPLE = Object.freeze([]);
function pt(i, over = {}) {
  return {
    i,
    id: `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`,
    date: 19_723 * DAY, // 2024-01-01
    t: 0,
    ymd: '2024-01-01',
    month: '2024-01',
    year: '2024',
    weekday: 0,
    dayOfMonth: 1,
    constellation: NO_CONSTELLATION,
    strength: 0,
    primaryPerson: NO_PERSON,
    people: NO_PEOPLE,
    city: NO_PLACE,
    country: NO_COUNTRY,
    camera: NO_CAMERA,
    isVideo: false,
    favourite: false,
    archived: false,
    hasGps: false,
    inDuplicateGroup: false,
    copies: 1,
    ...over,
  };
}
/** `count` points per value of field `field`, in the order given. */
function pointsWith(field, countsByValue) {
  const out = [];
  for (const [value, count] of countsByValue) for (let k = 0; k < count; k += 1) out.push(pt(out.length, { [field]: value }));
  return out;
}

const EMPTY_DICTS = { constellations: [], people: [], cities: [], countries: [], cameras: [] };
afterEach(() => setDictionaries(EMPTY_DICTS));

describe('module shape', () => {
  it('imports i18n.js and no other module (contracts.md §2)', () => {
    const src = readFileSync(new URL('./contracts.js', import.meta.url), 'utf8').replace("import { localized, t } from './i18n.js';", '');
    expect(src).not.toMatch(/^\s*import[\s{*'"]/m);
    expect(src).not.toMatch(/\bimport\s*\(/);
    expect(src).not.toMatch(/\brequire\s*\(/);
    // A re-export is a module dependency too.
    expect(src).not.toMatch(/^\s*export\s[^;]*\bfrom\s*['"]/m);
  });

  it('has the fixed values of §5.1', () => {
    expect(OTHER).toBe('Other');
    expect([NO_CONSTELLATION, NO_PERSON, NO_PLACE, NO_COUNTRY, NO_CAMERA]).toEqual([
      '(no constellation)',
      '(no person)',
      '(no place)',
      '(no country)',
      '(no camera)',
    ]);
    expect([...SENTINELS].sort()).toEqual([OTHER, NO_CONSTELLATION, NO_PERSON, NO_PLACE, NO_COUNTRY, NO_CAMERA].sort());
    expect(LAYOUT_RADIUS).toBe(100);
    expect(DEFAULT_TOP_N).toBe(24);
  });
});

describe('valueLabel (§5.5)', () => {
  const DICTS = {
    constellations: [
      { key: 'k:3', name: 'beach sunset', nameSource: 'ctfidf', muted: false },
      { key: 'k:17', name: null, nameSource: null, muted: false },
    ],
    people: [
      { key: 'p:a:1', name: 'Alex' },
      { key: 'p:a:2', name: null },
    ],
    cities: [{ key: 'ci:4c7045bf3decaa82', name: 'Exampleville' }],
    countries: [{ key: 'co:705e215a7e07d65a', name: 'Exampleland' }],
    cameras: [{ key: 'ca:f5a2adfafde18bf7', name: 'ExampleMake Cam 1' }],
  };

  // One row per row of the §5.5 table, in its order.
  const ROWS = [
    ['constellation', OTHER, 'Overige'],
    ['constellation', NO_CONSTELLATION, 'Geen sterrenbeeld'],
    ['primaryPerson', NO_PERSON, 'Niemand herkend'],
    ['person', NO_PERSON, 'Niemand herkend'],
    ['city', NO_PLACE, 'Geen plaats'],
    ['country', NO_COUNTRY, 'Geen land'],
    ['camera', NO_CAMERA, 'Onbekende camera'],
    ['mediaType', 'photo', 'Foto'],
    ['mediaType', 'video', 'Video'],
    ['favourite', 'yes', 'Favoriet'],
    ['favourite', 'no', 'Geen favoriet'],
    ['archived', 'no', 'Tijdlijn'],
    ['archived', 'yes', 'Archief'],
    ['gps', 'yes', 'Met locatie'],
    ['gps', 'no', 'Zonder locatie'],
    ['copies', 'single', 'Geen kopie'],
    ['copies', 'similar', 'In een duplicaatgroep van Immich'],
    ['copies', 'exact', 'Exacte kopieën samengevoegd'],
    ['weekday', '0', 'maandag'],
    ['weekday', '6', 'zondag'],
    ['month', '2024-01', 'jan 2024'],
    ['month', '2024-03', 'mrt 2024'],
    ['year', '2024', '2024'],
    ['constellation', 'k:3', 'beach sunset'],
    ['constellation', 'k:17', 'Sterrenbeeld 17'],
    ['primaryPerson', 'p:a:1', 'Alex'],
    ['primaryPerson', 'p:a:2', 'Persoon zonder naam'],
    ['person', 'p:a:1', 'Alex'],
    ['person', 'p:a:2', 'Persoon zonder naam'],
    ['city', 'ci:4c7045bf3decaa82', 'Exampleville'],
    ['country', 'co:705e215a7e07d65a', 'Exampleland'],
    ['camera', 'ca:f5a2adfafde18bf7', 'ExampleMake Cam 1'],
    ['constellation', 'k:999', 'k:999'],
    ['city', 'ci:0000000000000000', 'ci:0000000000000000'],
    ['weekday', '7', '7'],
    ['month', 'not-a-month', 'not-a-month'],
    ['noSuchDimension', 'whatever', 'whatever'],
  ];

  it.each(ROWS)('%s %s reads "%s"', (dim, value, label) => {
    setDictionaries(DICTS);
    expect(valueLabel(dim, value)).toBe(label);
  });

  it('takes a Dimension as well as a key', () => {
    setDictionaries(DICTS);
    expect(valueLabel(dimension('constellation'), 'k:17')).toBe('Sterrenbeeld 17');
  });

  it('forgets the names of the last snapshot on the next setDictionaries', () => {
    setDictionaries(DICTS);
    expect(valueLabel('person', 'p:a:1')).toBe('Alex');
    setDictionaries(EMPTY_DICTS);
    expect(valueLabel('person', 'p:a:1')).toBe('p:a:1');
  });
});

describe('isMuted', () => {
  it('is true for every sentinel and false for a plain value', () => {
    for (const s of SENTINELS) expect(isMuted(s)).toBe(true);
    expect(isMuted('k:5')).toBe(false);
  });

  it('follows the muted flag of the last setDictionaries', () => {
    setDictionaries({ ...EMPTY_DICTS, constellations: [{ key: 'k:5', name: 'junk', muted: true }] });
    expect(isMuted('k:5')).toBe(true);
    setDictionaries({ ...EMPTY_DICTS, constellations: [{ key: 'k:5', name: 'junk' }] });
    expect(isMuted('k:5')).toBe(false);
  });
});

describe('dimensions (§4, §5.2)', () => {
  it('lists the §4 table in its order with its labels and flags', () => {
    expect(DIMENSIONS.map((d) => [d.key, d.label])).toEqual([
      ['constellation', 'Sterrenbeeld'],
      ['primaryPerson', 'Hoofdpersoon'],
      ['person', 'Personen'],
      ['city', 'Stad'],
      ['country', 'Land'],
      ['camera', 'Camera'],
      ['year', 'Jaar'],
      ['month', 'Maand'],
      ['weekday', 'Weekdag'],
      ['mediaType', 'Soort'],
      ['favourite', 'Favoriet'],
      ['archived', 'Archief'],
      ['gps', 'Locatie'],
      ['copies', 'Kopieën'],
    ]);
    expect(dimension('constellation').fold).toBe(false);
    expect(dimension('person').multi).toBe(true);
    expect(DIMENSIONS.filter((d) => d.time).map((d) => d.key)).toEqual(['year', 'month', 'weekday']);
    expect(DIMENSIONS.filter((d) => d.ordered).map((d) => d.key)).toEqual([
      'year',
      'month',
      'weekday',
      'mediaType',
      'favourite',
      'archived',
      'gps',
      'copies',
    ]);
  });

  it('finds a dimension by key, passes one through, and gives undefined for an unknown key', () => {
    const d = dimension('city');
    expect(d.key).toBe('city');
    expect(dimension(d)).toBe(d);
    expect(dimension('category')).toBeUndefined();
  });

  it('reads the values of each point field', () => {
    const p = pt(0, { isVideo: true, favourite: true, hasGps: true, archived: true, weekday: 4 });
    expect(dimension('mediaType').valueOf(p)).toBe('video');
    expect(dimension('favourite').valueOf(p)).toBe('yes');
    expect(dimension('archived').valueOf(p)).toBe('yes');
    expect(dimension('gps').valueOf(p)).toBe('yes');
    expect(dimension('weekday').valueOf(p)).toBe('4');
    expect(dimension('mediaType').valueOf(pt(1))).toBe('photo');
  });

  it("gives copies 'exact' over 'similar' when both hold", () => {
    const copies = dimension('copies').valueOf;
    expect(copies(pt(0))).toBe('single');
    expect(copies(pt(0, { inDuplicateGroup: true }))).toBe('similar');
    expect(copies(pt(0, { copies: 3 }))).toBe('exact');
    expect(copies(pt(0, { copies: 3, inDuplicateGroup: true }))).toBe('exact');
  });

  it('gives person every key, or NO_PERSON for a point without people', () => {
    const people = dimension('person').valuesOf;
    expect(people(pt(0, { people: ['p:a:1', 'p:a:2'] }))).toEqual(['p:a:1', 'p:a:2']);
    expect(people(pt(0))).toEqual([NO_PERSON]);
  });

  it('availableDimensions never offers person, nor primaryPerson without people, nor archived while hidden', () => {
    const keys = (dims) => dims.map((d) => d.key);
    const all = keys(availableDimensions({ hasPeople: true }, { showArchived: true }));
    expect(all).not.toContain('person');
    expect(all).toContain('primaryPerson');
    expect(all).toContain('archived');
    expect(keys(availableDimensions({ hasPeople: false }, { showArchived: true }))).not.toContain('primaryPerson');
    expect(keys(availableDimensions({ hasPeople: true }, { showArchived: false }))).not.toContain('archived');
    expect(keys(availableDimensions({ hasPeople: true }, DEFAULT_FILTERS))).not.toContain('archived');
    expect(all).toEqual(DIMENSIONS.filter((d) => d.key !== 'person').map((d) => d.key));
  });
});

describe('fold (§5.4)', () => {
  it('keeps all 30 constellations with topN 24: no OTHER', () => {
    const counts = Array.from({ length: 30 }, (_, k) => [`k:${k}`, 30 - k]);
    const F = fold(pointsWith('constellation', counts), 'constellation', 24);
    expect(F.values).toHaveLength(30);
    expect(F.values).not.toContain(OTHER);
    expect(F.folded).toBe(false);
    expect(F.values[0]).toBe('k:0');
  });

  it('ignores minCount for constellation', () => {
    const F = fold(pointsWith('constellation', [['k:1', 5], ['k:2', 1]]), 'constellation', 24, OTHER, { minCount: 3 });
    expect(F.values).toEqual(['k:1', 'k:2']);
    expect(F.folded).toBe(false);
  });

  it('puts sentinels and a muted constellation last, whatever their counts', () => {
    setDictionaries({ ...EMPTY_DICTS, constellations: [{ key: 'k:9', name: 'junk', muted: true }] });
    const points = pointsWith('constellation', [
      [NO_CONSTELLATION, 50],
      ['k:9', 40],
      ['k:1', 3],
      ['k:2', 7],
    ]);
    const F = fold(points, 'constellation');
    expect(F.values).toEqual(['k:2', 'k:1', NO_CONSTELLATION, 'k:9']);
    expect(F.counts).toEqual([7, 3, 50, 40]);
  });

  it('ranks by count, then by value text', () => {
    const F = fold(pointsWith('city', [['ci:b', 2], ['ci:a', 2], ['ci:c', 5]]), 'city');
    expect(F.values).toEqual(['ci:c', 'ci:a', 'ci:b']);
  });

  it('keeps the natural order of an ordered dimension whatever the counts, and never folds it', () => {
    const months = pointsWith('month', [['2024-03', 1], ['2024-01', 9], ['2024-02', 5]]);
    const F = fold(months, 'month', 1, OTHER, { minCount: 3 });
    expect(F.values).toEqual(['2024-01', '2024-02', '2024-03']);
    expect(F.folded).toBe(false);
    const flags = [pt(0, { favourite: false }), pt(1, { favourite: false }), pt(2, { favourite: true })];
    expect(fold(flags, 'favourite').values).toEqual(['yes', 'no']);
  });

  it('folds an unordered dimension past topN into OTHER, last', () => {
    const counts = Array.from({ length: 30 }, (_, k) => [`ci:${String(k).padStart(2, '0')}`, 40 - k]);
    const points = pointsWith('city', counts);
    const F = fold(points, 'city', 24);
    expect(F.values).toHaveLength(25);
    expect(F.values.at(-1)).toBe(OTHER);
    expect(F.folded).toBe(true);
    expect(F.counts.at(-1)).toBe(11 + 12 + 13 + 14 + 15 + 16);
    expect(F.of(points.at(-1))).toBe(OTHER);
    expect(F.indexOf(points[0])).toBe(0);
  });

  it('folds values under minCount into OTHER, unless no value reaches it', () => {
    const F = fold(pointsWith('city', [['ci:a', 10], ['ci:b', 5], ['ci:c', 2], ['ci:d', 1]]), 'city', 24, OTHER, {
      minCount: 3,
    });
    expect(F.values).toEqual(['ci:a', 'ci:b', OTHER]);
    expect(F.counts).toEqual([10, 5, 3]);
    const none = fold(pointsWith('city', [['ci:a', 2], ['ci:b', 1]]), 'city', 24, OTHER, { minCount: 3 });
    expect(none.values).toEqual(['ci:a', 'ci:b']);
    expect(none.folded).toBe(false);
  });

  it('refuses person and an unknown dimension', () => {
    expect(() => fold([pt(0)], 'person')).toThrow('Not an axis: person');
    expect(() => fold([pt(0)], 'category')).toThrow('Unknown dimension: category');
  });
});

describe('summarizeFold (§7)', () => {
  it('gives each point index its value position, and 0xFFFF to a point not in the fold', () => {
    const points = [pt(0, { city: 'ci:a' }), pt(2, { city: 'ci:b' }), pt(3, { city: 'ci:a' })];
    const S = summarizeFold(fold(points, 'city'), points, 5);
    expect(S.dim).toBe('city');
    expect(S.values).toEqual(['ci:a', 'ci:b']);
    expect(S.counts).toEqual([2, 1]);
    expect(S.folded).toBe(false);
    expect(S.valueIndex).toBeInstanceOf(Uint16Array);
    expect([...S.valueIndex]).toEqual([0, 0xffff, 1, 0, 0xffff]);
    // It crosses the Worker boundary: structured clone copies it whole.
    expect(structuredClone(S)).toEqual(S);
  });
});

describe('pointOrder (§5.6)', () => {
  const sorted = (points, orderBy, seed) => [...points].sort(pointOrder(orderBy, seed)).map((p) => p.i);

  it('date: by date, a tie by point index', () => {
    // Tied points come in reverse index order: Array.prototype.sort is stable, so only the tie-break puts them right.
    const points = [pt(2, { date: 3 * DAY }), pt(3, { date: 1 * DAY }), pt(0, { date: 3 * DAY }), pt(1, { date: 1 * DAY })];
    expect(sorted(points, 'date')).toEqual([1, 3, 0, 2]);
    expect(sorted(points, 'no such order')).toEqual([1, 3, 0, 2]);
  });

  it('strength: strongest first, a tie by point index', () => {
    const points = [pt(2, { strength: 0.2 }), pt(1, { strength: 0.9 }), pt(0, { strength: 0.2 }), pt(3, { strength: 1 })];
    expect(sorted(points, 'strength')).toEqual([3, 1, 0, 2]);
  });

  it("random: a stable shuffle from the seed, a tie by point index", () => {
    const points = Array.from({ length: 12 }, (_, i) => pt(i));
    const key = (i, seed) => Math.imul((i + 1) ^ seed, 0x9e3779b1) >>> 0;
    const expected = (seed) => points.map((p) => p.i).sort((a, b) => key(a, seed) - key(b, seed));
    expect(sorted(points, 'random', 7)).toEqual(expected(7));
    expect(sorted(points, 'random', 7)).toEqual(sorted([...points].reverse(), 'random', 7));
    expect(sorted(points, 'random', 8)).not.toEqual(sorted(points, 'random', 7));
    // The key is a bijection of i, so a tie needs the same i: then the order is equal.
    expect(pointOrder('random', 7)(pt(4), pt(4, { date: 9 * DAY }))).toBe(0);
  });

  it('lists the three ORDER_BY ids with Dutch labels', () => {
    expect(ORDER_BY).toEqual([
      { id: 'date', label: 'Datum' },
      { id: 'strength', label: 'Binding met sterrenbeeld' },
      { id: 'random', label: 'Willekeurig' },
    ]);
  });
});

describe('forms (§5.7)', () => {
  // The §5.7 table, field by field. An empty cell is an absent field.
  const TABLE = [
    {
      id: 'meaning',
      label: 'Betekenis',
      axes: ['primary'],
      axisLabels: ['Kleur volgens'],
      supports2D: true,
      supports3D: true,
      defaultDims: 3,
      defaultPrimary: 'constellation',
      shortcut: '1',
      hint: "Gelijkaardige foto's liggen dicht bij elkaar. Elk sterrenbeeld is een nevel met een naam.",
    },
    {
      id: 'clusters',
      label: 'Clusters',
      axes: ['primary', 'secondary'],
      axisLabels: ['Clusters volgens', 'Daarbinnen volgens'],
      supports2D: true,
      supports3D: true,
      defaultDims: 3,
      defaultPrimary: 'primaryPerson',
      minCount: 3,
      shortcut: '2',
      hint: 'Een wolk per waarde, en kleinere wolken erin per waarde van de tweede as.',
    },
    {
      id: 'calendar',
      label: 'Kalender',
      axes: ['primary'],
      axisLabels: ['Kleur volgens'],
      supports2D: true,
      supports3D: true,
      defaultDims: 2,
      defaultPrimary: 'constellation',
      shortcut: '3',
      hint: "Een vak per maand, een rij per jaar. De stippen erin zijn de foto's van die maand.",
    },
    {
      id: 'map',
      label: 'Kaart',
      axes: ['primary'],
      axisLabels: ['Kleur volgens'],
      supports2D: true,
      supports3D: false,
      defaultDims: 2,
      defaultPrimary: 'constellation',
      shortcut: '4',
      hint: "Foto's met een locatie op de wereldkaart. Foto's zonder locatie in een vage ring eromheen.",
    },
  ];

  it('FORMS matches the table', () => {
    expect(FORMS.map((f) => f.id)).toEqual(TABLE.map((row) => row.id));
  });

  it.each(TABLE)('$id matches its row field by field', (row) => {
    expect(form(row.id)).toStrictEqual(row);
    expect(dimension(row.defaultPrimary)).toBeDefined();
  });

  it('topNFor, minCountFor, foldFor', () => {
    expect(topNFor('meaning')).toBe(DEFAULT_TOP_N);
    expect(topNFor('clusters', 10)).toBe(10);
    expect(topNFor('clusters', 'x')).toBe(DEFAULT_TOP_N);
    expect(minCountFor('clusters')).toBe(3);
    expect(minCountFor('meaning')).toBe(1);
    expect(minCountFor('nope')).toBe(1);
    const points = pointsWith('city', [['ci:a', 5], ['ci:b', 1]]);
    expect(foldFor('clusters', points, 'city').values).toEqual(['ci:a', OTHER]);
    expect(foldFor('meaning', points, 'city').values).toEqual(['ci:a', 'ci:b']);
  });

  it('axisLabelsFor, hintFor and formForShortcut', () => {
    expect(axisLabelsFor('clusters', 3)).toEqual(['Clusters volgens', 'Daarbinnen volgens']);
    expect(axisLabelsFor('map', 2)).toEqual(['Kleur volgens']);
    expect(axisLabelsFor('nope', 2)).toEqual([]);
    expect(hintFor('calendar', 2)).toBe(form('calendar').hint);
    expect(hintFor('nope', 2)).toBe('');
    expect(formForShortcut('1').id).toBe('meaning');
    expect(formForShortcut('4').id).toBe('map');
    expect(formForShortcut('9')).toBeUndefined();
  });
});

describe('size, filters and the layout check (§5.8)', () => {
  it('SIZE_BY and sizeValue', () => {
    expect(SIZE_BY).toEqual([
      { id: 'uniform', label: 'Even groot' },
      { id: 'people', label: 'Aantal personen' },
      { id: 'favourite', label: 'Favorieten groter' },
    ]);
    const p = pt(0, { people: ['p:a:1', 'p:a:2', 'p:a:3'], favourite: true });
    expect(sizeValue(p, 'uniform')).toBe(1);
    expect(sizeValue(p, 'people')).toBeCloseTo(Math.log1p(3));
    expect(sizeValue(pt(1), 'people')).toBe(0);
    expect(sizeValue(p, 'favourite')).toBe(1);
    expect(sizeValue(pt(1), 'favourite')).toBe(0);
  });

  it('DEFAULT_FILTERS hides archived photos', () => {
    expect(DEFAULT_FILTERS).toEqual({ showArchived: false, search: '', range: null });
    expect(Object.isFrozen(DEFAULT_FILTERS)).toBe(true);
    expect(hiddenAsArchived(pt(0, { archived: true }), false)).toBe(true);
    expect(hiddenAsArchived(pt(0, { archived: true }), true)).toBe(false);
    expect(hiddenAsArchived(pt(0), false)).toBe(false);
  });

  it('layoutProblems', () => {
    const ok = { positions: new Float32Array(6), anchors: [] };
    expect(layoutProblems(ok, 2)).toEqual([]);
    expect(layoutProblems({ positions: [0, 0, 0], anchors: [] }, 1)).toEqual(['positions is not a Float32Array']);
    expect(layoutProblems(ok, 3)).toEqual(['positions has 6 numbers, want 9']);
    expect(layoutProblems({ positions: Float32Array.of(0, NaN, 0), anchors: [] }, 1)).toEqual([
      'positions[1] is not finite',
    ]);
    expect(layoutProblems({ positions: Float32Array.of(0, 0, 161) }, 1)).toEqual([
      'positions[2] = 161 is outside ±160',
      'anchors is not an array',
    ]);
  });
});

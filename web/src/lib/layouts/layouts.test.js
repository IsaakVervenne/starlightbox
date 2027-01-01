import { readFileSync, readlinkSync, statSync } from 'node:fs';
import { afterEach, describe, expect, it } from 'vitest';
import {
  NO_CAMERA,
  NO_CONSTELLATION,
  NO_COUNTRY,
  NO_PERSON,
  NO_PLACE,
  OTHER,
  dimension,
  layoutProblems,
  minCountFor,
} from '../contracts.js';
import { mulberry32 } from '../random.js';
import { setLanguage } from '../i18n.js';
import { MAX_EMPTY_YEARS, calendar, monthLabel, yearRows } from './calendar.js';
import { clusters, packBalls } from './clusters.js';
import {
  MAP_HALF_HEIGHT,
  MAP_HALF_WIDTH,
  RING_INNER,
  isOnMap,
  latOfY,
  lonOfX,
  map,
  spreadSpot,
  xOfLon,
  yOfLat,
} from './map.js';

// The Dutch texts, word for word; i18n.test.js covers English.
setLanguage('nl');

// Synthetic points only: the calendar fields come from the date the way the Worker derives them
// (contracts.md §3.1): UTC arithmetic on the day number, Monday = 0.
const DAY = 86_400_000;
const pad = (v) => String(v).padStart(2, '0');

function makePoint(i, day, fields = {}) {
  const d = new Date(day * DAY);
  const year = String(d.getUTCFullYear());
  const month = `${year}-${pad(d.getUTCMonth() + 1)}`;
  return {
    i,
    id: `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`,
    date: day * DAY,
    t: 0.5,
    ymd: `${month}-${pad(d.getUTCDate())}`,
    month,
    year,
    weekday: (((day + 3) % 7) + 7) % 7,
    dayOfMonth: d.getUTCDate(),
    constellation: NO_CONSTELLATION,
    strength: 0,
    primaryPerson: NO_PERSON,
    people: [],
    city: NO_PLACE,
    country: NO_COUNTRY,
    camera: NO_CAMERA,
    isVideo: false,
    favourite: false,
    archived: false,
    hasGps: false,
    inDuplicateGroup: false,
    copies: 1,
    ...fields,
  };
}

const dayOf = (y, m, d) => Date.UTC(y, m - 1, d) / DAY;

/**
 * 2,000 points over 2019–2024 with every sentinel: about a tenth of each dictionary axis is its "nothing" value, a
 * few values have one or two points (so minCount has something to fold), and 60 % have no GPS (NaN), the others
 * spread over the globe with one crowded spot (in the Atlantic: no real place).
 */
function syntheticSet(n = 2000) {
  const rand = mulberry32(62);
  const pick = (k, none, prefix) => (rand() < 0.1 ? none : `${prefix}:${Math.floor(rand() ** 2 * k)}`);
  const d0 = dayOf(2019, 1, 1);
  const d1 = dayOf(2024, 12, 31);
  const lat = new Float32Array(n);
  const lon = new Float32Array(n);
  const points = [];
  for (let i = 0; i < n; i += 1) {
    const gps = rand() < 0.4;
    const home = gps && rand() < 0.5;
    lat[i] = gps ? (home ? 12.5 : rand() * 180 - 90) : NaN;
    lon[i] = gps ? (home ? -45.25 : rand() * 360 - 180) : NaN;
    points.push(
      makePoint(i, d0 + Math.floor(rand() * (d1 - d0 + 1)), {
        constellation: pick(40, NO_CONSTELLATION, 'k'),
        strength: rand(),
        primaryPerson: pick(60, NO_PERSON, 'p'),
        city: pick(80, NO_PLACE, 'ci'),
        country: pick(12, NO_COUNTRY, 'co'),
        camera: pick(6, NO_CAMERA, 'ca'),
        isVideo: rand() < 0.1,
        favourite: rand() < 0.05,
        hasGps: gps,
      }),
    );
  }
  return { points, columns: { lat, lon } };
}

const SET = syntheticSet();

/** The committed synthetic fixture's photos (only their dates), and the years they are from. */
function fixtureYears() {
  const dir = new URL('../../../../fixtures/snapshot-2000/', import.meta.url);
  const version = readlinkSync(new URL('current', dir));
  const manifest = JSON.parse(readFileSync(new URL(`${version}/manifest.json`, dir), 'utf8'));
  const section = manifest.files['points.bin'].sections.find((x) => x.name === 'date');
  const file = readFileSync(new URL(`${version}/points.bin`, dir));
  const points = Array.from({ length: manifest.counts.points }, (_, i) => makePoint(i, file.readInt32LE(section.offset + 4 * i)));
  return { points, years: new Set(points.map((p) => p.year)) };
}

const bytes = (a) => Buffer.from(a.buffer, a.byteOffset, a.byteLength).toString('hex');
/** Everything a layout returns, as one comparable string. */
const fingerprint = (out) =>
  JSON.stringify({
    positions: bytes(out.positions),
    anchors: out.anchors,
    lines: out.guides ? bytes(out.guides.lines) : null,
    labels: out.guides ? out.guides.labels : null,
  });

const opts = (primary, dims, extra = {}) => ({
  primary: dimension(primary),
  orderBy: 'date',
  sizeBy: 'uniform',
  seed: 3,
  dims,
  columns: SET.columns,
  ...extra,
});

// The forms of contracts.md §5.7 but *Meaning* (meaning.test.js), each with the dims it supports.
const CASES = [
  ['clusters', 2, clusters, { minCount: minCountFor('clusters') }],
  ['clusters', 3, clusters, { minCount: minCountFor('clusters') }],
  ['calendar', 2, calendar, {}],
  ['calendar', 3, calendar, {}],
  ['map', 2, map, {}],
];
const AXES = ['constellation', 'primaryPerson', 'city', 'country', 'camera', 'year', 'favourite'];

describe.each(CASES)('%s in %iD on 2,000 synthetic points', (name, dims, layout, extra) => {
  it.each(AXES)('keeps the Layout contract with %s as the axis', (axis) => {
    const out = layout(SET.points, opts(axis, dims, extra));
    expect(layoutProblems(out, SET.points.length)).toEqual([]);
    expect(out.anchors.length).toBeGreaterThan(0);
    if (dims === 2) for (let k = 2; k < out.positions.length; k += 3) expect(out.positions[k]).toBe(0);
  });

  it('gives the same bytes for the same input and seed, and other bytes for another seed', () => {
    const a = layout(SET.points, opts('constellation', dims, extra));
    const b = layout(syntheticSet().points, opts('constellation', dims, extra));
    expect(fingerprint(b)).toBe(fingerprint(a));
    const c = layout(SET.points, opts('constellation', dims, { ...extra, orderBy: 'random', seed: 4 }));
    expect(fingerprint(c)).not.toBe(fingerprint(a));
  });

  it('lays out a subset at the subset indices', () => {
    const subset = SET.points.filter((p) => p.i % 3 === 0);
    const out = layout(subset, opts('primaryPerson', dims, extra));
    expect(layoutProblems(out, subset.length)).toEqual([]);
  });

  it('lays out no points and a single point', () => {
    expect(layoutProblems(layout([], opts('constellation', dims, extra)), 0)).toEqual([]);
    expect(layoutProblems(layout([SET.points[5]], opts('constellation', dims, extra)), 1)).toEqual([]);
  });
});

describe('Clusters', () => {
  const people = [
    ...Array.from({ length: 50 }, () => 'p:a'),
    ...Array.from({ length: 20 }, () => 'p:b'),
    ...Array.from({ length: 10 }, () => NO_PERSON),
    'p:c',
    'p:c',
    'p:d',
  ];
  const points = people.map((primaryPerson, i) => makePoint(i, dayOf(2023, 1, 1) + i, { primaryPerson }));

  it.each([2, 3])('folds values below minCount 3 into Other (%iD)', (dims) => {
    const out = clusters(points, opts('primaryPerson', dims, { minCount: minCountFor('clusters') }));
    const counts = Object.fromEntries(out.anchors.map((a) => [a.key, a.count]));
    expect(counts).toEqual({ 'p:a': 50, 'p:b': 20, [NO_PERSON]: 10, [OTHER]: 3 });
    expect(out.anchors.every((a) => !('total' in a))).toBe(true);
  });

  it.each([2, 3])('never folds constellation, whatever minCount and topN say (%iD)', (dims) => {
    // 30 constellations of 1..30 points, plus noise: more than the top 24, and some below minCount.
    const list = [];
    for (let c = 1; c <= 30; c += 1) for (let k = 0; k < c; k += 1) list.push(`k:${c}`);
    list.push(NO_CONSTELLATION, NO_CONSTELLATION);
    const pts = list.map((constellation, i) => makePoint(i, dayOf(2023, 1, 1) + (i % 300), { constellation }));
    const out = clusters(pts, opts('constellation', dims, { minCount: 3, fold: 24 }));
    const keys = out.anchors.map((a) => a.key);
    expect(keys).toHaveLength(31);
    expect(keys).not.toContain(OTHER);
    expect(keys).toContain('k:1');
    expect(keys).toContain(NO_CONSTELLATION);
  });

  it.each([2, 3])('packBalls stays deterministic and separates balls in %iD', (dims) => {
    const radii = [8, 5, 4, 3, 3, 2, 2, 1.5, 1];
    const gap = 1.1;
    const a = packBalls(radii, dims, mulberry32(7), gap);
    const b = packBalls(radii, dims, mulberry32(7), gap);
    expect(a).toEqual(b);
    for (let i = 0; i < radii.length; i += 1) {
      if (dims === 2) expect(a[i][2]).toBe(0);
      for (let j = i + 1; j < radii.length; j += 1) {
        const d = Math.hypot(a[j][0] - a[i][0], a[j][1] - a[i][1], a[j][2] - a[i][2]);
        expect(d).toBeGreaterThanOrEqual((radii[i] + radii[j]) * gap * 0.99);
      }
    }
  });

  it('orders points by date inside a ball even when input dates are unsorted, and ranks 3D depth newest first', () => {
    const unsorted = [
      makePoint(0, dayOf(2024, 6, 1), { constellation: 'k:old' }),
      makePoint(1, dayOf(2020, 1, 1), { constellation: 'k:old' }),
      makePoint(2, dayOf(2022, 3, 1), { constellation: 'k:old' }),
      makePoint(3, dayOf(2025, 1, 1), { constellation: 'k:new' }),
      makePoint(4, dayOf(2025, 2, 1), { constellation: 'k:new' }),
      makePoint(5, dayOf(2025, 3, 1), { constellation: 'k:new' }),
    ];
    const out = clusters(unsorted, opts('constellation', 3));
    const oldAnchor = out.anchors.find((a) => a.key === 'k:old');
    const newAnchor = out.anchors.find((a) => a.key === 'k:new');
    // Newest cluster sits closer to the camera (higher z).
    expect(newAnchor.center[2]).toBeGreaterThan(oldAnchor.center[2]);
    // Inside k:old, the oldest point (index 1, 2020) sits closer to the ball center than the newest (index 0, 2024).
    const distTo = (idx, c) => Math.hypot(out.positions[idx * 3] - c[0], out.positions[idx * 3 + 1] - c[1], out.positions[idx * 3 + 2] - c[2]);
    expect(distTo(1, oldAnchor.center)).toBeLessThan(distTo(0, oldAnchor.center));
  });
});

describe('Calendar', () => {
  const TZ = process.env.TZ;
  afterEach(() => {
    if (TZ === undefined) delete process.env.TZ;
    else process.env.TZ = TZ;
  });

  it('labels months in nl, three letters', () => {
    expect(monthLabel(3)).toBe('mrt');
    const out = calendar(SET.points, opts('constellation', 2));
    const labels = out.guides.labels.map((l) => l.text);
    expect(labels).toEqual(
      expect.arrayContaining(['jan', 'feb', 'mrt', 'apr', 'mei', 'jun', 'jul', 'aug', 'sep', 'okt', 'nov', 'dec']),
    );
    expect(labels).toEqual(expect.arrayContaining(['2019', '2024']));
  });

  /** The guide label nearest to a point along one axis, among the labels that match `re`. */
  const nearestLabel = (out, k, axis, re) => {
    const v = out.positions[k * 3 + axis];
    let best = null;
    for (const l of out.guides.labels) {
      if (!re.test(l.text)) continue;
      if (!best || Math.abs(l.pos[axis] - v) < Math.abs(best.pos[axis] - v)) best = l;
    }
    return best.text;
  };

  it.each(['Pacific/Kiritimati', 'America/Adak'])('puts 31 December in December in TZ=%s', (tz) => {
    process.env.TZ = tz;
    // The zone took effect: local time puts UTC midnight of 1 January 2024 on 31 December in Adak (UTC−10).
    expect(new Date(Date.UTC(2024, 0, 1)).getDate()).toBe(tz === 'America/Adak' ? 31 : 1);
    // Monday 25 and Sunday 31 December 2023, Monday 1 January 2024, and a photo in June 2023 so the rows span.
    const pts = [
      makePoint(0, dayOf(2023, 6, 15)),
      makePoint(1, dayOf(2023, 12, 25)),
      makePoint(2, dayOf(2023, 12, 31)),
      makePoint(3, dayOf(2024, 1, 1)),
    ];
    for (const dims of [2, 3]) {
      const out = calendar(pts, opts('constellation', dims));
      expect(layoutProblems(out, pts.length)).toEqual([]);
      expect(nearestLabel(out, 2, 0, /^[a-z]{3}$/)).toBe('dec');
      expect(nearestLabel(out, 2, 1, /^\d{4}$/)).toBe('2023');
      expect(nearestLabel(out, 3, 0, /^[a-z]{3}$/)).toBe('jan');
      expect(nearestLabel(out, 3, 1, /^\d{4}$/)).toBe('2024');
      // Sunday sits in the bottom row of its month page, below Monday of the same week.
      expect(out.positions[2 * 3 + 1]).toBeLessThan(out.positions[1 * 3 + 1]);
      expect(out.positions[2 * 3]).toBeCloseTo(out.positions[1 * 3], 4);
    }
  });

  describe('long runs of empty years', () => {
    // Photos in 1966, 1968, 2012 and 2016: one empty year, 43 empty years (a gap), three empty years (no gap).
    const photos = [
      [1966, 9, 12],
      [1966, 12, 3],
      [1968, 4, 8],
      [2012, 1, 20],
      [2012, 10, 2],
      [2016, 7, 30],
    ].map(([y, m, d], i) => makePoint(i, dayOf(y, m, d)));
    const YEARS = /^\d{4}(–\d{4})?$/;
    const rowsOf = (out) =>
      out.guides.labels.filter((l) => YEARS.test(l.text)).sort((a, b) => b.pos[1] - a.pos[1]).map((l) => l.text);

    it('turns more than three empty years in a row into one gap row, and keeps shorter runs', () => {
      expect(MAX_EMPTY_YEARS).toBe(3);
      expect(yearRows([2000, 2004]).map((r) => r.gap)).toEqual([false, false, false, false, false]);
      expect(yearRows([2005, 2000, 2000])).toEqual([
        { from: 2000, to: 2000, gap: false },
        { from: 2001, to: 2004, gap: true },
        { from: 2005, to: 2005, gap: false },
      ]);
      // Several gaps, one year on its own between two of them; and a library of one year.
      expect(yearRows([1966, 1980, 2012, 2014]).map((r) => (r.gap ? `${r.from}–${r.to}` : r.from))).toEqual([
        1966, '1967–1979', 1980, '1981–2011', 2012, 2013, 2014,
      ]);
      expect(yearRows([2024, 2024])).toEqual([{ from: 2024, to: 2024, gap: false }]);
    });

    it.each([2, 3])('marks the gap row with its first and last year, in order (%iD)', (dims) => {
      const out = calendar(photos, opts('constellation', dims));
      expect(layoutProblems(out, photos.length)).toEqual([]);
      expect(rowsOf(out)).toEqual(['1966', '1967', '1968', '1969–2011', '2012', '2013', '2014', '2015', '2016']);
    });

    it.each([2, 3])('keeps every photo in its own year row and month column (%iD)', (dims) => {
      const out = calendar(photos, opts('constellation', dims));
      photos.forEach((p, k) => {
        expect(nearestLabel(out, k, 1, YEARS)).toBe(p.year);
        expect(nearestLabel(out, k, 0, /^[a-z]{3}$/)).toBe(monthLabel(Number(p.month.slice(5))));
      });
      // The stars, the boxes and the labels share one set of rows: a star lies within half a row of its year's label,
      // and the years on either side of the gap row are equally far from it.
      const at = (text) => out.guides.labels.find((l) => l.text === text).pos[1];
      const row = at('1966') - at('1967');
      photos.forEach((p, k) => expect(Math.abs(out.positions[k * 3 + 1] - at(p.year))).toBeLessThan(row / 2));
      expect(at('1969–2011') - at('2012')).toBeCloseTo(at('1968') - at('1969–2011'), 4);
      expect(at('1968') - at('1969–2011')).toBeLessThan(row);
      // Later years lie lower, and in 3D nearer the camera.
      for (const [a, b] of [[0, 2], [2, 3], [3, 5]]) {
        expect(out.positions[b * 3 + 1]).toBeLessThan(out.positions[a * 3 + 1]);
        if (dims === 3) expect(out.positions[b * 3 + 2]).toBeGreaterThan(out.positions[a * 3 + 2]);
      }
    });

    it('draws no month box in the gap row, only a dashed line across it', () => {
      const out = calendar(photos, opts('constellation', 2));
      const y = out.guides.labels.find((l) => l.text === '1969–2011').pos[1];
      const { lines } = out.guides;
      let dashes = 0;
      let crossing = 0;
      for (let k = 0; k < lines.length; k += 6) {
        const [lo, hi] = [Math.min(lines[k + 1], lines[k + 4]), Math.max(lines[k + 1], lines[k + 4])];
        if (Math.abs(lo - y) < 1e-3 && Math.abs(hi - y) < 1e-3) dashes += 1;
        else if (lo < y && hi > y) crossing += 1;
      }
      expect(dashes).toBeGreaterThan(20);
      expect(crossing).toBe(0);
    });

    it('leaves no more than three empty rows in a row on the fixture', () => {
      const { points, years } = fixtureYears();
      const out = calendar(points, opts('constellation', 2));
      const rows = rowsOf(out);
      let run = 0;
      let longest = 0;
      for (const r of rows) {
        run = years.has(r) || r.includes('–') ? 0 : run + 1;
        longest = Math.max(longest, run);
      }
      expect(longest).toBeLessThanOrEqual(3);
      expect(rows.filter((r) => r.includes('–')).length).toBeGreaterThan(0);
      expect([...years].filter((y) => !rows.includes(y))).toEqual([]);
    });
  });
});

describe('Map', () => {
  const at = (pairs) => {
    const lat = new Float32Array(pairs.length);
    const lon = new Float32Array(pairs.length);
    pairs.forEach(([la, lo], i) => {
      lat[i] = la;
      lon[i] = lo;
    });
    const points = pairs.map((_, i) => makePoint(i, dayOf(2023, 1, 1) + i));
    return { points, columns: { lat, lon } };
  };

  it('puts lat 0 / lon 0 at the centre and lon −180 / 180 at the left and right edges', () => {
    const { points, columns } = at([
      [0, 0],
      [0, -180],
      [0, 180],
      [90, 0],
      [-90, 0],
    ]);
    const out = map(points, opts('constellation', 2, { columns }));
    const xy = (k) => [out.positions[k * 3], out.positions[k * 3 + 1]];
    expect(xy(0)).toEqual([0, 0]);
    expect(xy(1)[0]).toBeCloseTo(-MAP_HALF_WIDTH, 4);
    expect(xy(2)[0]).toBeCloseTo(MAP_HALF_WIDTH, 4);
    expect(xy(3)[1]).toBeCloseTo(MAP_HALF_HEIGHT, 4);
    expect(xy(4)[1]).toBeCloseTo(-MAP_HALF_HEIGHT, 4);
    // The edges are the map's own: the coastline reaches lon ±180 (Antarctica) and the frame is drawn there.
    let lo = Infinity;
    let hi = -Infinity;
    for (let k = 0; k < out.guides.lines.length; k += 3) {
      lo = Math.min(lo, out.guides.lines[k]);
      hi = Math.max(hi, out.guides.lines[k]);
    }
    expect(lo).toBeCloseTo(-MAP_HALF_WIDTH, 4);
    expect(hi).toBeCloseTo(MAP_HALF_WIDTH, 4);
  });

  it('puts every point without GPS outside the map, and every point with GPS inside it', () => {
    const out = map(SET.points, opts('constellation', 2));
    let ring = 0;
    SET.points.forEach((p, k) => {
      const x = out.positions[k * 3];
      const y = out.positions[k * 3 + 1];
      const inside = Math.abs(x) <= MAP_HALF_WIDTH && Math.abs(y) <= MAP_HALF_HEIGHT;
      if (Number.isNaN(SET.columns.lat[p.i])) {
        ring += 1;
        expect(inside).toBe(false);
        expect(Math.hypot(x, y)).toBeGreaterThanOrEqual(RING_INNER - 1e-3);
      } else {
        // A crowded spot spreads a little; it stays near the map, never in the ring.
        expect(Math.hypot(x, y)).toBeLessThan(RING_INNER);
      }
    });
    expect(ring).toBeGreaterThan(1000);
    expect(out.guides.labels.map((l) => l.text)).toEqual(['Zonder locatie']);
  });

  it('reads coordinates by p.i, not by the position in points', () => {
    const { points, columns } = at([
      [10, 20],
      [-30, 40],
    ]);
    const out = map([points[1]], opts('constellation', 2, { columns }));
    expect(out.positions[0]).toBeCloseTo((40 / 180) * MAP_HALF_WIDTH, 4);
    expect(out.positions[1]).toBeCloseTo((-30 / 90) * MAP_HALF_HEIGHT, 4);
  });

  it('puts out-of-range coordinates and missing columns in the ring, so the map is never rescaled', () => {
    const { points, columns } = at([
      [0, 0],
      [95, 10],
      [10, -200],
      [Infinity, 0],
    ]);
    const out = map(points, opts('constellation', 2, { columns }));
    expect(layoutProblems(out, points.length)).toEqual([]);
    // The valid point is still exactly at the centre: nothing pushed the layout past fitInside's limit.
    expect([out.positions[0], out.positions[1]]).toEqual([0, 0]);
    for (let k = 1; k < points.length; k += 1) {
      expect(Math.hypot(out.positions[k * 3], out.positions[k * 3 + 1])).toBeGreaterThanOrEqual(RING_INNER - 1e-3);
    }
    const none = map(points, opts('constellation', 2, { columns: undefined }));
    for (let k = 0; k < points.length; k += 1) {
      expect(Math.hypot(none.positions[k * 3], none.positions[k * 3 + 1])).toBeGreaterThanOrEqual(RING_INNER - 1e-3);
    }
  });

  /** Haversine distance in km between two [lat, lon] degree pairs. */
  const haversineKm = (lat1, lon1, lat2, lon2) => {
    const r = (d) => (d * Math.PI) / 180;
    const dLat = r(lat2 - lat1);
    const dLon = r(lon2 - lon1);
    const a = Math.sin(dLat / 2) ** 2 + Math.cos(r(lat1)) * Math.cos(r(lat2)) * Math.sin(dLon / 2) ** 2;
    return 6371 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  };

  it('places 5,000 photos on one spot and 3,000 within 20 km at their true places (<= 2 km error)', () => {
    // Made-up synthetic coordinates in the mid-Atlantic (never real library coordinates).
    const baseLat = 35.2;
    const baseLon = -38.4;
    const rand = mulberry32(115);
    const coords = [];
    for (let k = 0; k < 5000; k += 1) coords.push([baseLat, baseLon]);
    for (let k = 0; k < 3000; k += 1) {
      // Uniform scatter within ~20 km (≈ 0.18° lat, 0.22° lon at 35°N).
      const angle = rand() * Math.PI * 2;
      const distKm = Math.sqrt(rand()) * 20;
      const dLat = (distKm * Math.sin(angle)) / 111.32;
      const dLon = (distKm * Math.cos(angle)) / (111.32 * Math.cos((baseLat * Math.PI) / 180));
      coords.push([baseLat + dLat, baseLon + dLon]);
    }
    const { points, columns } = at(coords);
    const out = map(points, opts('constellation', 2, { columns }));
    let maxErrKm = 0;
    for (let k = 0; k < coords.length; k += 1) {
      const x = out.positions[k * 3];
      const y = out.positions[k * 3 + 1];
      expect(isOnMap(x, y)).toBe(true);
      const err = haversineKm(coords[k][0], coords[k][1], latOfY(y), lonOfX(x));
      if (err > maxErrKm) maxErrKm = err;
    }
    expect(maxErrKm).toBeLessThanOrEqual(2);
    // All 5,000 exact-spot photos sit strictly on their true coordinate.
    for (let k = 0; k < 5000; k += 1) {
      expect(out.positions[k * 3]).toBeCloseTo(xOfLon(baseLon), 4);
      expect(out.positions[k * 3 + 1]).toBeCloseTo(yOfLat(baseLat), 4);
    }
  });

  it('spreads a spot of 5,000 photos into 5,000 unique reachable positions when opened', () => {
    const cx = xOfLon(-38.4);
    const cy = yOfLat(35.2);
    const { positions, radius } = spreadSpot(5000, cx, cy, 0.0001);
    expect(positions).toHaveLength(5000 * 3);
    expect(radius).toBeGreaterThan(0);
    expect(positions[0]).toBeCloseTo(cx, 5);
    expect(positions[1]).toBeCloseTo(cy, 5);
    const seen = new Set();
    for (let k = 0; k < 5000; k += 1) {
      const key = `${positions[k * 3]},${positions[k * 3 + 1]}`;
      seen.add(key);
    }
    expect(seen.size).toBe(5000);
  });

  it('hands out a fresh guide buffer on every call (the Worker transfers it)', () => {
    const a = map(SET.points.slice(0, 10), opts('constellation', 2));
    const b = map(SET.points.slice(0, 10), opts('constellation', 2));
    expect(a.guides.lines).not.toBe(b.guides.lines);
    expect(a.guides.lines.buffer).not.toBe(b.guides.lines.buffer);
  });

  it('bundles a coastline module of at most 40 KB', () => {
    expect(statSync(new URL('./coastline.js', import.meta.url)).size).toBeLessThanOrEqual(40 * 1024);
  });
});

describe('sources', () => {
  const FILES = ['common.js', 'clusters.js', 'calendar.js', 'map.js'];
  const read = (f) => readFileSync(new URL(`./${f}`, import.meta.url), 'utf8');

  it.each(FILES)('%s imports nothing but its neighbours', (f) => {
    const src = read(f);
    // Static imports, and the import('…') of JSDoc types: both must stay inside web/src/lib.
    const specifiers = [
      ...[...src.matchAll(/^\s*import\b[^'"]*['"]([^'"]+)['"]/gm)].map((m) => m[1]),
      ...[...src.matchAll(/\bimport\s*\(\s*['"]([^'"]+)['"]/g)].map((m) => m[1]),
    ];
    expect(specifiers.length).toBeGreaterThan(0);
    for (const s of specifiers) {
      expect(['../contracts.js', '../i18n.js', '../random.js', './common.js', './coastline.js']).toContain(s);
    }
    expect(src).not.toMatch(/\brequire\s*\(/);
  });
});

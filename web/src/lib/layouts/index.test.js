import { afterEach, describe, expect, it } from 'vitest';
import {
  FORMS,
  LAYOUT_RADIUS,
  NO_CAMERA,
  NO_CONSTELLATION,
  NO_COUNTRY,
  NO_PERSON,
  NO_PLACE,
  layoutProblems,
} from '../contracts.js';
import { mulberry32 } from '../random.js';
import { LAYOUTS, computeLayout, dimsFor, missingLayouts } from './index.js';

// Synthetic points only: 600 photos over three years, a few constellations and people, 40 % with
// GPS, and the coordinate columns the Meaning and Map layouts read by `p.i`.
const DAY = 86_400_000;
const pad = (v) => String(v).padStart(2, '0');

function syntheticSet(n = 600) {
  const rand = mulberry32(64);
  const umap2 = new Float32Array(n * 2);
  const umap3 = new Float32Array(n * 3);
  const lat = new Float32Array(n);
  const lon = new Float32Array(n);
  const points = [];
  const d0 = Date.UTC(2021, 0, 1) / DAY;
  for (let i = 0; i < n; i += 1) {
    const day = d0 + Math.floor(rand() * 1000);
    const d = new Date(day * DAY);
    const year = String(d.getUTCFullYear());
    const month = `${year}-${pad(d.getUTCMonth() + 1)}`;
    const c = rand() < 0.1 ? null : Math.floor(rand() * 6);
    for (let a = 0; a < 2; a += 1) umap2[i * 2 + a] = (c ?? 3) * 2 + rand();
    for (let a = 0; a < 3; a += 1) umap3[i * 3 + a] = (c ?? 3) * 2 + rand();
    const gps = rand() < 0.4;
    lat[i] = gps ? rand() * 120 - 60 : NaN;
    lon[i] = gps ? rand() * 300 - 150 : NaN;
    points.push({
      i,
      id: `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`,
      date: day * DAY,
      t: i / (n - 1),
      ymd: `${month}-${pad(d.getUTCDate())}`,
      month,
      year,
      weekday: (((day + 3) % 7) + 7) % 7,
      dayOfMonth: d.getUTCDate(),
      constellation: c === null ? NO_CONSTELLATION : `k:${c}`,
      strength: rand(),
      primaryPerson: rand() < 0.5 ? NO_PERSON : `p:${Math.floor(rand() * 5)}`,
      people: [],
      city: NO_PLACE,
      country: NO_COUNTRY,
      camera: NO_CAMERA,
      isVideo: false,
      favourite: rand() < 0.1,
      archived: false,
      hasGps: gps,
      inDuplicateGroup: false,
      copies: 1,
    });
  }
  return { points, columns: { umap2, umap3, lat, lon } };
}

const { points, columns } = syntheticSet();

describe('LAYOUTS', () => {
  it('holds exactly the four v1 forms, each a function', () => {
    expect(Object.keys(LAYOUTS).sort()).toEqual(['calendar', 'clusters', 'map', 'meaning']);
    expect(FORMS.map((f) => f.id).sort()).toEqual(Object.keys(LAYOUTS).sort());
    expect(missingLayouts()).toEqual([]);
  });
});

describe('dimsFor', () => {
  it('gives what was asked when the form supports it', () => {
    expect(dimsFor('meaning', 2)).toBe(2);
    expect(dimsFor('meaning', 3)).toBe(3);
    expect(dimsFor('calendar', 3)).toBe(3);
  });

  it('gives the form’s default when nothing (or nonsense) was asked', () => {
    expect(dimsFor('meaning', undefined)).toBe(3);
    expect(dimsFor('clusters', null)).toBe(3);
    expect(dimsFor('calendar', undefined)).toBe(2);
    expect(dimsFor('meaning', 4)).toBe(3);
  });

  it('keeps Map flat whatever is asked', () => {
    expect(dimsFor('map', 3)).toBe(2);
    expect(dimsFor('map', undefined)).toBe(2);
  });

  it('reads 2 or 3 for an unknown form', () => {
    expect(dimsFor('galaxy', 2)).toBe(2);
    expect(dimsFor('galaxy', 7)).toBe(3);
  });
});

describe('computeLayout', () => {
  const real = { ...LAYOUTS };
  afterEach(() => Object.assign(LAYOUTS, real));

  /** Replaces a form's layout with a spy that records the options it gets and returns an empty layout. */
  function spyOn(formId) {
    const seen = [];
    LAYOUTS[formId] = (pts, opts) => {
      seen.push(opts);
      return { positions: new Float32Array(pts.length * 3), anchors: [] };
    };
    return seen;
  }

  it('fills in the form’s defaults: axes, order, size uniform, seed, dims, fold and minCount', () => {
    const seen = spyOn('clusters');
    computeLayout('clusters', points, { columns });
    const o = seen[0];
    expect(o.primary.key).toBe('primaryPerson');
    expect(o.secondary).toBeUndefined(); // Clusters has no default second axis
    expect(o.orderBy).toBe('date');
    expect(o.sizeBy).toBe('uniform');
    expect(o.seed).toBe(1);
    expect(o.dims).toBe(3);
    expect(o.fold).toBe(24);
    expect(o.minCount).toBe(3);
    expect(o.columns).toBe(columns);
  });

  it('passes what the page asks, and keeps a one-axis form to one axis', () => {
    const seen = spyOn('clusters');
    computeLayout('clusters', points, { primary: 'year', secondary: 'camera', orderBy: 'random', sizeBy: 'people', seed: 7, dims: 2 });
    expect(seen[0]).toMatchObject({ orderBy: 'random', sizeBy: 'people', seed: 7, dims: 2 });
    expect(seen[0].primary.key).toBe('year');
    expect(seen[0].secondary.key).toBe('camera');
    const one = spyOn('meaning');
    computeLayout('meaning', points, { primary: 'city', secondary: 'camera' });
    expect(one[0].primary.key).toBe('city');
    expect(one[0].secondary).toBeNull();
  });

  it('falls back to the form’s default for an unknown axis, and Map stays 2D', () => {
    const seen = spyOn('map');
    computeLayout('map', points, { primary: 'nonsense', dims: 3 });
    expect(seen[0].primary.key).toBe('constellation');
    expect(seen[0].dims).toBe(2);
  });

  it('throws on an unknown form (a programming error)', () => {
    expect(() => computeLayout('galaxy', points)).toThrow('Unknown form: galaxy');
  });

  it('scales a layout that reaches too far back inside 1.1 × LAYOUT_RADIUS', () => {
    LAYOUTS.meaning = (pts) => ({
      positions: Float32Array.from({ length: pts.length * 3 }, (_, k) => (k % 3 === 0 ? 1000 : 0)),
      anchors: [{ key: 'k:1', pos: [1000, 0, 0], radius: 10 }],
    });
    const r = computeLayout('meaning', points, { columns });
    expect(Math.max(...r.positions)).toBeCloseTo(LAYOUT_RADIUS * 1.1, 3);
    expect(r.anchors[0].pos[0]).toBeCloseTo(LAYOUT_RADIUS * 1.1, 3);
  });

  for (const f of FORMS) {
    for (const dims of [2, 3]) {
      it(`lays out ${f.id} in ${dims}D within the contract`, () => {
        const r = computeLayout(f.id, points, { columns, dims });
        expect(layoutProblems(r, points.length)).toEqual([]);
        if (dimsFor(f.id, dims) === 2) for (let k = 2; k < r.positions.length; k += 3) expect(r.positions[k]).toBe(0);
      });
    }
  }
});

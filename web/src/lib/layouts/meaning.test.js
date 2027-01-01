import { readFileSync, readlinkSync } from 'node:fs';
import { beforeAll, describe, expect, it } from 'vitest';
import { LAYOUT_RADIUS, NO_CONSTELLATION, isMuted, layoutProblems, setDictionaries } from '../contracts.js';
import { buildPoints, columnsOf } from '../points.js';
import { readSections } from '../snapshot.js';
import { FIT_RADIUS, SOFT_EDGE, meaning } from './meaning.js';
import { setLanguage } from '../i18n.js';

setLanguage('nl');

// The committed synthetic fixture (fixtures/snapshot-2000/README.md); no real data.
const FIXTURE = new URL('../../../../fixtures/snapshot-2000/', import.meta.url);
const VERSION = readlinkSync(new URL('current', FIXTURE));
const MANIFEST = JSON.parse(readFileSync(new URL(`${VERSION}/manifest.json`, FIXTURE), 'utf8'));
const N = MANIFEST.counts.points;

function sectionsOf(file) {
  const b = readFileSync(new URL(`${VERSION}/${file}`, FIXTURE));
  return readSections(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength), MANIFEST.files[file]);
}

const sections = { points: sectionsOf('points.bin'), people: sectionsOf('people.bin'), ids: sectionsOf('ids.bin') };
const columns = columnsOf(sections);
let points;

beforeAll(() => {
  setDictionaries(MANIFEST.dictionaries);
  points = buildPoints(MANIFEST, sections, N);
});

const opts = (dims, extra = {}) => ({ primary: 'constellation', orderBy: 'date', sizeBy: 'uniform', seed: 1, dims, columns, ...extra });
const bytes = (f) => Buffer.from(f.buffer, f.byteOffset, f.byteLength);

describe('meaning (Meaning)', () => {
  for (const dims of [2, 3]) {
    describe(`${dims}D`, () => {
      it('keeps the layout contract: n × 3 finite numbers inside LAYOUT_RADIUS × 1.6, an anchors array', () => {
        const out = meaning(points, opts(dims));
        expect(layoutProblems(out, N)).toEqual([]);
        // Tighter than the contract: the soft edge keeps every point inside fitInside's 1.1 R.
        let max = 0;
        for (let k = 0; k < N; k += 1) {
          max = Math.max(max, Math.hypot(out.positions[k * 3], out.positions[k * 3 + 1], out.positions[k * 3 + 2]));
        }
        expect(max).toBeLessThanOrEqual(SOFT_EDGE + 1e-4);
        expect(max).toBeGreaterThan(FIT_RADIUS); // the map fills its radius: the fit scaled it up from ±13
      });

      it('is deterministic: the same input gives the same bytes', () => {
        const a = meaning(points, opts(dims));
        const b = meaning(points.slice(), opts(dims, { seed: 99 }));
        expect(bytes(a.positions).equals(bytes(b.positions))).toBe(true);
        expect(JSON.stringify(a.anchors)).toBe(JSON.stringify(b.anchors));
      });

      it('gives one glowing, named anchor per constellation that has points, none for noise', () => {
        const { anchors } = meaning(points, opts(dims));
        const keys = new Set(points.map((p) => p.constellation));
        keys.delete(NO_CONSTELLATION);
        expect(anchors.map((a) => a.key).sort()).toEqual([...keys].sort());
        for (const a of anchors) {
          expect(a.glow).toBe(true);
          expect(a.radius).toBeGreaterThan(0);
          expect(a.count).toBe(points.filter((p) => p.constellation === a.key).length);
          expect(a.label).toBe(
            MANIFEST.dictionaries.constellations.find((c) => c.key === a.key).name ?? `Sterrenbeeld ${a.key.slice(2)}`,
          );
        }
        // The muted one and the one whose naming failed are both still named nebulae.
        expect(anchors.some((a) => isMuted(a.key))).toBe(true);
        expect(anchors.some((a) => a.label.startsWith('Sterrenbeeld '))).toBe(true);
      });

      it('gives the same anchors whatever the colour axis is', () => {
        const a = meaning(points, opts(dims));
        const b = meaning(points, opts(dims, { primary: 'camera' }));
        expect(JSON.stringify(b.anchors)).toBe(JSON.stringify(a.anchors));
      });
    });
  }

  it('lays 2D out flat: z = 0 for every point and every anchor', () => {
    const { positions, anchors } = meaning(points, opts(2));
    for (let k = 0; k < N; k += 1) expect(positions[k * 3 + 2]).toBe(0);
    for (const a of anchors) expect(a.pos[2] === 0 && a.center[2] === 0).toBe(true);
  });

  /** Indices of points the fit only scales (well inside FIT_RADIUS), so their vectors keep one ratio. */
  const inner = (positions, count, limit = 0.8 * FIT_RADIUS) =>
    Array.from({ length: count }, (_, k) => k).filter(
      (k) => Math.hypot(positions[k * 3], positions[k * 3 + 1], positions[k * 3 + 2]) < limit,
    );

  it('keeps the shape of the UMAP map: one scale for every axis and every pair of points', () => {
    const { positions } = meaning(points, opts(3));
    const ks = inner(positions, N).slice(0, 60);
    const ratio = [];
    for (let q = 1; q < ks.length; q += 1) {
      const [a, b] = [ks[q - 1], ks[q]];
      for (let axis = 0; axis < 3; axis += 1) {
        const r = columns.umap3[b * 3 + axis] - columns.umap3[a * 3 + axis];
        if (Math.abs(r) > 0.5) ratio.push((positions[b * 3 + axis] - positions[a * 3 + axis]) / r);
      }
    }
    expect(ratio.length).toBeGreaterThan(20);
    expect(Math.max(...ratio) - Math.min(...ratio)).toBeLessThan(1e-3 * Math.max(...ratio));
  });

  it('reads coordinates by p.i, so a subset is laid out where its points are in the full map', () => {
    const sub = points.filter((p) => p.i % 3 === 0);
    const out = meaning(sub, opts(2));
    expect(layoutProblems(out, sub.length)).toEqual([]);
    // The subset is the full map moved and scaled: the vector between two of its points is the full layout's
    // vector times one factor, the same on both axes.
    const full = meaning(points, opts(2)).positions;
    const fullInner = new Set(inner(full, N));
    const ks = inner(out.positions, sub.length).filter((k) => fullInner.has(sub[k].i));
    const [a, b] = [ks[0], ks[ks.length - 1]];
    const f = (axis) => full[sub[b].i * 3 + axis] - full[sub[a].i * 3 + axis];
    const s = (axis) => out.positions[b * 3 + axis] - out.positions[a * 3 + axis];
    expect(s(0) / f(0)).toBeCloseTo(s(1) / f(1), 3);
  });

  it('pulls a far outlier in without shrinking the rest of the map', () => {
    const umap2 = Float32Array.from(columns.umap2);
    umap2[0] = 1e6;
    umap2[1] = -1e6;
    const base = meaning(points, opts(2)).positions;
    const out = meaning(points, opts(2, { columns: { ...columns, umap2 } })).positions;
    expect(layoutProblems({ positions: out, anchors: [] }, N)).toEqual([]);
    expect(Math.hypot(out[0], out[1])).toBeGreaterThan(FIT_RADIUS);
    // A far outlier lands on the soft edge itself (tanh saturates), within float32 rounding.
    expect(Math.hypot(out[0], out[1])).toBeLessThanOrEqual(SOFT_EDGE + 1e-4);
    expect(out[0] > 0 && out[1] < 0).toBe(true); // still on its own side
    // Every other point within a few percent of where it was.
    let worst = 0;
    for (let k = 1; k < N; k += 1) worst = Math.max(worst, Math.hypot(out[k * 3] - base[k * 3], out[k * 3 + 1] - base[k * 3 + 1]));
    expect(worst).toBeLessThan(0.05 * LAYOUT_RADIUS);
  });

  it('lays out no points as an empty layout and refuses to run without the UMAP columns', () => {
    expect(layoutProblems(meaning([], opts(3)), 0)).toEqual([]);
    expect(() => meaning(points, opts(3, { columns: undefined }))).toThrow(/no UMAP columns/);
  });
});

import { describe, expect, it } from 'vitest';
import { classifyRings, decodeTile, ringArea } from './mvt.js';
import { encodeTile } from './mvt.fixture.js';

// Exterior clockwise on screen (y down), the hole the other way: what the spec and Protomaps' tiles do.
const SQUARE = [100, 100, 200, 100, 200, 200, 100, 200];
const HOLE = [130, 130, 130, 170, 170, 170, 170, 130];

const tile = () =>
  encodeTile([
    {
      name: 'water',
      features: [
        { type: 3, props: { kind: 'water', min_zoom: 5 }, geometry: [SQUARE, HOLE] },
        { type: 2, props: { kind: 'river', name: 'Clearwater' }, geometry: [[0, 0, 10, 5, 20, -3]] },
      ],
    },
    { name: 'pois', features: [{ type: 1, props: { kind: 'cafe' }, geometry: [[1, 2]] }] },
    {
      name: 'places',
      extent: 512,
      features: [{ type: 1, props: { kind: 'locality', name: 'Northport', population_rank: 9, ratio: 0.25, neg: -3, capital: true }, geometry: [[7, 9]] }],
    },
  ]);

describe('decodeTile', () => {
  it('reads layers, tags of every value type and the geometry of points, lines and polygons', () => {
    const layers = decodeTile(tile());
    expect(layers.map((l) => [l.name, l.extent, l.features.length])).toEqual([
      ['water', 4096, 2],
      ['pois', 4096, 1],
      ['places', 512, 1],
    ]);
    const [poly, line] = layers[0].features;
    expect(poly.type).toBe(3);
    expect(poly.props).toEqual({ kind: 'water', min_zoom: 5 });
    // Each ring comes back closed (its first point again at the end).
    expect(poly.geometry).toEqual([
      [...SQUARE, 100, 100],
      [...HOLE, 130, 130],
    ]);
    expect(line.geometry).toEqual([[0, 0, 10, 5, 20, -3]]);
    expect(line.props.name).toBe('Clearwater');
    const place = layers[2].features[0];
    expect(place.geometry).toEqual([[7, 9]]);
    expect(place.props).toEqual({ kind: 'locality', name: 'Northport', population_rank: 9, ratio: 0.25, neg: -3, capital: true });
  });

  it('skips the layers it is not asked for', () => {
    expect(decodeTile(tile(), new Set(['places', 'water'])).map((l) => l.name)).toEqual(['water', 'places']);
  });

  it('throws on a cut-off tile instead of reading past its end', () => {
    const bytes = tile();
    expect(() => decodeTile(bytes.subarray(0, bytes.length - 7))).toThrow(/cut off/);
  });
});

describe('rings', () => {
  it('tells exterior rings from holes by the sign of their area, and groups them into polygons', () => {
    const [outer, hole] = decodeTile(tile())[0].features[0].geometry;
    expect(ringArea(outer)).toBeGreaterThan(0);
    expect(ringArea(hole)).toBeLessThan(0);
    const second = [300, 300, 400, 300, 400, 400, 300, 400, 300, 300];
    expect(classifyRings([outer, hole, second])).toEqual([[outer, hole], [second]]);
    // A hole before any exterior ring, and a ring without area, are dropped.
    expect(classifyRings([hole, [1, 1, 2, 2, 1, 1]])).toEqual([]);
  });
});

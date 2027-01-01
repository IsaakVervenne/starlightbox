import { describe, expect, it } from 'vitest';
import { MAP_HALF_HEIGHT, xOfLon, yOfLat } from '../layouts/map.js';
import { decodeTile, ringArea } from './mvt.js';
import { encodeTile } from './mvt.fixture.js';
import {
  MAP_COLORS,
  MAP_LAYERS,
  buildTileGeometry,
  clipRing,
  clipSegment,
  latOfTileY,
  lonOfTileX,
  tileBox,
  tilePointToWorld,
  tileXOfLon,
  tileYOfLat,
} from './mapTileGeometry.js';

// Two synthetic places a kilometre apart.
const STATION = { lon: 10.1, lat: 20.1 };
const ROCK = { lon: 10.1034, lat: 20.1115 };
const Z = 15;
const EXTENT = 4096;
/** One world unit in metres north–south, so a difference in world units reads as a distance. */
const METRES_PER_UNIT = (90 / MAP_HALF_HEIGHT) * 111320;

function tileAndUnits({ lon, lat }, z = Z) {
  const fx = tileXOfLon(lon, z);
  const fy = tileYOfLat(lat, z);
  const x = Math.floor(fx);
  const y = Math.floor(fy);
  return { x, y, px: (fx - x) * EXTENT, py: (fy - y) * EXTENT };
}

describe('Web Mercator tiles to Map', () => {
  it('turns a tile address and back into degrees', () => {
    expect(lonOfTileX(0, 0)).toBe(-180);
    expect(lonOfTileX(1, 0)).toBe(180);
    expect(latOfTileY(0, 0)).toBeCloseTo(85.0511, 4);
    expect(latOfTileY(0.5, 0)).toBeCloseTo(0, 12);
    for (const p of [STATION, ROCK, { lon: -73.98, lat: 40.75 }]) {
      expect(lonOfTileX(tileXOfLon(p.lon, 12), 12)).toBeCloseTo(p.lon, 10);
      expect(latOfTileY(tileYOfLat(p.lat, 12), 12)).toBeCloseTo(p.lat, 10);
    }
  });

  it('puts a point of a tile exactly where layouts/map.js puts a photo with the same coordinates', () => {
    // The photo: map() places it at xOfLon / yOfLat, stored as Float32 (that rounding is the photo's, not the map's).
    for (const place of [STATION, ROCK]) {
      const { x, y, px, py } = tileAndUnits(place);
      const [wx, wy] = tilePointToWorld(Z, x, y, px, py, EXTENT);
      expect(Math.abs(wx - xOfLon(place.lon))).toBeLessThan(1e-12);
      expect(Math.abs(wy - yOfLat(place.lat))).toBeLessThan(1e-12);
      const photo = new Float32Array([xOfLon(place.lon), yOfLat(place.lat)]);
      // Float32 photo against the exact map: under 2 m (layouts/map.js).
      expect(Math.abs(photo[0] - wx) * METRES_PER_UNIT).toBeLessThan(2);
      expect(Math.abs(photo[1] - wy) * METRES_PER_UNIT).toBeLessThan(2);
    }
  });

  it('keeps a drawn vertex on its place to the centimetre: positions are relative to the tile centre', () => {
    const { x, y, px, py } = tileAndUnits(STATION);
    const ix = Math.round(px);
    const iy = Math.round(py);
    // A building around the station square: its first corner is the square's tile unit.
    const ring = [ix, iy, ix + 40, iy, ix + 40, iy + 30, ix, iy + 30];
    const layers = decodeTile(encodeTile([{ name: 'buildings', features: [{ type: 3, props: { kind: 'building' }, geometry: [ring] }] }]));
    const geo = buildTileGeometry(layers, Z, x, y);
    const [ox, oy] = geo.origin;
    const exact = tilePointToWorld(Z, x, y, ix, iy, EXTENT);
    // The vertex that starts the ring (earcut keeps the input order of the vertices).
    const vx = ox + geo.fill.positions[0];
    const vy = oy + geo.fill.positions[1];
    expect(Math.abs(vx - exact[0]) * METRES_PER_UNIT).toBeLessThan(0.01);
    expect(Math.abs(vy - exact[1]) * METRES_PER_UNIT).toBeLessThan(0.01);
    // And that unit is within half a tile unit (< 0.1 m at zoom 15) of the station's true place.
    expect(Math.abs(vx - xOfLon(STATION.lon)) * METRES_PER_UNIT).toBeLessThan(0.2);
    expect(Math.abs(vy - yOfLat(STATION.lat)) * METRES_PER_UNIT).toBeLessThan(0.2);
  });

  it('gives a tile its box in world units, its centre as origin and its clip box around that origin', () => {
    const { x, y } = tileAndUnits(STATION);
    const box = tileBox(Z, x, y);
    expect(box.x0).toBeCloseTo(xOfLon(lonOfTileX(x, Z)), 12);
    expect(box.y1).toBeCloseTo(yOfLat(latOfTileY(y, Z)), 12);
    expect(box.y0).toBeLessThan(box.y1);
    expect(box.west).toBeLessThan(STATION.lon);
    expect(box.east).toBeGreaterThan(STATION.lon);
    expect(box.south).toBeLessThan(STATION.lat);
    expect(box.north).toBeGreaterThan(STATION.lat);
    const geo = buildTileGeometry([], Z, x, y);
    expect(geo.origin).toEqual(box.origin);
    expect(geo.clip[0]).toBeCloseTo(box.x0 - box.origin[0], 12);
    expect(geo.clip[3]).toBeCloseTo(box.y1 - box.origin[1], 12);
    expect(geo.clip[0]).toBeCloseTo(-geo.clip[2], 12);
  });
});

describe('buildTileGeometry', () => {
  const { x, y } = tileAndUnits(STATION);
  const square = (x0, y0, s) => [x0, y0, x0 + s, y0, x0 + s, y0 + s, x0, y0 + s];
  const hole = (x0, y0, s) => [x0, y0, x0, y0 + s, x0 + s, y0 + s, x0 + s, y0];
  const geoOf = (layers) => buildTileGeometry(decodeTile(encodeTile(layers), MAP_LAYERS), Z, x, y);

  it('triangulates water, buildings and land use with holes, in their drawing order and colours', () => {
    const geo = geoOf([
      { name: 'buildings', features: [{ type: 3, props: { kind: 'building' }, geometry: [square(10, 10, 20)] }] },
      { name: 'water', features: [{ type: 3, props: { kind: 'water' }, geometry: [square(0, 0, 100), hole(40, 40, 20)] }] },
      { name: 'landuse', features: [{ type: 3, props: { kind: 'farmyard' }, geometry: [square(0, 0, 50)] }] },
      { name: 'pois', features: [{ type: 3, props: { kind: 'x' }, geometry: [square(0, 0, 50)] }] },
    ]);
    // Water: 8 corners, a square ring with a square hole is 8 triangles; the building 4 corners, 2 triangles; the
    // unknown land use and the pois layer are not drawn.
    expect(geo.fill.positions.length / 2).toBe(12);
    expect(geo.fill.indices.length / 3).toBe(10);
    // Water first (under), then the building.
    expect([...geo.fill.colors.slice(0, 3)]).toEqual(MAP_COLORS.water);
    expect([...geo.fill.colors.slice(8 * 3, 8 * 3 + 3)]).toEqual(MAP_COLORS.building);
    expect(Math.max(...geo.fill.indices)).toBe(11);
  });

  it('makes one quad per road segment, minor roads under major ones, each with its width in metres', () => {
    const geo = geoOf([
      {
        name: 'roads',
        features: [
          { type: 2, props: { kind: 'major_road' }, geometry: [[0, 0, 100, 0]] },
          { type: 2, props: { kind: 'minor_road' }, geometry: [[0, 50, 50, 50, 50, 100]] },
          { type: 2, props: { kind: 'ferry' }, geometry: [[0, 0, 900, 900]] },
        ],
      },
    ]);
    // Three segments (the ferry is not drawn), four corners and two triangles each.
    expect(geo.lines.positions.length / 2).toBe(12);
    expect(geo.lines.indices.length).toBe(18);
    expect(geo.lines.styles[0]).toBe(6);
    expect(geo.lines.styles[geo.lines.styles.length - 2]).toBe(9);
    // The four corners of a segment move out across it, one each way, and past its ends.
    const o = geo.lines.offsets;
    const minor0 = [o[0], o[1], o[2], o[3]];
    // A segment due east: both corners of its start move back along it, one north and one south.
    expect(minor0).toEqual([-1, -1, -1, 1]);
    expect(Math.hypot(minor0[0], minor0[1])).toBeCloseTo(Math.SQRT2, 12);
  });

  it('labels the places inside the tile, the more important first', () => {
    const geo = geoOf([
      {
        name: 'places',
        features: [
          { type: 1, props: { kind: 'neighbourhood', name: 'Westside', min_zoom: 13 }, geometry: [[100, 100]] },
          { type: 1, props: { kind: 'locality', name: 'Northport', min_zoom: 8 }, geometry: [[200, 200]] },
          { type: 1, props: { kind: 'locality', name: 'Over the edge', min_zoom: 8 }, geometry: [[-20, 200]] },
          { type: 1, props: { kind: 'locality' }, geometry: [[300, 300]] },
          { type: 1, props: { kind: 'country', name: '' }, geometry: [[300, 300]] },
        ],
      },
    ]);
    expect(geo.labels.map((l) => l.text)).toEqual(['Westside', 'Northport']);
    const [quarter, town] = geo.labels;
    expect(town.rank).toBeLessThan(quarter.rank);
    expect([town.x, town.y]).toEqual(tilePointToWorld(Z, x, y, 200, 200, EXTENT));
  });
});

describe('clipping to the tile', () => {
  it('cuts a ring to the tile square, keeping what is inside as it was', () => {
    expect(clipRing([10, 10, 20, 10, 20, 20, 10, 20], 100)).toEqual([10, 10, 20, 10, 20, 20, 10, 20]);
    const cut = clipRing([-50, 50, 50, 50, 50, 150, -50, 150], 100);
    expect(Math.min(...cut)).toBe(0);
    expect(Math.max(...cut)).toBe(100);
    expect(ringArea([...cut, cut[0], cut[1]])).toBeCloseTo(50 * 50 * 2, 6);
    expect(clipRing([200, 200, 300, 200, 300, 300], 100)).toEqual([]);
  });

  it('cuts a segment to the tile square, or drops it', () => {
    expect(clipSegment(-10, 50, 110, 50, 100)).toEqual([0, 50, 100, 50]);
    expect(clipSegment(10, 10, 20, 20, 100)).toEqual([10, 10, 20, 20]);
    expect(clipSegment(-10, -10, -5, 200, 100)).toBeNull();
  });

  it('draws nothing of the buffer a tile repeats from its neighbours', () => {
    const { x, y } = tileAndUnits(STATION);
    const geo = buildTileGeometry(
      decodeTile(
        encodeTile([
          { name: 'earth', features: [{ type: 3, props: {}, geometry: [[-64, -64, 4160, -64, 4160, 4160, -64, 4160]] }] },
          { name: 'roads', features: [{ type: 2, props: { kind: 'minor_road' }, geometry: [[-64, 100, 4160, 100]] }] },
        ]),
        MAP_LAYERS,
      ),
      Z,
      x,
      y,
    );
    const [x0, y0, x1, y1] = geo.clip;
    const eps = 1e-9;
    for (const a of [geo.fill.positions, geo.lines.positions]) {
      for (let k = 0; k < a.length; k += 2) {
        expect(a[k]).toBeGreaterThanOrEqual(x0 - eps);
        expect(a[k]).toBeLessThanOrEqual(x1 + eps);
        expect(a[k + 1]).toBeGreaterThanOrEqual(y0 - eps);
        expect(a[k + 1]).toBeLessThanOrEqual(y1 + eps);
      }
    }
    // The earth is exactly the tile: two triangles over its four corners.
    expect(geo.fill.indices.length).toBe(6);
  });
});

import * as THREE from 'three';
import { describe, expect, it, vi } from 'vitest';
import { MAP_HALF_HEIGHT, latOfY, lonOfX, xOfLon, yOfLat } from '../layouts/map.js';
import { decodeTile } from './mvt.js';
import { encodeTile } from './mvt.fixture.js';
import { MAP_LAYERS, buildTileGeometry, tileXOfLon, tileYOfLat } from './mapTileGeometry.js';
import { MAX_IN_FLIGHT, MAX_VIEW_TILES, MapTiles, TILE_MIN_ZOOM, tileUrl, viewOf, viewZoom, wantedTiles } from './mapTiles.js';

// What GET /api/map answers for a file of one region.
const INFO = { version: 'abc123', tiles: '/api/map/abc123/{z}/{x}/{y}.mvt', bounds: [8.0, 18.0, 14.0, 22.8], minzoom: 0, maxzoom: 15 };
const TOWN = { lon: 11.0, lat: 20.4 };
const OUTSIDE = { lon: 25.0, lat: 35.0 }; // outside the map
const W = 1500;
const H = 1000;

/** A straight-down camera over (lon, lat) with `km` filling the height of the view, as Map's 2D camera is. */
function look({ lon, lat }, km) {
  const target = new THREE.Vector3(xOfLon(lon), yOfLat(lat), 0);
  const worldH = (km / 111.32) * (MAP_HALF_HEIGHT / 90);
  const camera = new THREE.PerspectiveCamera(45, W / H, 0.0001, 4000);
  camera.position.set(target.x, target.y, worldH / 2 / Math.tan((22.5 * Math.PI) / 180));
  camera.lookAt(target);
  return { camera, target };
}

const wanted = (place, km) => {
  const { camera, target } = look(place, km);
  return wantedTiles(viewOf(camera, target, W, H), INFO);
};

const flush = async (rounds = 6) => {
  for (let k = 0; k < rounds; k += 1) await new Promise((r) => setTimeout(r, 0));
};

describe('which tiles a view needs', () => {
  it('none at overview or country zoom: only the Natural Earth lines', () => {
    expect(wanted(TOWN, 20000)).toBeNull();
    expect(wanted(TOWN, 1100)).toBeNull();
    expect(wanted(TOWN, 300)).toBeNull();
  });

  it('none outside the region, at any zoom', () => {
    for (const km of [100, 10, 0.4]) expect(wanted(OUTSIDE, km)).toBeNull();
    expect(wanted({ lon: -73.98, lat: 40.75 }, 2)).toBeNull();
  });

  it('a town: one zoom, the middle first, every tile touching the view, never too many', () => {
    const want = wanted(TOWN, 2);
    expect(want.z).toBeGreaterThanOrEqual(13);
    expect(want.z).toBeLessThanOrEqual(15);
    expect(want.fade).toBe(1);
    expect(want.tiles.length).toBeGreaterThan(1);
    expect(want.tiles.length).toBeLessThanOrEqual(MAX_VIEW_TILES);
    const [first] = want.tiles;
    expect([first.x, first.y]).toEqual([Math.floor(tileXOfLon(TOWN.lon, want.z)), Math.floor(tileYOfLat(TOWN.lat, want.z))]);
    expect(new Set(want.tiles.map((t) => t.z))).toEqual(new Set([want.z]));
  });

  it('street level stays at the file’s last zoom and asks for a handful of tiles', () => {
    const want = wanted(TOWN, 0.4);
    expect(want.z).toBe(15);
    expect(want.tiles.length).toBeLessThanOrEqual(4);
  });

  it('covers the whole canvas when the scene shifts the projection for its panels (Scene.applyViewOffset)', () => {
    // Where a ray through a canvas point meets the map plane.
    const ground = (camera, sx, sy) => {
      const p = new THREE.Vector3((sx / W) * 2 - 1, 1 - (sy / H) * 2, 0.5).unproject(camera);
      const dir = p.sub(camera.position).normalize();
      return camera.position.clone().addScaledVector(dir, -camera.position.z / dir.z);
    };
    for (const [dx, dy] of [[0, 0], [-120, 90], [150, -40]]) {
      const { camera, target } = look(TOWN, 3);
      // As applyViewOffset does: a left panel and the label band on top move the picture right and down.
      if (dx || dy) camera.setViewOffset(W, H, -dx, -dy, W, H);
      camera.updateProjectionMatrix();
      camera.updateMatrixWorld();
      const v = viewOf(camera, target, W, H);
      const topLeft = ground(camera, 0, 0);
      const bottomRight = ground(camera, W, H);
      const middle = ground(camera, W / 2, H / 2);
      expect(v.minLon).toBeCloseTo(lonOfX(topLeft.x), 7);
      expect(v.maxLat).toBeCloseTo(latOfY(topLeft.y), 7);
      expect(v.maxLon).toBeCloseTo(lonOfX(bottomRight.x), 7);
      expect(v.minLat).toBeCloseTo(latOfY(bottomRight.y), 7);
      expect(v.cx).toBeCloseTo(middle.x, 7);
      expect(v.cy).toBeCloseTo(middle.y, 7);
    }
  });

  it('fades in over the half zoom before TILE_MIN_ZOOM', () => {
    const near = (km) => {
      const { camera, target } = look(TOWN, km);
      return viewZoom(viewOf(camera, target, W, H));
    };
    // Find the height where the view zoom is just above TILE_MIN_ZOOM - 0.5, then at TILE_MIN_ZOOM.
    let km = 400;
    while (near(km) < TILE_MIN_ZOOM - 0.4) km *= 0.95;
    const start = wanted(TOWN, km);
    expect(start.fade).toBeGreaterThan(0);
    expect(start.fade).toBeLessThan(0.5);
    expect(start.z).toBe(TILE_MIN_ZOOM);
  });
});

describe('tileUrl', () => {
  it('fills the template and only ever gives a path on the app’s own origin', () => {
    expect(tileUrl(INFO.tiles, 15, 17303, 14515)).toBe('/api/map/abc123/15/17303/14515.mvt');
    for (const template of [
      'https://tiles.example.com/{z}/{x}/{y}.mvt',
      '//tiles.example.com/api/map/abc/{z}/{x}/{y}.mvt',
      '/api/map/abc/../../{z}/{x}/{y}.mvt',
      '/api/map/abc/{z}/{x}/{y}.mvt?x=https://example.com',
    ]) {
      expect(() => tileUrl(template, 1, 2, 3)).toThrow(/unexpected tile URL/);
    }
  });
});

/** A tile with a road, water and one place, at the tile's own address. */
function fakeGeo({ z, x, y }) {
  const layers = decodeTile(
    encodeTile([
      { name: 'water', features: [{ type: 3, props: { kind: 'water' }, geometry: [[0, 0, 4096, 0, 4096, 2000, 0, 2000]] }] },
      { name: 'roads', features: [{ type: 2, props: { kind: 'major_road' }, geometry: [[0, 3000, 4096, 3000]] }] },
      { name: 'places', features: [{ type: 1, props: { kind: 'locality', name: `P${x}-${y}`, min_zoom: 10 }, geometry: [[2048, 2048]] }] },
    ]),
    MAP_LAYERS,
  );
  return buildTileGeometry(layers, z, x, y);
}

function makeTiles({ info = INFO, bytes = () => new ArrayBuffer(8) } = {}) {
  const urls = [];
  const fetchJson = vi.fn(async () => info);
  const pendingBytes = [];
  const fetchBytes = vi.fn(
    (url) =>
      new Promise((resolve) => {
        urls.push(url);
        pendingBytes.push(() => resolve(bytes(url)));
      }),
  );
  const decode = vi.fn(async (job) => fakeGeo(job));
  const makeLabel = (text) => {
    const o = new THREE.Object3D();
    o.userData = { w: text.length * 8, h: 20 };
    o.material = { dispose() {} };
    return o;
  };
  const onChange = vi.fn();
  const tiles = new MapTiles({ fetchJson, fetchBytes, decode, makeLabel, onChange });
  const release = async () => {
    while (pendingBytes.length) pendingBytes.shift()();
    await flush();
  };
  return { tiles, urls, fetchJson, fetchBytes, decode, onChange, release };
}

const step = (tiles, place, km, active = true) => {
  const { camera, target } = look(place, km);
  return tiles.update(active, camera, target, W, H);
};

describe('MapTiles', () => {
  it('asks nothing at all while the server has no map', async () => {
    const t = makeTiles();
    step(t.tiles, TOWN, 2);
    await flush();
    step(t.tiles, TOWN, 2);
    expect(t.fetchJson).not.toHaveBeenCalled();
    expect(t.fetchBytes).not.toHaveBeenCalled();
    expect(t.tiles.group.visible).toBe(false);
  });

  it('asks no tile at overview zoom or outside the region, and shows nothing there', async () => {
    const t = makeTiles();
    t.tiles.setEnabled(true);
    step(t.tiles, TOWN, 20000);
    await flush();
    step(t.tiles, TOWN, 20000);
    step(t.tiles, OUTSIDE, 0.4);
    step(t.tiles, TOWN, 1100);
    expect(t.fetchJson).toHaveBeenCalledTimes(1);
    expect(t.fetchJson).toHaveBeenCalledWith('/api/map');
    expect(t.fetchBytes).not.toHaveBeenCalled();
    expect(t.tiles.group.visible).toBe(false);
    expect(t.tiles.cover).toBe(0);
  });

  it('zoomed in on a town: only the visible tiles, a few at a time, all from /api/map on this origin', async () => {
    const t = makeTiles();
    t.tiles.setEnabled(true);
    step(t.tiles, TOWN, 2);
    await flush();
    step(t.tiles, TOWN, 2);
    const want = wanted(TOWN, 2);
    expect(t.fetchBytes).toHaveBeenCalledTimes(Math.min(MAX_IN_FLIGHT, want.tiles.length));
    for (let k = 0; k < 10 && t.urls.length < want.tiles.length; k += 1) {
      await t.release();
      step(t.tiles, TOWN, 2);
    }
    await t.release();
    expect(t.urls.sort()).toEqual(want.tiles.map((w) => `/api/map/abc123/${w.key}.mvt`).sort());
    for (const url of t.urls) expect(new URL(url, 'https://app.example').origin).toBe('https://app.example');
    expect(step(t.tiles, TOWN, 2)).toBe(true);
    expect(t.tiles.group.visible).toBe(true);
    expect(t.tiles.cover).toBe(1);
    expect(t.tiles.shown.size).toBe(want.tiles.length);
    // Panning back over the same tiles asks for nothing new.
    step(t.tiles, TOWN, 2);
    expect(t.urls.length).toBe(want.tiles.length);
  });

  it('a loaded parent stands in while the deeper tiles load, so zooming in shows no hole', async () => {
    const t = makeTiles();
    t.tiles.setEnabled(true);
    step(t.tiles, TOWN, 8);
    await flush();
    for (let k = 0; k < 10; k += 1) {
      step(t.tiles, TOWN, 8);
      await t.release();
    }
    const coarse = wanted(TOWN, 8);
    step(t.tiles, TOWN, 0.4);
    const fine = wanted(TOWN, 0.4);
    expect(fine.z).toBeGreaterThan(coarse.z);
    const parent = `${coarse.z}/${fine.tiles[0].x >> (fine.z - coarse.z)}/${fine.tiles[0].y >> (fine.z - coarse.z)}`;
    expect(t.tiles.shown.has(parent)).toBe(true);
    expect(t.tiles.tiles.get(parent).obj.visible).toBe(true);
  });

  it('an empty tile (204) is kept as empty and not asked again; place names never overlap', async () => {
    const t = makeTiles({ bytes: (url) => (url.endsWith('0.mvt') ? null : new ArrayBuffer(8)) });
    t.tiles.setEnabled(true);
    step(t.tiles, TOWN, 2);
    await flush();
    for (let k = 0; k < 10; k += 1) {
      step(t.tiles, TOWN, 2);
      await t.release();
    }
    const asked = t.urls.length;
    step(t.tiles, TOWN, 2);
    expect(t.urls.length).toBe(asked);
    const boxes = t.tiles.labelsShown.map((l) => {
      const { camera, target } = look(TOWN, 2);
      const v = viewOf(camera, target, W, H);
      const sx = (l.position.x - v.cx) / v.worldPerPx;
      const sy = (l.position.y - v.cy) / v.worldPerPx;
      return [sx - l.userData.w / 2, sy - l.userData.h / 2, sx + l.userData.w / 2, sy + l.userData.h / 2];
    });
    expect(boxes.length).toBeGreaterThan(0);
    for (let i = 0; i < boxes.length; i += 1) {
      for (let j = i + 1; j < boxes.length; j += 1) {
        const [a, b] = [boxes[i], boxes[j]];
        expect(a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3]).toBe(false);
      }
    }
  });

  it('switching the map off frees every tile', async () => {
    const t = makeTiles();
    t.tiles.setEnabled(true);
    step(t.tiles, TOWN, 2);
    await flush();
    step(t.tiles, TOWN, 2);
    await t.release();
    t.tiles.setEnabled(false);
    expect(t.tiles.tiles.size).toBe(0);
    expect(t.tiles.group.children.length).toBe(0);
    expect(t.tiles.group.visible).toBe(false);
  });
});

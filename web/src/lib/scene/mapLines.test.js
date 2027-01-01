import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { MAP_HALF_HEIGHT, xOfLon, yOfLat } from '../layouts/map.js';
import { DETAIL_LON_SPAN, EUROPE_LON_SPAN, MapLines, pickMapTier, segmentsFromPolylines } from './mapLines.js';

const flush = () => new Promise((done) => setTimeout(done, 0));

function cameraAt(lon, lat, lonSpan, width = 1500, height = 1000) {
  const cam = new THREE.PerspectiveCamera(45, width / height, 0.0001, 2000);
  const halfW = ((lonSpan / 2) * (0.82 * 100)) / 180;
  const halfH = (halfW * height) / width;
  const dist = halfH / Math.tan(THREE.MathUtils.degToRad(22.5));
  const target = new THREE.Vector3(xOfLon(lon), yOfLat(lat), 0);
  cam.position.set(target.x, target.y, dist);
  cam.lookAt(target);
  return { cam, target, width, height };
}

describe('mapLines', () => {
  it('picks 110m for world, 50m for country outside Europe, and 10m-eu for Europe close zoom', () => {
    expect(pickMapTier({ minLon: -180, maxLon: 180, minLat: -90, maxLat: 90 })).toBe('110m');
    expect(pickMapTier({ minLon: 0, maxLon: DETAIL_LON_SPAN - 10, minLat: 30, maxLat: 60 })).toBe('50m');
    expect(pickMapTier({ minLon: 10, maxLon: 10 + EUROPE_LON_SPAN - 5, minLat: 50, maxLat: 60 })).toBe('10m-eu');
    expect(pickMapTier({ minLon: -100, maxLon: -100 + EUROPE_LON_SPAN - 5, minLat: 30, maxLat: 45 })).toBe('50m');
  });

  it('drops segments with both endpoints inside excludeBox and keeps crossing segments', () => {
    const lines = [
      new Float32Array([0, 40, 10, 40, 50, 40]), // first inside, second crosses edge of [-25,34,45,72]
      new Float32Array([100, 10, 105, 12]), // fully outside
    ];
    const segs = segmentsFromPolylines(lines, [-25, 34, 45, 72]);
    // Keeps crossing segment (10,40 -> 50,40) and outside segment (100,10 -> 105,12) = 2 segments = 12 floats.
    expect(segs).toHaveLength(12);
    expect(segs[0]).toBeCloseTo(xOfLon(10), 4);
    expect(segs[3]).toBeCloseTo(xOfLon(50), 4);
    expect(segs[6]).toBeCloseTo(xOfLon(100), 4);
    expect(segs[7]).toBeCloseTo(yOfLat(10), 4);
  });

  it('starts on 110m, lazily upgrades to 50m and 10m-eu, brightens when zoomed in, and disposes cleanly', async () => {
    let loaded = 0;
    const ml = new MapLines({
      onLoad: () => {
        loaded += 1;
      },
      loadDetail: async () => ({
        coastline50m: () => [new Float32Array([0, 40, 1, 41, 50, 40])],
        borders50m: () => [new Float32Array([10, 50, 11, 51])],
      }),
      loadEurope: async () => ({
        EUROPE_BOX: [-25, 34, 45, 72],
        coastlineEurope10m: () => [new Float32Array([10, 48, 10.5, 48.5, 11, 49])],
        bordersEurope10m: () => [new Float32Array([9.5, 48, 10, 49])],
      }),
    });
    expect(ml.group.visible).toBe(false);

    // World overview: 110m instant.
    const w = cameraAt(0, 0, 300);
    expect(ml.update(true, w.cam, w.target, w.width, w.height)).toBe(true);
    expect(ml.tier).toBe('110m');
    const wideCoastOpacity = ml.coastMat.opacity;
    expect(ml.coastMesh.geometry.getAttribute('position').count).toBeGreaterThan(1000);
    expect(ml.borderMesh.geometry.getAttribute('position').count).toBeGreaterThan(500);

    // Zoom to Europe: triggers lazy loads of 50m and 10m-eu.
    const e = cameraAt(10.5, 48.5, 15);
    ml.update(true, e.cam, e.target, e.width, e.height);
    await flush();
    expect(loaded).toBe(2);
    expect(ml.update(true, e.cam, e.target, e.width, e.height)).toBe(true);
    expect(ml.tier).toBe('10m-eu');
    expect(ml.coastMat.opacity).toBeGreaterThan(wideCoastOpacity);
    expect(MAP_HALF_HEIGHT).toBeGreaterThan(0);

    // Inactive hides cleanly.
    expect(ml.update(false, e.cam, e.target, e.width, e.height)).toBe(true);
    expect(ml.group.visible).toBe(false);
    ml.dispose();
  });
});

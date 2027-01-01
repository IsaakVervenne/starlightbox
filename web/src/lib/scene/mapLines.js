// Multi-resolution vector map lines for *Map*: frame, country borders, and coastline.
// Uses Natural Earth public-domain data bundled in the repo (no CDN, no runtime network fetches):
// - World overview: 1:110m coastline (coastline.js) + 1:110m country borders (mapBorders110m.js), instant.
// - Country zoom (visible lon span <= DETAIL_LON_SPAN): lazy-loads 1:50m world coastline + borders (mapDetail.js).
// - Europe close zoom (visible lon span <= EUROPE_LON_SPAN overlapping EUROPE_BOX): lazy-loads 1:10m Europe
//   coastline + borders (mapEurope10m.js) and replaces the interior of EUROPE_BOX without double-drawing.
import * as THREE from 'three';
import { LINE_LENGTHS, coastline } from '../layouts/coastline.js';
import { borders110m } from '../layouts/mapBorders110m.js';
import { MAP_HALF_HEIGHT, MAP_HALF_WIDTH, lonOfX, xOfLon, yOfLat } from '../layouts/map.js';

/** Visible longitude span (degrees) below which 1:50m replaces 1:110m. */
export const DETAIL_LON_SPAN = 110;
/** Visible longitude span (degrees) below which 1:10m Europe replaces 1:50m inside Europe. */
export const EUROPE_LON_SPAN = 32;
/** Below this visible longitude span (degrees), coast & borders brighten slightly for close reading. */
const CLOSE_LON_SPAN = 60;

const COLOR_FRAME = 0x4b5173;
const COLOR_BORDER = 0x848cc2;
const COLOR_COAST = 0xa8c0eb;

const OPACITY_FRAME = 0.74;
const OPACITY_BORDER_WIDE = 0.66;
const OPACITY_BORDER_CLOSE = 0.80;
const OPACITY_COAST_WIDE = 0.86;
const OPACITY_COAST_CLOSE = 0.95;

/** Convert flat coastline (coastline.js) to LineSegments world positions. */
function segmentsFromFlat(ll, lengths) {
  let nSeg = 0;
  for (const len of lengths) nSeg += Math.max(0, len - 1);
  const out = new Float32Array(nSeg * 6);
  let v = 0;
  let o = 0;
  for (const len of lengths) {
    for (let k = 1; k < len; k += 1) {
      const a = (v + k - 1) * 2;
      const b = (v + k) * 2;
      out[o] = xOfLon(ll[a]);
      out[o + 1] = yOfLat(ll[a + 1]);
      out[o + 3] = xOfLon(ll[b]);
      out[o + 4] = yOfLat(ll[b + 1]);
      o += 6;
    }
    v += len;
  }
  return out;
}

/**
 * Convert an array of polylines (lon, lat degree pairs) to LineSegments world positions.
 * If `excludeBox` is given ([minLon, minLat, maxLon, maxLat]), drops segments where both endpoints lie inside it.
 */
export function segmentsFromPolylines(lines, excludeBox = null) {
  let nSeg = 0;
  for (const arr of lines) nSeg += Math.max(0, arr.length / 2 - 1);
  const buf = new Float32Array(nSeg * 6);
  let o = 0;
  const inBox = excludeBox
    ? (lon, lat) => lon >= excludeBox[0] && lon <= excludeBox[2] && lat >= excludeBox[1] && lat <= excludeBox[3]
    : null;
  for (const arr of lines) {
    for (let k = 2; k < arr.length; k += 2) {
      const lo0 = arr[k - 2];
      const la0 = arr[k - 1];
      const lo1 = arr[k];
      const la1 = arr[k + 1];
      if (inBox && inBox(lo0, la0) && inBox(lo1, la1)) continue;
      buf[o] = xOfLon(lo0);
      buf[o + 1] = yOfLat(la0);
      buf[o + 3] = xOfLon(lo1);
      buf[o + 4] = yOfLat(la1);
      o += 6;
    }
  }
  return o === buf.length ? buf : buf.slice(0, o);
}

/** The map's outer frame: lon ±180, lat ±90. */
function frameSegments() {
  const w = MAP_HALF_WIDTH;
  const h = MAP_HALF_HEIGHT;
  return new Float32Array([
    -w, h, 0, w, h, 0,
    w, h, 0, w, -h, 0,
    w, -h, 0, -w, -h, 0,
    -w, -h, 0, -w, h, 0,
  ]);
}

function makeGeo(segments) {
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(segments, 3));
  return g;
}

/** Choose the target resolution tier from the camera's visible longitude bounds. */
export function pickMapTier(viewBounds, europeBox = [-25, 34, 45, 72]) {
  const { minLon, maxLon, minLat, maxLat } = viewBounds;
  const span = maxLon - minLon;
  if (span <= EUROPE_LON_SPAN) {
    const overlapsEurope =
      maxLon >= europeBox[0] && minLon <= europeBox[2] && maxLat >= europeBox[1] && minLat <= europeBox[3];
    if (overlapsEurope) return '10m-eu';
  }
  if (span <= DETAIL_LON_SPAN) return '50m';
  return '110m';
}

export class MapLines {
  /**
   * @param {{ onLoad?: () => void, loadDetail?: () => Promise<object>, loadEurope?: () => Promise<object> }} [opts]
   */
  constructor({ onLoad = null, loadDetail = null, loadEurope = null } = {}) {
    this.onLoad = onLoad;
    this.loadDetailFn = loadDetail ?? (() => import('../layouts/mapDetail.js'));
    this.loadEuropeFn = loadEurope ?? (() => import('../layouts/mapEurope10m.js'));

    this.group = new THREE.Group();
    this.group.renderOrder = -2;
    this.group.visible = false;

    const lineMat = (color, opacity) =>
      new THREE.LineBasicMaterial({
        color,
        transparent: true,
        opacity,
        depthWrite: false,
        depthTest: false,
      });

    this.frameMat = lineMat(COLOR_FRAME, OPACITY_FRAME);
    this.borderMat = lineMat(COLOR_BORDER, OPACITY_BORDER_WIDE);
    this.coastMat = lineMat(COLOR_COAST, OPACITY_COAST_WIDE);

    this.frameMesh = new THREE.LineSegments(makeGeo(frameSegments()), this.frameMat);
    this.borderMesh = new THREE.LineSegments(new THREE.BufferGeometry(), this.borderMat);
    this.coastMesh = new THREE.LineSegments(new THREE.BufferGeometry(), this.coastMat);
    for (const m of [this.frameMesh, this.borderMesh, this.coastMesh]) {
      m.frustumCulled = false;
      this.group.add(m);
    }

    // Cached segment arrays by tier.
    this.base = null;
    this.detail = null;
    this.detailLoading = false;
    this.europe = null;
    this.europeLoading = false;
    this.tier = null;
    this.disposed = false;
    /** 0–1, set by the scene: how much the street-level map covers the view. Its own coast and water are
     * exact there, so Natural Earth's coast fades out and the borders dim; 0 (every other view) changes nothing. */
    this.cover = 0;
  }

  ensureBase() {
    if (this.base) return this.base;
    this.base = {
      coast: segmentsFromFlat(coastline(), LINE_LENGTHS),
      borders: segmentsFromPolylines(borders110m()),
    };
    return this.base;
  }

  requestDetail() {
    if (this.detail || this.detailLoading || this.disposed) return;
    this.detailLoading = true;
    this.loadDetailFn()
      .then((mod) => {
        if (this.disposed) return;
        this.detail = {
          coastLines: mod.coastline50m(),
          borderLines: mod.borders50m(),
          coast: null,
          borders: null,
          coastExEu: null,
          bordersExEu: null,
        };
        this.onLoad?.();
      })
      .catch((err) => {
        console.warn('mapDetail:', err?.message ?? err);
      })
      .finally(() => {
        this.detailLoading = false;
      });
  }

  requestEurope() {
    if (this.europe || this.europeLoading || this.disposed) return;
    this.europeLoading = true;
    this.loadEuropeFn()
      .then((mod) => {
        if (this.disposed) return;
        this.europe = {
          box: mod.EUROPE_BOX,
          coast: segmentsFromPolylines(mod.coastlineEurope10m()),
          borders: segmentsFromPolylines(mod.bordersEurope10m()),
        };
        this.onLoad?.();
      })
      .catch((err) => {
        console.warn('mapEurope10m:', err?.message ?? err);
      })
      .finally(() => {
        this.europeLoading = false;
      });
  }

  /** Apply a tier's BufferGeometries (lazy-building cached segments). */
  applyTier(tier) {
    if (tier === this.tier) return false;
    let coastSegs;
    let borderSegs;
    if (tier === '10m-eu' && this.detail && this.europe) {
      const b = this.europe.box;
      // Trim slightly inside the Europe box so border segments crossing its edge stay continuous without overlap.
      const inset = [b[0] + 0.15, b[1] + 0.15, b[2] - 0.15, b[3] - 0.15];
      if (!this.detail.coastExEu) {
        this.detail.coastExEu = segmentsFromPolylines(this.detail.coastLines, inset);
        this.detail.bordersExEu = segmentsFromPolylines(this.detail.borderLines, inset);
      }
      coastSegs = new Float32Array(this.detail.coastExEu.length + this.europe.coast.length);
      coastSegs.set(this.detail.coastExEu, 0);
      coastSegs.set(this.europe.coast, this.detail.coastExEu.length);
      borderSegs = new Float32Array(this.detail.bordersExEu.length + this.europe.borders.length);
      borderSegs.set(this.detail.bordersExEu, 0);
      borderSegs.set(this.europe.borders, this.detail.bordersExEu.length);
    } else if ((tier === '50m' || tier === '10m-eu') && this.detail) {
      if (!this.detail.coast) {
        this.detail.coast = segmentsFromPolylines(this.detail.coastLines);
        this.detail.borders = segmentsFromPolylines(this.detail.borderLines);
      }
      coastSegs = this.detail.coast;
      borderSegs = this.detail.borders;
      tier = '50m';
    } else {
      const base = this.ensureBase();
      coastSegs = base.coast;
      borderSegs = base.borders;
      tier = '110m';
    }
    if (tier === this.tier) return false;
    this.tier = tier;
    this.coastMesh.geometry.dispose();
    this.borderMesh.geometry.dispose();
    this.coastMesh.geometry = makeGeo(coastSegs);
    this.borderMesh.geometry = makeGeo(borderSegs);
    return true;
  }

  /**
   * Show or hide the map vector layer, and update its resolution tier and opacity for the current 2D camera view.
   * Returns true if the mesh changed (caller should re-render).
   */
  update(active, camera, target, width, height) {
    if (this.group.visible !== active) {
      this.group.visible = active;
      if (!active) return true;
    }
    if (!active) return false;
    const dist = Math.max(0.0001, camera.position.distanceTo(target));
    const tanV = Math.tan(THREE.MathUtils.degToRad((camera.fov || 45) / 2));
    const halfH = dist * tanV;
    const halfW = (halfH * width) / Math.max(1, height);
    const minLon = lonOfX(target.x - halfW);
    const maxLon = lonOfX(target.x + halfW);
    const minLat = (target.y - halfH) * (90 / MAP_HALF_HEIGHT);
    const maxLat = (target.y + halfH) * (90 / MAP_HALF_HEIGHT);
    const span = maxLon - minLon;

    const want = pickMapTier({ minLon, maxLon, minLat, maxLat }, this.europe?.box);
    if (want !== '110m') this.requestDetail();
    if (want === '10m-eu') this.requestEurope();

    const changed = this.applyTier(want);
    const close = span <= CLOSE_LON_SPAN;
    const cover = Math.max(0, Math.min(1, this.cover || 0));
    const nextCoast = (close ? OPACITY_COAST_CLOSE : OPACITY_COAST_WIDE) * (1 - 0.85 * cover);
    const nextBorder = (close ? OPACITY_BORDER_CLOSE : OPACITY_BORDER_WIDE) * (1 - 0.4 * cover);
    let opChanged = false;
    if (this.coastMat.opacity !== nextCoast) {
      this.coastMat.opacity = nextCoast;
      opChanged = true;
    }
    if (this.borderMat.opacity !== nextBorder) {
      this.borderMat.opacity = nextBorder;
      opChanged = true;
    }
    return changed || opChanged;
  }

  /** Re-mark materials dirty after a WebGL context restore. */
  contextRestored() {
    for (const m of [this.frameMesh, this.borderMesh, this.coastMesh]) {
      for (const a of Object.values(m.geometry.attributes)) a.needsUpdate = true;
      m.material.needsUpdate = true;
    }
  }

  dispose() {
    this.disposed = true;
    for (const m of [this.frameMesh, this.borderMesh, this.coastMesh]) {
      m.geometry.dispose();
      m.material.dispose();
    }
  }
}

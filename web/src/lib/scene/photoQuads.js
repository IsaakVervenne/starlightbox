// The photos that replace the stars when the camera comes close. Three parts:
//
// - selectQuads(): which points are a photo in this view, and how large. Pure.
// - The pictures: photoCells.js fetches and decodes them, LayerPool gives each a layer of one texture array, and at
//   most UPLOADS_PER_FRAME of them go to the GPU per frame, one layer at a time.
// - The quads: one InstancedMesh in a scene of its own, drawn over the stars, painted from back to front.
//
// A point stays a star until its picture is on the GPU; then the star fades out while the photo fades in, and the
// other way round when it goes (`covered`, read by scene.js applyAlphaTargets). pick() answers from the rectangles of
// the last frame, so a click always meets what the person sees.
import * as THREE from 'three';
import { CELL_SIZE, LEVELS, levelOf } from './cellImage.js';
import { LayerPool } from './layerPool.js';
import { MAP_CLUSTER_PHOTO_PX, MAP_SINGLE_PHOTO_PX } from './mapClusters.js';
import { createPhotoCells } from './photoCells.js';

/** The most photos at once, and the layers of the texture array. */
export const MAX_QUADS = 1024;
/** A photo's reference size in world units: grows with zoom like everything else in the cloud. */
export const QUAD_WORLD = 2;
/** The largest photo at default sizeScale (CSS px, long side): cells are 128 px. */
export const QUAD_MAX_PX = 128;
/** Absolute cap on the photo long side (CSS px) when the "Photo size" slider is above 100 %. */
export const QUAD_ABS_MAX_PX = 224;
/** From this projected world size on (CSS px) a star may become a photo … */
export const QUAD_MIN_PX = 22;
/** … and below this one it becomes a star again (hysteresis margin against zoom flicker). */
export const QUAD_KEEP_PX = 18;
/** "Show photos" at or below this value ("Very late") hides cluster photos on *Map*. */
export const MAP_CLUSTER_HIDE_SHOW = 0.4;
/** Smallest drawn photo long side at default sizeScale (CSS px) once eligible. */
const QUAD_MIN_DRAW_PX = 16;
/**
 * Required local screen spacing (sqrt(disc area / count) inside SPACE_RADIUS, CSS px) at default "Show photos".
 * Measuring area per point instead of the single nearest neighbour keeps the dense middle of a sunflower from being
 * rejected by jittered pairs while keeping a large-library overview pure stars.
 */
export const QUAD_SPACE_PX = 16;
/** Hysteresis floor for local spacing (CSS px), so photos at the limit do not flicker on small zoom wobbles. */
export const QUAD_SPACE_KEEP = 12;
/** Mild overlap factor: a photo's long side may reach this multiple of its local spacing. */
export const QUAD_OVERLAP = 1.45;
/**
 * In 3D a point much further away than a photo lies behind it and does not crowd it; counting it would leave
 * no photo in front of a dense cloud. Up to this many times the photo's depth it counts as a neighbour beside it.
 */
export const BEHIND = 1.15;
// An emphasis (search hits, similar photos) dims the other photos to this share of their light. A highlight does not:
// the whole view would flash while the pointer crosses the photos, so the highlighted one gets a frame instead.
const DIM_LIGHT = 0.12;
/**
 * While a search draws its hits' photos larger (setEmphasis `photos`), a hit's photo is this many times the
 * size it would have, at most HIT_MAX_PX / HIT_FOCUS_GAIN; the hit stepped to (scene.focused) is HIT_FOCUS_GAIN
 * times the largest hit, at most HIT_MAX_PX, so it is the largest even in a crowd; and hits are chosen before any other
 * photo when there are more than the cap.
 */
export const HIT_PHOTO_SCALE = 1.6;
export const HIT_FOCUS_GAIN = 1.25;
export const HIT_MAX_PX = 256;
const HIT_PRIORITY = 1000;

/**
 * The light of a photo that shows at `dim` of its brightness on screen, as a star at alpha `dim` does. The photo
 * shader multiplies in linear light, so a light of 0.06 showed as about 27 % on screen: hand it the linear value.
 */
export const photoLight = (dim) =>
  dim <= 0.04045 ? dim / 12.92 : Math.pow((dim + 0.055) / 1.055, 2.4);
const FADE_PER_S = 7; // as the stars' (scene.js)
export const UPLOADS_PER_FRAME = 32;
/** Main-thread budget per frame for uploading decoded photo cells (always uploads at least 1 cell). */
export const UPLOAD_BUDGET_MS = 4;
const BIN = 32; // CSS px: the side of a neighbour-search bin
const SPACE_RADIUS = 64; // CSS px: disc radius for local spacing (2 bins in each direction)
const SPACE_AREA = Math.PI * SPACE_RADIUS * SPACE_RADIUS;
// Priority shaping when candidates exceed `cap`: permanent per-point hash in [0, 1) spreads photos evenly over the
// whole view at equal depth (2D) without screen-cell flicker when panning; in 3D log-depth keeps nearer clusters ahead
// of distant background ones; covered points get a keep bonus so small pan/zoom nudges do not swap them out.
const DEPTH_WEIGHT = 1.2;
const KEEP_BONUS = 0.2;

/** Deterministic [0, 1) priority for point index `i` (independent of screen position and sort order). */
function hash01(i) {
  let h = Math.imul(i + 1, 0x9e3779b1) ^ 0x85ebca6b;
  h ^= h >>> 15;
  h = Math.imul(h, 0x2c1b3c6d);
  h ^= h >>> 12;
  return (h >>> 0) / 4294967296;
}

/**
 * The points that are a photo in this view. A point qualifies when its projected world size passes QUAD_MIN_PX (or
 * QUAD_KEEP_PX while already covered) and its local screen spacing passes QUAD_SPACE_PX / √show (or QUAD_SPACE_KEEP /
 * √show). Its long side follows the local spacing with mild overlap (QUAD_OVERLAP), clamped to [minPx, maxPx] and
 * scaled by `sizeScale`. When more than `cap` qualify, a deterministic per-point hash (weighted gently by depth in 3D)
 * spreads the photos evenly across the view; already-covered photos receive KEEP_BONUS to prevent limit flicker.
 *
 * `tuning.hits` (search hits drawn larger): a point it marks needs only the projected size to be a photo, not the
 * spacing (the photos around it are dimmed), is HIT_PHOTO_SCALE times larger, and comes before every other point when
 * more than `cap` qualify.
 *
 * @param {object} view
 * @param {Float32Array} view.pos      n × 3, the places of the points at rest (without the drift, so sizes hold still)
 * @param {Uint8Array} view.mask       n, 1 = visible
 * @param {Uint8Array} view.covered    n, 1 = a photo now (hysteresis holds)
 * @param {ArrayLike<number>} view.matrix  projection × view, column-major
 * @param {{ x: number, y: number, z: number }} view.eye  the camera's place
 * @param {number} view.proj           CSS px per world unit at distance 1
 * @param {number} view.width          the canvas in CSS px
 * @param {number} view.height
 * @param {number} [cap]
 * @param {{ show?: number, sizeScale?: number, hits?: Uint8Array | null }} [tuning]  "Show photos" (> 1 = sooner),
 *   "Photo size" and the hits to draw larger
 * @returns {{ index: number, size: number }[]}
 */
export function selectQuads({ pos, mask, covered, matrix: m, proj, width, height }, cap = MAX_QUADS, tuning = {}) {
  const n = mask.length;
  const show = Number.isFinite(tuning.show) ? Math.max(0.25, Math.min(4, tuning.show)) : 1;
  const sizeScale = Number.isFinite(tuning.sizeScale) ? Math.max(0.5, Math.min(2, tuning.sizeScale)) : 1;
  const hits = tuning.hits && tuning.hits.length === n ? tuning.hits : null;
  const sqrtShow = Math.sqrt(show);
  const enterSpace = QUAD_SPACE_PX / sqrtShow;
  const keepSpace = QUAD_SPACE_KEEP / sqrtShow;
  const maxPx = Math.min(QUAD_ABS_MAX_PX, QUAD_MAX_PX * sizeScale);
  const minPx = Math.max(8, QUAD_MIN_DRAW_PX * sizeScale);
  // No point beyond this depth can be a photo, or a neighbour that crowds one.
  const far = ((QUAD_WORLD * show * proj) / QUAD_KEEP_PX) * BEHIND;
  const pad = Math.max(SPACE_RADIUS, Math.ceil(maxPx / 2));
  const ids = [];
  const xs = [];
  const ys = [];
  const ds = [];
  for (let i = 0; i < n; i += 1) {
    if (!mask[i]) continue;
    const x = pos[i * 3];
    const y = pos[i * 3 + 1];
    const z = pos[i * 3 + 2];
    const d = m[3] * x + m[7] * y + m[11] * z + m[15];
    if (!(d > 0.0001 && d < far)) continue;
    const sx = (((m[0] * x + m[4] * y + m[8] * z + m[12]) / d) * 0.5 + 0.5) * width;
    const sy = ((-(m[1] * x + m[5] * y + m[9] * z + m[13]) / d) * 0.5 + 0.5) * height;
    if (sx < -pad || sy < -pad || sx >= width + pad || sy >= height + pad) continue;
    ids.push(i);
    xs.push(sx);
    ys.push(sy);
    ds.push(d);
  }
  const count = ids.length;
  if (!count) return [];

  // Bins of BIN px over the padded canvas: the points of bin b are items[start[b]..start[b + 1]).
  const cols = Math.ceil((width + 2 * pad) / BIN);
  const rows = Math.ceil((height + 2 * pad) / BIN);
  const start = new Uint32Array(cols * rows + 1);
  const binOf = new Uint32Array(count);
  for (let k = 0; k < count; k += 1) {
    binOf[k] = Math.floor((xs[k] + pad) / BIN) + cols * Math.floor((ys[k] + pad) / BIN);
    start[binOf[k] + 1] += 1;
  }
  for (let b = 0; b < cols * rows; b += 1) start[b + 1] += start[b];
  const fill = start.slice(0, cols * rows);
  const items = new Uint32Array(count);
  for (let k = 0; k < count; k += 1) {
    items[fill[binOf[k]]] = k;
    fill[binOf[k]] += 1;
  }

  const r2 = SPACE_RADIUS * SPACE_RADIUS;
  const ring = Math.ceil(SPACE_RADIUS / BIN);
  /** Local count of visible points (including k) within SPACE_RADIUS, stopping early past `maxCount`. */
  const localCount = (k, maxCount) => {
    const x = xs[k];
    const y = ys[k];
    const limit = ds[k] * BEHIND;
    const cx = binOf[k] % cols;
    const cy = Math.floor(binOf[k] / cols);
    const y0 = Math.max(0, cy - ring);
    const y1 = Math.min(rows - 1, cy + ring);
    const x0 = Math.max(0, cx - ring);
    const x1 = Math.min(cols - 1, cx + ring);
    let hits = 0;
    for (let by = y0; by <= y1; by += 1) {
      const rowBase = by * cols;
      for (let bx = x0; bx <= x1; bx += 1) {
        const b = rowBase + bx;
        for (let p = start[b]; p < start[b + 1]; p += 1) {
          const j = items[p];
          if (ds[j] > limit) continue;
          const dx = xs[j] - x;
          const dy = ys[j] - y;
          if (dx * dx + dy * dy > r2) continue;
          hits += 1;
          if (hits > maxCount) return hits;
        }
      }
    }
    return hits;
  };

  const out = [];
  const half = maxPx / 2;
  for (let k = 0; k < count; k += 1) {
    if (xs[k] < -half || ys[k] < -half || xs[k] > width + half || ys[k] > height + half) continue;
    const i = ids[k];
    const isCovered = covered[i] === 1;
    const leastWorld = isCovered ? QUAD_KEEP_PX : QUAD_MIN_PX;
    const worldPx = (QUAD_WORLD * show * proj) / ds[k];
    if (worldPx < leastWorld) continue;
    const leastSpace = isCovered ? keepSpace : enterSpace;
    const maxCount = Math.floor(SPACE_AREA / (leastSpace * leastSpace));
    const near = localCount(k, maxCount);
    const hit = hits !== null && hits[i] === 1;
    if (near > maxCount && !hit) continue;
    const spaceSize = near <= 1 ? QUAD_ABS_MAX_PX : Math.sqrt(SPACE_AREA / near) * QUAD_OVERLAP;
    let size = Math.max(minPx, Math.min(maxPx, worldPx * sizeScale, spaceSize * sizeScale));
    if (hit) size = Math.min(HIT_MAX_PX / HIT_FOCUS_GAIN, size * HIT_PHOTO_SCALE);
    const score = Math.log(ds[k]) * DEPTH_WEIGHT + hash01(i) - (isCovered ? KEEP_BONUS : 0) - (hit ? HIT_PRIORITY : 0);
    out.push({ index: i, size, score });
  }
  out.sort((a, b) => a.score - b.score || a.index - b.index);
  return out.slice(0, cap).map(({ index, size }) => ({ index, size }));
}

const VERTEX = /* glsl */ `
  in vec4 aPicture;  // the picture's width and height in its layer (0..1), the layer, the fade
  in vec4 aLook;     // the quad in CSS px (w, h), its light, 1 for the highlighted one
  out vec2 vUv;
  out vec2 vPx;
  flat out vec4 vPicture;
  flat out vec4 vLook;
  void main() {
    // The instance matrix holds the place and the size in world units; the quad always faces the camera's plane, so
    // it is an exact rectangle on screen (PhotoQuads.pick relies on that).
    vec4 mv = modelViewMatrix * instanceMatrix * vec4(0.0, 0.0, 0.0, 1.0);
    mv.xy += position.xy * vec2(instanceMatrix[0][0], instanceMatrix[1][1]);
    gl_Position = projectionMatrix * mv;
    vec2 at = vec2(uv.x, 1.0 - uv.y);  // a layer's first row is the top of the picture
    vUv = at * aPicture.xy;
    vPx = at * aLook.xy;
    vPicture = aPicture;
    vLook = aLook;
  }
`;

const FRAGMENT = /* glsl */ `
  uniform sampler2DArray uPhotos;
  in vec2 vUv;
  in vec2 vPx;
  flat in vec4 vPicture;
  flat in vec4 vLook;
  out vec4 outColor;
  void main() {
    // Linear light: the texture is sRGB. linearToOutputTexel encodes for the canvas, and leaves it linear inside the
    // bloom chain, whose OutputPass encodes at the end.
    vec3 c = texture(uPhotos, vec3(vUv, vPicture.z)).rgb * vLook.z;
    // A dark line keeps photos that touch apart; the highlighted one has a white frame inside it.
    vec2 d = min(vPx, vLook.xy - vPx);
    float edge = min(d.x, d.y);
    if (vLook.w > 0.5) c = edge < 2.0 ? vec3(1.0) : edge < 3.0 ? vec3(0.0) : c;
    else if (edge < 1.0) c = vec3(0.0);
    outColor = linearToOutputTexel(vec4(c, vPicture.w));
  }
`;

/** The scene's emphasised points when their photos are drawn larger and in front (setEmphasis `photos`). */
function hitsOf(s) {
  return s.emphasis && s.emphasisLook && s.emphasisLook.photos ? s.emphasis : null;
}

export class PhotoQuads {
  /** @param {number} layers  how many layers a texture array may have here (MAX_ARRAY_TEXTURE_LAYERS) */
  constructor(layers = MAX_QUADS) {
    this.cap = Math.min(MAX_QUADS, layers);
    this.pool = new LayerPool(this.cap);
    this.cells = null; // photoCells.js, while a snapshot is set
    this.arrived = new Map(); // index → decoded cell, waiting for its upload
    this.sizes = new Map(); // index → { w, h } of the picture in its layer
    this.wanted = new Map(); // index → size in CSS px: selectQuads() for the view in `seen`
    this.show = 1; // "Show photos" multiplier (> 1 = sooner)
    this.sizeScale = 1; // "Photo size" multiplier
    this.seen = null;
    this.quads = new Map(); // index → { size, fade }: what is drawn
    this.covered = new Uint8Array(0);
    this.rects = []; // what the last frame drew, back to front: { index, x, y, w, h, on }
    this.active = false; // a fade or an upload is under way: step() wants another frame
    this.warmed = false; // whether warmup() has allocated the texture array and compiled the shader

    // No pixels on this side: the array is allocated empty and filled a layer at a time (upload). One entry per
    // level in `mipmaps` is how three.js learns how many levels to allocate.
    this.texture = new THREE.DataArrayTexture(null, CELL_SIZE, CELL_SIZE, this.cap);
    this.texture.colorSpace = THREE.SRGBColorSpace;
    this.texture.magFilter = THREE.LinearFilter;
    this.texture.minFilter = THREE.LinearMipmapLinearFilter;
    this.texture.mipmaps = Array.from({ length: LEVELS }, () => ({}));
    this.texture.source.dataReady = false;
    this.texture.needsUpdate = true;
    this.sources = Array.from({ length: LEVELS }, (_, l) => new THREE.DataTexture(null, CELL_SIZE >> l, CELL_SIZE >> l));
    this.at = new THREE.Vector3();

    this.material = new THREE.ShaderMaterial({
      glslVersion: THREE.GLSL3,
      vertexShader: VERTEX,
      fragmentShader: FRAGMENT,
      uniforms: { uPhotos: { value: this.texture } },
      transparent: true,
      // Painted back to front (step), so no depth buffer: it would also cut holes while photos fade.
      depthTest: false,
      depthWrite: false,
    });
    this.geometry = new THREE.PlaneGeometry(1, 1);
    const attribute = () => new THREE.InstancedBufferAttribute(new Float32Array(this.cap * 4), 4).setUsage(THREE.DynamicDrawUsage);
    this.geometry.setAttribute('aPicture', attribute());
    this.geometry.setAttribute('aLook', attribute());
    this.mesh = new THREE.InstancedMesh(this.geometry, this.material, this.cap);
    this.mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.mesh.frustumCulled = false;
    this.mesh.count = 0;
    this.scene = new THREE.Scene();
    this.scene.add(this.mesh);
  }

  /** How many photos the last frame drew. */
  get count() {
    return this.rects.length;
  }

  /**
   * The snapshot whose photos to show, or null for none.
   * @param {string | null} version
   * @param {object} [deps]  photoCells.js' fetch and decoder (tests)
   */
  load(version, deps = {}) {
    this.cells?.close();
    this.cells = null;
    this.forget();
    if (version === null) return;
    this.cells = createPhotoCells({
      version,
      has: (i) => this.pool.has(i) || this.arrived.has(i),
      onCell: (i, cell) => {
        if (!this.wanted.has(i) || this.pool.has(i)) return;
        this.arrived.set(i, cell);
        if (this.arrived.size > this.cap) {
          const oldest = this.arrived.keys().next().value;
          if (oldest !== undefined) this.arrived.delete(oldest);
        }
        this.active = true;
      },
      ...deps,
    });
  }

  /** New points: nothing of the old ones holds. */
  reset(n) {
    this.covered = new Uint8Array(n);
    this.forget();
  }

  /** Drops every picture (another snapshot, a lost WebGL context); the stars come back until they are here again. */
  forget() {
    this.pool.clear();
    this.arrived.clear();
    this.sizes.clear();
    this.quads.clear();
    this.wanted.clear();
    this.covered.fill(0);
    this.rects = [];
    this.mesh.count = 0;
    this.seen = null;
    this.active = true;
  }

  /**
   * One frame: what to show in this view, the uploads, the fades and the instances.
   * @param {import('./scene.js').CloudScene} s
   * @param {number} dt  seconds
   * @param {{ look: number, upload: number, place: number } | null} [timings]  optional phase-timing sink (diagnostics)
   */
  step(s, dt, timings = null) {
    this.active = false;
    if (!this.cells || !s.n) return;
    if (!timings) {
      this.look(s);
      this.upload(s.renderer);
      this.fade(s, s.reducedMotion ? 1 : 1 - Math.exp(-FADE_PER_S * dt));
      this.place(s);
      return;
    }
    let t = performance.now();
    this.look(s);
    timings.look = performance.now() - t;
    t = performance.now();
    this.upload(s.renderer);
    timings.upload = performance.now() - t;
    this.fade(s, s.reducedMotion ? 1 : 1 - Math.exp(-FADE_PER_S * dt));
    t = performance.now();
    this.place(s);
    timings.place = performance.now() - t;
  }

  /**
   * Eagerly allocate the ~89 MB DataArrayTexture and compile the GLSL 3 quad shader pipeline before the first zoom.
   * Safe no-op on headless/test renderers without WebGL texture copy support.
   * @param {object} renderer
   * @param {THREE.Camera} [camera]
   */
  warmup(renderer, camera) {
    if (!renderer || typeof renderer.copyTextureToTexture !== 'function') return;
    if (this.warmed) return;
    this.warmed = true;
    const dummy = new THREE.DataTexture(new Uint8Array(4), 1, 1);
    this.at.set(0, 0, 0);
    if (typeof renderer.initTexture === 'function') renderer.initTexture(this.texture);
    renderer.copyTextureToTexture(dummy, this.texture, null, this.at, 0, 0);
    dummy.dispose();
    if (!camera || typeof renderer.compile !== 'function') return;
    const prevCount = this.mesh.count;
    // Use one invisible zero-scale instance only when nothing is drawn yet, so ANGLE/D3D11 finalizes the PSO.
    if (prevCount === 0) {
      const matrix = this.mesh.instanceMatrix;
      const { aPicture, aLook } = this.geometry.attributes;
      matrix.array.set([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1], 0);
      aPicture.array.set([0, 0, 0, 0], 0);
      aLook.array.set([0, 0, 0, 0], 0);
      matrix.needsUpdate = true;
      aPicture.needsUpdate = true;
      aLook.needsUpdate = true;
      this.mesh.count = 1;
    }
    try {
      renderer.compile(this.scene, camera);
      if (typeof renderer.render === 'function') {
        const prevAutoClear = renderer.autoClear;
        renderer.autoClear = false;
        try {
          renderer.render(this.scene, camera);
        } finally {
          renderer.autoClear = prevAutoClear;
        }
      }
    } finally {
      this.mesh.count = prevCount;
    }
  }

  /** Update "Show photos" (`show`) and "Photo size" (`sizeScale`); forces a re-selection on the next frame. */
  setTuning(show, sizeScale) {
    const nextShow = Number.isFinite(show) ? Math.max(0.25, Math.min(4, show)) : 1;
    const nextSize = Number.isFinite(sizeScale) ? Math.max(0.5, Math.min(2, sizeScale)) : 1;
    if (nextShow === this.show && nextSize === this.sizeScale) return;
    this.show = nextShow;
    this.sizeScale = nextSize;
    this.seen = null;
    this.active = true;
  }

  /** selectQuads() for the scene's view, when something it depends on changed. */
  look(s) {
    const { camera } = s;
    const hits = hitsOf(s);
    camera.updateMatrixWorld();
    const matrix = (this.matrix ??= new THREE.Matrix4()).multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse);
    const { seen } = this;
    const same =
      seen && seen.mask === s.mask && seen.to === s.to && seen.moving === Boolean(s.transition) &&
      seen.width === s.width && seen.height === s.height && seen.show === this.show &&
      seen.sizeScale === this.sizeScale && seen.mapMode === Boolean(s.mapMode) &&
      seen.mapVer === (s.mapClustersVersion ?? 0) && seen.hits === hits && seen.focused === s.focused &&
      seen.matrix.equals(matrix);
    if (same) return;
    this.seen = {
      matrix: matrix.clone(), mask: s.mask, to: s.to, moving: Boolean(s.transition),
      width: s.width, height: s.height, show: this.show, sizeScale: this.sizeScale,
      mapMode: Boolean(s.mapMode), mapVer: s.mapClustersVersion ?? 0, hits, focused: s.focused,
    };
    this.wanted.clear();
    // While the points fly to another form they are stars.
    if (!s.transition && s.to.length === s.n * 3) {
      if (s.mapMode && s.mapClusters) {
        // On *Map*, draw one representative photo per cluster (largest first), then any opened-spot or ring photos.
        // "Show photos" (`this.show`) hides cluster photos at its lowest value (<= MAP_CLUSTER_HIDE_SHOW) and
        // progressively reveals the largest/hit clusters up to 1.0 ("Normal").
        const list = [];
        const picked = new Uint8Array(s.n);
        const sizeMul = Math.max(0.75, Math.min(1.5, this.sizeScale));
        const allClusters = s.mapClusters.clusters;
        const clusterLimit =
          this.show <= MAP_CLUSTER_HIDE_SHOW
            ? 0
            : this.show >= 1
              ? this.cap
              : Math.min(
                  this.cap,
                  Math.round((allClusters.length * (this.show - MAP_CLUSTER_HIDE_SHOW)) / (1 - MAP_CLUSTER_HIDE_SHOW)),
                );
        for (let k = 0; k < allClusters.length; k += 1) {
          const c = allClusters[k];
          // Always mark cluster representatives so selectQuads does not re-add hidden ones as standalone photos.
          picked[c.index] = 1;
          if (list.length >= clusterLimit) continue;
          // A cluster that holds a hit has a hit as its photo (mapClusters.js): drawn larger like every hit.
          const hitMul = hits && hits[c.index] ? HIT_PHOTO_SCALE : 1;
          const px = (c.count >= 2 ? MAP_CLUSTER_PHOTO_PX : MAP_SINGLE_PHOTO_PX) * sizeMul * hitMul;
          list.push({ index: c.index, size: Math.min(QUAD_ABS_MAX_PX, px) });
        }
        if (list.length < this.cap) {
          const freeMask = s.mask.slice();
          const mem = s.mapClusters.memberSet;
          for (let i = 0; i < s.n; i += 1) if (mem[i] || picked[i]) freeMask[i] = 0;
          const view = {
            pos: s.to, mask: freeMask, covered: this.covered, matrix: matrix.elements, eye: camera.position,
            proj: s.projection(), width: s.width, height: s.height,
          };
          const tuning = { show: this.show, sizeScale: this.sizeScale, hits };
          for (const q of selectQuads(view, this.cap - list.length, tuning)) list.push(q);
        }
        for (const { index, size } of list) this.wanted.set(index, size);
      } else {
        const view = {
          pos: s.to, mask: s.mask, covered: this.covered, matrix: matrix.elements, eye: camera.position,
          proj: s.projection(), width: s.width, height: s.height,
        };
        const tuning = { show: this.show, sizeScale: this.sizeScale, hits };
        for (const { index, size } of selectQuads(view, this.cap, tuning)) this.wanted.set(index, size);
      }
      // The hit stepped to is the largest of all, also when it sits in a crowd and a lone hit is larger.
      const f = s.focused;
      if (hits && f !== null && f !== undefined && hits[f] && this.wanted.has(f)) {
        let largest = 0;
        for (const [i, size] of this.wanted) if (hits[i]) largest = Math.max(largest, size);
        this.wanted.set(f, Math.min(HIT_MAX_PX, largest * HIT_FOCUS_GAIN));
      }
    }
    // Drop decoded cells that fell out of view before upload, and cap the pending queue.
    for (const index of this.arrived.keys()) {
      if (!this.wanted.has(index)) this.arrived.delete(index);
    }
    while (this.arrived.size > this.cap) {
      const oldest = this.arrived.keys().next().value;
      if (oldest === undefined) break;
      this.arrived.delete(oldest);
    }
    // The furthest first, so the nearest photo is the last one the pool gives away.
    for (const index of [...this.wanted.keys()].reverse()) this.pool.touch(index);
    this.cells.want([...this.wanted.keys()]);
  }

  /**
   * Moves decoded cells into the texture array, capped by UPLOADS_PER_FRAME and UPLOAD_BUDGET_MS (always uploads at
   * least 1 cell when any arrived cell is wanted).
   * @param {object} renderer
   * @param {() => number} [now]  clock function for tests
   */
  upload(renderer, now = () => performance.now()) {
    const start = now();
    let uploaded = 0;
    let left = UPLOADS_PER_FRAME;
    for (const [index, cell] of this.arrived) {
      if (left === 0) break;
      if (uploaded >= 1 && now() - start >= UPLOAD_BUDGET_MS) break;
      left -= 1;
      this.arrived.delete(index);
      const spot = this.pool.take(index, (i) => this.wanted.has(i));
      if (!spot) continue; // not wanted any more, and every layer is in use
      if (spot.evicted !== null) {
        this.quads.delete(spot.evicted);
        this.sizes.delete(spot.evicted);
        this.covered[spot.evicted] = 0;
      }
      this.sizes.set(index, { w: cell.w, h: cell.h });
      this.at.set(0, 0, spot.layer);
      this.sources.forEach((source, level) => {
        source.image.data = levelOf(cell.data, level);
        renderer.copyTextureToTexture(source, this.texture, null, this.at, 0, level);
        source.image.data = null;
      });
      uploaded += 1;
    }
    if (this.arrived.size) this.active = true;
  }

  /** The photos that come, stay and go; `k` is how far a fade gets this frame. */
  fade(s, k) {
    for (const index of this.wanted.keys()) {
      if (this.pool.has(index) && !this.quads.has(index)) this.quads.set(index, { size: 0, fade: 0 });
    }
    for (const [index, quad] of this.quads) {
      const size = this.wanted.get(index);
      const on = size !== undefined;
      if (on) {
        // On a flat form a size only changes with the zoom. In 3D a neighbour can come past: then it eases.
        const jump = s.dims === 2 || quad.size === 0 || Math.abs(size - quad.size) < 0.5;
        quad.size = jump ? size : quad.size + (size - quad.size) * k;
        if (!jump) this.active = true;
      }
      const to = on ? 1 : 0;
      if (quad.fade !== to) {
        quad.fade += (to - quad.fade) * k;
        if (Math.abs(to - quad.fade) < 0.01) quad.fade = to;
        this.active = true;
      }
      this.covered[index] = to;
      if (quad.fade === 0) this.quads.delete(index);
    }
  }

  /** Where each photo is drawn now, in painting order, and the instances for it. */
  place(s) {
    const m = this.seen.matrix.elements;
    const proj = s.projection();
    const at = [0, 0, 0];
    const rects = [];
    const hits = hitsOf(s);
    for (const [index, { size, fade }] of this.quads) {
      s.drawnAt(index, at);
      const depth = m[3] * at[0] + m[7] * at[1] + m[11] * at[2] + m[15];
      if (!(depth > s.camera.near)) continue;
      const cell = this.sizes.get(index);
      rects.push({
        index,
        x: (((m[0] * at[0] + m[4] * at[1] + m[8] * at[2] + m[12]) / depth) * 0.5 + 0.5) * s.width,
        y: ((-(m[1] * at[0] + m[5] * at[1] + m[9] * at[2] + m[13]) / depth) * 0.5 + 0.5) * s.height,
        w: (size * cell.w) / CELL_SIZE,
        h: (size * cell.h) / CELL_SIZE,
        on: this.covered[index] === 1,
        place: [...at],
        perPx: depth / proj,
        depth,
        size,
        fade,
        cell,
        // Hits are painted after every other photo, the one stepped to last of all.
        tier: !hits ? 0 : index === s.focused ? 2 : hits[index] ? 1 : 0,
      });
    }
    // On *Map* paint larger clusters on top so crowded spots stay visible; on other flat forms smaller lies on top; in
    // 3D nearer.
    if (s.mapMode && s.mapClusters?.byRep) {
      const byRep = s.mapClusters.byRep;
      rects.sort(
        (a, b) =>
          a.tier - b.tier ||
          (byRep.get(a.index)?.count ?? 1) - (byRep.get(b.index)?.count ?? 1) ||
          b.size - a.size ||
          a.index - b.index,
      );
    } else if (s.dims === 2) {
      rects.sort((a, b) => a.tier - b.tier || b.size - a.size || a.index - b.index);
    } else {
      rects.sort((a, b) => a.tier - b.tier || b.depth - a.depth || a.index - b.index);
    }
    // The rest's light: with hits drawn larger it dims as far as the stars do (the search setting).
    const rest = hits ? photoLight(s.emphasisLook.dim) : DIM_LIGHT;
    const matrix = this.mesh.instanceMatrix;
    const { aPicture, aLook } = this.geometry.attributes;
    rects.forEach((r, k) => {
      matrix.array.set([r.w * r.perPx, 0, 0, 0, 0, r.h * r.perPx, 0, 0, 0, 0, 1, 0, ...r.place, 1], k * 16);
      aPicture.array.set([r.cell.w / CELL_SIZE, r.cell.h / CELL_SIZE, this.pool.get(r.index), r.fade], k * 4);
      const light = s.emphasis === null || s.emphasis[r.index] ? 1 : rest;
      aLook.array.set([r.w, r.h, light, r.index === s.highlighted ? 1 : 0], k * 4);
    });
    for (const a of [matrix, aPicture, aLook]) a.needsUpdate = true;
    this.mesh.count = rects.length;
    this.rects = rects;
  }

  /**
   * The front-most photo under (x, y) CSS px, or null. A photo that is fading out is not there any more. With `only`
   * (a search that shows only its hits) the photos of other points are passed over.
   * @param {number} x
   * @param {number} y
   * @param {Uint8Array | null} [only]
   */
  pick(x, y, only = null) {
    for (let k = this.rects.length - 1; k >= 0; k -= 1) {
      const r = this.rects[k];
      if (only && !only[r.index]) continue;
      if (r.on && Math.abs(x - r.x) <= r.w / 2 && Math.abs(y - r.y) <= r.h / 2) return r.index;
    }
    return null;
  }

  /** A restored WebGL context has an empty texture array. */
  contextRestored() {
    this.warmed = false;
    this.forget();
    this.material.needsUpdate = true;
    for (const a of [this.mesh.instanceMatrix, ...Object.values(this.geometry.attributes)]) a.needsUpdate = true;
  }

  dispose() {
    this.load(null);
    this.mesh.dispose();
    this.geometry.dispose();
    this.material.dispose();
    this.texture.dispose();
  }
}

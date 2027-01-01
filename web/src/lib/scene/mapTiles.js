// The street-level map of *Map* (ADR 0008): OpenStreetMap vector tiles of the region in the
// server's map file, drawn by three.js under the stars and the photos once the view is zoomed in past TILE_MIN_ZOOM.
// Elsewhere, and at overview zoom, nothing is fetched or drawn and only the Natural Earth lines show.
//
// - The server says whether it has the map (`features.map`, api.md §7.2) and which file (`GET /api/map`); every tile
//   comes from `/api/map/{version}/{z}/{x}/{y}.mvt` on the app's own origin (docs/specs/map-tiles.md). Nothing else.
// - Only the tiles of the visible area at one zoom are fetched, nearest the middle first, at most MAX_IN_FLIGHT at a
//   time; a Worker decodes, reprojects and triangulates them (mapTile.worker.js, mapTileGeometry.js).
// - While a tile loads, its nearest loaded parent (or its loaded children) stands in, so zooming never shows a hole.
// - Two draws per tile: the fills (land, land use, water, buildings) and the lines (roads, rail, rivers), both opaque
//   and clipped to the tile's own box in the Worker, so the buffer a tile repeats from its neighbours never draws
//   twice. A few place names as sprites, kept apart on screen. The attribution OpenStreetMap's licence asks for sits in
//   a corner and links to OpenStreetMap's copyright page.
import * as THREE from 'three';
import { t as text } from '../i18n.js';
import { MAP_COPYRIGHT_URL } from '../links.js';
import { MAP_HALF_HEIGHT, lonOfX, latOfY } from '../layouts/map.js';
import { tileXOfLon, tileYOfLat } from './mapTileGeometry.js';

/** Below this tile zoom the map stays off: the Natural Earth lines are enough for a country. */
export const TILE_MIN_ZOOM = 9;
/** Size a tile is drawn at, in CSS px, when its zoom is chosen: Protomaps' tiles are made for 512. */
export const TILE_PX = 512;
/** The most tiles one view asks for; more means the zoom is one too deep for the screen. */
export const MAX_VIEW_TILES = 48;
/** Tiles kept decoded on the GPU (the visible ones never count against it). */
export const CACHE_TILES = 160;
export const MAX_IN_FLIGHT = 6;
/** A tile that failed is asked again after this many ms. */
export const RETRY_MS = 30000;
/** At most this many place names at once. */
export const MAX_LABELS = 40;

const METRES_PER_DEGREE = 111320;
const DEG_PER_WORLD = 90 / MAP_HALF_HEIGHT;

/**
 * The visible area of a straight-down camera, in degrees, and the scale of a CSS pixel. `cx`, `cy` are the world
 * point in the middle of the canvas.
 * @returns {{ minLon: number, maxLon: number, minLat: number, maxLat: number, width: number, height: number,
 *   worldPerPx: number, pxPerMetre: number, cx: number, cy: number }}
 */
export function viewOf(camera, target, width, height) {
  const dist = Math.max(1e-6, camera.position.distanceTo(target));
  const halfH = dist * Math.tan(THREE.MathUtils.degToRad((camera.fov || 45) / 2));
  const h = Math.max(1, height);
  const w = Math.max(1, width);
  const halfW = (halfH * w) / h;
  const worldPerPx = (2 * halfH) / h;
  // The scene shifts the projection so the cloud sits in the middle of the area its panels leave free
  // (Scene.applyViewOffset): the canvas then shows the target off centre, and a view taken around the target would
  // miss a row of tiles along one edge.
  let cx = target.x;
  let cy = target.y;
  const off = camera.view;
  if (off?.enabled && off.fullWidth > 0 && off.fullHeight > 0) {
    cx += (off.offsetX + off.width / 2 - off.fullWidth / 2) * (w / off.fullWidth) * worldPerPx;
    cy -= (off.offsetY + off.height / 2 - off.fullHeight / 2) * (h / off.fullHeight) * worldPerPx;
  }
  return {
    minLon: lonOfX(cx - halfW),
    maxLon: lonOfX(cx + halfW),
    minLat: latOfY(cy - halfH),
    maxLat: latOfY(cy + halfH),
    width: w,
    height: h,
    worldPerPx,
    pxPerMetre: 1 / (worldPerPx * DEG_PER_WORLD * METRES_PER_DEGREE),
    cx,
    cy,
  };
}

/** The fractional tile zoom that draws a tile at about TILE_PX CSS px across. */
export function viewZoom(view) {
  const span = Math.max(1e-9, view.maxLon - view.minLon);
  return Math.log2(((360 / span) * view.width) / TILE_PX);
}

/**
 * The tiles a view needs, nearest its middle first, or null when the map has nothing to show there: zoomed out past
 * TILE_MIN_ZOOM - 0.5, or the view does not touch the file's bounds.
 * @param {ReturnType<typeof viewOf>} view
 * @param {{ bounds: number[], minzoom: number, maxzoom: number }} info  `GET /api/map`
 * @returns {{ z: number, fade: number, tiles: Array<{z: number, x: number, y: number, key: string}> } | null}
 */
export function wantedTiles(view, info) {
  const zf = viewZoom(view);
  if (!(zf >= TILE_MIN_ZOOM - 0.5)) return null;
  const [west, south, east, north] = info.bounds;
  const minLon = Math.max(view.minLon, west);
  const maxLon = Math.min(view.maxLon, east);
  const minLat = Math.max(view.minLat, south);
  const maxLat = Math.min(view.maxLat, north);
  if (minLon >= maxLon || minLat >= maxLat) return null;
  const low = Math.max(TILE_MIN_ZOOM, info.minzoom);
  if (info.maxzoom < low) return null;
  let z = Math.max(low, Math.min(info.maxzoom, Math.floor(zf)));
  for (;;) {
    const n = 2 ** z;
    const x0 = Math.max(0, Math.floor(tileXOfLon(minLon, z)));
    const x1 = Math.min(n - 1, Math.floor(tileXOfLon(maxLon, z) - 1e-9));
    const y0 = Math.max(0, Math.floor(tileYOfLat(maxLat, z)));
    const y1 = Math.min(n - 1, Math.floor(tileYOfLat(minLat, z) - 1e-9));
    const count = (x1 - x0 + 1) * (y1 - y0 + 1);
    if (count > MAX_VIEW_TILES && z > low) {
      z -= 1;
      continue;
    }
    const mx = tileXOfLon(lonOfX(view.cx), z);
    const my = tileYOfLat(latOfY(view.cy), z);
    const tiles = [];
    for (let x = x0; x <= x1; x += 1) {
      for (let y = y0; y <= y1; y += 1) tiles.push({ z, x, y, key: `${z}/${x}/${y}`, d: (x + 0.5 - mx) ** 2 + (y + 0.5 - my) ** 2 });
    }
    tiles.sort((a, b) => a.d - b.d);
    const fade = Math.max(0, Math.min(1, (zf - (TILE_MIN_ZOOM - 0.5)) / 0.5));
    return { z, fade, tiles: tiles.slice(0, MAX_VIEW_TILES).map(({ z: tz, x, y, key }) => ({ z: tz, x, y, key })) };
  }
}

/** The tile's URL from the server's template; always a path on this origin. */
export function tileUrl(template, z, x, y) {
  const url = template.replace('{z}', String(z)).replace('{x}', String(x)).replace('{y}', String(y));
  // A template that is not a plain path of this origin is refused: the browser must never ask anyone else.
  if (!/^\/api\/map\/[0-9a-f]+\/\d+\/\d+\/\d+\.mvt$/.test(url)) throw new Error('map: unexpected tile URL');
  return url;
}

// ---- Shaders ---------------------------------------------------------------------------------------------------
// All the colour work is per vertex (a feature has one colour, so nothing is lost) and the fragment shader only writes
// it: under a software renderer every per-pixel operation of a full-screen map costs whole milliseconds.
// Like the scene's own shaders, the colour is sRGB as it is, or linear when Glow's OutputPass encodes (uLinearOut).

const COLOR = /* glsl */ `
attribute vec3 color;
uniform float uFade;
uniform float uLinearOut;
varying vec3 vColor;
vec3 mapColor() {
  vec3 c = color;
  if (uLinearOut > 0.5) c = mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c));
  // Fading in towards the black page, never transparent: two layers of one tile never show through each other.
  return c * uFade;
}`;

const FILL_VERT = /* glsl */ `
${COLOR}
void main() {
  vColor = mapColor();
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position.xy, 0.0, 1.0);
}`;

const LINE_VERT = /* glsl */ `
${COLOR}
attribute vec2 aOffset;
attribute vec2 aStyle;
uniform float uWorldPerPx;
uniform float uPxPerMetre;
void main() {
  // As wide as the road is in metres, but never thinner than its least width in px.
  float px = max(aStyle.x * uPxPerMetre, aStyle.y);
  vColor = mapColor();
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position.xy + aOffset * (0.5 * px * uWorldPerPx), 0.0, 1.0);
}`;

const FRAG = /* glsl */ `
varying vec3 vColor;
void main() {
  gl_FragColor = vec4(vColor, 1.0);
}`;

/**
 * The tile layer. `update()` once per frame from the scene; it returns true when the picture changed.
 * Options are for tests: `fetchJson`, `fetchBytes` (url → ArrayBuffer | null for an empty tile), `decode` (job →
 * Promise<geo | null>), `makeLabel` (text → THREE.Object3D with userData.w/h in CSS px), `now`.
 */
export class MapTiles {
  constructor({ onChange = null, container = null, linearOut = null, fetchJson, fetchBytes, decode, makeLabel, now } = {}) {
    this.onChange = onChange;
    this.container = container;
    this.fetchJson = fetchJson ?? defaultFetchJson;
    this.fetchBytes = fetchBytes ?? defaultFetchBytes;
    this.decode = decode ?? defaultDecoder();
    this.makeLabel = makeLabel ?? defaultLabel;
    this.now = now ?? (() => performance.now());

    this.enabled = false;
    this.info = null; // null: not asked; 'loading'; false: no map; else GET /api/map
    this.tiles = new Map(); // key → { z, x, y, state, obj, labels, used, retryAt }
    this.queue = [];
    this.inFlight = 0;
    this.shown = new Set();
    this.visible = false;
    this.disposed = false;
    this.labelsShown = [];
    /** 0–1: how much of the view the map covers now; mapLines dims Natural Earth's coast by it. */
    this.cover = 0;

    this.group = new THREE.Group();
    // Lowest of the scene: drawn before the stars and the Natural Earth lines (-2), and the opaque fills first.
    this.group.renderOrder = -10;
    this.group.visible = false;
    this.uniforms = {
      uFade: { value: 0 },
      uWorldPerPx: { value: 1 },
      uPxPerMetre: { value: 1 },
      // The scene's own uniform, so Glow switches the map with the stars.
      uLinearOut: linearOut ?? { value: 0 },
    };
    this.attribution = null;
  }

  /** The server's `features.map`; off removes every tile. */
  setEnabled(on) {
    const next = Boolean(on);
    if (next === this.enabled) return;
    this.enabled = next;
    if (!next) {
      this.clear();
      this.info = null;
    }
  }

  requestInfo() {
    if (this.info !== null || this.disposed) return;
    this.info = 'loading';
    this.fetchJson('/api/map')
      .then((info) => {
        if (this.disposed) return;
        const good =
          info &&
          typeof info.tiles === 'string' &&
          Array.isArray(info.bounds) &&
          info.bounds.length === 4 &&
          info.bounds.every(Number.isFinite) &&
          Number.isInteger(info.minzoom) &&
          Number.isInteger(info.maxzoom);
        this.info = good ? info : false;
        if (good) this.onChange?.();
      })
      .catch(() => {
        // The map is an extra: without it *Map* works with the Natural Earth lines. Try again on the next visit to Map.
        this.info = false;
      });
  }

  /**
   * Show the tiles a view needs. `active`: Map is on screen and settled.
   * @returns {boolean} whether the picture changed
   */
  update(active, camera, target, width, height, insets = null) {
    const usable = this.enabled && active;
    if (usable && this.info === null) this.requestInfo();
    const info = usable && this.info && this.info !== 'loading' ? this.info : null;
    const view = info ? viewOf(camera, target, width, height) : null;
    const want = info ? wantedTiles(view, info) : null;
    if (!want) {
      this.dropQueue(new Set());
      this.cover = 0;
      return this.setVisible(false, insets);
    }
    const wantedKeys = new Set(want.tiles.map((t) => t.key));
    this.dropQueue(wantedKeys);
    const t = this.now();
    for (const tile of want.tiles) {
      const have = this.tiles.get(tile.key);
      if (!have || (have.state === 'failed' && t >= have.retryAt)) this.enqueue(tile);
    }
    this.pump();

    // What is drawn: each wanted tile, or what stands in for it while it loads.
    const show = new Set();
    for (const tile of want.tiles) {
      const have = this.tiles.get(tile.key);
      if (have && (have.state === 'ready' || have.state === 'empty')) {
        show.add(tile.key);
        continue;
      }
      const parent = this.loadedAncestor(tile);
      if (parent) {
        show.add(parent);
        continue;
      }
      for (const child of childrenOf(tile)) if (this.tiles.get(child)?.state === 'ready') show.add(child);
    }
    let changed = this.setVisible(true, insets);
    if (!sameSet(show, this.shown)) {
      for (const key of this.shown) {
        const tile = this.tiles.get(key);
        if (tile?.obj && !show.has(key)) tile.obj.visible = false;
      }
      for (const key of show) {
        const tile = this.tiles.get(key);
        if (tile?.obj) tile.obj.visible = true;
        if (tile) tile.used = t;
      }
      this.shown = show;
      changed = true;
    }
    for (const key of show) this.tiles.get(key).used = t;

    this.cover = show.size ? want.fade : 0;
    const u = this.uniforms;
    if (u.uFade.value !== want.fade) changed = true;
    u.uFade.value = want.fade;
    u.uWorldPerPx.value = view.worldPerPx;
    u.uPxPerMetre.value = view.pxPerMetre;
    if (this.placeLabels(view, show, want.fade)) changed = true;
    this.evict();
    return changed;
  }

  setVisible(on, insets) {
    if (on) this.placeAttribution(insets);
    if (this.attribution) this.attribution.style.display = on ? '' : 'none';
    if (this.group.visible === on) return false;
    this.group.visible = on;
    return true;
  }

  loadedAncestor({ z, x, y }) {
    for (let k = 1; z - k >= TILE_MIN_ZOOM - 1 && k <= 6; k += 1) {
      const key = `${z - k}/${x >> k}/${y >> k}`;
      if (this.tiles.get(key)?.state === 'ready') return key;
    }
    return null;
  }

  enqueue(tile) {
    if (this.queue.some((q) => q.key === tile.key)) return;
    this.tiles.set(tile.key, { ...tile, state: 'queued', obj: null, labels: [], used: this.now(), retryAt: 0 });
    this.queue.push(tile);
  }

  /** Tiles still waiting that the view no longer wants are forgotten; the ones on their way finish. */
  dropQueue(keep) {
    if (!this.queue.length) return;
    const next = [];
    for (const q of this.queue) {
      if (keep.has(q.key)) next.push(q);
      else this.tiles.delete(q.key);
    }
    this.queue = next;
  }

  pump() {
    while (this.inFlight < MAX_IN_FLIGHT && this.queue.length) {
      const tile = this.queue.shift();
      const entry = this.tiles.get(tile.key);
      if (!entry) continue;
      entry.state = 'loading';
      this.inFlight += 1;
      this.load(tile, entry).finally(() => {
        this.inFlight -= 1;
        if (!this.disposed) this.pump();
      });
    }
  }

  async load(tile, entry) {
    try {
      const bytes = await this.fetchBytes(tileUrl(this.info.tiles, tile.z, tile.x, tile.y));
      if (this.disposed) return;
      if (!bytes || !bytes.byteLength) {
        entry.state = 'empty';
        this.onChange?.();
        return;
      }
      const geo = await this.decode({ z: tile.z, x: tile.x, y: tile.y, bytes });
      if (this.disposed || this.tiles.get(tile.key) !== entry) return;
      if (!geo) {
        entry.state = 'empty';
        return;
      }
      entry.obj = this.buildObject(geo, tile.z);
      entry.labelSpecs = geo.labels;
      entry.obj.visible = false;
      this.group.add(entry.obj);
      entry.state = 'ready';
      this.onChange?.();
    } catch {
      if (this.tiles.get(tile.key) === entry) {
        entry.state = 'failed';
        entry.retryAt = this.now() + RETRY_MS;
      }
    }
  }

  buildObject(geo, z) {
    // An Object3D and not a Group: a Group's renderOrder would replace the -10 of this.group for its children.
    const obj = new THREE.Object3D();
    obj.position.set(geo.origin[0], geo.origin[1], 0);
    obj.matrixAutoUpdate = false;
    obj.updateMatrix();
    // Positions have two components, which three's own computeBoundingSphere() reads as NaN; the renderer still wants
    // a sphere to sort by, so each geometry gets the tile's.
    const radius = Math.hypot(geo.clip[2] - geo.clip[0], geo.clip[3] - geo.clip[1]) / 2;
    const sphere = () => new THREE.Sphere(new THREE.Vector3((geo.clip[0] + geo.clip[2]) / 2, (geo.clip[1] + geo.clip[3]) / 2, 0), radius);
    const material = (vertexShader) =>
      new THREE.ShaderMaterial({
        vertexShader,
        fragmentShader: FRAG,
        uniforms: this.uniforms,
        // Both sides: tile y runs down and latitude up, so earcut's triangles (and half of each road quad) face away.
        // No clipping here: the Worker clipped every polygon and line to the tile's box.
        side: THREE.DoubleSide,
        depthTest: false,
        depthWrite: false,
      });
    if (geo.fill.indices.length) {
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(geo.fill.positions, 2));
      g.setAttribute('color', new THREE.BufferAttribute(geo.fill.colors, 3, true));
      g.setIndex(new THREE.BufferAttribute(geo.fill.indices, 1));
      g.boundingSphere = sphere();
      const mesh = new THREE.Mesh(g, material(FILL_VERT));
      // Deeper tiles over shallower ones (a parent stands in under its loaded children); fills under lines.
      mesh.renderOrder = z * 2;
      mesh.frustumCulled = false;
      obj.add(mesh);
    }
    if (geo.lines.indices.length) {
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(geo.lines.positions, 2));
      g.setAttribute('aOffset', new THREE.BufferAttribute(geo.lines.offsets, 2));
      g.setAttribute('aStyle', new THREE.BufferAttribute(geo.lines.styles, 2));
      g.setAttribute('color', new THREE.BufferAttribute(geo.lines.colors, 3, true));
      g.setIndex(new THREE.BufferAttribute(geo.lines.indices, 1));
      g.boundingSphere = sphere();
      const mesh = new THREE.Mesh(g, material(LINE_VERT));
      mesh.renderOrder = z * 2 + 1;
      mesh.frustumCulled = false;
      obj.add(mesh);
    }
    for (const m of obj.children) m.matrixWorldAutoUpdate = true;
    return obj;
  }

  /** Place names of the shown tiles, most important first, none over another. Returns true when the set changed. */
  placeLabels(view, show, fade) {
    const specs = [];
    for (const key of show) {
      const tile = this.tiles.get(key);
      if (!tile?.labelSpecs) continue;
      for (const spec of tile.labelSpecs) specs.push({ spec, tile });
    }
    specs.sort((a, b) => a.spec.rank - b.spec.rank);
    const placed = [];
    const seen = new Set();
    const next = [];
    if (fade >= 1) {
      for (const { spec, tile } of specs) {
        if (next.length >= MAX_LABELS) break;
        if (seen.has(spec.text)) continue;
        const sx = (spec.x - view.cx) / view.worldPerPx + view.width / 2;
        const sy = view.height / 2 - (spec.y - view.cy) / view.worldPerPx;
        if (sx < 0 || sy < 0 || sx > view.width || sy > view.height) continue;
        const label = this.labelFor(tile, spec);
        const w = label.userData.w;
        const h = label.userData.h;
        const box = [sx - w / 2 - 4, sy - h / 2 - 2, sx + w / 2 + 4, sy + h / 2 + 2];
        if (placed.some((b) => b[0] < box[2] && box[0] < b[2] && b[1] < box[3] && box[1] < b[3])) continue;
        placed.push(box);
        seen.add(spec.text);
        next.push(label);
      }
    }
    // A sprite's size is in world units: scaled for this view, it keeps its size in px.
    for (const label of next) label.scale.set(label.userData.w * view.worldPerPx, label.userData.h * view.worldPerPx, 1);
    const changed = next.length !== this.labelsShown.length || next.some((l, i) => l !== this.labelsShown[i]);
    for (const l of this.labelsShown) if (!next.includes(l)) l.visible = false;
    for (const l of next) l.visible = true;
    this.labelsShown = next;
    return changed;
  }

  labelFor(tile, spec) {
    tile.labelObjs ??= new Map();
    let label = tile.labelObjs.get(spec);
    if (!label) {
      label = this.makeLabel(spec.text);
      label.position.set(spec.x, spec.y, 0);
      label.renderOrder = 100;
      label.visible = false;
      this.group.add(label);
      tile.labelObjs.set(spec, label);
    }
    return label;
  }

  placeAttribution(insets) {
    if (!this.container || typeof document === 'undefined') return;
    if (!this.attribution) {
      // The licence asks that people can find its terms from the credit, so it is a link (osmfoundation.org,
      // Attribution Guidelines). It opens beside the app, which keeps its place on the map.
      const el = document.createElement('a');
      el.className = 'map-attribution';
      el.href = MAP_COPYRIGHT_URL;
      el.target = '_blank';
      el.rel = 'noreferrer noopener';
      Object.assign(el.style, {
        position: 'absolute',
        bottom: '4px',
        padding: '1px 6px',
        font: 'var(--fs-xs) / var(--lh-tight) var(--font-sans)',
        color: 'var(--c-text-muted)',
        background: 'var(--c-label-bg)',
        borderRadius: 'var(--r-2)',
        pointerEvents: 'auto',
        userSelect: 'none',
        zIndex: '1',
      });
      this.container.appendChild(el);
      this.attribution = el;
    }
    // On every frame with the map, so it follows the language.
    const credit = text('map.credit');
    if (this.attribution.textContent !== credit) {
      this.attribution.textContent = credit;
      this.attribution.setAttribute('aria-label', text('map.creditLabel'));
    }
    const right = Math.max(0, insets?.right ?? 0) + 8;
    const bottom = Math.max(0, insets?.bottom ?? 0) + 4;
    const style = this.attribution.style;
    if (style.right !== `${right}px`) style.right = `${right}px`;
    if (style.bottom !== `${bottom}px`) style.bottom = `${bottom}px`;
  }

  /** Drop the least recently shown tiles past CACHE_TILES; never one that is shown or on its way. */
  evict() {
    const ready = [];
    for (const [key, tile] of this.tiles) {
      if (this.shown.has(key)) continue;
      if (tile.state === 'ready' || tile.state === 'empty' || tile.state === 'failed') ready.push([key, tile]);
    }
    const extra = this.tiles.size - CACHE_TILES;
    if (extra <= 0) return;
    ready.sort((a, b) => a[1].used - b[1].used);
    for (const [key, tile] of ready.slice(0, extra)) {
      this.disposeTile(tile);
      this.tiles.delete(key);
    }
  }

  disposeTile(tile) {
    if (tile.obj) {
      for (const m of tile.obj.children) {
        m.geometry.dispose();
        m.material.dispose();
      }
      this.group.remove(tile.obj);
      tile.obj = null;
    }
    for (const label of tile.labelObjs?.values() ?? []) {
      label.material.map?.dispose();
      label.material.dispose();
      this.group.remove(label);
      const i = this.labelsShown.indexOf(label);
      if (i >= 0) this.labelsShown.splice(i, 1);
    }
    tile.labelObjs = null;
  }

  clear() {
    for (const tile of this.tiles.values()) this.disposeTile(tile);
    this.tiles.clear();
    this.queue = [];
    this.shown = new Set();
    this.labelsShown = [];
    this.group.visible = false;
    if (this.attribution) this.attribution.style.display = 'none';
  }

  contextRestored() {
    for (const tile of this.tiles.values()) {
      for (const m of tile.obj?.children ?? []) {
        for (const a of Object.values(m.geometry.attributes)) a.needsUpdate = true;
        if (m.geometry.index) m.geometry.index.needsUpdate = true;
        m.material.needsUpdate = true;
      }
      for (const label of tile.labelObjs?.values() ?? []) if (label.material.map) label.material.map.needsUpdate = true;
    }
  }

  dispose() {
    this.disposed = true;
    this.clear();
    this.decode.close?.();
    this.attribution?.remove();
    this.attribution = null;
  }
}

function childrenOf({ z, x, y }) {
  const out = [];
  for (const dx of [0, 1]) for (const dy of [0, 1]) out.push(`${z + 1}/${x * 2 + dx}/${y * 2 + dy}`);
  return out;
}

function sameSet(a, b) {
  if (a.size !== b.size) return false;
  for (const v of a) if (!b.has(v)) return false;
  return true;
}

async function defaultFetchJson(url) {
  const res = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
  if (!res.ok) throw new Error(`map: ${res.status}`);
  return res.json();
}

async function defaultFetchBytes(url) {
  const res = await fetch(url, { credentials: 'same-origin' });
  if (res.status === 204 || res.status === 404) return null;
  if (!res.ok) throw new Error(`map: ${res.status}`);
  return res.arrayBuffer();
}

/** Two Workers take turns: a tile of a dense town takes some 20–60 ms to triangulate. */
function defaultDecoder(count = 2) {
  let workers = null;
  let next = 0;
  let id = 0;
  const pending = new Map();
  const start = () => {
    workers = [];
    for (let k = 0; k < count; k += 1) {
      const w = new Worker(new URL('./mapTile.worker.js', import.meta.url), { type: 'module', name: 'map-tiles' });
      w.onmessage = ({ data }) => {
        const done = pending.get(data.id);
        pending.delete(data.id);
        done?.(data.geo);
      };
      workers.push(w);
    }
  };
  const decode = ({ z, x, y, bytes }) =>
    new Promise((resolve) => {
      if (!workers) start();
      id += 1;
      pending.set(id, resolve);
      workers[next].postMessage({ id, z, x, y, bytes }, [bytes]);
      next = (next + 1) % workers.length;
    });
  decode.close = () => {
    for (const w of workers ?? []) w.terminate();
    workers = null;
    for (const done of pending.values()) done(null);
    pending.clear();
  };
  return decode;
}

/** A place name as a sprite that keeps its size on screen; drawn once into a canvas at the screen's pixel ratio. */
function defaultLabel(text) {
  const dpr = Math.min(3, Math.max(1, globalThis.devicePixelRatio || 1));
  const fontPx = 13;
  const font = `600 ${fontPx}px system-ui, -apple-system, 'Segoe UI', Roboto, Arial, sans-serif`;
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  ctx.font = font;
  const w = Math.ceil(ctx.measureText(text).width) + 8;
  const h = fontPx + 8;
  canvas.width = Math.ceil(w * dpr);
  canvas.height = Math.ceil(h * dpr);
  ctx.scale(dpr, dpr);
  ctx.font = font;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  // A dark halo keeps the name readable over roads; muted, so a name never outshines a photo.
  ctx.lineJoin = 'round';
  ctx.lineWidth = 3;
  ctx.strokeStyle = 'rgba(0, 0, 0, 0.85)';
  ctx.strokeText(text, w / 2, h / 2);
  ctx.fillStyle = 'rgba(170, 166, 196, 0.92)';
  ctx.fillText(text, w / 2, h / 2);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.minFilter = THREE.LinearFilter;
  texture.generateMipmaps = false;
  const material = new THREE.SpriteMaterial({ map: texture, depthTest: false, depthWrite: false, transparent: true });
  const sprite = new THREE.Sprite(material);
  sprite.userData.w = w;
  sprite.userData.h = h;
  return sprite;
}

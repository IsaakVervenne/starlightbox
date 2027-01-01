import { readFileSync, readlinkSync } from 'node:fs';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { foldPalette } from '../lib/cloudState.js';
import { foldFor, setDictionaries, summarizeFold } from '../lib/contracts.js';
import { computeLayout } from '../lib/layouts/index.js';
import { buildPoints, columnsOf } from '../lib/points.js';
import { feed, headlessScene } from '../lib/scene/headless.js';
import { readSections } from '../lib/snapshot.js';
import { COLOUR_SHARE, DEFAULT_NAMES, LabelLayer, MAX_LABEL_W, NAME_LEVELS, airsFor, countsByKey, placeLabels } from './labelLayer.js';

// The label layer on the real scene (headless: no canvas) and a stand-in for the few DOM calls it makes. A label is
// 6.7 px per character plus its padding, 17 px high, as 12 px text is in the browser.
const CHAR = 6.7;
const LINE = 17;

class El {
  constructor() {
    this.style = {};
    this.className = '';
    this.children = [];
    this.own = '';
    this.parentElement = null;
    const classes = new Set();
    this.classList = { toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)), contains: (c) => classes.has(c) };
  }
  set textContent(v) {
    this.own = String(v);
  }
  get textContent() {
    return this.own + this.children.map((c) => c.textContent).join('');
  }
  get firstChild() {
    return this.children[0] ?? null;
  }
  append(...els) {
    for (const e of els) this.appendChild(e);
  }
  appendChild(e) {
    e.parentElement = this;
    this.children.push(e);
  }
  insertBefore(e, ref) {
    e.parentElement = this;
    this.children.splice(ref ? this.children.indexOf(ref) : this.children.length, 0, e);
  }
  remove() {
    this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
  }
  get offsetWidth() {
    const full = Math.ceil(this.textContent.length * CHAR + 10);
    return this.style.whiteSpace === 'normal' ? Math.min(full, parseFloat(this.style.maxWidth)) : full;
  }
  get offsetHeight() {
    const full = this.textContent.length * CHAR + 10;
    return this.style.whiteSpace === 'normal' ? LINE * Math.min(2, Math.ceil(full / parseFloat(this.style.maxWidth))) : LINE;
  }
  getBoundingClientRect() {
    const b = this.box ?? { x: 0, y: 0, w: 0, h: 0 };
    return { left: b.x, top: b.y, width: b.w, height: b.h };
  }
  querySelector() {
    return this.tip ?? null; // only asked for the hover card
  }
}

beforeAll(() => {
  globalThis.document = { createElement: () => new El() };
});
afterAll(() => {
  delete globalThis.document;
});

// The committed synthetic fixture (fixtures/snapshot-2000/README.md); no real data.
const FIXTURE = new URL('../../../fixtures/snapshot-2000/', import.meta.url);
const VERSION = readlinkSync(new URL('current', FIXTURE));
const MANIFEST = JSON.parse(readFileSync(new URL(`${VERSION}/manifest.json`, FIXTURE), 'utf8'));
const N = MANIFEST.counts.points;
const sectionsOf = (file) => {
  const b = readFileSync(new URL(`${VERSION}/${file}`, FIXTURE));
  return readSections(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength), MANIFEST.files[file]);
};

// A large and a small window, with the columns and the boxes of the panels as the page reports them.
const SCREENS = [
  { width: 2560, height: 1440 },
  { width: 1500, height: 1000 },
];
const panelsOf = ({ width }) => [
  { x: 16, y: 16, w: 300, h: 524 },
  { x: width - 296, y: 16, w: 280, h: 774 },
  { x: (width - 20) / 2 - 280, y: 16, w: 560, h: 42 },
];

const ALL = NAME_LEVELS - 1; // the slider "Names" on "All"

/**
 * The page's way to a drawn layout: lay out, colour, feed the scene, then the labels (pages/Cloud.jsx). `names` and
 * `lines`: the slider "Names" and the switch "Lines"; every name with room, with lines, is the oldest rule.
 */
function stage(layout, fold, screen, { mask = null, panels = panelsOf(screen), reducedMotion = true, names = ALL, lines = true } = {}) {
  const n = layout.positions.length / 3;
  const palette = fold ? foldPalette(fold) : [];
  const scene = headlessScene({ ...screen, reducedMotion, insets: panels.length ? { left: 316, right: 296, top: 0, bottom: 0 } : undefined });
  feed(scene, {
    positions: layout.positions,
    colors: new Float32Array(n * 3).fill(1),
    sizes: new Float32Array(n).fill(1),
    anchors: layout.anchors,
    anchorColors: fold ? new Map(fold.values.map((v, i) => [v, palette[i]])) : null,
    mask,
  });
  const host = new El();
  const root = new El();
  host.appendChild(root);
  const layer = new LabelLayer(root);
  layer.setBlocked(panels);
  layer.setNames(names, lines);
  layer.setItems(layout.anchors, layout.guides?.labels ?? []);
  layer.update(scene);
  return { scene, layer, host, root, anchors: layout.anchors };
}

const px = (el) => el.style.transform.match(/-?[\d.]+(?=px)/g).map(Number);
/** The cloud names on screen: key → { x, y, w, h }. */
const shownNames = (layer) =>
  new Map(
    layer.anchors
      .filter((a) => a.el.style.visibility === 'visible')
      .map((a) => [a.key, { x: px(a.el)[0], y: px(a.el)[1], w: a.el.offsetWidth, h: a.el.offsetHeight }]),
  );
const leaders = (layer) => layer.anchors.filter((a) => a.line && a.line.style.visibility === 'visible').map((a) => a.key);

/** Measured here from the scene, apart from the layer's own discs: every name that touches another cloud's colour. */
function inForeignColour({ scene, layer, anchors }) {
  const bad = [];
  const right = scene.camera.matrixWorld.elements.slice(0, 3);
  for (const [key, b] of shownNames(layer)) {
    for (const a of anchors) {
      if (a.key === key) continue;
      const c = scene.project(a.center);
      const e = scene.project(a.center.map((v, i) => v + right[i] * a.radius));
      const r = Math.hypot(e.x - c.x, e.y - c.y) * COLOUR_SHARE;
      const d = Math.hypot(Math.max(b.x - c.x, 0, c.x - b.x - b.w), Math.max(b.y - c.y, 0, c.y - b.y - b.h));
      if (d < r - 1) bad.push(`${key} in ${a.key}`); // 1 px: the label's spot is rounded
    }
  }
  return bad;
}

const overlap = (a, b) => a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
function overlaps(boxes) {
  let bad = 0;
  boxes.forEach((a, i) => boxes.slice(i + 1).forEach((b) => (bad += overlap(a, b) ? 1 : 0)));
  return bad;
}

describe('the 12 constellation names of the fixture', () => {
  let points;
  let columns;
  beforeAll(() => {
    setDictionaries(MANIFEST.dictionaries);
    const sections = { points: sectionsOf('points.bin'), people: sectionsOf('people.bin'), ids: sectionsOf('ids.bin') };
    points = buildPoints(MANIFEST, sections, N).filter((p) => !p.archived); // as the page opens
    columns = columnsOf(sections);
  });

  const on = (form, dims, screen, opts) => {
    const layout = computeLayout(form, points, { primary: 'constellation', dims, columns });
    const fold = summarizeFold(foldFor(form, points, 'constellation'), points, N);
    return stage(layout, fold, screen, opts);
  };

  for (const screen of SCREENS) {
    for (const [form, dims] of [
      ['meaning', 3],
      ['clusters', 3],
      ['meaning', 2],
      ['clusters', 2],
    ]) {
      it(`all show in ${form} ${dims}D at ${screen.width}×${screen.height}, none in another cloud's colour`, () => {
        const s = on(form, dims, screen);
        const names = shownNames(s.layer);
        expect(names.size).toBe(s.anchors.length);
        expect(s.anchors.filter((a) => a.key.startsWith('k:'))).toHaveLength(12);
        expect(inForeignColour(s)).toEqual([]);
        expect(overlaps([...names.values(), ...panelsOf(screen)])).toBe(0);
      });
    }
  }

  it('keeps every name while the 3D view turns all the way round', () => {
    const s = on('meaning', 3, SCREENS[1]);
    const { camera, controls } = s.scene;
    const d = camera.position.distanceTo(controls.target);
    for (let deg = 0; deg < 360; deg += 3) {
      const a = (deg * Math.PI) / 180;
      camera.position.set(controls.target.x + d * Math.sin(a), controls.target.y, controls.target.z + d * Math.cos(a));
      camera.lookAt(controls.target);
      s.layer.update(s.scene);
      expect(shownNames(s.layer).size, `${deg}°`).toBe(12);
    }
  });

  it('gives the same spots however often the view is drawn and whenever the panels arrive', () => {
    const s = on('clusters', 3, SCREENS[1]);
    const first = shownNames(s.layer);
    for (let k = 0; k < 90; k += 1) s.layer.update(s.scene);
    expect(shownNames(s.layer)).toEqual(first);
    const late = on('clusters', 3, SCREENS[1], { panels: [{ x: 300, y: 100, w: 300, h: 700 }] });
    late.scene.setOptions({ insets: { left: 316, right: 296, top: 0, bottom: 0 } });
    late.layer.setBlocked(panelsOf(SCREENS[1]));
    late.layer.update(late.scene);
    expect(shownNames(late.layer)).toEqual(first);
  });

  it('moves no name for a hovered star that lies clear of the names', () => {
    const s = on('clusters', 3, SCREENS[1]);
    for (const a of s.layer.anchors) if (a.slot >= 0) a.slot += 1; // a spot that is fine but not the best one
    s.scene.camera.position.x += 1e-3;
    s.layer.update(s.scene);
    s.layer.unsettled = false; // the view has rested: only the hover is new
    const held = shownNames(s.layer);
    const names = [...held.values()];
    const clear = points.findIndex((_, i) => {
      const p = s.scene.project(s.scene.positionOf(i));
      return names.every((b) => !overlap({ x: p.x - 20, y: p.y - 20, w: 40, h: 40 }, b));
    });
    s.scene.highlighted = clear;
    s.layer.update(s.scene);
    expect(shownNames(s.layer)).toEqual(held);
  });

  it('draws the leader line of a moved name in its legend colour', () => {
    const s = on('clusters', 3, SCREENS[0]);
    const moved = leaders(s.layer);
    expect(moved.length).toBeGreaterThan(0); // "cat & sofa" lies behind "cake & candles"
    for (const key of moved) {
      const a = s.layer.anchors.find((x) => x.key === key);
      expect(a.line.style.background).toMatch(/^rgb\(/);
      const [r, g, b] = s.scene.anchorColors.get(key).map((v) => Math.round(v * 255));
      expect(a.line.style.background).toBe(`rgb(${r}, ${g}, ${b})`);
    }
  });

  it('gives the same spots for the same view, whatever the camera passed on the way', () => {
    const s = on('clusters', 3, SCREENS[1]);
    const first = shownNames(s.layer);
    const { camera, controls } = s.scene;
    const start = camera.position.clone();
    const away = start.clone().sub(controls.target);
    for (let deg = 5; deg <= 60; deg += 5) {
      const a = (deg * Math.PI) / 180;
      camera.position.set(controls.target.x + away.z * Math.sin(a), start.y, controls.target.z + away.z * Math.cos(a));
      camera.lookAt(controls.target);
      s.layer.update(s.scene);
    }
    camera.position.copy(start);
    camera.lookAt(controls.target);
    s.layer.update(s.scene); // the names still hold on to the spots of the way here
    s.scene.dirty = false;
    s.layer.update(s.scene); // and settle once the view rests
    expect(shownNames(s.layer)).toEqual(first);
    expect(s.scene.dirty).toBe(false);
  });

  it('takes the name of a constellation hidden in the legend away, and keeps a muted one', () => {
    const keys = MANIFEST.dictionaries.constellations.map((c) => c.key);
    const index = sectionsOf('points.bin').constellation;
    const muted = MANIFEST.dictionaries.constellations.find((c) => c.muted).key;
    const s = on('meaning', 3, SCREENS[1]);
    expect(shownNames(s.layer).size).toBe(12);
    const hidden = s.layer.anchorOrder[0].key;
    const mask = Uint8Array.from(index, (v) => (keys[v] === hidden ? 0 : 1));
    const counts = countsByKey(keys, index, mask);
    expect(counts.get(hidden)).toBe(0);
    expect(counts.get(muted)).toBeGreaterThan(0);
    s.layer.setCounts(false, counts);
    s.layer.update(s.scene);
    const left = shownNames(s.layer);
    expect(left.has(hidden)).toBe(false);
    expect(left.has(muted)).toBe(true);
    expect(left.size).toBe(11);
    expect(leaders(s.layer)).not.toContain(hidden);
    s.layer.setCounts(false, null);
    s.layer.update(s.scene);
    expect(shownNames(s.layer).size).toBe(12);
  });

  it('gives a cloud the legend emptied no leader line, and its colour pushes no name away', () => {
    const before = on('clusters', 3, SCREENS[0]);
    const [moved] = leaders(before.layer);
    const only = points.filter((p) => p.constellation === moved);
    const mask = new Uint8Array(points.length);
    points.forEach((p, i) => (mask[i] = only.includes(p) ? 1 : 0));
    const after = on('clusters', 3, SCREENS[0], { mask });
    expect(leaders(after.layer)).toEqual([]);
    expect(shownNames(after.layer).has(moved)).toBe(true);
  });
});

describe('placeLabels', () => {
  const screen = { width: 1000, height: 800, blocked: [] };
  const name = (cloud, clouds, extra = {}) => {
    const c = clouds[cloud];
    return { w: 90, h: 17, home: { x: c.x, y: c.y - c.r }, cloud, target: { x: c.x, y: c.y }, r: c.r, ...extra };
  };
  const touches = (s, a, d) => Math.hypot(Math.max(s.x - d.x, 0, d.x - s.x - a.w), Math.max(s.y - d.y, 0, d.y - s.y - a.h)) < d.r;

  it('leaves a name above its cloud when that spot is clear', () => {
    const clouds = [{ x: 300, y: 300, r: 50 }, { x: 700, y: 300, r: 50 }];
    const labels = clouds.map((_, i) => name(i, clouds));
    const out = placeLabels({ ...screen, labels, clouds });
    expect(out.map((s) => s.line)).toEqual([null, null]);
    expect(out[0]).toMatchObject({ x: 255, y: 228, inColour: false });
  });

  it('moves a name that lies inside another cloud out of its colour, with a line back to its own cloud', () => {
    // The small cloud is wholly inside the big one on screen (in front of it or behind it).
    const clouds = [{ x: 500, y: 400, r: 120 }, { x: 480, y: 410, r: 50 }];
    const labels = clouds.map((_, i) => name(i, clouds));
    const out = placeLabels({ ...screen, labels, clouds, lines: true });
    expect(out[0].line).toBeNull();
    expect(touches(out[1], labels[1], clouds[0])).toBe(false);
    expect(out[1].inColour).toBe(false);
    // The line ends on the hidden cloud's own middle, not somewhere in the big one.
    expect([out[1].line.x2, out[1].line.y2]).toEqual([480, 410]);
  });

  it('keeps a name in the colour, near its cloud, when the way out is too far', () => {
    const clouds = [{ x: 500, y: 400, r: 2000 }, { x: 480, y: 410, r: 50 }];
    const out = placeLabels({ ...screen, labels: [name(1, clouds)], clouds, lines: true });
    expect(out[0]).toMatchObject({ inColour: true, line: null });
  });

  it('gives null, never a covered spot, when there is no room at all', () => {
    const clouds = [{ x: 500, y: 400, r: 50 }];
    const out = placeLabels({ ...screen, blocked: [{ x: 0, y: 0, w: 1000, h: 800 }], labels: [name(0, clouds)], clouds });
    expect(out).toEqual([null]);
  });

  // A nearer ring comes free on the way (44 px → 26 px), not enough to hop for, also when the name may look around.
  it.each([true, false])('keeps a moved name where it was while the clouds shift a little (hold: %s)', (hold) => {
    const at = (dx) => {
      const clouds = [{ x: 500, y: 400, r: 120 }, { x: 480 + dx, y: 410, r: 50 }];
      return { clouds, labels: [name(0, clouds), name(1, clouds)] };
    };
    const first = placeLabels({ ...screen, ...at(0), lines: true })[1];
    let { slot } = first;
    for (let dx = 1; dx <= 12; dx += 1) {
      const v = at(-dx);
      Object.assign(v.labels[1], { slot, hold });
      slot = placeLabels({ ...screen, ...v, lines: true })[1].slot;
      expect(slot, `−${dx} px`).toBe(first.slot);
    }
  });

  it('holds a name at home when a colour drifts over it, and lets it out when it may look', () => {
    const clouds = [{ x: 500, y: 300, r: 60 }, { x: 480, y: 410, r: 50 }];
    const at = (hold, lines = true) => placeLabels({ ...screen, clouds, lines, labels: [name(1, clouds, { slot: -1, hold })] })[0];
    expect(at(true)).toMatchObject({ slot: -1, inColour: true, line: null });
    expect(at(false)).toMatchObject({ inColour: false });
  });

  it('leaves a name out, without lines, when the point it sits above lies in the core of another cloud\'s colour', () => {
    // The point the second name sits above: (480, 360).
    const at = (x, y) => {
      const clouds = [{ x, y, r: 60 }, { x: 480, y: 410, r: 50 }];
      return { clouds, labels: [name(0, clouds), name(1, clouds)] };
    };
    expect(placeLabels({ ...screen, ...at(490, 345) })[1]).toBeNull(); // 18 px from the middle: in the core
    expect(placeLabels({ ...screen, ...at(490, 345), lines: true })[1].line).not.toBeNull();
    expect(placeLabels({ ...screen, ...at(480, 310) })[1]).toMatchObject({ slot: -1, line: null }); // 50 px: the faint edge
  });

  it('moves a held name that a box covers, to a spot near the old one', () => {
    const clouds = [{ x: 500, y: 400, r: 50 }];
    const [was] = placeLabels({ ...screen, clouds, lines: true, labels: [name(0, clouds, { slot: 4 + 16, hold: true })] }); // on the right
    const blocked = [{ x: was.x + 80, y: was.y - 2, w: 30, h: 20 }, { x: 400, y: 290, w: 200, h: 60 }]; // and its home
    const [now] = placeLabels({ ...screen, blocked, clouds, lines: true, labels: [name(0, clouds, { slot: was.slot, hold: true })] });
    expect(now.slot).not.toBe(was.slot);
    expect(Math.hypot(now.x - was.x, now.y - was.y)).toBeLessThan(40);
  });
});

/** `m` balls of `per` stars at seeded places: in number and crowding like the constellations of a large library. */
function manyClouds(m, per = 20, spread = 85) {
  let a = 90;
  const rnd = () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), a | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  const positions = new Float32Array(m * per * 3);
  const anchors = [];
  for (let k = 0; k < m; k += 1) {
    const center = [0, 1, 2].map(() => (rnd() * 2 - 1) * spread);
    const radius = 3 + 6 * rnd();
    for (let i = 0; i < per; i += 1) for (let c = 0; c < 3; c += 1) positions[(k * per + i) * 3 + c] = center[c] + (rnd() - 0.5) * radius;
    const pos = [center[0], center[1] + 0.6 * radius, center[2]];
    anchors.push({ key: `k:${k}`, label: `constellation ${k}`, pos, center, radius, count: 20 + ((k * 37) % 300), align: 'center', glow: true });
  }
  return { positions, anchors };
}

/** Every pair of shown names whose homes are closer than `air` px. */
function crowded(layer, scene, air) {
  const homes = new Map(scene.projectAnchors().map((p) => [p.key, p]));
  const keys = [...shownNames(layer).keys()];
  const bad = [];
  keys.forEach((k, i) =>
    keys.slice(i + 1).forEach((j) => {
      const [p, q] = [homes.get(k), homes.get(j)];
      if (Math.hypot(p.x - q.x, p.y - q.y) < air - 1e-6) bad.push(`${k}–${j}`);
    }),
  );
  return bad;
}

/** Move the camera `share` of the way to the middle of `anchor`'s cloud, looking at it (a zoom on a crowded part). */
function zoomTo(s, anchor, share) {
  const { camera, controls } = s.scene;
  controls.target.set(...anchor.center);
  camera.position.lerp(controls.target, share);
  camera.lookAt(controls.target);
  s.scene.userMoved = true;
  s.layer.update(s.scene);
}

describe('many constellations and the slider "Names"', () => {
  it.each(SCREENS)('the default shows about 25 names, spread out, and no line ($width×$height)', (screen) => {
    for (const lines of [false, true]) {
      const s = stage(manyClouds(120), null, screen, { names: DEFAULT_NAMES, lines });
      const names = shownNames(s.layer);
      expect(names.size, `lines: ${lines}`).toBeGreaterThanOrEqual(12);
      // A large photo map shows roughly two dozen names in its first views; these synthetic balls are denser.
      expect(names.size, `lines: ${lines}`).toBeLessThanOrEqual(34);
      expect(overlaps([...names.values(), ...panelsOf(screen)])).toBe(0);
      if (!lines) expect(leaders(s.layer)).toEqual([]);
    }
  });

  it('lets the larger constellation win where two names compete', () => {
    const s = stage(manyClouds(120), null, SCREENS[0], { names: 1, lines: false });
    const shown = shownNames(s.layer);
    expect(shown.has(s.layer.anchorOrder[0].key)).toBe(true);
    // A name that has room ("All" shows it) but is left out here lost to a larger one within the level's distance.
    const all = shownNames(stage(manyClouds(120), null, SCREENS[0], { names: ALL, lines: false }).layer);
    const air = airsFor(1, SCREENS[0].height)[0];
    const homes = new Map(s.scene.projectAnchors().map((p) => [p.key, p]));
    const lost = s.layer.anchorOrder.filter((b) => all.has(b.key) && !shown.has(b.key));
    expect(lost.length).toBeGreaterThan(10);
    for (const b of lost) {
      const q = homes.get(b.key);
      const winner = s.layer.anchorOrder.find((a) => shown.has(a.key) && Math.hypot(homes.get(a.key).x - q.x, homes.get(a.key).y - q.y) < air);
      expect(winner && winner.rank, b.key).toBeLessThan(b.rank);
    }
  });

  it.each([false, true])('a higher level never shows fewer names in the same view (lines: %s)', (lines) => {
    let before = new Set();
    for (let level = 0; level <= ALL; level += 1) {
      const s = stage(manyClouds(120), null, SCREENS[1], { names: level, lines });
      const now = new Set(shownNames(s.layer).keys());
      expect([...before].filter((k) => !now.has(k)), `level ${level}`).toEqual([]);
      if (level === 0) expect(now.size).toBe(0);
      if (level > 0) expect(now.size).toBeGreaterThanOrEqual(before.size);
      before = now;
    }
    // "All": every name with room; with lines nearly all of them.
    expect(before.size).toBeGreaterThan(lines ? 110 : 40);
  });

  it.each([false, true])('keeps the level\'s distance between the names, with or without lines (lines: %s)', (lines) => {
    for (const level of [1, DEFAULT_NAMES, ALL - 1]) {
      const s = stage(manyClouds(120), null, SCREENS[0], { names: level, lines });
      const air = airsFor(level, SCREENS[0].height).at(-1);
      expect(crowded(s.layer, s.scene, air), `level ${level}`).toEqual([]);
    }
  });

  it('never draws a leader line without "Lines", and draws some with it', () => {
    const off = stage(manyClouds(120), null, SCREENS[1], { names: ALL, lines: false });
    expect(leaders(off.layer)).toEqual([]);
    const on = stage(manyClouds(120), null, SCREENS[1], { names: ALL, lines: true });
    expect(leaders(on.layer).length).toBeGreaterThan(0);
    // The same level with lines shows at least the names it shows without.
    expect(shownNames(on.layer).size).toBeGreaterThanOrEqual(shownNames(off.layer).size);
  });

  it('brings in names that were left out when the view zooms in on a crowded part', () => {
    const s = stage(manyClouds(120), null, SCREENS[0], { names: DEFAULT_NAMES, lines: false });
    const before = new Set(shownNames(s.layer).keys());
    // The cloud with the most other clouds near it.
    const near = (a) => s.anchors.filter((b) => Math.hypot(...a.center.map((v, i) => v - b.center[i])) < 40).length;
    const crowd = [...s.anchors].sort((a, b) => near(b) - near(a))[0];
    zoomTo(s, crowd, 0.6);
    s.layer.update(s.scene); // the view rests: placed afresh
    const after = new Set(shownNames(s.layer).keys());
    expect([...after].filter((k) => !before.has(k)).length).toBeGreaterThan(3);
  });

  it('always shows the name of the constellation under the pointer, also on "None"', () => {
    for (const level of [0, DEFAULT_NAMES]) {
      const s = stage(manyClouds(120), null, SCREENS[1], { names: level, lines: false });
      const shown = shownNames(s.layer);
      // A visible cloud the slider left out, as a pointed star or legend row makes it.
      const left = s.scene.projectAnchors().find((p) => p.visible && !shown.has(p.key) && p.x > 400 && p.x < 1100 && p.y > 100 && p.y < 900);
      s.layer.setFocus(left.key);
      s.layer.update(s.scene);
      expect(shownNames(s.layer).has(left.key), `level ${level}`).toBe(true);
      s.layer.setFocus(null);
      s.layer.update(s.scene);
      expect(shownNames(s.layer).has(left.key)).toBe(false);
    }
  });

  it('shows no cloud name on "None", and the view follows the slider at once', () => {
    const s = stage(manyClouds(120), null, SCREENS[1], { names: 0, lines: true });
    expect(shownNames(s.layer).size).toBe(0);
    expect(leaders(s.layer)).toEqual([]);
    // "Lines" is disabled on "None": no line for the name under the pointer either.
    expect(s.layer.lines).toBe(false);
    s.layer.setNames(DEFAULT_NAMES, false);
    s.layer.update(s.scene);
    expect(shownNames(s.layer).size).toBeGreaterThan(0);
  });
});

describe('many constellations while the view turns by itself', () => {
  const HZ = 120;
  /** Turn the camera by `speed` degrees a second (the scene's autoRotate: 2.1) and call `each` after every frame. */
  function turn(s, seconds, speed, each) {
    const { camera, controls } = s.scene;
    const d = camera.position.distanceTo(controls.target);
    for (let f = 0; f < seconds * HZ; f += 1) {
      const a = ((f / HZ) * speed * Math.PI) / 180;
      camera.position.set(controls.target.x + d * Math.sin(a), controls.target.y, controls.target.z + d * Math.cos(a));
      camera.lookAt(controls.target);
      s.layer.clock = () => (f * 1000) / HZ;
      s.layer.update(s.scene);
      each(f);
    }
  }

  it.each(SCREENS)('a name changes spot seldom, and glides when it does ($width×$height)', (screen) => {
    const s = stage(manyClouds(120), null, screen, { reducedMotion: false });
    const SECONDS = 5;
    let hops = 0;
    let step = 0;
    let before = new Map();
    turn(s, SECONDS, 2.1, (f) => {
      const now = new Map();
      for (const a of s.layer.anchors) {
        if (!a.shown) continue;
        now.set(a.key, a.shown);
        const was = before.get(a.key);
        if (!was || f === 0) continue;
        if (was.slot !== a.shown.slot) hops += 1;
        step = Math.max(step, Math.hypot(a.shown.dx - was.dx, a.shown.dy - was.dy));
      }
      before = now;
    });
    // Every name that could hop did so before: more than 50 a second, 130 px at once.
    expect(hops / SECONDS).toBeLessThan(25);
    expect(step).toBeLessThan(70);
  }, 30_000); // 600 frames at 120 names: slow on a busy machine

  it.each(SCREENS)('at the default a name seldom comes or goes, and no line shows ($width×$height)', (screen) => {
    const s = stage(manyClouds(120), null, screen, { reducedMotion: false, names: DEFAULT_NAMES, lines: false });
    const SECONDS = 5;
    let blinks = 0;
    let flicker = 0; // a name that comes back, or goes again, within half a second
    let hops = 0;
    let lines = 0;
    let before = null;
    const changed = new Map();
    turn(s, SECONDS, 2.1, (f) => {
      const now = new Map(s.layer.anchors.filter((a) => a.shown).map((a) => [a.key, a.shown.slot]));
      if (before) {
        for (const k of new Set([...now.keys(), ...before.keys()])) {
          if (now.has(k) !== before.has(k)) {
            blinks += 1;
            if (changed.has(k) && f - changed.get(k) < HZ / 2) flicker += 1;
            changed.set(k, f);
          } else if (now.get(k) !== before.get(k)) hops += 1;
        }
      }
      lines += leaders(s.layer).length;
      before = now;
    });
    expect(lines).toBe(0);
    // A turn moves clouds in front of each other, so names must come and go (16–17 in these 5 s); none blinks.
    expect(blinks / SECONDS).toBeLessThan(6);
    expect(flicker).toBe(0);
    expect(hops / SECONDS).toBeLessThan(6);
  }, 30_000);
});

describe('LabelLayer', () => {
  const cloud = (key, x, extra = {}) => ({ key, label: key, pos: [x, 10, 0], center: [x, 0, 0], radius: 12, count: 10, align: 'center', glow: true, ...extra });
  const two = (anchors) => ({ positions: new Float32Array([-40, 0, 0, 40, 0, 0]), anchors });

  it('wraps a 200-character name instead of running it across the canvas', () => {
    const long = 'harbour & lights '.repeat(12).slice(0, 200);
    const s = stage(two([cloud('a', -40, { label: long }), cloud('b', 40)]), null, SCREENS[1]);
    const b = shownNames(s.layer).get('a');
    expect(b.w).toBe(MAX_LABEL_W);
    expect(b.h).toBe(2 * LINE);
    expect(s.layer.anchors[0].nameEl.style.webkitLineClamp).toBe('2');
    expect(s.layer.anchors[1].nameEl.style.webkitLineClamp).toBeUndefined();
  });

  it('hides a name under the hover card where it is, and moves no name for it', () => {
    const s = stage(two([cloud('a', -40), cloud('b', 40)]), null, SCREENS[1]);
    const before = shownNames(s.layer);
    const a = before.get('a');
    s.host.tip = new El();
    s.host.tip.box = { x: a.x + 5, y: a.y + 5, w: 200, h: 150 };
    s.layer.update(s.scene);
    expect([...shownNames(s.layer).keys()]).toEqual(['b']);
    expect(leaders(s.layer)).toEqual([]);
    s.host.tip = null;
    s.layer.update(s.scene);
    expect(shownNames(s.layer)).toEqual(before);
  });

  it('glides a name to a new spot, asks for the frames it needs, and then stands still', () => {
    const s = stage(two([cloud('a', -40), cloud('b', 40)]), null, SCREENS[1], { reducedMotion: false });
    let now = 1000;
    s.layer.clock = () => now;
    const draw = (ms) => {
      now += ms;
      s.scene.dirty = false;
      s.layer.update(s.scene);
      return shownNames(s.layer).get('a');
    };
    s.scene.userMoved = true;
    const from = draw(8);
    s.layer.setBlocked([...panelsOf(SCREENS[1]), { x: from.x - 10, y: from.y - 60, w: from.w + 20, h: from.h + 65 }]);
    const first = draw(8);
    expect(Math.hypot(first.x - from.x, first.y - from.y)).toBeLessThan(2);
    expect(s.scene.dirty).toBe(true);
    const half = draw(80);
    const end = draw(1000);
    expect(overlap(end, { x: from.x, y: from.y, w: from.w, h: from.h })).toBe(false);
    expect(Math.hypot(half.x - from.x, half.y - from.y)).toBeGreaterThan(5);
    expect(Math.hypot(half.x - end.x, half.y - end.y)).toBeGreaterThan(1);
    draw(1000);
    expect(draw(8)).toEqual(end);
    expect(s.scene.dirty).toBe(false);
  });

  it('still shortens a margin label to the room in its row', () => {
    const anchors = [{ key: 'm', label: 'a row label in the margin', pos: [0, 0, 0], radius: 0, count: 5, align: 'left' }];
    const s = stage(two(anchors), null, SCREENS[1], { panels: [] });
    const full = s.layer.anchors[0];
    expect(full.el.style.maxWidth ?? '').toBe('');
    const [x, y] = px(full.el);
    s.layer.setBlocked([{ x: x + 100, y: y - 40, w: 50, h: 100 }]);
    s.layer.update(s.scene);
    expect(full.el.classList.contains('label-clip')).toBe(true);
    expect(parseFloat(full.el.style.maxWidth)).toBeLessThanOrEqual(96);
  });

  it('hitTest returns the key of a visible cloud name and null outside or when hidden', () => {
    const s = stage(two([cloud('a', -40), cloud('b', 40)]), null, SCREENS[1]);
    const a = shownNames(s.layer).get('a');
    expect(a).toBeDefined();
    expect(s.layer.hitTest(a.x + a.w / 2, a.y + a.h / 2)).toBe('a');
    expect(s.layer.hitTest(a.x - 1, a.y + a.h / 2)).toBeNull();
    expect(s.layer.hitTest(a.x + a.w + 1, a.y + a.h / 2)).toBeNull();
    // Hidden under the hover card: no hit.
    s.host.tip = new El();
    s.host.tip.box = { x: a.x - 2, y: a.y - 2, w: a.w + 4, h: a.h + 4 };
    s.layer.update(s.scene);
    expect(s.layer.hitTest(a.x + a.w / 2, a.y + a.h / 2)).toBeNull();
    // Layer hidden: no hit.
    s.host.tip = null;
    s.layer.update(s.scene);
    s.layer.setVisible(false);
    expect(s.layer.hitTest(a.x + a.w / 2, a.y + a.h / 2)).toBeNull();
    // Margin labels (align !== 'center') are not cloud names.
    const m = stage(two([{ key: 'm', label: 'row', pos: [0, 0, 0], radius: 0, count: 5, align: 'left' }]), null, SCREENS[1], { panels: [] });
    const [mx, my] = px(m.layer.anchors[0].el);
    expect(m.layer.hitTest(mx + 2, my + 2)).toBeNull();
  });
});

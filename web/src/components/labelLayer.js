// Margin, guide, and cloud name label placement. Styles in styles/labels.css.
//
// Where it lives in the shell (components/Shell.jsx): the root is an absolutely positioned `.labels` element inside
// the `overlay` slot, and the tooltip is a `.tooltip` element that is a direct sibling of that root, so tipBox()
// finds it. The boxes of the panels (top bar, left and right columns, detail panel, notices) go to setBlocked(), so no
// label is placed where a panel hides it (Shell.css puts the labels under the panels and the tooltip above them).
//
// The HTML labels on top of the cloud: one at each cluster anchor and one per guide label (years,
// months, axis ticks). Moved on every rendered frame from the scene's onFrame, straight on the
// DOM: no React state per frame, so 60 updates a second cost a few style writes.
//
// Placement: an anchor says on which side its label goes (`align`). 'right' ends the label just before the anchor (it
// sits left of it, a row label in a margin) and 'left' starts it just after it. Those never change side and never jump
// above or below their row: they try a small vertical nudge, then a shortened label with an ellipsis that stops at
// whatever is in the way, and else they are culled. An anchor with `hideLabel` gets none.
//
// 'center', the name of a cloud (Meaning, Clusters). Its home is just above the cloud. How many names show is the
// person's choice (the slider "Names" in the panel, setNames()): each level keeps a distance between the homes of two
// names, a part of the canvas height (AIR), so a low level shows only the largest clouds and others join when the view
// zooms in and the clouds spread out. Level L places in L passes, from the widest distance to its own, largest cloud
// first; a higher level therefore keeps every name a lower one shows and only adds. Level 0 shows none. A name also
// needs room at its home: free of the other labels and the panels, and the point it sits above out of the core of
// another cloud's colour (CORE). In 3D such a spot can lie in front of or behind another cloud, and then the name
// reads as that cloud's.
//
// Without "Lines" (the default) a name without that room is left out: the legend has every name. With it, such a
// name may move to the nearest clear spot around its own cloud, with a leader line in the cloud's colour (the rule of
// the whole label out of every other colour disc), but only a name the slider lets through: lines never bring in
// more names. The cloud under the pointer, its
// star, photo or legend row (setFocus()), always shows its name, placed before all others.
//
// A name wider than MAX_LABEL_W wraps to two lines and then ends in an ellipsis (the legend has it all).
//
// Culling: a label off screen or behind the camera is hidden, and so is one under the hover card. Margin and guide
// labels are also hidden where they would overlap the HTML on top of the cloud, the highlighted dot, or a label placed
// before them. Anchors go first, largest cluster first, then the guide labels.
//
// The hover card moves with its point while the camera glides, so its box is read here on every
// frame it shows (one getBoundingClientRect), never kept from an earlier measure: a stale copy hid
// labels that were nowhere near the card.
import { number } from '../lib/i18n.js';
import { cssColor } from '../lib/palette.js';

const PAD = 4; // px kept free around every label
const ROOM = 12; // px a name that comes in keeps free around it, so it does not go again a moment later while the view moves
const GAP = 5; // px between an anchor and its label above it
const SIDE_GAP = 8; // px between an anchor and a label beside it: clear of the dots at an arm's tip
const GUIDE_GAP = 4; // px between a guide point and a label beside it
const FOCUS = 9; // px around the highlighted dot that no label may cover
const NUDGE = 0.6; // a margin label may move up or down by this part of its height
const LIFT = [0, 0.6, 1.3]; // a centre label may rise by these parts of its height
const MIN_CLIP = 44; // px: a margin label shortened below this is culled instead

/**
 * The part of an anchor's radius that shows its colour. The nebula sprite is 2.3 radii wide and fades out: at 0.9 of
 * the radius it has about 5 % of its peak left (scene.js NEBULA_FRAGMENT), and the stars of Clusters end at 0.83.
 */
export const COLOUR_SHARE = 0.9;
/** CSS px: a longer cloud name wraps (two lines). */
export const MAX_LABEL_W = 280;
const HOME = -1; // the slot of a label on its home spot (−2, −3: lifted, LIFT); 0 and up number the spots around the cloud
const RINGS = [12, 26, 44, 66, 92, 124, 162, 206, 258, 318, 386]; // px between a cloud's edge and a moved label
const ANGLES = 16;
const REACH = 0.36; // a moved label goes at most this part of the canvas height away from its cloud's edge
// What a spot costs, in px of distance: a label goes a detour of COLOUR × the canvas height to stay out of another
// cloud's colour, and a smaller one to keep the leader lines off the labels and off each other.
const COLOUR = 0.3;
const OVER_LABEL = 60;
const CROSSING = 40;
const DOWNWARD = 18; // a spot below its cloud is this much worse than one above it
const STAY = 24; // a moved label that looks around keeps its spot until another is this much better
const TRAVEL = 0.3; // per px between the old and the new spot: a name that has to move takes a spot near the old one
// The view turns by itself (scene.js autoRotate), so without these a name changed spot whenever it could: with many names
// 50 to 250 hops a second. Times, not frames: the screen runs at 60 or 120 Hz.
const LOOK_MS = 4000; // while the view moves, a name that can stay looks for a better spot once in 1 to 2 times this
const DRIFT_MS = 300; // and this soon after it drifted into another cloud's colour
const SETTLE_MS = 150; // the view has come to rest after this long without a change; then every name looks once
const GLIDE_MS = 280; // a name glides to its new spot in this time (not with reduced motion)
const SLACK = 6; // px a label may slip into a colour before it leaves its spot, and must be clear of it to go back home
const OFF_SCREEN = { x: -1, y: -1 };
const DOT = 6; // px, the dot at the cloud's end of a leader line

/** The levels of the slider "Names": 0 shows no cloud name, the last every name that has room. */
export const NAME_LEVELS = 7;
/** The level the page opens with: about 25 names in the first view of a large map. */
export const DEFAULT_NAMES = 3;
// Per level, the distance between the homes of two names, in canvas heights. Level L runs the passes 1 to L.
const AIR = [null, 0.3, 0.17, 0.085, 0.055, 0.03, 0];
// Without lines a name is left out when the point it sits above lies in this part of another cloud's colour disc: there
// it reads as that cloud's name. At its faint edge it does not, and the whole disc (the rule with lines) left out the
// three largest names of that first view in 2D and 3D.
const CORE = 0.6;
// While the view moves, a name that shows keeps its spot down to this part of the distance: no name blinks on and off
// at the edge of its room.
const HOLD_AIR = 0.75;

/** The distances of the passes of slider level `level` (0 to NAME_LEVELS − 1), in px for a canvas `height` high. */
export const airsFor = (level, height) => AIR.slice(1, clamp(Math.round(level), 0, NAME_LEVELS - 1) + 1).map((f) => f * height);

const DIRS = Array.from({ length: ANGLES }, (_, k) => {
  const a = (k * 2 * Math.PI) / ANGLES;
  return [Math.sin(a), -Math.cos(a)]; // k = 0 is straight up
});

/** Things by the horizontal bands they lie in, so a small box is tested against its own rows only (exact, not coarse). */
class Bands {
  constructor(height, step = 32) {
    this.step = step;
    this.rows = Array.from({ length: Math.max(1, Math.ceil(height / step)) }, () => []);
  }

  row(y) {
    return Math.max(0, Math.min(this.rows.length - 1, Math.floor(y / this.step)));
  }

  add(item, y0, y1) {
    for (let r = this.row(y0); r <= this.row(y1); r += 1) this.rows[r].push(item);
  }

  some(y0, y1, test) {
    const last = this.row(y1);
    for (let r = this.row(y0); r <= last; r += 1) {
      const row = this.rows[r];
      for (let k = 0; k < row.length; k += 1) if (test(row[k])) return true;
    }
    return false;
  }
}

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const sameNumbers = (a, b) => a.length === b.length && a.every((v, i) => v === b[i]);

const boxInDisc = (x, y, w, h, d, margin = 0) => {
  const dx = Math.max(x - d.x, 0, d.x - (x + w));
  const dy = Math.max(y - d.y, 0, d.y - (y + h));
  const r = Math.max(0, d.r + margin);
  return dx * dx + dy * dy < r * r;
};

/** Whether the segment from (x1, y1) to (x2, y2) touches a box (slab test). */
const segmentInBox = (x1, y1, x2, y2, b) => {
  let t0 = 0;
  let t1 = 1;
  const dx = x2 - x1;
  const dy = y2 - y1;
  for (const [p, d, lo, hi] of [
    [x1, dx, b.x, b.x + b.w],
    [y1, dy, b.y, b.y + b.h],
  ]) {
    if (Math.abs(d) < 1e-9) {
      if (p < lo || p > hi) return false;
      continue;
    }
    const a = (lo - p) / d;
    const c = (hi - p) / d;
    t0 = Math.max(t0, Math.min(a, c));
    t1 = Math.min(t1, Math.max(a, c));
    if (t0 > t1) return false;
  }
  return true;
};

const side = (ax, ay, bx, by, px, py) => (bx - ax) * (py - ay) - (by - ay) * (px - ax);
const segmentsCross = (a, b) =>
  side(a.x1, a.y1, a.x2, a.y2, b.x1, b.y1) * side(a.x1, a.y1, a.x2, a.y2, b.x2, b.y2) < 0 &&
  side(b.x1, b.y1, b.x2, b.y2, a.x1, a.y1) * side(b.x1, b.y1, b.x2, b.y2, a.x2, a.y2) < 0;

/**
 * Where the cloud names go. Pure: boxes and discs in, spots out; all in CSS px of the layer.
 *
 * The name with `focus` goes first, wherever it finds room at home (in a colour too), or aside with a line when `lines`
 * allows. Then the names with `hold` keep their spot, home or not, as long as no box covers it and their home keeps
 * HOLD_AIR of the last distance to the names before them, also when it drifts into a colour: the layer sets `hold`
 * while the view moves, so a name then goes when it has to, not whenever it could. The others go in one pass per
 * distance in `airs` (the slider's level, airsFor()), each in the given order: a name whose home is at least that far
 * from the home of every name placed so far takes its home spot when that is free (ROOM px around a new name) and
 * clear of the other clouds' colour (without `lines` the point it sits above out of their CORE, with `lines` the whole
 * label out of their disc), its old spot first. With `lines`, the names left without room then take the cheapest spot
 * on rings around their own cloud (see the costs above), with a leader line.
 *
 * @param {object} o
 * @param {{ w: number, h: number, home: { x: number, y: number }, cloud?: number, target: { x: number, y: number },
 *   r?: number, slot?: number, hold?: boolean, focus?: boolean }[]} o.labels  in order of importance. `home`: the
 *   point the label sits above; `target` and `r`: its cloud on screen; `cloud`: that cloud's index in `clouds`; `slot`:
 *   the slot of the previous frame, null for a new label
 * @param {{ x: number, y: number, r: number }[]} o.clouds  the discs of colour
 * @param {{ x: number, y: number, w: number, h: number }[]} o.blocked  boxes no label may touch
 * @param {number} o.width
 * @param {number} o.height
 * @param {number[]} [o.airs]  px between the homes of two names, one pass each, widest first; empty: only the focus
 * @param {boolean} [o.lines]  whether a name without room at home may move aside with a leader line
 * @returns {({ x: number, y: number, slot: number, inColour: boolean,
 *   line: { x1: number, y1: number, x2: number, y2: number } | null } | null)[]}  per label; null: not shown
 */
export function placeLabels({ labels, clouds, blocked, width, height, airs = [0], lines = false }) {
  const placed = new Bands(height);
  for (const b of blocked) placed.add(b, b.y, b.y + b.h);
  const discs = new Bands(height);
  clouds.forEach((d, index) => discs.add({ x: d.x, y: d.y, r: d.r, index }, d.y - d.r - SLACK, d.y + d.r + SLACK));
  const named = []; // the boxes of the names only: what a leader line should not cross
  const drawn = []; // the leader lines
  const homesTaken = []; // the home points of the names shown: what the slider's distance is measured from
  const out = labels.map(() => null);
  const colourCost = COLOUR * height;
  const reach = REACH * height;

  const free = (x, y, w, h, pad = PAD) => {
    if (x < 0 || y < 0 || x + w > width || y + h > height) return false;
    return !placed.some(y - pad, y + h + pad, (b) => x < b.x + b.w + pad && x + w + pad > b.x && y < b.y + b.h + pad && y + h + pad > b.y);
  };
  const coloured = (a, x, y, margin = 0) => discs.some(y, y + a.h, (d) => d.index !== a.cloud && boxInDisc(x, y, a.w, a.h, d, margin));
  /** Without lines: whether the point `a` sits above lies in the CORE of another cloud's colour. */
  const inCore = (a, margin = 0) =>
    discs.some(a.home.y, a.home.y, (d) => d.index !== a.cloud && boxInDisc(a.home.x, a.home.y, 0, 0, { x: d.x, y: d.y, r: CORE * d.r }, margin));
  const onScreen = (p) => p.x >= 0 && p.y >= 0 && p.x <= width && p.y <= height;
  const spaced = (a, air) => air <= 0 || homesTaken.every((p) => Math.hypot(p.x - a.home.x, p.y - a.home.y) >= air);
  const take = (i, spot) => {
    out[i] = spot;
    const box = { x: spot.x, y: spot.y, w: labels[i].w, h: labels[i].h };
    placed.add(box, box.y, box.y + box.h);
    named.push(box);
    homesTaken.push(labels[i].home);
    if (spot.line) drawn.push(spot.line);
  };
  /** The home spots of `a`: [x, y, slot], the one right above the cloud first. */
  const homes = (a) => {
    const [x, y] = SIDES.above(a.home, a.w, a.h);
    return LIFT.map((f, k) => [x, y - Math.round(a.h * f), HOME - k]);
  };

  // A cloud that fills the view (zoomed in on it) counts as a smaller one, so its name lands inside it.
  const radiusOf = (a) => Math.min(a.r || 0, 0.3 * Math.min(width, height));
  /** Spot `slot` (ring × ANGLES + direction) around the cloud of `a`. */
  const spotOf = (a, slot) => {
    const [ux, uy] = DIRS[slot % ANGLES];
    const r = radiusOf(a) + RINGS[Math.floor(slot / ANGLES)];
    return { x: a.target.x + ux * (r + a.w / 2) - a.w / 2, y: a.target.y + uy * (r + a.h / 2) - a.h / 2, slot, inColour: false, line: null };
  };
  /**
   * The leader line from the point of the label nearest to the cloud to inside its own cloud; to its middle when
   * another cloud covers that, so the dot marks the right one.
   */
  const covered = new Map();
  const lineOf = (a, spot) => {
    const { x: cx, y: cy } = a.target;
    if (!covered.has(a)) covered.set(a, discs.some(cy, cy, (d) => d.index !== a.cloud && boxInDisc(cx, cy, 0, 0, d)));
    const x1 = clamp(cx, spot.x, spot.x + a.w);
    const y1 = clamp(cy, spot.y, spot.y + a.h);
    const d = Math.hypot(cx - x1, cy - y1) || 1;
    const keep = Math.min(covered.get(a) ? 0 : 0.55 * radiusOf(a), d) / d;
    return { x1, y1, x2: cx + (x1 - cx) * keep, y2: cy + (y1 - cy) * keep };
  };

  const isHome = (slot) => slot !== null && slot <= HOME;
  /**
   * The home spot of `a` that is free and clear of the other clouds' colour: the one it had first (it may slip SLACK
   * px into a colour or up against another name before it leaves it), then the others from the lowest. Null: none.
   */
  const atHome = (a, colourToo = false) => {
    const list = homes(a);
    const had = isHome(a.slot ?? null) ? HOME - a.slot : -1;
    const order = had >= 0 ? [had, ...LIFT.keys()].filter((k, j) => j === 0 || k !== had) : [...LIFT.keys()];
    for (const k of order) {
      const [x, y, slot] = list[k];
      const kept = k === had;
      if (!free(x, y, a.w, a.h, kept ? 0 : ROOM)) continue;
      const inColour = lines ? coloured(a, x, y, kept ? -SLACK : 0) : inCore(a, kept ? -SLACK : 0);
      if (!inColour || colourToo) return { x, y, slot, inColour, line: null };
    }
    return null;
  };
  /** The cheapest spot for `a` on the rings around its cloud (its home in a colour counts too), or null. */
  const aside = (a) => {
    const slot = a.slot ?? null;
    const home = isHome(slot) ? homes(a)[HOME - slot] : null;
    const was = slot === null ? null : home ? { x: home[0], y: home[1] } : spotOf(a, slot);
    const travel = (x, y) => (was ? TRAVEL * Math.hypot(x - was.x, y - was.y) : 0);
    let best = null;
    let bestCost = Infinity;
    const at = homes(a).find(([x, y]) => free(x, y, a.w, a.h));
    if (at) {
      const inColour = coloured(a, at[0], at[1]);
      best = { x: at[0], y: at[1], slot: at[2], inColour, line: null };
      bestCost = (inColour ? colourCost : SLACK) + travel(at[0], at[1]); // clear, but not by the margin yet
    }
    const attempt = (slot, stay = false) => {
      let cost = RINGS[Math.floor(slot / ANGLES)] + (DOWNWARD * (1 + DIRS[slot % ANGLES][1])) / 2 - (stay ? STAY : 0);
      if (cost >= bestCost) return;
      const spot = spotOf(a, slot);
      cost += travel(spot.x, spot.y);
      if (cost >= bestCost) return;
      if (!free(spot.x, spot.y, a.w, a.h, stay ? 0 : PAD)) return;
      spot.inColour = coloured(a, spot.x, spot.y, stay ? -SLACK : 0);
      if (spot.inColour) cost += colourCost;
      if (cost >= bestCost) return;
      const line = lineOf(a, spot);
      const box = { x: spot.x, y: spot.y, w: a.w, h: a.h };
      for (const b of named) if (segmentInBox(line.x1, line.y1, line.x2, line.y2, b)) cost += OVER_LABEL;
      for (const l of drawn) {
        if (segmentsCross(line, l)) cost += CROSSING;
        if (segmentInBox(l.x1, l.y1, l.x2, l.y2, box)) cost += OVER_LABEL;
      }
      if (cost >= bestCost) return;
      bestCost = cost;
      best = spot;
      best.line = line;
    };
    if (onScreen(a.target)) {
      if (was && !isHome(a.slot)) attempt(a.slot, true);
      for (let ring = 0; ring < RINGS.length; ring += 1) {
        if (RINGS[ring] > reach || RINGS[ring] >= bestCost) break;
        for (let k = 0; k < ANGLES; k += 1) attempt(ring * ANGLES + k);
      }
    }
    return best;
  };

  let rest = labels.map((_, i) => i);
  // 1. The name under the pointer.
  rest = rest.filter((i) => {
    const a = labels[i];
    if (!a.focus) return true;
    const at = atHome(a, true) || (lines ? aside(a) : null);
    if (at) take(i, at);
    return false;
  });

  // 2. The names that hold on to their spot, home or (with lines) aside.
  const holdAir = HOLD_AIR * (airs.length ? airs[airs.length - 1] : Infinity);
  rest = rest.filter((i) => {
    const a = labels[i];
    const slot = a.slot ?? null;
    if (!a.hold || slot === null || !airs.length || !spaced(a, holdAir)) return true;
    let spot;
    if (isHome(slot)) {
      const [x, y] = homes(a)[HOME - slot];
      spot = { x, y, slot, inColour: false, line: null };
    } else {
      if (!lines || !onScreen(a.target)) return true;
      spot = spotOf(a, slot);
    }
    if (!free(spot.x, spot.y, a.w, a.h, 0)) return true;
    spot.inColour = coloured(a, spot.x, spot.y, -SLACK);
    if (!isHome(slot)) spot.line = lineOf(a, spot);
    take(i, spot);
    return false;
  });

  // 3. One pass per distance: home where there is room, then (with lines) aside. A name with no room is out: there is
  // less room in every later pass.
  for (const air of airs) {
    const wait = [];
    const far = [];
    for (const i of rest) {
      const a = labels[i];
      // A name that shows and looks around needs only the holding distance, as one that holds on.
      if (!spaced(a, (a.slot ?? null) === null ? air : HOLD_AIR * air)) wait.push(i);
      else {
        const at = atHome(a);
        if (at) take(i, at);
        else if (lines) far.push(i);
      }
    }
    for (const i of far) {
      if (!spaced(labels[i], air)) wait.push(i);
      else {
        const at = aside(labels[i]);
        if (at) take(i, at);
      }
    }
    rest = wait.sort((x, y) => x - y);
  }
  return out;
}

// Where a label of w × h goes for a side, relative to the anchor's screen point.
const SIDES = {
  above: (p, w, h) => [p.x - w / 2, p.y - h - GAP],
  right: (p, w, h) => [p.x + SIDE_GAP, p.y - h / 2],
  left: (p, w, h) => [p.x - w - SIDE_GAP, p.y - h / 2],
};
// The side each `align` puts its label on (the only one it tries).
const SIDE_OF = { center: 'above', right: 'left', left: 'right' };
// The other side, for a margin label the scene says is mirrored now (the scene's projectAnchors() `flip`).
const OTHER_SIDE = { left: 'right', right: 'left' };
const OTHER_ALIGN = { left: 'right', right: 'left' };

/**
 * How many stars each value shows now, for setCounts().
 * @param {string[]} keys
 * @param {ArrayLike<number>} index  per star its value's place in `keys`; any other number (no value) counts nowhere
 * @param {ArrayLike<number>} mask  per star 1 when it shows
 * @returns {Map<string, number>}
 */
export function countsByKey(keys, index, mask) {
  const counts = new Array(keys.length).fill(0);
  for (let i = 0; i < index.length; i += 1) if (mask[i] && index[i] < keys.length) counts[index[i]] += 1;
  return new Map(keys.map((key, k) => [key, counts[k]]));
}

export class LabelLayer {
  /** @param {HTMLElement} root  an absolutely positioned layer over the canvas */
  constructor(root) {
    this.root = root;
    this.anchors = []; // { key, el, nameEl, countEl, w, h, rank, align, side, clip }
    this.anchorOrder = []; // the anchors, largest cluster first
    this.guides = []; // { el, w, h }
    this.level = DEFAULT_NAMES; // the slider "Names" (setNames)
    this.lines = false; // whether a name without room may move aside with a leader line (setNames)
    this.focus = null; // the key of the cloud under the pointer (setFocus)
    this.last = null; // the last view placed and its answer (spotsFor)
    this.clock = () => performance.now(); // ms; a test sets its own
    this.movedAt = 0; // when the view last changed
    this.unsettled = false; // the view moved since every name last looked for its best spot
    this.flying = false; // the scene's camera was on its way in the last frame
    this.showAnchors = true;
    this.showCounts = false;
    this.blocked = []; // screen boxes covered by the panel, legend, histogram, detail panel
    // The hover card is a sibling of this layer in the stage; it is found when a frame needs it.
    this.tipHost = root.parentElement;
  }

  /** The hover card's box now, in the layer's px, or null when no card shows. */
  tipBox() {
    const tip = this.tipHost && this.tipHost.querySelector(':scope > .tooltip');
    if (!tip) return null;
    const r = tip.getBoundingClientRect();
    const base = this.root.getBoundingClientRect();
    return { x: r.left - base.left, y: r.top - base.top, w: r.width, h: r.height };
  }

  /**
   * The labels to show.
   * @param {{ key: string, label: string, count: number, align?: 'center'|'left'|'right', hideLabel?: boolean,
   *   center?: number[], radius?: number, glow?: boolean }[]} anchors  in any order; a `glow` anchor is a cloud of
   *   colour around `center` (contracts.md §6.2)
   * @param {{ text: string, align?: 'left'|'right' }[]} guideLabels  in the order of
   *   scene.projectGuideLabels(); 'right' ends the label at its point, 'left' starts it there
   */
  setItems(anchors, guideLabels) {
    this.clear();
    this.last = null;
    this.unsettled = false;
    const shown = (anchors || []).filter((a) => a && !a.hideLabel);
    const order = shown
      .map((a, i) => ({ a, i }))
      .sort((x, y) => (y.a.count || 0) - (x.a.count || 0) || x.i - y.i);
    const rank = new Map(order.map((o, r) => [o.i, r]));
    this.anchors = shown.map((a, i) => {
      const align = SIDE_OF[a.align] ? a.align : 'center';
      const el = document.createElement('div');
      el.className = `label-anchor label-${align}`;
      const nameEl = document.createElement('span');
      nameEl.textContent = a.label;
      const countEl = document.createElement('span');
      countEl.className = 'label-count';
      el.append(nameEl, countEl);
      this.root.appendChild(el);
      return {
        key: a.key,
        glow: Boolean(a.glow && a.radius > 0 && a.count > 0),
        center: a.center || a.pos,
        radius: a.radius || 0,
        slot: null,
        lookAt: 0, // when it may look for a better spot
        inColour: false, // whether it lies in another cloud's colour
        shown: null, // { slot, dx, dy }: where it is drawn, from its cloud's middle
        box: null, // { x, y, w, h }: current drawn box for hitTest(), null when hidden
        glide: null, // { dx, dy, at }: where it glides from, and since when
        line: null,
        el,
        nameEl,
        countEl,
        count: a.count || 0,
        w: 0,
        h: 0,
        rank: rank.get(i),
        align,
        side: SIDE_OF[align],
        clip: 0,
      };
    });
    this.anchorOrder = [...this.anchors].sort((x, y) => x.rank - y.rank);
    this.guides = (guideLabels || []).map((g) => {
      const el = document.createElement('div');
      el.className = 'label-guide';
      el.textContent = g.text;
      this.root.appendChild(el);
      return { el, w: 0, h: 0, align: g.align };
    });
    this.measured = false;
    this.applyCounts();
  }

  /**
   * How many stars each anchor shows now: `counts` maps an anchor key to that number (countsByKey), null for all of
   * them. `show` writes the numbers next to the names. Either way an anchor at 0 (hidden in the legend) loses its
   * name.
   */
  setCounts(show, counts) {
    const texts = show || this.showCounts;
    this.showCounts = show;
    this.counts = counts || null;
    this.applyCounts();
    if (texts) this.measured = false;
  }

  /**
   * How many cloud names show: `level` from 0 (none) to NAME_LEVELS − 1 (every name with room), and whether a name
   * without room at its cloud may move aside with a leader line. The names are placed afresh, so the view follows the
   * slider while it is dragged.
   */
  setNames(level, lines) {
    const next = clamp(Math.round(Number.isFinite(level) ? level : DEFAULT_NAMES), 0, NAME_LEVELS - 1);
    // On "None" the switch is disabled in the panel, so it has no effect here either: the pointed-at name gets no line.
    const withLines = Boolean(lines) && next > 0;
    if (next === this.level && withLines === this.lines) return;
    this.level = next;
    this.lines = withLines;
    this.last = null;
    for (const a of this.anchors) a.slot = null;
  }

  /** The key of the cloud under the pointer (a star, a photo or a legend row), or null: its name always shows. */
  setFocus(key) {
    this.focus = key ?? null;
  }

  /**
   * The key of the visible cloud name ('center' anchor) at (x, y) CSS px in the layer, or null.
   * Used by double-click on the canvas so `.labels` can keep `pointer-events: none` and never block wheel or drag.
   */
  hitTest(x, y) {
    if (!this.showAnchors) return null;
    for (const a of this.anchors) {
      if (a.align !== 'center' || !a.box) continue;
      if (x >= a.box.x && x <= a.box.x + a.box.w && y >= a.box.y && y <= a.box.y + a.box.h) return a.key;
    }
    return null;
  }

  /** Boxes ({x, y, w, h} in the layer's px) where no label may go: the HTML on top of the cloud. */
  setBlocked(rects) {
    this.blocked = Array.isArray(rects) ? rects : [];
  }

  setVisible(showAnchors) {
    this.showAnchors = showAnchors;
    this.root.style.display = showAnchors ? '' : 'none';
    this.measured = false; // a hidden layer measures 0 wide
  }

  applyCounts() {
    for (const a of this.anchors) {
      const n = this.counts && this.counts.has(a.key) ? this.counts.get(a.key) : a.count;
      a.countEl.textContent = this.showCounts ? number(n) : '';
      a.empty = this.counts ? !n : false;
    }
  }

  measure() {
    for (const a of this.anchors) {
      this.setClip(a, 0); // measure the full text
      this.setWrap(a, false);
    }
    for (const item of [...this.anchors, ...this.guides]) {
      item.w = item.el.offsetWidth;
      item.h = item.el.offsetHeight;
    }
    for (const a of this.anchors) {
      if (a.align !== 'center' || a.w <= MAX_LABEL_W) continue;
      this.setWrap(a, true);
      a.w = a.el.offsetWidth;
      a.h = a.el.offsetHeight;
    }
    this.measured = true;
  }

  /** Place every label from the scene's current camera. Called from onFrame. */
  update(scene) {
    if (!this.showAnchors || !scene) return;
    if (!this.measured) this.measure();
    const width = scene.width;
    const height = scene.height;
    const placed = [...this.blocked];
    // The hovered or selected dot stays visible: no label of its cluster (or any other) covers it.
    const hi = scene.highlighted;
    if (Number.isInteger(hi) && typeof scene.positionOf === 'function') {
      const f = scene.project(scene.positionOf(hi));
      if (f.visible) placed.push({ x: f.x - FOCUS, y: f.y - FOCUS, w: 2 * FOCUS, h: 2 * FOCUS });
    }
    const fits = (x, y, w, h) => {
      if (x < 0 || y < 0 || x + w > width || y + h > height) return false;
      for (const b of placed) {
        if (x < b.x + b.w + PAD && x + w + PAD > b.x && y < b.y + b.h + PAD && y + h + PAD > b.y) return false;
      }
      return true;
    };
    // A margin label shortened to end before whatever is in its row: the width that is free from
    // `edge` (where the label touches its anchor) away from the anchor, or 0 when too little is.
    const clipped = (edge, y, w, h, leftward) => {
      if (y < 0 || y + h > height) return 0;
      let minX = 0;
      let maxX = width;
      for (const b of placed) {
        if (!(y < b.y + b.h + PAD && y + h + PAD > b.y)) continue;
        const bl = b.x - PAD;
        const br = b.x + b.w + PAD;
        if (bl < edge && br > edge) return 0; // something sits on the anchor's own end
        if (leftward && br <= edge) minX = Math.max(minX, br);
        if (!leftward && bl >= edge) maxX = Math.min(maxX, bl);
      }
      const free = leftward ? edge - minX : maxX - edge;
      return free >= Math.min(w, MIN_CLIP) ? Math.min(w, Math.floor(free)) : 0;
    };
    const anchorPos = scene.projectAnchors();
    const byKey = new Map(anchorPos.map((p) => [p.key, p]));
    const tip = this.tipBox();
    this.placeNames(scene, byKey, placed, tip);
    if (tip) placed.push(tip);
    for (const a of this.anchorOrder) {
      if (a.align === 'center') continue;
      const p = byKey.get(a.key);
      let at = null;
      let w = a.w;
      if (p && p.visible && !a.empty) {
        // A row label in a margin: its own side only (the other one once the camera has turned
        // past the side), on its row or nudged a little.
        const to = p.flip ? OTHER_SIDE[a.side] : a.side;
        // A label left of its spot ends there (label-right), also when it is shortened.
        a.el.classList.toggle('label-right', to === 'left');
        a.el.classList.toggle('label-left', to === 'right');
        const [x0, y0] = SIDES[to](p, a.w, a.h);
        const d = Math.round(a.h * NUDGE);
        const ys = [y0, y0 - d, y0 + d];
        for (const y of ys) {
          if (fits(x0, y, a.w, a.h)) {
            at = [x0, y];
            break;
          }
        }
        if (!at) {
          const leftward = to === 'left';
          const edge = leftward ? p.x - SIDE_GAP : p.x + SIDE_GAP;
          for (const y of ys) {
            const cw = clipped(edge, y, a.w, a.h, leftward);
            if (cw) {
              w = cw;
              at = [leftward ? edge - cw : edge, y];
              break;
            }
          }
        }
      }
      if (at) {
        placed.push({ x: at[0], y: at[1], w, h: a.h });
        this.setClip(a, w < a.w ? w : 0);
        a.el.style.transform = `translate(${Math.round(at[0])}px, ${Math.round(at[1])}px)`;
      }
      a.el.style.visibility = at ? 'visible' : 'hidden';
    }
    const guidePos = scene.projectGuideLabels();
    this.guides.forEach((g, k) => {
      const p = guidePos[k];
      // 'right' ends a label a few px before its point and 'left' starts it a few px after, so a
      // label at an arm's tip or a line's start does not touch its first dot.
      const align = p && p.flip ? OTHER_ALIGN[g.align] : g.align;
      const x = p ? p.x - (align === 'right' ? g.w + GUIDE_GAP : align === 'left' ? -GUIDE_GAP : g.w / 2) : 0;
      const y = p ? p.y - g.h / 2 : 0;
      const show = p && p.visible && fits(x, y, g.w, g.h);
      if (show) {
        placed.push({ x, y, w: g.w, h: g.h });
        g.el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
      }
      g.el.style.visibility = show ? 'visible' : 'hidden';
    });
  }

  /**
   * Place the names of the clouds ('center' anchors) and draw their leader lines; adds their boxes to `placed`. A name
   * under the hover card (`tip`) is hidden, not moved: names that jump aside for every hover would be worse.
   */
  placeNames(scene, byKey, placed, tip) {
    const { width, height } = scene;
    const discs = this.discs(scene);
    const clouds = [];
    const names = []; // { a, label }
    const emptied = [];
    for (const a of this.anchorOrder) {
      const d = discs.get(a);
      const filled = this.hasStars(scene, a);
      if (d && filled && !a.empty) clouds.push(d);
      if (a.align !== 'center') continue;
      const p = byKey.get(a.key);
      const target = d || p;
      const inView = Boolean(target) && target.x >= 0 && target.y >= 0 && target.x <= width && target.y <= height;
      if (!p || a.empty || !(p.visible || (d && inView))) {
        this.show(a, null);
      } else if (filled) {
        const label = { w: a.w, h: a.h, home: p, cloud: d ? clouds.length - 1 : -1, target, r: d ? d.r : 0, slot: a.slot };
        label.focus = a.key === this.focus;
        names.push({ a, label });
      } else {
        // A cloud the legend emptied is in nobody's way, and its name only gets its own spot, when that is left.
        emptied.push({ a, label: { w: a.w, h: a.h, home: p, target: OFF_SCREEN, focus: a.key === this.focus } });
      }
    }
    names.push(...emptied);
    const labels = names.map((n) => n.label);
    const now = this.clock();
    const spots = this.spotsFor({ labels, clouds, width, height }, names, placed, scene, now);
    names.forEach(({ a, label }, i) => {
      const spot = spots[i];
      const b = spot && { x: spot.x, y: spot.y, w: a.w, h: a.h };
      // A name left out starts afresh when it comes back: only a name that shows holds on to its spot.
      a.slot = spot ? spot.slot : null;
      if (spot) placed.push(b);
      const under = spot && tip && b.x < tip.x + tip.w + PAD && b.x + b.w + PAD > tip.x && b.y < tip.y + tip.h + PAD && b.y + b.h + PAD > tip.y;
      this.show(a, under ? null : spot, scene, label.target, now);
    });
    // The scene draws only when something changed: ask for the frames a glide or the settling still needs.
    if (this.unsettled || names.some(({ a }) => a.glide)) scene.dirty = true;
  }

  /**
   * placeLabels() for this frame: the spot of every name, null for one that does not show.
   *
   * While the view moves, names hold on to their spots and look for a better one now and then (LOOK_MS, DRIFT_MS).
   * Once it has come to rest (no change for SETTLE_MS, or the camera's flight is over) every name looks once. Unless
   * the person moved the camera they are then placed afresh, as they are when the panels' boxes change, so the same
   * view always gives the same spots. A view that stands still keeps its spots, however many frames it is drawn for.
   */
  spotsFor(view, names, blocked, scene, now) {
    const numbers = (list) => list.flatMap((b) => [b.x, b.y, b.w, b.h]);
    // The panels on their own: `blocked` also holds the box of the highlighted dot, which moves with every hover.
    const panels = numbers(this.blocked);
    const boxes = numbers(blocked);
    const seen = [view.width, view.height];
    for (const d of view.clouds) seen.push(d.x, d.y, d.r);
    for (const a of view.labels) seen.push(a.home.x, a.home.y, a.w, a.h, a.target.x, a.target.y);
    const last = this.last;
    const samePanels = Boolean(last) && sameNumbers(last.panels, panels);
    const moved = !last || !samePanels || !sameNumbers(last.seen, seen);
    const flying = Boolean(scene.camTween);
    const landed = this.flying && !flying;
    this.flying = flying;
    if (moved) this.movedAt = now;
    if (last && moved) this.unsettled = true;
    const rested = !moved && now - this.movedAt >= (scene.reducedMotion ? 0 : SETTLE_MS);
    const settle = this.unsettled && !flying && (landed || rested);
    const focus = this.focus;
    if (!moved && !settle && sameNumbers(last.boxes, boxes) && last.focus === focus) return last.answer;

    const afresh = !scene.userMoved && (settle || !samePanels);
    if (settle || (afresh && !flying && !moved)) this.unsettled = false;
    const was = last ? last.focus : null;
    names.forEach(({ a, label }) => {
      // The name the pointer just left goes back to the rules of the others: it does not hold on to its spot.
      if (afresh || (a.key === was && a.key !== focus)) label.slot = null;
      label.hold = label.slot !== null && !settle && (flying || now < a.lookAt);
      // Spread out, so that after a fresh start the names do not all look in the same frame.
      if (!label.hold) a.lookAt = now + LOOK_MS * (1 + ((a.rank * 0.618) % 1));
    });
    const spots = placeLabels({ ...view, blocked, airs: airsFor(this.level, view.height), lines: this.lines });
    names.forEach(({ a }, i) => {
      const inColour = Boolean(spots[i] && spots[i].inColour);
      // Only on the way in: a name that found no way out of the colour does not search again and again.
      if (inColour && !a.inColour) a.lookAt = Math.min(a.lookAt, now + DRIFT_MS);
      a.inColour = inColour;
    });
    this.last = { panels, boxes, seen, focus, answer: spots };
    return spots;
  }

  /** The disc of colour each cloud covers on screen now ({ x, y, r } in px), for the clouds in front of the camera. */
  discs(scene) {
    const out = new Map();
    if (!scene.camera || typeof scene.project !== 'function') return out; // the still scene of #basis has no clouds
    for (const a of this.anchors) {
      if (!a.glow) continue;
      const c = scene.project(a.center);
      if (!(c.depth > -1 && c.depth < 1)) continue;
      // The camera's own "right", so the radius is measured across the line of sight (project() updated the matrix).
      const m = scene.camera.matrixWorld.elements;
      const e = scene.project([a.center[0] + m[0] * a.radius, a.center[1] + m[1] * a.radius, a.center[2] + m[2] * a.radius]);
      out.set(a, { x: c.x, y: c.y, r: COLOUR_SHARE * Math.hypot(e.x - c.x, e.y - c.y) });
    }
    return out;
  }

  /**
   * Whether the legend's mask leaves any star inside this cloud's sphere. Asked of the scene's point grid, once per
   * mask and layout: setMask() and setTargets() each hand the scene a new array.
   */
  hasStars(scene, a) {
    const { mask, to } = scene;
    if (!a.glow || !mask || !to || typeof scene.gridFor !== 'function' || scene.shown === scene.n) return true;
    if (a.mask !== mask || a.to !== to) {
      a.mask = mask;
      a.to = to;
      a.filled = scene.gridFor(to).anyWithin(...a.center, a.radius * a.radius, mask);
    }
    return a.filled;
  }

  /**
   * Put a cloud's name on its spot with its leader line, or hide both. A name that changed spot glides there, so the
   * eye can follow it; everything is kept from the cloud's middle (`target`), so it moves along with the cloud on the
   * way.
   */
  show(a, spot, scene, target, now) {
    a.el.style.visibility = spot ? 'visible' : 'hidden';
    if (!spot) {
      a.shown = null;
      a.box = null;
      a.glide = null;
      if (a.line) a.line.style.visibility = 'hidden';
      return;
    }
    let dx = spot.x - target.x;
    let dy = spot.y - target.y;
    if (a.shown && a.shown.slot !== spot.slot && !scene.reducedMotion) a.glide = { dx: a.shown.dx, dy: a.shown.dy, at: now };
    if (a.glide) {
      const left = (1 - Math.min(1, (now - a.glide.at) / GLIDE_MS)) ** 3; // ease-out
      dx += (a.glide.dx - dx) * left;
      dy += (a.glide.dy - dy) * left;
      if (!left) a.glide = null;
    }
    a.shown = { slot: spot.slot, dx, dy };
    const x = target.x + dx;
    const y = target.y + dy;
    a.box = { x, y, w: a.w, h: a.h };
    a.el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
    if (!spot.line) {
      if (a.line) a.line.style.visibility = 'hidden';
      return;
    }
    const line = a.glide ? { ...spot.line, x1: clamp(target.x, x, x + a.w), y1: clamp(target.y, y, y + a.h) } : spot.line;
    if (!a.line) a.line = this.makeLine(a, scene);
    const lx = line.x2 - line.x1;
    const ly = line.y2 - line.y1;
    a.line.style.visibility = 'visible';
    a.line.style.width = `${Math.hypot(lx, ly).toFixed(1)}px`;
    a.line.style.transform = `translate(${line.x1.toFixed(1)}px, ${line.y1.toFixed(1)}px) rotate(${Math.atan2(ly, lx).toFixed(4)}rad)`;
  }

  /** A leader line: a thin bar in the cloud's legend colour with a dot at the cloud's end, under every label. */
  makeLine(a, scene) {
    const colours = scene.anchorColors;
    const rgb = colours instanceof Map ? colours.get(a.key) : null;
    const colour = rgb ? cssColor(rgb) : 'var(--c-label-guide)';
    const el = document.createElement('div');
    el.className = 'label-leader';
    const dot = document.createElement('div');
    // The dark edge keeps the line and its dot apart from the stars of the cloud they cross.
    const edge = '0 0 0 1px var(--c-page)';
    Object.assign(el.style, {
      position: 'absolute',
      top: '0',
      left: '0',
      height: '1px',
      transformOrigin: '0 0',
      background: colour,
      boxShadow: edge,
      willChange: 'transform',
    });
    Object.assign(dot.style, {
      position: 'absolute',
      top: `${(1 - DOT) / 2}px`,
      right: `${-DOT / 2}px`,
      width: `${DOT}px`,
      height: `${DOT}px`,
      borderRadius: '50%',
      background: colour,
      boxShadow: edge,
    });
    el.appendChild(dot);
    this.root.insertBefore(el, this.root.firstChild);
    return el;
  }

  /** Let a cloud's name that is too wide wrap to two lines, or undo it. */
  setWrap(a, on) {
    if (Boolean(a.wrapped) === on) return;
    a.wrapped = on;
    Object.assign(a.el.style, on ? { width: 'max-content', maxWidth: `${MAX_LABEL_W}px`, whiteSpace: 'normal' } : { width: '', maxWidth: '', whiteSpace: '' });
    Object.assign(
      a.nameEl.style,
      on
        ? { display: '-webkit-box', webkitBoxOrient: 'vertical', webkitLineClamp: '2', overflow: 'hidden', overflowWrap: 'anywhere' }
        : { display: '', webkitBoxOrient: '', webkitLineClamp: '', overflow: '', overflowWrap: '' },
    );
  }

  /** Shorten a label to `w` px with an ellipsis (label-clip in styles/labels.css), or 0 for its full text. */
  setClip(a, w) {
    if (a.clip === w) return;
    a.clip = w;
    a.el.style.maxWidth = w ? `${w}px` : '';
    a.el.classList.toggle('label-clip', Boolean(w));
  }

  clear() {
    for (const item of [...this.anchors, ...this.guides]) item.el.remove();
    for (const a of this.anchors) if (a.line) a.line.remove();
    this.anchors = [];
    this.anchorOrder = [];
    this.guides = [];
  }
}

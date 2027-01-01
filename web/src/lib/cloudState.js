// The star map's page state: one pure reducer for the form, its axes and options, the archive filter,
// bloom, the scene's frame rate, and what the person points at (hover, selection, emphasis, the legend's mask).
// pages/Cloud.jsx owns the one instance; the panel gets `state` and a dispatch that only passes the public actions.
// The axes and 2D/3D the person picks are kept per form, so switching away and back keeps them, and a form nobody set
// opens in its own defaults (contracts.md §5.7).
//
// The resolved values the panel reads (`dims`, `primary`, `secondary`) are computed after every action from the picks
// and the defaults, so a pick that stops being valid (the `archived` axis once archived photos are hidden again) falls
// back to the default without losing the other picks.
import { DEFAULT_NAMES, NAME_LEVELS } from '../components/labelLayer.js';
import { ORDER_BY, SIZE_BY, availableDimensions, dimension, form, isMuted, minCountFor } from './contracts.js';
import { dimsFor } from './layouts/index.js';
import { colorFor, rampColor } from './palette.js';

/**
 * The actions the panel may dispatch ("dispatch accepts"). Everything else (the frame rate, hover,
 * selection, emphasis, the legend's mask, the snapshot's meta) is set by the page from the scene and the slots.
 */
export const PUBLIC_ACTIONS = Object.freeze([
  'setForm',
  'setDims',
  'setAxis',
  'setOrderBy',
  'setSizeBy',
  'setShowArchived',
  'setBloom',
  'setNames',
  'setLines',
  'setTurn',
  'setZoom',
  'setBrightness',
  'setStarSize',
  'setPhotoShow',
  'setPhotoSize',
  'resetDisplay',
]);

/**
 * The view sliders inside the foldable "View" group: integer percentages for brightness, star size and photo
 * size (avoiding float drift in URLs and equality checks), plus 7 levels from late to early for when photos appear.
 */
export const BRIGHTNESS_MIN = 40;
export const BRIGHTNESS_MAX = 240;
export const BRIGHTNESS_STEP = 10;
export const DEFAULT_BRIGHTNESS = 100;

export const STAR_SIZE_MIN = 50;
export const STAR_SIZE_MAX = 220;
export const STAR_SIZE_STEP = 10;
export const DEFAULT_STAR_SIZE = 100;

export const PHOTO_SHOW_SCALES = Object.freeze([0.4, 0.6, 0.8, 1.0, 1.4, 2.0, 2.8]);
export const PHOTO_SHOW_LEVELS = PHOTO_SHOW_SCALES.length;
export const DEFAULT_PHOTO_SHOW = 3;

export const PHOTO_SIZE_MIN = 50;
export const PHOTO_SIZE_MAX = 200;
export const PHOTO_SIZE_STEP = 10;
export const DEFAULT_PHOTO_SIZE = 100;

const isStep = (v, min, max, step) => Number.isInteger(v) && v >= min && v <= max && (v - min) % step === 0;
const parseStep = (raw, min, max, step, fallback) =>
  /^\d+$/.test(raw ?? '') && isStep(Number(raw), min, max, step) ? Number(raw) : fallback;
const isPhotoShowLevel = (v) => Number.isInteger(v) && v >= 0 && v < PHOTO_SHOW_LEVELS;

/** Star brightness multiplier (scene.js options.brightness). */
export const brightnessFactor = (v) =>
  (isStep(v, BRIGHTNESS_MIN, BRIGHTNESS_MAX, BRIGHTNESS_STEP) ? v : DEFAULT_BRIGHTNESS) / 100;

/** Star size multiplier (scene.js options.pointScale). */
export const starSizeFactor = (v) =>
  (isStep(v, STAR_SIZE_MIN, STAR_SIZE_MAX, STAR_SIZE_STEP) ? v : DEFAULT_STAR_SIZE) / 100;

/** Photo appearance threshold multiplier (photoQuads.js tuning.show; higher = sooner). */
export const photoShowFactor = (level) => PHOTO_SHOW_SCALES[isPhotoShowLevel(level) ? level : DEFAULT_PHOTO_SHOW];

/** Photo size multiplier (photoQuads.js tuning.sizeScale). */
export const photoSizeFactor = (v) =>
  (isStep(v, PHOTO_SIZE_MIN, PHOTO_SIZE_MAX, PHOTO_SIZE_STEP) ? v : DEFAULT_PHOTO_SIZE) / 100;

/**
 * The speeds of the slider "Zoom speed": multiplier for the wheel law 0.95^(speed × Δ/100). Level 2 ("Normal", 4.5)
 * takes *Map* from the world view to ≤ 5° wide in 3 strokes of 8 wheel steps on a large and on a small screen. Level 0
 * (0.8) is for trackpads that want finer control.
 */
export const ZOOM_SPEEDS = Object.freeze([0.8, 2.0, 4.5, 6.0, 8.0]);
export const ZOOM_LEVELS = ZOOM_SPEEDS.length;
export const DEFAULT_ZOOM = 2;

const isZoomLevel = (v) => Number.isInteger(v) && v >= 0 && v < ZOOM_LEVELS;

/** The wheel zoom speed multiplier for a slider level (defaults to DEFAULT_ZOOM). */
export const zoomSpeedFor = (level) => ZOOM_SPEEDS[isZoomLevel(level) ? level : DEFAULT_ZOOM];

/**
 * *Clusters* starts by constellation instead of primary person when "Nobody recognized" holds more than this share of
 * the visible points (contracts.md §5.7).
 */
export const NO_PERSON_LIMIT = 0.3;

/** What the state needs to know about the snapshot: see peopleMeta(). */
export const EMPTY_META = Object.freeze({ hasPeople: false, noPersonShare: Object.freeze({ timeline: 1, all: 1 }) });

const FORM_KEYS = new Set(['meaning', 'clusters', 'calendar', 'map']);
const ORDER_IDS = new Set(ORDER_BY.map((o) => o.id));
const SIZE_IDS = new Set(SIZE_BY.map((o) => o.id));
const isLevel = (v) => Number.isInteger(v) && v >= 0 && v < NAME_LEVELS;

/**
 * The snapshot facts the state's defaults depend on, from the columns this thread loaded (snapshot.js): whether it
 * has people at all (contracts.md §8 point 7), and the share of points without a primary person among the timeline
 * photos (archived hidden, the default) and among all of them (archived shown).
 * @param {{ dictionaries?: { people?: object[] } }} manifest
 * @param {{ primaryPerson: Uint16Array, flags: Uint8Array }} columns  points.bin's sections
 */
export function peopleMeta(manifest, columns) {
  const hasPeople = (manifest?.dictionaries?.people?.length ?? 0) > 0;
  const { primaryPerson, flags } = columns;
  let all = 0;
  let none = 0;
  let timeline = 0;
  let timelineNone = 0;
  for (let i = 0; i < primaryPerson.length; i += 1) {
    const nobody = primaryPerson[i] === 0xffff;
    all += 1;
    if (nobody) none += 1;
    // Archived is flag bit 4 (snapshot.md §5, points.js FLAGS).
    if (!(flags[i] & 0x10)) {
      timeline += 1;
      if (nobody) timelineNone += 1;
    }
  }
  return {
    hasPeople,
    noPersonShare: { timeline: timeline ? timelineNone / timeline : 1, all: all ? none / all : 1 },
  };
}

/** The dimension keys the axis pickers offer now (contracts.md §5.2). */
const axisKeys = (meta, showArchived) => new Set(availableDimensions(meta, { showArchived }).map((d) => d.key));

/**
 * A form's own primary axis for this snapshot: its FORMS default, kept to the dimensions on offer, with the 30 %
 * rule for *Clusters*. Only a default: an axis the person picked is never replaced by it.
 */
export function defaultPrimary(formId, meta, showArchived) {
  const ok = axisKeys(meta, showArchived);
  const want = form(formId)?.defaultPrimary ?? 'constellation';
  const share = showArchived ? meta.noPersonShare.all : meta.noPersonShare.timeline;
  if (want === 'primaryPerson' && share > NO_PERSON_LIMIT) return 'constellation';
  return ok.has(want) ? want : 'constellation';
}

/** Fills in `dims`, `primary` and `secondary` from the picks and the defaults. */
function resolve(s) {
  const meta = form(s.form);
  const ok = axisKeys(s.meta, s.showArchived);
  const pick = s.picked.axes[s.form] ?? {};
  // The saved start values sit between the person's picks and the form's own defaults.
  const base = s.base?.axes?.[s.form] ?? {};
  const primary = [pick.primary, base.primary].find((k) => k && ok.has(k)) ?? defaultPrimary(s.form, s.meta, s.showArchived);
  let secondary = null;
  if (meta.axes.includes('secondary')) {
    let want = meta.defaultSecondary ?? null;
    if (pick.secondary !== undefined) want = pick.secondary;
    else if (base.secondary !== undefined) want = base.secondary;
    secondary = want && ok.has(want) && want !== primary ? want : null;
  }
  const dims = dimsFor(s.form, s.picked.dims[s.form] ?? s.base?.dims?.[s.form]);
  // The legend's choice belongs to the fold it was made on: the same axis folded the same way.
  const legendKey = `${primary}|${minCountFor(s.form)}`;
  const legendMask = legendKey === s.legendKey ? s.legendMask : null;
  return { ...s, dims, primary, secondary, legendKey, legendMask };
}

/** Whether two states show the same thing (the reducer returns the old object then, so React skips a render). */
function same(a, b) {
  for (const k of Object.keys(b)) if (a[k] !== b[k]) return false;
  return true;
}

/**
 * The values the page opens with when neither the URL nor the saved settings (lib/settings.js) say otherwise:
 * the built-in defaults. `dims` and `axes` hold only explicit choices per form (a form left out opens in its own
 * defaults); an axis entry is `{ primary?: key, secondary?: key | 'none' }`.
 */
export const DEFAULT_START = Object.freeze({
  form: 'meaning',
  dims: Object.freeze({}),
  axes: Object.freeze({}),
  orderBy: 'date',
  sizeBy: 'uniform',
  showArchived: false,
  // Off by default.
  bloom: false,
  names: DEFAULT_NAMES,
  lines: false,
  turn: true,
  zoom: DEFAULT_ZOOM,
  brightness: DEFAULT_BRIGHTNESS,
  starSize: DEFAULT_STAR_SIZE,
  photoShow: DEFAULT_PHOTO_SHOW,
  photoSize: DEFAULT_PHOTO_SIZE,
});

/** Every key an axis picker can offer on some snapshot (people present, archived shown). */
const ANY_AXIS = axisKeys({ hasPeople: true }, true);

/** Whether a start value is valid, per key of DEFAULT_START (dims and axes are cleaned on their own). */
const START_VALID = {
  form: (v) => FORM_KEYS.has(v) && Boolean(form(v)),
  orderBy: (v) => ORDER_IDS.has(v),
  sizeBy: (v) => SIZE_IDS.has(v),
  showArchived: (v) => typeof v === 'boolean',
  bloom: (v) => typeof v === 'boolean',
  names: isLevel,
  lines: (v) => typeof v === 'boolean',
  turn: (v) => typeof v === 'boolean',
  zoom: isZoomLevel,
  brightness: (v) => isStep(v, BRIGHTNESS_MIN, BRIGHTNESS_MAX, BRIGHTNESS_STEP),
  starSize: (v) => isStep(v, STAR_SIZE_MIN, STAR_SIZE_MAX, STAR_SIZE_STEP),
  photoShow: isPhotoShowLevel,
  photoSize: (v) => isStep(v, PHOTO_SIZE_MIN, PHOTO_SIZE_MAX, PHOTO_SIZE_STEP),
};

const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const canDraw = (formId, d) => (d === 2 && Boolean(form(formId)?.supports2D)) || (d === 3 && Boolean(form(formId)?.supports3D));

/**
 * A valid start object from anything (saved JSON, a partial object, garbage): each value that holds is kept, every
 * other one falls back to DEFAULT_START on its own, so one bad value never costs the rest.
 * @param {unknown} raw
 * @returns {typeof DEFAULT_START}
 */
export function cleanStart(raw) {
  const r = isObject(raw) ? raw : {};
  const out = {};
  for (const [k, valid] of Object.entries(START_VALID)) out[k] = valid(r[k]) ? r[k] : DEFAULT_START[k];
  const dims = {};
  const axes = {};
  for (const f of FORM_KEYS) {
    const d = isObject(r.dims) ? r.dims[f] : undefined;
    if (canDraw(f, d)) dims[f] = d;
    const a = isObject(r.axes) && isObject(r.axes[f]) ? r.axes[f] : null;
    if (!a) continue;
    const pick = {};
    if (ANY_AXIS.has(a.primary)) pick.primary = a.primary;
    if (form(f)?.axes.includes('secondary') && (a.secondary === 'none' || ANY_AXIS.has(a.secondary))) pick.secondary = a.secondary;
    if (Object.keys(pick).length) axes[f] = pick;
  }
  out.dims = dims;
  out.axes = axes;
  return out;
}

/** The per-form layer resolve() reads between the picks and the form defaults; 'none' becomes null as in the URL. */
function baseOf(start) {
  const axes = {};
  for (const [f, a] of Object.entries(start.axes)) {
    axes[f] = { ...a };
    if (a.secondary === 'none') axes[f].secondary = null;
  }
  return { dims: { ...start.dims }, axes };
}

/** A URL flag: '1' on, '0' off, anything else (or nothing) the fallback. */
const flag = (raw, fallback) => (raw === '1' ? true : raw === '0' ? false : fallback);
const digit = (raw, valid, fallback) => (/^\d$/.test(raw ?? '') && valid(Number(raw)) ? Number(raw) : fallback);

/**
 * The state the page opens with: the URL's settings where they are valid (each checked against its own list), else
 * the saved start values (`start`; cleanStart() checks them again), else the built-in defaults. The URL keys are
 * `form`, `dims` (for the starting form only), `by`, `then` (`none` for no second axis), `order`, `size`,
 * plus `archived` and `bloom` (`1` on, `0` off); for the names and the turning `names` (the slider's level),
 * `lines` and `turn` (`1`/`0`); for the wheel speed `zoom` (the slider's level); and for the view sliders
 * `brightness`, `starSize`, `photoShow` and `photoSize`. Older addresses only ever wrote `archived=1`, `bloom=1`,
 * `lines=1` and `turn=0`, which read the same.
 * @param {typeof EMPTY_META} [meta]
 * @param {URLSearchParams | null} [params]
 * @param {Partial<typeof DEFAULT_START> | null} [start]
 */
export function initialState(meta = EMPTY_META, params = null, start = null) {
  const get = (k) => (params && typeof params.get === 'function' ? params.get(k) : null);
  const d = cleanStart(start ?? DEFAULT_START);
  const formId = START_VALID.form(get('form')) ? get('form') : d.form;
  const dims = Number(get('dims'));
  const axes = {};
  const by = get('by');
  const then = get('then');
  if (by) axes.primary = by;
  if (then === 'none') axes.secondary = null;
  else if (then) axes.secondary = then;
  const order = get('order');
  const size = get('size');
  const showArchived = flag(get('archived'), d.showArchived);
  // An axis the URL names must be one an axis picker can offer at all; anything else is left out, so the form's
  // default applies. Whether this snapshot offers it is resolve()'s question, asked again after every action: the
  // page builds this state before the snapshot (and its people) has loaded, so `primaryPerson` from the URL must
  // survive until setMeta says whether there are people.
  const ok = axisKeys({ ...meta, hasPeople: true }, showArchived);
  if (axes.primary && !ok.has(axes.primary)) delete axes.primary;
  if (axes.secondary && !ok.has(axes.secondary)) delete axes.secondary;
  return resolve({
    meta,
    form: formId,
    base: baseOf(d),
    picked: {
      dims: dims === 2 || dims === 3 ? { [formId]: dims } : {},
      axes: Object.keys(axes).length ? { [formId]: axes } : {},
    },
    dims: 3,
    primary: 'constellation',
    secondary: null,
    orderBy: ORDER_IDS.has(order) ? order : d.orderBy,
    // contracts.md §5.8: an unknown size measures 1 but sizes.js would still scale it, so only an
    // id of SIZE_BY gets through.
    sizeBy: SIZE_IDS.has(size) ? size : d.sizeBy,
    showArchived,
    // Only setBloom changes it after the start.
    bloom: flag(get('bloom'), d.bloom),
    // How many cloud names show (the slider "Names", labelLayer.js NAME_LEVELS), whether names may move aside with a
    // leader line ("Lines"), and whether a 3D view turns by itself ("Rotate").
    names: digit(get('names'), isLevel, d.names),
    lines: flag(get('lines'), d.lines),
    turn: flag(get('turn'), d.turn),
    // Wheel zoom speed level (the slider "Zoom speed", ZOOM_SPEEDS).
    zoom: digit(get('zoom'), isZoomLevel, d.zoom),
    // View tuning sliders inside "View".
    brightness: parseStep(get('brightness'), BRIGHTNESS_MIN, BRIGHTNESS_MAX, BRIGHTNESS_STEP, d.brightness),
    starSize: parseStep(get('starSize'), STAR_SIZE_MIN, STAR_SIZE_MAX, STAR_SIZE_STEP, d.starSize),
    photoShow: digit(get('photoShow'), isPhotoShowLevel, d.photoShow),
    photoSize: parseStep(get('photoSize'), PHOTO_SIZE_MIN, PHOTO_SIZE_MAX, PHOTO_SIZE_STEP, d.photoSize),
    // The scene's measured frame rate (onFps), read-only for the panel.
    fps: null,
    hovered: null,
    selected: null,
    emphasis: null,
    legendMask: null,
    legendKey: '',
  });
}

/** The URL value of each plain setting, in the order paramsOf() writes them. */
const URL_VALUES = [
  ['orderBy', 'order', String],
  ['sizeBy', 'size', String],
  ['showArchived', 'archived', (v) => (v ? '1' : '0')],
  ['bloom', 'bloom', (v) => (v ? '1' : '0')],
  ['names', 'names', String],
  ['lines', 'lines', (v) => (v ? '1' : '0')],
  ['turn', 'turn', (v) => (v ? '1' : '0')],
  ['zoom', 'zoom', String],
  ['brightness', 'brightness', String],
  ['starSize', 'starSize', String],
  ['photoShow', 'photoShow', String],
  ['photoSize', 'photoSize', String],
];

/**
 * The URL parameters for a state: only what differs from what a plain address would open with the start values
 * `start` (the saved ones; the built-in defaults when null), so a plain address opens the defaults and a reload
 * keeps the view. The page writes them back with history.replaceState.
 * @param {object} state
 * @param {Partial<typeof DEFAULT_START> | null} [start]
 * @returns {[string, string][]}
 */
export function paramsOf(state, start = null) {
  const d = cleanStart(start ?? DEFAULT_START);
  const out = [];
  if (state.form !== d.form) out.push(['form', state.form]);
  // What a plain address with these start values would resolve to for this form, with the archive filter of now.
  const plain = resolve({ ...state, base: baseOf(d), picked: { dims: {}, axes: {} } });
  const pickedDims = state.picked.dims[state.form];
  if (pickedDims === 2 || pickedDims === 3 || state.dims !== plain.dims) out.push(['dims', String(state.dims)]);
  const pick = state.picked.axes[state.form] ?? {};
  if ((pick.primary && pick.primary === state.primary) || state.primary !== plain.primary) out.push(['by', state.primary]);
  // Like `by`: only a pick that holds now. A pick this snapshot does not offer (yet) would otherwise come back as
  // `none` and replace the person's choice on the next reload.
  const thenHolds = pick.secondary === null || (pick.secondary !== undefined && pick.secondary === state.secondary);
  if ((thenHolds || state.secondary !== plain.secondary) && form(state.form).axes.includes('secondary')) {
    out.push(['then', state.secondary ?? 'none']);
  }
  for (const [k, key, text] of URL_VALUES) if (state[k] !== d[k]) out.push([key, text(state[k])]);
  return out;
}

/**
 * The start values that open the page as it looks now ("Use current view"). The current form keeps
 * what is drawn (an axis that is the form's own default stays "Defaults", so the 30 % rule keeps working); the other
 * forms keep what the person picked this session over the start values `start`.
 * @param {object} state
 * @param {Partial<typeof DEFAULT_START> | null} [start]
 * @returns {typeof DEFAULT_START}
 */
export function startOf(state, start = null) {
  const d = cleanStart(start ?? DEFAULT_START);
  const dims = { ...d.dims };
  const axes = {};
  for (const f of FORM_KEYS) {
    const picked = state.picked.dims[f];
    if (picked === 2 || picked === 3) dims[f] = picked;
    const a = { ...(d.axes[f] ?? {}) };
    const p = state.picked.axes[f] ?? {};
    if (p.primary) a.primary = p.primary;
    if (p.secondary !== undefined) a.secondary = p.secondary ?? 'none';
    if (Object.keys(a).length) axes[f] = a;
  }
  dims[state.form] = state.dims;
  // A form's own default needs no entry: the start then follows the form, and a default view stays "Defaults".
  for (const f of Object.keys(dims)) if (dims[f] === dimsFor(f, undefined)) delete dims[f];
  const now = {};
  if (state.primary !== defaultPrimary(state.form, state.meta, state.showArchived)) now.primary = state.primary;
  if (form(state.form).axes.includes('secondary')) now.secondary = state.secondary ?? 'none';
  if (Object.keys(now).length) axes[state.form] = now;
  else delete axes[state.form];
  const out = { form: state.form, dims, axes };
  for (const [k] of URL_VALUES) out[k] = state[k];
  return cleanStart(out);
}

const isIndex = (i) => Number.isInteger(i) && i >= 0;

/**
 * The page's reducer. Public actions (PUBLIC_ACTIONS):
 *   { type: 'setForm', form }                     a FORMS id
 *   { type: 'setDims', dims }                     2 or 3; ignored where the form does not support it (Map: 3)
 *   { type: 'setAxis', axis, value }              axis 'primary' or 'secondary'; value a key availableDimensions()
 *                                                 offers, or null for no second axis
 *   { type: 'setOrderBy', orderBy }               an ORDER_BY id
 *   { type: 'setSizeBy', sizeBy }                 a SIZE_BY id
 *   { type: 'setShowArchived', showArchived }     boolean
 *   { type: 'setBloom', bloom }                   boolean
 *   { type: 'setNames', names }                   a level, 0 (none) to NAME_LEVELS − 1 (all)
 *   { type: 'setLines', lines }                   boolean
 *   { type: 'setTurn', turn }                     boolean
 *   { type: 'setZoom', zoom }                     a level, 0 (slowest) to ZOOM_LEVELS − 1 (fastest)
 *   { type: 'setBrightness', brightness }         integer percent in [BRIGHTNESS_MIN, BRIGHTNESS_MAX]
 *   { type: 'setStarSize', starSize }             integer percent in [STAR_SIZE_MIN, STAR_SIZE_MAX]
 *   { type: 'setPhotoShow', photoShow }           a level, 0 (latest) to PHOTO_SHOW_LEVELS − 1 (earliest)
 *   { type: 'setPhotoSize', photoSize }           integer percent in [PHOTO_SIZE_MIN, PHOTO_SIZE_MAX]
 *   { type: 'resetDisplay' }                      resets the four view sliders to their defaults
 * The page's own actions:
 *   { type: 'setMeta', meta }                     peopleMeta() of a new snapshot
 *   { type: 'fps', fps }                          the scene's frame rate (number or null)
 *   { type: 'hover', index, at }                  index or null; at { x, y } CSS px
 *   { type: 'select', index }                     index or null
 *   { type: 'emphasis', indices, fit, owner }     indices (array-like) or null; owner: the slot that asks ('search',
 *                                                 'detail') or null. The last action owns the highlight: null from
 *                                                 another owner leaves it alone
 *   { type: 'legendMask', mask }                  Uint8Array of n (1 = shown) or null
 *   { type: 'escape' }                            clears the selection and the emphasis
 * A value outside its list is ignored: the state stays the same object.
 */
export function cloudReducer(state, action) {
  const a = action ?? {};
  let next = state;
  switch (a.type) {
    case 'setForm':
      if (FORM_KEYS.has(a.form) && form(a.form)) next = { ...state, form: a.form };
      break;
    case 'setDims': {
      const meta = form(state.form);
      const okDims = (a.dims === 2 && meta.supports2D) || (a.dims === 3 && meta.supports3D);
      if (okDims) next = { ...state, picked: { ...state.picked, dims: { ...state.picked.dims, [state.form]: a.dims } } };
      break;
    }
    case 'setAxis': {
      const ok = axisKeys(state.meta, state.showArchived);
      const two = form(state.form).axes.includes('secondary');
      // Only the axis the person set is stored as picked: the other one keeps following its default (the 30 % rule
      // for Clusters' first axis), unless picking this one clears it.
      const pick = { ...(state.picked.axes[state.form] ?? {}) };
      if (a.axis === 'primary' && typeof a.value === 'string' && ok.has(a.value)) {
        pick.primary = a.value;
        if (two && state.secondary === a.value) pick.secondary = null;
      } else if (a.axis === 'secondary' && two) {
        if (a.value === null || a.value === '' || a.value === 'none') pick.secondary = null;
        else if (typeof a.value === 'string' && ok.has(a.value)) pick.secondary = a.value === state.primary ? null : a.value;
        else break;
      } else {
        break;
      }
      next = { ...state, picked: { ...state.picked, axes: { ...state.picked.axes, [state.form]: pick } } };
      break;
    }
    case 'setOrderBy':
      if (ORDER_IDS.has(a.orderBy)) next = { ...state, orderBy: a.orderBy };
      break;
    case 'setSizeBy':
      if (SIZE_IDS.has(a.sizeBy)) next = { ...state, sizeBy: a.sizeBy };
      break;
    case 'setShowArchived':
      if (typeof a.showArchived === 'boolean') next = { ...state, showArchived: a.showArchived };
      break;
    case 'setBloom':
      if (typeof a.bloom === 'boolean') next = { ...state, bloom: a.bloom };
      break;
    case 'setNames':
      if (isLevel(a.names)) next = { ...state, names: a.names };
      break;
    case 'setLines':
      if (typeof a.lines === 'boolean') next = { ...state, lines: a.lines };
      break;
    case 'setTurn':
      if (typeof a.turn === 'boolean') next = { ...state, turn: a.turn };
      break;
    case 'setZoom':
      if (isZoomLevel(a.zoom)) next = { ...state, zoom: a.zoom };
      break;
    case 'setBrightness':
      if (isStep(a.brightness, BRIGHTNESS_MIN, BRIGHTNESS_MAX, BRIGHTNESS_STEP)) next = { ...state, brightness: a.brightness };
      break;
    case 'setStarSize':
      if (isStep(a.starSize, STAR_SIZE_MIN, STAR_SIZE_MAX, STAR_SIZE_STEP)) next = { ...state, starSize: a.starSize };
      break;
    case 'setPhotoShow':
      if (isPhotoShowLevel(a.photoShow)) next = { ...state, photoShow: a.photoShow };
      break;
    case 'setPhotoSize':
      if (isStep(a.photoSize, PHOTO_SIZE_MIN, PHOTO_SIZE_MAX, PHOTO_SIZE_STEP)) next = { ...state, photoSize: a.photoSize };
      break;
    case 'resetDisplay':
      next = {
        ...state,
        brightness: DEFAULT_BRIGHTNESS,
        starSize: DEFAULT_STAR_SIZE,
        photoShow: DEFAULT_PHOTO_SHOW,
        photoSize: DEFAULT_PHOTO_SIZE,
      };
      break;
    case 'setMeta':
      if (a.meta && a.meta.noPersonShare) next = { ...state, meta: a.meta };
      break;
    case 'fps': {
      // Whole frames: the counter shows no decimals, and the page renders only when the number changes.
      const fps = Number.isFinite(a.fps) ? Math.round(a.fps) : null;
      if (fps !== state.fps) next = { ...state, fps };
      break;
    }
    case 'hover': {
      const hovered = isIndex(a.index) ? { index: a.index, at: a.at ?? null } : null;
      const was = state.hovered;
      const unchanged =
        (was === null && hovered === null) ||
        (was && hovered && was.index === hovered.index && was.at?.x === hovered.at?.x && was.at?.y === hovered.at?.y);
      if (!unchanged) next = { ...state, hovered };
      break;
    }
    case 'select': {
      const selected = isIndex(a.index) ? a.index : null;
      if (selected !== state.selected) next = { ...state, selected };
      break;
    }
    case 'emphasis': {
      const owner = typeof a.owner === 'string' ? a.owner : null;
      if (a.indices === null || a.indices === undefined) {
        // A slot ends only its own highlight: a search that clears must not end the similar photos that replaced it.
        if (state.emphasis !== null && (owner === null || state.emphasis.owner === owner)) next = { ...state, emphasis: null };
      } else if (typeof a.indices.length === 'number') {
        next = { ...state, emphasis: { indices: a.indices, fit: Boolean(a.fit), owner } };
      }
      break;
    }
    case 'legendMask':
      if (a.mask === null || a.mask === undefined) {
        if (state.legendMask !== null) next = { ...state, legendMask: null };
      } else if (a.mask instanceof Uint8Array) {
        next = { ...state, legendMask: a.mask };
      }
      break;
    case 'escape':
      if (state.selected !== null || state.emphasis !== null) next = { ...state, selected: null, emphasis: null };
      break;
    default:
      break;
  }
  if (next === state) return state;
  const out = resolve(next);
  return same(state, out) ? state : out;
}

/** A dispatch that passes only the public actions on (what the panel gets): the frame rate stays read-only. */
export function publicDispatch(dispatch) {
  return (action) => {
    if (action && PUBLIC_ACTIONS.includes(action.type)) dispatch(action);
  };
}

/**
 * Whether `Legend` handed a newer mask to `onMask` in this commit than the page state already carries.
 * `Cloud.jsx` resets `seen` in `useLayoutEffect` before passive effects run (children before parent).
 * @param {{ seen: boolean, mask: Uint8Array | null }} fromLegend
 * @param {Uint8Array | null} stateMask
 */
export function isLegendMaskPending(fromLegend, stateMask) {
  return Boolean(fromLegend?.seen) && fromLegend.mask !== stateMask;
}

/**
 * What `Cloud.jsx` does for the scene and crowd values on a commit:
 * - While the legend's mask is catching up after a layout changed, wait one commit so the scene is fed and reframed
 *   once with the final mask.
 * - When feeding a layout that actually reframes (positions changed, form/dims moved, or Sources rules arrived), that
 *   feed frames the visible stars itself, so a changed crowd mask updates crowd values without scheduling a second
 *   `REFRAME_MS` camera move.
 * - When no feed ran, or a feed skipped `setTargets` for identical positions without reframing, update crowd values
 *   and reframe after `REFRAME_MS`.
 * @param {{ maskPending: boolean, needsFeed: boolean, crowdChanged: boolean, feedReframed?: boolean }} step
 * @returns {{ feed: boolean, crowd: boolean, reframe: boolean }}
 */
export function syncSceneAction({ maskPending, needsFeed, crowdChanged, feedReframed = needsFeed }) {
  if (maskPending) return { feed: false, crowd: false, reframe: false };
  if (needsFeed) return { feed: true, crowd: crowdChanged, reframe: crowdChanged && !feedReframed };
  return { feed: false, crowd: crowdChanged, reframe: crowdChanged };
}

/**
 * The colour of every value of a FoldSummary, in its order: the one rule for the stars, the nebulae and the legend
 * (the legend reads it too, so a value has the same colour everywhere). A ramp along an ordered dimension (time,
 * flags), the palette otherwise, and the muted grey for the sentinels and muted constellations.
 * @param {{ dim: string, values: string[] }} fold
 * @returns {[number, number, number][]}
 */
export function foldPalette(fold) {
  const n = fold.values.length;
  const ordered = Boolean(dimension(fold.dim)?.ordered);
  return fold.values.map((v, i) => {
    if (isMuted(v)) return colorFor(v, i, n, { muted: true });
    return ordered ? rampColor(n > 1 ? i / (n - 1) : 0.5) : colorFor(v, i, n);
  });
}

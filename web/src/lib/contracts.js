// The contracts of the photo cloud, shared by every unit of the front end: the Worker that builds the points, the
// layouts, the scene, and the page with its panel and legend. The spec is docs/specs/contracts.md; this file follows
// it export by export.
//
// Pure on purpose: no DOM, no three.js and no module but i18n.js (contracts.md §2), so the same file runs in the Worker
// and on the main thread. Its one piece of state is the label dictionaries (setDictionaries). Every `label`, `hint` and
// `axisLabels` is a getter that reads the text of the language on screen: read it when you show it.
//
// Dimension VALUES are stable string keys (dictionary keys such as `k:17`, or fixed words such as 'yes'): map keys,
// colour seeds and layout seeds that must not change between snapshots. What a person reads is valueLabel(dim, value).
import { localized, t } from './i18n.js';

// ---------------------------------------------------------------------------------------------
// Fixed values (contracts.md §5.1)
// ---------------------------------------------------------------------------------------------

/** The catch-all value of fold(): every value outside the top N. */
export const OTHER = 'Other';
/** Values for "nothing there". English keys in parentheses; valueLabel() gives the text. */
export const NO_CONSTELLATION = '(no constellation)';
export const NO_PERSON = '(no person)';
export const NO_PLACE = '(no place)';
export const NO_COUNTRY = '(no country)';
export const NO_CAMERA = '(no camera)';

/** The values that mean "nothing" or "the rest": legend last, muted colour. */
export const SENTINELS = new Set([OTHER, NO_CONSTELLATION, NO_PERSON, NO_PLACE, NO_COUNTRY, NO_CAMERA]);

/** The i18n.js key of each sentinel's label. */
const SENTINEL_TEXTS = {
  [OTHER]: 'value.other',
  [NO_CONSTELLATION]: 'value.noConstellation',
  [NO_PERSON]: 'value.noPerson',
  [NO_PLACE]: 'value.noPlace',
  [NO_COUNTRY]: 'value.noCountry',
  [NO_CAMERA]: 'value.noCamera',
};

/** The layouts fit inside a sphere of about this radius (world units). */
export const LAYOUT_RADIUS = 100;
/** The default number of values fold() keeps before OTHER. */
export const DEFAULT_TOP_N = 24;

// ---------------------------------------------------------------------------------------------
// Label dictionaries (contracts.md §5.3): the module's one piece of state
// ---------------------------------------------------------------------------------------------

const DICTIONARY_NAMES = ['constellations', 'people', 'cities', 'countries', 'cameras'];
/** Which dictionary names the values of a dimension. */
const DICTIONARY_OF = {
  constellation: 'constellations',
  primaryPerson: 'people',
  person: 'people',
  city: 'cities',
  country: 'countries',
  camera: 'cameras',
};

/** dictionary name → Map(key → name or null). */
let names = new Map(DICTIONARY_NAMES.map((d) => [d, new Map()]));
/** Constellation keys the manifest marks `muted` (the override file's junk constellations). */
let mutedKeys = new Set();

/**
 * The manifest's dictionaries, for valueLabel() and isMuted(). Each list holds `{ key, name }` in dictionary index
 * order; constellation entries may carry `muted: true`. Every call replaces what an earlier call set, so a key muted
 * in the last snapshot is not muted in the next one unless the manifest says so again.
 * @param {{ constellations?: object[], people?: object[], cities?: object[], countries?: object[],
 *   cameras?: object[] }} dicts
 */
export function setDictionaries(dicts) {
  const nextNames = new Map();
  const nextMuted = new Set();
  for (const d of DICTIONARY_NAMES) {
    const byKey = new Map();
    for (const entry of (dicts && dicts[d]) || []) {
      byKey.set(entry.key, typeof entry.name === 'string' && entry.name !== '' ? entry.name : null);
      if (d === 'constellations' && entry.muted === true) nextMuted.add(entry.key);
    }
    nextNames.set(d, byKey);
  }
  names = nextNames;
  mutedKeys = nextMuted;
}

/**
 * Whether a value takes the muted colour and sits last in a legend: a sentinel, or a constellation the manifest
 * marks `muted`. A muted constellation keeps its name and stays a constellation in every other way (§10 point 1).
 */
export const isMuted = (value) => SENTINELS.has(value) || mutedKeys.has(value);

// ---------------------------------------------------------------------------------------------
// Types (JSDoc; the shapes every unit agrees on: contracts.md §3, §6, §7)
// ---------------------------------------------------------------------------------------------

/**
 * One photo (or one star for a group of exact copies), built by the Worker from the snapshot columns.
 * @typedef {object} Point
 * @property {number} i              point index in the snapshot (api.md §1: the order of ids.bin)
 * @property {string} id             the asset UUID, canonical lower case (from ids.bin)
 * @property {number} date           ms since the epoch: UTC midnight of the photo's local calendar day
 * @property {number} t              0..1, `date` between the first and the last date of the snapshot (0.5 when equal)
 * @property {string} ymd            'YYYY-MM-DD'
 * @property {string} month          'YYYY-MM'
 * @property {string} year           'YYYY'
 * @property {number} weekday        0..6, Monday = 0
 * @property {number} dayOfMonth     1..31
 * @property {string} constellation  the constellation's key, or NO_CONSTELLATION (HDBSCAN noise)
 * @property {number} strength       0..1, how strongly the point belongs to a constellation (snapshot.md §11.3)
 * @property {string} primaryPerson  the primary person's key, or NO_PERSON
 * @property {string[]} people       every person's key, in people.bin order; a shared frozen [] when none
 * @property {string} city           key, or NO_PLACE
 * @property {string} country        key, or NO_COUNTRY
 * @property {string} camera         key, or NO_CAMERA
 * @property {boolean} isVideo
 * @property {boolean} favourite
 * @property {boolean} archived
 * @property {boolean} hasGps
 * @property {boolean} inDuplicateGroup  Immich's duplicateId is set (a flag only)
 * @property {number} copies         ≥ 1: how many exact copies this star stands for (1 = no copy)
 */

/**
 * A way to group points.
 * @typedef {object} Dimension
 * @property {string} key
 * @property {string} label            in the language on screen, shown as is
 * @property {(p: Point) => string} [valueOf]      every dimension but a multi one
 * @property {(p: Point) => string[]} [valuesOf]   multi dimensions only
 * @property {boolean} [multi]         several values per point: a filter, never an axis
 * @property {boolean} [ordered]       natural order (time, flags): never folded
 * @property {(a: string, b: string) => number} [order]
 * @property {boolean} [time]          a calendar dimension
 * @property {false} [fold]            never folded, though ranked by count (constellation)
 */

/**
 * @typedef {object} FormMeta
 * @property {string} id
 * @property {string} label            in the language on screen, like axisLabels and hint
 * @property {('primary'|'secondary')[]} axes
 * @property {string[]} axisLabels     one per axis
 * @property {boolean} supports2D
 * @property {boolean} supports3D
 * @property {string} defaultPrimary   a DIMENSIONS key
 * @property {string} [defaultSecondary]
 * @property {string} shortcut         the key that picks the form ('1'..'9')
 * @property {string} hint             one line on how the form reads
 * @property {2|3} defaultDims         the dims the form opens in when the person has not chosen any
 * @property {number} [maxValues]      the most values of the primary axis the form reads well with: the page folds
 *   with min(topN, maxValues). No v1 form sets it.
 * @property {number} [minCount]       values of the primary axis with fewer points go to OTHER (fold's `minCount`):
 *   a cluster of one or two dots reads as a stray speck. See foldFor().
 * @property {string[]} [axisLabels2D] axisLabels in 2D, when they differ (axisLabelsFor)
 * @property {string} [hint2D]         hint in 2D, when it differs (hintFor)
 */

/**
 * @typedef {object} LayoutOptions
 * @property {Dimension} primary
 * @property {Dimension} [secondary]
 * @property {string} orderBy        an ORDER_BY id
 * @property {string} sizeBy         a SIZE_BY id
 * @property {number} seed
 * @property {2|3} dims
 * @property {number} [fold]         top N for fold() (DEFAULT_TOP_N)
 * @property {number} [minCount]     fold()'s minCount for the primary axis (FormMeta.minCount)
 * @property {Columns} [columns]     coordinate columns, indexed by Point.i
 */

/**
 * Coordinate columns: views on the points.bin sections, read by p.i, never by the position in `points`.
 * @typedef {object} Columns
 * @property {Float32Array} umap2   x, y per point (length n × 2)
 * @property {Float32Array} umap3   x, y, z per point (length n × 3)
 * @property {Float32Array} lat     degrees, NaN without GPS
 * @property {Float32Array} lon     degrees, NaN without GPS
 */

/**
 * @typedef {object} Anchor
 * @property {string} key       the folded value
 * @property {string} label     valueLabel(primary, key)
 * @property {[number, number, number]} pos
 * @property {number} radius
 * @property {number} count
 * @property {'center'|'left'|'right'} [align]  which side of `pos` the label sits on: 'right' = the label ends at
 *   pos (a label left of a line), 'left' = it starts there. Default 'center'.
 * @property {boolean} [hideLabel]  no HTML label (the legend explains the colours); still a nebula
 * @property {[number, number, number]} [center]  the middle of the cluster when `pos` is where its label goes
 *   (clusters: the top of the ball); the nebula is centred here
 * @property {boolean} [glow]       a cluster, not a label spot: the scene may put a nebula behind it
 */

/**
 * A layout: deterministic for the same input and seed, finite, inside ~LAYOUT_RADIUS.
 * @typedef {(points: Point[], opts: LayoutOptions) => {
 *   positions: Float32Array, anchors: Anchor[],
 *   guides?: { lines: Float32Array,
 *     labels: { text: string, pos: [number, number, number], align?: 'left'|'right' }[],
 *     lineKeys?: (string|null)[] } }} Layout
 *   A guide label is centred on pos unless `align` says otherwise (as for an Anchor). `lineKeys`: one value key or
 *   null per guide segment, so the scene can colour a line by its value.
 */

/**
 * @typedef {object} Folded
 * @property {Dimension} dim
 * @property {string[]} values           display order; OTHER last when present
 * @property {Map<string, number>} index value → position in `values`
 * @property {number[]} counts           per value
 * @property {(p: Point) => string} of   the folded value of a point
 * @property {(p: Point) => number} indexOf
 * @property {boolean} folded            whether OTHER took anything
 */

/**
 * What crosses the Worker boundary in place of a Folded (which holds a Map and functions).
 * @typedef {object} FoldSummary
 * @property {string} dim            the dimension key
 * @property {string[]} values       display order, OTHER last when present
 * @property {number[]} counts
 * @property {boolean} folded
 * @property {Uint16Array} valueIndex per point index: the position of its folded value in `values`
 */

// ---------------------------------------------------------------------------------------------
// Dimensions (contracts.md §4, §5.2)
// ---------------------------------------------------------------------------------------------

const byNumber = (a, b) => Number(a) - Number(b);
const byText = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
/** A natural order from a fixed list, so a flag's legend and colours do not swap when the counts change. */
function inOrder(list) {
  const at = new Map(list.map((v, k) => [v, k]));
  return (a, b) => (at.get(a) ?? list.length) - (at.get(b) ?? list.length) || byText(a, b);
}
const yesNo = (flag) => (flag ? 'yes' : 'no');
const NO_PERSON_ONLY = Object.freeze([NO_PERSON]);

/** @type {Dimension[]} */
export const DIMENSIONS = [
  { key: 'constellation', get label() { return t('dim.constellation'); }, valueOf: (p) => p.constellation, fold: false },
  { key: 'primaryPerson', get label() { return t('dim.primaryPerson'); }, valueOf: (p) => p.primaryPerson },
  {
    key: 'person',
    get label() { return t('dim.person'); },
    // A point matches a person filter when any of its people matches; "no person" can be filtered too.
    valuesOf: (p) => (p.people && p.people.length > 0 ? p.people : NO_PERSON_ONLY),
    multi: true,
  },
  { key: 'city', get label() { return t('dim.city'); }, valueOf: (p) => p.city },
  { key: 'country', get label() { return t('dim.country'); }, valueOf: (p) => p.country },
  { key: 'camera', get label() { return t('dim.camera'); }, valueOf: (p) => p.camera },
  { key: 'year', get label() { return t('dim.year'); }, valueOf: (p) => p.year, ordered: true, order: byText, time: true },
  { key: 'month', get label() { return t('dim.month'); }, valueOf: (p) => p.month, ordered: true, order: byText, time: true },
  {
    key: 'weekday',
    get label() { return t('dim.weekday'); },
    valueOf: (p) => String(p.weekday),
    ordered: true,
    order: byNumber,
    time: true,
  },
  {
    key: 'mediaType',
    get label() { return t('dim.mediaType'); },
    valueOf: (p) => (p.isVideo ? 'video' : 'photo'),
    ordered: true,
    order: inOrder(['photo', 'video']),
  },
  {
    key: 'favourite',
    get label() { return t('dim.favourite'); },
    valueOf: (p) => yesNo(p.favourite),
    ordered: true,
    order: inOrder(['yes', 'no']),
  },
  {
    key: 'archived',
    get label() { return t('dim.archived'); },
    valueOf: (p) => yesNo(p.archived),
    ordered: true,
    order: inOrder(['no', 'yes']),
  },
  { key: 'gps', get label() { return t('dim.gps'); }, valueOf: (p) => yesNo(p.hasGps), ordered: true, order: inOrder(['yes', 'no']) },
  {
    key: 'copies',
    get label() { return t('dim.copies'); },
    // 'exact' wins over 'similar' when both hold: the star stands for several identical files.
    valueOf: (p) => (p.copies > 1 ? 'exact' : p.inDuplicateGroup ? 'similar' : 'single'),
    ordered: true,
    order: inOrder(['single', 'similar', 'exact']),
  },
];

const DIMENSION_BY_KEY = new Map(DIMENSIONS.map((d) => [d.key, d]));
/** The Dimension for a key (or the Dimension passed through); undefined for an unknown key. */
export const dimension = (keyOrDim) =>
  typeof keyOrDim === 'string' ? DIMENSION_BY_KEY.get(keyOrDim) : keyOrDim || undefined;

/**
 * The axis dimensions worth offering: never a multi one (`person`, which fold() refuses), no `primaryPerson` when
 * the snapshot has no people, and no `archived` while archived photos are hidden (it would have one value).
 * @param {{ hasPeople: boolean }} meta
 * @param {{ showArchived: boolean }} [filters]
 * @returns {Dimension[]}
 */
export function availableDimensions(meta, { showArchived = false } = {}) {
  return DIMENSIONS.filter(
    (d) =>
      !d.multi &&
      (d.key !== 'primaryPerson' || Boolean(meta && meta.hasPeople)) &&
      (d.key !== 'archived' || Boolean(showArchived)),
  );
}

// ---------------------------------------------------------------------------------------------
// Folding: the top N values of a dimension, the rest in OTHER (contracts.md §5.4)
// ---------------------------------------------------------------------------------------------

/**
 * Fold a dimension to at most `topN` values plus OTHER. An unordered dimension is ranked by count, then by the value
 * text, with the muted values (sentinels, muted constellations) after the real ones; an ordered one (time, flags) is
 * never folded and keeps its natural order. A dimension with `fold: false` (constellation) is ranked like an unordered
 * one but never folded: `topN` and `minCount` do not apply. A multi dimension (person) is no axis and throws.
 * `minCount`: a value with fewer points goes to OTHER too, unless no value reaches it (then nothing is folded for it:
 * one grey ball of everything says less than a few small ones).
 * Legend, colours and layouts all use the folded values.
 * @returns {Folded}
 */
export function fold(points, dimOrKey, topN = DEFAULT_TOP_N, other = OTHER, { minCount = 1 } = {}) {
  const dim = dimension(dimOrKey);
  // Both messages are programming errors for the console, never shown.
  if (!dim) throw new Error(`Unknown dimension: ${dimOrKey}`);
  if (dim.multi) throw new Error(`Not an axis: ${dim.key}`);
  const counts0 = new Map();
  for (const p of points) {
    const v = dim.valueOf(p);
    counts0.set(v, (counts0.get(v) || 0) + 1);
  }
  let values = [...counts0.keys()];
  const keep = new Set(values);
  let folded = false;
  if (dim.ordered) {
    values.sort(dim.order || byText);
  } else {
    values.sort((a, b) => {
      const ma = isMuted(a) ? 1 : 0;
      const mb = isMuted(b) ? 1 : 0;
      if (ma !== mb) return ma - mb;
      return counts0.get(b) - counts0.get(a) || byText(a, b);
    });
    if (dim.fold !== false) {
      const min =
        Number.isFinite(minCount) && minCount > 1 && values.some((v) => counts0.get(v) >= minCount) ? minCount : 1;
      const small = min > 1 && values.some((v) => counts0.get(v) < min);
      if (values.length > topN || small) {
        // The top N by count, whatever they are; then back into display order (muted values last).
        const top = new Set(
          [...values]
            .filter((v) => counts0.get(v) >= min)
            .sort((a, b) => counts0.get(b) - counts0.get(a) || byText(a, b))
            .slice(0, Math.max(0, topN)),
        );
        keep.clear();
        for (const v of values) if (top.has(v) && v !== other) keep.add(v);
        values = values.filter((v) => keep.has(v));
        values.push(other);
        folded = true;
      }
    }
  }
  const index = new Map(values.map((v, k) => [v, k]));
  const counts = values.map(() => 0);
  const of = folded
    ? (p) => {
        const v = dim.valueOf(p);
        return keep.has(v) ? v : other;
      }
    : (p) => dim.valueOf(p);
  for (const p of points) counts[index.get(of(p))] += 1;
  return { dim, values, index, counts, of, indexOf: (p) => index.get(of(p)), folded };
}

/** The `valueIndex` of a point that is not in the folded points (left out of the layout). */
const NOT_IN_FOLD = 0xffff;

/**
 * A Folded in a shape that crosses the Worker boundary (structured clone copies no Map or function).
 * @param {Folded} F
 * @param {Point[]} points  the points F was folded over
 * @param {number} n        the snapshot's point count
 * @returns {FoldSummary}
 */
export function summarizeFold(F, points, n) {
  const valueIndex = new Uint16Array(n).fill(NOT_IN_FOLD);
  for (const p of points) valueIndex[p.i] = F.indexOf(p);
  return { dim: F.dim.key, values: [...F.values], counts: [...F.counts], folded: F.folded, valueIndex };
}

// ---------------------------------------------------------------------------------------------
// What a value reads as (contracts.md §5.5)
// ---------------------------------------------------------------------------------------------

/** The dimensions with fixed values; the text of a value is `value.<dimension>.<value>` in i18n.js. */
const FIXED_VALUES = {
  mediaType: ['photo', 'video'],
  favourite: ['yes', 'no'],
  archived: ['no', 'yes'],
  gps: ['yes', 'no'],
  copies: ['single', 'similar', 'exact'],
};

const weekdayFormat = localized((l) => new Intl.DateTimeFormat(l, { weekday: 'long', timeZone: 'UTC' }));
const monthFormat = localized((l) => new Intl.DateTimeFormat(l, { month: 'short', year: 'numeric', timeZone: 'UTC' }));

/**
 * The text a person reads for `value` of dimension `dimOrKey`. Dictionary values read as the manifest's name
 * (setDictionaries); an unknown key reads as itself.
 */
export function valueLabel(dimOrKey, value) {
  const dim = dimension(dimOrKey);
  const key = dim ? dim.key : String(dimOrKey);
  const v = String(value);
  if (SENTINELS.has(v)) return t(SENTINEL_TEXTS[v]);
  if (Object.hasOwn(FIXED_VALUES, key) && FIXED_VALUES[key].includes(v)) return t(`value.${key}.${v}`);
  if (key === 'weekday') {
    // 1 January 2024 was a Monday, so day n (Monday = 0) is 2024-01-(n+1).
    const n = Number(v);
    if (v !== '' && Number.isInteger(n) && n >= 0 && n <= 6) return weekdayFormat().format(Date.UTC(2024, 0, 1 + n));
  }
  if (key === 'month') {
    const m = /^(\d{4})-(\d{2})$/.exec(v);
    if (m) return monthFormat().format(Date.UTC(Number(m[1]), Number(m[2]) - 1, 15));
  }
  const dict = Object.hasOwn(DICTIONARY_OF, key) ? names.get(DICTIONARY_OF[key]) : null;
  if (dict && dict.has(v)) {
    const name = dict.get(v);
    if (name !== null) return name;
    if (key === 'constellation') {
      // Naming failed for this constellation (snapshot.md §11.4): its number keeps it apart from the others.
      const id = /^k:(.+)$/.exec(v);
      return t('value.unnamedConstellation', { id: id ? id[1] : v });
    }
    if (key === 'primaryPerson' || key === 'person') return t('value.unnamedPerson', { n: 1 });
  }
  return v;
}

// ---------------------------------------------------------------------------------------------
// Forms (the arrangements) and their options (contracts.md §5.7)
// ---------------------------------------------------------------------------------------------

/** @type {FormMeta[]} */
export const FORMS = [
  {
    id: 'meaning',
    get label() { return t('form.meaning'); },
    axes: ['primary'],
    get axisLabels() { return [t('axis.colour')]; },
    supports2D: true,
    supports3D: true,
    defaultPrimary: 'constellation',
    defaultDims: 3,
    shortcut: '1',
    get hint() { return t('form.meaning.hint'); },
  },
  {
    id: 'clusters',
    get label() { return t('form.clusters'); },
    axes: ['primary', 'secondary'],
    get axisLabels() { return [t('axis.clusters'), t('axis.within')]; },
    supports2D: true,
    supports3D: true,
    // The page switches this default to `constellation` when NO_PERSON holds more than 30 % of the visible points
    // (§5.7); an axis the person picked stays.
    defaultPrimary: 'primaryPerson',
    defaultDims: 3,
    minCount: 3,
    shortcut: '2',
    get hint() { return t('form.clusters.hint'); },
  },
  {
    id: 'calendar',
    get label() { return t('form.calendar'); },
    axes: ['primary'],
    get axisLabels() { return [t('axis.colour')]; },
    supports2D: true,
    supports3D: true,
    defaultPrimary: 'constellation',
    defaultDims: 2,
    shortcut: '3',
    get hint() { return t('form.calendar.hint'); },
  },
  {
    id: 'map',
    get label() { return t('form.map'); },
    axes: ['primary'],
    get axisLabels() { return [t('axis.colour')]; },
    supports2D: true,
    // An equirectangular world map is flat.
    supports3D: false,
    defaultPrimary: 'constellation',
    defaultDims: 2,
    shortcut: '4',
    get hint() { return t('form.map.hint'); },
  },
];

const FORM_BY_ID = new Map(FORMS.map((f) => [f.id, f]));
/** The FormMeta for an id; undefined for an unknown one. */
export const form = (id) => FORM_BY_ID.get(id);
/**
 * The top N a form is folded with: `topN` (DEFAULT_TOP_N when not a number), but never more than the form's
 * maxValues. The page folds its legend and colours with the same number.
 */
export function topNFor(formId, topN = DEFAULT_TOP_N) {
  const n = Number.isFinite(topN) ? topN : DEFAULT_TOP_N;
  const max = form(formId)?.maxValues;
  return Number.isFinite(max) ? Math.min(n, max) : n;
}
/** fold()'s minCount for the primary axis of a form (1 = none). */
export const minCountFor = (formId) => form(formId)?.minCount ?? 1;
/**
 * The primary axis folded the way form `formId` folds it (topNFor and minCountFor): the page's legend and colours of
 * the primary axis use this, so they match the layout.
 */
export function foldFor(formId, points, dimOrKey, topN = DEFAULT_TOP_N) {
  return fold(points, dimOrKey, topNFor(formId, topN), OTHER, { minCount: minCountFor(formId) });
}
/** The axis labels of a form in `dims` (2 or 3): axisLabels2D in 2D when the form has them. */
export function axisLabelsFor(formId, dims) {
  const meta = form(formId);
  if (!meta) return [];
  return (dims === 2 && meta.axisLabels2D) || meta.axisLabels;
}
/** The one-line hint of a form in `dims`: hint2D in 2D when the form has one. */
export function hintFor(formId, dims) {
  const meta = form(formId);
  if (!meta) return '';
  return (dims === 2 && meta.hint2D) || meta.hint;
}
/** The form whose shortcut is `key` ('1'..'9'), if any. */
export const formForShortcut = (key) => FORMS.find((f) => f.shortcut === key);

// ---------------------------------------------------------------------------------------------
// Point order (contracts.md §5.6)
// ---------------------------------------------------------------------------------------------

/** How points are ordered inside a cluster, a calendar day or a line. */
export const ORDER_BY = [
  { id: 'date', get label() { return t('order.date'); } },
  { id: 'strength', get label() { return t('order.strength'); } },
  { id: 'random', get label() { return t('order.random'); } },
];

/** Sort comparator for points by an ORDER_BY id; `date` for an unknown id. */
export function pointOrder(orderBy, seed = 1) {
  // In a Clusters ball the most typical photos sit in the middle.
  if (orderBy === 'strength') return (a, b) => b.strength - a.strength || a.i - b.i;
  if (orderBy === 'random') {
    const key = (p) => Math.imul((p.i + 1) ^ seed, 0x9e3779b1) >>> 0;
    return (a, b) => key(a) - key(b) || a.i - b.i;
  }
  // Compares `date`, not `i`: the spec does not require the snapshot in date order. Photos of one day tie and keep
  // their point order, which is the time of day (the snapshot sorts by capture time).
  return (a, b) => a.date - b.date || a.i - b.i;
}

// ---------------------------------------------------------------------------------------------
// Size, filters and the layout check (contracts.md §5.8)
// ---------------------------------------------------------------------------------------------

/** How large a point is drawn. sizeValue() gives the raw measure; sizes.js scales it. */
export const SIZE_BY = [
  { id: 'uniform', get label() { return t('size.uniform'); } },
  { id: 'people', get label() { return t('size.people'); } },
  { id: 'favourite', get label() { return t('size.favourite'); } },
];

/** The size measure of a point for a SIZE_BY id; 1 (uniform) for an unknown id. */
export function sizeValue(p, sizeBy) {
  if (sizeBy === 'people') return Math.log1p(p.people ? p.people.length : 0);
  if (sizeBy === 'favourite') return p.favourite ? 1 : 0;
  return 1;
}

/**
 * The page's filters when it opens: archived photos hidden (they are in the snapshot), no search, no time
 * range.
 */
export const DEFAULT_FILTERS = Object.freeze({ showArchived: false, search: '', range: null });

/** Whether hiding archived photos (`showArchived` off) leaves this point out of the layout and the mask. */
export const hiddenAsArchived = (p, showArchived) => Boolean(!showArchived && p && p.archived);

/**
 * What is wrong with a layout result for n points: [] when it keeps the contract.
 * @returns {string[]}
 */
export function layoutProblems(result, n, radius = LAYOUT_RADIUS * 1.6) {
  const out = [];
  if (!result || !(result.positions instanceof Float32Array)) return ['positions is not a Float32Array'];
  if (result.positions.length !== n * 3) out.push(`positions has ${result.positions.length} numbers, want ${n * 3}`);
  for (let k = 0; k < result.positions.length; k += 1) {
    const v = result.positions[k];
    if (!Number.isFinite(v)) {
      out.push(`positions[${k}] is not finite`);
      break;
    }
    if (Math.abs(v) > radius) {
      out.push(`positions[${k}] = ${v} is outside ±${radius}`);
      break;
    }
  }
  if (!Array.isArray(result.anchors)) out.push('anchors is not an array');
  return out;
}

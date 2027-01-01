// The pure part of the legend: which points the legend shows, which rows it draws in which order, and the
// person filter. No DOM and no React, so vitest checks it on the committed fixture (legendFilter.test.js).
//
// What the legend's choice is made of (components/Legend.jsx keeps it):
//   hidden  Set of folded values of the colour axis the person hid (by value key, so it survives a new layout of the
//           same fold). "Only this value" is every other value hidden; there is no separate solo state.
//   person  null, a people dictionary index, UNNAMED (any person without a name) or NOBODY (no person recognised).
// A point is shown when its folded value is not hidden and it passes the person filter (contracts.md §4: `person` is
// multi-valued, so a point matches when ANY of its people matches, not only its primary person).
import { SENTINELS, isMuted as defaultIsMuted } from './contracts.js';
import { locale, t } from './i18n.js';

/** `valueIndex` of a point that the layout left out (contracts.md §7, worker/handler.js LEFT_OUT). */
export const LEFT_OUT = 0xffff;
/** The person filter "Unnamed person": photos with at least one recognised person who has no name. */
export const UNNAMED = 'unnamed';
/** The person filter "Nobody recognized": photos without any recognised person. */
export const NOBODY = 'nobody';

/** What the two read as, in the language on screen. */
export const personLabel = (id) => (id === UNNAMED ? t('value.unnamedPerson', { n: 1 }) : t('value.noPerson'));

// ---------------------------------------------------------------------------------------------
// Search
// ---------------------------------------------------------------------------------------------

/**
 * Text as the search compares it: lower case, accents dropped ("École" → "ecole"), runs of white space as one space.
 * NFD splits a letter from its accent; the combining marks (U+0300–U+036F) are then removed.
 */
export function normalize(text) {
  return String(text ?? '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/\s+/g, ' ')
    .trim();
}

/** Whether `label` contains `query`, case- and accent-insensitive. An empty query matches everything. */
export function matches(label, query) {
  const q = normalize(query);
  return q === '' || normalize(label).includes(q);
}

// ---------------------------------------------------------------------------------------------
// Rows
// ---------------------------------------------------------------------------------------------

/**
 * @typedef {object} LegendRow
 * @property {number} index    position of the value in `fold.values` (and its colour in foldPalette)
 * @property {string} value   the folded value key
 * @property {string} label   what a person reads
 * @property {boolean} muted  faint: a "nothing" value, "Other" or a muted constellation
 */

/**
 * The rows the legend draws: one per folded value whose label matches `query`, in the fold's display order, with the
 * muted values after every other one (muted constellations, then the sentinels, each group in fold order). fold()
 * already sorts an unordered axis that way; the partition here keeps the rule for any axis and after any search.
 * @param {{ values: string[] }} fold
 * @param {{ labelOf: (value: string) => string, query?: string, isMuted?: (value: string) => boolean }} opts
 * @returns {LegendRow[]}
 */
export function legendRows(fold, { labelOf, query = '', isMuted = defaultIsMuted }) {
  const plain = [];
  const mutedRows = [];
  const sentinels = [];
  fold.values.forEach((value, index) => {
    const label = labelOf(value);
    if (!matches(label, query)) return;
    const muted = isMuted(value);
    const row = { index, value, label, muted };
    if (SENTINELS.has(value)) sentinels.push(row);
    else if (muted) mutedRows.push(row);
    else plain.push(row);
  });
  return [...plain, ...mutedRows, ...sentinels];
}

// ---------------------------------------------------------------------------------------------
// The gestures on a row
// ---------------------------------------------------------------------------------------------

/** Click: hides a shown value, shows a hidden one. */
export function toggleHidden(hidden, value) {
  const next = new Set(hidden);
  if (next.has(value)) next.delete(value);
  else next.add(value);
  return next;
}

/** Whether `value` is the only value of `values` that is shown. */
export function isOnly(values, hidden, value) {
  return !hidden.has(value) && values.every((v) => v === value || hidden.has(v));
}

/**
 * Shift-click ("only this value"): every other value hidden. Doing it again on the value that
 * is already the only one shows everything again.
 */
export function onlyThis(values, hidden, value) {
  if (isOnly(values, hidden, value)) return new Set();
  return new Set(values.filter((v) => v !== value));
}

// ---------------------------------------------------------------------------------------------
// Masks
// ---------------------------------------------------------------------------------------------

/**
 * 1 for a point whose folded value is not hidden, 0 for one that is. A point the layout left out gets 1: whether it
 * is drawn is the page's business (Cloud.jsx masks it anyway), not the legend's.
 * @param {{ values: string[], valueIndex: Uint16Array }} fold
 * @param {Set<string>} hidden
 */
export function valueMask(fold, hidden) {
  const off = new Uint8Array(fold.values.length);
  fold.values.forEach((v, k) => {
    off[k] = hidden.has(v) ? 1 : 0;
  });
  const vi = fold.valueIndex;
  const m = new Uint8Array(vi.length);
  for (let i = 0; i < vi.length; i += 1) m[i] = vi[i] === LEFT_OUT || !off[vi[i]] ? 1 : 0;
  return m;
}

/** Per people dictionary index: 1 when that person has no name (snapshot.md §4.3: `name` null). */
export function unnamedFlags(dictionary) {
  const flags = new Uint8Array(dictionary.length);
  dictionary.forEach((entry, k) => {
    flags[k] = typeof entry?.name === 'string' && entry.name !== '' ? 0 : 1;
  });
  return flags;
}

/**
 * 1 for a point that passes the person filter. people.bin is CSR: point i's people are
 * `indices[offsets[i] .. offsets[i+1])` (snapshot.md §6), every person, not only the primary one.
 * @param {{ offsets: Uint32Array, indices: Uint16Array }} people
 * @param {number} n
 * @param {number|string} person  a dictionary index, UNNAMED or NOBODY
 * @param {Uint8Array} [unnamed]  unnamedFlags() of the dictionary; needed for UNNAMED
 */
export function personMask(people, n, person, unnamed) {
  const { offsets, indices } = people;
  const m = new Uint8Array(n);
  for (let i = 0; i < n; i += 1) {
    const a = offsets[i];
    const b = offsets[i + 1];
    if (person === NOBODY) {
      m[i] = a === b ? 1 : 0;
      continue;
    }
    let hit = 0;
    for (let k = a; k < b; k += 1) {
      const p = indices[k];
      if (person === UNNAMED ? unnamed[p] === 1 : p === person) {
        hit = 1;
        break;
      }
    }
    m[i] = hit;
  }
  return m;
}

/**
 * The mask the legend hands the page (Cloud.jsx `onMask`): null when nothing is hidden and no person is picked, else
 * a Uint8Array of n (1 = shown).
 * @param {{ fold: { values: string[], valueIndex: Uint16Array }, hidden: Set<string>, person: number|string|null,
 *   people: { offsets: Uint32Array, indices: Uint16Array }, unnamed?: Uint8Array }} choice
 */
export function legendMask({ fold, hidden, person, people, unnamed }) {
  const byValue = hidden.size > 0;
  const byPerson = person !== null && person !== undefined;
  if (!byValue && !byPerson) return null;
  const n = fold.valueIndex.length;
  const m = byValue ? valueMask(fold, hidden) : new Uint8Array(n).fill(1);
  if (byPerson) {
    const p = personMask(people, n, person, unnamed);
    for (let i = 0; i < n; i += 1) m[i] &= p[i];
  }
  return m;
}

/** Whether two masks hold the same bytes (null equals only null). */
export function sameMask(a, b) {
  if (a === b) return true;
  if (!a || !b || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) return false;
  return true;
}

// ---------------------------------------------------------------------------------------------
// Counts
// ---------------------------------------------------------------------------------------------

/**
 * Per folded value: how many of its points pass `keep` (1 = counted), or all of them when `keep` is null. The legend
 * shows these while a person is picked, so a row says how many of that person's photos it holds.
 */
export function countsPerValue(fold, keep) {
  const counts = new Array(fold.values.length).fill(0);
  const vi = fold.valueIndex;
  for (let i = 0; i < vi.length; i += 1) {
    if (vi[i] !== LEFT_OUT && (!keep || keep[i])) counts[vi[i]] += 1;
  }
  return counts;
}

/**
 * @typedef {object} PersonOption
 * @property {number|string} id   a people dictionary index, UNNAMED or NOBODY
 * @property {string} label       UNNAMED and NOBODY: a getter, so the list follows the language
 * @property {number} count       photos in the layout with this person (UNNAMED: with any unnamed person)
 * @property {boolean} named
 */

/**
 * The choices of the "People" section: every named person with photos in the layout (most photos first, then by
 * name), then "Unnamed person" (any unnamed person: listing hundreds of unnamed people one by one tells nobody
 * anything) and "Nobody recognized". A choice without photos is left out, except `keep`: the picked choice stays listed
 * (with 0) when a new layout leaves none of its photos, so the person still sees why the cloud is empty.
 * @param {{ name: string|null }[]} dictionary  manifest.dictionaries.people
 * @param {{ offsets: Uint32Array, indices: Uint16Array }} people
 * @param {Uint16Array} valueIndex  the fold's: only points in the layout are counted
 * @param {number|string|null} [keep]  the picked choice (a dictionary index, UNNAMED or NOBODY)
 * @returns {PersonOption[]}
 */
export function personOptions(dictionary, people, valueIndex, keep = null) {
  const { offsets, indices } = people;
  const unnamed = unnamedFlags(dictionary);
  const perPerson = new Array(dictionary.length).fill(0);
  let anyUnnamed = 0;
  let nobody = 0;
  for (let i = 0; i < valueIndex.length; i += 1) {
    if (valueIndex[i] === LEFT_OUT) continue;
    const a = offsets[i];
    const b = offsets[i + 1];
    if (a === b) nobody += 1;
    let hasUnnamed = false;
    for (let k = a; k < b; k += 1) {
      perPerson[indices[k]] += 1;
      if (unnamed[indices[k]]) hasUnnamed = true;
    }
    if (hasUnnamed) anyUnnamed += 1;
  }
  const named = [];
  dictionary.forEach((entry, k) => {
    if (!unnamed[k] && (perPerson[k] > 0 || k === keep)) {
      named.push({ id: k, label: entry.name, count: perPerson[k], named: true });
    }
  });
  named.sort((x, y) => y.count - x.count || x.label.localeCompare(y.label, locale()));
  const out = named;
  const option = (id, count) => ({ id, get label() { return personLabel(id); }, count, named: false });
  if (anyUnnamed > 0 || keep === UNNAMED) out.push(option(UNNAMED, anyUnnamed));
  if (nobody > 0 || keep === NOBODY) out.push(option(NOBODY, nobody));
  return out;
}

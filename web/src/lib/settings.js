// The person's settings: the values the star map opens with, which side blocks are folded in and how search hits show,
// kept in this browser's localStorage. Pure functions around one JSON object; pages/Cloud.jsx owns the one copy, reads
// it once at start and writes it after every change.
//
// The object has one section per concern, each with its built-in defaults and a clean() that turns anything (saved
// JSON from an older build, a hand-edited value, garbage) into valid values, key by key. Adding a setting is adding a
// key to a section's defaults and clean(); adding a concern (the search settings) is adding a section to SECTIONS.
// Nothing else here changes.
//
// The URL still wins: cloudState.js initialState() reads the URL first and these start values only where it is
// silent, so shared and bookmarked addresses keep opening what they show.
import { DEFAULT_START, cleanStart } from './cloudState.js';
import { AUTO, LANGUAGES } from './i18n.js';
import { DEFAULT_SEARCH, cleanSearch, searchLook } from './search.js';

/** The localStorage key. A new format gets a new `v` inside, not a new key, so an old value is cleaned, not lost. */
export const SETTINGS_KEY = 'constellation:settings';
export const SETTINGS_VERSION = 1;

/** The three side blocks that fold in: the control panel, the legend's values and its people. */
export const BLOCKS = Object.freeze(['panel', 'legend', 'people']);
export const DEFAULT_BLOCKS = Object.freeze({ panel: false, legend: false, people: false });

const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);

/** Deep equality of plain JSON values, whatever the order of the keys. */
function same(a, b) {
  if (isObject(a) && isObject(b)) {
    const ka = Object.keys(a);
    return ka.length === Object.keys(b).length && ka.every((k) => Object.hasOwn(b, k) && same(a[k], b[k]));
  }
  return a === b;
}

/** Which blocks are folded in; anything but `true` is open. */
export function cleanBlocks(raw) {
  const r = isObject(raw) ? raw : {};
  return Object.fromEntries(BLOCKS.map((b) => [b, r[b] === true]));
}

/**
 * The search section (the keys of search.js, plus two): `hitsOnly` makes hover and click see the shown hits
 * only, `hitPhotos` draws the hits' photos larger and in front of the others when zoomed in. Both on by default. They
 * live here and not in search.js, because the page applies them and not the search box.
 */
export const DEFAULT_SEARCH_SETTINGS = Object.freeze({ ...DEFAULT_SEARCH, hitsOnly: true, hitPhotos: true });

/** Valid search settings from anything, key by key: search.js cleanSearch() plus the two switches. */
export function cleanSearchSettings(raw) {
  const r = isObject(raw) ? raw : {};
  const flag = (k) => (typeof r[k] === 'boolean' ? r[k] : DEFAULT_SEARCH_SETTINGS[k]);
  return { ...cleanSearch(raw), hitsOnly: flag('hitsOnly'), hitPhotos: flag('hitPhotos') };
}

/**
 * How the scene draws search hits for these settings (scene.js setEmphasis `look`): search.js searchLook() plus `only`
 * and `photos`.
 */
export function hitSceneLook(search) {
  const s = cleanSearchSettings(search);
  return { ...searchLook(s), only: s.hitsOnly, photos: s.hitPhotos };
}

/** The general section: the interface's language, a code of i18n.js LANGUAGES or AUTO (the browser's). */
export const DEFAULT_GENERAL = Object.freeze({ language: AUTO });

/** Valid general settings from anything; a language this build does not have is the browser's again. */
export function cleanGeneral(raw) {
  const v = isObject(raw) ? raw.language : null;
  return { language: typeof v === 'string' && Object.hasOwn(LANGUAGES, v) ? v : DEFAULT_GENERAL.language };
}

/** The diagnostics section: opt-in lag-spike overlay and report. Off by default. */
export const DEFAULT_DIAGNOSTICS = Object.freeze({ lagLog: false });

/** Valid diagnostics settings from anything; anything other than a boolean falls back to the default. */
export function cleanDiagnostics(raw) {
  const r = isObject(raw) ? raw : {};
  return { lagLog: typeof r.lagLog === 'boolean' ? r.lagLog : DEFAULT_DIAGNOSTICS.lagLog };
}

/**
 * The sections of the settings object: `defaults` (frozen, the built-in values) and `clean(raw)` (valid values for
 * every key, each falling back to its default on its own).
 */
export const SECTIONS = Object.freeze({
  general: Object.freeze({ defaults: DEFAULT_GENERAL, clean: cleanGeneral }),
  start: Object.freeze({ defaults: DEFAULT_START, clean: cleanStart }),
  blocks: Object.freeze({ defaults: DEFAULT_BLOCKS, clean: cleanBlocks }),
  // Stronger dimming, markers on the hits, flying to and stepping through them (search.js).
  // Hover only the hits, their photos larger and in front.
  search: Object.freeze({ defaults: DEFAULT_SEARCH_SETTINGS, clean: cleanSearchSettings }),
  // Opt-in frame-timing and lag-spike diagnostics overlay.
  diagnostics: Object.freeze({ defaults: DEFAULT_DIAGNOSTICS, clean: cleanDiagnostics }),
});

/**
 * Valid settings from anything: a section that is missing or broken falls back to its defaults, the others stay.
 * @param {unknown} raw
 * @returns {{ general: typeof DEFAULT_GENERAL, start: typeof DEFAULT_START, blocks: typeof DEFAULT_BLOCKS, search:
 * typeof DEFAULT_SEARCH_SETTINGS, diagnostics: typeof DEFAULT_DIAGNOSTICS }}
 */
export function cleanSettings(raw) {
  const r = isObject(raw) ? raw : {};
  return Object.fromEntries(Object.entries(SECTIONS).map(([name, s]) => [name, s.clean(r[name])]));
}

/** The built-in settings. */
export const defaultSettings = () => cleanSettings(null);

/**
 * What "Defaults" gives: the built-in settings, in the language the person chose. The button is about the view, and
 * someone whose browser speaks another language would not expect to lose theirs.
 */
export const resetSettings = (settings) => ({ ...defaultSettings(), general: cleanSettings(settings).general });

/** This browser's localStorage, or null where it refuses (private mode, blocked site data). */
export const browserStorage = () => {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
};

/**
 * The saved settings, or the defaults when there are none, the JSON is broken or storage refuses (private mode, a
 * blocked site). Never throws.
 * @param {Pick<Storage, 'getItem'> | null | undefined} storage
 */
export function readSettings(storage) {
  try {
    const text = storage ? storage.getItem(SETTINGS_KEY) : null;
    return cleanSettings(text ? JSON.parse(text) : null);
  } catch {
    return defaultSettings();
  }
}

/**
 * Saves the settings; false when storage refuses (full, private mode). Never throws: the page keeps working with what
 * it has, it only forgets on the next visit.
 * @param {Pick<Storage, 'setItem'> | null | undefined} storage
 */
export function writeSettings(storage, settings) {
  try {
    if (!storage) return false;
    storage.setItem(SETTINGS_KEY, JSON.stringify({ v: SETTINGS_VERSION, ...cleanSettings(settings) }));
    return true;
  } catch {
    return false;
  }
}

/**
 * The settings with `patch` merged into one section, cleaned again: an invalid value in the patch leaves the old one
 * alone instead of reaching storage.
 * @param {object} settings
 * @param {string} section  a SECTIONS key
 * @param {object} patch
 */
export function withSection(settings, section, patch) {
  if (!(section in SECTIONS) || !isObject(patch)) return settings;
  const current = settings[section] ?? SECTIONS[section].defaults;
  const next = SECTIONS[section].clean({ ...current, ...patch });
  // A value the clean() rejects falls back to the default; keep the old value instead.
  for (const k of Object.keys(patch)) {
    if (!same(next[k], patch[k])) next[k] = current[k];
  }
  return { ...settings, [section]: SECTIONS[section].clean(next) };
}

/** A block folded in (`true`) or open. */
export const withBlock = (settings, block, folded) =>
  BLOCKS.includes(block) ? withSection(settings, 'blocks', { [block]: Boolean(folded) }) : settings;

/** Whether "Defaults" has nothing to do: the settings are the built-in ones, whatever the language. */
export const isDefault = (settings) => same(cleanSettings(settings), resetSettings(settings));

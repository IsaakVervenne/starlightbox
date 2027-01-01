// The interface in more than one language: one t(), one dictionary per language, no library.
//
// Every text a person reads comes from here: `t('panel.order')`. The dictionaries are flat (`'panel.order': 'Order'`),
// so a key is found with one search. English is the fallback for a key another language misses; i18n.test.js fails on
// one. A language is one file in i18n/ plus its line in LANGUAGES below; nothing else knows which languages exist.
//
// The same file runs on the main thread and in the Worker, so it touches no DOM but <html lang>, and only where there
// is a document. The language is the module's one piece of state. Each side has its own copy: the page says which
// language it is in with every layout request (worker/handler.js), because the layouts write the names in the scene.
//
// Texts are read when they are shown, never kept: a module constant or a React state that holds a translated string
// would stay in the old language after a change. State keeps a key, a code or an error whose `message` is live
// (liveMessage); lists of choices have a `label` getter; formatters come from localized().
//
// What is not translated: keys, ids, the URL, what the API and the snapshot send (names, captions, paths), and messages
// for the console.
import en from './i18n/en.js';
import nl from './i18n/nl.js';

/** Vite supplies the name from constellation_core. Node benchmarks run without Vite. */
/* global __APP_NAME__ */
export const APP_NAME = typeof __APP_NAME__ === 'string' ? __APP_NAME__ : '';

/** Language code → its dictionary file: `{ name, locale, texts }`. The settings offer them in this order. */
export const LANGUAGES = Object.freeze({ en, nl });
export const FALLBACK = 'en';
/** The setting for "the browser's language". */
export const AUTO = 'auto';

let current = FALLBACK;
const listeners = new Set();

/** The language on screen ('en', 'nl'). */
export const language = () => current;
/** The locale for Intl that goes with it. */
export const locale = () => LANGUAGES[current].locale;

const known = (code) => typeof code === 'string' && Object.hasOwn(LANGUAGES, code);

/**
 * The language to use: the person's choice, else the first of the browser's languages there is a dictionary for, else
 * English. Only the part before the hyphen counts: nl-NL and en-GB drop their region tag.
 * @param {string} choice  a language code, or AUTO
 * @param {readonly string[]} [browser]
 */
export function pickLanguage(choice, browser = globalThis.navigator?.languages ?? []) {
  if (known(choice)) return choice;
  for (const tag of browser) {
    const code = String(tag).toLowerCase().split('-')[0];
    if (known(code)) return code;
  }
  return FALLBACK;
}

/** Changes the language at once: every subscriber (the page) draws again. An unknown code changes nothing. */
export function setLanguage(code) {
  if (!known(code)) return;
  if (typeof document !== 'undefined') document.documentElement.lang = code;
  if (code === current) return;
  current = code;
  for (const l of listeners) l();
}

/** Calls `listener` after every change; returns the function that stops it (React's useSyncExternalStore). */
export function onLanguage(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/**
 * A value that depends on the locale, made once per language: `const day = localized((l) => new Intl.…(l, …))`, then
 * `day().format(…)`. Making a formatter costs far more than using one.
 * @template T
 * @param {(locale: string) => T} make
 * @returns {() => T}
 */
export function localized(make) {
  let madeFor = null;
  let value;
  return () => {
    if (madeFor !== current) {
      value = make(locale());
      madeFor = current;
    }
    return value;
  };
}

const numbers = localized((l) => new Intl.NumberFormat(l));
const plurals = localized((l) => new Intl.PluralRules(l));

/** A number as the language writes it: "1.234" in Dutch, "1,234" in English. */
export const number = (n) => numbers().format(n);

/** Whether there is a text for `key` (in English, so in any language). */
export const hasText = (key) => Object.hasOwn(LANGUAGES[FALLBACK].texts, key);

/**
 * The text of `key` with `{name}` replaced by `values.name`: a number as the language writes it, anything else as it
 * is. A text with plural forms (`{ one, other }`, the categories of Intl.PluralRules) is picked by `values.n`. A key
 * nobody has gives the key itself: ugly on screen, but it says what is missing.
 * @param {string} key
 * @param {Record<string, string | number>} [values]
 */
export function t(key, values = {}) {
  let text = LANGUAGES[current].texts[key] ?? LANGUAGES[FALLBACK].texts[key] ?? key;
  if (typeof text === 'object') text = text[plurals().select(values.n)] ?? text.other;
  return text.replace(/\{(\w+)\}/g, (whole, name) => {
    const value = name === 'app' ? APP_NAME : values[name];
    if (value === undefined) return whole;
    return typeof value === 'number' ? number(value) : String(value);
  });
}

/**
 * The message of an api.md §2 error code. The page translates the code itself, because the API writes its message for
 * the browser's language and the person may have chosen another. `sent` is what the API said, for a code this build
 * does not know; null when there is nothing to show.
 * @param {string} code
 * @param {unknown} [sent]
 */
export function errorText(code, sent) {
  if (hasText(`error.${code}`)) return t(`error.${code}`);
  return typeof sent === 'string' && sent !== '' ? sent : null;
}

/** Makes `target.message` read `read()` each time, so an error on screen follows the language. Returns `target`. */
export function liveMessage(target, read) {
  return Object.defineProperty(target, 'message', { get: read, configurable: true, enumerable: false });
}

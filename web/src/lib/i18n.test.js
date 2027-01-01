// The dictionaries against each other and against the code: no key without a text, no text without a use, and no
// text left in the code. The Dutch texts themselves are asserted, word for word, by the tests of the modules that show
// them, which run in Dutch.
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { parseAst, transformWithEsbuild } from 'vite';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { valueLabel } from './contracts.js';
import { APP_NAME, FALLBACK, LANGUAGES, hasText, language, liveMessage, localized, number, onLanguage, pickLanguage, setLanguage, t } from './i18n.js';
import { dateText, peopleText } from './pointInfo.js';
import { stateText } from './sources.js';

const { en, nl } = LANGUAGES;
const others = Object.entries(LANGUAGES).filter(([code]) => code !== FALLBACK);
/** Every form of a text: itself, or its plural forms. */
const forms = (text) => (typeof text === 'string' ? [text] : Object.values(text));
const placeholders = (text) => [...new Set([...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]))].sort();

afterEach(() => setLanguage(FALLBACK));

describe('the dictionaries', () => {
  it.each(others)('%s has every key of English and no other', (_, { texts }) => {
    expect(Object.keys(en.texts).filter((k) => !Object.hasOwn(texts, k)), 'missing').toEqual([]);
    expect(Object.keys(texts).filter((k) => !hasText(k)), 'not in English').toEqual([]);
  });

  it.each(Object.entries(LANGUAGES))('%s: no empty text, the same values in braces as English, every plural form of its language', (_, dict) => {
    const categories = new Intl.PluralRules(dict.locale).resolvedOptions().pluralCategories;
    for (const [key, text] of Object.entries(dict.texts)) {
      for (const form of forms(text)) expect(form.trim(), key).not.toBe('');
      const own = placeholders(forms(text).join(' '));
      expect(own.filter((p) => p !== 'app' && p !== 'n'), key).toEqual(placeholders(forms(en.texts[key]).join(' ')).filter((p) => p !== 'app' && p !== 'n'));
      expect(typeof text, key).toBe(typeof en.texts[key]);
      if (typeof text === 'object') expect(Object.keys(text).sort(), key).toEqual([...categories].sort());
    }
    expect(dict.name).toMatch(/\S/);
  });

  it('has the same commands in every language, and none that restarts the containers of Immich', () => {
    const commands = (texts) => Object.entries(texts).flatMap(([key, text]) => forms(text).flatMap((form) => [...form.matchAll(/docker compose [\w .-]*[\w-]/g)].map((m) => `${key}: ${m[0]}`)));
    const english = commands(en.texts);
    expect(english.length).toBeGreaterThan(3);
    for (const command of english) if (/compose (up|run)/.test(command)) expect(command).toContain(' --no-deps ');
    for (const [, { texts }] of others) expect(commands(texts)).toEqual(english);
  });

  it('spells the name of the app nowhere: a text says {app}', () => {
    expect(APP_NAME).toBe('Starlightbox');
    for (const { texts } of Object.values(LANGUAGES)) {
      for (const [key, text] of Object.entries(texts)) {
        for (const form of forms(text)) {
          expect(form, key).not.toContain(APP_NAME);
          if (key !== 'dim.constellation' && key !== 'value.unnamedConstellation') expect(form, key).not.toMatch(/\bConstellation\b/);
        }
      }
    }
  });

  it('index.html has the name and the fallback language, until main.jsx sets both', () => {
    const html = readFileSync(new URL('../../index.html', import.meta.url), 'utf8');
    expect(html).toContain('<title>__APP_NAME__</title>');
    expect(html).toContain(`<html lang="${FALLBACK}">`);
  });
});

describe('t()', () => {
  it('fills in the values and the name of the app, numbers as the language writes them', () => {
    expect(t('search.position', { pos: 1234, total: 5678 })).toBe('1,234 of 5,678');
    expect(t('error.busy')).toBe('Starlightbox is busy. Try again in a moment.');
    setLanguage('nl');
    expect(t('search.position', { pos: 1234, total: 5678 })).toBe('1.234 van 5.678');
    expect(t('error.busy')).toBe('Starlightbox is even druk. Probeer het zo meteen opnieuw.');
    expect(number(1234567)).toBe('1.234.567');
    // A string is shown as it is: an id, a date, a name with a brace or a $ in it.
    expect(t('sources.expand', { name: '2024 $& {n}' })).toBe('2024 $& {n} openklappen');
  });

  it('picks the plural form by n', () => {
    const stars = (n) => t('panel.stars', { n });
    expect([0, 1, 2, 1000].map(stars)).toEqual(['0 stars', '1 star', '2 stars', '1,000 stars']);
    setLanguage('nl');
    expect([0, 1, 2, 1000].map(stars)).toEqual(['0 sterren', '1 ster', '2 sterren', '1.000 sterren']);
    expect([0, 1, 2].map((n) => t('legend.photos', { n }))).toEqual(["foto's", 'foto', "foto's"]);
  });

  it('falls back to English for a key the language misses, and to the key itself for one nobody has', () => {
    const kept = nl.texts['view.order'];
    setLanguage('nl');
    try {
      delete nl.texts['view.order'];
      expect(t('view.order')).toBe('Order');
    } finally {
      nl.texts['view.order'] = kept;
    }
    expect(t('view.order')).toBe('Volgorde');
    expect(t('no.such.key')).toBe('no.such.key');
  });
});

describe('the language', () => {
  it("is the person's choice, else the browser's, else English", () => {
    expect(pickLanguage('nl', ['en-US'])).toBe('nl');
    expect(pickLanguage('auto', ['nl-NL', 'en'])).toBe('nl');
    expect(pickLanguage('auto', ['NL'])).toBe('nl');
    expect(pickLanguage('auto', ['en-GB', 'nl'])).toBe('en');
    expect(pickLanguage('auto', ['fr-FR', 'nl-NL', 'en'])).toBe('nl'); // the first one there is
    expect(pickLanguage('auto', ['fr', 'de'])).toBe('en');
    expect(pickLanguage('auto', [])).toBe('en');
    expect(pickLanguage('toString', ['constructor'])).toBe('en');
  });

  it('tells its subscribers once per change, and says it in <html lang>', () => {
    const root = {};
    vi.stubGlobal('document', { documentElement: root });
    const heard = vi.fn();
    const stop = onLanguage(heard);
    setLanguage('nl');
    setLanguage('nl');
    setLanguage('xx');
    expect([heard.mock.calls.length, language(), root.lang]).toEqual([1, 'nl', 'nl']);
    stop();
    setLanguage('en');
    expect([heard.mock.calls.length, language(), root.lang]).toEqual([1, 'en', 'en']);
    vi.unstubAllGlobals();
  });

  it('changes formatters and messages that were made before it', () => {
    const made = vi.fn((l) => l);
    const value = localized(made);
    const err = liveMessage(new Error('old'), () => t('view.order'));
    expect([value(), value(), err.message]).toEqual(['en-US', 'en-US', 'Order']);
    setLanguage('nl');
    expect([value(), value(), err.message]).toEqual(['nl', 'nl', 'Volgorde']);
    expect(made).toHaveBeenCalledTimes(2);
  });

  it('is in the labels, the dates and the lists of the modules that show them', () => {
    const said = () => [
      valueLabel('weekday', '0'),
      valueLabel('month', '2024-03'),
      valueLabel('city', '(no place)'),
      valueLabel('gps', 'yes'),
      dateText(16508),
      peopleText(['A', 'B', null]),
      peopleText(['A', 'B', 'C', 'D', 'E', 'F', 'G']),
      stateText('ok', 1),
    ];
    expect(said()).toEqual(['Monday', 'Mar 2024', 'No place', 'With location', 'Saturday, March 14, 2015', 'A, B, and Unnamed person', 'A, B, C, D, E, and 2 others', '1 rule applies.']);
    setLanguage('nl');
    expect(said()).toEqual(['maandag', 'mrt 2024', 'Geen plaats', 'Met locatie', 'zaterdag 14 maart 2015', 'A, B en Persoon zonder naam', 'A, B, C, D, E en 2 anderen', 'Er geldt 1 regel.']);
  });
});

// ---------------------------------------------------------------------------------------------
// The code: every string in it, from its syntax tree
// ---------------------------------------------------------------------------------------------

const SRC = fileURLToPath(new URL('../', import.meta.url));
/** Not looked at: the dictionaries, generated map data, test data, and the contrast pairs (read by a test only). */
const NOT_CODE = /\.test\.jsx?$|^lib\/i18n\/|^styles\/|\.fixture\.js$|\/(coastline|mapBorders110m|mapDetail|mapEurope10m)\.js$/;

/**
 * Strings that look like a text and are not one to translate, as `file: string`. Short on purpose: a new one here needs
 * a reason, and a text for a person goes into the dictionaries.
 */
const NOT_TEXT = new Set([
  // Made-up names of constellations in the style specimen (#basis); real ones are not translated either.
  'App.jsx: Snow-covered mountain ridges at dawn',
  'App.jsx: Beach',
  'App.jsx: Birthday cakes and candles',
  'App.jsx: Cats',
  // The measurements in the lag report, next to the names of the phases in the code.
  'components/LagMonitor.jsx:  ms',
  'components/LagMonitor.jsx: D · quads ',
  'components/LagMonitor.jsx: gap ',
  // Values (keys that never change): valueLabel() has their texts.
  'lib/contracts.js: Other',
  'lib/contracts.js: (no constellation)',
  'lib/contracts.js: (no person)',
  'lib/contracts.js: (no place)',
  'lib/contracts.js: (no country)',
  'lib/contracts.js: (no camera)',
  // CSS, class names and link types.
  'components/SearchBox.jsx: input, textarea, select',
  'components/labelLayer.js: label-anchor label-',
  'lib/similar.js: noreferrer noopener',
  'lib/scene/mapTiles.js: noreferrer noopener',
  'pages/Cloud.jsx: (prefers-reduced-motion: reduce)',
  'pages/Cloud.jsx: input:not([type="range"]), textarea, select, [contenteditable=""], [contenteditable="true"]',
  "lib/scene/mapTiles.js: px system-ui, -apple-system, 'Segoe UI', Roboto, Arial, sans-serif",
]);
/** Names of keys on the keyboard, as events give them. */
const KEYS = new Set(['Enter', 'Escape']);

/** Properties whose strings are for the machine: class names, styles, shapes, and `rule`, which goes to the console. */
const MACHINE_KEYS = new Set(['className', 'style', 'd', 'viewBox', 'rule', 'font', 'transform']);
/** Properties a person reads or hears: here a single word is a text too. */
const READ_KEYS = new Set(['children', 'title', 'label', 'placeholder', 'alt', 'text', 'aria-label', 'aria-valuetext', 'textContent']);

const name = (node) => node?.name ?? node?.value;
/** Strings for the console: in console.x(…), new Error(…), the readers' own broken(…) and badResponse(…), and layoutProblems(). */
const forConsole = (node) =>
  (node.type === 'FunctionDeclaration' && name(node.id) === 'layoutProblems') ||
  (node.type === 'CallExpression' && (name(node.callee.object) === 'console' || ['broken', 'badResponse'].includes(name(node.callee)))) ||
  (node.type === 'NewExpression' && ['Error', 'TypeError', 'CellsFormatError'].includes(name(node.callee)));

/** Every string of a file as `{ value, read }`; `read` when it stands where a person reads it. */
function stringsOf(ast) {
  const out = [];
  const visit = (node, read) => {
    if (Array.isArray(node)) return node.forEach((n) => visit(n, read));
    if (!node || typeof node.type !== 'string') return undefined;
    if (node.type === 'ImportDeclaration' || node.type === 'ExportAllDeclaration' || forConsole(node)) return undefined;
    if (node.type === 'Literal' && typeof node.value === 'string') return out.push({ value: node.value, read });
    if (node.type === 'TemplateElement') return out.push({ value: node.value.cooked, read, prefix: true });
    if (node.type === 'Property') {
      const key = node.computed ? null : name(node.key);
      if (MACHINE_KEYS.has(key)) return undefined;
      return visit(node.value, READ_KEYS.has(key));
    }
    // t('…') and comparisons hold keys and ids, wherever they stand.
    const inner = read && !['CallExpression', 'BinaryExpression', 'MemberExpression'].includes(node.type);
    for (const [k, v] of Object.entries(node)) if (k !== 'type' && v && typeof v === 'object') visit(v, k === 'test' ? false : inner);
    return undefined;
  };
  visit(ast.body, false);
  return out;
}

/** Words as in a sentence, or one capitalised word (not ApiError, not Retry-After). */
const PROSE = /\p{L}{2,}[,;:.!?…)]*\s+\(?\p{L}|^\s*\p{Lu}\p{Ll}+(?![\p{L}-])/u;
const WORD = /\p{L}{2,}/u;
const SHADER = /\b(void|uniform|float|vec[234]|precision)\b|;\n/;
const STYLE = /var\(--|rotate\(/;

describe('the code', () => {
  /** file → its strings */
  const files = new Map();
  beforeAll(async () => {
    const names = readdirSync(SRC, { recursive: true }).filter((f) => /\.jsx?$/.test(f) && !NOT_CODE.test(f));
    for (const f of names) {
      const { code } = await transformWithEsbuild(readFileSync(SRC + f, 'utf8'), f, { jsx: 'automatic', jsxDev: false, sourcemap: false });
      files.set(f, stringsOf(parseAst(code)));
    }
  });

  it('holds no text for a person: those are in the dictionaries', () => {
    expect(files.size).toBeGreaterThan(50);
    const found = [];
    for (const [f, strings] of files) {
      for (const { value, read } of strings) {
        if (hasText(value) || SHADER.test(value) || STYLE.test(value) || KEYS.has(value) || NOT_TEXT.has(`${f}: ${value}`)) continue;
        if (PROSE.test(value) || (read && WORD.test(value))) found.push(`${f}: ${value}`);
      }
    }
    expect(found).toEqual([]);
  });

  it('uses every text, and no key that has none', () => {
    const keys = Object.keys(en.texts);
    const sections = new Set(keys.map((k) => k.split('.')[0]));
    const used = new Set();
    const unknown = [];
    for (const [f, strings] of files) {
      for (const { value, prefix } of strings) {
        if (hasText(value)) used.add(value);
        // `view.names.${level}`: every key it can make.
        else if (prefix && /^[a-z]+\.([\w]+\.)*$/.test(value) && sections.has(value.split('.')[0])) keys.filter((k) => k.startsWith(value)).forEach((k) => used.add(k));
        else if (/^[a-z]+(\.\w+)+$/.test(value) && sections.has(value.split('.')[0])) unknown.push(`${f}: ${value}`);
      }
    }
    expect(unknown, 'a key without a text').toEqual([]);
    expect(keys.filter((k) => !used.has(k)), 'a text without a use').toEqual([]);
  });
});

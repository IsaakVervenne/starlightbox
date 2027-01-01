// The token contrast test. A screenshot does not show a ratio, so the
// ratios are computed here from the custom properties in tokens.css, for every pair in styles/pairs/*.js. A slice
// adds its pairs in a pairs file of its own; this file picks it up without an edit.
//
// It also guards the class-wide rules a review would otherwise find one instance at a time: no colour written
// outside tokens.css, no font under 12 px, no opacity that fades text or a control.
import { readFileSync, readdirSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const here = new URL('./', import.meta.url);
const src = new URL('../', here);
const read = (url) => readFileSync(url, 'utf8');
const stripComments = (css) => css.replace(/\/\*[\s\S]*?\*\//g, '');

/** The custom properties of the first `:root { … }` block. */
export function parseTokens(css) {
  const root = /:root\s*\{([\s\S]*?)\}/.exec(stripComments(css));
  if (!root) throw new Error('tokens.css has no :root block');
  const tokens = {};
  for (const m of root[1].matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) tokens[m[1]] = m[2].trim();
  return tokens;
}

/** A token's colour as [r, g, b, a] (0–255, alpha 0–1), following var() references. Throws on what it cannot read. */
export function colourOf(tokens, name, seen = new Set()) {
  if (seen.has(name)) throw new Error(`${name} refers to itself`);
  seen.add(name);
  const value = tokens[name];
  if (value === undefined) throw new Error(`${name} is not in tokens.css`);
  const ref = /^var\((--[\w-]+)\)$/.exec(value);
  if (ref) return colourOf(tokens, ref[1], seen);
  const hex = /^#([0-9a-f]{3,8})$/i.exec(value);
  if (hex) {
    let h = hex[1];
    if (h.length === 3 || h.length === 4) h = [...h].map((c) => c + c).join('');
    if (h.length !== 6 && h.length !== 8) throw new Error(`${name}: cannot read ${value}`);
    const n = (i) => parseInt(h.slice(i, i + 2), 16);
    return [n(0), n(2), n(4), h.length === 8 ? n(6) / 255 : 1];
  }
  const rgb = /^rgba?\(([^)]+)\)$/i.exec(value);
  if (rgb) {
    const parts = rgb[1].split(/[\s,/]+/).filter(Boolean);
    if (parts.length !== 3 && parts.length !== 4) throw new Error(`${name}: cannot read ${value}`);
    const [r, g, b] = parts.slice(0, 3).map(Number);
    const a = parts[3] === undefined ? 1 : parts[3].endsWith('%') ? parseFloat(parts[3]) / 100 : Number(parts[3]);
    if ([r, g, b, a].some((x) => Number.isNaN(x))) throw new Error(`${name}: cannot read ${value}`);
    return [r, g, b, a];
  }
  throw new Error(`${name}: cannot read ${value} (use hex, rgb() or rgba())`);
}

/** `fg` over an opaque `bg`. */
const over = (fg, bg) => [0, 1, 2].map((i) => fg[i] * fg[3] + bg[i] * (1 - fg[3])).concat(1);

const channel = (c) => {
  const s = c / 255;
  return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
};
const luminance = ([r, g, b]) => 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);

/** WCAG contrast ratio of two opaque colours. */
export function ratio(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const WHITE = [255, 255, 255, 1];

/**
 * The lowest and highest ratio of fg on bg. A translucent bg lies over the page black or over a white star (bloom
 * makes cluster cores white); both backdrops are tried.
 */
export function pairRatios(tokens, fgName, bgName) {
  const page = colourOf(tokens, '--c-page');
  const fg = colourOf(tokens, fgName);
  const bg = colourOf(tokens, bgName);
  const backdrops = bg[3] < 1 ? [page, WHITE] : [page];
  const ratios = backdrops.map((back) => {
    const solid = over(bg, back);
    return ratio(over(fg, solid), solid);
  });
  return { min: Math.min(...ratios), max: Math.max(...ratios) };
}

const tokens = parseTokens(read(new URL('tokens.css', here)));

const pairFiles = readdirSync(new URL('pairs/', here))
  .filter((f) => f.endsWith('.js'))
  .sort();
const pairModules = await Promise.all(pairFiles.map((f) => import(new URL(`pairs/${f}`, here).href)));
const pairs = pairModules.flatMap((m, i) => m.default.map((p) => ({ ...p, file: pairFiles[i] })));
const unpaired = Object.assign({}, ...pairModules.map((m) => m.unpaired ?? {}));

const cssFiles = readdirSync(src, { recursive: true })
  .filter((f) => f.endsWith('.css'))
  .sort();

describe('token contrast pairs', () => {
  it('finds the base pairs file', () => {
    expect(pairFiles).toContain('base.js');
    expect(pairs.length).toBeGreaterThan(50);
  });

  it.each(pairs.map((p) => [`${p.what} (${p.file})`, p]))('%s', (_, p) => {
    const { min, max } = pairRatios(tokens, p.fg, p.bg);
    expect(min, `${p.fg} on ${p.bg}`).toBeGreaterThanOrEqual(p.min);
    if (p.max !== undefined) expect(max, `${p.fg} on ${p.bg} must stay fainter`).toBeLessThan(p.max);
  });

  it('pairs every colour token, or says why not', () => {
    const colourTokens = Object.keys(tokens).filter((t) => t.startsWith('--c-'));
    const used = new Set(pairs.flatMap((p) => [p.fg, p.bg]));
    const missing = colourTokens.filter((t) => !used.has(t) && !(t in unpaired));
    expect(missing, 'add a pair in styles/pairs/, or list the token in `unpaired` with a reason').toEqual([]);
  });

  it('names only tokens that exist', () => {
    const unknown = pairs.flatMap((p) => [p.fg, p.bg]).filter((t) => !(t in tokens));
    expect(unknown).toEqual([]);
  });
});

describe('the contrast maths', () => {
  it('matches known WCAG ratios', () => {
    expect(ratio([0, 0, 0], [255, 255, 255])).toBeCloseTo(21, 5);
    expect(ratio([119, 119, 119], [255, 255, 255])).toBeCloseTo(4.48, 2);
  });

  it('checks a translucent surface over a white star too', () => {
    const t = { '--c-page': '#000', '--fg': '#ffffff', '--bg': 'rgba(0, 0, 0, 0.5)' };
    const { min, max } = pairRatios(t, '--fg', '--bg');
    expect(max).toBeCloseTo(21, 5);
    expect(min).toBeLessThan(4.5);
  });

  it('refuses a value it cannot read instead of passing it', () => {
    expect(() => colourOf({ '--x': 'color-mix(in srgb, red, blue)' }, '--x')).toThrow(/cannot read/);
  });
});

describe('class-wide rules for every stylesheet in web/src', () => {
  // Declarations only, so a selector such as #root is never read as a colour.
  const declarations = (css) => [...stripComments(css).matchAll(/([\w-]+)\s*:\s*([^;{}]+)[;}]/g)];

  it.each(cssFiles.filter((f) => !f.endsWith('styles/tokens.css')))('%s writes no colour of its own', (f) => {
    const found = declarations(read(new URL(f, src)))
      .filter((m) => /#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(|(?:^|[\s,(])(?:white|black)\b/i.test(m[2]))
      .map((m) => `${m[1]}: ${m[2].trim()}`);
    expect(found, 'use a token from tokens.css; a tint is color-mix() of a token').toEqual([]);
  });

  it.each(cssFiles)('%s sets no font under 12 px', (f) => {
    const small = declarations(read(new URL(f, src)))
      .filter((m) => /^(?:--fs-[\w-]+|font-size)$/.test(m[1]))
      .flatMap((m) => [...m[2].matchAll(/(\d+(?:\.\d+)?)px/g)].map((n) => ({ decl: m[0].trim(), px: Number(n[1]) })))
      .filter((d) => d.px < 12);
    expect(small).toEqual([]);
  });

  it.each(cssFiles)('%s fades nothing with opacity', (f) => {
    const faded = declarations(read(new URL(f, src)))
      .filter((m) => m[1] === 'opacity' && !/^(?:0|1)$/.test(m[2].trim()))
      .map((m) => m[0].trim());
    expect(faded, 'a faint entry uses a token colour, not opacity').toEqual([]);
  });

  it('index.html paints the page colour before the CSS loads', () => {
    const html = read(new URL('../index.html', src));
    expect(html).toMatch(/<meta name="color-scheme" content="dark"/);
    const theme = /<meta name="theme-color" content="(#[0-9a-f]{6})"/i.exec(html);
    expect(theme, 'index.html needs <meta name="theme-color">').not.toBeNull();
    expect(colourOf({ '--t': theme[1] }, '--t')).toEqual(colourOf(tokens, '--c-page'));
  });
});

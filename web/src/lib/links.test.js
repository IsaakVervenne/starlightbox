// The addresses the page links to, and the licence texts that go with the build (scripts/links.mjs, licences.mjs).
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { build } from 'vite';
import { FILE, licenceTexts, onlyListedPackages, packageOf, shippedPackages } from '../../scripts/licences.mjs';
import { buildLinks } from '../../scripts/links.mjs';
import { MapTiles } from './scene/mapTiles.js';

const ROOT = fileURLToPath(new URL('../../', import.meta.url));
const SOURCE = 'https://code.example/app';
const temp = [];
const folder = () => {
  temp.push(mkdtempSync(join(tmpdir(), 'web-links-')));
  return temp.at(-1);
};
afterEach(() => {
  while (temp.length) rmSync(temp.pop(), { recursive: true });
  vi.unstubAllGlobals();
  vi.resetModules();
  vi.doUnmock('./links.js');
});

describe('the addresses of a build', () => {
  /** package.json with this `repository` next to a version, and what the build makes of it. */
  const links = (repository, env = {}, line = '__version__ = "1.2.3"') => {
    const root = join(folder(), 'web');
    const core = join(root, '../core/src/constellation_core');
    for (const path of [root, core]) mkdirSync(path, { recursive: true });
    writeFileSync(join(core, '__init__.py'), `# of the core\n${line}\n`);
    writeFileSync(join(root, 'package.json'), JSON.stringify({ version: '9.9.9', repository }));
    return Object.fromEntries(Object.entries(buildLinks(root, env)).map(([k, v]) => [k, JSON.parse(v)]));
  };

  it('has no source address unless package.json or the environment gives one', () => {
    expect(links(undefined)).toEqual({
      __APP_VERSION__: '1.2.3',
      __SOURCE_URL__: '',
      __MAP_COPYRIGHT_URL__: 'https://www.openstreetmap.org/copyright',
    });
    expect(links({ type: 'git', url: `git+${SOURCE}.git` }).__SOURCE_URL__).toBe(SOURCE);
    const env = { STARLIGHTBOX_SOURCE_URL: 'https://fork.example/a', CONSTELLATION_SOURCE_URL: SOURCE, CONSTELLATION_MAP_COPYRIGHT_URL: 'https://map.example/c' };
    expect(links(undefined, { ...env, STARLIGHTBOX_SOURCE_URL: '' }).__SOURCE_URL__).toBe(SOURCE);
    expect(links({ url: SOURCE }, env)).toMatchObject({
      __SOURCE_URL__: 'https://fork.example/a',
      __MAP_COPYRIGHT_URL__: 'https://map.example/c',
    });
  });

  it('stops the build without a version', () => {
    expect(() => links(undefined, {}, 'version = "1.2.3"')).toThrow('no version in');
  });

  it.each(['javascript:alert(1)', 'code.example/app', 'https://code.example/a b', 'https://'])('stops the build on %s', (url) => {
    expect(() => links(undefined, { CONSTELLATION_SOURCE_URL: url })).toThrow('not a web address');
    expect(() => links(undefined, { STARLIGHTBOX_MAP_COPYRIGHT_URL: url })).toThrow('not a web address');
  });
});

describe('the links on the page', () => {
  const foot = async (source) => {
    vi.doMock('./links.js', () => ({ SOURCE_URL: source, VERSION: '1.2.3', LICENCES_URL: '/licences.txt' }));
    const { default: SourceLinks } = await import('../components/SourceLinks.jsx');
    return renderToStaticMarkup(createElement(SourceLinks));
  };

  it('the settings show the source code with its version, and the licences', async () => {
    const html = await foot(SOURCE);
    expect(html).toContain(`href="${SOURCE}" target="_blank" rel="noreferrer"`);
    expect(html).toContain('Source code (version 1.2.3)');
    expect(html).toContain('href="/licences.txt"');
  });

  it('and nothing at all without a source address', async () => {
    expect(await foot('')).toBe('');
  });

  it('the credit on the map opens the copyright page', () => {
    vi.stubGlobal('document', { createElement: (tag) => ({ tag, style: {}, setAttribute() {} }) });
    const added = [];
    const tiles = new MapTiles({ container: { appendChild: (el) => added.push(el) } });
    tiles.placeAttribution({ right: 10 });
    expect(added).toHaveLength(1);
    expect(added[0]).toMatchObject({
      tag: 'a',
      href: 'https://www.openstreetmap.org/copyright',
      target: '_blank',
      rel: 'noreferrer noopener',
      textContent: '© OpenStreetMap contributors',
    });
    expect(added[0].style.pointerEvents).toBe('auto');
  });
});

describe('the licences in the build', () => {
  it('the build holds the text of every library, and no address of ours unless it is set', async () => {
    const outDir = folder();
    await build({ root: ROOT, configFile: join(ROOT, 'vite.config.js'), logLevel: 'silent', build: { outDir, emptyOutDir: true } });
    const text = readFileSync(join(outDir, FILE), 'utf8');
    expect(shippedPackages(ROOT).map((p) => p.name)).toEqual(expect.arrayContaining(['react', 'react-dom', 'three']));
    for (const { name, version } of shippedPackages(ROOT)) {
      expect(text).toContain(`\n${name} ${version}\n`);
      expect(text).toContain(readFileSync(join(ROOT, 'node_modules', name, 'LICENSE'), 'utf8').trim());
    }
    for (const who of ['Mapbox', 'Evan Wallace', 'VoidZero']) expect(text).toMatch(new RegExp(`Copyright .*${who}`));
    expect(text).not.toContain('Licenses of bundled');
    const code = readdirSync(join(outDir, 'assets')).filter((f) => f.endsWith('.js')).map((f) => readFileSync(join(outDir, 'assets', f), 'utf8')).join('\n');
    expect(code).toContain('https://www.openstreetmap.org/copyright');
    expect(code).not.toMatch(/__(APP_VERSION|SOURCE_URL|MAP_COPYRIGHT_URL)__/);
  }, 60000);

  it('earcut in three.js is still the version whose licence we ship', () => {
    const [, version] = readFileSync(join(ROOT, 'node_modules/three/src/extras/lib/earcut.js'), 'utf8').match(/earcut version ([\d.]+)/);
    expect(licenceTexts(ROOT)).toContain(`earcut ${version},`);
  });

  it('a build with a package that is not listed stops', () => {
    const stop = (id) => {
      const error = vi.fn();
      onlyListedPackages(ROOT).generateBundle.call({ error }, {}, { 'a.js': { modules: { [id]: {} } }, 'a.css': {} });
      return error.mock.calls.flat().join();
    };
    expect(stop('/x/node_modules/three/build/three.module.js')).toBe('');
    expect(stop('/x/web/src/App.jsx')).toBe('');
    expect(stop('/x/node_modules/@scope/thing/index.js?commonjs')).toContain('@scope/thing');
    expect(packageOf('/x/node_modules/a/node_modules/b/index.js')).toBe('b');
  });
});

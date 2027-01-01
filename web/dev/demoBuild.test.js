// `vite build --mode demo` (vite.config.js staticDemo). That the normal build has nothing of it is checked in
// fixtureApi.test.js, which builds that one.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterAll, beforeAll, expect, it } from 'vitest';
import demoTexts from '../src/lib/i18n/demo.js';

const WEB = fileURLToPath(new URL('..', import.meta.url));
const out = mkdtempSync(path.join(tmpdir(), 'web-demo-'));
let html = '';
let code = '';

beforeAll(() => {
  const env = { STARLIGHTBOX_SOURCE_URL: 'https://example.org/source', ...Object.fromEntries(Object.entries(process.env).filter(([k]) => k !== 'NODE_ENV' && !k.startsWith('VITEST'))) };
  const vite = path.join(WEB, 'node_modules/vite/bin/vite.js');
  execFileSync(process.execPath, [vite, 'build', '--mode', 'demo', '--outDir', out, '--emptyOutDir'], { cwd: WEB, env, stdio: 'pipe' });
  html = readFileSync(path.join(out, 'index.html'), 'utf8');
  code = readdirSync(path.join(out, 'assets')).filter((f) => f.endsWith('.js')).map((f) => readFileSync(path.join(out, 'assets', f), 'utf8')).join('\n');
}, 120_000);
afterAll(() => rmSync(out, { recursive: true, force: true }));

it('works in any folder: no address starts at the root', () => {
  expect(html).toMatch(/src="\.\/assets\//);
  expect(html).not.toMatch(/(src|href)="\//);
  expect(code).toMatch(/["'`]\.\/licences\.txt/);
  expect(code).not.toMatch(/["'`]\/licences\.txt/);
});

it('has the public name, and a rule against requests to other sites', () => {
  expect(html).toContain('<title>Starlightbox</title>');
  expect(html.replaceAll(/&#39;|&apos;/g, "'")).toMatch(/<meta http-equiv="Content-Security-Policy" content="default-src 'self';/);
  expect(code).toContain('Starlightbox');
});

it('has the static source, the label and its texts, and no address of a thumbnail on a server', () => {
  expect(code).toContain('/api/searches');
  expect(code).toContain(demoTexts.en['demo.label']);
  expect(code).toContain(demoTexts.nl['demo.label']);
  expect(code).not.toContain('/api/thumb/');
});

it('says the same in both languages', () => {
  expect(Object.keys(demoTexts.nl)).toEqual(Object.keys(demoTexts.en));
});

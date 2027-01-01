// The licence texts that go with the web build, as `licences.txt` next to index.html: MIT and ISC ask for the notice in
// every copy, and the minifier takes the comments out of the code. Used by vite.config.js.
//
// It lists every package that package-lock.json does not call a development dependency, and the parts that come along
// in another way. The build stops when a module of a package that is not listed ends up in it.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

export const FILE = 'licences.txt';

// three.js has a copy of earcut without its licence text (src/extras/lib/earcut.js).
const EARCUT = `ISC License

Copyright (c) 2024, Mapbox

Permission to use, copy, modify, and/or distribute this software for any purpose
with or without fee is hereby granted, provided that the above copyright notice
and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH
REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND
FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT,
INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS
OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER
TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF
THIS SOFTWARE.`;

/** The packages a browser gets: `{ name, version, licence }`, from package-lock.json in `root` (the web/ folder). */
export function shippedPackages(root) {
  const { packages } = JSON.parse(readFileSync(join(root, 'package-lock.json'), 'utf8'));
  return Object.entries(packages)
    .filter(([path, p]) => path && !p.dev)
    .map(([path, p]) => ({ name: path.split('node_modules/').pop(), version: p.version, licence: p.license }));
}

/** The licence at the top of thumbhash.js, a vendored file, without the comment marks. */
function thumbhashLicence(root) {
  const lines = readFileSync(join(root, 'src/lib/thumbhash.js'), 'utf8').split('\n');
  const from = lines.indexOf('// MIT License');
  const to = lines.findIndex((line, i) => i > from && !line.startsWith('//'));
  if (from < 0) throw new Error('licences: src/lib/thumbhash.js has no licence text any more');
  return lines.slice(from, to).map((line) => line.replace(/^\/\/ ?/, '')).join('\n');
}

/** Everything `licences.txt` says. */
export function licenceTexts(root) {
  const parts = shippedPackages(root).map(({ name, version }) => [
    `${name} ${version}`,
    readFileSync(join(root, 'node_modules', name, 'LICENSE'), 'utf8'),
  ]);
  parts.push(['earcut 3.0.2, a part of three', EARCUT]);
  parts.push(['thumbhash 0.1.1', thumbhashLicence(root)]);
  // Two small helpers of Vite itself. Its file goes on with the licences of tools that are not in the build.
  const vite = readFileSync(join(root, 'node_modules/vite/LICENSE.md'), 'utf8').split('# Licenses of bundled')[0];
  parts.push(['Vite', vite]);
  const line = '-'.repeat(80);
  return [
    'The web app contains code of these projects. Their licences:',
    ...parts.map(([title, text]) => `${line}\n${title}\n${line}\n\n${text.trim()}`),
    `${line}\nMap lines: made with Natural Earth, in the public domain.\n`,
  ].join('\n\n');
}

/** The package a module of the bundle comes from, or null for our own code and virtual modules. */
export const packageOf = (id) => id.split('node_modules/').pop().match(/^(@[^/]+\/[^/]+|[^/?]+)/)?.[0] ?? null;

/** Stops a build with a module of a package whose licence is not in the file. Also for `worker.plugins`. */
export function onlyListedPackages(root) {
  const listed = new Set(shippedPackages(root).map((p) => p.name));
  return {
    name: 'licences-complete',
    apply: 'build',
    generateBundle(_options, bundle) {
      const ids = Object.values(bundle).flatMap((chunk) => Object.keys(chunk.modules ?? {}));
      const missing = ids.filter((id) => id.includes('node_modules/') && !listed.has(packageOf(id)));
      if (missing.length) this.error(`${FILE} misses: ${[...new Set(missing.map(packageOf))].join(', ')}`);
    },
  };
}

/** Writes the file into the build. */
export function licences(root) {
  return {
    name: 'licences',
    apply: 'build',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: FILE, source: licenceTexts(root) });
    },
  };
}

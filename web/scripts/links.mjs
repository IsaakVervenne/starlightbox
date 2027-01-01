// The version of the app, and the two addresses outside it that the page links to, as settings of the build. Used by
// vite.config.js; the page reads them in src/lib/links.js. The version is the one line in constellation_core.
//
//   STARLIGHTBOX_SOURCE_URL         where the source code of this build is. Default: `repository.url` of package.json.
//                                    Without either, the page has no such link. Who runs a changed version for others
//                                    owes them that link (AGPL-3.0, section 13).
//   STARLIGHTBOX_MAP_COPYRIGHT_URL  what the credit on the map opens. Default: OpenStreetMap's copyright page.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import process from 'node:process';

// Read the same name as the API, including when Node runs the fixture server without a Vite transform.
const core = readFileSync(new URL('../../core/src/constellation_core/__init__.py', import.meta.url), 'utf8');
export const APP_NAME = core.match(/^APP_NAME = "([^"]+)"$/m)?.[1];
if (!APP_NAME) throw new Error('no APP_NAME in constellation_core');

const MAP_COPYRIGHT = 'https://www.openstreetmap.org/copyright';

/** The address, or an error: a wrong one would only show when somebody clicks it. */
function webAddress(name, value) {
  if (!/^https?:\/\/[^\s"'<>]+$/.test(value) || !URL.canParse(value)) throw new Error(`${name} is not a web address`);
  return value;
}

/** The version of the app, from the one place that has it. */
function appVersion(root) {
  const file = join(root, '..', 'core', 'src', 'constellation_core', '__init__.py');
  const [, version] = readFileSync(file, 'utf8').match(/^__version__ = "([^"]+)"$/m) ?? [];
  if (!version) throw new Error(`no version in ${file}`);
  return version;
}

/** Vite's `define` for src/lib/links.js. `root` is the web/ folder. */
export function buildLinks(root, env = process.env) {
  const { repository } = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'));
  // npm writes `git+https://….git`.
  const own = String(repository?.url ?? '').replace(/^git\+/, '').replace(/\.git$/, '');
  const source = env.STARLIGHTBOX_SOURCE_URL || env.CONSTELLATION_SOURCE_URL || own;
  const map = env.STARLIGHTBOX_MAP_COPYRIGHT_URL || env.CONSTELLATION_MAP_COPYRIGHT_URL || MAP_COPYRIGHT;
  return {
    __APP_VERSION__: JSON.stringify(appVersion(root)),
    __SOURCE_URL__: JSON.stringify(source && webAddress('STARLIGHTBOX_SOURCE_URL', source)),
    __MAP_COPYRIGHT_URL__: JSON.stringify(webAddress('STARLIGHTBOX_MAP_COPYRIGHT_URL', map)),
  };
}

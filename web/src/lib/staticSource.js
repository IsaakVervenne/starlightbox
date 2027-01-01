// The demo's data without a server: a `fetch` that answers the routes of docs/specs/api.md from plain files next
// to the page. demo/make.py wrote those files down from a real server, so everything behind `fetch` stays as it is.
// Only `vite build --mode demo` has this file in it (vite.config.js staticDemo).
//
//   data/current.json            the answer of GET /api/current
//   data/snapshot/<file>         the files of the snapshot; the captions unpacked, as a static host does not say `gzip`
//   data/cells/<index>.webp      the 128 px pictures of POST /api/cells
//   data/photos/<uuid>.webp      one larger picture per photo, for the hover card and the detail panel
//   data/similar/<uuid>.json     the answers of GET /api/similar/{uuid}
//   data/searches.json           { query: [uuid, …] }: the prepared searches, best photo first
import { CELL } from './cells.js';

/** The route that only this source has: the prepared searches, for the label (components/DemoShell.jsx). */
export const SEARCHES = '/api/searches';

const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
/** An error as api.md §2 sends it; the page has its own text for the code (i18n/demo.js). */
const refuse = (status, code) => json({ error: { code, message: code } }, status);

/** A search without its capitals and double spaces: what a person types is compared like this. */
const plain = (q) => q.trim().toLowerCase().replace(/\s+/g, ' ');

/** The body of api.md §8.2 for `cells`: [index, status, bytes] each. */
function cellsBody(cells) {
  const body = new Uint8Array(cells.reduce((size, [, , bytes]) => size + 12 + bytes.length, 8));
  const view = new DataView(body.buffer);
  body.set([0x43, 0x45, 0x4c, 0x4c]); // "CELL"
  view.setUint16(4, 1, true);
  view.setUint16(6, cells.length, true);
  let at = 8;
  for (const [index, status, bytes] of cells) {
    view.setUint32(at, index, true);
    view.setUint8(at + 4, status);
    view.setUint32(at + 8, bytes.length, true);
    body.set(bytes, at + 12);
    at += 12 + bytes.length;
  }
  return body;
}

export const photoUrl = (base, uuid) => `${base}photos/${uuid}.webp`;

/**
 * @param {string} base  the folder with the files, relative to the page, ending in `/`
 * @param {typeof globalThis.fetch} fetch  the browser's own
 * @returns {typeof globalThis.fetch}
 */
export function createStaticFetch(base, fetch) {
  const kept = new Map(); // the two small files that are asked for again and again
  const keep = (file) => {
    if (!kept.has(file)) {
      const answer = fetch(base + file).then((res) => (res.ok ? res.json() : Promise.reject(new TypeError(`${file}: HTTP ${res.status}`))));
      answer.catch(() => kept.delete(file));
      kept.set(file, answer);
    }
    return kept.get(file);
  };

  async function cell(index, signal) {
    const none = new Uint8Array(0);
    try {
      const res = await fetch(`${base}cells/${index}.webp`, { signal });
      return res.ok ? [index, CELL.OK, new Uint8Array(await res.arrayBuffer())] : [index, CELL.ERROR, none];
    } catch {
      return [index, CELL.PENDING, none]; // the connection: asked again later
    }
  }

  return async function staticFetch(input, options = {}) {
    const url = String(input);
    if (!url.startsWith('/')) return fetch(input, options); // a file of the demo itself
    const { pathname, searchParams } = new URL(url, 'http://demo.invalid');
    const { signal } = options;
    if (pathname === '/api/current') return json(await keep('current.json'));
    if (pathname === SEARCHES) return json(Object.keys(await keep('searches.json')));
    if (pathname === '/api/search') {
      const searches = await keep('searches.json');
      const typed = plain(searchParams.get('q') ?? '');
      const query = Object.keys(searches).find((q) => plain(q) === typed);
      // The one code after which the page offers no "Try again"; its text here is the demo's (i18n/demo.js).
      if (query === undefined) return refuse(400, 'bad_query');
      const results = searches[query].map((id) => ({ id, score: 0 }));
      return json({ k: Math.max(1, results.length), results });
    }
    if (pathname === '/api/cells') {
      const { indices } = JSON.parse(options.body);
      return new Response(cellsBody(await Promise.all(indices.map((i) => cell(i, signal)))));
    }
    const [, kind, name] = /^\/(snapshots\/[^/]+|api\/similar)\/([\w.-]+)$/.exec(pathname) ?? [];
    if (kind === 'api/similar') return fetch(`${base}similar/${name}.json`, { signal });
    if (kind) return fetch(`${base}snapshot/${name.replace(/\.gz$/, '')}`, { signal });
    return refuse(404, 'not_found');
  };
}

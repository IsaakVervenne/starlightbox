// The source manager (docs/specs/sources.md, api.md §13): which photos Starlightbox leaves out, by folder,
// album, person, period or type. The rules live on the server (the API writes them, the builder reads them); this file
// holds the pure parts the page and the "Sources" block share, and the three calls.
//
// Hiding is at once: after a save the page asks `GET /api/hidden` for the stars of the snapshot on screen that the
// rules leave out and hands them to the layout Worker alongside the archive filter, so Clusters and Calendar
// re-pack right away and the hidden stars leave the fold, legend counts and crowd values. `withoutHidden` stays as an
// idempotent fallback while a new layout is still in flight.
//
// Folder paths, album and person names arrive from the API for this browser only; nothing here logs them.
import { ApiError, getJson, request } from './api.js';
import { LEFT_OUT } from '../worker/handler.js';
import { t } from './i18n.js';

/** The kinds of rule, in the order of the file (sources.md §2). */
export const KINDS = Object.freeze(['folders', 'albums', 'people', 'periods', 'types']);
/** The types a rule can name. */
export const TYPES = Object.freeze([
  { key: 'video', get label() { return t('sources.type.video'); } },
  { key: 'screenshot', get label() { return t('sources.type.screenshot'); } },
]);

const DATE = /^\d{4}-\d{2}-\d{2}$/;
const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);

/** No rules. */
export const emptyRules = () => ({ folders: [], albums: [], people: [], periods: [], types: [] });

/** A sorted copy without duplicates. */
const sortedSet = (list) => [...new Set(list)].sort();

/**
 * The `exclude` object of an answer, as the page keeps it: every kind present, sorted, only well-formed entries. The
 * server checks again on a save; this only keeps a strange answer from breaking the form.
 */
export function cleanRules(raw) {
  const r = isObject(raw) ? raw : {};
  const strings = (v) => (Array.isArray(v) ? v.filter((x) => typeof x === 'string' && x !== '') : []);
  const periods = Array.isArray(r.periods)
    ? r.periods.filter((p) => isObject(p) && DATE.test(p.from) && DATE.test(p.to)).map((p) => ({ from: p.from, to: p.to }))
    : [];
  periods.sort((a, b) => (a.from === b.from ? a.to.localeCompare(b.to) : a.from.localeCompare(b.from)));
  return {
    folders: sortedSet(strings(r.folders).map((f) => (f.length > 1 ? f.replace(/\/+$/, '') : f))),
    albums: sortedSet(strings(r.albums)),
    people: sortedSet(strings(r.people)),
    periods,
    types: sortedSet(strings(r.types).filter((type) => TYPES.some((x) => x.key === type))),
  };
}

/** Whether two sets of rules are the same (both cleaned). */
export const sameRules = (a, b) => JSON.stringify(cleanRules(a)) === JSON.stringify(cleanRules(b));

/** How many rules there are in all. */
export const ruleCount = (rules) => KINDS.reduce((sum, k) => sum + (rules?.[k]?.length ?? 0), 0);

/** `list` with `value` added (`on`) or taken out, sorted. */
export function toggled(list, value, on) {
  const rest = list.filter((x) => x !== value);
  return on ? sortedSet([...rest, value]) : rest;
}

/**
 * The saved rules on albums and people that the choices do not list, because Immich deleted them or does not give them
 * now. Such a rule can hold new photos back (sources.md §3), so it must be possible to take it out.
 */
export function unseenRules(rules, choices) {
  const without = (list, shown, key) => {
    const known = new Set((Array.isArray(shown) ? shown : []).map((x) => x[key]));
    return (list ?? []).filter((x) => !known.has(x));
  };
  return { albums: without(rules?.albums, choices?.albums, 'id'), people: without(rules?.people, choices?.people, 'key') };
}

/** Whether a period can be saved: both dates, the first not after the last. */
export const validPeriod = (p) => DATE.test(p?.from ?? '') && DATE.test(p?.to ?? '') && p.from <= p.to;

/** The folder rules that cover `path`: the folder itself or one of its parents. */
export function coveringFolder(path, folders) {
  return folders.find((f) => path === f || path.startsWith(`${f}/`)) ?? null;
}

/** A folder with a rule, without the rules of its subfolders (a parent covers them, sources.md §3). */
export function withFolder(folders, path, on) {
  if (!on) return folders.filter((f) => f !== path);
  return sortedSet([...folders.filter((f) => !f.startsWith(`${path}/`)), path]);
}

/**
 * The folder tree of `choices.folders` (parents before children, api.md §13.2): nodes `{ path, name, count,
 * children }`. A node whose parent is missing (the list was cut) hangs under the nearest parent that is there.
 */
export function folderTree(nodes) {
  const roots = [];
  const byPath = new Map();
  const list = Array.isArray(nodes) ? nodes : [];
  for (const n of list) {
    if (!n || typeof n.path !== 'string' || !n.path.startsWith('/')) continue;
    const node = { path: n.path, name: n.path.slice(n.path.lastIndexOf('/') + 1) || n.path, count: Number(n.count) || 0, children: [] };
    byPath.set(n.path, node);
    let parent = null;
    for (let at = n.path.lastIndexOf('/'); at > 0 && !parent; at = n.path.lastIndexOf('/', at - 1)) {
      parent = byPath.get(n.path.slice(0, at)) ?? null;
    }
    (parent ? parent.children : roots).push(node);
  }
  return roots;
}

/**
 * The folders open when "Sources" opens: the top level, so the tree shows where the photos are, and every parent of
 * a folder the rules leave out, so a saved choice is in sight.
 * @param {{ path: string }[]} tree  folderTree's roots
 * @param {string[]} excluded        the rules' folders
 */
export function openAtStart(tree, excluded) {
  const open = new Set((tree ?? []).map((n) => n.path));
  for (const path of excluded ?? []) {
    for (let at = path.indexOf('/', 1); at > 0; at = path.indexOf('/', at + 1)) open.add(path.slice(0, at));
  }
  return open;
}

// ---------------------------------------------------------------------------------------------------------------
// Hiding at once
// ---------------------------------------------------------------------------------------------------------------

/**
 * The stars `GET /api/hidden` names, as a Uint8Array of n (1 = hidden), or null when it hides none. An answer for
 * another point count (another snapshot) or with a broken bitset hides nothing.
 * @param {{ bits?: string, n?: number, count?: number }} body
 * @param {number} n  the snapshot's point count
 */
export function hiddenMask(body, n) {
  if (!body || body.n !== n || typeof body.bits !== 'string' || !body.count) return null;
  let raw;
  try {
    raw = atob(body.bits);
  } catch {
    return null;
  }
  if (raw.length !== Math.ceil(n / 8)) return null;
  const out = new Uint8Array(n);
  let any = false;
  for (let i = 0; i < n; i += 1) {
    if ((raw.charCodeAt(i >> 3) >> (i & 7)) & 1) {
      out[i] = 1;
      any = true;
    }
  }
  return any ? out : null;
}

/**
 * The layout's fold with the hidden stars left out, like the archive filter leaves stars out (contracts.md §7): their
 * value index becomes LEFT_OUT and the counts drop. The page's mask, the legend's counts and its people follow from
 * it. Without hidden stars the fold itself comes back.
 */
export function withoutHidden(fold, hidden) {
  if (!fold || !hidden || hidden.length !== fold.valueIndex.length) return fold;
  let needsChange = false;
  for (let i = 0; i < hidden.length; i += 1) {
    if (hidden[i] && fold.valueIndex[i] !== LEFT_OUT) {
      needsChange = true;
      break;
    }
  }
  if (!needsChange) return fold;
  const valueIndex = Uint16Array.from(fold.valueIndex);
  const counts = new Array(fold.values.length).fill(0);
  for (let i = 0; i < valueIndex.length; i += 1) {
    if (hidden[i]) valueIndex[i] = LEFT_OUT;
    else if (valueIndex[i] !== LEFT_OUT) counts[valueIndex[i]] += 1;
  }
  return { ...fold, counts, valueIndex };
}

/** The legend's mask (1 = shown, or null) with the hidden stars taken out: what the crowd values count. */
export function shownWithout(legendMask, hidden) {
  if (!hidden) return legendMask;
  const out = new Uint8Array(hidden.length);
  for (let i = 0; i < out.length; i += 1) out[i] = !hidden[i] && (!legendMask || legendMask[i]) ? 1 : 0;
  return out;
}

// ---------------------------------------------------------------------------------------------------------------
// What the block says
// ---------------------------------------------------------------------------------------------------------------

/** The line about the rules file (sources.md §4): what applies now. */
export function stateText(state, count) {
  if (state === 'corrupt' || state === 'restored') return t(`sources.${state}`);
  if (state === 'missing' || !count) return t('sources.noRules');
  return t('sources.rules', { n: count });
}

/** The line about the stars hidden on screen now. */
export function hiddenText(hidden) {
  if (!hidden || hidden.state === 'corrupt') return '';
  const count = hidden.count ?? 0;
  return count === 0 ? t('sources.noneHidden') : t('sources.hidden', { n: count });
}

// ---------------------------------------------------------------------------------------------------------------
// The calls (api.md §13)
// ---------------------------------------------------------------------------------------------------------------

/** `GET /api/sources`: the rules and every choice with its count. @throws {ApiError} */
export async function loadSources(options = {}) {
  const body = await getJson('/api/sources', options);
  if (!isObject(body) || !isObject(body.choices) || !Number.isInteger(body.revision)) {
    throw new ApiError('bad_response', { rule: 'not a §13 sources answer' });
  }
  return { ...body, exclude: cleanRules(body.exclude) };
}

/**
 * `PUT /api/sources`: save `exclude` over `revision`, the one this page read. A save from an older page is
 * `sources_changed`. @throws {ApiError}
 */
export async function saveSources(revision, exclude, { fetch: fetchFn, onUnauthenticated, signal } = {}) {
  const res = await request('/api/sources', {
    method: 'PUT',
    body: JSON.stringify({ revision, exclude: cleanRules(exclude) }),
    headers: { 'Content-Type': 'application/json' },
    fetch: fetchFn,
    onUnauthenticated,
    signal,
  });
  let body;
  try {
    body = await res.json();
  } catch (cause) {
    throw new ApiError('bad_response', { status: res.status, rule: 'body unreadable', cause });
  }
  return { ...body, exclude: cleanRules(body?.exclude) };
}

/** `GET /api/hidden?version=`: the stars of that version the rules leave out. @throws {ApiError} */
export async function loadHidden(version, options = {}) {
  return getJson(`/api/hidden?version=${encodeURIComponent(version)}`, options);
}

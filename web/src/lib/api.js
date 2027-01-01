// The client for the API routes the front end calls after the snapshot has loaded (docs/specs/api.md §8–§10): relative
// URLs only (api.md §1), one error type for every failure, and the 401 rule of api.md §3.1. The snapshot download has
// its own reader in snapshot.js.
import { errorText, liveMessage, t } from './i18n.js';

// The two failures that have no api.md code: `network`, the API was not reached, and `bad_response`, it answered
// something that is not the contract. Like the codes, both have a text in i18n.js that says what the user can do
// (user-facing errors say what can be done).

/**
 * Every failure of a call. `code` is the api.md §2 code the API sent, else `network` (no answer) or `bad_response` (an
 * answer outside the contract). `message` may be shown as is: the text of `code` in the language on screen, each time
 * it is read, so an error that stays on screen follows a change. `sent` is the API's own message, used only for a code
 * this build does not know. `retryAfter` is the `Retry-After` header in seconds, or null. `rule` names the failed
 * check in English for the console: never a value from the data.
 */
export class ApiError extends Error {
  constructor(code, { sent = null, status = 0, retryAfter = null, rule = null, cause } = {}) {
    super(undefined, cause === undefined ? undefined : { cause });
    liveMessage(this, () => errorText(code, sent) ?? t('error.bad_response'));
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
    this.retryAfter = retryAfter;
    this.rule = rule;
  }
}

const badResponse = (rule, status = 200) => new ApiError('bad_response', { status, rule });

/**
 * `Retry-After` in whole seconds, or null. api.md §2 sends seconds; the HTTP-date form (RFC 9110) is read too, so a
 * proxy in between cannot turn a retry hint into no hint.
 */
export function parseRetryAfter(value, now = Date.now()) {
  if (typeof value !== 'string') return null;
  const text = value.trim();
  if (/^[0-9]+$/.test(text)) return Number.parseInt(text, 10);
  if (!/^[a-z]{3}/i.test(text)) return null; // every HTTP-date form starts with the day name
  const at = Date.parse(text);
  return Number.isNaN(at) ? null : Math.max(0, Math.ceil((at - now) / 1000));
}

/** The navigation of api.md §3.1: to the login page, and back to the current path and query after the login. */
export function goToLogin() {
  if (typeof location === 'undefined') return;
  location.assign(`/login?next=${encodeURIComponent(location.pathname + location.search)}`);
}

/** The ApiError for a non-2xx answer: the api.md §2 body when there is one, else `bad_response`. */
export async function errorFrom(res) {
  const retryAfter = parseRetryAfter(res.headers.get('Retry-After'));
  let body = null;
  try {
    body = await res.json();
  } catch {
    // Not the api.md shape (a proxy's HTML page, a dev server's 404): handled below.
  }
  const { code, message } = body?.error ?? {};
  if (typeof code === 'string' && code !== '') {
    if (errorText(code, message) !== null) return new ApiError(code, { sent: message, status: res.status, retryAfter });
  }
  return new ApiError('bad_response', {
    status: res.status,
    retryAfter,
    rule: `HTTP ${res.status} without an error body`,
  });
}

const isAbort = (err, signal) => signal?.aborted || err?.name === 'AbortError';

/**
 * One call to the API. Resolves with the Response of a 2xx answer; rejects with an ApiError otherwise. A `401` first
 * calls `onUnauthenticated` (by default the navigation to `/login`). An abort through `signal` rejects with the
 * AbortError itself, so the caller can tell a dropped search from a failed one.
 * @returns {Promise<Response>}
 */
export async function request(
  url,
  { method = 'GET', body, headers, signal, fetch: fetchFn = globalThis.fetch, onUnauthenticated = goToLogin } = {},
) {
  let res;
  try {
    res = await fetchFn(url, { method, body, headers, signal, credentials: 'same-origin' });
  } catch (cause) {
    if (isAbort(cause, signal)) throw cause;
    throw new ApiError('network', { rule: 'fetch failed', cause });
  }
  if (res.status === 401) {
    onUnauthenticated();
    throw await errorFrom(res);
  }
  if (!res.ok) throw await errorFrom(res);
  return res;
}

/** Reads a 2xx body; a body that breaks off is a network error, one that is not the contract is `bad_response`. */
async function readBody(res, read, signal) {
  try {
    return await read(res);
  } catch (cause) {
    if (isAbort(cause, signal)) throw cause;
    if (cause instanceof TypeError) throw new ApiError('network', { rule: 'body failed', cause });
    throw new ApiError('bad_response', { status: res.status, rule: 'body unreadable', cause });
  }
}

/** `GET url` and its JSON body. @throws {ApiError} */
export async function getJson(url, options = {}) {
  const res = await request(url, { ...options, method: 'GET' });
  return readBody(res, (r) => r.json(), options.signal);
}

/**
 * `POST url` with a JSON body and the binary answer as one ArrayBuffer (`/api/cells`, api.md §8). The JSON
 * `Content-Type` is what api.md §3.5 demands of a `POST`.
 * @returns {Promise<ArrayBuffer>}
 * @throws {ApiError}
 */
export async function postBinary(url, value, options = {}) {
  const res = await request(url, {
    ...options,
    method: 'POST',
    body: JSON.stringify(value),
    headers: { 'Content-Type': 'application/json' },
  });
  return readBody(res, (r) => r.arrayBuffer(), options.signal);
}

/**
 * The optional features of this server, from `/api/current` (api.md §7.2): `search` (by meaning) and `similar`. A
 * server that does not name one has it, so the dev fixture API, which has both, needs no field. `sources` (the source
 * manager, §13) is the other way round: only a server that says `true` has it, so the dev fixture API, which
 * has no rules file, shows no "Sources". The street-level map (`map`) too: only a server that says `true` has
 * one, so the dev server never asks for tiles.
 * @returns {Promise<{search: boolean, similar: boolean, sources: boolean, map: boolean}>}
 * @throws {ApiError}
 */
export async function loadFeatures(options = {}) {
  const { features } = (await getJson('/api/current', options)) ?? {};
  return {
    search: features?.search !== false,
    similar: features?.similar !== false,
    sources: features?.sources === true,
    map: features?.map === true,
  };
}

/**
 * Asks the API whether the session still holds; a 401 goes to the login page as everywhere. For a picture an `<img>`
 * loads itself: the element only says that it failed, never why.
 */
export async function checkSession(options = {}) {
  try {
    await getJson('/api/current', options);
  } catch {
    // Anything but a 401 is the picture's own failure, which the caller already shows.
  }
}

let sessionChannel = null; // to the other tabs; one object per page, because it does not hear its own messages

/**
 * Keeps a page from showing photos after the session ended. The version poll ignores a 401, so without this
 * another tab would keep its star map after `logout()` here: it goes to the login page too. And Back can restore a
 * page from the browser's memory without any request: such a page is blanked and loaded again, so the API checks the
 * cookie. main.jsx calls this once.
 */
export function watchSession({
  target = window,
  channel = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel('constellation:session'),
  leave = goToLogin,
  reload = () => {
    document.documentElement.style.display = 'none';
    location.reload();
  },
} = {}) {
  sessionChannel = channel;
  channel?.addEventListener('message', () => leave());
  target.addEventListener('pageshow', (e) => e.persisted && reload());
}

/**
 * `POST /logout` (api.md §3.6), then the login page, here and in the other tabs. `fetch` follows the 303 to `/login`,
 * which the API answers with the page itself only when the cookie is gone; with a cookie that still counts it sends
 * the browser on to `/`. So the final path tells whether the session ended, and anything but `/login` rejects instead
 * of leaving the page.
 * @throws {ApiError}
 */
export async function logout({ go = (path) => { location.href = path; }, ...options } = {}) {
  const res = await request('/logout', { ...options, method: 'POST' });
  if (new URL(res.url, 'http://localhost').pathname !== '/login') throw badResponse('logout did not end at /login', res.status);
  sessionChannel?.postMessage('logout');
  go('/login');
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const U32_MAX = 4294967295;

/**
 * The URL of an asset's 250 px thumbnail (`thumbnail`) or Immich preview (`preview`), api.md §9. `v` is the point's
 * `thumbVersion` from points.bin; the client never asks for a point whose `thumbVersion` is 0 (snapshot.md §5), so
 * this throws for it instead of building a URL that can only fail.
 */
export function thumbUrl(uuid, v, size = 'thumbnail') {
  if (!UUID.test(uuid)) throw new TypeError('thumbUrl: not a canonical UUID');
  if (!Number.isInteger(v) || v < 1 || v > U32_MAX) throw new TypeError('thumbUrl: v must be a thumbVersion ≥ 1');
  if (size !== 'thumbnail' && size !== 'preview') throw new TypeError('thumbUrl: size is thumbnail or preview');
  const query = size === 'thumbnail' ? `v=${v}` : `size=preview&v=${v}`;
  return `/api/thumb/${uuid}?${query}`;
}

/** Checks the api.md §10.1 shape and returns it; anything else is `bad_response`. */
function checkResults(body) {
  const { k, results } = body ?? {};
  if (!Number.isInteger(k) || k < 1 || !Array.isArray(results) || results.length > k) {
    throw badResponse('not a §10.1 result list');
  }
  for (const r of results) {
    if (typeof r?.id !== 'string' || !UUID.test(r.id)) throw badResponse('result without a UUID');
    if (typeof r.score !== 'number' || !(r.score >= -1 && r.score <= 1)) throw badResponse('score out of range');
  }
  return { k, results };
}

const kParam = (k) => (k === undefined ? '' : `&k=${encodeURIComponent(k)}`);

/**
 * `GET /api/search` (api.md §10.2): the `k` assets nearest to the text `q`, best first. The query text goes into the
 * URL only; it never reaches a log here (AGENTS.md, Limits). The API may take up to about 55 s; the caller
 * drops an outdated answer through `signal`.
 * @returns {Promise<{k: number, results: {id: string, score: number}[]}>}
 * @throws {ApiError}
 */
export async function search(q, { k, ...options } = {}) {
  return checkResults(await getJson(`/api/search?q=${encodeURIComponent(q)}${kParam(k)}`, options));
}

/**
 * `GET /api/similar/{uuid}` (api.md §10.3): the `k` assets nearest to this one, best first, itself left out.
 * @returns {Promise<{k: number, results: {id: string, score: number}[]}>}
 * @throws {ApiError}
 */
export async function similar(uuid, { k, ...options } = {}) {
  const query = k === undefined ? '' : `?k=${encodeURIComponent(k)}`;
  return checkResults(await getJson(`/api/similar/${encodeURIComponent(uuid)}${query}`, options));
}

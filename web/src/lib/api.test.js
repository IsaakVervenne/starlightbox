import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ERRORS as FIXTURE_ERRORS, handle } from '../../dev/fixtureApi.js';
import {
  ApiError,
  checkSession,
  errorFrom,
  getJson,
  goToLogin,
  loadFeatures,
  logout,
  parseRetryAfter,
  postBinary,
  request,
  search,
  similar,
  thumbUrl,
  watchSession,
} from './api.js';
import { setLanguage, t } from './i18n.js';
import en from './i18n/en.js';
import nl from './i18n/nl.js';

// The Dutch texts, word for word; i18n.test.js covers English.
setLanguage('nl');

const DIR = fileURLToPath(new URL('../../../fixtures/snapshot-2000/', import.meta.url));
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** The rows of api.md §2's error table: code → [status, English message, Dutch message]. */
function specErrors() {
  const spec = readFileSync(new URL('../../../docs/specs/api.md', import.meta.url), 'utf8');
  const table = spec.slice(spec.indexOf('## 2. Errors'), spec.indexOf('## 3. Authentication'));
  const rows = {};
  for (const m of table.matchAll(/^\| (\d{3}) \| `([a-z_]+)` \| (.+?) \| (.+?) \| .+ \|$/gm)) rows[m[2]] = [Number(m[1]), m[3], m[4]];
  return rows;
}

const jsonResponse = (status, value, headers = {}) =>
  new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json', ...headers } });

/** A fetch that answers through the dev plugin's handler on the committed fixture (no socket). */
function fixtureFetch() {
  return vi.fn(async (url, init = {}) => {
    const out = await handle({ method: init.method ?? 'GET', url, headers: {}, body: init.body }, { dir: DIR });
    return new Response(out.status === 304 ? null : out.body, { status: out.status, headers: out.headers });
  });
}

async function rejection(promise) {
  try {
    await promise;
  } catch (err) {
    return err;
  }
  throw new Error('expected a rejection');
}

afterEach(() => vi.unstubAllGlobals());

describe('the error table', () => {
  it('has every api.md §2 code the front end can get, with its message in both languages word for word', () => {
    const spec = specErrors();
    expect(Object.keys(spec)).toHaveLength(30); // the table as it stands; a new code must be added here and in api.js
    const { too_many_attempts: loginOnly, ...frontEnd } = spec;
    expect(loginOnly[0]).toBe(429); // only the HTML login page answers it (api.md §3.3)
    const own = ['network', 'bad_response']; // no answer, or one outside the contract: the front end's own two
    for (const [k, texts] of [en.texts, nl.texts].entries()) {
      const codes = Object.keys(texts).flatMap((key) => (key.startsWith('error.') ? [key.slice('error.'.length)] : []));
      expect(codes.sort()).toEqual([...Object.keys(frontEnd), ...own].sort());
      for (const [code, row] of Object.entries(frontEnd)) {
        expect(texts[`error.${code}`].replaceAll('{app}', 'Starlightbox'), code).toBe(row[k + 1]);
      }
    }
  });

  it('agrees with the dev fixture API on every code they share', () => {
    const spec = specErrors();
    for (const [code, [status, message]] of Object.entries(FIXTURE_ERRORS)) {
      expect([spec[code][0], spec[code][2]], code).toEqual([status, message]);
    }
  });
});

describe('request and its errors', () => {
  const spec = specErrors();

  for (const [code, [status, , message]] of Object.entries(spec).filter(([c]) => c !== 'too_many_attempts')) {
    it(`parses ${status} ${code} with its message and Retry-After`, async () => {
      const fetch = vi.fn(async () => jsonResponse(status, { error: { code, message } }, { 'Retry-After': '30' }));
      const onUnauthenticated = vi.fn();
      const err = await rejection(request('/api/x', { fetch, onUnauthenticated }));
      expect(err).toBeInstanceOf(ApiError);
      expect(err).toMatchObject({ name: 'ApiError', code, status, message, retryAfter: 30 });
      expect(onUnauthenticated).toHaveBeenCalledTimes(code === 'unauthenticated' ? 1 : 0);
    });
  }

  it('gives retryAfter null without the header', async () => {
    const body = { error: { code: 'busy', message: t('error.busy') } };
    const err = await rejection(request('/api/x', { fetch: async () => jsonResponse(503, body) }));
    expect(err).toMatchObject({ code: 'busy', retryAfter: null });
  });

  it('translates the code, whatever language the API answered in, and again after a change', async () => {
    const answer = { error: { code: 'busy', message: 'Starlightbox is busy. Try again in a moment.' } };
    const err = await rejection(request('/api/x', { fetch: async () => jsonResponse(503, answer) }));
    expect(err.message).toBe('Starlightbox is even druk. Probeer het zo meteen opnieuw.');
    setLanguage('en');
    expect(err.message).toBe('Starlightbox is busy. Try again in a moment.');
    setLanguage('nl');
  });

  it("shows the API's own message for a code this build does not know", async () => {
    const answer = { error: { code: 'from_the_future', message: 'Iets nieuws.' } };
    const err = await rejection(request('/api/x', { fetch: async () => jsonResponse(500, answer) }));
    expect(err).toMatchObject({ code: 'from_the_future', message: 'Iets nieuws.' });
  });

  it('falls back to its own message when the body names a code without one', async () => {
    const fetch = async () => jsonResponse(503, { error: { code: 'search_paused' } }, { 'Retry-After': '30' });
    const err = await rejection(request('/api/search?q=x', { fetch }));
    expect(err).toMatchObject({ code: 'search_paused', message: t('error.search_paused'), retryAfter: 30 });
  });

  it('turns an answer outside the contract into bad_response, keeping status and Retry-After', async () => {
    const html = async () => new Response('<h1>Bad Gateway</h1>', { status: 502, headers: { 'Retry-After': '10' } });
    expect(await rejection(request('/api/x', { fetch: html }))).toMatchObject({
      code: 'bad_response',
      status: 502,
      retryAfter: 10,
      rule: 'HTTP 502 without an error body',
    });
    const odd = async () => jsonResponse(500, { error: { code: 'from_the_future' } });
    expect(await rejection(request('/api/x', { fetch: odd }))).toMatchObject({ code: 'bad_response', status: 500 });
    expect((await rejection(request('/api/x', { fetch: odd }))).message).toMatch(/^Starlightbox gaf/);
  });

  it('gives a network failure a Dutch message of its own', async () => {
    const fetch = async () => {
      throw new TypeError('Failed to fetch');
    };
    const err = await rejection(request('/api/x', { fetch }));
    expect(err).toMatchObject({ code: 'network', status: 0, retryAfter: null, rule: 'fetch failed' });
    expect(err.message).toBe('Starlightbox is niet bereikbaar. Controleer je verbinding en probeer het opnieuw.');
    expect(err.cause).toBeInstanceOf(TypeError);
  });

  it('passes an abort through as it is', async () => {
    const controller = new AbortController();
    const fetch = async (url, { signal }) => {
      controller.abort();
      signal.throwIfAborted();
    };
    const err = await rejection(request('/api/x', { fetch, signal: controller.signal }));
    expect(err).not.toBeInstanceOf(ApiError);
    expect(err.name).toBe('AbortError');
  });

  it('sends the browser to /login on a 401 by default, with the current path and query', async () => {
    const assign = vi.fn();
    vi.stubGlobal('location', { pathname: '/', search: '?view=kaart&q=a b', assign });
    const body = { error: { code: 'unauthenticated', message: t('error.unauthenticated') } };
    const err = await rejection(request('/api/search?q=x', { fetch: async () => jsonResponse(401, body) }));
    expect(err.code).toBe('unauthenticated');
    expect(assign).toHaveBeenCalledWith(`/login?next=${encodeURIComponent('/?view=kaart&q=a b')}`);
  });

  it('goToLogin does nothing outside a browser', () => {
    expect(() => goToLogin()).not.toThrow();
  });

  it('errorFrom reads a Response on its own', async () => {
    const body = { error: { code: 'not_found', message: t('error.not_found') } };
    expect(await errorFrom(jsonResponse(404, body))).toMatchObject({ code: 'not_found', status: 404 });
  });

  it('asks with relative URLs and credentials: same-origin', async () => {
    const fetch = vi.fn(async () => jsonResponse(200, { ok: true }));
    expect(await getJson('/api/current', { fetch })).toEqual({ ok: true });
    expect(fetch).toHaveBeenCalledWith('/api/current', expect.objectContaining({ method: 'GET', credentials: 'same-origin' }));
  });

  it('getJson turns a 200 that is not JSON into bad_response', async () => {
    const fetch = async () => new Response('<html>', { status: 200 });
    expect(await rejection(getJson('/api/current', { fetch }))).toMatchObject({ code: 'bad_response', status: 200 });
  });
});

describe('parseRetryAfter', () => {
  it('reads seconds and the HTTP-date form, and nothing else', () => {
    const now = Date.parse('2026-12-18T12:00:00Z');
    expect(parseRetryAfter('5')).toBe(5);
    expect(parseRetryAfter(' 30 ')).toBe(30);
    expect(parseRetryAfter('0')).toBe(0);
    expect(parseRetryAfter('Fri, 18 Dec 2026 12:01:00 GMT', now)).toBe(60);
    expect(parseRetryAfter('Fri, 18 Dec 2026 11:00:00 GMT', now)).toBe(0);
    for (const bad of [null, undefined, '', '-1', '1.5', '5s', 'soon', '1e3']) expect(parseRetryAfter(bad), bad).toBeNull();
  });
});

describe('postBinary', () => {
  it('posts JSON with the Content-Type api.md §3.5 demands and returns the body as an ArrayBuffer', async () => {
    const fetch = vi.fn(async () => new Response(new Uint8Array([1, 2, 3]), { status: 200 }));
    const buf = await postBinary('/api/cells', { version: 'v', indices: [1] }, { fetch });
    expect(buf).toBeInstanceOf(ArrayBuffer);
    expect([...new Uint8Array(buf)]).toEqual([1, 2, 3]);
    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe('/api/cells');
    expect(init).toMatchObject({
      method: 'POST',
      body: '{"version":"v","indices":[1]}',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
    });
  });
});

describe('loadFeatures', () => {
  const features = (body) => loadFeatures({ fetch: vi.fn(async () => jsonResponse(200, body)) });

  it('reads the flags of /api/current, and a server that names none has both', async () => {
    expect(await features({ features: { search: false, similar: false } })).toEqual({ search: false, similar: false, sources: false, map: false });
    expect(await features({ features: { search: true, similar: false, sources: true } })).toEqual({ search: true, similar: false, sources: true, map: false });
    expect(await features({})).toEqual({ search: true, similar: true, sources: false, map: false });
    expect(await features({ features: { sources: 'yes' } })).toMatchObject({ sources: false });
    expect(await loadFeatures({ fetch: fixtureFetch() })).toEqual({ search: true, similar: true, sources: false, map: false });
  });

  it('has the street-level map only when the server says true: the dev server never asks for tiles', async () => {
    expect((await features({ features: { map: true } })).map).toBe(true);
    for (const map of [false, 'true', 1, null]) expect((await features({ features: { map } })).map).toBe(false);
  });
});

describe('checkSession', () => {
  it('goes to the login page on a 401 only, and never rejects', async () => {
    for (const [status, times] of [[200, 0], [502, 0], [401, 1]]) {
      const onUnauthenticated = vi.fn();
      await checkSession({ fetch: vi.fn(async () => jsonResponse(status, {})), onUnauthenticated });
      expect(onUnauthenticated, String(status)).toHaveBeenCalledTimes(times);
    }
  });
});

describe('logout', () => {
  /** What `fetch` gives after it followed the redirects to `path`. */
  const endedAt = (path) => {
    const res = new Response('<html>', { status: 200 });
    Object.defineProperty(res, 'url', { value: `http://constellation.test${path}` });
    return res;
  };

  it('posts to /logout and then opens the login page (api.md §3.6)', async () => {
    const fetch = vi.fn(async () => endedAt('/login'));
    const go = vi.fn();
    await logout({ fetch, go });
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch).toHaveBeenCalledWith('/logout', expect.objectContaining({ method: 'POST', credentials: 'same-origin' }));
    expect(go.mock.calls).toEqual([['/login']]);
  });

  it('stays on the page when the request fails', async () => {
    const go = vi.fn();
    const refused = async () => jsonResponse(403, { error: { code: 'bad_origin', message: t('error.bad_origin') } });
    expect(await rejection(logout({ fetch: refused, go }))).toMatchObject({ code: 'bad_origin' });
    const offline = async () => {
      throw new TypeError('Failed to fetch');
    };
    expect(await rejection(logout({ fetch: offline, go }))).toMatchObject({ code: 'network' });
    expect(go).not.toHaveBeenCalled();
  });

  it('stays on the page when the session still counts: /login then redirects to the star map', async () => {
    const go = vi.fn();
    expect(await rejection(logout({ fetch: async () => endedAt('/'), go }))).toMatchObject({ code: 'bad_response' });
    expect(go).not.toHaveBeenCalled();
  });
});

describe('watchSession', () => {
  const page = () => {
    const parts = { target: new EventTarget(), channel: new EventTarget(), leave: vi.fn(), reload: vi.fn() };
    parts.channel.postMessage = vi.fn();
    watchSession(parts);
    return parts;
  };
  const loginPage = () => {
    const res = new Response('<html>', { status: 200 });
    Object.defineProperty(res, 'url', { value: 'http://constellation.test/login' });
    return res;
  };

  it('leaves for the login page when another tab logged out', () => {
    const { channel, leave } = page();
    channel.dispatchEvent(new Event('message'));
    expect(leave).toHaveBeenCalledTimes(1);
  });

  it('loads a page again that Back restored from memory, and only such a page', () => {
    const { target, reload } = page();
    target.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: false }));
    expect(reload).not.toHaveBeenCalled();
    target.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('is told by logout() once the session ended, not when logging out failed', async () => {
    const { channel } = page();
    const offline = async () => {
      throw new TypeError('Failed to fetch');
    };
    await rejection(logout({ fetch: offline, go: vi.fn() }));
    expect(channel.postMessage).not.toHaveBeenCalled();
    await logout({ fetch: async () => loginPage(), go: vi.fn() });
    expect(channel.postMessage).toHaveBeenCalledTimes(1);
  });
});

describe('thumbUrl', () => {
  const id = '0123abcd-0000-4000-8000-00000000abcd';

  it('builds the api.md §9 URL', () => {
    expect(thumbUrl(id, 7)).toBe(`/api/thumb/${id}?v=7`);
    expect(thumbUrl(id, 4294967295, 'preview')).toBe(`/api/thumb/${id}?size=preview&v=4294967295`);
  });

  it('refuses thumbVersion 0, a bad UUID and an unknown size', () => {
    expect(() => thumbUrl(id, 0)).toThrow(TypeError);
    expect(() => thumbUrl(id, 1.5)).toThrow(TypeError);
    expect(() => thumbUrl(id, 2 ** 32)).toThrow(TypeError);
    expect(() => thumbUrl(id.toUpperCase(), 1)).toThrow(TypeError);
    expect(() => thumbUrl('../current', 1)).toThrow(TypeError);
    expect(() => thumbUrl(id, 1, 'original')).toThrow(TypeError);
  });
});

describe('search and similar on the fixture', () => {
  it('search returns the §10.1 shape, best first, with the query encoded', async () => {
    const fetch = fixtureFetch();
    const { k, results } = await search('dog & beach?', { fetch, k: 5 });
    expect(fetch.mock.calls[0][0]).toBe('/api/search?q=dog%20%26%20beach%3F&k=5');
    expect(k).toBe(5);
    expect(results.length).toBeGreaterThan(0);
    expect(results.length).toBeLessThanOrEqual(5);
    for (const r of results) expect(r.id).toMatch(UUID);
    const scores = results.map((r) => r.score);
    expect(scores).toEqual([...scores].sort((a, b) => b - a));
  });

  it('search passes a 400 on as an ApiError', async () => {
    const err = await rejection(search('   ', { fetch: fixtureFetch() }));
    expect(err).toMatchObject({ code: 'bad_query', status: 400, message: t('error.bad_query') });
  });

  it('similar returns 50 by default, never the asset itself', async () => {
    const fetch = fixtureFetch();
    const first = (await search('dog beach', { fetch, k: 1 })).results[0].id;
    const { k, results } = await similar(first, { fetch });
    expect(k).toBe(50);
    expect(results).toHaveLength(50);
    expect(results.some((r) => r.id === first)).toBe(false);
    expect(await rejection(similar(first, { fetch, k: 0 }))).toMatchObject({ code: 'bad_k' });
  });

  it('rejects an answer outside §10.1 as bad_response', async () => {
    const id = '0123abcd-0000-4000-8000-00000000abcd';
    for (const body of [
      null,
      { k: 1 },
      { k: 0, results: [] },
      { k: 1, results: [{ id, score: 0.5 }, { id, score: 0.4 }] },
      { k: 1, results: [{ id: 'nope', score: 0.5 }] },
      { k: 1, results: [{ id, score: 1.5 }] },
      { k: 1, results: [{ id, score: '0.5' }] },
      { k: 1, results: [{ id }] },
    ]) {
      const err = await rejection(search('x', { fetch: async () => jsonResponse(200, body) }));
      expect(err, JSON.stringify(body)).toMatchObject({ code: 'bad_response' });
    }
  });
});

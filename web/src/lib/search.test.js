// The search box's state machine with a fake clock: no React, no DOM, no network.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from './api.js';
import { setLanguage, t } from './i18n.js';
import {
  API_K,
  DEBOUNCE_MS,
  DEFAULT_SEARCH,
  DIM_LEVELS,
  INITIAL,
  MARK_LEVELS,
  SLOW_MS,
  cleanSearch,
  createSearch,
  describe as describeState,
  hitPosition,
  positionText,
  retryText,
  searchLook,
  shownHits,
  stepHit,
} from './search.js';

// The Dutch texts, word for word; i18n.test.js covers English.
setLanguage('nl');

const UUID = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;

/** A promise with its resolve and reject, to answer a request whenever the test wants. */
function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/**
 * A controller with fakes around it. `search` and `captionSearch` record their calls and return a deferred the test
 * settles. `indexOfId` knows the UUIDs 1…100 as points 0…99.
 */
function setup({ meaning = true, fit } = {}) {
  const calls = { search: [], caption: [], emphasis: [], newPhotos: [], states: [] };
  const ctl = createSearch({
    captionSearch: (q) => {
      const d = deferred();
      calls.caption.push({ q, ...d });
      return d.promise;
    },
    search: meaning
      ? (q, opts) => {
          const d = deferred();
          calls.search.push({ q, opts, ...d });
          return d.promise;
        }
      : null,
    indexOfId: (uuid) => {
      const n = Number.parseInt(uuid.slice(-12), 10);
      return n >= 1 && n <= 100 ? n - 1 : -1;
    },
    onEmphasis: (indices, opts) => calls.emphasis.push(indices === null ? null : { indices: [...indices], fit: opts.fit }),
    onNewPhotos: (n) => calls.newPhotos.push(n),
    onChange: (s) => calls.states.push(s),
    ...(fit ? { fitMode: () => fit.mode } : {}),
  });
  const text = () => describeState(ctl.state, null, meaning).text;
  return { ctl, calls, text };
}

const results = (...ns) => ({ k: API_K, results: ns.map((n, i) => ({ id: UUID(n), score: 0.5 - i / 1000 })) });

/** Lets settled promises run their handlers (fake timers do not touch microtasks). */
const flush = () => vi.advanceTimersByTimeAsync(0);

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-01-14T08:30:00Z'));
});
afterEach(() => {
  vi.useRealTimers();
});

describe('a server without search by meaning', () => {
  it('Enter searches the captions at once, and "Try again" does too', async () => {
    const { ctl, calls, text } = setup({ meaning: false });
    ctl.input('hond');
    ctl.submit();
    expect(calls.caption.map((c) => c.q)).toEqual(['hond']);
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS * 2);
    expect(calls.caption).toHaveLength(1); // not a second time when the debounce ends
    calls.caption[0].reject(new Error('offline'));
    await flush();
    expect(text()).toBe(t('search.captionsFailedOnly'));
    ctl.retry();
    calls.caption[1].resolve([1, 2]);
    await flush();
    expect(text()).toBe("2 foto's in bijschriften");
    expect(calls.emphasis).toEqual([{ indices: [1, 2], fit: false }]);
  });

  it('a text too short for the captions does nothing', () => {
    const { ctl, calls } = setup({ meaning: false });
    ctl.input('h');
    ctl.submit();
    expect(calls.caption).toEqual([]);
    expect(ctl.state.phase).toBe('idle');
  });

  it('the field and an empty result say that search by meaning is off, and nothing asks for Enter', async () => {
    const { ctl, calls, text } = setup({ meaning: false });
    ctl.input('xyzzy');
    ctl.submit();
    calls.caption[0].resolve([]);
    await flush();
    expect(text()).toBe(t('search.noCaptionOnly'));
    for (const s of [t('search.placeholderCaptions'), t('search.noCaptionOnly')]) expect(s).toMatch(/op betekenis staat uit/);
    for (const s of [t('search.placeholderCaptions'), t('search.noCaptionOnly'), t('search.captionsFailedOnly')]) {
      expect(s).not.toMatch(/Enter/);
    }
  });
});

describe('search by meaning: the wait', () => {
  it('shows "Searching…" at 0 ms and "Loading model…" at 1,000 ms', async () => {
    const { ctl, calls, text } = setup();
    ctl.input('zonsondergang aan zee');
    ctl.submit();
    expect(text()).toBe('Zoeken…');
    await vi.advanceTimersByTimeAsync(SLOW_MS - 1);
    expect(text()).toBe('Zoeken…');
    await vi.advanceTimersByTimeAsync(1);
    expect(text()).toBe('Model laden…');
    expect(calls.search).toHaveLength(1);
    expect(calls.search[0].q).toBe('zonsondergang aan zee');
    expect(calls.search[0].opts.k).toBe(API_K);
  });

  it('never gives up on its own: a 55 s answer still counts', async () => {
    const { ctl, calls, text } = setup();
    ctl.input('hond');
    ctl.submit();
    await vi.advanceTimersByTimeAsync(55_000);
    expect(text()).toBe('Model laden…');
    calls.search[0].resolve(results(1, 2));
    await flush();
    expect(text()).toBe("2 foto's die het best passen");
  });

  it('a fast answer never shows "Loading model…"', async () => {
    const { ctl, calls, text } = setup();
    ctl.input('hond');
    ctl.submit();
    calls.search[0].resolve(results(3));
    await flush();
    await vi.advanceTimersByTimeAsync(SLOW_MS * 2);
    expect(text()).toBe('1 foto die het best past');
    expect(calls.states.some((s) => s.phase === 'slow')).toBe(false);
  });
});

describe('search by meaning: the answer', () => {
  it('emphasises the hits and flies to them', async () => {
    const { ctl, calls } = setup();
    ctl.input('fiets');
    ctl.submit();
    calls.search[0].resolve(results(5, 1, 9));
    await flush();
    expect(calls.emphasis).toEqual([{ indices: [4, 0, 8], fit: true }]);
    expect(calls.newPhotos).toEqual([]);
  });

  it('counts the ids this snapshot does not have with onNewPhotos(n) and leaves them out', async () => {
    const { ctl, calls, text } = setup();
    ctl.input('fiets');
    ctl.submit();
    calls.search[0].resolve(results(1, 500, 2, 501, 502));
    await flush();
    expect(calls.newPhotos).toEqual([3]);
    expect(calls.emphasis).toEqual([{ indices: [0, 1], fit: true }]);
    expect(text()).toBe("2 foto's die het best passen");
  });

  it('no results: no emphasis, "No photos found"', async () => {
    const { ctl, calls, text } = setup();
    ctl.input('fiets');
    ctl.submit();
    calls.search[0].resolve(results());
    await flush();
    expect(calls.emphasis).toEqual([]);
    expect(text()).toBe(t('search.noMeaning'));
  });

  it('drops the answer to an older query', async () => {
    const { ctl, calls, text } = setup();
    ctl.input('hond');
    ctl.submit();
    ctl.input('kat');
    ctl.submit();
    // The newer one answers first, the older one after it: only the newer one may count.
    calls.search[1].resolve(results(7));
    await flush();
    calls.search[0].resolve(results(1, 2, 3, 600));
    await flush();
    expect(calls.emphasis).toEqual([{ indices: [6], fit: true }]);
    expect(calls.newPhotos).toEqual([]);
    expect(text()).toBe('1 foto die het best past');
    // The older request was aborted too, so the browser can drop it.
    expect(calls.search[0].opts.signal.aborted).toBe(true);
    expect(calls.search[1].opts.signal.aborted).toBe(false);
  });

  it('drops an answer once the person typed on', async () => {
    const { ctl, calls } = setup();
    ctl.input('hond');
    ctl.submit();
    ctl.input('honden');
    calls.search[0].resolve(results(1));
    await flush();
    expect(calls.emphasis).toEqual([]);
    expect(ctl.state.phase).toBe('idle');
  });

  it('ignores an empty field', () => {
    const { ctl, calls } = setup();
    ctl.input('   ');
    ctl.submit();
    expect(calls.search).toHaveLength(0);
    expect(ctl.state.phase).toBe('idle');
  });
});

describe('search by meaning: what only a setting in Immich can solve', () => {
  it.each(['search_not_allowed', 'search_switched_off'])('%s: its own text, as a fault and without a countdown', async (code) => {
    const { ctl, calls } = setup();
    ctl.input('hond');
    ctl.submit();
    calls.search[0].reject(new ApiError(code, { status: 503 }));
    await flush();
    expect(describeState(ctl.state)).toMatchObject({ text: t(`error.${code}`), tone: 'error', retry: { inSeconds: 0 } });
    expect(t(`error.${code}`)).toMatch(/Immich/);
  });
});

describe('search by meaning: errors', () => {
  // api.md §10.2's codes, with the Retry-After the spec gives (busy has none in the spec; 5 s here to test it).
  const CASES = [
    ['bad_query', 400, null],
    ['search_paused', 503, 30],
    ['model_unavailable', 503, 60],
    ['model_timeout', 503, 30],
    ['busy', 503, 5],
    ['database_unavailable', 503, 30],
  ];

  for (const [code, status, retryAfter] of CASES) {
    it(`${code}: the API's message${retryAfter ? ` and "Try again" after ${retryAfter} s` : ', no retry'}`, async () => {
      const { ctl, calls } = setup();
      ctl.input('hond');
      ctl.submit();
      calls.search[0].reject(new ApiError(code, { status, retryAfter }));
      await flush();
      const shown = describeState(ctl.state);
      expect(shown.text).toBe(t(`error.${code}`));
      // The state keeps the error, not its text: after a change of language it reads in the new one.
      setLanguage('en');
      expect(describeState(ctl.state).text).toBe(t(`error.${code}`));
      expect(describeState(ctl.state).text).not.toBe(shown.text);
      setLanguage('nl');
      if (code === 'bad_query') {
        expect(shown.retry).toBeNull();
        expect(shown.invalid).toBe(true);
        return;
      }
      expect(shown.tone).toBe('warning');
      expect(shown.retry).toEqual({ inSeconds: retryAfter });
      expect(retryText(shown.retry.inSeconds)).toBe(`Opnieuw over ${retryAfter} s`);
      expect(ctl.state.error.retryAt).toBe(Date.now() + retryAfter * 1000);
      await vi.advanceTimersByTimeAsync(1000);
      expect(describeState(ctl.state).retry).toEqual({ inSeconds: retryAfter - 1 });
      await vi.advanceTimersByTimeAsync((retryAfter - 1) * 1000);
      expect(describeState(ctl.state).retry).toEqual({ inSeconds: 0 });
      // "Try again" sends the same text again, and an answer now counts.
      ctl.retry();
      expect(calls.search).toHaveLength(2);
      expect(calls.search[1].q).toBe('hond');
      calls.search[1].resolve(results(1));
      await flush();
      expect(describeState(ctl.state).text).toBe('1 foto die het best past');
    });
  }

  it('an error without Retry-After offers "Try again" at once', async () => {
    const { ctl, calls } = setup();
    ctl.input('hond');
    ctl.submit();
    calls.search[0].reject(new ApiError('network'));
    await flush();
    const shown = describeState(ctl.state);
    expect(shown).toMatchObject({ text: 'Starlightbox is niet bereikbaar. Controleer je verbinding en probeer het opnieuw.', tone: 'error', retry: { inSeconds: 0 } });
  });

  it('an error that is not an ApiError gets the general message', async () => {
    const { ctl, calls } = setup();
    ctl.input('hond');
    ctl.submit();
    calls.search[0].reject(new TypeError('boom'));
    await flush();
    expect(describeState(ctl.state).text).toBe(t('search.unexpected'));
  });

  it('an abort is not an error', async () => {
    const { ctl, calls } = setup();
    ctl.input('hond');
    ctl.submit();
    calls.search[0].reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
    await flush();
    expect(ctl.state.phase).not.toBe('error');
  });
});

describe('caption search', () => {
  it(`waits ${DEBOUNCE_MS} ms after the last key, from 2 characters, and emphasises without flying`, async () => {
    const { ctl, calls, text } = setup();
    ctl.input('l');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS * 2);
    expect(calls.caption).toHaveLength(0);
    ctl.input('la');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS - 1);
    ctl.input('lak');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS - 1);
    expect(calls.caption).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(1);
    expect(calls.caption.map((c) => c.q)).toEqual(['lak']);
    calls.caption[0].resolve(Uint32Array.of(3, 8));
    await flush();
    expect(calls.emphasis).toEqual([{ indices: [3, 8], fit: false }]);
    expect(text()).toBe("2 foto's in bijschriften");
  });

  it('drops an older caption answer', async () => {
    const { ctl, calls } = setup();
    ctl.input('lake');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    ctl.input('lakes');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    calls.caption[1].resolve(Uint32Array.of(1));
    calls.caption[0].resolve(Uint32Array.of(1, 2, 3));
    await flush();
    expect(calls.emphasis).toEqual([{ indices: [1], fit: false }]);
  });

  it('no match ends the emphasis and points to Enter', async () => {
    const { ctl, calls, text } = setup();
    ctl.input('lake');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    calls.caption[0].resolve(Uint32Array.of(1));
    await flush();
    ctl.input('lakexyz');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    calls.caption[1].resolve(new Uint32Array(0));
    await flush();
    expect(calls.emphasis).toEqual([{ indices: [1], fit: false }, null]);
    expect(text()).toBe(t('search.noCaption'));
  });

  it('a failed caption load says that search by meaning still works, and "Try again" tries again', async () => {
    const { ctl, calls, text } = setup();
    ctl.input('lake');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    calls.caption[0].reject(new ApiError('network', 'x', {}));
    await flush();
    expect(text()).toBe(t('search.captionsFailed'));
    ctl.retry();
    expect(calls.caption).toHaveLength(2);
  });

  it('a stale answer from the Worker (null) changes nothing', async () => {
    const { ctl, calls } = setup();
    ctl.input('lake');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    calls.caption[0].resolve(null);
    await flush();
    expect(calls.emphasis).toEqual([]);
  });

  it('Enter replaces a pending caption search', async () => {
    const { ctl, calls } = setup();
    ctl.input('lake');
    ctl.submit();
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS * 2);
    expect(calls.caption).toHaveLength(0);
    expect(calls.search).toHaveLength(1);
  });
});

describe('clear (Escape or "Clear")', () => {
  it('ends the emphasis, empties the field and drops what runs', async () => {
    const { ctl, calls } = setup();
    ctl.input('lake');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    calls.caption[0].resolve(Uint32Array.of(2));
    await flush();
    ctl.submit();
    ctl.clear();
    calls.search[0].resolve(results(1));
    await flush();
    await vi.advanceTimersByTimeAsync(SLOW_MS);
    expect(calls.emphasis).toEqual([{ indices: [2], fit: false }, null]);
    expect(ctl.state).toEqual(INITIAL);
  });

  it('does not end an emphasis it did not start', () => {
    const { ctl, calls } = setup();
    ctl.clear();
    expect(calls.emphasis).toEqual([]);
  });
});

describe('hits the filters hide (count and fit only what is visible)', () => {
  // Points 0…9; the archive filter or the legend hides 1, 3 and 5.
  const mask = Uint8Array.from([1, 0, 1, 0, 1, 0, 1, 1, 1, 1]);

  it('shownHits keeps the visible hits in order, and all of them without a mask', () => {
    expect(shownHits([5, 0, 3, 8], mask)).toEqual([0, 8]);
    expect(shownHits(Uint32Array.from([1, 3]), mask)).toEqual([]);
    expect(shownHits([5, 0], null)).toEqual([5, 0]);
    expect(shownHits(null, mask)).toEqual([]);
  });

  it('a meaning result counts the shown hits and names the hidden ones', async () => {
    const { ctl, calls } = setup();
    ctl.input('meer');
    ctl.submit();
    calls.search[0].resolve(results(6, 1, 9, 4)); // points 5, 0, 8, 3
    await flush();
    // The cloud still gets every hit: the scene keeps hidden stars hidden, and a later "show" brings them back bright.
    expect(calls.emphasis).toEqual([{ indices: [5, 0, 8, 3], fit: true }]);
    expect(describeState(ctl.state).text).toBe("4 foto's die het best passen");
    expect(describeState(ctl.state, mask).text).toBe("2 foto's die het best passen (2 verborgen door de filters)");
    expect(describeState(ctl.state, new Uint8Array(10)).text).toBe("4 foto's gevonden, alle verborgen door de filters");
  });

  it('a caption result does the same', async () => {
    const { ctl, calls } = setup();
    ctl.input('lake');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    calls.caption[0].resolve(Uint32Array.from([1, 2]));
    await flush();
    expect(describeState(ctl.state, mask).text).toBe('1 foto in bijschriften (1 verborgen door de filters)');
    expect(describeState(ctl.state, Uint8Array.from([1, 0, 0])).text).toBe("2 foto's in bijschriften, alle verborgen door de filters");
    const one = { ...ctl.state, count: 1, hits: [1] };
    expect(describeState(one, mask).text).toBe('1 foto in bijschriften, verborgen door de filters');
  });
});

describe('flying to caption hits (the search setting `fit`)', () => {
  it("'enter': Enter flies to the result, typing does not, and \"Show matches\" flies again", async () => {
    const fit = { mode: 'enter' };
    const { ctl, calls } = setup({ meaning: false, fit });
    ctl.input('hond');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    calls.caption[0].resolve([4, 7]);
    await flush();
    ctl.submit();
    calls.caption[1].resolve([4, 7]);
    await flush();
    ctl.fit();
    expect(calls.emphasis).toEqual([
      { indices: [4, 7], fit: false },
      { indices: [4, 7], fit: true },
      { indices: [4, 7], fit: true },
    ]);
  });

  it("'auto' flies after every result; 'off' never, also not on Enter", async () => {
    const fit = { mode: 'auto' };
    const { ctl, calls } = setup({ meaning: false, fit });
    ctl.input('hond');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    calls.caption[0].resolve([1]);
    await flush();
    // The setting is read at each result: a change in the settings applies to the search on screen.
    fit.mode = 'off';
    ctl.submit();
    calls.caption[1].resolve([1]);
    await flush();
    expect(calls.emphasis).toEqual([
      { indices: [1], fit: true },
      { indices: [1], fit: false },
    ]);
  });

  it('"Show matches" does nothing before a result, after an empty one, or after a clear', async () => {
    const { ctl, calls } = setup({ fit: { mode: 'enter' } });
    ctl.fit();
    ctl.input('hond');
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
    calls.caption[0].resolve(new Uint32Array(0));
    await flush();
    ctl.fit();
    ctl.clear();
    ctl.fit();
    expect(calls.emphasis).toEqual([]);
  });
});

describe('stepping through the hits', () => {
  // Points 0…9; the archive filter or the legend hides 1, 3 and 5.
  const mask = Uint8Array.from([1, 0, 1, 0, 1, 0, 1, 1, 1, 1]);

  it('steps through the shown hits only, round from the last to the first and back', () => {
    const shown = shownHits([5, 0, 3, 8, 2], mask); // 0, 8, 2
    expect(stepHit(shown, null, 1)).toBe(0);
    expect(stepHit(shown, 0, 1)).toBe(8);
    expect(stepHit(shown, 8, 1)).toBe(2);
    expect(stepHit(shown, 2, 1)).toBe(0); // round
    expect(stepHit(shown, 0, -1)).toBe(2); // round, backwards
    expect(stepHit(shown, null, -1)).toBe(2); // "Previous" first: the last one
    expect(hitPosition(shown, 8)).toBe(2);
    expect(positionText(hitPosition(shown, 8), shown.length)).toBe('2 van 3');
  });

  it('a hit the filters hide or a new query drops starts again from the first (or the last)', () => {
    const before = shownHits([0, 2, 4], null);
    expect(stepHit(before, 2, 1)).toBe(4);
    // The legend hides 2 now: it is no shown hit, so the count is empty and "Next" starts over.
    const filtered = shownHits([0, 2, 4], Uint8Array.from([1, 1, 0, 1, 1]));
    expect(hitPosition(filtered, 2)).toBe(0);
    expect(stepHit(filtered, 2, 1)).toBe(0);
    expect(stepHit(filtered, 2, -1)).toBe(4);
    // Another query: the old hit is not in it.
    const next = shownHits(Uint32Array.from([7, 9]), null);
    expect(hitPosition(next, 2)).toBe(0);
    expect(stepHit(next, 2, 1)).toBe(7);
    // One hit: it stays on it; none: nothing to step to.
    expect(stepHit([6], 6, 1)).toBe(6);
    expect(stepHit([6], 6, -1)).toBe(6);
    expect(stepHit([], null, 1)).toBe(null);
    expect(stepHit(shownHits([1, 3], mask), null, 1)).toBe(null);
  });
});

describe('the search settings', () => {
  it('defaults: every behaviour on, the middle strengths, fly on Enter', () => {
    expect(cleanSearch(undefined)).toEqual(DEFAULT_SEARCH);
    expect(DEFAULT_SEARCH).toEqual({ dim: true, dimLevel: 1, mark: true, markLevel: 1, fit: 'enter', step: true });
    // Much darker than the scene's own 0.3.
    expect(searchLook(DEFAULT_SEARCH).dim).toBeLessThan(0.1);
  });

  it('cleans key by key: one bad value never costs the others', () => {
    expect(cleanSearch({ dim: 'yes', dimLevel: 2, mark: false, markLevel: 9, fit: 'sometimes', step: 0 })).toEqual({
      ...DEFAULT_SEARCH,
      dimLevel: 2,
      mark: false,
    });
    for (const raw of [null, 42, 'x', [], [true]]) expect(cleanSearch(raw)).toEqual(DEFAULT_SEARCH);
    expect(cleanSearch({ dimLevel: 1.5, markLevel: -1 })).toEqual(DEFAULT_SEARCH);
  });

  it("the scene's look: each behaviour on its own; off leaves the scene's own values", () => {
    expect(searchLook({ ...DEFAULT_SEARCH, dimLevel: 2, markLevel: 3 })).toEqual({
      dim: DIM_LEVELS[2].stars,
      nebula: DIM_LEVELS[2].nebula,
      mark: MARK_LEVELS[3].px,
    });
    expect(searchLook({ ...DEFAULT_SEARCH, dim: false })).toEqual({ mark: MARK_LEVELS[1].px });
    expect(searchLook({ ...DEFAULT_SEARCH, mark: false })).toEqual({
      dim: DIM_LEVELS[1].stars,
      nebula: DIM_LEVELS[1].nebula,
      mark: 0,
    });
    // Stronger levels dim more and mark larger.
    for (let k = 1; k < DIM_LEVELS.length; k += 1) expect(DIM_LEVELS[k].stars).toBeLessThan(DIM_LEVELS[k - 1].stars);
    for (let k = 1; k < MARK_LEVELS.length; k += 1) expect(MARK_LEVELS[k].px).toBeGreaterThan(MARK_LEVELS[k - 1].px);
  });
});

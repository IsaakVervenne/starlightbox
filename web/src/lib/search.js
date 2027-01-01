// The search box's state machine, free of React and the DOM so search.test.js drives it with a fake clock.
// components/SearchBox.jsx renders what `describe()` says and forwards the field's events.
//
// Two searches share one field:
// - Caption search: from MIN_CAPTION characters, DEBOUNCE_MS after the last key, the Worker matches the captions
//   (worker/captionSearch.js). The matches are emphasised; the camera moves only as the search settings say (on `Enter`
//   or "Show matches", after every result, or never).
// - Search by meaning: `Enter` (or "Search") asks `/api/search` for the API_K best photos (api.md §10.2) and the camera
//   flies to them. "Searching…" shows at once and "Loading model…" after SLOW_MS without an answer (api.md §10.2: a warm
//   search is quick when warm, a cold model load takes over a second). The client never gives up on its own (the worst
//   case is about 55 s); a newer query drops the older answer.
// A server without search by meaning (`features.search` false, api.md §7.2) leaves only the caption search: `Enter`
// then runs it at once, and no text points to the other one. `Escape` or the clear button ends both. An error shows
// the message of its code; with `Retry-After` it counts down, and "Try again" is offered once that time has passed.
//
// The hits can be stepped through: "Previous"/"Next" and the arrow keys centre the view on one shown hit
// after the other (stepHit), and the counter says which one (hitPosition). Hits the filters hide are skipped.
//
// Every request carries the generation it started in. Typing, a new search or a clear starts a new generation, so an
// answer that comes back later is dropped: it never emphasises, flies or counts.

import { liveMessage, t } from './i18n.js';

export const MIN_CAPTION = 2;
export const DEBOUNCE_MS = 250;
export const SLOW_MS = 1000;
export const API_K = 50;
/** api.md §10.2: `q` is 1 to 200 characters after trimming. The field stops there. */
export const MAX_QUERY = 200;

/** "3 of 41": which shown hit the view is on. */
export const positionText = (pos, total) => t('search.position', { pos, total });

// ---- The search settings, one section of lib/settings.js ----

/**
 * How strongly the rest dims while hits are shown: the stars' alpha and the nebulae's opacity. Without "Dim the
 * rest more" the scene's own values apply (scene.js DIM_ALPHA 0.3, NEBULA_DIM 0.35).
 */
export const DIM_LEVELS = Object.freeze([
  Object.freeze({ get label() { return t('settings.dim.0'); }, stars: 0.15, nebula: 0.2 }),
  Object.freeze({ get label() { return t('settings.dim.1'); }, stars: 0.06, nebula: 0.08 }),
  Object.freeze({ get label() { return t('settings.dim.2'); }, stars: 0.02, nebula: 0.03 }),
]);
/** The diameter of the marker on each hit, CSS px (scene.js setEmphasis `mark`). */
export const MARK_LEVELS = Object.freeze([
  Object.freeze({ get label() { return t('settings.mark.0'); }, px: 12 }),
  Object.freeze({ get label() { return t('settings.mark.1'); }, px: 18 }),
  Object.freeze({ get label() { return t('settings.mark.2'); }, px: 26 }),
  Object.freeze({ get label() { return t('settings.mark.3'); }, px: 36 }),
]);
/**
 * When a caption search moves the camera to its hits: 'enter' on `Enter` (without search by meaning, which flies
 * anyway) or "Show matches"; 'auto' also after every result; 'off' never, and no "Show matches".
 */
export const FIT_MODES = Object.freeze([
  Object.freeze({ value: 'enter', get label() { return t('settings.fit.enter'); } }),
  Object.freeze({ value: 'auto', get label() { return t('settings.fit.auto'); } }),
  Object.freeze({ value: 'off', get label() { return t('settings.fit.off'); } }),
]);

/**
 * The built-in search settings: the three behaviours on, each on its own.
 * dim/dimLevel: the rest dims harder (DIM_LEVELS); mark/markLevel: a marker on each hit (MARK_LEVELS); fit: FIT_MODES;
 * step: "Previous"/"Next" and the arrow keys.
 */
export const DEFAULT_SEARCH = Object.freeze({ dim: true, dimLevel: 1, mark: true, markLevel: 1, fit: 'enter', step: true });

const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const levelIn = (v, levels, d) => (Number.isInteger(v) && v >= 0 && v < levels.length ? v : d);

/** Valid search settings from anything, key by key (lib/settings.js SECTIONS). */
export function cleanSearch(raw) {
  const r = isObject(raw) ? raw : {};
  const flag = (k) => (typeof r[k] === 'boolean' ? r[k] : DEFAULT_SEARCH[k]);
  return {
    dim: flag('dim'),
    dimLevel: levelIn(r.dimLevel, DIM_LEVELS, DEFAULT_SEARCH.dimLevel),
    mark: flag('mark'),
    markLevel: levelIn(r.markLevel, MARK_LEVELS, DEFAULT_SEARCH.markLevel),
    fit: FIT_MODES.some((m) => m.value === r.fit) ? r.fit : DEFAULT_SEARCH.fit,
    step: flag('step'),
  };
}

/**
 * How the scene draws search hits for these settings (scene.js setEmphasis `look`): a value left out takes the
 * scene's own default.
 * @returns {{ dim?: number, nebula?: number, mark: number }}
 */
export function searchLook(settings) {
  const s = cleanSearch(settings);
  const look = { mark: s.mark ? MARK_LEVELS[s.markLevel].px : 0 };
  if (s.dim) {
    look.dim = DIM_LEVELS[s.dimLevel].stars;
    look.nebula = DIM_LEVELS[s.dimLevel].nebula;
  }
  return look;
}

// ---- Stepping through the hits ----

/**
 * Where hit `current` stands among the shown hits (shownHits()): 1 for the first, 0 when it is none of them (no step
 * yet, or the query or the filters changed since).
 * @param {number[]} shown
 * @param {number | null} current
 */
export function hitPosition(shown, current) {
  if (current === null || current === undefined) return 0;
  return shown.indexOf(current) + 1;
}

/**
 * The shown hit after (`dir` 1) or before (−1) `current`, round from the last to the first and back. From a hit that
 * is not shown (none yet, or one the filters or a new query took away) `next` starts at the first and `previous` at
 * the last. null when no hit is shown.
 * @param {number[]} shown
 * @param {number | null} current
 * @param {1 | -1} dir
 * @returns {number | null}
 */
export function stepHit(shown, current, dir) {
  const total = shown.length;
  if (total === 0) return null;
  const k = hitPosition(shown, current) - 1;
  if (k < 0) return dir < 0 ? shown[total - 1] : shown[0];
  return shown[(k + (dir < 0 ? -1 : 1) + total) % total];
}

/** The api.md §10.2 codes that mean "not now": they read as a warning, not as a fault. */
const TEMPORARY = new Set(['search_paused', 'model_unavailable', 'model_timeout', 'busy', 'database_unavailable']);

/**
 * @typedef {object} SearchState
 * @property {string} text              what is in the field
 * @property {'none'|'caption'|'meaning'} kind  which search the status is about
 * @property {'idle'|'searching'|'slow'|'done'|'error'} phase
 * @property {number} count             hits that are in this snapshot (the ones emphasised)
 * @property {ArrayLike<number> | null} hits  their point indices (null: no result); the box counts the shown ones
 * @property {{ code: string, message: string, retryAt: number | null } | null} error
 * @property {number | null} retryIn    whole seconds until "Try again" (null: no Retry-After)
 */

/** @type {SearchState} */
export const INITIAL = Object.freeze({ text: '', kind: 'none', phase: 'idle', count: 0, hits: null, error: null, retryIn: null });

/**
 * The hits the cloud shows now: `mask` is the page's visible mask (1 = shown; the archive filter and the legend
 * respected), null when everything is shown. A fit frames visible stars only, and the count says what
 * can be seen.
 * @param {ArrayLike<number> | null} indices
 * @param {ArrayLike<number> | null} mask
 * @returns {number[]}
 */
export function shownHits(indices, mask) {
  if (!indices) return [];
  const out = [];
  for (let k = 0; k < indices.length; k += 1) {
    const i = indices[k];
    if (!mask || mask[i] === 1) out.push(i);
  }
  return out;
}

/**
 * What the status line shows for a state. `tone` picks the colour (muted, plain, warning, error). `retry` is null when
 * there is nothing to retry; else `inSeconds` > 0 counts down and 0 means "Try again" can be pressed. With `mask` (the
 * page's visible mask) a result counts only the hits that are shown and names the hidden ones.
 * @param {SearchState} s
 * @param {ArrayLike<number> | null} [mask]
 * @param {boolean} [meaning]  false: the server has no search by meaning, so no text may point to it
 * @returns {{ text: string | null, tone: 'muted'|'plain'|'warning'|'error', retry: { inSeconds: number } | null,
 *   invalid: boolean }}
 */
export function describe(s, mask = null, meaning = true) {
  const none = { text: null, tone: 'muted', retry: null, invalid: false };
  switch (s.phase) {
    case 'searching':
      return { ...none, text: t('search.searching') };
    case 'slow':
      return { ...none, text: t('search.slow') };
    case 'done': {
      let shown = s.count;
      if (s.hits && mask) {
        shown = 0;
        for (let k = 0; k < s.hits.length; k += 1) if (mask[s.hits[k]] === 1) shown += 1;
      }
      const hidden = s.count - shown;
      const caption = s.kind === 'caption';
      let text;
      if (shown > 0) {
        text = t(caption ? 'search.inCaptions' : 'search.best', { n: shown });
        if (hidden > 0) text = t('search.someHidden', { result: text, n: hidden });
      } else if (hidden > 0) {
        const result = t(caption ? 'search.inCaptions' : 'search.found', { n: hidden });
        text = t('search.allHidden', { result, n: hidden });
      } else {
        text = t(!caption ? 'search.noMeaning' : meaning ? 'search.noCaption' : 'search.noCaptionOnly');
      }
      return { ...none, tone: 'plain', text };
    }
    case 'error': {
      const { code, message } = s.error;
      // A bad query is fixed by typing, not by sending the same text again.
      const retry = code === 'bad_query' ? null : { inSeconds: s.retryIn ?? 0 };
      const text = code === 'captions' && !meaning ? t('search.captionsFailedOnly') : message;
      return { text, tone: TEMPORARY.has(code) ? 'warning' : 'error', retry, invalid: code === 'bad_query' };
    }
    default:
      return none;
  }
}

/** "Try again in 30 s": the countdown next to the disabled button. */
export const retryText = (seconds) => t('search.retryIn', { seconds });

/**
 * An error from a search as the state keeps it. `message` is the ApiError's own, else a general one, and like it is
 * read in the language on screen each time (i18n.js liveMessage).
 */
export function errorOf(err, now, kind) {
  if (kind === 'caption') return liveMessage({ code: 'captions', retryAt: null }, () => t('search.captionsFailed'));
  const code = typeof err?.code === 'string' && err.code !== '' ? err.code : 'unexpected';
  const own = code !== 'unexpected' && typeof err.message === 'string' && err.message !== '';
  const after = err?.retryAfter;
  const retryAt = Number.isFinite(after) && after > 0 ? now + after * 1000 : null;
  return liveMessage({ code, retryAt }, () => (own ? err.message : t('search.unexpected')));
}

const isAbort = (err) => err?.name === 'AbortError';

const realClock = {
  now: () => Date.now(),
  // Looked up at call time, so a test's fake timers apply.
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (t) => clearTimeout(t),
};

/**
 * The search box's controller.
 * @param {object} deps
 * @param {(query: string) => Promise<ArrayLike<number> | null>} deps.captionSearch  point indices whose caption holds
 *   the query; null when the answer is stale
 * @param {((q: string, opts: { k: number, signal: AbortSignal }) => Promise<{ results: { id: string }[] }>) | null}
 * deps.search
 *   api.js search(); null when the server has no search by meaning
 * @param {(uuid: string) => number} deps.indexOfId  the point index of an asset, or -1 (not in this snapshot)
 * @param {(indices: ArrayLike<number> | null, opts: { fit: boolean }) => void} deps.onEmphasis
 * @param {(n: number) => void} deps.onNewPhotos
 * @param {(state: SearchState) => void} deps.onChange
 * @param {() => 'enter' | 'auto' | 'off'} [deps.fitMode]  the search setting `fit` now, read at each result, so
 *   a change in the settings applies without a new controller; without it a caption search never moves the camera
 * @param {{ now: () => number, setTimeout: Function, clearTimeout: Function }} [deps.clock]
 */
export function createSearch({
  captionSearch,
  search,
  indexOfId,
  onEmphasis,
  onNewPhotos,
  onChange,
  fitMode = () => 'off',
  clock = realClock,
}) {
  /** @type {SearchState} */
  let state = INITIAL;
  let gen = 0;
  let debounce = null;
  let slow = null;
  let tick = null;
  let abort = null;
  // Whether the cloud shows an emphasis of ours, so a clear only ends what this box started.
  let emphasised = false;
  let disposed = false;

  const set = (patch) => {
    state = { ...state, ...patch };
    if (!disposed) onChange(state);
  };

  const stop = (t) => t !== null && clock.clearTimeout(t);

  /** Drops whatever runs: timers, the fetch, and every answer still on its way. */
  function cancel() {
    gen += 1;
    stop(debounce);
    stop(slow);
    stop(tick);
    debounce = slow = tick = null;
    if (abort) abort.abort();
    abort = null;
  }

  function emphasise(indices, fit) {
    if (indices && indices.length > 0) {
      onEmphasis(indices, { fit });
      emphasised = true;
    } else if (emphasised) {
      onEmphasis(null, { fit: false });
      emphasised = false;
    }
  }

  function fail(err, kind) {
    const error = errorOf(err, clock.now(), kind);
    emphasise(null, false);
    set({ kind, phase: 'error', count: 0, hits: null, error, retryIn: secondsLeft(error) });
    if (error.retryAt !== null) countDown(gen);
  }

  const secondsLeft = (error) => (error.retryAt === null ? null : Math.max(0, Math.ceil((error.retryAt - clock.now()) / 1000)));

  function countDown(g) {
    tick = clock.setTimeout(() => {
      tick = null;
      if (g !== gen || state.phase !== 'error') return;
      const left = secondsLeft(state.error);
      if (left !== state.retryIn) set({ retryIn: left });
      if (left > 0) countDown(g);
    }, 1000);
  }

  /** `fit`: this search was asked for with `Enter`, so it flies unless the settings say never. */
  function runCaption(query, fit = false) {
    const g = gen;
    captionSearch(query).then(
      (hits) => {
        if (g !== gen || disposed || hits === null) return;
        const mode = fitMode();
        emphasise(hits, mode === 'auto' || (fit && mode !== 'off'));
        set({ kind: 'caption', phase: 'done', count: hits.length, hits, error: null, retryIn: null });
      },
      (err) => {
        if (g !== gen || disposed) return;
        fail(err, 'caption');
      },
    );
  }

  function runMeaning(query) {
    const g = gen;
    const ac = typeof AbortController === 'undefined' ? null : new AbortController();
    abort = ac;
    set({ kind: 'meaning', phase: 'searching', count: 0, hits: null, error: null, retryIn: null });
    slow = clock.setTimeout(() => {
      slow = null;
      if (g === gen && state.phase === 'searching') set({ phase: 'slow' });
    }, SLOW_MS);
    // Called now, not on a later tick, so the request leaves with the key press; a throw is a failed search.
    let pending;
    try {
      pending = Promise.resolve(search(query, { k: API_K, signal: ac?.signal }));
    } catch (err) {
      pending = Promise.reject(err);
    }
    pending.then(
        (answer) => {
          if (g !== gen || disposed) return;
          stop(slow);
          slow = null;
          abort = null;
          const known = [];
          let unknown = 0;
          for (const r of answer.results) {
            const i = indexOfId(r.id);
            if (i >= 0) known.push(i);
            else unknown += 1;
          }
          // api.md §10.1: hits this snapshot does not have yet; the page offers a reload.
          if (unknown > 0) onNewPhotos(unknown);
          emphasise(known, true);
          set({ phase: 'done', count: known.length, hits: known });
        },
        (err) => {
          if (g !== gen || disposed || isAbort(err)) return;
          stop(slow);
          slow = null;
          abort = null;
          fail(err, 'meaning');
        },
      );
  }

  return {
    /** @returns {SearchState} */
    get state() {
      return state;
    },

    /** The field changed: a meaning search still running is dropped; a caption search follows after DEBOUNCE_MS. */
    input(text) {
      const value = String(text);
      cancel();
      const query = value.trim();
      if ([...query].length < MIN_CAPTION) {
        emphasise(null, false);
        set({ ...INITIAL, text: value });
        return;
      }
      // A result stays on screen until the next one replaces it; a wait or an error is about the old text.
      const keep = state.phase === 'done';
      set(keep ? { text: value } : { ...INITIAL, text: value });
      const g = gen;
      debounce = clock.setTimeout(() => {
        debounce = null;
        if (g === gen) runCaption(query);
      }, DEBOUNCE_MS);
    },

    /** `Enter` or "Search": the search by meaning for the text in the field; without one, the caption search now. */
    submit() {
      const query = state.text.trim();
      if (query === '' || (!search && [...query].length < MIN_CAPTION)) return;
      cancel();
      if (search) runMeaning(query);
      else runCaption(query, true);
    },

    /** "Show matches": fly to the hits on screen again (the page frames the shown ones). */
    fit() {
      if (state.phase !== 'done' || !state.hits || state.hits.length === 0) return;
      emphasise(state.hits, true);
    },

    /** "Try again": the search that failed, again. */
    retry() {
      if (state.phase !== 'error') return;
      const query = state.text.trim();
      cancel();
      if (state.kind === 'caption') {
        set({ phase: 'idle', error: null, retryIn: null });
        if ([...query].length >= MIN_CAPTION) runCaption(query);
      } else if (query !== '') {
        runMeaning(query);
      }
    },

    /** `Escape` or the clear button: the field empties and the cloud is whole again. */
    clear() {
      cancel();
      emphasise(null, false);
      set(INITIAL);
    },

    /** The component unmounts: nothing runs or reports any more. */
    dispose() {
      cancel();
      disposed = true;
    },
  };
}

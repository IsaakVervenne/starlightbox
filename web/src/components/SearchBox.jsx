// The search box: one field in the shell's top bar for both searches. Typing filters by caption
// in the Worker; `Enter` or "Search" asks the API for the photos that best match the meaning and flies to them. The
// rules (timings, dropped answers, errors) live in lib/search.js; this file renders its state and wires the field.
//
// Props (pages/Cloud.jsx gives them):
//   snapshot     { version, immich, manifest, n, sections, indexOfId(uuid) }: the loaded snapshot (snapshot.js)
//   worker       the cloud Worker's client (worker/client.js), or null while it starts
//   onEmphasis   (indices: ArrayLike<number> | null, { fit: boolean }) => void: keeps the hits bright and dims the
//                rest; `fit` flies the camera to them. null ends the search.
//   onNewPhotos  (n: number) => void: n hits that this snapshot does not have yet (api.md §10.1); the page shows
//                how many, and asks to reload
//   visible      Uint8Array n | null: the page's visible mask (1 = shown: the archive filter and the legend respected).
//                The count names only shown hits (the page fits the camera to those too); null: all shown.
//   meaning      whether the server has search by meaning (api.md §7.2 `features.search`); false leaves the caption
//                search alone: no "Search" button, and no text that points to the other search
//   look         the search settings (lib/search.js cleanSearch): `fit` when the camera flies to caption hits
//                ("Show matches" unless 'off'), `step` whether "Previous"/"Next" and the arrow keys step through
//   onStep       (index: number) => void: centre the view on this shown hit and show its card
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { search as apiSearch } from '../lib/api.js';
import { t } from '../lib/i18n.js';
import {
  DEFAULT_SEARCH,
  INITIAL,
  MAX_QUERY,
  createSearch,
  describe,
  hitPosition,
  positionText,
  retryText,
  shownHits,
  stepHit,
} from '../lib/search.js';
import { loadCaptions } from '../lib/snapshot.js';
import { Icon } from './Icon.jsx';
import './SearchBox.css';

/** A key in another control (the panel's selects, a button) is that control's own. */
const inOtherControl = (e, field) => {
  const t = e.target;
  return t !== field && typeof t?.closest === 'function' && Boolean(t.closest('input, textarea, select'));
};

const NO_STEP = () => {};

const Chevron = ({ up = false }) => (
  <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" focusable="false">
    <path
      d={up ? 'M4 10l4-4 4 4' : 'M4 6l4 4 4-4'}
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);

/**
 * @param {{ snapshot: object | null, worker: object | null,
 *   onEmphasis: (indices: ArrayLike<number> | null, opts: { fit: boolean }) => void,
 *   onNewPhotos: (n: number) => void, visible?: ArrayLike<number> | null, meaning?: boolean,
 *   look?: { fit: 'enter' | 'auto' | 'off', step: boolean }, onStep?: (index: number) => void }} props
 */
export default function SearchBox({
  snapshot,
  worker,
  onEmphasis,
  onNewPhotos,
  visible = null,
  meaning = true,
  look = DEFAULT_SEARCH,
  onStep = NO_STEP,
}) {
  const [state, setState] = useState(INITIAL);
  const control = useRef(null);
  const field = useRef(null);
  const statusId = useId();
  // The page's callbacks are stable, but a ref keeps a new one from restarting the controller (and losing the text).
  // The fit setting is read at each result through it too, so changing it in the settings keeps the search.
  const callbacks = useRef({ onEmphasis, onNewPhotos, onStep, fit: look.fit });
  useEffect(() => {
    callbacks.current = { onEmphasis, onNewPhotos, onStep, fit: look.fit };
  }, [onEmphasis, onNewPhotos, onStep, look.fit]);

  // ---- Captions: loaded and handed to the Worker once per snapshot, after first paint (snapshot.md §10). ----
  // `captionsIn()` is the one promise both the early start and a caption search wait for; a failed load is forgotten,
  // so "Try again" loads again (loadCaptions forgets a failed download too).
  const captionsIn = useRef(null);
  useEffect(() => {
    if (!snapshot || !worker) return undefined;
    let pending = null;
    const load = () => {
      if (!pending) {
        pending = loadCaptions(snapshot.version, snapshot.n)
          .then((captions) => worker.captions(captions))
          .catch((err) => {
            pending = null;
            throw err;
          });
      }
      return pending;
    };
    captionsIn.current = load;
    let timer = null;
    // Two frames: the first one the page draws with the search box in it, then the download.
    const frame = requestAnimationFrame(() => {
      timer = setTimeout(() => load().catch((err) => console.warn('captions:', err?.rule ?? err?.code ?? err?.message)), 0);
    });
    return () => {
      cancelAnimationFrame(frame);
      if (timer !== null) clearTimeout(timer);
      if (captionsIn.current === load) captionsIn.current = null;
    };
  }, [snapshot, worker]);

  // ---- The controller: one per snapshot and Worker. ----
  useEffect(() => {
    if (!snapshot || !worker) return undefined;
    const c = createSearch({
      captionSearch: async (query) => {
        if (!captionsIn.current) throw new Error('captions not started');
        await captionsIn.current();
        const answer = await worker.captionSearch(query);
        return answer ? answer.indices : null;
      },
      search: meaning ? apiSearch : null,
      indexOfId: (uuid) => snapshot.indexOfId(uuid),
      onEmphasis: (indices, opts) => callbacks.current.onEmphasis(indices, opts),
      onNewPhotos: (n) => callbacks.current.onNewPhotos(n),
      onChange: setState,
      fitMode: () => callbacks.current.fit,
    });
    control.current = c;
    return () => {
      c.dispose();
      if (control.current === c) control.current = null;
      setState(INITIAL);
    };
  }, [snapshot, worker, meaning]);

  // ---- Escape outside the field: the page ends the emphasis (cloudState 'escape'), so the box empties with it. ----
  useEffect(() => {
    const onKey = (e) => {
      if (e.key !== 'Escape' || e.defaultPrevented || inOtherControl(e, field.current)) return;
      const c = control.current;
      if (c && (c.state.text !== '' || c.state.phase !== 'idle')) c.clear();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const status = describe(state, visible, meaning);
  const has = state.text !== '';

  // ---- Stepping through the hits: only the shown ones, in the order the search gave them. ----
  const shown = useMemo(() => (state.phase === 'done' ? shownHits(state.hits, visible) : []), [state.phase, state.hits, visible]);
  // The hit the view was last stepped to. The counter shows where it stands among the shown hits now, so after a new
  // result or a filter change it shows its new place, or nothing once it is gone (the page then takes its card away
  // too), and the next step starts again from the first or the last.
  const [current, setCurrent] = useState(null);
  const pos = hitPosition(shown, current);
  const canFit = look.fit !== 'off';
  const canStep = look.step;
  const step = (dir) => {
    const next = stepHit(shown, current, dir);
    if (next === null) return;
    setCurrent(next);
    callbacks.current.onStep(next);
  };

  return (
    <div className="panel search" role="search">
      <form
        className="search-row"
        onSubmit={(e) => {
          e.preventDefault();
          control.current?.submit();
        }}
      >
        <Icon name="search" size={19} />
        <input
          ref={field}
          className="field search-field"
          type="search"
          value={state.text}
          onChange={(e) => control.current?.input(e.target.value)}
          onKeyDown={(e) => {
            // The field keeps its own Escape (pages/Cloud.jsx leaves a key in a field alone).
            if (e.key === 'Escape' && (has || state.phase !== 'idle')) {
              e.preventDefault();
              control.current?.clear();
            } else if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && canStep && shown.length > 0 && !e.altKey) {
              // A one-line field has no use for them: the next and the previous hit.
              e.preventDefault();
              step(e.key === 'ArrowDown' ? 1 : -1);
            }
          }}
          placeholder={t(meaning ? 'search.placeholder' : 'search.placeholderCaptions')}
          aria-label={t('search.label')}
          aria-describedby={statusId}
          aria-invalid={status.invalid ? 'true' : undefined}
          maxLength={MAX_QUERY}
          autoComplete="off"
          spellCheck={false}
          enterKeyHint="search"
          disabled={!worker}
        />
        {meaning && (
          <button type="submit" className="btn btn-primary" disabled={!worker}>
            {t('search.submit')}<Icon name="enter" size={15} />
          </button>
        )}
        {has && (
          <button type="button" className="btn" aria-label={t('search.clearLabel')} onClick={() => control.current?.clear()}>
            {t('search.clear')}
          </button>
        )}
      </form>
      <div id={statusId} className="search-status" aria-live="polite">
        {status.text !== null && (
          <p className="search-line" data-tone={status.tone} data-retry={status.retry ? '' : undefined}>
            <span className="search-text">{status.text}</span>
            {status.retry && (
              <span className="search-retry">
                {/* Not announced every second: the live region reads the message, the countdown is for the eye. */}
                {status.retry.inSeconds > 0 && (
                  <span className="muted" aria-live="off">
                    {retryText(status.retry.inSeconds)}
                  </span>
                )}
                <button
                  type="button"
                  className="btn"
                  disabled={status.retry.inSeconds > 0}
                  onClick={() => control.current?.retry()}
                >
                  {t('search.retry')}
                </button>
              </span>
            )}
          </p>
        )}
      </div>
      {shown.length > 0 && (canFit || canStep) && (
        <div className="search-hits">
          {canFit && (
            <button type="button" className="btn" title={t('search.fitLabel')} onClick={() => control.current?.fit()}>
              <Icon name="fit" size={15} />{t('search.fit')}
            </button>
          )}
          {canStep && (
            <div className="search-step">
              <button type="button" className="btn" aria-label={t('search.previousLabel')} title={t('search.previousLabel')} onClick={() => step(-1)}>
                <Chevron up />
                {t('search.previous')}
              </button>
              <button type="button" className="btn" aria-label={t('search.nextLabel')} title={t('search.nextLabel')} onClick={() => step(1)}>
                <Chevron />
                {t('search.next')}
              </button>
              {/* Read out on each step; empty until the first one. */}
              <span className="search-pos" aria-live="polite">
                {pos > 0 ? positionText(pos, shown.length) : ''}
              </span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

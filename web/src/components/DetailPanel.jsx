// The detail panel: the clicked photo's preview, its caption, date, place, people and
// badges (lib/pointInfo.js, the same text as the hover card), "Open in Immich" and "Similar photos".
//
// Mounted by pages/Cloud.jsx in the shell's `detail` slot while a point is selected; the slot is the opaque column
// (Shell.css .shell-detail) and this file fills it. It never edits pages/Cloud.jsx.
//
// Props:
//   snapshot     { version, immich, manifest, n, sections, indexOfId(uuid) }: the loaded snapshot (snapshot.js)
//   index        the selected point's index, or null
//   onClose      () => void: clears the selection
//   onEmphasis   (indices: ArrayLike<number> | null, { fit: boolean }) => void: keeps these stars bright, dims the rest
//                and, with `fit`, flies the camera to them
//   onNewPhotos  (n: number) => void: n results this snapshot does not have yet (api.md §10.1)
//   emphasisOwned  the page's highlight is still this panel's (the last action owns it): when a search takes it over,
//                the line with the number of similar photos goes away
//   visible      Uint8Array n | null: the page's visible mask (1 = shown; archive filter and legend), null: all shown.
//                The count names only the neighbours that can be seen, as the search box does (the page flies to those)
//   canFindSimilar  whether the server has "Similar photos" (api.md §7.2 `features.similar`); false: no button
// Captions are loaded here, through snapshot.js loadCaptions(version, n), never by the page.
//
// Focus: when a photo opens, the panel itself takes the focus, so Tab goes on from here and a key the
// page listens for still reaches it. Escape is the page's key (it closes the panel and ends the emphasis); × closes
// too. On close the focus goes back to the canvas. While a video plays, the player has the focus and keeps its keys
// (VideoFrame, lib/video.js).
//
// The `data-*` attributes say which picture, video, caption and "similar" state the panel is in, for a script that
// takes screenshots.
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { ApiError, checkSession, similar, thumbUrl } from '../lib/api.js';
import { t } from '../lib/i18n.js';
import { FLAG, peopleNames, peopleText, pointInfo } from '../lib/pointInfo.js';
import { shownHits } from '../lib/search.js';
import { SIMILAR_K, immichLink, similarIndices } from '../lib/similar.js';
import { loadCaptions, uuidAt } from '../lib/snapshot.js';
import { thumbHashAt, thumbHashToDataURL } from '../lib/thumbhash.js';
import { CHECKING, UNPLAYABLE, failureOf, hasNoPicture, playerKeeps, startVideo, videoUrl } from '../lib/video.js';
import { useScrollFade } from './useScrollFade.js';
import { Icon } from './Icon.jsx';
import './DetailPanel.css';

/** The status line after an answer with `total` neighbours in this snapshot, `shown` of them visible now. */
function shownText(shown, total) {
  const hidden = total - shown;
  if (shown === 0) return t('detail.allHidden', { n: hidden });
  return hidden > 0 ? t('detail.litSomeHidden', { n: shown, hidden }) : t('detail.lit', { n: shown });
}

// The detail panel names more people than the hover card (5): it has the room, and the body scrolls.
const MAX_PEOPLE = 20;

// Leave room for both the metadata and the actions on the shorter display.
const FRAME_W = 382;
const FRAME_H = 450;
const MIN_SIDE = 96;

/** The picture's box: the point's aspect ratio (width / height, snapshot.md §5) inside FRAME_W × FRAME_H. */
function frameSize(aspect) {
  const a = Number.isFinite(aspect) && aspect > 0 ? aspect : 1;
  if (FRAME_W / a <= FRAME_H) return { width: FRAME_W, height: Math.max(MIN_SIDE, Math.round(FRAME_W / a)) };
  return { width: Math.max(MIN_SIDE, Math.round(FRAME_H * a)), height: FRAME_H };
}

/** The thumbhash of point `i` as a data: URL, or null; a malformed one costs the placeholder, not the panel. */
function hashUrl(sections, i) {
  try {
    const bytes = thumbHashAt(sections.thumbhash, i);
    return bytes ? thumbHashToDataURL(bytes) : null;
  } catch {
    return null;
  }
}

/** Gives the focus back to the canvas, which scene.js makes focusable from code (`tabindex="-1"`, never a Tab stop). */
function focusCanvas(shell) {
  const canvas = shell?.querySelector('canvas[data-cloud-canvas]');
  if (canvas?.isConnected) canvas.focus({ preventScroll: true });
}

const CloseIcon = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false">
    <path d="M3 3l10 10M13 3L3 13" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
  </svg>
);

const PlayIcon = () => (
  <svg viewBox="0 0 24 24" width="28" height="28" aria-hidden="true" focusable="false">
    <path d="M8 4.5v15l12-7.5z" fill="currentColor" />
  </svg>
);

const OutIcon = () => (
  <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" focusable="false">
    <path d="M6 3H3v10h10v-3M9 3h4v4M13 3L7 9" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="square" />
  </svg>
);

/**
 * The picture's box of a video: its still (`children`) with a play button, the browser's own player after a click, and
 * the still again with the reason under it when the video does not play. Nothing of the video is asked for before the
 * click. The caller gives it the `uuid` as `key`, so another photo unmounts it, also one at the same index of another
 * version: that stops the playback and the download, and a photo that comes back starts at its still.
 */
function VideoFrame({ uuid, poster, style, children }) {
  const [phase, setPhase] = useState('still'); // still | playing | failed
  const [failure, setFailure] = useState(null); // its `message` says what to do (lib/video.js)
  const video = useRef(null);
  const button = useRef(null);
  const hadFocus = useRef(false);
  const reason = useRef(null); // the AbortController of the question why it failed

  useEffect(() => () => reason.current?.abort(), []);
  useLayoutEffect(() => {
    if (phase === 'playing') {
      const el = video.current;
      const stop = startVideo(el, videoUrl(uuid));
      // The button that had the focus is gone; in the player the keys work at once.
      el.focus({ preventScroll: true });
      return stop;
    }
    if (hadFocus.current) button.current?.focus({ preventScroll: true });
    hadFocus.current = false;
    return undefined;
  }, [phase, uuid]);

  const play = () => {
    reason.current?.abort();
    // At once, not after this handler: Safari plays with sound only from within the click (startVideo).
    flushSync(() => {
      setFailure(null);
      setPhase('playing');
    });
  };

  const fail = async (known = null) => {
    if (phase !== 'playing') return;
    hadFocus.current = document.activeElement === video.current;
    setPhase('failed');
    setFailure(known ?? CHECKING);
    if (known) return;
    const controller = new AbortController();
    reason.current = controller;
    const why = await failureOf(uuid, { signal: controller.signal });
    if (why !== null) setFailure(why);
  };

  return (
    <>
      <div className="detail-frame" style={style} data-video={phase}>
        {children}
        {phase === 'playing' ? (
          <video
            ref={video}
            className="detail-player"
            controls
            playsInline
            tabIndex={0}
            poster={poster}
            aria-label={t('value.mediaType.video')}
            onError={() => fail()}
            onLoadedMetadata={(e) => hasNoPicture(e.currentTarget) && fail(UNPLAYABLE)}
            onKeyDown={(e) => playerKeeps(e.key, document.fullscreenElement !== null) && e.stopPropagation()}
          />
        ) : (
          <button
            ref={button}
            type="button"
            className="btn detail-play"
            onClick={play}
            aria-label={t('video.play')}
            aria-describedby="detail-video-status"
            title={t('video.play')}
          >
            <PlayIcon />
          </button>
        )}
      </div>
      <p id="detail-video-status" className="detail-status" role="status" data-tone="error">
        {failure?.message}
      </p>
    </>
  );
}

/**
 * @param {{ snapshot: object | null, index: number | null, onClose: () => void,
 *   onEmphasis: (indices: ArrayLike<number> | null, opts: { fit: boolean }) => void,
 *   onNewPhotos: (n: number) => void, emphasisOwned?: boolean, visible?: ArrayLike<number> | null,
 *   canFindSimilar?: boolean }} props
 */
export default function DetailPanel({
  snapshot,
  index,
  onClose,
  onEmphasis,
  onNewPhotos,
  emphasisOwned = true,
  visible = null,
  canFindSimilar = true,
}) {
  const box = useRef(null);
  const body = useRef(null);
  const version = snapshot ? snapshot.version : null;
  const n = snapshot ? snapshot.n : 0;
  const open = snapshot !== null && Number.isInteger(index) && index >= 0 && index < n;
  const at = open ? index : null;

  // ---- Focus: the panel on every photo it opens, the canvas again when it closes. ----
  useEffect(() => {
    if (at !== null) box.current?.focus({ preventScroll: true });
  }, [at]);
  // A layout effect: its cleanup runs while the panel is still in the document, so it can tell whether the focus was
  // in it. Focus that moved elsewhere on purpose (the search field) stays where it is.
  useLayoutEffect(() => {
    const el = box.current;
    const shell = el?.closest('.shell') ?? null;
    return () => {
      const active = document.activeElement;
      if (active && active !== document.body && el && !el.contains(active)) return;
      focusCanvas(shell);
    };
  }, []);

  // ---- The captions: loaded once per version (snapshot.js keeps the download). After a failure the next photo
  // tries again; the same photo does not, so a broken file is not fetched in a loop. A late answer after the panel
  // closed or for another version is dropped.
  const [captions, setCaptions] = useState(null); // { version, list } or { version, failed: true, at }
  const mine = captions && captions.version === version ? captions : null;
  let attempt = 'first';
  if (mine && !mine.failed) attempt = 'done';
  else if (mine) attempt = mine.at === at ? 'wait' : `retry-${at}`;
  useEffect(() => {
    if (!version || attempt === 'done' || attempt === 'wait') return undefined;
    let alive = true;
    const tried = at;
    loadCaptions(version, n).then(
      (list) => alive && setCaptions({ version, list }),
      () => alive && setCaptions({ version, failed: true, at: tried }),
    );
    return () => {
      alive = false;
    };
    // `at` only names the photo that tried; a new photo starts a new try through `attempt`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, n, attempt]);

  // ---- The picture: the thumbhash at once, the preview over it once it has loaded. ----
  const hash = useMemo(() => (open ? hashUrl(snapshot.sections, index) : null), [open, snapshot, index]);
  const [preview, setPreview] = useState({ index: null, status: 'loading' }); // status: loading | loaded | failed
  const previewStatus = preview.index === at ? preview.status : 'loading';

  // ---- "Similar photos": one request at a time, aborted when another photo opens or the panel closes. ----
  const [found, setFound] = useState({ index: null, status: 'idle' }); // idle | loading | done | error
  const request = useRef(null);
  useEffect(
    () => () => {
      request.current?.abort();
      request.current = null;
    },
    [at],
  );
  const result = found.index === at ? found : { index: at, status: 'idle' };

  useScrollFade(body, 'y', `${at}|${mine ? 'c' : ''}`);

  if (!open) return null;

  const { sections } = snapshot;
  const uuid = uuidAt(sections.ids.ids, index);
  const info = pointInfo(snapshot, index, mine?.list ?? null);
  const people = peopleText(peopleNames(sections.people, snapshot.manifest?.dictionaries, index), MAX_PEOPLE);
  const isVideo = (sections.points.flags[index] & FLAG.VIDEO) !== 0;
  const size = frameSize(sections.points.aspect[index]);
  const v = sections.points.thumbVersion[index];
  // thumbVersion 0: no thumbnail row in Immich, so the thumbhash is the only picture (snapshot.md §5).
  const src = v === 0 ? null : thumbUrl(uuid, v, 'preview');
  const link = immichLink(snapshot.immich, uuid);
  const captionState = mine?.failed ? 'failed' : info.caption === undefined ? 'loading' : info.caption === null ? 'none' : 'shown';
  const showPreview = src !== null && previewStatus !== 'failed';
  const image = showPreview && previewStatus === 'loaded' ? 'preview' : hash ? 'thumbhash' : 'none';
  const settled = src === null || previewStatus !== 'loading';
  const picture = (
    <>
      {hash && <img className="detail-img" src={hash} alt="" />}
      {showPreview && (
        <img
          key={index}
          className="detail-img"
          src={src}
          alt=""
          decoding="async"
          data-loaded={previewStatus === 'loaded' ? '' : undefined}
          onLoad={() => setPreview({ index, status: 'loaded' })}
          onError={() => {
            setPreview({ index, status: 'failed' });
            checkSession(); // an expired session looks like a missing picture here
          }}
        />
      )}
    </>
  );

  const findSimilar = async () => {
    if (result.status === 'loading') return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const self = index;
    setFound({ index: self, status: 'loading' });
    try {
      const answer = await similar(uuid, { k: SIMILAR_K, signal: controller.signal });
      if (controller.signal.aborted) return;
      const { indices, unknown } = similarIndices(answer.results, snapshot.indexOfId, { self });
      // The photo itself stays bright and in the frame with its neighbours.
      if (indices.length > 0) onEmphasis(Uint32Array.from([self, ...indices]), { fit: true });
      if (unknown > 0) onNewPhotos(unknown);
      setFound({ index: self, status: 'done', indices });
    } catch (err) {
      if (controller.signal.aborted || err?.name === 'AbortError') return;
      // The code only: never an id or a value from the data (AGENTS.md, Limits).
      console.warn('similar:', err?.code ?? err?.name ?? 'error');
      setFound({ index: self, status: 'error', error: err });
    } finally {
      if (request.current === controller) request.current = null;
    }
  };

  let status = '';
  if (result.status === 'loading') status = t('detail.searching');
  // A count of stars the panel no longer lights would be wrong: after a search took the highlight, the line goes.
  else if (result.status === 'done') {
    const total = result.indices.length;
    status = total === 0 ? t('detail.none') : emphasisOwned ? shownText(shownHits(result.indices, visible).length, total) : '';
  }
  else if (result.status === 'error') status = result.error instanceof ApiError ? result.error.message : t('detail.unexpected');

  return (
    <section
      ref={box}
      className="detail"
      tabIndex={-1}
      aria-labelledby="detail-title"
      data-index={index}
      data-image={image}
      data-settled={settled ? '' : undefined}
      data-caption={captionState}
      data-similar={result.status}
    >
      <div className="panel-head">
        <h2 id="detail-title" className="panel-title">
          <Icon name="photo" />{t(isVideo ? 'value.mediaType.video' : 'value.mediaType.photo')}
        </h2>
        <button type="button" className="btn btn-icon detail-close" onClick={onClose} aria-label={t('common.close')} title={t('common.closeHint')}>
          <CloseIcon />
        </button>
      </div>

      <div ref={body} className="panel-body detail-body">
        {isVideo ? (
          <VideoFrame key={uuid} uuid={uuid} poster={(showPreview ? src : hash) ?? undefined} style={size}>
            {picture}
          </VideoFrame>
        ) : (
          <div className="detail-frame" style={size}>
            {picture}
          </div>
        )}

        <p className="detail-date">{info.date}</p>
        {captionState === 'shown' && <p className="detail-caption">{info.caption}</p>}
        {captionState !== 'shown' && (
          <p className="detail-caption muted">
            {t(captionState === 'loading' ? 'caption.loading' : captionState === 'failed' ? 'caption.failed' : 'caption.none')}
          </p>
        )}

        {(info.place || people) && (
          <dl className="detail-list">
            {info.place && (
              <div className="detail-row">
                <dt>{t('detail.place')}</dt>
                <dd>{info.place}</dd>
              </div>
            )}
            {people && (
              <div className="detail-row">
                <dt>{t('dim.person')}</dt>
                <dd>{people}</dd>
              </div>
            )}
          </dl>
        )}

        {info.badges.length > 0 && (
          <ul className="detail-badges">
            {info.badges.map((b) => (
              <li key={b.key} className="badge" data-badge={b.key}>
                {b.text}
              </li>
            ))}
          </ul>
        )}
      </div>

      {(link || canFindSimilar) && (
        <div className="panel-foot detail-actions">
          <div className="detail-buttons">
            {link && (
              <a className="btn btn-primary" href={link.href} target={link.target} rel={link.rel}>
                {t('detail.open')}
                <OutIcon />
                <span className="sr-only">{t('detail.newTab')}</span>
              </a>
            )}
            {canFindSimilar && (
              <button
                type="button"
                className="btn"
                onClick={findSimilar}
                aria-busy={result.status === 'loading' ? 'true' : undefined}
                aria-describedby="detail-similar-status"
              >
                <Icon name="clusters" />{t('detail.similar')}
              </button>
            )}
          </div>
          {canFindSimilar && (
            <p id="detail-similar-status" className="detail-status" role="status" data-tone={result.status === 'error' ? 'error' : undefined}>
              {status}
            </p>
          )}
        </div>
      )}
    </section>
  );
}

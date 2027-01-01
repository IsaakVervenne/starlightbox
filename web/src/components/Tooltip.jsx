// The hover card: the hovered photo in its own aspect ratio (thumbhash at once, then the 128 px cell, then
// the 250 px thumbnail: lib/hoverImage.js) with its caption, date, place, people and badges (lib/pointInfo.js).
// Placed next to the pointer, flipped at the window's edges, never catching the pointer.
//
// Mounted by pages/Cloud.jsx in the shell's `overlay` slot, next to the `.labels` root: the card is a direct child of
// that slot with the class `tooltip`, so the label layer finds its box and keeps cluster names off it
// (labelLayer.js tipBox). Shell.css puts the slot above every panel.
//
// Props (pages/Cloud.jsx gives them):
//   snapshot  { version, immich, manifest, n, sections, indexOfId(uuid) }: the loaded snapshot (snapshot.js)
//   index     the hovered point's index, or null (a hidden point is never hovered)
//   at        { x, y } in CSS px of the canvas: where the pointer met the point (it follows the point while it moves)
// Captions are loaded here, through snapshot.js loadCaptions(version, n), never by the page.
//
// aria-hidden: the card changes on every star the pointer passes, far too often for a screen reader.
// The `data-*` attributes say which picture and caption state the card is in, for a script that takes screenshots.
import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { createHoverImage } from '../lib/hoverImage.js';
import { t } from '../lib/i18n.js';
import { pointInfo } from '../lib/pointInfo.js';
import { loadCaptions } from '../lib/snapshot.js';
import './Tooltip.css';

// After a failed captions load, how long before a hover tries again.
const CAPTION_RETRY_MS = 10_000;

// The picture's longer side in CSS px (the card's inner width, Tooltip.css --tooltip-frame), and the shortest side a
// panorama keeps, so it still reads as a picture.
const FRAME = 240;
const MIN_SIDE = 64;
// From the pointer to the card, and from the card to the window's edge.
const GAP_X = 16;
const GAP_Y = 14;
const MARGIN = 8;

/** The picture's box: the point's aspect ratio (width / height, snapshot.md §5) inside FRAME × FRAME. */
function frameSize(aspect) {
  const a = Number.isFinite(aspect) && aspect > 0 ? aspect : 1;
  if (a >= 1) return { width: FRAME, height: Math.max(MIN_SIDE, Math.round(FRAME / a)) };
  return { width: Math.max(MIN_SIDE, Math.round(FRAME * a)), height: FRAME };
}

const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, hi));

/**
 * Where the card goes: right of and below the pointer; left of it when it would leave the window on the right, above
 * it at the bottom; always inside the window (`MARGIN` from each edge, the top-left edge first when it is too big).
 */
function place(at, w, h, viewW, viewH) {
  const right = at.x + GAP_X;
  const x = right + w > viewW - MARGIN ? at.x - GAP_X - w : right;
  const below = at.y + GAP_Y;
  const y = below + h > viewH - MARGIN ? at.y - GAP_Y - h : below;
  return { left: clamp(x, MARGIN, viewW - MARGIN - w), top: clamp(y, MARGIN, viewH - MARGIN - h) };
}

const noSubscribe = () => () => {};
const noImage = () => null;

/**
 * @param {{ snapshot: object | null, index: number | null, at: { x: number, y: number } | null }} props
 */
export default function Tooltip({ snapshot, index, at }) {
  const card = useRef(null);
  const version = snapshot ? snapshot.version : null;
  const n = snapshot ? snapshot.n : 0;

  // ---- The picture: one pipeline per snapshot; clear() on unmount cancels its requests and frees its blob URLs. ----
  const hover = useMemo(
    () => (snapshot ? createHoverImage({ version: snapshot.version, sections: snapshot.sections }) : null),
    [snapshot],
  );
  useEffect(() => () => hover?.clear(), [hover]);
  const image = useSyncExternalStore(hover ? hover.subscribe : noSubscribe, hover ? hover.getImage : noImage);
  // A layout effect: show() hands the thumbhash over in the same call, and the store's update renders before the
  // browser paints, so the card never shows a frame without a picture.
  useLayoutEffect(() => {
    hover?.show(index);
  }, [hover, index]);

  // ---- The captions: loaded once per version. After a failure, nothing for CAPTION_RETRY_MS, then the next hovered
  // point tries again once. Not every hover: a sweep across the stars would otherwise download and parse the whole
  // captions file once per star while it keeps failing. A late answer for another version is dropped (`live`).
  const [captions, setCaptions] = useState(null); // { version, list } or { version, failed: true, tries, ready }
  const mine = captions && captions.version === version ? captions : null;
  let attempt = 'first'; // a new key starts one load; 'done' and 'wait' start none
  if (mine && !mine.failed) attempt = 'done';
  else if (mine) attempt = mine.ready && index !== null ? `retry-${mine.tries}` : 'wait';
  const live = useRef(version);
  useLayoutEffect(() => {
    live.current = version;
  }, [version]);
  useEffect(() => {
    if (!version || attempt === 'done' || attempt === 'wait') return;
    loadCaptions(version, n).then(
      (list) => live.current === version && setCaptions({ version, list }),
      () =>
        live.current === version &&
        setCaptions((c) => ({ version, failed: true, tries: (c?.version === version && c.failed ? c.tries : 0) + 1, ready: false })),
    );
  }, [version, n, attempt]);
  useEffect(() => {
    if (!mine?.failed || mine.ready) return undefined;
    const timer = setTimeout(() => setCaptions((c) => (c === mine ? { ...c, ready: true } : c)), CAPTION_RETRY_MS);
    return () => clearTimeout(timer);
  }, [mine]);

  // ---- Next to the pointer, inside the window: measured after every render, before the paint. ----
  useLayoutEffect(() => {
    const el = card.current;
    const view = el?.parentElement;
    if (!el || !view || !at) return;
    const { left, top } = place(at, el.offsetWidth, el.offsetHeight, view.clientWidth, view.clientHeight);
    el.style.transform = `translate(${Math.round(left)}px, ${Math.round(top)}px)`;
  });

  if (!snapshot || index === null || index === undefined || !at) return null;

  const info = pointInfo(snapshot, index, mine?.list ?? null);
  const size = frameSize(snapshot.sections.points.aspect[index]);
  // The pipeline's picture until show() has run for this index: the thumbhash, decoded here from the same cache.
  const pic = image && image.index === index ? image : null;
  const hash = pic ? pic.hash : hover.hashOf(index);
  const src = pic ? pic.src : hash;
  const kind = pic ? pic.kind : hash ? 'thumbhash' : null;
  const captionState = mine?.failed ? 'failed' : info.caption === undefined ? 'loading' : info.caption === null ? 'none' : 'shown';

  return (
    <div
      ref={card}
      className="tooltip"
      aria-hidden="true"
      data-index={index}
      data-image={kind ?? 'none'}
      data-settled={pic?.settled ? '' : undefined}
      data-caption={captionState}
    >
      <div className="tooltip-frame" style={size}>
        {hash && <img className="tooltip-img" src={hash} alt="" />}
        {src && src !== hash && <img key={index} className="tooltip-img" src={src} alt="" />}
      </div>
      <div className="tooltip-text">
        {captionState === 'shown' && <p className="tooltip-caption">{info.caption}</p>}
        {captionState === 'loading' && <p className="tooltip-caption muted">{t('caption.loading')}</p>}
        {captionState === 'failed' && <p className="tooltip-caption muted">{t('caption.failed')}</p>}
        <p className="num">{info.date}</p>
        {info.place && <p className="muted">{info.place}</p>}
        {info.people && <p className="tooltip-people">{info.people}</p>}
        {info.badges.length > 0 && (
          <ul className="tooltip-badges">
            {info.badges.map((b) => (
              <li key={b.key} className="badge" data-badge={b.key}>
                {b.text}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

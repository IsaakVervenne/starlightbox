// The hover card's image pipeline: which picture of the hovered point to show
// and when. Pure logic with injected fetch, clock and URL makers, so hoverImage.test.js runs it on a fake clock.
//
// 1. The thumbhash (thumbhash.bin, snapshot.md §8), decoded in the same call as show(): nothing to wait for (< 16 ms).
// 2. The 128 px cell (`POST /api/cells`, api.md §8) through a cells.js queue, asked first in line (< 100 ms).
// 3. The 250 px thumbnail (`GET /api/thumb/{uuid}?v=`, api.md §9), best effort, asked once the pointer has rested on
//    the point for THUMB_DELAY_MS: a sweep across the stars does not send one Immich request per star it passes.
//
// Each picture replaces a lesser one and never a better one (a thumbnail that comes before the cell stays). Moving to
// another point cancels the old point's effects: its thumbnail timer stops, its thumbnail download is aborted, and a
// cell that still comes in is kept for a later hover but not shown. A point with `thumbVersion` 0 has no thumbnail row
// and never asks `/api/thumb` (snapshot.md §5); a cell the API answered `none` or `error` is never asked again for this
// snapshot version (the queue remembers it, cells.js).
import { request, thumbUrl } from './api.js';
import { CELL, createCellQueue } from './cells.js';
import { uuidAt } from './snapshot.js';
import { thumbHashAt, thumbHashToDataURL } from './thumbhash.js';

/** The kinds of picture, from least to best. */
export const KIND = Object.freeze({ HASH: 'thumbhash', CELL: 'cell', THUMB: 'thumb' });
const RANK = { [KIND.HASH]: 1, [KIND.CELL]: 2, [KIND.THUMB]: 3 };

/** How long the pointer rests on a point before its thumbnail is asked for. */
export const THUMB_DELAY_MS = 120;

// Thumbnail answers that will not change for this snapshot: never asked again. Anything else (Immich down, a network
// error) is tried again on the next hover.
const THUMB_FINAL = new Set(['asset_gone', 'unknown_asset', 'bad_version']);

/**
 * @typedef {object} HoverImage
 * @property {number} index           the point this picture belongs to
 * @property {'thumbhash'|'cell'|'thumb'|null} kind   null: the point has no thumbhash and nothing else came yet
 * @property {string|null} src        the best picture so far (a data: or blob: URL), or null
 * @property {string|null} hash       the thumbhash as a data: URL, or null when the point has none
 * @property {boolean} settled        nothing more is on its way for this point
 */

/**
 * A pipeline for one snapshot version. `show(index)` returns the first picture at once (the thumbhash); later pictures
 * reach `subscribe` listeners. `getImage()` and `subscribe()` fit React's useSyncExternalStore. `clear()` cancels
 * everything and revokes every blob URL; the pipeline stays usable (React's StrictMode runs an effect's cleanup and the
 * effect again).
 */
export function createHoverImage({
  version,
  sections,
  fetch = (...args) => globalThis.fetch(...args),
  onUnauthenticated,
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (id) => clearTimeout(id),
  now = () => Date.now(),
  thumbDelayMs = THUMB_DELAY_MS,
  hashToUrl = thumbHashToDataURL,
  toUrl = (blob) => URL.createObjectURL(blob),
  revoke = (url) => URL.revokeObjectURL(url),
  cacheSize = 48,
  hashCacheSize = 512,
  onFailure = () => {},
}) {
  const { thumbVersion } = sections.points;
  const n = thumbVersion.length;
  const listeners = new Set();
  const hashes = new Map(); // index → data: URL or null, least recently used first
  const cache = new Map(); // index → { cell?: blob URL, thumb?: blob URL }, least recently used first
  const thumbGone = new Set(); // indices whose thumbnail answer was final
  const jobs = new Set(); // thumbnail downloads on their way, for idle()
  let queue = null;
  let current = null;
  let image = null;
  let waiting = { cell: false, thumb: false };
  let thumbJob = null; // { index, timer, controller }

  function emit(next) {
    image = next;
    for (const cb of listeners) cb(image);
  }

  function update(index, kind, src) {
    if (index !== current || !image) return;
    const better = kind !== null && (image.kind === null || RANK[kind] > RANK[image.kind]);
    const settled = !waiting.cell && !waiting.thumb;
    if (!better && settled === image.settled) return;
    emit({ ...image, ...(better ? { kind, src } : {}), settled });
  }

  function touch(map, index, value) {
    map.delete(index);
    map.set(index, value);
  }

  function evict() {
    for (const [index, entry] of cache) {
      if (cache.size <= cacheSize) break;
      if (index === current) continue;
      if (entry.cell) revoke(entry.cell);
      if (entry.thumb) revoke(entry.thumb);
      cache.delete(index);
    }
  }

  function store(index, kind, url) {
    const entry = cache.get(index) ?? {};
    if (entry[kind]) revoke(entry[kind]);
    touch(cache, index, { ...entry, [kind]: url });
    evict();
  }

  /** The thumbhash of point `index` as a data: URL, or null; decoded once and kept for the most recent points. */
  function hashOf(index) {
    if (hashes.has(index)) {
      const url = hashes.get(index);
      touch(hashes, index, url);
      return url;
    }
    const bytes = thumbHashAt(sections.thumbhash, index);
    let url = null;
    try {
      url = bytes ? hashToUrl(bytes) : null;
    } catch (err) {
      // A malformed thumbhash costs the placeholder, not the card.
      onFailure(err);
    }
    touch(hashes, index, url);
    if (hashes.size > hashCacheSize) hashes.delete(hashes.keys().next().value);
    return url;
  }

  function cellsArrived(q, records) {
    if (q !== queue) return; // the answer of a queue that clear() closed
    for (const { index, status, bytes } of records) {
      if (status === CELL.OK) store(index, KIND.CELL, toUrl(new Blob([bytes], { type: 'image/webp' })));
      if (index !== current) continue;
      waiting = { ...waiting, cell: false };
      update(index, status === CELL.OK ? KIND.CELL : null, status === CELL.OK ? cache.get(index).cell : null);
    }
  }

  function cells() {
    if (!queue) {
      const q = createCellQueue({
        version,
        fetch,
        onUnauthenticated,
        now,
        onCells: (records) => cellsArrived(q, records),
        onFailure: (err) => onFailure(err),
      });
      queue = q;
    }
    return queue;
  }

  /** Asks for the cell of `index`; true when an answer is on its way. */
  function wantCell(index) {
    const q = cells();
    const state = q.state(index);
    // `none`/`error` are final; `pending` waits for its retry time (cells.js), so nothing is on its way now.
    if (state === 'none' || state === 'error' || state === 'pending') return false;
    q.want([index], { first: true });
    return !q.closed && q.state(index) !== 'pending';
  }

  function cancelThumb() {
    if (!thumbJob) return;
    if (thumbJob.timer !== null) clearTimer(thumbJob.timer);
    thumbJob.controller?.abort();
    thumbJob = null;
  }

  function loadThumb(index) {
    const controller = new AbortController();
    const job = { index, timer: null, controller };
    thumbJob = job;
    const done = () => {
      if (thumbJob === job) thumbJob = null;
    };
    const promise = request(thumbUrl(uuidAt(sections.ids.ids, index), thumbVersion[index]), {
      fetch,
      onUnauthenticated,
      signal: controller.signal,
    })
      .then((res) => res.blob())
      .then(
        (blob) => {
          done();
          if (controller.signal.aborted) return;
          store(index, KIND.THUMB, toUrl(blob));
          if (index !== current) return;
          waiting = { ...waiting, thumb: false };
          update(index, KIND.THUMB, cache.get(index).thumb);
        },
        (err) => {
          done();
          if (controller.signal.aborted) return;
          if (THUMB_FINAL.has(err?.code)) thumbGone.add(index);
          onFailure(err);
          if (index !== current) return;
          waiting = { ...waiting, thumb: false };
          update(index, null, null);
        },
      )
      .finally(() => jobs.delete(promise));
    jobs.add(promise);
  }

  function show(index) {
    const valid = Number.isInteger(index) && index >= 0 && index < n;
    const next = valid ? index : null;
    if (next === current) return image;
    cancelThumb();
    current = next;
    if (next === null) {
      waiting = { cell: false, thumb: false };
      emit(null);
      return image;
    }
    const hash = hashOf(next);
    const entry = cache.get(next);
    if (entry) touch(cache, next, entry);
    const hasThumbRow = thumbVersion[next] !== 0;
    const thumb = entry?.thumb ?? null;
    const cell = entry?.cell ?? null;
    waiting = {
      cell: !thumb && !cell && wantCell(next),
      thumb: !thumb && hasThumbRow && !thumbGone.has(next),
    };
    if (waiting.thumb) {
      const job = { index: next, timer: null, controller: null };
      job.timer = setTimer(() => {
        if (thumbJob !== job) return;
        loadThumb(next);
      }, thumbDelayMs);
      thumbJob = job;
    }
    const src = thumb ?? cell ?? hash;
    const kind = thumb ? KIND.THUMB : cell ? KIND.CELL : hash ? KIND.HASH : null;
    emit({ index: next, kind, src, hash, settled: !waiting.cell && !waiting.thumb });
    return image;
  }

  return {
    show,
    hashOf,
    getImage: () => image,
    subscribe(cb) {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    /** Resolves when no cell request and no thumbnail download is on its way (tests). Timers do not count. */
    async idle() {
      for (;;) {
        await queue?.idle();
        if (jobs.size === 0) return;
        await Promise.allSettled([...jobs]);
      }
    },
    clear() {
      cancelThumb();
      queue?.close();
      queue = null;
      current = null;
      waiting = { cell: false, thumb: false };
      for (const entry of cache.values()) {
        if (entry.cell) revoke(entry.cell);
        if (entry.thumb) revoke(entry.thumb);
      }
      cache.clear();
      emit(null);
    },
  };
}

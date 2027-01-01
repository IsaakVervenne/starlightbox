// Where the photo quads get their pictures: `POST /api/cells` through the queue of cells.js, then photo.worker.js.
// It remembers the newest list of wanted points and keeps at most MAX_ASKED of them on their way, so a fast flight
// over the cloud never leaves a long queue of photos nobody looks at any more.
//
// A picture the server does not have yet (`pending`: the builder publishes the map first and makes the cells after it)
// is asked for again by a timer, so a map that nobody touches fills in by itself. Only the points in view, so at
// most MAX_QUADS, and only while one of them is pending: with every cell there, nothing extra is sent.
import { CELL, MAX_BATCH, createCellQueue } from '../cells.js';

/** Points asked for and not decoded yet, at most: two full requests. */
export const MAX_ASKED = 2 * MAX_BATCH;
/** The wait before pending points are asked for again: twice as long after each round without a picture, up to the most. */
export const RETRY_FIRST_MS = 30_000;
export const RETRY_MAX_MS = 5 * 60_000;
/** The timer comes this much later than the queue's own limit, so a rounded clock never makes it a moment too early. */
const RETRY_MARGIN_MS = 100;

/** The Worker side: decode(bytes) → { w, h, data } (cellImage.js), or null when the bytes are not a picture. */
export function createDecoder(start = () => new Worker(new URL('./photo.worker.js', import.meta.url), { type: 'module', name: 'photos' })) {
  let worker = null;
  let failed = false;
  let nextId = 1;
  const waiting = new Map();
  const giveUp = () => {
    for (const done of waiting.values()) done(null);
    waiting.clear();
  };
  const ensureWorker = () => {
    if (worker || failed) return worker;
    worker = start();
    worker.onmessage = ({ data: { id, cell } }) => {
      waiting.get(id)?.(cell);
      waiting.delete(id);
    };
    worker.onerror = (event) => {
      console.error('photo worker:', event?.message ?? 'unknown error');
      failed = true;
      giveUp();
    };
    return worker;
  };
  return {
    /** Eagerly boot the decoder Worker before the first cell batch arrives. */
    warmup() {
      ensureWorker();
    },
    decode(bytes) {
      if (failed) return Promise.resolve(null);
      ensureWorker();
      return new Promise((done) => {
        const id = nextId;
        nextId += 1;
        waiting.set(id, done);
        // A copy of its own to hand over: `bytes` is a view on the whole answer.
        const own = bytes.slice();
        worker.postMessage({ id, bytes: own }, [own.buffer]);
      });
    },
    close() {
      failed = true;
      worker?.terminate();
      giveUp();
    },
  };
}

/**
 * @param {object} deps
 * @param {string} deps.version                        the snapshot version the indices belong to
 * @param {(index: number) => boolean} deps.has        whether the picture is there already: then it is not asked for
 * @param {(index: number, cell: { w: number, h: number, data: Uint8Array }) => void} deps.onCell
 * @param {{ decode(bytes: Uint8Array): Promise<object | null>, close(): void }} [deps.decoder]
 * @param {Function} [deps.fetch]
 * @param {Function} [deps.onUnauthenticated]
 * @param {Document} [deps.page]                       a hidden page asks nothing by itself
 */
export function createPhotoCells({
  version,
  has,
  onCell,
  decoder = createDecoder(),
  fetch,
  onUnauthenticated,
  page = globalThis.document,
}) {
  let wanted = [];
  let closed = false;
  const asked = new Set(); // on their way, or in the decoder
  const broken = new Set(); // an answer that is not a picture: never again in this version
  let timer = null;
  let wait = RETRY_FIRST_MS;
  // The clock of the timers: it does not jump when somebody sets the time.
  const now = () => performance.now();
  const queue = createCellQueue({ version, fetch, onUnauthenticated, onCells, pendingRetryMs: RETRY_FIRST_MS, now });
  // Start the decoder Worker right away so it is warm before the first zoom fetches cells.
  decoder.warmup?.();

  function pump() {
    clearTimeout(timer);
    if (closed || queue.closed) return;
    const next = [];
    let pending = false;
    for (const i of wanted) {
      if (asked.size >= MAX_ASKED) break; // their answers pump again
      if (asked.has(i) || broken.has(i) || has(i)) continue;
      // `none`, `error` and a `pending` whose retry time has not come: the star stays (cells.js remembers them).
      const state = queue.state(i);
      // Not in `asked` and still `loading`: the answer being handled right now said `pending`.
      if (state === 'pending' || state === 'loading') pending = true;
      if (state !== null) continue;
      asked.add(i);
      next.push(i);
    }
    if (next.length) queue.want(next);
    // Counted from the last answer or view: by then every point of this round may be asked for again.
    if (pending && !page?.hidden) timer = setTimeout(retry, wait + RETRY_MARGIN_MS);
  }

  function retry() {
    wait = Math.min(wait * 2, RETRY_MAX_MS);
    pump();
  }

  /** Somebody looks again: a changed view, or a tab that comes back. */
  function lookAgain() {
    wait = RETRY_FIRST_MS;
    pump();
  }
  const onVisibility = () => (page.hidden ? clearTimeout(timer) : lookAgain());
  page?.addEventListener('visibilitychange', onVisibility);

  function onCells(records) {
    for (const { index, status, bytes } of records) {
      if (status !== CELL.OK || closed) {
        asked.delete(index);
        continue;
      }
      decoder.decode(bytes).then((cell) => {
        asked.delete(index);
        if (closed) return;
        if (cell) {
          wait = RETRY_FIRST_MS; // the cells are being made: the next ones may be there soon
          onCell(index, cell);
        } else broken.add(index);
        pump();
      });
    }
    pump();
  }

  return {
    /** The points whose picture is wanted now, the most wanted first; a new list replaces the old one. */
    want(indices) {
      wanted = indices;
      lookAgain();
    },
    /** Stops everything; an answer still on its way is dropped. */
    close() {
      closed = true;
      wanted = [];
      clearTimeout(timer);
      page?.removeEventListener('visibilitychange', onVisibility);
      queue.close();
      decoder.close();
    },
    /** Whether a picture is still on its way (a script that takes screenshots waits for it). */
    get busy() {
      return asked.size > 0;
    },
  };
}

// The 128 px cells of `POST /api/cells` (docs/specs/api.md §8): the reader of the binary answer (§8.2) and a small
// queue that batches the indices the scene wants, remembers which ones never need asking again, and follows the
// §8.2 rule that a failed request leaves every index it asked for `pending`.
import { postBinary } from './api.js';

/** The record statuses of api.md §8.2. A reader treats an unknown status (4–255) as `ERROR`. */
export const CELL = Object.freeze({ OK: 0, NONE: 1, PENDING: 2, ERROR: 3 });

/** Indices per request (api.md §8.1, §11). */
export const MAX_BATCH = 256;

const MAGIC = [0x43, 0x45, 0x4c, 0x4c]; // "CELL"
const FORMAT = 1;
const HEADER = 8;
const RECORD = 12;
const EMPTY = new Uint8Array(0);

/** A body that breaks a reader rule of api.md §8.2. `rule` is English, for the console, and holds no data. */
export class CellsFormatError extends Error {
  constructor(rule) {
    super(`cells: ${rule}`);
    this.name = 'CellsFormatError';
    this.rule = rule;
  }
}

/**
 * Reads a `POST /api/cells` body (api.md §8.2) for the indices that request sent, in that order. Rejects the whole
 * body (CellsFormatError) for a wrong magic, a format other than 1, a count that differs from `sentIndices`, a record
 * whose index is not the one sent at its position, a record past the end, or trailing bytes. `bytes` are views into
 * `buf`, not copies.
 * @param {ArrayBuffer} buf
 * @param {ArrayLike<number>} sentIndices
 * @returns {{index: number, status: number, bytes: Uint8Array}[]}
 */
export function readCells(buf, sentIndices) {
  if (buf.byteLength < HEADER) throw new CellsFormatError('short body');
  const dv = new DataView(buf);
  if (MAGIC.some((b, k) => dv.getUint8(k) !== b)) throw new CellsFormatError('bad magic');
  if (dv.getUint16(4, true) !== FORMAT) throw new CellsFormatError('unknown format');
  const count = dv.getUint16(6, true);
  if (count !== sentIndices.length) throw new CellsFormatError('bad count');
  const out = [];
  let p = HEADER;
  for (let i = 0; i < count; i++) {
    if (p + RECORD > buf.byteLength) throw new CellsFormatError('record past the end');
    const index = dv.getUint32(p, true);
    const status = dv.getUint8(p + 4);
    const length = dv.getUint32(p + 8, true);
    if (index !== sentIndices[i]) throw new CellsFormatError('index out of order');
    if (p + RECORD + length > buf.byteLength) throw new CellsFormatError('record past the end');
    // An `ok` record with no payload cannot be decoded; §8.2 promises length ≥ 1, so it counts as a broken cell
    // (status 3, not retried) rather than breaking the 255 other records of the body.
    const known = status <= CELL.ERROR && !(status === CELL.OK && length === 0);
    out.push({
      index,
      status: known ? status : CELL.ERROR,
      bytes: known && status === CELL.OK ? new Uint8Array(buf, p + RECORD, length) : EMPTY,
    });
    p += RECORD + length;
  }
  if (p !== buf.byteLength) throw new CellsFormatError('trailing bytes');
  return out;
}

/**
 * A queue of cell requests for one snapshot version.
 *
 * - `want(indices, { first })` asks for cells. Repeats are merged: an index that is queued or on its way is not asked
 *   twice, and a request never holds more than 256 indices or one index twice. `first` puts them at the front (the
 *   hovered point).
 * - `none` and `error` are remembered for this queue's version and never asked again. `ok` is not remembered: the
 *   texture pool may drop a cell and want it back.
 * - `pending` (the API's answer, or the §8.2 rule after a failed request) is asked again only when it is wanted again
 *   at least `pendingRetryMs` later, or after the `Retry-After` the API sent, whichever is longer.
 * - `401` (api.js already navigates to the login page) and `404 snapshot_gone` close the queue: nothing more is sent,
 *   and `onFailure` gets the ApiError. Every other failure is passed to `onFailure` too, and the queue goes on.
 *
 * `onCells(records)` gets the readCells records of each answer, and one `pending` record (empty `bytes`) per index of a
 * failed request.
 */
export function createCellQueue({
  version,
  onCells,
  onFailure = () => {},
  fetch,
  onUnauthenticated,
  maxInFlight = 2,
  pendingRetryMs = 30_000,
  now = () => Date.now(),
  schedule = queueMicrotask,
}) {
  const final = new Map(); // index → CELL.NONE | CELL.ERROR, for this version
  const retryAt = new Map(); // index → time before which a pending index is not asked again
  const queued = new Set(); // in want order; a Set keeps insertion order and makes a repeat free
  const loading = new Set();
  const active = new Set();
  let scheduled = false;
  let closed = false;

  function settle(records) {
    const t = now();
    for (const { index, status } of records) {
      if (status === CELL.NONE || status === CELL.ERROR) final.set(index, status);
      else if (status === CELL.PENDING) retryAt.set(index, t + pendingRetryMs);
      else retryAt.delete(index);
    }
  }

  function fail(indices, err) {
    const code = err?.code;
    if (code === 'unauthenticated' || code === 'snapshot_gone') {
      closed = true;
      queued.clear();
      onFailure(err);
      return;
    }
    // §8.2: a rejected body, a network error and any other non-200 answer leave every index `pending`, so a truncated
    // download never marks 256 cells as "do not retry".
    const wait = Math.max(pendingRetryMs, (err?.retryAfter ?? 0) * 1000);
    const t = now();
    for (const i of indices) retryAt.set(i, t + wait);
    onCells(indices.map((index) => ({ index, status: CELL.PENDING, bytes: EMPTY })));
    onFailure(err);
  }

  async function send(indices) {
    let records;
    try {
      const buf = await postBinary('/api/cells', { version, indices }, { fetch, onUnauthenticated });
      records = readCells(buf, indices);
    } catch (err) {
      fail(indices, err);
      return;
    }
    settle(records);
    onCells(records);
  }

  function pump() {
    scheduled = false;
    while (!closed && active.size < maxInFlight && queued.size > 0) {
      const indices = [];
      for (const i of queued) {
        indices.push(i);
        if (indices.length === MAX_BATCH) break;
      }
      for (const i of indices) {
        queued.delete(i);
        loading.add(i);
      }
      // A throwing onCells or onFailure is the caller's bug: shown in the console, and the queue goes on.
      const job = send(indices)
        .catch((err) => console.error('cells:', err))
        .finally(() => {
          for (const i of indices) loading.delete(i);
          active.delete(job);
          pump();
        });
      active.add(job);
    }
  }

  function want(indices, { first = false } = {}) {
    if (closed) return;
    // All indices are checked before the queue changes: a throw half-way through a `first` call would otherwise have
    // taken the earlier indices out of the queue without putting them back.
    for (const i of indices) {
      if (!Number.isInteger(i) || i < 0 || i > 0xffffffff) throw new TypeError('cells: an index is a u32 integer');
    }
    const t = now();
    const fresh = [];
    for (const i of indices) {
      if (final.has(i) || loading.has(i) || (retryAt.get(i) ?? 0) > t) continue;
      if (first) queued.delete(i);
      else if (queued.has(i)) continue;
      fresh.push(i);
    }
    if (first) {
      const rest = [...queued];
      queued.clear();
      for (const i of [...fresh, ...rest]) queued.add(i);
    } else {
      for (const i of fresh) queued.add(i);
    }
    if (queued.size > 0 && !scheduled) {
      scheduled = true;
      schedule(pump);
    }
  }

  return {
    version,
    want,
    /** `none`, `error`, `queued`, `loading`, `pending` (waiting to be asked again) or null. */
    state(i) {
      if (final.has(i)) return final.get(i) === CELL.NONE ? 'none' : 'error';
      if (loading.has(i)) return 'loading';
      if (queued.has(i)) return 'queued';
      return (retryAt.get(i) ?? 0) > now() ? 'pending' : null;
    },
    /** Resolves when nothing is queued or on its way (tests, and a caller that wants to know a burst is done). */
    async idle() {
      for (;;) {
        await null; // lets a pump scheduled with queueMicrotask run first
        if (active.size === 0 && !scheduled) return;
        await Promise.allSettled([...active]);
      }
    },
    /** Stops the queue: nothing queued is sent; answers on their way still reach `onCells`. */
    close() {
      closed = true;
      queued.clear();
    },
    get closed() {
      return closed;
    },
  };
}

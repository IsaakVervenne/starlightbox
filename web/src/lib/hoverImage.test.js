// The hover card's image pipeline on a fake clock and a fake fetch: synthetic sections, no network.
import { describe, expect, it } from 'vitest';
import { CELL } from './cells.js';
import { KIND, THUMB_DELAY_MS, createHoverImage } from './hoverImage.js';

const VERSION = '20261208T120000Z-3a523c';
/** Lets the fake answers' promise chains (Response.blob() included) run out. */
const flush = () => new Promise((resolve) => setTimeout(resolve, 5));

// Four synthetic points. Point 2 has no thumbnail row (thumbVersion 0); point 3 has no thumbhash.
const THUMB_VERSION = [11, 22, 0, 33];
function sections() {
  const ids = new Uint8Array(16 * THUMB_VERSION.length);
  for (let i = 0; i < THUMB_VERSION.length; i++) ids[16 * i + 15] = i + 1; // 00000000-…-00000000000<i+1>
  return {
    points: { thumbVersion: Uint32Array.from(THUMB_VERSION) },
    ids: { ids },
    thumbhash: { offsets: Uint32Array.from([0, 2, 4, 6, 6]), bytes: Uint8Array.from([1, 1, 2, 2, 3, 3]) },
  };
}

/** A clock whose timers run only when the test moves it on. */
function fakeClock() {
  let t = 0;
  let id = 0;
  const timers = new Map();
  return {
    now: () => t,
    setTimer: (fn, ms) => {
      timers.set(++id, { at: t + ms, fn });
      return id;
    },
    clearTimer: (k) => timers.delete(k),
    pending: () => timers.size,
    advance(ms) {
      t += ms;
      for (const [k, timer] of [...timers].sort((a, b) => a[1].at - b[1].at)) {
        if (timer.at > t) continue;
        timers.delete(k);
        timer.fn();
      }
    },
  };
}

/** A §8.2 body for the indices of one request. */
function cellsBody(indices, statusOf) {
  const recs = indices.map((index) => {
    const status = statusOf(index);
    return { index, status, payload: status === CELL.OK ? Uint8Array.from([0x52, 0x49, 0x46, 0x46, index]) : new Uint8Array(0) };
  });
  const out = new Uint8Array(8 + recs.reduce((s, r) => s + 12 + r.payload.length, 0));
  const dv = new DataView(out.buffer);
  out.set([0x43, 0x45, 0x4c, 0x4c]);
  dv.setUint16(4, 1, true);
  dv.setUint16(6, recs.length, true);
  let p = 8;
  for (const r of recs) {
    dv.setUint32(p, r.index, true);
    dv.setUint8(p + 4, r.status);
    dv.setUint32(p + 8, r.payload.length, true);
    out.set(r.payload, p + 12);
    p += 12 + r.payload.length;
  }
  return out.buffer;
}

/**
 * A fetch for /api/cells and /api/thumb. `cell(index)` gives each index's status (OK by default; NONE for a point
 * without a thumbnail row, as the API does). With `hold`, an answer waits until the test calls `release()`.
 */
function fakeFetch({ cell = (i) => (THUMB_VERSION[i] === 0 ? CELL.NONE : CELL.OK), hold = false } = {}) {
  const calls = [];
  const fetch = (url, init = {}) => {
    const call = { url, init, indices: null, released: false };
    calls.push(call);
    const answer = () => {
      if (url === '/api/cells') {
        call.indices = JSON.parse(init.body).indices;
        return new Response(cellsBody(call.indices, cell), { status: 200 });
      }
      return new Response(new Blob([Uint8Array.from([7, 7, 7])], { type: 'image/webp' }), { status: 200 });
    };
    if (url === '/api/cells') call.indices = JSON.parse(init.body).indices;
    if (!hold) return Promise.resolve(answer());
    return new Promise((resolve, reject) => {
      call.release = () => resolve(answer());
      init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    });
  };
  const of = (prefix) => calls.filter((c) => c.url.startsWith(prefix));
  return { fetch, calls, cells: () => of('/api/cells'), thumbs: () => of('/api/thumb/') };
}

function setup(options = {}) {
  const clock = fakeClock();
  const net = fakeFetch(options);
  let blobs = 0;
  const revoked = [];
  const seen = [];
  const hover = createHoverImage({
    version: VERSION,
    sections: sections(),
    fetch: net.fetch,
    onUnauthenticated: () => {},
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
    now: clock.now,
    hashToUrl: (bytes) => `hash:${[...bytes].join(',')}`,
    toUrl: () => `blob:${++blobs}`,
    revoke: (url) => revoked.push(url),
  });
  hover.subscribe((image) => seen.push(image));
  return { hover, clock, net, seen, revoked };
}

describe('createHoverImage', () => {
  it('gives the thumbhash first, in the same call', () => {
    const { hover, seen, net } = setup();
    const first = hover.show(0);
    expect(first).toMatchObject({ index: 0, kind: KIND.HASH, src: 'hash:1,1', hash: 'hash:1,1', settled: false });
    expect(seen).toEqual([first]);
    expect(hover.getImage()).toBe(first);
    expect(net.calls).toEqual([]); // nothing was fetched for it
  });

  it('replaces the thumbhash with the cell when it arrives, then the cell with the thumbnail', async () => {
    const { hover, clock, net, seen } = setup();
    hover.show(1);
    await hover.idle();
    expect(net.cells().map((c) => c.indices)).toEqual([[1]]);
    expect(hover.getImage()).toMatchObject({ index: 1, kind: KIND.CELL, hash: 'hash:2,2', settled: false });
    // The thumbnail is asked only once the pointer has rested on the point.
    expect(net.thumbs()).toEqual([]);
    clock.advance(THUMB_DELAY_MS - 1);
    expect(net.thumbs()).toEqual([]);
    clock.advance(1);
    expect(net.thumbs().map((c) => c.url)).toEqual(['/api/thumb/00000000-0000-0000-0000-000000000002?v=22']);
    await hover.idle();
    expect(hover.getImage()).toMatchObject({ index: 1, kind: KIND.THUMB, settled: true });
    expect(seen.map((s) => s.kind)).toEqual([KIND.HASH, KIND.CELL, KIND.THUMB]);
    // Every picture keeps the thumbhash under it, and each one replaces the one before.
    expect(new Set(seen.map((s) => s.hash))).toEqual(new Set(['hash:2,2']));
    expect(new Set(seen.map((s) => s.src)).size).toBe(3);
  });

  it('keeps a thumbnail that came before the cell', async () => {
    const { hover, clock, net } = setup({ hold: true });
    hover.show(1);
    await Promise.resolve();
    clock.advance(THUMB_DELAY_MS);
    net.thumbs()[0].release();
    await flush();
    expect(hover.getImage().kind).toBe(KIND.THUMB);
    const thumb = hover.getImage().src;
    net.cells()[0].release();
    await hover.idle();
    expect(hover.getImage()).toMatchObject({ kind: KIND.THUMB, src: thumb, settled: true });
  });

  it('cancels the old point when the pointer moves on: no picture of it, no thumbnail request', async () => {
    const { hover, clock, net, seen } = setup({ hold: true });
    hover.show(0);
    await Promise.resolve(); // the queue sends point 0's cell request
    hover.show(1);
    // Point 0's thumbnail timer is gone; only point 1's is left.
    expect(clock.pending()).toBe(1);
    clock.advance(THUMB_DELAY_MS);
    expect(net.thumbs().map((c) => c.url)).toEqual(['/api/thumb/00000000-0000-0000-0000-000000000002?v=22']);
    await flush(); // the queue sends point 1's cell request
    for (const c of net.cells()) c.release();
    net.thumbs()[0].release();
    await hover.idle();
    expect(seen.filter((s) => s.index === 0).map((s) => s.kind)).toEqual([KIND.HASH]);
    expect(hover.getImage()).toMatchObject({ index: 1, kind: KIND.THUMB });
  });

  it('aborts a thumbnail download on its way when the pointer moves on, and ignores its answer', async () => {
    const { hover, clock, net, seen } = setup({ hold: true });
    hover.show(0);
    clock.advance(THUMB_DELAY_MS);
    const [download] = net.thumbs();
    expect(download.init.signal.aborted).toBe(false);
    hover.show(3);
    expect(download.init.signal.aborted).toBe(true);
    await flush(); // the queue sends the cell request
    for (const c of net.cells()) c.release();
    await hover.idle();
    expect(seen.some((s) => s.index === 0 && s.kind === KIND.THUMB)).toBe(false);
    expect(hover.getImage().index).toBe(3);
  });

  it('never asks /api/thumb for a point with thumbVersion 0', async () => {
    const { hover, clock, net } = setup();
    hover.show(2);
    clock.advance(10 * THUMB_DELAY_MS);
    await hover.idle();
    clock.advance(10 * THUMB_DELAY_MS);
    expect(net.thumbs()).toEqual([]);
    expect(hover.getImage()).toMatchObject({ index: 2, kind: KIND.HASH, settled: true });
  });

  it('does not ask a `none` cell again', async () => {
    const { hover, net } = setup();
    hover.show(2);
    await hover.idle();
    hover.show(0);
    await hover.idle();
    const again = hover.show(2);
    await hover.idle();
    expect(net.cells().map((c) => c.indices)).toEqual([[2], [0]]);
    // Nothing is on its way for it, so the card is settled at once.
    expect(again).toMatchObject({ index: 2, kind: KIND.HASH, settled: true });
  });

  it('shows a cached cell at once when the pointer comes back', async () => {
    const { hover, net } = setup();
    hover.show(3);
    await hover.idle();
    const cell = hover.getImage().src;
    hover.show(0);
    expect(hover.show(3)).toMatchObject({ kind: KIND.CELL, src: cell });
    expect(net.cells().filter((c) => c.indices.includes(3))).toHaveLength(1);
  });

  it('starts without a picture for a point without a thumbhash', () => {
    const { hover } = setup();
    expect(hover.show(3)).toMatchObject({ index: 3, kind: null, src: null, hash: null });
  });

  it('shows nothing for null and for an index outside the snapshot', () => {
    const { hover } = setup();
    hover.show(0);
    expect(hover.show(null)).toBeNull();
    expect(hover.show(99)).toBeNull();
    expect(hover.show(-1)).toBeNull();
  });

  it('clear() cancels, revokes every blob URL, and the pipeline still works afterwards', async () => {
    const { hover, clock, net, revoked } = setup();
    hover.show(1);
    await hover.idle();
    clock.advance(THUMB_DELAY_MS);
    await hover.idle();
    hover.clear();
    expect(revoked.sort()).toEqual(['blob:1', 'blob:2']);
    expect(hover.getImage()).toBeNull();
    hover.show(1);
    await hover.idle();
    expect(hover.getImage().kind).toBe(KIND.CELL);
    expect(net.cells()).toHaveLength(2);
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MAX_ASKED, RETRY_FIRST_MS, RETRY_MAX_MS, createDecoder, createPhotoCells } from './photoCells.js';

const VERSION = '20260101T000000Z-abcdef';
const flush = () => new Promise((done) => setTimeout(done, 0));

/** The api.md §8.2 body: one record per index, `ok` with one byte unless `statusOf` says otherwise. */
function body(indices, statusOf) {
  const records = indices.map((index) => ({ index, status: statusOf(index) }));
  const out = new DataView(new ArrayBuffer(8 + records.reduce((sum, r) => sum + 12 + (r.status === 0 ? 1 : 0), 0)));
  [0x43, 0x45, 0x4c, 0x4c].forEach((b, k) => out.setUint8(k, b));
  out.setUint16(4, 1, true);
  out.setUint16(6, records.length, true);
  let p = 8;
  for (const { index, status } of records) {
    out.setUint32(p, index, true);
    out.setUint8(p + 4, status);
    out.setUint32(p + 8, status === 0 ? 1 : 0, true);
    p += 12;
    if (status === 0) {
      out.setUint8(p, index & 0xff);
      p += 1;
    }
  }
  return out.buffer;
}

/** Photo cells with a fake API that answers when `answer()` is called, and a decoder that returns what it got. */
function setup({ statusOf = () => 0, decode = async (bytes) => ({ w: 128, h: 128, data: bytes }) } = {}) {
  const requests = [];
  const there = new Map();
  const cells = createPhotoCells({
    version: VERSION,
    has: (i) => there.has(i),
    onCell: (i, cell) => there.set(i, cell),
    decoder: { decode, close() {} },
    fetch: (_url, init) =>
      new Promise((resolve) => {
        const { indices } = JSON.parse(init.body);
        requests.push({ indices, answer: () => resolve(new Response(body(indices, statusOf))) });
      }),
  });
  return { cells, there, requests, asked: () => requests.flatMap((r) => r.indices) };
}

const range = (from, to) => Array.from({ length: to - from }, (_, k) => from + k);

describe('createPhotoCells', () => {
  it('fetches the wanted points in batches, the first ones first, and nothing twice', async () => {
    const { cells, there, requests, asked } = setup();
    cells.want(range(0, 300));
    cells.want(range(0, 300)); // the next frame
    await flush();
    expect(requests.map((r) => r.indices)).toEqual([range(0, 256), range(256, 300)]);
    requests.forEach((r) => r.answer());
    await flush();
    expect(there.size).toBe(300);
    cells.want(range(0, 300)); // all there: the camera came back
    await flush();
    expect(asked()).toHaveLength(300);
    there.delete(7); // the pool gave its layer away
    cells.want(range(0, 300));
    await flush();
    expect(requests[2].indices).toEqual([7]);
  });

  it('asks at most MAX_ASKED ahead and then goes on with the newest list, not the old one', async () => {
    const { cells, requests, asked } = setup();
    cells.want(range(0, 1000));
    await flush();
    cells.want(range(5000, 5010));
    await flush();
    expect(asked()).toEqual(range(0, MAX_ASKED));
    requests[0].answer();
    await flush();
    expect(requests[2].indices).toEqual(range(5000, 5010));
    requests[1].answer();
    await flush();
    expect(asked()).toHaveLength(MAX_ASKED + 10);
  });

  it('leaves a point without a cell, or with bytes that are no picture, alone', async () => {
    const statusOf = (i) => [0, 1, 2, 3][i % 4];
    const { cells, there, requests } = setup({ statusOf, decode: async (bytes) => (bytes[0] === 4 ? null : { w: 1, h: 1, data: bytes }) });
    cells.want(range(0, 8));
    await flush();
    requests[0].answer();
    await flush();
    expect([...there.keys()]).toEqual([0]);
    cells.want(range(0, 8));
    await flush();
    expect(requests).toHaveLength(1);
  });

  it('drops an answer that comes after close()', async () => {
    const { cells, there, requests } = setup();
    cells.want([1]);
    await flush();
    cells.close();
    requests[0].answer();
    await flush();
    expect(there.size).toBe(0);
    cells.want([2]);
    await flush();
    expect(requests).toHaveLength(1);
  });
});

describe('pending pictures on a map that nobody touches', () => {
  beforeEach(() => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance', 'Date'] }));
  afterEach(() => vi.useRealTimers());

  /** Photo cells on a server that has the points in `made`; `rounds` holds when each request came, in whole seconds. */
  function setupFill() {
    const made = new Set();
    const there = new Set();
    const requests = [];
    const page = Object.assign(new EventTarget(), { hidden: false });
    const show = (visible) => {
      page.hidden = !visible;
      page.dispatchEvent(new Event('visibilitychange'));
    };
    const start = performance.now();
    const cells = createPhotoCells({
      version: VERSION,
      has: (i) => there.has(i),
      onCell: (i) => there.add(i),
      decoder: { decode: async () => ({ w: 1, h: 1 }), close() {} },
      fetch: async (_url, init) => {
        const { indices } = JSON.parse(init.body);
        requests.push({ at: Math.floor((performance.now() - start) / 1000), indices });
        return new Response(body(indices, (i) => (made.has(i) ? 0 : 2)));
      },
      page,
    });
    const pass = (ms) => vi.advanceTimersByTimeAsync(ms);
    return { cells, made, there, requests, show, pass, rounds: () => requests.map((r) => r.at) };
  }

  it('asks again by itself until the pictures are there, and then never again', async () => {
    const { cells, made, there, requests, pass } = setupFill();
    cells.want([1, 2, 3]);
    await pass(1000);
    expect(requests).toHaveLength(1);
    made.add(1).add(2);
    await pass(RETRY_FIRST_MS);
    expect([...there]).toEqual([1, 2]);
    made.add(3);
    await pass(RETRY_FIRST_MS);
    expect(requests.map((r) => r.indices)).toEqual([[1, 2, 3], [1, 2, 3], [3]]);
    expect(there.size).toBe(3);
    expect(vi.getTimerCount()).toBe(0);
    await pass(10 * RETRY_MAX_MS);
    expect(requests).toHaveLength(3);
  });

  it('sets no timer when every cell is there, or when there will never be one', async () => {
    const { cells, made, requests, pass } = setupFill();
    range(0, 700).forEach((i) => made.add(i));
    cells.want(range(0, 700));
    await pass(10);
    expect(requests).toHaveLength(3);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('waits twice as long after each round without a picture, up to a limit, and starts over after one', async () => {
    const { cells, made, requests, rounds, pass } = setupFill();
    cells.want([1, 2]);
    await pass(1000_000);
    expect(rounds()).toEqual([0, 30, 90, 210, 450, 750]);
    made.add(1);
    await pass(100_000); // the round at 1050 s brings one, and 30 s later the other is asked for again
    expect(requests.slice(6).map((r) => [r.at, r.indices])).toEqual([[1050, [1, 2]], [1080, [2]]]);
  });

  it('asks for every point of a full view in each round, and only for the points in view', async () => {
    const { cells, requests, pass } = setupFill();
    cells.want(range(0, 1000));
    await pass(1000);
    expect(requests).toHaveLength(4);
    await pass(RETRY_FIRST_MS);
    expect(requests).toHaveLength(8);
    expect(requests.slice(4).flatMap((r) => r.indices).sort((a, b) => a - b)).toEqual(range(0, 1000));
    cells.want([5000]);
    await pass(2 * RETRY_FIRST_MS);
    expect(requests.slice(8).map((r) => r.indices)).toEqual([[5000], [5000]]);
    cells.want([]);
    await pass(RETRY_MAX_MS);
    expect(requests).toHaveLength(10);
  });

  it('asks nothing while the tab is hidden, and at once when it comes back', async () => {
    const { cells, requests, show, pass } = setupFill();
    cells.want([1]);
    await pass(1000);
    show(false);
    await pass(RETRY_MAX_MS);
    expect(requests).toHaveLength(1);
    show(false); // some browsers say it twice
    await pass(1000);
    expect(requests).toHaveLength(1);
    show(true);
    await pass(10);
    expect(requests).toHaveLength(2);
    await pass(RETRY_FIRST_MS + 1000);
    expect(requests).toHaveLength(3);
    // An answer that comes while the tab is hidden sets no timer either.
    show(false);
    cells.want([2]);
    await pass(RETRY_MAX_MS);
    expect(requests).toHaveLength(4);
    cells.close();
    show(true);
    await pass(RETRY_MAX_MS);
    expect(requests).toHaveLength(4);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe('createDecoder', () => {
  it('matches answers to requests, and gives null once the Worker fails', async () => {
    const worker = { sent: [], postMessage: (m) => worker.sent.push(m), terminate() {} };
    const decoder = createDecoder(() => worker);
    const [a, b] = [decoder.decode(new Uint8Array([1])), decoder.decode(new Uint8Array([2]))];
    worker.onmessage({ data: { id: worker.sent[1].id, cell: 'second' } });
    expect(await b).toBe('second');
    const log = console.error;
    console.error = () => {};
    worker.onerror({ message: 'no module' });
    console.error = log;
    expect(await a).toBe(null);
    expect(await decoder.decode(new Uint8Array([3]))).toBe(null);
  });

  it('warmup() boots the worker eagerly once and createPhotoCells calls it on load', () => {
    let starts = 0;
    const worker = { sent: [], postMessage: (m) => worker.sent.push(m), terminate() {} };
    const decoder = createDecoder(() => {
      starts += 1;
      return worker;
    });
    expect(starts).toBe(0);
    decoder.warmup();
    decoder.warmup();
    expect(starts).toBe(1);
    expect(typeof worker.onmessage).toBe('function');
    expect(typeof worker.onerror).toBe('function');
    decoder.close();

    // After close(), warmup() does not spawn a new worker.
    let afterClose = 0;
    const closedDecoder = createDecoder(() => {
      afterClose += 1;
      return worker;
    });
    closedDecoder.close();
    closedDecoder.warmup();
    expect(afterClose).toBe(0);

    // createPhotoCells invokes decoder.warmup() immediately.
    let warmed = 0;
    const cells = createPhotoCells({
      version: VERSION,
      has: () => false,
      onCell() {},
      decoder: { warmup: () => { warmed += 1; }, decode: async () => null, close() {} },
      fetch: async () => new Response(body([], () => 0)),
    });
    expect(warmed).toBe(1);
    cells.close();
  });
});

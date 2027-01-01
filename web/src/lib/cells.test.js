import { readdirSync, readFileSync, readlinkSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it, vi } from 'vitest';
import { handle } from '../../dev/fixtureApi.js';
import { CELL, CellsFormatError, createCellQueue, MAX_BATCH, readCells } from './cells.js';
import { readSections, uuidAt } from './snapshot.js';

const FIXTURE = new URL('../../../fixtures/snapshot-2000/', import.meta.url);
const DIR = fileURLToPath(FIXTURE);
const VERSION = readlinkSync(new URL('current', FIXTURE));

/** A §8.2 body from records `{ index, status, length?, payload? }`; `header` overrides magic, format or count. */
function body(records, { magic = 'CELL', format = 1, count = records.length, extra = 0 } = {}) {
  const payloads = records.map((r) => r.payload ?? new Uint8Array(r.length ?? 0).fill(0xab));
  const size = 8 + payloads.reduce((s, p) => s + 12 + p.length, 0) + extra;
  const out = new Uint8Array(size);
  const dv = new DataView(out.buffer);
  for (let k = 0; k < 4; k++) out[k] = magic.charCodeAt(k);
  dv.setUint16(4, format, true);
  dv.setUint16(6, count, true);
  let p = 8;
  records.forEach((r, k) => {
    dv.setUint32(p, r.index, true);
    dv.setUint8(p + 4, r.status);
    dv.setUint32(p + 8, r.declared ?? payloads[k].length, true);
    out.set(payloads[k], p + 12);
    p += 12 + payloads[k].length;
  });
  return out.buffer;
}

const riff = (length) => {
  const b = new Uint8Array(length).fill(0x11);
  b.set([0x52, 0x49, 0x46, 0x46], 0); // "RIFF"
  return b;
};

function rule(fn) {
  try {
    fn();
  } catch (err) {
    expect(err).toBeInstanceOf(CellsFormatError);
    return err.rule;
  }
  throw new Error('expected a CellsFormatError');
}

describe('readCells (api.md §8.2)', () => {
  it('reads the §8.2 example body (4,844 bytes) back as written', () => {
    const buf = body([
      { index: 7, status: 0, payload: riff(4812) },
      { index: 42, status: 1 },
    ]);
    expect(buf.byteLength).toBe(4844);
    const bytes = new Uint8Array(buf);
    expect([...bytes.subarray(0, 8)]).toEqual([0x43, 0x45, 0x4c, 0x4c, 0x01, 0x00, 0x02, 0x00]);
    expect([...bytes.subarray(16, 24)]).toEqual([0xcc, 0x12, 0x00, 0x00, 0x52, 0x49, 0x46, 0x46]);
    expect([...bytes.subarray(4832, 4844)]).toEqual([0x2a, 0, 0, 0, 0x01, 0, 0, 0, 0, 0, 0, 0]);

    const [a, b] = readCells(buf, [7, 42]);
    expect(a).toMatchObject({ index: 7, status: CELL.OK });
    expect(a.bytes).toHaveLength(4812);
    expect(a.bytes.buffer).toBe(buf); // a view, not a copy
    expect(a.bytes.byteOffset).toBe(20);
    expect(String.fromCharCode(...a.bytes.subarray(0, 4))).toBe('RIFF');
    expect(b).toMatchObject({ index: 42, status: CELL.NONE });
    expect(b.bytes).toHaveLength(0);
  });

  it('rejects each case of the reader rules', () => {
    const ok = [
      { index: 3, status: 0, length: 10 },
      { index: 9, status: 2 },
    ];
    expect(rule(() => readCells(body(ok, { magic: 'CELX' }), [3, 9]))).toBe('bad magic');
    expect(rule(() => readCells(body(ok, { format: 2 }), [3, 9]))).toBe('unknown format');
    expect(rule(() => readCells(body(ok, { format: 0 }), [3, 9]))).toBe('unknown format');
    expect(rule(() => readCells(body(ok), [3, 9, 11]))).toBe('bad count');
    expect(rule(() => readCells(body(ok, { count: 1 }), [3, 9]))).toBe('bad count');
    expect(rule(() => readCells(body(ok), [9, 3]))).toBe('index out of order');
    expect(rule(() => readCells(body(ok), [3, 10]))).toBe('index out of order');
    // A length that runs past the body, and a body cut inside a record header.
    const long = body([{ index: 3, status: 0, payload: riff(10), declared: 11 }]);
    expect(rule(() => readCells(long, [3]))).toBe('record past the end');
    expect(rule(() => readCells(body(ok).slice(0, 8 + 12 + 10 + 5), [3, 9]))).toBe('record past the end');
    expect(rule(() => readCells(body(ok).slice(0, 8 + 12 + 5), [3, 9]))).toBe('record past the end');
    expect(rule(() => readCells(body(ok, { extra: 1 }), [3, 9]))).toBe('trailing bytes');
    expect(rule(() => readCells(new ArrayBuffer(7), []))).toBe('short body');
  });

  it('maps an unknown status to 3, and an ok record without payload to 3', () => {
    const out = readCells(
      body([
        { index: 0, status: 7 },
        { index: 1, status: 255 },
        { index: 2, status: 0 },
        { index: 3, status: 3 },
        { index: 4, status: 2 },
      ]),
      [0, 1, 2, 3, 4],
    );
    expect(out.map((r) => r.status)).toEqual([3, 3, 3, 3, 2]);
    for (const r of out) expect(r.bytes).toHaveLength(0);
  });

  it('reads an empty body of count 0 for an empty request', () => {
    expect(readCells(body([]), [])).toEqual([]);
  });
});

/** A fake /api/cells: `answer(indices, call)` returns a Response (or throws); every sent body lands in `sent`. */
function fakeApi(answer) {
  const sent = [];
  const fetch = vi.fn(async (url, init) => {
    expect(url).toBe('/api/cells');
    const request = JSON.parse(init.body);
    sent.push(request.indices);
    return answer(request.indices, sent.length);
  });
  return { fetch, sent };
}

const answerAll = (status) => (indices) =>
  new Response(body(indices.map((index) => ({ index, status, length: status === 0 ? 4 : 0 }))), { status: 200 });

function queue(fetch, options = {}) {
  const got = [];
  const failures = [];
  const q = createCellQueue({
    version: VERSION,
    fetch,
    onCells: (records) => got.push(...records),
    onFailure: (err) => failures.push(err),
    onUnauthenticated: () => {},
    ...options,
  });
  return { q, got, failures };
}

describe('the cell queue', () => {
  it('never sends more than 256 indices or one index twice, and asks each once', async () => {
    const { fetch, sent } = fakeApi(answerAll(CELL.OK));
    const { q, got } = queue(fetch);
    const wanted = Array.from({ length: 700 }, (_, k) => (k * 7) % 600); // 600 unique, 100 repeats
    q.want(wanted.slice(0, 350));
    q.want(wanted.slice(300));
    q.want(wanted.slice(0, 50)); // queued or on their way: merged
    await q.idle();
    expect(sent.length).toBe(3);
    for (const indices of sent) {
      expect(indices.length).toBeLessThanOrEqual(MAX_BATCH);
      expect(new Set(indices).size).toBe(indices.length);
    }
    expect(sent.flat().sort((a, b) => a - b)).toEqual(Array.from({ length: 600 }, (_, k) => k));
    expect(got).toHaveLength(600);
    expect(new Set(got.map((r) => r.status))).toEqual(new Set([CELL.OK]));
  });

  it('keeps at most maxInFlight requests open', async () => {
    let open = 0;
    let most = 0;
    const { fetch } = fakeApi(async (indices) => {
      open += 1;
      most = Math.max(most, open);
      await new Promise((r) => setTimeout(r, 1));
      open -= 1;
      return answerAll(CELL.PENDING)(indices);
    });
    const { q } = queue(fetch, { maxInFlight: 2 });
    q.want(Array.from({ length: 1500 }, (_, k) => k));
    await q.idle();
    expect(fetch).toHaveBeenCalledTimes(6);
    expect(most).toBe(2);
  });

  it('does not ask again for none and error in the same version; does ask again for ok', async () => {
    const { fetch, sent } = fakeApi((indices) =>
      new Response(body(indices.map((index) => ({ index, status: index % 3, length: index % 3 === 0 ? 5 : 0 })))),
    );
    const { q } = queue(fetch, { pendingRetryMs: 0 });
    q.want([0, 1, 2, 3, 4, 5]);
    await q.idle();
    expect(q.state(1)).toBe('none');
    expect(q.state(4)).toBe('none');
    q.want([0, 1, 2, 3, 4, 5]);
    await q.idle();
    // ok (0, 3) and pending (2, 5) again; none (1, 4) not.
    expect(sent[1]).toEqual([0, 2, 3, 5]);

    // status 7 counts as error: never asked again either.
    const odd = fakeApi((indices) => new Response(body(indices.map((index) => ({ index, status: 7 })))));
    const second = queue(odd.fetch);
    second.q.want([10, 11]);
    await second.q.idle();
    expect(second.q.state(10)).toBe('error');
    second.q.want([10, 11, 12]);
    await second.q.idle();
    expect(odd.sent).toEqual([[10, 11], [12]]);

    // Another version is another queue, with its own memory.
    const other = fakeApi(answerAll(CELL.NONE));
    const third = queue(other.fetch, { version: '20261209T000000Z-000000' });
    third.q.want([1, 4]);
    await third.q.idle();
    expect(other.sent).toEqual([[1, 4]]);
  });

  it('asks a pending index again only after pendingRetryMs', async () => {
    let t = 1000;
    const { fetch, sent } = fakeApi(answerAll(CELL.PENDING));
    const { q, got } = queue(fetch, { pendingRetryMs: 30_000, now: () => t });
    q.want([5, 6]);
    await q.idle();
    expect(got.map((r) => r.status)).toEqual([CELL.PENDING, CELL.PENDING]);
    expect(q.state(5)).toBe('pending');
    t += 29_999;
    q.want([5, 6]);
    await q.idle();
    expect(sent).toHaveLength(1);
    t += 1;
    q.want([6, 5]);
    await q.idle();
    expect(sent).toEqual([
      [5, 6],
      [6, 5],
    ]);
  });

  it('leaves every index pending after a rejected body, a network error or a non-200 answer', async () => {
    const answers = [
      () => new Response(body([{ index: 1, status: 0, length: 3 }, { index: 2, status: 1 }]).slice(0, 30)), // cut short
      () => new Response(body([{ index: 2, status: 1 }, { index: 1, status: 1 }])), // records out of order
      () => {
        throw new TypeError('Failed to fetch');
      },
      () => Response.json({ error: { code: 'internal', message: 'Er ging iets mis.' } }, { status: 500 }),
      () => Response.json({ error: { code: 'bad_index', message: 'x.' } }, { status: 400 }),
      () => new Response('<h1>502</h1>', { status: 502 }),
    ];
    for (const answer of answers) {
      let t = 0;
      const { fetch, sent } = fakeApi(answer);
      const { q, got, failures } = queue(fetch, { pendingRetryMs: 1000, now: () => t });
      q.want([1, 2]);
      await q.idle();
      expect(got).toEqual([
        { index: 1, status: CELL.PENDING, bytes: new Uint8Array(0) },
        { index: 2, status: CELL.PENDING, bytes: new Uint8Array(0) },
      ]);
      expect(failures).toHaveLength(1);
      expect(q.state(1)).toBe('pending');
      expect(q.closed).toBe(false);
      t = 1000;
      q.want([1, 2]);
      await q.idle();
      expect(sent).toHaveLength(2); // asked again later: never marked "do not retry"
    }
  });

  it('waits at least the Retry-After the API sent before asking again', async () => {
    let t = 0;
    const { fetch, sent } = fakeApi(() =>
      Response.json({ error: { code: 'busy', message: 'Even druk.' } }, { status: 503, headers: { 'Retry-After': '5' } }),
    );
    const { q } = queue(fetch, { pendingRetryMs: 1000, now: () => t });
    q.want([3]);
    await q.idle();
    t = 4999;
    q.want([3]);
    await q.idle();
    expect(sent).toHaveLength(1);
    t = 5000;
    q.want([3]);
    await q.idle();
    expect(sent).toHaveLength(2);
  });

  it('closes on 401 (after the login navigation) and on 404 snapshot_gone', async () => {
    for (const [status, code] of [
      [401, 'unauthenticated'],
      [404, 'snapshot_gone'],
    ]) {
      const { fetch, sent } = fakeApi(() => Response.json({ error: { code, message: 'Herlaad.' } }, { status }));
      const onUnauthenticated = vi.fn();
      const { q, got, failures } = queue(fetch, { onUnauthenticated, maxInFlight: 1 });
      q.want(Array.from({ length: 300 }, (_, k) => k));
      await q.idle();
      expect(sent).toHaveLength(1); // the second batch of 44 is never sent
      expect(got).toEqual([]);
      expect(failures.map((e) => e.code)).toEqual([code]);
      expect(onUnauthenticated).toHaveBeenCalledTimes(status === 401 ? 1 : 0);
      expect(q.closed).toBe(true);
      q.want([500]);
      await q.idle();
      expect(sent).toHaveLength(1);
    }
  });

  it('puts first: true at the front of the queue', async () => {
    const { fetch, sent } = fakeApi(answerAll(CELL.PENDING));
    const { q } = queue(fetch, { maxInFlight: 1 });
    q.want(Array.from({ length: 300 }, (_, k) => k));
    q.want([299, 1000], { first: true });
    await q.idle();
    expect(sent[0].slice(0, 2)).toEqual([299, 1000]);
    expect(sent[0]).toHaveLength(256);
    expect(new Set(sent.flat()).size).toBe(301);
  });

  it('refuses an index that is not a u32', () => {
    const { q } = queue(vi.fn());
    for (const bad of [-1, 1.5, '3', 2 ** 32, NaN]) expect(() => q.want([bad])).toThrow(TypeError);
  });

  it('leaves the queue as it was when want throws', () => {
    const { q } = queue(vi.fn(), { schedule: () => {} });
    q.want([4, 5]);
    expect(() => q.want([5, -1], { first: true })).toThrow(TypeError);
    expect(q.state(4)).toBe('queued');
    expect(q.state(5)).toBe('queued');
  });
});

describe('the queue on the fixture API', () => {
  it('gets the 32 cells, none for thumbVersion 0, pending for the rest, in at most 256 per request', async () => {
    const fetch = vi.fn(async (url, init) => {
      // Node hands a server lower-case header names.
      const headers = Object.fromEntries(Object.entries(init.headers).map(([k, v]) => [k.toLowerCase(), v]));
      const out = await handle({ method: init.method, url, headers, body: init.body }, { dir: DIR });
      return new Response(out.body, { status: out.status, headers: out.headers });
    });
    const records = new Map();
    const failures = [];
    const q = createCellQueue({
      version: VERSION,
      fetch,
      onCells: (rs) => rs.forEach((r) => records.set(r.index, r)),
      onFailure: (err) => failures.push(err),
    });
    const manifest = JSON.parse(readFileSync(new URL(`${VERSION}/manifest.json`, FIXTURE), 'utf8'));
    const n = manifest.counts.points;
    q.want(Array.from({ length: n }, (_, i) => i));
    await q.idle();
    expect(failures).toEqual([]);
    expect(fetch).toHaveBeenCalledTimes(Math.ceil(n / MAX_BATCH));
    expect(records.size).toBe(n);

    const file = (name) => {
      const b = readFileSync(new URL(`${VERSION}/${name}`, FIXTURE));
      return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
    };
    const { thumbVersion } = readSections(file('points.bin'), manifest.files['points.bin']);
    const { ids } = readSections(file('ids.bin'), manifest.files['ids.bin']);
    const cells = new Set(readdirSync(new URL('cell-cache/', FIXTURE)).map((f) => f.replace('.webp', '')));
    const counts = [0, 0, 0, 0];
    for (let i = 0; i < n; i++) {
      const r = records.get(i);
      counts[r.status] += 1;
      const expected = cells.has(uuidAt(ids, i)) ? CELL.OK : thumbVersion[i] === 0 ? CELL.NONE : CELL.PENDING;
      expect(r.status, `point ${i}`).toBe(expected);
      if (r.status === CELL.OK) expect(String.fromCharCode(...r.bytes.subarray(8, 12))).toBe('WEBP');
    }
    expect(counts[CELL.OK]).toBe(32);
    expect(counts[CELL.NONE]).toBeGreaterThan(0);
    expect(counts[CELL.ERROR]).toBe(0);
  });
});

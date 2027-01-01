import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { LANGUAGES, setLanguage } from './i18n.js';
import { ASK_MS, noticeOf, statusView, watchStatus } from './status.js';

const rawView = statusView;

afterEach(() => setLanguage('en'));

const source = (path) => readFileSync(new URL(`../../../${path}`, import.meta.url), 'utf8');
const GOOD = {
  immich: { version: '4.0.1', tested: true },
  map: { builtAt: '2026-12-27T04:00:00Z', waiting: 1234 },
  build: { running: null, ended: '2026-12-27T05:15:00Z', result: 'unchanged', why: null, lost: [], failures: 0 },
  off: [],
  notice: null,
};
const values = (view) => Object.fromEntries(view.rows.map((r) => [r.key, r.value]));

describe('statusView', () => {
  it('says the version, the last map, the last look and how many photos wait', () => {
    const view = statusView(GOOD);
    expect(view.rows.map((r) => r.key)).toEqual(['immich', 'map', 'build', 'waiting']);
    expect(values(view)).toMatchObject({ immich: '4.0.1', waiting: '1,234' });
    expect(values(view).build).toMatch(/27.*, nothing new$/);
    expect(view).toMatchObject({ notes: [], off: [], help: null, setup: null });
    setLanguage('nl');
    expect(values(statusView(GOOD))).toMatchObject({ waiting: '1.234' });
    expect(values(statusView(GOOD)).build).toMatch(/27 dec.*, niets nieuws$/);
  });

  it('has one calm sentence for a version nobody tested', () => {
    const view = statusView({ ...GOOD, immich: { version: '5.0.0', tested: false } });
    expect(view.notes).toEqual(['Starlightbox was not tested with this version of Immich. It goes on as usual.']);
    expect(values(view).immich).toBe('5.0.0');
  });

  it('says why a build did not work, and gives the command only where it helps', () => {
    const failed = (why, more) => statusView({ ...GOOD, build: { ...GOOD.build, result: 'failed', why }, ...more });
    expect(failed('setup', { setupCommand: true }).setup.command).toBe('docker compose run --rm --no-deps starlightbox-setup');
    // An installation without that command gets words, and never a command that is not there.
    for (const more of [{}, { setupCommand: false }, { setupCommand: 'yes' }]) {
      const view = failed('setup', more);
      expect([view.setup.command, view.setup.text]).toEqual([null, expect.stringContaining('the way you gave it')]);
      expect(JSON.stringify([view, noticeOf({ ...GOOD, ...more, notice: 'setup' })])).not.toContain('docker');
    }
    expect(failed('version', { setupCommand: true }).setup).toBeNull();
    // Paused since then: what was wrong still is.
    expect(statusView({ ...GOOD, build: { ...GOOD.build, result: 'paused', why: 'setup' } }).notes).toEqual(failed('setup').notes);
    expect(failed('sources').notes[0]).toContain('Sources is damaged');
    expect(failed('something new').notes).toEqual(failed('failed').notes);
    expect(failed(null).notes).toHaveLength(1);
  });

  it('names each part that is off, what that means, and what to do', () => {
    const statusView = (answer) => rawView({ ...answer, setupCommand: true });
    const off = [{ part: 'faces', why: 'missing', holds: true }, { part: 'places', why: 'right', holds: false }, { part: 'new', why: 'right' }];
    const view = statusView({ ...GOOD, off });
    expect(view.off.map((o) => [o.part, o.holds])).toEqual([['faces', true], ['places', false]]);
    expect(view.setup.command).toContain('starlightbox-setup');
    // Albums that no rule needs hold nothing back; Sources says how to give that right.
    const never = { part: 'albums', why: 'right', holds: false };
    expect(statusView({ ...GOOD, off: [never] })).toMatchObject({ off: [{ part: 'albums' }], help: null, setup: null });
    expect(statusView({ ...GOOD, off: [{ ...never, holds: true }] }).setup.command).not.toBeNull();
    const missing = statusView({ ...GOOD, off: off.slice(0, 1) });
    expect([missing.setup, missing.help]).toEqual([null, expect.stringContaining('another place')]);
  });

  it('survives an answer with nothing in it', () => {
    for (const answer of [null, {}, [], { immich: 3, map: 'x', build: [], off: {} }]) {
      expect(statusView(answer).rows[0].value).toBe('unknown');
    }
  });

  it('has a text for every code the API can send', () => {
    const core = source('core/src/constellation_core/immich.py');
    const store = source('api/src/constellation_api/store.py');
    const words = (text, name) => [...text.match(new RegExp(`^${name} = .*?\\(+([^)]*)\\)`, 'ms'))[1].matchAll(/"(\w+)"/g)].map((m) => m[1]);
    const parts = words(core, 'OPTIONAL_PARTS');
    const results = words(store, '_RESULTS');
    expect([parts.length, results.length]).toEqual([6, 6]);
    for (const { texts } of Object.values(LANGUAGES)) {
      const having = (prefix) => Object.keys(texts).filter((k) => k.startsWith(prefix)).map((k) => k.slice(prefix.length)).sort();
      expect(having('status.off.')).toEqual([...parts].sort());
      expect(having('status.result.')).toEqual([...results].sort());
    }
    for (const kind of store.matchAll(/notice = "(\w+)"/g)) expect(noticeOf({ notice: kind[1] })).not.toBeNull();
  });
});

describe('noticeOf', () => {
  it('is there for its own reasons only', () => {
    expect(noticeOf(GOOD)).toBeNull();
    expect(noticeOf(null)).toBeNull();
    expect(noticeOf({ notice: 'reload' })).toBeNull(); // a text of another notice
    expect(noticeOf({ notice: 'setup', setupCommand: true }).command).toContain('starlightbox-setup');
    expect(noticeOf({ notice: 'setup' })).toMatchObject({ text: expect.stringContaining('the way you gave it'), command: null });
    expect(noticeOf({ notice: 'failing' })).toMatchObject({ text: expect.stringContaining('several times'), command: null });
    // One failure more is no new text, or a screen reader would say it again every quarter of an hour.
    expect(noticeOf({ notice: 'failing', build: { failures: 4 } })).toEqual(noticeOf({ notice: 'failing', build: { failures: 5 } }));
    expect(noticeOf({ notice: 'held' }).command).toBeNull();
    expect(noticeOf({ notice: 'sources' })).toMatchObject({ text: expect.stringContaining('damaged'), command: null });
  });
});

describe('watchStatus', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('asks at once and again, not while the page is hidden, and stays quiet about a failure', async () => {
    const ask = vi.fn().mockResolvedValueOnce(1).mockRejectedValueOnce(new Error('404')).mockResolvedValue(3);
    const seen = vi.fn();
    let hidden = false;
    const stop = watchStatus(seen, { ask, hidden: () => hidden });
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(2 * ASK_MS);
    expect(seen.mock.calls).toEqual([[1], [3]]);
    hidden = true;
    await vi.advanceTimersByTimeAsync(ASK_MS);
    expect(ask).toHaveBeenCalledTimes(3);
    hidden = false;
    stop();
    await vi.advanceTimersByTimeAsync(ASK_MS);
    expect(ask).toHaveBeenCalledTimes(3);
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { ASK_MS, firstMinutes, watchProgress } from './firstMinutes.js';
import { LANGUAGES, setLanguage } from './i18n.js';

afterEach(() => setLanguage('en'));

describe('firstMinutes', () => {
  it('says how many photos, and which tables cannot be read', () => {
    expect(firstMinutes({ stage: 'mapping', photos: 1234, waiting: 5 }).more).toBe('1,234 photos');
    expect(firstMinutes({ stage: 'embeddings', waiting: 1 }).more).toBe('1 photo to go');
    const setup = firstMinutes({ stage: 'setup', tables: ['asset', 'person'] });
    expect(setup.more).toContain('asset, person');
    expect([setup.command, setup.needsYou]).toEqual(['docker compose run --rm --no-deps starlightbox-setup', true]);
    expect(firstMinutes({ stage: 'setup', tables: [] }).more).toBeNull();
    expect(firstMinutes({ stage: 'version', version: '5.0.0' }).more).toBe('Immich 5.0.0');
    expect(firstMinutes({ stage: 'version' }).more).toBeNull();
    setLanguage('nl');
    expect(firstMinutes({ stage: 'mapping', photos: 1234 }).more).toBe("1.234 foto's");
  });

  it('has a text in every language for each stage the builder can write', () => {
    const python = readFileSync(new URL('../../../builder/src/constellation_builder/progress.py', import.meta.url), 'utf8');
    const stages = [...python.match(/^STAGES = \(([\s\S]*?)^\)/m)[1].matchAll(/^ {4}"(\w+)"/gm)].map((m) => m[1]);
    expect(stages.length).toBeGreaterThan(10);
    // And those the API itself says (api.md §16): why it knows no account, and rules that nobody can read.
    const api = (file) => readFileSync(new URL(`../../../api/src/constellation_api/${file}.py`, import.meta.url), 'utf8');
    const troubles = [...api('store').match(/^Trouble = Literal\[([^\]]*)\]/m)[1].matchAll(/"(\w+)"/g)].map((m) => m[1]);
    expect(troubles).toContain('address');
    expect(api('app')).toContain('body["stage"] = "sources"');
    stages.push('sources', ...troubles.filter((s) => !stages.includes(s)));
    for (const { texts } of Object.values(LANGUAGES)) {
      expect(Object.keys(texts).filter((k) => k.startsWith('first.stage.')).sort()).toEqual(stages.map((s) => `first.stage.${s}`).sort());
    }
  });

  it('falls back to one general sentence', () => {
    for (const answer of [null, {}, { stage: null }, { stage: 'something_new' }, { stage: 7 }]) {
      expect(firstMinutes(answer)).toMatchObject({ text: 'The star map is being built for the first time. Try again in a few minutes.', more: null, needsYou: false });
    }
  });
});

describe('firstMinutes without a note', () => {
  it('says what /api/current said, and that it is up to the person when nobody knows whose photos to show', () => {
    const { text, needsYou } = firstMinutes({ stage: null }, 'account_unknown');
    expect(text).toContain('does not know which account to show');
    expect(needsYou).toBe(true);
    expect(firstMinutes({ stage: 'account' }, 'account_unknown').text).toContain('STARLIGHTBOX_OWNER_ID');
  });
});

describe('watchProgress', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  const start = (ask, hidden = () => false) => {
    const seen = { onAnswer: vi.fn(), onReady: vi.fn(), onError: vi.fn() };
    return { ...seen, stop: watchProgress({ ...seen, ask, hidden }) };
  };

  it('asks until the map is there, also after a failure, and then stops', async () => {
    const ask = vi
      .fn()
      .mockResolvedValueOnce({ ready: false, stage: 'reading' })
      .mockRejectedValueOnce(new Error('restarting'))
      .mockResolvedValue({ ready: true });
    const w = start(ask);
    await vi.advanceTimersByTimeAsync(0);
    expect(w.onAnswer).toHaveBeenCalledWith({ ready: false, stage: 'reading' });
    await vi.advanceTimersByTimeAsync(ASK_MS);
    expect(w.onError).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(ASK_MS * 5);
    expect([ask.mock.calls.length, w.onReady.mock.calls.length]).toEqual([3, 1]);
  });

  it('asks nothing while the page is hidden or gone', async () => {
    let hidden = true;
    const ask = vi.fn().mockResolvedValue({ ready: false });
    const w = start(ask, () => hidden);
    await vi.advanceTimersByTimeAsync(ASK_MS * 3);
    expect(ask).not.toHaveBeenCalled();
    hidden = false;
    await vi.advanceTimersByTimeAsync(ASK_MS);
    expect(ask).toHaveBeenCalledTimes(1);
    w.stop();
    await vi.advanceTimersByTimeAsync(ASK_MS * 3);
    expect(ask).toHaveBeenCalledTimes(1);
  });
});

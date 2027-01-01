import { describe, expect, it, vi } from 'vitest';
import { ApiError, request } from './api.js';
import { setLanguage } from './i18n.js';
import { failureOf, hasNoPicture, playerKeeps, startVideo, videoUrl } from './video.js';

// The Dutch texts, word for word; i18n.test.js covers English.
setLanguage('nl');

const ID = '00000000-0000-4000-8000-000000000001';

describe('videoUrl', () => {
  it('is the api.md §14 route, for a canonical id only', () => {
    expect(videoUrl(ID)).toBe(`/api/video/${ID}`);
    for (const bad of ['', '../current', `${ID}/x`, `${ID}?x`, 'A'.repeat(36), undefined]) {
      expect(() => videoUrl(bad)).toThrow(TypeError);
    }
  });
});

describe('startVideo', () => {
  const element = (play) => {
    const calls = [];
    const el = {
      calls,
      play: () => (calls.push('play'), play()),
      pause: () => calls.push('pause'),
      load: () => calls.push(`load ${el.src ?? 'nothing'}`),
      removeAttribute: (name) => delete el[name],
    };
    return el;
  };

  it('plays at once and stops the download, not only the picture', () => {
    const el = element(() => Promise.resolve());
    const stop = startVideo(el, '/api/video/x');
    expect(el.src).toBe('/api/video/x');
    expect(el.calls).toEqual(['play']);
    stop();
    // Without a source and then load(): that is what makes a browser drop the request.
    expect(el.calls).toEqual(['play', 'pause', 'load nothing']);
  });

  it('takes a refused play() for what it is: the controls are there', async () => {
    const unhandled = vi.fn();
    process.on('unhandledRejection', unhandled);
    startVideo(element(() => Promise.reject(new Error('NotAllowedError'))), '/x');
    startVideo(element(() => undefined), '/x'); // an old browser: play() without a promise
    await new Promise((done) => setTimeout(done, 10));
    process.off('unhandledRejection', unhandled);
    expect(unhandled).not.toHaveBeenCalled();
  });
});

describe('playerKeeps', () => {
  it('keeps the page shortcuts and the arrows; Escape only in full screen', () => {
    for (const key of ['1', '2', '3', '4', 'r', 'R', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', ' ']) {
      expect(playerKeeps(key, false)).toBe(true);
    }
    expect(playerKeeps('Escape', false)).toBe(false);
    expect(playerKeeps('Escape', true)).toBe(true);
  });
});

describe('hasNoPicture', () => {
  it('sees a file of which only the sound plays', () => {
    expect(hasNoPicture({ videoWidth: 0, videoHeight: 0 })).toBe(true);
    expect(hasNoPicture({ videoWidth: 360, videoHeight: 640 })).toBe(false);
  });
});

describe('failureOf', () => {
  const answer = (status, body) => async () => new Response(body === undefined ? 'x' : JSON.stringify(body), { status });
  const asking = (fetch, more = {}) => (url, options) => request(url, { ...options, ...more, fetch });

  it('asks for one byte; when that comes, the browser is the one that cannot', async () => {
    const fetch = vi.fn(answer(206));
    expect((await failureOf(ID, { ask: asking(fetch) })).message).toBe(
      'Je browser kan deze video niet afspelen. Probeer een andere browser, of open hem in Immich en download hem daar.',
    );
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toBe(`/api/video/${ID}`);
    expect(fetch.mock.calls[0][1]).toMatchObject({ method: 'GET', headers: { Range: 'bytes=0-0' } });
  });

  it("says the API's reason, and speaks of a video", async () => {
    const error = (code, message) => ({ error: { code, message } });
    const away = answer(502, error('immich_unavailable', 'x'));
    const why = await failureOf(ID, { ask: asking(away) });
    expect(why.message).toBe('Immich is niet bereikbaar. Probeer het over een minuut opnieuw.');
    const gone = answer(404, error('asset_gone', 'Deze foto bestaat niet meer in Immich.'));
    const missing = await failureOf(ID, { ask: asking(gone) });
    expect(missing.message).toBe('Deze video bestaat niet meer in Immich.');
    // Still on screen when the language changes: read again, it is in the new one.
    setLanguage('en');
    expect([why.message, missing.message]).toEqual(['Immich cannot be reached. Try again in a minute.', 'This video no longer exists in Immich.']);
    setLanguage('nl');
    const offline = async () => {
      throw new TypeError('failed');
    };
    expect((await failureOf(ID, { ask: asking(offline) })).message).toMatch(/^Starlightbox is niet bereikbaar\./);
  });

  it('goes to the login page after a 401', async () => {
    const onUnauthenticated = vi.fn();
    const expired = answer(401, { error: { code: 'unauthenticated', message: 'Log opnieuw in.' } });
    await failureOf(ID, { ask: asking(expired, { onUnauthenticated }) });
    expect(onUnauthenticated).toHaveBeenCalledTimes(1);
  });

  it('says nothing once the panel has moved on', async () => {
    const controller = new AbortController();
    const late = async () => {
      controller.abort();
      throw new ApiError('immich_unavailable');
    };
    expect(await failureOf(ID, { signal: controller.signal, ask: late })).toBeNull();
    expect(await failureOf(ID, { signal: controller.signal, ask: answer(206) })).toBeNull();
  });
});

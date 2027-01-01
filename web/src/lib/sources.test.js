// The source manager's pure parts and calls. Every folder, album and person here is made up.
import { describe, expect, it, vi } from 'vitest';
import { ApiError } from './api.js';
import { setLanguage } from './i18n.js';
import { countsPerValue } from './legendFilter.js';
import {
  cleanRules,
  coveringFolder,
  emptyRules,
  folderTree,
  openAtStart,
  hiddenMask,
  hiddenText,
  loadHidden,
  loadSources,
  ruleCount,
  sameRules,
  saveSources,
  shownWithout,
  stateText,
  toggled,
  unseenRules,
  validPeriod,
  withFolder,
  withoutHidden,
} from './sources.js';
import { LEFT_OUT } from '../worker/handler.js';

// The Dutch texts, word for word; i18n.test.js covers English.
setLanguage('nl');

/** The bitset of api.md §13.3 for these indices of n points, base64. */
function bitsOf(indices, n) {
  const bytes = new Uint8Array(Math.ceil(n / 8));
  for (const i of indices) bytes[i >> 3] |= 1 << (i & 7);
  return btoa(String.fromCharCode(...bytes));
}

const jsonResponse = (status, value) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });

/** The page's mask as pages/Cloud.jsx makes it from a fold and the legend's mask. */
function pageMask(fold, legendMask) {
  const vi = fold.valueIndex;
  return Uint8Array.from(vi, (v, i) => (v !== LEFT_OUT && (!legendMask || legendMask[i]) ? 1 : 0));
}

describe('hiddenMask', () => {
  it('reads bit i of byte i >> 3, low bit first', () => {
    const m = hiddenMask({ n: 20, count: 4, bits: bitsOf([0, 7, 8, 19], 20) }, 20);
    expect([...m].flatMap((v, i) => (v ? [i] : []))).toEqual([0, 7, 8, 19]);
  });

  it('hides nothing for no stars, another snapshot or a broken answer', () => {
    expect(hiddenMask({ n: 20, count: 0, bits: bitsOf([], 20) }, 20)).toBeNull();
    expect(hiddenMask({ n: 21, count: 1, bits: bitsOf([1], 21) }, 20)).toBeNull();
    expect(hiddenMask({ n: 20, count: 1, bits: bitsOf([1], 40) }, 20)).toBeNull();
    expect(hiddenMask({ n: 20, count: 1, bits: '%%%' }, 20)).toBeNull();
    expect(hiddenMask(null, 20)).toBeNull();
  });
});

describe('unseenRules', () => {
  it('finds the rules that no list shows, so they can still be taken out', () => {
    const rules = { ...emptyRules(), albums: ['a', 'b'], people: ['p:1', 'p:2'] };
    expect(unseenRules(rules, { albums: [{ id: 'a' }], people: [{ key: 'p:2' }] })).toEqual({ albums: ['b'], people: ['p:1'] });
    expect(unseenRules(rules, { albums: null, people: [] })).toEqual({ albums: ['a', 'b'], people: ['p:1', 'p:2'] });
    expect(unseenRules(emptyRules(), { albums: null })).toEqual({ albums: [], people: [] });
    expect(unseenRules(undefined, undefined)).toEqual({ albums: [], people: [] });
  });
});

describe('hiding at once', () => {
  // Six stars over two values; star 5 is outside the layout already (the archive filter).
  const fold = {
    dim: 'mediaType',
    values: ['photo', 'video'],
    counts: [3, 2],
    folded: false,
    valueIndex: Uint16Array.from([0, 0, 1, 0, 1, LEFT_OUT]),
  };

  it('takes the hidden stars out of the mask, at once, without a new layout', () => {
    const hidden = hiddenMask({ n: 6, count: 2, bits: bitsOf([1, 4], 6) }, 6);
    const shown = withoutHidden(fold, hidden);
    expect([...pageMask(shown, null)]).toEqual([1, 0, 1, 1, 0, 0]);
    // The legend's own mask still applies on top.
    expect([...pageMask(shown, Uint8Array.from([1, 1, 0, 1, 1, 1]))]).toEqual([1, 0, 0, 1, 0, 0]);
    // The legend's counts follow; the layout's own fold is not touched.
    expect(shown.counts).toEqual([2, 1]);
    expect(countsPerValue(shown)).toEqual([2, 1]);
    expect([...fold.valueIndex]).toEqual([0, 0, 1, 0, 1, LEFT_OUT]);
    expect(shown.values).toBe(fold.values);
  });

  it('gives the fold back unchanged when nothing is hidden or all hidden stars are already left out', () => {
    expect(withoutHidden(fold, null)).toBe(fold);
    expect(withoutHidden(fold, new Uint8Array(3))).toBe(fold);
    const alreadyLeftOut = Uint8Array.from([0, 0, 0, 0, 0, 1]);
    expect(withoutHidden(fold, alreadyLeftOut)).toBe(fold);
  });

  it('leaves hidden stars out of what the crowd values count', () => {
    const hidden = Uint8Array.from([0, 1, 0, 0]);
    expect(shownWithout(null, null)).toBeNull();
    expect([...shownWithout(null, hidden)]).toEqual([1, 0, 1, 1]);
    expect([...shownWithout(Uint8Array.from([1, 1, 0, 1]), hidden)]).toEqual([1, 0, 0, 1]);
  });
});

describe('the rules in the form', () => {
  it('cleans an answer into every kind, sorted', () => {
    expect(cleanRules(null)).toEqual(emptyRules());
    const r = cleanRules({
      folders: ['/b/', '/a', '/a', 7],
      people: ['p:2', 'p:1'],
      periods: [{ from: '2011-01-01', to: '2011-02-01' }, { from: '2010-01-01', to: '2010-02-01' }, { from: 'x', to: 'y' }],
      types: ['video', 'audio'],
    });
    expect(r).toEqual({
      folders: ['/a', '/b'],
      albums: [],
      people: ['p:1', 'p:2'],
      periods: [
        { from: '2010-01-01', to: '2010-02-01' },
        { from: '2011-01-01', to: '2011-02-01' },
      ],
      types: ['video'],
    });
    expect(ruleCount(r)).toBe(7);
    expect(sameRules(r, { ...r, folders: ['/b', '/a'] })).toBe(true);
    expect(sameRules(r, emptyRules())).toBe(false);
  });

  it('adds and takes out values', () => {
    expect(toggled(['b'], 'a', true)).toEqual(['a', 'b']);
    expect(toggled(['a', 'b'], 'a', false)).toEqual(['b']);
  });

  it('lets a parent folder cover its subfolders', () => {
    expect(withFolder(['/lib/x/y', '/other'], '/lib/x', true)).toEqual(['/lib/x', '/other']);
    expect(withFolder(['/lib/x', '/other'], '/lib/x', false)).toEqual(['/other']);
    expect(coveringFolder('/lib/x/y/z', ['/lib/x'])).toBe('/lib/x');
    expect(coveringFolder('/lib/xy', ['/lib/x'])).toBeNull();
  });

  it('checks a period', () => {
    expect(validPeriod({ from: '2010-01-01', to: '2010-01-01' })).toBe(true);
    expect(validPeriod({ from: '2010-01-02', to: '2010-01-01' })).toBe(false);
    expect(validPeriod({ from: '', to: '2010-01-01' })).toBe(false);
  });

  it('builds the folder tree, also when a parent was cut', () => {
    const tree = folderTree([
      { path: '/lib', count: 10 },
      { path: '/lib/Synthetic trip', count: 7 },
      { path: '/lib/Synthetic trip/day 1', count: 4 },
      { path: '/ext/phone/camera', count: 2 },
      { path: 'relative', count: 1 },
    ]);
    expect(tree.map((n) => n.path)).toEqual(['/lib', '/ext/phone/camera']);
    expect(tree[0].children[0]).toMatchObject({ name: 'Synthetic trip', count: 7 });
    expect(tree[0].children[0].children[0].name).toBe('day 1');
    expect(tree[1].name).toBe('camera');
  });

  it('opens the top level and the parents of every left-out folder', () => {
    const tree = folderTree([
      { path: '/lib', count: 10 },
      { path: '/lib/2021', count: 7 },
      { path: '/lib/2021/Holidays', count: 4 },
      { path: '/lib/2021/Holidays/Day 1', count: 2 },
      { path: '/upload', count: 3 },
    ]);
    expect([...openAtStart(tree, ['/lib/2021/Holidays/Day 1'])].sort()).toEqual(['/lib', '/lib/2021', '/lib/2021/Holidays', '/upload']);
    expect([...openAtStart(tree, [])].sort()).toEqual(['/lib', '/upload']);
  });

  it('says what applies, also for a corrupt file', () => {
    expect(stateText('corrupt', 0)).toMatch(/beschadigd.*zonder nieuwe foto's.*Kies opnieuw/);
    expect(stateText('restored', 3)).toMatch(/eerdere kopie/);
    expect(stateText('missing', 0)).toBe('Er wordt nog niets weggelaten.');
    expect(stateText('ok', 3)).toBe('Er gelden 3 regels.');
    expect(hiddenText({ state: 'ok', count: 1200 })).toBe(
      '1.200 sterren van deze versie verborgen. Clusters en Kalender worden meteen heringedeeld; de herberekening volgt bij de volgende bouw.',
    );
    expect(hiddenText({ state: 'corrupt', count: 0 })).toBe('');
  });
});

describe('the calls', () => {
  it('loads the rules and the choices', async () => {
    const fetch = vi.fn(async () =>
      jsonResponse(200, { state: 'ok', revision: 2, exclude: { types: ['video'] }, choices: { folders: [] } }),
    );
    const body = await loadSources({ fetch });
    expect(fetch.mock.calls[0][0]).toBe('/api/sources');
    expect(body.exclude).toEqual({ ...emptyRules(), types: ['video'] });
    const broken = vi.fn(async () => jsonResponse(200, { state: 'ok' }));
    await expect(loadSources({ fetch: broken })).rejects.toMatchObject({ code: 'bad_response' });
  });

  it('saves with PUT, the read revision and a JSON body', async () => {
    const fetch = vi.fn(async () => jsonResponse(200, { state: 'ok', revision: 3, exclude: { folders: ['/lib'] } }));
    const saved = await saveSources(2, { ...emptyRules(), folders: ['/lib/'] }, { fetch });
    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe('/api/sources');
    expect(init.method).toBe('PUT');
    expect(init.headers['Content-Type']).toBe('application/json');
    expect(JSON.parse(init.body)).toEqual({ revision: 2, exclude: { ...emptyRules(), folders: ['/lib'] } });
    expect(saved.revision).toBe(3);
  });

  it('hands a refused save over as an ApiError with its code', async () => {
    const message = 'De bronnen zijn intussen ergens anders gewijzigd. Open ze opnieuw en kies nog eens.';
    const fetch = vi.fn(async () => jsonResponse(409, { error: { code: 'sources_changed', message } }));
    const err = await saveSources(0, emptyRules(), { fetch }).catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe('sources_changed');
    expect(err.message).toBe(message);
  });

  it('asks for the hidden stars of one version', async () => {
    const fetch = vi.fn(async () => jsonResponse(200, { n: 8, count: 1, bits: bitsOf([3], 8) }));
    const body = await loadHidden('20261208T120000Z-3a523c', { fetch });
    expect(fetch.mock.calls[0][0]).toBe('/api/hidden?version=20261208T120000Z-3a523c');
    expect([...hiddenMask(body, 8)]).toEqual([0, 0, 0, 1, 0, 0, 0, 0]);
  });
});

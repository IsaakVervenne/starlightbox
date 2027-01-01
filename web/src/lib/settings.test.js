// Tests of the settings store: built-in defaults, a clean fallback for missing or broken saved settings, the
// URL winning over saved start values, "Defaults", and the folded side blocks surviving a reload. Pure: the storage
// is a Map behind the two Storage methods the store uses.
import { describe, expect, it } from 'vitest';
import { DEFAULT_NAMES } from '../components/labelLayer.js';
import { DEFAULT_START, EMPTY_META, cleanStart, cloudReducer, initialState, paramsOf, startOf } from './cloudState.js';
import {
  BLOCKS,
  DEFAULT_BLOCKS,
  DEFAULT_SEARCH_SETTINGS,
  SETTINGS_KEY,
  SETTINGS_VERSION,
  cleanSettings,
  defaultSettings,
  hitSceneLook,
  isDefault,
  readSettings,
  resetSettings,
  withBlock,
  withSection,
  writeSettings,
} from './settings.js';
import { DIM_LEVELS, MARK_LEVELS } from './search.js';

/** A localStorage stand-in; `fail` makes a method throw like a refusing browser. */
function memoryStorage(initial = {}, fail = {}) {
  const map = new Map(Object.entries(initial));
  return {
    map,
    getItem(k) {
      if (fail.get) throw new Error('SecurityError');
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      if (fail.set) throw new Error('QuotaExceededError');
      map.set(k, String(v));
    },
  };
}

const withPeople = (share = 0.1) => ({ hasPeople: true, noPersonShare: { timeline: share, all: share } });
const run = (state, ...actions) => actions.reduce(cloudReducer, state);
const VIEW_KEYS = ['form', 'dims', 'primary', 'secondary', 'orderBy', 'sizeBy', 'showArchived', 'bloom', 'names', 'lines', 'turn', 'zoom', 'brightness', 'starSize', 'photoShow', 'photoSize'];
const viewOf = (s) => Object.fromEntries(VIEW_KEYS.map((k) => [k, s[k]]));

/** A start that differs from the built-in one in every plain value, plus per-form choices. */
const CUSTOM = Object.freeze({
  form: 'map',
  dims: { meaning: 2, calendar: 3 },
  axes: { meaning: { primary: 'year' }, clusters: { primary: 'city', secondary: 'camera' } },
  orderBy: 'random',
  sizeBy: 'people',
  showArchived: true,
  bloom: true,
  names: 1,
  lines: true,
  turn: false,
  zoom: 4,
  brightness: 150,
  starSize: 70,
  photoShow: 5,
  photoSize: 160,
});

describe('built-in defaults', () => {
  it('are the start values the page has always opened with, and every block open', () => {
    const d = defaultSettings();
    expect(d.blocks).toEqual({ panel: false, legend: false, people: false });
    expect(d.start).toEqual({ ...DEFAULT_START, dims: {}, axes: {} });
    expect(d.start).toMatchObject({ form: 'meaning', bloom: false, turn: true, names: DEFAULT_NAMES, showArchived: false });
    expect(BLOCKS).toEqual(Object.keys(DEFAULT_BLOCKS));
  });

  it('open the same state as no settings at all', () => {
    expect(viewOf(initialState(withPeople(), null, defaultSettings().start))).toEqual(viewOf(initialState(withPeople())));
  });
});

describe('reading saved settings', () => {
  it('falls back to the defaults when nothing is saved or storage is missing', () => {
    expect(readSettings(memoryStorage())).toEqual(defaultSettings());
    expect(readSettings(null)).toEqual(defaultSettings());
    expect(readSettings(undefined)).toEqual(defaultSettings());
  });

  it('falls back to the defaults on broken JSON, a JSON value of the wrong shape, or a refusing browser', () => {
    for (const text of ['{', 'undefined', 'null', '42', '"map"', '[]', '[1,2]', '{"start": "map"}', '{"blocks": [true]}']) {
      expect(readSettings(memoryStorage({ [SETTINGS_KEY]: text })), text).toEqual(defaultSettings());
    }
    expect(readSettings(memoryStorage({ [SETTINGS_KEY]: JSON.stringify(CUSTOM) }, { get: true }))).toEqual(defaultSettings());
  });

  it('keeps every valid value and drops each broken one on its own', () => {
    const raw = {
      v: 99,
      start: {
        ...CUSTOM,
        form: 'galaxy',
        brightness: 999,
        names: '3',
        bloom: 'yes',
        zoom: 2.5,
        dims: { meaning: 2, map: 3, clusters: '2', nonsense: 3 },
        axes: { meaning: { primary: 'person' }, clusters: { primary: 'city', secondary: 'bogus' }, map: { secondary: 'year' }, x: { primary: 'year' } },
      },
      blocks: { panel: true, legend: 'yes', people: 1, extra: true },
      unknown: { anything: 1 },
    };
    const s = readSettings(memoryStorage({ [SETTINGS_KEY]: JSON.stringify(raw) }));
    expect(s.start).toMatchObject({
      form: 'meaning',
      brightness: DEFAULT_START.brightness,
      names: DEFAULT_START.names,
      bloom: false,
      zoom: DEFAULT_START.zoom,
      orderBy: 'random',
      sizeBy: 'people',
      showArchived: true,
      lines: true,
      turn: false,
      starSize: 70,
      photoShow: 5,
      photoSize: 160,
    });
    // Map is flat; a string is no dims; `person` is multi-valued and never an axis; Map has no second axis.
    expect(s.start.dims).toEqual({ meaning: 2 });
    expect(s.start.axes).toEqual({ clusters: { primary: 'city' } });
    expect(s.blocks).toEqual({ panel: true, legend: false, people: false });
    expect(Object.keys(s)).toEqual(['general', 'start', 'blocks', 'search', 'diagnostics']);
    expect(s.search).toEqual(DEFAULT_SEARCH_SETTINGS);
    expect(s.diagnostics).toEqual({ lagLog: false });
  });
});

describe('saving', () => {
  it('reads back what it wrote, with its version', () => {
    const storage = memoryStorage();
    const s = withBlock(withSection(defaultSettings(), 'start', CUSTOM), 'people', true);
    expect(writeSettings(storage, s)).toBe(true);
    expect(JSON.parse(storage.map.get(SETTINGS_KEY)).v).toBe(SETTINGS_VERSION);
    expect(readSettings(storage)).toEqual(s);
  });

  it('says false instead of throwing when the browser refuses', () => {
    expect(writeSettings(memoryStorage({}, { set: true }), defaultSettings())).toBe(false);
    expect(writeSettings(null, defaultSettings())).toBe(false);
  });
});

describe('changing a setting', () => {
  it('merges a valid patch and keeps the rest', () => {
    const s = withSection(defaultSettings(), 'start', { form: 'calendar', brightness: 180 });
    expect(s.start).toMatchObject({ form: 'calendar', brightness: 180, bloom: false });
    expect(s.blocks).toEqual(DEFAULT_BLOCKS);
  });

  it('ignores an invalid value instead of saving it or resetting the old one', () => {
    const s = withSection(defaultSettings(), 'start', { brightness: 180 });
    expect(withSection(s, 'start', { brightness: 181 }).start.brightness).toBe(180);
    expect(withSection(s, 'start', { form: 'galaxy' }).start.form).toBe('meaning');
    expect(withSection(s, 'start', { dims: { map: 3 } }).start.dims).toEqual({});
    expect(withSection(s, 'nope', { a: 1 })).toBe(s);
    expect(withSection(s, 'start', null)).toBe(s);
  });

  it('takes per-form axes in any key order', () => {
    const a = withSection(defaultSettings(), 'start', { axes: { clusters: { secondary: 'year', primary: 'city' } } });
    const b = withSection(a, 'start', { axes: { ...a.start.axes, meaning: { primary: 'camera' } } });
    expect(b.start.axes).toEqual({ meaning: { primary: 'camera' }, clusters: { primary: 'city', secondary: 'year' } });
  });
});

describe('"Defaults"', () => {
  it('restores every built-in value, the folded blocks included', () => {
    const changed = withBlock(withSection(defaultSettings(), 'start', CUSTOM), 'panel', true);
    expect(isDefault(changed)).toBe(false);
    expect(isDefault(withSection(defaultSettings(), 'start', { zoom: 0 }))).toBe(false);
    expect(isDefault(withBlock(defaultSettings(), 'legend', true))).toBe(false);
    const storage = memoryStorage();
    writeSettings(storage, changed);
    writeSettings(storage, defaultSettings());
    const back = readSettings(storage);
    expect(isDefault(back)).toBe(true);
    expect(back).toEqual(defaultSettings());
    expect(viewOf(initialState(withPeople(), null, back.start))).toEqual(viewOf(initialState(withPeople())));
  });
});

describe('search settings', () => {
  it('a fresh browser and a saved object from before they existed get the built-in search settings', () => {
    expect(defaultSettings().search).toEqual(DEFAULT_SEARCH_SETTINGS);
    const old = JSON.stringify({ v: 1, start: CUSTOM, blocks: { ...DEFAULT_BLOCKS, panel: true } });
    const back = readSettings(memoryStorage({ [SETTINGS_KEY]: old }));
    expect(back.search).toEqual(DEFAULT_SEARCH_SETTINGS);
    expect(back.blocks.panel).toBe(true); // the other sections stay
  });

  it('survive a reload, each behaviour on its own', () => {
    for (const patch of [{ dim: false }, { dimLevel: 2 }, { mark: false }, { markLevel: 3 }, { fit: 'auto' }, { fit: 'off' }, { step: false }]) {
      const storage = memoryStorage();
      writeSettings(storage, withSection(defaultSettings(), 'search', patch));
      const back = readSettings(storage);
      expect(back.search, JSON.stringify(patch)).toEqual({ ...DEFAULT_SEARCH_SETTINGS, ...patch });
      expect(back.start).toEqual(defaultSettings().start);
      expect(isDefault(back)).toBe(false);
    }
  });

  it('a broken search section falls back alone, key by key, and an invalid change keeps the old value', () => {
    const raw = { v: 1, start: CUSTOM, search: { dim: 'no', dimLevel: 2, fit: 'warp', step: false } };
    const back = readSettings(memoryStorage({ [SETTINGS_KEY]: JSON.stringify(raw) }));
    expect(back.search).toEqual({ ...DEFAULT_SEARCH_SETTINGS, dimLevel: 2, step: false });
    expect(back.start.form).toBe(CUSTOM.form);
    expect(readSettings(memoryStorage({ [SETTINGS_KEY]: '{"search": [1]}' })).search).toEqual(DEFAULT_SEARCH_SETTINGS);
    const s = withSection(defaultSettings(), 'search', { markLevel: 0 });
    expect(withSection(s, 'search', { markLevel: 7 }).search.markLevel).toBe(0);
    expect(withSection(s, 'search', { fit: 'warp' }).search.fit).toBe('enter');
  });

  it('"Defaults" restores them too', () => {
    const changed = withSection(defaultSettings(), 'search', { dim: false, fit: 'off' });
    expect(isDefault(changed)).toBe(false);
    expect(defaultSettings().search).toEqual(DEFAULT_SEARCH_SETTINGS);
  });
});

describe('search hits: hover only hits, larger hit photos', () => {
  it('both are on by default and reach the scene as `only` and `photos`', () => {
    expect(defaultSettings().search.hitsOnly).toBe(true);
    expect(defaultSettings().search.hitPhotos).toBe(true);
    expect(hitSceneLook(defaultSettings().search)).toEqual({
      dim: DIM_LEVELS[1].stars,
      nebula: DIM_LEVELS[1].nebula,
      mark: MARK_LEVELS[1].px,
      only: true,
      photos: true,
    });
  });

  it('each can be switched off and stays off after a reload; garbage falls back to on', () => {
    for (const patch of [{ hitsOnly: false }, { hitPhotos: false }, { hitsOnly: false, hitPhotos: false }]) {
      const storage = memoryStorage();
      writeSettings(storage, withSection(defaultSettings(), 'search', patch));
      const back = readSettings(storage);
      expect(back.search, JSON.stringify(patch)).toEqual({ ...DEFAULT_SEARCH_SETTINGS, ...patch });
      expect(isDefault(back)).toBe(false);
      const look = hitSceneLook(back.search);
      expect(look.only).toBe(back.search.hitsOnly);
      expect(look.photos).toBe(back.search.hitPhotos);
    }
    const raw = { v: 1, search: { hitsOnly: 'no', hitPhotos: 0 } };
    expect(readSettings(memoryStorage({ [SETTINGS_KEY]: JSON.stringify(raw) })).search).toEqual(DEFAULT_SEARCH_SETTINGS);
  });
});

describe('folded side blocks', () => {
  it('each folds on its own and stays folded after a reload', () => {
    for (const block of BLOCKS) {
      const storage = memoryStorage();
      writeSettings(storage, withBlock(defaultSettings(), block, true));
      const back = readSettings(storage).blocks;
      expect(back[block]).toBe(true);
      expect(Object.values(back).filter(Boolean)).toHaveLength(1);
    }
  });

  it('opens again, and ignores a block it does not know', () => {
    const folded = withBlock(withBlock(defaultSettings(), 'legend', true), 'people', true);
    expect(withBlock(folded, 'legend', false).blocks).toEqual({ panel: false, legend: false, people: true });
    expect(withBlock(folded, 'sidebar', true)).toBe(folded);
  });
});

describe('start values and the URL', () => {
  const params = (q) => new URLSearchParams(q);

  it('opens with the saved start values when the address has none', () => {
    const s = initialState(withPeople(), params(''), CUSTOM);
    expect(viewOf(s)).toEqual({
      form: 'map',
      dims: 2,
      primary: 'constellation',
      secondary: null,
      orderBy: 'random',
      sizeBy: 'people',
      showArchived: true,
      bloom: true,
      names: 1,
      lines: true,
      turn: false,
      zoom: 4,
      brightness: 150,
      starSize: 70,
      photoShow: 5,
      photoSize: 160,
    });
    // The other forms open in their own start values.
    expect(run(s, { type: 'setForm', form: 'meaning' })).toMatchObject({ dims: 2, primary: 'year' });
    expect(run(s, { type: 'setForm', form: 'clusters' })).toMatchObject({ dims: 3, primary: 'city', secondary: 'camera' });
    expect(run(s, { type: 'setForm', form: 'calendar' })).toMatchObject({ dims: 3, primary: 'constellation' });
  });

  it('lets every URL parameter win over a saved start value', () => {
    const s = initialState(
      withPeople(),
      params('form=clusters&dims=2&by=year&then=none&order=date&size=uniform&archived=0&bloom=0&names=3&lines=0&turn=1&zoom=2&brightness=100&starSize=100&photoShow=3&photoSize=100'),
      CUSTOM,
    );
    expect(viewOf(s)).toEqual({
      form: 'clusters',
      dims: 2,
      primary: 'year',
      secondary: null,
      orderBy: 'date',
      sizeBy: 'uniform',
      showArchived: false,
      bloom: false,
      names: 3,
      lines: false,
      turn: true,
      zoom: 2,
      brightness: 100,
      starSize: 100,
      photoShow: 3,
      photoSize: 100,
    });
  });

  it('reads old addresses as before, also over saved start values', () => {
    const old = params('archived=1&bloom=1&lines=1&turn=0');
    expect(initialState(withPeople(), old)).toMatchObject({ showArchived: true, bloom: true, lines: true, turn: false });
    const start = { ...CUSTOM, showArchived: false, bloom: false, lines: false, turn: true };
    expect(initialState(withPeople(), old, start)).toMatchObject({ showArchived: true, bloom: true, lines: true, turn: false });
    // A broken URL value falls back to the saved start value, not to the built-in one.
    expect(initialState(withPeople(), params('form=galaxy&bloom=yes&brightness=7'), CUSTOM)).toMatchObject({ form: 'map', bloom: true, brightness: 150 });
  });

  it('writes nothing to the URL for a view that is the saved start, and reads its own output back', () => {
    const fresh = initialState(withPeople(), null, CUSTOM);
    expect(paramsOf(fresh, CUSTOM)).toEqual([]);
    expect(paramsOf(run(fresh, { type: 'setForm', form: 'clusters' }), CUSTOM)).toEqual([['form', 'clusters']]);
    const changed = run(
      fresh,
      { type: 'setForm', form: 'meaning' },
      { type: 'setDims', dims: 3 },
      { type: 'setBloom', bloom: false },
      { type: 'setTurn', turn: true },
      { type: 'setShowArchived', showArchived: false },
      { type: 'setBrightness', brightness: 100 },
    );
    const out = paramsOf(changed, CUSTOM);
    expect(out).toEqual([
      ['form', 'meaning'],
      ['dims', '3'],
      ['archived', '0'],
      ['bloom', '0'],
      ['turn', '1'],
      ['brightness', '100'],
    ]);
    expect(viewOf(initialState(withPeople(), new URLSearchParams(out), CUSTOM))).toEqual(viewOf(changed));
  });

  it('keeps the view on a reload after the start values changed behind it', () => {
    // Opened with the built-in values, then the person saves CUSTOM as the start: the address must now say what the
    // view is, or the reload would jump to the new start values.
    const view = initialState(withPeople());
    const out = paramsOf(view, CUSTOM);
    expect(viewOf(initialState(withPeople(), new URLSearchParams(out), CUSTOM))).toEqual(viewOf(view));
  });
});

describe('"Use current view" (startOf)', () => {
  it('turns the view on screen into start values that open it again', () => {
    const view = run(
      initialState(withPeople()),
      { type: 'setForm', form: 'clusters' },
      { type: 'setAxis', axis: 'primary', value: 'year' },
      { type: 'setAxis', axis: 'secondary', value: 'camera' },
      { type: 'setDims', dims: 2 },
      { type: 'setBloom', bloom: true },
      { type: 'setZoom', zoom: 0 },
      { type: 'setPhotoShow', photoShow: 6 },
    );
    const start = startOf(view);
    expect(start).toMatchObject({ form: 'clusters', bloom: true, zoom: 0, photoShow: 6 });
    expect(start.dims.clusters).toBe(2);
    expect(start.axes.clusters).toEqual({ primary: 'year', secondary: 'camera' });
    expect(cleanStart(start)).toEqual(start);
    expect(viewOf(initialState(withPeople(), null, start))).toEqual(viewOf(view));
  });

  it('keeps a form default as "Defaults", so the 30 % rule of Clusters keeps working', () => {
    const view = run(initialState(withPeople(0.1)), { type: 'setForm', form: 'clusters' });
    expect(view.primary).toBe('primaryPerson');
    expect(startOf(view).axes.clusters).toEqual({ secondary: 'none' });
    expect(initialState(withPeople(0.9), null, startOf(view)).primary).toBe('constellation');
  });

  it('keeps the start values of the forms the person did not touch', () => {
    const view = initialState(withPeople(), null, CUSTOM);
    const start = startOf(view, CUSTOM);
    expect(start.dims).toMatchObject({ meaning: 2, calendar: 3 });
    expect(start.axes.meaning).toEqual({ primary: 'year' });
    expect(start.axes.clusters).toEqual({ primary: 'city', secondary: 'camera' });
  });

  it('works before the snapshot is known', () => {
    expect(startOf(initialState(EMPTY_META))).toEqual(cleanSettings(null).start);
  });
});

describe('diagnostics settings', () => {
  it('defaults to lagLog off, persists true across reload, and rejects non-booleans', () => {
    expect(defaultSettings().diagnostics).toEqual({ lagLog: false });
    const storage = memoryStorage();
    const enabled = withSection(defaultSettings(), 'diagnostics', { lagLog: true });
    expect(isDefault(enabled)).toBe(false);
    expect(writeSettings(storage, enabled)).toBe(true);
    expect(readSettings(storage).diagnostics).toEqual({ lagLog: true });
    expect(readSettings(memoryStorage({ [SETTINGS_KEY]: '{"diagnostics":{"lagLog":"yes"}}' })).diagnostics).toEqual({
      lagLog: false,
    });
    expect(withSection(enabled, 'diagnostics', { lagLog: 'no' }).diagnostics).toEqual({ lagLog: true });
  });
});

describe('the language', () => {
  it("is the browser's until the person picks one, survives a reload", () => {
    expect(defaultSettings().general).toEqual({ language: 'auto' });
    const storage = memoryStorage();
    const picked = withSection(defaultSettings(), 'general', { language: 'nl' });
    expect(writeSettings(storage, picked)).toBe(true);
    expect(readSettings(storage).general).toEqual({ language: 'nl' });
    // An older saved object has no such section.
    expect(readSettings(memoryStorage({ [SETTINGS_KEY]: '{"v":1,"start":{"form":"map"}}' }))).toMatchObject({
      general: { language: 'auto' },
      start: { form: 'map' },
    });
  });

  it('stays with "Defaults", which has nothing to do when only the language was chosen', () => {
    const picked = withSection(defaultSettings(), 'general', { language: 'nl' });
    expect(isDefault(picked)).toBe(true);
    const changed = withBlock(withSection(picked, 'start', { form: 'map' }), 'legend', true);
    expect(isDefault(changed)).toBe(false);
    expect(resetSettings(changed)).toEqual(picked);
  });

  it('takes no language this build does not have', () => {
    for (const language of ['xx', 'toString', '', 3, null, {}]) {
      expect(readSettings(memoryStorage({ [SETTINGS_KEY]: JSON.stringify({ general: { language } }) })).general, String(language)).toEqual({ language: 'auto' });
    }
    const nl = withSection(defaultSettings(), 'general', { language: 'nl' });
    expect(withSection(nl, 'general', { language: 'xx' }).general).toEqual({ language: 'nl' });
  });
});

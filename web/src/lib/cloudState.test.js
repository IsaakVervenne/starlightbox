import { describe, expect, it } from 'vitest';
import { DEFAULT_NAMES, NAME_LEVELS } from '../components/labelLayer.js';
import {
  BRIGHTNESS_MAX,
  BRIGHTNESS_MIN,
  DEFAULT_BRIGHTNESS,
  DEFAULT_PHOTO_SHOW,
  DEFAULT_PHOTO_SIZE,
  DEFAULT_STAR_SIZE,
  DEFAULT_ZOOM,
  EMPTY_META,
  NO_PERSON_LIMIT,
  PHOTO_SHOW_LEVELS,
  PHOTO_SHOW_SCALES,
  PHOTO_SIZE_MAX,
  PHOTO_SIZE_MIN,
  PUBLIC_ACTIONS,
  STAR_SIZE_MAX,
  STAR_SIZE_MIN,
  ZOOM_LEVELS,
  ZOOM_SPEEDS,
  brightnessFactor,
  cloudReducer,
  defaultPrimary,
  foldPalette,
  initialState,
  isLegendMaskPending,
  paramsOf,
  peopleMeta,
  photoShowFactor,
  photoSizeFactor,
  publicDispatch,
  starSizeFactor,
  syncSceneAction,
  zoomSpeedFor,
} from './cloudState.js';
import { FORMS, NO_CONSTELLATION, availableDimensions, setDictionaries } from './contracts.js';
import { MUTED } from './palette.js';

/** A snapshot with people, where `share` of the visible points has no primary person. */
const withPeople = (share = 0.1, all = share) => ({ hasPeople: true, noPersonShare: { timeline: share, all } });
const run = (state, ...actions) => actions.reduce(cloudReducer, state);

describe('initialState: FORMS’ defaults', () => {
  it('opens Meaning in 3D, coloured by constellation, with the page’s defaults', () => {
    const s = initialState(withPeople());
    expect(s).toMatchObject({
      form: 'meaning',
      dims: 3,
      primary: 'constellation',
      secondary: null,
      orderBy: 'date',
      sizeBy: 'uniform',
      showArchived: false,
      bloom: false,
      names: DEFAULT_NAMES,
      lines: false,
      turn: true,
      zoom: DEFAULT_ZOOM,
      brightness: DEFAULT_BRIGHTNESS,
      starSize: DEFAULT_STAR_SIZE,
      photoShow: DEFAULT_PHOTO_SHOW,
      photoSize: DEFAULT_PHOTO_SIZE,
      fps: null,
      hovered: null,
      selected: null,
      emphasis: null,
      legendMask: null,
    });
  });

  for (const f of FORMS) {
    it(`gives ${f.id} its own dims and primary axis`, () => {
      const s = run(initialState(withPeople()), { type: 'setForm', form: f.id });
      expect(s.form).toBe(f.id);
      expect(s.dims).toBe(f.defaultDims);
      expect(s.primary).toBe(f.defaultPrimary);
      expect(s.secondary).toBeNull();
    });
  }

  it('ignores an unknown form', () => {
    const s = initialState(withPeople());
    expect(cloudReducer(s, { type: 'setForm', form: 'galaxy' })).toBe(s);
  });
});

describe('the 30 % rule for Clusters', () => {
  const clusters = (meta) => run(initialState(meta), { type: 'setForm', form: 'clusters' });

  it('keeps primaryPerson at 29 % "Nobody recognized"', () => {
    expect(clusters(withPeople(0.29)).primary).toBe('primaryPerson');
  });

  it('switches to constellation at 31 %', () => {
    expect(clusters(withPeople(0.31)).primary).toBe('constellation');
  });

  it('sits exactly on the limit: 30 % is not more than 30 %', () => {
    expect(NO_PERSON_LIMIT).toBe(0.3);
    expect(clusters(withPeople(0.3)).primary).toBe('primaryPerson');
  });

  it('counts the visible points: the timeline share with archived hidden, all of them once shown', () => {
    const meta = withPeople(0.2, 0.4);
    expect(clusters(meta).primary).toBe('primaryPerson');
    expect(run(clusters(meta), { type: 'setShowArchived', showArchived: true }).primary).toBe('constellation');
    expect(defaultPrimary('clusters', meta, false)).toBe('primaryPerson');
    expect(defaultPrimary('clusters', meta, true)).toBe('constellation');
  });

  it('follows a new snapshot both ways while nobody picked an axis', () => {
    const s = clusters(withPeople(0.29));
    const more = run(s, { type: 'setMeta', meta: withPeople(0.31) });
    expect(more.primary).toBe('constellation');
    expect(run(more, { type: 'setMeta', meta: withPeople(0.29) }).primary).toBe('primaryPerson');
  });

  it('keeps following the rule when only the second axis was picked', () => {
    const s = run(clusters(withPeople(0.1)), { type: 'setAxis', axis: 'secondary', value: 'year' });
    expect(s.primary).toBe('primaryPerson');
    const more = run(s, { type: 'setMeta', meta: withPeople(0.9) });
    expect(more.primary).toBe('constellation');
    expect(more.secondary).toBe('year');
  });

  it('never replaces an axis the person picked', () => {
    const picked = run(clusters(withPeople(0.1)), { type: 'setAxis', axis: 'primary', value: 'primaryPerson' });
    expect(run(picked, { type: 'setMeta', meta: withPeople(0.9) }).primary).toBe('primaryPerson');
    const city = run(clusters(withPeople(0.9)), { type: 'setAxis', axis: 'primary', value: 'city' });
    expect(city.primary).toBe('city');
    expect(run(city, { type: 'setMeta', meta: withPeople(0.1) }).primary).toBe('city');
  });

  it('only touches Clusters: the other forms default to constellation either way', () => {
    for (const id of ['meaning', 'calendar', 'map']) {
      expect(run(initialState(withPeople(0.9)), { type: 'setForm', form: id }).primary).toBe('constellation');
    }
  });

  it('starts by constellation when the snapshot has no people at all', () => {
    expect(clusters({ hasPeople: false, noPersonShare: { timeline: 0, all: 0 } }).primary).toBe('constellation');
  });
});

describe('Map is 2D only', () => {
  it('forces 2D and refuses 3D', () => {
    const map = run(initialState(withPeople()), { type: 'setForm', form: 'map' });
    expect(map.dims).toBe(2);
    expect(cloudReducer(map, { type: 'setDims', dims: 3 })).toBe(map);
  });

  it('gives the form its own default again when leaving it', () => {
    const s = run(initialState(withPeople()), { type: 'setForm', form: 'map' }, { type: 'setForm', form: 'meaning' });
    expect(s.dims).toBe(3);
  });

  it('keeps 2D/3D per form: a pick stays with its form', () => {
    const s = run(
      initialState(withPeople()),
      { type: 'setDims', dims: 2 },
      { type: 'setForm', form: 'map' },
      { type: 'setForm', form: 'calendar' },
    );
    expect(s.dims).toBe(2); // Calendar's own default
    const back = run(s, { type: 'setDims', dims: 3 }, { type: 'setForm', form: 'meaning' });
    expect(back.dims).toBe(2); // Meaning as picked
    expect(run(back, { type: 'setForm', form: 'calendar' }).dims).toBe(3);
  });

  it('ignores dims that are not 2 or 3', () => {
    const s = initialState(withPeople());
    expect(cloudReducer(s, { type: 'setDims', dims: 4 })).toBe(s);
    expect(cloudReducer(s, { type: 'setDims', dims: '2' })).toBe(s);
  });
});

describe('availableDimensions drives which axes are accepted', () => {
  it('accepts every axis on offer and nothing else', () => {
    const meta = withPeople();
    const s = initialState(meta);
    const offered = availableDimensions(meta, { showArchived: false }).map((d) => d.key);
    for (const key of offered) expect(cloudReducer(s, { type: 'setAxis', axis: 'primary', value: key }).primary).toBe(key);
    for (const key of ['person', 'archived', 'nonsense', '', null, 3]) {
      expect(cloudReducer(s, { type: 'setAxis', axis: 'primary', value: key })).toBe(s);
    }
  });

  it('offers `archived` only while archived photos show, and falls back when they hide again', () => {
    const shown = run(initialState(withPeople()), { type: 'setShowArchived', showArchived: true });
    const byArchive = cloudReducer(shown, { type: 'setAxis', axis: 'primary', value: 'archived' });
    expect(byArchive.primary).toBe('archived');
    const hidden = cloudReducer(byArchive, { type: 'setShowArchived', showArchived: false });
    expect(hidden.primary).toBe('constellation');
    // The pick is kept: showing archived photos again brings it back.
    expect(cloudReducer(hidden, { type: 'setShowArchived', showArchived: true }).primary).toBe('archived');
  });

  it('refuses primaryPerson when the snapshot has no people', () => {
    const s = initialState({ hasPeople: false, noPersonShare: { timeline: 1, all: 1 } });
    expect(cloudReducer(s, { type: 'setAxis', axis: 'primary', value: 'primaryPerson' })).toBe(s);
  });

  it('has a second axis only in Clusters, never the same as the first', () => {
    const meaning = initialState(withPeople());
    expect(cloudReducer(meaning, { type: 'setAxis', axis: 'secondary', value: 'year' })).toBe(meaning);
    const c = run(meaning, { type: 'setForm', form: 'clusters' });
    const two = cloudReducer(c, { type: 'setAxis', axis: 'secondary', value: 'year' });
    expect(two.secondary).toBe('year');
    expect(cloudReducer(two, { type: 'setAxis', axis: 'secondary', value: 'primaryPerson' }).secondary).toBeNull();
    expect(cloudReducer(two, { type: 'setAxis', axis: 'secondary', value: null }).secondary).toBeNull();
    expect(cloudReducer(two, { type: 'setAxis', axis: 'secondary', value: 'person' })).toBe(two);
    // Picking the second axis as the first clears the second.
    const swapped = cloudReducer(two, { type: 'setAxis', axis: 'primary', value: 'year' });
    expect(swapped.primary).toBe('year');
    expect(swapped.secondary).toBeNull();
  });
});

describe('the other settings', () => {
  it('takes only ORDER_BY and SIZE_BY ids', () => {
    const s = initialState(withPeople());
    expect(cloudReducer(s, { type: 'setOrderBy', orderBy: 'strength' }).orderBy).toBe('strength');
    expect(cloudReducer(s, { type: 'setOrderBy', orderBy: 'amount' })).toBe(s);
    expect(cloudReducer(s, { type: 'setSizeBy', sizeBy: 'favourite' }).sizeBy).toBe('favourite');
    expect(cloudReducer(s, { type: 'setSizeBy', sizeBy: 'log' })).toBe(s);
  });

  it('sets the names level, the lines and the turning, and ignores values outside their lists', () => {
    const s = initialState(withPeople());
    expect(run(s, { type: 'setNames', names: 0 }).names).toBe(0);
    expect(run(s, { type: 'setNames', names: NAME_LEVELS - 1 }).names).toBe(NAME_LEVELS - 1);
    for (const names of [-1, NAME_LEVELS, 2.5, '3', null]) expect(cloudReducer(s, { type: 'setNames', names })).toBe(s);
    expect(run(s, { type: 'setLines', lines: true }).lines).toBe(true);
    expect(cloudReducer(s, { type: 'setLines', lines: 1 })).toBe(s);
    expect(run(s, { type: 'setTurn', turn: false }).turn).toBe(false);
    expect(cloudReducer(s, { type: 'setTurn', turn: 'off' })).toBe(s);
    // The same value is the same state: no render.
    expect(cloudReducer(s, { type: 'setNames', names: DEFAULT_NAMES })).toBe(s);
  });

  it('sets the zoom speed level and ignores values outside its list', () => {
    const s = initialState(withPeople());
    expect(run(s, { type: 'setZoom', zoom: 0 }).zoom).toBe(0);
    expect(run(s, { type: 'setZoom', zoom: ZOOM_LEVELS - 1 }).zoom).toBe(ZOOM_LEVELS - 1);
    for (const zoom of [-1, ZOOM_LEVELS, 1.5, '2', null]) expect(cloudReducer(s, { type: 'setZoom', zoom })).toBe(s);
    expect(cloudReducer(s, { type: 'setZoom', zoom: DEFAULT_ZOOM })).toBe(s);
    expect(zoomSpeedFor(0)).toBe(ZOOM_SPEEDS[0]);
    expect(zoomSpeedFor(ZOOM_LEVELS - 1)).toBe(ZOOM_SPEEDS[ZOOM_LEVELS - 1]);
    expect(zoomSpeedFor(99)).toBe(ZOOM_SPEEDS[DEFAULT_ZOOM]);
    expect(zoomSpeedFor(NaN)).toBe(ZOOM_SPEEDS[DEFAULT_ZOOM]);
  });

  it('sets and resets the view sliders and ignores invalid values', () => {
    const s = initialState(withPeople());
    const changed = run(
      s,
      { type: 'setBrightness', brightness: BRIGHTNESS_MAX },
      { type: 'setStarSize', starSize: STAR_SIZE_MAX },
      { type: 'setPhotoShow', photoShow: PHOTO_SHOW_LEVELS - 1 },
      { type: 'setPhotoSize', photoSize: PHOTO_SIZE_MAX },
    );
    expect(changed).toMatchObject({
      brightness: BRIGHTNESS_MAX,
      starSize: STAR_SIZE_MAX,
      photoShow: PHOTO_SHOW_LEVELS - 1,
      photoSize: PHOTO_SIZE_MAX,
    });
    expect(brightnessFactor(BRIGHTNESS_MIN)).toBeCloseTo(BRIGHTNESS_MIN / 100, 6);
    expect(starSizeFactor(STAR_SIZE_MIN)).toBeCloseTo(STAR_SIZE_MIN / 100, 6);
    expect(photoShowFactor(0)).toBe(PHOTO_SHOW_SCALES[0]);
    expect(photoSizeFactor(PHOTO_SIZE_MIN)).toBeCloseTo(PHOTO_SIZE_MIN / 100, 6);
    // Out-of-range, non-step and wrong types are ignored.
    for (const v of [BRIGHTNESS_MIN - 10, BRIGHTNESS_MAX + 10, BRIGHTNESS_MIN + 5, 100.5, '100', null]) {
      expect(cloudReducer(s, { type: 'setBrightness', brightness: v })).toBe(s);
    }
    for (const v of [STAR_SIZE_MIN - 10, STAR_SIZE_MAX + 10, STAR_SIZE_MIN + 3, '100']) {
      expect(cloudReducer(s, { type: 'setStarSize', starSize: v })).toBe(s);
    }
    for (const v of [-1, PHOTO_SHOW_LEVELS, 2.5, '3']) {
      expect(cloudReducer(s, { type: 'setPhotoShow', photoShow: v })).toBe(s);
    }
    for (const v of [PHOTO_SIZE_MIN - 10, PHOTO_SIZE_MAX + 10, PHOTO_SIZE_MIN + 5, '100']) {
      expect(cloudReducer(s, { type: 'setPhotoSize', photoSize: v })).toBe(s);
    }
    // resetDisplay restores all four sliders back to default.
    expect(cloudReducer(changed, { type: 'resetDisplay' })).toMatchObject({
      brightness: DEFAULT_BRIGHTNESS,
      starSize: DEFAULT_STAR_SIZE,
      photoShow: DEFAULT_PHOTO_SHOW,
      photoSize: DEFAULT_PHOTO_SIZE,
    });
    expect(cloudReducer(s, { type: 'resetDisplay' })).toBe(s);
  });

  it('turns bloom on and off only through setBloom', () => {
    const s = initialState(withPeople());
    const on = cloudReducer(s, { type: 'setBloom', bloom: true });
    expect(on.bloom).toBe(true);
    expect(cloudReducer(on, { type: 'setBloom', bloom: false }).bloom).toBe(false);
    expect(cloudReducer(s, { type: 'setBloom', bloom: 'yes' })).toBe(s);
    // A low frame rate changes nothing but the frame rate (no automatic switch-off).
    const slow = cloudReducer(on, { type: 'fps', fps: 9.6 });
    expect(slow.bloom).toBe(true);
    expect(slow.fps).toBe(10);
  });

  it('keeps the frame rate read-only for the panel', () => {
    const seen = [];
    const d = publicDispatch((a) => seen.push(a.type));
    for (const type of [...PUBLIC_ACTIONS, 'fps', 'hover', 'select', 'emphasis', 'legendMask', 'setMeta', 'escape']) d({ type });
    expect(seen).toEqual([...PUBLIC_ACTIONS]);
    d(null);
    expect(seen).toHaveLength(PUBLIC_ACTIONS.length);
  });

  it('renders again only when the whole frame rate changes', () => {
    const s = cloudReducer(initialState(withPeople()), { type: 'fps', fps: 59.7 });
    expect(s.fps).toBe(60);
    expect(cloudReducer(s, { type: 'fps', fps: 60.2 })).toBe(s);
    expect(cloudReducer(s, { type: 'fps', fps: NaN }).fps).toBeNull();
  });
});

describe('hover, selection, emphasis, legend mask', () => {
  it('sets and clears each one', () => {
    let s = initialState(withPeople());
    s = cloudReducer(s, { type: 'hover', index: 4, at: { x: 10, y: 20 } });
    expect(s.hovered).toEqual({ index: 4, at: { x: 10, y: 20 } });
    expect(cloudReducer(s, { type: 'hover', index: 4, at: { x: 10, y: 20 } })).toBe(s);
    expect(cloudReducer(s, { type: 'hover', index: null }).hovered).toBeNull();
    s = cloudReducer(s, { type: 'select', index: 7 });
    expect(s.selected).toBe(7);
    expect(cloudReducer(s, { type: 'select', index: -1 }).selected).toBeNull();
    s = cloudReducer(s, { type: 'emphasis', indices: [1, 2, 3], fit: true });
    expect(s.emphasis).toEqual({ indices: [1, 2, 3], fit: true, owner: null });
    const mask = new Uint8Array(10).fill(1);
    s = cloudReducer(s, { type: 'legendMask', mask });
    expect(s.legendMask).toBe(mask);
    expect(cloudReducer(s, { type: 'legendMask', mask: [1, 0] })).toBe(s);
  });

  it('gives the highlight to the last slot that set it; only that slot ends it', () => {
    let s = cloudReducer(initialState(withPeople()), { type: 'emphasis', indices: [1, 2], fit: true, owner: 'search' });
    expect(s.emphasis.owner).toBe('search');
    s = cloudReducer(s, { type: 'emphasis', indices: [5, 6, 7], fit: true, owner: 'detail' });
    expect(s.emphasis).toEqual({ indices: [5, 6, 7], fit: true, owner: 'detail' });
    // The search box's "Clear" after the similar photos took over: their highlight stays.
    expect(cloudReducer(s, { type: 'emphasis', indices: null, owner: 'search' })).toBe(s);
    expect(cloudReducer(s, { type: 'emphasis', indices: null, owner: 'detail' }).emphasis).toBeNull();
    // The page itself (no owner) may always end it.
    expect(cloudReducer(s, { type: 'emphasis', indices: null }).emphasis).toBeNull();
  });

  it('Escape clears the selection and the emphasis, and nothing else', () => {
    const mask = new Uint8Array(3);
    const s = run(
      initialState(withPeople()),
      { type: 'select', index: 2 },
      { type: 'emphasis', indices: [2], fit: false },
      { type: 'legendMask', mask },
      { type: 'hover', index: 1, at: { x: 0, y: 0 } },
    );
    const e = cloudReducer(s, { type: 'escape' });
    expect(e.selected).toBeNull();
    expect(e.emphasis).toBeNull();
    expect(e.legendMask).toBe(mask);
    expect(e.hovered).toEqual(s.hovered);
    expect(cloudReducer(e, { type: 'escape' })).toBe(e);
  });

  it('drops the legend mask when the fold it was made on changes (axis or minCount), and keeps it otherwise', () => {
    const mask = new Uint8Array(3);
    const s = run(initialState(withPeople()), { type: 'legendMask', mask });
    expect(run(s, { type: 'setDims', dims: 2 }).legendMask).toBe(mask);
    expect(run(s, { type: 'setForm', form: 'calendar' }).legendMask).toBe(mask); // also constellation, minCount 1
    expect(run(s, { type: 'setAxis', axis: 'primary', value: 'year' }).legendMask).toBeNull();
    expect(run(s, { type: 'setAxis', axis: 'primary', value: 'constellation' }, { type: 'setForm', form: 'clusters' }).legendMask).toBeNull();
  });
});

describe('the URL', () => {
  const params = (q) => new URLSearchParams(q);

  it('reads every valid parameter', () => {
    const s = initialState(
      withPeople(),
      params('form=clusters&dims=2&by=city&then=year&order=random&size=people&archived=1&bloom=1&names=0&lines=1&turn=0&zoom=4&brightness=180&starSize=150&photoShow=6&photoSize=170'),
    );
    expect(s).toMatchObject({
      form: 'clusters',
      dims: 2,
      primary: 'city',
      secondary: 'year',
      orderBy: 'random',
      sizeBy: 'people',
      showArchived: true,
      bloom: true,
      names: 0,
      lines: true,
      turn: false,
      zoom: 4,
      brightness: 180,
      starSize: 150,
      photoShow: 6,
      photoSize: 170,
    });
  });

  it('checks every parameter against its list and falls back to the default', () => {
    const s = initialState(
      withPeople(),
      params('form=galaxy&dims=4&by=person&then=nonsense&order=amount&size=log&archived=yes&bloom=true&names=7&lines=yes&turn=no&zoom=9&brightness=999&starSize=12&photoShow=9&photoSize=5'),
    );
    for (const names of ['', '-1', '2.5', ' 3', 'x']) expect(initialState(withPeople(), params(`names=${names}`)).names).toBe(DEFAULT_NAMES);
    for (const zoom of ['', '-1', '1.5', ' 2', 'x', String(ZOOM_LEVELS)]) {
      expect(initialState(withPeople(), params(`zoom=${zoom}`)).zoom).toBe(DEFAULT_ZOOM);
    }
    for (const b of ['', '-1', '105', ' 100', 'x', '999']) {
      expect(initialState(withPeople(), params(`brightness=${b}`)).brightness).toBe(DEFAULT_BRIGHTNESS);
    }
    expect(s).toMatchObject({
      form: 'meaning',
      dims: 3,
      primary: 'constellation',
      secondary: null,
      orderBy: 'date',
      sizeBy: 'uniform',
      showArchived: false,
      bloom: false,
      names: DEFAULT_NAMES,
      lines: false,
      turn: true,
      zoom: DEFAULT_ZOOM,
      brightness: DEFAULT_BRIGHTNESS,
      starSize: DEFAULT_STAR_SIZE,
      photoShow: DEFAULT_PHOTO_SHOW,
      photoSize: DEFAULT_PHOTO_SIZE,
    });
  });

  it('keeps Map flat and drops an axis this snapshot does not offer', () => {
    expect(initialState(withPeople(), params('form=map&dims=3')).dims).toBe(2);
    const noPeople = { hasPeople: false, noPersonShare: { timeline: 1, all: 1 } };
    const s = initialState(noPeople, params('form=clusters&by=primaryPerson'));
    expect(s.primary).toBe('constellation');
    expect(paramsOf(s)).toEqual([['form', 'clusters']]);
  });

  it('writes back only what differs from the defaults, and reads its own output again', () => {
    expect(paramsOf(initialState(withPeople()))).toEqual([]);
    const s = run(
      initialState(withPeople()),
      { type: 'setForm', form: 'clusters' },
      { type: 'setAxis', axis: 'secondary', value: 'year' },
      { type: 'setDims', dims: 2 },
      { type: 'setSizeBy', sizeBy: 'favourite' },
      { type: 'setBloom', bloom: true },
      { type: 'setNames', names: NAME_LEVELS - 1 },
      { type: 'setLines', lines: true },
      { type: 'setTurn', turn: false },
      { type: 'setZoom', zoom: 0 },
      { type: 'setBrightness', brightness: 160 },
      { type: 'setStarSize', starSize: 130 },
      { type: 'setPhotoShow', photoShow: 5 },
      { type: 'setPhotoSize', photoSize: 140 },
    );
    const out = paramsOf(s);
    expect(out).toEqual([
      ['form', 'clusters'],
      ['dims', '2'],
      ['then', 'year'],
      ['size', 'favourite'],
      ['bloom', '1'],
      ['names', String(NAME_LEVELS - 1)],
      ['lines', '1'],
      ['turn', '0'],
      ['zoom', '0'],
      ['brightness', '160'],
      ['starSize', '130'],
      ['photoShow', '5'],
      ['photoSize', '140'],
    ]);
    const again = initialState(withPeople(), new URLSearchParams(out));
    for (const k of ['form', 'dims', 'primary', 'secondary', 'orderBy', 'sizeBy', 'showArchived', 'bloom', 'names', 'lines', 'turn', 'zoom', 'brightness', 'starSize', 'photoShow', 'photoSize']) {
      expect(again[k]).toEqual(s[k]);
    }
  });

  it('keeps a person axis from the URL until the snapshot says whether it has people (the page starts empty)', () => {
    const q = params('form=clusters&by=primaryPerson&then=primaryPerson');
    const start = initialState(EMPTY_META, q);
    expect(start.primary).toBe('constellation');
    const loaded = cloudReducer(start, { type: 'setMeta', meta: withPeople(0.6) });
    expect(loaded.primary).toBe('primaryPerson');
    expect(paramsOf(loaded)).toEqual([
      ['form', 'clusters'],
      ['by', 'primaryPerson'],
    ]);
    const second = cloudReducer(initialState(EMPTY_META, params('form=clusters&then=primaryPerson')), { type: 'setMeta', meta: withPeople(0.6) });
    expect(second.secondary).toBe('primaryPerson');
    const noPeople = cloudReducer(start, { type: 'setMeta', meta: { hasPeople: false, noPersonShare: { timeline: 1, all: 1 } } });
    expect(noPeople.primary).toBe('constellation');
    expect(paramsOf(noPeople)).toEqual([['form', 'clusters']]);
  });

  it('works without a URL or a snapshot', () => {
    const s = initialState();
    expect(s.meta).toBe(EMPTY_META);
    expect(s.primary).toBe('constellation');
  });
});

describe('peopleMeta', () => {
  it('counts "no primary person" among the timeline photos and among all', () => {
    const none = 0xffff;
    const primaryPerson = Uint16Array.from([none, 0, none, 1, none]);
    const flags = Uint8Array.from([0, 0, 0x10, 0x10, 0x14]);
    const m = peopleMeta({ dictionaries: { people: [{ key: 'p:a' }] } }, { primaryPerson, flags });
    expect(m.hasPeople).toBe(true);
    expect(m.noPersonShare.timeline).toBeCloseTo(1 / 2);
    expect(m.noPersonShare.all).toBeCloseTo(3 / 5);
    expect(peopleMeta({ dictionaries: { people: [] } }, { primaryPerson, flags }).hasPeople).toBe(false);
  });
});

describe('foldPalette', () => {
  it('greys the muted values, ramps an ordered dimension and cycles the palette otherwise', () => {
    setDictionaries({ constellations: [{ key: 'k:1', name: 'A' }, { key: 'k:2', name: 'B', muted: true }] });
    const c = foldPalette({ dim: 'constellation', values: ['k:1', 'k:2', NO_CONSTELLATION] });
    expect(c[1]).toEqual(MUTED);
    expect(c[2]).toEqual(MUTED);
    expect(c[0]).not.toEqual(MUTED);
    const years = foldPalette({ dim: 'year', values: ['2020', '2021', '2022'] });
    expect(years[0]).not.toEqual(years[2]);
    expect(new Set(years.map(String)).size).toBe(3);
    setDictionaries({});
  });
});

describe('single reframe on form switch with a legend filter', () => {
  it('detects when Legend handed a different mask than state carries in this commit', () => {
    const maskA = new Uint8Array([1, 0, 1]);
    const maskB = new Uint8Array([0, 1, 1]);
    expect(isLegendMaskPending({ seen: false, mask: maskA }, null)).toBe(false);
    expect(isLegendMaskPending({ seen: true, mask: null }, null)).toBe(false);
    expect(isLegendMaskPending({ seen: true, mask: maskA }, maskA)).toBe(false);
    expect(isLegendMaskPending({ seen: true, mask: maskA }, null)).toBe(true);
    expect(isLegendMaskPending({ seen: true, mask: null }, maskA)).toBe(true);
    expect(isLegendMaskPending({ seen: true, mask: maskB }, maskA)).toBe(true);
  });

  it('reframes once on a form switch that drops and receives the legend mask again (axis or minCount change)', () => {
    const mask = new Uint8Array([1, 0, 1]);
    // Start in Meaning (constellation, minCount 1) with a legend filter active.
    const start = run(initialState(withPeople(0.1)), { type: 'legendMask', mask });
    expect(start.legendMask).toBe(mask);

    // Switching to Clusters changes the colour axis (and minCount 1 -> 3), so the reducer drops the mask.
    const switchedAxis = run(start, { type: 'setForm', form: 'clusters' });
    expect(switchedAxis.primary).toBe('primaryPerson');
    expect(switchedAxis.legendMask).toBeNull();

    // Same for switching on the same axis when only minCount changes (constellation, 1 -> 3).
    const switchedMinCount = run(
      run(initialState(withPeople(0.9)), { type: 'legendMask', mask }),
      { type: 'setForm', form: 'clusters' },
    );
    expect(switchedMinCount.primary).toBe('constellation');
    expect(switchedMinCount.legendMask).toBeNull();

    // Commit when the new layout arrives and Legend re-sends its mask in the same commit: wait before feeding.
    const onLayout = syncSceneAction({
      maskPending: isLegendMaskPending({ seen: true, mask }, switchedAxis.legendMask),
      needsFeed: true,
      crowdChanged: false,
    });
    expect(onLayout).toEqual({ feed: false, crowd: false, reframe: false });

    // Next commit after dispatch({ type: 'legendMask', mask }) lands: feed once with the mask, update crowd, no 250 ms
    // reframe.
    const afterMask = run(switchedAxis, { type: 'legendMask', mask });
    const onSettled = syncSceneAction({
      maskPending: isLegendMaskPending({ seen: false, mask }, afterMask.legendMask),
      needsFeed: true,
      crowdChanged: true,
    });
    expect(onSettled).toEqual({ feed: true, crowd: true, reframe: false });

    // Exactly one camera move across the switch (the feed's own refit), none from the crowd effect.
    const cameraMoves = (onLayout.feed || onLayout.reframe ? 1 : 0) + (onSettled.feed || onSettled.reframe ? 1 : 0);
    expect(cameraMoves).toBe(1);
    expect(onSettled.reframe).toBe(false);
  });

  it('still reframes after REFRAME_MS when the legend changes without a form switch', () => {
    const mask = new Uint8Array([1, 0, 1]);
    expect(
      syncSceneAction({
        maskPending: isLegendMaskPending({ seen: false, mask }, mask),
        needsFeed: false,
        crowdChanged: true,
      }),
    ).toEqual({ feed: false, crowd: true, reframe: true });

    // No crowd change means neither a crowd request nor a reframe.
    expect(
      syncSceneAction({
        maskPending: isLegendMaskPending({ seen: false, mask }, mask),
        needsFeed: false,
        crowdChanged: false,
      }),
    ).toEqual({ feed: false, crowd: false, reframe: false });
  });

  it('keeps the delayed legend reframe when a layout feed did not reframe', () => {
    // Identical positions (e.g. sizeBy change) skipped setTargets: feedReframed is false so legend still reframes.
    expect(
      syncSceneAction({
        maskPending: false,
        needsFeed: true,
        crowdChanged: true,
        feedReframed: false,
      }),
    ).toEqual({ feed: true, crowd: true, reframe: true });

    // When the layout feed actually reframed (positions changed / form moved / Sources save arrived), skip duplicate
    // reframe.
    expect(
      syncSceneAction({
        maskPending: false,
        needsFeed: true,
        crowdChanged: true,
        feedReframed: true,
      }),
    ).toEqual({ feed: true, crowd: true, reframe: false });
  });
});

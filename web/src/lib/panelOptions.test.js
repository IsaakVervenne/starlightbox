import { describe, expect, it } from 'vitest';
import { NAME_LEVELS } from '../components/labelLayer.js';
import {
  DEFAULT_BRIGHTNESS,
  DEFAULT_PHOTO_SHOW,
  DEFAULT_PHOTO_SIZE,
  DEFAULT_STAR_SIZE,
  DEFAULT_ZOOM,
  EMPTY_META,
  PHOTO_SHOW_LEVELS,
  ZOOM_LEVELS,
  cloudReducer,
  initialState,
} from './cloudState.js';
import { DIMENSIONS, FORMS, ORDER_BY, SIZE_BY, availableDimensions, hintFor } from './contracts.js';
import {
  NONE,
  axisAction,
  axisChoices,
  dimsChoices,
  displayChoices,
  formChoices,
  formHint,
  fpsText,
  namesChoices,
  orderChoices,
  sizeChoices,
  zoomChoices,
} from './panelOptions.js';
import { hasText, setLanguage } from './i18n.js';

// The Dutch texts, word for word; i18n.test.js covers English.
setLanguage('nl');

const withPeople = { hasPeople: true, noPersonShare: { timeline: 0.1, all: 0.1 } };
const run = (state, ...actions) => actions.reduce(cloudReducer, state);
/** The page state on form `formId` for a snapshot `meta`, archived photos shown or not. */
const stateOn = (formId, meta = withPeople, showArchived = false) =>
  run(initialState(meta), { type: 'setShowArchived', showArchived }, { type: 'setForm', form: formId });
const keys = (options) => options.map((o) => o.value);

// Every snapshot and filter combination the page can be in.
const CASES = [
  { name: 'people, archive hidden', meta: withPeople, showArchived: false },
  { name: 'people, archive shown', meta: withPeople, showArchived: true },
  { name: 'no people, archive hidden', meta: EMPTY_META, showArchived: false },
  { name: 'no people, archive shown', meta: EMPTY_META, showArchived: true },
];

describe('axisChoices: the axes on offer', () => {
  for (const f of FORMS) {
    for (const c of CASES) {
      it(`${f.id}, ${c.name}: the primary picker offers exactly availableDimensions`, () => {
        const avail = availableDimensions(c.meta, { showArchived: c.showArchived });
        const [primary] = axisChoices(stateOn(f.id, c.meta, c.showArchived), avail);
        expect(primary.axis).toBe('primary');
        expect(keys(primary.options)).toEqual(avail.map((d) => d.key));
        expect(primary.options.map((o) => o.label)).toEqual(avail.map((d) => d.label));
      });
    }
  }

  it('never offers person, even when the page passes every dimension', () => {
    for (const f of FORMS) {
      for (const pick of axisChoices(stateOn(f.id), DIMENSIONS)) expect(keys(pick.options)).not.toContain('person');
    }
  });

  it('offers no primaryPerson without people, and no archived while archived photos are hidden', () => {
    for (const f of FORMS) {
      const none = axisChoices(stateOn(f.id, EMPTY_META), availableDimensions(EMPTY_META, { showArchived: false }));
      for (const pick of none) {
        expect(keys(pick.options)).not.toContain('primaryPerson');
        expect(keys(pick.options)).not.toContain('archived');
      }
      const shown = axisChoices(stateOn(f.id, withPeople, true), availableDimensions(withPeople, { showArchived: true }));
      expect(keys(shown[0].options)).toContain('primaryPerson');
      expect(keys(shown[0].options)).toContain('archived');
    }
  });

  it('has a secondary picker only on Clusters', () => {
    for (const f of FORMS) {
      const picks = axisChoices(stateOn(f.id), availableDimensions(withPeople));
      expect(picks.map((p) => p.axis)).toEqual(f.id === 'clusters' ? ['primary', 'secondary'] : ['primary']);
    }
  });

  it('labels the pickers as the form does', () => {
    expect(axisChoices(stateOn('meaning'), availableDimensions(withPeople))[0].label).toBe('Kleur volgens');
    const [a, b] = axisChoices(stateOn('clusters'), availableDimensions(withPeople));
    expect([a.label, b.label]).toEqual(['Clusters volgens', 'Daarbinnen volgens']);
  });

  it('starts the secondary picker with "None", leaves out the primary axis and shows the current values', () => {
    const avail = availableDimensions(withPeople);
    const s = run(stateOn('clusters'), { type: 'setAxis', axis: 'primary', value: 'year' });
    const [primary, secondary] = axisChoices(s, avail);
    expect(primary.value).toBe('year');
    expect(secondary.value).toBe(NONE);
    expect(secondary.options[0]).toEqual({ value: NONE, label: 'Geen' });
    expect(keys(secondary.options)).toEqual([NONE, ...avail.map((d) => d.key).filter((k) => k !== 'year')]);
    const t = run(s, { type: 'setAxis', axis: 'secondary', value: 'camera' });
    expect(axisChoices(t, avail)[1].value).toBe('camera');
  });
});

describe('axisAction', () => {
  it('sends the reducer an action it takes, with "None" as null', () => {
    const s = run(stateOn('clusters'), axisAction('primary', 'country'), axisAction('secondary', 'year'));
    expect([s.primary, s.secondary]).toEqual(['country', 'year']);
    expect(axisAction('secondary', NONE)).toEqual({ type: 'setAxis', axis: 'secondary', value: null });
    expect(run(s, axisAction('secondary', NONE)).secondary).toBeNull();
  });
});

describe('dimsChoices', () => {
  it('offers no 3D on Map, and says why', () => {
    const { buttons, reason } = dimsChoices(stateOn('map'));
    expect(buttons.map((b) => [b.label, b.disabled, b.pressed])).toEqual([
      ['3D', true, false],
      ['2D', false, true],
    ]);
    expect(reason).toBe('Kaart is plat, dus alleen in 2D.');
  });

  it('offers 3D and 2D on every other form, without a reason', () => {
    for (const f of FORMS.filter((x) => x.id !== 'map')) {
      const { buttons, reason } = dimsChoices(stateOn(f.id));
      expect(buttons.every((b) => !b.disabled)).toBe(true);
      expect(buttons.filter((b) => b.pressed).map((b) => b.dims)).toEqual([f.defaultDims]);
      expect(reason).toBeNull();
    }
  });
});

describe('the other controls', () => {
  it('lists every form once with its shortcut, the current one pressed', () => {
    const forms = formChoices(stateOn('calendar'));
    expect(forms.map((f) => [f.label, f.shortcut])).toEqual([
      ['Betekenis', '1'],
      ['Clusters', '2'],
      ['Kalender', '3'],
      ['Kaart', '4'],
    ]);
    expect(forms.filter((f) => f.pressed).map((f) => f.id)).toEqual(['calendar']);
  });

  it('offers ORDER_BY and SIZE_BY as they are', () => {
    expect(orderChoices()).toEqual(ORDER_BY.map((o) => ({ value: o.id, label: o.label })));
    expect(sizeChoices()).toEqual(SIZE_BY.map((o) => ({ value: o.id, label: o.label })));
  });

  it('shows the hint of the form in its current dims', () => {
    for (const f of FORMS) {
      const s = stateOn(f.id);
      expect(formHint(s)).toBe(hintFor(f.id, s.dims));
      expect(formHint(s).length).toBeGreaterThan(0);
    }
  });

  it('shows the frame rate in whole frames, or nothing before the first measurement', () => {
    expect(fpsText(59.6)).toBe('60');
    expect(fpsText(null)).toBeNull();
    expect(fpsText(undefined)).toBeNull();
    expect(fpsText(Number.NaN)).toBeNull();
  });
});

describe('namesChoices', () => {
  it('opens on "Normal", lines off, turning on', () => {
    expect(namesChoices(initialState())).toEqual({
      level: 3,
      max: 6,
      text: 'Normaal',
      lines: { checked: false, disabled: false },
      turn: { checked: true, disabled: false, reason: null },
    });
  });

  it('names every level, from "None" to "All"', () => {
    const words = Array.from({ length: NAME_LEVELS }, (_, level) => namesChoices(run(initialState(), { type: 'setNames', names: level })).text);
    expect(words).toEqual(['Geen', 'Heel weinig', 'Weinig', 'Normaal', 'Veel', 'Heel veel', 'Alle']);
    expect(hasText(`view.names.${NAME_LEVELS}`)).toBe(false); // no word without a level
  });

  it('disables "Lines" on "None" and "Rotate" in 2D, with the reason', () => {
    expect(namesChoices(run(initialState(), { type: 'setNames', names: 0 })).lines.disabled).toBe(true);
    const flat = namesChoices(run(initialState(), { type: 'setDims', dims: 2 }));
    expect(flat.turn).toEqual({ checked: true, disabled: true, reason: 'Alleen in 3D: een platte vorm draait niet.' });
    expect(namesChoices(stateOn('map')).turn.disabled).toBe(true);
  });
});

describe('zoomChoices', () => {
  it('opens on "Normal" and names every level', () => {
    expect(zoomChoices(initialState())).toEqual({ level: DEFAULT_ZOOM, max: ZOOM_LEVELS - 1, text: 'Normaal' });
    const words = Array.from({ length: ZOOM_LEVELS }, (_, level) => zoomChoices(run(initialState(), { type: 'setZoom', zoom: level })).text);
    expect(words).toEqual(['Heel traag', 'Traag', 'Normaal', 'Snel', 'Heel snel']);
    expect(hasText(`view.zoom.${ZOOM_LEVELS}`)).toBe(false);
  });
});

describe('displayChoices', () => {
  it('opens at default with percentages and "Normal", and tracks atDefault', () => {
    const words = Array.from({ length: PHOTO_SHOW_LEVELS }, (_, photoShow) => displayChoices({ ...initialState(), photoShow }).photoShow.text);
    expect(words).toEqual(['Heel laat', 'Laat', 'Iets later', 'Normaal', 'Iets vroeger', 'Vroeg', 'Heel vroeg']);
    expect(hasText(`view.photoShow.${PHOTO_SHOW_LEVELS}`)).toBe(false);
    const base = displayChoices(initialState());
    expect(base.atDefault).toBe(true);
    expect(base.brightness.value).toBe(DEFAULT_BRIGHTNESS);
    expect(base.brightness.text).toBe('100%');
    expect(base.starSize.value).toBe(DEFAULT_STAR_SIZE);
    expect(base.starSize.text).toBe('100%');
    expect(base.photoShow.value).toBe(DEFAULT_PHOTO_SHOW);
    expect(base.photoShow.text).toBe('Normaal');
    expect(base.photoSize.value).toBe(DEFAULT_PHOTO_SIZE);
    expect(base.photoSize.text).toBe('100%');

    const tuned = run(initialState(), { type: 'setBrightness', brightness: 160 });
    expect(displayChoices(tuned).atDefault).toBe(false);
    expect(displayChoices(tuned).brightness.text).toBe('160%');
    expect(displayChoices(run(tuned, { type: 'resetDisplay' })).atDefault).toBe(true);
  });
});

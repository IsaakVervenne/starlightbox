// The pure part of the control panel: which choices each control offers for the page state now. The
// panel (components/Panel.jsx) only draws what these functions return and dispatches cloudState.js's public actions,
// so every rule about what may be picked lives here and is tested without a browser.
import { NAME_LEVELS } from '../components/labelLayer.js';
import {
  BRIGHTNESS_MAX,
  BRIGHTNESS_MIN,
  BRIGHTNESS_STEP,
  DEFAULT_BRIGHTNESS,
  DEFAULT_PHOTO_SHOW,
  DEFAULT_PHOTO_SIZE,
  DEFAULT_STAR_SIZE,
  PHOTO_SHOW_LEVELS,
  PHOTO_SIZE_MAX,
  PHOTO_SIZE_MIN,
  PHOTO_SIZE_STEP,
  STAR_SIZE_MAX,
  STAR_SIZE_MIN,
  STAR_SIZE_STEP,
  ZOOM_LEVELS,
} from './cloudState.js';
import { FORMS, ORDER_BY, SIZE_BY, axisLabelsFor, form, hintFor } from './contracts.js';
import { t } from './i18n.js';

// The word for each level of the sliders "Names" (from none to every name that has room), "Zoom speed" (from
// slowest to fastest) and "Show photos" (from latest to earliest) is `view.<slider>.<level>` in i18n.js;
// panelOptions.test.js checks that every level has one.

/**
 * The slider "Names" and the switches that go with it: the level and its word, whether "Lines" can do anything
 * (not without names), and whether "Rotate" can (only a 3D view turns), with the reason to show when it cannot.
 * @param {{ names: number, lines: boolean, turn: boolean, dims: number }} state
 */
export function namesChoices(state) {
  return {
    level: state.names,
    max: NAME_LEVELS - 1,
    text: t(`view.names.${state.names}`),
    lines: { checked: state.lines, disabled: state.names === 0 },
    turn: { checked: state.turn, disabled: state.dims !== 3, reason: state.dims !== 3 ? t('panel.turnOnly3D') : null },
  };
}

/**
 * The slider "Zoom speed": the level, its maximum, and the word to show.
 * @param {{ zoom: number }} state
 */
export function zoomChoices(state) {
  return { level: state.zoom, max: ZOOM_LEVELS - 1, text: t(`view.zoom.${state.zoom}`) };
}

const pctText = (v) => `${v}%`;

/**
 * The four view sliders inside the foldable "View" group and whether "Defaults" has anything to reset.
 * @param {{ brightness: number, starSize: number, photoShow: number, photoSize: number }} state
 */
export function displayChoices(state) {
  const atDefault =
    state.brightness === DEFAULT_BRIGHTNESS &&
    state.starSize === DEFAULT_STAR_SIZE &&
    state.photoShow === DEFAULT_PHOTO_SHOW &&
    state.photoSize === DEFAULT_PHOTO_SIZE;
  return {
    brightness: {
      value: state.brightness,
      min: BRIGHTNESS_MIN,
      max: BRIGHTNESS_MAX,
      step: BRIGHTNESS_STEP,
      text: pctText(state.brightness),
    },
    starSize: {
      value: state.starSize,
      min: STAR_SIZE_MIN,
      max: STAR_SIZE_MAX,
      step: STAR_SIZE_STEP,
      text: pctText(state.starSize),
    },
    photoShow: {
      value: state.photoShow,
      min: 0,
      max: PHOTO_SHOW_LEVELS - 1,
      step: 1,
      text: t(`view.photoShow.${state.photoShow}`),
    },
    photoSize: {
      value: state.photoSize,
      min: PHOTO_SIZE_MIN,
      max: PHOTO_SIZE_MAX,
      step: PHOTO_SIZE_STEP,
      text: pctText(state.photoSize),
    },
    atDefault,
  };
}

/** The value of the "no second axis" option (cloudState.js reads `none` as null, like the URL's `then=none`). */
export const NONE = 'none';

/**
 * @typedef {object} Choice
 * @property {string} value
 * @property {string} label
 */

/**
 * The form buttons: every v1 form with its shortcut key (pages/Cloud.jsx handles the keys), the current one pressed.
 * @param {{ form: string }} state
 * @returns {{ id: string, label: string, shortcut: string, pressed: boolean }[]}
 */
export function formChoices(state) {
  return FORMS.map((f) => ({ id: f.id, label: f.label, shortcut: f.shortcut, pressed: f.id === state.form }));
}

/**
 * The 3D and 2D buttons (in that order: 3D is what most forms open in), each disabled where the form cannot draw it,
 * with the reason to show next to them when one is.
 * @param {{ form: string, dims: number }} state
 * @returns {{ buttons: { dims: 2 | 3, label: string, pressed: boolean, disabled: boolean }[], reason: string | null }}
 */
export function dimsChoices(state) {
  const meta = form(state.form);
  const can = { 2: Boolean(meta?.supports2D), 3: Boolean(meta?.supports3D) };
  const buttons = [3, 2].map((d) => ({ dims: d, label: `${d}D`, pressed: state.dims === d, disabled: !can[d] }));
  // Next to the disabled 3D button: why it is disabled, not only that it is.
  // v1 has one such form (Map); a form without 2D would need its own sentence, so it gets none rather than a wrong one.
  const reason = can[2] && !can[3] ? t('panel.only2D') : null;
  return { buttons, reason };
}

/** An axis option list from the Dimension objects the page offers. A multi dimension (`person`) is never an axis. */
const axisOptions = (dims) => dims.filter((d) => d && !d.multi).map((d) => ({ value: d.key, label: d.label }));

/**
 * The axis pickers of the current form: the primary one always, the secondary one only where the form has a second
 * axis (*Clusters*). Labels follow the form and 2D/3D (contracts.md §5.7 axisLabelsFor).
 *
 * The options are `availableDims` (contracts.md §5.2, computed by the page for the snapshot and the archive filter),
 * so `primaryPerson` is missing without people and `archived` while archived photos are hidden. The secondary picker
 * leaves out the primary axis (the reducer would turn that pick into "none") and starts with "None".
 * @param {{ form: string, dims: number, primary: string, secondary: string | null }} state
 * @param {import('./contracts.js').Dimension[]} availableDims
 * @returns {{ axis: 'primary' | 'secondary', label: string, value: string, options: Choice[] }[]}
 */
export function axisChoices(state, availableDims) {
  const meta = form(state.form);
  if (!meta) return [];
  const labels = axisLabelsFor(state.form, state.dims);
  const options = axisOptions(availableDims ?? []);
  const out = [{ axis: 'primary', label: labels[0], value: state.primary, options }];
  if (meta.axes.includes('secondary')) {
    out.push({
      axis: 'secondary',
      label: labels[1],
      value: state.secondary ?? NONE,
      options: [{ value: NONE, label: t('common.none') }, ...options.filter((o) => o.value !== state.primary)],
    });
  }
  return out;
}

/** "Order": how stars are ordered inside a cluster, a day or a line (contracts.md §5.6). */
export const orderChoices = () => ORDER_BY.map((o) => ({ value: o.id, label: o.label }));

/** "Size": how large a star is drawn (contracts.md §5.8). */
export const sizeChoices = () => SIZE_BY.map((o) => ({ value: o.id, label: o.label }));

/** The one-line hint of the form as it is drawn now. */
export const formHint = (state) => hintFor(state.form, state.dims);

/**
 * The action a changed axis select sends: the secondary's "None" becomes null, as cloudState.js expects.
 * @param {'primary' | 'secondary'} axis
 * @param {string} value
 */
export const axisAction = (axis, value) => ({ type: 'setAxis', axis, value: value === NONE ? null : value });

/**
 * The frame rate as the panel shows it: whole frames, or null while the scene has not measured one yet.
 * @param {number | null | undefined} fps
 */
export const fpsText = (fps) => (Number.isFinite(fps) ? String(Math.round(fps)) : null);

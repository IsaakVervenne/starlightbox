// The layouts of the cloud by form id (contracts.js FORMS), and computeLayout(), the
// one call the page makes: it fills in the form's default axes and options, keeps `dims` to what
// the form supports, and makes sure the result fits inside LAYOUT_RADIUS.
import { FORMS, form, dimension, topNFor, minCountFor } from '../contracts.js';
import { calendar } from './calendar.js';
import { clusters } from './clusters.js';
import { fitInside } from './common.js';
import { map } from './map.js';
import { meaning } from './meaning.js';

/** @type {Record<string, import('../contracts.js').Layout>} */
export const LAYOUTS = { meaning, clusters, calendar, map };

/** Every form in FORMS has a layout (checked by index.test.js). */
export const missingLayouts = () => FORMS.map((f) => f.id).filter((id) => typeof LAYOUTS[id] !== 'function');

/**
 * The dims a form really gets: what was asked when the form supports it, the form's defaultDims
 * when nothing was asked, and else the one it supports.
 */
export function dimsFor(formId, dims) {
  const meta = form(formId);
  if (!meta) return dims === 2 ? 2 : 3;
  if (!meta.supports3D) return 2;
  if (!meta.supports2D) return 3;
  if (dims !== 2 && dims !== 3) return meta.defaultDims === 2 ? 2 : 3;
  return dims;
}

/**
 * Lay out `points` in form `formId`.
 * @param {string} formId a FORMS id
 * @param {import('../contracts.js').Point[]} points
 * @param {Partial<import('../contracts.js').LayoutOptions> & { primary?: string|object, secondary?: string|object|null
 * }} [opts]
 *   primary / secondary: a DIMENSIONS key or a Dimension; left out = the form's default;
 *   secondary: null = none. A one-axis form ignores secondary.
 */
export function computeLayout(formId, points, opts = {}) {
  const meta = form(formId);
  const fn = LAYOUTS[formId];
  if (!meta || typeof fn !== 'function') throw new Error(`Unknown form: ${formId}`); // a programming error for the console, never shown
  const primary = dimension(opts.primary ?? meta.defaultPrimary) || dimension(meta.defaultPrimary);
  let secondary = null;
  if (meta.axes.includes('secondary')) {
    secondary = opts.secondary === undefined ? dimension(meta.defaultSecondary) : dimension(opts.secondary) || null;
  }
  const full = {
    ...opts,
    primary,
    secondary,
    orderBy: opts.orderBy || 'date',
    sizeBy: opts.sizeBy || 'uniform',
    seed: Number.isFinite(opts.seed) ? opts.seed : 1,
    dims: dimsFor(formId, opts.dims),
    // Never more values than the form reads well with (FormMeta.maxValues), whatever the page asks.
    fold: topNFor(formId, opts.fold),
    // Values with too few points for the form go to Other (clusters: no stray specks).
    minCount: minCountFor(formId),
  };
  return fitInside(fn(points || [], full));
}

// What the cloud Worker does, as a pure function of its messages, so Node tests and the bench run it
// without a Worker. cloud.worker.js is the thin shell around it; client.js is the main thread's side.
//
// Messages (contracts.md §7 says what may cross):
//   { type: 'init', id, manifest, buffers: { points, people, ids } }
//     → { type: 'ready', id, n }
//     The buffers are copies of the three files the main thread loaded (it keeps its own for the tooltip and the
//     detail panel). The Worker reads them again with the same checks, builds the points once and keeps them.
//   { type: 'layout', id, language, form, dims, primary, secondary, orderBy, sizeBy, seed, showArchived, hidden, mask }
//     → { type: 'positions', id, form, dims, primary, secondary, positions, anchors, guides, crowd, sizes, fold,
//         timings }
//     Runs layouts/index.js computeLayout over the points kept after both the archive filter and the source rules' `hidden`
//     mask (contracts.md §5.8: hiding photos lays the points out again, so Clusters and Calendar leave no gap).
//     `positions` is n × 3 by point index; a point left out stands where the point before it stands (it is hidden,
//     and moves with its neighbours when it comes back). `fold` is the primary axis folded the way the form folds it
//     (foldFor), with 0xFFFF for a left-out point; the page colours the stars and the legend from it. `sizes` are
//     the SIZE_BY sizes (sizes.js) the crowd values were computed with. `hidden` (optional, Uint8Array n, 1 = hidden
//     by Sources) is left out of the layout like archived photos; `mask` (optional, Uint8Array n, 1 = shown) is the
//     legend's: the crowd values count only points that are laid out and shown. `color` is still read as `primary`.
//     `language` (i18n.js) is the one the anchors and guide labels are written in; without it the last.
//   { type: 'crowd', id, mask }
//     → { type: 'crowd', id, crowd }
//     The crowd values of the last layout again, for another legend mask (null = none): the legend hides points
//     without a new layout, and a hidden point must not dim its neighbours' halos. A masked point gets 0.
//   { type: 'captions', id, captions }
//     → { type: 'captionsReady', id, count }
//     The snapshot's captions (snapshot.md §10: n strings or nulls, in point order), sent once after first paint.
//     The Worker folds them into its caption index (captionSearch.js); `count` is the number of points
//     with a caption. A new `init` drops them.
//   { type: 'captionSearch', id, query }
//     → { type: 'captionHits', id, indices }
//     The point indices whose caption holds `query`, case and accents ignored (captionSearch.js), ascending, as a
//     Uint32Array (transferred). Before `captions` it is an error.
//   Any failure → { type: 'error', id, message } (English, for the console; the page shows its own text).
//
// Fresh typed arrays in an answer (positions, crowd, sizes, fold.valueIndex, guides.lines) are listed in `transfer`;
// nothing the handler keeps is. Every answer carries the id of its request; client.js drops an answer to a request
// that a newer one replaced.
import { SIZE_BY, dimension, foldFor, form, hiddenAsArchived, layoutProblems, setDictionaries, sizeValue, summarizeFold } from '../lib/contracts.js';
import { setLanguage } from '../lib/i18n.js';
import { computeLayout, dimsFor } from '../lib/layouts/index.js';
import { buildPoints, columnsOf } from '../lib/points.js';
import { computeCrowding } from '../lib/scene/crowding.js';
import { sizesFor } from '../lib/sizes.js';
import { readSections } from '../lib/snapshot.js';
import { buildCaptionIndex, searchCaptions } from './captionSearch.js';

/** The files the Worker needs, by their key in `init.buffers`. thumbhash.bin stays on the main thread. */
export const WORKER_FILES = Object.freeze({ points: 'points.bin', people: 'people.bin', ids: 'ids.bin' });

/** The value index of a point that is not laid out (contracts.md §7, summarizeFold). */
export const LEFT_OUT = 0xffff;

const SIZE_IDS = new Set(SIZE_BY.map((s) => s.id));

const now = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());

/** An axis the layout may take: a known dimension that is not multi-valued (contracts.md §5.4). */
function axis(key, what) {
  const d = dimension(key);
  if (!d || d.multi) throw new Error(`layout: not an axis for ${what}: ${key}`);
  return d;
}

/**
 * Spreads a layout of `kept` (positions by index in `kept`) over all n points by point index. A point left out takes
 * the place of the last laid-out point before it (or the first one after it), so it never flies through the origin.
 */
function onEveryPoint(positions, kept, n) {
  const out = new Float32Array(n * 3);
  if (kept.length === n) {
    out.set(positions);
    return out;
  }
  const at = new Int32Array(n).fill(-1);
  for (let k = 0; k < kept.length; k += 1) at[kept[k].i] = k;
  let last = kept.length ? 0 : -1;
  for (let i = 0; i < n; i += 1) {
    if (at[i] >= 0) last = at[i];
    if (last < 0) continue;
    out[i * 3] = positions[last * 3];
    out[i * 3 + 1] = positions[last * 3 + 1];
    out[i * 3 + 2] = positions[last * 3 + 2];
  }
  return out;
}

/** 1 for a point that is laid out and, when there is a legend mask, shown by it. */
function shownMask(laidOut, mask) {
  if (!(mask instanceof Uint8Array) || mask.length !== laidOut.length) return laidOut;
  const out = new Uint8Array(laidOut.length);
  for (let i = 0; i < out.length; i += 1) out[i] = laidOut[i] && mask[i] ? 1 : 0;
  return out;
}

/**
 * A handler with its own snapshot state. `handle(msg)` returns `{ message, transfer }`: the answer and the buffers
 * the shell should transfer with it.
 * @returns {(msg: object) => { message: object, transfer: ArrayBuffer[] }}
 */
export function createHandler() {
  /** @type {{ n: number, points: object[], columns: object, timeline: object[] } | null} */
  let state = null;
  /** The last layout, for `crowd` requests: its positions, sizes and laid-out mask (the handler's own copies). */
  let last = null;
  /** The caption index of this snapshot (captionSearch.js), once `captions` came. */
  let captionIndex = null;

  function init(msg) {
    const { manifest, buffers } = msg;
    const n = manifest?.counts?.points;
    if (!Number.isInteger(n) || n < 1) throw new Error('init: no point count');
    const sections = {};
    for (const [key, file] of Object.entries(WORKER_FILES)) {
      if (!(buffers?.[key] instanceof ArrayBuffer)) throw new Error(`init: no ${file}`);
      sections[key] = readSections(buffers[key], manifest.files[file]);
    }
    // Before the points: valueLabel() and isMuted() read the dictionaries (contracts.md §5.3).
    setDictionaries(manifest.dictionaries);
    const points = buildPoints(manifest, sections, n);
    // The points the default filter keeps, made once: archived photos are hidden by default (DEFAULT_FILTERS).
    const timeline = points.filter((p) => !hiddenAsArchived(p, false));
    state = { n, points, columns: columnsOf(sections), timeline };
    last = null;
    captionIndex = null;
    return { message: { type: 'ready', id: msg.id, n }, transfer: [] };
  }

  function layout(msg) {
    if (!state) throw new Error('layout before init');
    // An unknown one changes nothing.
    setLanguage(msg.language);
    const formId = msg.form ?? 'meaning';
    const meta = form(formId);
    if (!meta) throw new Error(`layout: unknown form ${formId}`);
    const primary = axis(msg.primary ?? msg.color ?? meta.defaultPrimary, 'primary');
    const secondary = meta.axes.includes('secondary') && msg.secondary ? axis(msg.secondary, 'secondary') : null;
    const sizeBy = SIZE_IDS.has(msg.sizeBy) ? msg.sizeBy : 'uniform';
    const dims = dimsFor(formId, msg.dims);
    const { n, points, columns } = state;
    const base = msg.showArchived ? points : state.timeline;
    const hidden = msg.hidden instanceof Uint8Array && msg.hidden.length === n ? msg.hidden : null;
    const kept = hidden ? base.filter((p) => !hidden[p.i]) : base;

    const t0 = now();
    const result = computeLayout(formId, kept, {
      primary,
      secondary,
      orderBy: msg.orderBy,
      sizeBy,
      seed: msg.seed,
      dims,
      columns,
    });
    const problems = layoutProblems(result, kept.length);
    if (problems.length) throw new Error(`layout ${formId}: ${problems[0]}`);
    const positions = onEveryPoint(result.positions, kept, n);
    const t1 = now();
    const laidOut = new Uint8Array(n);
    for (const p of kept) laidOut[p.i] = 1;
    const values = new Float64Array(n);
    for (const p of points) values[p.i] = sizeValue(p, sizeBy);
    const sizes = sizesFor(values, sizeBy);
    const crowd = computeCrowding(positions, shownMask(laidOut, msg.mask), sizes);
    const t2 = now();
    const summary = summarizeFold(foldFor(formId, kept, primary), kept, n);
    const t3 = now();
    last = { positions: positions.slice(), sizes: sizes.slice(), laidOut };

    const transfer = [positions.buffer, crowd.buffer, sizes.buffer, summary.valueIndex.buffer];
    const guides = result.guides ?? null;
    if (guides && guides.lines instanceof Float32Array) transfer.push(guides.lines.buffer);
    return {
      message: {
        type: 'positions',
        id: msg.id,
        form: formId,
        dims,
        primary: primary.key,
        secondary: secondary ? secondary.key : null,
        positions,
        anchors: result.anchors,
        guides,
        crowd,
        sizes,
        fold: summary,
        timings: { layout: t1 - t0, crowd: t2 - t1, fold: t3 - t2 },
      },
      transfer,
    };
  }

  function crowd(msg) {
    if (!last) throw new Error('crowd before layout');
    const values = computeCrowding(last.positions, shownMask(last.laidOut, msg.mask), last.sizes);
    return { message: { type: 'crowd', id: msg.id, crowd: values }, transfer: [values.buffer] };
  }

  function captions(msg) {
    if (!state) throw new Error('captions before init');
    if (!Array.isArray(msg.captions) || msg.captions.length !== state.n) throw new Error('captions: not one per point');
    captionIndex = buildCaptionIndex(msg.captions);
    return { message: { type: 'captionsReady', id: msg.id, count: captionIndex.points.length }, transfer: [] };
  }

  function captionSearch(msg) {
    if (!captionIndex) throw new Error('captionSearch before captions');
    const indices = searchCaptions(captionIndex, typeof msg.query === 'string' ? msg.query : '');
    return { message: { type: 'captionHits', id: msg.id, indices }, transfer: [indices.buffer] };
  }

  return function handle(msg) {
    try {
      if (msg?.type === 'init') return init(msg);
      if (msg?.type === 'layout') return layout(msg);
      if (msg?.type === 'crowd') return crowd(msg);
      if (msg?.type === 'captions') return captions(msg);
      if (msg?.type === 'captionSearch') return captionSearch(msg);
      throw new Error(`unknown message ${msg?.type}`);
    } catch (err) {
      return { message: { type: 'error', id: msg?.id ?? null, message: String(err?.message ?? err) }, transfer: [] };
    }
  };
}

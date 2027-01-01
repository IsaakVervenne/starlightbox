// The main thread's side of the cloud Worker. One request at a time per kind matters: the page only
// wants the answer to its newest `layout`, so an answer to a request that a newer `layout` or `init` replaced resolves
// to null and the page ignores it ("every Worker request carries an id; an answer to an older request is dropped").
// A `crowd` answer is stale once a newer `crowd` or any newer `layout` was sent: it was computed on old positions.
// A `captionSearch` answer is stale once a newer `captionSearch` was sent (only the newest query counts).
import { language as pageLanguage } from '../lib/i18n.js';
import { WORKER_FILES } from './handler.js';

/**
 * @typedef {object} LayoutAnswer
 * @property {string} form
 * @property {2|3} dims
 * @property {string} primary
 * @property {string|null} secondary
 * @property {Float32Array} positions  n × 3
 * @property {object[]} anchors
 * @property {{ lines: Float32Array, labels: object[] } | null} guides
 * @property {Float32Array} crowd      n, 0..1
 * @property {Float32Array} sizes      n, the scene's point sizes for the layout's sizeBy
 * @property {import('../lib/contracts.js').FoldSummary} fold
 * @property {{ layout: number, crowd: number, fold: number }} timings  ms in the Worker
 */

/**
 * @typedef {object} LayoutRequest
 * @property {string} [language]        the language of the names in the scene (i18n.js); the page's own when left out
 * @property {string} [form]            a FORMS id ('meaning')
 * @property {2|3} [dims]               the form's default when left out
 * @property {string} [primary]         a dimension key (the form's default)
 * @property {string|null} [secondary]  Clusters only
 * @property {string} [orderBy]         an ORDER_BY id ('date')
 * @property {string} [sizeBy]          a SIZE_BY id ('uniform')
 * @property {number} [seed]            1
 * @property {boolean} [showArchived]   false: archived photos are left out of the layout
 * @property {Uint8Array|null} [hidden] Sources mask (1 = hidden): left out of the layout like archived photos
 * @property {Uint8Array|null} [mask]   the legend's mask (1 = shown), for the crowd values
 */

/** Starts the real Worker (Vite bundles cloud.worker.js and its imports as a module Worker). */
export function startCloudWorker() {
  return new Worker(new URL('./cloud.worker.js', import.meta.url), { type: 'module', name: 'cloud' });
}

/**
 * A client for a Worker that speaks handler.js's messages. `worker` needs `postMessage(msg, transfer)`, `onmessage`,
 * `onerror` and `terminate()`; tests pass a stand-in that runs the handler in the same thread.
 * @param {Worker} [worker]
 */
export function createCloudClient(worker = startCloudWorker()) {
  let nextId = 1;
  let latestInit = 0;
  let latestLayout = 0;
  let latestCrowd = 0;
  let latestCaptionSearch = 0;
  let closed = false;
  /** id → { kind, resolve, reject } */
  const pending = new Map();

  const failAll = (err) => {
    for (const p of pending.values()) p.reject(err);
    pending.clear();
  };

  worker.onmessage = (event) => {
    const msg = event.data;
    const p = pending.get(msg?.id);
    if (!p) return;
    pending.delete(msg.id);
    // Replaced by a newer request of its kind, or by a new snapshot: nobody wants this answer any more.
    const stale =
      msg.id < latestInit ||
      (p.kind === 'layout' && msg.id < latestLayout) ||
      (p.kind === 'crowd' && (msg.id < latestCrowd || msg.id < latestLayout)) ||
      (p.kind === 'captionSearch' && msg.id < latestCaptionSearch);
    if (stale) p.resolve(null);
    else if (msg.type === 'error') p.reject(new Error(msg.message));
    else p.resolve(msg);
  };
  // A Worker that cannot start (a script error, a failed import) fails every request it still owes.
  worker.onerror = (event) => {
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    failAll(new Error(`cloud worker failed: ${event?.message ?? 'unknown error'}`));
  };

  function request(kind, body, transfer = []) {
    if (closed) return Promise.reject(new Error('cloud worker closed'));
    const id = nextId;
    nextId += 1;
    if (kind === 'init') latestInit = id;
    if (kind === 'layout') latestLayout = id;
    if (kind === 'crowd') latestCrowd = id;
    if (kind === 'captionSearch') latestCaptionSearch = id;
    return new Promise((resolve, reject) => {
      pending.set(id, { kind, resolve, reject });
      worker.postMessage({ ...body, type: kind, id }, transfer);
    });
  }

  return {
    /**
     * Hands the Worker a snapshot. The main thread keeps its own buffers (tooltip, detail panel): each file is copied
     * and the copy transferred, which is one copy, the same as a structured clone would make.
     * @param {{ manifest: object, sections: { points: object, people: object, ids: object } }} snapshot  as
     *   snapshot.js loadSnapshot() returns it
     * @returns {Promise<{ n: number } | null>}
     */
    init({ manifest, sections }) {
      const buffers = {};
      for (const key of Object.keys(WORKER_FILES)) {
        const first = Object.values(sections[key])[0];
        buffers[key] = first.buffer.slice(0);
      }
      return request('init', { manifest, buffers }, Object.values(buffers));
    },

    /**
     * Lays the points out. Resolves to null when a newer `layout` (or `init`) was sent before this answer came.
     * The legend's mask and the source rules' hidden mask are copied, not transferred: the page keeps them.
     * @param {LayoutRequest} [opts]
     * @returns {Promise<LayoutAnswer | null>}
     */
    layout({ language = pageLanguage(), form = 'meaning', dims, primary, color, secondary = null, orderBy = 'date', sizeBy = 'uniform', seed = 1, showArchived = false, hidden = null, mask = null } = {}) {
      return request('layout', { language, form, dims, primary: primary ?? color, secondary, orderBy, sizeBy, seed, showArchived, hidden, mask });
    },

    /**
     * The crowd values of the last layout for another legend mask (null = none). Resolves to null when a newer
     * `crowd` or `layout` was sent before this answer came.
     * @param {Uint8Array | null} mask
     * @returns {Promise<{ crowd: Float32Array } | null>}
     */
    crowd(mask = null) {
      return request('crowd', { mask });
    },

    /**
     * Hands the Worker the snapshot's captions (snapshot.md §10), once per snapshot. They are copied (a
     * structured clone): the main thread keeps its own for the tooltip.
     * @param {(string | null)[]} captions
     * @returns {Promise<{ count: number } | null>}  count: points with a caption
     */
    captions(captions) {
      return request('captions', { captions });
    },

    /**
     * The point indices whose caption holds `query` (case and accents ignored), ascending. Resolves to null when a
     * newer `captionSearch` (or `init`) was sent before this answer came.
     * @param {string} query
     * @returns {Promise<{ indices: Uint32Array } | null>}
     */
    captionSearch(query) {
      return request('captionSearch', { query });
    },

    /** Stops the Worker; requests still waiting are rejected. */
    dispose() {
      closed = true;
      failAll(new Error('cloud worker closed'));
      worker.terminate();
    },
  };
}

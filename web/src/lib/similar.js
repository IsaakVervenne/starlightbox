// The detail panel's pure logic: the "Similar photos" answer as point indices, and the "Open in
// Immich" link. No React, no fetch, no module state, so similar.test.js checks both without a browser.
//
// Sources: api.md §7.2 (`immich` in `/api/current`), §10.1 (the result list; ids no snapshot has), §10.3
// (`/api/similar/{uuid}`).

/** How many neighbours "Similar photos" asks for (api.md §10.3). */
export const SIMILAR_K = 50;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/**
 * Maps an api.md §10.1 result list to this snapshot's point indices.
 *
 * - Known ids give their index, in answer order (best first).
 * - Ids this snapshot does not have (imported after the build) are counted, not shown: the page says
 *   how many, and to reload. Each id counts once.
 * - An index that is already in the list is not added or counted again. The API maps a folded exact copy's id to its
 *   winner's id (api.md §10.1), so the winner can come back for a second asset; it is one star and one result.
 * - `self` (the photo the panel shows) is left out: the API leaves it out too, this guards the mapping of a copy.
 *
 * @param {{ id: string }[]} results       api.js similar() → results
 * @param {(uuid: string) => number} indexOfId  the slot snapshot's indexOfId: the point index, or -1
 * @param {{ self?: number | null }} [opts]
 * @returns {{ indices: number[], unknown: number }}
 */
export function similarIndices(results, indexOfId, { self = null } = {}) {
  const indices = [];
  const seen = new Set();
  const unknown = new Set();
  for (const r of results) {
    const id = String(r.id).toLowerCase();
    const i = indexOfId(id);
    if (!Number.isInteger(i) || i < 0) {
      unknown.add(id);
      continue;
    }
    if (i === self || seen.has(i)) continue;
    seen.add(i);
    indices.push(i);
  }
  return { indices, unknown: unknown.size };
}

/**
 * The "Open in Immich" link of an asset: exactly `<immich>/photos/<uuid>` (api.md §7.2), in a new tab, with no
 * referrer and no opener. `no-referrer` keeps Starlightbox's URLs out of Immich's logs (api.md §1 sends the same as a
 * header); `noopener` keeps the Immich tab from reaching back into this one.
 *
 * Null when the link cannot be made safely: `immich` is not an http(s) URL (a `javascript:` value from a broken
 * config must never become a link), or `uuid` is not a canonical asset id.
 *
 * @param {string} immich  `immich` from `/api/current`, without a trailing slash
 * @param {string} uuid    the asset's canonical lower-case UUID
 * @returns {{ href: string, target: '_blank', rel: 'noreferrer noopener' } | null}
 */
export function immichLink(immich, uuid) {
  if (typeof immich !== 'string' || typeof uuid !== 'string' || !UUID.test(uuid)) return null;
  let base;
  try {
    base = new URL(immich);
  } catch {
    return null;
  }
  if (base.protocol !== 'http:' && base.protocol !== 'https:') return null;
  // api.md §7.2 promises no trailing slash; one from a hand-edited setting would give `//photos`.
  return { href: `${immich.replace(/\/+$/, '')}/photos/${uuid}`, target: '_blank', rel: 'noreferrer noopener' };
}

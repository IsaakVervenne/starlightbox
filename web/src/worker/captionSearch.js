// Caption search: a case- and accent-insensitive substring match over the snapshot's captions
// (snapshot.md §10), run in the cloud Worker. Pure, so Node tests and the bench run it as is.
//
// How it stays fast at 50k captions (≤ 30 ms, scripts/bench/search.bench.js): the captions are folded once into one
// long string with a separator between them, so a query is a loop of the engine's native `indexOf` over that string,
// not 50k separate calls. A hit is mapped back to its caption by a binary search over the start offsets, and the scan
// then jumps to the next caption, so a caption that holds the query twice counts once.

// Between two captions in the folded text. A query is folded the same way and loses this character, so a match can
// never run from one caption into the next.
const SEP = '\u0000';

/**
 * Folds a text for matching: accents off (NFD, then the combining marks dropped), lower case, every run of white
 * space one space, trimmed. "Café  Zée" and "cafe zee" fold to the same text. Letters without a decomposition (ø, æ,
 * ß) stay as they are.
 * @param {string} text
 * @returns {string}
 */
export function foldText(text) {
  return String(text)
    .normalize('NFD')
    .replace(/\p{M}+/gu, '')
    .toLowerCase()
    .replaceAll(SEP, ' ')
    .replace(/\s+/gu, ' ')
    .trim();
}

/**
 * @typedef {object} CaptionIndex
 * @property {string} text        the folded captions, each followed by SEP
 * @property {Int32Array} starts  where each caption with text starts in `text`, ascending
 * @property {Uint32Array} points the point index of each of those captions
 * @property {number} n           the snapshot's point count
 */

/**
 * Builds the index once per snapshot. `captions[i]` is the caption of point i or null (snapshot.md §10); a point
 * without a caption is not in the index, so it can never match.
 * @param {(string | null)[]} captions
 * @returns {CaptionIndex}
 */
export function buildCaptionIndex(captions) {
  if (!Array.isArray(captions)) throw new TypeError('captions: not an array');
  const parts = [];
  const starts = [];
  const points = [];
  let at = 0;
  for (let i = 0; i < captions.length; i += 1) {
    const c = captions[i];
    if (typeof c !== 'string') continue;
    const folded = foldText(c);
    if (folded === '') continue;
    starts.push(at);
    points.push(i);
    parts.push(folded, SEP);
    at += folded.length + 1;
  }
  return { text: parts.join(''), starts: Int32Array.from(starts), points: Uint32Array.from(points), n: captions.length };
}

/** The position in `starts` of the caption that holds offset `pos` (the last start ≤ pos). */
function captionAt(starts, pos) {
  let lo = 0;
  let hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= pos) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

/**
 * The point indices whose caption holds `query` (folded the same way), ascending. An empty query matches nothing.
 * @param {CaptionIndex} index
 * @param {string} query
 * @returns {Uint32Array}
 */
export function searchCaptions(index, query) {
  const q = foldText(query);
  if (q === '' || index.starts.length === 0) return new Uint32Array(0);
  const { text, starts, points } = index;
  const hits = [];
  let from = 0;
  for (;;) {
    const pos = text.indexOf(q, from);
    if (pos < 0) break;
    const k = captionAt(starts, pos);
    hits.push(points[k]);
    // Past this caption: the next one starts right after its separator.
    from = k + 1 < starts.length ? starts[k + 1] : text.length;
  }
  return Uint32Array.from(hits);
}

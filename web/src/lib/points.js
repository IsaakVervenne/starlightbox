// The light points (contracts.md §3): one plain object per snapshot point, built once per snapshot from the typed
// arrays of points.bin, people.bin and ids.bin, by the rules of contracts.md §3.1. The Worker owns them (§7); the
// main thread never gets Point objects.
//
// Interning (§3.1): the calendar strings are computed once per distinct day and shared, every dictionary key is the
// one string the manifest's dictionary holds, and every point without people shares one frozen empty array. Tens of thousands of
// photos span a few thousand days, so the strings cost little next to the objects themselves.
import { NO_CAMERA, NO_CONSTELLATION, NO_COUNTRY, NO_PERSON, NO_PLACE } from './contracts.js';

const DAY_MS = 86_400_000;
const NONE = 0xffff;

/** The `people` of every point without people (contracts.md §3: "a shared frozen [] when none"). */
export const NO_PEOPLE = Object.freeze([]);

/** Flag bits of points.bin (snapshot.md §5). Bits 5–7 are reserved; readers ignore them. */
export const FLAGS = Object.freeze({ video: 0x01, favourite: 0x02, gps: 0x04, duplicate: 0x08, archived: 0x10 });

const HEX = Array.from({ length: 256 }, (_, b) => b.toString(16).padStart(2, '0'));

/** The canonical lower-case UUID of row `i` of the `ids` section (16 bytes in written order, snapshot.md §7). */
function uuid(ids, i) {
  const o = i * 16;
  const h = (k) => HEX[ids[o + k]];
  return (
    `${h(0)}${h(1)}${h(2)}${h(3)}-${h(4)}${h(5)}-${h(6)}${h(7)}-${h(8)}${h(9)}-` +
    `${h(10)}${h(11)}${h(12)}${h(13)}${h(14)}${h(15)}`
  );
}

const pad2 = (v) => (v < 10 ? `0${v}` : String(v));

/** The calendar fields of a day number, one object per distinct day (its strings are shared by every point). */
function dayFields(cache, day) {
  let f = cache.get(day);
  if (!f) {
    const d = new Date(day * DAY_MS);
    const year = String(d.getUTCFullYear()).padStart(4, '0');
    const month = `${year}-${pad2(d.getUTCMonth() + 1)}`;
    const dayOfMonth = d.getUTCDate();
    f = { year, month, ymd: `${month}-${pad2(dayOfMonth)}`, dayOfMonth };
    cache.set(day, f);
  }
  return f;
}

/**
 * The keys of one dictionary, in index order. A key is the manifest's own string, so tens of thousands of points share one string per
 * entry.
 */
const keysOf = (list) => (Array.isArray(list) ? list.map((e) => e.key) : []);

/** dict[v] for a Uint16 column value, `none` for 0xFFFF. An index past the dictionary is a broken snapshot. */
function lookup(keys, v, none, column) {
  if (v === NONE) return none;
  const key = keys[v];
  // English and without the value: for the console only (AGENTS.md, Limits).
  if (key === undefined) throw new Error(`${column}: dictionary index out of range`);
  return key;
}

/**
 * Builds every Point of a snapshot (contracts.md §3.1).
 * @param {{ dictionaries: object }} manifest  the snapshot's manifest (its dictionaries are read)
 * @param {{ points: Record<string, ArrayBufferView>, people: { offsets: Uint32Array, indices: Uint16Array },
 *   ids: { ids: Uint8Array } }} sections  the typed-array views of points.bin, people.bin and ids.bin by section
 *   name, as snapshot.js readSections() returns them
 * @param {number} n  the snapshot's point count
 * @returns {import('./contracts.js').Point[]}
 */
export function buildPoints(manifest, sections, n) {
  const d = manifest.dictionaries || {};
  const constellations = keysOf(d.constellations);
  const people = keysOf(d.people);
  const cities = keysOf(d.cities);
  const countries = keysOf(d.countries);
  const cameras = keysOf(d.cameras);
  const col = sections.points;
  const { offsets, indices } = sections.people;
  const ids = sections.ids.ids;

  let minDay = Infinity;
  let maxDay = -Infinity;
  for (let i = 0; i < n; i += 1) {
    const day = col.date[i];
    if (day < minDay) minDay = day;
    if (day > maxDay) maxDay = day;
  }
  const minMs = minDay * DAY_MS;
  const span = (maxDay - minDay) * DAY_MS;

  const days = new Map();
  const out = new Array(n);
  for (let i = 0; i < n; i += 1) {
    const day = col.date[i];
    const date = day * DAY_MS;
    const cal = dayFields(days, day);
    const flags = col.flags[i];
    const a = offsets[i];
    const b = offsets[i + 1];
    let who = NO_PEOPLE;
    if (b > a) {
      who = new Array(b - a);
      for (let k = a; k < b; k += 1) who[k - a] = lookup(people, indices[k], NO_PERSON, 'people');
    }
    // Every field in one literal, in the order of the typedef, so all points share one hidden class.
    out[i] = {
      i,
      id: uuid(ids, i),
      date,
      t: span > 0 ? (date - minMs) / span : 0.5,
      ymd: cal.ymd,
      month: cal.month,
      year: cal.year,
      weekday: (((day + 3) % 7) + 7) % 7,
      dayOfMonth: cal.dayOfMonth,
      constellation: lookup(constellations, col.constellation[i], NO_CONSTELLATION, 'constellation'),
      strength: col.strength[i] / 255,
      primaryPerson: lookup(people, col.primaryPerson[i], NO_PERSON, 'primaryPerson'),
      people: who,
      city: lookup(cities, col.city[i], NO_PLACE, 'city'),
      country: lookup(countries, col.country[i], NO_COUNTRY, 'country'),
      camera: lookup(cameras, col.camera[i], NO_CAMERA, 'camera'),
      isVideo: (flags & FLAGS.video) !== 0,
      favourite: (flags & FLAGS.favourite) !== 0,
      archived: (flags & FLAGS.archived) !== 0,
      hasGps: (flags & FLAGS.gps) !== 0,
      inDuplicateGroup: (flags & FLAGS.duplicate) !== 0,
      copies: Math.max(1, col.copies[i]),
    };
  }
  return out;
}

/**
 * The coordinate columns a layout reads by `p.i` (contracts.md §6.1): the points.bin views as they are, no copy.
 * @returns {import('./contracts.js').Columns}
 */
export function columnsOf(sections) {
  const { umap2, umap3, lat, lon } = sections.points;
  return { umap2, umap3, lat, lon };
}

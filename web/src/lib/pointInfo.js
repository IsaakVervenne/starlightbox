// The text fields of one point, read from the snapshot's sections and the manifest's dictionaries by point index:
// the hover card shows them, and the detail panel imports the same functions, so both say the
// same thing about a photo. Pure: no React, no fetch; the texts are those of i18n.js.
//
// Sources: snapshot.md §5 (`date`, `city`, `country`, `copies`, `flags`), §6 (`people.bin`), §4.3 (dictionaries) and
// §10 (captions).
import { localized, t } from './i18n.js';

/** A `uint16` dictionary column's "none" (snapshot.md §3). */
export const NONE = 0xffff;
/** The bits of the `flags` column (snapshot.md §5). */
export const FLAG = Object.freeze({ VIDEO: 0x01, FAVOURITE: 0x02, GPS: 0x04, DUPLICATE: 0x08, ARCHIVED: 0x10 });
/** `copies` is capped here: the point stands for this many stars or more (snapshot.md §5). */
export const COPIES_CAP = 255;
/** At most this many people are named; the rest are counted ("and 3 others"). */
export const MAX_PEOPLE = 5;

const DAY_MS = 86_400_000;
// timeZone UTC: the column is the local calendar day already (snapshot.md §5), so no zone may shift it by a day.
const dateFormat = localized(
  (l) =>
    new Intl.DateTimeFormat(l, {
      weekday: 'long',
      day: 'numeric',
      month: 'long',
      year: 'numeric',
      timeZone: 'UTC',
    }),
);
const listFormat = localized((l) => new Intl.ListFormat(l, { style: 'long', type: 'conjunction' }));

/**
 * The capture day of a `date` column value (days since 1970-01-01, negative before 1970) in words:
 * "Saturday, March 14, 2015".
 */
export function dateText(day) {
  return dateFormat().format(day * DAY_MS);
}

/** A dictionary entry's name, or null for `NONE`, an index past the dictionary, or an entry without a name. */
function nameIn(list, v) {
  if (v === NONE || !list || v >= list.length) return null;
  const name = list[v]?.name;
  return typeof name === 'string' && name !== '' ? name : null;
}

/** "City, Country", the one that is known, or null when the point has no place. */
export function placeText(dicts, city, country) {
  const parts = [nameIn(dicts?.cities, city), nameIn(dicts?.countries, country)].filter((s) => s !== null);
  return parts.length ? parts.join(', ') : null;
}

/** Every person of point `i`, in people.bin order (largest face first): their name, or null for an unnamed one. */
export function peopleNames(people, dicts, i) {
  const { offsets, indices } = people;
  const out = [];
  for (let k = offsets[i]; k < offsets[i + 1]; k += 1) out.push(nameIn(dicts?.people, indices[k]));
  return out;
}

/**
 * The people as one line: named people in their order, then the unnamed ones ("Unnamed person", or "2 unnamed
 * people" for several, so the line does not repeat itself), at most `max` entries and "and n others" for the
 * people left out. Null when the point has no people.
 */
export function peopleText(names, max = MAX_PEOPLE) {
  const named = names.filter((s) => s !== null);
  const unnamed = names.length - named.length;
  const entries = named.map((name) => ({ text: name, people: 1 }));
  if (unnamed > 0) entries.push({ text: t('value.unnamedPerson', { n: unnamed }), people: unnamed });
  if (entries.length === 0) return null;
  if (entries.length <= max) return listFormat().format(entries.map((e) => e.text));
  const shown = entries.slice(0, max);
  const more = names.length - shown.reduce((sum, e) => sum + e.people, 0);
  return listFormat().format([...shown.map((e) => e.text), t('point.others', { n: more })]);
}

/** The exact-copies badge text for a `copies` value, or null for a point that stands for itself only. */
export function copiesText(copies) {
  if (!(copies > 1)) return null;
  return copies >= COPIES_CAP ? t('point.copiesOrMore', { n: COPIES_CAP }) : t('point.copies', { n: copies });
}

/**
 * The badges of a point, in a fixed order: video, favourite, archived, exact copies.
 * @returns {{ key: 'video'|'favourite'|'archived'|'copies', text: string }[]}
 */
export function badgesOf(flags, copies) {
  const out = [];
  if (flags & FLAG.VIDEO) out.push({ key: 'video', text: t('value.mediaType.video') });
  if (flags & FLAG.FAVOURITE) out.push({ key: 'favourite', text: t('point.favourite') });
  if (flags & FLAG.ARCHIVED) out.push({ key: 'archived', text: t('point.archived') });
  const c = copiesText(copies);
  if (c) out.push({ key: 'copies', text: c });
  return out;
}

/**
 * Everything a card says about point `i`.
 *
 * `caption` is the caption string, null when the photo has none (snapshot.md §10), or undefined while `captions` (the
 * array of snapshot.js loadCaptions) is not loaded yet; the caller shows "Loading caption…" for undefined only.
 *
 * @param {{ manifest: { dictionaries: object }, sections: { points: object, people: object } }} snapshot
 * @param {number} i
 * @param {(string|null)[] | null} [captions]
 * @returns {{ caption: string|null|undefined, date: string, place: string|null, people: string|null,
 *   badges: { key: string, text: string }[] }}
 */
export function pointInfo(snapshot, i, captions = null) {
  const dicts = snapshot.manifest?.dictionaries;
  const { points, people } = snapshot.sections;
  const caption = Array.isArray(captions) ? (typeof captions[i] === 'string' ? captions[i] : null) : undefined;
  return {
    caption,
    date: dateText(points.date[i]),
    place: placeText(dicts, points.city[i], points.country[i]),
    people: peopleText(peopleNames(people, dicts, i)),
    badges: badgesOf(points.flags[i], points.copies[i]),
  };
}

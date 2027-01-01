# `contracts.js` interface (v1)

`web/src/lib/contracts.js` is the module that every unit of the web app imports for points, dimensions, folding, labels
and forms: the Worker that builds the points, the layouts, the scene, and the page with its panel and legend. This file
says what it promises, so that a layout or a form can be added without reading all of them. It is the contract: a change
to it is a PR that changes this file first.

Out of scope: the snapshot bytes ([`snapshot.md`](snapshot.md)), the HTTP routes ([`api.md`](api.md)) and the scene.

## Contents

1. [Who imports what](#1-who-imports-what)
2. [Conventions](#2-conventions)
3. [The light point](#3-the-light-point)
4. [Dimensions](#4-dimensions)
5. [Exports](#5-exports)
6. [Types](#6-types)
7. [Across the Worker boundary](#7-across-the-worker-boundary)
8. [What this needs from the snapshot format](#8-what-this-needs-from-the-snapshot-format)
9. [Where the code comes from](#9-where-the-code-comes-from)
10. [Settled points](#10-settled-points)

## 1. Who imports what

| File | From `contracts.js` |
|---|---|
| `layouts/common.js` | `fold`, `dimension`, `valueLabel`, `pointOrder`, `LAYOUT_RADIUS`, `DEFAULT_TOP_N` |
| `layouts/clusters.js` | `fold`, `valueLabel`, `pointOrder`, `isMuted`, `OTHER`, `LAYOUT_RADIUS`, `DEFAULT_TOP_N` |
| `layouts/calendar.js`, `layouts/map.js` | `pointOrder` |
| `layouts/meaning.js` | `NO_CONSTELLATION`, `fold`, `valueLabel` |
| `layouts/index.js` (`computeLayout`, the one call the page makes) | `FORMS`, `form`, `dimension`, `topNFor`, `minCountFor` |
| `scene/scene.js` | `LAYOUT_RADIUS`, `isMuted` |

Which fields of a point the layouts read, besides what `fold` and `pointOrder` read through a dimension:

| Field | Read by | What for |
|---|---|---|
| `i` | `common.js` `pointRng` (fallback key), `pointOrder`; `meaning.js` and `map.js` for `columns` (§6.1) | stable tie-break, coordinates |
| `id` | `common.js` `pointRng` | per-point jitter seed |
| `date` | `common.js` `timeScale` | time scale; Clusters' depth by median date |
| `t` | `common.js` `timeScale` (fallback) | 0..1 position in time |
| `year`, `month` | `calendar.js` | year row, month cell |
| `ymd` | `calendar.js` | day key |
| `weekday`, `dayOfMonth` | `calendar.js` | slot in the month page |

## 2. Conventions

- **One import.** `contracts.js` imports only our own `web/src/lib/i18n.js`, which imports only the dictionaries;
  `random.js` and `palette.js` stay separate modules.
- **Text in two languages.** The web app is in English and Dutch. Every text a person reads is a key in
  `web/src/lib/i18n/en.js` and `nl.js`, read with `t(key, values)`; the tables below give the English text. `label`
  fields are **getters**: they give the text in the language on screen now, so read a label when you show it and never
  keep it. A key missing in one language reads as the English text and fails a test. A third language is one new file
  next to `nl.js` plus its line in `LANGUAGES`.
- **The locale follows the language.** `Intl` (weekdays, months, numbers) uses `locale()` of `i18n.js`: `en-US` or
  `nl`. A formatter is made with `localized()`, never at import.
- **Which language.** The choice in Settings ("General"), else the first of the browser's languages there is, else
  English. The page sets it with `setLanguage()`; the Worker is a module world of its own and gets it with every layout
  request (§7). Values, ids, keys and the state in the URL never depend on it.
- **Values are stable string keys.** A dimension value is a plain string: a map key, a colour seed (`palette.js`
  `colorFor`) and a layout seed (`clusters.js` hashes it). It must not change between snapshots for the same thing, or
  colours and cluster positions jump on every rebuild. So a value is never a dictionary *index* (an index changes when a
  snapshot adds a person or a city); it is the dictionary entry's stable `key` (§8). What a person reads is
  `valueLabel(dim, value)`.
- **Sentinel values are English keys** in parentheses (`'(no person)'`); `valueLabel` gives the text. They sort last in
  a legend and take the muted colour (`isMuted`).
- **Dates are calendar days.** A photo's date is the day of Immich's `localDateTime` (the wall-clock time where the
  photo was taken, stored by Immich as if it were UTC). The point carries it as UTC midnight of that day, so every
  calendar field comes from `getUTC*` arithmetic and no time zone applies. With a time zone of the server or the
  browser, photos taken abroad would land on the wrong day.
- **Pure.** The module has no DOM and no three.js, so it runs in the Worker and on the main thread. Its one piece of
  state is the label dictionaries (§5.3).

## 3. The light point

The snapshot arrives as typed arrays, and the Worker builds one `Point` per snapshot point, once per snapshot, and keeps
them. A layout gets an array of them: all points, or the subset a layout-changing filter leaves.

What stays out of `Point`: coordinates (2D, 3D, lat/lon), aspect ratio, thumb version, thumbhash, caption and UUID
bytes. Layouts that need coordinates read them from `LayoutOptions.columns` by `p.i` (§6.1); the tooltip and the
quads read the rest by point index. *Why:* those fields are numbers that the typed arrays already hold. Copying them
into tens of thousands of objects doubles their memory and buys nothing.

```js
/**
 * One photo (or one star for a group of exact copies), built by the Worker from the snapshot columns.
 * @typedef {object} Point
 * @property {number} i              point index in the snapshot (api.md §1: the order of ids.bin)
 * @property {string} id             the asset UUID, canonical lower case (from ids.bin)
 * @property {number} date           ms since the epoch: UTC midnight of the photo's local calendar day
 * @property {number} t              0..1, `date` between the first and the last date of the snapshot (0.5 when equal)
 * @property {string} ymd            'YYYY-MM-DD'
 * @property {string} month          'YYYY-MM'
 * @property {string} year           'YYYY'
 * @property {number} weekday        0..6, Monday = 0
 * @property {number} dayOfMonth     1..31
 * @property {string} constellation  the constellation's key, or NO_CONSTELLATION (HDBSCAN noise)
 * @property {number} strength       0..1, how strongly the point belongs to a constellation (snapshot.md §11.3)
 * @property {string} primaryPerson  the primary person's key, or NO_PERSON
 * @property {string[]} people       every person's key, in people.bin order; a shared frozen [] when none
 * @property {string} city           key, or NO_PLACE
 * @property {string} country        key, or NO_COUNTRY
 * @property {string} camera         key, or NO_CAMERA
 * @property {boolean} isVideo
 * @property {boolean} favourite
 * @property {boolean} archived
 * @property {boolean} hasGps
 * @property {boolean} inDuplicateGroup  Immich's duplicateId is set (a flag only)
 * @property {number} copies         ≥ 1: how many exact copies this star stands for (1 = no copy)
 */
```

`date` is a number, not a `Date`: tens of thousands of `Date` objects are heap for nothing.

### 3.1 How the Worker builds a point

Per point index `i`. Column names, dtypes, offsets and bits are those of [`snapshot.md`](snapshot.md) §5–§7:

| Field | From | Rule |
|---|---|---|
| `i` | position | `i` |
| `id` | `ids.bin` | 16 bytes → canonical UUID string |
| `date` | Int32 date (days) | `day × 86 400 000` |
| `t` | `date` | `(date − min) / (max − min)` over the whole snapshot, `0.5` when `max = min` |
| `ymd`, `month`, `year`, `dayOfMonth` | `date` | `getUTCFullYear/Month/Date` of `new Date(date)`, zero-padded |
| `weekday` | Int32 date | `((day + 3) % 7 + 7) % 7` (1 January 1970 was a Thursday; Monday = 0) |
| `constellation` | Uint16 constellation | `0xFFFF` → `NO_CONSTELLATION`, else `dict.constellations[v].key` |
| `strength` | Uint8 `strength` | `v / 255` (snapshot.md §11.3; what it measures is the manifest's `strength.source`) |
| `primaryPerson` | Uint16 primary person | `0xFFFF` → `NO_PERSON`, else `dict.people[v].key` |
| `people` | `people.bin` CSR | `indices[offsets[i] .. offsets[i+1])` → `dict.people[v].key` |
| `city`, `country`, `camera` | Uint16 columns | `0xFFFF` → sentinel, else `dict.<name>[v].key` |
| `isVideo`, `favourite`, `hasGps`, `inDuplicateGroup`, `archived` | Uint8 flags | bits 0, 1, 2, 3, 4 (masks `0x01`, `0x02`, `0x04`, `0x08`, `0x10`) |
| `copies` | Uint8 copy count | as is, at least 1 (255 means "255 or more") |

**Interning.** The Worker computes the calendar fields once per distinct day and shares the strings: a library of tens
of thousands of photos spans a few thousand days, so the points share a few thousand `ymd` strings and a few hundred
`month` strings. Dictionary keys are shared the same way (one string per dictionary entry). Points without people share
one frozen empty array.

## 4. Dimensions

A dimension is a way to group points. Every dimension below maps to a snapshot column, or is marked *derived* when it is
computed from one.

| `key` | `label` | Value | Snapshot column | Flags | "Nothing" value |
|---|---|---|---|---|---|
| `constellation` | Constellation | constellation key | `points.bin` Uint16 constellation (`0xFFFF` = noise); `manifest.json` constellations | `fold: false` | `NO_CONSTELLATION` |
| `primaryPerson` | Main person | person key | `points.bin` Uint16 primary person; manifest people | | `NO_PERSON` |
| `person` | People | person keys (several) | `people.bin` CSR; manifest people | `multi: true` | `NO_PERSON` |
| `city` | City | city key | `points.bin` Uint16 city; manifest cities | | `NO_PLACE` |
| `country` | Country | country key | `points.bin` Uint16 country; manifest countries | | `NO_COUNTRY` |
| `camera` | Camera | camera key | `points.bin` Uint16 camera; manifest cameras | | `NO_CAMERA` |
| `year` | Year | `'YYYY'` | *derived* from Int32 date | `ordered`, `time` | none |
| `month` | Month | `'YYYY-MM'` | *derived* from Int32 date | `ordered`, `time` | none |
| `weekday` | Weekday | `'0'`..`'6'`, Monday = `'0'` | *derived* from Int32 date | `ordered`, `time` | none |
| `mediaType` | Type | `'photo'`, `'video'` | Uint8 flags: video | `ordered` | none |
| `favourite` | Favorite | `'yes'`, `'no'` | Uint8 flags: favourite | `ordered` | none |
| `archived` | Archive | `'no'`, `'yes'` | Uint8 flags: archived | `ordered` | none |
| `gps` | Location | `'yes'`, `'no'` | Uint8 flags: GPS | `ordered` | none |
| `copies` | Copies | `'single'`, `'similar'`, `'exact'` | *derived* from Uint8 copy count and Uint8 flags: in a duplicate group | `ordered` | none |

Notes per dimension:

- **`constellation`** is never folded (`fold: false`, §5.4). *Why:* a large library has more than a hundred
  constellations, and *Meaning* names each one as a nebula. Folding to the top 24 would grey out most of the named ones.
  So its legend is long; it scrolls and can be searched.
- **`person`** is multi-valued: a photo can show several people. A point has one position, so `person` cannot be a
  layout axis; `fold` throws on it and `availableDimensions` never returns it, so no axis picker offers it. It serves
  the legend filters ("only photos with this person"): a point matches when any of its `people` matches. `valuesOf`
  returns `p.people`, or `[NO_PERSON]` when it is empty, so "no person" can be filtered too. Grouping by person is
  `primaryPerson`.
- **`city`, `country`.** A photo without GPS, or with GPS but no place from Immich's reverse geocoding, gets the
  sentinel.
- **Ordered dimensions** are never folded and keep their natural order. The flag dimensions are ordered too, with the
  value order in the table, so their legend and colours do not swap when the counts change.
- **`copies`** takes `'exact'` when `copies > 1` (this star stands for several identical files), else `'similar'` when
  `inDuplicateGroup` (Immich's looser duplicate group), else `'single'`. `'exact'` wins when both hold. There is no
  grouping per duplicate group: the snapshot has a flag and no group id, and thousands of small groups would make no
  readable axis.

The `Dimension` type:

```js
/**
 * @typedef {object} Dimension
 * @property {string} key
 * @property {string} label            a getter: the text in the language on screen
 * @property {(p: Point) => string} [valueOf]      every dimension but a multi one
 * @property {(p: Point) => string[]} [valuesOf]   multi dimensions only
 * @property {boolean} [multi]         several values per point: a filter, never an axis
 * @property {boolean} [ordered]       natural order (time, flags): never folded
 * @property {(a: string, b: string) => number} [order]
 * @property {boolean} [time]          a calendar dimension
 * @property {false} [fold]            never folded, though ranked by count (constellation)
 */
```

## 5. Exports

### 5.1 Fixed values

| Export | Signature | What it is |
|---|---|---|
| `OTHER` | `'Other'` | the catch-all of `fold()`; label "Other" |
| `NO_CONSTELLATION` | `'(no constellation)'` | HDBSCAN noise; label "No constellation" |
| `NO_PERSON` | `'(no person)'` | no visible face of a visible person; label "Nobody recognized" |
| `NO_PLACE` | `'(no place)'` | no city; label "No place" |
| `NO_COUNTRY` | `'(no country)'` | no country; label "No country" |
| `NO_CAMERA` | `'(no camera)'` | no make or model in the EXIF data; label "Unknown camera" |
| `SENTINELS` | `Set<string>` | the six above: the values that mean "nothing" or "the rest" |
| `isMuted` | `(value: string) => boolean` | a sentinel, or a constellation key the manifest marks `muted` (§10 point 1): legend last, muted colour |
| `LAYOUT_RADIUS` | `100` | layouts fit in a sphere of about this radius (world units); `scene.js` tunes its camera and sprite sizes to it |
| `DEFAULT_TOP_N` | `24` | values `fold()` keeps before `OTHER` |

### 5.2 `dimension`, `DIMENSIONS`, `availableDimensions`

- `DIMENSIONS: Dimension[]`, the table of §4 in that order.
- `dimension(keyOrDim: string | Dimension) => Dimension | undefined`: the Dimension for a key, or the Dimension passed
  through; `undefined` for an unknown key.
- `availableDimensions(meta: { hasPeople: boolean }, { showArchived: boolean }) => Dimension[]`: the axis dimensions
  only, so never a `multi` one (`person`): the page builds its axis pickers and checks the axes in the URL against this
  list, and `fold` throws on `person`. It also drops `primaryPerson` when the snapshot has no people, and `archived`
  while archived photos are hidden (it would have one value). The person filter reads `dimension('person')` directly.

### 5.3 `setDictionaries`

`setDictionaries(dicts: { constellations, people, cities, countries, cameras }) => void`. Each list holds
`{ key: string, name: string | null }` in dictionary index order: the manifest's `dictionaries` (snapshot.md §4.3;
constellation entries carry more fields, of which `setDictionaries` also keeps `muted`, §10 point 1). The
Worker calls it before it builds the points; the main thread calls it before it shows any label. Both call it again
on a snapshot change. *Why module state:* a value is a stable key and its name lives in the manifest, and with the names
kept here every caller can use `valueLabel(dim, value)` without passing them along.

### 5.4 `fold`

```js
fold(points: Point[], dimOrKey: string | Dimension, topN = DEFAULT_TOP_N, other = OTHER, { minCount = 1 } = {}) => Folded
```

Legend, colours and layouts all use the folded values.

- An unordered dimension is ranked by count, then by the value text, with the muted values (`isMuted`) after the real
  ones. It keeps the top `topN` and folds the rest into `OTHER`. A value with fewer than `minCount` points also goes to
  `OTHER`, unless no value reaches `minCount`.
- An ordered dimension is never folded and keeps its natural order.
- `dim.fold === false` (`constellation`): ranked like an unordered dimension but never folded; `topN` and `minCount` are
  ignored.
- `dim.multi` (`person`) throws `Error('Not an axis: person')`, and an unknown dimension throws too. Those messages are
  for the console, never shown.

### 5.5 `valueLabel`

`valueLabel(dimOrKey: string | Dimension, value: string) => string`: the text a person reads for a value, in the
language on screen (§2). In this order:

| Value | Label |
|---|---|
| a sentinel | the text of §5.1 |
| `mediaType` | `photo` "Photo", `video` "Video" |
| `favourite` | `yes` "Favorite", `no` "Not a favorite" |
| `archived` | `no` "Timeline", `yes` "Archive" |
| `gps` | `yes` "With location", `no` "No location" |
| `copies` | `single` "No copies", `similar` "In an Immich duplicate group", `exact` "Exact copies merged" |
| `weekday` | `Intl.DateTimeFormat(locale(), { weekday: 'long', timeZone: 'UTC' })` of 2024-01-(n+1) |
| `month` | `Intl.DateTimeFormat(locale(), { month: 'short', year: 'numeric', timeZone: 'UTC' })` |
| `year` | the value |
| `constellation` | the dictionary `name` (English); without a name: "Constellation " plus the number in its key (`k:17` → "Constellation 17") |
| `primaryPerson`, `person` | the dictionary `name`; without a name: "Unnamed person" |
| `city`, `country`, `camera` | the dictionary `name` |
| anything else (an unknown key) | the value itself |

### 5.6 `pointOrder` and `ORDER_BY`

`pointOrder(orderBy: string, seed = 1) => (a: Point, b: Point) => number`: how points are ordered inside a cluster, a
calendar day or a line.

| `ORDER_BY` id | Label | Comparator |
|---|---|---|
| `date` | Date | `a.date − b.date \|\| a.i − b.i` |
| `strength` | Fit with constellation | `b.strength − a.strength \|\| a.i − b.i`: in a Clusters ball the most typical photos sit in the middle |
| `random` | Random | a stable shuffle from the seed: `imul((i + 1) ^ seed, 0x9e3779b1) >>> 0`, then `a.i − b.i` |

`date` compares `date` rather than `i` because this spec does not require the snapshot to be in date order. A day has
one `date`, so photos of the same day tie and keep their point order; the snapshot sorts points by capture time
(snapshot.md §1), so that tie order is the time of day. An unknown id compares as `date`.

### 5.7 Forms: `FORMS`, `form`, `topNFor`, `minCountFor` and the page's helpers

`FORMS: FormMeta[]` lists the forms:

| `id` | `label` | `axes` | `axisLabels` | 2D / 3D | `defaultDims` | `defaultPrimary` | `defaultSecondary` | `minCount` | `shortcut` |
|---|---|---|---|---|---|---|---|---|---|
| `meaning` | Meaning | primary | Color by | yes / yes | 3 | `constellation` | | | `1` |
| `clusters` | Clusters | primary, secondary | Clusters by, Then by | yes / yes | 3 | `primaryPerson` | none | 3 | `2` |
| `calendar` | Calendar | primary | Color by | yes / yes | 2 | `constellation` | | | `3` |
| `map` | Map | primary | Color by | yes / no | 2 | `constellation` | | | `4` |

- *Meaning* is the opening form and gets `1`: it is the view the app exists for.
- *Clusters* groups by `primaryPerson` by default. When `NO_PERSON` ("Nobody recognized") holds more than 30 % of the
  visible points, the default axis switches to `constellation` (`cloudState.js`). This changes only the default; an axis
  the person picked stays.
- Clusters has `minCount: 3`, so there are no stray specks.
- Every colour axis defaults to `constellation`, so a photo keeps its colour when somebody switches between *Meaning*,
  *Calendar* and *Map*.
- *Map* is 2D only (an equirectangular map).
- The texts of a `FormMeta` (`label`, `axisLabels`, `axisLabels2D`, `hint`, `hint2D`) are getters (§2). No form sets
  `maxValues` now.

Functions:

- `form(id: string) => FormMeta | undefined`.
- `topNFor(formId: string, topN = DEFAULT_TOP_N) => number`: `topN` (or `DEFAULT_TOP_N` when it is not a number),
  but never more than the form's `maxValues`.
- `minCountFor(formId: string) => number`: the form's `minCount`, else 1.
- `foldFor(formId, points, dimOrKey, topN = DEFAULT_TOP_N) => Folded`: the primary axis folded as the form folds it;
  the page's legend and colours use it.
- `axisLabelsFor(formId, dims) => string[]` and `hintFor(formId, dims) => string`: the 2D text when the form has one.
- `formForShortcut(key: string) => FormMeta | undefined`.

### 5.8 Size, filters and the layout check

The page uses these; the layouts do not.

- `SIZE_BY` and `sizeValue(p, sizeBy) => number`: the raw size measure, scaled by `sizes.js`. `uniform` "All the same" →
  1; `people` "Number of people" → `log1p(p.people.length)`; `favourite` "Favorites larger" → 1 for a favourite, else 0.
  An unknown id measures 1.
- `DEFAULT_FILTERS = { showArchived: false, search: '', range: null }` and `hiddenAsArchived(p, showArchived) =>
  boolean`. Archived photos are in the snapshot and hidden by default. Hiding them lays the points out again, so they
  leave no gap.
- `layoutProblems(result, n, radius = LAYOUT_RADIUS × 1.6) => string[]`: checks that a layout result keeps the contract
  (a `Float32Array` of `n × 3` finite numbers within `radius`, an `anchors` array). The layout tests use it.

## 6. Types

### 6.1 `LayoutOptions`

```js
/**
 * @typedef {object} LayoutOptions
 * @property {Dimension} primary
 * @property {Dimension} [secondary]
 * @property {string} orderBy        an ORDER_BY id
 * @property {string} sizeBy         a SIZE_BY id
 * @property {number} seed
 * @property {2|3} dims
 * @property {number} [fold]         top N for fold() (DEFAULT_TOP_N)
 * @property {number} [minCount]     fold()'s minCount for the primary axis (FormMeta.minCount)
 * @property {Columns} [columns]     coordinate columns, indexed by Point.i
 */

/**
 * @typedef {object} Columns
 * @property {Float32Array} umap2   x, y per point (length n × 2)
 * @property {Float32Array} umap3   x, y, z per point (length n × 3)
 * @property {Float32Array} lat     degrees, NaN without GPS
 * @property {Float32Array} lon     degrees, NaN without GPS
 */
```

*Meaning* reads `umap2`/`umap3` and *Map* reads `lat`/`lon`, both by `p.i`, never by the position in `points` (a layout
of a subset writes `positions` at the subset's index `k`). The Worker builds the four views over `points.bin` once per
snapshot, without copying: they are the sections `umap2`, `umap3`, `lat` and `lon` (snapshot.md §5, §15).

### 6.2 `Anchor`, `Layout`

`Layout` is `(points: Point[], opts: LayoutOptions) => { positions: Float32Array, anchors: Anchor[],
guides?: { lines: Float32Array, labels: { text, pos, align? }[], lineKeys? } }`, deterministic for the same input and
seed, finite, inside about `LAYOUT_RADIUS`.

`Anchor` has `key`, `label`, `pos`, `radius` and `count`, and optionally `align`, `hideLabel`, `center` and `glow`; the
JSDoc in `contracts.js` says what each does.

*Meaning* places one glowing, labelled anchor per constellation whatever its colour axis is: the nebulae are the
constellations.

### 6.3 `Folded`

`{ dim, values, index, counts, of, indexOf, folded }`.

## 7. Across the Worker boundary

Layouts and folds run in a Worker. Both sides import `contracts.js` and call `setDictionaries` with the same
manifest, so a key means the same on both sides. `postMessage` copies data with the structured-clone algorithm, which
cannot copy functions; that decides what crosses:

- **Points never cross.** The Worker owns them. The main thread reads per-point data (tooltip, detail panel, quads)
  from the typed arrays by point index.
- **A layout result crosses as is.** `positions` and `guides.lines` are transferred (no copy); anchors and guide labels
  are plain objects.
- **The crowd values cross with the layout.** How crowded each star's surroundings are takes seconds to compute for tens
  of thousands of points, too long for the main thread. The Worker sends one `Float32Array` of length `n` per layout
  (transferred). Its algorithm is the scene's (`scene/crowding.js`), not this module's.
- **`scene.js` still gets an array.** Its `setPoints(points, colors, sizes)` reads only `points.length` and whether
  the array is the same as last time. The main thread passes one stable array of length `n` per snapshot (for
  example the point indices), never `Point` objects.
- **The language crosses with every layout request.** The Worker writes the anchor and guide labels, so it needs the
  language on screen (§2). A new language is a new layout request with the same settings: the positions come back the
  same, only the names differ, and the scene does not move the camera for it.
- **A `Folded` does not cross.** It holds a `Map` and two functions. The Worker sends a `FoldSummary` instead:

```js
/**
 * @typedef {object} FoldSummary
 * @property {string} dim            the dimension key
 * @property {string[]} values       display order, OTHER last when present
 * @property {number[]} counts
 * @property {boolean} folded
 * @property {Uint16Array} valueIndex per point index: the position of its folded value in `values`
 */
```

`summarizeFold(F: Folded, points: Point[], n: number) => FoldSummary` builds it, with `n` the snapshot's point count. A
point index that is not in `points` (a point left out of the layout) gets `0xFFFF` in `valueIndex`. The page colours
each star from `valueIndex` and its legend from `values` and `counts`.

## 8. What this needs from the snapshot format

Each requirement is met by [`snapshot.md`](snapshot.md):

1. **A stable `key` and a display `name` per dictionary entry** (constellations, people, cities, countries, cameras).
   A key stays the same across snapshots for the same thing: a constellation's matched id (`k:<id>`), a person's
   `ownerId` + `personGroupId` (`p:<ownerId>:<personGroupId>`), a city with its state and country and a camera's make
   and model (hashed: `ci:`, `co:`, `ca:` + 16 hex digits). A key never equals a sentinel of §5.1. A person's `name`
   is null when Immich has none (snapshot.md §4.3, §4.4, §11.2).
2. **One "none" value per Uint16 dictionary column:** `0xFFFF` in primary person, city, country, camera and
   constellation (snapshot.md §1).
3. **The bit of each flag:** video `0x01`, favourite `0x02`, GPS `0x04`, in a duplicate group `0x08`, archived
   `0x10` (snapshot.md §5).
4. **The date column** is the day number of Immich's `localDateTime` read as UTC, present for every point; points are
   sorted by `localDateTime` (snapshot.md §1, §5).
5. **The membership column** is Uint8, `v / 255` (snapshot.md §11.3).
6. **The coordinate columns** are the `points.bin` sections `umap2` (n × 2), `umap3` (n × 3), `lat` and `lon`, each
   8-byte aligned, so the Worker makes the four `Float32Array` views of §6.1 without copying (snapshot.md §1, §5).
7. **`hasPeople`** is `dictionaries.people.length > 0` (snapshot.md §4.3).

## 9. Where the code comes from

This module, the layouts of *Clusters* and *Calendar*, the scene and some files around them began in an earlier, private
project of the same author. Each of those files says so at the top.

## 10. Settled points

Choices that code refers to by number.

1. **Constellation names and `muted`** (§5.5). The label is the manifest's `name`. A `null` name occurs only when no
   method gave one; the label is then "Constellation " plus the number in the key. A constellation muted by the override
   file (`muted: true`, snapshot.md §11.5) is treated like a sentinel for colour and legend order: `setDictionaries`
   keeps the muted keys, and `isMuted(value)` returns true for them as well as for `SENTINELS`. It keeps its name and
   stays a constellation in every other way.
2. **Membership strength** (§3, §5.6). `strength` is 0..1, and the manifest's `strength.source` says what it measures
   (snapshot.md §11.3). `ORDER_BY` `strength` and the noise tint read it either way; the two sources are not on the same
   scale.

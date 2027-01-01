# Snapshot format (format 1)

A snapshot is one immutable folder of files that the builder writes, the API serves and the web app reads. This file
specifies it byte for byte, so the three agree without reading each other's code, and so a test snapshot can be written
from this file alone.

The JSON Schema of `manifest.json` is [`manifest.schema.json`](manifest.schema.json). This file is the contract for
everything the schema cannot express.

## Contents

1. [Conventions](#1-conventions)
2. [Directory layout, version string and the atomic swap](#2-directory-layout-version-string-and-the-atomic-swap)
3. [Versioning](#3-versioning)
4. [`manifest.json`](#4-manifestjson)
5. [`points.bin`](#5-pointsbin)
6. [`people.bin`](#6-peoplebin)
7. [`ids.bin`](#7-idsbin)
8. [`thumbhash.bin`](#8-thumbhashbin)
9. [`copies.bin`](#9-copiesbin)
10. [`captions.json.gz`](#10-captionsjsongz)
11. [Constellations, membership and names](#11-constellations-membership-and-names)
12. [Limits, and what happens beyond them](#12-limits-and-what-happens-beyond-them)
13. [Checking a snapshot](#13-checking-a-snapshot)
14. [Worked example: a 3-point snapshot](#14-worked-example-a-3-point-snapshot)
15. [Reference reader (JavaScript)](#15-reference-reader-javascript)

## 1. Conventions

- **Little-endian.** Every multi-byte number in every `.bin` file is little-endian. A `DataView` reader
  passes `littleEndian = true`; a typed-array view is little-endian on every platform the web build targets.
- **Dtypes.** `float32` (IEEE 754 binary32), `int32`, `uint32`, `uint16`, `uint8`. No 64-bit and no 16-bit float:
  a JS `Float16Array` is too new to rely on.
- **Sections.** Every `.bin` file is a sequence of *sections*. A section is one contiguous array of `count` rows of
  `components` values of one dtype (`count × components` values, row-major: the components of row 0, then row 1, …).
  Structure of arrays, not records, so a reader makes a typed-array view per section without copying.
- **Alignment.** The first section starts at byte 0. Each next section starts at the end of the previous one rounded
  up to a multiple of 8: `offset[k+1] = align8(offset[k] + count[k] × components[k] × size[k])` with
  `align8(x) = (x + 7) & ~7`. Padding bytes are `0x00`. The file ends right after the last section (no trailing
  padding). So every offset is a multiple of 8, and `new Float32Array(buffer, offset, length)` never throws on
  alignment. The manifest repeats every offset (section 4.2); a reader checks that they follow this rule.
- **n.** `n = counts.points` in the manifest: the number of points. Every per-point section has `count = n`.
- **Point.** One star. A group of exact copies is one point, carried by its *winner*; the
  other assets of the group are *folded* (section 9). Every per-point value comes from the winner asset.
- **Point order.** Points are sorted by `asset."localDateTime"` ascending (`asset."fileCreatedAt"` when it is NULL, the
  same fallback as the `date` column, section 5), then by the 16 UUID bytes (section 7) ascending. *Why:* contracts §5.6
  then orders photos of one day by time of day, and readers get a stable, meaningful order for free. A point index means
  nothing outside its snapshot version (api §1).
- **"None".** Every `uint16` dictionary column uses `0xFFFF` for "none" (no person, no city, noise, …). There is no
  other sentinel in a dictionary column.
- **NaN.** A missing `float32` (only `lat`, `lon`) is written as the quiet NaN `0x7FC00000` (bytes `00 00 C0 7F`). A
  reader tests with `Number.isNaN` / `math.isnan`, never by comparing bits.
- **Text.** JSON is UTF-8 without a byte-order mark. Names and captions are trimmed of leading and trailing white
  space; an empty result counts as missing.
- **No private data in this repository.** The examples in this file are synthetic, like the fixture.

## 2. Directory layout, version string and the atomic swap

### 2.1 Layout

Under the builder's data folder (`<data>`; with a container of its own, the API mounts `snapshots/` read-only):

```
<data>/
  snapshots/
    current -> 20261208T141500Z-3f9a1c     relative symlink: the target is the bare folder name
    20261208T141500Z-3f9a1c/               a version (immutable)
      manifest.json
      points.bin
      people.bin
      ids.bin
      thumbhash.bin
      copies.bin
      captions.json.gz
    20261207T090012Z-d4e5f6/               an older version, still served
    20261206T221503Z-0a1b2c/
    20261208T153000Z-77aa01.tmp/           a build in progress (never served)
    20261205T120000Z-9f8e7d.del/           a version being deleted (never served)
    owner.json                             whose photos these are (section 2.5)
    status.json                            how the builds go (api.md §17)
  models/<fit-version>/                    not part of a snapshot
  cells/                                   not part of a snapshot
```

- A version folder holds exactly the seven files above and nothing else. Files `0644`, folders `0755`.
- `current` is a **relative** symlink (`current -> 20261208T141500Z-3f9a1c`), so it resolves the same in the builder's
  and the API's container, wherever each mounts `snapshots/`.
- There are no precompressed `.bin` files. Only the captions are compressed (section 10). *Why:* `points.bin` is
  mostly float32 coordinates, which gzip shrinks little, the whole snapshot is about 7 MB (section 4.5), and the API
  does not compress on the fly (api §7.1). A `.bin.gz` would be a new format number.

### 2.2 Version string

`version` = UTC time the build started, `YYYYMMDD` `T` `HHMMSS` `Z`, a hyphen, and 6 random lower-case hex digits:

```
^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$          example: 20261208T141500Z-3f9a1c   (23 characters)
```

- String order is time order, so "newest" is the largest string. The random suffix keeps two builds in the same second
  (a clock step back, a manual run) from colliding; it is not a secret.
- The **fit version** (`fit.version`, the name of `models/<fit-version>/`) uses the same pattern, with the time the
  fit started.
- The API accepts exactly this pattern as a version and treats anything else as unknown (api §1, `404 snapshot_gone`).

### 2.3 Writing a version and swapping `current`

The builder runs one instance at a time (a lock on `<data>/builder.lock`). In this order:

1. Delete leftovers of a crashed run: every `snapshots/*.tmp/`, every `snapshots/*.del/` and a `snapshots/current.new`
   symlink (step 6).
2. Create `snapshots/<version>.tmp/`.
3. Write the six data files, then `manifest.json` last. Each file: write, flush, `fsync`.
4. Run the full check of section 13 on the folder. A failure stops here: the folder is deleted, `current` does not
   move, the builder exits non-zero with the failed rule in its log (no private data).
5. `fsync` the `.tmp` folder. `rename("<version>.tmp", "<version>")`. `fsync` `snapshots/`.
6. Create the symlink `snapshots/current.new -> <version>`, then `rename("current.new", "current")`, which replaces
   `current` atomically. `fsync` `snapshots/`.
7. Skip the cleanup if the builder cannot read `current`, its manifest or either list of assets. Keep `current` and
   any of the 3 newest versions by name whose assets in `ids.bin` and `copies.bin` all appear in `current`.
   For each remaining version, `rename("<v>", "<v>.del")`, then delete
   `<v>.del/` recursively. *Why the rename:* a reader never sees a half-deleted version, because a `.del` name does not
   match the version pattern. *Why the subset check:* a photo that was locked, deleted or excluded must not stay
   available through an older map.

A version folder is never changed after step 5. A rollback is a manual repoint of `current` to an older version
(same `rename` of a new symlink); the builder never repoints `current` to an older version itself.

### 2.4 How the API finds the versions it serves

Every 30 s (api §7.2) the API:

1. reads the `current` symlink. Its target must match the version pattern and hold a readable `manifest.json` of a
   format the API reads (section 3) that passes the manifest check (section 13). Otherwise the API serves nothing new:
   with no version loaded yet it answers `503 no_snapshot`; with one loaded it keeps it.
2. lists the folders in `snapshots/` whose name matches the version pattern exactly and that pass the same test.
3. serves `current`'s target plus the newest 2 others by name whose assets (`ids.bin` and `copies.bin`) are all in
   `current` (at most 3). An older version that has any asset `current` misses is not served any more, and open tabs on
   it receive `404 snapshot_gone`. A library that only grew keeps up to 3 versions. `versions` in `/api/current` lists
   them newest first by name, with `current`'s target first.

The API loads a version's manifest and the per-point data it needs (ids, the `thumbVersion` column, `copies.bin`)
once; the files never change. A version that disappears between polls gives `404 snapshot_gone` (api §7.1).

### 2.5 Whose photos: `owner.json`

`snapshots/owner.json` says which Immich account everything in `snapshots/`, `cells/` and `models/` shows:

```json
{ "format": 1, "owner": "<64 lower-case hex digits>" }
```

`owner` is SHA-256 over the ASCII bytes `constellation-owner:` and the 16 bytes of the account's UUID. *Why a hash:* the
file only has to answer "is it this account?". *Why one file and not a field in the manifest:* a new field is a new
format (section 3), and one account holds for the whole folder.

- The builder writes it before the first version of an account, through a `.tmp` file and a rename.
- **Another account.** When the mark is not the account of this build, the builder deletes every version, cell and saved
  fit, and its notes about the names (section 11.4), once it has read the new account's photos, and then writes the new
  mark. Of the fits only the last constellation
  id stays, so an override made for the old map never lands on the new one. This happens only for an account that was
  chosen (`STARLIGHTBOX_OWNER_ID` or the API key). An account that is merely the last one left in the library stops the
  build. So does a key that may not say whose it is and does not see the photos of the only account
  ([api.md §15](api.md#15-one-immich-account)).
- **No mark, but versions** (made by a version from before the mark). When only one account has photos in the library,
  the builder adds the mark and changes nothing else. With several, those versions may show everybody's photos, so they
  go as above.
- The API reads the mark at every poll, before and after it reads the versions (section 2.4), and serves nothing when it
  is of another account, cannot be read, or changed meanwhile, nor before it knows which account its key is of ([api.md §15](api.md#15-one-immich-account)).
- `overrides.toml` is a setting of the installation, not of an account. It stays after a change; empty it by hand when it
  names things of the old one. The source rules belong to an account, and the API puts them away
  ([sources.md §4](sources.md#4-writing-history-and-whose-rules)).

## 3. Versioning

Four version values, each with one job:

| Value | Where | Changes when | Job |
|---|---|---|---|
| `format` | manifest | the layout of any file or the manifest changes | a reader refuses a format it does not know |
| `version` | manifest, folder name, URLs | every build | identifies one immutable snapshot |
| `fit.version` | manifest | every full refit | which saved models the coordinates and constellations come from |
| `builder` | manifest | every builder release | debugging only; no reader branches on it |

**Format rule.** This file describes `format: 1`. Any change to a file's sections, a dtype, a bit, a dictionary rule
or a manifest field is a new format number, also an added field: every manifest object is closed
(`additionalProperties: false`), so a typo cannot pass as an unknown extension. A reader accepts only the format
numbers it implements; the API serves only versions of a format it reads (section 2.4), and the web build reads the
format the API serves, because both ship from one repo. Snapshot folders outlive an update, so an update with a
format change runs the builder once right after the new images are up; until it has written a version, the API
answers `503 no_snapshot`.

## 4. `manifest.json`

### 4.1 Fields

| Field | Type | Meaning |
|---|---|---|
| `format` | integer, `1` | section 3 |
| `version` | string, version pattern | the folder name; a reader checks they are equal |
| `builtAt` | string, `YYYY-MM-DDTHH:MM:SSZ` | UTC time the build started (the same instant as `version`) |
| `builder` | string, 1–64 chars | constellation-builder package version |
| `counts.points` | integer ≥ 1 | `n` |
| `counts.waiting` | integer ≥ 0 | visible assets that pass the asset filter except that they have no `smart_search` row yet |
| `counts.folded` | integer ≥ 0 | assets folded into another point as exact copies = rows of `copies.bin` |
| `fit` | object | section 11.1 |
| `strength` | object | section 11.3 |
| `files` | object | section 4.2 |
| `dictionaries` | object | section 4.3 |

Readers must not depend on the key order or the white space of `manifest.json`.

### 4.2 `files`: the file and section table

`files` has exactly six keys, the data files of a version: `points.bin`, `people.bin`, `ids.bin`, `thumbhash.bin`,
`copies.bin`, `captions.json.gz`. These six plus `manifest.json` are the files the API serves for that version
(api §7.1). Each entry:

| Field | Type | Meaning |
|---|---|---|
| `bytes` | integer | the file's size in bytes; a reader checks it against what it read |
| `sha256` | string, 64 lower-case hex | SHA-256 of the file as stored (for `captions.json.gz`: of the gzip bytes) |
| `sections` | array, `.bin` only | the sections in file order: `{name, dtype, components, offset, count}` |

The sections of each file are fixed in format 1, in this order:

| File | Section | dtype | components | count |
|---|---|---|---|---|
| `points.bin` | 15 columns | section 5 | section 5 | `n` |
| `people.bin` | `offsets` | `uint32` | 1 | `n + 1` |
| | `indices` | `uint16` | 1 | `offsets[n]` |
| `ids.bin` | `ids` | `uint8` | 16 | `n` |
| `thumbhash.bin` | `offsets` | `uint32` | 1 | `n + 1` |
| | `bytes` | `uint8` | 1 | `offsets[n]` |
| `copies.bin` | `folded` | `uint8` | 16 | `counts.folded` |
| | `winner` | `uint32` | 1 | `counts.folded` |

`offset` follows the alignment rule of section 1; `bytes` = last section's `offset + count × components × size`.
A section with `count = 0` takes no bytes, but the padding before it is still written, so a file whose last section
is empty ends at that section's offset: an empty `copies.bin` is 0 bytes long, and a `people.bin` with `n = 2` and no
people is 16 bytes (12 bytes of offsets, 4 padding bytes).

### 4.3 `dictionaries`

Five arrays: `constellations`, `people`, `cities`, `countries`, `cameras`. A `uint16` column value `v` (other than
`0xFFFF`) means entry `v` of its dictionary, so the array order is the index order. Every entry has a stable `key`
and a display `name` (contracts §8 item 1); constellations have more fields (section 11.2).

| Dictionary | Column(s) | `key` | `name` | Order |
|---|---|---|---|---|
| `constellations` | `points.bin` `constellation` | `k:<id>` (section 11.2) | English, or `null` (section 11.4) | by id ascending |
| `people` | `primaryPerson`, `people.bin` | `p:<ownerId>:<personGroupId>` | `person.name`, or `null` when Immich has none | by key, byte order |
| `cities` | `city` | `ci:<hash16>` of country, state, city | `asset_exif.city` | by key, byte order |
| `countries` | `country` | `co:<hash16>` of country | `asset_exif.country` | by key, byte order |
| `cameras` | `camera` | `ca:<hash16>` of make, model | section 4.4 | by key, byte order |

Rules for every dictionary:

- **Keys are unique** within a dictionary, stable across snapshots for the same thing, and never equal a sentinel of
  contracts §5.1 (those start with `(`; every key here starts with a lower-case prefix and a colon).
- **Every entry is used** by at least one point (a column value or, for people, a `people.bin` index). The builder
  drops unused entries; an index is therefore only valid within its snapshot.
- **At most 65,534 entries** (indices `0`–`65,533`). `0xFFFE` is never written; `0xFFFF` is "none". Section 12 says
  what happens beyond the limit.
- `hasPeople` (contracts §8 item 7) is `dictionaries.people.length > 0`. There is no separate field.

### 4.4 Dictionary keys and names

The hashed keys use `hash16(s)` = the first 16 lower-case hex digits (8 bytes) of SHA-256 over the UTF-8 bytes of
`s`, after Unicode NFC normalisation. Parts are trimmed and joined with U+001F (unit separator), which never occurs in
these fields; a NULL part is the empty string.

| Key | `s` | Example (synthetic) |
|---|---|---|
| city | `country ␟ state ␟ city` from `asset_exif` | `Exampleland␟Example Province␟Exampleville` → `ci:4c7045bf3decaa82` |
| country | `country` | `Exampleland` → `co:705e215a7e07d65a` |
| camera | `make ␟ model` from `asset_exif` | `ExampleMake␟Cam 1` → `ca:f5a2adfafde18bf7` |
| person | not hashed: `p:` + `person."ownerId"` + `:` + `person."personGroupId"`, canonical lower-case UUIDs | `p:00000000-0000-4000-8000-0000000000a1:00000000-0000-4000-8000-0000000000b1` |

*Why hash the text keys:* a key is a map key, a colour seed and a URL value; a fixed-length hex string has no
separator or escaping problems, and the city key still includes its country and state (contracts §8 item 1).

Which point gets which value (all from the winner asset):

- **City:** `asset_exif.city` empty → `0xFFFF` (`NO_PLACE`), whatever the country. Name = the trimmed city.
- **Country:** `asset_exif.country` empty → `0xFFFF` (`NO_COUNTRY`). Name = the trimmed country.
- **Camera:** make and model both empty → `0xFFFF` (`NO_CAMERA`). Name: the model when the make is empty or the model
  starts with the make (case-insensitive, so `Apple` + `iPhone 12` → `Apple iPhone 12` but `Canon` +
  `Canon EOS 80D` → `Canon EOS 80D`); the make when the model is empty; else make, a space, model.
- **People:** section 6. A person's name is `person.name` trimmed, `null` when empty (the web app then says "Unnamed
  person").

### 4.5 Typical file sizes

For a synthetic example of 50,000 points and 2,500 folded copies, *derived* from the layout:

| File | Size | How |
|---|---|---|
| `points.bin` | ≈ 2.7 MB | 53 bytes per point (section 5) |
| `people.bin` | ≈ 0.2 MB | 4 × (n + 1) + 2 × the counted faces |
| `ids.bin` | 0.8 MB | 16 × n |
| `thumbhash.bin` | ≈ 1.4 MB | 4 × (n + 1) + the thumbhash bytes (*estimate*) |
| `copies.bin` | 50 KB | 20 × the folded copies |
| `captions.json.gz` | ≈ 2.8 MB | *estimate*, with a caption on every photo |
| `manifest.json` | ≈ 0.2 MB | mostly the people entries (*estimate*) |

## 5. `points.bin`

Fifteen sections, one per column, all with `count = n`, in this order:

| # | Section | dtype | comp. | Bytes per point | Meaning | "None" |
|---:|---|---|---:|---:|---|---|
| 0 | `umap2` | `float32` | 2 | 8 | 2D UMAP x, y (section 11.1) | never |
| 1 | `umap3` | `float32` | 3 | 12 | 3D UMAP x, y, z (section 11.1) | never |
| 2 | `lat` | `float32` | 1 | 4 | latitude, degrees | NaN |
| 3 | `lon` | `float32` | 1 | 4 | longitude, degrees | NaN |
| 4 | `aspect` | `float32` | 1 | 4 | width / height | never (1.0 when unknown) |
| 5 | `date` | `int32` | 1 | 4 | day number of the local capture day | never |
| 6 | `thumbVersion` | `uint32` | 1 | 4 | version of the thumbnail row | `0` = no thumbnail row |
| 7 | `primaryPerson` | `uint16` | 1 | 2 | index into `people` | `0xFFFF` |
| 8 | `city` | `uint16` | 1 | 2 | index into `cities` | `0xFFFF` |
| 9 | `country` | `uint16` | 1 | 2 | index into `countries` | `0xFFFF` |
| 10 | `camera` | `uint16` | 1 | 2 | index into `cameras` | `0xFFFF` |
| 11 | `constellation` | `uint16` | 1 | 2 | index into `constellations` (section 11.2) | `0xFFFF` = noise |
| 12 | `strength` | `uint8` | 1 | 1 | membership strength × 255 (section 11.3) | never |
| 13 | `copies` | `uint8` | 1 | 1 | stars this point stands for, ≥ 1 | never |
| 14 | `flags` | `uint8` | 1 | 1 | bits below | never |

53 bytes per point plus at most 7 padding bytes after each of 14 sections.

**Column rules.** "Asset" is the winner asset of the point.

- **`umap2`, `umap3`**: the raw coordinates of the fit (or of `transform()` for a placed point), not normalised;
  always finite (a point that `transform()` gives no finite place lies next to its nearest star). The *Meaning* layout
  fits them into `LAYOUT_RADIUS` itself (contracts §6.1).
- **`lat`, `lon`**: `asset_exif.latitude`, `longitude` as float32. Both NaN when either is NULL, when both are exactly
  0 (0/0 counts as no GPS), or when `|lat| > 90` or `|lon| > 180`. Either both are finite or both are NaN.
- **`aspect`**: `asset.width / asset.height` as float32; `1.0` when either is NULL or ≤ 0. Immich's values
  are used as stored.
- **`date`**: days since 1970-01-01 of the calendar day of `asset."localDateTime"` read as UTC, which is how Immich
  stores the local wall-clock time (contracts §2, §8 item 4). In SQL: `("localDateTime" AT TIME ZONE 'UTC')::date -
  DATE '1970-01-01'`. Present for every point; if `localDateTime` is ever NULL the builder takes the UTC day of
  `asset."fileCreatedAt"`. The column is non-decreasing (point order, section 1).
- **`thumbVersion`**: the asset's `thumbnail` row of `asset_file` (one per asset, the edited one first). Its
  `"updatedAt"` as text `YYYY-MM-DDTHH:MM:SS.ffffffZ` in UTC with exactly 6 fraction digits (SQL:
  `to_char("updatedAt" AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')`). For an edited thumbnail only, append a colon
  and `asset."updateId"` in canonical UUID text. Immich can overwrite an edited picture without changing the file
  timestamp. Hash the resulting UTF-8 text with SHA-256 and read the first 4 bytes as a little-endian `uint32`.
  A result of `0` is written as `1`. **`0` means the asset has no thumbnail row** (thumbhash only; the build does not fail). This is the `v` of `/api/thumb` (api §9) and the marker
  api §8.2 needs: a missing cell for a point with `thumbVersion = 0` is `status 1` (`none`), otherwise `status 2`
  (`pending`). The client never calls `/api/thumb` for a point with `thumbVersion = 0`.
- **`primaryPerson`**: section 6.
- **`city`, `country`, `camera`**: section 4.4.
- **`constellation`, `strength`**: section 11.
- **`copies`**: `1 +` the number of `copies.bin` rows whose `winner` is this point, capped at 255 (the exact number is
  in `copies.bin`).
- **`flags`**:

| Bit | Mask | Name | Set when |
|---:|---|---|---|
| 0 | `0x01` | video | `asset.type = 'VIDEO'` |
| 1 | `0x02` | favourite | `asset."isFavorite"` |
| 2 | `0x04` | GPS | `lat` and `lon` are finite |
| 3 | `0x08` | in a duplicate group | `asset."duplicateId" IS NOT NULL` (Immich's looser groups, a flag only) |
| 4 | `0x10` | archived | `asset.visibility = 'archive'` |
| 5–7 | `0xE0` | reserved | always 0 in format 1; readers ignore them |

## 6. `people.bin`

A CSR table of every person per point.

- `offsets`: `uint32`, `n + 1` values, `offsets[0] = 0`, non-decreasing. `indices`: `uint16`, `offsets[n]` values,
  indices into `people` (never `0xFFFF`).
- Point `i`'s people are `indices[offsets[i] .. offsets[i+1])`, each person at most once.
- **Which faces count:** `asset_face."isVisible"`, `"deletedAt" IS NULL`, `NOT person."isHidden"`,
  joined on `("ownerId", "personGroupId")`.
- **Order within a point:** by the person's largest face on that asset, largest first, by box area
  `("boundingBoxX2" − "boundingBoxX1") × ("boundingBoxY2" − "boundingBoxY1")`; ties by key, byte order.
- **`primaryPerson`** (points.bin) is the first person in that order whose name is not `null`; when none has a name,
  the first person; `0xFFFF` when the point has no people. So `primaryPerson` is always one of the point's people
  (the largest visible face of a named person, else of any person).

A Worker reads it as `new Uint32Array(buf, 0, n + 1)` and `new Uint16Array(buf, indicesOffset, m)`.

## 7. `ids.bin`

One section `ids` of `n` rows × 16 `uint8`: the asset UUID of each point's winner, in point order (api §1: a point
index is a position in this file). The 16 bytes are the UUID's hex digits in written order (RFC 9562 byte order: the
first byte is the first two hex digits), not the mixed-endian GUID layout. Canonical form for strings is lower case
with hyphens (api §1). UUIDs are unique within the file.

## 8. `thumbhash.bin`

- `offsets`: `uint32`, `n + 1` values, `offsets[0] = 0`, non-decreasing. `bytes`: `uint8`, `offsets[n]` values.
- Point `i`'s thumbhash is `bytes[offsets[i] .. offsets[i+1])`: the raw bytes of `asset.thumbhash`, as the
  [ThumbHash](https://evanw.github.io/thumbhash/) decoder takes them. An empty range means the asset has none.

## 9. `copies.bin`

The mapping from each folded exact copy to the point that carries it. The API needs it (api §10.1).

- `folded`: `counts.folded` rows × 16 `uint8`, the folded asset's UUID (byte order of section 7), **sorted ascending
  by bytes**, unique, and never present in `ids.bin`.
- `winner`: `counts.folded` `uint32` values, the point index (into `ids.bin`) of the winner that carries each folded
  copy.
- The API loads it per served version and maps a search or similar result whose UUID is a folded copy to its winner's
  UUID, dropping a duplicate (api §10.1). A binary search over 16-byte keys, or a `dict`, is quick enough.
- The web build does not need this file.

## 10. `captions.json.gz`

- Gzip (RFC 1952) of a UTF-8 JSON array of exactly `n` elements, in point order. Element `i` is the caption of point
  `i` (`asset_exif.description`, trimmed) or `null` when it has none (never `""`).
- Written compactly (no white space between tokens), non-ASCII characters as is (not `\u` escaped), gzip level 9,
  header `mtime` 0 and no file name, so the same captions give the same bytes.
- The API serves it with `Content-Type: application/json` and `Content-Encoding: gzip` (api §7.1), so the browser
  hands the client plain JSON: `await (await fetch(url)).json()`. `files["captions.json.gz"].bytes` and `sha256`
  describe the gzip bytes on disk, which a browser never sees; the client checks the array length against `n` instead.
- Loaded after first paint.

## 11. Constellations, membership and names

The clustering runs on a 10D UMAP, not on the 2D or 3D one that is drawn. The ids then do not depend on the drawn
layout, and exact copies end up in one constellation more often. So a constellation can lie in more than one place on
the drawn map.

### 11.1 The fit and the coordinates

- `umap2` and `umap3` (points.bin) are the 2D and 3D UMAP coordinates. The 10D coordinates the clustering runs on stay
  in `models/<fit-version>/` and are not in the snapshot.
- `fit.version`: the fit the models come from (section 2.2). `fit.stars`: the number of stars the full fit was
  computed on. `fit.placed`: the stars of this snapshot that were placed incrementally (`transform()` +
  `approximate_predict`) since that fit; `0` right after a full refit. The builder's refit trigger compares
  `fit.placed` with `counts.points` (more than 5 % new stars), and a reader can see how much of the
  map is `transform()` output.

### 11.2 The `constellation` column and dictionary

- `constellation` (points.bin, `uint16`): the HDBSCAN cluster of the 10D UMAP, as an index into
  `dictionaries.constellations`; `0xFFFF` = noise (`NO_CONSTELLATION`, contracts §5.1). A placed point gets the
  cluster `approximate_predict` gives it.
- Each dictionary entry:

| Field | Type | Meaning |
|---|---|---|
| `key` | `k:<id>` | `id` is a positive integer, the stable constellation id: a cluster matched to an older one at Jaccard ≥ 0.5 after a refit keeps its id; an unmatched cluster gets 1 + the largest id ever issued. Ids are never reused. The builder keeps the counter with the fit |
| `name` | string or `null` | section 11.4 |
| `nameSource` | `"ctfidf"`, `"override"` or `null` | who gave `name`: the builder (`"ctfidf"`, by any of its methods, section 11.4) or the override file; `null` exactly when `name` is `null` |
| `muted` | boolean | section 11.5 |
| `size` | integer ≥ 1 | points of this snapshot with this constellation |
| `centroid2` | `[x, y]` | mean `umap2` of those points |
| `centroid3` | `[x, y, z]` | mean `umap3` of those points |

- Entries are sorted by id ascending. An empty constellation (all its points deleted since the fit) is left out.
- A large library typically has on the order of a hundred entries, far under the `uint16` limit.

### 11.3 Membership strength

- `strength` (points.bin, `uint8`): `round(s × 255)` with `s` in 0..1, clamped. A reader gets `s = v / 255`
  (contracts §3.1). 256 levels are enough for a tint and an order.
- `strength.source` in the manifest says what `s` is, for the whole snapshot:
  - `"soft"`: hdbscan soft membership (`all_points_membership_vectors` for fitted points, `membership_vector` for placed
    points). For a point in constellation `c`, `s` is its membership in `c`; for a noise point, its largest
    membership in any constellation (what the noise tint shows).
  - `"probabilities"`: hdbscan `probabilities_` (for placed points the probability `approximate_predict` returns).
    Noise points have `s = 0`.
- The builder uses `"soft"` when that is computed within 120 s, else `"probabilities"`. Soft membership grows with the
  number of clusters and can take several minutes when a library produces many hundreds of clusters. The two sources are
  not on the same scale; a reader that tints or orders by `strength` reads `strength.source`.

### 11.4 Names

- The builder gives every constellation an English name. The first method that finds one wins:
  1. **Captions** (c-TF-IDF), when enough photos have one: at least half of the library, or
     else at least 30 % of the constellation. Texts that cameras write by themselves do not count as captions here.
  2. **Words.** Each word of a fixed list goes once to Immich's smart search
     ([ADR 0010](../decisions/0010-builder-may-search-immich-for-names.md)). A constellation gets the word whose best
     photos are mostly its own, when at least 10 of that word's photos lie in a constellation. Only with an API key that
     has `asset.read`.
  3. **Facts** of this snapshot: the main person, the place and the period, for example "Lisbon, summer 2019". A person
     or place counts from half of the photos on. A person without a name never appears.
- A name from words or facts is never the same as another name in the snapshot. The second "Beach" becomes "Beach,
  2021", or gets its place or a second word. Names from captions are not changed: two of them can be the same.
- An override (section 11.5) replaces the name and sets `nameSource: "override"`.
- The builder keeps a name per matched id, so a refit renames only unmatched constellations. A fresh id that overlaps a
  lost id at Jaccard ≥ 0.3 inherits that id's name instead of a new one
  ([ADR 0007](../decisions/0007-override-carry-at-jaccard-0-3.md)). One exception: a constellation that has facts only
  because the words could not be asked gets its word at the first build where that works.
- **Which method it was is not in the snapshot.** Every object is closed and every reader refuses a value it does not
  know (section 3), so a new field or a new `nameSource` would make an older API refuse the whole version. The builder
  keeps it in `<data>/state/names.json`. The next format can add it.
- `name` is `null` when no method gives one, for example for a constellation without people or places whose period
  another one has too. The front end then shows the placeholder **"Constellation <id>"**, with `<id>` the number after
  `k:` (contracts §5.5).
- A name is at most 200 characters (the schema's limit); most are a few words.

### 11.5 Overrides and the `muted` flag

- An override file, edited by hand and read by the builder (not part of the snapshot), can per constellation key rename
  it and mute it, for example a constellation of failed photos. Its format is [`overrides.md`](overrides.md).
- `muted: true` means: shown faint, and last in the legend like a sentinel (contracts §5.1 `isMuted`). Without an
  override, `muted` is `false`. The override file's "dim" and "hide" both become this one flag; whether the
  default legend also leaves a muted constellation out is the web app's choice and needs no format change.
- An override follows its constellation when a refit gives it a new id that still overlaps the old one at Jaccard
  ≥ 0.3 ([ADR 0007](../decisions/0007-override-carry-at-jaccard-0-3.md), [`overrides.md`](overrides.md) §3). It is
  lost when no unmatched new cluster overlaps the old one that much, or when that cluster goes to another lost id
  with a larger overlap (one to one).

## 12. Limits, and what happens beyond them

| Limit | Value | Beyond it |
|---|---|---|
| entries per dictionary (`uint16` index) | 65,534 (indices 0–65,533) | The builder logs the dictionary and its size and exits with a non-zero status before writing. `current` keeps the last good version. Larger dictionaries need a new format with a `uint32` column. |
| `copies` per point | 255 | stored as 255; `copies.bin` holds the exact count |
| points | 4,294,967,295 (`uint32` point index in `copies.bin` and api §8) | not reachable |
| `people.bin` and `thumbhash.bin` entries | 4,294,967,295 (`uint32` offsets) | the builder fails as above |
| a name | 200 characters | the builder cuts it at 200 characters (a code point boundary) |

Folding excess entries into "none" would silently label photos of known people as "Nobody recognized" and known
locations as "No place". Keeping the last good map avoids showing that incorrect information.

## 13. Checking a snapshot

### 13.1 The JSON Schema

[`manifest.schema.json`](manifest.schema.json) (JSON Schema draft 2020-12) covers every manifest field: types,
patterns, the closed objects, the six files with their fixed section names, dtypes and components, the 8-byte offset
alignment, the dictionary size limit and the `name`/`nameSource` rule. It is documentation and a test oracle, not a
run-time dependency: core's tests validate the fixture's manifest against it with `jsonschema` as a test-only
dependency, and check that core's own check (13.2) rejects the same broken manifests.

### 13.2 The check in `core` (hand-written)

`constellation-core` declares no dependencies (`core/pyproject.toml`), and the manifest has a fixed, small set of
fields, so `core` checks it by hand, without `jsonschema`: one function for the manifest and one for the data files,
both raising one error type that names the failed rule (never a value from the data). The builder runs both on the
`.tmp` folder before the swap (section 2.3 step 4). The API runs both when it first loads a version (section 2.4) and
skips a version that fails. The web reader runs the cheap structural checks (marked *web*).

**Manifest** (no file reads):

1. Every field of section 4 is present with its type; no unknown field in any object (*web*: `format` only).
2. `format == 1`. `version` and `fit.version` match the version pattern; `version` equals the folder name.
3. `files` has exactly the six names; each `.bin` has exactly its sections of section 4.2 in order, with the fixed
   names, dtypes and components; each `count` follows section 4.2 (`n`, `n + 1`, `counts.folded`); each `offset`
   follows the alignment rule; `bytes` equals the end of the last section (*web*).
4. Each dictionary has at most 65,534 entries, unique keys matching the key pattern, in the order of section 4.3, and
   names of the right kind (`people` and `constellations` may be `null`, the others are non-empty strings). A
   constellation's `nameSource` is `null` exactly when its `name` is; its `size` is ≥ 1; its centroids are finite.

**Data files** (reads every file):

5. Each file's size equals `bytes` and its SHA-256 equals `sha256`.
6. `people.bin` and `thumbhash.bin`: `offsets[0] == 0`, non-decreasing, `offsets[n]` equals the `count` of the second
   section (*web*).
7. Every `uint16` column value is `0xFFFF` or less than its dictionary's length; every `people.bin` index is less than
   `people`'s length; no person twice for one point; `primaryPerson` is `0xFFFF` exactly when the point has no people,
   and otherwise one of them.
8. `lat` and `lon` are both NaN or both finite and in range, never both 0; flag bit 2 is set exactly when finite.
   `umap2`, `umap3` finite; `aspect` finite and > 0; flag bits 5–7 are 0; `date` non-decreasing.
9. Every dictionary entry is used. Each constellation's `size` equals its number of points, and each centroid value
   `c` equals the mean `m` of its points' coordinates within `|c − m| ≤ 1e-4 × max(1, |m|)` (relative, with a floor
   of 1, so a mean near 0 is not held to 1e-4 of itself).
10. `strength` is 0 for every noise point when `strength.source` is `"probabilities"`.
11. `ids.bin` UUIDs are unique. `copies.bin`: `folded` strictly ascending, none in `ids.bin`, every `winner < n`;
    each point's `copies` equals `min(255, 1 + its rows in copies.bin)`.
12. `captions.json.gz` decompresses to a JSON array of `n` elements, each a non-empty string or `null` (*web*: the
    length).

## 14. Worked example: a 3-point snapshot

Synthetic data. Three points; one exact copy (`…0004`) folded into point 1; one asset waiting for its embedding.

| | Point 0 | Point 1 | Point 2 |
|---|---|---|---|
| UUID | `00000000-0000-4000-8000-000000000001` | `…000000000002` | `…000000000003` |
| `localDateTime` day | 2024-03-09 (day 19,791) | 2024-03-09 (day 19,791) | 2025-01-01 (day 20,089) |
| `umap2` / `umap3` | (1.5, −2) / (1.5, −2, 0.5) | (2.5, −1) / (2.5, −1, 0.25) | (−4, 3) / (−4, 3, −1) |
| GPS | 40.0, 10.0 | none | none |
| `aspect` | 1.5 | 0.5625 (9 : 16) | 1.0 |
| thumbnail `updatedAt` | `2024-03-10T08:00:00.000000Z` | `2024-03-10T08:00:01.250000Z` | no thumbnail row |
| people (largest face first) | Person A | Person A, an unnamed person | none |
| city / country | Exampleville / Exampleland | none | none |
| camera | `ExampleMake` `Cam 1` | `ExamplePhone` `ExamplePhone 9` | none |
| constellation / strength | `k:1` / 1.0 | `k:1` / ≈ 0.5 | noise / 0.2 |
| copies | 1 | 2 | 1 |
| flags | favourite, GPS | video | duplicate group, archived |
| thumbhash (fake bytes) | `11 22 33 44 55` | `66 77 88` | none |
| caption | `A dog runs along a sandy beach.` | none | `A blurred, dark photo.` |

Dictionary indices: `people` sorted by key puts Person A (`…b1`) at 0 and the unnamed person (`…b2`) at 1. `cameras`
sorted by key puts `ca:61f50a5ee9a8a327` (ExamplePhone 9) at 0 and `ca:f5a2adfafde18bf7` (ExampleMake Cam 1) at 1, so
point 0 has camera 1. `thumbVersion`: SHA-256 of the two timestamps gives `0xC743F192` and `0x67C71A7C`.

### `manifest.json`

Sections are written one per line here for reading; a real manifest may format them either way.

```json
{
  "format": 1,
  "version": "20261208T141500Z-3f9a1c",
  "builtAt": "2026-12-08T14:15:00Z",
  "builder": "0.1.0",
  "counts": { "points": 3, "waiting": 1, "folded": 1 },
  "fit": { "version": "20261201T090000Z-0b7e42", "stars": 2, "placed": 1 },
  "strength": { "source": "soft" },
  "files": {
    "points.bin": {
      "bytes": 203,
      "sha256": "b41d27495b795f7108f1eba392620e297128596373aa7b9cea056fd96585ad30",
      "sections": [
        { "name": "umap2", "dtype": "float32", "components": 2, "offset": 0, "count": 3 },
        { "name": "umap3", "dtype": "float32", "components": 3, "offset": 24, "count": 3 },
        { "name": "lat", "dtype": "float32", "components": 1, "offset": 64, "count": 3 },
        { "name": "lon", "dtype": "float32", "components": 1, "offset": 80, "count": 3 },
        { "name": "aspect", "dtype": "float32", "components": 1, "offset": 96, "count": 3 },
        { "name": "date", "dtype": "int32", "components": 1, "offset": 112, "count": 3 },
        { "name": "thumbVersion", "dtype": "uint32", "components": 1, "offset": 128, "count": 3 },
        { "name": "primaryPerson", "dtype": "uint16", "components": 1, "offset": 144, "count": 3 },
        { "name": "city", "dtype": "uint16", "components": 1, "offset": 152, "count": 3 },
        { "name": "country", "dtype": "uint16", "components": 1, "offset": 160, "count": 3 },
        { "name": "camera", "dtype": "uint16", "components": 1, "offset": 168, "count": 3 },
        { "name": "constellation", "dtype": "uint16", "components": 1, "offset": 176, "count": 3 },
        { "name": "strength", "dtype": "uint8", "components": 1, "offset": 184, "count": 3 },
        { "name": "copies", "dtype": "uint8", "components": 1, "offset": 192, "count": 3 },
        { "name": "flags", "dtype": "uint8", "components": 1, "offset": 200, "count": 3 }
      ]
    },
    "people.bin": {
      "bytes": 22,
      "sha256": "0cbefb1fe3f46b3e25fec0c1f8084de3883be28abf35eb9a76113a248b15fd8e",
      "sections": [
        { "name": "offsets", "dtype": "uint32", "components": 1, "offset": 0, "count": 4 },
        { "name": "indices", "dtype": "uint16", "components": 1, "offset": 16, "count": 3 }
      ]
    },
    "ids.bin": {
      "bytes": 48,
      "sha256": "8b29444e818dd17782a99b3b94271e40d6dccdea34038338bfea573185d92cf2",
      "sections": [
        { "name": "ids", "dtype": "uint8", "components": 16, "offset": 0, "count": 3 }
      ]
    },
    "thumbhash.bin": {
      "bytes": 24,
      "sha256": "2986df831ed3e1c5bc26529ac6a0f104707f5836237eee6771f100cca9e2ac53",
      "sections": [
        { "name": "offsets", "dtype": "uint32", "components": 1, "offset": 0, "count": 4 },
        { "name": "bytes", "dtype": "uint8", "components": 1, "offset": 16, "count": 8 }
      ]
    },
    "copies.bin": {
      "bytes": 20,
      "sha256": "2d96b23aecfb917ae0456b3ad9ac96f7225580589ba8ebb39e4ee771292aae6d",
      "sections": [
        { "name": "folded", "dtype": "uint8", "components": 16, "offset": 0, "count": 1 },
        { "name": "winner", "dtype": "uint32", "components": 1, "offset": 16, "count": 1 }
      ]
    },
    "captions.json.gz": {
      "bytes": 84,
      "sha256": "56108af8052c225875e358660de6a54126bd92dba55380288a34d3841a571b6c"
    }
  },
  "dictionaries": {
    "constellations": [
      {
        "key": "k:1", "name": "dog & beach", "nameSource": "ctfidf", "muted": false,
        "size": 2, "centroid2": [2.0, -1.5], "centroid3": [2.0, -1.5, 0.375]
      }
    ],
    "people": [
      { "key": "p:00000000-0000-4000-8000-0000000000a1:00000000-0000-4000-8000-0000000000b1", "name": "Person A" },
      { "key": "p:00000000-0000-4000-8000-0000000000a1:00000000-0000-4000-8000-0000000000b2", "name": null }
    ],
    "cities": [{ "key": "ci:4c7045bf3decaa82", "name": "Exampleville" }],
    "countries": [{ "key": "co:705e215a7e07d65a", "name": "Exampleland" }],
    "cameras": [
      { "key": "ca:61f50a5ee9a8a327", "name": "ExamplePhone 9" },
      { "key": "ca:f5a2adfafde18bf7", "name": "ExampleMake Cam 1" }
    ]
  }
}
```

The `sha256` values are those of the bytes below (the captions' gzip bytes come from Python's
`gzip.compress(raw, compresslevel=9, mtime=0)`; another gzip implementation may produce other bytes for the same
JSON, which is allowed: only `bytes` and `sha256` must describe the file as written).

### `points.bin` (203 bytes)

```
offset  bytes                     section        values
0       00 00 C0 3F 00 00 00 C0   umap2          p0 (1.5, -2.0)
8       00 00 20 40 00 00 80 BF                  p1 (2.5, -1.0)
16      00 00 80 C0 00 00 40 40                  p2 (-4.0, 3.0)
24      00 00 C0 3F 00 00 00 C0   umap3          1.5, -2.0    p0 = (1.5, -2.0, 0.5)
32      00 00 00 3F 00 00 20 40                  0.5, 2.5     p1 = (2.5, -1.0, 0.25)
40      00 00 80 BF 00 00 80 3E                  -1.0, 0.25
48      00 00 80 C0 00 00 40 40                  -4.0, 3.0    p2 = (-4.0, 3.0, -1.0)
56      00 00 80 BF 00 00 00 00                  -1.0  + 4 padding bytes (60 → 64)
64      00 00 20 42 00 00 C0 7F   lat            40.0, NaN,
72      00 00 C0 7F 00 00 00 00                  NaN  + 4 padding
80      00 00 20 41 00 00 C0 7F   lon            10.0, NaN,
88      00 00 C0 7F 00 00 00 00                  NaN  + 4 padding
96      00 00 C0 3F 00 00 10 3F   aspect         1.5, 0.5625,
104     00 00 80 3F 00 00 00 00                  1.0  + 4 padding
112     4F 4D 00 00 4F 4D 00 00   date           19791, 19791,
120     79 4E 00 00 00 00 00 00                  20089  + 4 padding
128     92 F1 43 C7 7C 1A C7 67   thumbVersion   0xC743F192, 0x67C71A7C,
136     00 00 00 00 00 00 00 00                  0 (no thumbnail row)  + 4 padding
144     00 00 00 00 FF FF 00 00   primaryPerson  0, 0, none  + 2 padding
152     00 00 FF FF FF FF 00 00   city           0, none, none  + 2 padding
160     00 00 FF FF FF FF 00 00   country        0, none, none  + 2 padding
168     01 00 00 00 FF FF 00 00   camera         1, 0, none  + 2 padding
176     00 00 00 00 FF FF 00 00   constellation  0, 0, noise  + 2 padding
184     FF 80 33 00 00 00 00 00   strength       255, 128, 51  + 5 padding
192     01 02 01 00 00 00 00 00   copies         1, 2, 1  + 5 padding
200     06 01 18                  flags          0x06 (favourite|GPS), 0x01 (video), 0x18 (duplicate|archived)
203     (end of file)
```

### The other binaries

```
people.bin (22 bytes)
0       00 00 00 00 01 00 00 00   offsets        0, 1,
8       03 00 00 00 03 00 00 00                  3, 3          p0 = [0], p1 = [0, 1], p2 = []
16      00 00 00 00 01 00         indices        0 | 0, 1

ids.bin (48 bytes)
0       00 00 00 00 00 00 40 00   ids            p0 00000000-0000-4000-8000-000000000001
8       80 00 00 00 00 00 00 01
16      00 00 00 00 00 00 40 00                  p1 …000000000002
24      80 00 00 00 00 00 00 02
32      00 00 00 00 00 00 40 00                  p2 …000000000003
40      80 00 00 00 00 00 00 03

thumbhash.bin (24 bytes)
0       00 00 00 00 05 00 00 00   offsets        0, 5,
8       08 00 00 00 08 00 00 00                  8, 8          p0 = 5 bytes, p1 = 3 bytes, p2 = none
16      11 22 33 44 55 66 77 88   bytes

copies.bin (20 bytes)
0       00 00 00 00 00 00 40 00   folded         …000000000004
8       80 00 00 00 00 00 00 04
16      01 00 00 00               winner         point 1
```

`captions.json.gz` (84 bytes) holds the 65-byte JSON
`["A dog runs along a sandy beach.",null,"A blurred, dark photo."]`.

## 15. Reference reader (JavaScript)

The Worker's reader for one `.bin` file, given its manifest entry. It checks the byte layout (the file size, the offset
rule, no section past the end) and returns one typed-array view per section, without copying. The other *web* checks
of section 13.2 are the caller's: the fixed section names, dtypes and components and the counts against `n` (item 3),
the CSR offsets (item 6) and the captions' length (item 12).

```js
const DTYPES = {
  float32: [Float32Array, 4], int32: [Int32Array, 4], uint32: [Uint32Array, 4],
  uint16: [Uint16Array, 2], uint8: [Uint8Array, 1],
};

/** @returns {Record<string, ArrayBufferView>} one view per section, by section name */
function readSections(buf, entry) {
  if (buf.byteLength !== entry.bytes) throw new Error('snapshot: wrong file size');
  const out = {};
  let end = 0;
  for (const s of entry.sections) {
    const [Type, size] = DTYPES[s.dtype] ?? [];
    if (!Type) throw new Error('snapshot: unknown dtype');
    if (s.offset !== ((end + 7) & ~7)) throw new Error('snapshot: bad offset');
    const length = s.count * s.components;
    end = s.offset + length * size;
    if (end > buf.byteLength) throw new Error('snapshot: section past the end');
    out[s.name] = new Type(buf, s.offset, length);
  }
  if (end !== buf.byteLength) throw new Error('snapshot: trailing bytes');
  return out;
}

function uuidAt(ids, i) {
  let h = '';
  for (let k = 16 * i; k < 16 * i + 16; k++) h += ids[k].toString(16).padStart(2, '0');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}
```

Use (after checking `manifest.format === 1`):

```js
const pts = readSections(pointsBuf, manifest.files['points.bin']);
const columns = { umap2: pts.umap2, umap3: pts.umap3, lat: pts.lat, lon: pts.lon }; // contracts §6.1
const ppl = readSections(peopleBuf, manifest.files['people.bin']);
const people = (i) => ppl.indices.subarray(ppl.offsets[i], ppl.offsets[i + 1]);
const NONE = 0xffff;
const constellationKey = (i) => {
  const v = pts.constellation[i];
  return v === NONE ? NO_CONSTELLATION : manifest.dictionaries.constellations[v].key;
};
const strength = (i) => pts.strength[i] / 255;
const isVideo = (i) => (pts.flags[i] & 0x01) !== 0;
```

In Python the same views are `numpy.frombuffer(buf, dtype='<f4', count=count * components, offset=offset)` (with
`<i4`, `<u4`, `<u2`, `u1` for the other dtypes), reshaped to `(count, components)`.

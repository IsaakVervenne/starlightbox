# Source rules (format 1)

Photos can be left out of the map by folder, album, person, period or type. You pick them in the web app's settings,
under "Sources". The stars hide at once, and the next build leaves them out of the snapshot. Code:
`core/src/constellation_core/sources.py` (the file), `core/src/constellation_core/immich.py` (`exclusion`, the SQL),
`builder/src/constellation_builder/source.py`, `api/src/constellation_api/sources.py`, `web/src/lib/sources.js` and
`web/src/components/Sources.jsx`. The HTTP routes are in [api.md
§13](api.md#13-sources-getput-apisources-and-get-apihidden).

## 1. Where it lives

One JSON file in Starlightbox's own data, never in Immich, with its history in `history/` next to it. Both the API and
the builder read `STARLIGHTBOX_SOURCES`, default `/sources/sources.json`. The one container keeps it in its volume.
With two containers, mount the folder in both: the API may write it, the builder needs only to read it.

The API is the only writer. Nobody edits the file by hand. *Why:* a hand edit that breaks the format makes the whole
file count as damaged (§2).

## 2. The rules file

UTF-8 JSON, at most 1 MiB:

```json
{
  "format": 1,
  "revision": 3,
  "savedAt": "2026-12-20T10:00:00Z",
  "exclude": {
    "folders": ["/library/old"],
    "albums": ["<album uuid>"],
    "people": ["p:<ownerId>:<personGroupId>"],
    "periods": [{ "from": "2010-01-01", "to": "2010-12-31" }],
    "types": ["screenshot", "video"]
  }
}
```

| Field | Rule |
|---|---|
| `format` | `1` |
| `revision` | an integer ≥ 1; one more than the highest revision in the file or in `history/` |
| `savedAt` | the save time, UTC, `YYYY-MM-DDTHH:MM:SSZ` |
| `exclude.folders` | absolute folder paths as in Immich's `asset.originalPath`, without a trailing slash; not `/` alone, no `//`, no control characters, at most 4096 characters |
| `exclude.albums` | Immich album ids, lower-case UUIDs |
| `exclude.people` | person keys of [snapshot.md §4.4](snapshot.md): `p:<ownerId>:<personGroupId>` |
| `exclude.periods` | `{from, to}`, both `YYYY-MM-DD` and real dates, `from` ≤ `to` |
| `exclude.types` | `screenshot` and/or `video` |

- Every kind may be missing or empty. At most 1000 entries per kind, 100 periods. No other field in `exclude`.
- The API writes each kind sorted and without duplicates. A trailing slash on a folder is dropped.
- **Missing means nothing is left out.** That is the state before the first save.
- **Damaged** is anything that breaks this section: not JSON, another format, one bad entry, too big, not a plain file,
  not readable. One bad entry spoils the whole file, because a file the API wrote never has one. A missing file next to a
  `history/` with a file in it, or that cannot be read, is damaged too: somebody saved rules here. Both the API and the
  builder log `the rules file is unusable (<which field>)`.
- **Damaged, with a good copy in `history/`** (state `restored`): the newest good one counts, for the map and for
  "Sources". The log names its revision, and "Sources" asks to check the choices and save, which writes a good file.
- **Damaged, without one** (state `corrupt`): nobody knows what was left out. The builder publishes no new map and keeps
  the present one. "Sources", "Status" and a notice on the map say to choose again and save. *Why no build:* it would
  bring back photos that somebody left out. Without a map there is no "Sources" either; then delete `sources.json` and
  `history/` by hand to start without choices.

## 3. What a rule leaves out

A rule applies to the assets the builder reads at all: `VISIBLE_ASSETS` in `immich.py` (of the one account this
installation shows, [api.md §15](api.md#15-one-immich-account), in the timeline or archived, not trashed, not offline,
the primary of its stack, with an embedding). An asset is left out when **any** rule takes it:

| Kind | An asset is out when |
|---|---|
| folder | its `originalPath` starts with the folder plus `/`. So `/a/b` takes `/a/b/c/x.jpg` and never `/a/bc/x.jpg` |
| album | it is in that album, and the album is not trashed |
| person | it has a visible, not deleted face of that person. That includes a person Immich hides |
| period | its local date (`coalesce(localDateTime, fileCreatedAt)` read as UTC, as in snapshot.md §5) lies in the period, both days included |
| `video` | `asset.type = 'VIDEO'` |
| `screenshot` | its `originalFileName`, in lower case, contains `screenshot`, `screen shot`, `schermafbeelding` or `schermopname` |

The test for each kind is in `builder/tests/test_source.py` (`RULE_CASES`), on the synthetic extract.

`screenshot` goes by name because Immich has no screenshot flag. A screenshot under another name stays. A folder rule
catches the rest.

**A rule that cannot be asked** ([ADR 0013](../decisions/0013-what-happens-when-a-part-of-immich-is-gone.md)). Album
rules need `SELECT` on `album` and `album_asset` (§7). Rules on people need Immich's faces. An Immich update can take
either away. The builder then cannot tell which new photos the rule would leave out, so **no new photo comes** until the
rule can be asked again or is taken out:

- The photos of the last map stay. For a rule on a person the last map itself knows who is on them, so those stay out.
  For an album it does not know, so a rule that was saved after the last map was made leaves nothing out yet.
- Without a last map there is no build.
- "Status" in the settings and a notice on the map say so ([api.md §17](api.md#17-get-apistatus)). The builder also logs
  the number of rules, and the API counts album rules in `albumsIgnored`.
- "Sources" shows such rules in one row per kind ("2 albums that Immich does not show now"), also those on an album or a
  person that Immich has deleted. Unchecking the row and saving takes them out. *Why:* the lists come from Immich, so an
  old rule would else be in no list and hold new photos back for ever.

Without a rule on an album, a missing grant changes nothing: "Sources" has a note at the album list.

## 4. Writing, history and whose rules

`PUT /api/sources` writes the file ([api.md §13.2](api.md#132-put-apisources)):

1. A temporary file in the same folder, mode `0644`, `fsync`, `rename` over `sources.json`, `fsync` of the folder. A
   crash leaves the old file or the new one, never half of one. *Why `0644`:* the builder can run as
   another user than the API (10001), also as a root without any capability, and could not read a `0600` file then.
2. A copy as `history/sources-<revision>.json`, in the same way. The 5 newest copies stay. A failed copy is logged and
   does not undo the save.

A `PUT` names the revision its page read. When another revision is saved by then, the API answers `409 sources_changed`
and writes nothing, so a second tab never overwrites a choice it did not see.

Going back by hand: copy a history file over `sources.json`. Its revision is lower than the
history's; the next save still takes a new number.

**Whose rules.** Folders, albums and people are those of one Immich account ([api.md §15](api.md#15-one-immich-account)).
`sources-owner.json` next to the rules file says which one, for the file and its history together, in the form of
[`owner.json`](snapshot.md#25-whose-photos-ownerjson). *Why a file of its own:* the rules file keeps its format, so an
older version can still read it, and the copies in `history/` are covered too. Only the API writes it.

- **No such file**, or one that cannot be used: the rules are of the account whose map is in `snapshots/`, else of the
  account that is shown. The API writes that down when it starts, before it asks Immich anything, and changes nothing else.
  So an update keeps every rule. The builder goes by the same mark.
- **No usable `sources-owner.json`, but there is an `other-accounts/`:** the file got lost after a change of account.
  Without rules next to it, the API writes the account that is shown, and gets its rules back. With rules next to it,
  while the account they would be of has its own in `other-accounts/`, nobody knows whose they are. The API then moves
  nothing and answers `503 sources_unwritable`, and there is no new map. By hand: delete `sources.json` and `history/`,
  and the account that is shown gets its own rules back, or starts empty.
- **Another account is shown:** the API moves the rules file and `history/` to `other-accounts/<mark>/`, where `<mark>` is
  the `owner` of `sources-owner.json`, and then writes the new owner. "Sources" starts empty for an account that had no
  rules here. That folder holds folder paths and ids of the old account; delete it when nobody needs it.
- **An account is shown again:** after the new owner is written, the API moves the rules and history of exactly that
  account back. *Why by itself:* one wrong API key would else be enough to put photos that somebody left out on the next
  map. The rules of an account are never offered to another one.
- **A move that stops halfway** goes on at the next request or the next look at the map. While `other-accounts/<mark>/`
  of the owner still holds rules, the file counts as damaged without a good copy (§2): no new map, and never "nothing is
  left out". When a move fails, the API neither offers nor changes the rules (`503 sources_unwritable`).
- **While nobody knows the account**, the API neither offers nor changes the rules.
- The builder does not use rules of another account, and does not stop on them when they are damaged. When it sees before
  the API does that an account is back, it reads the rules in `other-accounts/<mark>/`, and moves nothing.

## 5. The builder

The builder reads the file once per build, before anything else. It decides whether the rules count (§2, §4) as soon as
it knows the account.

- The rules become one `AND NOT (…)` clause next to `VISIBLE_ASSETS`, in each of its four data queries (`WAITING_SQL`,
  `ASSETS_SQL`, `FACES_SQL`, `EMBEDDINGS_SQL`). The values go in as query parameters, never into the SQL text.
- Without rules the queries have only the filter on the account.
- The change signature gets `;sources=<16 hex digits of a hash of exclude>` when there are rules. A save therefore
  makes the next scheduled build run, even when no photo changed.
- Log: `sources: leaving out by 2 folders, 1 types`. Counts only, never a path, a name or an id.

## 6. The web app

"Sources" is a part of the settings dialog. It shows only when `/api/current` says `features.sources: true`.

- It lists the folder tree with the number of stars below each folder, the albums that hold a photo of the account, the
  named people (most photos first, with a search field), the two types and a list of periods. Each choice has a
  checkbox. A checked folder covers its subfolders: they show as checked and cannot be unchecked on their own.
- "Save" sends the rules. After a save the page asks `/api/hidden` again for its own snapshot version.
- The hidden points are removed from the map at once. Their legend value becomes "left out", so the page's mask, the
  legend counts and the people list follow. Positions do not change: the note under "Save" says the layout follows
  at the next build.
- A `missing` file shows that nothing is left out yet. With `restored` and `corrupt` the block says that the file is
  damaged and what applies now (§2), and "Save" works without a change.

## 7. Database grants

| Table | Needed for |
|---|---|
| `asset` (`ownerId`, `originalPath`, `originalFileName`, `type`, `localDateTime`, `fileCreatedAt`) | folders, types, periods |
| `asset_face` | people |
| `person` | the people list |
| `album`, `album_asset` | albums |
| `album_user` (`albumId`, `userId`) | the album list, when several accounts have photos ([api.md §15](api.md#15-one-immich-account)) |

`starlightbox setup-db` grants access through `pg_stat_scan_tables` to the tables that exist (ADR 0011).
Only setup runs `GRANT`. A build needs `asset.originalPath` and `asset.originalFileName`. A login made by hand can
omit all three album grants. The schema check refuses write access to the album tables even when albums are off.

## 8. Private data

Folder paths, album names and person names leave the database only in the answers of `GET /api/sources`, to the
logged-in browser. Ids leave it only in that answer and in the rules file. No log line carries a rule value
or a name: they log counts, a revision, the name of a bad field or an error's type. The tests check this for the API
and the builder.

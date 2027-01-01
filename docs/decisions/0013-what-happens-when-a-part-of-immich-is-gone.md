# 0013 — When a part of Immich is gone, the map keeps what it had and new photos wait where nobody can judge them

Status: accepted
Date: 2026-12-27

## Context

The app reads Immich's own tables. An Immich update can make a table again (our right to read it is then gone), rename a
column, or move something elsewhere. Until now one missing column stopped every build: no new photos, and only a line in
a log that says so. Most people will update Immich without knowing that this app reads its tables.

Most of what we read is decoration: people, places, captions, cameras. Some of it is not. Whose a photo is, whether it
is hidden, archived, locked or trashed, and which photos of a stack are behind the first one decide what may be seen.

## Decision

**Three parts are required:** photos, files and embeddings. Without one there is no build and the last map stays. **Six
are optional**, each on its own: faces, places, captions, cameras (with file sizes, which find exact copies), stacks,
albums.

**What the map had, it keeps.** While a part is off, a photo of the last map gets what that map says about it. The
builder reads that from the current snapshot, so there is no second store, and it goes from map to map for as long as it
takes. A new photo has nothing for that part until it is back. Nothing about the layout changes, so there is no refit.

**A photo that nobody can judge does not show.** Two optional parts also hide photos:

- *Stacks.* The table cannot be read: a new photo comes only when it is in no stack. The column `asset.stackId` is gone,
  so nobody knows which photo is in a stack: a photo comes when it was on the last map, or was uploaded after the last
  map that still knew. A photo behind a stack is neither.
- *A rule in "Sources" on people or albums* that cannot be asked: no new photo at all until it can. A first map is
  refused.

**The columns that say whose a photo is and whether it may be seen are never optional**: `id`, `ownerId`, `visibility`,
`deletedAt`, `isOffline`, `status`. Without one the API stops searching too.

**Immich's version is shown and decides nothing.** The tables say what works.

**The user sees it in the app.** The builder writes one small file beside the snapshots, with codes and times only. The
web app has the words.

## Alternatives rejected, and why

- **Build without the part and leave it empty.** Simple, and one bad update would take every person and place name from
  the map until somebody finds out.
- **Stop at anything missing, as before, and only say so.** Safe, but a renamed column of the camera then stops new
  photos for as long as a new version of this app takes.
- **Keep a copy of the people and places in `state/`.** A second store of private data that can differ from the map. The
  snapshot has it already.
- **Ignore a rule that cannot be asked**, as the builder did with albums before this. A photo from an album that
  somebody left out would then appear, which is exactly what they asked us to prevent.
- **Decide by Immich's version.** Versions do not say what the database looks like after a restore, a half-done update
  or a lost right, and every new Immich would need a new version of this app first.
- **Put the status in `state/`.** The web app of a two-container installation does not have that folder, on purpose.

## Consequences

- A person renamed in Immich, or a photo moved to another place, does not change on the map while that part is off.
- With a rule that cannot be asked, new photos stay away. The status says so and the map shows a notice. "Sources" can
  take such a rule out, also when Immich lists the album or the person no longer.
- A rule on an album that was saved after the last map was made takes nothing out while the albums are gone: that map
  does not know who was in the album, and its photos were on it before.
- With the stacks' column gone, an old photo that was not on the last map (just taken out of the trash, for example)
  waits. A photo that is put behind a stack after the upload shows until the column is back. Immich itself shows it in
  the stack.
- A person who got a photo between the last map and the loss is not known either, so a rule on that person cannot take
  that photo out. It takes out what the last map knew.
- A new column in a query belongs to the part of its table, unless `_COLUMN_PARTS` in `core/…/immich.py` says otherwise.
- The runs say in a log which table or column is gone; the status names only the part.

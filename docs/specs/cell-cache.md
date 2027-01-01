# Cell cache

The cell cache holds one small WebP picture, a *cell*, per asset that has a thumbnail. The builder makes the cells from
Immich's thumbnails, read from a mounted folder or through Immich's API (section 4), and the API serves them through
`POST /api/cells` ([`api.md`](api.md) §8). This file
specifies where they live, how they are named, how the builder reads the thumbnails, and when cells are replaced or
deleted, so the builder and the API agree without reading each other's code.

The builder's code is `builder/src/constellation_builder/cells.py`, and `immich_thumbs.py` next to it for the API.

## Contents

1. [Location and names](#1-location-and-names)
2. [How the API finds a cell](#2-how-the-api-finds-a-cell)
3. [What a cell is](#3-what-a-cell-is)
4. [Reading a thumbnail](#4-reading-a-thumbnail)
5. [Filling the cache](#5-filling-the-cache)
6. [Writing a cell](#6-writing-a-cell)
7. [Replacing and deleting cells](#7-replacing-and-deleting-cells)
8. [Limits](#8-limits)

## 1. Location and names

Cells live flat in `<data>/cells/`, next to `<data>/snapshots/` ([snapshot.md §2.1](snapshot.md#21-layout)). They
are not part of a snapshot and are not versioned by snapshot: the cache is keyed by asset, so one cell serves every
version that shows the asset.

```
<data>/cells/
  0f1e2d3c-4b5a-4968-8776-655443322110-9c0e51a7.webp     a cell
  .0f1e2d3c-…-9c0e51a7.webp.3fa9c0d18e2b4a77.tmp         a cell being written (never served)
```

**Name:** `<uuid>-<thumbVersion>.webp`.

- `<uuid>` is the asset's UUID in canonical form: lower case, with hyphens ([api.md §1](api.md#1-conventions),
  [snapshot.md §7](snapshot.md#7-idsbin)).
- `<thumbVersion>` is the point's `thumbVersion` from `points.bin` ([snapshot.md §5](snapshot.md#5-pointsbin)) as
  exactly 8 lower-case hex digits, zero-padded (`format(v, "08x")`). It is never `00000000`: `0` means the asset has
  no thumbnail row, and such an asset has no cell.
- Pattern: `^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-[0-9a-f]{8}\.webp$`, with
  `00000000` excluded.

*Why the version is in the name:* Immich gives a new thumbnail a new `updatedAt`, so the next snapshot carries a new
`thumbVersion`, so the API looks for a new name. A stale cell can never be served for a new thumbnail, and nothing
has to be invalidated.

Files are `0644` (whatever the umask), the folder `0755`. The folder holds only cells and temporary files; the builder
leaves any other file alone and the API never opens one.

## 2. How the API finds a cell

For each requested index of `POST /api/cells`:

1. Take the point's UUID (`ids.bin`) and `thumbVersion` (`points.bin`) from the requested snapshot version.
2. `thumbVersion` is `0` → status `1` (`none`). No file is opened.
3. Otherwise derive the name (section 1) and open exactly `<data>/cells/<name>`. The API never lists the folder.
   - The file does not exist → status `2` (`pending`).
   - Open it with `O_RDONLY | O_NOFOLLOW`, accept only a regular file (`fstat` on the descriptor) of 1 to 65,536 bytes,
     read at most 65,537 bytes. Anything else (a symlink, not a regular file, empty, over 64 KiB, a read error) →
     status `3` (`error`).
   - Otherwise → status `0` (`ok`) with the bytes as the payload.

The API mounts `cells/` read-only. It does not check that the bytes are a WebP; the client's `createImageBitmap` does.

## 3. What a cell is

- The thumbnail decoded with Pillow (WebP or JPEG only: the formats Immich writes; anything else is a decode error).
  A mode other than RGB or RGBA is converted to RGB, or to RGBA when it has transparency.
- Resized with Lanczos to **128 px on the long side**, the aspect ratio kept: the short side is
  `round(short × 128 / long)`, at least 1, so it is within one pixel of the exact ratio. A thumbnail smaller than
  128 px is scaled up the same way, so every cell has a long side of exactly 128 px.
- Encoded as WebP, **quality 80**, method 4 (Pillow's default). No metadata.
- **At most 64 KiB** (65,536 bytes; api.md §8). A larger cell is not written and is counted (section 5).

A cell takes 2.5 kB on average, and about 6 kB at most.

## 4. Reading a thumbnail

There are two sources. Both give the same file of Immich, so the cells are the same byte for byte.

| Setting of the builder | Source |
|---|---|
| `STARLIGHTBOX_THUMBS` is set | the mounted folder there (section 4.1), whatever else is set |
| not set, and `STARLIGHTBOX_IMMICH_URL` and `STARLIGHTBOX_IMMICH_API_KEY` both are | Immich's API (section 4.2) |
| none of the three is set | the mounted folder at `/data/thumbs` |

One of the last two without the other is a configuration error.

**JPEG XL.** Immich v4 can write its thumbnails in this format. Pillow 13 cannot read it, so such a thumbnail is a
`decode_error`, and the log says how many there are and what to change in Immich.

### 4.1 From a mounted folder

Immich's folder with thumbnails is next to its `backups/`, which holds full database dumps. The paths come from Immich's
database (`asset_file.path`), so they are untrusted data. Mount only the `thumbs/` folder in the builder's container,
read-only, at `/data/thumbs/`: the same path Immich uses, so the mapping below is then the identity.

**The path** (on the string only, before any file system call):

1. It must be a non-empty string without NUL, CR or LF.
2. It must start with exactly `/data/thumbs/`, the trailing `/` included, so `/data/thumbsX/…` is refused.
3. The rest must have no `..` component.
4. The mount root (`/data/thumbs/`, another folder in tests) plus the rest, by string concatenation (never
   `os.path.join`, which would let an absolute rest replace the root), goes through `os.path.normpath` and must still
   start with the mount root followed by `/`. This also refuses the root itself (`/data/thumbs/` or `/data/thumbs/.`).

A path that fails is counted as `unsafe_path` and not opened.

**The open:**

- `os.open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK | O_NOCTTY)`. `O_NOFOLLOW` refuses a symlink as the
  file itself. `O_NONBLOCK` keeps a FIFO from blocking the open; it changes nothing for a regular file.
- `fstat` on the open descriptor: anything but a regular file (a directory, a FIFO, a device, a socket) is refused
  before a byte is read. There is no separate `stat` or `exists` before the open: a check on the path and a read of
  the path could see two different files.
- Read at most 1 MiB + 1 byte. A thumbnail over 1 MiB is refused (`thumb_too_large`); Immich's are ≈ 15 kB.
- A thumbnail that declares more than 4,000,000 pixels is not decoded (`decode_error`): a small file can declare a
  huge canvas, and 8 threads decode at once. For a WebP the size is read from the header of its first chunk (`VP8 `,
  `VP8L` or `VP8X`) before Pillow sees the bytes, because Pillow's WebP plugin allocates the whole canvas inside
  `Image.open`; a WebP whose first chunk is none of these is a `decode_error`. A JPEG is checked right after
  `Image.open`, which only parses its markers.

**Never:** list, walk, glob or `stat` anything on the thumbs mount. The builder opens each thumbnail by the path its
database row gives, once, and nothing else. It never mounts, opens or names `backups/`: only `thumbs/` is mounted, and
rules 2–4 keep every path inside it.

### 4.2 Through Immich's API

`GET <immich>/api/assets/{uuid}/thumbnail?size=thumbnail&edited=true`, with a key that needs `asset.view`. The cell
fill sends nothing else to Immich and needs no mount, so it can run as an ordinary user (uid 10001). The builder's one
other request is the word search for names ([snapshot.md §11.4](snapshot.md#114-names)), which needs `asset.read` too.

- `edited=true` gives the edited thumbnail when there is one. That is the row whose `updatedAt` makes `thumbVersion`.
- The caps on bytes and pixels, and the decoding, are those of section 4.1. The path in the database is not used.
- Redirects are not followed, so the key never goes to another address. No proxy or password comes from the environment.
- 4 requests at a time, over connections that stay open. Limits: 30 s to connect, for each read and for the whole body.
- No answer, a broken answer, `5xx`, `429` and `408` are Immich's trouble. All 4 wait 1 s, then twice as long each time
  up to 60 s, or as long as `Retry-After` says up to 300 s. Then the same photo is asked again.
- So is every answer that is not Immich's own: a redirect, a web page with status 200, or a `404` that is not JSON. A
  reverse proxy gives those while Immich restarts, and they say nothing about the photo.
- An answer that took longer than 2 s is followed by a rest of the same length, at most 10 s.
- A `400` or `404` in JSON (gone, or another account's photo) is that photo's `read_error`. So is a third failure of
  one photo while others were answered.
- The fill stops, and the next run goes on, when Immich refuses the key (`401`, `403`), when it gave no answer for 10
  minutes, or when it refused the first 200 photos (all of them in a smaller library) and no cell exists yet: then the
  address or the account is wrong. The log says which.
- Logs hold a status or the type of an error, never the address, the key or an id.

**The data folder of an ordinary user.** The builder writes there and the API, which is uid 10001, reads it. The
builder's image starts as root, because often only root can read a mounted folder of thumbnails: run it with `--user
10001:10001`.

- A new named Docker volume at `/data` gets that owner from either image. `NUMBA_CACHE_DIR` must be a folder this user
  can write too, for example `/data/numba`.
- A bind-mounted folder must belong to that user before the first build: `sudo chown -R 10001:10001 <folder>`.
- The same command is needed once, with no build running, for a folder or volume that a builder running as root filled
  earlier. Without it the build stops at once and names the command.

## 5. Filling the cache

`fill_cells(sources, cells_dir, should_stop=…)` takes, per asset of the new snapshot that has a thumbnail row, its
UUID, `thumbVersion` and thumbnail path.

- **After the map.** The builder publishes the snapshot first and fills the cells afterwards. Until a cell is there the
  API answers `pending` (section 2), also when the folder does not exist yet. Over the API a first fill takes minutes to
  hours. Such a fill logs every 5 minutes how far it is.
- **Parallel.** From a mount: 8 workers (parallel reads overlap network storage latency). Over
  the API: 4. Each worker reads a thumbnail, makes the cell and writes it, so reading and cell making overlap in one
  pool. At most one file per worker is in flight.
- **Resumable.** At the start the builder lists its own `cells/` folder once. An asset whose cell for its current
  `thumbVersion` is already there is not read again. A crashed or stopped fill loses at most the files in flight.
- **Stopping.** `should_stop()` is called before each file is handed to a worker. Once it returns true, no new file
  starts, the files in flight finish, and the fill reports `stopped`. Over the API it is also called every second while
  the workers wait, and it ends their pauses. The builder command wires it to the pause file
  ([lock-helper.md](lock-helper.md)) and `MemAvailable`, so a fill stops while something else needs the machine and the
  next run goes on where it stopped.
- **Room for a new build.** A fill holds the build lock, and over the API a first one can take hours. In a scheduled run
  (`--if-changed`) it therefore looks every 30 minutes whether Immich or the source rules changed. If so it stops, and
  the next run builds the new map and goes on with the cells. A run without that flag fills to the end.
- **A mount that is away.** When not one thumbnail of a first fill can be read from the mounted folder, the fill reports
  `stopped` with a warning, and the next run tries again. When the cache has cells already, only the warning is
  logged. The builder never changes to the API by itself, and no cell is deleted because its thumbnail cannot be read.
- **Failures** are counted per reason and not retried within the run; the next run tries them again: `unsafe_path`,
  `not_regular`, `read_error`, `thumb_too_large`, `decode_error`, `too_large` (the cell is over 64 KiB). A point
  whose cell failed stays `pending` for the API. An error writing to the cache itself (a full disk) is not a per-file
  failure: the fill stops with an error. That error carries no file name (a cell's name holds the asset's UUID), so
  the caller can log it; the cleanup raises its errors the same way.
- **Logs carry counts only:** how many cells were wanted, present, read, written, replaced and failed per reason. Never
  a UUID, a path or image data.
- The same asset twice in one fill is filled once; the same asset with two different `thumbVersion`s is a caller
  error.

## 6. Writing a cell

1. Create `.<name>.<16 random hex digits>.tmp` in `cells/` with `O_CREAT | O_EXCL | O_NOFOLLOW`, set mode `0644`,
   write, `fsync`.
2. `rename` it to `<name>`. The API sees either no cell or the whole cell, never half of one.
3. After the fill, `fsync` the folder once.

A temporary name starts with a dot and ends in `.tmp`, so it never matches the cell pattern. The next fill or cleanup
deletes temporary files a crash left behind. One builder runs at a time ([snapshot.md
§2.3](snapshot.md#23-writing-a-version-and-swapping-current)), so no other writer owns them.

## 7. Replacing and deleting cells

- **A new thumbnail.** When the fill writes the cell for an asset's new `thumbVersion`, it deletes that asset's older
  cells right away. A version still served that shows the old `thumbVersion` then answers `pending` for that point,
  and the client keeps the thumbhash or asks `/api/thumb`. An older cell found next to a present current one (a crash
  between the rename and the delete) is deleted too.
- **Cleanup after a build.** After the snapshot cleanup ([snapshot.md
  §2.3](snapshot.md#23-writing-a-version-and-swapping-current) step 7) has decided which versions stay,
  `cleanup_cells(cells_dir, kept_versions)` reads `ids.bin` and `points.bin` of every kept version (after checking their
  manifest and SHA-256) and deletes every cell that none of them refers to, plus leftover temporary files. It lists only
  its own `cells/` folder. With no kept version it refuses to run rather than delete every cell. A cell deleted while a
  client still shows a version that was just dropped answers `pending`, then `404 snapshot_gone` once the API's 30 s
  poll drops the version.

## 8. Limits

- **A long fill keeps the build lock.** While a first fill over the API runs, new photos come on the map up to 30
  minutes later than usual, plus the time to the next scheduled run (section 5).
- **Symlinks above the file are followed.** `O_NOFOLLOW` covers the last path component only. A symlinked folder inside
  `thumbs/` would be followed, and on a network mount that passes symlinks through, the kernel resolves its target in
  the builder container's own file system. `backups/` stays out of reach because the container does not mount it; a
  relative link to `../backups/` finds no `backups/` there. Files of the container itself could be opened, but their
  bytes leave the builder only as a cell, so only a file that decodes as a WebP or JPEG within the caps of section 4
  could show up. Only a writer to the upload storage could plant such a link; Immich writes plain files and folders.
  Refusing them would mean opening each folder of the path with `O_NOFOLLOW` (extra opens per thumbnail on a network
  mount).
- **Device nodes are opened before they are refused.** The `fstat` check needs an open descriptor, so a device node
  under `thumbs/` would be opened (and closed) once, which for some devices has side effects. Only a writer to the
  upload storage could plant one. Mounting `thumbs/` with `nodev` in the builder container makes such an open fail.
- **No EXIF rotation.** Immich writes its thumbnails already rotated, so the cell keeps the thumbnail's orientation.
- **Sizes.** Roughly 125 MB for 50,000 cells (at ~2.5 kB per cell).

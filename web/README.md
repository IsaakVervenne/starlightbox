# Starlightbox web

The front end: Vite 6, React 18 and plain three.js. The project's rules and commands are in [`AGENTS.md`](../AGENTS.md).

## The dev server on the fixture snapshot

`npm run dev` needs no API: it answers the API routes the front end calls itself, from a synthetic snapshot in
`fixtures/`. The client uses the production URLs, all relative, so nothing changes with the real API:

| Route | Answer ([`docs/specs/api.md`](../docs/specs/api.md)) |
|---|---|
| `GET /api/current` | §7.2: the fixture's `current` version; `immich` is `http://immich.invalid`; `503 no_snapshot` without `current` |
| `GET /snapshots/{version}/{file}` | §7.1: `manifest.json` and the six data files, with the API's headers (`Content-Encoding: gzip` for the captions) |
| `POST /api/cells` | §8: the fixture's 32 cells from `cell-cache/`; status `none` for a point with `thumbVersion` 0. Every other point gets a drawn test picture (a PNG: its thumbhash at its aspect ratio, an F in the top-left corner and four sRGB swatches, `drawCell`); `handle()` without `draw` answers `pending` for them instead, as an API whose cell cache is still filling. Every §8.1 error: `bad_origin`, `bad_content_type`, `too_large`, `bad_request` (also for `7.0` and `true`), `too_many_indices`, `snapshot_gone`, `bad_index`, `no_snapshot` |
| `GET /api/thumb/{uuid}` | §9: the point's 128 px cell, or its drawn test picture (`image/png`), stands in for both sizes. Without either: `404 asset_gone` when `thumbVersion` is 0, else (only `handle()` without `draw`) `502 immich_unavailable` (`Retry-After: 30`), as the API answers without Immich. `400 bad_size`, `400 bad_version`, `404 unknown_asset` |
| `GET /api/video/{uuid}` | §14: the same small synthetic video (`dev/video.webm`, drawn frames) for every point that is a video, whole or the part one plain `Range` asks for (`206`; `416` past the end). `404 unknown_asset` for a photo or an unknown id |
| `GET /api/search?q=&k=` | §10.2 without a model: the captions of `current` that share a word with `q`, ranked by the cosine of the two word sets, ties by point order. `400 bad_query`, `400 bad_k` |
| `GET /api/similar/{uuid}?k=` | §10.3: the nearest points by `umap3` distance, the point itself left out, score `1 / (1 + distance)`. `400 bad_k`, `404 unknown_asset` |
| `/api`, `/snapshots` and any other path under them | `404 not_found` in the api.md §2 error shape; a known path with another method `405` with `Allow` |

`HEAD` works on every `GET` route. There is no login in the dev server, so it never answers `401`. The search and
similar scores are stand-ins: they keep the §10.1 shape and order, not the meaning of a cosine on embeddings.

```bash
cd web
npm run dev                                             # serves fixtures/snapshot-2000 (2,000 points)
STARLIGHTBOX_FIXTURE_DIR=fixtures/other npm run dev    # another folder, relative to the repository root
```

`STARLIGHTBOX_FIXTURE_DIR` names a folder laid out like `<data>/snapshots/` (a `current` symlink and version
folders). A relative path starts at the repository root, not at `web/`. To measure with a larger synthetic snapshot,
generate one outside git and point the variable at it:

```bash
uv run python -m constellation_core.fixture --points 50000 ~/.cache/constellation/snapshot-50000
STARLIGHTBOX_FIXTURE_DIR=~/.cache/constellation/snapshot-50000 npm run dev
```

Only synthetic snapshots belong here. A real snapshot holds private data and never goes into the repo.

## The plugin never ships

The routes come from `dev/fixtureApi.js`, a Vite plugin with `apply: 'serve'`: it runs inside the dev server only, and
nothing under `src/` imports it. `vite build` leaves it out, and the fixture never lands in `dist/`. The last test of
`dev/fixtureApi.test.js` runs the real build into a temporary folder and fails if the output holds a file from
`fixtures/` or the string `fixtureApi`.

## Calling the API after the snapshot

- `src/lib/api.js`: `request`, `getJson`, `postBinary`, `search`, `similar` and `thumbUrl`, all with relative URLs.
  Every failure is an `ApiError` with `code` (api.md §2, or `network`, or `bad_response` for an answer outside the
  contract), `status`, a `message` in the language on screen that can be shown as is, and `retryAfter` in seconds. A `401` sends the
  browser to `/login?next=…`. An abort through `signal` rejects with the `AbortError` itself.
- `src/lib/cells.js`: `readCells` reads a `POST /api/cells` body (api.md §8.2) and rejects a body that breaks a reader
  rule. `createCellQueue` batches the wanted indices (at most 256, none twice), never asks again for `none` and
  `error` in its version, asks a `pending` index again only after 30 s or the API's `Retry-After`, and leaves every
  index of a failed request `pending`. A `401` or `404 snapshot_gone` closes the queue.
- `src/lib/thumbhash.js`: the ThumbHash decoder (Evan Wallace, MIT), vendored from the `thumbhash` 0.1.1 package
  unchanged, plus `thumbHashAt` for a point of `thumbhash.bin`. A test pins the vendored block by its SHA-256.

`node scripts/bench/thumbhash.bench.js` (from `web/`) times the decoder on every thumbhash of the
fixture.

## Reading a snapshot

`src/lib/snapshot.js` reads snapshot format 1 ([`docs/specs/snapshot.md`](../docs/specs/snapshot.md)):

- `loadSnapshot({ fetch, onProgress })` fetches `/api/current`, the manifest, then `points.bin`, `people.bin`,
  `ids.bin` and `thumbhash.bin` in parallel. It returns `{ version, versions, immich, manifest, n, sections }`, with
  one typed-array view per section (`sections.points.umap2`, `sections.people.offsets`, …).
- `loadCaptions(version, n)` fetches `captions.json.gz` once per version and checks it has `n` entries.
- `readSections` and `uuidAt` are the reference reader of snapshot.md §15.

Every failure is a `SnapshotError` whose `code` comes from api.md §2. When the API sent no such code, it is `network`,
`bad_snapshot` or `bad_response`. Its `message` is in the language on screen and can be shown as is. A `401` sends the browser to `/login`.

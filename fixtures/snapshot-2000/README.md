# Fixture snapshot: 2,000 synthetic points

A snapshot of format 1 ([`docs/specs/snapshot.md`](../../docs/specs/snapshot.md)) for the builder, API and web tests,
so they run without Immich. Everything in it is made up by a seeded generator: random UUIDs, "Person 7", "Place 3",
"Country 2", lorem-style English captions and drawn shapes. Nothing comes from a real library.

```
snapshot-2000/
  current -> 20261208T120000Z-3a523c    relative symlink, as in <data>/snapshots/ (§2.1)
  20261208T120000Z-3a523c/              the version folder: manifest.json and the six data files
  cell-cache/<uuid>.webp                32 cells of 128 px for points that have a thumbnail row
```

The folder works as a `snapshots/` directory as it is. The cells sit next to it as `<data>/cells/` sits next to
`<data>/snapshots/`. The fixture uses `cell-cache/` because `.gitignore` excludes every `cells/` folder to keep private
photos out of git. The cell file name here is the point's UUID only. The real cache adds the
`thumbVersion` (`<uuid>-<8 hex digits>.webp`, [`docs/specs/cell-cache.md`](../../docs/specs/cell-cache.md) §1).

The fixture covers every sentinel and flag of the spec: no GPS, noise, no thumbnail row, no thumbhash, video,
favourite, duplicate group, archived, exact copies (one point past the 255 cap), several people, unnamed people, a
muted constellation, a constellation whose naming failed, override and c-TF-IDF names, `0xFFFF` in every dictionary
column, NaN coordinates, dates before 1970. `core/tests/test_fixture.py` checks that list.

## Regenerate

```bash
uv run python -m constellation_core.fixture fixtures/snapshot-2000                              # stdlib only
uv run --with pillow python -m constellation_core.fixture --cells fixtures/snapshot-2000        # plus the cells
```

Same seed, same bytes: a test regenerates the snapshot and compares it with these files, so change the generator and
the files in one commit. The cells are not compared byte for byte (WebP output depends on the libwebp version); a
test checks that they are WebP files of the expected points.

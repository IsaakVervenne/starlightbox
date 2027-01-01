# Override file (format 1)

A small TOML file that you edit by hand to rename a constellation or mute it. The builder reads it on every build and
applies it to the constellation dictionary of the snapshot ([`snapshot.md`](snapshot.md) §11.2, §11.4, §11.5). It is not
part of the snapshot, and nothing writes it: no API, no builder step. *Why it exists:* a library can have a
constellation of failed photos (blurred, blank), which is best kept out of the way. Code:
`builder/src/constellation_builder/overrides.py`.

## 1. Where it lives

The builder's configuration names the path (`STARLIGHTBOX_OVERRIDES`, default `/config/overrides.toml` inside the
builder container). A missing file means no overrides; that is the normal state.

## 2. Format

UTF-8 [TOML 1.0](https://toml.io/en/v1.0.0), read with Python's standard `tomllib`; a leading byte order mark is
allowed. One table per constellation, named by the constellation's key:

```toml
# The pocket shots: a clearer name, and out of the way.
["k:12"]
name = "Blurred and blank shots"
hide = true

# Keep the c-TF-IDF name, only show it faint.
["k:40"]
dim = true
```

The quotes around the key are required: TOML reads a bare `[k:12]` as a syntax error.

| Field | Type | Meaning |
|---|---|---|
| table name | `k:<id>` | the constellation key of snapshot.md §11.2: `id` a positive integer without leading zeros, at most 9 digits |
| `name` | string | after trimming, 1–200 characters (code points), no control characters (tab, newline, NUL). Replaces the c-TF-IDF name; the entry gets `nameSource: "override"` |
| `dim` | boolean | `true` → `muted: true` |
| `hide` | boolean | `true` → `muted: true` |

Every field is optional; a table with none changes nothing. `dim` and `hide` both become the one `muted` flag
(snapshot.md §11.5): the snapshot does not tell them apart, and whether a muted constellation is left out of the default
legend is the UI's choice. Keeping both words lets the file say which was meant; a later format could separate them
without changing the file.

## 3. What the builder does with it

For each constellation of the build:

| Override | `name` | `nameSource` | `muted` |
|---|---|---|---|
| none | the c-TF-IDF name, or `null` | `"ctfidf"`, or `null` with a `null` name | `false` |
| with `name` | the override's name, trimmed | `"override"` | `dim` or `hide` |
| without `name` | the c-TF-IDF name, or `null` | as without an override | `dim` or `hide` |

A `null` name still shows the "Constellation <id>" placeholder (snapshot.md §11.4), muted or not.

The key is the stable constellation id. A refit keeps an id when its cluster matches an old one at Jaccard
≥ 0.5; an id that loses its match is never issued again (snapshot.md §11.2).

**An entry follows its constellation through a looser match** ([ADR
0007](../decisions/0007-override-carry-at-jaccard-0-3.md)). When a refit leaves an old id without a match, and a new
cluster with a fresh id overlaps it at Jaccard ≥ 0.3 (one to one, only among the ids the 0.5 matching left over), the
fresh id inherits the old id: its builder name and its override entry. The fresh id is the constellation's key from then
on, so the file needs no edit. The builder remembers the old ids (its `predecessors`, nearest first, saved with the
fit), so this holds on every later build and through several refits:

| The constellation `k:13` (fresh, inherited from `k:12`) | Entry used |
|---|---|
| the file has `["k:13"]` | `k:13`: its own entry always wins |
| no `["k:13"]`, the file has `["k:12"]` | `k:12` |
| neither, but `k:12` had itself inherited from `k:5`, and the file has `["k:5"]` | `k:5` |
| none of them | none |

One whole entry applies, never fields from two. Each refit logs how many fresh ids inherited (`… 27 new (6 inherit a
lost id's name and override)`), and each build how many entries applied through an older id
(`overrides: 6 applied through an older id (a refit's looser match)`).

An entry that no constellation uses, directly or through a predecessor, has lost its constellation for good. Such
entries are counted on every build: `overrides: 2 overrides without a constellation`. They stay in the file until
you remove or re-key them. A shadowed older key (`k:12` when `k:13` has its own entry) counts here too.

## 4. Errors: forgive, and say where

Reading never fails a build. Each problem gives one log line that names a line number, a key or a field, never a value:
an override's name is somebody's own text and stays out of the logs. A bad key is repeated only when it looks like a
mistyped id (`12`, `k:012`, `c:12`); an unknown field only when it is a field name people are likely to try (`colour`,
`muted`, `names`, …). Anything else could be a name or a place typed in the wrong place, and the line gives only its
length: `bad key (21 characters, not shown)`.

| Problem | Effect | Log line (example) |
|---|---|---|
| file missing | no overrides | none |
| file unreadable (a folder, no permission) | no overrides | `overrides: cannot read the file (PermissionError); no overrides apply` |
| file over 1 MiB | no overrides | `overrides: the file is over 1048576 bytes; no overrides apply` |
| not UTF-8 | no overrides | `overrides: the file is not UTF-8; no overrides apply` |
| TOML syntax error, including a key given twice | the whole file is ignored | `overrides: syntax error at line 7; the whole file is ignored` |
| arrays or inline tables nested thousands deep | the whole file is ignored | `overrides: the file nests too deep; the whole file is ignored` |
| a key that is not `k:<id>` (`"12"`, `"k:0"`, `"k:012"`, ten digits or more) | that entry is ignored | `overrides: bad key '12' (expected "k:<id>"); entry ignored` |
| a key whose value is not a table (`"k:7" = "x"`) | that entry is ignored | `overrides: k:7 is not a table; entry ignored` |
| an unknown field | that entry is ignored | `overrides: k:7 has an unknown field 'colour'; entry ignored` |
| `name` not a string, or empty or over 200 characters after trimming | that entry is ignored | `overrides: k:7 field name must be 1-200 characters after trimming; entry ignored` |
| `name` with a control character (a tab, a newline from a `"""` string) | that entry is ignored | `overrides: k:7 field name has a control character; entry ignored` |
| `dim` or `hide` not `true`/`false` (also `1` or `"yes"`) | that entry is ignored | `overrides: k:7 field hide is not true or false; entry ignored` |

*Why ignore the whole entry, not only the bad field:* a half-applied entry (the name without its `hide`, say) is a
state you did not write. The log line points at the entry to fix, and the other entries still apply.

*Why ignore the whole file on a syntax error:* after a syntax error the parser cannot say which entries are intact.

*Why a long name is refused, not cut:* the cut of snapshot.md §12 is for generated names. A hand-written name that is
too long is a typo or a paste; cutting it would show text you did not choose.

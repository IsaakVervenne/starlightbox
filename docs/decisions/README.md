# Decisions (ADRs)

One file per decision with long-term consequences, named `NNNN-short-slug.md`. An ADR records **why** a
choice was made, at a point in time, and is **not edited afterwards** — if the decision changes, write a
new ADR that supersedes it. Ordinary documentation describes *how it works now* and is kept current.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-python-not-rust.md) | Python for the builder and the API, not Rust | accepted |
| [0002](0002-cpu-only-builder.md) | The builder runs on the CPU only | accepted |
| [0003](0003-search-via-vectorchord.md) | Search and "similar" run in Immich's Postgres (VectorChord) | accepted |
| [0004](0004-home-network-and-vpn-one-login.md) | Reachable on the home network and over a VPN, behind one login, never on the public internet | accepted |
| [0005](0005-api-text-embedding-without-gpu-lock.md) | The API asks Immich's machine learning for text embeddings without locking the GPU, and can be paused | accepted |
| [0007](0007-override-carry-at-jaccard-0-3.md) | Ids keep Jaccard ≥ 0.5; names and overrides also carry at Jaccard ≥ 0.3 | accepted |
| [0008](0008-street-level-map-from-one-pmtiles-file.md) | The street-level map: one PMTiles extract, served by the API, drawn by our own three.js code | accepted |
| [0009](0009-login-without-proxy-settings.md) | The login works behind any HTTPS proxy without a setting, with one password | accepted |
| [0010](0010-builder-may-search-immich-for-names.md) | The builder may send one read-only search to Immich, to name constellations without captions | accepted |
| [0011](0011-read-rights-that-survive-a-restore.md) | Read rights on Immich's tables go through a role every Postgres has, so a backup restores without ours | accepted |
| [0012](0012-search-through-immichs-own-api.md) | Search by meaning goes through Immich's own API, unless the address of its machine learning is configured | accepted |
| [0013](0013-what-happens-when-a-part-of-immich-is-gone.md) | When a part of Immich is gone, the map keeps what it had, and new photos wait where nobody can judge them | accepted |

0006 is omitted; the clustering and naming defaults it settled are documented in
[snapshot.md §11](../specs/snapshot.md#11-constellations-membership-and-names) and
[overrides.md](../specs/overrides.md).

```markdown
# NNNN — Title

Status: accepted | superseded by NNNN
Date: YYYY-MM-DD
Issue: #N, when there is one

## Context
What forced a choice. What was known and not known.

## Decision
What we chose.

## Alternatives rejected, and why
The reason each lost. This is the part that gets lost first.

## Consequences
What this makes easy, what it makes hard, what to watch for.
```

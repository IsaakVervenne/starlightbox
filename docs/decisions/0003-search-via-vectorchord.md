# 0003 — Search and "similar" run in Immich's Postgres (VectorChord)

Status: accepted
Date: 2026-12-08

## Context

Text search and "similar photos" need a nearest-neighbour search over all `vector(1024)` embeddings of the library.
Immich already keeps them in `smart_search` with a VectorChord index (`clip_index`, `vchordrq`, cosine). The API must
stay under 400 MB of memory.

## Decision

The API queries Postgres directly through the read-only role: `ORDER BY embedding <=> $1 LIMIT k`, joined with the
visibility filter, and returns asset UUIDs. Text vectors come from the `POST /predict` of Immich's machine learning (20
s timeout, one cold load at a time, and the page says that the model is loading), not from a copy of the text model of
our own. [ADR 0012](0012-search-through-immichs-own-api.md) adds a second way for installations that do not know the
address of that container.

## Alternatives rejected, and why

- **NumPy over an in-memory matrix in the API:** roughly 200 MB of fp32 for 50,000 photos in a 400 MB process, stale until
  the next build, and an fp16 copy would lose precision.
- **Our own copy of the text model:** another ≈ 2.2 GB, on a GPU that Immich already uses.

## Consequences

- Always current, no matrix in the API.
- `/predict` is internal to Immich and can change on an upgrade. A cold search loads the text model on a GPU that other
  programs may use too: [ADR 0005](0005-api-text-embedding-without-gpu-lock.md) says how search can be paused.
- With the default `vchordrq` settings and one warm-up search per pooled connection, top-50 queries stay fast with
  near-exact recall on libraries of tens of thousands of photos.

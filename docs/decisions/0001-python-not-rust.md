# 0001 — Python for the builder and the API, not Rust

Status: accepted
Date: 2026-12-08

## Context

The builder fits PCA, UMAP and HDBSCAN on tens of thousands of 1024-dimensional embeddings, decodes thumbnails and
writes a snapshot. The API serves static files, a few hundred small cells per request, and proxies search to Postgres.
The question was whether Rust would make either noticeably faster or lighter.

## Decision

Python 3.12 with `uv` for both the builder and the API.

## Alternatives rejected, and why

- **Rust for the builder:** the time goes into numeric kernels (umap-learn/numba, HDBSCAN, BLAS), image decoding
  (Pillow) and waiting for the disk and Immich. Those are compiled code or I/O in any language, and Rust has no
  mature UMAP or HDBSCAN.
- **Rust for the API:** it would save under 1 ms per request. Its memory advantage disappears because search runs in
  Postgres ([ADR 0003](0003-search-via-vectorchord.md)), so the API holds no big matrix.

## Consequences

- Where speed does depend on the language is the browser: the hot loops run in a Web Worker.
- Pickled models break on library upgrades: versions are pinned in `uv.lock`, and a failed unpickle triggers a full
  refit.

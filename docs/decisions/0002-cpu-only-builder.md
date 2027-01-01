# 0002 — The builder runs on the CPU only

Status: accepted
Date: 2026-12-08

## Context

The builder runs on the same machine as Immich, next to Immich's machine learning. Many of those machines have no GPU,
or a small one that Immich uses already. GPU versions of UMAP and HDBSCAN exist in RAPIDS cuML.

## Decision

umap-learn and the `hdbscan` package on the CPU, with at most 16 threads and a low priority. `hdbscan` rather than
`sklearn.cluster.HDBSCAN`, with `prediction_data=True`, so new photos get a constellation through
`approximate_predict` and soft membership is available.

## Alternatives rejected, and why

- **RAPIDS cuML:** 15–20 GB to install, and only for some GPUs. umap-learn cannot load cuML models. It saves little
  time on a full rebuild and competes with Immich for the GPU.
- **`sklearn.cluster.HDBSCAN`:** has no `approximate_predict`, so every new photo would need a refit.

## Consequences

- A full rebuild of a large library takes a few minutes on multi-core CPUs.
- The builder skips a run when too little memory is free, or while a pause file says so
  ([lock-helper.md](../specs/lock-helper.md)).

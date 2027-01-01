# 0005 — The API asks Immich's machine learning for text embeddings without locking the GPU, and can be paused

Status: accepted
Date: 2026-12-08

## Context

With `STARLIGHTBOX_ML_URL` set, the API sends the query to Immich's machine learning service at `POST /predict`.
The text model produces a vector for the [Postgres search](0003-search-via-vectorchord.md). Loading that model can take
seconds. Without this setting the API uses [Immich's own search](0012-search-through-immichs-own-api.md) with the same
pause checks.

The risk is a small GPU shared by several programs. Immich's models take several GB. When another program
holds most of the GPU memory, a search that makes Immich load its text model (about 2.2 GB for
`ViT-L-16-SigLIP2-384__webli`) can trigger an out-of-memory error in either program. Hosts that share a GPU often use
a lock file so that only one GPU job runs at a time.

## Decision

The API may send `POST /predict` for **text embeddings only** (search queries), without taking any lock, under these
conditions:

- the text model only; never image embeddings;
- a 20 s client timeout for `/predict`;
- when a pause file is configured, the API waits up to 5 s for a fresh `free` before a search. It checks again before
  sending the request, without waiting. If either check fails it returns `503 search_paused` with `Retry-After: 30`.

[lock-helper.md](../specs/lock-helper.md) has the format of the pause file.

### Limits of the pause check

Another program can start after the last check or before the writer reports `held`. The client timeout limits how long
the API waits. It cannot stop work already running in Immich or unload a model. Programs that need exclusive access
must also check for other GPU users before they start.

## Alternatives rejected, and why

- **The API takes the lock for each `/predict`:** another batch job can hold the lock for a long time, so a search
  would wait or fail anyway, and every search would interrupt that job's queue.
- **No check at all, like Immich's own search box:** a search during another GPU job could crash Immich's machine
  learning. The check is cheap and costs only search during those runs.
- **Our own copy of the text model in the API:** roughly 2.2 GB, against the API's 400 MB limit.

## Consequences

- Text search is off for as long as the pause file says `held`. "Similar photos" keeps working, because it needs no
  model.
- The API must learn the state without taking the lock. Even a test lock (a non-blocking `flock`, released at once) can
  make another program that also tries without waiting skip its turn. Linux lists the locks in `/proc/locks`, but only
  those whose holder is visible in the reader's PID namespace: a container sees none of the host's. So a small program
  on the host has to write the state to a file that the containers can read.
- Anything beyond text embeddings needs a new decision: image embeddings, other models, or warming the model ahead
  of a search.

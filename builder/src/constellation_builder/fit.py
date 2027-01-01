"""The full fit: star embeddings → PCA → UMAP 2D/3D/10D → HDBSCAN on 10D → membership strength.

The recipe (ADR 0002):

- PCA to 384 dimensions (the smallest that kept cosine kNN recall@15 ≥ 0.85).
- One cosine kNN graph (k = 15) on the PCA output, shared by the three UMAPs, so the graph is built once.
- UMAP 10D with ``min_dist`` 0.0 for clustering (packs points tightly, the usual setting for density clustering), 2D and
  3D with ``min_dist`` 0.1 for display. Each accepts an ``init`` array: the refit path starts from the old
  coordinates so the map stays recognisable.
- HDBSCAN on the 10D coordinates, ``min_cluster_size`` 100, ``min_samples`` 15, ``prediction_data=True`` (needed by
  ``approximate_predict`` and soft membership).
- Strength per star (snapshot.md §11.3): soft membership when it finishes within :data:`SOFT_LIMIT_S`, otherwise
  ``probabilities_``.

**Smaller libraries and other models.** Two parameters follow the input: PCA keeps min(384, width, stars - 1)
components (:func:`pca_components`), and the smallest constellation is 1 % of the stars, between 10 and 100
(:func:`min_cluster_size`). From 10,000 stars on, both are the measured values above. Below :data:`MIN_FIT_STARS` stars
there is no UMAP and no clustering: :func:`full_fit` returns a **flat** fit, the principal components as coordinates and
every star noise, so the snapshot still has every form that does not need constellations.

The parameters are module constants with their production values; tests run them as they are. ``seed`` exists for
tests only: in umap-learn a seed forces one thread, and production wants 16.

Logging: every step logs its time and aggregate counts. Nothing logs data.
"""

from __future__ import annotations

import logging
import multiprocessing
import multiprocessing.connection
import secrets
import threading
import time
import warnings
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import numpy as np

from constellation_builder.extract import EMBEDDING_DIM

log = logging.getLogger(__name__)

# --- production parameters -----------------------------------------------------------------------
#: At most this many; see :func:`pca_components`.
PCA_COMPONENTS = 384
N_NEIGHBORS = 15
METRIC = "cosine"
#: (name, n_components, min_dist). 10D is for clustering only, 2D and 3D are for display.
UMAP_FITS: tuple[tuple[str, int, float], ...] = (("10d", 10, 0.0), ("2d", 2, 0.1), ("3d", 3, 0.1))
#: ``min_cluster_size`` from 10,000 stars on; see :func:`min_cluster_size`.
MIN_CLUSTER_SIZE = 100
#: ``min_cluster_size`` up to 1,000 stars.
MIN_CLUSTER_SIZE_SMALL = 10
MIN_SAMPLES = 15
#: Fewer stars than this get a flat fit. Measured on synthetic libraries of five clusters, 3 seeds each: with 75
#: stars or fewer most runs called every star noise, with 100 they missed one or two clusters, with 150 and 200 they
#: found all of them. 200 leaves a margin, because real photos are less clearly grouped. A lower ``min_samples`` helped
#: only below 150 stars, so it is 15 for every library.
MIN_FIT_STARS = 200
#: Seconds soft membership may take before the fit falls back to ``probabilities_``. Keeps a full rebuild bounded
#: even when a library produces unusually many clusters.
SOFT_LIMIT_S = 120.0
#: The default and upper bound of the builder's threads (ADR 0002).
THREADS = 16

StrengthSource = Literal["soft", "probabilities"]
SPACES = tuple(name for name, _, _ in UMAP_FITS)


@dataclass(eq=False)
class Fit:
    """A finished full fit: the models, and per star its coordinates, constellation label and strength.

    Rows are in the order of the embeddings passed to :func:`full_fit`.
    """

    version: str  #: fit version (snapshot.md §2.2 pattern), from the fit's start time
    started_at: str  #: the fit's start time, ``YYYY-MM-DDTHH:MM:SSZ``
    pca: Any  #: ``sklearn.decomposition.PCA``, fitted on the raw embeddings
    umaps: dict[str, Any]  #: ``"2d"``, ``"3d"``, ``"10d"`` → ``umap.UMAP``, fitted on the PCA output
    clusterer: Any  #: ``hdbscan.HDBSCAN`` with prediction data, fitted on the 10D coordinates (all ``None`` if flat)
    coords: dict[str, np.ndarray]  #: ``"2d"``, ``"3d"``, ``"10d"`` → (n, dims) float32
    labels: np.ndarray  #: (n,) int32, HDBSCAN cluster, -1 for noise
    strength: np.ndarray  #: (n,) uint8, ``round(s * 255)``
    strength_source: StrengthSource
    strength_seconds: float  #: time the chosen source took (soft: including a timed-out attempt)
    strength_note: str  #: why this source; no data, safe to log
    params: dict[str, Any]  #: the parameters the fit ran with
    seconds: dict[str, float] = field(default_factory=dict)  #: per step

    @property
    def stars(self) -> int:
        return int(self.labels.shape[0])

    @property
    def flat(self) -> bool:
        """No models and no constellations: the library was below :data:`MIN_FIT_STARS`."""
        return is_flat(self.params)

    @property
    def clusters(self) -> int:
        return int(self.labels.max()) + 1 if self.labels.size else 0

    @property
    def noise_fraction(self) -> float:
        return float((self.labels < 0).mean()) if self.labels.size else 0.0


def fit_version(started: datetime) -> str:
    """``YYYYMMDDTHHMMSSZ-xxxxxx`` (snapshot.md §2.2) for a fit that started at ``started``."""
    return started.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)


def pca_components(stars: int, width: int) -> int:
    """PCA cannot give more components than the embedding has numbers, nor more than stars - 1 that carry variance."""
    return min(PCA_COMPONENTS, width, stars - 1)


def min_cluster_size(stars: int) -> int:
    """The smallest constellation: 1 % of the stars, between 10 and 100. So 100 from 10,000 stars on, as measured."""
    return min(MIN_CLUSTER_SIZE, max(MIN_CLUSTER_SIZE_SMALL, stars // 100))


def finite_rows(coords: Mapping[str, np.ndarray]) -> np.ndarray:
    """(n,) bool: the stars whose coordinates are finite in all of :data:`SPACES`."""
    return np.logical_and.reduce([np.isfinite(coords[s]).all(axis=1) for s in SPACES])


def is_flat(params: Mapping[str, Any]) -> bool:
    """Whether a fit with these recorded parameters is a flat one (module docstring)."""
    return params.get("flat") is True


def fit_width(params: Mapping[str, Any]) -> int:
    """The embedding width of a fit with these recorded parameters. An older saved fit records none; the code that
    made it could only read 1024 numbers."""
    width = params.get("width")
    return width if isinstance(width, int) else EMBEDDING_DIM


def parameters(
    threads: int, seed: int | None, epochs: int | None = None, *, stars: int = 10_000, width: int = EMBEDDING_DIM
) -> dict[str, Any]:
    """The parameters of a fit of ``stars`` stars, as ``fit.json`` records them."""
    out: dict[str, Any] = {
        "width": width,
        "pca_components": pca_components(stars, width),
        "n_neighbors": N_NEIGHBORS,
        "metric": METRIC,
        "umap": {name: {"n_components": dims, "min_dist": md} for name, dims, md in UMAP_FITS},
        "hdbscan": {"space": "10d", "min_cluster_size": min_cluster_size(stars), "min_samples": MIN_SAMPLES},
        "soft_limit_s": SOFT_LIMIT_S,
        "threads": threads,
        "seed": seed,
    }
    if epochs is not None:  # only a refit sets it; a fit.json without it used umap-learn's default
        out["epochs"] = epochs
    return out


def full_fit(
    embeddings: np.ndarray,
    init: Mapping[str, np.ndarray] | None = None,
    threads: int = THREADS,
    seed: int | None = None,
    epochs: int | None = None,
) -> Fit:
    """Fit PCA, the three UMAPs and HDBSCAN on ``embeddings`` (n, width) and compute each star's strength.

    Below :data:`MIN_FIT_STARS` rows it returns a flat fit instead (module docstring); ``init``, ``seed`` and ``epochs``
    then do nothing.

    ``init`` maps ``"2d"``, ``"3d"`` and/or ``"10d"`` to an (n, dims) start layout for that UMAP (the refit path);
    a space it leaves out starts from UMAP's default (spectral). ``threads`` is capped at what numba allows on
    this machine. ``seed`` makes the fit reproducible but single-threaded: tests only. ``epochs`` sets the UMAPs'
    ``n_epochs`` for this fit only (the refit path); ``None`` keeps umap-learn's default. The fitted models keep
    ``n_epochs = None``, so their ``transform()`` uses umap-learn's default number of epochs whatever the fit used.
    """
    import hdbscan
    import numba
    import umap
    from sklearn.decomposition import PCA
    from sklearn.utils import check_random_state
    from threadpoolctl import threadpool_limits
    from umap.umap_ import nearest_neighbors

    x = np.ascontiguousarray(embeddings, dtype=np.float32)
    if x.ndim != 2:
        raise ValueError("embeddings: expected a 2-D array")
    n = x.shape[0]
    if n == 0 or x.shape[1] == 0:
        raise ValueError("embeddings: nothing to fit")
    if not np.isfinite(x).all():
        raise ValueError("embeddings: not all values are finite")
    inits = _check_init(init, n)
    if n < MIN_FIT_STARS:
        return _flat_fit(x)
    # umap-learn and pynndescent call numba.set_num_threads(n_jobs), which raises above the machine's thread count.
    threads = max(1, min(int(threads), THREADS, numba.config.NUMBA_NUM_THREADS))
    # A seed forces umap-learn's layout to one thread anyway (it warns); say so once, here, instead.
    jobs = 1 if seed is not None else threads

    started = datetime.now(UTC)
    params = parameters(threads, seed, epochs, stars=n, width=x.shape[1])
    seconds: dict[str, float] = {}
    log.info(
        "full fit: %d stars, %d numbers each, PCA to %d, constellations from %d stars, %d threads%s",
        n,
        x.shape[1],
        params["pca_components"],
        params["hdbscan"]["min_cluster_size"],
        threads,
        ", seeded (single-threaded)" if seed is not None else "",
    )

    with threadpool_limits(limits=threads):
        with _timed(seconds, "pca"):
            pca = PCA(n_components=params["pca_components"], svd_solver="covariance_eigh").fit(x)
            # One array, shared by the three UMAPs: they keep it for transform(), and one pickle of all three stores it
            # once (modelstore).
            y = np.ascontiguousarray(pca.transform(x), dtype=np.float32)

        with _timed(seconds, "knn"):
            knn = nearest_neighbors(
                y,
                N_NEIGHBORS,
                METRIC,
                {},
                False,
                check_random_state(seed),
                low_memory=True,
                use_pynndescent=True,
                n_jobs=jobs,
                compatibility_layout=True,
            )

        umaps: dict[str, Any] = {}
        coords: dict[str, np.ndarray] = {}
        for name, dims, min_dist in UMAP_FITS:
            model = umap.UMAP(
                n_components=dims,
                n_neighbors=N_NEIGHBORS,
                min_dist=min_dist,
                metric=METRIC,
                n_jobs=jobs,
                low_memory=True,
                compatibility_layout=True,
                precomputed_knn=knn,
                init=inits.get(name, "spectral"),
                random_state=seed,
                n_epochs=epochs,
            )
            with _timed(seconds, f"umap_{name}"), warnings.catch_warnings():
                # "n_jobs overridden to 1 by setting random_state": expected with a seed, logged above.
                warnings.filterwarnings("ignore", message=".*overridden to 1 by setting random_state.*")
                coords[name] = np.ascontiguousarray(model.fit_transform(y), dtype=np.float32)
            # Never seen, but a fit is what every later build starts from: fail here, and the old map and fit stay.
            if bad := int((~np.isfinite(coords[name]).all(axis=1)).sum()):
                raise ValueError(f"umap {name}: {bad} of {n} stars got coordinates that are not finite")
            # transform() takes n_epochs // 3 when n_epochs is set, and its own default when not: 100 epochs for up to
            # 10,000 stars placed in one call, 30 above (umap-learn 0.6.0 counts the stars being placed, not the fit).
            # The default was measured; the refit's epoch count must not change how new stars are placed later.
            model.n_epochs = None
            umaps[name] = model

        with _timed(seconds, "hdbscan"):
            clusterer = hdbscan.HDBSCAN(
                min_cluster_size=params["hdbscan"]["min_cluster_size"],
                min_samples=MIN_SAMPLES,
                prediction_data=True,
                core_dist_n_jobs=threads,
            ).fit(coords["10d"])
        labels = np.asarray(clusterer.labels_, dtype=np.int32)

    clusters = int(labels.max()) + 1 if labels.size else 0
    log.info("full fit: %d constellations, noise %.1f %%", clusters, 100 * float((labels < 0).mean()))

    strength, source, strength_s, note = membership_strength(clusterer, SOFT_LIMIT_S)
    seconds["strength"] = strength_s
    log.info("full fit: strength from %s in %.2f s (%s)", source, strength_s, note)
    log.info("full fit: done in %.1f s", sum(seconds.values()))

    return Fit(
        version=fit_version(started),
        started_at=started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        pca=pca,
        umaps=umaps,
        clusterer=clusterer,
        coords=coords,
        labels=labels,
        strength=strength,
        strength_source=source,
        strength_seconds=strength_s,
        strength_note=note,
        params=params,
        seconds=seconds,
    )


def _flat_fit(x: np.ndarray) -> Fit:
    """The fit of a library too small for UMAP and HDBSCAN: principal components as coordinates, every star noise.

    Similar photos still end up near each other, and the result is the same on every run. There are no models: the next
    build does not place stars into this fit but makes a new one, which costs milliseconds at this size.
    """
    started = datetime.now(UTC)
    t0 = time.perf_counter()
    n = x.shape[0]
    log.info("full fit: %d stars, too few for constellations (%d needed); a plain map instead", n, MIN_FIT_STARS)
    centred = x.astype(np.float64) - x.mean(axis=0, dtype=np.float64)
    u, s, _ = np.linalg.svd(centred, full_matrices=False)
    # The sign of a component is arbitrary; fix it, or the map could mirror between two builds.
    largest = np.argmax(np.abs(u), axis=0)
    y = u * s * np.where(u[largest, np.arange(u.shape[1])] < 0, -1.0, 1.0)
    coords = {}
    for name, dims, _ in UMAP_FITS:
        coords[name] = np.zeros((n, dims), dtype=np.float32)
        k = min(dims, y.shape[1])  # fewer than `dims` components with very few stars: the other axes stay 0
        coords[name][:, :k] = y[:, :k]
    seconds = round(time.perf_counter() - t0, 3)
    return Fit(
        version=fit_version(started),
        started_at=started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        pca=None,
        umaps=dict.fromkeys(SPACES),
        clusterer=None,
        coords=coords,
        labels=np.full(n, -1, dtype=np.int32),
        strength=np.zeros(n, dtype=np.uint8),
        strength_source="probabilities",
        strength_seconds=0.0,
        strength_note="no constellations",
        params={"flat": True, "width": int(x.shape[1]), "min_fit_stars": MIN_FIT_STARS},
        seconds={"flat": seconds},
    )


# ---------------------------------------------------------------------------------------------------------------------
# Strength (snapshot.md §11.3)
# ---------------------------------------------------------------------------------------------------------------------


def quantise(s: np.ndarray) -> np.ndarray:
    """``round(s * 255)`` as ``uint8``, clamped to 0..255; half rounds up (0.5 → 128); NaN → 0."""
    v = np.nan_to_num(np.asarray(s, dtype=np.float64), nan=0.0, posinf=1.0, neginf=0.0)
    return np.clip(np.floor(v * 255.0 + 0.5), 0, 255).astype(np.uint8)


def soft_strength(clusterer: Any) -> np.ndarray:
    """Per star: its soft membership in its own cluster, or for a noise star its largest membership (float64, 0..1)."""
    import hdbscan

    labels = np.asarray(clusterer.labels_)
    if labels.size == 0 or labels.max() < 0:
        return np.zeros(labels.shape[0], dtype=np.float64)
    soft = np.asarray(hdbscan.all_points_membership_vectors(clusterer), dtype=np.float64)
    if soft.ndim == 1:  # hdbscan returns a flat array when there is a single cluster
        soft = soft.reshape(-1, 1)
    rows = np.arange(labels.shape[0])
    return np.where(labels >= 0, soft[rows, np.maximum(labels, 0)], soft.max(axis=1))


def probability_strength(clusterer: Any) -> np.ndarray:
    """Per star: ``probabilities_``, with 0 for every noise star (float64, 0..1)."""
    labels = np.asarray(clusterer.labels_)
    p = np.asarray(clusterer.probabilities_, dtype=np.float64)
    return np.where(labels >= 0, p, 0.0)


def membership_strength(clusterer: Any, limit_s: float = SOFT_LIMIT_S) -> tuple[np.ndarray, StrengthSource, float, str]:
    """``(strength uint8, source, seconds, note)``: soft membership if it finishes within ``limit_s``, else
    ``probabilities_``.

    Soft membership runs in a child process, so a slow one can be killed at the limit: ``all_points_membership_vectors``
    is one long call into compiled code that a thread cannot interrupt. The child is spawned, not forked, because the
    parent holds numba and BLAS thread pools that a fork copies in an unknown state.
    """
    t0 = time.perf_counter()
    soft, note = _soft_in_child(clusterer, limit_s)
    if soft is not None:
        return quantise(soft), "soft", time.perf_counter() - t0, note
    tried = time.perf_counter() - t0
    t1 = time.perf_counter()
    out = quantise(probability_strength(clusterer))
    return out, "probabilities", tried + (time.perf_counter() - t1), note


def _soft_child(inbox: Any, outbox: Any) -> None:
    try:
        clusterer = inbox.recv()
        outbox.send(("ok", soft_strength(clusterer)))
    except BaseException as exc:  # report any failure; the parent falls back
        outbox.send(("error", type(exc).__name__))
    finally:
        inbox.close()
        outbox.close()


def _send_quietly(conn: Any, obj: Any) -> None:
    # Fails with a broken pipe when the child died or was killed; the parent's wait already handles that case.
    with suppress(OSError):
        conn.send(obj)


def _soft_in_child(clusterer: Any, limit_s: float) -> tuple[np.ndarray | None, str]:
    # The clusterer goes through a pipe of our own, from a thread, never in the Process arguments. CPython writes the
    # pickled arguments into the child's start-up pipe inside Process.start() and keeps that pipe's read end open until
    # the write is done; a clusterer is far larger than the pipe buffer, so a child that died before reading (a crash
    # at import, the OOM killer) would block start() forever and the limit would never apply. Found by running a
    # script whose spawned child failed at start-up.
    ctx = multiprocessing.get_context("spawn")
    child_in, to_child = ctx.Pipe(duplex=False)
    from_child, child_out = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_soft_child, args=(child_in, child_out), daemon=True)
    t0 = time.perf_counter()
    try:
        proc.start()
    except OSError as exc:  # no child at all (fork or exec refused, e.g. out of memory): fall back, the fit is done
        for conn in (child_in, to_child, from_child, child_out):
            conn.close()
        return None, f"soft membership child did not start ({type(exc).__name__})"
    # Only the child holds its ends now, so its exit shows here as a broken pipe and an EOF.
    child_in.close()
    child_out.close()
    sender = threading.Thread(target=_send_quietly, args=(to_child, clusterer), daemon=True)
    sender.start()
    try:
        # A result or the child's exit, whichever comes first. Receive before join: a result larger than the pipe
        # buffer would otherwise block the child forever.
        ready = multiprocessing.connection.wait([from_child, proc.sentinel], timeout=max(0.0, limit_s))
        if not ready:
            return None, f"soft membership passed the {limit_s:g} s limit, child killed"
        try:
            status, value = from_child.recv() if from_child.poll(0) else ("exit", None)
        except (EOFError, OSError):
            status, value = "exit", None
        if status == "exit":
            return None, "soft membership child exited without a result"
        if status != "ok":
            return None, f"soft membership failed ({value})"
        return value, f"soft membership took {time.perf_counter() - t0:.2f} s"
    finally:
        from_child.close()
        if proc.is_alive():
            proc.kill()
        proc.join()
        sender.join(timeout=10)
        if not sender.is_alive():
            to_child.close()


# ---------------------------------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------------------------------


def _check_init(init: Mapping[str, np.ndarray] | None, n: int) -> dict[str, np.ndarray]:
    out: dict[str, np.ndarray] = {}
    dims = {name: d for name, d, _ in UMAP_FITS}
    for name, value in (init or {}).items():
        if name not in dims:
            raise ValueError(f"init: unknown space {name!r}, expected one of {SPACES}")
        a = np.ascontiguousarray(value, dtype=np.float32)
        if a.shape != (n, dims[name]):
            raise ValueError(f"init[{name!r}]: expected shape ({n}, {dims[name]})")
        if not np.isfinite(a).all():
            raise ValueError(f"init[{name!r}]: not all values are finite")
        out[name] = a
    return out


@contextmanager
def _timed(seconds: dict[str, float], step: str) -> Iterator[None]:
    t0 = time.perf_counter()
    yield
    seconds[step] = round(time.perf_counter() - t0, 3)
    log.info("full fit: %s %.2f s", step, seconds[step])

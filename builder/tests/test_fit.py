"""The full fit on the stars of the synthetic 2,000-row extract (copies folded), with the production parameters.

The fits are seeded (single-threaded, reproducible) and cached per test process: numba compiles umap-learn's and
pynndescent's code once per process (about 3 minutes cold), so each process should pay for as few fits as possible.
"""

from __future__ import annotations

from functools import cache
from types import SimpleNamespace

import numpy as np
import pytest
from constellation_builder import fit as fitmod
from constellation_builder.fit import Fit, full_fit, membership_strength, probability_strength, quantise, soft_strength
from constellation_builder.synthetic import SyntheticExtract, synthetic_extract
from constellation_core.snapshot import VERSION_PATTERN
from sklearn.metrics import adjusted_rand_score

SEED = 45  # conftest.SEED_2000: the library of the extract_2000 fixture
FIT_SEED = 1


def star_rows(e: SyntheticExtract) -> np.ndarray:
    """One row per planted copy group plus every row outside one: the stars a build fits on.

    Production folds exact copies into one star before the fit (snapshot.md §5). Fitting on the raw rows instead puts
    300 identical embeddings into the fit, which land as noise in some runs and as a constellation of their own in
    others; with them, 1 of 8 seeds found 11 constellations. On the smaller part all 8 found the 8 clusters plus the
    scattered rows, without noise.
    """
    _, first = np.unique(e.copy_group, return_index=True)
    keep = e.copy_group < 0
    keep[first[e.copy_group[first] >= 0]] = True
    return np.flatnonzero(keep)


@cache
def _extract() -> SyntheticExtract:
    e = synthetic_extract(SEED)
    return e.take(star_rows(e))


@cache
def _fit() -> Fit:
    return full_fit(_extract().embedding, threads=4, seed=FIT_SEED)


# ---------------------------------------------------------------------------------------------------------------------
# Cheap: no UMAP
# ---------------------------------------------------------------------------------------------------------------------


def test_quantise_edges() -> None:
    got = quantise(np.array([0.0, 1.0, 0.5, 1 / 255, -0.2, 1.7, np.nan]))
    assert got.dtype == np.uint8
    assert got.tolist() == [0, 255, 128, 1, 0, 255, 0]


def test_probability_strength_is_zero_for_noise() -> None:
    clusterer = SimpleNamespace(labels_=np.array([-1, 0, 1, -1]), probabilities_=np.array([0.9, 0.4, 1.0, 0.3]))
    assert probability_strength(clusterer).tolist() == [0.0, 0.4, 1.0, 0.0]


def test_failed_soft_membership_falls_back_to_probabilities() -> None:
    # No prediction data: all_points_membership_vectors raises in the child, and the parent falls back.
    clusterer = SimpleNamespace(labels_=np.array([-1, 0, 0, 1]), probabilities_=np.array([0.7, 0.5, 1.0, 0.25]))
    strength, source, seconds, note = membership_strength(clusterer, limit_s=60)
    assert source == "probabilities"
    assert strength.tolist() == [0, 128, 255, 64]
    assert "failed" in note
    assert seconds >= 0


def test_child_that_dies_before_reading_does_not_hang(monkeypatch: pytest.MonkeyPatch) -> None:
    import multiprocessing.spawn
    import os
    import shutil
    import threading
    from multiprocessing import resource_tracker

    # The child "interpreter" is `false`: it exits at once without reading anything. The tracker is started first,
    # with the real interpreter, because it is spawned with the same executable.
    resource_tracker.ensure_running()
    monkeypatch.setattr(multiprocessing.spawn, "_python_exe", os.fsencode(shutil.which("false") or "/bin/false"))
    n = 200_000  # its pickle is far larger than a pipe buffer (64 KiB)
    clusterer = SimpleNamespace(labels_=np.zeros(n, dtype=np.int64), probabilities_=np.full(n, 0.5))
    result: dict[str, tuple] = {}
    t = threading.Thread(target=lambda: result.update(out=membership_strength(clusterer, limit_s=60)), daemon=True)
    t.start()
    t.join(timeout=30)
    assert not t.is_alive(), "membership_strength hangs on a child that died before reading its input"
    strength, source, seconds, note = result["out"]
    assert source == "probabilities"
    assert "without a result" in note
    assert (strength == 128).all()
    assert seconds < 30


def test_child_that_cannot_start_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    import errno
    from multiprocessing.context import SpawnProcess

    def refuse(self: SpawnProcess) -> None:
        raise OSError(errno.ENOMEM, "no memory for a child")

    monkeypatch.setattr(SpawnProcess, "start", refuse)
    clusterer = SimpleNamespace(labels_=np.array([-1, 0, 1]), probabilities_=np.array([0.9, 0.5, 1.0]))
    strength, source, _, note = membership_strength(clusterer, limit_s=60)
    assert source == "probabilities"
    assert "did not start" in note
    assert strength.tolist() == [0, 128, 255]


def test_fit_version_pattern() -> None:
    from datetime import UTC, datetime

    v = fitmod.fit_version(datetime(2026, 12, 8, 14, 15, 0, tzinfo=UTC))
    assert VERSION_PATTERN.fullmatch(v)
    assert v.startswith("20261208T141500Z-")


@pytest.mark.parametrize(
    ("stars", "width", "components", "smallest"),
    [
        (50_000, 1024, 384, 100),  # a large library
        (10_000, 1024, 384, 100),
        (9_999, 1024, 384, 99),
        (5_000, 768, 384, 50),
        (1_000, 512, 384, 10),
        (1_099, 256, 256, 10),
        (1_100, 1024, 384, 11),
        (385, 1024, 384, 10),
        (384, 1024, 383, 10),
        (200, 512, 199, 10),
    ],
)
def test_parameters_follow_the_library(stars: int, width: int, components: int, smallest: int) -> None:
    p = fitmod.parameters(4, None, stars=stars, width=width)
    assert (p["width"], p["pca_components"]) == (width, components)
    assert p["hdbscan"] == {"space": "10d", "min_cluster_size": smallest, "min_samples": 15}
    # Nothing else depends on the size or the width.
    rest = {k: v for k, v in p.items() if k not in ("width", "pca_components", "hdbscan")}
    assert rest == {
        "n_neighbors": 15,
        "metric": "cosine",
        "umap": {
            "10d": {"n_components": 10, "min_dist": 0.0},
            "2d": {"n_components": 2, "min_dist": 0.1},
            "3d": {"n_components": 3, "min_dist": 0.1},
        },
        "soft_limit_s": 120.0,
        "threads": 4,
        "seed": None,
    }


@pytest.mark.parametrize("n", [1, 2, 3, 30, 199])
def test_too_few_stars_give_a_flat_fit(n: int) -> None:
    x = synthetic_extract(3, n=n, clusters=2, width=512, planted=False).embedding
    f = full_fit(x)
    assert f.flat and VERSION_PATTERN.fullmatch(f.version)
    assert (f.stars, f.clusters, f.noise_fraction) == (n, 0, 1.0)
    assert {s: a.shape for s, a in f.coords.items()} == {"2d": (n, 2), "3d": (n, 3), "10d": (n, 10)}
    assert all(a.dtype == np.float32 and np.isfinite(a).all() for a in f.coords.values())
    assert (f.strength_source, f.strength.dtype, f.strength.max()) == ("probabilities", np.uint8, 0)
    again = full_fit(x)
    np.testing.assert_array_equal(again.coords["3d"], f.coords["3d"])
    if n >= 30:  # a map, not a heap: photos of one cluster lie together
        cluster = synthetic_extract(3, n=n, clusters=2, width=512, planted=False).cluster
        a, b = (f.coords["2d"][cluster == k] for k in (0, 1))
        apart = np.linalg.norm(a.mean(axis=0) - b.mean(axis=0))
        assert apart > 2 * max(a.std(axis=0).max(), b.std(axis=0).max())


@pytest.mark.parametrize(
    ("n", "width", "clusters", "components", "smallest"),
    [(200, 512, 4, 199, 10), (1_000, 768, 10, 384, 10), (5_000, 1024, 12, 384, 50)],
)
def test_a_small_library_of_any_width_gets_its_constellations(
    n: int, width: int, clusters: int, components: int, smallest: int
) -> None:
    e = synthetic_extract(5, n=n, clusters=clusters, width=width, planted=False)
    f = full_fit(e.embedding, threads=4, seed=FIT_SEED)
    assert not f.flat and (f.params["width"], f.pca.n_features_in_) == (width, width)
    assert f.pca.n_components_ == components and f.clusterer.min_cluster_size == smallest
    clustered = f.labels >= 0
    ari = adjusted_rand_score(e.cluster[clustered], f.labels[clustered])
    print(
        f"{n} stars of {width}: {f.clusters} constellations, noise {f.noise_fraction:.1%}, ARI {ari:.3f}, {f.seconds}"
    )
    assert clusters <= f.clusters <= clusters + 2  # the scattered rows make one of their own
    assert f.noise_fraction < 0.2 and ari >= 0.9


def test_rejects_bad_input() -> None:
    x = _extract().embedding
    with pytest.raises(ValueError, match="nothing to fit"):
        full_fit(x[:0], seed=FIT_SEED)
    bad = x.copy()
    bad[3, 7] = np.nan
    with pytest.raises(ValueError, match="finite"):
        full_fit(bad, seed=FIT_SEED)
    with pytest.raises(ValueError, match="shape"):
        full_fit(x, init={"2d": np.zeros((10, 2))}, seed=FIT_SEED)
    with pytest.raises(ValueError, match="unknown space"):
        full_fit(x, init={"4d": np.zeros((x.shape[0], 4))}, seed=FIT_SEED)


def test_a_umap_that_gives_no_finite_coordinates_fails_the_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    import umap

    def spoiled(self: umap.UMAP, y: np.ndarray) -> np.ndarray:
        out = np.zeros((y.shape[0], self.n_components), np.float32)
        if self.n_components == 2:
            out[[4, 7], 1] = np.nan, np.inf
        return out

    monkeypatch.setattr(umap.UMAP, "fit_transform", spoiled)
    x = np.random.default_rng(0).standard_normal((250, 32)).astype(np.float32)
    with pytest.raises(ValueError, match="umap 2d: 2 of 250 stars got coordinates that are not finite"):
        full_fit(x, seed=FIT_SEED)


# ---------------------------------------------------------------------------------------------------------------------
# The production fit
# ---------------------------------------------------------------------------------------------------------------------


def test_full_fit_finds_the_synthetic_clusters() -> None:
    f = _fit()
    assert f.stars == 1693  # 2,000 rows, 307 of them copies of another row
    truth = _extract().cluster  # -1 = a scattered row; they form a cluster of their own here
    clustered = f.labels >= 0
    ari = adjusted_rand_score(truth[clustered], f.labels[clustered])
    print(f"fit: {f.clusters} constellations, noise {f.noise_fraction:.1%}, ARI {ari:.3f}, seconds {f.seconds}")
    assert 6 <= f.clusters <= 10
    assert f.noise_fraction < 0.40
    assert ari >= 0.8


def test_full_fit_shapes_and_record() -> None:
    f = _fit()
    n = _extract().n
    assert VERSION_PATTERN.fullmatch(f.version)
    assert {s: a.shape for s, a in f.coords.items()} == {"2d": (n, 2), "3d": (n, 3), "10d": (n, 10)}
    assert all(a.dtype == np.float32 and np.isfinite(a).all() for a in f.coords.values())
    assert f.labels.shape == (n,) and f.labels.dtype == np.int32
    assert f.strength.shape == (n,) and f.strength.dtype == np.uint8
    assert f.pca.n_components_ == fitmod.PCA_COMPONENTS
    assert f.params["hdbscan"] == {"space": "10d", "min_cluster_size": 16, "min_samples": 15}
    assert not f.flat and f.params["width"] == 1024
    assert {"pca", "knn", "umap_2d", "umap_3d", "umap_10d", "hdbscan", "strength"} <= set(f.seconds)


def test_strength_is_soft_membership_of_the_own_cluster() -> None:
    import hdbscan

    f = _fit()
    assert f.strength_source == "soft"
    soft = np.asarray(hdbscan.all_points_membership_vectors(f.clusterer))
    own = np.where(f.labels >= 0, soft[np.arange(f.stars), np.maximum(f.labels, 0)], soft.max(axis=1))
    np.testing.assert_array_equal(f.strength, quantise(own))
    np.testing.assert_allclose(soft_strength(f.clusterer), own)
    # Different from the other source, or the test above could pass on the wrong one.
    assert not np.array_equal(f.strength, quantise(probability_strength(f.clusterer)))


def test_tiny_limit_falls_back_and_init_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    # One more fit covers two paths: the refit's init= and the soft-membership time limit.
    old = _fit()
    monkeypatch.setattr(fitmod, "SOFT_LIMIT_S", 1e-3)
    f = full_fit(_extract().embedding, init=old.coords, threads=4, seed=FIT_SEED + 1)
    assert f.strength_source == "probabilities"
    assert "limit" in f.strength_note
    assert f.params["soft_limit_s"] == 1e-3
    assert (f.strength[f.labels < 0] == 0).all()
    np.testing.assert_array_equal(f.strength, quantise(probability_strength(f.clusterer)))
    for space in ("2d", "3d", "10d"):
        np.testing.assert_array_equal(f.umaps[space].init, old.coords[space])
    assert 6 <= f.clusters <= 10

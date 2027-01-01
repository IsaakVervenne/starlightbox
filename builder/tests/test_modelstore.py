"""The model store: save, load, refusal reasons, the .tmp rule and keep-2 cleanup.

Most tests use a small fake fit (plain picklable objects), so they need no UMAP. One test saves a real seeded fit and
checks that the loaded models give the same ``transform()`` output as the fitted ones.
"""

from __future__ import annotations

import json
import pickle
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from constellation_builder import modelstore
from constellation_builder.fit import Fit, fit_version, full_fit, parameters
from constellation_builder.modelstore import (
    ASSIGNMENT,
    ModelStoreError,
    SavedAssignment,
    cleanup,
    load,
    load_arrays,
    save,
    save_assignment,
    versions,
)
from constellation_builder.synthetic import synthetic_extract

N = 40


def fake_fit(when: datetime, n: int = N, seed: int = 0) -> Fit:
    rng = np.random.default_rng(seed)
    labels = rng.integers(-1, 3, size=n).astype(np.int32)
    return Fit(
        version=fit_version(when),
        started_at=when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        pca={"model": "pca"},
        umaps={"2d": {"model": "u2"}, "3d": {"model": "u3"}, "10d": {"model": "u10"}},
        clusterer={"model": "hdbscan"},
        coords={s: rng.standard_normal((n, d)).astype(np.float32) for s, d in (("2d", 2), ("3d", 3), ("10d", 10))},
        labels=labels,
        strength=rng.integers(0, 256, size=n).astype(np.uint8),
        strength_source="soft",
        strength_seconds=0.5,
        strength_note="soft membership took 0.50 s",
        params=parameters(16, None),
        seconds={"pca": 0.1},
    )


def fake_ids(n: int = N, seed: int = 0) -> np.ndarray:
    return np.random.default_rng([seed, 1]).integers(0, 256, size=(n, 16), dtype=np.uint8)


T0 = datetime(2026, 12, 8, 14, 15, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------------------------------------------------
# Fake fits
# ---------------------------------------------------------------------------------------------------------------------


def test_save_then_load_round_trip(tmp_path: Path) -> None:
    f, ids = fake_fit(T0), fake_ids()
    folder = save(tmp_path, f, ids)
    assert folder == tmp_path / "models" / f.version
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [
            "clusterer.pkl",
            "fit.json",
            "ids.npy",
            "labels.npy",
            "pca.pkl",
            "strength.npy",
            "umap.pkl",
            "umap10.npy",
            "umap2.npy",
            "umap3.npy",
        ]
    )
    got, reason = load(tmp_path)
    assert reason is None and got is not None
    assert got.fit.version == f.version and got.path == folder
    np.testing.assert_array_equal(got.ids, ids)
    for s in ("2d", "3d", "10d"):
        np.testing.assert_array_equal(got.fit.coords[s], f.coords[s])
    np.testing.assert_array_equal(got.fit.labels, f.labels)
    np.testing.assert_array_equal(got.fit.strength, f.strength)
    assert got.fit.umaps == f.umaps and got.fit.pca == f.pca and got.fit.clusterer == f.clusterer
    assert got.fit.strength_source == "soft"
    meta = json.loads((folder / "fit.json").read_text())
    assert meta["stars"] == N and meta["params"]["hdbscan"]["min_cluster_size"] == 100
    assert set(meta["packages"]) == set(modelstore.PINNED)
    assert all(meta["packages"].values())


def test_npy_files_are_plain_arrays(tmp_path: Path) -> None:
    folder = save(tmp_path, fake_fit(T0), fake_ids())
    for name in ("ids.npy", "umap2.npy", "umap3.npy", "umap10.npy", "labels.npy", "strength.npy"):
        np.load(folder / name, allow_pickle=False)


def test_corrupt_pickle_gives_none_and_reason(tmp_path: Path) -> None:
    folder = save(tmp_path, fake_fit(T0), fake_ids())
    (folder / "umap.pkl").write_bytes(b"\x80\x05not a pickle")
    got, reason = load(tmp_path)
    assert got is None
    assert reason is not None and "umap.pkl" in reason
    # The plain arrays still load, so a refit can start from the old coordinates.
    arrays = load_arrays(tmp_path)
    assert arrays is not None and arrays.coords["2d"].shape == (N, 2)


def test_pickle_of_a_missing_class_gives_none(tmp_path: Path) -> None:
    folder = save(tmp_path, fake_fit(T0), fake_ids())
    # A pickle that names a module that no longer exists, as after an upgrade that moved a class.
    (folder / "clusterer.pkl").write_bytes(b"\x80\x02cgone_mod\nCls\n.")
    got, reason = load(tmp_path)
    assert got is None and reason is not None and "clusterer.pkl" in reason


def test_changed_pinned_version_gives_none_and_reason(tmp_path: Path) -> None:
    folder = save(tmp_path, fake_fit(T0), fake_ids())
    meta = json.loads((folder / "fit.json").read_text())
    meta["packages"]["umap-learn"] = "0.0.1"
    (folder / "fit.json").write_text(json.dumps(meta))
    got, reason = load(tmp_path)
    assert got is None
    assert reason is not None and "umap-learn" in reason and "0.0.1" in reason


def test_missing_file_gives_none(tmp_path: Path) -> None:
    folder = save(tmp_path, fake_fit(T0), fake_ids())
    (folder / "labels.npy").unlink()
    got, reason = load(tmp_path)
    assert got is None and reason is not None and "incomplete" in reason


def test_fit_json_that_is_no_object_gives_none(tmp_path: Path) -> None:
    folder = save(tmp_path, fake_fit(T0), fake_ids())
    (folder / "fit.json").write_text("[]\n")
    got, reason = load(tmp_path)
    assert got is None and reason is not None and "incomplete" in reason


def test_no_fit(tmp_path: Path) -> None:
    assert load(tmp_path) == (None, "no saved fit")
    assert load_arrays(tmp_path) is None


def test_tmp_folder_is_never_loaded(tmp_path: Path) -> None:
    older = fake_fit(T0)
    save(tmp_path, older, fake_ids())
    # A complete-looking newer fit that a crash left as .tmp.
    newer = fake_fit(T0 + timedelta(hours=1), seed=1)
    folder = save(tmp_path / "other", newer, fake_ids(seed=1))
    shutil.copytree(folder, tmp_path / "models" / f"{newer.version}.tmp")
    assert versions(tmp_path) == [older.version]
    got, _ = load(tmp_path)
    assert got is not None and got.fit.version == older.version
    assert load(tmp_path, f"{newer.version}.tmp") == (None, "not a fit version")
    assert load_arrays(tmp_path, f"{newer.version}.tmp") is None


def test_only_tmp_means_no_fit(tmp_path: Path) -> None:
    f = fake_fit(T0)
    folder = save(tmp_path / "other", f, fake_ids())
    (tmp_path / "models").mkdir()
    shutil.copytree(folder, tmp_path / "models" / f"{f.version}.tmp")
    assert load(tmp_path) == (None, "no saved fit")


def test_next_save_removes_crash_leftovers(tmp_path: Path) -> None:
    save(tmp_path, fake_fit(T0), fake_ids())
    root = tmp_path / "models"
    (root / "20261208T000000Z-aaaaaa.tmp").mkdir()
    (root / "20261208T000000Z-bbbbbb.del").mkdir()
    save(tmp_path, fake_fit(T0 + timedelta(hours=1)), fake_ids())
    assert sorted(p.name for p in root.iterdir() if p.name.endswith((".tmp", ".del"))) == []


def test_keep_two_never_removes_the_one_in_use(tmp_path: Path) -> None:
    fits = [fake_fit(T0 + timedelta(hours=h), seed=h) for h in range(5)]
    in_use = fits[0].version
    for f in fits:
        save(tmp_path, f, fake_ids(seed=1), in_use=in_use)
    assert versions(tmp_path) == sorted([in_use, fits[3].version, fits[4].version])
    # In use and among the newest: only two remain.
    assert cleanup(tmp_path, in_use=fits[4].version) == [in_use]
    assert versions(tmp_path) == [fits[3].version, fits[4].version]
    assert not any(p.name.endswith(".del") for p in (tmp_path / "models").iterdir())


def test_save_refuses_bad_input(tmp_path: Path) -> None:
    f = fake_fit(T0)
    with pytest.raises(ModelStoreError, match="ids"):
        save(tmp_path, f, fake_ids(n=N - 1))
    save(tmp_path, f, fake_ids())
    with pytest.raises(ModelStoreError, match="exists"):
        save(tmp_path, f, fake_ids())
    f.version = "not-a-version"
    with pytest.raises(ModelStoreError, match="pattern"):
        save(tmp_path, f, fake_ids())


@pytest.mark.parametrize("space", ["2d", "3d", "10d"])
@pytest.mark.parametrize("value", [np.nan, np.inf])
def test_coordinates_that_are_not_finite_are_never_saved(tmp_path: Path, space: str, value: float) -> None:
    f = fake_fit(T0)
    f.coords[space][5, 1] = value
    with pytest.raises(ModelStoreError, match="fit: coordinates that are not finite"):
        save(tmp_path, f, fake_ids())
    assert versions(tmp_path) == []
    f = fake_fit(T0)
    a = SavedAssignment(
        constellation=np.full(N, -1, np.int64),
        placed_ids=fake_ids(2, seed=1),
        placed_coords={s: c[:2].copy() for s, c in f.coords.items()},
        placed_constellation=np.full(2, -1, np.int64),
        placed_strength=np.zeros(2, np.uint8),
        counter=0,
        names={},
    )
    folder = save(tmp_path, f, fake_ids(), assignment=a)
    before = (folder / ASSIGNMENT).read_bytes()
    a.placed_coords[space][1, 1] = value
    with pytest.raises(ModelStoreError, match="assignment: placed coordinates that are not finite"):
        save_assignment(folder, a, N)
    assert (folder / ASSIGNMENT).read_bytes() == before


def test_pickles_load_with_plain_pickle(tmp_path: Path) -> None:
    folder = save(tmp_path, fake_fit(T0), fake_ids())
    with (folder / "umap.pkl").open("rb") as fh:
        assert set(pickle.load(fh)) == {"2d", "3d", "10d"}


# ---------------------------------------------------------------------------------------------------------------------
# A real fit
# ---------------------------------------------------------------------------------------------------------------------


def test_loaded_models_transform_new_points_identically(tmp_path: Path) -> None:
    import hdbscan

    e = synthetic_extract(45)
    e = e.take(np.flatnonzero(e.copy_group < 0))  # no planted copies: stars only, as a build fits them
    held = np.arange(e.n) % 20 == 0  # stars the fit never sees
    f = full_fit(e.embedding[~held], threads=4, seed=3)
    save(tmp_path, f, e.ids[~held])
    got, reason = load(tmp_path)
    assert reason is None and got is not None
    loaded = got.fit
    new = e.embedding[held]

    def place(fit: Fit) -> dict[str, np.ndarray]:
        y = fit.pca.transform(new)
        out = {s: fit.umaps[s].transform(y) for s in ("10d", "2d", "3d")}
        labels, probs = hdbscan.approximate_predict(fit.clusterer, out["10d"])
        out["labels"], out["probs"] = labels, probs
        return out

    # The fitted models go first: the pickles hold the state of the moment they were saved, which is what any later
    # process starts from.
    a = place(f)
    b = place(loaded)
    for key in a:
        np.testing.assert_array_equal(a[key], b[key], err_msg=key)
    assert a["10d"].shape == (int(held.sum()), 10)

"""Incremental placement and the refit path: ``decide``, the saved assignment, and builds on synthetic data.

The cheap tests use a small fake fit (plain picklable objects, as in test_modelstore) and need no UMAP. Two tests run
the production fit on the stars of the synthetic 2,000-row extract (seeded, single-threaded): one a first build and an
incremental one, the other a first build and three refits. Each runs its whole chain in one test, so the fits are paid
once per test (pytest-xdist spreads tests over processes, and a cache would not be shared).
"""

from __future__ import annotations

import itertools
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from constellation_builder import incremental, modelstore
from constellation_builder.fit import MIN_FIT_STARS, SPACES, Fit, fit_version, full_fit, parameters
from constellation_builder.incremental import (
    Mode,
    Placement,
    StillComputing,
    StoreState,
    decide,
    embeddings_match,
    nearest_start,
    read_store,
    run,
)
from constellation_builder.modelstore import SavedArrays, SavedAssignment, load_assignment, save, save_assignment
from constellation_builder.overrides import Named, Override, apply_overrides
from constellation_builder.synthetic import SyntheticExtract, grow, synthetic_extract

SEED = 45  # conftest.SEED_2000
FIT_SEED = 1
DIMS = {"2d": 2, "3d": 3, "10d": 10}
T0 = datetime(2026, 12, 8, 14, 15, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------------------------------------------------


def fake_fit(when: datetime = T0, n: int = 40, seed: int = 0) -> Fit:
    rng = np.random.default_rng(seed)
    return Fit(
        version=fit_version(when),
        started_at=when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        pca={"model": "pca"},
        umaps={"2d": {"model": "u2"}, "3d": {"model": "u3"}, "10d": {"model": "u10"}},
        clusterer={"model": "hdbscan"},
        coords={s: rng.standard_normal((n, d)).astype(np.float32) for s, d in DIMS.items()},
        labels=rng.integers(-1, 3, size=n).astype(np.int32),
        strength=rng.integers(0, 256, size=n).astype(np.uint8),
        strength_source="soft",
        strength_seconds=0.5,
        strength_note="soft membership took 0.50 s",
        params=parameters(16, None),
        seconds={"pca": 0.1},
    )


def fake_ids(n: int, seed: int = 0) -> np.ndarray:
    return np.random.default_rng([seed, 1]).integers(0, 256, size=(n, 16), dtype=np.uint8)


def assignment_for(f: Fit, counter: int = 9, placed: int = 0, seed: int = 3) -> SavedAssignment:
    """Labels 0, 1, 2 → stable ids 7, 4, 9 (noise stays -1)."""
    lut = np.array([7, 4, 9])
    rng = np.random.default_rng(seed)
    return SavedAssignment(
        constellation=np.where(f.labels >= 0, lut[np.maximum(f.labels, 0)], -1).astype(np.int64),
        placed_ids=fake_ids(placed, seed=seed + 100),
        placed_coords={s: rng.standard_normal((placed, d)).astype(np.float32) for s, d in DIMS.items()},
        placed_constellation=rng.choice([-1, 4, 7], size=placed).astype(np.int64),
        placed_strength=rng.integers(0, 256, size=placed).astype(np.uint8),
        counter=counter,
        names={4: "Four & More", 7: None, 9: "Nine"},
    )


def state_with(n_fit: int, saved: bool = True, assignment: bool = True) -> StoreState:
    f = fake_fit(n=n_fit)
    ids = fake_ids(n_fit)
    arrays = SavedArrays(f.version, Path("unused"), {}, ids, f.coords, f.labels, f.strength)
    s = modelstore.SavedFit(f, ids, Path("unused")) if saved else None
    reason = None if saved else "clusterer.pkl does not load (EOFError)"
    return StoreState(arrays, s, reason, assignment_for(f) if assignment else None)


def with_new(fitted: np.ndarray, new: int, drop: int = 0) -> np.ndarray:
    """The fitted ids minus the first ``drop``, plus ``new`` ids that are not in the fit."""
    return np.concatenate([fitted[drop:], fake_ids(new, seed=99)])


# ---------------------------------------------------------------------------------------------------------------------
# decide (pure)
# ---------------------------------------------------------------------------------------------------------------------


def test_five_percent_is_incremental_and_more_refits() -> None:
    state = state_with(950)
    # 50 of 1,000 = 5.0 % → incremental; 51 of 1,000 (950 fitted, 1 deleted) = 5.1 % → refit.
    at = decide(state, with_new(state.fitted_ids, 50))
    assert (at.kind, at.stars, at.placed) == ("incremental", 1000, 50)
    assert at.placed_share == 0.05
    over = decide(state, with_new(state.fitted_ids, 51, drop=1))
    assert (over.kind, over.stars, over.placed) == ("refit", 1000, 51)
    assert "more than 5%" in over.reason
    assert over.start == "transform"


def test_no_fit_is_a_first_build() -> None:
    mode = decide(StoreState(None, None, "no saved fit", None), fake_ids(200))
    assert (mode.kind, mode.reason, mode.placed, mode.start) == ("first", "no saved fit", 200, "none")
    few = decide(StoreState(None, None, "no saved fit", None), fake_ids(199))
    assert few.kind == "first"
    assert few.reason == "no saved fit; 199 stars are too few for constellations (200 needed)"


def test_full_flag_unloadable_models_and_no_assignment_refit() -> None:
    state = state_with(100)
    same = state.fitted_ids
    assert decide(state, same).kind == "incremental"
    full = decide(state, same, force_full=True)
    assert (full.kind, full.reason, full.placed, full.start) == ("refit", "--full", 0, "transform")
    broken = decide(state_with(100, saved=False), same)
    assert (broken.kind, broken.start) == ("refit", "nearest")
    assert "does not load" in broken.reason
    lost = decide(state_with(100, assignment=False), same)
    assert (lost.kind, lost.reason, lost.start) == ("refit", "no saved assignment", "transform")


def test_mode_string_names_the_share() -> None:
    mode = Mode("incremental", "why", 200, 3, "transform")
    assert str(mode) == "incremental (why); 3 of 200 stars (1.5%) not in the saved fit"
    with_removed = Mode("refit", "why", 180, 3, "transform", removed=23, fitted=200)
    assert (
        str(with_removed)
        == "refit (why); 3 of 180 stars (1.7%) not in the saved fit, 23 of 200 (11.5%) removed from the saved fit"
    )
    assert with_removed.removed_share == pytest.approx(0.115)


def test_five_percent_removed_stays_incremental_and_more_refits() -> None:
    state = state_with(1000)
    # 50 of 1,000 removed = 5.0 % (0 new) → incremental.
    at = decide(state, state.fitted_ids[50:])
    assert (at.kind, at.stars, at.placed, at.removed, at.fitted) == ("incremental", 950, 0, 50, 1000)
    assert at.removed_share == 0.05
    # 51 of 1,000 removed = 5.1 % (0 new) → refit with transform start.
    over = decide(state, state.fitted_ids[51:])
    assert (over.kind, over.stars, over.placed, over.removed, over.fitted) == ("refit", 949, 0, 51, 1000)
    assert over.start == "transform"
    assert "more than 5%" in over.reason and "removed" in over.reason
    assert "51 of 1000 (5.1%) removed from the saved fit" in str(over)
    # When the saved models fail to load, removal still refits with nearest start.
    broken = decide(state_with(1000, saved=False), state_with(1000, saved=False).fitted_ids[280:])
    assert (broken.kind, broken.start, broken.removed, broken.fitted) == ("refit", "nearest", 280, 1000)
    assert "does not load" in broken.reason


def test_combined_new_and_removed_and_small_count_boundaries() -> None:
    state = state_with(1000)
    # 50 new and 50 removed → 5.0 % each → stays incremental.
    both_at = decide(state, with_new(state.fitted_ids, 50, drop=50))
    assert (both_at.kind, both_at.stars, both_at.placed, both_at.removed) == ("incremental", 1000, 50, 50)
    # 49 new (4.9 % of 998) and 51 removed (5.1 % of 1,000) → refits because of removed stars.
    rem_over = decide(state, with_new(state.fitted_ids, 49, drop=51))
    assert (rem_over.kind, rem_over.stars, rem_over.placed, rem_over.removed) == ("refit", 998, 49, 51)
    assert "removed" in rem_over.reason and "new" not in rem_over.reason
    # 50 new and 51 removed gives 999 current stars (50 / 999 = 5.005 % > 5.0 %) → refits for both reasons.
    edge_both = decide(state, with_new(state.fitted_ids, 50, drop=51))
    assert (edge_both.kind, edge_both.stars, edge_both.placed, edge_both.removed) == ("refit", 999, 50, 51)
    assert "new" in edge_both.reason and "removed" in edge_both.reason
    # 51 new (5.1 % of 1,001) and 50 removed (5.0 % of 1,000) → refits because of new stars.
    new_over = decide(state, with_new(state.fitted_ids, 51, drop=50))
    assert (new_over.kind, new_over.stars, new_over.placed, new_over.removed) == ("refit", 1001, 51, 50)
    assert "new" in new_over.reason and "removed" not in new_over.reason
    # 51 new (5.1 %) and 51 removed (5.1 %) → refits for both reasons.
    both_over = decide(state, with_new(state.fitted_ids, 51, drop=51))
    assert both_over.kind == "refit" and "new" in both_over.reason and "removed" in both_over.reason

    # Exact integer boundary on counts large enough for full_fit: 21 of 420 = 5.0 % stays incremental;
    # 21 of 419 = 5.01 % refits.
    s420 = state_with(420)
    assert decide(s420, s420.fitted_ids[21:]).kind == "incremental"
    s419 = state_with(419)
    assert decide(s419, s419.fitted_ids[21:]).kind == "refit"

    # Empty current set when the fit is non-empty stays incremental (0 surviving stars < full_fit minimum);
    # both empty → incremental, no zero division.
    s20 = state_with(20)
    empty_ids = np.empty((0, 16), np.uint8)
    gone = decide(s20, empty_ids)
    assert (gone.kind, gone.stars, gone.placed, gone.removed, gone.fitted) == ("incremental", 0, 0, 20, 20)
    assert gone.placed_share == 0.0 and gone.removed_share == 1.0
    s0 = state_with(0)
    zero = decide(s0, empty_ids)
    assert (zero.kind, zero.stars, zero.placed, zero.removed, zero.fitted) == ("incremental", 0, 0, 0, 0)
    assert zero.placed_share == 0.0 and zero.removed_share == 0.0


def test_removed_refit_guarded_when_surviving_set_too_small_for_full_fit() -> None:
    state = state_with(420)
    assert MIN_FIT_STARS == 200
    # 221 removed leaves 199 surviving stars: a new fit would be flat → keep the constellations and explain why.
    too_small = decide(state, state.fitted_ids[221:])
    assert (too_small.kind, too_small.stars, too_small.removed) == ("incremental", 199, 221)
    assert "199 stars are too few for constellations" in too_small.reason
    # 220 removed leaves 200 surviving stars → automatic refit still runs.
    big_enough = decide(state, state.fitted_ids[220:])
    assert (big_enough.kind, big_enough.stars, big_enough.removed) == ("refit", 200, 220)
    # Combined > 5 % new and > 5 % removed with 199 stars also stays incremental, and so does > 5 % new alone.
    both_small = decide(state, with_new(state.fitted_ids, 20, drop=241))
    assert (both_small.kind, both_small.stars, both_small.placed, both_small.removed) == ("incremental", 199, 20, 241)
    s180 = state_with(180)
    assert decide(s180, with_new(s180.fitted_ids, 19)).kind == "incremental"
    assert decide(s180, with_new(s180.fitted_ids, 20)).kind == "refit"
    # Explicit --full still returns refit regardless of surviving count.
    forced = decide(state, state.fitted_ids[221:], force_full=True)
    assert (forced.kind, forced.reason) == ("refit", "--full")


def test_another_width_refits_from_the_nearest_star() -> None:
    state = state_with(1000)  # its fit.json records no width, like every older fit: 1024
    ids = with_new(state.fitted_ids, 10)
    assert decide(state, ids, width=1024).kind == "incremental"
    assert decide(state, ids).kind == "incremental"
    for waiting in (None, 0, 53):  # 53 of 1,063 = 4.99 %
        other = decide(state, ids, width=768, waiting=waiting)
        assert (other.kind, other.start, other.placed) == ("refit", "nearest", 10)
        assert "768 numbers wide" in other.reason and "were 1024" in other.reason
    state.arrays.meta["params"] = {"width": 768}
    assert decide(state, ids, width=768).kind == "incremental"
    assert decide(state, ids, width=1024).kind == "refit"
    small = state_with(150)
    assert decide(small, small.fitted_ids, width=512).reason.endswith(
        "150 stars are too few for constellations (200 needed)"
    )


def test_no_new_map_while_immich_is_still_computing() -> None:
    state = state_with(1000)
    # Without the waiting count: 5.0 % of the fitted stars may be missing, 5.1 % not.
    assert decide(state, state.fitted_ids[50:], width=768).kind == "refit"
    with pytest.raises(StillComputing, match="51 of the 1000 photos in the saved fit"):
        decide(state, state.fitted_ids[51:], width=768)
    # With it, only that count matters: photos deleted for good do not block the new map.
    assert decide(state, state.fitted_ids[300:], width=768, waiting=0).kind == "refit"
    with pytest.raises(StillComputing, match=r"54 of 1054 photos are without an embedding.*--full"):
        decide(state, state.fitted_ids, width=768, waiting=54)
    # The same model: importing many photos works as before, and so does leaving many out.
    assert decide(state, state.fitted_ids, width=1024, waiting=900).kind == "incremental"
    assert decide(state, state.fitted_ids[300:], width=1024, waiting=36).kind == "refit"  # 36 of 736 = 4.9 %
    assert decide(state, state.fitted_ids[50:], width=1024, waiting=900).kind == "incremental"
    # But fitted photos gone while many wait: Immich emptied the table ("Smart Search → All"), so nothing is lost yet.
    for gone in (300, 950):  # 950: fewer stars left than a fit needs
        with pytest.raises(StillComputing, match=rf"{gone} of the 1000 photos in the saved fit are gone, and 900 of"):
            decide(state, state.fitted_ids[gone:], width=1024, waiting=900)
    assert decide(state, state.fitted_ids[300:], force_full=True, width=1024, waiting=900).kind == "refit"
    # --full is the way out.
    assert decide(state, state.fitted_ids[300:], force_full=True, width=768).kind == "refit"
    # pipeline.describe prints the message of an ExtractError and only the type name of an unknown error.
    assert issubclass(StillComputing, incremental.ExtractError)


def test_another_model_of_the_same_width() -> None:
    state = state_with(1000)
    ids = with_new(state.fitted_ids, 10)
    mode = decide(state, ids, width=1024, waiting=0, same_model=False)
    assert (mode.kind, mode.start, mode.placed) == ("refit", "nearest", 10)
    assert "do not resemble the saved fit's" in mode.reason
    with pytest.raises(StillComputing, match="do not resemble"):
        decide(state, ids, width=1024, waiting=100, same_model=False)


def test_embeddings_match_tells_a_model_change_from_rounding() -> None:
    from sklearn.decomposition import PCA

    x = synthetic_extract(3, n=400, clusters=4, width=256, planted=False).embedding
    state = state_with(400)
    assert state.saved is not None
    f = state.saved.fit
    assert embeddings_match(state, state.fitted_ids, x)  # models without the PCA output: nothing to compare
    f.pca = PCA(n_components=50, svd_solver="covariance_eigh").fit(x)
    f.umaps["10d"] = SimpleNamespace(_raw_data=f.pca.transform(x).astype(np.float32))
    back = np.arange(400)[::-1]  # rows go by id, not by place
    ids = state.fitted_ids[back]
    assert embeddings_match(state, ids, x[back])
    assert embeddings_match(state, ids, x[back].astype(np.float16).astype(np.float32))  # Immich v4 stores halfvec
    rng = np.random.default_rng(0)
    noise = rng.standard_normal(x.shape).astype(np.float32) / 16  # as long as a photo's vector
    assert embeddings_match(state, ids, (x + 0.2 * noise)[back])  # new thumbnails: cosine 0.98 with the old ones
    # Another model: the photos lie to each other as before, on other axes.
    other = (x[:, rng.permutation(256)] * rng.choice([-1, 1], 256)).astype(np.float32)[back]
    assert not embeddings_match(state, ids, other)
    assert not embeddings_match(state, ids[:20], other[:20])
    assert embeddings_match(state, ids[:19], other[:19])  # too few to judge by
    assert embeddings_match(state, ids, x[back][:, :128])  # another width is decide's


def test_an_empty_library_says_so(tmp_path: Path) -> None:
    with pytest.raises(incremental.ExtractError, match="no photo to make a map of"):
        run(tmp_path, fake_ids(0), np.empty((0, 768), np.float32))


def test_a_flat_fit_is_always_replaced() -> None:
    state = state_with(190)
    state.arrays.meta["params"] = {"flat": True, "width": 1024}
    same = decide(state, state.fitted_ids, width=1024)
    assert (same.kind, same.start) == ("refit", "none") and "190 stars are too few" in same.reason
    # 200 stars, 5 % of them new: a real fit stays incremental here, a flat one has nothing to place them with.
    enough = decide(state, with_new(state.fitted_ids, 10), width=1024)
    assert (enough.kind, enough.start, enough.placed) == ("refit", "none", 10)
    assert enough.reason == "200 stars are enough for constellations now"
    assert decide(state, state.fitted_ids, force_full=True).reason == "--full"
    assert decide(state, state.fitted_ids, width=768).start == "none"


# ---------------------------------------------------------------------------------------------------------------------
# read_store on a real folder (fake models)
# ---------------------------------------------------------------------------------------------------------------------


def saved_store(tmp_path: Path, n: int = 40, when: datetime = T0) -> tuple[Fit, np.ndarray]:
    f, ids = fake_fit(when, n=n), fake_ids(n)
    save(tmp_path, f, ids, assignment=assignment_for(f, placed=3))
    return f, ids


def test_read_store_round_trip_and_no_age_rule(tmp_path: Path) -> None:
    # A fit from years ago with nothing new is still incremental: there is no age rule.
    f, ids = saved_store(tmp_path, when=datetime(2020, 1, 1, tzinfo=UTC))
    state = read_store(tmp_path)
    assert state.saved is not None and state.assignment is not None and state.load_reason is None
    a = state.assignment
    want = assignment_for(f, placed=3)
    np.testing.assert_array_equal(a.constellation, want.constellation)
    np.testing.assert_array_equal(a.placed_ids, want.placed_ids)
    for s in SPACES:
        np.testing.assert_array_equal(a.placed_coords[s], want.placed_coords[s])
    assert a.counter == 9 and a.names == {4: "Four & More", 7: None, 9: "Nine"}
    mode = decide(state, ids)
    assert (mode.kind, mode.placed) == ("incremental", 0)


def test_a_fit_saved_before_the_width_was_recorded_stays_valid(tmp_path: Path) -> None:
    f, ids = saved_store(tmp_path, n=300)
    path = tmp_path / "models" / f.version / "fit.json"
    meta = json.loads(path.read_text())
    assert meta["params"].pop("width") == 1024
    path.write_text(json.dumps(meta))
    state = read_store(tmp_path)
    assert state.arrays is not None and (state.arrays.width, state.arrays.flat) == (1024, False)
    assert decide(state, ids, width=1024).kind == "incremental"
    assert decide(state, ids, width=768).kind == "refit"


def test_a_flat_fit_is_saved_and_loaded(tmp_path: Path) -> None:
    x = np.random.default_rng(0).standard_normal((30, 512)).astype(np.float32)
    ids = fake_ids(30)
    p = run(tmp_path, ids, x)
    incremental.commit(tmp_path, p)
    state = read_store(tmp_path)
    assert state.saved is not None and state.load_reason is None and state.assignment is not None
    assert state.saved.fit.flat and state.arrays.flat and state.arrays.width == 512
    np.testing.assert_array_equal(state.arrays.coords["2d"], full_fit(x).coords["2d"])


def test_corrupt_pickle_refits_from_the_nearest_star(tmp_path: Path) -> None:
    f, ids = saved_store(tmp_path)
    (tmp_path / "models" / f.version / "clusterer.pkl").write_bytes(b"not a pickle")
    state = read_store(tmp_path)
    assert state.saved is None and state.arrays is not None and state.assignment is not None
    mode = decide(state, ids)
    assert (mode.kind, mode.start) == ("refit", "nearest")
    assert mode.reason.startswith("clusterer.pkl does not load")


def test_changed_pinned_version_refits(tmp_path: Path) -> None:
    f, ids = saved_store(tmp_path)
    meta_path = tmp_path / "models" / f.version / "fit.json"
    meta = json.loads(meta_path.read_text())
    meta["packages"]["umap-learn"] = "0.0.1"
    meta_path.write_text(json.dumps(meta))
    mode = decide(read_store(tmp_path), ids)
    assert (mode.kind, mode.start) == ("refit", "nearest")
    assert mode.reason.startswith("pinned versions changed: umap-learn 0.0.1")


def test_inconsistent_or_broken_assignment_is_ignored(tmp_path: Path) -> None:
    f, ids = saved_store(tmp_path)
    folder = tmp_path / "models" / f.version
    # One HDBSCAN cluster split over two stable ids: the label → id map is no function any more.
    bad = assignment_for(f, placed=3)
    first = int(np.flatnonzero(f.labels == 0)[0])
    bad.constellation[first] = 4 if bad.constellation[first] != 4 else 7
    save_assignment(folder, bad, f.stars)
    assert read_store(tmp_path).assignment is None
    assert decide(read_store(tmp_path), ids).reason == "no saved assignment"
    (folder / modelstore.ASSIGNMENT).write_bytes(b"garbage")
    assert load_assignment(folder, f.stars) is None


def test_save_assignment_refuses_a_counter_below_an_id(tmp_path: Path) -> None:
    f, _ = saved_store(tmp_path)
    with pytest.raises(modelstore.ModelStoreError, match="counter"):
        save_assignment(tmp_path / "models" / f.version, assignment_for(f, counter=8), f.stars)


def test_counter_floor_survives_a_lost_assignment(tmp_path: Path) -> None:
    from datetime import timedelta

    old = fake_fit(T0, n=40)
    save(tmp_path, old, fake_ids(40), assignment=assignment_for(old, counter=12))
    new = fake_fit(T0 + timedelta(hours=1), n=40, seed=1)
    save(tmp_path, new, fake_ids(40, seed=1), assignment=assignment_for(new, counter=9))
    (tmp_path / "models" / new.version / modelstore.ASSIGNMENT).unlink()
    state = read_store(tmp_path)
    assert state.assignment is None and state.counter_floor == 12


def test_nearest_start_takes_the_nearest_star_by_cosine() -> None:
    rng = np.random.default_rng(0)
    old = np.eye(4, 8, dtype=np.float32) * np.array([[1], [2], [3], [4]], dtype=np.float32)  # lengths differ: cosine
    coords = {"2d": np.array([[0, 0], [10, 0], [0, 10], [10, 10]], np.float32)}
    new = np.zeros((3, 8), np.float32)
    new[0, 2], new[1, 0], new[2, 3] = 0.1, 5.0, 1.0
    new[:, 7] = 0.01
    got = nearest_start(new, old, coords, rng)["2d"]
    np.testing.assert_allclose(got, coords["2d"][[2, 0, 3]], atol=0.05)
    assert not np.array_equal(got, coords["2d"][[2, 0, 3]])  # jittered


# ---------------------------------------------------------------------------------------------------------------------
# Builds on synthetic data (production fit, seeded)
# ---------------------------------------------------------------------------------------------------------------------


def stars(e: SyntheticExtract) -> SyntheticExtract:
    """One row per planted copy group plus every row outside one (as test_fit: production folds copies first)."""
    _, first = np.unique(e.copy_group, return_index=True)
    keep = e.copy_group < 0
    keep[first[e.copy_group[first] >= 0]] = True
    return e.take(np.flatnonzero(keep))


def build(data: Path, e: SyntheticExtract, *, force_full: bool = False) -> Placement:
    s = stars(e)
    p = run(data, s.ids, s.embedding, force_full=force_full, threads=4, seed=FIT_SEED)
    names = {i: f"name {i}" for i in p.need_names}
    incremental.commit(data, p, names)
    return p


def by_id(p: Placement) -> dict[bytes, int]:
    return {row.tobytes(): i for i, row in enumerate(p.ids)}


def ids_of(p: Placement) -> set[int]:
    return set(p.constellation[p.constellation > 0].tolist())


def display(c: np.ndarray) -> np.ndarray:
    """The *Meaning* frame (contracts §6.1): median of each axis to 0, the 98 % quantile distance to 1."""
    c = c - np.median(c, axis=0)
    return c / np.quantile(np.linalg.norm(c, axis=1), 0.98)


def median_2d_move(before: Placement, after: Placement) -> float:
    """Median move of the stars in both builds, in the display frame, as a share of its diameter (2)."""
    old = by_id(before)
    both = np.array([row.tobytes() in old for row in after.ids])
    rows = np.array([old[row.tobytes()] for row in after.ids[both]])
    move = np.linalg.norm(display(after.coords["2d"][both]) - display(before.coords["2d"][rows]), axis=1)
    return float(np.median(move)) / 2.0


def cluster_hits(p: Placement, e: SyntheticExtract, rows: np.ndarray) -> tuple[int, int]:
    """(hits, total) over the ``rows`` drawn from a synthetic cluster: a hit lands in the constellation most fitted
    stars of that cluster have. Scattered rows (cluster -1) have no synthetic cluster to land in, so they are left
    out; the fit gathers them into one constellation of their own, where a new scattered row need not go.
    """
    truth = stars(e).cluster
    home = {}
    for c in np.unique(truth[truth >= 0]):
        ids, counts = np.unique(p.constellation[p.in_fit & (truth == c)], return_counts=True)
        home[int(c)] = int(ids[np.argmax(counts)])
    rows = rows[truth[rows] >= 0]
    return sum(int(p.constellation[r] == home[int(truth[r])]) for r in rows), len(rows)


def test_first_build_then_incremental(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="constellation_builder.incremental")
    e0 = synthetic_extract(SEED)
    first = build(tmp_path, e0)
    k = int(first.constellation.max())
    assert first.mode.kind == "first" and first.placed == 0 and first.report is not None
    assert sorted(set(first.constellation[first.constellation > 0].tolist())) == list(range(1, k + 1))
    assert first.counter == k and 6 <= k <= 10
    assert first.fit_info().placed == 0

    # 2 %: 40 new rows (one is a re-upload, folded), 10 removed.
    e1 = grow(e0, added=40, removed=10, seed=1)
    p = build(tmp_path, e1)
    old = by_id(first)
    in_old = np.array([row.tobytes() in old for row in p.ids])
    assert p.mode.kind == "incremental", str(p.mode)
    assert p.placed == int((~in_old).sum()) > 0
    assert p.fit_info() == incremental.FitInfo(first.fit.version, first.fit.stars, p.placed)
    assert p.mode.placed_share <= 0.05
    rows_old = np.array([old[row.tobytes()] for row in p.ids[in_old]])
    for s in SPACES:
        np.testing.assert_array_equal(p.coords[s][in_old], first.coords[s][rows_old])
    np.testing.assert_array_equal(p.constellation[in_old], first.constellation[rows_old])
    np.testing.assert_array_equal(p.strength[in_old], first.strength[rows_old])
    assert p.need_names == [] and p.counter == first.counter
    assert set(p.constellation[~in_old].tolist()) <= set(first.constellation.tolist())
    assert p.coords["2d"].dtype == np.float32 and np.isfinite(p.coords["2d"]).all()
    hits, total = cluster_hits(p, e1, np.flatnonzero(~in_old))
    print(f"incremental: {p.placed} placed of {p.mode.stars}; {hits} of {total} drawn from a synthetic cluster land in")
    print(f"it; {p.seconds}")
    assert total >= 25 and hits >= 0.9 * total
    assert any("not in the saved fit" in r.getMessage() for r in caplog.records)

    # The next incremental build takes the stars placed now from the saved assignment (no second transform()). A
    # seeded transform() gives the same output twice, so the saved coordinates are shifted first: only a build that
    # reads them back sees the shift.
    folder = tmp_path / "models" / first.fit.version
    saved = load_assignment(folder, first.fit.stars)
    assert saved is not None and saved.placed_ids.shape[0] == p.placed
    shift = {s: saved.placed_coords[s] + 100.0 for s in SPACES}
    save_assignment(folder, SavedAssignment(**{**vars(saved), "placed_coords": shift}), first.fit.stars)
    e2 = grow(e1, added=5, removed=0, seed=2)
    q = build(tmp_path, e2)
    assert q.mode.kind == "incremental"
    prev = by_id(p)
    again = np.array([prev.get(row.tobytes(), -1) for row in q.ids])
    was_placed = (again >= 0) & ~p.in_fit[np.maximum(again, 0)]
    assert was_placed.sum() == p.placed
    np.testing.assert_array_equal(q.coords["2d"][was_placed], p.coords["2d"][again[was_placed]] + 100.0)
    np.testing.assert_array_equal(q.constellation[was_placed], p.constellation[again[was_placed]])
    assert q.placed > p.placed


def test_refits_keep_ids_and_never_reuse_them(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="constellation_builder.incremental")
    e0 = synthetic_extract(SEED)
    first = build(tmp_path, e0)
    history = [first]

    # 8 %: a refit with init= from the old coordinates and transform() for the new stars.
    e1 = grow(e0, added=150, removed=20, seed=3)
    r1 = build(tmp_path, e1)
    assert (r1.mode.kind, r1.mode.start) == ("refit", "transform"), str(r1.mode)
    assert r1.placed == 0 and r1.fit_info().placed == 0 and r1.fit.version != first.fit.version
    assert r1.report is not None and r1.report.retention is not None
    assert r1.fit.params["epochs"] == incremental.REFIT_EPOCHS and "epochs" not in first.fit.params
    assert all(r1.fit.umaps[s].n_epochs is None for s in SPACES)  # transform() keeps umap-learn's default
    median_move = median_2d_move(first, r1)
    print(f"refit 8 %: {r1.report}; median 2D move {median_move:.1%} of the diameter; {r1.seconds}")
    assert r1.report.retention >= 0.9
    assert median_move < 0.10
    # The kept ids carry the names stored with the first build; only the fresh ones need new ones.
    assert len(r1.names) == r1.report.kept and len(r1.need_names) == r1.report.new
    assert all(r1.names[i] == f"name {i}" for i in r1.names)
    assert any("constellation ids:" in r.getMessage() for r in caplog.records)
    history.append(r1)

    # A corrupt pickle: refit from the nearest old star, and the build still finishes.
    (tmp_path / "models" / r1.fit.version / "clusterer.pkl").write_bytes(b"\x80\x05 broken")
    e2 = grow(e1, added=30, removed=10, seed=4)
    r2 = build(tmp_path, e2)
    assert (r2.mode.kind, r2.mode.start) == ("refit", "nearest"), str(r2.mode)
    assert r2.mode.reason.startswith("clusterer.pkl does not load")
    assert r2.report is not None and np.isfinite(r2.coords["2d"]).all()
    move2 = median_2d_move(r1, r2)
    print(f"refit after a corrupt pickle: {r2.report}; median 2D move {move2:.1%} of the diameter")
    assert r2.report.retention is not None and r2.report.retention >= 0.9
    assert move2 < 0.10
    history.append(r2)

    # --full after every photo of the constellation with the highest id was deleted: that id is lost.
    top = max(ids_of(r2))
    truth = stars(e2).cluster
    gone = int(np.bincount(truth[(r2.constellation == top) & (truth >= 0)]).argmax())
    e3 = e2.take(np.flatnonzero(e2.cluster != gone))
    r3 = build(tmp_path, e3, force_full=True)
    assert (r3.mode.kind, r3.mode.reason) == ("refit", "--full")
    print(f"refit --full without one cluster: {r3.report}")
    assert r3.report is not None and r3.report.lost >= 1 and top not in ids_of(r3)
    history.append(r3)

    # New photos of a new kind: more than 5 % new, a refit by share, and the new cluster gets a fresh id. It must not
    # be the lost one, although that id is no longer among the old constellations.
    e4 = grow(e3, added=240, removed=0, seed=5, new_clusters=1)
    r4 = build(tmp_path, e4)
    assert (r4.mode.kind, r4.mode.start) == ("refit", "transform"), str(r4.mode)
    assert "more than 5%" in r4.mode.reason
    print(f"refit with a new cluster: {r4.report}")
    assert r4.report is not None and r4.report.new >= 1
    assert top not in ids_of(r4)
    history.append(r4)

    # Ids are never reused: a fresh id is above the previous counter, and no id that any earlier build showed comes
    # back after it disappeared.
    shown: set[int] = set()
    for before, after in itertools.pairwise(history):
        prev, now = ids_of(before), ids_of(after)
        shown |= prev
        fresh = now - prev
        assert after.counter >= before.counter
        assert all(i > before.counter for i in fresh)
        assert not (fresh & shown), "an id that disappeared came back"
        assert all(after.names[i] == f"name {i}" for i in after.names)  # carried names are the stored ones


def test_refit_on_removed_stars_uses_init_and_keeps_ids(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="constellation_builder.incremental")
    e0 = synthetic_extract(SEED)
    first = build(tmp_path, e0)
    caplog.clear()

    # Remove 28 % of the fitted stars with 0 new stars (similar to excluding a large folder in Sources).
    first_stars = stars(e0)
    keep_n = first_stars.n - int(first_stars.n * 0.28)
    keep_ids = {row.tobytes() for row in first_stars.ids[:keep_n]}
    e1 = e0.take(np.array([i for i in range(e0.n) if e0.ids[i].tobytes() in keep_ids], dtype=np.int64))
    removed_expected = first.fit.stars - stars(e1).n
    assert removed_expected * 20 > first.fit.stars

    r = build(tmp_path, e1)
    assert (r.mode.kind, r.mode.start) == ("refit", "transform"), str(r.mode)
    assert (r.mode.placed, r.mode.removed, r.mode.fitted) == (0, removed_expected, first.fit.stars)
    assert "more than 5%" in r.mode.reason and "removed" in r.mode.reason
    assert r.placed == 0 and r.fit_info().placed == 0 and r.fit.version != first.fit.version
    assert r.fit.params["epochs"] == incremental.REFIT_EPOCHS
    # At 28 % removal on the 1.7k-star synthetic extract, a small cluster can shrink below min_cluster_size.
    assert r.report is not None and r.report.retention is not None and r.report.retention >= 0.8
    assert len(r.names) == r.report.kept and len(r.need_names) == r.report.new
    assert all(r.names[i] == f"name {i}" for i in r.names)
    assert median_2d_move(first, r) < 0.10
    messages = [rec.getMessage() for rec in caplog.records]
    assert any(f"refit starts {r.mode.stars} stars at their old place, 0 new ones" in m for m in messages)
    assert any(f"{removed_expected} of {first.fit.stars}" in m and "removed from the saved fit" in m for m in messages)


def test_refit_after_incremental_starts_placed_stars_at_their_place(monkeypatch: pytest.MonkeyPatch) -> None:
    # The refit chain above never refits after an incremental build, so stars placed before are checked here, with a
    # fake fit: they start at their stored coordinates (not transform()), and match() sees their stored ids.
    state = state_with(40)
    a = assignment_for(state.saved.fit, placed=3)
    state.assignment = a
    ids = np.concatenate([state.fitted_ids[2:], a.placed_ids, fake_ids(4, seed=77)])
    n, new = ids.shape[0], np.arange(ids.shape[0]) >= ids.shape[0] - 4
    placed = (np.arange(n) >= 38) & ~new
    mode = decide(state, ids, force_full=True)
    seen: dict[str, object] = {}

    def fake_transform(fit: Fit, x: np.ndarray, threads: int) -> dict[str, np.ndarray]:
        return {s: np.full((x.shape[0], d), 55.0, np.float32) for s, d in DIMS.items()}

    def fake_full_fit(x: np.ndarray, **kw: object) -> Fit:
        seen.update(kw)
        # New labels follow the old stable ids (7, 4, 9 → 0, 1, 2), so every old id is kept.
        old = np.concatenate([a.constellation[2:], a.placed_constellation, np.full(4, -1)])
        labels = np.select([old == 7, old == 4, old == 9], [0, 1, 2], -1).astype(np.int32)
        f = fake_fit(n=n, seed=5)
        f.labels = labels
        return f

    monkeypatch.setattr(incremental, "transform", fake_transform)
    monkeypatch.setattr(incremental, "full_fit", fake_full_fit)
    p = incremental.build_layout(state, mode, ids, np.ones((n, 8), np.float32))
    init = seen["init"]
    assert isinstance(init, dict) and seen["epochs"] == incremental.REFIT_EPOCHS
    for s in SPACES:
        np.testing.assert_array_equal(init[s][:38], state.arrays.coords[s][2:])
        np.testing.assert_array_equal(init[s][placed], a.placed_coords[s])
        assert (init[s][new] == 55.0).all()
    np.testing.assert_array_equal(p.constellation[placed], a.placed_constellation)
    assert p.counter == a.counter and p.report is not None and p.report.lost == 0


# ---------------------------------------------------------------------------------------------------------------------
# Coordinates that are not finite
# ---------------------------------------------------------------------------------------------------------------------


def all_finite(coords: dict[str, np.ndarray]) -> bool:
    return all(np.isfinite(coords[s]).all() for s in SPACES)


def warnings_in(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def own_rows(state: StoreState, new: int) -> tuple[np.ndarray, np.ndarray]:
    """The ids of the fit, the placed stars and ``new`` more, and embeddings where new star i is a copy of star i."""
    ids = np.concatenate([state.fitted_ids, state.assignment.placed_ids, fake_ids(new, seed=77)])
    old = ids.shape[0] - new
    x = np.random.default_rng(8).standard_normal((old, 64)).astype(np.float32)
    return ids, np.concatenate([x, x[:new]])


def fake_models(monkeypatch: pytest.MonkeyPatch, spoil: dict[str, tuple[int, float]]) -> dict[str, object]:
    """``transform()`` gives 55 everywhere, except the value of ``spoil`` in the row and space it names."""
    seen: dict[str, object] = {}

    def fake_transform(fit: Fit, x: np.ndarray, threads: int) -> dict[str, np.ndarray]:
        out = {s: np.full((x.shape[0], d), 55.0, np.float32) for s, d in DIMS.items()}
        for s, (row, value) in spoil.items():
            out[s][row, -1] = value
        return out

    def fake_predict(fit: Fit, coords10: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        seen["predict"] = coords10
        return np.zeros(len(coords10), np.int64), np.full(len(coords10), 200, np.uint8)

    def fake_full_fit(x: np.ndarray, **kw: object) -> Fit:
        seen.update(kw)
        f = fake_fit(T0.replace(hour=20), n=x.shape[0], seed=5)
        f.labels = seen.get("labels", f.labels)
        return f

    monkeypatch.setattr(incremental, "transform", fake_transform)
    monkeypatch.setattr(incremental, "predict", fake_predict)
    monkeypatch.setattr(incremental, "full_fit", fake_full_fit)
    return seen


@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf])
@pytest.mark.parametrize("kind", ["incremental", "refit"])
def test_a_new_star_without_finite_coordinates_goes_next_to_its_nearest(
    kind: str, value: float, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    state = state_with(100)
    state.assignment = assignment_for(state.saved.fit, placed=3)
    ids, x = own_rows(state, new=4)
    # New star 1 has no 2D place and new star 2 no 10D one; new stars 0 and 3 keep what transform() gave them.
    seen = fake_models(monkeypatch, {"2d": (1, value), "10d": (2, value)})
    mode = Mode(kind, "test", len(ids), 7, "transform")
    with caplog.at_level(logging.INFO):
        p = incremental.build_layout(state, mode, ids, x, seed=FIT_SEED)
    start = p.coords if kind == "incremental" else seen["init"]
    new = 103
    for s in SPACES:
        own = state.arrays.coords[s]
        assert (start[s][[new, new + 3]] == 55.0).all()
        np.testing.assert_allclose(start[s][[new + 1, new + 2]], own[[1, 2]], atol=0.1)  # the star it is a copy of
        np.testing.assert_array_equal(start[s][:100], own)
        np.testing.assert_array_equal(start[s][100:new], state.assignment.placed_coords[s])
    if kind == "incremental":
        np.testing.assert_array_equal(seen["predict"], p.coords["10d"][new:])
    (warning,) = warnings_in(caplog)
    assert "gave 2 star(s) no finite coordinates" in warning


def test_no_finite_start_at_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every star is new and none gets a place: a refit then takes UMAP's own start, and a placement fails."""
    state = state_with(40)
    seen = fake_models(monkeypatch, {"3d": (0, np.nan)})
    ids, x = fake_ids(1, seed=77), np.ones((1, 8), np.float32)
    incremental.build_layout(state, Mode("refit", "test", 1, 1, "transform"), ids, x)
    assert seen["init"] is None and seen["epochs"] is None
    with pytest.raises(ValueError, match="no star has finite coordinates"):
        incremental.build_layout(state, Mode("incremental", "test", 1, 1, "transform"), ids, x)


def test_a_placed_star_with_a_damaged_place_gets_a_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    f, _ = saved_store(tmp_path, n=100)
    path = tmp_path / "models" / f.version / modelstore.ASSIGNMENT
    with np.load(path) as z:
        arrays = {k: z[k] for k in z.files}
    arrays["placed_umap10"][1, 4] = np.nan
    arrays["placed_constellation"][1] = 4  # fake_predict() says 7
    np.savez(path, **arrays)
    state = read_store(tmp_path)
    assert state.saved is not None and state.assignment is not None
    ids, x = own_rows(state, new=0)
    fake_models(monkeypatch, {})
    mode = decide(state, ids)
    assert mode.kind == "incremental"  # no refit for it
    p = incremental.build_layout(state, mode, ids, x)
    assert warnings_in(caplog) == ["layout: 1 saved place(s) are not finite; those stars get a new one"]
    for s in SPACES:
        assert (p.coords[s][101] == 55.0).all()
        np.testing.assert_array_equal(p.coords[s][[100, 102]], state.assignment.placed_coords[s][[0, 2]])
    np.testing.assert_array_equal(p.constellation[100:], state.assignment.placed_constellation)
    np.testing.assert_array_equal(p.strength[100:], state.assignment.placed_strength)
    incremental.commit(tmp_path, p)
    healed = read_store(tmp_path)
    assert healed.assignment is not None and all_finite(healed.assignment.placed_coords)
    caplog.clear()
    again = incremental.build_layout(healed, decide(healed, ids), ids, x)
    assert not warnings_in(caplog)
    for s in SPACES:
        np.testing.assert_array_equal(again.coords[s], p.coords[s])
    np.testing.assert_array_equal(again.constellation, p.constellation)


@pytest.mark.parametrize("space", SPACES)
def test_a_fit_with_damaged_coordinates_is_replaced_and_keeps_its_ids(
    space: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    f, _ = saved_store(tmp_path, n=300)
    path = tmp_path / "models" / f.version / f"umap{DIMS[space]}.npy"
    c = np.load(path)
    c[[3, 9], 0] = np.nan, np.inf
    np.save(path, c)
    state = read_store(tmp_path)
    assert state.saved is None and state.assignment is not None
    ids, x = own_rows(state, new=0)
    mode = decide(state, ids)
    assert (mode.kind, mode.start) == ("refit", "nearest")
    assert mode.reason == f"models/{f.version}: 2 of 300 stars have coordinates that are not finite"
    a = state.assignment
    seen = fake_models(monkeypatch, {})
    stable = np.concatenate([a.constellation, a.placed_constellation])
    seen["labels"] = np.select([stable == 7, stable == 4, stable == 9], [0, 1, 2], -1).astype(np.int32)
    p = incremental.build_layout(state, mode, ids, x, seed=FIT_SEED)
    assert warnings_in(caplog) == ["layout: 2 saved place(s) are not finite; those stars get a new one"]
    init = seen["init"]
    assert all_finite(init)
    good = np.delete(np.arange(300), [3, 9])
    np.testing.assert_array_equal(init[space][good], c[good])
    np.testing.assert_array_equal(p.constellation, stable)
    assert p.names == a.names and p.counter == a.counter
    incremental.commit(tmp_path, p)
    healed = read_store(tmp_path)
    assert healed.saved is not None and decide(healed, ids).kind == "incremental"


def test_a_photo_identical_to_15_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The cause, through umap-learn itself: for such a photo ``smooth_knn_dist`` reads whatever the memory holds, so
    here that is always NaN. The build that places it works, and so does the refit after it."""
    import umap.umap_

    real = umap.umap_.smooth_knn_dist
    unlucky: list[int] = []

    def smooth(distances: np.ndarray, *args: object, **kw: object) -> tuple[np.ndarray, np.ndarray]:
        sigma, rho = real(distances, *args, **kw)
        if kw.get("local_connectivity") == 0.0:  # only transform()
            none = distances.max(axis=1) < 1e-6
            unlucky.append(int(none.sum()))
            rho[none] = np.nan
        return sigma, rho

    monkeypatch.setattr(umap.umap_, "smooth_knn_dist", smooth)
    rng = np.random.default_rng(4)
    centres = 2 * rng.standard_normal((4, 32))
    x = (centres[np.arange(340) % 4] + rng.standard_normal((340, 32))).astype(np.float32)
    x[:30] = x[0]  # 30 identical photos in the fit,
    x[[300, 320]] = x[0]  # one in the next build and one in the build after that
    ids = fake_ids(340)

    def at(n: int) -> Placement:
        caplog.clear()
        p = run(tmp_path, ids[:n], x[:n], threads=4, seed=FIT_SEED)
        incremental.commit(tmp_path, p)
        assert all_finite(p.coords)
        return p

    assert at(300).mode.kind == "first" and not warnings_in(caplog)
    p = at(304)
    assert (p.mode.kind, unlucky) == ("incremental", [1, 1, 1])
    (warning,) = warnings_in(caplog)
    assert "gave 1 star(s) no finite coordinates" in warning
    for s in SPACES:
        assert np.linalg.norm(p.coords[s][300] - p.coords[s][:30], axis=1).min() < 0.1
    assert p.constellation[300] in p.constellation[:30]
    assert (at(340).mode.kind, unlucky[3:]) == ("refit", [1, 1, 1])
    assert len(warnings_in(caplog)) == 1


# ---------------------------------------------------------------------------------------------------------------------
# Inheritance at Jaccard ≥ 0.3: saved with the assignment, kept by later builds
# ---------------------------------------------------------------------------------------------------------------------


def test_refit_inheritance_is_saved_and_kept_by_the_next_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A fake refit keeps stable ids 7 and 9 and only 40 % of id 4's stars (the rest become noise): id 4 is lost, the
    # remnant gets the fresh id 10 and inherits 4's name and override entry. Both survive commit(), read_store() and
    # an incremental build.
    state = state_with(40)
    a = state.assignment
    assert a is not None
    ids = state.fitted_ids
    four = np.flatnonzero(a.constellation == 4)
    keep = four[: int(len(four) * 0.4)]
    assert 0.3 <= len(keep) / len(four) < 0.5  # the band where a name and an override are inherited

    def fake_full_fit(x: np.ndarray, **kw: object) -> Fit:
        f = fake_fit(n=40, seed=5)
        old = a.constellation
        f.labels = np.select([old == 7, old == 9, np.isin(np.arange(40), keep)], [0, 2, 1], -1).astype(np.int32)
        return f

    monkeypatch.setattr(incremental, "full_fit", fake_full_fit)
    x = np.ones((40, 8), np.float32)
    p = incremental.build_layout(state, decide(state, ids, force_full=True), ids, x)
    assert p.report is not None and (p.report.kept, p.report.lost, p.report.inherited) == (2, 1, 1)
    assert set(np.unique(p.constellation[keep])) == {10}
    assert p.names[10] == "Four & More" and p.need_names == []
    assert p.predecessors == {10: (4,)}

    incremental.commit(tmp_path, p)
    saved = read_store(tmp_path)
    assert saved.assignment is not None and saved.assignment.predecessors == {10: (4,)}
    later = incremental.build_layout(saved, decide(saved, ids), ids, x)
    assert later.mode.kind == "incremental" and later.predecessors == {10: (4,)}
    named = apply_overrides({10: later.names[10]}, {4: Override(hide=True)}, later.predecessors)
    assert named[10] == Named("Four & More", "ctfidf", True)


def test_assignment_without_predecessors_loads_and_bad_ones_are_refused(tmp_path: Path) -> None:
    f, _ = saved_store(tmp_path)
    folder = tmp_path / "models" / f.version
    # An assignment.npz written by an older version has no predecessors entry: it loads with none.
    with np.load(folder / modelstore.ASSIGNMENT) as z:
        arrays = {k: z[k] for k in z.files if k != "predecessors"}
    np.savez(folder / modelstore.ASSIGNMENT, **arrays)
    loaded = load_assignment(folder, f.stars)
    assert loaded is not None and loaded.predecessors == {}
    # A predecessor must be an older issued id (ids only grow).
    for bad in ({9: (9,)}, {4: (7,)}, {9: ()}, {12: (4,)}, {9: (0,)}):
        with pytest.raises(modelstore.ModelStoreError, match="predecessor"):
            save_assignment(folder, SavedAssignment(**{**vars(assignment_for(f)), "predecessors": bad}), f.stars)
    good = SavedAssignment(**{**vars(assignment_for(f)), "predecessors": {9: (7, 4)}})
    save_assignment(folder, good, f.stars)
    reloaded = load_assignment(folder, f.stars)
    assert reloaded is not None and reloaded.predecessors == {9: (7, 4)}

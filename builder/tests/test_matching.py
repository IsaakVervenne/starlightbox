"""Stable constellation ids: Jaccard matching across refits."""

from __future__ import annotations

import time

import numpy as np
import pytest
from constellation_builder.matching import (
    NOISE,
    Assignment,
    Matching,
    MatchingError,
    MatchReport,
    carry,
    first_ids,
    match,
    predecessors,
)


def uuids(index: np.ndarray | range) -> np.ndarray:
    """Synthetic asset UUIDs whose byte order is the index order (so "smallest member UUID" = smallest index)."""
    index = np.asarray(index, np.uint64)
    out = np.zeros((len(index), 16), np.uint8)
    out[:, 8:] = index.astype(">u8").view(np.uint8).reshape(-1, 8)
    return out


def assign(groups: dict[int, range | list[int] | np.ndarray]) -> Assignment:
    """An assignment from label → asset indices."""
    none = [np.empty(0, np.int64)]
    labels = np.concatenate([np.full(len(g), label, np.int64) for label, g in groups.items()] or none)
    index = np.concatenate([np.asarray(g, np.int64) for g in groups.values()] or none)
    return Assignment(ids=uuids(index), labels=labels)


def ids_by_asset(a: Assignment, m: Matching) -> dict[bytes, int]:
    return dict(zip((bytes(row) for row in a.ids), m.assign(a.labels).tolist(), strict=True))


def test_identical_labels_keep_every_id() -> None:
    new = assign({0: range(0, 300), 1: range(300, 500), 2: range(500, 600)})
    first = first_ids(new)
    old = Assignment(ids=new.ids, labels=first.assign(new.labels))
    m = match(old, new, first.counter)
    assert m.ids == first.ids
    assert m.counter == first.counter == 3
    assert m.kept == {1, 2, 3}
    assert m.report == MatchReport(old=3, kept=3, lost=0, new=0)


def test_permuted_labels_keep_every_id_under_its_old_id() -> None:
    old = assign({7: range(0, 300), 3: range(300, 500), 12: range(500, 600)})
    new = assign({2: range(0, 300), 0: range(300, 500), 1: range(500, 600)})
    m = match(old, new, 12)
    assert m.ids == {2: 7, 0: 3, 1: 12}
    assert m.counter == 12
    assert m.report == MatchReport(old=3, kept=3, lost=0, new=0)


@pytest.mark.parametrize(("overlap", "matched"), [(500, True), (499, False)])
def test_threshold_is_jaccard_half_inclusive(overlap: int, matched: bool) -> None:
    # Old constellation 1 lies inside the new cluster of 1,000 assets; the rest of that cluster comes from two old
    # constellations too small to match it, so constellation 1 is the only candidate: Jaccard = overlap / 1000.
    rest = 1000 - overlap
    old = assign({1: range(0, overlap), 2: range(overlap, overlap + rest // 2), 3: range(overlap + rest // 2, 1000)})
    new = assign({0: range(0, 1000)})
    m = match(old, new, 3)
    assert m.ids == ({0: 1} if matched else {0: 4})
    assert m.report.kept == int(matched)


def test_exact_half_split_goes_to_the_half_with_the_smallest_uuid() -> None:
    # A tie at exactly 0.5: both halves are equal in size, so the one with the smallest member UUID keeps the id.
    old = assign({1: range(0, 200)})
    new = assign({5: range(100, 200), 9: range(0, 100)})
    m = match(old, new, 1)
    assert m.ids == {9: 1, 5: 2}


def test_exact_half_merge_goes_to_the_lower_old_id() -> None:
    # A tie at exactly 0.5 on the other side: two equal old constellations merge, the lower id keeps the cluster.
    old = assign({8: range(0, 100), 3: range(100, 200)})
    new = assign({0: range(0, 200)})
    m = match(old, new, 8)
    assert m.ids == {0: 3}
    assert m.report == MatchReport(old=2, kept=1, lost=1, new=0)


def test_split_60_40_larger_part_keeps_the_id() -> None:
    old = assign({1: range(0, 1000), 2: range(1000, 1300)})
    new = assign({0: range(0, 600), 1: range(600, 1000), 2: range(1000, 1300)})
    m = match(old, new, 2)
    assert m.ids == {0: 1, 1: 3, 2: 2}
    assert m.report == MatchReport(old=2, kept=2, lost=0, new=1)
    # The 400 part has Jaccard 0.4 with constellation 1, but 1 is kept: nothing is inherited twice.
    assert m.inherits == {}


def test_merge_larger_overlap_keeps_the_id_and_the_other_is_lost() -> None:
    old = assign({1: range(0, 400), 2: range(400, 1000)})
    new = assign({0: range(0, 1000)})
    m = match(old, new, 2)
    assert m.ids == {0: 2}
    assert m.kept == {2}
    assert m.report == MatchReport(old=2, kept=1, lost=1, new=0)
    # Constellation 1 has Jaccard 0.4 with the merged cluster, which already kept id 2: no inheritance.
    assert m.inherits == {}


def test_lost_id_is_never_reissued() -> None:
    first = first_ids(assign({0: range(0, 600), 1: range(600, 1000)}))
    assert first.ids == {0: 1, 1: 2} and first.counter == 2
    # Refit 1: the two merge, id 2 is lost.
    a1 = assign({0: range(0, 1000)})
    m1 = match(assign({1: range(0, 600), 2: range(600, 1000)}), a1, first.counter)
    assert m1.ids == {0: 1} and m1.counter == 2
    # Refit 2: they split again; the second part gets a fresh id, not the lost 2.
    a2 = assign({0: range(0, 600), 1: range(600, 1000)})
    m2 = match(Assignment(ids=a1.ids, labels=m1.assign(a1.labels)), a2, m1.counter)
    assert m2.ids == {0: 1, 1: 3}
    assert m2.counter == 3


def test_counter_never_goes_down_and_fresh_ids_follow_it() -> None:
    old = assign({1: range(0, 100)})
    new = assign({0: range(0, 100), 1: range(100, 300)})  # cluster 1 holds only new assets
    m = match(old, new, 40)
    assert m.ids == {0: 1, 1: 41}
    assert m.counter == 41
    assert match(old, assign({0: range(0, 100)}), 40).counter == 40


def test_fresh_ids_go_by_size_then_smallest_uuid() -> None:
    m = first_ids(assign({0: range(0, 30), 1: [70, *range(150, 199)], 2: range(100, 150), 3: range(30, 70)}))
    # Sizes 30, 50, 50, 40; the two of 50 are ordered by their smallest member (70 before 100).
    assert m.ids == {1: 1, 2: 2, 3: 3, 0: 4}
    assert m.report == MatchReport(old=0, kept=0, lost=0, new=4)
    assert m.report.retention is None


def test_jaccard_counts_only_assets_present_in_both() -> None:
    # Constellation 1 lost 100 of its 200 assets (deleted), and its cluster gained 300 new assets: over the 100 shared
    # assets the overlap is complete. Constellation 2 is gone entirely and is lost.
    old = assign({1: range(0, 200), 2: range(1000, 1100)})
    new = assign({0: [*range(0, 100), *range(2000, 2300)]})
    m = match(old, new, 2)
    assert m.ids == {0: 1}
    assert m.report == MatchReport(old=2, kept=1, lost=1, new=0)


def test_noise_labels_take_no_part() -> None:
    old = assign({1: range(0, 100), -1: range(100, 400)})
    new = assign({0: range(0, 100), -1: range(100, 400)})
    m = match(old, new, 1)
    assert m.ids == {0: 1}
    assert m.assign(np.array([0, -1, 0])).tolist() == [1, NOISE, 1]


def test_a_remnant_does_not_inherit_a_constellation_that_became_noise() -> None:
    # Constellation 1 (1,000 assets) dissolves: 990 become noise, 10 join cluster 0 with 200 assets that were noise.
    # Over the shared assets, constellation 1 and cluster 0 share 10 of 1,200: Jaccard ≈ 0.008, so cluster 0 is new
    # and does not take the name or override of constellation 1. Dropping noise before the overlap gave 10 / 10 = 1.
    old = assign({1: range(0, 1000), -1: range(1000, 1200)})
    new = assign({0: [*range(990, 1200)], -1: range(0, 990)})
    m = match(old, new, 1)
    assert m.ids == {0: 2}
    assert m.report == MatchReport(old=1, kept=0, lost=1, new=1)


def test_noise_on_the_other_side_counts_against_the_overlap() -> None:
    # 400 of constellation 1's 1,000 assets stay together, 600 become noise: Jaccard 400 / 1000 < 0.5. Noise
    # counts in the union, never in the overlap.
    old = assign({1: range(0, 1000)})
    assert match(old, assign({0: range(0, 400), -1: range(400, 1000)}), 1).ids == {0: 2}
    assert match(old, assign({0: range(0, 500), -1: range(500, 1000)}), 1).ids == {0: 1}


def test_empty_inputs() -> None:
    empty = assign({})
    m = match(empty, empty, 5)
    assert m.ids == {} and m.counter == 5 and m.kept == frozenset()
    assert m.report == MatchReport(old=0, kept=0, lost=0, new=0)
    gone = match(assign({1: range(0, 10), 4: range(10, 20)}), empty, 4)
    assert gone.ids == {} and gone.counter == 4
    assert gone.report == MatchReport(old=2, kept=0, lost=2, new=0)
    all_noise = first_ids(assign({-1: range(0, 10)}))
    assert all_noise.ids == {} and all_noise.counter == 0
    assert all_noise.assign(np.full(3, NOISE)).tolist() == [NOISE] * 3


def test_shuffled_input_order_and_labels_give_the_same_ids() -> None:
    rng = np.random.default_rng(51)
    n = 5000
    old_ids = rng.integers(1, 40, n)
    old_ids[rng.random(n) < 0.2] = NOISE
    # The new fit moves 30 % of the assets to a random cluster, drops a few and adds new ones.
    new_labels = np.where(rng.random(n) < 0.3, rng.integers(0, 45, n), old_ids % 37)
    new_labels[rng.random(n) < 0.2] = NOISE
    old = Assignment(ids=uuids(range(n)), labels=old_ids)
    new = Assignment(ids=uuids(range(500, n + 500)), labels=np.roll(new_labels, -500))
    base = match(old, new, 60)
    assert 0 < base.report.kept < base.report.old  # the case exercises both outcomes
    for _ in range(3):
        po, pn = rng.permutation(n), rng.permutation(n)
        relabel = rng.permutation(100)
        new2 = Assignment(ids=new.ids[pn], labels=np.where(new.labels[pn] >= 0, relabel[new.labels[pn]], NOISE))
        m = match(Assignment(ids=old.ids[po], labels=old.labels[po]), new2, 60)
        assert ids_by_asset(new2, m) == ids_by_asset(new, base)
        assert m.counter == base.counter
        assert m.report == base.report


def test_50000_assets_100_clusters_under_one_second() -> None:
    rng = np.random.default_rng(100)
    n, k = 50_000, 100
    old_ids = rng.integers(1, k + 1, n)
    new_labels = np.where(rng.random(n) < 0.15, rng.integers(0, k, n), old_ids - 1)
    old = Assignment(ids=uuids(rng.permutation(n)), labels=old_ids)
    p = rng.permutation(n)
    new = Assignment(ids=old.ids[p], labels=new_labels[p])
    start = time.perf_counter()
    m = match(old, new, k)
    elapsed = time.perf_counter() - start
    print(f"match: {n} assets x {k} clusters in {elapsed * 1000:.1f} ms; {m.report}")
    assert m.report.kept == k
    assert elapsed < 1.0


def test_carry_keeps_names_of_kept_ids_only() -> None:
    old = assign({1: range(0, 400), 2: range(400, 1000)})
    m = match(old, assign({0: range(0, 1000), 1: range(1000, 1200)}), 2)
    names = {1: ("Snow and pines", "ctfidf"), 2: ("Beach at dusk", "ctfidf")}
    assert carry(names, m) == {2: ("Beach at dusk", "ctfidf")}
    assert carry({}, m) == {}


def test_report_line_has_counts_only() -> None:
    assert str(MatchReport(old=100, kept=80, lost=20, new=25, inherited=5)) == (
        "constellation ids: 100 old, 80 kept (80.0%), 20 lost, 25 new (5 inherit a lost id's name and override)"
    )


def test_assign_rejects_an_unknown_label() -> None:
    m = first_ids(assign({0: range(0, 10)}))
    with pytest.raises(MatchingError, match=r"^labels: a label without an id$"):
        m.assign(np.array([0, 1]))


@pytest.mark.parametrize(
    ("old", "new", "counter", "message"),
    [
        (assign({1: [0, 0]}), assign({0: [0]}), 1, r"^old\.ids: not unique$"),
        (assign({1: [0]}), assign({0: [3, 3]}), 1, r"^new\.ids: not unique$"),
        (assign({0: [0]}), assign({0: [0]}), 1, r"^old\.labels: a constellation id below 1$"),
        (assign({5: [0]}), assign({0: [0]}), 4, r"^counter: below an old constellation id$"),
        (assign({1: [0]}), assign({0: [0]}), -1, r"^counter: must be ≥ 0$"),
        (Assignment(ids=uuids(range(2)), labels=np.zeros(3, np.int64)), assign({0: [0]}), 1, r"^old\.labels:"),
        (assign({1: [0]}), Assignment(ids=np.zeros((1, 8), np.uint8), labels=np.zeros(1, np.int64)), 1, r"^new\.ids:"),
    ],
)
def test_rejects_broken_input(old: Assignment, new: Assignment, counter: int, message: str) -> None:
    with pytest.raises(MatchingError, match=message):
        match(old, new, counter)


# ---------------------------------------------------------------------------------------------------------------------
# Inheritance at Jaccard ≥ 0.3 (ADR 0007)
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("overlap", "inherits"), [(300, True), (299, False), (400, True), (499, True)])
def test_fresh_id_inherits_a_lost_id_at_jaccard_three_tenths_inclusive(overlap: int, inherits: bool) -> None:
    # Constellation 1 keeps `overlap` of its 1,000 stars together, the rest become noise: Jaccard = overlap / 1000.
    old = assign({1: range(0, 1000)})
    m = match(old, assign({0: range(0, overlap), -1: range(overlap, 1000)}), 1)
    assert m.ids == {0: 2}  # the id itself stays fresh: ids keep the 0.5 rule
    assert m.kept == frozenset() and m.counter == 2
    assert m.inherits == ({2: 1} if inherits else {})
    assert m.report == MatchReport(old=1, kept=0, lost=1, new=1, inherited=int(inherits))


def test_inheritance_is_one_to_one_and_follows_the_tie_breaks() -> None:
    # Constellation 1 splits into two equal fresh parts of 450 (Jaccard 0.45 each): only one inherits, the one first
    # in fresh-id order (equal size, so the smallest member UUID). Constellations 2 and 3 both overlap fresh cluster 7:
    # 3 at 300 / 650 ≈ 0.46 wins over 2 at 250 / 700 ≈ 0.36, and 2 inherits nothing.
    old = assign({1: range(0, 1000), 2: range(1000, 1400), 3: range(1400, 1800)})
    new = assign({
        5: range(550, 1000), 6: range(0, 450), 7: [*range(1000, 1250), *range(1400, 1700)],
        -1: [*range(450, 550), *range(1250, 1400), *range(1700, 1800)],
    })  # fmt: skip
    m = match(old, new, 3)
    # Fresh ids: 7 (550 stars) → 4, 6 (450, smallest UUID 0) → 5, 5 (450) → 6.
    assert m.ids == {7: 4, 6: 5, 5: 6}
    assert m.inherits == {5: 1, 4: 3}
    assert m.report == MatchReport(old=3, kept=0, lost=3, new=3, inherited=2)


def test_carry_gives_an_inheriting_id_the_lost_name() -> None:
    old = assign({1: range(0, 1000), 2: range(1000, 1300)})
    m = match(old, assign({0: range(0, 400), 1: range(1000, 1300), -1: range(400, 1000)}), 2)
    assert m.ids == {1: 2, 0: 3} and m.inherits == {3: 1}
    names = {1: ("Snow and pines", "ctfidf"), 2: ("Beach at dusk", "ctfidf")}
    assert carry(names, m) == {2: ("Beach at dusk", "ctfidf"), 3: ("Snow and pines", "ctfidf")}


def test_predecessors_chain_over_refits() -> None:
    # Refit 1: constellation 1 keeps 40 % (fresh id 3 inherits 1); 2 is kept. Refit 2: 3 keeps 40 % again (fresh 4
    # inherits 3, and so 1); 2 is kept and keeps its empty list.
    a0 = assign({1: range(0, 1000), 2: range(1000, 1300)})
    a1 = assign({0: range(0, 400), 1: range(1000, 1300), -1: range(400, 1000)})
    m1 = match(a0, a1, 2)
    p1 = predecessors({}, m1)
    assert p1 == {3: (1,)}
    a1_ids = Assignment(ids=a1.ids, labels=m1.assign(a1.labels))
    a2 = assign({0: range(0, 150), 1: range(1000, 1300), -1: range(150, 1000)})
    m2 = match(a1_ids, a2, m1.counter)
    assert m2.ids == {1: 2, 0: 4} and m2.inherits == {4: 3}
    assert predecessors(p1, m2) == {4: (3, 1)}
    # A kept id keeps its list: refit 3 changes nothing.
    m3 = match(Assignment(ids=a2.ids, labels=m2.assign(a2.labels)), a2, m2.counter)
    assert predecessors({4: (3, 1)}, m3) == {4: (3, 1)}

"""Exact copies: candidates, the cosine cut, connected components and the winner rule."""

from __future__ import annotations

import importlib.util
import sys
from collections import defaultdict
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest
from constellation_builder.copies import COSINE, copy_groups, winners
from constellation_builder.extract import EMBEDDING_DIM
from constellation_builder.points import build_point_table
from constellation_builder.synthetic import SyntheticExtract


def _load_worked_example() -> ModuleType:
    # Tests run with --import-mode=importlib, so a sibling module is not importable by name; load it by path.
    name = "constellation_builder_tests_worked_example"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("worked_example.py"))
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


we = _load_worked_example()
DAY = 86_400 * 10**6


def _at_cosine(c: float, axis: int = 1) -> np.ndarray:
    """A unit vector with cosine ``c`` to the first basis vector."""
    v = np.zeros(EMBEDDING_DIM, dtype=np.float64)
    v[0], v[axis] = c, np.sqrt(1.0 - c * c)
    return v.astype(np.float32)


# --- the winner rule: one test per step, each with every later step pointing the other way ----------------------------

# (loser, winner) field values; UUID 1 is the lower one.
WINNER_STEPS = {
    "timeline over archive": (
        {"uuid": 1, "archived": True, "favourite": True, "created_at": 0},
        {"uuid": 2, "archived": False, "favourite": False, "created_at": 5 * DAY},
    ),
    "favourite": (
        {"uuid": 1, "favourite": False, "created_at": 0},
        {"uuid": 2, "favourite": True, "created_at": 5 * DAY},
    ),
    "oldest createdAt": (
        {"uuid": 1, "created_at": 5 * DAY},
        {"uuid": 2, "created_at": 0},
    ),
    "lowest UUID": (
        {"uuid": 2, "created_at": 0},
        {"uuid": 1, "created_at": 0},
    ),
}


@pytest.mark.parametrize("step", list(WINNER_STEPS))
@pytest.mark.parametrize("loser_first", [True, False])
def test_winner_rule(step: str, loser_first: bool) -> None:
    loser, winner = WINNER_STEPS[step]
    same = {"file_size": 4096, "embedding": we.unit(0)}
    pair = [{**loser, **same}, {**winner, **same}]
    if not loser_first:
        pair.reverse()
    e = we.make_extract(pair)
    w = 1 if loser_first else 0
    assert winners(e).tolist() == [w, w]
    table = build_point_table(e)
    assert table.ids.tobytes() == we.uuid_bytes(winner["uuid"])
    assert table.folded.tobytes() == we.uuid_bytes(loser["uuid"])
    assert table.copies.tolist() == [2]


def test_a_group_of_300_gives_copies_255_and_299_rows() -> None:
    same = {"file_size": 77_000, "embedding": we.unit(0)}
    assets = [{"uuid": 1000 + i, "created_at": i, **same} for i in range(300)]
    assets.append({"uuid": 5, "file_size": 77_000})  # same size, other embedding: a star of its own
    table = build_point_table(we.make_extract(assets))
    assert table.n == 2
    big = table.ids.tobytes().index(we.uuid_bytes(1000)) // 16  # the oldest createdAt wins
    assert table.copies[big] == 255 and table.copies[1 - big] == 1
    assert table.folded.shape == (299, 16)
    assert set(table.folded_winner.tolist()) == {big}


@pytest.mark.parametrize(("cosine", "folded"), [(0.998, False), (0.9985, False), (0.9991, True), (0.9995, True)])
def test_cosine_cut(cosine: float, folded: bool) -> None:
    e = we.make_extract(
        [
            {"uuid": 1, "file_size": 4096, "embedding": we.unit(0)},
            {"uuid": 2, "file_size": 4096, "embedding": _at_cosine(cosine)},
        ]
    )
    assert (copy_groups(e.embedding, e.file_size) >= 0).all() == folded
    assert build_point_table(e).n == (1 if folded else 2)


def test_different_file_sizes_are_never_folded() -> None:
    e = we.make_extract(
        [
            {"uuid": 1, "file_size": 4096, "embedding": we.unit(0)},
            {"uuid": 2, "file_size": 4097, "embedding": we.unit(0)},
        ]
    )
    assert copy_groups(e.embedding, e.file_size).tolist() == [-1, -1]
    assert build_point_table(e).n == 2


@pytest.mark.parametrize("size", [-1, 0])
def test_unknown_or_zero_file_size_is_never_a_copy(size: int) -> None:
    e = we.make_extract([{"uuid": u, "file_size": size, "embedding": we.unit(0)} for u in (1, 2, 3)])
    assert copy_groups(e.embedding, e.file_size).tolist() == [-1, -1, -1]
    assert build_point_table(e).n == 3


def test_groups_are_connected_components() -> None:
    # a~b and b~c pass the cut, a~c does not: one group of three all the same (union-find).
    angle = np.arccos(0.9993)
    vectors = []
    for k in range(3):
        v = np.zeros(EMBEDDING_DIM, dtype=np.float64)
        v[0], v[1] = np.cos(k * angle), np.sin(k * angle)
        vectors.append(v.astype(np.float32))
    assert float(vectors[0].astype(np.float64) @ vectors[2]) < COSINE
    e = we.make_extract([{"uuid": k + 1, "file_size": 4096, "embedding": v} for k, v in enumerate(vectors)])
    assert copy_groups(e.embedding, e.file_size).tolist() == [0, 0, 0]
    assert build_point_table(e).copies.tolist() == [3]


def test_zero_embedding_is_never_a_copy() -> None:
    e = we.make_extract([{"uuid": u, "file_size": 4096, "embedding": None} for u in (1, 2)])
    assert copy_groups(e.embedding, e.file_size).tolist() == [-1, -1]


def test_synthetic_groups_are_the_planted_ones(extract_2000: SyntheticExtract) -> None:
    e = extract_2000
    group = copy_groups(e.embedding, e.file_size)
    found: dict[int, set[int]] = defaultdict(set)
    planted: dict[int, set[int]] = defaultdict(set)
    for i, (g, p) in enumerate(zip(group.tolist(), e.copy_group.tolist(), strict=True)):
        if g >= 0:
            found[g].add(i)
        if p >= 0:
            planted[p].add(i)
    # The planted groups include the near copy (cosine 0.9995) and leave out the false candidate (cosine 0.98).
    assert {frozenset(s) for s in found.values()} == {frozenset(s) for s in planted.values()}


def test_synthetic_winners_follow_the_rule(extract_2000: SyntheticExtract) -> None:
    e = extract_2000
    carrier = winners(e)
    groups: dict[int, list[int]] = defaultdict(list)
    for i, g in enumerate(e.copy_group.tolist()):
        if g >= 0:
            groups[g].append(i)
    for rows in groups.values():
        best = min(rows, key=lambda r: (e.archived[r], not e.favourite[r], e.created_at[r], e.ids[r].tobytes()))
        assert {int(carrier[r]) for r in rows} == {best}

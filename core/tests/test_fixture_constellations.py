"""The fixture generator's constellation count: any count builds a snapshot that passes the check, has
exactly that many constellations, and keeps muted, unnamed, override-named, c-TF-IDF-named and noise cases."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from constellation_core import fixture
from constellation_core import snapshot as s


def _cases(folder: Path) -> tuple[list[dict[str, Any]], dict[str, bool]]:
    manifest = s.check_snapshot(folder)
    points = s.read_sections((folder / "points.bin").read_bytes(), manifest["files"]["points.bin"])
    table = manifest["dictionaries"]["constellations"]
    found = {
        "noise": s.NONE in points["constellation"],
        "muted": any(c["muted"] for c in table),
        "unnamed": any(c["name"] is None for c in table),
        "override name": any(c["nameSource"] == "override" for c in table),
        "c-TF-IDF name": any(c["nameSource"] == "ctfidf" for c in table),
        "gaps in ids": [c["key"] for c in table] != [f"k:{i + 1}" for i in range(len(table))],
    }
    return table, found


def test_150_constellations_at_2000_points_pass_the_check(tmp_path: Path) -> None:
    table, found = _cases(fixture.write(tmp_path, constellations=150))
    assert len(table) == 150
    assert [case for case, ok in found.items() if not ok] == []
    # Unique ids, so every entry is a real constellation and not a repeat of the first 12.
    assert len({c["key"] for c in table}) == 150


@pytest.mark.parametrize("count", [2, 3, 7, 40])
def test_other_counts_keep_every_case(tmp_path: Path, count: int) -> None:
    table, found = _cases(fixture.write(tmp_path, seed=5, n=400, constellations=count))
    assert len(table) == count
    # Three kinds of name need three constellations; two still have muted, unnamed, an override name and a gap.
    missing = [case for case, ok in found.items() if not ok]
    assert missing == ([] if count >= 3 else ["c-TF-IDF name"])


def test_a_light_constellation_still_gets_a_point(tmp_path: Path) -> None:
    # About 1.8 clustered points per constellation: without the refill many would draw none and drop out.
    table, found = _cases(fixture.write(tmp_path, seed=5, n=300, constellations=150))
    assert len(table) == 150
    assert [case for case, ok in found.items() if not ok] == []


def test_more_constellations_than_points_still_pass_the_check(tmp_path: Path) -> None:
    table, _ = _cases(fixture.write(tmp_path, seed=5, n=30, constellations=200))
    # The refill stops once no constellation has two points to give.
    assert 1 <= len(table) <= 30
    assert all(c["size"] == 1 for c in table)


def test_the_default_is_the_committed_count() -> None:
    assert fixture.CONSTELLATIONS == 12
    assert fixture.build(n=200).files == fixture.build(n=200, constellations=12).files


@pytest.mark.parametrize("count", [0, fixture.MAX_CONSTELLATIONS + 1])
def test_a_count_out_of_range_is_refused(count: int) -> None:
    with pytest.raises(ValueError, match="constellations"):
        fixture.build(n=10, constellations=count)


def test_the_cli_flag(tmp_path: Path) -> None:
    fixture.main([str(tmp_path), "--points", "300", "--constellations", "25"])
    table, _ = _cases((tmp_path / "current").resolve())
    assert len(table) == 25
    with pytest.raises(SystemExit):
        fixture.main([str(tmp_path / "x"), "--constellations", "0"])

"""The snapshot writer against snapshot.md: the §14 worked example, core's check, and the §2.3 publish steps."""

from __future__ import annotations

import gzip
import importlib.util
import json
import os
import re
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pytest
from constellation_builder import writer
from constellation_builder.overrides import Named, Override, apply_overrides
from constellation_builder.points import PointTable, build_point_table
from constellation_builder.synthetic import SyntheticExtract
from constellation_builder.writer import FitInfo, Layout, SnapshotWriteError, cleanup, make_version, write_snapshot
from constellation_core import snapshot as s

SPEC = Path(__file__).resolve().parents[2] / "docs" / "specs" / "snapshot.md"
#: The 65-byte JSON inside the spec's captions.json.gz (§14).
SPEC_CAPTIONS = b'["A dog runs along a sandy beach.",null,"A blurred, dark photo."]'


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


class FixedRandom:
    """Always the same 24 bits: the version suffix of a test build."""

    def __init__(self, bits: int) -> None:
        self.bits = bits

    def getrandbits(self, k: int) -> int:
        assert k == 24
        return self.bits


def spec_manifest() -> dict[str, Any]:
    """The manifest JSON block of §14, as written in the spec."""
    text = SPEC.read_text(encoding="utf-8")
    section = text[text.index("### `manifest.json`") :]
    block = re.search(r"```json\n(.*?)\n```", section, re.DOTALL)
    assert block, "no JSON block under §14 manifest.json"
    return json.loads(block.group(1))


def example_layout() -> Layout:
    return Layout(
        umap2=np.array(we.UMAP2, dtype=np.float32),
        umap3=np.array(we.UMAP3, dtype=np.float32),
        constellation=np.array([-1 if c is None else c for c in we.CONSTELLATION_IDS], dtype=np.int64),
        strength=np.array(we.STRENGTH, dtype=np.uint8),
        strength_source="soft",
    )


EXAMPLE_NAMES = {1: Named(we.CONSTELLATION_NAME, "ctfidf", False)}
EXAMPLE_FIT = FitInfo(we.FIT_VERSION, we.FIT_STARS, we.FIT_PLACED)
EXAMPLE_SUFFIX = int(we.VERSION.rsplit("-", 1)[1], 16)


def write_example(data: Path, started_at: datetime = we.BUILT_AT, suffix: int = EXAMPLE_SUFFIX, **kw: Any) -> str:
    extract = we.worked_example()
    args: dict[str, Any] = {
        "table": build_point_table(extract),
        "layout": example_layout(),
        "constellations": EXAMPLE_NAMES,
        "fit": EXAMPLE_FIT,
        "waiting": extract.waiting,
        "builder_version": we.BUILDER,
        "started_at": started_at,
        "rng": FixedRandom(suffix),
    }
    args.update(kw)
    return write_snapshot(data, **args)


def synthetic_layout(e: SyntheticExtract, table: PointTable, source: str = "soft") -> tuple[Layout, dict[int, Named]]:
    """A layout without a fit: each generator cluster is a constellation (ids with gaps), coordinates near a centre."""
    rng = np.random.default_rng(54)
    cluster = e.cluster[table.embedding_rows]
    ids = np.where(cluster >= 0, 3 * cluster.astype(np.int64) + 2, -1)
    centres2 = rng.uniform(-10, 10, (e.clusters + 1, 2))
    centres3 = rng.uniform(-10, 10, (e.clusters + 1, 3))
    umap2 = (centres2[cluster] + rng.normal(0, 0.5, (table.n, 2))).astype(np.float32)
    umap3 = (centres3[cluster] + rng.normal(0, 0.5, (table.n, 3))).astype(np.float32)
    strength = rng.integers(0, 256, table.n).astype(np.uint8)
    if source == "probabilities":
        strength[ids < 0] = 0
    names: dict[int, Named] = {}
    for k, c in enumerate(sorted(set(ids[ids > 0].tolist()))):
        # Every kind of entry: a c-TF-IDF name, an override (muted), and a failed name.
        names[c] = [
            Named(f"theme {c}", "ctfidf", False),
            Named("Override", "override", True),
            Named(None, None, False),
        ][k % 3]
    return Layout(umap2, umap3, ids, strength, source), names  # type: ignore[arg-type]


def write_synthetic(data: Path, e: SyntheticExtract, source: str = "soft", **kw: Any) -> str:
    table = build_point_table(e)
    layout, names = synthetic_layout(e, table, source)
    args: dict[str, Any] = {
        "table": table,
        "layout": layout,
        "constellations": names,
        "fit": FitInfo("20261201T090000Z-0b7e42", table.n, 0),
        "waiting": e.waiting,
        "builder_version": "0.1.0",
        "started_at": datetime(2026, 12, 9, 3, 0, 0, tzinfo=UTC),
        "rng": FixedRandom(0xABCDEF),
    }
    args.update(kw)
    return write_snapshot(data, **args)


def listing(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def old_versions(snapshots: Path, count: int) -> list[str]:
    """``count`` valid version folders, older than every test build, oldest first (same 3 assets as the worked
    example, so a build of the worked example keeps them)."""
    snapshots.mkdir(parents=True, exist_ok=True)
    extract = we.worked_example()
    table = build_point_table(extract)
    layout = example_layout()
    names = [f"2026110{d}T000000Z-00000{d}" for d in range(1, count + 1)]
    for d, v in enumerate(names, 1):
        folder = snapshots / v
        folder.mkdir()
        built_at = f"2026-11-0{d}T00:00:00Z"
        files = writer.snapshot_files(
            table, layout, EXAMPLE_NAMES, EXAMPLE_FIT, extract.waiting, we.BUILDER, v, built_at
        )
        for name, data in files.items():
            (folder / name).write_bytes(data)
    return names


def point_current(snapshots: Path, version: str) -> None:
    link = snapshots / "current"
    if link.is_symlink():
        link.unlink()
    link.symlink_to(version)


# ---------------------------------------------------------------------------------------------------------------------
# The worked example of §14 and core's check
# ---------------------------------------------------------------------------------------------------------------------


def test_worked_example_matches_the_spec(tmp_path: Path) -> None:
    version = write_example(tmp_path)
    assert version == we.VERSION
    folder = tmp_path / "snapshots" / version
    assert listing(folder) == sorted([*s.FILE_NAMES, s.MANIFEST])

    written = json.loads((folder / s.MANIFEST).read_text(encoding="utf-8"))
    spec = spec_manifest()
    # The captions' gzip bytes depend on the zlib build (§14 allows it): its entry must describe the file as written,
    # and the JSON inside must be the spec's. Everything else, every other hash included, equals the spec.
    captions = (folder / "captions.json.gz").read_bytes()
    assert gzip.decompress(captions) == SPEC_CAPTIONS
    assert written["files"]["captions.json.gz"] == {"bytes": len(captions), "sha256": s.sha256_hex(captions)}
    written["files"]["captions.json.gz"] = spec["files"]["captions.json.gz"]
    assert written == spec

    for name in s.FILE_NAMES:
        if name != "captions.json.gz":
            assert s.sha256_hex((folder / name).read_bytes()) == spec["files"][name]["sha256"], name
    s.check_snapshot(folder)


def test_synthetic_snapshot_passes_the_check(tmp_path: Path, extract_2000: SyntheticExtract) -> None:
    version = write_synthetic(tmp_path, extract_2000)
    folder = tmp_path / "snapshots" / version
    manifest = s.check_snapshot(folder)

    table = build_point_table(extract_2000)
    assert manifest["counts"] == {"points": table.n, "waiting": extract_2000.waiting, "folded": table.folded.shape[0]}
    constellations = manifest["dictionaries"]["constellations"]
    assert [int(c["key"][2:]) for c in constellations] == sorted(3 * k + 2 for k in range(extract_2000.clusters))
    assert {(c["nameSource"], c["muted"]) for c in constellations} == {
        ("ctfidf", False),
        ("override", True),
        (None, False),
    }
    assert sum(c["size"] for c in constellations) == int((extract_2000.cluster[table.embedding_rows] >= 0).sum())
    captions = s.read_captions((folder / "captions.json.gz").read_bytes(), table.n)
    assert captions == table.captions


def test_probabilities_snapshot_passes_the_check(tmp_path: Path, extract_small: SyntheticExtract) -> None:
    version = write_synthetic(tmp_path, extract_small, "probabilities")
    assert s.check_snapshot(tmp_path / "snapshots" / version)["strength"] == {"source": "probabilities"}


def test_empty_constellations_are_left_out(tmp_path: Path) -> None:
    # Constellation 7 has a name but no points left: no entry, and point 2 is in constellation 9 at index 1.
    layout = example_layout()
    layout.constellation = np.array([1, 1, 9])
    names = {**EXAMPLE_NAMES, 7: Named("gone", "ctfidf", False), 9: Named(None, None, False)}
    version = write_example(tmp_path, layout=layout, constellations=names)
    manifest = s.check_snapshot(tmp_path / "snapshots" / version)
    assert [c["key"] for c in manifest["dictionaries"]["constellations"]] == ["k:1", "k:9"]
    assert manifest["dictionaries"]["constellations"][1]["centroid3"] == [-4.0, 3.0, -1.0]


def test_takes_the_names_of_apply_overrides(tmp_path: Path) -> None:
    # The real output, not a stand-in: an override that renames and hides, and a constellation with no name.
    layout = example_layout()
    layout.constellation = np.array([1, 1, 4])
    names = apply_overrides({1: "Beach", 4: None}, {1: Override(name="Shore", hide=True)})
    version = write_example(tmp_path, layout=layout, constellations=names)
    entries = s.check_snapshot(tmp_path / "snapshots" / version)["dictionaries"]["constellations"]
    assert [(e["key"], e["name"], e["nameSource"], e["muted"]) for e in entries] == [
        ("k:1", "Shore", "override", True),
        ("k:4", None, None, False),
    ]


# ---------------------------------------------------------------------------------------------------------------------
# Failed builds never move `current`
# ---------------------------------------------------------------------------------------------------------------------


def _corrupt_points(folder: Path) -> None:
    data = bytearray((folder / "points.bin").read_bytes())
    data[0] ^= 0xFF
    (folder / "points.bin").write_bytes(bytes(data))


def _corrupt_manifest_version(folder: Path) -> None:
    m = json.loads((folder / s.MANIFEST).read_text(encoding="utf-8"))
    m["version"] = "20261208T141500Z-000000"
    (folder / s.MANIFEST).write_text(json.dumps(m), encoding="utf-8")


@pytest.mark.parametrize(("corrupt", "rule"), [(_corrupt_points, 5), (_corrupt_manifest_version, 2)])
def test_a_broken_build_leaves_nothing_and_keeps_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corrupt: Any, rule: int
) -> None:
    first = write_example(tmp_path, started_at=we.BUILT_AT - timedelta(days=1))
    snapshots = tmp_path / "snapshots"
    before = listing(snapshots)

    # The test hook: corrupt one file of the .tmp folder right before core's check reads it.
    real_load = writer.load_manifest

    def corrupt_then_load(folder: Path) -> Any:
        assert folder.name.endswith(".tmp")
        corrupt(folder)
        return real_load(folder)

    monkeypatch.setattr(writer, "load_manifest", corrupt_then_load)
    with pytest.raises(SnapshotWriteError) as failed:
        write_example(tmp_path)
    assert failed.value.rule == rule
    assert f"snapshot rule {rule}:" in str(failed.value)
    assert listing(snapshots) == before  # no version folder, no .tmp, no current.new
    assert str((snapshots / "current").readlink()) == first


def test_a_build_that_breaks_a_data_rule_is_not_published(tmp_path: Path, extract_small: SyntheticExtract) -> None:
    # Rule 10: noise with a strength under "probabilities". The writer passes the data on; core's check stops it.
    table = build_point_table(extract_small)
    layout, names = synthetic_layout(extract_small, table, "soft")
    layout.strength_source = "probabilities"
    assert (layout.strength[layout.constellation < 0] > 0).any()
    with pytest.raises(SnapshotWriteError) as failed:
        write_synthetic(tmp_path, extract_small, layout=layout, constellations=names)
    assert failed.value.rule == 10
    assert listing(tmp_path / "snapshots") == []


def test_bad_input_fails_before_writing(tmp_path: Path) -> None:
    layout = example_layout()
    with pytest.raises(SnapshotWriteError, match="no name entry"):
        write_example(tmp_path, constellations={})
    layout.constellation = np.array([1, 0, -1])
    with pytest.raises(SnapshotWriteError, match="0 is neither"):
        write_example(tmp_path, layout=layout)
    with pytest.raises(SnapshotWriteError, match="shape"):
        write_example(
            tmp_path, layout=Layout(layout.umap2[:2], layout.umap3, layout.constellation, layout.strength, "soft")
        )
    with pytest.raises(SnapshotWriteError, match="time zone"):
        write_example(tmp_path, started_at=datetime(2026, 12, 8, 14, 15))
    assert not (tmp_path / "snapshots").exists()


def test_never_repoints_current_to_an_older_version(tmp_path: Path) -> None:
    newer = write_example(tmp_path, started_at=we.BUILT_AT + timedelta(hours=1))
    snapshots = tmp_path / "snapshots"
    before = listing(snapshots)
    with pytest.raises(SnapshotWriteError, match="not older"):
        write_example(tmp_path)  # a clock that stepped back
    assert listing(snapshots) == before
    assert str((snapshots / "current").readlink()) == newer


# ---------------------------------------------------------------------------------------------------------------------
# Leftovers, cleanup, symlink and modes
# ---------------------------------------------------------------------------------------------------------------------


def test_leftovers_of_a_crashed_run_are_removed(tmp_path: Path) -> None:
    snapshots = tmp_path / "snapshots"
    (kept,) = old_versions(snapshots, 1)
    point_current(snapshots, kept)
    (snapshots / "20261207T000000Z-aaaaaa.tmp").mkdir()
    (snapshots / "20261207T000000Z-aaaaaa.tmp" / "points.bin").write_bytes(b"half")
    (snapshots / "20261101T000000Z-bbbbbb.del").mkdir()
    (snapshots / "20261101T000000Z-bbbbbb.del" / "ids.bin").write_bytes(b"half")
    (snapshots / "current.new").symlink_to("20261207T000000Z-aaaaaa")

    version = write_example(tmp_path)
    assert listing(snapshots) == sorted([kept, version, "current"])


def test_cleanup_keeps_the_three_newest_and_currents_target(tmp_path: Path) -> None:
    snapshots = tmp_path / "snapshots"
    versions = old_versions(snapshots, 5)
    point_current(snapshots, versions[1])  # the second oldest
    (snapshots / "unrelated.txt").write_text("not a version")

    assert cleanup(snapshots) == [versions[0]]
    assert listing(snapshots) == sorted([*versions[1:], "current", "unrelated.txt"])
    assert str((snapshots / "current").readlink()) == versions[1]


def test_a_build_keeps_three_versions(tmp_path: Path) -> None:
    snapshots = tmp_path / "snapshots"
    versions = old_versions(snapshots, 5)
    point_current(snapshots, versions[1])
    version = write_example(tmp_path)
    # current moved to the new build, so the second oldest is no longer kept for it.
    assert listing(snapshots) == sorted([versions[3], versions[4], version, "current"])


def _subset_extract(keep_rows: list[int]) -> Any:
    """A slice of the worked example, with its layout matching the remaining points."""
    e = we.worked_example().take(np.array(keep_rows, dtype=np.int64))
    table = build_point_table(e)
    n = table.n
    layout = Layout(
        umap2=np.array(we.UMAP2[:n], dtype=np.float32),
        umap3=np.array(we.UMAP3[:n], dtype=np.float32),
        constellation=np.array([1] * n, dtype=np.int64),
        strength=np.array([255] * n, dtype=np.uint8),
        strength_source="soft",
    )
    return table, layout, e.waiting


def test_cleanup_deletes_older_versions_that_have_removed_assets(tmp_path: Path) -> None:
    # Map 1 has all 4 assets (3 points + 1 folded copy). Map 2 drops one point (row 0): map 1 must go from disk.
    v1 = write_example(tmp_path, started_at=we.BUILT_AT - timedelta(hours=2), suffix=0x000001)
    table2, layout2, waiting2 = _subset_extract([1, 2, 3])
    v2 = write_example(
        tmp_path,
        started_at=we.BUILT_AT - timedelta(hours=1),
        suffix=0x000002,
        table=table2,
        layout=layout2,
        waiting=waiting2,
    )
    assert listing(tmp_path / "snapshots") == sorted([v2, "current"])
    assert not (tmp_path / "snapshots" / v1).exists()

    # Map 3 drops the folded copy (row 3) while keeping the remaining points: map 2 must go from disk too.
    table3, layout3, waiting3 = _subset_extract([1, 2])
    v3 = write_example(
        tmp_path,
        started_at=we.BUILT_AT,
        suffix=0x000003,
        table=table3,
        layout=layout3,
        waiting=waiting3,
    )
    assert listing(tmp_path / "snapshots") == sorted([v3, "current"])
    assert not (tmp_path / "snapshots" / v2).exists()


def test_cleanup_keeps_older_versions_when_library_only_grew(tmp_path: Path) -> None:
    # Map 1 has 2 points; map 2 has all 3 points (plus folded copy): map 1 shows nothing map 2 misses, so it stays.
    table1, layout1, waiting1 = _subset_extract([0, 2])
    v1 = write_example(
        tmp_path,
        started_at=we.BUILT_AT - timedelta(hours=1),
        suffix=0x000001,
        table=table1,
        layout=layout1,
        waiting=waiting1,
    )
    v2 = write_example(tmp_path, started_at=we.BUILT_AT, suffix=0x000002)
    assert listing(tmp_path / "snapshots") == sorted([v1, v2, "current"])


def test_current_is_relative_and_modes_are_fixed(tmp_path: Path) -> None:
    old = os.umask(0o077)  # a strict umask must not change the modes the spec fixes
    try:
        version = write_example(tmp_path)
    finally:
        os.umask(old)
    snapshots = tmp_path / "snapshots"
    current = snapshots / "current"
    assert current.is_symlink() and str(current.readlink()) == version  # the bare name: relative
    assert current.resolve() == (snapshots / version).resolve()
    folder = snapshots / version
    assert stat.S_IMODE(folder.stat().st_mode) == 0o755
    for f in folder.iterdir():
        assert stat.S_IMODE(f.stat().st_mode) == 0o644, f.name


def test_version_string() -> None:
    v = make_version(datetime(2026, 12, 8, 15, 15, 0, tzinfo=UTC).astimezone(), FixedRandom(0x3F9A1C))
    assert v == "20261208T151500Z-3f9a1c"
    assert s.VERSION_PATTERN.fullmatch(make_version(datetime.now(UTC)))
    assert make_version(datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC), FixedRandom(0xA)) == "20260102T030405Z-00000a"


def test_cleanup_needs_a_readable_current(tmp_path: Path) -> None:
    versions = old_versions(tmp_path, 5)
    assert cleanup(tmp_path) == []
    point_current(tmp_path, versions[0])
    (tmp_path / versions[0] / "manifest.json").write_text("null")
    assert cleanup(tmp_path) == []
    assert listing(tmp_path) == sorted([*versions, "current"])

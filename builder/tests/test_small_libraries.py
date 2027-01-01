"""Whole builds of libraries that are small, or whose model in Immich changes: pipeline, store and snapshot.

The parameters and the decisions have their own tests in test_fit and test_incremental. These two chains check that the
pieces hold together: what is published, what is not, and which ids survive. Seeded, so single-threaded.
"""

from __future__ import annotations

import dataclasses
import logging
from pathlib import Path

import numpy as np
import pytest
from constellation_builder import pipeline, writer
from constellation_builder.cli import Config
from constellation_builder.extract import Extract
from constellation_builder.incremental import StillComputing
from constellation_builder.pipeline import BuildResult
from constellation_builder.synthetic import SyntheticExtract, grow, synthetic_extract
from constellation_core.snapshot import NONE, check_snapshot, read_file, read_sections


@dataclasses.dataclass
class OneExtract:
    """A :class:`pipeline.Source` that always gives the same extract."""

    data: Extract

    def signature(self) -> str:
        return self.data.signature

    def extract(self) -> Extract:
        return self.data


@pytest.fixture(autouse=True)
def _same_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline.os, "nice", lambda inc: 0)


def build(data: Path, e: Extract) -> BuildResult:
    config = Config(data=data, overrides=data / "none.toml", sources=data / "none.json", threads=4, cells=False)
    return pipeline.build(config, OneExtract(e), seed=1, lock_state=lambda: "free", mem_available=lambda: 64 << 30)


def snapshot(data: Path) -> tuple[dict, dict]:
    """The current snapshot, checked against every rule of its format: the manifest and the sections of points.bin."""
    folder = data / writer.SNAPSHOTS / str(writer.current_version(data / writer.SNAPSHOTS))
    manifest = check_snapshot(folder)
    points = read_sections(read_file(folder, manifest, "points.bin"), manifest["files"]["points.bin"])
    return manifest, points


def keys(manifest: dict) -> list[str]:
    return [c["key"] for c in manifest["dictionaries"]["constellations"]]


def test_a_library_that_grows_past_the_minimum(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="constellation_builder")
    # 30 photos: a snapshot with dates and places, and no constellations. The log says why.
    e30 = synthetic_extract(9, n=30, clusters=4, width=768, planted=False)
    assert build(tmp_path, e30).outcome == "built"
    m, points = snapshot(tmp_path)
    assert m["counts"]["points"] == 30 and keys(m) == []
    assert set(points["constellation"]) == {NONE}
    assert len(set(points["date"])) > 1 and np.isfinite(np.asarray(points["lat"])).any()
    assert any("30 stars are too few for constellations (200 needed)" in r.getMessage() for r in caplog.records)

    # One photo more is again a whole map: nothing is placed into the first one.
    e31 = grow(e30, added=1, removed=0, seed=1)
    second = build(tmp_path, e31)
    assert second.placement is not None and second.placement.mode.kind == "refit"
    assert snapshot(tmp_path)[0]["fit"] == {"version": second.placement.fit.version, "stars": 31, "placed": 0}

    # Enough photos: constellations appear, with the first ids.
    e240 = grow(e31, added=210, removed=0, seed=2)
    third = build(tmp_path, e240)
    assert third.placement is not None and third.placement.mode.reason.endswith("enough for constellations now")
    m, _ = snapshot(tmp_path)
    found = keys(m)
    assert 4 <= len(found) <= 6 and found == [f"k:{i}" for i in range(1, len(found) + 1)]

    # Most photos gone again: the constellations stay, although a new fit would have none.
    fourth = build(tmp_path, e240.take(np.arange(120)))
    assert fourth.placement is not None and fourth.placement.mode.kind == "incremental"
    m, _ = snapshot(tmp_path)
    assert keys(m) and set(keys(m)) <= set(found)
    assert m["fit"]["version"] == third.placement.fit.version


def other_model(e: SyntheticExtract, width: int, seed: int = 0) -> SyntheticExtract:
    """The same photos after another model: every embedding through one random projection to ``width`` numbers."""
    m = np.random.default_rng(seed).standard_normal((e.embedding_width, width)).astype(np.float32)

    def project(x: np.ndarray) -> np.ndarray:
        y = x @ m
        return (y / np.linalg.norm(y, axis=1, keepdims=True)).astype(np.float32)

    return dataclasses.replace(e, embedding=project(e.embedding), centres=project(e.centres))


def test_another_model_in_immich(tmp_path: Path) -> None:
    before = synthetic_extract(9, n=600, clusters=6, width=1024, planted=False)
    first = build(tmp_path, before)
    assert first.placement is not None
    old, _ = snapshot(tmp_path)
    assert 6 <= len(keys(old)) <= 8

    # Immich has computed two thirds: no map of those, the old one stays, and the message is one the log may show.
    after = other_model(grow(before, added=12, removed=0, seed=2), 768)
    with pytest.raises(StillComputing) as info:
        build(tmp_path, dataclasses.replace(after.take(np.arange(400)), waiting=212))
    assert "212 of 612 photos are without an embedding" in pipeline.describe(info.value)
    assert snapshot(tmp_path)[0]["version"] == old["version"]

    # Done, and a few photos were added meanwhile: a new fit on the new embeddings only, with the constellations people
    # know. The old models cannot take a new photo's 768 numbers, so it starts at its nearest star.
    done = build(tmp_path, after)
    assert done.placement is not None
    p = done.placement
    assert (p.mode.kind, p.mode.start, p.placed) == ("refit", "nearest", 0)
    assert p.mode.placed >= 10
    assert p.fit.params["width"] == p.fit.pca.n_features_in_ == 768
    assert p.report is not None and p.report.retention == 1.0
    new, _ = snapshot(tmp_path)
    assert new["fit"]["version"] != old["fit"]["version"]
    names = {c["key"]: c["name"] for c in old["dictionaries"]["constellations"]}
    assert {c["key"]: c["name"] for c in new["dictionaries"]["constellations"] if c["key"] in names} == names

    # And the next build is an ordinary one: a new photo is placed into the new fit.
    later = build(tmp_path, grow(after, added=1, removed=0, seed=1))
    assert later.placement is not None
    assert (later.placement.mode.kind, later.placement.placed) == ("incremental", 1)

    # A third model, as wide as the second. Half done: wait. Done: a new fit again, not new photos at random places.
    third = other_model(after, 768, seed=1)
    with pytest.raises(StillComputing):
        build(tmp_path, dataclasses.replace(third.take(np.arange(300)), waiting=312))
    last = build(tmp_path, third)
    assert last.placement is not None and last.placement.report is not None
    assert (last.placement.mode.kind, last.placement.mode.start) == ("refit", "nearest")
    assert "do not resemble" in last.placement.mode.reason and last.placement.report.retention == 1.0

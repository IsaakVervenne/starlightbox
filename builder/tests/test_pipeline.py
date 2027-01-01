"""The whole build end to end on the synthetic extract: never Immich, never the network.

One test runs the chain of the acceptance criteria through ``cli.main``, so the production fit is paid twice (the
first build and the refit) and not once per check: pytest-xdist spreads tests over processes, so a cached fit would
not be shared. The fit is seeded (single-threaded), as in test_incremental. The log test reads everything that chain
wrote, to the log and to stdout and stderr.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from pathlib import Path

import numpy as np
import pytest
from constellation_builder import cli, pipeline, state, words, writer
from constellation_builder.cli import THREAD_VARIABLES
from constellation_builder.extract import Extract
from constellation_builder.synthetic import SyntheticExtract, grow, synthetic_extract
from constellation_core.immich import SchemaError
from constellation_core.snapshot import NONE, check_snapshot, read_file, read_sections
from PIL import Image

SEED = 45  # conftest.SEED_2000
FIT_SEED = 1
#: Thumbnails made for this many rows; the other rows' thumbnails are missing (counted as read errors).
THUMBS = 40
OVERRIDE_NAME = "Quiet Harbour Override"
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
HEX32_RE = re.compile(r"[0-9a-f]{32}", re.IGNORECASE)


class SyntheticSource:
    """A :class:`pipeline.Source` over one synthetic extract; counts its calls."""

    def __init__(self, extract: Extract, fail: Exception | None = None) -> None:
        self.data = extract
        self.fail = fail
        self.signatures = 0
        self.extracts = 0

    def signature(self) -> str:
        self.signatures += 1
        if self.fail is not None:
            raise self.fail
        return self.data.signature

    def extract(self) -> Extract:
        self.extracts += 1
        return self.data.take(np.arange(self.data.n))


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    data, thumbs = tmp_path / "data", tmp_path / "thumbs"
    data.mkdir()
    thumbs.mkdir()
    overrides = tmp_path / "overrides.toml"
    overrides.write_text(f'["k:1"]\nname = "{OVERRIDE_NAME}"\nhide = true\n')
    monkeypatch.setenv("STARLIGHTBOX_DATA", str(data))
    monkeypatch.setenv("STARLIGHTBOX_THUMBS", str(thumbs))
    monkeypatch.setenv("STARLIGHTBOX_OVERRIDES", str(overrides))
    monkeypatch.setenv("STARLIGHTBOX_LOCK_STATE", str(tmp_path / "lock-state"))
    monkeypatch.setenv("STARLIGHTBOX_THREADS", "4")
    for name in (*THREAD_VARIABLES, "NUMBA_NUM_THREADS"):
        monkeypatch.setenv(name, "4")
    monkeypatch.setattr(pipeline.os, "nice", lambda inc: 0)
    return {"data": data, "thumbs": thumbs}


def make_thumbs(e: Extract, thumbs: Path, rows: range) -> int:
    """Small real WebP thumbnails at the mounted place of the given rows' Immich paths."""
    made = 0
    for r in rows:
        path = e.thumb_path[r]
        if path is None:
            continue
        target = thumbs / path.removeprefix("/data/thumbs/")
        target.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (24, 16), (r % 256, 80, 160)).save(target, "WEBP")
        made += 1
    return made


def current(data: Path) -> str | None:
    return writer.current_version(data / writer.SNAPSHOTS)


def view(data: Path) -> tuple[dict, dict[bytes, str | None]]:
    """The current snapshot, checked: its manifest and each point's constellation key (None for noise)."""
    folder = data / writer.SNAPSHOTS / str(current(data))
    manifest = check_snapshot(folder)
    files = manifest["files"]
    ids = read_sections(read_file(folder, manifest, "ids.bin"), files["ids.bin"])["ids"]
    column = read_sections(read_file(folder, manifest, "points.bin"), files["points.bin"])["constellation"]
    keys = [c["key"] for c in manifest["dictionaries"]["constellations"]]
    by_id = {bytes(ids[i * 16 : i * 16 + 16]): (None if c == NONE else keys[c]) for i, c in enumerate(column)}
    return manifest, by_id


def run(src: SyntheticSource, *flags: str, lock=lambda: "free") -> int:
    return cli.main(["build", *flags], source=src, seed=FIT_SEED, lock_state=lock, mem_available=lambda: 64 << 30)


def test_end_to_end(
    setup: dict[str, Path], caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    # Every builder line, debug included; other libraries from INFO up (numba's DEBUG output is huge and slow).
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="constellation_builder")
    data, thumbs = setup["data"], setup["thumbs"]
    t_start = time.perf_counter()
    e0 = synthetic_extract(SEED)
    made = make_thumbs(e0, thumbs, range(THUMBS))
    extracts: list[SyntheticExtract] = [e0]

    # Run 1, the first build: a checked snapshot, `current` set, cells made, the override applied.
    src = SyntheticSource(e0)
    assert run(src, "--if-changed") == 0
    v1 = current(data)
    assert v1 is not None
    m1, ids1 = view(data)
    assert m1["fit"]["placed"] == 0 and m1["fit"]["stars"] == m1["counts"]["points"]
    k1 = next(c for c in m1["dictionaries"]["constellations"] if c["key"] == "k:1")
    assert (k1["name"], k1["nameSource"], k1["muted"]) == (OVERRIDE_NAME, "override", True)
    assert all(c["nameSource"] in ("ctfidf", None) for c in m1["dictionaries"]["constellations"] if c["key"] != "k:1")
    cells_made = sorted((data / "cells").glob("*.webp"))
    assert 0 < len(cells_made) <= made
    s1 = state.load_state(data)
    assert s1 is not None and (s1.snapshot, s1.fit, s1.cells_pending) == (v1, m1["fit"]["version"], False)
    assert s1.signature == e0.signature
    assert (data / "models" / m1["fit"]["version"] / "assignment.npz").is_file()
    how = words.Methods.load(data)
    assert set(how.methods.values()) == {"captions"} and how.unasked == set()

    # Run 2, unchanged, --if-changed: no new version and no extract.
    assert run(src, "--if-changed") == 0
    assert (src.signatures, src.extracts) == (2, 1)
    assert current(data) == v1
    assert sorted(p.name for p in (data / writer.SNAPSHOTS).iterdir()) == [v1, "current", "status.json"]
    status = state.load_status(data)
    assert (status.result, status.failures, status.running, dict(status.off)) == ("unchanged", 0, None, {})

    # A failed check: exit 1, `current` unchanged, state and assignment not saved. First the schema check, then the
    # snapshot's own check (§13.2) on a grown library.
    state_bytes = state.state_path(data).read_bytes()
    assignment = data / "models" / m1["fit"]["version"] / "assignment.npz"
    assignment_bytes = assignment.read_bytes()
    assert run(SyntheticSource(e0, fail=SchemaError(["asset.updateId: missing"]))) == 1
    e1 = grow(e0, added=40, removed=10, seed=1)  # 2 %
    extracts.append(e1)

    def refuse(folder: Path, version: str) -> None:
        raise writer.SnapshotWriteError("the new snapshot fails its check, current unchanged: rule 9", rule=9)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(writer, "_check", refuse)
        assert run(SyntheticSource(e1)) == 1
    status = state.load_status(data)
    assert (status.result, status.why, status.failures, status.running) == ("failed", "failed", 2, None)
    assert current(data) == v1
    assert state.state_path(data).read_bytes() == state_bytes
    assert assignment.read_bytes() == assignment_bytes
    assert not [p for p in (data / writer.SNAPSHOTS).iterdir() if p.name.endswith(".tmp")]

    # Run 3 after grow() by 2 %: incremental, fit.placed > 0, ids unchanged. a pause begins during the cell fill:
    # the fill stops and the snapshot stays published.
    lock_calls = 0

    def lock_taken_after_the_start() -> str:
        nonlocal lock_calls
        lock_calls += 1
        return "free" if lock_calls == 1 else "held"

    src1 = SyntheticSource(e1)
    assert run(src1, "--if-changed", lock=lock_taken_after_the_start) == 0
    v3 = current(data)
    assert v3 is not None and v3 > v1
    m3, ids3 = view(data)
    assert m3["fit"]["version"] == m1["fit"]["version"] and m3["fit"]["placed"] > 0
    shared = ids1.keys() & ids3.keys()
    assert len(shared) > 0.9 * len(ids1)
    assert all(ids3[i] == ids1[i] for i in shared)
    # The map is there, so the status is good while the cells are still to come.
    assert (state.load_status(data).result, state.load_status(data).failures) == ("built", 0)
    s3 = state.load_state(data)
    assert s3 is not None and s3.snapshot == v3 and s3.cells_pending
    assert any("cells: fill stopped (paused by the pause file)" in r.getMessage() for r in caplog.records)

    # The next run finds no change but pending cells: it fills them, and publishes nothing.
    assert run(src1, "--if-changed") == 0
    assert current(data) == v3 and src1.extracts == 2
    s3b = state.load_state(data)
    assert s3b is not None and not s3b.cells_pending

    # Run 4 after grow() past 5 %: a refit, the matching report in the log, placed 0 again.
    e2 = grow(e1, added=150, removed=20, seed=3)
    extracts.append(e2)
    mark = len(caplog.records)
    assert run(SyntheticSource(e2), "--if-changed") == 0
    m4, _ = view(data)
    assert m4["fit"]["version"] != m1["fit"]["version"] and m4["fit"]["placed"] == 0
    report = [r.getMessage() for r in caplog.records[mark:] if "constellation ids:" in r.getMessage()]
    assert report and "kept" in report[0]
    k1 = next(c for c in m4["dictionaries"]["constellations"] if c["key"] == "k:1")
    assert k1["name"] == OVERRIDE_NAME  # the id survived the refit, so its override still applies
    seconds = time.perf_counter() - t_start

    # Everything the chain wrote: no UUID, caption, person or place name, thumbs path, override name or signature.
    out, err = capfd.readouterr()
    text = "\n".join([caplog.text, out, err, *(r.getMessage() for r in caplog.records)])
    _no_private_data(text, extracts, thumbs)
    with capfd.disabled():
        print(f"\nrefit: {report[0]}")
        print(f"end to end: {seconds:.1f} s for 4 builds, a no-change run, a cells-only run and 2 failed runs")


def _no_private_data(text: str, extracts: list[SyntheticExtract], thumbs: Path) -> None:
    assert not UUID_RE.search(text), "a UUID in the output"
    assert not HEX32_RE.search(text), "an undashed UUID or a signature digest in the output"
    assert OVERRIDE_NAME not in text
    assert "/data/thumbs" not in text and str(thumbs) not in text
    for e in extracts:
        assert e.signature not in text
        for value in {*e.caption, *e.city, *e.state, *e.country, *e.person_names}:
            if value is not None and value.strip():
                assert value.strip() not in text, "a caption, place or person name in the output"


def test_log_check_finds_a_leaked_id(tmp_path: Path) -> None:
    """The private-data check itself goes red on each kind of leak (so a green end-to-end run means something)."""
    e = synthetic_extract(7, n=500, clusters=4)
    one = str(uuid.UUID(bytes=e.ids[0].tobytes()))
    _no_private_data("build: built in 1.0 s; version 20261218T120000Z-abcdef", [e], tmp_path)
    caption = next(c for c in e.caption if c and c.strip())
    person = next(p for p in e.person_names if p and p.strip())
    for leak in (one, one.replace("-", ""), caption, person, OVERRIDE_NAME, "/data/thumbs/x", e.signature):
        with pytest.raises(AssertionError):
            _no_private_data(f"debug: {leak}", [e], tmp_path)


def test_cell_sources_take_the_winner_and_skip_missing_thumbnails(extract_small: SyntheticExtract) -> None:
    from constellation_builder.points import build_point_table

    table = build_point_table(extract_small)
    sources = pipeline.cell_sources(extract_small, table)
    assert len(sources) == int((table.thumb_version != 0).sum())
    assert len({s.uuid for s in sources}) == len(sources)
    point = {str(uuid.UUID(bytes=table.ids[i].tobytes())): i for i in range(table.n)}
    for s in sources:
        i = point[s.uuid]
        assert s.thumb_path == extract_small.thumb_path[int(table.embedding_rows[i])]
        assert s.thumb_version == int(table.thumb_version[i])


def test_kept_snapshots_are_version_folders_only(tmp_path: Path) -> None:
    """No ``current``, no ``.tmp`` or ``.del`` folder, no other file: what the cell cleanup reads."""
    snaps = tmp_path / "snapshots"
    snaps.mkdir()
    for name in ("20261218T120000Z-abcdef", "20261218T130000Z-012345.tmp", "20261218T110000Z-999999.del"):
        (snaps / name).mkdir()
    (snaps / "current").symlink_to("20261218T120000Z-abcdef")
    (snaps / "notes.txt").write_text(json.dumps({}))
    assert [p.name for p in pipeline.kept_snapshots(snaps)] == ["20261218T120000Z-abcdef"]


def test_a_cell_fill_error_never_fails_the_published_build(
    tmp_path: Path, extract_small: SyntheticExtract, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Any error in the fill or the cleanup is logged by type and swallowed: the snapshot is already published."""
    from constellation_builder import cells
    from constellation_builder.points import build_point_table

    def broken(*args, **kwargs):
        raise RuntimeError("not an OSError or a ValueError")

    monkeypatch.setattr(cells, "fill_cells", broken)
    monkeypatch.setattr(cells, "cleanup_cells", broken)
    (tmp_path / writer.SNAPSHOTS).mkdir()
    table = build_point_table(extract_small)
    config = cli.Config(data=tmp_path)
    assert pipeline._fill_and_clean(config, extract_small, table, lambda: "free", lambda: 64 << 30) is None
    assert "cells: fill failed (RuntimeError)" in caplog.text
    assert "cells: cleanup failed (RuntimeError)" in caplog.text

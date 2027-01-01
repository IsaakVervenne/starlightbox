"""The committed fixture snapshot: it passes the check, matches the schema, covers every case of the spec,
and equals a fresh generation. Plus the check's refusals on broken copies of it."""

from __future__ import annotations

import copy
import gzip
import json
import math
import shutil
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from constellation_core import fixture
from constellation_core import snapshot as s

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = ROOT / "fixtures" / "snapshot-2000"
SCHEMA = json.loads((ROOT / "docs" / "specs" / "manifest.schema.json").read_text(encoding="utf-8"))
NONE = s.NONE


def committed_folder() -> Path:
    current = FIXTURE_ROOT / "current"
    assert current.is_symlink(), "fixtures/snapshot-2000/current is not a symlink"
    return FIXTURE_ROOT / current.readlink()


def committed_manifest() -> dict[str, Any]:
    return json.loads((committed_folder() / "manifest.json").read_text(encoding="utf-8"))


def schema_errors(manifest: Any) -> list[str]:
    return [e.message for e in jsonschema.Draft202012Validator(SCHEMA).iter_errors(manifest)]


# --- the committed fixture -------------------------------------------------------------------------------------------


def test_the_committed_fixture_passes_the_full_check() -> None:
    manifest = s.check_snapshot(committed_folder())
    assert manifest["counts"]["points"] == fixture.POINTS


def test_the_committed_manifest_matches_the_json_schema() -> None:
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    assert schema_errors(committed_manifest()) == []


def test_the_committed_fixture_equals_a_fresh_generation(tmp_path: Path) -> None:
    folder = fixture.write(tmp_path)
    committed = committed_folder()
    assert folder.name == committed.name
    assert (tmp_path / "current").readlink() == (FIXTURE_ROOT / "current").readlink()
    assert sorted(p.name for p in committed.iterdir()) == sorted([*s.FILE_NAMES, s.MANIFEST])
    for name in s.FILE_NAMES:
        if name == "captions.json.gz":
            continue
        assert (folder / name).read_bytes() == (committed / name).read_bytes(), f"{name} drifted: regenerate it"
    # Another zlib build may compress the same JSON to other bytes (snapshot.md §14 allows it), so the captions are
    # compared decompressed and the manifest without their size and hash. check_snapshot covers the committed pair.
    new_captions = gzip.decompress((folder / "captions.json.gz").read_bytes())
    assert new_captions == gzip.decompress((committed / "captions.json.gz").read_bytes()), "captions drifted"
    fresh, old = (json.loads((f / s.MANIFEST).read_text(encoding="utf-8")) for f in (folder, committed))
    for m in (fresh, old):
        del m["files"]["captions.json.gz"]
    assert fresh == old, "manifest.json drifted: regenerate the fixture"


def test_the_generator_is_deterministic(tmp_path: Path) -> None:
    a, b = fixture.write(tmp_path / "a"), fixture.write(tmp_path / "b")
    for name in [*s.FILE_NAMES, s.MANIFEST]:
        assert (a / name).read_bytes() == (b / name).read_bytes(), name


def test_another_seed_gives_another_snapshot() -> None:
    assert fixture.build(seed=1).files["ids.bin"] != fixture.build(seed=2).files["ids.bin"]


@pytest.mark.parametrize("n", [1, 3, 101])
def test_small_generated_snapshots_pass_the_check(tmp_path: Path, n: int) -> None:
    # n = 2,000 aligns every section by chance; odd sizes exercise the padding.
    s.check_snapshot(fixture.write(tmp_path, seed=5, n=n))


def test_a_probabilities_snapshot_passes_the_check(tmp_path: Path) -> None:
    folder = fixture.write(tmp_path, n=300, strength_source="probabilities")
    assert s.check_snapshot(folder)["strength"]["source"] == "probabilities"


def _read_all(folder: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[str | None]]:
    manifest = s.load_manifest(folder)
    secs = {
        name: s.read_sections((folder / name).read_bytes(), manifest["files"][name])
        for name in s.FILE_NAMES
        if name != "captions.json.gz"
    }
    captions = s.read_captions((folder / "captions.json.gz").read_bytes(), manifest["counts"]["points"])
    return manifest, secs, captions


def test_the_fixture_covers_every_case_of_the_spec() -> None:
    manifest, secs, captions = _read_all(committed_folder())
    n = manifest["counts"]["points"]
    pts, ppl, th = secs["points.bin"], secs["people.bin"], secs["thumbhash.bin"]
    d = manifest["dictionaries"]
    flags = pts["flags"]
    people_of = [ppl["indices"][ppl["offsets"][i] : ppl["offsets"][i + 1]].tolist() for i in range(n)]
    named = [e["name"] is not None for e in d["people"]]
    found = {
        "no GPS": any(math.isnan(x) for x in pts["lat"]),
        "GPS": any(math.isfinite(x) for x in pts["lat"]),
        "noise": NONE in pts["constellation"],
        "no thumbnail row": 0 in pts["thumbVersion"],
        "no thumbhash": any(a == b for a, b in zip(th["offsets"], th["offsets"][1:], strict=False)),
        "video": any(f & s.FLAG_VIDEO for f in flags),
        "favourite": any(f & s.FLAG_FAVOURITE for f in flags),
        "duplicate group": any(f & s.FLAG_DUPLICATE for f in flags),
        "archived": any(f & s.FLAG_ARCHIVED for f in flags),
        "copies": manifest["counts"]["folded"] > 0 and any(c > 1 for c in pts["copies"]),
        "copies capped at 255": 255 in pts["copies"],
        "no people": any(not p for p in people_of),
        "several people": any(len(p) >= 3 for p in people_of),
        "unnamed person": not all(named),
        "primary is not the first person": any(p and pts["primaryPerson"][i] != p[0] for i, p in enumerate(people_of)),
        "only unnamed people": any(p and not any(named[j] for j in p) for p in people_of),
        "no city": NONE in pts["city"],
        "country without city": any(c == NONE and k != NONE for c, k in zip(pts["city"], pts["country"], strict=True)),
        "no country": NONE in pts["country"],
        "no camera": NONE in pts["camera"],
        "muted constellation": any(c["muted"] for c in d["constellations"]),
        "unnamed constellation": any(c["name"] is None for c in d["constellations"]),
        "override name": any(c["nameSource"] == "override" for c in d["constellations"]),
        "c-TF-IDF name": any(c["nameSource"] == "ctfidf" for c in d["constellations"]),
        "gaps in constellation ids": [c["key"] for c in d["constellations"]]
        != [f"k:{i + 1}" for i in range(len(d["constellations"]))],
        "one city name in two places": len({c["name"] for c in d["cities"]}) < len(d["cities"]),
        "no caption": None in captions,
        "non-ASCII caption": any(c and not c.isascii() for c in captions),
        "date before 1970": pts["date"][0] < 0,
        "several points on one day": len(set(pts["date"])) < n,
        "aspect 1.0 and others": 1.0 in pts["aspect"] and len(set(pts["aspect"])) > 2,
        "assets waiting": manifest["counts"]["waiting"] > 0,
        "placed stars": manifest["fit"]["placed"] > 0,
    }
    assert [case for case, ok in found.items() if not ok] == []
    assert all(d[name] for name in s.DICTIONARIES)


def test_primary_person_follows_section_6() -> None:
    # Rule 7 only asks for "one of the point's people"; the fixture follows §6 exactly: first named, else first.
    manifest, secs, _ = _read_all(committed_folder())
    ppl, primary = secs["people.bin"], secs["points.bin"]["primaryPerson"]
    named = [e["name"] is not None for e in manifest["dictionaries"]["people"]]
    for i in range(manifest["counts"]["points"]):
        mine = ppl["indices"][ppl["offsets"][i] : ppl["offsets"][i + 1]].tolist()
        expected = next((p for p in mine if named[p]), mine[0] if mine else NONE)
        assert primary[i] == expected


def test_the_cells_are_webp_files_of_points_with_a_thumbnail() -> None:
    manifest, secs, _ = _read_all(committed_folder())
    ids, versions = secs["ids.bin"]["ids"], secs["points.bin"]["thumbVersion"]
    by_uuid = {s.uuid_text(ids[16 * i : 16 * i + 16]): i for i in range(manifest["counts"]["points"])}
    cells = sorted((FIXTURE_ROOT / fixture.CELL_DIR).iterdir())
    assert len(cells) == fixture.CELLS
    fx = fixture.build()
    expected = sorted(s.uuid_text(fx.points[i].uuid) for i in fixture.cell_points(fx))
    assert [c.stem for c in cells] == expected
    for cell in cells:
        data = cell.read_bytes()
        assert cell.suffix == ".webp"
        assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
        assert struct.unpack_from("<I", data, 4)[0] == len(data) - 8
        assert len(data) <= 64 * 1024  # api §8: a larger cell is an error
        assert versions[by_uuid[cell.stem]] != 0


def test_the_fixture_is_well_under_one_megabyte() -> None:
    size = sum(p.stat().st_size for p in committed_folder().iterdir())
    assert size < 400_000


# --- broken manifests: the hand-written check and the JSON Schema both refuse them (snapshot.md §13.1) ---------------


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def edit(m: dict[str, Any]) -> None:
        *parents, last = path.split("/")
        target: Any = m
        for p in parents:
            target = target[int(p)] if isinstance(target, list) else target[p]
        if value is _DELETE:
            del target[last]
        elif isinstance(target, list):
            target[int(last)] = value
        else:
            target[last] = value

    return edit


_DELETE = object()


def _swap_lat_lon(m: dict[str, Any]) -> None:
    secs = m["files"]["points.bin"]["sections"]
    secs[2]["name"], secs[3]["name"] = secs[3]["name"], secs[2]["name"]


BROKEN_FOR_BOTH = {
    "missing builtAt": (_set("builtAt", _DELETE), 1),
    "unknown top-level field": (_set("extra", 1), 1),
    "format 2": (_set("format", 2), 2),
    "format true": (_set("format", True), 2),
    "bad version": (_set("version", "2026-12-08"), 2),
    "points is 0": (_set("counts/points", 0), 1),
    "points is a boolean": (_set("counts/points", True), 1),
    "unknown strength source": (_set("strength/source", "hard"), 1),
    "upper-case sha256": (_set("files/ids.bin/sha256", "A" * 64), 1),
    "missing captions file": (_set("files/captions.json.gz", _DELETE), 3),
    "offset not a multiple of 8": (_set("files/points.bin/sections/1/offset", 16004), 3),
    "dtype float64": (_set("files/points.bin/sections/2/dtype", "float64"), 1),
    "dtype not a string": (_set("files/points.bin/sections/2/dtype", ["float32"]), 1),
    "lat and lon swapped": (_swap_lat_lon, 3),
    "unknown section field": (_set("files/ids.bin/sections/0/extra", 1), 1),
    "bad people key": (_set("dictionaries/people/0/key", "p:x"), 4),
    "empty city name": (_set("dictionaries/cities/0/name", ""), 4),
    "null country name": (_set("dictionaries/countries/0/name", None), 4),
    "name null with a nameSource": (_set("dictionaries/constellations/0/name", None), 4),
    "constellation size 0": (_set("dictionaries/constellations/0/size", 0), 4),
    "centroid2 with 3 numbers": (_set("dictionaries/constellations/0/centroid2", [1, 2, 3]), 1),
}

# What the schema cannot express (offsets that follow from the counts, order, uniqueness): only core refuses these.
BROKEN_FOR_CORE_ONLY = {
    "offset off by 8": (_set("files/points.bin/sections/1/offset", 16008), 3),
    "bytes not the end of the last section": (_set("files/ids.bin/bytes", 32008), 3),
    "count not n": (_set("files/points.bin/sections/0/count", 1999), 3),
    "copies count not counts.folded": (_set("counts/folded", 3), 3),
    "constellations out of order": (
        lambda m: m["dictionaries"]["constellations"].reverse(),
        4,
    ),
    "duplicate camera key": (
        lambda m: m["dictionaries"]["cameras"].insert(0, copy.deepcopy(m["dictionaries"]["cameras"][0])),
        4,
    ),
}


@pytest.mark.parametrize("case", sorted(BROKEN_FOR_BOTH))
def test_a_broken_manifest_is_refused_by_core_and_the_schema(case: str) -> None:
    edit, rule = BROKEN_FOR_BOTH[case]
    manifest = committed_manifest()
    edit(manifest)
    assert schema_errors(manifest), "the schema accepts it"
    with pytest.raises(s.SnapshotError) as err:
        s.check_manifest(manifest)
    assert err.value.rule == rule


@pytest.mark.parametrize("case", sorted(BROKEN_FOR_CORE_ONLY))
def test_core_refuses_what_the_schema_cannot_express(case: str) -> None:
    edit, rule = BROKEN_FOR_CORE_ONLY[case]
    manifest = committed_manifest()
    edit(manifest)
    assert schema_errors(manifest) == [], "the schema refuses it: move the case to BROKEN_FOR_BOTH"
    with pytest.raises(s.SnapshotError) as err:
        s.check_manifest(manifest)
    assert err.value.rule == rule


def test_a_centroid_too_large_for_a_float_is_refused() -> None:
    # JSON allows any integer; one past the float range is not finite and must not crash the check.
    manifest = committed_manifest()
    manifest["dictionaries"]["constellations"][0]["centroid2"] = [10**400, 0]
    with pytest.raises(s.SnapshotError) as err:
        s.check_manifest(manifest)
    assert err.value.rule == 4


def test_a_manifest_that_is_not_json_is_refused(tmp_path: Path) -> None:
    folder = _copy(tmp_path)
    for text in ('{"format": 1, "format": 1}', '{"format": NaN}', "﻿{}", "{"):
        (folder / "manifest.json").write_text(text, encoding="utf-8")
        with pytest.raises(s.SnapshotError) as err:
            s.check_snapshot(folder)
        assert err.value.rule == 1


def test_the_error_names_the_rule_and_no_data() -> None:
    manifest = committed_manifest()
    secret = "Person 1 at Place 2"
    manifest["dictionaries"]["people"][0]["key"] = secret
    with pytest.raises(s.SnapshotError) as err:
        s.check_manifest(manifest)
    assert str(err.value).startswith("snapshot rule 4:")
    assert secret not in str(err.value)


# --- broken data files -----------------------------------------------------------------------------------------------


def _copy(tmp_path: Path) -> Path:
    src = committed_folder()
    return Path(shutil.copytree(src, tmp_path / src.name))


def _rewrite(folder: Path, name: str, data: bytes, *, refresh: bool = True) -> None:
    """Replace a data file; with ``refresh`` the manifest gets its new size and hash, so only the data is wrong."""
    (folder / name).write_bytes(data)
    if refresh:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        manifest["files"][name]["bytes"] = len(data)
        manifest["files"][name]["sha256"] = s.sha256_hex(data)
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def _poke(folder: Path, file: str, section: str, index: int, fmt: str, value: Any) -> None:
    """Write one value into a section of a data file and refresh the manifest."""
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    sec = next(x for x in manifest["files"][file]["sections"] if x["name"] == section)
    data = bytearray((folder / file).read_bytes())
    struct.pack_into(fmt, data, sec["offset"] + index * struct.calcsize(fmt), value)
    _rewrite(folder, file, bytes(data))


def _rule(folder: Path) -> int:
    with pytest.raises(s.SnapshotError) as err:
        s.check_snapshot(folder)
    return err.value.rule


def test_a_wrong_file_size_is_refused(tmp_path: Path) -> None:
    folder = _copy(tmp_path)
    data = (folder / "points.bin").read_bytes()
    _rewrite(folder, "points.bin", data + b"\x00", refresh=False)
    assert _rule(folder) == 5
    _rewrite(folder, "points.bin", data[:-1], refresh=False)
    assert _rule(folder) == 5


def test_a_wrong_file_size_in_the_manifest_too_is_refused(tmp_path: Path) -> None:
    folder = _copy(tmp_path)
    _rewrite(folder, "points.bin", (folder / "points.bin").read_bytes() + b"\x00")
    assert _rule(folder) == 3  # bytes is no longer the end of the last section


def test_a_changed_byte_is_refused_by_the_hash(tmp_path: Path) -> None:
    folder = _copy(tmp_path)
    data = bytearray((folder / "ids.bin").read_bytes())
    data[0] ^= 1
    _rewrite(folder, "ids.bin", bytes(data), refresh=False)
    assert _rule(folder) == 5


@pytest.mark.parametrize("column", sorted(s.DICTIONARY_COLUMNS))
def test_an_out_of_range_dictionary_index_is_refused(tmp_path: Path, column: str) -> None:
    folder = _copy(tmp_path)
    size = len(committed_manifest()["dictionaries"][s.DICTIONARY_COLUMNS[column]])
    _poke(folder, "points.bin", column, 0, "<H", size)
    assert _rule(folder) == 7


def test_an_out_of_range_people_index_is_refused(tmp_path: Path) -> None:
    folder = _copy(tmp_path)
    size = len(committed_manifest()["dictionaries"]["people"])
    _poke(folder, "people.bin", "indices", 0, "<H", size)
    assert _rule(folder) == 7


def _first(column: list[Any], test: Callable[[Any], bool]) -> int:
    return next(i for i, v in enumerate(column) if test(v))


def test_more_data_rules(tmp_path: Path) -> None:
    """One break per rule 6-12, each on a fresh copy."""
    _, secs, _ = _read_all(committed_folder())
    pts, ppl = secs["points.bin"], secs["people.bin"]
    gps = _first(pts["flags"], lambda f: f & s.FLAG_GPS)
    no_gps = _first(pts["flags"], lambda f: not f & s.FLAG_GPS)
    member = _first(pts["constellation"], lambda c: c != NONE)
    with_people = _first(range(len(pts["flags"])), lambda i: ppl["offsets"][i + 1] - ppl["offsets"][i] >= 2)
    cases: list[tuple[str, Callable[[Path], None], int]] = [
        ("people offsets start above 0", lambda f: _poke(f, "people.bin", "offsets", 0, "<I", 1), 6),
        (
            "a person twice",
            lambda f: _poke(
                f,
                "people.bin",
                "indices",
                ppl["offsets"][with_people] + 1,
                "<H",
                ppl["indices"][ppl["offsets"][with_people]],
            ),
            7,
        ),
        (
            "primary not one of the people",
            lambda f: _poke(f, "points.bin", "primaryPerson", with_people, "<H", NONE),
            7,
        ),
        ("lat NaN, lon finite", lambda f: _poke(f, "points.bin", "lat", gps, "<f", math.nan), 8),
        (
            "GPS flag without GPS",
            lambda f: _poke(f, "points.bin", "flags", no_gps, "<B", pts["flags"][no_gps] | s.FLAG_GPS),
            8,
        ),
        (
            "both 0",
            lambda f: (_poke(f, "points.bin", "lat", gps, "<f", 0.0), _poke(f, "points.bin", "lon", gps, "<f", 0.0)),
            8,
        ),
        ("lat out of range", lambda f: _poke(f, "points.bin", "lat", gps, "<f", 91.0), 8),
        ("infinite umap", lambda f: _poke(f, "points.bin", "umap3", 4, "<f", math.inf), 8),
        ("aspect 0", lambda f: _poke(f, "points.bin", "aspect", 0, "<f", 0.0), 8),
        ("reserved flag bit", lambda f: _poke(f, "points.bin", "flags", 0, "<B", pts["flags"][0] | 0x80), 8),
        ("date decreases", lambda f: _poke(f, "points.bin", "date", 1, "<i", pts["date"][0] - 1), 8),
        ("centroid off", lambda f: _poke(f, "points.bin", "umap2", 2 * member, "<f", pts["umap2"][2 * member] + 50), 9),
        ("constellation size off", lambda f: _poke(f, "points.bin", "constellation", member, "<H", NONE), 9),
        (
            "a UUID twice",
            lambda f: _rewrite(f, "ids.bin", (f / "ids.bin").read_bytes()[:16] * 2 + (f / "ids.bin").read_bytes()[32:]),
            11,
        ),
        ("copies off", lambda f: _poke(f, "points.bin", "copies", 0, "<B", pts["copies"][0] + 1), 11),
        ("captions one short", lambda f: _rewrite(f, "captions.json.gz", s.captions_bytes(["x"] * 1999)), 12),
        ("an empty caption", lambda f: _rewrite(f, "captions.json.gz", s.captions_bytes([""] * 2000)), 12),
        ("captions not gzip", lambda f: _rewrite(f, "captions.json.gz", b"[]"), 12),
    ]
    for name, edit, rule in cases:
        folder = tmp_path / name.replace(" ", "-")
        folder.mkdir()
        target = _copy(folder)
        edit(target)
        assert _rule(target) == rule, name


def test_an_unused_dictionary_entry_is_refused(tmp_path: Path) -> None:
    folder = _copy(tmp_path)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    manifest["dictionaries"]["cameras"].append({"key": "ca:ffffffffffffffff", "name": "Unused"})
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert _rule(folder) == 9


def test_folded_copies_must_be_sorted_and_not_points(tmp_path: Path) -> None:
    folder = _copy(tmp_path)
    manifest = committed_manifest()
    folded = manifest["counts"]["folded"]
    data = bytearray((folder / "copies.bin").read_bytes())
    data[0:16], data[16:32] = data[16:32], data[0:16]  # swap the first two keys
    _rewrite(folder, "copies.bin", bytes(data))
    assert _rule(folder) == 11
    folder2 = _copy(tmp_path / "second")
    ids = bytearray((folder2 / "ids.bin").read_bytes())
    ids[0:16] = (folder2 / "copies.bin").read_bytes()[0:16]  # point 0 becomes the first folded copy
    _rewrite(folder2, "ids.bin", bytes(ids))
    assert folded > 1
    assert _rule(folder2) == 11

"""The point table against snapshot.md: the §14 worked example, the column rules and the table's invariants."""

from __future__ import annotations

import gzip
import importlib.util
import json
import math
import re
import sys
from itertools import pairwise
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pytest
from constellation_builder.points import PointTable, PointTableError, build_point_table
from constellation_builder.synthetic import SyntheticExtract
from constellation_core import snapshot as s

NONE = s.NONE
SPEC = Path(__file__).resolve().parents[2] / "docs" / "specs" / "snapshot.md"
_UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
#: §4.3 key patterns, written out again here as the test's own oracle.
KEY_PATTERNS = {
    "people": f"p:{_UUID}:{_UUID}",
    "cities": "ci:[0-9a-f]{16}",
    "countries": "co:[0-9a-f]{16}",
    "cameras": "ca:[0-9a-f]{16}",
}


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


# ---------------------------------------------------------------------------------------------------------------------
# Invariants the table alone can show: snapshot.md §13.2 rules 6, 7, 8 and 11, plus the dictionary rules of §4.3
# ---------------------------------------------------------------------------------------------------------------------


def check_table(table: PointTable) -> None:
    """Assert every rule of snapshot.md §13.2 items 6-8 and 11 (and §4.3's dictionary rules) that holds on a table."""
    n = table.n
    dicts = {"people": table.people, "cities": table.cities, "countries": table.countries, "cameras": table.cameras}
    columns = {"city": "cities", "country": "countries", "camera": "cameras", "primary_person": "people"}

    # §4.3: unique keys in key order, at most 65,534, names of the right kind; every entry used (rule 9's first half).
    for name, entries in dicts.items():
        keys = [e["key"] for e in entries]
        assert keys == sorted(keys) and len(set(keys)) == len(keys), name
        assert len(entries) <= s.MAX_ENTRIES, name
        assert all(re.fullmatch(KEY_PATTERNS[name], k) for k in keys), name
        for e in entries:
            assert e["name"] is None or (e["name"] == e["name"].strip() and 0 < len(e["name"]) <= s.MAX_NAME), name
            assert name == "people" or e["name"] is not None, name

    # Rule 6: the CSR offsets.
    for offsets, data in (
        (table.people_offsets, table.people_indices),
        (table.thumbhash_offsets, table.thumbhash_bytes),
    ):
        assert offsets.shape == (n + 1,) and offsets[0] == 0 and int(offsets[-1]) == data.size
        assert (np.diff(offsets.astype(np.int64)) >= 0).all()

    # Rule 7: indices in range, no person twice, primaryPerson one of the point's people or none.
    for column, dictionary in columns.items():
        values = getattr(table, column)
        assert values.dtype == np.uint16
        assert ((values == NONE) | (values < len(dicts[dictionary]))).all(), column
    assert (table.people_indices < len(table.people)).all()
    used_people: set[int] = set()
    for i in range(n):
        mine = table.people_indices[table.people_offsets[i] : table.people_offsets[i + 1]].tolist()
        assert len(set(mine)) == len(mine)
        used_people.update(mine)
        p = int(table.primary_person[i])
        assert (p == NONE) == (not mine) and (p == NONE or p in mine)
    assert used_people == set(range(len(table.people)))
    for column, dictionary in columns.items():
        if dictionary != "people":
            used = set(getattr(table, column).tolist()) - {NONE}
            assert used == set(range(len(dicts[dictionary]))), column

    # Rule 8: GPS, aspect, flags, date.
    lat, lon = table.lat, table.lon
    assert lat.dtype == lon.dtype == np.float32
    nan = np.isnan(lat)
    assert (nan == np.isnan(lon)).all()
    finite = ~nan
    assert (np.abs(lat[finite]) <= 90).all() and (np.abs(lon[finite]) <= 180).all()
    assert not ((lat[finite] == 0) & (lon[finite] == 0)).any()
    assert ((table.flags & s.FLAG_GPS != 0) == finite).all()
    assert lat[nan].view(np.uint32).tolist() == [0x7FC00000] * int(nan.sum())  # the quiet NaN of §1
    assert np.isfinite(table.aspect).all() and (table.aspect > 0).all()
    assert not (table.flags & s.FLAG_RESERVED).any()
    assert (np.diff(table.date.astype(np.int64)) >= 0).all()

    # Rule 11: unique ids, copies.bin sorted, disjoint from ids, winners in range, copies = min(255, 1 + rows).
    id_set = {row.tobytes() for row in table.ids}
    assert len(id_set) == n
    folded = [row.tobytes() for row in table.folded]
    assert all(a < b for a, b in pairwise(folded))
    assert not id_set.intersection(folded)
    assert table.folded_winner.dtype == np.uint32 and (table.folded_winner < n).all()
    per_point = np.bincount(table.folded_winner, minlength=n)
    assert (table.copies == np.minimum(255, 1 + per_point)).all()

    # Rule 12's half that the table holds: captions are trimmed, non-empty or None.
    assert len(table.captions) == n
    assert all(c is None or (c and c == c.strip()) for c in table.captions)


# ---------------------------------------------------------------------------------------------------------------------
# The worked example of §14
# ---------------------------------------------------------------------------------------------------------------------


def _spec_files() -> dict[str, Any]:
    text = SPEC.read_text(encoding="utf-8")
    section = text[text.index("### `manifest.json`") :]
    block = re.search(r"```json\n(.*?)\n```", section, re.DOTALL)
    assert block
    return json.loads(block.group(1))["files"]


def _packed(sections: list[tuple[str, str, int, Any]]) -> str:
    data, _ = s.pack_sections(sections)
    return s.sha256_hex(data)


def test_worked_example_columns() -> None:
    e = we.worked_example()
    t = build_point_table(e)
    check_table(t)

    assert t.n == 3
    assert [t.ids[i].tobytes() for i in range(3)] == [we.uuid_bytes(u) for u in we.POINT_UUIDS]
    assert e.ids[t.embedding_rows].tobytes() == t.ids.tobytes()
    assert t.folded.tobytes() == we.uuid_bytes(we.FOLDED_UUID) and t.folded_winner.tolist() == [we.FOLDED_INTO]
    assert t.copies.tolist() == [1, 2, 1]
    assert t.flags.tolist() == [0x06, 0x01, 0x18]
    assert t.lat[0] == np.float32(40.0) and t.lon[0] == np.float32(10.0)
    assert np.isnan(t.lat[1:]).all() and np.isnan(t.lon[1:]).all()
    assert t.aspect.tolist() == [1.5, 0.5625, 1.0]
    assert t.date.tolist() == [19791, 19791, 20089]
    assert t.thumb_version.tolist() == [0xC743F192, 0x67C71A7C, 0]

    assert t.people == [{"key": we.PERSON_A, "name": "Person A"}, {"key": we.PERSON_UNNAMED, "name": None}]
    assert t.people_offsets.tolist() == [0, 1, 3, 3] and t.people_indices.tolist() == [0, 0, 1]
    assert t.primary_person.tolist() == [0, 0, NONE]
    assert t.cities == [{"key": "ci:4c7045bf3decaa82", "name": "Exampleville"}]
    assert t.countries == [{"key": "co:705e215a7e07d65a", "name": "Exampleland"}]
    assert t.cameras == [
        {"key": "ca:61f50a5ee9a8a327", "name": "ExamplePhone 9"},
        {"key": "ca:f5a2adfafde18bf7", "name": "ExampleMake Cam 1"},
    ]
    assert t.city.tolist() == [0, NONE, NONE] and t.country.tolist() == [0, NONE, NONE]
    assert t.camera.tolist() == [1, 0, NONE]
    assert t.thumbhash_offsets.tolist() == [0, 5, 8, 8]
    assert t.thumbhash_bytes.tobytes() == bytes.fromhex("1122334455667788")
    assert t.captions == ["A dog runs along a sandy beach.", None, "A blurred, dark photo."]


def test_worked_example_bytes_match_the_spec() -> None:
    """Packed with core's packer, the table gives the SHA-256 of every file in §14 (points.bin with its layout)."""
    t = build_point_table(we.worked_example())
    files = _spec_files()
    u8 = "uint8"
    constellation = [NONE if c is None else 0 for c in we.CONSTELLATION_IDS]
    points = [
        ("umap2", "float32", 2, [x for p in we.UMAP2 for x in p]),
        ("umap3", "float32", 3, [x for p in we.UMAP3 for x in p]),
        ("lat", "float32", 1, t.lat.tolist()),
        ("lon", "float32", 1, t.lon.tolist()),
        ("aspect", "float32", 1, t.aspect.tolist()),
        ("date", "int32", 1, t.date.tolist()),
        ("thumbVersion", "uint32", 1, t.thumb_version.tolist()),
        ("primaryPerson", "uint16", 1, t.primary_person.tolist()),
        ("city", "uint16", 1, t.city.tolist()),
        ("country", "uint16", 1, t.country.tolist()),
        ("camera", "uint16", 1, t.camera.tolist()),
        ("constellation", "uint16", 1, constellation),
        ("strength", u8, 1, bytes(we.STRENGTH)),
        ("copies", u8, 1, t.copies.tobytes()),
        ("flags", u8, 1, t.flags.tobytes()),
    ]
    got = {
        "points.bin": _packed(points),
        "people.bin": _packed(
            [("offsets", "uint32", 1, t.people_offsets.tolist()), ("indices", "uint16", 1, t.people_indices.tolist())]
        ),
        "ids.bin": _packed([("ids", u8, 16, t.ids.tobytes())]),
        "thumbhash.bin": _packed(
            [("offsets", "uint32", 1, t.thumbhash_offsets.tolist()), ("bytes", u8, 1, t.thumbhash_bytes.tobytes())]
        ),
        "copies.bin": _packed(
            [("folded", u8, 16, t.folded.tobytes()), ("winner", "uint32", 1, t.folded_winner.tolist())]
        ),
    }
    # The captions' gzip bytes depend on the zlib build (§14 allows that), so compare the JSON inside instead.
    assert got == {name: entry["sha256"] for name, entry in files.items() if name != "captions.json.gz"}
    raw = gzip.decompress(s.captions_bytes(t.captions))
    assert raw == b'["A dog runs along a sandy beach.",null,"A blurred, dark photo."]' and len(raw) == 65


def test_values_come_from_the_winner() -> None:
    # The folded copy has its own caption, place, flags and a face of a person the winner lacks: none of it shows.
    same = {"file_size": 4096, "embedding": we.unit(0)}
    e = we.make_extract(
        [
            {"uuid": 1, "caption": "winner", "created_at": 0, **same},
            {
                "uuid": 2,
                "caption": "copy",
                "created_at": 1,
                "city": "Elsewhere",
                "country": "Otherland",
                "video": True,
                "lat": 10.0,
                "lon": 10.0,
                **same,
            },
        ],
        faces=[(1, "p:a:x", 1.0)],
        people=[("p:a:x", "Someone")],
    )
    t = build_point_table(e)
    assert t.captions == ["winner"] and t.flags.tolist() == [0]
    assert t.cities == [] and t.countries == [] and t.people == []
    assert t.people_offsets.tolist() == [0, 0] and t.primary_person.tolist() == [NONE]


# ---------------------------------------------------------------------------------------------------------------------
# Column rules
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lat", "lon"),
    [(0.0, 0.0), (51.0, math.nan), (math.nan, 4.0), (90.5, 4.0), (-91.0, 4.0), (51.0, 180.5), (51.0, -181.0)],
    ids=["0/0", "lon NULL", "lat NULL", "lat > 90", "lat < -90", "lon > 180", "lon < -180"],
)
def test_no_gps(lat: float, lon: float) -> None:
    t = build_point_table(we.make_extract([{"uuid": 1, "lat": lat, "lon": lon}]))
    assert math.isnan(t.lat[0]) and math.isnan(t.lon[0])
    assert t.flags[0] & s.FLAG_GPS == 0
    assert t.lat.view(np.uint32)[0] == t.lon.view(np.uint32)[0] == 0x7FC00000


@pytest.mark.parametrize(("lat", "lon"), [(0.0, 4.0), (51.0, 0.0), (90.0, 180.0), (-90.0, -180.0)])
def test_gps_kept(lat: float, lon: float) -> None:
    t = build_point_table(we.make_extract([{"uuid": 1, "lat": lat, "lon": lon}]))
    assert (float(t.lat[0]), float(t.lon[0])) == (lat, lon)
    assert t.flags[0] & s.FLAG_GPS


@pytest.mark.parametrize(
    ("width", "height", "aspect"), [(4000, 3000, 4000 / 3000), (0, 3000, 1.0), (4000, 0, 1.0), (0, 0, 1.0)]
)
def test_aspect(width: int, height: int, aspect: float) -> None:
    t = build_point_table(we.make_extract([{"uuid": 1, "width": width, "height": height}]))
    assert t.aspect[0] == np.float32(aspect)


def test_point_order_and_date() -> None:
    day = 86_400 * 10**6
    e = we.make_extract(
        [
            {"uuid": 5, "local_time": 3 * day},
            {"uuid": 2, "local_time": 3 * day},  # same instant: the lower UUID first
            {"uuid": 9, "local_time": -1},  # one µs before 1970: day -1, not day 0
            {"uuid": 1, "local_time": 3 * day + 1},
        ]
    )
    t = build_point_table(e)
    assert [t.ids[i, 15] for i in range(4)] == [9, 2, 5, 1]
    assert t.embedding_rows.tolist() == [2, 1, 0, 3]
    assert t.date.tolist() == [-1, 3, 3, 3]


def test_flags() -> None:
    fields = [("video", s.FLAG_VIDEO), ("favourite", s.FLAG_FAVOURITE), ("duplicate", s.FLAG_DUPLICATE)]
    fields.append(("archived", s.FLAG_ARCHIVED))
    e = we.make_extract([{"uuid": i + 1, "local_time": i, field: True} for i, (field, _) in enumerate(fields)])
    t = build_point_table(e)
    assert t.flags.tolist() == [bit for _, bit in fields]


def test_thumbnails_and_texts() -> None:
    e = we.make_extract(
        [
            {"uuid": 1, "local_time": 0, "thumbhash": b"", "caption": "   ", "thumb_updated": None},
            {"uuid": 2, "local_time": 1, "thumbhash": b"\x01\x02", "caption": "  A cat.\n"},
            {"uuid": 3, "local_time": 2, "thumb_updated": "2024-03-10T08:00:00.000000Z"},
        ]
    )
    t = build_point_table(e)
    assert t.thumbhash_offsets.tolist() == [0, 0, 2, 2]
    assert t.captions == [None, "A cat.", None]
    assert t.thumb_version.tolist() == [0, 0, 0xC743F192]


def test_places_and_cameras() -> None:
    e = we.make_extract(
        [
            # An empty city is no place, whatever the country; the country still counts.
            {"uuid": 1, "local_time": 0, "country": " Exampleland ", "city": "  "},
            {"uuid": 2, "local_time": 1, "country": "Exampleland", "state": "Example Province", "city": "Exampleville"},
            {"uuid": 3, "local_time": 2, "make": "ExampleMake", "model": "Cam 1"},
            {"uuid": 4, "local_time": 3, "make": " ", "model": None},
            {"uuid": 5, "local_time": 4, "make": "Lonemake", "model": None},
            {"uuid": 6, "local_time": 5, "city": "x" * 300, "country": "Exampleland"},
            # The cut lands on a space: the name is trimmed again after it.
            {"uuid": 7, "local_time": 6, "city": "y" * 199 + " z", "country": "Exampleland"},
        ]
    )
    t = build_point_table(e)
    check_table(t)
    assert t.countries == [{"key": "co:705e215a7e07d65a", "name": "Exampleland"}]
    assert t.country.tolist() == [0, 0, NONE, NONE, NONE, 0, 0]
    assert t.city[0] == NONE and t.cities[t.city[1]] == {"key": "ci:4c7045bf3decaa82", "name": "Exampleville"}
    assert t.cities[t.city[5]]["name"] == "x" * 200  # §12: a name is cut at 200 characters
    assert t.cities[t.city[6]]["name"] == "y" * 199
    assert t.camera[3] == NONE
    assert t.cameras[t.camera[2]] == {"key": "ca:f5a2adfafde18bf7", "name": "ExampleMake Cam 1"}
    assert t.cameras[t.camera[4]]["name"] == "Lonemake"


# ---------------------------------------------------------------------------------------------------------------------
# People (§6)
# ---------------------------------------------------------------------------------------------------------------------

P1, P2, P3 = (f"p:00000000-0000-4000-8000-0000000000a1:00000000-0000-4000-8000-0000000000c{k}" for k in (1, 2, 3))


def _people_table(faces: list[tuple[int, str, float]], names: dict[str, str | None], n: int = 1) -> PointTable:
    e = we.make_extract([{"uuid": i + 1, "local_time": i} for i in range(n)], faces, list(names.items()))
    t = build_point_table(e)
    check_table(t)
    return t


def _keys_of(t: PointTable, i: int) -> list[str]:
    return [t.people[k]["key"] for k in t.people_indices[t.people_offsets[i] : t.people_offsets[i + 1]]]


def test_largest_face_first_and_first_named_is_primary() -> None:
    t = _people_table([(0, P1, 10.0), (0, P2, 30.0), (0, P3, 20.0)], {P1: "One", P2: None, P3: "Three"})
    assert _keys_of(t, 0) == [P2, P3, P1]
    assert t.people[t.primary_person[0]]["key"] == P3


def test_only_unnamed_people_gives_the_first() -> None:
    t = _people_table([(0, P1, 10.0), (0, P2, 30.0)], {P1: None, P2: "   "})
    assert _keys_of(t, 0) == [P2, P1]
    assert t.people[t.primary_person[0]] == {"key": P2, "name": None}


def test_a_person_with_two_faces_is_listed_once_by_the_larger() -> None:
    t = _people_table([(0, P1, 25.0), (0, P2, 5.0), (0, P1, 1.0)], {P1: None, P2: "Two"}, n=1)
    assert _keys_of(t, 0) == [P1, P2]
    t = _people_table([(0, P1, 1.0), (0, P2, 5.0), (0, P1, 25.0)], {P1: None, P2: "Two"}, n=1)
    assert _keys_of(t, 0) == [P1, P2]


def test_equal_faces_are_ordered_by_key() -> None:
    t = _people_table([(0, P3, 10.0), (0, P1, 10.0), (0, P2, 10.0)], {P3: "C", P1: None, P2: "B"})
    assert _keys_of(t, 0) == [P1, P2, P3]
    assert t.people[t.primary_person[0]]["key"] == P2


def test_no_people_gives_none_and_names_are_trimmed() -> None:
    t = _people_table([(1, P2, 10.0)], {P2: "  Two  "}, n=2)
    assert t.primary_person.tolist() == [NONE, 0]
    assert t.people_offsets.tolist() == [0, 0, 1]
    assert t.people == [{"key": P2, "name": "Two"}]


# ---------------------------------------------------------------------------------------------------------------------
# Limits (§12)
# ---------------------------------------------------------------------------------------------------------------------


def _many_cities(count: int) -> Any:
    # No file size and a zero embedding: no copy candidates, and the 256 MiB embedding array is never written to.
    return we.make_extract(
        [{"uuid": i + 1, "embedding": None, "country": "Exampleland", "city": f"City {i}"} for i in range(count)]
    )


def test_65534_cities_pass() -> None:
    t = build_point_table(_many_cities(s.MAX_ENTRIES))
    assert len(t.cities) == s.MAX_ENTRIES and int(t.city.max()) == s.MAX_ENTRIES - 1


def test_65535_cities_raise() -> None:
    with pytest.raises(PointTableError, match=r"^dictionary cities has 65535 entries"):
        build_point_table(_many_cities(s.MAX_ENTRIES + 1))


# ---------------------------------------------------------------------------------------------------------------------
# The synthetic library
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["extract_2000", "extract_small"])
def test_synthetic_table_holds_every_invariant(which: str, request: pytest.FixtureRequest) -> None:
    e: SyntheticExtract = request.getfixturevalue(which)
    t = build_point_table(e)
    check_table(t)

    planted = e.copy_group[e.copy_group >= 0]
    folded = planted.size - np.unique(planted).size
    assert t.n + t.folded.shape[0] == e.n and t.folded.shape[0] == folded
    assert int(t.copies.max()) == 255  # the big group of 300
    # Point order: local time, then UUID bytes; embedding_rows point back at the winners.
    assert e.ids[t.embedding_rows].tobytes() == t.ids.tobytes()
    keys = [(int(e.local_time[r]), e.ids[r].tobytes()) for r in t.embedding_rows]
    assert keys == sorted(keys)
    # Every planted edge case reached the table.
    assert np.isnan(t.lat).any() and (t.flags & s.FLAG_GPS).any()
    assert (t.thumb_version == 0).any() and (t.primary_person == NONE).any()
    assert (t.flags & s.FLAG_ARCHIVED).any()

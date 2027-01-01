"""The street-level map (docs/specs/map-tiles.md): the PMTiles reader and the two routes.

The files here are written by :func:`write_pmtiles`, a small writer of the spec's layout; the tiles are opaque bytes
(the API never looks inside one). The reader was also checked once, tile for tile, against the go-pmtiles tool on a
real region file, which is far too large for a test.
"""

from __future__ import annotations

import gzip
import logging
import math
from pathlib import Path

import pytest
from constellation_api import maptiles
from constellation_api.maptiles import PMTiles, PMTilesError, zxy_to_tile_id

#: A small synthetic box, as a region file's bounds are a box around its extract.
BOUNDS = (10.0, 20.0, 10.2, 20.2)


def tile_of(lon: float, lat: float, z: int) -> tuple[int, int, int]:
    n = 1 << z
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return z, int((lon + 180) / 360 * n), int(y)


INSIDE = tile_of(10.1, 20.1, 15)
#: Inside the bounds, but not in the file: the region is a polygon and the bounds a box.
HOLE = tile_of(10.02, 20.18, 15)
OUTSIDE = tile_of(9.8, 20.1, 15)


def varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def directory(entries: list[tuple[int, int, int, int]]) -> bytes:
    """``(tile id, offset, length, run)`` sorted by id, in the spec's column layout, gzip-compressed."""
    out = bytearray(varint(len(entries)))
    last = 0
    for tile_id, *_ in entries:
        out += varint(tile_id - last)
        last = tile_id
    for *_, run in entries:
        out += varint(run)
    for _, _, length, _ in entries:
        out += varint(length)
    for _, offset, _, _ in entries:
        out += varint(offset + 1)
    return gzip.compress(bytes(out))


def write_pmtiles(
    path: Path,
    tiles: dict[tuple[int, int, int], bytes],
    *,
    bounds: tuple[float, float, float, float] = BOUNDS,
    zooms: tuple[int, int] = (0, 15),
    per_leaf: int = 0,
    magic: bytes = b"PMTiles\x03",
    tile_type: int = 1,
) -> None:
    """A PMTiles v3 file of ``tiles`` (each gzip-compressed as stored). ``per_leaf`` > 0 puts the entries in leaf
    directories of that many entries, so the reader has to follow a pointer."""
    data = bytearray()
    entries = []
    for key in sorted(tiles, key=lambda k: zxy_to_tile_id(*k)):
        body = gzip.compress(tiles[key])
        entries.append((zxy_to_tile_id(*key), len(data), len(body), 1))
        data += body
    leaves = bytearray()
    if per_leaf:
        root_entries = []
        for start in range(0, len(entries), per_leaf):
            chunk = directory(entries[start : start + per_leaf])
            root_entries.append((entries[start][0], len(leaves), len(chunk), 0))
            leaves += chunk
        root = directory(root_entries)
    else:
        root = directory(entries)
    root_at = 127
    leaves_at = root_at + len(root)
    data_at = leaves_at + len(leaves)
    head = bytearray(magic)
    for value in (root_at, len(root), data_at, 0, leaves_at, len(leaves), data_at, len(data)):
        head += value.to_bytes(8, "little")
    for value in (len(tiles), len(tiles), len(tiles)):
        head += value.to_bytes(8, "little")
    head += bytes((1, 2, 2, tile_type, zooms[0], zooms[1]))
    for value in bounds:
        head += round(value * 1e7).to_bytes(4, "little", signed=True)
    head += bytes((zooms[0],)) + (0).to_bytes(4, "little") + (0).to_bytes(4, "little")
    assert len(head) == 127
    path.write_bytes(bytes(head) + root + leaves + data)


def town_tiles() -> dict[tuple[int, int, int], bytes]:
    """Every tile from zoom 10 to 15 that covers the box's middle, plus a neighbour at 15, each with its own bytes."""
    tiles = {tile_of(10.1, 20.1, z): f"tile {z}".encode() for z in range(10, 16)}
    z, x, y = INSIDE
    tiles[(z, x + 1, y)] = b"the neighbour"
    return tiles


@pytest.fixture
def map_file(tmp_path: Path) -> Path:
    path = tmp_path / "map" / "region.pmtiles"
    path.parent.mkdir()
    write_pmtiles(path, town_tiles())
    return path


@pytest.fixture
def map_client(make_app, browser, log_in, map_file):
    client = browser(make_app(map_file=map_file))
    log_in(client)
    return client


def url(client, z: int, x: int, y: int, version: str | None = None) -> str:
    version = version or client.get("/api/map").json()["version"]
    return f"/api/map/{version}/{z}/{x}/{y}.mvt"


# ---- the reader ----


def test_tile_ids_follow_the_hilbert_curve_of_the_spec() -> None:
    # The spec's own examples, and the first tile of zoom 2 and of zoom 3.
    assert [zxy_to_tile_id(*t) for t in [(0, 0, 0), (1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0)]] == [0, 1, 2, 3, 4]
    assert zxy_to_tile_id(2, 0, 0) == 5
    assert zxy_to_tile_id(3, 0, 0) == 21
    # A deep tile, from the reference implementation's tests: it needs the curve's rotations, which the tiles above
    # never reach.
    assert zxy_to_tile_id(12, 3423, 1763) == 19078479
    # Each zoom is a whole curve: every id once, between the first id of this zoom and the next.
    for z in (2, 3, 4):
        ids = sorted(zxy_to_tile_id(z, x, y) for x in range(1 << z) for y in range(1 << z))
        assert ids == list(range((4**z - 1) // 3, (4 ** (z + 1) - 1) // 3))
    with pytest.raises(ValueError):
        zxy_to_tile_id(2, 4, 0)


@pytest.mark.parametrize("per_leaf", [0, 1, 3])
def test_the_reader_finds_every_tile_through_the_root_and_the_leaves(tmp_path, per_leaf: int) -> None:
    path = tmp_path / "region.pmtiles"
    tiles = town_tiles()
    write_pmtiles(path, tiles, per_leaf=per_leaf)
    reader = PMTiles(path)
    try:
        for key, body in tiles.items():
            assert gzip.decompress(reader.tile(*key)) == body, key
        assert reader.tile(*HOLE) is None
        assert reader.tile(0, 0, 0) is None
        assert reader.header.bounds == pytest.approx(BOUNDS)
        assert (reader.header.min_zoom, reader.header.max_zoom) == (0, 15)
    finally:
        reader.close()


def test_leaf_directories_are_kept_up_to_a_limit(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(maptiles, "LEAF_CACHE", 2)
    path = tmp_path / "region.pmtiles"
    tiles = town_tiles()
    write_pmtiles(path, tiles, per_leaf=1)
    reader = PMTiles(path)
    try:
        for key in tiles:
            reader.tile(*key)
        assert len(reader.leaves) == 2
    finally:
        reader.close()


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"magic": b"PMTiles\x02"}, "not a PMTiles v3 file"),
        ({"tile_type": 2}, "the tiles are not vector tiles"),
        ({"bounds": (11.0, 20.0, 10.0, 21.0)}, "the bounds are not usable"),
    ],
)
def test_a_file_it_cannot_serve_is_refused(tmp_path, changes, reason: str) -> None:
    path = tmp_path / "region.pmtiles"
    write_pmtiles(path, town_tiles(), **changes)
    with pytest.raises(PMTilesError, match=reason):
        PMTiles(path)


def test_a_symlink_is_not_followed(tmp_path, map_file) -> None:
    link = tmp_path / "link.pmtiles"
    link.symlink_to(map_file)
    with pytest.raises(OSError):
        PMTiles(link)


# ---- the routes ----


def test_without_a_file_the_map_is_off(client) -> None:
    assert client.get("/api/current").json()["features"]["map"] is False
    assert client.get("/api/map").json()["error"]["code"] == "not_found"
    assert client.get("/api/map/abc/15/1/1.mvt").json()["error"]["code"] == "not_found"


def test_a_broken_file_switches_the_map_off_and_logs_no_path(make_app, browser, log_in, tmp_path, caplog) -> None:
    path = tmp_path / "secret-folder" / "region.pmtiles"
    path.parent.mkdir()
    write_pmtiles(path, town_tiles(), magic=b"NotTiles")
    caplog.set_level(logging.INFO, logger="constellation_api")
    client = browser(make_app(map_file=path))
    log_in(client)
    assert client.get("/api/current").json()["features"]["map"] is False
    assert "map: off (not a PMTiles v3 file)" in caplog.text
    assert "secret-folder" not in caplog.text


def test_the_info_names_the_version_the_bounds_and_the_zooms(map_client) -> None:
    assert map_client.get("/api/current").json()["features"]["map"] is True
    answer = map_client.get("/api/map")
    assert answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["bounds"] == pytest.approx(list(BOUNDS))
    assert (body["minzoom"], body["maxzoom"]) == (0, 15)
    assert body["tiles"] == f"/api/map/{body['version']}/{{z}}/{{x}}/{{y}}.mvt"
    assert "OpenStreetMap" in body["attribution"]


def test_a_tile_comes_as_stored_and_is_cached_for_a_year(map_client) -> None:
    for key, raw in town_tiles().items():
        answer = map_client.get(url(map_client, *key))
        assert answer.status_code == 200, key
        # The test client decompresses, as a browser does: the bytes are the tile's own.
        assert answer.content == raw
        assert answer.headers["content-encoding"] == "gzip"
        assert answer.headers["content-type"] == "application/vnd.mapbox-vector-tile"
        assert answer.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert map_client.head(url(map_client, *INSIDE)).status_code == 200


def test_a_missing_tile_inside_the_bounds_is_empty_and_outside_is_not_found(map_client) -> None:
    hole = map_client.get(url(map_client, *HOLE))
    assert (hole.status_code, hole.content) == (204, b"")
    assert map_client.get(url(map_client, *OUTSIDE)).json()["error"]["code"] == "not_found"
    # North of the box and south of it.
    for lat in (20.3, 19.7):
        answer = map_client.get(url(map_client, *tile_of(10.1, lat, 15)))
        assert answer.json()["error"]["code"] == "not_found", lat


@pytest.mark.parametrize(
    "path",
    [
        "/api/map/0123456789ab/15/17303/14515.mvt",  # another file's version
        "/api/map/{v}/16/34606/29031.mvt",  # over the file's last zoom
        "/api/map/{v}/15/17303/14515.png",
        "/api/map/{v}/15/+17303/14515.mvt",
        "/api/map/{v}/15/17303/-1.mvt",
        "/api/map/{v}/15/17303/14_515.mvt",
        "/api/map/{v}/15/32768/14515.mvt",  # x past the last column
        "/api/map/{v}/99/0/0.mvt",
    ],
)
def test_a_wrong_tile_address_is_not_found(map_client, path: str) -> None:
    version = map_client.get("/api/map").json()["version"]
    answer = map_client.get(path.replace("{v}", version))
    assert (answer.status_code, answer.json()["error"]["code"]) == (404, "not_found")


def test_a_new_file_is_a_new_version(make_app, browser, log_in, map_file) -> None:
    first = browser(make_app(map_file=map_file))
    log_in(first)
    old = first.get("/api/map").json()["version"]
    tiles = town_tiles()
    tiles[INSIDE] = b"the tile of a newer extract"
    write_pmtiles(map_file, tiles)
    second = browser(make_app(map_file=map_file))
    log_in(second)
    assert second.get("/api/map").json()["version"] != old
    assert second.get(url(second, *INSIDE, version=old)).status_code == 404


def test_the_map_needs_the_login(make_app, browser, map_file) -> None:
    anonymous = browser(make_app(map_file=map_file))
    assert anonymous.get("/api/map").status_code == 401
    assert anonymous.get(f"/api/map/x/{INSIDE[0]}/{INSIDE[1]}/{INSIDE[2]}.mvt").status_code == 401

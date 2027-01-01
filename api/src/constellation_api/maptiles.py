"""The street-level map of *Map* (ADR 0008, docs/specs/map-tiles.md): OpenStreetMap vector tiles from one
PMTiles file, read here and served behind the login, so the browser never talks to a tile server.

``GET /api/map`` says which file is served (its version, bounds and zooms); ``GET /api/map/{version}/{z}/{x}/{y}.mvt``
is one tile as it is stored (gzip-compressed Mapbox Vector Tile, ``Content-Encoding: gzip``), cached for a year: a new
file is a new version and so a new URL. A tile outside the file's bounds or zooms is ``404 not_found``; a tile inside
them that the file does not hold (the region is a polygon, the bounds a box) is ``204`` with no body.

The reader is PMTiles v3 (https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md), with the standard library
only: the header, the root directory and up to :data:`LEAF_CACHE` leaf directories in memory (a few MB), tile bytes
read with ``os.pread`` per request. The file is opened once at start-up; a new file needs a restart.
"""

from __future__ import annotations

import gzip
import hashlib
import logging
import math
import os
import stat
import threading
from array import array
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from constellation_api.errors import ApiError

log = logging.getLogger(__name__)

HEADER_BYTES = 127
MAGIC = b"PMTiles\x03"
#: The spec's compression codes. Only gzip and none are read; Protomaps' builds use gzip for both.
COMPRESSION = {1: None, 2: "gzip"}
TILE_TYPE_MVT = 1
#: The spec allows a root plus up to three levels of leaves.
MAX_DEPTH = 4
#: Leaf directories kept parsed. One of the region's file holds some thousand entries (about 32 bytes each here).
LEAF_CACHE = 64
#: A directory larger than this is refused rather than read: the spec's writer keeps them well under 1 MB.
MAX_DIRECTORY = 16 * 1024 * 1024
MAX_TILE = 4 * 1024 * 1024
MAX_ZOOM = 24

IMMUTABLE = "private, max-age=31536000, immutable"
NO_STORE = {"Cache-Control": "no-store"}
MVT = "application/vnd.mapbox-vector-tile"


class PMTilesError(ValueError):
    """A file this reader cannot serve. The message says why, never a path."""


@dataclass(frozen=True)
class Header:
    root_offset: int
    root_length: int
    leaf_offset: int
    tile_offset: int
    internal_compression: str | None
    tile_compression: str | None
    tile_type: int
    min_zoom: int
    max_zoom: int
    bounds: tuple[float, float, float, float]  # west, south, east, north in degrees


def _u64(b: bytes, at: int) -> int:
    return int.from_bytes(b[at : at + 8], "little")


def _i32(b: bytes, at: int) -> int:
    return int.from_bytes(b[at : at + 4], "little", signed=True)


def read_header(b: bytes) -> Header:
    if len(b) < HEADER_BYTES or b[:8] != MAGIC:
        raise PMTilesError("not a PMTiles v3 file")
    internal, tiles = b[97], b[98]
    if internal not in COMPRESSION or tiles not in COMPRESSION:
        raise PMTilesError("a compression this reader does not know")
    if b[99] != TILE_TYPE_MVT:
        raise PMTilesError("the tiles are not vector tiles")
    min_zoom, max_zoom = b[100], b[101]
    if not min_zoom <= max_zoom <= MAX_ZOOM:
        raise PMTilesError("the zoom range is not usable")
    bounds = tuple(_i32(b, at) / 1e7 for at in (102, 106, 110, 114))
    west, south, east, north = bounds
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise PMTilesError("the bounds are not usable")
    return Header(
        root_offset=_u64(b, 8),
        root_length=_u64(b, 16),
        leaf_offset=_u64(b, 40),
        tile_offset=_u64(b, 56),
        internal_compression=COMPRESSION[internal],
        tile_compression=COMPRESSION[tiles],
        tile_type=b[99],
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        bounds=(west, south, east, north),
    )


def zxy_to_tile_id(z: int, x: int, y: int) -> int:
    """The tile's position on the spec's Hilbert curve, after every tile of the lower zooms."""
    n = 1 << z
    if not (0 <= z <= MAX_ZOOM and 0 <= x < n and 0 <= y < n):
        raise ValueError("no such tile")
    d = 0
    s = n >> 1
    while s:
        rx = 1 if x & s else 0
        ry = 1 if y & s else 0
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:
            if rx == 1:
                x, y = s - 1 - x, s - 1 - y
            x, y = y, x
        s >>= 1
    return ((1 << (2 * z)) - 1) // 3 + d


class Directory:
    """One directory as four columns, sorted by tile id: compact, and searched with bisect."""

    __slots__ = ("ids", "lengths", "offsets", "runs")

    def __init__(self, data: bytes) -> None:
        pos = 0

        def varint() -> int:
            nonlocal pos
            value = shift = 0
            while True:
                if pos >= len(data) or shift > 63:
                    raise PMTilesError("a directory is cut off")
                byte = data[pos]
                pos += 1
                value |= (byte & 0x7F) << shift
                if byte < 0x80:
                    return value
                shift += 7

        n = varint()
        if n > len(data):  # every entry takes at least four bytes
            raise PMTilesError("a directory is cut off")
        self.ids = array("Q")
        last = 0
        for _ in range(n):
            last += varint()
            self.ids.append(last)
        self.runs = array("Q", (varint() for _ in range(n)))
        self.lengths = array("Q", (varint() for _ in range(n)))
        self.offsets = array("Q")
        for i in range(n):
            value = varint()
            if value == 0 and i > 0:
                self.offsets.append(self.offsets[i - 1] + self.lengths[i - 1])
            else:
                self.offsets.append(value - 1)

    def find(self, tile_id: int) -> tuple[int, int, int] | None:
        """``(offset, length, run)`` of the entry that holds ``tile_id``; run 0 is a leaf directory."""
        i = bisect_right(self.ids, tile_id) - 1
        if i < 0:
            return None
        run = self.runs[i]
        if run == 0 or tile_id < self.ids[i] + run:
            return self.offsets[i], self.lengths[i], run
        return None


class PMTiles:
    """A read-only PMTiles v3 file. ``tile()`` is safe from several threads."""

    def __init__(self, path: Path) -> None:
        self.fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            info = os.fstat(self.fd)
            if not stat.S_ISREG(info.st_mode):
                raise PMTilesError("not a regular file")
            head = os.pread(self.fd, HEADER_BYTES, 0)
            self.header = read_header(head)
            root = self._directory(self.header.root_offset, self.header.root_length)
        except BaseException:
            os.close(self.fd)
            raise
        self.root = root
        self.size = info.st_size
        self.leaves: OrderedDict[tuple[int, int], Directory] = OrderedDict()
        self.lock = threading.Lock()
        # Changes with every new file, so the browser's year-long cache never mixes two files.
        self.version = hashlib.sha256(head + info.st_size.to_bytes(8, "little")).hexdigest()[:12]

    def _read(self, offset: int, length: int) -> bytes:
        data = os.pread(self.fd, length, offset)
        if len(data) != length:
            raise PMTilesError("the file is shorter than its directory says")
        return data

    def _directory(self, offset: int, length: int) -> Directory:
        if length > MAX_DIRECTORY:
            raise PMTilesError("a directory is too large")
        data = self._read(offset, length)
        if self.header.internal_compression == "gzip":
            try:
                data = gzip.decompress(data)
            except (OSError, EOFError) as exc:
                raise PMTilesError("a directory does not decompress") from exc
        return Directory(data)

    def _leaf(self, offset: int, length: int) -> Directory:
        key = (offset, length)
        with self.lock:
            leaf = self.leaves.get(key)
            if leaf is not None:
                self.leaves.move_to_end(key)
                return leaf
        leaf = self._directory(self.header.leaf_offset + offset, length)
        with self.lock:
            self.leaves[key] = leaf
            while len(self.leaves) > LEAF_CACHE:
                self.leaves.popitem(last=False)
        return leaf

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        """The stored bytes of one tile (still compressed), or None when the file has no such tile."""
        tile_id = zxy_to_tile_id(z, x, y)
        directory = self.root
        for _ in range(MAX_DEPTH):
            found = directory.find(tile_id)
            if found is None:
                return None
            offset, length, run = found
            if run:
                if length > MAX_TILE:
                    raise PMTilesError("a tile is too large")
                return self._read(self.header.tile_offset + offset, length) if length else None
            directory = self._leaf(offset, length)
        raise PMTilesError("the directories are nested too deep")

    def close(self) -> None:
        os.close(self.fd)


def open_map(path: Path) -> PMTiles | None:
    """The map file, or None (and one log line without the path) when there is none or it cannot be served."""
    try:
        tiles = PMTiles(path)
    except FileNotFoundError:
        log.info("map: off (no file)")
        return None
    except (OSError, PMTilesError) as exc:
        log.warning("map: off (%s)", exc if isinstance(exc, PMTilesError) else type(exc).__name__)
        return None
    log.info("map: on (version %s, zoom %d to %d)", tiles.version, tiles.header.min_zoom, tiles.header.max_zoom)
    return tiles


def lon_of(x: int, z: int) -> float:
    return x / (1 << z) * 360 - 180


def lat_of(y: int, z: int) -> float:
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / (1 << z)))))


def _number(text: str, high: int) -> int:
    # Only plain digits: int() also takes "+1", " 1" and "1_0".
    if not (text.isascii() and text.isdigit() and len(text) <= 8):
        raise ApiError("not_found")
    value = int(text)
    if value > high:
        raise ApiError("not_found")
    return value


def map_routes(tiles: PMTiles | None) -> list[tuple[str, Callable[..., Any], list[str]]]:
    """The two routes, for the app's table. Without a file both answer ``404 not_found``."""

    async def info() -> Response:
        if tiles is None:
            raise ApiError("not_found")
        h = tiles.header
        body = {
            "version": tiles.version,
            "tiles": f"/api/map/{tiles.version}/{{z}}/{{x}}/{{y}}.mvt",
            "bounds": list(h.bounds),
            "minzoom": h.min_zoom,
            "maxzoom": h.max_zoom,
            "attribution": "© OpenStreetMap contributors",
        }
        return JSONResponse(body, headers=NO_STORE)

    async def tile(request: Request, version: str, z: str, x: str, y: str) -> Response:
        if tiles is None or version != tiles.version:
            raise ApiError("not_found")
        h = tiles.header
        zoom = _number(z, MAX_ZOOM)
        if not h.min_zoom <= zoom <= h.max_zoom:
            raise ApiError("not_found")
        if not y.endswith(".mvt"):
            raise ApiError("not_found")
        last = (1 << zoom) - 1
        col, row = _number(x, last), _number(y[: -len(".mvt")], last)
        west, south, east, north = h.bounds
        # The tile's box against the file's: one that does not touch it is outside the region.
        if lon_of(col + 1, zoom) <= west or lon_of(col, zoom) >= east:
            raise ApiError("not_found")
        if lat_of(row, zoom) <= south or lat_of(row + 1, zoom) >= north:
            raise ApiError("not_found")
        try:
            data = await run_in_threadpool(tiles.tile, zoom, col, row)
        except PMTilesError as exc:
            log.error("map: %s", exc)
            raise ApiError("internal") from None
        headers = {"Cache-Control": IMMUTABLE}
        if data is None:
            return Response(status_code=204, headers=headers)
        if h.tile_compression == "gzip":
            headers["Content-Encoding"] = "gzip"
        return Response(data, media_type=MVT, headers=headers)

    read = ["GET", "HEAD"]
    return [
        ("/api/map", info, read),
        ("/api/map/{version}/{z}/{x}/{y}", tile, read),
    ]

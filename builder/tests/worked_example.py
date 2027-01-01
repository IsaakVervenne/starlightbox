"""The worked example of docs/specs/snapshot.md §14 as an :class:`Extract`, reused by the writer's test.

Four assets: the three points of §14 and ``…0004``, an exact copy of ``…0002`` (same file size, same embedding, a
newer ``createdAt``) that folds into point 1. The rows are deliberately not in point order, the copy carries the same
faces as its winner (Immich detects faces on both), and the person list starts with the unnamed person, so the point
table has to sort all three. ``waiting`` is 1, as in the spec's manifest.

The layout of §14 (``umap2``, ``umap3``, constellation, strength) is not part of an Extract; it is here in point order,
for the tests that write the whole snapshot.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import numpy as np
from constellation_builder.extract import EMBEDDING_DIM, Extract

OWNER = "00000000-0000-4000-8000-0000000000a1"
PERSON_A = f"p:{OWNER}:00000000-0000-4000-8000-0000000000b1"
PERSON_UNNAMED = f"p:{OWNER}:00000000-0000-4000-8000-0000000000b2"

#: The points of §14 in point order, as UUID suffixes; the folded copy and its winner point.
POINT_UUIDS = (1, 2, 3)
FOLDED_UUID = 4
FOLDED_INTO = 1

#: Rows of the Extract, by UUID suffix: not in point order on purpose.
ROW_ORDER = (3, 4, 1, 2)

# --- the layout of §14, in point order --------------------------------------------------------------------
UMAP2 = ((1.5, -2.0), (2.5, -1.0), (-4.0, 3.0))
UMAP3 = ((1.5, -2.0, 0.5), (2.5, -1.0, 0.25), (-4.0, 3.0, -1.0))
CONSTELLATION_IDS = (1, 1, None)  #: ``k:1`` for points 0 and 1, noise for point 2
STRENGTH = (255, 128, 51)  #: uint8 values; strength.source "soft"
CONSTELLATION_NAME = "dog & beach"
FIT_VERSION = "20261201T090000Z-0b7e42"
FIT_STARS, FIT_PLACED = 2, 1
VERSION = "20261208T141500Z-3f9a1c"
BUILT_AT = datetime(2026, 12, 8, 14, 15, 0, tzinfo=UTC)
BUILDER = "0.1.0"


def uuid_bytes(last: int) -> bytes:
    """``00000000-0000-4000-8000-<last as 12 hex digits>`` in RFC 9562 byte order."""
    return bytes.fromhex(f"00000000000040008000{last:012x}")


def _us(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp()) * 10**6


def unit(k: int) -> np.ndarray:
    """The k-th basis vector of the embedding space: orthogonal to every other k, so never a copy of one."""
    v = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    v[k] = 1.0
    return v


# One dict per asset, keyed by UUID suffix. Times are wall-clock times read as UTC, as the Extract holds them.
_ASSETS: dict[int, dict[str, Any]] = {
    1: {
        "embedding": unit(0),
        "video": False,
        "favourite": True,
        "archived": False,
        "duplicate": False,
        "local_time": _us(2024, 3, 9, 10, 0),
        "created_at": _us(2024, 3, 10, 7, 58),
        "file_size": 1_000_000,
        "width": 1500,
        "height": 1000,
        "lat": 40.0,
        "lon": 10.0,
        "city": "Exampleville",
        "state": "Example Province",
        "country": "Exampleland",
        "make": "ExampleMake",
        "model": "Cam 1",
        "caption": "A dog runs along a sandy beach.",
        "thumbhash": bytes.fromhex("1122334455"),
        "thumb_updated": "2024-03-10T08:00:00.000000Z",
    },
    2: {
        "embedding": unit(1),
        "video": True,
        "favourite": False,
        "archived": False,
        "duplicate": False,
        "local_time": _us(2024, 3, 9, 11, 30),
        "created_at": _us(2024, 3, 10, 7, 59),
        "file_size": 2_000_000,
        "width": 1080,
        "height": 1920,
        "lat": np.nan,
        "lon": np.nan,
        "city": None,
        "state": None,
        "country": None,
        "make": "ExamplePhone",
        "model": "ExamplePhone 9",
        "caption": None,
        "thumbhash": bytes.fromhex("667788"),
        "thumb_updated": "2024-03-10T08:00:01.250000Z",
    },
    3: {
        "embedding": unit(2),
        "video": False,
        "favourite": False,
        "archived": True,
        "duplicate": True,
        "local_time": _us(2025, 1, 1, 9, 15),
        "created_at": _us(2025, 1, 2),
        "file_size": 3_000_000,
        "width": 0,  # NULL in Immich: aspect 1.0
        "height": 0,
        "lat": np.nan,
        "lon": np.nan,
        "city": None,
        "state": None,
        "country": None,
        "make": None,
        "model": None,
        "caption": "A blurred, dark photo.",
        "thumbhash": None,
        "thumb_updated": None,
    },
}
# The exact copy of asset 2: the same file, uploaded a month later. Newer createdAt, so asset 2 wins.
_ASSETS[4] = {**_ASSETS[2], "created_at": _us(2024, 4, 10)}

# Faces as (asset, person, box area); the copy has the same faces as its winner.
_FACES = (
    (1, PERSON_A, 0.09),
    (2, PERSON_A, 0.12),
    (2, PERSON_UNNAMED, 0.04),
    (4, PERSON_A, 0.12),
    (4, PERSON_UNNAMED, 0.04),
)
_PEOPLE = ((PERSON_UNNAMED, None), (PERSON_A, "Person A"))


#: Defaults of :func:`make_extract` for a field an asset dict leaves out: an ordinary photo with nothing known.
DEFAULTS: dict[str, Any] = {
    "video": False,
    "favourite": False,
    "archived": False,
    "duplicate": False,
    "local_time": 0,
    "created_at": 0,
    "file_size": -1,
    "width": 0,
    "height": 0,
    "lat": np.nan,
    "lon": np.nan,
    "city": None,
    "state": None,
    "country": None,
    "make": None,
    "model": None,
    "caption": None,
    "thumbhash": None,
    "thumb_updated": None,
}


def make_extract(
    assets: Sequence[Mapping[str, Any]],
    faces: Sequence[tuple[int, str, float]] = (),
    people: Sequence[tuple[str, str | None]] = (),
    *,
    waiting: int = 0,
) -> Extract:
    """A valid Extract with one row per asset dict, in the given order.

    Each dict needs ``uuid`` (an int, see :func:`uuid_bytes`); ``embedding`` defaults to the basis vector of the row
    (modulo 1024; ``None`` gives a zero vector), every other field to :data:`DEFAULTS`, so rows are no copies of each
    other unless a test says so. ``faces`` are (row, person key, area); ``people`` are (key,
    name), in Extract order.
    """
    rows = [{**DEFAULTS, **a} for a in assets]
    keys = [k for k, _ in people]

    def col(name: str, dtype: type) -> np.ndarray:
        return np.array([r[name] for r in rows], dtype=dtype).reshape(len(rows))

    embedding = np.zeros((len(rows), EMBEDDING_DIM), dtype=np.float32)
    for i, r in enumerate(rows):
        if "embedding" not in r:
            embedding[i] = unit(i % EMBEDDING_DIM)
        elif r["embedding"] is not None:  # None keeps the zero row untouched: cheap for very large test extracts
            embedding[i] = r["embedding"]
    out = Extract(
        ids=np.array([np.frombuffer(uuid_bytes(r["uuid"]), dtype=np.uint8) for r in rows], dtype=np.uint8).reshape(
            len(rows), 16
        ),
        embedding=embedding,
        video=col("video", np.bool_),
        favourite=col("favourite", np.bool_),
        archived=col("archived", np.bool_),
        duplicate=col("duplicate", np.bool_),
        local_time=col("local_time", np.int64),
        created_at=col("created_at", np.int64),
        file_size=col("file_size", np.int64),
        width=col("width", np.int32),
        height=col("height", np.int32),
        lat=col("lat", np.float64),
        lon=col("lon", np.float64),
        city=[r["city"] for r in rows],
        state=[r["state"] for r in rows],
        country=[r["country"] for r in rows],
        make=[r["make"] for r in rows],
        model=[r["model"] for r in rows],
        caption=[r["caption"] for r in rows],
        thumbhash=[r["thumbhash"] for r in rows],
        thumb_path=[None if r["thumb_updated"] is None else "/thumbs/example-thumbnail.webp" for r in rows],
        thumb_updated=[r["thumb_updated"] for r in rows],
        face_asset=np.array([row for row, _, _ in faces], dtype=np.int32),
        face_person=np.array([keys.index(p) for _, p, _ in faces], dtype=np.int32),
        face_area=np.array([area for _, _, area in faces], dtype=np.float64),
        person_keys=keys,
        person_names=[name for _, name in people],
        waiting=waiting,
        signature="test",
    )
    out.validate()
    return out


def worked_example() -> Extract:
    """The §14 example as an Extract (four rows, valid)."""
    row_of = {u: i for i, u in enumerate(ROW_ORDER)}
    return make_extract(
        [{"uuid": u, **_ASSETS[u]} for u in ROW_ORDER],
        [(row_of[a], p, area) for a, p, area in _FACES],
        _PEOPLE,
        waiting=1,
    )

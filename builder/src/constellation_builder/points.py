"""The point table: an :class:`Extract` turned into one row per star, with every column the layout does not give.

:func:`build_point_table` folds exact copies (:mod:`constellation_builder.copies`), sorts the stars into the point
order of snapshot.md §1 and fills, per point and always from the winner asset:

- the ``points.bin`` columns ``lat``, ``lon``, ``aspect``, ``date``, ``thumbVersion``, ``primaryPerson``, ``city``,
  ``country``, ``camera``, ``copies`` and ``flags`` (§5). ``umap2``, ``umap3``, ``constellation`` and ``strength``
  come from the fit and are the writer's to add;
- the people CSR of ``people.bin`` (§6), the UUIDs of ``ids.bin`` (§7), the thumbhash CSR of ``thumbhash.bin`` (§8),
  the folded copies of ``copies.bin`` (§9) and the captions (§10);
- the dictionaries ``people``, ``cities``, ``countries`` and ``cameras`` (§4.3, §4.4): sorted by key, only entries a
  point uses;
- ``embedding_rows``, the :class:`Extract` row of each point, so the fit runs on stars and not on copies.

Archived stars stay in the table, with flag bit 4: the UI hides them and lays the map out again.

Errors (:class:`PointTableError`) name a dictionary or a file and a size, never a value: the values are private.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from constellation_core.snapshot import (
    FLAG_ARCHIVED,
    FLAG_DUPLICATE,
    FLAG_FAVOURITE,
    FLAG_GPS,
    FLAG_VIDEO,
    MAX_COPIES,
    MAX_ENTRIES,
    MAX_NAME,
    MAX_UINT32,
    NONE,
    camera_key,
    camera_name,
    city_key,
    country_key,
    thumb_version,
)

from constellation_builder.copies import winners
from constellation_builder.extract import Extract

_DAY_US = 86_400 * 1_000_000


class PointTableError(ValueError):
    """The extract cannot become a format 1 snapshot (snapshot.md §12). Names the dictionary or file, never a value."""


@dataclass(eq=False)
class PointTable:
    """One row per point (``n`` rows) in point order, plus the folded copies and the dictionaries.

    Dictionary entries are ``{"key": str, "name": str | None}``, as the manifest writes them (snapshot.md §4.3).
    """

    # --- one row per point -------------------------------------------------------------------------------------------
    ids: np.ndarray  #: (n, 16) uint8, the winner's UUID (snapshot.md §7)
    embedding_rows: np.ndarray  #: (n,) int64, the Extract row of the winner: the fit's input row of each point
    lat: np.ndarray  #: (n,) float32, NaN for no GPS
    lon: np.ndarray  #: (n,) float32, NaN for no GPS
    aspect: np.ndarray  #: (n,) float32, 1.0 when unknown
    date: np.ndarray  #: (n,) int32, days since 1970-01-01, non-decreasing
    thumb_version: np.ndarray  #: (n,) uint32, 0 = no thumbnail row
    primary_person: np.ndarray  #: (n,) uint16, index into ``people`` or ``NONE``
    city: np.ndarray  #: (n,) uint16, index into ``cities`` or ``NONE``
    country: np.ndarray  #: (n,) uint16, index into ``countries`` or ``NONE``
    camera: np.ndarray  #: (n,) uint16, index into ``cameras`` or ``NONE``
    copies: np.ndarray  #: (n,) uint8, ``min(255, 1 + folded copies)``
    flags: np.ndarray  #: (n,) uint8, snapshot.md §5 bits 0-4
    people_offsets: np.ndarray  #: (n + 1,) uint32, CSR offsets of ``people.bin``
    people_indices: np.ndarray  #: (m,) uint16, indices into ``people``, largest face first per point
    thumbhash_offsets: np.ndarray  #: (n + 1,) uint32, CSR offsets of ``thumbhash.bin``
    thumbhash_bytes: np.ndarray  #: (t,) uint8
    captions: list[str | None]  #: trimmed, ``None`` instead of empty
    # --- one row per folded copy -------------------------------------------------------------------------------------
    folded: np.ndarray  #: (f, 16) uint8, the folded asset's UUID, ascending by bytes
    folded_winner: np.ndarray  #: (f,) uint32, the point index that carries it
    # --- dictionaries ------------------------------------------------------------------------------------------------
    people: list[dict[str, str | None]]
    cities: list[dict[str, str | None]]
    countries: list[dict[str, str | None]]
    cameras: list[dict[str, str | None]]

    @property
    def n(self) -> int:
        return int(self.ids.shape[0])


def build_point_table(extract: Extract) -> PointTable:
    """The point table of one build. Raises :class:`PointTableError` when a format 1 limit is exceeded."""
    extract.validate()
    carrier = winners(extract)
    star_rows = np.flatnonzero(carrier == np.arange(extract.n))

    # Point order (§1): local time, then the 16 UUID bytes. np.lexsort's last key is the primary one.
    ids = extract.ids[star_rows]
    order = np.lexsort((*(ids[:, k] for k in range(15, -1, -1)), extract.local_time[star_rows]))
    rows = star_rows[order]
    n = rows.size
    point_of_row = np.full(extract.n, -1, dtype=np.int64)
    point_of_row[rows] = np.arange(n)

    lat, lon, gps = _gps(extract.lat[rows], extract.lon[rows])
    folded, folded_winner, copies = _copies(extract, carrier, point_of_row, n)
    people, people_offsets, people_indices, primary = _people(extract, point_of_row, n)
    cities, city = _dictionary(
        "cities",
        [_key_name(city_key(extract.country[r], extract.state[r], extract.city[r]), extract.city[r]) for r in rows],
    )
    countries, country = _dictionary(
        "countries", [_key_name(country_key(extract.country[r]), extract.country[r]) for r in rows]
    )
    cameras, camera = _dictionary(
        "cameras",
        [
            _key_name(camera_key(extract.make[r], extract.model[r]), camera_name(extract.make[r], extract.model[r]))
            for r in rows
        ],
    )
    thumbhash_offsets, thumbhash_bytes = _csr_bytes([extract.thumbhash[r] for r in rows])

    flags = (
        np.where(extract.video[rows], FLAG_VIDEO, 0)
        | np.where(extract.favourite[rows], FLAG_FAVOURITE, 0)
        | np.where(gps, FLAG_GPS, 0)
        | np.where(extract.duplicate[rows], FLAG_DUPLICATE, 0)
        | np.where(extract.archived[rows], FLAG_ARCHIVED, 0)
    ).astype(np.uint8)

    return PointTable(
        ids=np.ascontiguousarray(extract.ids[rows]),
        embedding_rows=rows.astype(np.int64),
        lat=lat,
        lon=lon,
        aspect=_aspect(extract.width[rows], extract.height[rows]),
        # Floor division, so a photo from before 1970 lands on its own day and not the next one.
        date=np.floor_divide(extract.local_time[rows], _DAY_US).astype(np.int32),
        thumb_version=np.array(
            [0 if extract.thumb_updated[r] is None else thumb_version(extract.thumb_updated[r]) for r in rows],
            dtype=np.uint32,
        ),
        primary_person=primary,
        city=city,
        country=country,
        camera=camera,
        copies=copies,
        flags=flags,
        people_offsets=people_offsets,
        people_indices=people_indices,
        thumbhash_offsets=thumbhash_offsets,
        thumbhash_bytes=thumbhash_bytes,
        captions=[_text(extract.caption[r]) for r in rows],
        folded=folded,
        folded_winner=folded_winner,
        people=people,
        cities=cities,
        countries=countries,
        cameras=cameras,
    )


# ---------------------------------------------------------------------------------------------------------------------


def _text(s: str | None) -> str | None:
    """§1 "Text": trimmed, empty → None."""
    if s is None:
        return None
    return s.strip() or None


def _name(s: str | None) -> str | None:
    """A dictionary name: trimmed, empty → None, cut at 200 code points (§12)."""
    t = _text(s)
    # Trim again after the cut: the cut can end on white space, and a name must stay trimmed (§1 "Text").
    return None if t is None else t[:MAX_NAME].rstrip()


def _key_name(key: str, name: str | None) -> tuple[str, str | None] | None:
    """A point's dictionary entry, or None for "none". An empty name means none (§4.4: city, country, camera)."""
    name = _name(name)
    return None if name is None else (key, name)


def _check_size(dictionary: str, size: int) -> None:
    if size > MAX_ENTRIES:
        # §12: fail before writing anything, so `current` keeps the last good version.
        raise PointTableError(
            f"dictionary {dictionary} has {size} entries, more than the {MAX_ENTRIES} a uint16 column can index"
        )


def _dictionary(
    dictionary: str, per_point: list[tuple[str, str | None] | None]
) -> tuple[list[dict[str, str | None]], np.ndarray]:
    """Entries sorted by key (only used ones) and each point's index (``NONE`` for none).

    Two points with one key and different raw names (possible only through NFC normalisation) give the entry the name
    of the first such point in point order.
    """
    names: dict[str, str | None] = {}
    for entry in per_point:
        if entry is not None and entry[0] not in names:
            names[entry[0]] = entry[1]
    keys = sorted(names)  # all keys are ASCII, so code point order is byte order (§4.3)
    _check_size(dictionary, len(keys))
    index = {k: i for i, k in enumerate(keys)}
    column = np.array([NONE if e is None else index[e[0]] for e in per_point], dtype=np.uint16)
    return [{"key": k, "name": names[k]} for k in keys], column


def _gps(lat64: np.ndarray, lon64: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """§5 ``lat``/``lon``: both NaN when either is NULL, both are exactly 0, or either is out of range.

    The rules run on the float32 values that get written, so a coordinate that only rounds to 0 or to the range limit
    in float32 still satisfies check rule 8 (§13.2).
    """
    with np.errstate(invalid="ignore", over="ignore"):
        lat = lat64.astype(np.float32)
        lon = lon64.astype(np.float32)
        in_range = np.isfinite(lat) & np.isfinite(lon) & (np.abs(lat) <= 90) & (np.abs(lon) <= 180)
        ok = in_range & ~((lat == 0) & (lon == 0))
    # Assigning np.nan writes the quiet NaN 0x7FC00000 (§1), whatever NaN payload the input had.
    lat[~ok] = np.nan
    lon[~ok] = np.nan
    return lat, lon, ok


def _aspect(width: np.ndarray, height: np.ndarray) -> np.ndarray:
    """§5 ``aspect``: width / height, 1.0 when either is unknown (0 in the Extract) or not positive."""
    known = (width > 0) & (height > 0)
    out = np.ones(width.shape, dtype=np.float64)
    out[known] = width[known] / height[known]
    return out.astype(np.float32)


def _copies(
    extract: Extract, carrier: np.ndarray, point_of_row: np.ndarray, n: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``copies.bin`` (folded UUIDs ascending by bytes, their winner's point) and the ``copies`` column (§5, §9)."""
    folded_rows = np.flatnonzero(carrier != np.arange(extract.n))
    folded_ids = extract.ids[folded_rows]
    order = np.lexsort(tuple(folded_ids[:, k] for k in range(15, -1, -1)))
    folded_rows = folded_rows[order]
    winner = point_of_row[carrier[folded_rows]]
    per_point = np.bincount(winner, minlength=n)
    copies = np.minimum(MAX_COPIES, 1 + per_point).astype(np.uint8)
    return np.ascontiguousarray(extract.ids[folded_rows]), winner.astype(np.uint32), copies


def _people(
    extract: Extract, point_of_row: np.ndarray, n: int
) -> tuple[list[dict[str, str | None]], np.ndarray, np.ndarray, np.ndarray]:
    """The ``people`` dictionary, the ``people.bin`` CSR and ``primaryPerson`` (§6).

    Only faces of winners count: a folded copy is the same photo, and its faces are already on the winner.
    """
    point = point_of_row[extract.face_asset]
    keep = point >= 0
    point = point[keep]
    person = extract.face_person[keep].astype(np.int64)
    area = extract.face_area[keep]

    used = np.unique(person)
    keys = [extract.person_keys[p] for p in used]
    by_key = sorted(range(used.size), key=lambda i: keys[i])
    _check_size("people", used.size)
    index_of_person = np.full(extract.n_people, -1, dtype=np.int64)
    index_of_person[used[by_key]] = np.arange(used.size)
    people = [{"key": keys[i], "name": _name(extract.person_names[used[i]])} for i in by_key]
    named = np.array([e["name"] is not None for e in people], dtype=bool)

    # One (point, person) pair per person on a point, with the person's largest face.
    index = index_of_person[person]
    order = np.lexsort((-area, index, point))
    point, index, area = point[order], index[order], area[order]
    first = np.r_[True, (point[1:] != point[:-1]) | (index[1:] != index[:-1])] if point.size else np.zeros(0, bool)
    point, index, area = point[first], index[first], area[first]
    # Within a point: largest face first, ties by key. Dictionary index order is key order, so the index breaks ties.
    order = np.lexsort((index, -area, point))
    point, index = point[order], index[order]

    if index.size > MAX_UINT32:
        raise PointTableError(f"people.bin has {index.size} entries, more than a uint32 offset can address")
    offsets = np.zeros(n + 1, dtype=np.uint32)
    offsets[1:] = np.cumsum(np.bincount(point, minlength=n))

    primary = np.full(n, NONE, dtype=np.uint16)
    has_people = offsets[1:] > offsets[:-1]
    primary[has_people] = index[offsets[:-1][has_people]]
    # The first named person in that order, where the point has one. np.unique returns each point's first position.
    named_pos = np.flatnonzero(named[index]) if index.size else np.zeros(0, np.int64)
    with_name, first_named = np.unique(point[named_pos], return_index=True)
    primary[with_name] = index[named_pos[first_named]]
    return people, offsets, index.astype(np.uint16), primary


def _csr_bytes(values: list[bytes | None]) -> tuple[np.ndarray, np.ndarray]:
    """§8: offsets and concatenated bytes; None and b"" are both an empty range."""
    lengths = np.array([0 if v is None else len(v) for v in values], dtype=np.int64)
    total = int(lengths.sum())
    if total > MAX_UINT32:
        raise PointTableError(f"thumbhash.bin has {total} bytes, more than a uint32 offset can address")
    offsets = np.zeros(len(values) + 1, dtype=np.uint32)
    offsets[1:] = np.cumsum(lengths)
    data = np.frombuffer(b"".join(v for v in values if v), dtype=np.uint8).copy()
    return offsets, data

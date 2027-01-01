"""The input of one build: every asset that becomes a star candidate, column-wise.

The database source fills an :class:`Extract`; the rest of the builder only reads one. Tests fill it from the
seeded generator in :mod:`constellation_builder.synthetic` instead, so no builder test needs Immich.

What is already true of the rows (the source's job):

- every asset passes the asset filter and has a ``smart_search`` embedding;
- stacks are reduced to their primary asset;
- faces are only the counted ones (visible, not deleted, person not hidden), and ``person_*`` lists only the people
  those faces belong to.

What is *not* done yet (later steps, snapshot.md §4.4, §5, §9): exact copies are still separate rows, texts are not
trimmed, GPS is as Immich stores it (0/0 and out-of-range values included), and rows are in no particular order.

``validate()`` names the field that is wrong but never a value: the values are somebody's private data, and an error
message ends up in a log.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Self

import numpy as np

#: The embedding width everything was first built for, and still the width of a saved fit that records none. It is
#: the synthetic library's default too. A build takes its width from the database column, never from here.
EMBEDDING_DIM = 1024

#: Per-row numpy columns: name → (dtype, shape after the row axis; ``None`` = any length, the same for every row).
ROW_ARRAYS: dict[str, tuple[np.dtype[Any], tuple[int | None, ...]]] = {
    "ids": (np.dtype(np.uint8), (16,)),
    "embedding": (np.dtype(np.float32), (None,)),
    "video": (np.dtype(np.bool_), ()),
    "favourite": (np.dtype(np.bool_), ()),
    "archived": (np.dtype(np.bool_), ()),
    "duplicate": (np.dtype(np.bool_), ()),
    "local_time": (np.dtype(np.int64), ()),
    "created_at": (np.dtype(np.int64), ()),
    "file_size": (np.dtype(np.int64), ()),
    "width": (np.dtype(np.int32), ()),
    "height": (np.dtype(np.int32), ()),
    "lat": (np.dtype(np.float64), ()),
    "lon": (np.dtype(np.float64), ()),
}
#: Per-row lists of ``str | None``.
ROW_TEXTS = ("city", "state", "country", "make", "model", "caption", "thumb_path", "thumb_updated")
#: Per-row lists of ``bytes | None``.
ROW_BYTES = ("thumbhash",)
#: Per-face numpy columns (one row per counted face).
FACE_ARRAYS: dict[str, np.dtype[Any]] = {
    "face_asset": np.dtype(np.int32),
    "face_person": np.dtype(np.int32),
    "face_area": np.dtype(np.float64),
}


class ExtractError(ValueError):
    """An :class:`Extract` that breaks its contract. The message names the field, never a value."""


@dataclass(eq=False)
class Extract:
    """One build's input, one row per asset (``n`` rows), plus the counted faces and their people.

    Times are µs since 1970-01-01. ``local_time`` is ``asset."localDateTime"`` read as UTC (Immich stores the local
    wall-clock time that way), or ``asset."fileCreatedAt"`` when it is NULL; the point order and the ``date`` column
    come from it (snapshot.md §1, §5). ``created_at`` is ``asset."createdAt"`` (the exact-copy winner rule).
    """

    # --- one row per asset -------------------------------------------------------------------------------------------
    ids: np.ndarray  #: (n, 16) uint8, the asset UUID in RFC 9562 byte order (snapshot.md §7)
    embedding: np.ndarray  #: (n, width) float32, ``smart_search.embedding``
    video: np.ndarray  #: (n,) bool, ``asset.type = 'VIDEO'``
    favourite: np.ndarray  #: (n,) bool, ``asset."isFavorite"``
    archived: np.ndarray  #: (n,) bool, ``asset.visibility = 'archive'``
    duplicate: np.ndarray  #: (n,) bool, ``asset."duplicateId" IS NOT NULL``
    local_time: np.ndarray  #: (n,) int64 µs, see the class docstring
    created_at: np.ndarray  #: (n,) int64 µs, ``asset."createdAt"``
    file_size: np.ndarray  #: (n,) int64, ``asset_exif."fileSizeInByte"``, -1 when NULL
    width: np.ndarray  #: (n,) int32, ``asset.width``, 0 when NULL
    height: np.ndarray  #: (n,) int32, ``asset.height``, 0 when NULL
    lat: np.ndarray  #: (n,) float64, ``asset_exif.latitude``, NaN when NULL
    lon: np.ndarray  #: (n,) float64, ``asset_exif.longitude``, NaN when NULL
    city: list[str | None]  #: ``asset_exif.city``, untrimmed
    state: list[str | None]  #: ``asset_exif.state``, untrimmed
    country: list[str | None]  #: ``asset_exif.country``, untrimmed
    make: list[str | None]  #: ``asset_exif.make``, untrimmed
    model: list[str | None]  #: ``asset_exif.model``, untrimmed
    caption: list[str | None]  #: ``asset_exif.description``, untrimmed
    thumbhash: list[bytes | None]  #: ``asset.thumbhash``
    thumb_path: list[str | None]  #: the thumbnail row's ``path`` (``None``: no thumbnail row)
    thumb_updated: list[str | None]  #: its ``"updatedAt"`` as snapshot.md §5 text (``None``: no thumbnail row)
    # --- one row per counted face ------------------------------------------------------------------------------------
    face_asset: np.ndarray  #: (f,) int32, the row of the face's asset
    face_person: np.ndarray  #: (f,) int32, index into ``person_keys``
    face_area: np.ndarray  #: (f,) float64, bounding-box area (snapshot.md §6)
    # --- one row per person ------------------------------------------------------------------------------------------
    person_keys: list[str]  #: ``p:<ownerId>:<personGroupId>`` (snapshot.md §4.4)
    person_names: list[str | None]  #: ``person.name``, untrimmed
    # --- whole build -------------------------------------------------------------------------------------------------
    waiting: int  #: visible assets without an embedding yet (snapshot.md §4.1 ``counts.waiting``)
    signature: str  #: change signature; opaque here

    #: Extra per-row fields a subclass adds (arrays or lists); :meth:`take` subsets them too.
    EXTRA_ROW_FIELDS: ClassVar[tuple[str, ...]] = ()

    @property
    def n(self) -> int:
        return int(self.ids.shape[0])

    @property
    def embedding_width(self) -> int:
        """Numbers per embedding: the width of Immich's column, which follows from the model chosen there."""
        return int(self.embedding.shape[1])

    @property
    def n_faces(self) -> int:
        return int(self.face_asset.shape[0])

    @property
    def n_people(self) -> int:
        return len(self.person_keys)

    # -----------------------------------------------------------------------------------------------------------------

    def validate(self) -> None:
        """Check shapes, dtypes, lengths and index ranges. Raises :class:`ExtractError` naming the field."""
        ids = _array(self.ids, "ids")
        if ids.ndim != 2:
            raise ExtractError("ids: expected 2 dimensions (n, 16)")
        n = int(ids.shape[0])
        for name, (dtype, tail) in ROW_ARRAYS.items():
            _check_array(getattr(self, name), name, dtype, (n, *tail))
        for name in ROW_TEXTS:
            _check_list(getattr(self, name), name, n, str)
        for name in ROW_BYTES:
            _check_list(getattr(self, name), name, n, bytes)

        if len({row.tobytes() for row in ids}) != n:
            raise ExtractError("ids: not unique")
        if not np.isfinite(self.embedding).all():
            raise ExtractError("embedding: not finite")
        if (self.file_size < -1).any():
            raise ExtractError("file_size: below -1")
        for name in ("width", "height"):
            if (getattr(self, name) < 0).any():
                raise ExtractError(f"{name}: negative")
        if any((p is None) != (u is None) for p, u in zip(self.thumb_path, self.thumb_updated, strict=True)):
            raise ExtractError("thumb_path, thumb_updated: one is None without the other")

        f = None
        for name, dtype in FACE_ARRAYS.items():
            arr = _array(getattr(self, name), name)
            f = int(arr.shape[0]) if f is None else f
            _check_array(arr, name, dtype, (f,))
        people = len(_check_list(self.person_keys, "person_keys", None, str, nullable=False))
        _check_list(self.person_names, "person_names", people, str)
        if len(set(self.person_keys)) != people:
            raise ExtractError("person_keys: not unique")
        if not all(key.startswith("p:") for key in self.person_keys):
            raise ExtractError("person_keys: not of the form p:<ownerId>:<personGroupId>")
        if f and (self.face_asset.min() < 0 or self.face_asset.max() >= n):
            raise ExtractError("face_asset: index out of range")
        if f and (self.face_person.min() < 0 or self.face_person.max() >= people):
            raise ExtractError("face_person: index out of range")
        if f and not (np.isfinite(self.face_area).all() and (self.face_area >= 0).all()):
            raise ExtractError("face_area: negative or not finite")

        if not isinstance(self.waiting, int) or isinstance(self.waiting, bool) or self.waiting < 0:
            raise ExtractError("waiting: expected an int >= 0")
        if not isinstance(self.signature, str):
            raise ExtractError("signature: expected a str")
        for name in self.EXTRA_ROW_FIELDS:
            if len(getattr(self, name)) != n:
                raise ExtractError(f"{name}: expected one value per row")

    def take(self, rows: Sequence[int] | np.ndarray) -> Self:
        """A new extract of the given rows, in the given order (each row at most once).

        Faces of dropped rows go too, and so does a person left without faces (``person_keys`` lists only people with
        a counted face); the remaining people keep their relative order. Every array is a copy.
        """
        rows = np.asarray(rows, dtype=np.int64)
        if rows.ndim != 1 or (rows.size and (rows.min() < 0 or rows.max() >= self.n)):
            raise ExtractError("rows: out of range")
        if np.unique(rows).size != rows.size:
            raise ExtractError("rows: not unique")
        new_row = np.full(self.n, -1, dtype=np.int64)
        new_row[rows] = np.arange(rows.size)

        keep = new_row[self.face_asset] >= 0
        face_person = self.face_person[keep]
        used = np.zeros(self.n_people, dtype=bool)
        used[face_person] = True
        new_person = np.cumsum(used) - 1

        changes: dict[str, Any] = {}
        for name in (*ROW_ARRAYS, *ROW_TEXTS, *ROW_BYTES, *self.EXTRA_ROW_FIELDS):
            value = getattr(self, name)
            changes[name] = value[rows] if isinstance(value, np.ndarray) else [value[i] for i in rows]
        changes["face_asset"] = new_row[self.face_asset[keep]].astype(np.int32)
        changes["face_person"] = new_person[face_person].astype(np.int32)
        changes["face_area"] = self.face_area[keep].copy()
        changes["person_keys"] = [k for k, u in zip(self.person_keys, used, strict=True) if u]
        changes["person_names"] = [m for m, u in zip(self.person_names, used, strict=True) if u]
        return dataclasses.replace(self, **changes)


def _array(value: Any, name: str) -> np.ndarray:
    if not isinstance(value, np.ndarray):
        raise ExtractError(f"{name}: expected a numpy array")
    return value


def _check_array(value: Any, name: str, dtype: np.dtype[Any], shape: tuple[int | None, ...]) -> None:
    arr = _array(value, name)
    if arr.dtype != dtype:
        raise ExtractError(f"{name}: expected dtype {dtype}, got {arr.dtype}")
    if arr.ndim != len(shape) or any(
        want is not None and want != got for want, got in zip(shape, arr.shape, strict=True)
    ):
        wanted = ", ".join("any" if s is None else str(s) for s in shape)
        raise ExtractError(f"{name}: expected shape ({wanted}), got {arr.shape}")
    if 0 in arr.shape[1:]:
        raise ExtractError(f"{name}: no values per row")


def _check_list(value: Any, name: str, length: int | None, kind: type, *, nullable: bool = True) -> list[Any]:
    if not isinstance(value, list):
        raise ExtractError(f"{name}: expected a list")
    if length is not None and len(value) != length:
        raise ExtractError(f"{name}: expected {length} values, got {len(value)}")
    if not all(isinstance(v, kind) or (nullable and v is None) for v in value):
        raise ExtractError(f"{name}: expected {kind.__name__}{' or None' if nullable else ''} values")
    return value

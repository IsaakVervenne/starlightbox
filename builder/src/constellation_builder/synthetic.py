"""Seeded synthetic extracts, so every builder test runs without Immich.

Everything is made up: random UUIDs, "Person 7", "Place 3", "Country 2", generated English captions. No value comes
from a real library.

:func:`synthetic_extract` draws a library of clustered unit vectors, 1024-D unless asked otherwise (a few well
separated clusters plus about 15 % scattered points), and plants every edge case ``docs/specs/snapshot.md`` names, on
rows of its own so each one is present whatever the seed. :func:`grow` turns it into a later state of the same library
for incremental and refit tests.

Determinism: only ``numpy.random.Generator`` (PCG64) and plain arithmetic feed the values, so the same arguments give
byte-identical arrays on every platform.

The ground truth a test needs and an :class:`Extract` cannot carry (the cluster of each row, which rows were planted as
copies, which rows stand for a NULL ``localDateTime``) travels in the extra fields of :class:`SyntheticExtract`.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, Self

import numpy as np

from constellation_builder.extract import EMBEDDING_DIM, ROW_ARRAYS, ROW_BYTES, ROW_TEXTS, Extract, ExtractError

#: Fraction of rows that belong to no cluster.
SCATTER = 0.15
#: Size of the one big exact-copy group: past the 255 cap of the ``copies`` column (snapshot.md §5, §12).
BIG_COPIES = 300
#: Rows a library needs on top of the big copy group to hold every planted case.
MIN_OTHER_ROWS = 100

# One (theme, second) word pair per cluster. A theme word occurs in every caption of its cluster and in no other
# caption, so the names slice can test that c-TF-IDF finds it. None of these words is in the filler lists below.
THEMES: tuple[tuple[str, str], ...] = (
    ("beach", "wave"),
    ("mountain", "snow"),
    ("birthday", "cake"),
    ("harbour", "boat"),
    ("bicycle", "street"),
    ("cat", "sofa"),
    ("forest", "path"),
    ("pasta", "plate"),
    ("garden", "flower"),
    ("train", "platform"),
    ("lake", "swan"),
    ("museum", "painting"),
    ("concert", "stage"),
    ("market", "fruit"),
    ("castle", "tower"),
    ("football", "goal"),
)
_ADJECTIVES = ("small", "bright", "quiet", "blurred", "dark", "sunny", "wide", "old", "red", "green", "busy", "calm")
_VERBS = ("stands near", "lies beside", "rests on", "is seen behind", "waits by", "moves along", "sits under")
_SCENES = ("in the morning", "at dusk", "on a grey day", "in soft light", "during a holiday", "after the rain")
_FILLER = ("chair", "wall", "door", "road", "cloud", "lamp", "fence", "car", "bag", "cup")

# (country, state, city, lat, lon) with a synthetic place behind GPS. "Place 1" exists in two countries (the city key
# includes the country, snapshot.md §4.4), and one city is untrimmed (the point table trims).
_PLACES: tuple[tuple[str, str | None, str | None, float, float], ...] = (
    ("Country 1", "Region 1", "Place 1", 48.21, 16.37),
    ("Country 1", "Region 1", "Place 2", 48.31, 14.29),
    ("Country 1", "Region 2", "  Place 3 ", 47.07, 15.44),
    ("Country 2", "Region 3", "Place 1", 48.85, 2.35),
    ("Country 2", None, "Place 4", 43.30, 5.37),
    ("Country 3", "Region 4", "Place 5", 41.39, 2.17),
    ("Country 4", "Region 5", None, -33.87, 151.21),
    ("Country 5", "Region 6", "Place 6", 35.68, 139.69),
)
# Camera (make, model) pairs covering the naming rules of snapshot.md §4.4.
_CAMERAS: tuple[tuple[str | None, str | None], ...] = (
    ("Examplemake", "Examplemake Z5"),
    ("Acme", "ACME Shot 2"),
    ("Acme", "Shot 3"),
    ("Phonemaker", "Phone 11"),
    ("Phonemaker", "Phone 12 Pro"),
    (None, "Model Q"),
    ("Lonemake", None),
    ("  Dronecorp ", "Air 4  "),
)
_PHOTO_SIZES = ((4000, 3000), (3000, 4000), (4032, 3024), (3024, 4032), (3024, 3024), (6000, 4000), (1600, 1200))
_VIDEO_SIZES = ((1920, 1080), (1080, 1920), (3840, 2160))

_US = 1_000_000
_DAY_US = 86_400 * _US
_FIRST_DAY = 12_784  # 2005-01-01
_LAST_DAY = 20_795  # 2026-12-08


@dataclass(eq=False)
class SyntheticExtract(Extract):
    """An :class:`Extract` plus the ground truth of the generator."""

    seed: int  #: the seed of the first state
    generation: int  #: 0 for :func:`synthetic_extract`, +1 per :func:`grow`
    cluster: np.ndarray  #: (n,) int32, the cluster each row was drawn from, -1 for a scattered row
    copy_group: np.ndarray  #: (n,) int32, planted copy group (exact or cosine ≥ 0.999), -1 for none
    time_fallback: np.ndarray  #: (n,) bool, rows that stand for a NULL ``localDateTime`` (invisible in an Extract)
    themes: tuple[str, ...]  #: theme word of each cluster
    centres: np.ndarray  #: (clusters, width) float32 unit vectors

    EXTRA_ROW_FIELDS: ClassVar[tuple[str, ...]] = ("cluster", "copy_group", "time_fallback")

    @property
    def clusters(self) -> int:
        return int(self.centres.shape[0])

    def take(self, rows: Sequence[int] | np.ndarray) -> Self:
        # Extract.take copies every row field; centres is per library, so copy it here, or the conftest fixtures (one
        # take() of a cached extract per test) would share it between tests.
        out = super().take(rows)
        out.centres = self.centres.copy()
        return out

    def validate(self) -> None:
        super().validate()
        if self.centres.shape != (len(self.themes), self.embedding_width):
            raise ExtractError("centres: expected one row per theme")
        if self.cluster.size and not (self.cluster.min() >= -1 and self.cluster.max() < self.clusters):
            raise ExtractError("cluster: index out of range")


# ---------------------------------------------------------------------------------------------------------------------
# Public functions
# ---------------------------------------------------------------------------------------------------------------------


def synthetic_extract(
    seed: int,
    n: int = 2000,
    clusters: int = 8,
    *,
    big_copies: int = BIG_COPIES,
    people: int | None = None,
    width: int = EMBEDDING_DIM,
    planted: bool = True,
) -> SyntheticExtract:
    """A synthetic library of ``n`` rows in ``clusters`` clusters, with every planted edge case.

    ``width`` is the number of values per embedding. ``planted=False`` leaves out the copies and the planted cases, so
    every row is a star of its own and ``n`` can be as small as 1.

    ``big_copies`` is the size of the one big exact-copy group (default 300, past the 255 cap). ``people`` defaults to
    ``max(12, n // 50)``. Rows come in a seeded random order, like a database without ``ORDER BY``.
    """
    if seed < 0:
        raise ValueError("seed must be >= 0")
    if clusters < 1:
        raise ValueError("clusters must be >= 1")
    if width < 2:
        raise ValueError("width must be >= 2")
    if n < 1:
        raise ValueError("n must be >= 1")
    if planted and big_copies < 256:
        raise ValueError("big_copies must be > 255: the group exists to pass the cap")
    if planted and n < big_copies + MIN_OTHER_ROWS:
        raise ValueError(f"n must be >= big_copies + {MIN_OTHER_ROWS}")
    rng = np.random.default_rng([seed, 0])
    n_people = max(12, n // 50) if people is None else people
    if n_people < 6:
        raise ValueError("people must be >= 6")

    themes = tuple(_theme(k)[0] for k in range(clusters))
    shared = _unit(rng.standard_normal(width))
    centres = _centres(rng, clusters, shared)
    keys, names = _people(rng, n_people, seen=set())
    if not planted:
        return _plain(rng, n, centres, shared, themes, keys, names, seed)

    # Copy rows: the big group, the paired winner cases, one group of 3 and one near copy; plus one false candidate
    # (same file size, cosine well below 0.999), which is a row of its own and no copy.
    n_copy_rows = (big_copies - 1) + len(_PAIR_CASES) + 2 + 1 + 1
    m = n - n_copy_rows
    labels = _labels(rng, m, clusters)
    seen: set[bytes] = set()
    cols, faces = _rows(rng, labels, centres, shared, themes, names, seen, file_size_base=200_000)

    # Nine cluster members are copy sources; the planted cases go to other rows, members and scattered alike.
    order = rng.permutation(m)
    sources = order[labels[order] >= 0][:9]
    if sources.size < 9:
        raise ValueError("too few cluster members for the planted copies")
    rest = order[~np.isin(order, sources)]
    fallback = np.zeros(m, dtype=bool)
    faces = _plant_cases(rng, cols, faces, fallback, rest)

    src = _copy_sources_per_row(sources, big_copies)
    copy_cols, groups = _copies(rng, cols, src, big_copies, seen)
    source_group = np.full(m, -1, dtype=np.int32)
    source_group[src[groups >= 0]] = groups[groups >= 0]
    cols = _concat(cols, copy_cols)
    cols["copy_group"] = np.concatenate([source_group, groups])
    cols["cluster"] = np.concatenate([labels, labels[src]]).astype(np.int32)
    cols["time_fallback"] = np.concatenate([fallback, np.zeros(src.size, dtype=bool)])

    out = _assemble(
        cols, faces, keys, names, seed=seed, generation=0, themes=themes, centres=centres, waiting=_waiting(rng)
    )
    # A database returns rows in no particular order; take() also drops people without a counted face.
    out = out.take(rng.permutation(out.n))
    out.validate()
    return out


def _plain(
    rng: np.random.Generator,
    n: int,
    centres: np.ndarray,
    shared: np.ndarray,
    themes: tuple[str, ...],
    keys: list[str],
    names: list[str | None],
    seed: int,
) -> SyntheticExtract:
    """:func:`synthetic_extract` without copies and planted cases."""
    labels = _labels(rng, n, len(themes))
    cols, faces = _rows(rng, labels, centres, shared, themes, names, set(), file_size_base=200_000)
    cols["cluster"] = labels
    cols["copy_group"] = np.full(n, -1, dtype=np.int32)
    cols["time_fallback"] = np.zeros(n, dtype=bool)
    out = _assemble(
        cols, faces, keys, names, seed=seed, generation=0, themes=themes, centres=centres, waiting=_waiting(rng)
    )
    out = out.take(np.arange(out.n))  # drops people without a counted face
    out.validate()
    return out


def grow(extract: SyntheticExtract, added: int, removed: int, seed: int, *, new_clusters: int = 0) -> SyntheticExtract:
    """A later state of the same library: ``removed`` rows gone, ``added`` new rows.

    The kept rows come first, in their old order and with all their values (ids included); the new rows follow. New
    rows are drawn from the existing clusters and, with ``new_clusters``, from that many new ones (half of the new rows
    then go to the new clusters). With ``added >= 2`` one new row is an exact copy of a kept row, the case of a
    re-uploaded photo. Faces of new rows use the existing people plus one new person.
    """
    if seed < 0:
        raise ValueError("seed must be >= 0")
    if not 0 <= removed <= extract.n or added < 0 or new_clusters < 0:
        raise ValueError("added, removed and new_clusters must be >= 0, removed <= n")
    rng = np.random.default_rng([extract.seed, extract.generation + 1, seed])
    kept = np.sort(rng.choice(extract.n, size=extract.n - removed, replace=False))
    old = extract.take(kept)

    shared = _unit(extract.centres.astype(np.float64).mean(axis=0))
    k0 = extract.clusters
    centres = np.concatenate([extract.centres, _centres(rng, new_clusters, shared)])
    themes = extract.themes + tuple(_theme(k)[0] for k in range(k0, k0 + new_clusters))

    seen = {row.tobytes() for row in extract.ids}  # removed ids are never reused either
    keys = list(old.person_keys)
    names = list(old.person_names)
    new_keys, new_names = _people(rng, 1, seen=set(keys), start=len(keys))
    keys += new_keys
    names += new_names

    # The re-upload copies a row with a known file size: an unknown size is never a copy, so a copy of a
    # -1 row would be planted truth that the copy rule can never find.
    sized = np.flatnonzero(old.file_size >= 0)
    n_copy = 1 if added >= 2 and sized.size else 0
    fresh = added - n_copy
    if new_clusters:
        labels = np.where(
            rng.random(fresh) < 0.5, rng.integers(k0, k0 + new_clusters, fresh), _labels(rng, fresh, k0)
        ).astype(np.int32)
    else:
        labels = _labels(rng, fresh, k0)
    size_base = int(extract.file_size.max(initial=0)) + 4096
    cols, faces = _rows(rng, labels, centres, shared, themes, names, seen, file_size_base=size_base)
    cols["cluster"] = labels
    cols["copy_group"] = np.full(fresh, -1, dtype=np.int32)
    cols["time_fallback"] = np.zeros(fresh, dtype=bool)

    if n_copy:
        source = int(sized[rng.integers(sized.size)])
        copy = {name: _pick(getattr(old, name), [source]) for name in (*_ALL_ROW_FIELDS, *old.EXTRA_ROW_FIELDS)}
        copy["ids"] = _new_ids(rng, 1, seen)
        copy["created_at"] = copy["created_at"] + 30 * _DAY_US
        copy["thumb_path"], copy["thumb_updated"] = _thumb_fields(copy["ids"], copy["created_at"])
        group = int(max(int(old.copy_group.max()), -1)) + 1
        if old.copy_group[source] < 0:
            old.copy_group[source] = group
        copy["copy_group"] = old.copy_group[[source]].copy()
        cols = _concat(cols, copy)

    fields = (*_ALL_ROW_FIELDS, *old.EXTRA_ROW_FIELDS)
    merged = _concat({name: getattr(old, name) for name in fields}, cols)
    faces_all = (
        np.concatenate([old.face_asset, faces[0] + old.n]).astype(np.int32),
        np.concatenate([old.face_person, faces[1]]).astype(np.int32),
        np.concatenate([old.face_area, faces[2]]),
    )
    out = _assemble(
        merged,
        faces_all,
        keys,
        names,
        seed=extract.seed,
        generation=extract.generation + 1,
        themes=themes,
        centres=centres,
        waiting=_waiting(rng),
    )
    out = out.take(np.arange(out.n))  # drops the new person when no new face uses it
    out.validate()
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Drawing rows
# ---------------------------------------------------------------------------------------------------------------------

_ALL_ROW_FIELDS = (*ROW_ARRAYS, *ROW_TEXTS, *ROW_BYTES)


def _theme(k: int) -> tuple[str, str]:
    return THEMES[k] if k < len(THEMES) else (f"theme{k}", f"motif{k}")


def _unit(x: np.ndarray) -> np.ndarray:
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


def _centres(rng: np.random.Generator, k: int, shared: np.ndarray) -> np.ndarray:
    # A shared component gives clusters a small positive cosine to each other, as real CLIP embeddings have; random
    # high-dimensional directions alone would be almost exactly orthogonal.
    return _unit(_unit(rng.standard_normal((k, shared.size))) + 0.4 * shared).astype(np.float32)


def _labels(rng: np.random.Generator, m: int, clusters: int) -> np.ndarray:
    # Cluster sizes follow the weights exactly (no multinomial draw) and the weights span at most 1.75x, so the smallest
    # of 8 clusters in a 2,000-row library keeps more than the min_cluster_size of 100 stars and the production
    # fit can find every cluster. A 0.6-1.6 multinomial left seed 45 with an 84-star cluster.
    weights = rng.uniform(0.8, 1.4, clusters)
    scattered = rng.random(m) < SCATTER
    members = int(m - scattered.sum())
    counts = np.floor(members * weights / weights.sum()).astype(np.int64)
    counts[: members - int(counts.sum())] += 1
    labels = np.full(m, -1, dtype=np.int32)
    labels[~scattered] = rng.permutation(np.repeat(np.arange(clusters, dtype=np.int32), counts))
    return labels


def _embed(rng: np.random.Generator, labels: np.ndarray, centres: np.ndarray, shared: np.ndarray) -> np.ndarray:
    m = labels.size
    noise = _unit(rng.standard_normal((m, shared.size)))
    # Spread per cluster between 0.5 and 0.75: a member's cosine to its centre is then about 0.8 to 0.9.
    spread = rng.uniform(0.5, 0.75, max(centres.shape[0], 1))
    inside = labels >= 0
    out = np.empty((m, shared.size), dtype=np.float64)
    out[inside] = centres[labels[inside]] + spread[labels[inside], None] * noise[inside]
    out[~inside] = noise[~inside] + 0.4 * shared
    return _unit(out).astype(np.float32)


def _new_ids(rng: np.random.Generator, count: int, seen: set[bytes]) -> np.ndarray:
    out = np.empty((count, 16), dtype=np.uint8)
    for i in range(count):
        while True:
            raw = bytearray(rng.bytes(16))
            raw[6] = (raw[6] & 0x0F) | 0x40  # version 4
            raw[8] = (raw[8] & 0x3F) | 0x80  # RFC 9562 variant
            if bytes(raw) not in seen:
                break
        seen.add(bytes(raw))
        out[i] = np.frombuffer(bytes(raw), dtype=np.uint8)
    return out


def _uuid_text(raw: bytes) -> str:
    h = raw.hex()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def _people(rng: np.random.Generator, count: int, seen: set[str], start: int = 0) -> tuple[list[str], list[str | None]]:
    """``count`` people with synthetic keys; about a quarter unnamed. A first library (``start == 0``) fixes the six
    people the planted faces use (:data:`_P_NAMED` …): two named, two unnamed, one with an untrimmed name and one whose
    name is white space only (unnamed once trimmed)."""
    owners = [_uuid_text(rng.bytes(16)) for _ in range(2)]
    keys: list[str] = []
    names: list[str | None] = []
    for i in range(count):
        while True:
            key = f"p:{owners[i % 2]}:{_uuid_text(rng.bytes(16))}"
            if key not in seen:
                break
        seen.add(key)
        keys.append(key)
        j = start + i
        if start == 0 and j in _FIXED_NAMES:
            names.append(_FIXED_NAMES[j])
        else:
            names.append(None if rng.random() < 0.25 else f"Person {j + 1}")
    return keys, names


def _caption(rng: np.random.Generator, label: int, themes: tuple[str, ...]) -> str:
    adj = _ADJECTIVES[rng.integers(len(_ADJECTIVES))]
    verb = _VERBS[rng.integers(len(_VERBS))]
    scene = _SCENES[rng.integers(len(_SCENES))]
    filler = _FILLER[rng.integers(len(_FILLER))]
    if label < 0:
        return f"A {adj} {filler} {verb} a {_FILLER[rng.integers(len(_FILLER))]} {scene}."
    theme, second = themes[label], _theme(label)[1]
    other = second if rng.random() < 0.5 else filler
    return f"A {adj} {theme} {verb} a {other} {scene}."


def _thumb_fields(ids: np.ndarray, created_at: np.ndarray) -> tuple[list[str | None], list[str | None]]:
    paths: list[str | None] = []
    updated: list[str | None] = []
    for raw, t in zip(ids, created_at, strict=True):
        h = _uuid_text(raw.tobytes())
        paths.append(f"/data/thumbs/00000000-0000-4000-8000-000000000001/{h[:2]}/{h[2:4]}/{h}-thumbnail.webp")
        stamp = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=int(t) + 90 * _US)
        updated.append(stamp.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
    return paths, updated


def _rows(
    rng: np.random.Generator,
    labels: np.ndarray,
    centres: np.ndarray,
    shared: np.ndarray,
    themes: tuple[str, ...],
    names: list[str | None],
    seen: set[bytes],
    *,
    file_size_base: int,
) -> tuple[dict[str, Any], tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Columns of ``labels.size`` ordinary rows, and their faces as (row, person, area)."""
    m = labels.size
    cols: dict[str, Any] = {"ids": _new_ids(rng, m, seen), "embedding": _embed(rng, labels, centres, shared)}
    cols["video"] = rng.random(m) < 0.08
    cols["favourite"] = rng.random(m) < 0.05
    cols["archived"] = rng.random(m) < 0.03
    cols["duplicate"] = rng.random(m) < 0.06

    # Photos come in events: a few hundred days, each with many photos at random times of day.
    events = rng.integers(_FIRST_DAY, _LAST_DAY, max(m // 6, 1))
    cols["local_time"] = events[rng.integers(events.size, size=m)] * _DAY_US + rng.integers(0, _DAY_US, m)
    cols["created_at"] = cols["local_time"] + rng.integers(3_600 * _US, 400 * _DAY_US, m)
    # Unique by construction (a distinct multiple of 4096 each), so only planted rows share a size.
    cols["file_size"] = file_size_base + rng.permutation(m).astype(np.int64) * 4096 + rng.integers(0, 4096, m)

    photo = np.array(_PHOTO_SIZES, dtype=np.int32)[rng.integers(len(_PHOTO_SIZES), size=m)]
    video = np.array(_VIDEO_SIZES, dtype=np.int32)[rng.integers(len(_VIDEO_SIZES), size=m)]
    size = np.where(cols["video"][:, None], video, photo)
    cols["width"], cols["height"] = size[:, 0].copy(), size[:, 1].copy()

    cols["lat"] = np.full(m, np.nan)
    cols["lon"] = np.full(m, np.nan)
    for name in ("city", "state", "country"):
        cols[name] = [None] * m
    place = rng.integers(len(_PLACES), size=m)
    where = rng.random(m)
    for i in range(m):
        country, state, city, lat, lon = _PLACES[place[i]]
        if where[i] < 0.25:  # GPS with a reverse-geocoded place
            cols["lat"][i] = lat + rng.uniform(-0.2, 0.2)
            cols["lon"][i] = lon + rng.uniform(-0.2, 0.2)
            cols["city"][i], cols["state"][i], cols["country"][i] = city, state, country
        elif where[i] < 0.30:  # a place without GPS (entered by hand)
            cols["country"][i] = country

    camera = rng.integers(len(_CAMERAS), size=m)
    no_camera = rng.random(m) < 0.12
    cols["make"] = [None if no_camera[i] else _CAMERAS[camera[i]][0] for i in range(m)]
    cols["model"] = [None if no_camera[i] else _CAMERAS[camera[i]][1] for i in range(m)]
    cols["caption"] = [_caption(rng, int(label), themes) for label in labels]
    cols["thumbhash"] = [rng.bytes(int(rng.integers(18, 26))) for _ in range(m)]
    cols["thumb_path"], cols["thumb_updated"] = _thumb_fields(cols["ids"], cols["created_at"])

    # Faces: most assets have none; the person weights fall off like real libraries (a few people on most photos).
    per_asset = rng.choice((0, 1, 2, 3, 4, 6), size=m, p=(0.55, 0.22, 0.12, 0.06, 0.03, 0.02))
    face_asset = np.repeat(np.arange(m), per_asset)
    weights = 1.0 / np.arange(1, len(names) + 1)
    face_person = rng.choice(len(names), size=face_asset.size, p=weights / weights.sum())
    face_area = rng.integers(400, 160_000, face_asset.size).astype(np.float64)
    return cols, (face_asset.astype(np.int32), face_person.astype(np.int32), face_area)


# ---------------------------------------------------------------------------------------------------------------------
# Planted cases
# ---------------------------------------------------------------------------------------------------------------------

# Paired exact copies, one per winner rule (timeline over archive, favourite, oldest createdAt, lowest
# UUID): (copy archived, copy favourite, copy created_at offset in days, source archived).
_PAIR_CASES: tuple[tuple[bool, bool, int, bool], ...] = (
    (True, False, 0, False),  # the copy is archived: the source wins
    (False, False, 0, True),  # the source is archived: the copy wins
    (False, True, 0, False),  # the copy is a favourite: the copy wins
    (False, False, -3, False),  # the copy is older: the copy wins
    (False, False, 0, False),  # all equal: the lower UUID wins
)


_Faces = tuple[np.ndarray, np.ndarray, np.ndarray]

# The people of a first library that the planted faces use (see _people).
_P_NAMED, _P_UNNAMED, _P_UNNAMED2, _P_PADDED, _P_BLANK, _P_NAMED2 = range(6)
_FIXED_NAMES: dict[int, str | None] = {
    _P_NAMED: "Person 1",
    _P_UNNAMED: None,
    _P_UNNAMED2: None,
    _P_PADDED: "  Person 4  ",
    _P_BLANK: "   ",
    _P_NAMED2: "Person 6",
}


def _plant_cases(
    rng: np.random.Generator, cols: dict[str, Any], faces: _Faces, fallback: np.ndarray, rows: np.ndarray
) -> _Faces:
    """Overwrite fields of reserved ``rows`` so each edge case exists at least once; returns the new faces."""
    it = iter(int(r) for r in rows)

    def take(k: int) -> list[int]:
        return [next(it) for _ in range(k)]

    # Flags: present at random too, but a small library must still hold each one.
    for name in ("archived", "video", "favourite", "duplicate"):
        cols[name][take(2)] = True
    # GPS, snapshot.md §5 "lat, lon".
    for i in take(3):  # no GPS
        cols["lat"][i] = cols["lon"][i] = np.nan
    for i in take(2):  # exactly 0/0 counts as no GPS
        cols["lat"][i] = cols["lon"][i] = 0.0
    a, b = take(2)  # one coordinate NULL
    cols["lat"][a], cols["lon"][a] = 51.0, np.nan
    cols["lat"][b], cols["lon"][b] = np.nan, 4.0
    a, b = take(2)  # out of range
    cols["lat"][a], cols["lon"][a] = 91.5, 4.0
    cols["lat"][b], cols["lon"][b] = 51.0, -180.5
    # Size: NULL width and height, and one NULL height only.
    for i in take(2):
        cols["width"][i] = cols["height"][i] = 0
    cols["height"][take(1)[0]] = 0
    # Time: NULL localDateTime (the source took fileCreatedAt), before 1970, two rows at the same instant.
    for i in take(3):
        fallback[i] = True
        cols["local_time"][i] = cols["created_at"][i] - 7 * _DAY_US
    for i in take(2):
        cols["local_time"][i] = -int(rng.integers(1, 3_000)) * _DAY_US
    a, b = take(2)
    cols["local_time"][b] = cols["local_time"][a]
    # File size NULL (twice, so the copy step must not treat -1 as a shared size).
    for i in take(2):
        cols["file_size"][i] = -1
    # Thumbnails: no thumbnail row, no thumbhash.
    for i in take(3):
        cols["thumb_path"][i] = cols["thumb_updated"][i] = None
    for i in take(3):
        cols["thumbhash"][i] = None
    # Captions: none, white space only, untrimmed.
    for i in take(3):
        cols["caption"][i] = None
    cols["caption"][take(1)[0]] = "   "
    i = take(1)[0]
    cols["caption"][i] = f"  {cols['caption'][i]}  "

    # Faces (snapshot.md §6). Planted rows lose their random faces first.
    several, all_unnamed, named_smaller, twice, tie = take(5)
    planted = [
        (several, _P_NAMED, 60_000.0),
        (several, _P_UNNAMED, 40_000.0),
        (several, _P_NAMED2, 20_000.0),
        (several, _P_PADDED, 15_000.0),
        (all_unnamed, _P_UNNAMED, 30_000.0),  # white space only counts as unnamed once trimmed
        (all_unnamed, _P_UNNAMED2, 10_000.0),
        (all_unnamed, _P_BLANK, 5_000.0),
        (named_smaller, _P_UNNAMED2, 50_000.0),  # the largest face is unnamed: primaryPerson is the named one
        (named_smaller, _P_NAMED, 10_000.0),
        (twice, _P_NAMED2, 20_000.0),  # one person, two faces: listed once, by the larger
        (twice, _P_NAMED2, 5_000.0),
        (twice, _P_NAMED, 10_000.0),
        (tie, _P_NAMED, 30_000.0),  # equal areas: the key decides
        (tie, _P_NAMED2, 30_000.0),
    ]
    face_asset, face_person, face_area = faces
    keep = ~np.isin(face_asset, [several, all_unnamed, named_smaller, twice, tie])
    return (
        np.concatenate([face_asset[keep], np.array([p[0] for p in planted], dtype=np.int32)]),
        np.concatenate([face_person[keep], np.array([p[1] for p in planted], dtype=np.int32)]),
        np.concatenate([face_area[keep], np.array([p[2] for p in planted])]),
    )


def _copy_sources_per_row(sources: np.ndarray, big_copies: int) -> np.ndarray:
    """The source row of each copy row, in the order :func:`_copies` makes them (nine distinct sources)."""
    s = [int(x) for x in sources]
    return np.array(
        [s[0]] * (big_copies - 1) + s[1 : 1 + len(_PAIR_CASES)] + [s[6]] * 2 + [s[7]] + [s[8]], dtype=np.int64
    )


def _copies(
    rng: np.random.Generator, cols: dict[str, Any], src: np.ndarray, big_copies: int, seen: set[bytes]
) -> tuple[dict[str, Any], np.ndarray]:
    """Copy rows of ``src`` (one source per copy row): the big group, the paired winner cases, a group of 3, a near
    copy and a false candidate. Returns their columns and planted copy groups (-1 for the false candidate). Sets the
    flags of the pair sources in ``cols``."""
    k = src.size
    out = {name: _pick(cols[name], src) for name in _ALL_ROW_FIELDS}
    out["ids"] = _new_ids(rng, k, seen)
    out["archived"] = rng.random(k) < 0.3
    out["favourite"] = rng.random(k) < 0.1
    out["created_at"] = out["created_at"] + rng.integers(0, 20 * _DAY_US, k)
    out["duplicate"][:] = True

    groups = np.empty(k, dtype=np.int32)
    groups[: big_copies - 1] = 0
    pos = big_copies - 1
    for g, (copy_archived, copy_fav, offset_days, source_archived) in enumerate(_PAIR_CASES, start=1):
        s = int(src[pos])
        cols["archived"][s], cols["favourite"][s] = source_archived, False
        out["archived"][pos], out["favourite"][pos] = copy_archived, copy_fav
        out["created_at"][pos] = cols["created_at"][s] + offset_days * _DAY_US
        groups[pos] = g
        pos += 1
    g_three = len(_PAIR_CASES) + 1
    groups[pos : pos + 2] = g_three
    pos += 2
    # Near copy: the same file size, cosine between 0.999 and 1 (the builder folds it at 0.999).
    s = int(src[pos])
    out["embedding"][pos] = _nudge(rng, cols["embedding"][s], 0.0005)
    groups[pos] = g_three + 1
    pos += 1
    # False candidate: the same file size, cosine about 0.98, so not a copy.
    s = int(src[pos])
    out["embedding"][pos] = _nudge(rng, cols["embedding"][s], 0.02)
    groups[pos] = -1
    pos += 1
    assert pos == k

    out["thumb_path"], out["thumb_updated"] = _thumb_fields(out["ids"], out["created_at"])
    return out, groups


def _nudge(rng: np.random.Generator, v: np.ndarray, distance: float) -> np.ndarray:
    """A unit vector with cosine ``1 - distance`` to ``v`` (exactly, up to float32 rounding)."""
    v64 = v.astype(np.float64)
    noise = rng.standard_normal(v.size)
    noise -= noise.dot(v64) * v64
    noise = _unit(noise)
    c = 1.0 - distance
    return (c * v64 + np.sqrt(1.0 - c * c) * noise).astype(np.float32)


# ---------------------------------------------------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------------------------------------------------


def _pick(value: Any, rows: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value[np.asarray(rows, dtype=np.int64)].copy()
    return [value[int(i)] for i in rows]


def _concat(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    out = dict(a)
    for name, value in b.items():
        old = a[name]
        out[name] = np.concatenate([old, value]) if isinstance(old, np.ndarray) else list(old) + list(value)
    return out


def _waiting(rng: np.random.Generator) -> int:
    return int(rng.integers(0, 6))


def _assemble(
    cols: dict[str, Any], faces: _Faces, keys: list[str], names: list[str | None], **truth: Any
) -> SyntheticExtract:
    waiting = truth.pop("waiting")
    row_fields = {name: cols[name] for name in (*_ALL_ROW_FIELDS, *SyntheticExtract.EXTRA_ROW_FIELDS)}
    for name, (dtype, _) in ROW_ARRAYS.items():
        row_fields[name] = np.ascontiguousarray(row_fields[name], dtype=dtype)
    for name in ROW_TEXTS + ROW_BYTES:
        row_fields[name] = list(row_fields[name])
    out = SyntheticExtract(
        **row_fields,
        face_asset=np.asarray(faces[0], dtype=np.int32),
        face_person=np.asarray(faces[1], dtype=np.int32),
        face_area=np.asarray(faces[2], dtype=np.float64),
        person_keys=list(keys),
        person_names=list(names),
        waiting=waiting,
        signature="",
        **truth,
    )
    return dataclasses.replace(out, signature=_signature(out))


def _signature(e: Extract) -> str:
    """An opaque change signature: equal for equal content, different after any :func:`grow`."""
    h = hashlib.sha256()
    h.update(np.ascontiguousarray(e.ids).tobytes())
    h.update(np.ascontiguousarray(e.file_size).tobytes())
    h.update(str((e.n, e.n_faces, e.n_people, e.waiting)).encode())
    return "synthetic:" + h.hexdigest()[:32]

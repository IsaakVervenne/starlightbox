"""Seeded generator of the synthetic fixture snapshot, written from ``docs/specs/snapshot.md`` alone.

Everything is made up: random UUIDs from the seeded generator, "Person 7", "Place 3", "Country 2", lorem-style English
captions and drawn shapes. No value comes from a real library. The committed copy lives in ``fixtures/snapshot-2000/``;
a test regenerates it and compares, so the two cannot drift.

    uv run python -m constellation_core.fixture fixtures/snapshot-2000           # the snapshot (stdlib only)
    uv run --with pillow python -m constellation_core.fixture --cells fixtures/snapshot-2000   # plus the WebP cells
    uv run python -m constellation_core.fixture --constellations 150 out/  # a realistic count elsewhere

Determinism: only ``random.Random(seed)`` and plain arithmetic feed the bytes (no set or dict order of str/bytes, no
clock), so the same seed gives the same files. The thumbhashes use ``math.cos``; a libm that differs in the last bit
could only change a byte when a value sits exactly on a rounding boundary.
"""

from __future__ import annotations

import argparse
import array
import heapq
import json
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from constellation_core import snapshot as s

SEED = 23
POINTS = 2000
CONSTELLATIONS = 12  # the committed fixture's count; other counts are for tests and screenshots
MAX_CONSTELLATIONS = 65_534  # a uint16 index with 0xFFFF as noise (snapshot.md §12)
CELLS = 32
CELL_SIZE = 128
CELL_DIR = "cell-cache"

# A fixed build time keeps the version (and so every byte) a function of the seed alone.
_BUILT = ("20261208T120000Z", "2026-12-08T12:00:00Z")
_FIT_TIME = "20261201T090000Z"
_DAY = 86_400

# Constellation ids with gaps (ids are never reused, §11.2), each with its theme words and how its name came about.
# None as a name: naming failed (§11.4). "override" names come from the hand-edited override file (§11.5).
_CONSTELLATIONS: tuple[tuple[int, tuple[str, str, str], str | None, str | None, bool], ...] = (
    (1, ("dog", "beach", "sand"), "dog & beach", "ctfidf", False),
    (2, ("snow", "mountain", "ski"), "snow & mountain", "ctfidf", False),
    (3, ("cake", "candle", "party"), "cake & candles", "ctfidf", False),
    (5, ("boat", "harbour", "sail"), None, None, False),
    (6, ("bicycle", "street", "city"), "bicycle & street", "ctfidf", False),
    (8, ("cat", "sofa", "window"), "cat & sofa", "ctfidf", False),
    (9, ("forest", "path", "tree"), "Forest walks", "override", False),
    (10, ("plate", "pasta", "table"), "plate & pasta", "ctfidf", False),
    (12, ("screen", "document", "text"), "Failed photos", "override", True),
    (13, ("garden", "flower", "bench"), "garden & flowers", "ctfidf", False),
    (14, ("train", "station", "platform"), "train & station", "ctfidf", False),
    (17, ("lake", "swan", "reed"), "lake & swans", "ctfidf", False),
)

# A constellation row: (id, theme words, name, nameSource, muted).
_Row = tuple[int, tuple[str, str, str], str | None, str | None, bool]

# For a count below 12 these rows come first, so muted (id 12), unnamed (id 5), a c-TF-IDF name (id 1) and an
# override name (id 9) all stay in from N = 3 on; N = 2 has all but the c-TF-IDF name, and ids 5 and 12 keep a gap.
_PRIORITY = (8, 3, 0, 6)

# Theme words of the constellations past the first 12, drawn three at a time.
_THEMES = (
    "apple", "bridge", "candle", "castle", "cliff", "desk", "dune", "fountain", "glacier", "guitar", "horse", "island",
    "kite", "ladder", "lantern", "market", "meadow", "mill", "moss", "museum", "orchard", "owl", "piano", "pier",
    "pumpkin", "quay", "river", "rock", "roof", "sheep", "shell", "stage", "stairs", "statue", "tent", "tower",
    "tractor", "tulip", "tunnel", "valley", "vineyard", "wave", "well", "wheel", "yard", "zebra",
)  # fmt: skip

_ADJECTIVES = ("small", "bright", "quiet", "blurred", "dark", "sunny", "wide", "old", "red", "green", "busy", "calm")
_VERBS = ("stands near", "lies beside", "rests on", "is seen behind", "waits by", "moves along", "sits under")
_SCENES = ("in the morning", "at dusk", "on a grey day", "in soft light", "during a holiday", "after the rain")
_GENERIC = ("chair", "wall", "door", "road", "cloud", "lamp", "fence", "car", "bag", "cup")

# Camera (make, model) pairs that cover every naming case of §4.4.
_CAMERAS: tuple[tuple[str | None, str | None], ...] = (
    ("Examplemake", "Examplemake Z5"),  # the model starts with the make: name = model
    ("Acme", "ACME Shot 2"),  # the same, case-insensitive
    ("Acme", "Shot 3"),  # make + space + model
    ("Phonemaker", "Phone 11"),
    ("Phonemaker", "Phone 12 Pro"),
    (None, "Model Q"),  # no make: name = model
    ("Lonemake", None),  # no model: name = make
    ("  Dronecorp ", "Air 4  "),  # untrimmed parts hash and name like trimmed ones
)

_ASPECTS = (1.0, 1.5, 2 / 3, 4 / 3, 0.75, 16 / 9, 9 / 16)
_PALETTE = (
    (230, 57, 70),
    (241, 250, 238),
    (168, 218, 220),
    (69, 123, 157),
    (29, 53, 87),
    (244, 162, 97),
    (42, 157, 143),
    (233, 196, 106),
    (38, 70, 83),
    (131, 56, 236),
    (255, 190, 11),
    (58, 134, 255),
)
_SHAPES = ("disc", "ring", "square", "diamond", "stripes", "half")


@dataclass
class _Point:
    uuid: bytes
    ts: int  # localDateTime as seconds since 1970 (read as UTC, like Immich stores it)
    cluster: int | None  # index into the constellation table (_table), None = noise
    umap2: tuple[float, float]
    umap3: tuple[float, float, float]
    gps: tuple[float, float] | None
    aspect: float
    updated_at: str | None  # the thumbnail row's updatedAt text, None = no thumbnail row
    people: list[int]  # person numbers, largest face first
    place: tuple[str, str | None, str | None] | None  # (country, state, city)
    camera: tuple[str | None, str | None] | None
    strength: int
    flags: int
    design: int
    has_thumbhash: bool
    caption: str | None
    folded: list[bytes] = field(default_factory=list)


@dataclass
class Fixture:
    version: str
    files: dict[str, bytes]  # the six data files plus manifest.json
    points: list[_Point]


# --- synthetic data ---------------------------------------------------------------------------------------------------


def _uuid(rng: random.Random, seen: set[bytes]) -> bytes:
    while True:
        b = bytearray(rng.getrandbits(128).to_bytes(16, "big"))
        b[6] = (b[6] & 0x0F) | 0x40  # version 4
        b[8] = (b[8] & 0x3F) | 0x80  # RFC 9562 variant
        raw = bytes(b)
        if raw not in seen:
            seen.add(raw)
            return raw


def _bell(rng: random.Random) -> float:
    """Roughly normal in -1.5..1.5 from plain arithmetic (no libm), so the coordinates are the same everywhere."""
    return rng.random() + rng.random() + rng.random() - 1.5


def _people(rng: random.Random) -> list[tuple[str, str | None]]:
    """(key, name) of 36 synthetic people of two owners; about a quarter have no name."""
    seen: set[bytes] = set()
    owners = [s.uuid_text(_uuid(rng, seen)) for _ in range(2)]
    out = []
    for i in range(36):
        key = f"p:{owners[i % 2]}:{s.uuid_text(_uuid(rng, seen))}"
        out.append((key, None if rng.random() < 0.25 else f"Person {i + 1}"))
    return out


def _places(rng: random.Random) -> list[tuple[str, str | None, str, float, float]]:
    """(country, state, city, lat, lon) of synthetic cities. "Place 1" is in two countries; the key tells them apart."""
    out = []
    city = 0
    for c in range(1, 6):
        country = "Paÿs Exemple" if c == 5 else f"Country {c}"  # non-ASCII: NFC and UTF-8 in the key hash
        for r in range(1, 3):
            state = None if (c, r) == (2, 2) else f"Region {c}.{r}"  # a NULL state hashes as ""
            for k in range(2 + (c + r) % 3):
                city += 1
                name = "Place 1" if (c, r, k) == (3, 1, 0) else f"Place {city}"
                out.append((country, state, name, round(rng.uniform(-55, 68), 4), round(rng.uniform(-170, 170), 4)))
    return out


def _table(count: int) -> tuple[_Row, ...]:
    """The constellation rows of a fixture with ``count`` constellations; 12 gives ``_CONSTELLATIONS`` itself."""
    if not 1 <= count <= MAX_CONSTELLATIONS:
        raise ValueError(f"constellations must be 1 to {MAX_CONSTELLATIONS}, not {count}")
    if count <= len(_CONSTELLATIONS):
        order = [*_PRIORITY, *(i for i in range(len(_CONSTELLATIONS)) if i not in _PRIORITY)]
        return tuple(_CONSTELLATIONS[i] for i in sorted(order[:count]))
    # Its own generator, not the seed's: the table depends on the count alone, and the default draws nothing here.
    rng = random.Random(f"constellations-{count}")
    rows = list(_CONSTELLATIONS)
    ident = rows[-1][0]
    while len(rows) < count:
        ident += 1 + (rng.random() < 0.2)  # about one id in six skipped: ids are never reused (§11.2)
        a, b, c = rng.sample(_THEMES, 3)
        r = rng.random()
        if r < 0.03:
            rows.append((ident, (a, b, c), None, None, False))  # naming failed (§11.4)
        elif r < 0.08:
            rows.append((ident, (a, b, c), f"{a.capitalize()} days", "override", rng.random() < 0.3))
        else:
            rows.append((ident, (a, b, c), f"{a} & {b}", "ctfidf", False))
    return tuple(rows)


def _caption(rng: random.Random, cluster: int | None, table: tuple[_Row, ...]) -> str:
    theme = table[cluster][1] if cluster is not None else _GENERIC
    noun, other = rng.choice(theme), rng.choice(theme + _GENERIC)
    text = f"A {rng.choice(_ADJECTIVES)} {noun} {rng.choice(_VERBS)} a {other} {rng.choice(_SCENES)}."
    if rng.random() < 0.01:
        text = "A naïve sketch of a café table, “unfinished”."  # non-ASCII stays as is (§10)
    return text


def _make_points(seed: int, n: int, table: tuple[_Row, ...]) -> tuple[list[_Point], list[tuple[str, str | None]]]:
    rng = random.Random(seed)
    seen: set[bytes] = set()
    people = _people(rng)
    places = _places(rng)
    centres = [
        ((rng.uniform(-10, 10), rng.uniform(-10, 10)), (rng.uniform(-10, 10), rng.uniform(-10, 10), rng.uniform(-5, 5)))
        for _ in table
    ]
    spreads = [rng.uniform(0.4, 1.4) for _ in table]
    weights = [rng.uniform(0.5, 3.0) for _ in table]
    person_weights = [1.0 / (1 + i % 12) for i in range(len(people))]
    # Capture days cluster into "events"; a few photos are older than 1970 (negative day numbers).
    events = [rng.randrange(15_340, 20_790) for _ in range(300)] + [rng.randrange(-1_800, -1) for _ in range(3)]

    points: list[_Point] = []
    for _ in range(n):
        cluster = None if rng.random() < 0.12 else rng.choices(range(len(table)), weights)[0]
        if cluster is None:
            u2 = (rng.uniform(-13, 13), rng.uniform(-13, 13))
            u3 = (rng.uniform(-13, 13), rng.uniform(-13, 13), rng.uniform(-6, 6))
            strength = rng.randrange(0, 100)  # "soft": a noise point's largest membership (§11.3)
        else:
            (c2, c3), sp = centres[cluster], spreads[cluster]
            u2 = (c2[0] + sp * _bell(rng), c2[1] + sp * _bell(rng))
            u3 = (c3[0] + sp * _bell(rng), c3[1] + sp * _bell(rng), c3[2] + sp * _bell(rng))
            strength = rng.randrange(60, 256)
        ts = rng.choice(events) * _DAY + rng.randrange(_DAY)
        if points and rng.random() < 0.01:
            ts = points[-1].ts  # a burst: the same second, so the UUID decides the order (§1)

        r = rng.random()
        place = None
        if r < 0.55:
            country, state, city, lat0, lon0 = rng.choice(places)
            place = (country, state, city)
            gps = (lat0 + rng.uniform(-0.2, 0.2), lon0 + rng.uniform(-0.2, 0.2)) if rng.random() < 0.85 else None
        elif r < 0.63:
            country = rng.choice(places)[0]
            place = (country, rng.choice([None, "Region 9.9"]), None)  # a country without a city
            gps = None
        else:
            gps = (rng.uniform(-80, 80), rng.uniform(-179, 179)) if rng.random() < 0.25 else None

        count = rng.choices((0, 1, 2, 3, 4, 6), (50, 25, 13, 7, 3, 2))[0]
        mine: list[int] = []
        while len(mine) < count:
            p = rng.choices(range(len(people)), person_weights)[0]
            if p not in mine:
                mine.append(p)

        flags = 0
        video = rng.random() < 0.08
        if video:
            flags |= s.FLAG_VIDEO
        if rng.random() < 0.10:
            flags |= s.FLAG_FAVOURITE
        if rng.random() < 0.05:
            flags |= s.FLAG_DUPLICATE
        if rng.random() < 0.04:
            flags |= s.FLAG_ARCHIVED
        if gps is not None:
            flags |= s.FLAG_GPS

        # 1.0 also stands for "unknown" (§5).
        aspect = rng.choice((16 / 9, 9 / 16)) if video else 1.0 if rng.random() < 0.05 else rng.choice(_ASPECTS)

        updated_at = None
        if rng.random() >= 0.03:
            t = ts + rng.randrange(60, 400 * _DAY)
            updated_at = _utc_text(t, rng.randrange(1_000_000))

        points.append(
            _Point(
                uuid=_uuid(rng, seen),
                ts=ts,
                cluster=cluster,
                umap2=u2,
                umap3=u3,
                gps=gps,
                aspect=aspect,
                updated_at=updated_at,
                people=mine,
                place=place,
                camera=None if rng.random() < 0.12 else rng.choice(_CAMERAS),
                strength=strength,
                flags=flags,
                design=((cluster if cluster is not None else rng.randrange(12)) * 3 + rng.randrange(3)) % CELLS,
                has_thumbhash=rng.random() >= 0.02,
                caption=None if rng.random() < 0.10 else _caption(rng, cluster, table),
            )
        )

    # At many constellations per point a light one can draw no point and drop out of the dictionary, the muted one
    # too. Give each empty one a point of the largest, while that has two: every case stays in, and the count is
    # exact once n allows it. The committed fixture has no empty one, so this draws nothing there.
    members: list[list[int]] = [[] for _ in table]
    for i, p in enumerate(points):
        if p.cluster is not None:
            members[p.cluster].append(i)
    donors = [(-len(m), k) for k, m in enumerate(members) if len(m) > 1]
    heapq.heapify(donors)
    for c in (k for k, m in enumerate(members) if not m):
        if not donors:
            break
        size, k = heapq.heappop(donors)
        p = points[members[k].pop(rng.randrange(len(members[k])))]
        (c2, c3), sp = centres[c], spreads[c]
        p.cluster = c
        p.umap2 = (c2[0] + sp * _bell(rng), c2[1] + sp * _bell(rng))
        p.umap3 = (c3[0] + sp * _bell(rng), c3[1] + sp * _bell(rng), c3[2] + sp * _bell(rng))
        p.design = (c * 3 + rng.randrange(3)) % CELLS
        if p.caption is not None:
            p.caption = _caption(rng, c, table)
        if size < -2:
            heapq.heappush(donors, (size + 1, k))

    points.sort(key=lambda p: (p.ts, p.uuid))  # point order (§1)

    # Exact copies: small groups, and one group past the 255 cap of the copies column.
    for _ in range(max(1, n // 20)):
        rng.choice(points).folded.extend(_uuid(rng, seen) for _ in range(rng.randrange(1, 4)))
    rng.choice(points).folded.extend(_uuid(rng, seen) for _ in range(260))

    return points, people


def _utc_text(t: int, micro: int) -> str:
    days, sec = divmod(t, _DAY)
    y, m, d = _civil(days)
    return f"{y:04d}-{m:02d}-{d:02d}T{sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}.{micro:06d}Z"


def _civil(days: int) -> tuple[int, int, int]:
    """Days since 1970-01-01 -> (year, month, day), proleptic Gregorian (H. Hinnant's algorithm)."""
    z = days + 719_468
    era = z // 146_097
    doe = z - era * 146_097
    yoe = (doe - doe // 1460 + doe // 36_524 - doe // 146_096) // 365
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    m = mp + 3 if mp < 10 else mp - 9
    return yoe + era * 400 + (m <= 2), m, d


# --- drawn shapes: the thumbhashes and the cells come from the same drawing ------------------------------------------


def _design(index: int) -> tuple[str, tuple[int, int, int], tuple[int, int, int]]:
    rng = random.Random(f"design-{index}")
    bg, fg = rng.sample(_PALETTE, 2)
    return _SHAPES[index % len(_SHAPES)], bg, fg


def render(index: int, w: int, h: int) -> bytes:
    """RGB bytes of design ``index`` at ``w`` x ``h`` pixels (a shape on a background)."""
    shape, bg, fg = _design(index)
    out = bytearray()
    for y in range(h):
        v = (y + 0.5) / h - 0.5
        for x in range(w):
            u = (x + 0.5) / w - 0.5
            d2 = u * u + v * v
            inside = {
                "disc": d2 < 0.09,
                "ring": 0.04 < d2 < 0.12,
                "square": abs(u) < 0.28 and abs(v) < 0.28,
                "diamond": abs(u) + abs(v) < 0.36,
                "stripes": int((u + 0.5) * 6) % 2 == 0,
                "half": u + v < 0,
            }[shape]
            out.extend(fg if inside else bg)
    return bytes(out)


def _round(x: float) -> int:
    return math.floor(x + 0.5)  # JavaScript's Math.round, as the reference encoder uses


def thumbhash(w: int, h: int, rgb: bytes) -> bytes:
    """ThumbHash of an opaque RGB image (port of the reference ``rgbaToThumbHash`` by Evan Wallace, MIT)."""
    n = w * h
    lum, p, q = [], [], []
    for i in range(n):
        r, g, b = (c / 255 for c in rgb[3 * i : 3 * i + 3])
        lum.append((r + g + b) / 3)
        p.append((r + g) / 2 - b)
        q.append(r - g)

    def channel(values: list[float], nx: int, ny: int) -> tuple[float, list[float], float]:
        dc, ac, scale = 0.0, [], 0.0
        for cy in range(ny):
            cx = 0
            while cx * ny < nx * (ny - cy):
                fx = [math.cos(math.pi / w * cx * (x + 0.5)) for x in range(w)]
                f = 0.0
                for y in range(h):
                    fy = math.cos(math.pi / h * cy * (y + 0.5))
                    row = y * w
                    for x in range(w):
                        f += values[row + x] * fx[x] * fy
                f /= n
                if cx or cy:
                    ac.append(f)
                    scale = max(scale, abs(f))
                else:
                    dc = f
                cx += 1
        if scale:
            ac = [0.5 + 0.5 / scale * f for f in ac]
        return dc, ac, scale

    lx = max(1, _round(7 * w / max(w, h)))
    ly = max(1, _round(7 * h / max(w, h)))
    l_dc, l_ac, l_scale = channel(lum, max(3, lx), max(3, ly))
    p_dc, p_ac, p_scale = channel(p, 3, 3)
    q_dc, q_ac, q_scale = channel(q, 3, 3)
    landscape = w > h
    header24 = (
        _round(63 * l_dc)
        | (_round(31.5 + 31.5 * p_dc) << 6)
        | (_round(31.5 + 31.5 * q_dc) << 12)
        | (_round(31 * l_scale) << 18)
    )
    header16 = (ly if landscape else lx) | (_round(63 * p_scale) << 3) | (_round(63 * q_scale) << 9) | (landscape << 15)
    out = [header24 & 255, (header24 >> 8) & 255, header24 >> 16, header16 & 255, header16 >> 8]
    acs = l_ac + p_ac + q_ac
    out.extend([0] * ((len(acs) + 1) // 2))
    for i, f in enumerate(acs):
        out[5 + (i >> 1)] |= _round(15 * f) << ((i & 1) << 2)
    return bytes(out)


def _thumb_size(aspect: float) -> tuple[int, int]:
    return (16, max(1, _round(16 / aspect))) if aspect >= 1 else (max(1, _round(16 * aspect)), 16)


# --- the snapshot files ---------------------------------------------------------------------------------------------


def _f32(values: list[float]) -> list[float]:
    """The values as float32 reads them back, so the centroids are means of what is stored."""
    return list(array.array("f", values))


def build(
    seed: int = SEED, n: int = POINTS, strength_source: str = "soft", constellations: int = CONSTELLATIONS
) -> Fixture:
    """Every file of one synthetic snapshot version, in memory."""
    table = _table(constellations)
    rng = random.Random(f"{seed}-manifest")
    points, people = _make_points(seed, n, table)
    version = f"{_BUILT[0]}-{rng.getrandbits(24):06x}"
    fit_version = f"{_FIT_TIME}-{rng.getrandbits(24):06x}"
    if strength_source == "probabilities":
        for p in points:
            if p.cluster is None:
                p.strength = 0

    # Dictionaries of used entries only, sorted as §4.3 says; maps from the generator's value to the index.
    def index_of(keys: dict[str, str | None]) -> tuple[list[dict[str, Any]], dict[str, int]]:
        ordered = sorted(keys, key=lambda k: k.encode("utf-8"))
        return [{"key": k, "name": keys[k]} for k in ordered], {k: i for i, k in enumerate(ordered)}

    person_keys = {people[i][0]: people[i][1] for p in points for i in p.people}
    city_names = {s.city_key(*p.place): p.place[2].strip() for p in points if p.place and p.place[2]}
    country_names = {s.country_key(p.place[0]): p.place[0].strip() for p in points if p.place}
    camera_names = {s.camera_key(*p.camera): s.camera_name(*p.camera) for p in points if p.camera}
    people_dict, person_index = index_of(person_keys)
    cities, city_index = index_of(city_names)
    countries, country_index = index_of(country_names)
    cameras, camera_index = index_of(camera_names)

    used_clusters = sorted({p.cluster for p in points if p.cluster is not None})
    cluster_index = {c: i for i, c in enumerate(used_clusters)}

    umap2 = _f32([x for p in points for x in p.umap2])
    umap3 = _f32([x for p in points for x in p.umap3])
    nan = math.nan
    lat = [p.gps[0] if p.gps else nan for p in points]
    lon = [p.gps[1] if p.gps else nan for p in points]

    primary, offsets, indices = [], [0], []
    for p in points:
        mine = [person_index[people[i][0]] for i in p.people]
        named = [i for i in mine if people_dict[i]["name"] is not None]
        primary.append(named[0] if named else mine[0] if mine else s.NONE)
        indices.extend(mine)
        offsets.append(len(indices))

    thumb_cache: dict[tuple[int, float], bytes] = {}
    hashes = []
    for p in points:
        if not p.has_thumbhash:
            hashes.append(b"")
            continue
        key = (p.design, p.aspect)
        if key not in thumb_cache:
            w, h = _thumb_size(p.aspect)
            thumb_cache[key] = thumbhash(w, h, render(p.design, w, h))
        hashes.append(thumb_cache[key])
    th_offsets = [0]
    for h in hashes:
        th_offsets.append(th_offsets[-1] + len(h))

    copies = sorted((f, i) for i, p in enumerate(points) for f in p.folded)

    columns: list[tuple[str, str, int, Any]] = [
        ("umap2", "float32", 2, umap2),
        ("umap3", "float32", 3, umap3),
        ("lat", "float32", 1, lat),
        ("lon", "float32", 1, lon),
        ("aspect", "float32", 1, [p.aspect for p in points]),
        ("date", "int32", 1, [p.ts // _DAY for p in points]),
        ("thumbVersion", "uint32", 1, [s.thumb_version(p.updated_at) if p.updated_at else 0 for p in points]),
        ("primaryPerson", "uint16", 1, primary),
        ("city", "uint16", 1, [city_index[s.city_key(*p.place)] if p.place and p.place[2] else s.NONE for p in points]),
        ("country", "uint16", 1, [country_index[s.country_key(p.place[0])] if p.place else s.NONE for p in points]),
        ("camera", "uint16", 1, [camera_index[s.camera_key(*p.camera)] if p.camera else s.NONE for p in points]),
        ("constellation", "uint16", 1, [s.NONE if p.cluster is None else cluster_index[p.cluster] for p in points]),
        ("strength", "uint8", 1, bytes(p.strength for p in points)),
        ("copies", "uint8", 1, bytes(min(s.MAX_COPIES, 1 + len(p.folded)) for p in points)),
        ("flags", "uint8", 1, bytes(p.flags for p in points)),
    ]
    binaries = {
        "points.bin": s.pack_sections(columns),
        "people.bin": s.pack_sections([("offsets", "uint32", 1, offsets), ("indices", "uint16", 1, indices)]),
        "ids.bin": s.pack_sections([("ids", "uint8", 16, b"".join(p.uuid for p in points))]),
        "thumbhash.bin": s.pack_sections(
            [("offsets", "uint32", 1, th_offsets), ("bytes", "uint8", 1, b"".join(hashes))]
        ),
        "copies.bin": s.pack_sections(
            [("folded", "uint8", 16, b"".join(f for f, _ in copies)), ("winner", "uint32", 1, [w for _, w in copies])]
        ),
    }
    files = {name: data for name, (data, _) in binaries.items()}
    files["captions.json.gz"] = s.captions_bytes([p.caption for p in points])

    constellations = []
    for c in used_clusters:
        ident, _, name, source, muted = table[c]
        members = [i for i, p in enumerate(points) if p.cluster == c]
        size = len(members)
        constellations.append(
            {
                "key": f"k:{ident}",
                "name": name,
                "nameSource": source,
                "muted": muted,
                "size": size,
                "centroid2": [sum(umap2[2 * i + k] for i in members) / size for k in range(2)],
                "centroid3": [sum(umap3[3 * i + k] for i in members) / size for k in range(3)],
            }
        )

    def entry(name: str) -> dict[str, Any]:
        e: dict[str, Any] = {"bytes": len(files[name]), "sha256": s.sha256_hex(files[name])}
        if name in binaries:
            e["sections"] = binaries[name][1]
        return e

    manifest = {
        "format": s.FORMAT,
        "version": version,
        "builtAt": _BUILT[1],
        "builder": "fixture",
        "counts": {"points": n, "waiting": 37, "folded": len(copies)},
        "fit": {"version": fit_version, "stars": max(1, n - n // 40), "placed": n // 40},
        "strength": {"source": strength_source},
        "files": {name: entry(name) for name in s.FILE_NAMES},
        "dictionaries": {
            "constellations": constellations,
            "people": people_dict,
            "cities": cities,
            "countries": countries,
            "cameras": cameras,
        },
    }
    files[s.MANIFEST] = (json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    return Fixture(version=version, files=files, points=points)


def write(
    root: Path,
    seed: int = SEED,
    n: int = POINTS,
    strength_source: str = "soft",
    constellations: int = CONSTELLATIONS,
) -> Path:
    """Write ``root/<version>/`` and the relative symlink ``root/current`` (§2.1); return the version folder."""
    fx = build(seed, n, strength_source, constellations)
    folder = root / fx.version
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in fx.files.items():
        (folder / name).write_bytes(data)
    current = root / "current"
    if current.is_symlink() or current.exists():
        current.unlink()
    current.symlink_to(fx.version)
    return folder


def cell_points(fx: Fixture, count: int = CELLS) -> list[int]:
    """The point indices that get a cell: ``count`` points with a thumbnail row, spread over the snapshot."""
    candidates = [i for i, p in enumerate(fx.points) if p.updated_at is not None]
    return sorted(random.Random("cells").sample(candidates, min(count, len(candidates))))


def write_cells(
    root: Path, seed: int = SEED, n: int = POINTS, count: int = CELLS, constellations: int = CONSTELLATIONS
) -> Path:
    """Write ``root/cell-cache/<uuid>.webp``: 128 px drawn cells. Needs Pillow (not a core dependency)."""
    from PIL import Image  # only the one-off cell step needs Pillow, so core does not depend on it

    fx = build(seed, n, constellations=constellations)
    out = root / CELL_DIR
    out.mkdir(parents=True, exist_ok=True)
    for i in cell_points(fx, count):
        p = fx.points[i]
        img = Image.frombytes("RGB", (CELL_SIZE, CELL_SIZE), render(p.design, CELL_SIZE, CELL_SIZE))
        img.save(out / f"{s.uuid_text(p.uuid)}.webp", "WEBP", quality=80, method=6)
    return out


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Write the synthetic fixture snapshot.")
    parser.add_argument("root", type=Path, help="folder that gets <version>/ and current")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--points", type=int, default=POINTS)
    parser.add_argument(
        "--constellations",
        type=int,
        default=CONSTELLATIONS,
        metavar="N",
        help=f"number of constellations, 1 to {MAX_CONSTELLATIONS} (default {CONSTELLATIONS}, the committed fixture)",
    )
    parser.add_argument("--cells", action="store_true", help="also write the WebP cells (needs Pillow)")
    args = parser.parse_args(argv)
    if not 1 <= args.constellations <= MAX_CONSTELLATIONS:
        parser.error(f"--constellations must be 1 to {MAX_CONSTELLATIONS}")
    folder = write(args.root, args.seed, args.points, constellations=args.constellations)
    s.check_snapshot(folder)
    print(f"wrote and checked {folder}")
    if args.cells:
        print(f"wrote {write_cells(args.root, args.seed, args.points, constellations=args.constellations)}")


if __name__ == "__main__":
    main()

"""The snapshot writer: one build's point table and layout written as a format 1 snapshot, checked, then published.

:func:`write_snapshot` follows ``docs/specs/snapshot.md`` §2.3 step by step:

1. delete leftovers of a crashed run (``*.tmp``, ``*.del``, ``current.new``);
2. create ``snapshots/<version>.tmp/``;
3. write the six data files, then ``manifest.json``, each flushed and ``fsync``-ed;
4. run the full check of §13.2 (core's) on that folder; on failure delete it, leave ``current`` alone and raise
   :class:`SnapshotWriteError`, which names the failed rule;
5. ``fsync`` the folder, rename it to ``<version>``, ``fsync`` ``snapshots/``;
6. point the relative symlink ``current.new`` at the version and rename it over ``current``, ``fsync`` ``snapshots/``;
7. keep the 3 newest versions by name plus ``current``'s target; every other version is renamed to ``.del`` and
   deleted.

All bytes are made in memory before step 2, so bad input fails before anything is written. Packing, the captions'
gzip and the hashes are core's (:mod:`constellation_core.snapshot`), the same code the fixture and the check use.

The writer builds the constellation dictionary itself from the layout (sorted by id, empty ones left out, ``size``
counted, centroids the mean of the stored float32 coordinates), so check rule 9 holds by construction.

Errors name a rule, a field or a count, never a value: the values are private.
"""

from __future__ import annotations

import json
import os
import random
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np
from constellation_core.snapshot import (
    FILE_NAMES,
    FORMAT,
    MANIFEST,
    MAX_ENTRIES,
    NONE,
    VERSION_PATTERN,
    SnapshotError,
    captions_bytes,
    check_files,
    check_manifest,
    load_manifest,
    pack_sections,
    read_file,
    read_sections,
    sha256_hex,
)

from constellation_builder.points import PointTable

#: Versions kept besides ``current``'s target (§2.3 step 7).
KEEP = 3
FILE_MODE = 0o644
DIR_MODE = 0o755
SNAPSHOTS = "snapshots"
CURRENT = "current"
CURRENT_NEW = "current.new"
TMP_SUFFIX = ".tmp"
DEL_SUFFIX = ".del"

StrengthSource = Literal["soft", "probabilities"]


class SnapshotWriteError(RuntimeError):
    """A build that cannot be published. ``current`` has not moved.

    ``rule`` is the failed rule of snapshot.md §13.2 when the check failed, else ``None``. The message names a rule,
    a field or a count, never a value from the data.
    """

    def __init__(self, message: str, rule: int | None = None) -> None:
        super().__init__(message)
        self.rule = rule


@dataclass(eq=False)
class Layout:
    """The fit's per-point output, in the point order of the table (snapshot.md §5, §11)."""

    umap2: np.ndarray  #: (n, 2) float32
    umap3: np.ndarray  #: (n, 3) float32
    constellation: np.ndarray  #: (n,) integer, the stable constellation id (≥ 1), negative for noise
    strength: np.ndarray  #: (n,) uint8, ``round(s * 255)`` (§11.3)
    strength_source: StrengthSource


class ConstellationName(Protocol):
    """A constellation's name, where it came from and its ``muted`` flag."""

    @property
    def name(self) -> str | None: ...

    @property
    def name_source(self) -> str | None: ...

    @property
    def muted(self) -> bool: ...


@dataclass(frozen=True)
class FitInfo:
    """The manifest's ``fit`` object (§11.1)."""

    version: str  #: the fit's version, §2.2 pattern
    stars: int  #: stars the full fit was computed on
    placed: int  #: stars of this snapshot placed with ``transform()`` since that fit


class _FitLike(Protocol):
    @property
    def version(self) -> str: ...

    @property
    def stars(self) -> int: ...

    @property
    def placed(self) -> int: ...


class _Random(Protocol):
    def getrandbits(self, k: int, /) -> int: ...


# ---------------------------------------------------------------------------------------------------------------------
# Public functions
# ---------------------------------------------------------------------------------------------------------------------


def make_version(started_at: datetime, rng: _Random | None = None) -> str:
    """§2.2: the build's UTC start time as ``YYYYMMDDTHHMMSSZ``, a hyphen and 6 random lower-case hex digits."""
    t = _utc(started_at)
    suffix = (rng or random.SystemRandom()).getrandbits(24)
    return f"{t:%Y%m%dT%H%M%SZ}-{suffix:06x}"


def write_snapshot(
    data_dir: Path,
    table: PointTable,
    layout: Layout,
    constellations: Mapping[int, ConstellationName],
    fit: _FitLike,
    waiting: int,
    builder_version: str,
    started_at: datetime,
    rng: _Random | None = None,
) -> str:
    """Write, check and publish one snapshot under ``data_dir/snapshots``; return its version.

    ``constellations`` maps every stable id the layout uses to its name entry (ids it does not use are ignored).
    ``started_at`` is the build's start time (timezone-aware); ``rng`` draws the version suffix (tests pass a fixed
    one). Raises :class:`SnapshotWriteError` when the build cannot be published; ``current`` then has not moved.
    """
    version = make_version(started_at, rng)
    built_at = f"{_utc(started_at):%Y-%m-%dT%H:%M:%SZ}"
    files = snapshot_files(table, layout, constellations, fit, waiting, builder_version, version, built_at)

    snapshots = Path(data_dir) / SNAPSHOTS
    if not snapshots.is_dir():
        snapshots.mkdir(parents=True)
        snapshots.chmod(DIR_MODE)
    current = current_version(snapshots)
    # §2.3: the builder never repoints `current` to an older version; a rollback is a manual step. Fail before
    # writing, so a clock that stepped back cannot replace a newer snapshot.
    if current is not None and current >= version:
        raise SnapshotWriteError("current points at a version not older than this build's; nothing written")
    if os.path.lexists(snapshots / version):
        raise SnapshotWriteError("a version folder with this build's name exists already; nothing written")

    remove_leftovers(snapshots)  # step 1
    final = snapshots / version
    tmp = snapshots / (version + TMP_SUFFIX)
    try:
        tmp.mkdir()  # step 2
        tmp.chmod(DIR_MODE)
        for name in (*FILE_NAMES, MANIFEST):  # step 3: the manifest last
            _write_file(tmp / name, files[name])
        _check(tmp, version)  # step 4
        _fsync_dir(tmp)  # step 5
        tmp.rename(final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    _fsync_dir(snapshots)

    link = snapshots / CURRENT_NEW  # step 6
    link.symlink_to(version)  # the bare name: relative, resolves wherever snapshots/ is mounted (§2.1)
    link.rename(snapshots / CURRENT)
    _fsync_dir(snapshots)

    cleanup(snapshots)  # step 7
    return version


def snapshot_files(
    table: PointTable,
    layout: Layout,
    constellations: Mapping[int, ConstellationName],
    fit: _FitLike,
    waiting: int,
    builder_version: str,
    version: str,
    built_at: str,
) -> dict[str, bytes]:
    """The seven files of one version, in memory: the six data files of §4.2 and ``manifest.json``."""
    n = table.n
    _check_layout(layout, n)
    dictionary, column = _constellations(layout, constellations)

    points = [
        ("umap2", "float32", 2, layout.umap2.astype(np.float32).ravel().tolist()),
        ("umap3", "float32", 3, layout.umap3.astype(np.float32).ravel().tolist()),
        ("lat", "float32", 1, table.lat.tolist()),
        ("lon", "float32", 1, table.lon.tolist()),
        ("aspect", "float32", 1, table.aspect.tolist()),
        ("date", "int32", 1, table.date.tolist()),
        ("thumbVersion", "uint32", 1, table.thumb_version.tolist()),
        ("primaryPerson", "uint16", 1, table.primary_person.tolist()),
        ("city", "uint16", 1, table.city.tolist()),
        ("country", "uint16", 1, table.country.tolist()),
        ("camera", "uint16", 1, table.camera.tolist()),
        ("constellation", "uint16", 1, column.tolist()),
        ("strength", "uint8", 1, layout.strength.astype(np.uint8).tobytes()),
        ("copies", "uint8", 1, table.copies.astype(np.uint8).tobytes()),
        ("flags", "uint8", 1, table.flags.astype(np.uint8).tobytes()),
    ]
    binaries = {
        "points.bin": pack_sections(points),
        "people.bin": pack_sections(
            [
                ("offsets", "uint32", 1, table.people_offsets.tolist()),
                ("indices", "uint16", 1, table.people_indices.tolist()),
            ]
        ),
        "ids.bin": pack_sections([("ids", "uint8", 16, table.ids.astype(np.uint8).tobytes())]),
        "thumbhash.bin": pack_sections(
            [
                ("offsets", "uint32", 1, table.thumbhash_offsets.tolist()),
                ("bytes", "uint8", 1, table.thumbhash_bytes.astype(np.uint8).tobytes()),
            ]
        ),
        "copies.bin": pack_sections(
            [
                ("folded", "uint8", 16, table.folded.astype(np.uint8).tobytes()),
                ("winner", "uint32", 1, table.folded_winner.tolist()),
            ]
        ),
    }
    files = {name: data for name, (data, _) in binaries.items()}
    files["captions.json.gz"] = captions_bytes(table.captions)

    def entry(name: str) -> dict[str, Any]:
        e: dict[str, Any] = {"bytes": len(files[name]), "sha256": sha256_hex(files[name])}
        if name in binaries:
            e["sections"] = binaries[name][1]
        return e

    manifest = {
        "format": FORMAT,
        "version": version,
        "builtAt": built_at,
        "builder": builder_version,
        "counts": {"points": n, "waiting": int(waiting), "folded": int(table.folded.shape[0])},
        "fit": {"version": fit.version, "stars": int(fit.stars), "placed": int(fit.placed)},
        "strength": {"source": layout.strength_source},
        "files": {name: entry(name) for name in FILE_NAMES},
        "dictionaries": {
            "constellations": dictionary,
            "people": table.people,
            "cities": table.cities,
            "countries": table.countries,
            "cameras": table.cameras,
        },
    }
    files[MANIFEST] = (json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    return files


def current_version(snapshots: Path) -> str | None:
    """The version ``snapshots/current`` points at, or ``None`` when it is no symlink to a version name."""
    try:
        target = (Path(snapshots) / CURRENT).readlink()
    except OSError:  # missing, or not a symlink
        return None
    name = str(target)
    return name if VERSION_PATTERN.fullmatch(name) else None


def remove_leftovers(snapshots: Path) -> list[str]:
    """§2.3 step 1: delete every ``*.tmp``, every ``*.del`` and a ``current.new`` symlink; return their names."""
    removed = []
    for path in sorted(Path(snapshots).iterdir()):
        if path.name.endswith((TMP_SUFFIX, DEL_SUFFIX)) or path.name == CURRENT_NEW:
            _remove(path)
            removed.append(path.name)
    return removed


def _version_assets(folder: Path) -> frozenset[bytes] | None:
    """Every 16-byte asset UUID in ``ids.bin`` and ``copies.bin`` of ``folder``, or None when it cannot be read."""
    try:
        manifest = load_manifest(folder)
        check_manifest(manifest, folder_name=folder.name)
        files = manifest["files"]
        ids = bytes(read_sections(read_file(folder, manifest, "ids.bin"), files["ids.bin"])["ids"])
        folded = bytes(read_sections(read_file(folder, manifest, "copies.bin"), files["copies.bin"])["folded"])
    except (OSError, KeyError, ValueError, SnapshotError):
        return None
    return frozenset(
        [ids[i : i + 16] for i in range(0, len(ids), 16)] + [folded[i : i + 16] for i in range(0, len(folded), 16)]
    )


def cleanup(snapshots: Path, keep: int = KEEP) -> list[str]:
    """§2.3 step 7: keep ``current`` and the newest ``keep`` versions that show nothing ``current``
    misses; delete the rest. Nothing is deleted when ``current`` cannot be read, except with ``keep=0`` and no
    ``current``.

    Each other version is renamed to ``<v>.del`` first, so a reader never sees a half-deleted version (a ``.del`` name
    does not match the version pattern). Returns the deleted versions.
    """
    snapshots = Path(snapshots)
    versions = sorted(
        p.name for p in snapshots.iterdir() if VERSION_PATTERN.fullmatch(p.name) and p.is_dir() and not p.is_symlink()
    )
    kept = set(versions[-keep:] if keep > 0 else [])
    current = current_version(snapshots)
    if keep > 0 or current is not None:  # forget_photos() took ``current`` away first: then every version goes
        if current not in versions or (shown := _version_assets(snapshots / current)) is None:
            return []
        kept.add(current)
    for v in kept - {current}:
        assets = _version_assets(snapshots / v)
        if assets is None or not assets <= shown:
            kept.discard(v)
    removed = [v for v in versions if v not in kept]
    for v in removed:
        if current_version(snapshots) != current:  # manual rollback during cleanup
            return removed[: removed.index(v)]
        gone = snapshots / (v + DEL_SUFFIX)
        (snapshots / v).rename(gone)
        _fsync_dir(snapshots)
        shutil.rmtree(gone)
    return removed


# ---------------------------------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------------------------------


def _utc(t: datetime) -> datetime:
    if t.tzinfo is None:
        raise SnapshotWriteError("started_at has no time zone; pass an aware datetime")
    return t.astimezone(UTC)


def _check_layout(layout: Layout, n: int) -> None:
    shapes = {
        "umap2": (layout.umap2, (n, 2)),
        "umap3": (layout.umap3, (n, 3)),
        "constellation": (layout.constellation, (n,)),
        "strength": (layout.strength, (n,)),
    }
    for field, (a, shape) in shapes.items():
        if np.shape(a) != shape:
            raise SnapshotWriteError(f"layout.{field}: expected shape {shape}")
    if not np.issubdtype(np.asarray(layout.constellation).dtype, np.integer):
        raise SnapshotWriteError("layout.constellation: expected integers")
    if np.asarray(layout.strength).dtype != np.uint8:
        raise SnapshotWriteError("layout.strength: expected uint8")
    if layout.strength_source not in ("soft", "probabilities"):
        raise SnapshotWriteError("layout.strength_source: expected soft or probabilities")


def _constellations(layout: Layout, names: Mapping[int, ConstellationName]) -> tuple[list[dict[str, Any]], np.ndarray]:
    """The ``constellations`` dictionary (§11.2) and the ``constellation`` column, both from the layout's ids."""
    ids = np.asarray(layout.constellation).astype(np.int64)
    if (ids == 0).any():
        raise SnapshotWriteError("layout.constellation: 0 is neither a constellation id (>= 1) nor noise (< 0)")
    member = ids > 0
    used = np.unique(ids[member])  # sorted ascending: the dictionary order of §4.3; empty ones never appear
    if used.size > MAX_ENTRIES:
        # §12: fail before writing anything, so `current` keeps the last good version.
        raise SnapshotWriteError(
            f"dictionary constellations has {used.size} entries, more than the {MAX_ENTRIES} a uint16 column can index"
        )
    missing = sum(1 for c in used.tolist() if c not in names)
    if missing:
        raise SnapshotWriteError(f"{missing} constellation ids of the layout have no name entry")

    index = np.searchsorted(used, ids)
    column = np.full(ids.shape, NONE, dtype=np.uint16)
    column[member] = index[member]

    # Centroids are means of the coordinates as stored (float32), so check rule 9 compares like with like.
    u2 = np.asarray(layout.umap2, dtype=np.float32).astype(np.float64)
    u3 = np.asarray(layout.umap3, dtype=np.float32).astype(np.float64)
    k = used.size
    size = np.bincount(index[member], minlength=k)
    sum2 = [np.bincount(index[member], weights=u2[member, d], minlength=k) for d in range(2)]
    sum3 = [np.bincount(index[member], weights=u3[member, d], minlength=k) for d in range(3)]

    dictionary = []
    for i, c in enumerate(used.tolist()):
        e = names[c]
        dictionary.append(
            {
                "key": f"k:{c}",
                "name": e.name,
                "nameSource": e.name_source,
                "muted": bool(e.muted),
                "size": int(size[i]),
                "centroid2": [float(s[i] / size[i]) for s in sum2],
                "centroid3": [float(s[i] / size[i]) for s in sum3],
            }
        )
    return dictionary, column


def _check(folder: Path, version: str) -> None:
    """§2.3 step 4: every rule of §13.2. The folder is still ``<version>.tmp``, so rule 2 compares with ``version``."""
    try:
        manifest = load_manifest(folder)
        check_manifest(manifest, folder_name=version)
        check_files(folder, manifest)
    except SnapshotError as e:
        raise SnapshotWriteError(f"the new snapshot fails its check, current unchanged: {e}", rule=e.rule) from e


def _write_file(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    try:
        os.fchmod(fd, FILE_MODE)  # the umask may have taken bits away from the mode above
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()

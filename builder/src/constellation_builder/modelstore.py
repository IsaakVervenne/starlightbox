"""Saved fits: ``<data>/models/<fit-version>/``.

One folder per full fit, named by its fit version (snapshot.md §2.2 pattern):

=================  ==============================================================================================
``pca.pkl``        pickle of the fitted ``sklearn.decomposition.PCA``
``umap.pkl``       pickle of ``{"2d", "3d", "10d"} → umap.UMAP``. One pickle for the three: they share the PCA output
                   and the kNN search index, and one pickle stores each shared object once instead of keeping
                   three separate copies on disk
``clusterer.pkl``  pickle of the fitted ``hdbscan.HDBSCAN`` (with prediction data)
``fit.json``       fit time, star count, parameters (with the embedding width), strength source, step times and
                   the installed versions of :data:`PINNED`
``ids.npy``        (n, 16) uint8, each star's asset UUID (snapshot.md §7 byte order)
``umap2.npy`` …    (n, 2), (n, 3), (n, 10) float32 coordinates (``umap2``, ``umap3``, ``umap10``)
``labels.npy``     (n,) int32, HDBSCAN cluster, -1 for noise
``strength.npy``   (n,) uint8, the fitted stars' strength
``assignment.npz`` what the next build needs besides the models (:class:`SavedAssignment`): the stable
                   constellation id of every fitted star, the stars placed since the fit (coordinates, id, strength),
                   the id counter, the names per id and each id's predecessors. Written with the fit, then
                   replaced on every incremental build
=================  ==============================================================================================

The ``.npy`` files are plain arrays (``allow_pickle=False``), so a refit can start from the old coordinates even when
the pickles no longer load after an upgrade (:func:`load_arrays`). The 10D coordinates live only here, never in a
snapshot (snapshot.md §11.1). A flat fit (:mod:`constellation_builder.fit`: a library too small for constellations) has
the same files; its pickles hold ``None``.

Writing follows snapshot.md §2.3: write into ``<version>.tmp/``, ``fsync`` every file and the folder, rename. A crash
leaves only a ``.tmp`` folder, which never matches the version pattern, so it is never loaded and the next save deletes
it. Cleanup keeps the newest :data:`KEEP` fits by name plus the one in use, and renames a folder to ``.del`` before it
deletes it, so a reader never sees a half-deleted fit.

``assignment.npz`` is the one file that changes after the fit: each incremental build replaces it (write a ``.tmp``
next to it, ``fsync``, rename), so a reader sees the old or the new one, never half of one. It holds plain arrays only;
the names and the predecessors go in as UTF-8 JSON bytes, because ``allow_pickle=False`` cannot load an object array.
An assignment saved by an older version has no predecessors and loads with none.

Coordinates that are not finite are never saved. A fit that holds some all the same (from elsewhere, or a damaged file)
does not :func:`load`, so the caller refits; its arrays and assignment still do, for the ids and the good coordinates.

Nothing here logs data: reasons and log lines name files, packages and versions only.
"""

from __future__ import annotations

import io
import json
import logging
import os
import pickle
import shutil
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
from constellation_core.snapshot import VERSION_PATTERN

from constellation_builder.fit import SPACES, Fit, finite_rows, fit_width, is_flat

log = logging.getLogger(__name__)

FORMAT = 1
#: How many fit folders (newest by name) cleanup keeps, on top of the one in use.
KEEP = 2
#: Packages whose versions a pickle depends on. Any change makes :func:`load` refuse the fit.
PINNED = ("umap-learn", "numba", "llvmlite", "numpy", "scipy", "scikit-learn", "hdbscan", "pynndescent")

PICKLES = ("pca.pkl", "umap.pkl", "clusterer.pkl")
FIT_JSON = "fit.json"
ASSIGNMENT = "assignment.npz"
_DIMS = {"2d": 2, "3d": 3, "10d": 10}
_COORD_FILES = {space: f"umap{_DIMS[space]}.npy" for space in SPACES}


class ModelStoreError(RuntimeError):
    """A fit that cannot be saved. The message names a file or field, never a value."""


@dataclass(eq=False)
class SavedArrays:
    """The plain-array part of a saved fit: enough for a refit's ``init``, whatever the installed versions."""

    version: str
    path: Path
    meta: dict[str, Any]  #: the parsed ``fit.json``
    ids: np.ndarray  #: (n, 16) uint8
    coords: dict[str, np.ndarray]  #: ``"2d"``, ``"3d"``, ``"10d"`` → (n, dims) float32
    labels: np.ndarray  #: (n,) int32
    strength: np.ndarray  #: (n,) uint8

    @property
    def width(self) -> int:
        """The width of the embeddings the fit was made from."""
        return fit_width(self._params)

    @property
    def flat(self) -> bool:
        return is_flat(self._params)

    @property
    def _params(self) -> dict[str, Any]:
        params = self.meta.get("params")
        return params if isinstance(params, dict) else {}


@dataclass(eq=False)
class SavedFit:
    """A saved fit with its models loaded."""

    fit: Fit
    ids: np.ndarray  #: (n, 16) uint8, in the row order of ``fit``
    path: Path


@dataclass(eq=False)
class SavedAssignment:
    """The stable side of a fit: constellation ids, placed stars, the id counter and the names.

    The names are the builder's own (c-TF-IDF, before the override file), keyed by stable id; ``None`` is a
    constellation that got no name. ``placed_*`` rows are stars that are not in the fit, so their ids never occur in
    the fit's ``ids.npy``.
    """

    constellation: np.ndarray  #: (n,) int64, stable id (≥ 1) of each fitted star in fit row order, -1 for noise
    placed_ids: np.ndarray  #: (m, 16) uint8, stars placed with ``transform()`` since the fit
    placed_coords: dict[str, np.ndarray]  #: ``"2d"``, ``"3d"``, ``"10d"`` → (m, dims) float32
    placed_constellation: np.ndarray  #: (m,) int64, stable id or -1
    placed_strength: np.ndarray  #: (m,) uint8
    counter: int  #: the largest constellation id ever issued
    names: dict[int, str | None]  #: stable id → name
    #: stable id → older ids whose override entry it may use, nearest first (matching.predecessors, ADR 0007)
    predecessors: dict[int, tuple[int, ...]] = field(default_factory=dict)


class Loaded(NamedTuple):
    """What :func:`load` returns: the fit, or ``None`` and the reason the caller must refit."""

    saved: SavedFit | None
    reason: str | None


# ---------------------------------------------------------------------------------------------------------------------
# Paths and versions
# ---------------------------------------------------------------------------------------------------------------------


def models_dir(data: Path) -> Path:
    return Path(data) / "models"


def installed_versions() -> dict[str, str | None]:
    """The installed version of each :data:`PINNED` package (``None`` when one is missing)."""
    out: dict[str, str | None] = {}
    for name in PINNED:
        try:
            out[name] = version(name)
        except PackageNotFoundError:
            out[name] = None
    return out


def versions(data: Path) -> list[str]:
    """The complete saved fits, oldest first. ``.tmp`` and ``.del`` folders never match the pattern."""
    root = models_dir(data)
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and VERSION_PATTERN.fullmatch(p.name))


def newest(data: Path) -> str | None:
    found = versions(data)
    return found[-1] if found else None


# ---------------------------------------------------------------------------------------------------------------------
# Save
# ---------------------------------------------------------------------------------------------------------------------


def save(
    data: Path,
    fit: Fit,
    ids: np.ndarray,
    *,
    in_use: str | None = None,
    assignment: SavedAssignment | None = None,
) -> Path:
    """Save ``fit`` with each star's asset id; returns the fit's folder. Then cleans up (keeps :data:`KEEP` plus
    ``in_use``, the fit version the current snapshot was built from, if any).

    ``assignment`` goes into the same folder before the rename, so a new fit never appears without it."""
    if not VERSION_PATTERN.fullmatch(fit.version):
        raise ModelStoreError("fit.version does not match the version pattern")
    ids = np.ascontiguousarray(ids, dtype=np.uint8)
    if ids.shape != (fit.stars, 16):
        raise ModelStoreError("ids: expected one 16-byte id per star")
    if not finite_rows(fit.coords).all():
        raise ModelStoreError("fit: coordinates that are not finite")
    root = models_dir(data)
    root.mkdir(parents=True, exist_ok=True)
    _remove_leftovers(root)
    final = root / fit.version
    if final.exists():
        raise ModelStoreError(f"models/{fit.version} exists already")
    tmp = root / f"{fit.version}.tmp"
    tmp.mkdir()

    _write_pickle(tmp / "pca.pkl", fit.pca)
    _write_pickle(tmp / "umap.pkl", {space: fit.umaps[space] for space in SPACES})
    _write_pickle(tmp / "clusterer.pkl", fit.clusterer)
    _write_npy(tmp / "ids.npy", ids)
    for space in SPACES:
        _write_npy(tmp / _COORD_FILES[space], np.ascontiguousarray(fit.coords[space], dtype=np.float32))
    _write_npy(tmp / "labels.npy", np.ascontiguousarray(fit.labels, dtype=np.int32))
    _write_npy(tmp / "strength.npy", np.ascontiguousarray(fit.strength, dtype=np.uint8))
    if assignment is not None:
        _write_bytes(tmp / ASSIGNMENT, _assignment_bytes(assignment, fit.stars))
    # fit.json last: a folder with fit.json was written completely (the rename is what makes it visible, though).
    _write_bytes(tmp / FIT_JSON, json.dumps(_meta(fit), indent=2, sort_keys=True).encode() + b"\n")

    _fsync_dir(tmp)
    tmp.rename(final)
    _fsync_dir(root)
    log.info("models: saved fit %s (%d stars)", fit.version, fit.stars)
    cleanup(data, in_use=in_use)
    return final


def cleanup(data: Path, *, in_use: str | None = None, keep: int = KEEP) -> list[str]:
    """Delete all but the ``keep`` newest fits and ``in_use``; also crash leftovers. Returns the versions deleted."""
    root = models_dir(data)
    if not root.is_dir():
        return []
    _remove_leftovers(root)
    found = versions(data)
    kept = set(found[-keep:]) if keep > 0 else set()
    if in_use is not None:
        kept.add(in_use)
    gone = [v for v in found if v not in kept]
    for v in gone:
        # Rename first: a .del name no longer matches the version pattern, so nothing loads a half-deleted fit.
        doomed = root / f"{v}.del"
        (root / v).rename(doomed)
        shutil.rmtree(doomed)
    if gone:
        _fsync_dir(root)
        log.info("models: removed %d old fit(s), kept %d", len(gone), len(kept & set(found)))
    return gone


# ---------------------------------------------------------------------------------------------------------------------
# Load
# ---------------------------------------------------------------------------------------------------------------------


def load_arrays(data: Path, fit_version: str | None = None) -> SavedArrays | None:
    """The plain arrays and ``fit.json`` of a saved fit (newest when ``fit_version`` is ``None``); ``None`` when there
    is none or it is incomplete. Never unpickles anything."""
    v = fit_version or newest(data)
    if v is None or not VERSION_PATTERN.fullmatch(v):
        return None
    folder = models_dir(data) / v
    try:
        meta = json.loads((folder / FIT_JSON).read_text())
        ids = np.load(folder / "ids.npy", allow_pickle=False)
        coords = {space: np.load(folder / _COORD_FILES[space], allow_pickle=False) for space in SPACES}
        labels = np.load(folder / "labels.npy", allow_pickle=False)
        strength = np.load(folder / "strength.npy", allow_pickle=False)
    except (OSError, ValueError):
        return None
    # A fit.json that parses but is no object, or a 0-d ids array, is as incomplete as a missing file.
    if not isinstance(meta, dict) or ids.ndim != 2:
        return None
    n = ids.shape[0]
    shapes_ok = (
        ids.shape == (n, 16)
        and all(coords[s].shape == (n, _DIMS[s]) for s in SPACES)
        and labels.shape == (n,)
        and strength.shape == (n,)
        and meta.get("stars") == n
    )
    if not shapes_ok:
        return None
    return SavedArrays(v, folder, meta, ids, coords, labels, strength)


def load(data: Path, fit_version: str | None = None) -> Loaded:
    """Load a saved fit with its models (newest when ``fit_version`` is ``None``).

    Returns ``(None, reason)`` when there is no fit, a file is missing or broken, any pickle fails to load, a
    :data:`PINNED` package's installed version differs from the one the fit was saved with, or a star's coordinates are
    not finite (its models hold the same ones, and would spread them to new stars). The caller then refits.
    """
    v = fit_version or newest(data)
    if v is None:
        return Loaded(None, "no saved fit")
    if not VERSION_PATTERN.fullmatch(v):
        return Loaded(None, "not a fit version")
    arrays = load_arrays(data, v)
    if arrays is None:
        return Loaded(None, f"models/{v} is missing or incomplete")
    meta = arrays.meta
    if meta.get("format") != FORMAT:
        return Loaded(None, f"models/{v}: unknown format")
    saved_with = meta.get("packages") or {}
    now = installed_versions()
    changed = [f"{p} {saved_with.get(p)} → {now[p]}" for p in PINNED if saved_with.get(p) != now[p]]
    if changed:
        return Loaded(None, "pinned versions changed: " + ", ".join(changed))
    if bad := int((~finite_rows(arrays.coords)).sum()):
        return Loaded(None, f"models/{v}: {bad} of {len(arrays.ids)} stars have coordinates that are not finite")

    models: dict[str, Any] = {}
    for name in PICKLES:
        try:
            with (arrays.path / name).open("rb") as f:
                models[name] = pickle.load(f)
        except Exception as exc:  # any unpickling failure means: refit
            return Loaded(None, f"{name} does not load ({type(exc).__name__})")
    umaps = models["umap.pkl"]
    if not isinstance(umaps, dict) or set(umaps) != set(SPACES):
        return Loaded(None, "umap.pkl does not hold the three UMAPs")

    strength = meta.get("strength") or {}
    fit = Fit(
        version=v,
        started_at=str(meta.get("started_at")),
        pca=models["pca.pkl"],
        umaps=umaps,
        clusterer=models["clusterer.pkl"],
        coords=arrays.coords,
        labels=arrays.labels,
        strength=arrays.strength,
        strength_source=strength.get("source"),
        strength_seconds=float(strength.get("seconds", 0.0)),
        strength_note=str(strength.get("note", "")),
        params=meta.get("params") or {},
        seconds=meta.get("seconds") or {},
    )
    log.info("models: loaded fit %s (%d stars)", v, fit.stars)
    return Loaded(SavedFit(fit, arrays.ids, arrays.path), None)


# ---------------------------------------------------------------------------------------------------------------------
# Assignment
# ---------------------------------------------------------------------------------------------------------------------


def save_assignment(folder: Path, assignment: SavedAssignment, stars: int) -> None:
    """Replace ``assignment.npz`` in a saved fit's ``folder`` (``stars`` = the fit's star count), atomically."""
    payload = _assignment_bytes(assignment, stars)
    tmp = folder / f"{ASSIGNMENT}.tmp"
    _write_bytes(tmp, payload)
    tmp.replace(folder / ASSIGNMENT)
    _fsync_dir(folder)
    log.info("models: saved assignment of fit %s (%d placed)", folder.name, assignment.placed_ids.shape[0])


def load_assignment(folder: Path, stars: int) -> SavedAssignment | None:
    """The assignment of the saved fit in ``folder`` (``stars`` = its star count); ``None`` when it is missing or
    does not fit the rules of :class:`SavedAssignment`. Never unpickles anything."""
    try:
        with np.load(folder / ASSIGNMENT, allow_pickle=False) as z:
            arrays = {name: z[name] for name in z.files}
        names_raw = json.loads(arrays["names"].tobytes().decode("utf-8"))
        pred_raw = json.loads(arrays["predecessors"].tobytes().decode("utf-8")) if "predecessors" in arrays else {}
        counter = int(arrays["counter"].reshape(-1)[0])
        out = SavedAssignment(
            constellation=arrays["constellation"].astype(np.int64),
            placed_ids=arrays["placed_ids"],
            placed_coords={space: arrays[f"placed_{_COORD_FILES[space][:-4]}"] for space in SPACES},
            placed_constellation=arrays["placed_constellation"].astype(np.int64),
            placed_strength=arrays["placed_strength"],
            counter=counter,
            names={int(k): (None if v is None else str(v)) for k, v in names_raw.items()},
            predecessors={int(k): tuple(int(p) for p in v) for k, v in pred_raw.items()},
        )
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None
    try:
        _check_assignment(out, stars)
    except ModelStoreError:
        return None
    return out


def _check_assignment(a: SavedAssignment, stars: int) -> None:
    m = a.placed_ids.shape[0] if a.placed_ids.ndim == 2 else -1
    if a.constellation.shape != (stars,):
        raise ModelStoreError("assignment: expected one constellation id per fitted star")
    if a.placed_ids.dtype != np.uint8 or a.placed_ids.shape != (m, 16):
        raise ModelStoreError("assignment: placed ids must be (m, 16) uint8")
    if any(a.placed_coords[s].shape != (m, _DIMS[s]) for s in SPACES):
        raise ModelStoreError("assignment: placed coordinates do not match the placed ids")
    if a.placed_constellation.shape != (m,) or a.placed_strength.shape != (m,) or a.placed_strength.dtype != np.uint8:
        raise ModelStoreError("assignment: placed constellation or strength do not match the placed ids")
    ids = np.concatenate([a.constellation, a.placed_constellation])
    if ((ids < 1) & (ids != -1)).any():
        raise ModelStoreError("assignment: a constellation id below 1 that is not noise")
    if a.counter < 0 or (ids.size and int(ids.max()) > a.counter):
        raise ModelStoreError("assignment: counter below a constellation id")
    if any(k < 1 or k > a.counter for k in a.names):
        raise ModelStoreError("assignment: a name for an id that was never issued")
    for k, older in a.predecessors.items():
        # Ids only grow, so a predecessor is always an older (lower) id; anything else is a broken file.
        if not 1 <= k <= a.counter or not older or any(not 1 <= p < k for p in older):
            raise ModelStoreError("assignment: a predecessor that is not an older issued id")


def _assignment_bytes(a: SavedAssignment, stars: int) -> bytes:
    a = SavedAssignment(
        constellation=np.ascontiguousarray(a.constellation, dtype=np.int64),
        placed_ids=np.ascontiguousarray(a.placed_ids, dtype=np.uint8).reshape(-1, 16),
        placed_coords={s: np.ascontiguousarray(a.placed_coords[s], dtype=np.float32) for s in SPACES},
        placed_constellation=np.ascontiguousarray(a.placed_constellation, dtype=np.int64),
        placed_strength=np.ascontiguousarray(a.placed_strength, dtype=np.uint8),
        counter=int(a.counter),
        names={int(k): v for k, v in a.names.items()},
        predecessors={int(k): tuple(int(p) for p in v) for k, v in a.predecessors.items()},
    )
    _check_assignment(a, stars)
    # Only here, not in the check above: an assignment that holds some still loads, for its ids and names.
    if not finite_rows(a.placed_coords).all():
        raise ModelStoreError("assignment: placed coordinates that are not finite")
    names = json.dumps({str(k): a.names[k] for k in sorted(a.names)}, ensure_ascii=False, sort_keys=True)
    preds = json.dumps({str(k): list(a.predecessors[k]) for k in sorted(a.predecessors)}, sort_keys=True)
    buf = io.BytesIO()
    np.savez(
        buf,
        constellation=a.constellation,
        placed_ids=a.placed_ids,
        **{f"placed_{_COORD_FILES[s][:-4]}": a.placed_coords[s] for s in SPACES},
        placed_constellation=a.placed_constellation,
        placed_strength=a.placed_strength,
        counter=np.array([a.counter], dtype=np.int64),
        names=np.frombuffer(names.encode("utf-8"), dtype=np.uint8),
        predecessors=np.frombuffer(preds.encode("utf-8"), dtype=np.uint8),
    )
    return buf.getvalue()


# ---------------------------------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------------------------------


def _meta(fit: Fit) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "version": fit.version,
        "started_at": fit.started_at,
        "stars": fit.stars,
        "clusters": fit.clusters,
        "noise_fraction": round(fit.noise_fraction, 4),
        "params": fit.params,
        "strength": {"source": fit.strength_source, "seconds": fit.strength_seconds, "note": fit.strength_note},
        "seconds": fit.seconds,
        "packages": installed_versions(),
    }


def _remove_leftovers(root: Path) -> None:
    for p in root.iterdir():
        if p.is_dir() and p.name.endswith((".tmp", ".del")):
            shutil.rmtree(p)


def _write_bytes(path: Path, data: bytes) -> None:
    with path.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _write_pickle(path: Path, obj: Any) -> None:
    with path.open("wb") as f:
        pickle.dump(obj, f, protocol=pickle.HIGHEST_PROTOCOL)
        f.flush()
        os.fsync(f.fileno())


def _write_npy(path: Path, a: np.ndarray) -> None:
    with path.open("wb") as f:
        np.save(f, a, allow_pickle=False)
        f.flush()
        os.fsync(f.fileno())


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

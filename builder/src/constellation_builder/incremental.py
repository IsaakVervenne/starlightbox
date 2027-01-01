"""Incremental placement and the refit path.

Every build lays out the current stars in one of three ways, chosen by :func:`decide`:

- **first build** (no saved fit): :func:`~constellation_builder.fit.full_fit`, ids 1 … k from the matching rules.
- **incremental** (a saved fit that loads, at most 5 % of the current stars not in it, and at most 5 % of the fitted
  stars removed): the fit's stars keep their stored coordinates, constellation and strength; stars placed by an earlier
  incremental build keep theirs; new stars go through PCA → ``transform()`` into the 2D, 3D and 10D UMAP →
  ``approximate_predict`` on the 10D coordinates. Deleted stars are dropped. ``fit.placed`` is the number of stars
  not in the fit.
- **refit** (more than 5 % new, more than 5 % of the saved fit removed, ``--full``, models that do not load, changed
  pinned versions, or no saved assignment): ``full_fit`` with ``init=`` for 2D, 3D and 10D and :data:`REFIT_EPOCHS`. A
  star that has old coordinates (fitted or placed) starts there; a new star starts at its ``transform()`` coordinates,
  or, when the models did not load, at the coordinates of its nearest star by cosine plus a small jitter. Then
  :func:`~constellation_builder.matching.match` against the latest assignment (fitted and placed stars, noise
  included) with the stored id counter, and the names of the kept ids carried over. A fresh id that
  matches a lost id at Jaccard ≥ 0.3 inherits its name and override (ADR 0007); the inheritance is saved with
  the assignment (``predecessors``), so later builds still find the override. The matching report goes to the log on
  every refit.

**A star without a place.** ``transform()`` can give NaN for a new star that is identical to 15 or more fitted ones
(:func:`_beside_nearest`), and a store can be damaged. Such a star gets a place next to its nearest star, in every
space, and the build goes on. A saved fit with coordinates that are not finite does not load, so that is a refit.

**Another model in Immich.** When the embeddings are not as wide as the saved fit's, that is a refit: the old
fit's models cannot take them, so new stars start at their nearest star, and everything else is as in any refit. While
Immich is still computing the new embeddings, :func:`decide` raises :class:`StillComputing`, so nothing is published.

A model with the *same* width gives numbers that mean something else: the old fit would place new stars at random. So
:func:`run` compares a sample of the fitted stars with the PCA output their UMAPs keep (:func:`embeddings_match`) and
refits in the same way when they have nothing in common. Immich empties the table for that change too, and for "Smart
Search → All" with the model it has, so a map that lost many fitted stars waits as well while photos have no embedding.

**Small libraries.** Below :data:`~constellation_builder.fit.MIN_FIT_STARS` stars a full fit is flat: no models
and no constellations. A flat fit is never built upon, because it has nothing to place a star with: every build makes a
new fit, flat again or, once there are enough stars, a real one. A library that shrinks below the minimum keeps its real
fit and is laid out incrementally, so its constellations stay.

There is no age rule: a refit with no new photos only reshuffles ids. The 5 % value was not measured,
so every build logs the shares of stars not in the fit and removed from the fit, to tune it later.

The coordinates are the model's own: umap-learn rescales an ``init`` array to [0, 10] per axis before optimising, so
a refit's map is in a new frame (position and scale), but keeps its shape. The *Meaning* layout centres the map on
its median and scales it uniformly (contracts §6.1), so position and scale do not show. Because the rescale is per
axis, stored coordinates and ``transform()`` output need no alignment to serve as the next ``init``.

What the next build needs is saved by :func:`commit`, after the snapshot is published: a refit or first build
saves the fit with its assignment, an incremental build replaces only the assignment (placed stars' coordinates,
constellation and strength, the counter, the names and the predecessors; modelstore ``assignment.npz``).

Logging: mode, reason, counts and times only. Nothing logs data.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import numpy as np

from constellation_builder import modelstore
from constellation_builder.extract import ExtractError
from constellation_builder.fit import (
    MIN_FIT_STARS,
    SPACES,
    THREADS,
    Fit,
    StrengthSource,
    finite_rows,
    full_fit,
    quantise,
)
from constellation_builder.matching import NOISE, Assignment, Matching, MatchReport, carry, match, predecessors
from constellation_builder.modelstore import SavedArrays, SavedAssignment, SavedFit
from constellation_builder.writer import FitInfo, Layout

log = logging.getLogger(__name__)

#: A refit follows when more than this share of the current stars is not in the saved fit, or more than this share of
#: the saved fit's stars was removed. Not measured; compared exactly in integers as
#: ``placed * 20 > stars`` and ``removed * 20 > fitted``.
REFIT_SHARE = 0.05
#: UMAP epochs of a refit, in all three spaces. umap-learn's own default is 200 above 10,000 points and 500 below.
#: Starting from the old coordinates, 500 epochs let whole constellations drift: on the synthetic stars (1.8k) the
#: median 2D move after an 8 % refit was 10.6 % of the map's diameter at 500 and 5.9 % at 200. Fixing 200 keeps the
#: default of a large library and makes small ones (and the tests) behave the same.
REFIT_EPOCHS = 200
#: Jitter of the nearest-neighbour start, as a share of each axis's standard deviation: enough to separate stars that
#: start on the same point, far below the distance between constellations.
JITTER = 1e-3
#: Rows of new stars per block in the nearest-neighbour search (a block-by-all-old-stars float32 matrix: 256 by 50k is
#: about 50 MB).
NEAREST_BLOCK = 256
#: Fitted stars :func:`embeddings_match` compares, and the fewest it judges by.
MODEL_SAMPLE = 256
MODEL_SAMPLE_MIN = 20
#: Median cosine below which the embeddings come from another model. The same model gives almost 1, also after Immich
#: v4's rounding to half precision and after new thumbnails; two models have unrelated axes and give about 0.
MODEL_COSINE = 0.5

Kind = Literal["first", "incremental", "refit"]
Start = Literal["none", "transform", "nearest"]
_DIMS = {"2d": 2, "3d": 3, "10d": 10}


class StillComputing(ExtractError):
    """Immich lost its embeddings (another model) and too few photos have a new one yet: no map now, the old one stays.

    An :class:`~constellation_builder.extract.ExtractError`, because the extract is what is unfinished; its message
    holds widths and counts only, so it is safe to log."""


# ---------------------------------------------------------------------------------------------------------------------
# State and decision
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(eq=False)
class StoreState:
    """What the model store holds for this build, read once by :func:`read_store`; :func:`decide` only reads it."""

    arrays: SavedArrays | None  #: the newest fit's plain arrays (old coordinates), ``None`` when there is none
    saved: SavedFit | None  #: the same fit with its models, ``None`` when they do not load
    load_reason: str | None  #: why ``saved`` is ``None``
    assignment: SavedAssignment | None  #: the newest fit's assignment, ``None`` when missing or inconsistent
    counter_floor: int = 0  #: the largest id counter in any saved assignment: ids stay unique when one is lost

    @property
    def fitted_ids(self) -> np.ndarray:
        return self.arrays.ids if self.arrays is not None else np.empty((0, 16), np.uint8)


@dataclass(frozen=True)
class Mode:
    """How this build lays out the stars, and why (for the log)."""

    kind: Kind
    reason: str
    stars: int  #: current stars
    placed: int  #: current stars that are not in the saved fit (all of them on a first build)
    start: Start  #: where a refit's new stars start: their ``transform()`` output or their nearest old star
    removed: int = 0  #: saved fit stars that are no longer in the current stars (0 on a first build)
    fitted: int = 0  #: stars in the saved fit (0 on a first build)

    @property
    def placed_share(self) -> float:
        return self.placed / self.stars if self.stars else 0.0

    @property
    def removed_share(self) -> float:
        return self.removed / self.fitted if self.fitted else 0.0

    def __str__(self) -> str:
        base = (
            f"{self.kind} ({self.reason}); {self.placed} of {self.stars} stars "
            f"({self.placed_share:.1%}) not in the saved fit"
        )
        if self.fitted:
            return f"{base}, {self.removed} of {self.fitted} ({self.removed_share:.1%}) removed from the saved fit"
        return base


def read_store(data: Path) -> StoreState:
    """Read the newest saved fit (arrays, models, assignment) of ``data``. Never raises on a broken store: whatever
    does not load is ``None`` with a reason, and :func:`decide` refits."""
    floor = _counter_floor(data)
    v = modelstore.newest(data)
    if v is None:
        return StoreState(None, None, "no saved fit", None, floor)
    arrays = modelstore.load_arrays(data, v)
    if arrays is None:
        return StoreState(None, None, f"models/{v} is missing or incomplete", None, floor)
    saved, reason = modelstore.load(data, v)
    assignment = modelstore.load_assignment(arrays.path, int(arrays.ids.shape[0]))
    if assignment is not None and not _consistent(arrays, assignment):
        log.warning("layout: the assignment of fit %s does not match its labels; ignoring it", v)
        assignment = None
    return StoreState(arrays, saved, reason, assignment, floor)


def decide(
    state: StoreState,
    points: np.ndarray,
    force_full: bool = False,
    *,
    width: int | None = None,
    waiting: int | None = None,
    same_model: bool = True,
) -> Mode:
    """Incremental, refit or first build for the stars ``points`` ((n, 16) uint8 asset ids). Pure.

    ``width`` is the embeddings' width; ``None`` means the saved fit's. ``waiting`` is the number of photos without an
    embedding (``Extract.waiting``), ``None`` when the caller does not know it. ``same_model`` is
    :func:`embeddings_match`'s answer.

    No saved fit → first build. Then a refit on ``--full``, on models that did not load (a corrupt pickle, changed
    pinned versions), on a missing assignment, when more than :data:`REFIT_SHARE` of the current stars are not in the
    fit, or when more than :data:`REFIT_SHARE` of the saved fit's stars were removed. Otherwise incremental. No rule
    looks at the fit's age.

    Another width or model refits too, or raises :class:`StillComputing` (not with ``--full``) while Immich is not done.
    A flat fit is always replaced. Neither starts from ``transform()``. With the same model, :class:`StillComputing`
    needs both more than :data:`REFIT_SHARE` of the fit gone and more than :data:`REFIT_SHARE` of the photos waiting.
    """
    n = int(points.shape[0])
    too_few = f"{n} stars are too few for constellations ({MIN_FIT_STARS} needed)"
    if state.arrays is None:
        reason = state.load_reason or "no saved fit"
        return Mode("first", f"{reason}; {too_few}" if n < MIN_FIT_STARS else reason, n, n, "none")
    fitted_n = int(state.fitted_ids.shape[0])
    kept_from_fit = int(_member(points, state.fitted_ids).sum())
    placed = n - kept_from_fit
    removed = fitted_n - kept_from_fit
    other_width = width is not None and width != state.arrays.width
    if other_width or not same_model:
        if other_width:
            reason = (
                f"the embeddings are {width} numbers wide and the saved fit's were {state.arrays.width}: another model "
                "was chosen in Immich"
            )
        else:
            reason = "the embeddings do not resemble the saved fit's: another model was chosen in Immich"
        if not force_full:
            _check_computed(reason, n, removed, fitted_n, waiting)
        start: Start = "none" if state.arrays.flat else "nearest"
        return Mode(
            "refit", f"{reason}; {too_few}" if n < MIN_FIT_STARS else reason, n, placed, start, removed, fitted_n
        )
    if state.arrays.flat:
        reason = too_few if n < MIN_FIT_STARS else f"{n} stars are enough for constellations now"
        return Mode("refit", "--full" if force_full else reason, n, placed, "none", removed, fitted_n)
    start = "transform" if state.saved is not None else "nearest"
    if force_full:
        return Mode("refit", "--full", n, placed, start, removed, fitted_n)
    if waiting is not None and removed * 20 > fitted_n:
        _check_computed(f"{removed} of the {fitted_n} photos in the saved fit are gone", n, removed, fitted_n, waiting)
    if state.saved is None:
        return Mode("refit", state.load_reason or "the saved models do not load", n, placed, start, removed, fitted_n)
    if state.assignment is None:
        return Mode("refit", "no saved assignment", n, placed, start, removed, fitted_n)
    # REFIT_SHARE, exact in integers: 5.0 % stays incremental, 5.1 % refits.
    new_refit = placed * 20 > n
    removed_refit = removed * 20 > fitted_n
    # A fit of fewer than MIN_FIT_STARS stars has no constellations. The saved one has, so keep it: source rules
    # that leave out nearly everything must not take them away (explicit --full above still refits).
    if (new_refit or removed_refit) and n < MIN_FIT_STARS:
        return Mode(
            "incremental",
            f"more than {REFIT_SHARE:.0%} of the stars are new or removed since the fit, but {too_few}",
            n,
            placed,
            start,
            removed,
            fitted_n,
        )
    if new_refit and removed_refit:
        return Mode(
            "refit",
            f"more than {REFIT_SHARE:.0%} of the stars are new and more than {REFIT_SHARE:.0%} of the saved fit "
            "was removed",
            n,
            placed,
            start,
            removed,
            fitted_n,
        )
    if new_refit:
        return Mode(
            "refit",
            f"more than {REFIT_SHARE:.0%} of the stars are new since the fit",
            n,
            placed,
            start,
            removed,
            fitted_n,
        )
    if removed_refit:
        return Mode(
            "refit",
            f"more than {REFIT_SHARE:.0%} of the saved fit's stars were removed",
            n,
            placed,
            start,
            removed,
            fitted_n,
        )
    return Mode(
        "incremental",
        f"at most {REFIT_SHARE:.0%} of the stars are new and at most {REFIT_SHARE:.0%} of the saved fit was removed",
        n,
        placed,
        start,
        removed,
        fitted_n,
    )


def _check_computed(why: str, n: int, removed: int, fitted: int, waiting: int | None) -> None:
    """Raise :class:`StillComputing` unless Immich has (nearly) all embeddings of its model.

    Immich empties ``smart_search`` when the model changes and fills it again photo by photo. A map of the first few
    would replace the good one and lose the constellations that are not back yet. Up to :data:`REFIT_SHARE` may be
    missing: a few photos never get an embedding, and later ones are placed as any new photo. Without ``waiting``, the
    fitted stars that have no embedding now stand in for it.
    """
    if waiting is not None:
        unfinished = waiting * 20 > n + waiting
        what = f"{waiting} of {n + waiting} photos are"
    else:
        unfinished = removed * 20 > fitted
        what = f"{removed} of the {fitted} photos in the saved fit are"
    if unfinished:
        raise StillComputing(
            f"{why}, and {what} without an embedding: let Immich's Smart Search job finish for all photos. Until then "
            "the old map stays; if those photos are gone for good, build once with --full"
        )


def embeddings_match(state: StoreState, ids: np.ndarray, embeddings: np.ndarray) -> bool:
    """Whether the fitted stars still have the embeddings the saved fit was made from, up to rounding.

    Every UMAP keeps the PCA output it was fitted on, so a fit saved by any earlier version can be checked. ``True``
    when there is nothing to compare: no models, another width, or fewer than :data:`MODEL_SAMPLE_MIN` stars left.
    """
    if state.saved is None or state.saved.fit.flat:
        return True
    fit = state.saved.fit
    before = getattr(fit.umaps["10d"], "_raw_data", None)
    if before is None or np.shape(before)[0] != fit.stars or fit.pca.n_features_in_ != embeddings.shape[1]:
        return True
    row = _rows(ids, state.saved.ids)
    left = np.flatnonzero(row >= 0)
    left = left[np.linspace(0, left.size - 1, min(MODEL_SAMPLE, left.size)).astype(np.int64)]
    was = np.asarray(before[row[left]], np.float32)
    # A photo at the centre of the library has no direction there, only rounding (a library of identical photos).
    clear = np.linalg.norm(was, axis=1) > 1e-3
    if clear.sum() < MODEL_SAMPLE_MIN:
        return True
    now = fit.pca.transform(np.asarray(embeddings[left[clear]], np.float32))
    cosine = (_unit(now) * _unit(was[clear])).sum(axis=1)
    return float(np.median(cosine)) >= MODEL_COSINE


# ---------------------------------------------------------------------------------------------------------------------
# The layout of one build
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(eq=False)
class Placement:
    """One build's layout, rows in the order of the ids passed in (the point table's order)."""

    mode: Mode
    fit: Fit  #: the fit in use: new on a first build or refit, the loaded one on an incremental build
    ids: np.ndarray  #: (n, 16) uint8
    coords: dict[str, np.ndarray]  #: ``"2d"``, ``"3d"``, ``"10d"`` → (n, dims) float32
    constellation: np.ndarray  #: (n,) int64, stable id ≥ 1, :data:`~constellation_builder.matching.NOISE` for noise
    strength: np.ndarray  #: (n,) uint8
    strength_source: StrengthSource
    in_fit: np.ndarray  #: (n,) bool, the star is one of the fit's stars
    counter: int  #: the largest constellation id ever issued, after this build
    names: dict[int, str | None]  #: carried names (refit: the kept ids; incremental: all stored names)
    report: MatchReport | None  #: the matching report of a first build or refit
    seconds: dict[str, float] = field(default_factory=dict)
    fit_constellation: np.ndarray | None = None  #: incremental: the stored stable id of every fitted star
    #: id → older ids whose override entry it may use, nearest first (:func:`.matching.predecessors`)
    predecessors: dict[int, tuple[int, ...]] = field(default_factory=dict)

    @property
    def placed(self) -> int:
        """Stars of this build placed with ``transform()`` since the fit (``fit.placed``, snapshot.md §11.1)."""
        return int((~self.in_fit).sum())

    @property
    def need_names(self) -> list[int]:
        """Ids in this layout without a carried name: the fresh ids a first build or refit issued."""
        present = np.unique(self.constellation[self.constellation > 0])
        return [int(i) for i in present if int(i) not in self.names]

    def layout(self) -> Layout:
        return Layout(
            umap2=self.coords["2d"],
            umap3=self.coords["3d"],
            constellation=self.constellation,
            strength=self.strength,
            strength_source=self.strength_source,
        )

    def fit_info(self) -> FitInfo:
        return FitInfo(version=self.fit.version, stars=self.fit.stars, placed=self.placed)


def run(
    data: Path,
    ids: np.ndarray,
    embeddings: np.ndarray,
    *,
    force_full: bool = False,
    threads: int = THREADS,
    seed: int | None = None,
    waiting: int | None = None,
) -> Placement:
    """:func:`read_store`, :func:`decide` and :func:`build_layout` in one call. Saves nothing (see :func:`commit`).

    Raises :class:`StillComputing` when there should be no new map yet; pass ``waiting`` (``Extract.waiting``) so it
    knows for certain how far Immich is."""
    state = read_store(data)
    same = embeddings_match(state, ids, embeddings)
    mode = decide(state, ids, force_full, width=int(embeddings.shape[1]), waiting=waiting, same_model=same)
    if mode.kind != "incremental" and ids.shape[0] == 0:
        raise ExtractError("no photo to make a map of: the library is empty, or Sources leaves everything out")
    return build_layout(state, mode, ids, embeddings, threads=threads, seed=seed)


def build_layout(
    state: StoreState,
    mode: Mode,
    ids: np.ndarray,
    embeddings: np.ndarray,
    *,
    threads: int = THREADS,
    seed: int | None = None,
) -> Placement:
    """Lay out the stars ``ids`` with their ``embeddings`` (one row each, same order) the way ``mode`` says.

    ``seed`` makes a fit and the nearest-neighbour jitter reproducible (tests only; see :func:`full_fit`).
    """
    ids = np.ascontiguousarray(ids, dtype=np.uint8)
    x = np.ascontiguousarray(embeddings, dtype=np.float32)
    if ids.ndim != 2 or ids.shape[1] != 16 or x.ndim != 2 or x.shape[0] != ids.shape[0]:
        raise ValueError("ids and embeddings: expected (n, 16) and (n, d) with the same n")
    if len(_index(ids)) != ids.shape[0]:
        raise ValueError("ids: not unique")
    log.info("layout: %s", mode)
    t0 = time.perf_counter()
    if mode.kind == "incremental":
        out = _incremental(state, mode, ids, x, threads, seed)
    else:
        out = _refit(state, mode, ids, x, threads, seed)
    out.seconds["layout"] = round(time.perf_counter() - t0, 3)
    if out.report is not None:
        log.info("layout: %s", out.report)  # says how many ids a refit kept
    clusters = int(np.unique(out.constellation[out.constellation > 0]).size)
    log.info(
        "layout: %s done in %.1f s; %d constellations, %d placed, strength from %s",
        mode.kind,
        out.seconds["layout"],
        clusters,
        out.placed,
        out.strength_source,
    )
    return out


def commit(
    data: Path,
    placement: Placement,
    names: Mapping[int, str | None] | None = None,
    *,
    in_use: str | None = None,
) -> Path:
    """Save what the next build needs; call it after the snapshot is published. Returns the fit's folder.

    ``names`` are the builder's names (c-TF-IDF, before overrides) of the ids :attr:`Placement.need_names` listed;
    they are stored with the carried ones. A first build or refit saves the new fit with its assignment
    (``in_use`` as :func:`modelstore.save`); an incremental build replaces only the saved fit's assignment.
    """
    merged = {**placement.names, **{int(k): v for k, v in (names or {}).items()}}
    if placement.mode.kind == "incremental":
        if placement.fit_constellation is None:
            raise ValueError("placement: an incremental placement without the fit's constellations")
        rows = np.flatnonzero(~placement.in_fit)
        assignment = SavedAssignment(
            constellation=placement.fit_constellation,
            placed_ids=placement.ids[rows],
            placed_coords={s: placement.coords[s][rows] for s in SPACES},
            placed_constellation=placement.constellation[rows],
            placed_strength=placement.strength[rows],
            counter=placement.counter,
            names=merged,
            predecessors=placement.predecessors,
        )
        folder = modelstore.models_dir(data) / placement.fit.version
        modelstore.save_assignment(folder, assignment, placement.fit.stars)
        return folder
    assignment = SavedAssignment(
        constellation=placement.constellation,
        placed_ids=np.empty((0, 16), np.uint8),
        placed_coords={s: np.empty((0, _DIMS[s]), np.float32) for s in SPACES},
        placed_constellation=np.empty(0, np.int64),
        placed_strength=np.empty(0, np.uint8),
        counter=placement.counter,
        names=merged,
        predecessors=placement.predecessors,
    )
    return modelstore.save(data, placement.fit, placement.ids, in_use=in_use, assignment=assignment)


# ---------------------------------------------------------------------------------------------------------------------
# The two paths
# ---------------------------------------------------------------------------------------------------------------------


def _incremental(
    state: StoreState, mode: Mode, ids: np.ndarray, x: np.ndarray, threads: int, seed: int | None
) -> Placement:
    assert state.saved is not None and state.assignment is not None
    fit, saved_ids, a = state.saved.fit, state.saved.ids, state.assignment
    n = ids.shape[0]
    fit_row = _rows(ids, saved_ids)
    placed_row = _rows(ids, a.placed_ids)
    in_fit = fit_row >= 0
    before = _has_place(placed_row, a.placed_coords)  # placed by an earlier incremental build: keeps its place
    new = ~in_fit & ~before
    known = placed_row >= 0  # keeps its constellation too, also when its saved place is unusable

    coords = {s: np.empty((n, _DIMS[s]), np.float32) for s in SPACES}
    constellation = np.full(n, NOISE, np.int64)
    strength = np.zeros(n, np.uint8)
    for s in SPACES:
        coords[s][in_fit] = fit.coords[s][fit_row[in_fit]]
        coords[s][before] = a.placed_coords[s][placed_row[before]]
    constellation[in_fit] = a.constellation[fit_row[in_fit]]
    strength[in_fit] = fit.strength[fit_row[in_fit]]

    seconds: dict[str, float] = {}
    if new.any():
        t0 = time.perf_counter()
        placed = transform(fit, x[new], threads)
        seconds["transform"] = round(time.perf_counter() - t0, 3)
        for space in SPACES:
            coords[space][new] = placed[space]
        if not _beside_nearest(coords, x, np.random.default_rng(seed)):
            raise ValueError("transform: no star has finite coordinates")
        t0 = time.perf_counter()
        labels, s = predict(fit, coords["10d"][new])
        seconds["predict"] = round(time.perf_counter() - t0, 3)
        constellation[new] = _label_ids(fit.labels, a.constellation)(labels)
        strength[new] = s
    constellation[known] = a.placed_constellation[placed_row[known]]
    strength[known] = a.placed_strength[placed_row[known]]
    log.info(
        "layout: %d fitted, %d placed before, %d placed now, %d deleted since the fit",
        int(in_fit.sum()),
        int(before.sum()),
        int(new.sum()),
        fit.stars - int(in_fit.sum()),
    )
    return Placement(
        mode=mode,
        fit=fit,
        ids=ids,
        coords=coords,
        constellation=constellation,
        strength=strength,
        strength_source=fit.strength_source,
        in_fit=in_fit,
        counter=a.counter,
        names=dict(a.names),
        report=None,
        seconds=seconds,
        fit_constellation=a.constellation,
        predecessors=dict(a.predecessors),
    )


def _refit(state: StoreState, mode: Mode, ids: np.ndarray, x: np.ndarray, threads: int, seed: int | None) -> Placement:
    n = ids.shape[0]
    seconds: dict[str, float] = {}
    old_ids, old_coords, old_labels = _old_pool(state)
    init: dict[str, np.ndarray] | None = None
    if old_ids.shape[0] and mode.start != "none":  # "none": a flat fit's plain map is no start for a UMAP
        row = _rows(ids, old_ids)
        has_old = _has_place(row, old_coords)
        new = ~has_old
        rng = np.random.default_rng(seed)
        init = {s: np.empty((n, _DIMS[s]), np.float32) for s in SPACES}
        for s in SPACES:
            init[s][has_old] = old_coords[s][row[has_old]]
        if new.any():
            t0 = time.perf_counter()
            if mode.start == "transform":
                assert state.saved is not None
                start = transform(state.saved.fit, x[new], threads)
            elif has_old.any():
                start = nearest_start(x[new], x[has_old], {s: init[s][has_old] for s in SPACES}, rng)
            else:
                start = None  # no star of the old fit is left and its models do not load: UMAP's own start
            seconds[f"start_{mode.start}"] = round(time.perf_counter() - t0, 3)
            if start is None:
                init = None
            else:
                for s in SPACES:
                    init[s][new] = start[s]
                if not _beside_nearest(init, x, rng):
                    init = None  # not one finite start: UMAP's own
        log.info(
            "layout: refit starts %d stars at their old place, %d new ones by %s",
            int(has_old.sum()),
            int(new.sum()),
            mode.start,
        )

    fit = full_fit(x, init=init, threads=threads, seed=seed, epochs=REFIT_EPOCHS if init is not None else None)
    seconds.update({f"fit_{k}": v for k, v in fit.seconds.items()})

    if state.assignment is not None:
        old = Assignment(ids=old_ids, labels=old_labels)
        counter = max(state.assignment.counter, state.counter_floor)
        old_names = state.assignment.names
        old_predecessors = state.assignment.predecessors
    else:
        # A first build, or an assignment that is gone: no ids to keep, but never reuse one (snapshot.md §11.2).
        old = Assignment(ids=np.empty((0, 16), np.uint8), labels=np.empty(0, np.int64))
        counter = state.counter_floor
        old_names = {}
        old_predecessors = {}
    matching: Matching = match(old, Assignment(ids=ids, labels=fit.labels), counter)
    return Placement(
        mode=mode,
        fit=fit,
        ids=ids,
        coords={s: fit.coords[s] for s in SPACES},
        constellation=matching.assign(fit.labels),
        strength=fit.strength,
        strength_source=fit.strength_source,
        in_fit=np.ones(n, bool),
        counter=matching.counter,
        names=carry(old_names, matching),
        report=matching.report,
        seconds=seconds,
        predecessors=predecessors(old_predecessors, matching),
    )


# ---------------------------------------------------------------------------------------------------------------------
# Placement helpers
# ---------------------------------------------------------------------------------------------------------------------


def transform(fit: Fit, embeddings: np.ndarray, threads: int = THREADS) -> dict[str, np.ndarray]:
    """New stars into a fit: PCA, then ``transform()`` into each UMAP. (m, d) → space → (m, dims) float32."""
    from threadpoolctl import threadpool_limits

    with threadpool_limits(limits=max(1, min(int(threads), THREADS))):
        y = np.ascontiguousarray(fit.pca.transform(np.asarray(embeddings, np.float32)), dtype=np.float32)
        return {s: np.ascontiguousarray(fit.umaps[s].transform(y), dtype=np.float32) for s in SPACES}


def predict(fit: Fit, coords10: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``approximate_predict`` on 10D coordinates: (HDBSCAN label per row, -1 for noise; strength uint8).

    The strength follows the fit's source (snapshot.md §11.3): ``membership_vector`` in the own cluster (the largest
    one for noise) when the fit's is soft, else the predicted probability, 0 for noise.
    """
    import hdbscan

    m = coords10.shape[0]
    labels, prob = hdbscan.approximate_predict(fit.clusterer, coords10)
    labels = np.asarray(labels, np.int64)
    if fit.strength_source == "soft" and fit.clusters > 0:
        soft = np.asarray(hdbscan.membership_vector(fit.clusterer, coords10), np.float64).reshape(m, -1)
        own = soft[np.arange(m), np.maximum(labels, 0)]
        s = np.where(labels >= 0, own, soft.max(axis=1))
    else:
        s = np.where(labels >= 0, np.asarray(prob, np.float64), 0.0)
    return labels, quantise(s)


def nearest_start(
    new: np.ndarray, old: np.ndarray, old_coords: Mapping[str, np.ndarray], rng: np.random.Generator
) -> dict[str, np.ndarray]:
    """The start of a new star when the models do not load: the coordinates of its nearest ``old`` star by cosine of
    the embeddings, plus a jitter of :data:`JITTER` times each axis's standard deviation."""
    a = _unit(new)
    b = _unit(old)
    nearest = np.empty(a.shape[0], np.int64)
    for i in range(0, a.shape[0], NEAREST_BLOCK):
        nearest[i : i + NEAREST_BLOCK] = np.argmax(a[i : i + NEAREST_BLOCK] @ b.T, axis=1)
    out: dict[str, np.ndarray] = {}
    for s, c in old_coords.items():
        c = np.asarray(c, np.float32)
        scale = JITTER * c.std(axis=0) if c.shape[0] > 1 else np.full(c.shape[1], JITTER, np.float32)
        out[s] = (c[nearest] + rng.normal(size=(a.shape[0], c.shape[1])) * scale).astype(np.float32)
    return out


def _beside_nearest(coords: dict[str, np.ndarray], x: np.ndarray, rng: np.random.Generator) -> bool:
    """Give the stars of ``coords`` whose place is not finite one by :func:`nearest_start`, in place. ``False`` when no
    star has a finite place to start from.

    ``transform()`` of umap-learn 0.6.0 is why they exist. It calls ``smooth_knn_dist`` with ``local_connectivity`` 0,
    which then reads the first neighbour distance above 0 without checking that there is one. A new star identical to
    its 15 nearest fitted stars has none, so that reads whatever the memory holds; when it is NaN or inf, the star's
    coordinates are NaN. Each space reads again, so one can be finite and the next not: the star gets all three from its
    nearest star, which for such a star is its own copy. The other stars of the same call are not affected.
    """
    ok = finite_rows(coords)
    if ok.all():
        return True
    if not ok.any():
        return False
    beside = nearest_start(x[~ok], x[ok], {s: coords[s][ok] for s in SPACES}, rng)
    for s in SPACES:
        coords[s][~ok] = beside[s]
    log.warning(
        "layout: transform() gave %d star(s) no finite coordinates; placed next to their nearest star", int((~ok).sum())
    )
    return True


# ---------------------------------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------------------------------


def _has_place(row: np.ndarray, saved: Mapping[str, np.ndarray]) -> np.ndarray:
    """Which stars have a finite saved place, for their ``row`` in ``saved`` (-1 when absent).

    An older version could save NaN in 10D: in a fit without constellations ``approximate_predict`` does not look at the
    coordinates, and only 2D and 3D were checked before a map was published."""
    has = row >= 0
    has[has] = finite_rows(saved)[row[has]]
    if lost := int((row >= 0).sum() - has.sum()):
        log.warning("layout: %d saved place(s) are not finite; those stars get a new one", lost)
    return has


def _unit(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, np.float32)
    norm = np.linalg.norm(x, axis=1, keepdims=True)
    return x / np.maximum(norm, 1e-12)


def _index(ids: np.ndarray) -> dict[bytes, int]:
    return {row.tobytes(): i for i, row in enumerate(np.ascontiguousarray(ids, dtype=np.uint8))}


def _rows(ids: np.ndarray, table: np.ndarray) -> np.ndarray:
    """For each id its row in ``table``, -1 when absent."""
    where = _index(table)
    return np.fromiter((where.get(row.tobytes(), -1) for row in ids), np.int64, ids.shape[0])


def _member(ids: np.ndarray, table: np.ndarray) -> np.ndarray:
    return _rows(ids, table) >= 0


def _label_ids(labels: np.ndarray, stable: np.ndarray) -> Callable[[np.ndarray], np.ndarray]:
    """A function from HDBSCAN labels of the fit to their stable ids (noise → -1), from the fitted stars."""
    labels = np.asarray(labels, np.int64)
    k = int(labels.max()) + 1 if labels.size else 0
    lut = np.full(max(k, 1), NOISE, np.int64)
    clustered = labels >= 0
    lut[labels[clustered]] = stable[clustered]

    def to_ids(predicted: np.ndarray) -> np.ndarray:
        predicted = np.asarray(predicted, np.int64)
        return np.where(predicted >= 0, lut[np.clip(predicted, 0, len(lut) - 1)], NOISE)

    return to_ids


def _consistent(arrays: SavedArrays, a: SavedAssignment) -> bool:
    """Every fitted cluster maps to one stable id (≥ 1), noise to noise, and no placed star is a fitted one."""
    labels = np.asarray(arrays.labels, np.int64)
    if ((labels < 0) != (a.constellation < 0)).any():
        return False
    clustered = labels >= 0
    pairs = np.unique(np.stack([labels[clustered], a.constellation[clustered]], axis=1), axis=0)
    if len(np.unique(pairs[:, 0])) != len(pairs) or len(np.unique(pairs[:, 1])) != len(pairs):
        return False
    return not _member(a.placed_ids, arrays.ids).any()


def _old_pool(state: StoreState) -> tuple[np.ndarray, dict[str, np.ndarray], np.ndarray]:
    """Ids, coordinates and stable ids of every star with an old place: the fit's stars, then the placed ones."""
    if state.arrays is None:
        return np.empty((0, 16), np.uint8), {s: np.empty((0, _DIMS[s]), np.float32) for s in SPACES}, np.empty(0)
    arr, a = state.arrays, state.assignment
    if a is None:
        return arr.ids, dict(arr.coords), np.full(arr.ids.shape[0], NOISE, np.int64)
    return (
        np.concatenate([arr.ids, a.placed_ids]),
        {s: np.concatenate([arr.coords[s], a.placed_coords[s]]) for s in SPACES},
        np.concatenate([a.constellation, a.placed_constellation]),
    )


def _counter_floor(data: Path) -> int:
    """The largest id counter of all saved assignments (0 when there is none)."""
    floor = 0
    for v in modelstore.versions(data):
        arrays = modelstore.load_arrays(data, v)
        if arrays is None:
            continue
        a = modelstore.load_assignment(arrays.path, int(arrays.ids.shape[0]))
        if a is not None:
            floor = max(floor, a.counter)
    return floor

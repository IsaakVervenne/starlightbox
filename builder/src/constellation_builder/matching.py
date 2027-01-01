"""Stable constellation ids: Jaccard matching of a new fit's clusters to the constellations of the latest snapshot.

A refit relabels every cluster (HDBSCAN numbers them anew), so without matching every constellation would get a new
id, and with it a new name and a lost override. :func:`match` gives a new cluster the id of the old constellation it
overlaps enough (Jaccard ≥ 0.5); every other new cluster gets a fresh id from the
counter. Ids are never reused (snapshot.md §11.2): the counter is the largest id ever issued, it is kept with the fit,
and it never goes down, so an id that disappeared in one refit cannot come back with another meaning in the next.

Rules, chosen so the same input always gives the same ids, whatever the row order or the label numbers:

- Jaccard is computed over the assets present in both inputs, so deleted and new photos take no part. Pass the full
  label column, noise (a negative label) included: a constellation's photos that became noise still count in the
  union, never in the overlap. Otherwise a few photos left of a
  constellation that dissolved into noise would carry its id, name and override to whatever cluster they joined.
- Pairs with Jaccard ≥ 0.5 are matched one to one, highest Jaccard first. Ties go to the lower old id, then to the new
  cluster that comes first in the order below. (Above 0.5 a pair is unique anyway; ties exist only at exactly 0.5,
  where one cluster can be split into two equal halves.) The threshold is compared in integers
  (``2 * overlap >= union``), so 0.5 is exact and not subject to rounding.
- Unmatched new clusters get ``counter + 1``, ``counter + 2``, … in order of size, largest first, ties by the smallest
  member UUID (as bytes, the order snapshot.md §1 uses for points).
- **Inheritance (ADR 0007).** After the 0.5 matching, an old id no new cluster took over and a new cluster with a
  fresh id pair up one to one at Jaccard ≥ 0.3 (``10 * overlap >= 3 * union``, exact in integers), highest Jaccard
  first, with the same tie-breaks. The id stays fresh; the new cluster only inherits the old id's name (:func:`carry`)
  and its override entry (:func:`predecessors`). Most extra pairs at 0.3-0.5 still match in practice (ADR 0007), while
  the remaining false-positive risk is why the lower threshold applies only to names and overrides.

Pure functions on numpy arrays, no models and no I/O. The :class:`MatchReport` holds counts only, so the builder can
log on every refit how many ids it kept, without logging data.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np
from scipy import sparse

#: Label of a noise point in :attr:`Assignment.labels` and in :meth:`Matching.assign`'s output.
NOISE = -1
#: Jaccard at which a new cluster keeps an old id, as a fraction compared in integers.
KEEP_JACCARD = (1, 2)
#: Jaccard at which a fresh id inherits a lost id's name and override (ADR 0007), as a fraction compared in integers.
INHERIT_JACCARD = (3, 10)


class MatchingError(ValueError):
    """Input that breaks :func:`match`'s contract. The message names the problem, never a value (ids are private)."""


@dataclass(frozen=True, eq=False)
class Assignment:
    """A cluster label per asset.

    For the old side of :func:`match` the label is the stable constellation id (≥ 1) of each fitted or placed point in
    the latest snapshot; for the new side it is the new fit's cluster label (any integer ≥ 0, as HDBSCAN gives it).
    A negative label is noise: in no cluster, but still a shared asset for the Jaccard union.
    """

    ids: np.ndarray  #: (n, 16) uint8, asset UUIDs in RFC 9562 byte order, unique
    labels: np.ndarray  #: (n,) integer labels

    def validate(self, side: str) -> None:
        ids, labels = self.ids, self.labels
        if ids.dtype != np.uint8 or ids.ndim != 2 or ids.shape[1] != 16:
            raise MatchingError(f"{side}.ids: expected an (n, 16) uint8 array")
        if not np.issubdtype(labels.dtype, np.integer) or labels.shape != (ids.shape[0],):
            raise MatchingError(f"{side}.labels: expected an (n,) integer array matching ids")


@dataclass(frozen=True)
class MatchReport:
    """Counts of one matching, for the log. ``old`` = ``kept`` + ``lost``; the new fit has ``kept`` + ``new``."""

    old: int  #: distinct old constellation ids in the old input
    kept: int  #: old ids a new cluster took over
    lost: int  #: old ids no new cluster took over; never issued again
    new: int  #: new clusters that got a fresh id
    inherited: int = 0  #: fresh ids that inherit a lost id's name and override (part of ``new``)

    @property
    def retention(self) -> float | None:
        """Share of old ids kept, or ``None`` on a first build (no old ids)."""
        return self.kept / self.old if self.old else None

    def __str__(self) -> str:
        share = "n/a" if self.retention is None else f"{self.retention:.1%}"
        return (
            f"constellation ids: {self.old} old, {self.kept} kept ({share}), {self.lost} lost, {self.new} new "
            f"({self.inherited} inherit a lost id's name and override)"
        )


@dataclass(frozen=True)
class Matching:
    """The result of :func:`match` or :func:`first_ids`."""

    ids: Mapping[int, int]  #: new cluster label → stable constellation id, for every new cluster
    counter: int  #: the largest id ever issued, to keep with the fit
    kept: frozenset[int]  #: the ids carried over from the old constellations
    report: MatchReport
    #: fresh id → the lost old id whose name and override it inherits (Jaccard ≥ 0.3, one to one)
    inherits: Mapping[int, int] = field(default_factory=dict)

    def assign(self, labels: np.ndarray) -> np.ndarray:
        """Map a label column to ids (int64); noise (negative) stays :data:`NOISE`. Vectorised.

        Raises :class:`MatchingError` on a label this matching does not know.
        """
        labels = np.asarray(labels)
        out = np.full(labels.shape, NOISE, np.int64)
        if not self.ids:
            if (labels >= 0).any():
                raise MatchingError("labels: a label without an id")
            return out
        keys = np.fromiter(self.ids.keys(), np.int64, len(self.ids))
        values = np.fromiter(self.ids.values(), np.int64, len(self.ids))
        order = np.argsort(keys)
        keys, values = keys[order], values[order]
        clustered = labels >= 0
        pos = np.searchsorted(keys, labels[clustered])
        pos_ok = np.minimum(pos, len(keys) - 1)
        if not (keys[pos_ok] == labels[clustered]).all():
            raise MatchingError("labels: a label without an id")
        out[clustered] = values[pos_ok]
        return out


def _uuid_keys(ids: np.ndarray) -> np.ndarray:
    """The UUIDs as (n, 2) native uint64, the big-endian halves: ordering the pairs orders the 16 bytes.

    Two integer columns and ``lexsort`` instead of a structured or void dtype: numpy sorts those with a generic
    compare, which is much slower on tens of thousands of assets.
    """
    return np.ascontiguousarray(ids).view(">u8").reshape(-1, 2).astype(np.uint64)


def _uuid_order(keys: np.ndarray) -> np.ndarray:
    return np.lexsort((keys[:, 1], keys[:, 0]))


def _equal_neighbours(keys: np.ndarray, order: np.ndarray) -> np.ndarray:
    """Positions ``i`` in ``order`` where the key at ``i`` equals the one at ``i + 1``."""
    ordered = keys[order]
    return np.flatnonzero((ordered[1:] == ordered[:-1]).all(axis=1))


def _check_unique(keys: np.ndarray, side: str) -> None:
    if len(_equal_neighbours(keys, _uuid_order(keys))):
        raise MatchingError(f"{side}.ids: not unique")


def _shared(old_keys: np.ndarray, new_keys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Row indices into the old and into the new keys of the assets both hold, as aligned pairs."""
    both = np.concatenate([old_keys, new_keys])
    order = _uuid_order(both)
    i = _equal_neighbours(both, order)
    # Each side is unique, so two equal neighbours are one old row (the lower index) and one new row.
    a, b = order[i], order[i + 1]
    return np.minimum(a, b), np.maximum(a, b) - len(old_keys)


def _new_cluster_order(keys: np.ndarray, labels: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The distinct new labels (sorted) and each one's position in id order: size descending, then smallest member
    UUID."""
    uniq, inverse, sizes = np.unique(labels, return_inverse=True, return_counts=True)
    # Rank of each row's UUID; the smallest rank in a cluster stands for its smallest member UUID.
    uuid_rank = np.empty(len(keys), np.int64)
    uuid_rank[_uuid_order(keys)] = np.arange(len(keys))
    min_rank = np.full(len(uniq), len(keys), np.int64)
    np.minimum.at(min_rank, inverse, uuid_rank)
    position = np.empty(len(uniq), np.int64)
    position[np.lexsort((min_rank, -sizes))] = np.arange(len(uniq))
    return uniq, position


def match(old: Assignment, new: Assignment, counter: int) -> Matching:
    """Match the new fit's clusters to the old constellations (module docstring for the rules).

    ``counter`` is the largest id ever issued (kept with the previous fit); it must be at least every old id. The
    returned counter is ``counter`` plus the number of fresh ids, so it never goes down.
    """
    old.validate("old")
    new.validate("new")
    if counter < 0:
        raise MatchingError("counter: must be ≥ 0")
    old_keys, old_labels = _uuid_keys(old.ids), old.labels.astype(np.int64)
    new_keys, new_labels = _uuid_keys(new.ids), new.labels.astype(np.int64)
    _check_unique(old_keys, "old")
    _check_unique(new_keys, "new")
    old_clustered, new_clustered = old_labels >= 0, new_labels >= 0
    old_ids = np.unique(old_labels[old_clustered])
    if len(old_ids) and old_ids[0] < 1:
        raise MatchingError("old.labels: a constellation id below 1")
    if len(old_ids) and old_ids[-1] > counter:
        raise MatchingError("counter: below an old constellation id")

    # Fresh-id order: size over all of a new cluster's members, new photos included.
    new_uniq, new_position = _new_cluster_order(new_keys[new_clustered], new_labels[new_clustered])
    new_order = np.empty_like(new_uniq)
    new_order[new_position] = new_uniq

    # Restrict both sides to the assets they share (noise included), then count overlaps in a sparse contingency
    # table: rows = old ids, columns = new clusters in id order (so the column index is also the third tie-break).
    in_old, in_new = _shared(old_keys, new_keys)
    shared_old, shared_new = old_labels[in_old], new_labels[in_new]
    row_of = np.searchsorted(old_ids, shared_old[shared_old >= 0])
    col_of = new_position[np.searchsorted(new_uniq, shared_new[shared_new >= 0])]
    # Cluster sizes over the shared assets; a member that is noise on the other side counts here but not in the overlap.
    old_size = np.bincount(row_of, minlength=len(old_ids))
    new_size = np.bincount(col_of, minlength=len(new_uniq))
    both = (shared_old >= 0) & (shared_new >= 0)
    row = np.searchsorted(old_ids, shared_old[both])
    col = new_position[np.searchsorted(new_uniq, shared_new[both])]
    pair = (
        sparse.coo_matrix((np.ones(len(row), np.int64), (row, col)), shape=(len(old_ids), len(new_uniq)))
        .tocsr()  # sums the duplicate (row, col) entries into overlap counts
        .tocoo()
    )
    all_inter = pair.data.astype(np.int64)
    all_union = old_size[pair.row] + new_size[pair.col] - all_inter

    ids: dict[int, int] = {}
    taken_old: set[int] = set()
    for o, n in _greedy(pair.row, pair.col, all_inter, all_union, KEEP_JACCARD, taken_old, set()):
        taken_old.add(o)
        ids[int(new_order[n])] = int(old_ids[o])
    kept = frozenset(ids.values())

    # The pairs the 0.5 rule left over, at the looser threshold: only lost old ids and unmatched new clusters take part.
    matched_cols = {int(n) for n in range(len(new_order)) if int(new_order[n]) in ids}
    heirs: dict[int, int] = {}  # new label → lost old id
    for o, n in _greedy(pair.row, pair.col, all_inter, all_union, INHERIT_JACCARD, taken_old, matched_cols):
        taken_old.add(o)
        matched_cols.add(n)
        heirs[int(new_order[n])] = int(old_ids[o])

    next_id = counter
    inherits: dict[int, int] = {}
    for label in new_order:
        if int(label) not in ids:
            next_id += 1
            ids[int(label)] = next_id
            if int(label) in heirs:
                inherits[next_id] = heirs[int(label)]

    report = MatchReport(
        old=len(old_ids),
        kept=len(kept),
        lost=len(old_ids) - len(kept),
        new=next_id - counter,
        inherited=len(inherits),
    )
    return Matching(ids=ids, counter=next_id, kept=kept, report=report, inherits=inherits)


def _greedy(
    row: np.ndarray,
    col: np.ndarray,
    inter: np.ndarray,
    union: np.ndarray,
    threshold: tuple[int, int],
    skip_rows: set[int],
    skip_cols: set[int],
) -> list[tuple[int, int]]:
    """One-to-one pairs (old row, new column) at Jaccard ≥ ``num / den``, compared in integers, skipping the rows and
    columns given. Highest Jaccard first, then the lower old id, then the new cluster first in id order (the column
    index). Equal fractions give the identical float (correctly rounded division), and distinct ones with denominators
    this small never collide."""
    num, den = threshold
    candidate = den * inter >= num * union
    r, c, inter, union = row[candidate], col[candidate], inter[candidate], union[candidate]
    greedy = np.lexsort((c, r, -(inter / union)))
    rows, cols = set(skip_rows), set(skip_cols)
    out: list[tuple[int, int]] = []
    # A loop over candidate pairs (at most a few per cluster at these thresholds), not over points.
    for i in greedy:
        o, n = int(r[i]), int(c[i])
        if o in rows or n in cols:
            continue
        rows.add(o)
        cols.add(n)
        out.append((o, n))
    return out


def first_ids(labels: Assignment) -> Matching:
    """Ids for a first build: 1 … k, largest cluster first, ties by the smallest member UUID."""
    empty = Assignment(ids=np.empty((0, 16), np.uint8), labels=np.empty(0, np.int64))
    return match(empty, labels, 0)


def carry[T](old_names: Mapping[int, T], matching: Matching) -> dict[int, T]:
    """The names (with their source) of the ids ``matching`` kept, and of the fresh ids that inherit a lost id
    (under the fresh id); every other fresh id gets none.

    So only those fresh ids are named again, and a kept or inheriting constellation keeps its name across refits
    (snapshot.md §11.4). Pass the names as the builder named them, before the override file: overrides are applied
    again on every build by key (§11.5, :func:`predecessors`), and carrying an override's text would keep it after its
    entry was removed from the file.
    """
    out = {i: old_names[i] for i in sorted(matching.kept) if i in old_names}
    out.update({new: old_names[old] for new, old in sorted(matching.inherits.items()) if old in old_names})
    return out


def predecessors(old: Mapping[int, Sequence[int]], matching: Matching) -> dict[int, tuple[int, ...]]:
    """The older ids whose override entry each id may use, nearest first (overrides.md §3).

    ``old`` is the same map of the previous build. A kept id keeps its list; a fresh id that inherits a lost id gets
    that id followed by the lost id's own list, so an override follows a constellation through several refits. Ids
    without predecessors are left out.
    """
    out: dict[int, tuple[int, ...]] = {}
    for i in sorted(matching.kept):
        if old.get(i):
            out[i] = tuple(int(p) for p in old[i])
    for new, lost in sorted(matching.inherits.items()):
        out[new] = (int(lost), *(int(p) for p in old.get(lost, ())))
    return out

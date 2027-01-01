"""Exact copies: which assets fold into one star, and which asset of each group carries it.

A copy is a second asset of the same file: Immich's ``checksum`` cannot find it, because for external libraries it is
a hash of the path, so the builder matches on file size and embedding instead.

- **Candidates** share ``asset_exif."fileSizeInByte"``. An unknown size (``-1`` in the :class:`Extract`) or a
  size of 0 is never a copy: two NULLs (or two empty files) say nothing about the files.
- **An edge** joins two candidates whose embeddings have cosine ≥ :data:`COSINE` (0.999).
- **A group** is a connected component of those edges (transitive), not a clique.
- **The winner** of a group carries the star: timeline over archive, then favourite, then the oldest ``createdAt``,
  then the lowest UUID (byte order of snapshot.md §7). Every other asset of the group is folded into it.

Immich's own ``duplicateId`` groups are looser (near-duplicates, bursts); they stay separate stars and only set a flag
(snapshot.md §5, flag bit 3). Nothing here reads them.
"""

from __future__ import annotations

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from constellation_builder.extract import Extract

#: Cosine at or above which two same-size assets are the same file (the cut was measured).
COSINE = 0.999


def copy_groups(embedding: np.ndarray, file_size: np.ndarray, cosine: float = COSINE) -> np.ndarray:
    """The copy group of each row: ``(n,)`` int64, ``-1`` for a row that is no copy of anything.

    Groups are numbered from 0 in order of their lowest row. Only rows that share a known, non-zero file size are
    compared, so the cost is the sum of the squared size-group sizes, not ``n²``.
    """
    n = int(file_size.shape[0])
    group = np.full(n, -1, dtype=np.int64)
    known = np.flatnonzero(file_size > 0)
    order = known[np.argsort(file_size[known], kind="stable")]
    sizes = file_size[order]
    blocks = np.split(order, np.flatnonzero(np.diff(sizes)) + 1) if order.size else []

    found: list[np.ndarray] = []
    for rows in blocks:
        if rows.size < 2:
            continue
        # float64, so a pair just under the threshold cannot round over it.
        x = embedding[rows].astype(np.float64)
        norms = np.linalg.norm(x, axis=1)
        x /= np.where(norms > 0, norms, 1.0)[:, None]  # a zero vector has cosine 0 to everything: never a copy
        a, b = np.nonzero(np.triu(x @ x.T >= cosine, k=1))
        if a.size == 0:
            continue
        adjacency = coo_matrix((np.ones(a.size, dtype=np.int8), (a, b)), shape=(rows.size, rows.size))
        count, labels = connected_components(adjacency, directed=False)
        for c in range(count):
            members = rows[labels == c]
            if members.size > 1:
                found.append(np.sort(members))
    for g, members in enumerate(sorted(found, key=lambda m: int(m[0]))):
        group[members] = g
    return group


def winner_rank(extract: Extract) -> np.ndarray:
    """Each row's rank under the winner rule, ``(n,)`` int64: the lowest rank in a group wins; ranks are unique."""
    ids = extract.ids
    # np.lexsort: the last key is the primary one. UUID bytes last-to-first, so byte 0 outranks byte 15.
    keys = (
        *(ids[:, k] for k in range(15, -1, -1)),
        extract.created_at,  # oldest first
        ~extract.favourite,  # favourite first
        extract.archived,  # timeline (False) before archive
    )
    order = np.lexsort(keys)
    rank = np.empty(extract.n, dtype=np.int64)
    rank[order] = np.arange(extract.n)
    return rank


def winners(extract: Extract, cosine: float = COSINE) -> np.ndarray:
    """The row that carries each row: ``(n,)`` int64; a row that is a star of its own (a winner, or no copy) maps to
    itself, a folded copy to the winner of its group."""
    group = copy_groups(extract.embedding, extract.file_size, cosine)
    out = np.arange(extract.n, dtype=np.int64)
    in_group = np.flatnonzero(group >= 0)
    if in_group.size == 0:
        return out
    rank = winner_rank(extract)
    # Sort the grouped rows by (group, rank): the first row of each group is its winner.
    order = in_group[np.lexsort((rank[in_group], group[in_group]))]
    g = group[order]
    first = np.r_[True, g[1:] != g[:-1]]
    winner_of_group = order[first]
    out[order] = winner_of_group[np.cumsum(first) - 1]
    return out

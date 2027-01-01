"""The synthetic extract generator: determinism, planted edge cases, cluster separation and grow()."""

from __future__ import annotations

import dataclasses
import re
from collections import Counter, defaultdict

import numpy as np
import pytest
from constellation_builder.extract import ROW_ARRAYS, ROW_BYTES, ROW_TEXTS
from constellation_builder.synthetic import SCATTER, SyntheticExtract, grow, synthetic_extract

FIELDS = (*ROW_ARRAYS, *ROW_TEXTS, *ROW_BYTES, "face_asset", "face_person", "face_area", "person_keys", "person_names")
TRUTH = ("cluster", "copy_group", "time_fallback", "centres")


def _same(a: SyntheticExtract, b: SyntheticExtract) -> list[str]:
    """Names of the fields that differ (arrays compared byte for byte)."""
    out = []
    for name in (*FIELDS, *TRUTH):
        x, y = getattr(a, name), getattr(b, name)
        if isinstance(x, np.ndarray):
            if x.dtype != y.dtype or x.shape != y.shape or x.tobytes() != y.tobytes():
                out.append(name)
        elif x != y:
            out.append(name)
    for name in ("waiting", "signature", "themes"):
        if getattr(a, name) != getattr(b, name):
            out.append(name)
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------------------------------------------------


def test_same_seed_gives_identical_bytes(extract_2000: SyntheticExtract) -> None:
    assert _same(extract_2000, synthetic_extract(45)) == []


def test_other_seed_differs(extract_2000: SyntheticExtract) -> None:
    other = synthetic_extract(46)
    differ = _same(extract_2000, other)
    for name in ("ids", "embedding", "local_time", "file_size", "caption", "person_keys", "signature"):
        assert name in differ


def test_grow_is_deterministic(extract_small: SyntheticExtract) -> None:
    a = grow(extract_small, added=40, removed=10, seed=3, new_clusters=1)
    b = grow(extract_small, added=40, removed=10, seed=3, new_clusters=1)
    assert _same(a, b) == []
    assert "ids" in _same(a, grow(extract_small, added=40, removed=10, seed=4, new_clusters=1))


# ---------------------------------------------------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------------------------------------------------


def _copy_groups(e: SyntheticExtract) -> list[list[int]]:
    """Rows sharing a known file size and the exact same embedding bytes (copy candidates at cosine 1)."""
    groups: dict[tuple[int, bytes], list[int]] = defaultdict(list)
    for i in range(e.n):
        if e.file_size[i] >= 0:
            groups[int(e.file_size[i]), e.embedding[i].tobytes()].append(i)
    return [rows for rows in groups.values() if len(rows) > 1]


def _faces_by_asset(e: SyntheticExtract) -> dict[int, list[tuple[int, float]]]:
    out: dict[int, list[tuple[int, float]]] = defaultdict(list)
    for a, p, area in zip(e.face_asset, e.face_person, e.face_area, strict=True):
        out[int(a)].append((int(p), float(area)))
    return out


def edge_case_counts(e: SyntheticExtract) -> dict[str, int]:
    """How often each edge case occurs, measured on the data (the truth fields only where an Extract cannot show it)."""
    copy_sizes = [len(g) for g in _copy_groups(e)]
    lat, lon = e.lat, e.lon
    faces = _faces_by_asset(e)

    def blank(s: str | None) -> bool:
        return s is None or not s.strip()

    named = [not blank(nm) for nm in e.person_names]
    by_size: dict[int, list[int]] = defaultdict(list)
    for i, size in enumerate(e.file_size):
        if size >= 0:
            by_size[int(size)].append(i)
    cos_pairs = []
    for rows in by_size.values():
        if len(rows) == 2 and e.embedding[rows[0]].tobytes() != e.embedding[rows[1]].tobytes():
            cos_pairs.append(float(e.embedding[rows[0]].astype(np.float64) @ e.embedding[rows[1]]))

    counts = {
        # The planted cases.
        "exact copy group of 2": sum(1 for s in copy_sizes if s == 2),
        "exact copy group past the 255 cap": sum(1 for s in copy_sizes if s > 255),
        "archived": int(e.archived.sum()),
        "video": int(e.video.sum()),
        "favourite": int(e.favourite.sum()),
        "duplicate group": int(e.duplicate.sum()),
        "no GPS": int((np.isnan(lat) & np.isnan(lon)).sum()),
        "GPS exactly 0/0": int(((lat == 0) & (lon == 0)).sum()),
        "one NULL coordinate": int((np.isnan(lat) != np.isnan(lon)).sum()),
        "latitude out of range": int((np.abs(lat) > 90).sum()),
        "NULL width/height": int(((e.width == 0) | (e.height == 0)).sum()),
        "NULL localDateTime": int(e.time_fallback.sum()),
        "no thumbnail row": sum(1 for p in e.thumb_path if p is None),
        "no thumbhash": sum(1 for t in e.thumbhash if t is None),
        "several people per asset": sum(1 for fs in faces.values() if len({p for p, _ in fs}) > 1),
        "unnamed people": sum(1 for nm in e.person_names if nm is None),
        "no caption": sum(1 for c in e.caption if c is None),
        # Extra cases the later slices need.
        "longitude out of range": int((np.abs(lon) > 180).sum()),
        "exact copy group of 3": sum(1 for s in copy_sizes if s == 3),
        "near copy (same size, 0.999 <= cosine < 1)": sum(1 for c in cos_pairs if 0.999 <= c < 1),
        "false copy candidate (same size, cosine < 0.999)": sum(1 for c in cos_pairs if c < 0.999),
        "NULL file size, twice": int((e.file_size == -1).sum() >= 2),
        "before 1970": int((e.local_time < 0).sum()),
        "same local time": e.n - np.unique(e.local_time).size,
        "caption of white space only": sum(1 for c in e.caption if c is not None and not c.strip()),
        "untrimmed caption": sum(1 for c in e.caption if c and c.strip() and c != c.strip()),
        "untrimmed city": sum(1 for c in e.city if c and c != c.strip()),
        "person name of white space only": sum(1 for nm in e.person_names if nm is not None and not nm.strip()),
        "untrimmed person name": sum(1 for nm in e.person_names if nm and nm.strip() and nm != nm.strip()),
        "one person, two faces on one asset": sum(
            1 for fs in faces.values() if max(Counter(p for p, _ in fs).values()) > 1
        ),
        "asset with only unnamed people": sum(1 for fs in faces.values() if not any(named[p] for p, _ in fs)),
        "largest face unnamed, a smaller one named": sum(
            1 for fs in faces.values() if not named[max(fs, key=lambda f: f[1])[0]] and any(named[p] for p, _ in fs)
        ),
        "two people tie on the largest face": sum(
            1 for fs in faces.values() if len({p for p, a in fs if a == max(a for _, a in fs)}) > 1
        ),
        "no camera": sum(1 for mk, md in zip(e.make, e.model, strict=True) if mk is None and md is None),
        "no place": sum(1 for c in e.country if c is None),
    }
    return counts


@pytest.mark.parametrize("which", ["extract_2000", "extract_small"])
def test_every_edge_case_is_present(which: str, request: pytest.FixtureRequest) -> None:
    e: SyntheticExtract = request.getfixturevalue(which)
    counts = edge_case_counts(e)
    missing = [name for name, count in counts.items() if count < 1]
    assert missing == [], f"{which}: edge cases missing: {missing}"


def test_planted_copy_groups_match_the_truth(extract_2000: SyntheticExtract) -> None:
    e = extract_2000
    found = {frozenset(g) for g in _copy_groups(e)}
    planted: dict[int, set[int]] = defaultdict(set)
    for i, g in enumerate(e.copy_group):
        if g >= 0:
            planted[int(g)].add(i)
    # Every exact group is a planted one; the only planted group that is not exact is the near copy.
    assert found <= {frozenset(rows) for rows in planted.values()}
    assert len(planted) == len(found) + 1
    assert max(len(g) for g in found) == 300


# ---------------------------------------------------------------------------------------------------------------------
# Clusters and captions
# ---------------------------------------------------------------------------------------------------------------------


def _separation(e: SyntheticExtract) -> tuple[float, float]:
    """Mean cosine within a cluster and between clusters, over distinct embeddings of cluster members."""
    _, first = np.unique(e.embedding, axis=0, return_index=True)
    rows = np.sort(first[e.cluster[first] >= 0])
    x = e.embedding[rows].astype(np.float64)
    labels = e.cluster[rows]
    sims = x @ x.T
    same = labels[:, None] == labels[None, :]
    off_diagonal = ~np.eye(rows.size, dtype=bool)
    return float(sims[same & off_diagonal].mean()), float(sims[~same].mean())


def test_clusters_are_separable(extract_2000: SyntheticExtract) -> None:
    within, between = _separation(extract_2000)
    print(f"separation: within {within:.3f}, between {between:.3f}, difference {within - between:.3f}")
    assert within - between >= 0.5


def test_every_cluster_is_big_enough_for_the_production_fit(extract_2000: SyntheticExtract) -> None:
    # The fit has stars (copies folded) and a min_cluster_size of 100; a smaller cluster cannot be found.
    e = extract_2000
    star = np.ones(e.n, dtype=bool)
    seen: set[int] = set()
    for i, g in enumerate(e.copy_group.tolist()):
        if g >= 0:
            star[i] = g not in seen
            seen.add(g)
    sizes = np.bincount(e.cluster[star & (e.cluster >= 0)], minlength=e.clusters)
    assert sizes.min() >= 100, sorted(sizes.tolist())


@pytest.mark.parametrize(("n", "clusters", "width"), [(1, 1, 768), (30, 2, 512), (400, 8, 768)])
def test_a_plain_library_of_any_size_and_width(n: int, clusters: int, width: int) -> None:
    e = synthetic_extract(3, n=n, clusters=clusters, width=width, planted=False)
    assert (e.n, e.embedding.shape, e.centres.shape) == (n, (n, width), (clusters, width))
    assert (e.copy_group == -1).all() and np.unique(e.file_size).size == n
    np.testing.assert_allclose(np.linalg.norm(e.embedding, axis=1), 1.0, atol=1e-5)
    assert _same(e, synthetic_extract(3, n=n, clusters=clusters, width=width, planted=False)) == []
    later = grow(e, added=5, removed=0, seed=1)
    assert later.embedding.shape == (n + 5, width)


def test_embeddings_are_unit_vectors(extract_2000: SyntheticExtract) -> None:
    norms = np.linalg.norm(extract_2000.embedding.astype(np.float64), axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)


def test_about_15_percent_scattered(extract_2000: SyntheticExtract) -> None:
    # Copy rows inherit their source's cluster, so count distinct embeddings only.
    _, first = np.unique(extract_2000.embedding, axis=0, return_index=True)
    share = float((extract_2000.cluster[first] < 0).mean())
    assert SCATTER - 0.04 <= share <= SCATTER + 0.04
    assert set(np.unique(extract_2000.cluster).tolist()) == {-1, *range(8)}


def test_theme_word_marks_its_cluster(extract_2000: SyntheticExtract) -> None:
    e = extract_2000
    words = [set(re.findall(r"[a-z]+", c.lower())) if c else set() for c in e.caption]
    for k, theme in enumerate(e.themes):
        inside = [w for w, c, cap in zip(words, e.cluster, e.caption, strict=True) if c == k and cap and cap.strip()]
        outside = [w for w, c in zip(words, e.cluster, strict=True) if c != k]
        assert inside and all(theme in w for w in inside), theme
        assert not any(theme in w for w in outside), theme


def test_rejects_a_library_too_small_for_the_cases() -> None:
    with pytest.raises(ValueError, match="n must be"):
        synthetic_extract(1, n=350)
    with pytest.raises(ValueError, match="big_copies"):
        synthetic_extract(1, big_copies=255)


# ---------------------------------------------------------------------------------------------------------------------
# grow()
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("added", "removed", "new_clusters"), [(100, 0, 0), (60, 25, 0), (150, 40, 2), (0, 30, 0)])
def test_grow_keeps_kept_rows_and_adds_exactly_added(
    extract_2000: SyntheticExtract, added: int, removed: int, new_clusters: int
) -> None:
    old = extract_2000
    new = grow(old, added=added, removed=removed, seed=11, new_clusters=new_clusters)
    new.validate()
    assert new.n == old.n - removed + added

    old_row = {old.ids[i].tobytes(): i for i in range(old.n)}
    kept_n = old.n - removed
    kept = [old_row[new.ids[i].tobytes()] for i in range(kept_n)]
    assert kept == sorted(kept)  # kept rows first, in their old order
    for name in (*ROW_ARRAYS, "cluster", "time_fallback"):
        a, b = getattr(new, name)[:kept_n], getattr(old, name)[kept]
        assert a.dtype == b.dtype and a.tobytes() == b.tobytes(), name
    for name in (*ROW_TEXTS, *ROW_BYTES):
        assert getattr(new, name)[:kept_n] == [getattr(old, name)[i] for i in kept], name

    added_ids = {new.ids[i].tobytes() for i in range(kept_n, new.n)}
    assert len(added_ids) == added
    assert not added_ids & set(old_row)

    # Kept assets keep their faces (by person key).
    def faces(e: SyntheticExtract, rows: range) -> list[tuple[bytes, str, float]]:
        ids = {e.ids[i].tobytes() for i in rows}
        return sorted(
            (e.ids[a].tobytes(), e.person_keys[p], float(area))
            for a, p, area in zip(e.face_asset, e.face_person, e.face_area, strict=True)
            if e.ids[a].tobytes() in ids
        )

    assert faces(new, range(kept_n)) == faces(old.take(kept), range(kept_n))
    assert new.signature != old.signature
    assert new.clusters == old.clusters + new_clusters
    if new_clusters:
        assert (new.cluster[kept_n:] >= old.clusters).any()
        assert new.themes[: old.clusters] == old.themes


def test_grow_adds_a_reupload_of_a_kept_photo(extract_2000: SyntheticExtract) -> None:
    new = grow(extract_2000, added=10, removed=5, seed=2)
    kept_n = extract_2000.n - 5
    old_keys = {(int(new.file_size[i]), new.embedding[i].tobytes()) for i in range(kept_n)}
    reuploads = [i for i in range(kept_n, new.n) if (int(new.file_size[i]), new.embedding[i].tobytes()) in old_keys]
    assert len(reuploads) == 1
    assert new.copy_group[reuploads[0]] >= 0


def test_grow_twice_never_reuses_an_id(extract_small: SyntheticExtract) -> None:
    once = grow(extract_small, added=30, removed=30, seed=5)
    twice = grow(once, added=30, removed=0, seed=5)
    seen = {r.tobytes() for r in extract_small.ids} | {r.tobytes() for r in once.ids}
    new_ids = {twice.ids[i].tobytes() for i in range(once.n, twice.n)}
    assert len(new_ids) == 30
    assert not new_ids & seen


def test_grow_reuploads_only_a_row_of_known_size(extract_small: SyntheticExtract) -> None:
    # An unknown file size is never a copy, so the planted re-upload must copy a row with a known size.
    sizes = np.full(extract_small.n, -1, dtype=np.int64)
    sizes[17] = 123_456
    e = dataclasses.replace(extract_small, file_size=sizes)
    new = grow(e, added=2, removed=0, seed=1)
    assert new.file_size[-1] == 123_456
    assert new.copy_group[-1] >= 0 and new.copy_group[-1] == new.copy_group[17]


def test_grow_from_an_empty_library(extract_small: SyntheticExtract) -> None:
    empty = grow(extract_small, added=0, removed=extract_small.n, seed=1)
    assert empty.n == 0
    assert grow(empty, added=5, removed=0, seed=1).n == 5


def test_fixture_copies_share_no_array(extract_small: SyntheticExtract) -> None:
    # conftest hands each test a take() of one cached extract; a shared array would leak one test's changes.
    other = extract_small.take(np.arange(extract_small.n))
    for name, value in vars(other).items():
        if isinstance(value, np.ndarray):
            assert not np.shares_memory(value, getattr(extract_small, name)), name

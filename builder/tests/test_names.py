"""c-TF-IDF constellation names. Synthetic captions only."""

from __future__ import annotations

import collections
import re
import time

import numpy as np
import pytest
from constellation_builder.names import NAME_MAX_CHARS, TOKEN_PATTERN, clip_name, name_constellations
from constellation_builder.synthetic import THEMES, SyntheticExtract

#: Captions in the timing test, about those of a large library.
PERF_CAPTIONS = 50_000
PERF_CONSTELLATIONS = 100
#: The CPU time of naming, in times that of only reading the words.
PERF_TIMES = 7.0


def _stars(e: SyntheticExtract) -> tuple[list[str | None], np.ndarray]:
    """Captions and constellation ids per star: copies folded (first row of each planted copy group), cluster ``c``
    as constellation id ``c + 1`` (ids are positive), scattered rows as noise (-1)."""
    keep = np.ones(e.n, bool)
    grouped = np.flatnonzero(e.copy_group >= 0)
    _, first = np.unique(e.copy_group[grouped], return_index=True)
    keep[grouped] = False
    keep[grouped[first]] = True
    rows = np.flatnonzero(keep)
    ids = np.where(e.cluster[rows] >= 0, e.cluster[rows] + 1, -1)
    return [e.caption[i] for i in rows], ids


def _has_word(name: str | None, word: str) -> bool:
    return name is not None and re.search(rf"\b{re.escape(word)}\b", name, re.IGNORECASE) is not None


def test_names_carry_their_clusters_theme_word(extract_2000):
    captions, ids = _stars(extract_2000)
    names = name_constellations(captions, ids, range(1, extract_2000.clusters + 1))
    hits = sum(_has_word(names[k + 1], theme) for k, theme in enumerate(extract_2000.themes))
    print(f"\ntheme words: {hits} of {extract_2000.clusters} names contain their cluster's theme word")
    assert extract_2000.clusters == 8
    assert hits >= 7


def test_only_requested_ids_are_named_and_weights_use_all(extract_2000):
    captions, ids = _stars(extract_2000)
    everything = name_constellations(captions, ids, range(1, 9))
    some = name_constellations(captions, ids, [3, 6])
    assert set(some) == {3, 6}
    # The weights see every constellation either way, so a requested name does not change with the request.
    assert some == {3: everything[3], 6: everything[6]}
    # A case where it matters: constellation 2 makes "kitchen" common, so "table" ranks first in constellation 1 even
    # when only constellation 1 is asked for.
    captions = ["kitchen"] * 6 + ["table"] * 5 + ["kitchen"] * 40
    ids = np.array([1] * 11 + [2] * 40)
    assert name_constellations(captions, ids, [1]) == {1: "Table & Kitchen"}


def test_same_input_same_names(extract_2000):
    captions, ids = _stars(extract_2000)
    first = name_constellations(captions, ids, range(1, 9))
    assert name_constellations(list(captions), ids.copy(), range(1, 9)) == first
    # The order of the stars does not matter either.
    order = np.random.default_rng(52).permutation(len(captions))
    assert name_constellations([captions[i] for i in order], ids[order], range(1, 9)) == first


def test_a_tie_goes_to_the_term_that_sorts_first():
    # Three terms with the same weight in constellation 1: the name takes the two that sort first, in that order.
    captions = ["zebra"] * 5 + ["mango"] * 5 + ["apple"] * 5 + ["garden"] * 6
    ids = np.array([1] * 15 + [2] * 6)
    assert name_constellations(captions, ids, [1]) == {1: "Apple & Mango"}


def test_constellation_without_captions_gets_none(extract_2000):
    captions, ids = _stars(extract_2000)
    captions = [None if i == 2 else c for c, i in zip(captions, ids.tolist(), strict=True)]
    captions = ["   " if i == 4 else c for c, i in zip(captions, ids.tolist(), strict=True)]
    names = name_constellations(captions, ids, [2, 4, 5, 99])
    assert names[2] is None  # every caption None
    assert names[4] is None  # every caption blank
    assert names[99] is None  # no star at all
    assert names[5] is not None


def test_noise_gets_no_name_but_counts():
    # Constellation 1 says "kitchen" more often than "table", but so does the noise. With the noise in f_t and A (as
    # it should), "kitchen" is common and "table" ranks first; without it, "kitchen" would.
    captions = ["kitchen"] * 6 + ["table"] * 5 + ["garden"] * 6 + ["kitchen"] * 40
    ids = np.array([1] * 11 + [2] * 6 + [-1] * 40)
    names = name_constellations(captions, ids, [1, 2])
    assert names == {1: "Table & Kitchen", 2: "Garden"}
    # Any negative value is noise.
    assert name_constellations(captions, np.where(ids < 0, -7, ids), [1, 2]) == names
    with pytest.raises(ValueError):
        name_constellations(captions, ids, [-1])


def test_tiny_library_gives_none_not_an_error():
    names = name_constellations(["a cat on a sofa", "a dog"], np.array([1, 2]), [1, 2])
    assert names == {1: None, 2: None}
    assert name_constellations([], np.array([], dtype=np.int64), [1]) == {1: None}


def test_mismatched_lengths_are_refused():
    with pytest.raises(ValueError):
        name_constellations(["a"], np.array([1, 2]), [1])


def test_clip_name_cuts_at_200_code_points():
    # 199 ASCII letters, then astral code points (two UTF-16 units, four UTF-8 bytes each) across the cut.
    long = "a" * 199 + "\U0001f30c" * 101
    assert len(long) == 300
    cut = clip_name(long)
    assert cut is not None and len(cut) == NAME_MAX_CHARS
    assert cut == "a" * 199 + "\U0001f30c"
    assert cut.encode("utf-8").decode("utf-8") == cut  # whole code points only
    assert clip_name("  Beach & Wave  ") == "Beach & Wave"
    assert clip_name("   ") is None
    assert clip_name(None) is None
    # Trimmed again after the cut: no trailing space.
    assert clip_name("b" * 199 + " " + "c" * 100) == "b" * 199


def test_a_300_character_name_from_captions_is_cut():
    a, b = "a" * 150, "b" * 150
    captions = [f"{a} {b}"] * 6 + ["garden hose"] * 6
    names = name_constellations(captions, np.array([1] * 6 + [2] * 6), [1])
    assert names[1] is not None
    assert len(names[1]) == NAME_MAX_CHARS
    assert names[1] == f"{a.title()} {b.title()}"[:NAME_MAX_CHARS]


def _perf_captions(seed: int) -> tuple[list[str], np.ndarray]:
    """Synthetic captions of about a large library's shape: 50,000 captions of 20-35 words, 100 constellations plus
    25 % noise, a theme word per constellation and a Zipf-distributed vocabulary of 20,000 made-up words."""
    rng = np.random.default_rng(seed)
    letters = np.array(list("abcdefghijklmnopqrstuvwxyz"))
    vocab = ["".join(rng.choice(letters, rng.integers(3, 11))) for _ in range(20_000)]
    themes = [THEMES[k % len(THEMES)][0] + "x" * (k // len(THEMES)) for k in range(PERF_CONSTELLATIONS)]
    ids = np.where(
        rng.random(PERF_CAPTIONS) < 0.25, -1, rng.integers(1, PERF_CONSTELLATIONS + 1, PERF_CAPTIONS)
    ).astype(np.int64)
    weights = 1.0 / np.arange(1, len(vocab) + 1)
    weights /= weights.sum()
    lengths = rng.integers(20, 36, PERF_CAPTIONS)
    words = rng.choice(len(vocab), int(lengths.sum()), p=weights)
    captions, pos = [], 0
    for i in range(PERF_CAPTIONS):
        w = [vocab[j] for j in words[pos : pos + lengths[i]]]
        pos += lengths[i]
        if ids[i] > 0:
            w.insert(int(rng.integers(len(w))), themes[ids[i] - 1])
        captions.append("The image shows a " + " ".join(w) + ".")
    return captions, ids


def _reading_seconds(captions: list[str]) -> float:
    """CPU seconds to cut every caption into words and count them once: the same kind of work as naming, so a busy or
    slow machine slows both down alike."""
    start = time.process_time()
    count: collections.Counter[str] = collections.Counter()
    for caption in captions:
        count.update(re.findall(TOKEN_PATTERN, caption.lower()))
    return time.process_time() - start


def test_naming_50000_captions_is_fast():
    """In CPU time and against a yardstick, so host load slows both down alike."""
    captions, ids = _perf_captions(52)
    reading = _reading_seconds(captions)
    start = time.process_time()
    names = name_constellations(captions, ids, range(1, PERF_CONSTELLATIONS + 1))
    seconds = time.process_time() - start
    times = seconds / ((reading + _reading_seconds(captions)) / 2)
    named = sum(n is not None for n in names.values())
    print(
        f"\ntiming: {PERF_CAPTIONS} captions, {PERF_CONSTELLATIONS} constellations, {named} named, "
        f"{seconds:.2f} s of CPU time, {times:.1f} times the reading"
    )
    assert named == PERF_CONSTELLATIONS
    assert times < PERF_TIMES

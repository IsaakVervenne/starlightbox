"""Shared fixtures of the builder tests.

Both extracts are generated once per test session (per xdist worker) and every test gets its own copy, so a test that
changes its extract cannot leak into another test.
"""

from __future__ import annotations

import os

# Before anything imports numba: it fixes its number of threads at the first parallel call and then refuses another
# one. Without this, a test that sets the variable later cannot load a saved fit, depending on the order of the tests.
os.environ["NUMBA_NUM_THREADS"] = "4"

from functools import cache

import numpy as np
import pytest
from constellation_builder.synthetic import SyntheticExtract, synthetic_extract

SEED_2000 = 45
SEED_SMALL = 7
SMALL_N = 500
SMALL_CLUSTERS = 4


@cache
def _extract_2000() -> SyntheticExtract:
    return synthetic_extract(SEED_2000)


@cache
def _extract_small() -> SyntheticExtract:
    return synthetic_extract(SEED_SMALL, n=SMALL_N, clusters=SMALL_CLUSTERS)


@pytest.fixture
def extract_2000() -> SyntheticExtract:
    """2,000 rows, 8 clusters, every planted edge case (seed 45). A fresh copy per test."""
    e = _extract_2000()
    return e.take(np.arange(e.n))


@pytest.fixture
def extract_small() -> SyntheticExtract:
    """500 rows, 4 clusters, every planted edge case (seed 7); 300 of the rows are the big copy group.

    Its clusters (about 30 to 50 stars) are too small for the production fit; fit tests use ``extract_2000``.
    """
    e = _extract_small()
    return e.take(np.arange(e.n))

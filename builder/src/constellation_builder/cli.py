"""The ``constellation-builder`` command: ``constellation-builder build [--if-changed] [--full] [--no-cells]``.

Configuration comes from the environment, with these defaults:

- ``STARLIGHTBOX_DATA`` (``/data``): snapshots, models, cells, state and ``builder.lock``; must exist;
- ``STARLIGHTBOX_PAUSE_FILE`` (none; its older name ``STARLIGHTBOX_LOCK_STATE`` works too): the pause file
  (lock-helper.md). With one, no build starts unless the file says ``free``; without one there is no pause;
- ``STARLIGHTBOX_OVERRIDES`` (``/config/overrides.toml``): the override file (overrides.md);
- ``STARLIGHTBOX_SOURCES`` (``/sources/sources.json``): the source rules the API saves (sources.md), read-only here;
- ``STARLIGHTBOX_THUMBS`` (``/data/thumbs``): where Immich's ``thumbs/`` is mounted, read-only;
- ``STARLIGHTBOX_IMMICH_URL`` and ``STARLIGHTBOX_IMMICH_API_KEY`` (none; the API reads the same two): with both, and
  without ``STARLIGHTBOX_THUMBS``, the thumbnails come from Immich's API and no mount is needed. The key needs
  ``asset.view`` for that. With ``asset.read`` too, constellations without captions are named through Immich's search,
  also next to a mount (ADR 0010); without it they get facts;
- ``STARLIGHTBOX_THREADS`` (the CPUs this process may use, at most 16): 1 to 16 (ADR 0002); anything else is a
  configuration error;
- ``STARLIGHTBOX_MIN_MEM_MIB`` (by the number of photos, ``pipeline.default_min_memory``): no build starts, and a
  cell fill stops, with less ``MemAvailable`` than this many MiB, or under a container memory limit below it.

The database settings are libpq's own (``PGHOST``, ``PGDATABASE``, ``PGUSER``, ``PGPASSWORD``).

Exit codes, for whatever starts the builder:

- **0**: built, no change, or skipped (paused, low memory, another build running); the log says which;
- **1**: the build failed; ``current`` is unchanged unless the log says the snapshot was published;
- **2**: a configuration error (also a usage error).

The thread limit goes into the environment of numba, OpenMP and the BLAS libraries before any of them is imported:
this module imports nothing heavy at the top, and :func:`main` imports the pipeline only after setting it. The
soft-membership child is spawned and inherits that environment, so it keeps the cap too.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from constellation_core import APP_NAME
from constellation_core.environment import settings_env
from constellation_core.lockstate import PauseFileError, pause_file

log = logging.getLogger("constellation_builder.cli")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2

DEFAULT_DATA = "/data"
DEFAULT_OVERRIDES = "/config/overrides.toml"
DEFAULT_SOURCES = "/sources/sources.json"
DEFAULT_THUMBS = "/data/thumbs"
#: The upper bound, also of the default (ADR 0002).
MAX_THREADS = 16
#: The upper bound of STARLIGHTBOX_MIN_MEM_MIB: 1 TiB, so a value in bytes or kB is refused and not a silent "never".
MAX_MIN_MEM_MIB = 1024 * 1024
#: Read by OpenMP (also in hdbscan and the spawned soft-membership child), OpenBLAS, MKL, BLIS and numba at import.
THREAD_VARIABLES = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "BLIS_NUM_THREADS")
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class ConfigError(ValueError):
    """A setting the builder cannot run with. The message names the variable, never a secret."""


@dataclass(frozen=True)
class Config:
    """One build's settings."""

    data: Path
    pause_file: Path | None = None  #: None: no pause file is configured, so nothing pauses a build
    overrides: Path = Path(DEFAULT_OVERRIDES)
    sources: Path = Path(DEFAULT_SOURCES)
    thumbs: str = DEFAULT_THUMBS + "/"  #: normalised, absolute, ending in "/" (cells.fill_cells's ``root``)
    immich_url: str | None = None  #: with the key: thumbnails come from Immich's API and not from ``thumbs``
    immich_api_key: str | None = field(default=None, repr=False)
    threads: int = MAX_THREADS
    min_mem: int | None = None  #: bytes; None: by the number of photos (pipeline.min_memory)
    mem_limit: int | None = None  #: bytes the container may use in all; None: no limit (cgroup_memory)
    meminfo: Path = Path("/proc/meminfo")
    if_changed: bool = False
    full: bool = False
    cells: bool = True


def parser(prog: str = "constellation-builder") -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog, description=f"Build a {APP_NAME} snapshot.")
    sub = p.add_subparsers(dest="command", required=True, metavar="command")
    b = sub.add_parser("build", help="run one build: checks, extract, layout, names, snapshot, cells")
    b.add_argument("--if-changed", action="store_true", help="exit 0 without extracting when Immich did not change")
    b.add_argument("--full", action="store_true", help="refit instead of placing new photos incrementally")
    b.add_argument("--no-cells", action="store_true", help="publish the snapshot without filling the cell cache")
    return p


def _number(environ: Mapping[str, str], name: str, high: int) -> int | None:
    """A whole number from 1 to ``high``, or ``None`` when the variable is not set or empty."""
    raw = environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} is not a whole number") from None
    if not 1 <= value <= high:
        raise ConfigError(f"{name} must be 1 to {high}")
    return value


def immich_server(environ: Mapping[str, str]) -> tuple[str, str] | None:
    """(address, API key) when the thumbnails come from Immich's API; ``None`` when they come from the mount.

    A named mount wins: it is faster. Without any of the three variables it is the mount at its default place, because
    an installation with a mount need not name it. The messages name the variable and never its value.
    """
    if environ.get("STARLIGHTBOX_THUMBS", "").strip():
        return None
    url, key = (environ.get(name, "").strip() for name in ("STARLIGHTBOX_IMMICH_URL", "STARLIGHTBOX_IMMICH_API_KEY"))
    if not url and not key:
        return None
    if not url or not key:
        missing = "STARLIGHTBOX_IMMICH_API_KEY" if url else "STARLIGHTBOX_IMMICH_URL"
        raise ConfigError(f"{missing} is not set; the thumbnails need both, or STARLIGHTBOX_THUMBS for a mount")
    try:
        parts = urlsplit(url)
        good = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0 and url.isascii()
        good = good and not (parts.query or parts.fragment or parts.username or parts.password)
        good = good and all(c.isprintable() and c != " " for c in url)
    except ValueError:
        good = False
    if not good:
        raise ConfigError("STARLIGHTBOX_IMMICH_URL is not an http(s) URL")
    # http.client puts a header value it refuses into its error.
    if not (key.isascii() and key.isprintable()) or " " in key:
        raise ConfigError("STARLIGHTBOX_IMMICH_API_KEY holds a character that no API key has")
    return url, key


def available_cpus(cgroup: Path = Path("/proc/self/cgroup"), mount: Path = Path("/sys/fs/cgroup")) -> int:
    """How many CPUs this process may really use, at least 1.

    A container's CPU limit is a quota of its cgroup. ``os.cpu_count()`` does not know it and gives every CPU of the
    host, so 16 threads would then take turns on 2 CPUs. A part of a CPU is rounded down.
    """
    cpus = len(os.sched_getaffinity(0))
    quota = cgroup_cpus(cgroup, mount)
    return max(1, cpus if quota is None else min(cpus, int(quota)))


def cgroup_cpus(cgroup: Path, mount: Path) -> float | None:
    """The smallest CPU quota of this process's cgroup (v1 or v2) and those above it, in CPUs; ``None`` for none."""
    return _smallest(cgroup, mount, "cpu", _quota_v2, _quota_v1)


def cgroup_memory(cgroup: Path = Path("/proc/self/cgroup"), mount: Path = Path("/sys/fs/cgroup")) -> int | None:
    """The smallest memory limit in bytes, found as :func:`cgroup_cpus` finds its quota; ``None`` for none.

    ``MemAvailable`` is the host's. In a container with a lower limit it promises memory that the kernel never gives:
    the build is then killed halfway, at every run.
    """
    return _smallest(cgroup, mount, "memory", _bytes_in("memory.max"), _bytes_in("memory.limit_in_bytes"))


def _smallest(
    cgroup: Path, mount: Path, controller: str, v2: Callable[[Path], Any], v1: Callable[[Path], Any]
) -> Any | None:
    """The smallest limit that ``v2`` or ``v1`` reads in the folders of this process's cgroup.

    Inside a container the mount usually starts at the container's own cgroup while ``/proc/self/cgroup`` may still
    give the host's path, so the top of the mount is read too, and a folder that is not there is skipped.
    """
    try:
        lines = cgroup.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    limits = []
    for line in lines:
        _, _, rest = line.partition(":")
        controllers, _, path = rest.partition(":")
        if not path:
            continue
        if not controllers:
            tops, read = [mount], v2
        elif controller in controllers.split(","):
            tops, read = [mount / controllers, mount / controller], v1
        else:
            continue
        parts = PurePosixPath(path).parts[1:]
        if ".." in parts:  # the process sits outside the namespace's own part of the tree
            parts = ()
        for top in tops:
            limits += [read(top.joinpath(*parts[:depth])) for depth in range(len(parts) + 1)]
    return min((x for x in limits if x is not None), default=None)


def _quota_v2(folder: Path) -> float | None:
    """``cpu.max``: ``<quota> <period>`` in microseconds, or ``max <period>`` for no limit."""
    try:
        quota, period = (folder / "cpu.max").read_text(encoding="ascii").split()
        return None if quota == "max" else int(quota) / int(period)
    except (OSError, ValueError, ZeroDivisionError):
        return None


def _quota_v1(folder: Path) -> float | None:
    """``cpu.cfs_quota_us`` (-1 for no limit) and ``cpu.cfs_period_us``."""
    try:
        quota = int((folder / "cpu.cfs_quota_us").read_text(encoding="ascii"))
        period = int((folder / "cpu.cfs_period_us").read_text(encoding="ascii"))
        return quota / period if quota > 0 else None
    except (OSError, ValueError, ZeroDivisionError):
        return None


def _bytes_in(name: str) -> Callable[[Path], int | None]:
    """A reader of one memory limit: v2 writes ``max`` for no limit, v1 a number near 2^63."""

    def read(folder: Path) -> int | None:
        try:
            return int((folder / name).read_text(encoding="ascii"))
        except (OSError, ValueError):
            return None

    return read


def load_config(args: argparse.Namespace, environ: Mapping[str, str]) -> Config:
    """The settings of ``build`` from its arguments and the environment. Raises :class:`ConfigError`."""
    environ = settings_env(environ)
    threads = _number(environ, "STARLIGHTBOX_THREADS", MAX_THREADS)
    if threads is None:
        threads = min(available_cpus(), MAX_THREADS)
    min_mem_mib = _number(environ, "STARLIGHTBOX_MIN_MEM_MIB", MAX_MIN_MEM_MIB)

    try:
        pause = pause_file(environ)
    except PauseFileError as exc:
        raise ConfigError(str(exc)) from None

    data = Path(environ.get("STARLIGHTBOX_DATA", DEFAULT_DATA))
    if not data.is_absolute() or not data.is_dir():
        raise ConfigError("STARLIGHTBOX_DATA is not an absolute path to an existing folder")
    server = immich_server(environ)
    thumbs = environ.get("STARLIGHTBOX_THUMBS", "").strip() or DEFAULT_THUMBS
    if not thumbs.startswith("/"):
        raise ConfigError("STARLIGHTBOX_THUMBS is not an absolute path")
    # Only the string: nothing here may stat or list the thumbs mount (cell-cache.md §4).
    thumbs = os.path.normpath(thumbs).rstrip("/") + "/"
    return Config(
        data=data,
        pause_file=pause,
        overrides=Path(environ.get("STARLIGHTBOX_OVERRIDES", DEFAULT_OVERRIDES)),
        sources=Path(environ.get("STARLIGHTBOX_SOURCES", DEFAULT_SOURCES)),
        thumbs=thumbs,
        immich_url=server[0] if server else None,
        immich_api_key=server[1] if server else None,
        threads=threads,
        min_mem=None if min_mem_mib is None else min_mem_mib * 1024**2,
        mem_limit=cgroup_memory(),
        if_changed=args.if_changed,
        full=args.full,
        cells=not args.no_cells,
    )


def limit_threads(threads: int, environ: Any = os.environ) -> None:
    """Put the thread cap into the environment, for the libraries imported after this and for spawned children."""
    for name in THREAD_VARIABLES:
        environ[name] = str(threads)
    # numba refuses a NUMBA_NUM_THREADS above the machine's CPU count at import.
    environ["NUMBA_NUM_THREADS"] = str(max(1, min(threads, os.cpu_count() or threads)))


def setup_logging() -> None:
    """INFO lines on stderr, unless the process has set up logging already (tests do)."""
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stderr)


def main(argv: list[str] | None = None, *, source: Any = None, **build_options: Any) -> int:
    """Run the command; returns the exit code. ``source`` and ``build_options`` are for tests (a synthetic source,
    a seed, a fake lock state); production passes neither and reads Immich's Postgres."""
    setup_logging()
    try:
        args = parser().parse_args(argv)
    except SystemExit as exc:  # argparse: 2 on a usage error, 0 after --help
        return exc.code if isinstance(exc.code, int) else EXIT_CONFIG
    try:
        config = load_config(args, os.environ)
    except ConfigError as exc:
        log.error("configuration error: %s", exc)
        return EXIT_CONFIG
    limit_threads(config.threads)
    if not os.environ.get("NUMBA_CACHE_DIR"):
        log.warning("NUMBA_CACHE_DIR is not set: numba compiles again on every run (about 3 minutes)")

    # Only now: these import numpy, numba and the BLAS libraries.
    from constellation_builder import pipeline
    from constellation_builder.source import REQUIRED_ENV

    own = source is None
    if own:
        missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
        if missing:
            log.error("configuration error: not set: %s (the libpq environment variables)", ", ".join(missing))
            return EXIT_CONFIG
        source = pipeline.PostgresSource(config.sources)
    try:
        pipeline.build(config, source, **build_options)
    except pipeline.AfterSwapError as exc:
        log.error("build failed after publishing: %s", exc)
        return EXIT_FAILED
    except Exception as exc:
        log.error("build failed, current unchanged: %s", pipeline.describe(exc))
        return EXIT_FAILED
    finally:
        if own:
            source.close()
    return EXIT_OK


if __name__ == "__main__":
    # The guard matters: fit.py spawns the soft-membership child, which re-imports the main module.
    sys.exit(main())

"""One whole build, in a fixed order; the ``constellation-builder build`` command runs :func:`build`.

1. Priority down (``os.nice(10)``: Immich's imports come first), then skip when a pause file is configured and does
   not say ``free`` (``constellation_core.lockstate``), or when ``MemAvailable`` is under the minimum
   (:func:`min_memory`). The builder never waits for the end of a pause. Both skips go into ``<data>/state/``
   (``state.Blocked``), and that note goes away when a build starts. The minimum follows the photos of the current
   snapshot. The extract can hold more (the first build, wider source rules), and then the memory is checked once more.
2. One build at a time: a non-blocking ``flock`` on the builder's own ``<data>/builder.lock``. A second build would
   delete the first one's ``.tmp`` folders (snapshot.md §2.3 step 1, modelstore), so it skips instead.
3. The source connects, checks Immich's schema and reads the change signature. With ``--if-changed``, the
   signature of the last successful build and ``current`` still on its snapshot mean no change: no extract. A refused
   clock (``current`` newer than this build's start) stops here, before any work.
   The source also says which Immich account it reads. When the data folder shows another one, its snapshots,
   cells and fits are deleted once the new extract is there, before anything of the new account is written.
4. Extract → point table → incremental placement or (re)fit (a full fit's labels go through the matching
   there) → names for the fresh ids: captions, else words of Immich's search or facts → overrides →
   :func:`~constellation_builder.writer.write_snapshot`.
5. Right after the swap, :func:`~constellation_builder.incremental.commit` saves the fit or the assignment, then the
   build state (signature, snapshot, fit) goes to ``<data>/state/``.
6. Cells for the new snapshot, from the thumbs mount or from Immich's API, with ``should_stop`` wired to
   the pause file and ``MemAvailable``; then the cells no kept snapshot refers to are deleted. Over the API this can
   take hours; the map is published and usable since step 4, and a cell shows as soon as it is written. A scheduled
   run (``--if-changed``) then looks every :data:`NEW_BUILD_CHECK_S` whether there is something new to build, and
   leaves the rest of the cells to the next run: it holds the lock that the next build needs.

**The window between the swap and** ``commit()``. ``current`` moves before the fit and assignment of its layout are
saved. A crash in between leaves a published snapshot whose layout the model store does not know: the next build then
starts from the previous assignment, so it can hand the same fresh ids to different constellations than the published
snapshot shows, and stars placed incrementally are placed again (they may move). Both heal with that next build, which
publishes a consistent snapshot. The order is kept because the reverse is worse: an assignment saved for a snapshot
that then fails its check would describe a layout nobody ever saw. Nothing runs between the swap and ``commit()``; the
build state is saved after both, so a crash before it only makes the next ``--if-changed`` run build again.

Logs carry counts, times, modes and versions only: never an asset id, caption, person or place name, thumbnail path,
override name or connection setting (AGENTS.md, Limits).
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np
from constellation_core import immich, sources
from constellation_core.lockstate import read_pause_state
from constellation_core.snapshot import VERSION_PATTERN, SnapshotError, uuid_text

from constellation_builder import (
    __version__,
    cells,
    immich_thumbs,
    incremental,
    names,
    overrides,
    progress,
    source,
    state,
    words,
    writer,
)
from constellation_builder.cli import Config
from constellation_builder.extract import Extract, ExtractError
from constellation_builder.matching import MatchingError
from constellation_builder.modelstore import ModelStoreError
from constellation_builder.points import PointTable, PointTableError, build_point_table

log = logging.getLogger(__name__)

#: Priority increment at start: Immich's imports come first. Lowering needs no capability, so ``cap_drop: [ALL]``
#: stays; a ``nice`` on the host would not reach a ``docker compose run`` container.
NICE = 10
GIB = 1024**3
#: (up to this many photos, the default minimum of ``MemAvailable``), scaled to leave headroom for a full fit across
#: the whole process tree.
MIN_MEMORY = ((10_000, 2 * GIB), (20_000, 3 * GIB), (75_000, 4 * GIB))
#: Above the last row: 1 GiB more for each further 25,000 photos, begun or whole. Extrapolated, not measured.
PHOTOS_PER_GIB = 25_000
PAUSED = "paused by the pause file"
LOW_MEMORY = "low memory"
BUILD_LOCK = "builder.lock"
CELLS = "cells"
#: How long a fill over the API goes on before it makes room for a build with new photos or new source rules. Long
#: against a build (minutes), so a library that changes all the time still gets its cells.
NEW_BUILD_CHECK_S = 1800.0

Outcome = Literal["built", "no change", "cells", "skipped"]


class BuildError(RuntimeError):
    """A build that stopped on purpose. The message is safe to log: it names a rule or a version, never data."""


class AfterSwapError(BuildError):
    """The snapshot is published, but saving what the next build needs failed. The message says so."""


class Source(Protocol):
    """Where a build's data comes from: Immich's Postgres in production, a synthetic extract in tests.

    A source of Immich also has ``owner``, the :class:`source.Owner` it reads, known after :meth:`signature`. A
    synthetic one has none, and its data folder gets no mark of an account. The same goes for what
    :class:`PostgresSource` has for the parts of Immich that can be missing (``version``, ``off``, ``held``,
    ``remember`` and ``restore``) and for whose the source rules are (``follow_map``).
    """

    def signature(self) -> str:
        """Connect, check the schema (raise when it fails) and return the change signature. Reads no asset."""
        ...

    def extract(self) -> Extract:
        """Everything a build needs, validated."""
        ...

    def signature_now(self) -> str:
        """The signature that a build started now would find. Asked during a long cell fill."""
        ...


class PostgresSource:
    """Immich's Postgres through :mod:`constellation_builder.source`: one read-only connection for the whole build.

    The source rules are read once, here, so the signature and the extract use the same rules even when the
    API saves new ones during the build. Rules of another account are not used, and a damaged file without a good copy
    stops the build (sources.md §2, §4): :meth:`signature` decides both, because only then the account is known.
    """

    def __init__(self, rules_path: Path | None = None) -> None:
        self._conn: Any = None
        self.owner: source.Owner | None = None
        self._rules_path = rules_path
        self._before: source.Before | None = None
        #: The optional parts that :meth:`signature` could not read → why, and those of them that a rule needs.
        self.off: dict[str, str] = {}
        self._read_off: frozenset[str] = frozenset()
        self.held: frozenset[str] = frozenset()
        self._rules_of: str | None = None
        self._map_of: str | None = None
        self._loaded: sources.Loaded | None = None
        while rules_path is not None:
            self._rules_of = sources.rules_owner(rules_path)
            self._loaded = sources.read_rules(rules_path)
            # Else the API changed the account in between, and these can be the rules of the other one.
            if sources.rules_owner(rules_path) == self._rules_of:
                break
        self.rules = sources.NO_RULES if self._loaded is None else self._loaded.rules

    def _connection(self) -> Any:
        if self._conn is None:
            self._conn = source.connect()
        return self._conn

    def follow_map(self, snapshots: Path) -> None:
        """Before :meth:`signature`: rules that name no account are of the account whose map this is."""
        self._map_of = immich.read_owner_mark(snapshots) or None

    def _settle_rules(self) -> None:
        """Take the source rules of the account of this build. The API moves them at a change of account, and this can
        run before, during or after that."""
        assert self.owner is not None
        if self._rules_path is None or self._loaded is None:
            return
        whose, mine = self._rules_of or self._map_of, immich.owner_mark(self.owner.id)
        if whose is not None and whose != mine:
            log.info("sources: the rules here are of another account and are not used")
            # In this order: the API writes the new owner before it moves anything back.
            self._loaded = sources.read_aside(self._rules_path, mine)
            if sources.rules_owner(self._rules_path) == mine:
                self._loaded = sources.read_rules(self._rules_path)
            self.rules = self._loaded.rules
        if self._rules_of is None and sources.waiting(self._rules_path, whose or mine):
            # The owner file got lost after a change of account; the API sorts it out, or says that it cannot.
            self._loaded, self.rules = sources.Loaded("corrupt"), sources.NO_RULES
        if self._loaded.state == "corrupt":
            raise source.SourceError(
                "the file with the choices of Sources is damaged and has no good copy, so nobody knows which photos to "
                "leave out; the map stays as it is until somebody saves in Sources (sources.md §2)"
            )

    def version(self) -> immich.Version | None:
        """Immich's version, asked now."""
        return source.server_version()

    def signature(self) -> str:
        conn = self._connection()
        with conn.cursor() as cur:
            immich.execute(cur, source.SESSION_SQL)
            try:
                facts = immich.check_schema(cur, build=True)
            except immich.SchemaError as exc:
                log.error("Immich schema check failed (%d checks); nothing was read", len(exc.failures))
                raise
            if self.owner is None:  # once: the whole build reads one account
                self.owner = source.find_owner(cur)
                self._settle_rules()
            self._read_off = frozenset(facts.off)
            self.off, self.held = facts.off, source.rules_held(facts, self.rules)
            if "albums" not in self.off and not self.owner.alone and not immich.member_access(cur):
                # The rules on albums work. The list in Sources does not: a name could be somebody else's.
                self.off["albums"] = immich.NO_RIGHT
            for note in immich.schema_notes(facts):
                log.warning("Immich schema: %s; the map goes on without it", note)
            return source.with_rules(immich.change_signature(cur, self.owner.id), self.rules, "albums" not in facts.off)

    def remember(self, snapshots: Path | None, since: datetime | None) -> None:
        """What to keep of the last map while a part is off. ``snapshots`` is None when that map is of another account;
        ``since`` is :attr:`source.Before.since`."""
        needed = self.held or set(self.off) - {"albums"}
        last = source.LastMap.load(snapshots) if needed and snapshots is not None else None
        self._before = source.Before(self._read_off, last, since)

    def restore(self, table: PointTable) -> PointTable:
        """``table`` with what the last map says of the parts that are off."""
        off = set(self.off) - {"albums", "stacks"}
        last = None if self._before is None else self._before.last
        return table if last is None or not off else last.restore(table, off)

    def extract(self) -> Extract:
        # read_extract checks the schema again (milliseconds) and reads the signature again inside its own
        # transaction; that one is the signature the build state stores, because it describes the data read.
        if self.owner is None:
            self.signature()
        assert self.owner is not None
        return source.read_extract(self._connection(), self.rules, self.owner.id, self._before)

    def signature_now(self) -> str:
        # With the rules as they are now, and over a connection of its own: ours has been idle for a long time.
        fresh = PostgresSource(self._rules_path)
        fresh._map_of = self._map_of
        try:
            return fresh.signature()
        finally:
            fresh.close()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


@dataclass(eq=False)
class BuildResult:
    """What :func:`build` did. Every outcome is exit code 0; failures raise."""

    outcome: Outcome
    reason: str  #: one short line, safe to log
    version: str | None = None  #: the published snapshot (``built``), or the current one (``no change``, ``cells``)
    placement: incremental.Placement | None = None
    fill: cells.FillReport | None = None


# ---------------------------------------------------------------------------------------------------------------------
# The build
# ---------------------------------------------------------------------------------------------------------------------


def build(
    config: Config,
    src: Source,
    *,
    seed: int | None = None,
    lock_state: Callable[[], str] | None = None,
    mem_available: Callable[[], int | None] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> BuildResult:
    """Run one build (module docstring). Returns the outcome; raises on a failed build.

    ``seed`` makes the fit reproducible and single-threaded (tests only). ``lock_state``, ``mem_available`` and
    ``clock`` replace the pause file, ``/proc/meminfo`` and the wall clock (tests only).
    """
    t0 = time.perf_counter()
    os.nice(NICE)
    lock = lock_state or (lambda: read_pause_state(config.pause_file))
    mem = mem_available or (lambda: read_mem_available(config.meminfo))
    now = clock or (lambda: datetime.now(UTC))

    if lock() != "free":
        log.info("skipped: %s (it says held, or it is missing or out of date; docs/specs/lock-helper.md)", PAUSED)
        return _blocked(config.data, "paused", PAUSED, now)
    minimum = min_memory(config, known_photos(config.data) or 0)
    if low := low_memory(mem(), minimum, config.mem_limit):
        log.info("skipped: %s", low)
        return _blocked(config.data, "low_memory", LOW_MEMORY, now)

    with build_lock(config.data) as got:
        if not got:
            log.info("skipped: another build is running")
            return BuildResult("skipped", "another build is running")
        earlier = state.load_blocked(config.data)
        _unblock(config.data)
        runs = progress.Runs(config.data, now)
        version: Callable[[], immich.Version | None] = getattr(src, "version", lambda: None)
        runs.begin(version())
        try:
            result = _locked_build(config, src, seed, lock, mem, now, minimum, earlier, runs)
        except Exception as exc:
            runs.failed(exc)
            raise
        if result.outcome != "skipped":
            _unblock(config.data)  # a run that was started next to this one may have left a note
    log.info("build: %s in %.1f s", result.outcome, time.perf_counter() - t0)
    return result


def _locked_build(
    config: Config,
    src: Source,
    seed: int | None,
    lock: Callable[[], str],
    mem: Callable[[], int | None],
    now: Callable[[], datetime],
    checked_memory: int,
    earlier: state.Blocked | None,
    runs: progress.Runs,
) -> BuildResult:
    data = config.data
    snapshots = data / writer.SNAPSHOTS

    t = time.perf_counter()
    if hasattr(src, "follow_map"):
        src.follow_map(snapshots)
    signature = src.signature()
    log.info("source: schema check passed, change signature read in %.2f s", time.perf_counter() - t)
    owner: source.Owner | None = getattr(src, "owner", None)
    same_owner = owner is None or state.settle_owner(data, owner.id, chosen=owner.chosen, alone=owner.alone)
    saved = state.load_state(data)
    current = writer.current_version(snapshots)
    if hasattr(src, "remember"):
        made_at = None if current is None else f"{_time_of(current):%Y-%m-%dT%H:%M:%SZ}"
        runs.parts(src.off, src.held, made_at, same_owner)
        src.remember(snapshots if same_owner else None, runs.since("stacks"))
    unchanged = same_owner and saved is not None and saved.signature == signature and saved.snapshot == current
    if config.if_changed and unchanged:
        assert saved is not None and current is not None
        runs.ended("unchanged")
        if saved.cells_pending and config.cells:
            log.info("no change since snapshot %s; its cell fill is not finished, filling cells only", current)
            extract = _extract(src)
            table = _points(extract, src)
            fill = _fill_and_clean(config, extract, table, lock, mem, src)
            if fill is not None and not fill.stopped:
                state.save_state(data, replace(saved, cells_pending=False))
            return BuildResult("cells", "no change, pending cells filled", current, fill=fill)
        log.info("no change since snapshot %s; nothing built", current)
        return BuildResult("no change", "no change", current)
    if config.if_changed:
        log.info("change: %s", "no saved build state" if saved is None else "the change signature or current moved")
    started = start_time(current, now)

    extract = _extract(src)
    needed = min_memory(config, extract.n)
    if needed > checked_memory and (low := low_memory(mem(), needed, config.mem_limit)):
        log.info("skipped: %s", low)
        return _blocked(data, "low_memory", LOW_MEMORY, now, earlier)
    table = _points(extract, src)
    if owner is not None and not same_owner:
        state.forget_photos(data, owner.id, extract.embedding_width)
    placement = incremental.run(
        data,
        table.ids,
        extract.embedding[table.embedding_rows],
        force_full=config.full,
        threads=config.threads,
        seed=seed,
        waiting=extract.waiting,
    )
    log.info(
        "layout: %s (%s) in %.1f s; %d constellations, %d of %d stars placed by transform() (%.1f %%), strength "
        "from %s%s",
        placement.mode.kind,
        placement.mode.reason,
        placement.seconds.get("layout", 0.0),
        _count_ids(placement.constellation),
        placement.placed,
        table.n,
        100 * placement.placed / max(table.n, 1),
        placement.strength_source,
        f"; {placement.report}" if placement.report is not None else "",
    )

    fresh, named, how = _names(config, extract, table, placement, lock)

    t = time.perf_counter()
    version = writer.write_snapshot(
        data,
        table,
        placement.layout(),
        named,
        placement.fit_info(),
        extract.waiting,
        __version__,
        started,
    )
    # Nothing between the swap above and commit() below: that is the crash window of the module docstring.
    try:
        incremental.commit(data, placement, fresh)
    except Exception as exc:
        raise AfterSwapError(
            f"snapshot {version} is published, but saving its fit and assignment failed ({describe(exc)}); "
            "the next build lays out from the previous fit and heals this"
        ) from exc
    how.save(data)
    log.info(
        "snapshot: published %s with %d points, %d folded, %d waiting, fit %s (%d stars, %d placed) in %.2f s",
        version,
        table.n,
        int(table.folded.shape[0]),
        extract.waiting,
        placement.fit.version,
        placement.fit.stars,
        placement.placed,
        time.perf_counter() - t,
    )
    built = state.BuildState(
        signature=extract.signature,
        snapshot=version,
        fit=placement.fit.version,
        built_at=f"{started.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}",
        cells_pending=True,
    )
    try:
        state.save_state(data, built)
    except OSError as exc:
        raise AfterSwapError(
            f"snapshot {version} is published, but saving the build state failed ({describe(exc)}); "
            "the next run builds again"
        ) from exc
    runs.ended("built")  # filling the cells can take hours, and the map is there

    fill = None
    if config.cells:
        fill = _fill_and_clean(config, extract, table, lock, mem, src)
        if fill is not None and not fill.stopped:
            try:
                state.save_state(data, replace(built, cells_pending=False))
            except OSError as exc:
                # The snapshot is published: the generic "current unchanged" line of cli.main would be wrong here.
                raise AfterSwapError(
                    f"snapshot {version} is published and its cells are filled, but saving the build state failed "
                    f"({describe(exc)}); the next run fills the cells again"
                ) from exc
    else:
        log.info("cells: skipped (--no-cells); the next run fills them")
    return BuildResult("built", placement.mode.kind, version, placement=placement, fill=fill)


# ---------------------------------------------------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------------------------------------------------


def start_time(current: str | None, now: Callable[[], datetime]) -> datetime:
    """This build's start time (its version's time part), checked against ``current`` with :func:`check_clock`.

    A build that starts in the same second as ``current``'s would get a version that sorts before or after
    ``current`` by its random suffix alone (snapshot.md §2.2), so the writer would refuse it half of the time. It
    starts in the next second instead; that costs under a second, and only on back-to-back manual runs.
    """
    started = now()
    if current is not None and current[:16] == _stamp(started):
        time.sleep(1.001 - started.microsecond / 1e6)
        started = now()
    check_clock(current, started)
    return started


def check_clock(current: str | None, started: datetime) -> None:
    """Refuse a build whose version would sort before ``current`` (snapshot.md §2.3: never repoint to an older one).

    Compared on the time part only, before any work, so a clock that was ahead and then set back costs one log line
    per run instead of a whole fit. Raises :class:`BuildError`.
    """
    if current is None:
        return
    stamp = _stamp(started)
    if current[:16] > stamp:
        log.error(
            "refused: snapshots/current (%s) is newer than this build's start (%s), so the clock was ahead and was "
            "set back. The builder never moves current to an older version: wait until the clock passes %s UTC, or "
            "repoint current by hand to an older version (snapshot.md §2.3)",
            current,
            stamp,
            current[:16],
        )
        raise BuildError("current is newer than this build's start time (clock set back); nothing built")


def _extract(src: Source) -> Extract:
    t = time.perf_counter()
    extract = src.extract()
    extract.validate()
    log.info(
        "extract: %d assets, %d faces of %d people, %d waiting in %.2f s",
        extract.n,
        extract.n_faces,
        extract.n_people,
        extract.waiting,
        time.perf_counter() - t,
    )
    return extract


def _points(extract: Extract, src: Source) -> PointTable:
    t = time.perf_counter()
    table = build_point_table(extract)
    restore = getattr(src, "restore", None)
    if restore is not None:
        table = restore(table)
    log.info(
        "points: %d points, %d folded copies, %d people, %d cities, %d countries, %d cameras in %.2f s",
        table.n,
        int(table.folded.shape[0]),
        len(table.people),
        len(table.cities),
        len(table.countries),
        len(table.cameras),
        time.perf_counter() - t,
    )
    return table


def _names(
    config: Config,
    extract: Extract,
    table: PointTable,
    placement: incremental.Placement,
    lock: Callable[[], str],
) -> tuple[dict[int, str | None], dict[int, overrides.Named], words.Methods]:
    """(the builder's new names, for ``commit``; the final name entry of every id in the layout; how each was found).

    New names are for the fresh ids, and for those that have facts only because the words could not be asked: they get
    their word as soon as that works.
    """
    t = time.perf_counter()
    wanted = placement.need_names
    present = [int(c) for c in np.unique(placement.constellation[placement.constellation > 0])]
    entries = overrides.load_overrides(config.overrides)
    how = words.Methods.load(config.data).follow(present, placement.predecessors)
    server = words.server(config.immich_url, config.immich_api_key)
    again = [c for c in present if c in how.unasked and c not in wanted] if server is not None else []

    captions = names.name_constellations(table.captions, placement.constellation, [*wanted, *again])
    enough = names.enough_captions(table.captions, placement.constellation) if captions else set()
    fresh = {c: n for c, n in captions.items() if n is not None and c in enough}
    how.named("captions", fresh)

    left = [c for c in (*wanted, *again) if c not in fresh]
    given = [n for c, n in {**placement.names, **fresh}.items() if n is not None and c in present and c not in left]
    given += [o.name for o in entries.values() if o.name is not None]
    taken = {n.casefold() for n in given}
    asked = False
    if left and server is not None:
        try:
            search = words.SmartSearch(*server, paused=lambda: lock() != "free")
            hits = words.word_hits(
                config.data,
                table.ids,
                table.folded,
                table.folded_winner,
                extract.embedding,
                table.embedding_rows,
                search,
            )
            fits = words.best_words(hits, placement.constellation, left)
            by_word = names.word_names(table, placement.constellation, fits, taken)
        except Exception as exc:  # any error: a map with plainer names is better than no map
            log.warning(
                "names: no words from Immich's search (%s); facts instead, the next build asks again", describe(exc)
            )
        else:
            asked = True
            fresh |= by_word
            how.named("words", by_word)
    # A name that was given for want of a word stays when there is still none.
    facts = [c for c in left if c not in fresh and c not in again]
    taken |= {n.casefold() for c in again if c not in fresh and (n := placement.names.get(c)) is not None}
    by_fact: dict[int, str] = {}
    try:
        by_fact = names.fact_names(table, placement.constellation, facts, taken)
    except Exception as exc:  # a map with numbers is better than no map too
        log.warning("names: no facts (%s); those constellations keep their number", describe(exc))
    fresh |= by_fact
    how.named("facts", by_fact)
    how.unasked = set() if asked else {c for c in {*how.unasked, *left} if c not in fresh or c in by_fact}
    fresh |= {c: None for c in wanted if c not in fresh}

    every = {**placement.names, **fresh}
    named = overrides.apply_overrides({c: every.get(c) for c in present}, entries, placement.predecessors)
    log.info(
        "names: %d constellations, %d named now (%d by captions, %d by words, %d by facts, %d without a name), "
        "%d carried; overrides: %d valid, %d renamed, %d muted in %.2f s",
        len(named),
        len(fresh),
        sum(1 for c in fresh if how.of(c) == "captions"),
        sum(1 for c in fresh if how.of(c) == "words"),
        len(by_fact),
        sum(1 for n in fresh.values() if n is None),
        len(named) - len(fresh),
        len(entries),
        sum(1 for n in named.values() if n.name_source == overrides.NAME_SOURCE_OVERRIDE),
        sum(1 for n in named.values() if n.muted),
        time.perf_counter() - t,
    )
    return fresh, named, how


def cell_sources(extract: Extract, table: PointTable) -> list[cells.CellSource]:
    """One source per point with a thumbnail row: its UUID, ``thumbVersion`` and the winner's thumbnail path."""
    out = []
    for i in np.flatnonzero(table.thumb_version).tolist():
        path = extract.thumb_path[int(table.embedding_rows[i])]
        if path is not None:
            out.append(cells.CellSource(uuid_text(table.ids[i].tobytes()), int(table.thumb_version[i]), path))
    return out


def _fill_and_clean(
    config: Config,
    extract: Extract,
    table: PointTable,
    lock: Callable[[], str],
    mem: Callable[[], int | None],
    src: Source | None = None,
) -> cells.FillReport | None:
    """Fill the cells of ``table`` and delete those no kept snapshot refers to. Never raises: the snapshot is
    published already, and a cell problem must not fail the build (an unfinished fill stays pending in the state)."""
    cells_dir = config.data / CELLS
    minimum = min_memory(config, extract.n)
    stop_reason: list[str] = []
    looked = time.monotonic()

    def new_build_due() -> bool:
        nonlocal looked
        if remote is None or src is None or not config.if_changed or time.monotonic() - looked < NEW_BUILD_CHECK_S:
            return False
        looked = time.monotonic()
        try:
            return src.signature_now() != extract.signature
        except Exception as exc:  # the cells do not need the database
            log.warning("cells: cannot see whether there is something new to build (%s)", describe(exc))
            return False

    def should_stop() -> bool:
        if lock() != "free":
            stop_reason.append(PAUSED)
            return True
        if low := low_memory(mem(), minimum, config.mem_limit):
            stop_reason.append(low)
            return True
        if new_build_due():
            stop_reason.append("there is something new to build")
            return True
        return False

    remote = None
    if config.immich_url is not None and config.immich_api_key is not None:
        remote = immich_thumbs.ImmichThumbs(config.immich_url, config.immich_api_key)
        log.info("cells: the pictures come from Immich's API, %d at a time", remote.threads)
    t = time.perf_counter()
    fill = None
    try:
        fill = cells.fill_cells(
            cell_sources(extract, table),
            cells_dir,
            should_stop=should_stop,
            threads=min(cells.READ_THREADS, config.threads),  # STARLIGHTBOX_THREADS caps the reader pool too
            root=config.thumbs,
            remote=remote,
        )
        if fill.stopped:
            log.log(
                logging.WARNING if fill.stop_reason else logging.INFO,
                "cells: fill stopped (%s) with %d left after %.1f s; snapshot stays published, the next run resumes",
                fill.stop_reason or (stop_reason[0] if stop_reason else "stop requested"),
                fill.remaining,
                time.perf_counter() - t,
            )
        else:
            log.info("cells: fill done in %.1f s", time.perf_counter() - t)
    except Exception as exc:  # any error: the snapshot is published, so a cell problem must not fail the build
        log.error("cells: fill failed (%s); the snapshot stays published, the next run tries again", describe(exc))
    finally:
        if remote is not None:
            remote.close()
    try:
        cells.cleanup_cells(cells_dir, kept_snapshots(config.data / writer.SNAPSHOTS))
    except Exception as exc:
        log.error("cells: cleanup failed (%s); no cell was deleted after the failure", describe(exc))
    return fill


def kept_snapshots(snapshots: Path) -> list[Path]:
    """The version folders the snapshot cleanup kept (snapshot.md §2.3 step 7)."""
    return sorted(
        p for p in snapshots.iterdir() if VERSION_PATTERN.fullmatch(p.name) and p.is_dir() and not p.is_symlink()
    )


# ---------------------------------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------------------------------


@contextmanager
def build_lock(data: Path) -> Iterator[bool]:
    """Hold ``<data>/builder.lock`` (non-blocking ``flock``) for the block; yields whether it was free.

    The builder's own file, never another program's lock. ``flock`` locks belong to the open file, so the kernel drops
    the lock when the process dies: a crashed build never blocks the next one.
    """
    try:
        fd = os.open(Path(data) / BUILD_LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    except PermissionError:
        # A folder that root filled earlier, or a new Docker volume.
        raise BuildError(
            f"user {os.getuid()} cannot write in the data folder: run the builder as the owner of that folder, or give "
            f"it the folder with everything in it (chown -R {os.getuid()}:{os.getgid()})"
        ) from None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def known_photos(data: Path) -> int | None:
    """The photos in the current snapshot, exact copies included; ``None`` before the first build, or when its
    manifest cannot be read."""
    snapshots = Path(data) / writer.SNAPSHOTS
    version = writer.current_version(snapshots)
    if version is None:
        return None
    try:
        counts = json.loads((snapshots / version / "manifest.json").read_bytes())["counts"]
        return int(counts["points"]) + int(counts["folded"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def default_min_memory(photos: int) -> int:
    """The ``MemAvailable`` in bytes that a build of ``photos`` photos needs, when no setting says so."""
    for most, needed in MIN_MEMORY:
        if photos <= most:
            return needed
    most, needed = MIN_MEMORY[-1]
    return needed + GIB * -(-(photos - most) // PHOTOS_PER_GIB)


def min_memory(config: Config, photos: int) -> int:
    """STARLIGHTBOX_MIN_MEM_MIB in bytes, or :func:`default_min_memory`."""
    return default_min_memory(photos) if config.min_mem is None else config.min_mem


def low_memory(available: int | None, minimum: int, limit: int | None = None) -> str | None:
    """A phrase for the log when ``available`` (``None``: unreadable) or the container's ``limit`` (``None``: no limit)
    is under ``minimum``, else ``None``."""
    if limit is not None and limit < minimum:
        return f"{LOW_MEMORY} (the container's limit is {_mib(limit)}, {_mib(minimum)} needed)"
    if available is not None and available >= minimum:
        return None
    return f"{LOW_MEMORY} (MemAvailable {_mib(available)}, {_mib(minimum)} needed)"


def _blocked(
    data: Path,
    code: state.Reason,
    reason: str,
    now: Callable[[], datetime],
    earlier: state.Blocked | None = None,
) -> BuildResult:
    """The result of a skip, noted in ``<data>/state/``. A note that cannot be written never fails the run."""
    moment = now()
    try:
        state.note_blocked(data, code, moment, earlier)
    except OSError as exc:
        log.warning("the reason of this skip could not be saved (%s)", describe(exc))
    progress.note_skip(data, code, moment)
    return BuildResult("skipped", reason)


def _unblock(data: Path) -> None:
    """Drop the note of an earlier skip. Never fails the build."""
    try:
        state.clear_blocked(data)
    except OSError as exc:
        log.warning("the note of an earlier skip could not be removed (%s)", describe(exc))


def read_mem_available(meminfo: Path) -> int | None:
    """``MemAvailable`` of ``/proc/meminfo`` in bytes; ``None`` when it cannot be read (the caller then skips)."""
    try:
        text = Path(meminfo).read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) * 1024  # the kernel writes kB
    return None


#: Exceptions whose message names a rule, a field, a file kind or a count, never a value (each module's promise).
_SAFE_MESSAGES: tuple[type[BaseException], ...] = (
    BuildError,
    source.SourceError,
    state.OwnerChanged,
    immich.OwnerMissing,
    immich.SchemaError,
    immich.WriteRefused,
    ExtractError,
    PointTableError,
    writer.SnapshotWriteError,
    SnapshotError,
    ModelStoreError,
    MatchingError,
    cells.CellError,
    words.Unavailable,
)


def describe(exc: BaseException) -> str:
    """An exception as one log-safe phrase: the message only for the types listed above, else the type name. An
    ``OSError`` keeps its error text but not its file names."""
    if isinstance(exc, _SAFE_MESSAGES):
        return f"{type(exc).__name__}: {exc}"
    if isinstance(exc, OSError) and exc.strerror:
        return f"{type(exc).__name__}: {exc.strerror}"
    return type(exc).__name__


def _time_of(version: str) -> datetime:
    """The start time in a snapshot's version."""
    return datetime.strptime(version[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def _stamp(t: datetime) -> str:
    return f"{t.astimezone(UTC):%Y%m%dT%H%M%SZ}"


def _mib(n: int | None) -> str:
    return "unreadable" if n is None else f"{n // (1024 * 1024)} MiB"


def _count_ids(constellation: np.ndarray) -> int:
    return int(np.unique(constellation[constellation > 0]).size)

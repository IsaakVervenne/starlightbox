"""The snapshot versions the API serves (docs/specs/snapshot.md §2.4) and their cells (docs/specs/cell-cache.md §2),
whose photos they may show (docs/specs/api.md §15), and how the builds go (§17).

Only reads, and only below ``<data>/snapshots/`` and ``<data>/cells/``. A version is checked in full with
``constellation_core.snapshot`` before it is served, and only when :class:`Account` allows it. Thumbnails, previews,
cells, videos and the hidden points all follow the served versions, so that one check covers them. Logs name a version
and a count, never an asset or an account.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import stat
import struct
import time
import uuid
from array import array
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from weakref import WeakKeyDictionary

import httpx
from constellation_core import immich
from constellation_core.snapshot import (
    FILE_NAMES,
    MANIFEST,
    VERSION_PATTERN,
    SnapshotError,
    check_snapshot,
    load_manifest,
    read_file,
    read_sections,
    uuid_text,
)

log = logging.getLogger(__name__)

MAX_VERSIONS = 3
#: A version that failed its check is tried again after this long, not at every poll: the check reads every file.
RETRY_REJECTED_S = 600.0

MAX_CELL_BYTES = 64 * 1024
CELL_OK, CELL_NONE, CELL_PENDING, CELL_ERROR = range(4)
_CELLS_HEADER = struct.Struct("<4sHH")
_CELL_RECORD = struct.Struct("<IB3xI")
_OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOCTTY

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
#: The names that may follow ``/snapshots/<version>/``. Format 1 fixes them (snapshot.md §4.2), and the check of a
#: version makes sure its manifest lists exactly these.
SERVED_FILES = frozenset((*FILE_NAMES, MANIFEST))


def parse_uuid(text: str) -> str | None:
    """The canonical lower-case form of a UUID in a request, or None (api.md §1)."""
    lower = text.lower()
    return lower if _UUID.fullmatch(lower) else None


KEY_TIMEOUT_S = 5.0

#: Why no account is known, as a stage of api.md §16.
Trouble = Literal["immich", "address", "key", "account"]
#: Stands for the account in :attr:`Account.confirmed` when there is neither a mark nor a database: the demo.
NO_ACCOUNT = "none"

_TROUBLE_LINES: dict[Trouble, tuple[int, str]] = {
    "immich": (logging.WARNING, "immich did not say whose key this is (%s)"),
    "address": (
        logging.WARNING,
        "the answer to whose key this is, is not one of Immich itself (%s); is STARLIGHTBOX_IMMICH_URL right?",
    ),
    "key": (logging.ERROR, "immich does not accept the API key (%s)"),
    "account": (
        logging.ERROR,
        "the API key may not say whose it is, and it does not see the photos of the map (%s): give it the permission "
        f"user.read, or set {immich.OWNER_ENV} for the API and the builder",
    ),
}


class Account:
    """The one Immich account this process shows (api.md §15).

    ``chosen`` comes from the setting or, once :meth:`ask` got an answer, from the API key. A key that may not say whose
    it is leaves it to the builder: its mark (``snapshots/owner.json``) names the account, and the key must see the
    photos of the map. Until one of these is there, nothing is shown. Nothing of it is kept on disk, so after a restart
    Immich has to answer again.
    """

    def __init__(self, chosen: uuid.UUID | None, database: bool) -> None:
        self._chosen = chosen
        self._database = database
        self._mark: str | None = None
        #: Immich said that the key may not say whose it is.
        self._builder_decides = False
        #: The marks whose photos the key has shown since this process started.
        self._seen: set[str | None] = set()
        #: The library was seen to hold the photos of no other account, so a snapshot without a mark is the account's.
        self._alone = False
        self._found: tuple[str | None, uuid.UUID] | None = None
        #: Nobody could tell whose photos to show at the last try, and the log says what to set.
        self.unknown = False
        #: Why :meth:`ask` found no account, at the last try.
        self.trouble: Trouble | None = None
        self._said: tuple[Trouble | None, str] = (None, "")
        #: The mark of the account that is shown; None while nobody knows. Sessions and source rules belong to it.
        self.confirmed: str | None = None
        #: The first one since the start.
        self.first: str | None = None
        self._settle()

    def _settle(self) -> None:
        """Bring ``confirmed`` up to date."""
        mark, now = self._mark, None
        if self._chosen is not None:
            now = immich.owner_mark(self._chosen)
        elif self._agreed(mark):
            if mark is not None:
                now = mark
            elif not self._database:
                now = NO_ACCOUNT
            elif self._alone and self._found is not None:
                now = immich.owner_mark(self._found[1])
                self._seen.add(now)  # the builder is about to write this mark
        if self.first is None:
            self.first = now
        self.confirmed = now

    def _agreed(self, mark: str | None) -> bool:
        """The builder decides, and the key has shown photos of the map with this mark."""
        return self._builder_decides and (mark in self._seen or (mark is None and not self._database))

    async def ask(self, url: str, key: str, snapshots: Path, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Ask Immich whose key this is, until that is known. What was known stays when Immich is away."""
        if self._chosen is not None:
            return
        mark = await asyncio.to_thread(immich.read_owner_mark, snapshots)
        if self._agreed(mark):
            self.trouble = None
            return
        try:
            # As for the thumbnails: no redirects, so the key stays here, and no proxy from the environment.
            async with httpx.AsyncClient(
                base_url=url,
                headers={"x-api-key": key},
                timeout=KEY_TIMEOUT_S,
                follow_redirects=False,
                trust_env=False,
                transport=transport,
            ) as client:
                trouble, why = await self._whose(client, snapshots, mark)
        except httpx.HTTPError as exc:
            trouble, why = "immich", type(exc).__name__
        self.trouble = trouble
        if (trouble, why) != self._said and trouble is not None:  # once, not at every try
            level, line = _TROUBLE_LINES[trouble]
            log.log(level, f"account: {line}", why)
        self._said = (trouble, why)
        self._settle()

    async def _whose(self, client: httpx.AsyncClient, snapshots: Path, mark: str | None) -> tuple[Trouble | None, str]:
        answer = await client.get("/api/users/me")
        status = answer.status_code
        if status == 200 and (owner := immich.owner_in_answer(answer.content)) is not None:
            self._chosen = owner
            log.info("account: from the API key")
            return None, ""
        if status != 403:
            return _trouble_of(status), f"status {status}"
        if not self._builder_decides:
            log.info("account: the API key may not say whose it is (status 403); the builder decides")
        self._builder_decides = True
        if mark == immich.BAD_MARK or self._agreed(mark):
            return None, ""
        photos = await asyncio.to_thread(_some_photos, snapshots)
        # No map yet, so there is nothing to prove; or the builder changed the account just now, and the next try looks.
        if not photos or await asyncio.to_thread(immich.read_owner_mark, snapshots) != mark:
            return None, ""
        seen = 0
        for i, photo in enumerate(photos):
            path = f"/api/assets/{photo}/thumbnail"
            async with client.stream("GET", path, params={"size": "thumbnail", "edited": "true"}) as picture:
                status = picture.status_code
                kind = picture.headers.get("content-type", "").partition(";")[0].strip().lower()
            if status == 200 and kind.startswith("image/"):
                seen += 1
            elif status == 403:
                return "account", "it lacks asset.view too"
            elif status not in (400, 404) or kind != "application/json":  # Immich's own "not this account's, or gone"
                return _trouble_of(status), f"status {status} for a photo"
            if seen >= immich.proof_enough(len(photos)):
                self._seen.add(mark)
                return None, ""
            if seen + len(photos) - i - 1 < immich.proof_enough(len(photos)):
                break
        return "account", "they are of another account, or gone from Immich"

    @property
    def unproven(self) -> bool:
        """There is no mark, and the database can tell whether the photos here are the account's."""
        return self._mark is None and self._database and not self._alone

    def allows(self, mark: str | None) -> bool:
        """Whether snapshots with this mark (``immich.read_owner_mark``) may be served."""
        if mark != self._mark:
            self.unknown = False  # the builder has decided meanwhile
        self._mark = mark
        self._settle()
        if self._chosen is None and not self._agreed(mark):
            return False
        if mark is None:
            # Of an older version. Without a database and without a chosen account there is nothing to compare with;
            # that is the synthetic snapshot of the demo and the tests, because the builder marks what it makes.
            return self._alone or (self._chosen is None and not self._database)
        if mark == immich.BAD_MARK:
            return False
        return self._chosen is None or immich.owner_mark(self._chosen) == mark

    def owner(self, cursor: Any) -> uuid.UUID:
        """The account every query is for. Raises :class:`constellation_core.immich.OwnerUnknown`."""
        owner = self._owner(cursor)
        self._settle()
        if self._chosen is None and not self._agreed(self._mark):
            raise immich.OwnerUnknown("the API key has not shown yet that these photos are its account's")
        return owner

    def _owner(self, cursor: Any) -> uuid.UUID:
        mark = self._mark
        if self._chosen is not None and not self.unproven:
            return self._chosen
        if self._found is not None and self._found[0] == mark and not self.unproven:
            return self._found[1]
        owners = immich.owners(cursor)
        if self._chosen is not None:
            self._alone = owners == [self._chosen]
            return self._chosen
        if mark is None:
            self._alone = len(owners) == 1
            candidates = owners
        else:
            candidates = [o for o in owners if immich.owner_mark(o) == mark]
        if not owners:  # a new Immich: nothing to choose yet
            raise immich.OwnerUnknown("there is no photo in this library yet")
        if len(candidates) != 1:
            message = (
                f"{len(owners)} account(s) have photos in this library and it is not known which one to show: set "
                f"{immich.OWNER_ENV} for the API and the builder"
            )
            if not self.unknown:  # once, not at every poll
                log.error("account: %s", message)
            self.unknown = True
            raise immich.OwnerUnknown(message)
        self.unknown = False
        self._found = (mark, candidates[0])
        return candidates[0]


@dataclass(frozen=True)
class Version:
    """What the API keeps in memory of one served version."""

    name: str
    folder: Path
    n: int
    ids: bytes
    thumb_versions: array
    known: frozenset[bytes]
    #: Folded exact copy -> the 16 bytes of the point that carries it (snapshot.md §9), for search and similar (§10.1).
    copies: dict[bytes, bytes]
    built_at: str = ""
    #: Photos that Immich had not looked at yet when this map was made.
    waiting: int = 0


def _readable(folder: Path) -> bool:
    """A real folder with real files and a manifest. The builder never writes a link inside ``snapshots/`` except
    ``current``, so any other one is not the builder's and could lead out of the data folder."""
    if any(path.is_symlink() for path in (folder, *(folder / name for name in SERVED_FILES))):
        return False
    try:
        with (folder / MANIFEST).open("rb") as f:
            return bool(f.read(1))
    except OSError:
        return False


def _trouble_of(status: int) -> Trouble:
    if status == 401:
        return "key"
    return "immich" if status >= 500 or status == 429 else "address"


def _some_photos(snapshots: Path) -> list[str]:
    """Up to ``immich.PROOF_PHOTOS`` photos of the current map that have a thumbnail, from all over it; none without a
    map that can be read."""
    try:
        folder = snapshots / str((snapshots / "current").readlink())
        if not VERSION_PATTERN.fullmatch(folder.name) or folder.parent != snapshots or not _readable(folder):
            return []
        manifest = load_manifest(folder)
        files = manifest["files"]
        ids = bytes(read_sections(read_file(folder, manifest, "ids.bin"), files["ids.bin"])["ids"])
        thumbs = read_sections(read_file(folder, manifest, "points.bin"), files["points.bin"])["thumbVersion"]
    except (OSError, SnapshotError):
        return []
    points = [i for i, v in enumerate(thumbs) if v]
    count = min(immich.PROOF_PHOTOS, len(points))
    return [uuid_text(ids[16 * i : 16 * i + 16]) for i in (points[k * len(points) // count] for k in range(count))]


def _subset_of(version: Version, shown: frozenset[bytes]) -> bool:
    """Whether ``version`` shows nothing that ``shown`` (the current map's points and folded copies) misses."""
    return version.known <= shown and version.copies.keys() <= shown


class SnapshotStore:
    """``refresh()`` follows ``current``; everything else answers from memory. One thread refreshes at a time (the
    app's poll loop); readers see either the old tuple of versions or the new one.

    ``allows`` is :meth:`Account.allows`: it gets the mark of the folder, and nothing is served when it says no."""

    def __init__(
        self, snapshots: Path, allows: Callable[[str | None], bool], clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._dir = snapshots
        self._allows = allows
        self._clock = clock
        self._served: tuple[Version, ...] = ()
        #: The mark the folder had when ``_served`` was read.
        self._served_mark: str | None = None
        #: Assets of the current map that Immich's database says are no longer visible (between two builds).
        self._hidden: frozenset[bytes] = frozenset()
        #: Older versions already seen to hold assets missing from ``current``, so polls do not re-check them.
        self._dropped: tuple[str, set[str]] = ("", set())
        self._generation = 0
        self._rejected: dict[str, float] = {}
        self._healthy: bool | None = None
        self._problem: str | None = None
        #: There is a map, and :class:`Account` does not allow it.
        self.withheld = False

    @property
    def versions(self) -> tuple[Version, ...]:
        """``current``'s version first, then the newest others."""
        return self._served

    @property
    def hidden(self) -> frozenset[bytes]:
        """16-byte UUIDs of assets on the current map that Immich says are no longer visible."""
        return self._hidden

    @property
    def generation(self) -> int:
        """Changes whenever the served versions or :attr:`hidden` change."""
        return self._generation

    @property
    def healthy(self) -> bool:
        return bool(self._healthy)

    def get(self, name: str) -> Version | None:
        return next((v for v in self._served if v.name == name), None)

    def knows(self, uuid: str) -> bool:
        """Whether a served version still shows this asset (api.md §1 "known")."""
        raw = bytes.fromhex(uuid.replace("-", ""))
        return raw not in self._hidden and any(raw in v.known for v in self._served)

    def set_hidden(self, hidden: frozenset[bytes]) -> bool:
        """Replace the set of assets hidden since the last build. Returns True when it changed."""
        if hidden == self._hidden:
            return False
        self._hidden = hidden
        self._generation += 1
        return True

    def kept_thumbs(self, candidates: Collection[bytes]) -> set[tuple[bytes, int]]:
        """``(uuid bytes, thumbVersion)`` pairs among ``candidates`` that a served version still shows."""
        versions, hidden = self._served, self._hidden
        wanted = set(candidates) - hidden
        if not wanted or not versions:
            return set()
        kept: set[tuple[bytes, int]] = set()
        for version in versions:
            if wanted.isdisjoint(version.known):
                continue
            ids, thumbs = version.ids, version.thumb_versions
            for i in range(version.n):
                raw = ids[16 * i : 16 * i + 16]
                if raw in wanted and (v := thumbs[i]):
                    kept.add((raw, int(v)))
        return kept

    def refresh(self) -> None:
        """Read ``current`` and the folder again. Never raises; a problem keeps what was served (snapshot.md §2.4)."""
        try:
            problem = self._refresh()
        except Exception as exc:
            # The type only: an OSError's text holds a path.
            problem = f"the snapshot folder cannot be read ({type(exc).__name__})"
        healthy = problem is None
        # A new reason is worth a line too: "no current" can become "of another account".
        if healthy != self._healthy or problem != self._problem:
            if healthy:
                log.info("healthy: serving %d version(s), current %s", len(self._served), self._served[0].name)
            else:
                log.warning("degraded: %s", problem)
        self._healthy, self._problem = healthy, problem

    def _refresh(self) -> str | None:
        before = self._served
        mark = immich.read_owner_mark(self._dir)
        allowed = self._allows(mark)
        self.withheld = not allowed and (self._dir / "current").is_symlink()
        if not allowed:
            changed = bool(self._served or self._hidden)
            self._served = ()
            self._hidden = frozenset()
            self._dropped = ("", set())
            if changed:
                self._generation += 1
            if not self.withheld:  # a new installation: nobody has to set anything for that
                return "there is no current snapshot"
            return (
                "it is not known yet whose photos the snapshots show, or they are of another Immich account; a line "
                f"with account: says more. If this stays, give the API and the builder the same {immich.OWNER_ENV} and "
                "run a build"
            )
        # A new mark means other photos. Any other problem keeps the versions in memory; now they must go, and nothing
        # of them may be used again: the builder has deleted them, and there is no new map until its build is done.
        same = mark == self._served_mark
        try:
            found = self._read_versions(reuse=same)
        finally:
            if not same:
                changed = bool(self._served or self._hidden)
                self._served, self._served_mark = (), mark
                self._hidden = frozenset()
                self._dropped = ("", set())
                if changed:
                    self._generation += 1
        if immich.read_owner_mark(self._dir) != mark:
            changed = bool(self._served or self._hidden)
            self._served = ()
            self._hidden = frozenset()
            self._dropped = ("", set())
            if changed:
                self._generation += 1
            return "the snapshots just became those of another Immich account"
        if isinstance(found, str):
            return found
        self._served = found
        if self._hidden:
            current = found[0]
            shown = current.known | current.copies.keys() if current.copies else current.known
            self._hidden = self._hidden & shown
        if self._served != before:
            self._generation += 1
        return None

    def _read_versions(self, reuse: bool) -> tuple[Version, ...] | str:
        """``current``'s version and the newest others that show nothing ``current`` misses, or what is wrong.
        ``reuse`` takes a version that is in memory already from there."""
        try:
            target = str((self._dir / "current").readlink())
        except OSError:
            return "there is no current snapshot"
        # A bare version name and nothing else, so the link can never lead out of the folder.
        if not VERSION_PATTERN.fullmatch(target):
            return "current does not point at a version"
        current = self._load(target, reuse)
        if current is None:
            return "the current snapshot cannot be used"
        served = [current]
        shown = current.known | current.copies.keys() if current.copies else current.known
        dropped_for, dropped = self._dropped
        if not reuse or dropped_for != target:
            dropped = set()
            self._dropped = (target, dropped)
        names = (p.name for p in self._dir.iterdir() if VERSION_PATTERN.fullmatch(p.name) and p.name != target)
        for name in sorted(names, reverse=True):
            if len(served) == MAX_VERSIONS:
                break
            if name in dropped:
                continue
            version = self._load(name, reuse)
            if version is None:
                continue
            if _subset_of(version, shown):
                served.append(version)
            else:
                dropped.add(name)
                log.info("version %s is no longer served: current misses one or more of its photos", name)
        return tuple(served)

    def _load(self, name: str, reuse: bool) -> Version | None:
        folder = self._dir / name
        if not _readable(folder):
            return None
        if reuse and (loaded := self.get(name)):
            return loaded
        rejected = self._rejected.get(name)
        if rejected is not None and self._clock() - rejected < RETRY_REJECTED_S:
            return None
        try:
            manifest = check_snapshot(folder)
            files = manifest["files"]
            ids = bytes(read_sections(read_file(folder, manifest, "ids.bin"), files["ids.bin"])["ids"])
            points = read_sections(read_file(folder, manifest, "points.bin"), files["points.bin"])
            copies = read_sections(read_file(folder, manifest, "copies.bin"), files["copies.bin"])
        except SnapshotError as exc:
            self._rejected[name] = self._clock()
            log.warning("version %s is not served: %s", name, exc)  # names the rule, never a value from the data
            return None
        self._rejected.pop(name, None)
        known = frozenset(ids[i : i + 16] for i in range(0, len(ids), 16))
        folded = bytes(copies["folded"])
        # check_snapshot has made sure that every winner is a point index (rule 11).
        winners = {folded[16 * j : 16 * j + 16]: ids[16 * w : 16 * w + 16] for j, w in enumerate(copies["winner"])}
        log.info("loaded version %s: %d points", name, len(known))
        return Version(
            name,
            folder,
            len(known),
            ids,
            points["thumbVersion"],
            known,
            winners,
            manifest["builtAt"],
            manifest["counts"]["waiting"],
        )


def points_of_people(version: Version, keys: Collection[str]) -> list[int]:
    """The points of ``version`` with one of these people (snapshot.md §4.4, §6), for a rule on people while Immich's
    faces cannot be read."""
    manifest = load_manifest(version.folder)
    wanted = {i for i, person in enumerate(manifest["dictionaries"]["people"]) if person["key"] in keys}
    if not wanted:
        return []
    csr = read_sections(read_file(version.folder, manifest, "people.bin"), manifest["files"]["people.bin"])
    offsets, indices = csr["offsets"], csr["indices"]
    return [i for i in range(version.n) if not wanted.isdisjoint(indices[offsets[i] : offsets[i + 1]])]


def read_cell(path: Path) -> tuple[int, bytes]:
    """The status and bytes of one cell file (cell-cache.md §2)."""
    try:
        fd = os.open(path, _OPEN_FLAGS)
    except FileNotFoundError:
        return CELL_PENDING, b""
    except OSError:
        return CELL_ERROR, b""
    try:
        with os.fdopen(fd, "rb", buffering=0) as f:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= MAX_CELL_BYTES:
                return CELL_ERROR, b""
            data = f.read(MAX_CELL_BYTES + 1) or b""
    except OSError:
        return CELL_ERROR, b""
    return (CELL_OK, data) if 1 <= len(data) <= MAX_CELL_BYTES else (CELL_ERROR, b"")


def cells_body(version: Version, indices: Sequence[int], cells: Path, hidden: Collection[bytes] = ()) -> bytes:
    """The binary answer of ``POST /api/cells`` (api.md §8.2), one record per index, in request order."""
    out = [_CELLS_HEADER.pack(b"CELL", 1, len(indices))]
    for i in indices:
        thumb_version = version.thumb_versions[i]
        raw = version.ids[16 * i : 16 * i + 16]
        if thumb_version == 0 or raw in hidden:
            status, data = CELL_NONE, b""
        else:
            uuid = uuid_text(raw)
            status, data = read_cell(cells / f"{uuid}-{thumb_version:08x}.webp")
        out += (_CELL_RECORD.pack(i, status, len(data)), data)
    return b"".join(out)


# ---- The first build (api.md §16) ----

MAX_PROGRESS_BYTES = 16 * 1024
NO_PROGRESS: dict[str, Any] = {"stage": None, "photos": None, "waiting": None, "tables": []}
_STAGE = re.compile(r"[a-z_]{1,32}")
_TABLE = re.compile(r"[a-z_]{1,64}")


def read_progress(data: Path) -> dict[str, Any]:
    """The builder's note on how far it is, ``<data>/state/progress.json``, field by field: only a stage, two counts and
    names of tables can come out. Without a note that can be used the stage is None."""
    nothing = dict(NO_PROGRESS)
    try:
        fd = os.open(data / "state" / "progress.json", _OPEN_FLAGS)
        with os.fdopen(fd, "rb") as f:
            doc = json.loads(f.read(MAX_PROGRESS_BYTES))
    except (OSError, ValueError, RecursionError):
        return nothing
    if not isinstance(doc, dict) or doc.get("format") != 1:
        return nothing
    stage, tables = doc.get("stage"), doc.get("tables")
    if not isinstance(stage, str) or not _STAGE.fullmatch(stage):
        return nothing

    def count(name: str) -> int | None:
        value = doc.get(name)
        return value if type(value) is int and value >= 0 else None

    names = tables if isinstance(tables, list) else []
    return {
        "stage": stage,
        "photos": count("photos"),
        "waiting": count("waiting"),
        "tables": [t for t in names if isinstance(t, str) and _TABLE.fullmatch(t)],
    }


# ---- How the builds go (api.md §17) ----

#: So many builds in a row went wrong before the map says so: one can meet Immich in the middle of an update.
SEVERAL_FAILURES = 3
#: An open connection to the database looks this often whether a part of Immich is gone or back.
RECHECK_S = 300.0
VERSION_S = 600.0
VERSION_RETRY_S = 60.0
#: For the whole question: a page waits for it.
VERSION_TIMEOUT_S = 2.0
VERSION_BYTES = 4096
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", re.ASCII)
_RESULTS = frozenset(("built", "unchanged", "failed", "stopped", "paused", "low_memory"))
_WHYS = frozenset((immich.NO_RIGHT, immich.MISSING))


class Rechecks:
    """Runs the schema check again on a connection that stays open: an Immich update can take a part away, and setup-db
    can bring it back, while this process runs."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._at: WeakKeyDictionary[Any, float] = WeakKeyDictionary()
        #: At the last query the stacks could not be read, so it may have found photos that a stack hides.
        self.stacks_off = False

    def look(self, cursor: Any) -> None:
        """Before every query. Raises :class:`constellation_core.immich.SchemaError`."""
        conn, now = getattr(cursor, "connection", None) or cursor, self._clock()
        if now - self._at.setdefault(conn, now) >= RECHECK_S:  # a new connection has just been checked
            try:
                immich.check_schema(cursor)
            except immich.SchemaError:
                conn.close()
                raise
            self._at[conn] = now
        self.stacks_off = "stacks" in immich.parts_off(cursor)


class ServerVersion:
    """Immich's version, asked without a key when somebody wants to know, at most every 10 minutes."""

    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None, clock: Callable[[], float]) -> None:
        self._url = url
        self._transport = transport
        self._clock = clock
        self._version: immich.Version | None = None
        self._again = float("-inf")

    async def get(self) -> immich.Version | None:
        """The last one Immich gave; None while it never answered."""
        if self._clock() < self._again:
            return self._version
        self._again = self._clock() + VERSION_RETRY_S
        body = bytearray()
        try:
            # httpx's timeout is per read; this one is for the whole answer.
            async with (
                asyncio.timeout(VERSION_TIMEOUT_S),
                httpx.AsyncClient(
                    timeout=VERSION_TIMEOUT_S, follow_redirects=False, trust_env=False, transport=self._transport
                ) as client,
                client.stream("GET", f"{self._url}{immich.VERSION_PATH}") as answer,
            ):
                async for chunk in answer.aiter_bytes():
                    body += chunk
                    if len(body) > VERSION_BYTES:
                        break
        except (httpx.HTTPError, TimeoutError) as exc:
            log.info("immich did not say its version (%s)", type(exc).__name__)
            return self._version
        if answer.status_code == 200 and (version := immich.version_in_answer(bytes(body[: VERSION_BYTES + 1]))):
            self._version = version
            self._again = self._clock() + VERSION_S
        return self._version


def _read_status(snapshots: Path) -> dict[str, Any]:
    """The builder's ``status.json``, or nothing. :func:`status_body` takes what it knows from it, field by field."""
    try:
        fd = os.open(snapshots / immich.STATUS_FILE, _OPEN_FLAGS)
        with os.fdopen(fd, "rb") as f:
            doc = json.loads(f.read(MAX_PROGRESS_BYTES))
    except (OSError, ValueError, RecursionError):
        return {}
    return doc if isinstance(doc, dict) and doc.get("format") == immich.STATUS_FORMAT else {}


def _one_of(value: Any, known: Collection[str]) -> str | None:
    return value if isinstance(value, str) and value in known else None


def _moment(value: Any) -> str | None:
    return value if isinstance(value, str) and _TIME.fullmatch(value) else None


def status_body(
    snapshots: Path,
    served: Version | None,
    server: immich.Version | None,
    setup_command: bool = False,
    schema_lost: Mapping[str, str] | None = None,
    rules_damaged: bool = False,
) -> dict[str, Any]:
    """The answer of ``GET /api/status``. Only codes this function knows, times and counts can come out."""
    doc = _read_status(snapshots)
    lost, off = doc.get("lost"), doc.get("off")
    lost = lost if isinstance(lost, dict) else {}
    parts = []
    for part in immich.OPTIONAL_PARTS:
        gone = off.get(part) if isinstance(off, dict) else None
        if isinstance(gone, dict) and (why := _one_of(gone.get("why"), _WHYS)):
            holds = gone.get("holds") is True
            if part == "albums" and not holds and gone.get("since") is None:
                continue  # nobody ever gave the right to read them, so nothing is lost
            parts.append({"part": part, "why": why, "holds": holds})
    result, why = _one_of(doc.get("result"), _RESULTS), doc.get("why")
    failures = doc.get("failures")
    failures = failures if type(failures) is int and failures >= 0 else 0
    # A run that could not start changes nothing about what was wrong at the last one that did.
    wrong = result in ("failed", "stopped", "paused", "low_memory")
    if not wrong or not isinstance(why, str) or not _STAGE.fullmatch(why):
        why = None
    if rules_damaged and wrong and why in (None, "failed"):  # the builder's log says it, and its note does not
        why = "sources"
    version = server or immich.version_of(doc.get("immich"))

    notice = None
    if (
        why == "setup"
        or any(p["holds"] and p["why"] == immich.NO_RIGHT for p in parts)
        or (schema_lost and immich.NO_RIGHT in schema_lost.values())
    ):
        notice = "setup"
    elif rules_damaged:
        notice = "sources"
    elif wrong and why != "embeddings" and failures >= SEVERAL_FAILURES:
        notice = "failing"
    elif any(p["holds"] for p in parts):
        notice = "held"
    return {
        "immich": None
        if version is None
        else {"version": immich.version_text(version), "tested": immich.version_tested(version)},
        "map": None if served is None else {"builtAt": served.built_at, "waiting": served.waiting},
        "build": {
            "running": _moment(doc.get("running")),
            "ended": _moment(doc.get("ended")),
            "result": result,
            "why": why,
            "lost": [p for p in immich.REQUIRED_PARTS if _one_of(lost.get(p), _WHYS)] if why else [],
            "failures": failures,
        },
        "off": parts,
        "notice": notice,
        "setupCommand": setup_command,
    }

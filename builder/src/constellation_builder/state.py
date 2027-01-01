"""The build state: what the last successful build saw, in ``<data>/state/build.json``, and why no build
can start now, in ``<data>/state/blocked.json`` (at the end of this module).

The builder command saves it only after the snapshot swap and after :func:`~constellation_builder.incremental.commit`,
so a state file always describes a published snapshot whose fit and assignment are saved too. ``--if-changed`` compares
the change signature with the one stored here: equal, and ``current`` still points at the stored snapshot, means no
build.

``cells_pending`` is true from the swap until a cell fill for that snapshot finished without being stopped. A run that
finds no change but pending cells fills them instead of exiting, so a fill that a pause interrupted goes on at the
next timer run even when Immich did not change.

The signature is opaque (counts and ``max("updateId")``). It stays in this file on the data volume
and never goes to a log. Written through a ``.tmp`` file, ``fsync`` and a rename, so a reader sees the old or the new
state. A missing, unreadable or malformed file reads as ``None``: the next build then runs, which is always safe.

Whose photos the data folder shows is in ``<data>/snapshots/owner.json`` (snapshot.md §2.5). :func:`settle_owner`
keeps that file and the data in step: it is the only place that decides that a map is of another account.

``blocked.json`` is the contract of docs/specs/lock-helper.md §8. It is written once, when the reason begins, and not
again at every skipped run; it goes away when a build starts.

``<data>/snapshots/status.json`` says how the builds go, for the status in the settings and the notice on the map
(docs/specs/api.md §17). It holds codes, counts and times only.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

from constellation_core import immich
from constellation_core.snapshot import VERSION_PATTERN

log = logging.getLogger(__name__)

FORMAT = 1
STATE_DIR = "state"
STATE_FILE = "build.json"
BLOCKED_FILE = "blocked.json"
BLOCKED_FORMAT = 1
#: Why no build can start. A build that waits for another one is not blocked.
Reason = Literal["paused", "low_memory"]
#: A state file is a few hundred bytes; anything this big is not one.
_MAX_BYTES = 64 * 1024


@dataclass(frozen=True)
class BuildState:
    """The last successful build."""

    signature: str  #: the change signature its extract was read with
    snapshot: str  #: the snapshot version it published
    fit: str  #: the fit version that snapshot was laid out with (``models/<fit>/``)
    built_at: str  #: ``YYYY-MM-DDTHH:MM:SSZ``, the build's start time
    cells_pending: bool  #: the cell fill for ``snapshot`` has not finished yet


@dataclass(frozen=True)
class Blocked:
    """Why no build can start, and since when."""

    reason: Reason
    since: str  #: ``YYYY-MM-DDTHH:MM:SSZ``, the first skipped run with this reason


def state_path(data: Path) -> Path:
    return Path(data) / STATE_DIR / STATE_FILE


def load_state(data: Path) -> BuildState | None:
    """The saved state, or ``None`` when there is none or it cannot be trusted."""
    doc = _read(state_path(data))
    if doc is None or doc.get("format") != FORMAT:
        return None
    try:
        out = BuildState(
            signature=doc["signature"],
            snapshot=doc["snapshot"],
            fit=doc["fit"],
            built_at=doc["builtAt"],
            cells_pending=doc["cellsPending"],
        )
    except KeyError:
        return None
    strings = (out.signature, out.snapshot, out.fit, out.built_at)
    if not all(isinstance(s, str) for s in strings) or not isinstance(out.cells_pending, bool):
        return None
    if not (VERSION_PATTERN.fullmatch(out.snapshot) and VERSION_PATTERN.fullmatch(out.fit)):
        return None
    return out


def _read(path: Path) -> dict[str, Any] | None:
    """The JSON object in ``path``, or ``None``."""
    try:
        with path.open("rb") as f:
            raw = f.read(_MAX_BYTES + 1)
    except OSError:
        return None
    if len(raw) > _MAX_BYTES:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def save_state(data: Path, state: BuildState) -> None:
    """Replace the state file atomically."""
    fields = asdict(state)
    doc = {
        "format": FORMAT,
        "signature": fields["signature"],
        "snapshot": fields["snapshot"],
        "fit": fields["fit"],
        "builtAt": fields["built_at"],
        "cellsPending": fields["cells_pending"],
    }
    _write(state_path(data), doc)


def _write(path: Path, doc: dict[str, Any]) -> None:
    """Replace ``path`` atomically with ``doc``."""
    folder = path.parent
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    payload = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp = folder / f"{path.name}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o644)
    try:
        view = memoryview(payload)
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
    finally:
        os.close(fd)
    tmp.replace(path)
    dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


# ---------------------------------------------------------------------------------------------------------------------
# Whose photos these are (docs/specs/snapshot.md §2.5)
# ---------------------------------------------------------------------------------------------------------------------


class OwnerChanged(RuntimeError):
    """The data folder shows another account, and nobody chose this one. The message holds no id."""


def settle_owner(data: Path, owner: uuid.UUID, *, chosen: bool, alone: bool) -> bool:
    """Whether the map in ``data`` is of ``owner``. False: it shows other photos, and :func:`forget_photos` must run
    before anything of ``owner`` is written there.

    A data folder of an older version has no mark. When no other account has photos in the library, its map is of this
    account and gets the mark: nothing else changes. Otherwise it may show the photos of several accounts, so it goes.

    Raises :class:`OwnerChanged` when the marked account is another one and ``owner`` was not chosen: it is then only
    the last account left in the library, and its photos must not appear by themselves on somebody else's map.
    """
    mark = immich.read_owner_mark(data / "snapshots")
    if mark == immich.owner_mark(owner):
        return True
    if mark is None and alone:
        mark_owner(data, owner)
        return True
    if mark is not None and not chosen:
        raise OwnerChanged(
            "the map here is of another Immich account than the only one that has photos now; "
            f"set {immich.OWNER_ENV} to the id of the account to show"
        )
    return False


def mark_owner(data: Path, owner: uuid.UUID) -> None:
    """Write down whose photos ``data`` shows."""
    doc = {"format": immich.OWNER_FORMAT, "owner": immich.owner_mark(owner)}
    _write(data / "snapshots" / immich.OWNER_FILE, doc)


def forget_photos(data: Path, owner: uuid.UUID, width: int) -> None:
    """Delete the snapshots, cells, fits and notes about names in ``data``, then mark it as ``owner``'s. ``width`` is
    the width of the embeddings of the build that follows.

    The mark is last, so after a crash the next run deletes the rest. Of the fits one number stays, the last
    constellation id: the override file names constellations by id, and a name somebody gave to one of the old map must
    not appear on the new one.
    """
    # Only here: these bring numpy and the libraries of the fit, and the rest of this module needs none of them.
    from constellation_builder import words, writer
    from constellation_builder.cells import CELL_NAME, TMP_NAME

    snapshots, cells = data / "snapshots", data / "cells"
    versions = removed = 0
    if snapshots.is_dir():
        (snapshots / writer.CURRENT).unlink(missing_ok=True)
        writer.remove_leftovers(snapshots)
        versions = len(writer.cleanup(snapshots, keep=0))
    if cells.is_dir():
        for path in cells.iterdir():
            if CELL_NAME.fullmatch(path.name) or TMP_NAME.fullmatch(path.name):
                path.unlink()
                removed += 1
    fits = _forget_fits(data, width)
    for name in (words.FILE, words.METHODS_FILE):  # which words fit the old photos, and how each name was found
        (data / STATE_DIR / name).unlink(missing_ok=True)
    mark_owner(data, owner)
    if versions or removed or fits:  # nothing on a first build
        log.info("account: another one from now on; deleted %d snapshots, %d cells, %d fits", versions, removed, fits)


#: The name of the fit that holds an id counter and no star: older than any real one.
_EMPTY_FIT = "00000000T000000Z-000000"


def _forget_fits(data: Path, width: int) -> int:
    """Replace every saved fit by an empty one that holds the id counter only; return how many went."""
    import numpy as np

    from constellation_builder import modelstore
    from constellation_builder.fit import SPACES, Fit
    from constellation_builder.incremental import read_store

    found = modelstore.versions(data)
    if not found:
        return 0
    counter = read_store(data).counter_floor
    dims = {"2d": 2, "3d": 3, "10d": 10}
    nothing = {space: np.empty((0, dims[space]), np.float32) for space in SPACES}
    if _EMPTY_FIT not in found:  # it is there already after a crash
        fit = Fit(
            version=_EMPTY_FIT,
            started_at=f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}",
            pca=None,
            umaps=dict.fromkeys(SPACES),
            clusterer=None,
            coords=nothing,
            labels=np.empty(0, np.int32),
            strength=np.empty(0, np.uint8),
            strength_source="probabilities",
            strength_seconds=0.0,
            strength_note="no stars",
            params={"flat": True, "width": width},
        )
        assignment = modelstore.SavedAssignment(
            constellation=np.empty(0, np.int64),
            placed_ids=np.empty((0, 16), np.uint8),
            placed_coords=nothing,
            placed_constellation=np.empty(0, np.int64),
            placed_strength=np.empty(0, np.uint8),
            counter=counter,
            names={},
        )
        modelstore.save(data, fit, np.empty((0, 16), np.uint8), in_use=_EMPTY_FIT, assignment=assignment)
    modelstore.cleanup(data, in_use=_EMPTY_FIT, keep=0)
    return len([v for v in found if v != _EMPTY_FIT])


# ---------------------------------------------------------------------------------------------------------------------
# How the builds go (docs/specs/api.md §17)
# ---------------------------------------------------------------------------------------------------------------------

#: How a run ended. ``stopped``: it said nothing any more, so something ended it from outside.
Result = Literal["built", "unchanged", "failed", "stopped", "paused", "low_memory"]


@dataclass(frozen=True)
class Off:
    """An optional part that could not be read at the last look."""

    why: str  #: ``immich.NO_RIGHT`` or ``immich.MISSING``
    since: str | None = None  #: when the last map with it was made; None when there never was one
    holds: bool = False  #: a source rule needs it, so new photos stay away


@dataclass(frozen=True)
class Status:
    running: str | None = None  #: the start of the run that is going on
    ended: str | None = None  #: when the last run ended; for ``paused`` and ``low_memory``, when that began
    result: Result | None = None
    #: Why the last run that started failed: a stage of :mod:`constellation_builder.progress`. It stays while runs skip.
    why: str | None = None
    lost: Mapping[str, str] = field(default_factory=dict)  #: with it: the required parts that are gone, and why
    failures: int = 0  #: how many runs in a row failed or were stopped
    immich: str | None = None  #: Immich's version at the last build that could ask
    off: Mapping[str, Off] = field(default_factory=dict)


def status_path(data: Path) -> Path:
    return Path(data) / "snapshots" / immich.STATUS_FILE


def load_status(data: Path) -> Status:
    """The saved status, or an empty one when there is none or it cannot be trusted."""
    doc = _read(status_path(data))
    if doc is None or doc.get("format") != immich.STATUS_FORMAT:
        return Status()
    try:
        out = Status(
            running=doc["running"],
            ended=doc["ended"],
            result=doc["result"],
            why=doc["why"],
            lost=dict(doc["lost"]),
            failures=int(doc["failures"]),
            immich=doc["immich"],
            off={part: Off(o["why"], o["since"], bool(o["holds"])) for part, o in doc["off"].items()},
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return Status()
    texts = (out.running, out.ended, out.why, out.immich, *(o.since for o in out.off.values()))
    good = all(t is None or isinstance(t, str) for t in texts) and out.result in (None, *get_args(Result))
    return out if good else Status()


def save_status(data: Path, status: Status) -> None:
    _write(status_path(data), {"format": immich.STATUS_FORMAT, **asdict(status)})


# ---------------------------------------------------------------------------------------------------------------------
# Why no build can start (docs/specs/lock-helper.md §8)
# ---------------------------------------------------------------------------------------------------------------------


def blocked_path(data: Path) -> Path:
    return Path(data) / STATE_DIR / BLOCKED_FILE


def load_blocked(data: Path) -> Blocked | None:
    """The saved reason, or ``None`` when there is none or it cannot be trusted."""
    doc = _read(blocked_path(data))
    if doc is None or doc.get("format") != BLOCKED_FORMAT:
        return None
    reason, since = doc.get("reason"), doc.get("since")
    if reason not in get_args(Reason) or not isinstance(since, str):
        return None
    return Blocked(reason, since)


def note_blocked(data: Path, reason: Reason, now: datetime, earlier: Blocked | None = None) -> None:
    """Save that no build can start, unless the file says so already for the same reason: ``since`` stays the first
    time. ``earlier`` is the note that this run removed when it started, before it found the same reason again."""
    saved = load_blocked(data)
    if saved is not None and saved.reason == reason:
        return
    if earlier is not None and earlier.reason == reason:
        since = earlier.since
    else:
        since = f"{now.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"
    _write(blocked_path(data), {"format": BLOCKED_FORMAT, "reason": reason, "since": since})


def clear_blocked(data: Path) -> None:
    """A build starts: nothing is in its way any more."""
    blocked_path(data).unlink(missing_ok=True)

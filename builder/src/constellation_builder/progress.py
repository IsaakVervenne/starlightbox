"""What the first build is doing, for the page that waits for it: ``<data>/state/progress.json``. And how every
build ends, for the status of an existing map: :class:`Runs`, at the end.

docs/specs/api.md §16 is the contract; the API reads the file and passes it on behind the login. It holds a stage, two
counts and names of Immich's tables: never an id, a name, a path or a setting.

:class:`Watched` stands between the pipeline and its source, because the source is where the first minutes go wrong: the
database is not there yet, setup-db did not run, Immich has not looked at the photos yet. The pipeline knows nothing of
this file.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import socket
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from constellation_core import immich

from constellation_builder import state
from constellation_builder.state import STATE_DIR

log = logging.getLogger(__name__)

FORMAT = 1
FILE = "progress.json"

#: Every stage. The web app has a text for each (web/src/lib/i18n, a test keeps them equal).
STAGES = (
    "starting",  # no build has said anything yet
    "database",  # the database does not answer: Immich is starting, or not there
    "setup",  # it answers and does not let us in, or not at every table: run setup-db
    "immich",  # Immich is still starting: no tables yet, or its server does not answer
    "version",  # a table or column is not what we know
    "key",  # Immich does not know the API key
    "account",  # it is not clear whose photos to show
    "empty",  # there is no photo
    "embeddings",  # there are photos, and Immich's smart search has not read one yet
    "reading",
    "mapping",
    "paused",
    "low_memory",
    "killed",  # by the kernel, nearly always for memory
    "failed",
    "done",
)
#: Something outside this app can end these at any moment, so the next look is soon.
WAITING = frozenset(
    ("starting", "database", "setup", "immich", "account", "empty", "embeddings", "paused", "low_memory")
)

Note = Callable[..., None]


def path_of(data: Path) -> Path:
    return Path(data) / STATE_DIR / FILE


def write(
    data: Path, stage: str, *, photos: int | None = None, waiting: int | None = None, tables: tuple[str, ...] = ()
) -> None:
    """Replace the note. Never raises: a build does not fail over it."""
    doc = {
        "format": FORMAT,
        "stage": stage,
        "photos": photos,
        "waiting": waiting,
        "tables": list(tables),
        "at": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}",
    }
    path = path_of(data)
    with contextlib.suppress(OSError, ValueError):
        path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.tmp")
        tmp.write_text(json.dumps(doc) + "\n", encoding="utf-8")
        tmp.replace(path)


def _read(data: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path_of(data).read_bytes())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def stage_of(data: Path) -> str | None:
    """The stage in the note, or ``None`` when there is none."""
    stage = _read(data).get("stage")
    return stage if stage in STAGES else None


def many_waiting(data: Path) -> bool:
    """Whether more than 1 in 20 photos was not on the last map because Immich had not looked at it yet."""
    photos, waiting = (_read(data).get(name) or 0 for name in ("photos", "waiting"))
    return waiting * 20 > photos + waiting


# ---------------------------------------------------------------------------------------------------------------------
# From what went wrong to a stage
# ---------------------------------------------------------------------------------------------------------------------

# core/immich.py and source.py say these; tests hold the two sides together.
_NO_SELECT = re.compile(r"(\w+): SELECT grant missing")
_NO_TABLE = re.compile(r"(\w+): table missing")
_NOT_COMPUTED = re.compile(r"no photo has an embedding yet and (\d+) are waiting")
_NO_SERVER = re.compile(r"did not say whose API key|gave no answer")
_NO_PHOTO = re.compile(r"no photo in this library|no photo to make a map of")
_BAD_KEY = re.compile(r"refuses the API key")
_ACCOUNT = re.compile(r"\baccounts?\b|API key")
#: Another model was chosen in Immich, and the new embeddings are not there yet: the old map stays (incremental.py).
_RECOMPUTING = re.compile(r"without an embedding: let Immich's Smart Search job finish")
_RULE_NO_RIGHT = re.compile(r"a rule in Sources needs .* which the app may not read")
_RULE_MISSING = re.compile(r"a rule in Sources needs .* which this version of Immich has elsewhere")
_COMING_UP = re.compile(r"starting up|shutting down|not yet accepting|recovery mode")


#: The tables no build can do without; none of them there means that Immich has not made its tables yet.
_NEEDED_TABLES = {"asset", "asset_file", "smart_search"}


def of_schema(exc: immich.SchemaError) -> dict[str, Any]:
    refused = tuple(m[1] for f in exc.failures if (m := _NO_SELECT.match(f)))
    missing = {m[1] for f in exc.failures if (m := _NO_TABLE.match(f))}
    if missing >= _NEEDED_TABLES:
        return {"stage": "immich"}
    if refused:
        return {"stage": "setup", "tables": refused}
    if any("read-only" in f or "read_only" in f or "write grant" in f for f in exc.failures):
        return {"stage": "setup"}
    return {"stage": "version"}


def of_source(exc: Exception, environ: Mapping[str, str]) -> dict[str, Any] | None:
    """The stage of a source that gave nothing, or ``None`` when only the log can tell."""
    text = str(exc)
    if text.startswith("connecting to Immich's Postgres failed"):
        # source.py leaves out libpq's words, which name the host. They are still on the exception.
        coming_up = _COMING_UP.search(str(exc.__context__ or ""))
        return {"stage": "database" if coming_up or not _answers(environ) else "setup"}
    if m := _NOT_COMPUTED.search(text):
        return {"stage": "embeddings", "waiting": int(m[1])}
    if _RECOMPUTING.search(text):
        return {"stage": "embeddings"}
    if _RULE_NO_RIGHT.search(text):
        return {"stage": "setup"}
    if _RULE_MISSING.search(text):
        return {"stage": "version"}
    if _NO_SERVER.search(text):
        return {"stage": "immich"}
    if _NO_PHOTO.search(text):
        return {"stage": "empty"}
    if _BAD_KEY.search(text):
        return {"stage": "key"}
    return {"stage": "account"} if _ACCOUNT.search(text) else None


def _answers(environ: Mapping[str, str]) -> bool:
    """Whether something listens at the database's address. When it does and we cannot sign in, setup-db is next."""
    host = environ.get("PGHOST", "")
    if host.startswith("/"):
        return True
    try:
        with socket.create_connection((host, int(environ.get("PGPORT") or 5432)), timeout=5):
            return True
    except (OSError, ValueError):
        return False


class Watched:
    """A pipeline source that notes how far it is. Everything it does not know goes to the source inside."""

    def __init__(self, inner: Any, note: Note) -> None:
        self._inner = inner
        self._note = note

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def signature(self) -> str:
        with self._noting():
            return self._inner.signature()

    def extract(self) -> Any:
        self._note("reading")
        with self._noting():
            extract = self._inner.extract()
        if extract.n:
            self._note("mapping", photos=extract.n, waiting=extract.waiting)
        else:
            self._note("empty")
        return extract

    @contextlib.contextmanager
    def _noting(self) -> Any:
        try:
            yield
        except immich.SchemaError as exc:
            self._note(**of_schema(exc))
            raise
        except Exception as exc:
            if found := of_source(exc, os.environ):
                self._note(**found)
            raise


# ---------------------------------------------------------------------------------------------------------------------
# How the builds go
# ---------------------------------------------------------------------------------------------------------------------


def _iso(t: datetime) -> str:
    return f"{t.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


class Runs:
    """Writes ``snapshots/status.json`` for one run that holds the build lock (:class:`constellation_builder.state.
    Status`). Never raises: a build does not fail over it."""

    def __init__(self, data: Path, now: Callable[[], datetime]) -> None:
        self._data = data
        self._now = now
        self.status = state.load_status(data)
        #: A run before this one saw what can be read, so a part that is off now and is not noted was there until now.
        self._looked = self.status.result in ("built", "unchanged") or bool(self.status.off)

    def _save(self, **changes: Any) -> None:
        self.status = replace(self.status, **changes)
        try:
            state.save_status(self._data, self.status)
        except OSError as exc:
            log.warning("the status could not be saved (%s)", type(exc).__name__)

    def begin(self, version: immich.Version | None) -> None:
        changes: dict[str, Any] = {"running": _iso(self._now())}
        if version is not None:
            changes["immich"] = immich.version_text(version)
        if self.status.running is not None:  # we hold the lock, so that one is not there any more
            changes |= {"result": "stopped", "ended": self.status.running, "why": None, "lost": {}}
            changes["failures"] = self.status.failures + 1
        self._save(**changes)

    def parts(self, off: Mapping[str, str], holds: Collection[str], made_at: str | None, same_map: bool) -> None:
        """The optional parts that are off now. ``made_at`` is the time of the last map, which still had a part that was
        there until now; ``same_map`` is false when that map goes, because it is of another account.

        The albums need a right of their own that many never gave. Off at the first look, they have no such time, and
        the API says nothing about them."""
        old = self.status.off if same_map else {}

        def since(part: str) -> str | None:
            if part in old:
                return old[part].since
            return made_at if same_map and (part != "albums" or self._looked) else None

        found = {part: state.Off(why, since(part), part in holds) for part, why in off.items()}
        self.status = replace(self.status, off=found)

    def since(self, part: str) -> datetime | None:
        """When the last map with this part was made."""
        off = self.status.off.get(part)
        try:
            return None if off is None or off.since is None else datetime.fromisoformat(off.since)
        except ValueError:
            return None

    def ended(self, result: state.Result) -> None:
        """The map is good: a new one, or nothing to change."""
        self._save(running=None, ended=_iso(self._now()), result=result, why=None, lost={}, failures=0)

    def failed(self, exc: Exception) -> None:
        if isinstance(exc, immich.SchemaError):
            why, lost = of_schema(exc)["stage"], exc.lost
        else:
            why, lost = (of_source(exc, os.environ) or {}).get("stage", "failed"), {}
        # Immich is still looking at the photos: that takes its time, and nothing is wrong.
        failures = self.status.failures + (why != "embeddings")
        self._save(running=None, ended=_iso(self._now()), result="failed", why=why, lost=lost, failures=failures)


def note_skip(data: Path, reason: state.Reason, now: datetime) -> None:
    """A run that could not start: ``ended`` stays the first time. What went wrong at the last run that did start is
    still wrong, so ``why`` and ``lost`` stay too. Never raises."""
    status = state.load_status(data)
    if status.result == reason and status.running is None:
        return
    ended = status.ended if status.result == reason else _iso(now)
    with contextlib.suppress(OSError):
        state.save_status(data, replace(status, running=None, ended=ended, result=reason))

"""The source rules (docs/specs/sources.md): which photos Starlightbox leaves out, by folder, album, person,
period or type. The user picks them in the web app under Sources; the API is the only writer of the file, the builder
reads it.

The file lives in Starlightbox's own data, never in Immich. It is JSON, format 1::

    {"format": 1, "revision": 3, "savedAt": "2026-12-20T10:00:00Z",
     "exclude": {"folders": ["/photos/old"], "albums": ["<uuid>"], "people": ["p:<uuid>:<uuid>"],
                 "periods": [{"from": "2010-01-01", "to": "2010-12-31"}], "types": ["screenshot", "video"]}}

**Missing means nothing is left out; damaged never does.** Reading never raises. Anything that breaks the format (not
JSON, an unknown format, one bad entry) is damage, and so is a missing file next to a history. The file is written by a
program, so one bad entry says the file is not what the API wrote; half of it is not applied. The newest good copy in
``history/`` then counts (``restored``). Without one the state is ``corrupt``: nobody knows what was left out, and the
builder publishes no new map (sources.md §2).

**Writing is atomic and keeps the last 5 versions** (:func:`write_rules`): a temporary file in the same folder,
``fsync``, ``rename`` over the old one, then a copy in ``history/`` named by its revision.

**The rules belong to one Immich account** (:func:`rules_owner`, sources.md §4). After a change of account the API puts
them away with :func:`set_aside`, and gets those of the new account back with :func:`bring_back` when it had any. Until
that is done they read as ``corrupt``: rules that are on their way are never "nothing is left out".

Nothing here logs or raises with a value from the file: a folder path, an album or person id is private data. Errors
name the field. Standard library only (``core`` has no dependencies).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from constellation_core.immich import OWNER_FORMAT, read_owner_mark

log = logging.getLogger(__name__)

FORMAT = 1
#: The file is small: a few hundred rules at most. Anything bigger is not ours.
MAX_BYTES = 1024 * 1024
#: Per kind; a period list is short by nature.
MAX_ENTRIES = 1000
MAX_PERIODS = 100
MAX_PATH = 4096
#: Saved versions kept in ``history/``, the current one included.
HISTORY = 5
HISTORY_DIR = "history"
#: Next to the rules file: the mark of the account that the file and its history are of (``immich.owner_mark``).
OWNER_FILE = "sources-owner.json"
#: Next to it too: the rules of accounts that were shown before, each in a folder named by the account's mark.
ASIDE_DIR = "other-accounts"
#: The API (uid 10001) writes, the builder reads as root without capabilities: root without ``CAP_DAC_OVERRIDE`` cannot
#: read another user's ``0600`` file, which is what ``mkstemp`` makes.
FILE_MODE = 0o644
#: For the same reader, and also whatever the umask.
FOLDER_MODE = 0o755

#: The types a rule can name. ``screenshot`` goes by the file name (immich.py ``SCREENSHOT_WORDS``).
TYPES = ("screenshot", "video")
KINDS = ("folders", "albums", "people", "periods", "types")

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
UUID_PATTERN = re.compile(_UUID)
#: snapshot.md §4.4's person key: ``p:<ownerId>:<personGroupId>``.
PERSON_PATTERN = re.compile(rf"p:{_UUID}:{_UUID}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

State = Literal["ok", "missing", "restored", "corrupt"]


class RulesError(ValueError):
    """Rules that break the format. The message names the field, never a value."""


@dataclass(frozen=True)
class Period:
    """A closed range of local dates (snapshot.md §5's date of a photo), ``start`` ≤ ``end``."""

    start: dt.date
    end: dt.date


@dataclass(frozen=True)
class Rules:
    """What is left out. Every list is sorted and without duplicates, so equal rules have equal text."""

    folders: tuple[str, ...] = ()
    albums: tuple[str, ...] = ()
    people: tuple[str, ...] = ()
    periods: tuple[Period, ...] = ()
    types: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.folders or self.albums or self.people or self.periods or self.types)

    def counts(self) -> dict[str, int]:
        """How many rules of each kind: the only thing about them a log line may say."""
        return {kind: len(getattr(self, kind)) for kind in KINDS}

    def to_json(self) -> dict[str, Any]:
        return {
            "folders": list(self.folders),
            "albums": list(self.albums),
            "people": list(self.people),
            "periods": [{"from": p.start.isoformat(), "to": p.end.isoformat()} for p in self.periods],
            "types": list(self.types),
        }

    def digest(self) -> str:
        """A short hash of the rules alone (not the revision): the builder adds it to its change signature, so a new
        set of rules makes ``--if-changed`` build again, and saving the same rules again does not."""
        text = json.dumps(self.to_json(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(text.encode()).hexdigest()[:16]


NO_RULES = Rules()


@dataclass(frozen=True)
class Loaded:
    """The rules file as read: its state, its rules and its revision. ``restored``: both are of the newest good copy in
    the history. ``missing`` and ``corrupt``: no rules, and revision 0."""

    state: State
    rules: Rules = NO_RULES
    revision: int = 0
    saved_at: str | None = None
    #: For a damaged file, the field that broke it (for the log), never a value.
    problem: str | None = None


# --------------------------------------------------------------------------------------------------------------------
# Checking
# --------------------------------------------------------------------------------------------------------------------


def _list(raw: Mapping[str, Any], kind: str, limit: int) -> list[Any]:
    value = raw.get(kind, [])
    if not isinstance(value, list):
        raise RulesError(f"{kind}: not a list")
    if len(value) > limit:
        raise RulesError(f"{kind}: more than {limit}")
    return value


def _folder(value: Any) -> str:
    if not isinstance(value, str):
        raise RulesError("folders: an entry is not text")
    # A folder is a prefix of Immich's originalPath: absolute, without a trailing slash (the SQL adds it, so
    # "/photos/old" never matches "/photos/older").
    path = value.rstrip("/")
    if not path.startswith("/") or len(path) > MAX_PATH:
        raise RulesError("folders: an entry is not an absolute folder path")
    if _CONTROL.search(path) or "//" in path:
        raise RulesError("folders: an entry is not a clean folder path")
    return path


def _date(value: Any, what: str) -> dt.date:
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise RulesError(f"periods: {what} is not a date (YYYY-MM-DD)")
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise RulesError(f"periods: {what} is not a date (YYYY-MM-DD)") from None


def _period(value: Any) -> Period:
    if not isinstance(value, dict) or set(value) != {"from", "to"}:
        raise RulesError("periods: an entry is not {from, to}")
    start, end = _date(value["from"], "from"), _date(value["to"], "to")
    if start > end:
        raise RulesError("periods: from is after to")
    return Period(start, end)


def check_rules(raw: Any) -> Rules:
    """The ``exclude`` object as :class:`Rules`. Raises :class:`RulesError` naming the field."""
    if not isinstance(raw, dict):
        raise RulesError("exclude: not an object")
    unknown = set(raw) - set(KINDS)
    if unknown:
        # A kind name is ours, never private data; anything else is only counted.
        raise RulesError(f"exclude: {len(unknown)} unknown field(s)")
    folders = {_folder(v) for v in _list(raw, "folders", MAX_ENTRIES)}
    albums = set()
    for v in _list(raw, "albums", MAX_ENTRIES):
        if not isinstance(v, str) or not UUID_PATTERN.fullmatch(v):
            raise RulesError("albums: an entry is not a lower-case UUID")
        albums.add(v)
    people = set()
    for v in _list(raw, "people", MAX_ENTRIES):
        if not isinstance(v, str) or not PERSON_PATTERN.fullmatch(v):
            raise RulesError("people: an entry is not p:<ownerId>:<personGroupId>")
        people.add(v)
    periods = {_period(v) for v in _list(raw, "periods", MAX_PERIODS)}
    types = set()
    for v in _list(raw, "types", len(TYPES)):
        if v not in TYPES:
            raise RulesError(f"types: an entry is not one of {', '.join(TYPES)}")
        types.add(v)
    return Rules(
        folders=tuple(sorted(folders)),
        albums=tuple(sorted(albums)),
        people=tuple(sorted(people)),
        periods=tuple(sorted(periods, key=lambda p: (p.start, p.end))),
        types=tuple(sorted(types)),
    )


def parse_file(data: bytes) -> Loaded:
    """The contents of a rules file. Never raises: a broken file is ``corrupt`` with empty rules."""

    def corrupt(problem: str) -> Loaded:
        return Loaded("corrupt", problem=problem)

    if len(data) > MAX_BYTES:
        return corrupt(f"the file is over {MAX_BYTES} bytes")
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return corrupt("the file is not UTF-8")
    except (ValueError, RecursionError):
        return corrupt("the file is not JSON")
    if not isinstance(doc, dict):
        return corrupt("the file is not a JSON object")
    if doc.get("format") != FORMAT:
        return corrupt(f"format is not {FORMAT}")
    revision = doc.get("revision")
    if type(revision) is not int or revision < 1:
        return corrupt("revision is not a whole number from 1")
    saved_at = doc.get("savedAt")
    if saved_at is not None and not isinstance(saved_at, str):
        return corrupt("savedAt is not text")
    try:
        rules = check_rules(doc.get("exclude"))
    except RulesError as exc:
        return corrupt(str(exc))
    return Loaded("ok", rules, revision, saved_at)


# --------------------------------------------------------------------------------------------------------------------
# The file
# --------------------------------------------------------------------------------------------------------------------


def _read_file(path: Path) -> Loaded:
    """One file, without its history."""
    try:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            return Loaded("corrupt", problem="the path is not a plain file")
        with path.open("rb") as f:
            return parse_file(f.read(MAX_BYTES + 1))
    except FileNotFoundError:
        return Loaded("missing")
    except OSError as exc:
        return Loaded("corrupt", problem=f"the file cannot be read ({type(exc).__name__})")


def _read(path: Path) -> Loaded:
    whose = rules_owner(path)
    on_their_way = Loaded("corrupt", problem=f"some of it is still in {ASIDE_DIR}/")
    if whose is not None and waiting(path, whose):
        return on_their_way
    loaded = _read_file(path)
    if loaded.state == "ok":
        return loaded
    # Again: the builder reads without a lock, and the API can have put them away since the first look.
    if whose is not None and waiting(path, whose):
        return on_their_way
    try:
        revisions = _listed(path)
    except OSError as exc:
        # There is a history, so there were rules.
        return Loaded("corrupt", problem=f"history/ cannot be read ({type(exc).__name__})")
    if loaded.state == "missing":
        if not revisions:
            return loaded
        loaded = Loaded("corrupt", problem="the file is gone and its history is not")
    for revision in reversed(revisions):
        copy = _read_file(_history(path) / f"sources-{revision}.json")
        if copy.state == "ok":
            return Loaded("restored", copy.rules, copy.revision, copy.saved_at, loaded.problem)
    return loaded


def _say(loaded: Loaded) -> None:
    if loaded.state == "restored":
        log.warning(
            "sources: the rules file is unusable (%s); the copy of revision %d counts until somebody saves in Sources",
            loaded.problem,
            loaded.revision,
        )
    elif loaded.state == "corrupt":
        log.error(
            "sources: the rules file is unusable (%s) and history/ holds no good copy; no new map is published until "
            "somebody saves in Sources",
            loaded.problem,
        )


def read_rules(path: Path) -> Loaded:
    """The rules file at ``path``. Never raises; logs one line (no value) when it is damaged or unreadable."""
    loaded = _read(path)
    _say(loaded)
    return loaded


def _history(path: Path) -> Path:
    return path.parent / HISTORY_DIR


def _listed(path: Path) -> list[int]:
    """The revisions in ``history/``, oldest first. Raises :class:`OSError` when it is there and cannot be read."""
    try:
        names = [entry.name for entry in _history(path).iterdir()]
    except FileNotFoundError:
        return []
    return sorted(int(m[1]) for name in names if (m := re.fullmatch(r"sources-([1-9]\d{0,8})\.json", name, re.ASCII)))


def _history_revisions(path: Path) -> list[int]:
    try:
        return _listed(path)
    except OSError:
        return []


def next_revision(path: Path, current: Loaded) -> int:
    """One past the highest revision known, in the file or in the history: a corrupt file does not reuse a number."""
    return max([current.revision, *_history_revisions(path)]) + 1


def _sync(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_atomic(target: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), FILE_MODE)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        Path(tmp).replace(target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    _sync(target.parent)


def write_rules(path: Path, rules: Rules, revision: int, now: dt.datetime | None = None) -> Loaded:
    """Write ``rules`` as ``revision``: atomically to ``path``, then a copy to ``history/``, of which the newest
    :data:`HISTORY` stay. Raises :class:`OSError` when the folder cannot be written; the old file then stays."""
    at = (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc = {"format": FORMAT, "revision": revision, "savedAt": at, "exclude": rules.to_json()}
    data = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode()
    _write_atomic(path, data)
    # The history is a convenience for going back by hand (sources.md §4): a failure there does not undo the save.
    try:
        history = _history(path)
        history.mkdir(exist_ok=True)
        _write_atomic(history / f"sources-{revision}.json", data)
        for old in _history_revisions(path)[:-HISTORY]:
            (history / f"sources-{old}.json").unlink(missing_ok=True)
    except OSError as exc:
        log.warning("sources: saved, but the history copy failed (%s)", type(exc).__name__)
    return Loaded("ok", rules, revision, at)


# --------------------------------------------------------------------------------------------------------------------
# Whose rules
# --------------------------------------------------------------------------------------------------------------------


def rules_owner(path: Path) -> str | None:
    """The mark of the account the rules at ``path`` are of; None when nothing usable says so, as in every installation
    from before the mark. They are then of the account whose map is shown."""
    return read_owner_mark(path.parent, OWNER_FILE) or None


def write_owner(path: Path, mark: str) -> None:
    """Write down whose rules there are at ``path``. Raises :class:`OSError`."""
    _write_atomic(path.parent / OWNER_FILE, (json.dumps({"format": OWNER_FORMAT, "owner": mark}) + "\n").encode())


def any_rules(path: Path) -> bool:
    """Whether there is a rules file or a history, in any state."""
    try:
        return os.path.lexists(path) or bool(_listed(path))
    except OSError:
        return True


def _aside(path: Path, mark: str) -> Path:
    """Where the rules file of the account ``mark`` goes while another account is shown."""
    return path.parent / ASIDE_DIR / mark / path.name


def waiting(path: Path, mark: str) -> bool:
    """Whether rules of the account ``mark`` wait in ``other-accounts/``."""
    return any_rules(_aside(path, mark))


def any_aside(path: Path) -> bool:
    """Whether rules were ever put away here. There was an owner file then."""
    return os.path.lexists(path.parent / ASIDE_DIR)


def _make_folder(folder: Path) -> None:
    folder.mkdir(exist_ok=True)
    mode = folder.stat().st_mode & 0o7777
    if mode | FOLDER_MODE != mode:
        folder.chmod(mode | FOLDER_MODE)


def _move(source: Path, target: Path) -> None:
    """Move a rules file and its history, one ``rename`` at a time; a move that was interrupted goes on at the next
    call. Raises :class:`OSError`."""
    if os.path.lexists(source):
        source.replace(target)
    if revisions := _listed(source):
        _make_folder(_history(target))
        for revision in revisions:
            name = f"sources-{revision}.json"
            (_history(source) / name).replace(_history(target) / name)
    # On disk before the caller writes the next owner: after a power cut the history must not be here under that one.
    for folder in (_history(target), target.parent, _history(source), source.parent):
        if folder.is_dir():
            _sync(folder)


def read_aside(path: Path, mark: str) -> Loaded:
    """The rules that wait for the account ``mark``, as :func:`read_rules` gives them. For the builder, which can be
    the first to see that the account is back."""
    return read_rules(_aside(path, mark))


def set_aside(path: Path, mark: str) -> None:
    """Put the rules file and its history away as those of the account ``mark``. Raises :class:`OSError`; the caller
    writes the new owner only after this, so what was not moved yet goes at the next call."""
    aside = _aside(path, mark)
    _make_folder(aside.parent.parent)
    _make_folder(aside.parent)
    _sync(aside.parent.parent)
    _move(path, aside)


def bring_back(path: Path, mark: str) -> bool:
    """The opposite, for an account that is shown again; whether it had any rules. Raises :class:`OSError`. The caller
    writes the owner before this: from then on :func:`read_rules` says ``corrupt`` until everything is back."""
    if not waiting(path, mark):
        return False
    _move(_aside(path, mark), path)
    return True


@dataclass
class RulesFile:
    """The rules file with its last reading, read again when its modification time or size changes (the builder reads
    it once per build; the API on each request that needs it). A file that is not good is read every time, because its
    history counts too, and logged once."""

    path: Path
    _stamp: tuple[int, int] | None = field(default=None, init=False)
    _loaded: Loaded | None = field(default=None, init=False)

    def read(self) -> Loaded:
        try:
            st = self.path.stat()
            stamp: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        last = self._loaded
        if last is None or last.state != "ok" or stamp is None or stamp != self._stamp:
            loaded = _read(self.path)
            if loaded != last:
                _say(loaded)
            self._loaded, self._stamp = loaded, stamp
            return loaded
        return last

    def write(self, rules: Rules) -> Loaded:
        """Save ``rules`` as the next revision. Raises :class:`OSError`."""
        saved = write_rules(self.path, rules, next_revision(self.path, _read(self.path)))
        self._loaded, self._stamp = None, None
        return saved

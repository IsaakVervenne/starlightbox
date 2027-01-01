"""The source manager's routes (docs/specs/api.md §13, docs/specs/sources.md): what can be left out, the rules,
and which stars of a snapshot the rules hide now.

- ``GET /api/sources``: the rules file and every choice with its count of stars (a folder tree, albums, named people,
  types, the library's first and last day);
- ``PUT /api/sources``: save new rules. The API is the only writer of the file; it writes atomically and keeps the last
  5 versions (``constellation_core.sources``);
- ``GET /api/hidden?version=<v>``: the point indices of that snapshot the current rules leave out, as a bitset, so the
  web app hides them at once; the next build leaves them out of the snapshot.

The rules belong to the account that is shown (docs/specs/sources.md §4). While nobody can tell which one that is, all
three answer ``account_unknown``; after a change of account :meth:`SourcesApi.settle` first puts the old rules away and
gets back those that the new account had here before.

Folder paths, album and person names go into these answers only, to the logged-in browser. A log line carries counts,
a revision or an error's type, never a rule or a name (AGENTS.md, Limits). All three answer ``no-store``.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from constellation_core import immich, sources
from constellation_core.sources import Loaded, Rules, RulesError, RulesFile, check_rules
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from constellation_api.errors import ApiError
from constellation_api.search import Database
from constellation_api.store import SnapshotStore, Version, points_of_people

log = logging.getLogger(__name__)

NO_STORE = {"Cache-Control": "no-store"}
#: A few hundred rules are a few kB; the file itself may not grow past 1 MiB.
PUT_BODY = 256 * 1024
#: Nodes of the folder tree sent at most; deeper levels are cut off whole (``foldersTruncated``).
MAX_FOLDERS = 5000
#: How long a computed hidden set is reused: new photos in an excluded folder show until then, or the next build.
HIDDEN_TTL_S = 300.0
HIDDEN_CACHE = 4


# --------------------------------------------------------------------------------------------------------------------
# The answers
# --------------------------------------------------------------------------------------------------------------------


def rules_body(loaded: Loaded) -> dict[str, Any]:
    return {
        "state": loaded.state,
        "revision": loaded.revision,
        "savedAt": loaded.saved_at,
        "exclude": loaded.rules.to_json(),
    }


def folder_tree(rows: list[tuple[Any, Any]], limit: int = MAX_FOLDERS) -> tuple[list[dict[str, Any]], bool]:
    """Every folder with the number of stars below it (its own and its subfolders'), parents before children. Over
    ``limit`` nodes, the deepest levels go until it fits (``True``)."""
    counts: dict[str, int] = {}
    for folder, count in rows:
        if not isinstance(folder, str) or not folder.startswith("/") or folder == "/":
            continue  # a path without a folder: nothing to choose
        parts = folder.rstrip("/").split("/")[1:]
        for depth in range(1, len(parts) + 1):
            node = "/" + "/".join(parts[:depth])
            counts[node] = counts.get(node, 0) + int(count)
    depth_of = {node: node.count("/") for node in counts}
    cut = False
    keep = max(depth_of.values(), default=0)
    while keep > 1 and sum(1 for d in depth_of.values() if d <= keep) > limit:
        keep -= 1
        cut = True
    nodes = [{"path": p, "count": c} for p, c in counts.items() if depth_of[p] <= keep]
    nodes.sort(key=lambda n: n["path"].split("/"))
    return nodes[:limit], cut or len(nodes) > limit


def _text(value: Any) -> str:
    return value if isinstance(value, str) else str(value)


def _day(value: Any) -> str | None:
    return None if value is None else value.isoformat()[:10]


def choices_of(cursor: Any, owner: uuid.UUID) -> dict[str, Any]:
    """The choices of ``GET /api/sources`` among ``owner``'s photos, from one database cursor (in a thread)."""
    videos, screenshots, first, last = immich.source_summary(cursor, owner)
    folders, cut = folder_tree(immich.folder_counts(cursor, owner))
    people = [
        {"key": f"p:{_text(account)}:{_text(group)}", "name": name.strip(), "count": int(count)}
        for account, group, name, count in immich.people_counts(cursor, owner)
    ]
    people.sort(key=lambda p: (-p["count"], p["name"].casefold(), p["key"]))
    access = immich.album_access(cursor)
    counted = None if access is None else immich.album_counts(cursor, owner, access)
    albums = None
    if counted is not None:
        albums = [
            {"id": _text(album_id), "name": (name or "").strip(), "count": int(count)}
            for album_id, name, count in counted
        ]
        albums.sort(key=lambda a: (a["name"].casefold(), a["id"]))
    return {
        "folders": folders,
        "foldersTruncated": cut,
        "albums": albums,
        "people": people,
        "types": {"video": int(videos or 0), "screenshot": int(screenshots or 0)},
        "dates": {"first": _day(first), "last": _day(last)},
    }


def hidden_bits(version: Version, excluded: list[Any], index_of: dict[bytes, int]) -> tuple[bytes, int]:
    """The bitset of the points of ``version`` among ``excluded`` (bit ``i`` is ``byte[i >> 3] >> (i & 7) & 1``) and
    how many there are. A folded exact copy is not a point: its winner stays unless the rules take the winner too."""
    bits = bytearray((version.n + 7) // 8)
    count = 0
    for asset in excluded:
        raw = asset.bytes if isinstance(asset, uuid.UUID) else uuid.UUID(str(asset)).bytes
        i = index_of.get(raw)
        if i is not None and not bits[i >> 3] & (1 << (i & 7)):
            bits[i >> 3] |= 1 << (i & 7)
            count += 1
    return bytes(bits), count


# --------------------------------------------------------------------------------------------------------------------
# The routes
# --------------------------------------------------------------------------------------------------------------------


@dataclass
class _Hidden:
    at: float
    body: dict[str, Any]


class OwnerLostError(OSError):
    """Nothing says of which account the rules are, and they are not of the account of the map."""


@dataclass
class SourcesApi:
    """The three routes. ``database`` is None when the API has no database settings: then the routes are off
    (``features.sources`` is false and they answer ``404``)."""

    path: Path
    database: Database | None
    store: SnapshotStore
    same_origin: Callable[[Request], bool]
    #: The mark of the account that is shown, None while nobody can tell (:attr:`constellation_api.store.Account`).
    account: Callable[[], str | None]
    #: ``<data>/snapshots``, whose mark says whose rules a file is that does not say it.
    snapshots: Path
    clock: Callable[[], float] = time.monotonic
    file: RulesFile = field(init=False)
    #: One change of the files at a time.
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False)
    _said: str | None = field(default=None, init=False)
    #: Whose rules they are, when that could not be written down.
    _unwritten: str | None = field(default=None, init=False)
    _hidden: dict[tuple[str, str, str], _Hidden] = field(default_factory=dict, init=False)
    _index: tuple[str, dict[bytes, int]] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.file = RulesFile(self.path)

    @property
    def on(self) -> bool:
        return self.database is not None

    def routes(self) -> list[tuple[str, Callable[..., Any], list[str]]]:
        return [
            ("/api/sources", self.sources, ["GET", "HEAD", "PUT"]),
            ("/api/hidden", self.hidden, ["GET", "HEAD"]),
        ]

    def _settle(self) -> None:
        """Under the lock. Raises :class:`OSError`; the rules may then not be offered."""
        whose, now = sources.rules_owner(self.path), self.account()
        if whose is not None:
            self._unwritten = None
        elif sources.any_rules(self.path):
            # From before rules had an account: they are of the one whose map is here. Look at the map first, because
            # after a change of the API key the rules are still those of the old account.
            whose = self._unwritten or immich.read_owner_mark(self.snapshots) or now
            if whose is None:
                return
            if sources.waiting(self.path, whose):
                # The owner file got lost after a change of account, and that account has its rules elsewhere. Moving
                # these there or back would mix the rules of two accounts (sources.md §4 says what to do by hand).
                raise OwnerLostError
            try:
                sources.write_owner(self.path, whose)
            except OSError:
                self._unwritten = whose  # the map gets another mark one day, and these rules do not
                if now is None or whose != now:
                    raise
                # A folder that cannot be written: nothing is wrong yet, and saving says it.
        else:
            # Nobody's rules are here. The owner file got lost when others were put away; without it nothing says that
            # those of this account are still to come back.
            if now is None or not sources.any_aside(self.path):
                return
            sources.write_owner(self.path, now)
            whose = now
        if now is not None and whose != now:
            if sources.any_rules(self.path):
                sources.set_aside(self.path, whose)
                log.warning("sources: another account from now on; the choices of the old one are put away")
            sources.write_owner(self.path, now)
        # Also without a change: an earlier try can have stopped halfway.
        if now is not None and sources.bring_back(self.path, now):
            log.warning("sources: this account was shown here before; its choices are back")

    def settle(self) -> None:
        """Keep the rules file with its account. Never raises; the app calls this whenever it looks at the map."""
        if not self.on:
            return
        problem = None
        try:
            with self._lock:
                self._settle()
        except OSError as exc:
            problem = type(exc).__name__
            if problem != self._said:
                log.error("sources: the folder of the rules cannot be written (%s)", problem)
        self._said = problem

    def damaged(self) -> bool:
        """Whether no new map can come because nobody knows any more what to leave out."""
        if not self.on:
            return False
        with self._lock:
            whose, now = sources.rules_owner(self.path), self.account()
            return (whose is None or now is None or whose == now) and self.file.read().state == "corrupt"

    def _mine(self) -> tuple[str, Loaded]:
        """The account that is shown and its rules."""
        with self._lock:
            now = self.account()
            if now is None:
                raise ApiError("account_unknown")
            try:
                self._settle()
            except OSError as exc:
                log.error("sources: the rules of another account cannot be put away (%s)", type(exc).__name__)
                raise ApiError("sources_unwritable") from None
            return now, self.file.read()

    async def _read(self) -> tuple[str, Loaded]:
        return await run_in_threadpool(self._mine)

    def _still(self, account: str) -> None:
        """Before an answer with rules: the account can change while the database works."""
        if self.account() != account:
            raise ApiError("account_unknown")

    def _write(self, revision: int, rules: Rules) -> Loaded:
        with self._lock:
            account, current = self._mine()
            # Saved from a page that read an older revision (another tab): never overwrite what it did not see.
            if revision != current.revision:
                raise ApiError("sources_changed")
            # First, so that no rules are ever there without their account.
            if sources.rules_owner(self.path) != account:
                sources.write_owner(self.path, account)
            return self.file.write(rules)

    async def sources(self, request: Request) -> Response:
        if self.database is None:
            raise ApiError("not_found")
        if request.method == "PUT":
            return await self._save(request)
        account, loaded = await self._read()
        choices = await self.database.run(choices_of)
        self._still(account)
        log.info(
            "sources: %s, revision %d; offered %d folders, %s albums, %d people",
            loaded.state,
            loaded.revision,
            len(choices["folders"]),
            "no" if choices["albums"] is None else len(choices["albums"]),
            len(choices["people"]),
        )
        return JSONResponse({**rules_body(loaded), "choices": choices}, headers=NO_STORE)

    async def _save(self, request: Request) -> Response:
        if not self.same_origin(request):
            raise ApiError("bad_origin")
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise ApiError("bad_content_type")
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > PUT_BODY:
                raise ApiError("too_large")
        revision, rules = _put_request(bytes(body))
        try:
            saved = await run_in_threadpool(self._write, revision, rules)
        except OSError as exc:
            log.error("sources: saving failed (%s); the old rules stay", type(exc).__name__)
            raise ApiError("sources_unwritable") from None
        counts = ", ".join(f"{n} {kind}" for kind, n in rules.counts().items())
        log.info("sources: saved revision %d (%s)", saved.revision, counts)
        return JSONResponse(rules_body(saved), headers=NO_STORE)

    async def hidden(self, request: Request) -> Response:
        if self.database is None:
            raise ApiError("not_found")
        names = request.query_params.getlist("version")
        if len(names) != 1:
            raise ApiError("bad_request")
        version = self.store.get(names[0])
        if version is None:
            raise ApiError("snapshot_gone")
        account, loaded = await self._read()
        key = (version.name, loaded.state, loaded.rules.digest())
        cached = self._hidden.get(key)
        if cached is not None and self.clock() - cached.at < HIDDEN_TTL_S:
            body = cached.body
        else:
            body = await self._compute(version, loaded)
            self._hidden = {k: v for k, v in self._hidden.items() if self.clock() - v.at < HIDDEN_TTL_S}
            while len(self._hidden) >= HIDDEN_CACHE:
                self._hidden.pop(next(iter(self._hidden)))
            self._hidden[key] = _Hidden(self.clock(), body)
        self._still(account)
        return JSONResponse({**body, "revision": loaded.revision, "state": loaded.state}, headers=NO_STORE)

    async def _compute(self, version: Version, loaded: Loaded) -> dict[str, Any]:
        rules = loaded.rules
        excluded: list[Any] = []
        dropped = 0
        if not rules.empty:
            if self.database is None:
                raise RuntimeError("sources database is not configured")

            def work(cursor: Any, owner: uuid.UUID) -> tuple[list[Any], int]:
                album = immich.album_access(cursor) if rules.albums else None
                ex = immich.rules_exclusion(rules, album, faces="faces" not in immich.parts_off(cursor))
                found = immich.excluded_ids(cursor, owner, ex)
                if ex.people_dropped:  # Immich's faces are gone; the map itself still knows who is on which photo
                    ids = version.ids
                    points = points_of_people(version, rules.people)
                    found += [uuid.UUID(bytes=ids[16 * i : 16 * i + 16]) for i in points]
                return found, ex.albums_dropped

            excluded, dropped = await self.database.run(work)
        bits, count = await run_in_threadpool(hidden_bits, version, excluded, self._index_of(version))
        log.info("sources: %d of %d points of %s hidden", count, version.n, version.name)
        return {
            "version": version.name,
            "n": version.n,
            "count": count,
            "albumsIgnored": dropped,
            "bits": base64.b64encode(bits).decode("ascii"),
        }

    def _index_of(self, version: Version) -> dict[bytes, int]:
        if self._index is None or self._index[0] != version.name:
            ids = version.ids
            self._index = (version.name, {ids[16 * i : 16 * i + 16]: i for i in range(version.n)})
        return self._index[1]


def _put_request(body: bytes) -> tuple[int, Rules]:
    """``{revision, exclude}`` of a ``PUT``. Raises ``bad_request``; the message never repeats the body."""
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        raise ApiError("bad_request") from None
    if not isinstance(value, dict) or set(value) != {"revision", "exclude"}:
        raise ApiError("bad_request")
    revision = value["revision"]
    if type(revision) is not int or revision < 0:
        raise ApiError("bad_request")
    try:
        return revision, check_rules(value["exclude"])
    except RulesError as exc:
        log.warning("sources: refused rules (%s)", exc)  # names the field, never a value (core sources)
        raise ApiError("bad_request") from None

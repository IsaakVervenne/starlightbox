"""Search by meaning and similar photos (docs/specs/api.md §10): the pause check, the text model and the database.

Search by meaning goes one of two ways, and the settings say which (:mod:`constellation_api.config`). Either this module
gets the text's vector from Immich ML and searches in Postgres, or Immich's own API searches
(:mod:`constellation_api.smart`) and Postgres only says which of its hits may be shown.

The one call to Immich ML is ``POST /predict`` for a **text** vector, never an image, one call at a time with a hard
timeout, and never while the pause file says ``held`` (docs/specs/lock-helper.md). A configured pause file that is
missing or stale counts as ``held``; without a configured one search is never paused. The API only reads that file.

Every SQL statement holds the asset filter of :mod:`constellation_core.immich` and passes its read-only guard; the
connections ask for read-only once more and stop any statement after 5 s.

Every query is for one Immich account: :class:`Database` hands its id to the work together with the cursor, so no
query can start without it.

Nothing private goes into a log line, an error or a header: not the query text, not an asset id, not a connection
setting. Logs carry an error's type or a status code only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
import uuid
from collections.abc import Callable, Collection
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar

import httpx
import psycopg
from constellation_core import immich
from constellation_core.snapshot import uuid_text
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import QueryParams

from constellation_api.errors import ApiError
from constellation_api.smart import MAX_SIZE, SmartSearch

if TYPE_CHECKING:
    from constellation_api.store import SnapshotStore

log = logging.getLogger(__name__)

T = TypeVar("T")

# ---- the request (§10.2, §10.3, §11) ----

DEFAULT_K = 50
MAX_K = 500
MAX_QUERY = 200
#: Extra rows asked from Postgres, so a folded copy (or the asset itself, for similar) does not cost a result.
FOLD_MARGIN = 16

# ---- Immich's own search (§10.4) ----

#: When too many hits fall away, this many full pages of 1,000 are asked after the first small one.
FULL_PAGES = 3
#: No further page once a search has taken this long. One request may take 50 s (smart.py), so four could take minutes.
MORE_S = 30.0
#: Immich gives an order and no similarity. The field stays a number, as the client expects.
NO_SCORE = 0
#: Which of these ids are photos that search may show: the same filter as :data:`constellation_core.immich.NEAREST_SQL`.
VISIBLE_HITS_SQL = f"""SELECT a.id
FROM asset a
WHERE a.id = ANY(%(ids)s::uuid[]) AND {immich.VISIBLE_ASSETS}"""

# ---- Immich ML (§10.2 step 2) ----

#: The textual half of the SigLIP2 model supported by ``STARLIGHTBOX_ML_URL``; its vectors match ``smart_search``
#: when Immich uses the same model.
MODEL = "ViT-L-16-SigLIP2-384__webli"
ENTRIES = json.dumps({"clip": {"textual": {"modelName": MODEL}}}, separators=(",", ":"))
DIMENSIONS = 1024
#: Leaves headroom for a cold model load (api.md §12 point 2).
PREDICT_TIMEOUT_S = 20.0
TURN_WAIT_S = 20.0
#: An address that does not answer is "unreachable", not "still loading".
ML_CONNECT_TIMEOUT_S = 5.0
#: A text vector is about 20 kB of JSON.
MAX_ANSWER_BYTES = 1024 * 1024

# ---- the pause file (§10.2 step 1) ----

LOCK_WAIT_S = 5.0
#: Its writer writes once a second; a quarter of that sees a `free` soon after it appears.
LOCK_POLL_S = 0.25

# ---- Postgres (§10.2 step 3, §11) ----

#: How often the API asks Immich's database which assets of the current map are still visible (api.md §17).
VISIBILITY_S = 300.0
#: Until the first answer since the start there is nothing to go by but the map, so it asks again sooner. After a power
#: cut Immich's database can start later than this process.
VISIBILITY_RETRY_S = 30.0
#: The role allows 8 connections; the builder needs the rest.
POOL_SIZE = 3
POOL_WAIT_S = 5.0
STATEMENT_TIMEOUT_MS = 5000
DB_CONNECT_TIMEOUT_S = 5
APPLICATION_NAME = "constellation-api"
#: ``-c`` options sent at connection start: the role's read-only default again, the statement timeout, and how much of
#: ``clip_index`` a search reads. Immich saves that last one as a setting of its database (1) and also sends it with
#: each of its own searches. A restored backup lacks the saved one, and VectorChord then refuses every search.
CONNECTION_OPTIONS = (
    f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT_MS} -c vchordrq.probes=1"
)
SESSION_SQL = "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY"


def parse_query(params: QueryParams) -> str:
    """``q`` after trimming, 1 to 200 characters (§10.2). Raises ``bad_query``."""
    values = params.getlist("q")
    text = values[0].strip() if len(values) == 1 else ""
    if not 1 <= len(text) <= MAX_QUERY:
        raise ApiError("bad_query")
    return text


def parse_k(params: QueryParams) -> int:
    """``k``, a whole number 1 to 500, 50 when absent (§11). Raises ``bad_k``."""
    values = params.getlist("k")
    if not values:
        return DEFAULT_K
    text = values[0] if len(values) == 1 else ""
    if not (text.isascii() and text.isdigit() and len(text) <= 6) or not 1 <= int(text) <= MAX_K:
        raise ApiError("bad_k")
    return int(text)


class Timings:
    """The ``Server-Timing`` header: names and durations, never the query (§10.1)."""

    def __init__(self) -> None:
        self._parts: list[str] = []

    def add(self, name: str, started: float) -> None:
        self._parts.append(f"{name};dur={(time.perf_counter() - started) * 1000:.1f}")

    @property
    def header(self) -> str:
        return ", ".join(self._parts)


# --------------------------------------------------------------------------------------------------------------------
# The pause file
# --------------------------------------------------------------------------------------------------------------------


class LockCheck:
    """Reads the pause file's state, never a lock behind it (lock-helper.md §1)."""

    def __init__(self, read: Callable[[], str]) -> None:
        self._read = read

    def free(self) -> bool:
        return self._read() == "free"

    async def wait_until_free(self) -> None:
        """Step 1: ``free`` → go on; else read again until ``free`` or 5 s have passed → ``search_paused``."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + LOCK_WAIT_S
        while not self.free():
            if loop.time() >= deadline:
                raise ApiError("search_paused")
            await asyncio.sleep(LOCK_POLL_S)

    def check_now(self) -> None:
        """Step 2: once more right before ``/predict``, without waiting."""
        if not self.free():
            raise ApiError("search_paused")


# --------------------------------------------------------------------------------------------------------------------
# Immich ML
# --------------------------------------------------------------------------------------------------------------------


class TextModel:
    """Immich ML's ``POST /predict``, for the text vector of a search and nothing else."""

    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        # No redirects and no proxy or netrc from the environment: the query goes to this address only.
        self._client = httpx.AsyncClient(
            base_url=url,
            timeout=httpx.Timeout(PREDICT_TIMEOUT_S, connect=ML_CONNECT_TIMEOUT_S),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        # One call at a time, so there is never more than one cold load.
        self._turn = asyncio.Lock()

    async def close(self) -> None:
        await self._client.aclose()

    async def vector(self, text: str, lock: LockCheck) -> str:
        """The text vector as pgvector text. Raises ``busy``, ``search_paused``, ``model_timeout``,
        ``model_unavailable``."""
        try:
            await asyncio.wait_for(self._turn.acquire(), TURN_WAIT_S)
        except TimeoutError:
            raise ApiError("busy") from None
        try:
            # The pause may have begun while this search waited for its turn.
            lock.check_now()
            # httpx's timeout is per read; this one is for the whole call.
            async with asyncio.timeout(PREDICT_TIMEOUT_S):
                return await self._predict(text)
        except httpx.ConnectTimeout:
            log.warning("immich ml did not answer: ConnectTimeout")
            raise ApiError("model_unavailable") from None
        except (httpx.TimeoutException, TimeoutError) as exc:
            log.warning("immich ml timed out: %s", type(exc).__name__)
            raise ApiError("model_timeout") from None
        except httpx.HTTPError as exc:
            log.warning("immich ml did not answer: %s", type(exc).__name__)
            raise ApiError("model_unavailable") from None
        finally:
            self._turn.release()

    async def _predict(self, text: str) -> str:
        # Multipart form fields, as Immich's own server sends them. The text is in the body, never in the URL.
        # No file name and no content type: Immich ML reads both as plain form fields.
        files = {"entries": (None, ENTRIES.encode()), "text": (None, text.encode())}
        async with self._client.stream("POST", "/predict", files=files) as answer:
            if answer.status_code != 200:
                if answer.status_code < 500:
                    log.error("immich ml answered %d: check STARLIGHTBOX_ML_URL and the model", answer.status_code)
                else:
                    log.warning("immich ml answered %d", answer.status_code)
                raise ApiError("model_unavailable")
            body = bytearray()
            async for chunk in answer.aiter_bytes():
                body += chunk
                if len(body) > MAX_ANSWER_BYTES:
                    break
        vector = _text_vector(bytes(body))
        if vector is None:
            log.error("immich ml answered without a text vector of %d numbers", DIMENSIONS)
            raise ApiError("model_unavailable")
        return vector


def _text_vector(body: bytes) -> str | None:
    """pgvector text of Immich ML's ``{"clip": "[…]"}`` (or ``{"clip": […]}``, by version), or None."""
    if len(body) > MAX_ANSWER_BYTES:
        return None
    try:
        raw = json.loads(body)["clip"]
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    if not isinstance(values, list) or len(values) != DIMENSIONS:
        return None
    if not all(type(v) in (int, float) and math.isfinite(v) for v in values):
        return None
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


# --------------------------------------------------------------------------------------------------------------------
# Postgres
# --------------------------------------------------------------------------------------------------------------------


def connect_from_environment() -> Any:
    """One read-only connection to Immich's Postgres, from libpq's own variables (``PGHOST`` …, ``PGPASSWORD``)."""
    return psycopg.connect(
        application_name=APPLICATION_NAME,
        connect_timeout=DB_CONNECT_TIMEOUT_S,
        options=CONNECTION_OPTIONS,
        autocommit=True,
    )


class Database:
    """At most 3 connections, opened when needed and kept while they work. A connection that fails is closed; the
    next request opens a new one. ``owner`` gives the account to read: :meth:`constellation_api.store.Account.owner`."""

    def __init__(self, connect: Callable[[], Any], owner: Callable[[Any], uuid.UUID]) -> None:
        self._connect = connect
        self._owner = owner
        self._idle: list[Any] = []
        self._guard = threading.Lock()
        self._slots = asyncio.Semaphore(POOL_SIZE)

    async def run(self, work: Callable[[Any, uuid.UUID], T], *, quiet: bool = False) -> T:
        """``work(cursor, owner)`` on a pooled connection, in a thread. Raises ``database_unavailable``, or with
        ``quiet=True`` lets the caller handle and log database and schema errors itself."""
        try:
            await asyncio.wait_for(self._slots.acquire(), POOL_WAIT_S)
        except TimeoutError:
            if quiet:
                raise
            raise ApiError("database_unavailable") from None
        try:
            return await run_in_threadpool(self._run, work, quiet)
        finally:
            self._slots.release()

    def close(self) -> None:
        with self._guard:
            idle, self._idle = self._idle, []
        for conn in idle:
            _close(conn)

    def _run(self, work: Callable[[Any, uuid.UUID], T], quiet: bool = False) -> T:
        with self._guard:
            conn = self._idle.pop() if self._idle else None
        try:
            if conn is None or conn.closed:
                conn = None
                conn = self._open()
            with conn.cursor() as cursor:
                result = work(cursor, self._owner(cursor))
        except immich.SchemaError as exc:
            if quiet:
                raise
            # The failures name tables and columns only (constellation_core.immich), never a value.
            log.error("Immich schema check failed: %s", "; ".join(exc.failures))
            raise ApiError("database_unavailable") from None
        except immich.OwnerUnknown:  # Account.owner has put it in the log
            if conn is not None:
                _close(conn)
            if quiet:
                raise
            raise ApiError("account_unknown") from None
        except psycopg.Error as exc:
            if conn is not None:
                _close(conn)
            if quiet:
                raise
            # The type only: libpq's messages name the host, and a statement's error can quote a parameter.
            log.warning("database: %s", type(exc).__name__)
            raise ApiError("database_unavailable") from None
        except BaseException:
            if conn is not None:
                _close(conn)
            raise
        with self._guard:
            self._idle.append(conn)
        return result

    def _open(self) -> Any:
        conn = self._connect()
        try:
            with conn.cursor() as cursor:
                immich.execute(cursor, SESSION_SQL)
                immich.check_schema(cursor)
                immich.warm_up(cursor, self._owner(cursor))
        except BaseException:
            _close(conn)
            raise
        log.info("database: connected, read-only, schema check passed")
        return conn


def _close(conn: Any) -> None:
    try:
        conn.close()
    except Exception as exc:
        log.warning("database: closing a connection failed: %s", type(exc).__name__)


# --------------------------------------------------------------------------------------------------------------------
# The two answers
# --------------------------------------------------------------------------------------------------------------------


def _raw(asset: Any) -> bytes:
    """16 bytes of an id from psycopg (a :class:`uuid.UUID`) or its text."""
    return asset.bytes if isinstance(asset, uuid.UUID) else uuid.UUID(str(asset)).bytes


class Visibility:
    """Between two builds, asks Immich's database at most every :data:`VISIBILITY_S` which assets of the current map
    are still visible for the account.

    No answer keeps the last known answer and logs once until the database answers again. A failed schema check is
    logged at ERROR and kept in :attr:`schema_lost` so it is never switched off silently.
    """

    def __init__(self, database: Database, store: SnapshotStore, clock: Callable[[], float]) -> None:
        self._db = database
        self._store = store
        self._clock = clock
        self._lock = asyncio.Lock()
        self._checked_at = float("-inf")
        self._checked_version = None
        self._answered = False
        self._empty = False
        #: None when the last check succeeded; else a key describing the failure, so repeats log once.
        self._last_error: str | None = None
        #: Required parts lost at the last failed schema check, for ``/api/status``.
        self.schema_lost: dict[str, str] = {}

    def _due(self) -> bool:
        versions = self._store.versions
        if not versions:
            return False
        wait = VISIBILITY_S if self._answered else VISIBILITY_RETRY_S
        return versions[0] is not self._checked_version or self._clock() - self._checked_at >= wait

    async def refresh(self, unedited: set[bytes] | None = None) -> bool:
        """Check visibility when due: at startup, on a new map, after :data:`VISIBILITY_S`, and after
        :data:`VISIBILITY_RETRY_S` while no check has succeeded yet.
        Returns True when the hidden set changed."""
        async with self._lock:
            if not self._due():
                return False
            versions = self._store.versions
            if not versions:
                return False
            current = versions[0]

            def work(cursor: Any, owner: uuid.UUID) -> frozenset[bytes]:
                reusable = set() if unedited is not None else None
                # Every older map is a subset. Its points may now be folded copies.
                gone = set(current.known)
                gone.update(current.copies)
                for asset_id in immich.iter_visible_ids(cursor, owner, reusable):
                    gone.discard(asset_id.bytes)
                if reusable is not None and unedited is not None:
                    unedited.update(reusable)
                return frozenset(gone)

            self._checked_at = self._clock()
            self._checked_version = current
            try:
                hidden = await self._db.run(work, quiet=True)
            except immich.SchemaError as exc:
                self.schema_lost = dict(exc.lost)
                detail = "; ".join(exc.failures)
                key = f"schema:{detail}"
                if self._last_error != key:
                    log.error(
                        "visibility: cannot check which photos are still visible (Immich schema check failed: %s); "
                        "photos hidden since the last build stay on the map until this is fixed",
                        detail,
                    )
                    self._last_error = key
                return False
            except immich.OwnerUnknown:
                if self._last_error != "owner":
                    log.warning("visibility: cannot identify the account, keeping the last known visibility")
                self._last_error = "owner"
                return False
            except (psycopg.Error, TimeoutError) as exc:
                key = f"db:{type(exc).__name__}"
                if self._last_error != key:
                    log.warning(
                        "visibility: database did not answer (%s); keeping the last known visibility",
                        type(exc).__name__,
                    )
                    self._last_error = key
                return False
            self._answered = True
            self.schema_lost = {}
            if self._last_error is not None:
                log.info("visibility: database check recovered; %d photo(s) hidden on %s", len(hidden), current.name)
                self._last_error = None
            if not self._store.versions or self._store.versions[0] is not current:
                return False
            empty = bool(current.known) and len(hidden) == len(current.known) + len(current.copies)
            if empty and not self._empty:
                log.warning("visibility: no map photos are visible, withholding pictures until the next check")
            self._empty = empty
            return self._store.set_hidden(hidden)


def results(
    rows: list[tuple[Any, Any]],
    copies: dict[bytes, bytes],
    k: int,
    leave_out: bytes | None = None,
    hidden: Collection[bytes] = (),
) -> list[dict[str, Any]]:
    """§10.1's ``results`` from ``(id, cosine distance)`` rows, nearest first: a folded copy becomes its winner, a
    duplicate, a hidden asset and ``leave_out`` are dropped, at most ``k``."""
    out: list[dict[str, Any]] = []
    seen: set[bytes] = set()
    for asset, distance in rows:
        if distance is None or not math.isfinite(distance):
            continue
        raw = _raw(asset)
        if raw in hidden:
            continue
        raw = copies.get(raw, raw)
        if raw == leave_out or raw in hidden or raw in seen:
            continue
        seen.add(raw)
        score = min(1.0, max(-1.0, 1.0 - float(distance)))
        out.append({"id": uuid_text(raw), "score": round(score, 4)})
        if len(out) == k:
            break
    return out


def visible_hits(cursor: Any, owner: uuid.UUID, ids: list[bytes]) -> set[bytes]:
    """Those of ``ids`` that search may show (:data:`VISIBLE_HITS_SQL`)."""
    immich.execute(cursor, VISIBLE_HITS_SQL, {"owner": owner, "ids": [uuid.UUID(bytes=raw) for raw in ids]})
    return {_raw(row[0]) for row in cursor.fetchmany(len(ids))}


class Finder:
    """``/api/search`` and ``/api/similar`` behind the validation. Search is off without ``model`` and ``smart``.

    ``copies``, ``known`` and ``hidden`` are of the current snapshot: its folded copies, the ids of its points and the
    assets that are no longer visible."""

    def __init__(
        self,
        database: Database,
        model: TextModel | None,
        lock: LockCheck,
        copies: Callable[[], dict[bytes, bytes]],
        smart: SmartSearch | None = None,
        known: Callable[[], frozenset[bytes]] = frozenset,
        hidden: Callable[[], frozenset[bytes]] = frozenset,
    ) -> None:
        self._db = database
        self._model = model
        self._lock = lock
        self._copies = copies
        self._smart = smart
        self._known = known
        self._hidden = hidden

    async def search(self, text: str, k: int, language: str) -> tuple[dict[str, Any], str]:
        if self._smart is not None:
            return await self._through_immich(self._smart, text, k, language)
        if self._model is None:
            raise ApiError("not_found")
        timings = Timings()
        started = time.perf_counter()
        await self._lock.wait_until_free()
        vector = await self._model.vector(text, self._lock)
        timings.add("embed", started)
        started = time.perf_counter()
        rows = await self._db.run(lambda cursor, owner: immich.nearest(cursor, owner, vector, k + FOLD_MARGIN))
        timings.add("db", started)
        return {"k": k, "results": results(rows, self._copies(), k, hidden=self._hidden())}, timings.header

    async def _through_immich(self, smart: SmartSearch, text: str, k: int, language: str) -> tuple[dict[str, Any], str]:
        """§10.4: Immich's hits in its order, without those that are not on the map, not the account's or not visible.

        Immich also searches the photos of partners, and it does not know what the map leaves out. So when fewer than
        ``k`` are left it is asked for more: :data:`FULL_PAGES` full pages at most, and none after :data:`MORE_S`."""
        begun = time.perf_counter()
        known, copies, hidden = self._known(), self._copies(), self._hidden()
        if not known:
            raise ApiError("no_snapshot")
        timings = Timings()
        await self._lock.wait_until_free()
        found: dict[bytes, None] = {}
        asked: set[bytes] = set()
        # The full pages start at the first photo again: Immich counts pages in their own size.
        for size, page in ((k + FOLD_MARGIN, 1), *((MAX_SIZE, p + 1) for p in range(FULL_PAGES))):
            started = time.perf_counter()
            if asked and started - begun > MORE_S:
                if not found:  # "no photos found" would not be true
                    log.warning("search: immich is slow and nothing it found so far may be shown")
                    raise ApiError("busy")
                break
            hits, more = await smart.ask(text, language, size, page, self._lock)
            timings.add("immich", started)
            new = [h for h in dict.fromkeys(hits) if h not in asked]
            asked.update(new)
            if on_map := [h for h in new if h not in hidden and (w := copies.get(h, h)) in known and w not in hidden]:
                started = time.perf_counter()
                visible = await self._db.run(partial(visible_hits, ids=on_map))
                timings.add("db", started)
                found.update((copies.get(h, h), None) for h in on_map if h in visible)
            if len(found) >= k or not more:
                break
        if asked and not found:
            log.warning(
                "search: none of the %d photos immich found is on the map; if every search says this, the API key is "
                "not of the account on the map",
                len(asked),
            )
        ids = list(found)[:k]
        return {"k": k, "results": [{"id": uuid_text(raw), "score": NO_SCORE} for raw in ids]}, timings.header

    async def similar(self, asset: str, k: int) -> tuple[dict[str, Any], str]:
        timings = Timings()
        started = time.perf_counter()
        own = uuid.UUID(asset)

        def work(cursor: Any, owner: uuid.UUID) -> list[tuple[Any, Any]] | None:
            vector = immich.embedding_of(cursor, owner, own)
            return None if vector is None else immich.nearest(cursor, owner, vector, k + 1 + FOLD_MARGIN)

        rows = await self._db.run(work)
        timings.add("db", started)
        if rows is None:
            raise ApiError("asset_gone")
        return {
            "k": k,
            "results": results(rows, self._copies(), k, leave_out=own.bytes, hidden=self._hidden()),
        }, timings.header

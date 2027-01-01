"""Thumbnails over Immich's API, for an installation without a mount of ``thumbs/`` (docs/specs/cell-cache.md §4).

One request per thumbnail: ``GET /api/assets/{uuid}/thumbnail?size=thumbnail&edited=true`` with a key that needs
``asset.view`` only. Nothing else is ever sent. ``edited=true`` asks for the file whose path and time the builder reads
from the database (``immich.assets_sql``: the edited one first), so a cell is the same as one made from the mount.

:class:`ImmichThumbs` is the ``remote`` of :func:`constellation_builder.cells.fill_cells`, whose threads call
:meth:`~ImmichThumbs.fetch`. Immich comes first, the fill is in no hurry:

- :data:`REQUESTS` at a time, over connections that stay open;
- no answer, a 5xx, a 429 or a 408 pauses **all** threads, 1 s and then twice as long each time, up to a minute (or
  what ``Retry-After`` says, up to five). The same photo is asked again, so a restart of Immich costs time, not cells;
- an answer that is not Immich's own does the same: a reverse proxy gives a 404 or a web page of its own while Immich
  restarts. Taken for "this photo is gone", it would end the fill as finished, with most cells missing;
- an answer that took longer than 2 s is followed by a rest as long as it took;
- after 10 minutes without any answer the fill stops, and the next run goes on where it was.

The standard library's client, because the builder has no HTTP dependency. It follows no redirect (the key must not
travel to another address) and reads no proxy or password from the environment. Logs and errors carry a status or the
type of an error, never the address, the key or an id.
"""

from __future__ import annotations

import http.client
import logging
import threading
import time
from typing import NamedTuple
from urllib.parse import urlsplit

from constellation_builder.cells import READ_ERROR, THUMB_TOO_LARGE, CellError, SourceStopped

log = logging.getLogger(__name__)

#: Requests at a time. Immich reads files with Node's default pool of 4 threads: with more, the fill's own requests
#: queue there, in front of those of somebody who looks at photos.
REQUESTS = 4
TIMEOUT_S = 30.0  #: for the connection, for each read, and for the whole body
FIRST_PAUSE_S = 1.0
MAX_PAUSE_S = 60.0
MAX_RETRY_AFTER_S = 300
GIVE_UP_S = 600.0
SLOW_S = 2.0  #: an answer that takes longer is followed by a rest
MAX_REST_S = 10.0
#: How often one photo may fail while others work, before it is that photo's own problem.
TRIES = 3
BUSY = frozenset({408, 429})  #: with every 5xx: the server's trouble, not the photo's
GONE = frozenset({400, 404})  #: in JSON, as Immich answers: the photo is gone, or not this account's


class _Answer(NamedTuple):
    status: int
    kind: str  #: the ``Content-Type`` without its parameters, in lower case
    data: bytes
    retry_after: int


class ImmichThumbs:
    """The thumbnails of one Immich server, for one fill. Safe to use from several threads."""

    threads = REQUESTS

    def __init__(
        self,
        url: str,
        api_key: str,
        *,
        timeout_s: float = TIMEOUT_S,
        first_pause_s: float = FIRST_PAUSE_S,
        give_up_s: float = GIVE_UP_S,
        slow_s: float = SLOW_S,
    ) -> None:
        parts = urlsplit(url)
        self._https = parts.scheme == "https"
        self._host, self._port = parts.hostname or "", parts.port
        self._prefix = parts.path.rstrip("/")
        self._headers = {"x-api-key": api_key, "User-Agent": "constellation-builder"}
        self._timeout, self._first_pause = timeout_s, first_pause_s
        self._give_up, self._slow = give_up_s, slow_s

        self._mine = threading.local()  # each thread's own connection
        self._connections: list[http.client.HTTPConnection] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        # All below: under the lock, in time.monotonic() seconds.
        self._until = 0.0  # no request before this
        self._paused_at = float("-inf")
        self._pauses = 0  # in a row
        self._down_since: float | None = None
        self._last_answer = float("-inf")

    def interrupt(self) -> None:
        """End every pause now; the photos that wait in one are not tried again."""
        self._stop.set()

    def close(self) -> None:
        """Close the connections. Only once no thread fetches any more."""
        self.interrupt()
        for conn in self._connections:
            conn.close()

    def fetch(self, uuid: str, max_bytes: int) -> bytes:
        """The thumbnail of one asset. :class:`~constellation_builder.cells.CellError` when this photo has none, and
        :class:`~constellation_builder.cells.SourceStopped` when it makes no sense to go on with any photo."""
        path = f"{self._prefix}/api/assets/{uuid}/thumbnail?size=thumbnail&edited=true"
        tries, since = 0, time.monotonic()
        while True:
            self._wait_for_turn()
            asked = time.monotonic()
            retry_after = 0
            try:
                answer = self._get(path, max_bytes)
            except (OSError, http.client.HTTPException) as exc:
                trouble = type(exc).__name__  # its text can hold the address
            else:
                if answer.status in (401, 403):
                    raise SourceStopped(
                        f"Immich refused the API key (status {answer.status}): check STARLIGHTBOX_IMMICH_API_KEY and "
                        "its asset.view permission"
                    )
                if answer.status in GONE and answer.kind == "application/json":
                    self._answered()
                    raise CellError(READ_ERROR)
                if answer.status == 200 and answer.kind.startswith("image/"):
                    self._answered()
                    if len(answer.data) > max_bytes:
                        raise CellError(THUMB_TOO_LARGE)
                    if (took := time.monotonic() - asked) > self._slow:
                        self._stop.wait(min(took, MAX_REST_S))
                    return answer.data
                trouble, retry_after = f"status {answer.status}", answer.retry_after
                if answer.status not in BUSY and answer.status < 500:
                    trouble += ", which is not Immich's own answer: check STARLIGHTBOX_IMMICH_URL"
            with self._lock:
                works_for_others = self._last_answer > since
            if works_for_others:
                tries, since = tries + 1, time.monotonic()
                if tries >= TRIES:
                    raise CellError(READ_ERROR)
            self._pause(asked, trouble, retry_after)

    # --- taking turns with the rest of Immich's work ---

    def _wait_for_turn(self) -> None:
        while True:
            if self._stop.is_set():
                raise SourceStopped
            with self._lock:
                left = self._until - time.monotonic()
            if left <= 0:
                return
            self._stop.wait(left)

    def _answered(self) -> None:
        with self._lock:
            self._pauses, self._down_since, self._last_answer = 0, None, time.monotonic()

    def _pause(self, asked: float, trouble: str, retry_after: int) -> None:
        with self._lock:
            now = time.monotonic()
            if self._down_since is None:
                self._down_since = asked
            if now - self._down_since >= self._give_up:
                raise SourceStopped(f"no answer from Immich for {self._give_up / 60:.0f} minutes, last: {trouble}")
            if asked < self._paused_at:
                return  # sent before the pause that is on now: the same trouble, not a second one
            pause = min(MAX_PAUSE_S, self._first_pause * 2**self._pauses)
            pause = max(pause, min(retry_after, MAX_RETRY_AFTER_S))
            self._pauses += 1
            self._paused_at, self._until = now, now + pause
        log.info("cells: Immich is busy or away (%s); waiting %.0f s", trouble, pause)

    # --- one request ---

    def _connection(self) -> http.client.HTTPConnection:
        conn = getattr(self._mine, "conn", None)
        if conn is None:
            kind = http.client.HTTPSConnection if self._https else http.client.HTTPConnection
            conn = self._mine.conn = kind(self._host, self._port, timeout=self._timeout)
            with self._lock:
                self._connections.append(conn)
        return conn

    def _get(self, path: str, max_bytes: int) -> _Answer:
        conn = self._connection()
        clean = False
        try:
            reused = conn.sock is not None
            try:
                conn.request("GET", path, headers=self._headers)
                response = conn.getresponse()
            except (ConnectionResetError, BrokenPipeError):
                # Node closes a connection that was idle for 5 s, as after a pause: that is no sign of trouble.
                if not reused:
                    raise
                conn.close()
                conn.request("GET", path, headers=self._headers)
                response = conn.getresponse()
            status = response.status
            kind = response.getheader("Content-Type", "").partition(";")[0].strip().lower()
            if status != 200:
                after = response.getheader("Retry-After", "")
                return _Answer(status, kind, b"", int(after) if after.isascii() and after.isdigit() else 0)
            image = kind.startswith("image/")
            data = self._body(response, max_bytes) if image else b""
            clean = image and len(data) <= max_bytes
            if clean:
                response.close()  # read to the end, so the connection can carry the next request
            return _Answer(status, kind, data, 0)
        finally:
            if not clean:
                conn.close()

    def _body(self, response: http.client.HTTPResponse, max_bytes: int) -> bytes:
        """The body, or its first ``max_bytes`` + 1 bytes."""
        deadline = time.monotonic() + self._timeout
        data = bytearray()
        while len(data) <= max_bytes:
            chunk = response.read1(max_bytes + 1 - len(data))
            if not chunk:
                # read1() says nothing about a body that ends too early.
                if response.length:
                    raise http.client.IncompleteRead(b"")
                break
            data += chunk
            if time.monotonic() > deadline:
                raise TimeoutError
        return bytes(data)

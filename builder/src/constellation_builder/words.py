"""Words for constellations whose photos have no captions, through Immich's own search (ADR 0010).

Each word of :data:`~constellation_builder.wordlist.WORDS` goes once to ``POST /api/search/smart``, which answers with
the photos that fit it best, the best one first. A constellation gets the word whose best photos are mostly its own:
of the first ``size`` photos of a word, with ``size`` the photos in the constellation, the share that lies in it. That
favours the precise word by itself: the best photos of "animal" are spread over every animal, those of "dog" are not.

**The only POST of the builder to the Immich server.** It is a read: Immich computes the vector of the word and looks
for the nearest photos. :data:`ALLOWED` is checked at the one place where a request leaves, so nothing else can be
sent from here. The key needs the permission ``asset.read``.

Manners: the first word goes alone (Immich may still have to load its text model), then :data:`REQUESTS` at a time over
connections that stay open. Trouble that can pass is tried again a few times. Any other trouble, a pause, or
:data:`BUDGET_S` without the end in sight ends the search with one :class:`Unavailable`: the caller then uses facts, and
the next build asks again. The answer is all or nothing, so a name never depends on which words came through.

**How each constellation got its name** is in ``<data>/state/names.json`` (:class:`Methods`). The snapshot does not
say it: its format is closed, and an API that does not know a new field or value refuses the whole version (snapshot.md
§3).

**The results are kept** in ``<data>/state/words.npz``, with a fingerprint of the word list and of the photos and their
embeddings. The same fingerprint means the same answers, so nothing is sent. The file holds row numbers, no ids.

Logs and errors carry a status or the type of an error, never the address, the key, an id or a word's result.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

import numpy as np
from constellation_core.environment import settings_env

from constellation_builder import cli
from constellation_builder.wordlist import WORDS

log = logging.getLogger(__name__)

SEARCH = "/api/search/smart"
#: What may be sent to the Immich server from this module (AGENTS.md, Limits).
ALLOWED = frozenset({("POST", SEARCH)})

REQUESTS = 3
TIMEOUT_S = 60.0  #: the first word waits for Immich to load its text model; for each read and for a whole answer
TRIES = 4  #: per word, with a pause of 2, 4 and 8 s between them
FIRST_PAUSE_S = 2.0
BUDGET_S = 1200.0  #: for all words together; the first map waits for the names
MAX_ANSWER = 16 << 20  #: a thousand photos are about 1 MB
#: The photos asked per word: one in 20, within these bounds (1,000 is Immich's own limit).
MIN_HITS, MAX_HITS = 100, 1000

#: A word names a constellation when at least this share of its best photos lies in it ...
MIN_SHARE = 0.3
#: ... and when that is this many times the odds of chance.
MIN_ODDS = 5.0
#: ... and when at least this many of its photos lie in a constellation at all (or as many as this one has). Most of
#: what Immich finds can be off the map: a partner's photos, or those that "Sources" leaves out. The one or two that
#: are left would otherwise name a constellation by themselves.
MIN_FOUND = 10

FILE = "words.npz"
METHODS_FILE = "names.json"
_VERSION = 1


class Unavailable(RuntimeError):
    """The words cannot be asked now. The message is safe to log."""


class NotAllowed(RuntimeError):
    """A request that this module may not send. A bug, never an answer of Immich."""


def server(url: str | None, key: str | None, environ: Mapping[str, str] = os.environ) -> tuple[str, str] | None:
    """(address, key) of Immich's API, or ``None``. ``url`` and ``key`` are the configuration's.

    A mount of the thumbnails empties those two, because the cells then do not need the API. The words do.
    """
    if url and key:
        return url, key
    environ = settings_env(environ, warn=False)
    names = ("STARLIGHTBOX_IMMICH_URL", "STARLIGHTBOX_IMMICH_API_KEY")
    try:
        return cli.immich_server({name: environ.get(name, "") for name in names})
    except cli.ConfigError:
        return None


class SmartSearch:
    """``POST /api/search/smart`` of one Immich server."""

    def __init__(
        self,
        url: str,
        key: str,
        *,
        paused: Callable[[], bool] = lambda: False,
        timeout_s: float = TIMEOUT_S,
        first_pause_s: float = FIRST_PAUSE_S,
        budget_s: float = BUDGET_S,
    ) -> None:
        parts = urlsplit(url)
        self._https = parts.scheme == "https"
        self._host, self._port = parts.hostname or "", parts.port
        self._prefix = parts.path.rstrip("/")
        self._headers = {"x-api-key": key, "Content-Type": "application/json", "User-Agent": "constellation-builder"}
        self._paused, self._timeout, self._first_pause = paused, timeout_s, first_pause_s
        self._budget = budget_s
        self._stop = threading.Event()
        self._mine = threading.local()
        self._connections: list[http.client.HTTPConnection] = []

    def ask(self, words: Sequence[str], size: int) -> list[list[bytes]]:
        """The asset ids (16 bytes each) of the best ``size`` photos per word. Raises :class:`Unavailable`."""
        end = time.monotonic() + self._budget
        self._stop.clear()

        def one(word: str) -> list[bytes]:
            try:
                return self._word(word, size, end)
            except BaseException:
                self._stop.set()  # the other words are of no use any more
                raise

        try:
            answers = [one(word) for word in words[:1]]
            with ThreadPoolExecutor(REQUESTS, thread_name_prefix="words") as pool:
                jobs = [pool.submit(one, word) for word in words[1:]]
            errors = [e for job in jobs if (e := job.exception()) is not None]
            if errors:
                # The one that came first says why; the rest only stopped because of it.
                raise next((e for e in errors if not isinstance(e, _Stopped)), errors[0])
            return answers + [job.result() for job in jobs]
        finally:
            for conn in self._connections:
                conn.close()
            self._connections.clear()
            self._mine = threading.local()

    def _word(self, word: str, size: int, end: float) -> list[bytes]:
        body = json.dumps({"query": word, "size": size}).encode()
        for attempt in range(TRIES):
            if attempt and self._stop.wait(self._first_pause * 2 ** (attempt - 1)):
                break
            if self._stop.is_set():
                break
            if self._paused():
                raise Unavailable("paused by the pause file")
            if time.monotonic() > end:
                raise Unavailable(f"Immich needs more than {self._budget / 60:.0f} minutes for the words")
            try:
                status, answer = self._send("POST", SEARCH, body)
            except (OSError, http.client.HTTPException) as exc:
                trouble = type(exc).__name__  # its text can hold the address
                continue
            if status == 200:
                return _asset_ids(answer)
            if status in (401, 403):
                raise Unavailable(
                    f"Immich refused the API key (status {status}): it needs the permission asset.read for this"
                )
            if status == 400:
                raise Unavailable("Immich refused the search (status 400): is smart search turned on there?")
            trouble = f"status {status}"
            if status not in (408, 429) and status < 500:
                raise Unavailable(f"no answer of Immich itself ({trouble}): check STARLIGHTBOX_IMMICH_URL")
        else:
            raise Unavailable(f"Immich gave no answer in {TRIES} tries, last: {trouble}")
        raise _Stopped("stopped")

    def _send(self, method: str, path: str, body: bytes) -> tuple[int, bytes]:
        """One request, the only place where one leaves. Follows no redirect: the key must not travel on."""
        if (method, path) not in ALLOWED:
            raise NotAllowed(f"{method} is not allowed here")
        conn = getattr(self._mine, "conn", None)
        if conn is None:
            kind = http.client.HTTPSConnection if self._https else http.client.HTTPConnection
            conn = self._mine.conn = kind(self._host, self._port, timeout=self._timeout)
            self._connections.append(conn)
        clean = False
        try:
            reused = conn.sock is not None
            try:
                conn.request(method, self._prefix + path, body, self._headers)
                response = conn.getresponse()
            except (ConnectionResetError, BrokenPipeError):
                if not reused:  # Node closes a connection that was idle for 5 s: no sign of trouble
                    raise
                conn.close()
                conn.request(method, self._prefix + path, body, self._headers)
                response = conn.getresponse()
            data = self._body(response)
            clean = len(data) <= MAX_ANSWER
            return response.status, data
        finally:
            if not clean:
                conn.close()

    def _body(self, response: http.client.HTTPResponse) -> bytes:
        """The body, or its first bytes past :data:`MAX_ANSWER`. In pieces: the socket's timeout starts again at every
        byte, so a server that sends them one by one would hold up the build for hours."""
        deadline = time.monotonic() + self._timeout
        data = bytearray()
        while len(data) <= MAX_ANSWER and (piece := response.read1(MAX_ANSWER + 1 - len(data))):
            data += piece
            if time.monotonic() > deadline:
                raise TimeoutError
        if len(data) <= MAX_ANSWER and response.length:  # read1() says nothing about a body that ends too early
            raise http.client.IncompleteRead(b"")
        return bytes(data)


class _Stopped(Unavailable):
    """Another word failed first."""


def _asset_ids(answer: bytes) -> list[bytes]:
    try:
        return [uuid.UUID(item["id"]).bytes for item in json.loads(answer)["assets"]["items"]]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Unavailable("the answer is not one of Immich's search: check STARLIGHTBOX_IMMICH_URL") from None


# ---------------------------------------------------------------------------------------------------------------------
# Every word's photos, from Immich or from the last time
# ---------------------------------------------------------------------------------------------------------------------


def word_hits(
    data: Path,
    ids: np.ndarray,
    folded: np.ndarray,
    folded_winner: np.ndarray,
    embedding: np.ndarray,
    rows: np.ndarray,
    search: SmartSearch,
    words: Sequence[str] = WORDS,
) -> list[np.ndarray]:
    """Per word the points Immich finds for it, best first. Raises :class:`Unavailable`.

    ``ids`` are the points' asset ids and ``embedding[rows]`` their embeddings; a hit on a folded copy counts for the
    point that carries it. Photos that are not on the map (a partner's, or left out by "Sources") are dropped.
    """
    n = int(ids.shape[0])
    size = min(MAX_HITS, max(MIN_HITS, n // 20))
    order = np.lexsort(tuple(ids[:, k] for k in range(15, -1, -1)))  # so a changed date alone asks nothing
    mark = _fingerprint(ids[order], embedding, rows[order], words, size)
    path = Path(data) / "state" / FILE
    kept = _load(path, mark, len(words), n)
    if kept is not None:
        log.info("names: the words were asked before for these photos; nothing sent to Immich")
        return [order[h] for h in kept]

    started = time.monotonic()
    found = search.ask(words, size)
    log.info("names: asked Immich %d words in %.1f s, %d at a time", len(words), time.monotonic() - started, REQUESTS)
    point = {row.tobytes(): i for i, row in enumerate(ids)}
    point |= {row.tobytes(): int(w) for row, w in zip(folded, folded_winner, strict=True)}
    hits = []
    for answer in found:
        points = dict.fromkeys(point[a] for a in answer if a in point)  # a copy and its winner count once
        hits.append(np.fromiter(points, np.int64, len(points)))
    if not any(h.size for h in hits):
        raise Unavailable("Immich found none of these photos: is the API key of the same account?")
    rank = np.empty(n, np.int64)
    rank[order] = np.arange(n)
    try:
        _save(path, mark, [rank[h] for h in hits])
    except OSError as exc:
        log.warning("names: the results of the words could not be kept (%s)", type(exc).__name__)
    return hits


def _fingerprint(ids: np.ndarray, embedding: np.ndarray, rows: np.ndarray, words: Sequence[str], size: int) -> str:
    h = hashlib.sha256(json.dumps([_VERSION, size, list(words)]).encode())
    h.update(np.ascontiguousarray(ids).data)
    for start in range(0, rows.size, 4096):  # in pieces: avoids copying the whole embedding matrix at once
        h.update(embedding[rows[start : start + 4096]].data)
    return h.hexdigest()


def _load(path: Path, mark: str, words: int, n: int) -> list[np.ndarray] | None:
    try:
        with np.load(path, allow_pickle=False) as f:
            if str(f["mark"]) != mark:
                return None
            ends, flat = f["ends"].astype(np.int64), f["hits"].astype(np.int64)
    except Exception:  # missing, cut off or not ours: ask again
        return None
    if ends.shape != (words,) or flat.ndim != 1 or (flat.size and int(flat.max()) >= n) or ends[-1] != flat.size:
        return None
    return np.split(flat, ends[:-1])


def _save(path: Path, mark: str, hits: Sequence[np.ndarray]) -> None:
    ends = np.cumsum([h.size for h in hits])
    _replace(path, lambda f: np.savez(f, mark=mark, ends=ends, hits=np.concatenate(hits).astype(np.uint32)))


def _replace(path: Path, write: Callable[[IO[bytes]], object]) -> None:
    """Replace ``path`` atomically with what ``write`` writes. Only the builder's user may read it: nobody else needs
    to, and it says something about the photos."""
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.unlink(missing_ok=True)  # one that a crash left keeps its own mode
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600), "wb") as f:
        write(f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


# ---------------------------------------------------------------------------------------------------------------------
# How each constellation got its name
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class Methods:
    """``<data>/state/names.json``: ``{"format": 1, "methods": {"12": "words"}, "unasked": [14]}``.

    ``unasked`` are the constellations with facts, or without a name, because the words could not be asked. The file is
    a help and not a source: without it only those stay as they are.
    """

    methods: dict[int, str] = field(default_factory=dict)  #: id → "captions", "words" or "facts"
    unasked: set[int] = field(default_factory=set)

    @classmethod
    def load(cls, data: Path) -> Methods:
        try:
            doc = json.loads((Path(data) / "state" / METHODS_FILE).read_bytes())
            if doc["format"] != 1:
                return cls()
            return cls({int(c): str(m) for c, m in doc["methods"].items()}, {int(c) for c in doc["unasked"]})
        except Exception:  # missing or damaged, in whatever way: no reason to stop a build
            return cls()

    def save(self, data: Path) -> None:
        """After the snapshot is published, so this never raises."""
        doc = {
            "format": 1,
            "methods": {str(c): self.methods[c] for c in sorted(self.methods)},
            "unasked": sorted(self.unasked),
        }
        text = json.dumps(doc, indent=2) + "\n"
        try:
            _replace(Path(data) / "state" / METHODS_FILE, lambda f: f.write(text.encode()))
        except OSError as exc:
            log.warning("names: how each was found could not be saved (%s)", type(exc).__name__)

    def follow(self, present: Sequence[int], predecessors: Mapping[int, Sequence[int]]) -> Methods:
        """For the constellations of this build. A new id that took over the name of an old one (ADR 0007) also takes
        how it was found."""
        out = Methods()
        for c in present:
            known = next((k for k in (c, *predecessors.get(c, ())) if k in self.methods or k in self.unasked), None)
            if known is None:
                continue
            if known in self.methods:
                out.methods[c] = self.methods[known]
            if known in self.unasked:
                out.unasked.add(c)
        return out

    def named(self, method: str, ids: Iterable[int]) -> None:
        self.methods |= dict.fromkeys(ids, method)

    def of(self, c: int) -> str | None:
        return self.methods.get(c)


# ---------------------------------------------------------------------------------------------------------------------
# Which word fits
# ---------------------------------------------------------------------------------------------------------------------


def best_words(
    hits: Sequence[np.ndarray], constellation: np.ndarray, wanted: Sequence[int], words: Sequence[str] = WORDS
) -> dict[int, list[tuple[float, str]]]:
    """Per constellation the words that fit, best first, each with its score. An empty list: no word fits.

    Photos without a constellation are left out of the count: a lonely beach photo is no reason to doubt "Beach".
    """
    labels = np.asarray(constellation, dtype=np.int64)
    member = labels > 0
    total = int(member.sum())
    size = {int(c): int((labels == c).sum()) for c in wanted}
    ranked = [labels[h][member[h]] for h in hits]
    out: dict[int, list[tuple[float, str]]] = {}
    for c, s in size.items():
        scored = []
        for word, found in zip(words, ranked, strict=True):
            if found.size < min(s, MIN_FOUND):
                continue
            k = min(s, found.size)
            mine = found[:k] == c
            share = float(mine.mean())
            if share < MIN_SHARE or not _beats_chance(share, s / total):
                continue
            # The average precision: of two words with the same share, the one that has its photos first is better.
            score = float((mine * np.cumsum(mine) / np.arange(1, k + 1)).sum() / k)
            scored.append((score, word))
        out[c] = sorted(scored, key=lambda x: (-x[0], x[1]))
    return out


def _beats_chance(share: float, chance: float) -> bool:
    return share * (1 - chance) >= MIN_ODDS * chance * (1 - share) if chance < 1 else False

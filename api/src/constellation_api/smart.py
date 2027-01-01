"""Search by meaning through Immich's own API (docs/specs/api.md §10.4, ADR 0012): ``POST /api/search/smart``.

**The only request of the API to the Immich server that is not a GET.** It is a read: Immich computes the vector of the
text, with whatever model it is set to, and answers with the nearest photos. :data:`ALLOWED` is checked for every
request that leaves this client, so nothing else can be sent from here. The key needs the permission ``asset.read``.

What comes back is only a list of ids, best first. Whose photos they are, and whether this app may show them, is decided
by :class:`constellation_api.search.Finder`: Immich also finds the photos of partners.

The text is in the body, never in a URL. Logs carry a status or the type of an error, never the text, an id, the address
or the key.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import TYPE_CHECKING

import httpx
from starlette.concurrency import run_in_threadpool

from constellation_api.errors import ApiError

if TYPE_CHECKING:
    from constellation_api.search import LockCheck

log = logging.getLogger(__name__)

SEARCH = "/api/search/smart"
#: What may be sent from this module (AGENTS.md, Limits).
ALLOWED = frozenset({("POST", SEARCH)})

#: For one request. The first search after a while waits until Immich has loaded its text model, often on the processor.
TIMEOUT_S = 30.0
CONNECT_TIMEOUT_S = 5.0
#: Requests at a time, and how long one waits for its turn.
REQUESTS = 2
TURN_WAIT_S = 20.0
#: Immich's own limit for one page.
MAX_SIZE = 1000
#: A thousand photos are about 1 MB.
MAX_ANSWER_BYTES = 16 * 1024 * 1024
#: Immich's server (Node) closes a connection that was idle for 5 s. Dropped earlier, none closes under a request.
KEEP_ALIVE_S = 3.0
#: What Immich says in its 400 when an administrator has switched smart search or machine learning off.
_SWITCHED_OFF = b"Smart search is not enabled"


class NotAllowed(RuntimeError):
    """A request that this client may not send. A bug here, never an answer of Immich."""


class SmartSearch:
    """Immich's smart search, for one API key."""

    def __init__(self, url: str, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._prefix = httpx.URL(url).path.rstrip("/")
        # No redirects: the key and the text go to this address only. No proxy or netrc from the environment.
        self._client = httpx.AsyncClient(
            base_url=url,
            headers={"x-api-key": api_key},
            timeout=httpx.Timeout(TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
            limits=httpx.Limits(keepalive_expiry=KEEP_ALIVE_S),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            event_hooks={"request": [self._check]},
        )
        self._turns = asyncio.Semaphore(REQUESTS)

    async def close(self) -> None:
        await self._client.aclose()

    async def _check(self, request: httpx.Request) -> None:
        """Runs for every request right before it leaves, whoever made it."""
        if (request.method, request.url.path.removeprefix(self._prefix)) not in ALLOWED:
            raise NotAllowed(f"{request.method} to this path is not allowed here")

    async def ask(self, text: str, language: str, size: int, page: int, lock: LockCheck) -> tuple[list[bytes], bool]:
        """The ids (16 bytes each) of one page of the photos that fit ``text``, best first, and whether there are more.

        Raises ``busy``, ``search_paused``, ``model_timeout``, ``model_unavailable``, ``immich_unavailable``,
        ``search_not_allowed`` and ``search_switched_off``."""
        try:
            await asyncio.wait_for(self._turns.acquire(), TURN_WAIT_S)
        except TimeoutError:
            raise ApiError("busy") from None
        try:
            lock.check_now()  # Immich may load its model for this, so a pause counts here too
            # httpx's timeout is per read; this one is for the whole answer.
            async with asyncio.timeout(TIMEOUT_S):
                status, body = await self._send(text, language, size, page)
        except httpx.ConnectTimeout:
            log.warning("search: immich did not answer: ConnectTimeout")
            raise ApiError("immich_unavailable") from None
        except (httpx.TimeoutException, TimeoutError) as exc:
            log.warning("search: immich timed out: %s", type(exc).__name__)
            raise ApiError("model_timeout") from None
        except httpx.HTTPError as exc:
            log.warning("search: immich did not answer: %s", type(exc).__name__)
            raise ApiError("immich_unavailable") from None
        finally:
            self._turns.release()
        if status != 200:
            raise _refusal(status, body)
        found = await run_in_threadpool(_page, body)
        if found is None:
            log.error("search: immich's answer is not one of its search: check STARLIGHTBOX_IMMICH_URL")
            raise ApiError("immich_unavailable")
        return found

    async def _send(self, text: str, language: str, size: int, page: int) -> tuple[int, bytes]:
        # `timeline`: without it Immich also finds the archive and the hidden video parts of live photos. These are the
        # older, flat fields; v3.3.4 to v4.0.1 take them. The language matters only to models that ask for one.
        fields = {"query": text, "language": language, "visibility": "timeline", "size": size, "page": page}
        async with self._client.stream("POST", SEARCH, json=fields) as answer:
            body = bytearray()
            async for chunk in answer.aiter_bytes():
                body += chunk
                if len(body) > MAX_ANSWER_BYTES:
                    break
        return answer.status_code, bytes(body)


def _refusal(status: int, body: bytes) -> ApiError:
    """What an answer that is not a 200 means for the person who searches."""
    if status in (401, 403):
        log.error("search: immich refused the API key (status %d): it needs the permission asset.read", status)
        return ApiError("search_not_allowed")
    if status == 400 and _SWITCHED_OFF in body:
        log.error("search: smart search is switched off in immich's machine learning settings")
        return ApiError("search_switched_off")
    if status == 429:
        log.warning("search: immich answered 429")
        return ApiError("busy")
    if status == 500:
        # Immich's answer when none of its machine learning servers gave a vector.
        log.warning("search: immich answered 500: does its machine learning run?")
        return ApiError("model_unavailable")
    if status > 500:
        log.warning("search: immich answered %d", status)
    else:
        log.error("search: immich answered %d: check STARLIGHTBOX_IMMICH_URL and the version of Immich", status)
    return ApiError("immich_unavailable")


def _page(body: bytes) -> tuple[list[bytes], bool] | None:
    """The ids and "there are more" of Immich's ``{"assets": {"items": [{"id"}], "nextPage"}}``, or None."""
    if len(body) > MAX_ANSWER_BYTES:
        return None
    try:
        assets = json.loads(body)["assets"]
        return [uuid.UUID(item["id"]).bytes for item in assets["items"]], assets.get("nextPage") is not None
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None

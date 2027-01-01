"""Videos from Immich (docs/specs/api.md §14): ``GET /api/assets/{uuid}/video/playback``, passed on while it arrives.

Nothing is kept: a chunk is read from Immich only when the browser has taken the one before it, so a film of any length
costs this process a few hundred kB. The limit on parallel streams is this module's own; the thumbnails
(:mod:`constellation_api.thumbs`) have theirs, so neither can hold up the other.

The caller has already checked that the asset is a video in a served snapshot. Logs carry a status or an error type
only: the HTTP client's own messages hold the URL, and that holds the asset's UUID.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager

import httpx
from constellation_core.snapshot import FLAG_VIDEO, load_manifest, read_file, read_sections
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from constellation_api.errors import ApiError
from constellation_api.store import Version

log = logging.getLogger(__name__)

#: One person watches one video; the rest is for the moment in which a seek opens a request before the old one is gone.
MAX_STREAMS = 4
SLOT_WAIT_S = 15.0
#: Immich sends nothing for this long: it is gone. There is no limit on the whole answer, a long video takes long.
IMMICH_STALL_S = 30.0
#: The browser takes nothing for this long: usually a paused video with a full buffer. The player asks for the rest
#: with a new Range request once it needs it.
BROWSER_STALL_S = 60.0

#: One range, which is what players ask. A server may ignore any other Range (RFC 9110 §14.2) and answer the whole
#: file; that also rules out a multipart answer.
_RANGE = re.compile(r"bytes=(?:[0-9]{1,18}-[0-9]{0,18}|-[0-9]{1,18})")
#: An entity tag or a date (RFC 9110 §13.1.5).
_IF_RANGE = re.compile(r'(?:W/)?"[!#-~]{0,200}"|[A-Za-z0-9,: ]{1,40}')
_VIDEO_TYPE = re.compile(r"video/[a-z0-9.+-]{1,60}")
#: What goes from Immich to the browser, next to the checked Content-Type. Everything else stays here.
_PASSED_ON = ("Content-Length", "Content-Range", "ETag", "Last-Modified")
#: Not kept by the browser either: the URL has no version, and Immich can replace the file by a new transcode.
_NO_STORE = {"Cache-Control": "no-store"}


class VideoIds:
    """The assets of the served versions that are videos. ``follow()`` runs after each refresh of the snapshot store, in
    the same thread; a request only looks up."""

    def __init__(self) -> None:
        self._known: dict[str, frozenset[bytes]] = {}

    def follow(self, versions: Iterable[Version]) -> None:
        """Never raises: a version that cannot be read costs its videos until the next refresh, not the poll loop."""
        known = {}
        for version in versions:
            ids = self._known.get(version.name)
            if ids is None:
                try:
                    ids = _videos_of(version)
                except Exception as exc:
                    log.warning("the videos of version %s cannot be read: %s", version.name, type(exc).__name__)
                    continue
            known[version.name] = ids
        self._known = known

    def __contains__(self, uuid: str) -> bool:
        raw = bytes.fromhex(uuid.replace("-", ""))
        return any(raw in ids for ids in self._known.values())


def _videos_of(version: Version) -> frozenset[bytes]:
    manifest = load_manifest(version.folder)
    points = read_sections(read_file(version.folder, manifest, "points.bin"), manifest["files"]["points.bin"])
    return frozenset(version.ids[16 * i : 16 * i + 16] for i, f in enumerate(points["flags"]) if f & FLAG_VIDEO)


class Videos:
    """The Immich server, for one request: ``GET /api/assets/{uuid}/video/playback``."""

    def __init__(self, url: str, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        # No redirects: the key must not travel to another address. No proxies or netrc from the environment. No
        # compression: the byte positions of a range are those of the file.
        self._client = httpx.AsyncClient(
            base_url=url,
            headers={"x-api-key": api_key, "Accept-Encoding": "identity"},
            timeout=IMMICH_STALL_S,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._slots = asyncio.Semaphore(MAX_STREAMS)

    async def close(self) -> None:
        await self._client.aclose()

    def answer(self, request: Request, uuid: str, allowed: Callable[[], bool] | None = None) -> VideoResponse:
        return VideoResponse(self, uuid, _range_headers(request), allowed)

    @asynccontextmanager
    async def open(self, uuid: str, headers: dict[str, str]) -> AsyncIterator[httpx.Response]:
        """Immich's answer once its headers are in and checked, with a slot; leaving gives the slot and the connection
        back, however the block ends. Raises :class:`ApiError`."""
        try:
            await asyncio.wait_for(self._slots.acquire(), SLOT_WAIT_S)
        except TimeoutError:
            raise ApiError("busy") from None
        try:
            request = self._client.build_request("GET", f"/api/assets/{uuid}/video/playback", headers=headers)
            try:
                async with asyncio.timeout(IMMICH_STALL_S):
                    answer = await self._client.send(request, stream=True)
            except (httpx.HTTPError, TimeoutError) as exc:
                log.warning("immich did not answer: %s", type(exc).__name__)
                raise ApiError("immich_unavailable") from None
            try:
                _check(answer, ranged="Range" in headers)
                yield answer
            finally:
                await answer.aclose()
        finally:
            self._slots.release()


def _range_headers(request: Request) -> dict[str, str]:
    """The only headers of the browser that Immich gets."""
    wanted = request.headers.get("range", "").strip()
    if not _RANGE.fullmatch(wanted):
        return {}
    condition = request.headers.get("if-range")
    if condition is None:
        return {"Range": wanted}
    # Without the condition the range could belong to another file than the part the browser has: then the whole file.
    return {"Range": wanted, "If-Range": condition} if _IF_RANGE.fullmatch(condition) else {}


def _check(answer: httpx.Response, ranged: bool) -> None:
    status = answer.status_code
    if status == 416 and ranged:
        return
    # 400 is how Immich's access check answers for an asset that is gone.
    if status in (400, 404):
        raise ApiError("asset_gone")
    usable = (
        (status == 200 or (status == 206 and ranged and "content-range" in answer.headers))
        and _VIDEO_TYPE.fullmatch(_media_type(answer))
        and answer.headers.get("content-encoding", "identity") == "identity"
    )
    if usable:
        return
    if status in (401, 403):
        log.error("immich answered %d: check the API key and its asset.view permission", status)
    else:
        log.warning("immich answered %d without a usable video", status)
    raise ApiError("immich_unavailable")


def _media_type(answer: httpx.Response) -> str:
    return answer.headers.get("content-type", "").partition(";")[0].strip().lower()


def _is_latin1(value: str) -> bool:
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def _headers(answer: httpx.Response) -> dict[str, str]:
    if answer.status_code == 416:
        size = answer.headers.get("content-range")
        return {**_NO_STORE, "Content-Length": "0", **({"Content-Range": size} if size and _is_latin1(size) else {})}
    passed_on = {
        name: answer.headers[name] for name in _PASSED_ON if name in answer.headers and _is_latin1(answer.headers[name])
    }
    return {**_NO_STORE, "Accept-Ranges": "bytes", "Content-Type": _media_type(answer), **passed_on}


class VideoResponse(Response):
    """Streams one video. Not Starlette's ``StreamingResponse``: that one starts to watch for a browser that leaves only
    once the headers are out, and leaves a generator that was cut off to the garbage collector, slot and connection
    included. While somebody seeks, most requests end that way."""

    def __init__(
        self, videos: Videos, uuid: str, headers: dict[str, str], allowed: Callable[[], bool] | None = None
    ) -> None:
        super().__init__()
        self._videos = videos
        self._uuid = uuid
        self._ask = headers
        self._allowed = allowed

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        play = asyncio.create_task(self._play(scope["method"] == "HEAD", send))
        gone = asyncio.create_task(_left(receive))
        try:
            await asyncio.wait((play, gone), return_when=asyncio.FIRST_COMPLETED)
        finally:
            play.cancel()
            gone.cancel()
            await asyncio.gather(play, gone, return_exceptions=True)
        if not play.cancelled():
            play.result()  # an ApiError from before the first byte becomes its JSON answer

    async def _play(self, head: bool, send: Send) -> None:
        async with self._videos.open(self._uuid, self._ask) as answer:
            if self._allowed is not None and not self._allowed():
                raise ApiError("unknown_asset")
            headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in _headers(answer).items()]
            await send({"type": "http.response.start", "status": answer.status_code, "headers": headers})
            if not head and answer.status_code != 416 and not await _pass_on(answer, send, self._allowed):
                return  # without the last message the server breaks the connection, and the player asks again
        await send({"type": "http.response.body", "body": b"", "more_body": False})


async def _pass_on(answer: httpx.Response, send: Send, allowed: Callable[[], bool] | None) -> bool:
    """Chunk by chunk, as fast as the browser takes them. False when it stopped before the end."""
    chunks = answer.aiter_raw()
    while True:
        try:
            async with asyncio.timeout(IMMICH_STALL_S):
                chunk = await anext(chunks, None)
        except (httpx.HTTPError, TimeoutError) as exc:
            log.warning("immich stopped in the middle of a video: %s", type(exc).__name__)
            return False
        if allowed is not None and not allowed():
            return False  # visibility changed while streaming, so stop before sending another chunk
        if chunk is None:
            return True
        try:
            async with asyncio.timeout(BROWSER_STALL_S):
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
        except TimeoutError:
            log.info("a video stream was closed: the browser took nothing for %.0f s", BROWSER_STALL_S)
            return False


async def _left(receive: Receive) -> None:
    """Returns when the browser has closed the connection."""
    while (await receive())["type"] != "http.disconnect":
        pass

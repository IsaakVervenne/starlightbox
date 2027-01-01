"""Thumbnails and previews from Immich (docs/specs/api.md §9), always with GET, and the disk cache in front of it.
The videos are in :mod:`constellation_api.video`.

The caller has already checked that the asset is in a served snapshot. Logs carry a status or an error type only: the
HTTP client's own messages hold the URL, and that holds the asset's UUID.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import httpx

from constellation_api.errors import ApiError

log = logging.getLogger(__name__)

SIZES = ("thumbnail", "preview")
MAX_FETCHES = 4
TIMEOUT_S = 15.0
#: Immich's previews are well under 1 MB; the cap keeps a wrong answer from filling the memory.
MAX_IMAGE_BYTES = 20 * 1024 * 1024
_SUFFIX = {"image/webp": ".webp", "image/jpeg": ".jpg"}
#: Matches both current (``-e``) and pre-edit cache files so cleanup removes stale entries of either format.
_CACHE_FILE = re.compile(
    r"(?P<uuid>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"-(?P<version>[0-9a-f]{8})-(?:thumbnail|preview)(?P<edited>-e)?\.(?:webp|jpg)"
)

#: A choice in Immich v4 that most browsers cannot show.
_JPEG_XL = "image/jxl"

Image = tuple[bytes, str]  # the bytes and their media type


class _JpegXlPreview(Exception):
    """Immich's preview is a JPEG XL file."""


class Immich:
    """The Immich server, for one request: ``GET /api/assets/{uuid}/thumbnail``."""

    def __init__(self, url: str, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        # No redirects: the key must not travel to another address. No proxies or netrc from the environment.
        self._client = httpx.AsyncClient(
            base_url=url,
            headers={"x-api-key": api_key},
            timeout=TIMEOUT_S,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._slots = asyncio.Semaphore(MAX_FETCHES)

    async def close(self) -> None:
        await self._client.aclose()

    async def image(self, uuid: str, size: str) -> Image:
        try:
            await asyncio.wait_for(self._slots.acquire(), TIMEOUT_S)
        except TimeoutError:
            raise ApiError("busy") from None
        try:
            # httpx's timeout is per read; this one is for the whole answer.
            async with asyncio.timeout(TIMEOUT_S):
                try:
                    return await self._get(uuid, size)
                except _JpegXlPreview:
                    # Immich has no parameter for the format, but it sets the two sizes apart: a small picture is
                    # better than none. `fullsize` is no way out: it can redirect to the original file.
                    return await self._get(uuid, "thumbnail")
        except (httpx.HTTPError, TimeoutError) as exc:
            log.warning("immich did not answer: %s", type(exc).__name__)
            raise ApiError("immich_unavailable") from None
        finally:
            self._slots.release()

    async def _get(self, uuid: str, size: str) -> Image:
        async with self._client.stream(
            "GET", f"/api/assets/{uuid}/thumbnail", params={"size": size, "edited": "true"}
        ) as answer:
            status = answer.status_code
            # 400 is how Immich's access check answers for an asset that is gone.
            if status in (400, 404):
                raise ApiError("asset_gone")
            media_type = answer.headers.get("content-type", "").partition(";")[0].strip().lower()
            if status == 200 and media_type == _JPEG_XL and size == "preview":
                log.info("immich's preview is JPEG XL; asking for the thumbnail instead")
                raise _JpegXlPreview
            if status != 200 or media_type not in _SUFFIX:
                if status in (401, 403):
                    log.error("immich answered %d: check the API key and its asset.view permission", status)
                else:
                    # Immich v4 can make JPEG XL; the type says so, and it is a header, not private data.
                    log.warning(
                        "immich answered %d with %s, not a WebP or JPEG image", status, media_type[:40] or "no type"
                    )
                raise ApiError("immich_unavailable")
            data = bytearray()
            async for chunk in answer.aiter_bytes():
                data += chunk
                if len(data) > MAX_IMAGE_BYTES:
                    break
            if not 1 <= len(data) <= MAX_IMAGE_BYTES:
                log.warning("immich answered an empty or far too large image")
                raise ApiError("immich_unavailable")
            return bytes(data), media_type


class ThumbCache:
    """Images on disk by ``(uuid, size, v)``, least recently used out first. The folder belongs to this process alone;
    the files are readable by its user only, because they are private photos."""

    def __init__(self, folder: Path, max_bytes: int) -> None:
        self._dir = folder
        self._max = max_bytes
        self._lock = threading.Lock()
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        for leftover in folder.glob(".*.tmp"):  # a crash during a write
            leftover.unlink(missing_ok=True)
        files = self._files()
        self._bytes = sum(size for _, size, _ in files)
        self.has_legacy = any((m := _CACHE_FILE.fullmatch(Path(p).name)) and not m["edited"] for _, _, p in files)

    def _files(self) -> list[tuple[float, int, str]]:
        with os.scandir(self._dir) as entries:
            return [
                (s.st_mtime, s.st_size, e.path)
                for e in entries
                if not e.name.endswith(".tmp") and e.is_file() and (s := e.stat())
            ]

    def _name(self, uuid: str, size: str, v: int) -> str:
        # ``-e`` marks entries fetched with edited=true so unedited files cached before this change are not served.
        return f"{uuid}-{v:08x}-{size}-e"

    def get(self, uuid: str, size: str, v: int) -> Image | None:
        for media_type, suffix in _SUFFIX.items():
            path = self._dir / (self._name(uuid, size, v) + suffix)
            with suppress(OSError):
                if data := path.read_bytes():
                    os.utime(path)  # the modification time is the time of last use
                    return data, media_type
        return None

    def put(self, uuid: str, size: str, v: int, image: Image, allowed: Callable[[str], bool] | None = None) -> None:
        """Store an image. A full or broken disk costs the cache, not the answer."""
        data, media_type = image
        try:
            fd, name = tempfile.mkstemp(prefix=".", suffix=".tmp", dir=self._dir)
            tmp = Path(name)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                path = self._dir / (self._name(uuid, size, v) + _SUFFIX[media_type])
                with self._lock:
                    old = path.stat().st_size if path.exists() else 0
                    tmp.replace(path)
                    self._bytes += len(data) - old
                    # A prune can finish during the fetch or fsync. Check after rename so either we remove
                    # the file or a later prune can already see it.
                    if allowed is not None and not allowed(uuid):
                        path.unlink()
                        self._bytes -= len(data)
                    elif self._bytes > self._max:
                        self._evict()
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        except OSError as exc:
            log.warning("the thumbnail cache cannot be written: errno %s", exc.errno)

    def _evict(self) -> None:
        files = sorted(self._files())
        self._bytes = sum(size for _, size, _ in files)
        # A little further than the limit, so a full cache is not listed again for every new image.
        goal = self._max * 0.9
        for _, size, path in files:
            if self._bytes <= goal:
                break
            Path(path).unlink(missing_ok=True)
            self._bytes -= size

    def prune(self, kept: Callable[[set[bytes]], set[tuple[bytes, int]]], unedited: set[bytes] | None = None) -> int:
        """Delete files of assets (or thumbnail versions) that are no longer served, and pre-``edited=true`` files.
        Returns how many were deleted; never raises on an I/O error."""
        entries: list[tuple[str, bytes, int, bool]] = []
        try:
            with os.scandir(self._dir) as scan:
                for entry in scan:
                    m = _CACHE_FILE.fullmatch(entry.name)
                    if not m or not entry.is_file(follow_symlinks=False):
                        continue
                    with suppress(OSError):
                        entries.append(
                            (
                                entry.path,
                                bytes.fromhex(m["uuid"].replace("-", "")),
                                int(m["version"], 16),
                                m["edited"] is not None,
                            )
                        )
        except OSError as exc:
            log.warning("the thumbnail cache cannot be read for cleanup: errno %s", exc.errno)
            return 0
        if not entries:
            return 0
        keep = kept({raw for _, raw, _, _ in entries})
        removed = 0
        for path, raw, version, edited in entries:
            if (raw, version) in keep:
                if edited:
                    continue
                if unedited is not None and raw in unedited:
                    old = Path(path)
                    new = old.with_stem(old.stem + "-e")
                    with suppress(OSError):
                        if not new.exists():
                            old.rename(new)
                            continue
            try:
                with self._lock:
                    size = Path(path).stat(follow_symlinks=False).st_size
                    Path(path).unlink()
                    self._bytes = max(0, self._bytes - size)
            except FileNotFoundError:
                continue
            except OSError as exc:
                log.warning("a file in the thumbnail cache could not be removed: errno %s", exc.errno)
                continue
            removed += 1
        if removed:
            log.info("thumb-cache: removed %d stale file(s)", removed)
        return removed

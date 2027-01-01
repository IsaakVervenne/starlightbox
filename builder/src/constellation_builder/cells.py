"""The cell cache: one 128 px WebP cell per asset, made from Immich's thumbnails (docs/specs/cell-cache.md).

Cells live flat in ``<data>/cells/`` as ``<uuid>-<thumbVersion as 8 lower-case hex digits>.webp``. A new thumbnail
gets a new ``thumbVersion`` (snapshot.md §5) and so a new name, which is how the API never serves a stale cell.

Without a mount the thumbnails come from Immich's API (:mod:`constellation_builder.immich_thumbs`, the ``remote`` of
:func:`fill_cells`); the rest of this module does the same for both. With one, they come from
Immich's upload storage, mounted read-only at ``/data/thumbs/`` in the builder container.
That tree also holds ``backups/`` with full database dumps, and the paths come from Immich's database, so they are
untrusted data. The rules:

- :func:`mount_path` maps a path by exact string prefix and rejects ``..`` components, NUL, CR and LF, then checks the
  prefix again after ``normpath``;
- :func:`read_thumb` opens with ``O_NOFOLLOW`` and accepts only a regular file, judged by ``fstat`` on the descriptor
  it reads from: there is no separate check before the read that a swap could race;
- nothing here lists, walks, globs or stats the thumbs mount. The only folder this module lists is its own cache.

:func:`fill_cells` reads with 8 threads and makes each cell in the same task, so reads and cell making
overlap. It is resumable: a cell already on disk for the asset's current ``thumbVersion`` is not read again, and a
``should_stop()`` callback, checked between files, ends a fill early (the builder command wires it to the GPU lock
and ``MemAvailable``). Logs carry counts only, never an id or a path.
"""

from __future__ import annotations

import errno
import io
import logging
import os
import re
import secrets
import stat
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, Protocol

from constellation_core.snapshot import check_manifest, load_manifest, read_file, read_sections, uuid_text
from PIL import Image

log = logging.getLogger(__name__)

CELL_PX = 128  #: long side of a cell (api.md §12 point 5)
WEBP_QUALITY = 80  #: api.md §12 point 5
WEBP_METHOD = 4  #: Pillow's default
MAX_CELL_BYTES = 64 * 1024  #: api.md §8: a larger cell is never written
#: Bytes read from one thumbnail at most. Immich's thumbnails are typically small; a very wide
#: panorama is larger, but nothing legitimate comes near 1 MiB.
MAX_THUMB_BYTES = 1024 * 1024
#: Pixels a thumbnail may declare before it is decoded: a 1 MiB WebP can claim a huge canvas (a decompression bomb),
#: and 8 threads decode at once. Immich's are 250 px on the short side, so this leaves a 1:64 panorama room.
MAX_THUMB_PIXELS = 4_000_000
READ_THREADS = 8  #: parallel reads overlap network storage latency without saturating the mount
THUMB_FORMATS = ("WEBP", "JPEG")  #: what Immich writes; Pillow tries no other decoder on these bytes

IMMICH_THUMBS = "/data/thumbs/"  #: the prefix of ``asset_file.path`` inside Immich
THUMBS_ROOT = "/data/thumbs/"  #: where the builder container mounts the share's ``thumbs/``, read-only

#: How a JPEG XL file starts: the bare codestream, or the container. Immich v4 can write its thumbnails that way.
JPEG_XL_MAGIC = (b"\xff\x0a", b"\x00\x00\x00\x0cJXL \r\n\x87\n")

MAX_THUMB_VERSION = 0xFFFF_FFFF

_UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
#: A cell's file name. ``00000000`` cannot be a version (0 means "no thumbnail row"), so it never matches.
CELL_NAME = re.compile(rf"(?P<uuid>{_UUID})-(?P<version>(?!00000000)[0-9a-f]{{8}})\.webp")
#: A cell being written: hidden, so it never matches :data:`CELL_NAME`, and removed by the next fill or cleanup.
TMP_NAME = re.compile(rf"\.{_UUID}-[0-9a-f]{{8}}\.webp\.[0-9a-f]{{16}}\.tmp")

# Why a fill could not make a cell. Each is counted, never retried within the run; the next run tries again.
UNSAFE_PATH = "unsafe_path"  #: the path fails :func:`mount_path`
NOT_REGULAR = "not_regular"  #: a symlink, a directory, a FIFO, a device …
READ_ERROR = "read_error"  #: missing, no permission, an I/O error; over the API: Immich has no such picture for us
THUMB_TOO_LARGE = "thumb_too_large"  #: more than ``max_thumb_bytes``
DECODE_ERROR = "decode_error"  #: not a WebP or JPEG Pillow can decode, or more than MAX_THUMB_PIXELS
TOO_LARGE = "too_large"  #: the cell is over ``max_cell_bytes``; not written
REASONS = (UNSAFE_PATH, NOT_REGULAR, READ_ERROR, THUMB_TOO_LARGE, DECODE_ERROR, TOO_LARGE)

# O_NONBLOCK: opening a FIFO for reading would otherwise wait for a writer forever. It changes nothing for a regular
# file. O_NOCTTY: a terminal device must not become the builder's controlling terminal.
_OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOCTTY
_WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


class CellError(Exception):
    """One thumbnail could not become a cell. ``reason`` is one of :data:`REASONS`; there is never a path in it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SourceStopped(Exception):
    """The remote source cannot give any more thumbnails now. The fill stops and the next run goes on. ``reason`` is
    safe to log; ``None`` after :meth:`RemoteThumbs.interrupt`."""

    def __init__(self, reason: str | None = None) -> None:
        super().__init__(reason or "interrupted")
        self.reason = reason


class RemoteThumbs(Protocol):
    """Thumbnails that come over the network. Its methods are called from ``threads`` threads at once."""

    threads: int

    def fetch(self, uuid: str, max_bytes: int) -> bytes:
        """One thumbnail; raises :class:`CellError` or :class:`SourceStopped`. It may wait for minutes."""
        ...

    def interrupt(self) -> None:
        """End every wait in :meth:`fetch` now."""
        ...


class CellSource(NamedTuple):
    """One asset that should have a cell: its UUID, its ``thumbVersion`` (≥ 1) and its thumbnail row's ``path``."""

    uuid: str
    thumb_version: int
    thumb_path: str


@dataclass
class FillReport:
    """What one :func:`fill_cells` did. Counts only, so it can be logged as it is."""

    wanted: int = 0  #: distinct cells asked for
    present: int = 0  #: already in the cache for that ``thumbVersion``: not read
    read: int = 0  #: thumbnails read to the end
    written: int = 0  #: new cells
    replaced: int = 0  #: older cells of the same asset removed (a new thumbnail, or a crash between write and remove)
    failed: Counter[str] = field(default_factory=Counter)  #: per reason of :data:`REASONS`
    jpeg_xl: int = 0  #: how many of the ``decode_error`` failures are JPEG XL thumbnails
    stopped: bool = False  #: ``should_stop()`` or the remote source ended the fill early
    stop_reason: str | None = None  #: why the remote source did, safe to log

    @property
    def remaining(self) -> int:
        """Cells not tried in this fill, because it stopped early."""
        return self.wanted - self.present - self.written - sum(self.failed.values())


# --- names ----------------------------------------------------------------------------------------------------------


def cell_name(uuid: str, thumb_version: int) -> str:
    """``<uuid>-<thumbVersion as 8 lower-case hex digits>.webp``; the API derives the same name (cell-cache.md §2)."""
    if not isinstance(uuid, str) or not re.fullmatch(_UUID, uuid):
        raise ValueError("uuid is not a canonical lower-case UUID")
    if isinstance(thumb_version, bool) or not isinstance(thumb_version, int):
        raise ValueError("thumbVersion is not an integer")
    if not 1 <= thumb_version <= MAX_THUMB_VERSION:
        raise ValueError("thumbVersion is outside 1 … 2^32 - 1 (0 means no thumbnail: no cell)")
    return f"{uuid}-{thumb_version:08x}.webp"


# --- reading a thumbnail ----------------------------------------------------------------------------------------------


def _check_dir_prefix(name: str, value: str) -> None:
    if not value.startswith("/") or not value.endswith("/") or os.path.normpath(value) + "/" != value:
        raise ValueError(f"{name} must be a normalised absolute folder ending in '/'")


def mount_path(immich_path: object, *, prefix: str = IMMICH_THUMBS, root: str = THUMBS_ROOT) -> str | None:
    """The path to open for a thumbnail path from Immich's database, or ``None`` when it must not be read.

    Only the string is looked at; the file system is not touched.
    """
    _check_dir_prefix("prefix", prefix)
    _check_dir_prefix("root", root)
    if not isinstance(immich_path, str) or not immich_path:
        return None
    if "\x00" in immich_path or "\r" in immich_path or "\n" in immich_path:
        return None
    # The trailing "/" of the prefix is what turns away "/data/thumbsX/…".
    if not immich_path.startswith(prefix):
        return None
    rest = immich_path[len(prefix) :]
    if ".." in rest.split("/"):
        return None
    # String concatenation, not os.path.join: an absolute rest must not replace the root.
    mapped = os.path.normpath(root + rest)
    # Again after normpath, which also turns away the root itself ("" or ".").
    if not mapped.startswith(root):
        return None
    return mapped


def read_thumb(path: str, max_bytes: int = MAX_THUMB_BYTES) -> bytes:
    """The bytes of the regular file at ``path``; :class:`CellError` for anything else. Reads at most ``max_bytes``.

    ``O_NOFOLLOW`` refuses a symlink as the last component, and ``fstat`` on the open descriptor refuses everything
    that is not a regular file before a byte is read. Symlinks in the folders above are followed; only ``thumbs/`` is
    mounted, so they cannot reach ``backups/`` (cell-cache.md §4).
    """
    try:
        fd = os.open(path, _OPEN_FLAGS)
    except OSError as exc:
        # ELOOP is O_NOFOLLOW meeting a symlink; ENXIO a socket or a FIFO's device cousin.
        reason = NOT_REGULAR if exc.errno in (errno.ELOOP, errno.ENXIO) else READ_ERROR
        raise CellError(reason) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise CellError(NOT_REGULAR)
        buf = bytearray()
        while len(buf) <= max_bytes:
            chunk = os.read(fd, max_bytes + 1 - len(buf))
            if not chunk:
                break
            buf += chunk
    except OSError:
        raise CellError(READ_ERROR) from None
    finally:
        os.close(fd)
    if len(buf) > max_bytes:
        raise CellError(THUMB_TOO_LARGE)
    return bytes(buf)


# --- making a cell ----------------------------------------------------------------------------------------------------


def cell_size(width: int, height: int) -> tuple[int, int]:
    """CELL_PX on the long side, the short side rounded so the aspect ratio stays within one pixel."""
    long_side = max(width, height)
    w = max(1, round(width * CELL_PX / long_side))
    h = max(1, round(height * CELL_PX / long_side))
    return w, h


def _webp_size(data: bytes) -> tuple[int, int] | None:
    """The canvas size a WebP declares in its first chunk, or ``None`` when that chunk is not one Immich writes.

    Pillow's WebP plugin creates libwebp's decoder, which allocates the whole canvas, inside ``Image.open``, so the
    pixel cap has to be checked on the header before Pillow sees the bytes. JPEG needs no such step: its plugin only
    parses markers on open.
    """
    chunk = data[12:16]
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X" and len(data) >= 30:
        return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
    return None


def make_cell(data: bytes) -> bytes:
    """Decode a thumbnail, resize it to CELL_PX on the long side (aspect kept) and encode it as WebP quality 80."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        size = _webp_size(data)
        if size is None or size[0] * size[1] > MAX_THUMB_PIXELS:
            raise CellError(DECODE_ERROR)
    try:
        with Image.open(io.BytesIO(data), formats=THUMB_FORMATS) as im:
            width, height = im.size
            if width < 1 or height < 1 or width * height > MAX_THUMB_PIXELS:
                raise CellError(DECODE_ERROR)
            im.load()
            img = im if im.mode in ("RGB", "RGBA") else im.convert("RGBA" if im.has_transparency_data else "RGB")
            # reducing_gap as Image.thumbnail uses it.
            cell = img.resize(cell_size(width, height), Image.Resampling.LANCZOS, reducing_gap=2.0)
        buf = io.BytesIO()
        cell.save(buf, "WEBP", quality=WEBP_QUALITY, method=WEBP_METHOD)
    except CellError:
        raise
    except Exception:  # Pillow raises many types for a broken file; a bad thumbnail is a count, not a crash
        raise CellError(DECODE_ERROR) from None
    return buf.getvalue()


# --- the cache folder (the only folder this module lists) -------------------------------------------------------------


def _write_atomic(cells_dir: Path, name: str, data: bytes) -> None:
    """Write ``cells_dir/name`` through a hidden temporary name and a rename, mode 0644."""
    tmp = cells_dir / f".{name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, _WRITE_FLAGS, 0o644)
    try:
        try:
            os.fchmod(fd, 0o644)  # the umask must not make a cell unreadable for the API
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)
        tmp.rename(cells_dir / name)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _fsync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _scan_cache(cells_dir: Path) -> dict[str, set[str]]:
    """The cells in the cache by asset UUID. Removes temporary files that a crashed run left behind."""
    by_uuid: dict[str, set[str]] = {}
    with os.scandir(cells_dir) as entries:
        for entry in entries:
            if TMP_NAME.fullmatch(entry.name):
                try:
                    Path(entry.path).unlink(missing_ok=True)
                except OSError as exc:
                    raise _without_path(exc) from None
            elif (m := CELL_NAME.fullmatch(entry.name)) and entry.is_file(follow_symlinks=False):
                by_uuid.setdefault(m["uuid"], set()).add(entry.name)
    return by_uuid


def _prepare_cells_dir(cells_dir: Path | str, root: str) -> Path:
    cells_dir = Path(cells_dir).resolve()
    # A string check on the root's side: resolving the root would stat the thumbs mount.
    if (str(cells_dir) + "/").startswith(root):
        raise ValueError("the cell cache must not be inside the thumbs mount")
    cells_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    return cells_dir


# --- filling --------------------------------------------------------------------------------------------------------


#: How often a fill over the network looks at ``should_stop()`` while it waits, and how often it logs how far it is.
POLL_S = 1.0
PROGRESS_S = 300.0
#: This many pictures refused, and never one received or in the cache: the address or the key is wrong, not the photos.
ALL_REFUSED = 200
_ALL_REFUSED_REASON = (
    "Immich gave none of the first %d pictures: check STARLIGHTBOX_IMMICH_URL, and that the API key belongs to the "
    "account with these photos"
)
#: The same for a mount, where trying them all takes seconds. Without this the fill would count as finished, and the
#: next run would not try again until something changes in Immich.
_NONE_READ_REASON = "none of the %d pictures can be read: is Immich's thumbs folder mounted, and may this user read it?"


def _never() -> bool:
    return False


class _Outcome(NamedTuple):
    read: bool
    result: str  # "written", "stopped" or a reason
    replaced: int
    jpeg_xl: bool = False
    stop_reason: str | None = None


def fill_cells(
    sources: Iterable[CellSource],
    cells_dir: Path | str,
    *,
    should_stop: Callable[[], bool] = _never,
    threads: int = READ_THREADS,
    prefix: str = IMMICH_THUMBS,
    root: str = THUMBS_ROOT,
    max_cell_bytes: int = MAX_CELL_BYTES,
    max_thumb_bytes: int = MAX_THUMB_BYTES,
    remote: RemoteThumbs | None = None,
) -> FillReport:
    """Make the missing cells of ``sources`` in ``cells_dir``. Resumable; see the module docstring.

    ``should_stop`` is called in this thread before each file is handed to a worker; once it returns true no new file
    starts, the files already being read finish, and the report says ``stopped``. A failure is counted per reason in
    ``report.failed``. An error writing to the cache itself (a full disk) is not a per-file failure and is raised.

    With ``remote`` the thumbnails come from there, with its number of threads, and ``threads``, ``prefix`` and
    ``root`` are not used to read. ``should_stop`` is then also called while the workers wait.
    """
    if threads < 1:
        raise ValueError("threads must be at least 1")
    _check_dir_prefix("prefix", prefix)
    _check_dir_prefix("root", root)
    cells_dir = _prepare_cells_dir(cells_dir, root)
    cached = _scan_cache(cells_dir)
    report = FillReport()

    todo: list[tuple[CellSource, str]] = []
    versions: dict[str, int] = {}
    for src in sources:
        name = cell_name(src.uuid, src.thumb_version)
        if src.uuid in versions:
            if versions[src.uuid] != src.thumb_version:
                raise ValueError("one asset with two thumbVersions in one fill")
            continue  # the same cell twice: once is enough
        versions[src.uuid] = src.thumb_version
        report.wanted += 1
        have = cached.get(src.uuid, set())
        if name in have:
            report.present += 1
            try:
                report.replaced += _remove_others(cells_dir, have, name)
            except OSError as exc:
                raise _without_path(exc) from None
        else:
            todo.append((src, name))

    def read(src: CellSource) -> bytes:
        if remote is not None:
            return remote.fetch(src.uuid, max_thumb_bytes)
        path = mount_path(src.thumb_path, prefix=prefix, root=root)
        if path is None:
            raise CellError(UNSAFE_PATH)
        return read_thumb(path, max_thumb_bytes)

    def work(src: CellSource, name: str) -> _Outcome:
        try:
            data = read(src)
        except CellError as exc:
            return _Outcome(False, exc.reason, 0)
        except SourceStopped as exc:
            return _Outcome(False, "stopped", 0, stop_reason=exc.reason)
        try:
            cell = make_cell(data)
        except CellError as exc:
            return _Outcome(True, exc.reason, 0, data.startswith(JPEG_XL_MAGIC))
        if len(cell) > max_cell_bytes:
            return _Outcome(True, TOO_LARGE, 0)
        try:
            _write_atomic(cells_dir, name, cell)
            return _Outcome(True, "written", _remove_others(cells_dir, cached.get(src.uuid, set()), name))
        except OSError as exc:
            raise _without_path(exc) from None

    def tally(done: Iterable[Future[_Outcome]]) -> None:
        for fut in done:
            out = fut.result()  # re-raises a write error of the cache itself
            report.read += out.read
            report.replaced += out.replaced
            report.jpeg_xl += out.jpeg_xl
            if out.result == "written":
                report.written += 1
            elif out.result == "stopped":
                stop(out.stop_reason)
            else:
                report.failed[out.result] += 1
        refused = report.failed[READ_ERROR]
        if remote is not None and not (report.read or report.present) and refused >= min(ALL_REFUSED, len(todo)) > 0:
            stop(_ALL_REFUSED_REASON % refused)

    def stop(reason: str | None = None) -> None:
        report.stopped = True
        report.stop_reason = report.stop_reason or reason
        if remote is not None:
            remote.interrupt()

    began = said = time.monotonic()

    def collect(running: set[Future[_Outcome]]) -> set[Future[_Outcome]]:
        """Wait until at least one of ``running`` is done, count those that are, and return the others."""
        nonlocal said
        while True:
            done, running = wait(running, timeout=None if remote is None else POLL_S, return_when=FIRST_COMPLETED)
            tally(done)
            if remote is not None and not report.stopped and time.monotonic() - said >= PROGRESS_S:
                said = time.monotonic()
                log.info(
                    "cells: %d written, %d left after %.0f min", report.written, report.remaining, (said - began) / 60
                )
            if done or not running:
                return running
            if not report.stopped and should_stop():
                stop()

    if remote is not None:
        threads = remote.threads
    with ThreadPoolExecutor(max_workers=threads, thread_name_prefix="cells") as pool:
        running: set[Future[_Outcome]] = set()
        try:
            for src, name in todo:
                # At most `threads` files in flight, so a stop leaves at most that many to finish.
                if len(running) >= threads:
                    running = collect(running)
                if report.stopped:
                    break
                if should_stop():
                    stop()
                    break
                running.add(pool.submit(work, src, name))
            while running:
                running = collect(running)
        except BaseException:
            if remote is not None:
                remote.interrupt()  # or the pool waits for a worker that waits for Immich
            raise
    if remote is None and todo and report.failed[READ_ERROR] == len(todo):
        if report.present:  # the mount worked before; these may just be gone
            log.warning("cells: none of the %d new pictures can be read; is the thumbs folder mounted?", len(todo))
        else:
            stop(_NONE_READ_REASON % len(todo))
    _fsync_dir(cells_dir)

    log.info(
        "cells: %d wanted, %d present, %d read, %d written, %d replaced, failed %s%s",
        report.wanted,
        report.present,
        report.read,
        report.written,
        report.replaced,
        dict(sorted(report.failed.items())),
        f", stopped with {report.remaining} left" if report.stopped else "",
    )
    if report.jpeg_xl:
        log.warning(
            "cells: %d of the images from Immich are JPEG XL, which is not supported; their stars stay without a "
            "picture. Set the format to WebP or JPEG in Immich's image settings and let it make them again",
            report.jpeg_xl,
        )
    return report


def _without_path(exc: OSError) -> OSError:
    """The same error without its file names, which hold an asset UUID: a caller may log what this module raises."""
    return OSError(exc.errno, exc.strerror)  # OSError picks the subclass from errno, so `except PermissionError` works


def _remove_others(cells_dir: Path, names: set[str], keep: str) -> int:
    """Remove the asset's cells other than ``keep``; how many went."""
    removed = 0
    for other in names:
        if other != keep:
            try:
                (cells_dir / other).unlink()
                removed += 1
            except FileNotFoundError:
                pass
    return removed


# --- cleanup --------------------------------------------------------------------------------------------------------


def referenced_cells(snapshot_folder: Path) -> set[str]:
    """The cell names one snapshot version refers to: one per point whose ``thumbVersion`` is not 0.

    Checks the manifest and the two files it reads (snapshot.md §13.2 rules 1-5); a broken version raises
    :class:`~constellation_core.snapshot.SnapshotError`, so a cleanup never runs on a half-read list.
    """
    manifest = load_manifest(snapshot_folder)
    check_manifest(manifest, folder_name=snapshot_folder.name)
    ids = read_sections(read_file(snapshot_folder, manifest, "ids.bin"), manifest["files"]["ids.bin"])["ids"]
    points = read_sections(read_file(snapshot_folder, manifest, "points.bin"), manifest["files"]["points.bin"])
    versions = points["thumbVersion"]
    return {cell_name(uuid_text(bytes(ids[i * 16 : i * 16 + 16])), v) for i, v in enumerate(versions) if v != 0}


def cleanup_cells(cells_dir: Path | str, kept_snapshots: Sequence[Path]) -> int:
    """Delete the cells none of ``kept_snapshots`` refers to, and leftover temporary files; return how many went.

    Run after a build, once the snapshot cleanup (snapshot.md §2.3 step 7) has decided which versions stay. Files in
    the cache folder that are neither a cell nor a temporary file are left alone.
    """
    if not kept_snapshots:
        raise ValueError("no kept snapshot: refusing to delete every cell")
    keep: set[str] = set()
    for folder in kept_snapshots:
        keep |= referenced_cells(Path(folder))
    removed = 0
    with os.scandir(cells_dir) as entries:
        for entry in entries:
            if (CELL_NAME.fullmatch(entry.name) and entry.name not in keep) or TMP_NAME.fullmatch(entry.name):
                try:
                    Path(entry.path).unlink()
                    removed += 1
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    raise _without_path(exc) from None
    log.info("cells: cleanup kept %d referenced names, removed %d files", len(keep), removed)
    return removed

"""The cell cache: safe thumbnail reads, 128 px WebP cells, a resumable fill and the cleanup.

Every thumbnail here is drawn by Pillow in ``tmp_path/thumbs/``, which stands in for the read-only ``/data/thumbs/``
mount: the Immich prefix stays ``/data/thumbs/`` and only the mount root moves. The cache folder is
``tmp_path/cache``.
"""

from __future__ import annotations

import glob
import io
import logging
import os
import stat
import threading
from pathlib import Path

import pytest
from constellation_builder import cells as c
from constellation_builder.cells import CellError, CellSource, cell_name, fill_cells, mount_path, read_thumb
from constellation_core import fixture
from constellation_core.snapshot import thumb_version, uuid_text
from PIL import Image

PREFIX = "/data/thumbs/"
OWNER = "00000000-0000-4000-8000-00000000000a"


def uuid_of(i: int) -> str:
    return f"00000000-0000-4000-8000-{i:012x}"


@pytest.fixture
def thumbs(tmp_path: Path) -> Path:
    root = tmp_path / "thumbs"
    root.mkdir()
    return root


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return tmp_path / "cache"


def root_of(thumbs: Path) -> str:
    return str(thumbs) + "/"


def draw(size: tuple[int, int], mode: str = "RGB", seed: int = 0) -> Image.Image:
    """A small picture with some structure, so the WebP encoder has something to do."""
    w, h = size
    img = Image.new("RGB", size, (40 + seed % 200, 90, 160))
    for x in range(0, w, 7):
        for y in range(0, h, 11):
            img.putpixel((x, y), ((x * 5 + seed) % 256, (y * 3) % 256, (x + y) % 256))
    return img.convert(mode)


def rel_path(uuid: str) -> str:
    """Immich's layout below the prefix: ``<owner>/<xx>/<yy>/<id>_thumbnail.webp``."""
    h = uuid.replace("-", "")
    return f"{OWNER}/{h[-4:-2]}/{h[-2:]}/{uuid}_thumbnail.webp"


def put_thumb(thumbs: Path, uuid: str, size: tuple[int, int] = (390, 250), mode: str = "RGB", seed: int = 0) -> str:
    """Write a WebP thumbnail for ``uuid`` and return its path as Immich stores it."""
    path = thumbs / rel_path(uuid)
    path.parent.mkdir(parents=True, exist_ok=True)
    draw(size, mode, seed).save(path, "WEBP", quality=80)
    return PREFIX + rel_path(uuid)


def sources(thumbs: Path, n: int, version: int = 7) -> list[CellSource]:
    return [CellSource(uuid_of(i), version, put_thumb(thumbs, uuid_of(i), seed=i)) for i in range(n)]


def cells_on_disk(cache: Path) -> set[str]:
    return {p.name for p in cache.iterdir()}


# --- names ----------------------------------------------------------------------------------------------------------


def test_cell_name_is_the_uuid_and_the_thumb_version_in_8_hex_digits() -> None:
    u = uuid_of(1)
    assert cell_name(u, 1) == f"{u}-00000001.webp"
    assert cell_name(u, 0xDEADBEEF) == f"{u}-deadbeef.webp"
    assert c.CELL_NAME.fullmatch(cell_name(u, 0xFFFFFFFF))


@pytest.mark.parametrize(
    ("uuid", "version"),
    [
        (uuid_of(1), 0),  # no thumbnail row: no cell
        (uuid_of(1), 1 << 32),
        (uuid_of(1), -1),
        (uuid_of(1), True),
        ("ABCDEF00-0000-4000-8000-00000000000A", 1),  # upper case
        (uuid_of(1).replace("-", ""), 1),
        ("../" + uuid_of(1)[3:], 1),
    ],
)
def test_cell_name_refuses_what_is_not_a_uuid_and_a_version(uuid: str, version: int) -> None:
    with pytest.raises(ValueError):
        cell_name(uuid, version)


# --- path rules -----------------------------------------------------------------------------------------------------

GOOD = PREFIX + f"{OWNER}/ab/cd/{uuid_of(1)}_thumbnail.webp"

REJECTED = {
    "wrong prefix": "/data/upload/" + f"{OWNER}/ab/cd/x_thumbnail.webp",
    "prefix trick": "/data/thumbsX/" + f"{OWNER}/ab/cd/x_thumbnail.webp",
    "prefix without slash": "/data/thumbs",
    "relative": "data/thumbs/" + f"{OWNER}/x_thumbnail.webp",
    "into backups": "/data/backups/immich-db-backup.sql.gz",
    "dotdot into backups": PREFIX + "../backups/immich-db-backup.sql.gz",
    "dotdot that stays inside": PREFIX + f"{OWNER}/../{OWNER}/ab/cd/x_thumbnail.webp",
    "dotdot at the end": PREFIX + f"{OWNER}/..",
    "NUL": GOOD + "\x00.txt",
    "CR": PREFIX + f"{OWNER}/ab\r/cd/x_thumbnail.webp",
    "LF": PREFIX + f"{OWNER}/ab\n/cd/x_thumbnail.webp",
    "the root itself": PREFIX,
    "the root as dot": PREFIX + ".",
    "empty": "",
}


def test_mount_path_maps_a_good_path_by_prefix(thumbs: Path) -> None:
    assert mount_path(GOOD, root=root_of(thumbs)) == str(thumbs / f"{OWNER}/ab/cd/{uuid_of(1)}_thumbnail.webp")
    # In the container the share is mounted where Immich has it, so the default mapping is the identity.
    assert mount_path(GOOD) == GOOD
    # A doubled slash stays inside the root (concatenation, not os.path.join).
    assert mount_path(PREFIX + "/etc/passwd", root=root_of(thumbs)) == str(thumbs / "etc/passwd")


@pytest.mark.parametrize("case", sorted(REJECTED))
def test_mount_path_rejects(case: str, thumbs: Path) -> None:
    assert mount_path(REJECTED[case], root=root_of(thumbs)) is None
    assert mount_path(REJECTED[case]) is None


def test_mount_path_rejects_what_is_not_a_string() -> None:
    assert mount_path(None) is None
    assert mount_path(GOOD.encode()) is None


@pytest.mark.parametrize("bad", ["/data/thumbs", "data/thumbs/", "/data/../data/thumbs/", "/data//thumbs/"])
def test_mount_path_wants_a_normalised_root_and_prefix(bad: str) -> None:
    with pytest.raises(ValueError):
        mount_path(GOOD, root=bad)
    with pytest.raises(ValueError):
        mount_path(GOOD, prefix=bad)


# --- reading --------------------------------------------------------------------------------------------------------


@pytest.fixture
def os_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The byte count of every ``os.read`` call from now on."""
    calls: list[int] = []
    real = os.read

    def spy(fd: int, n: int) -> bytes:
        data = real(fd, n)
        calls.append(len(data))
        return data

    monkeypatch.setattr(os, "read", spy)
    return calls


def test_read_thumb_reads_a_regular_file(thumbs: Path) -> None:
    path = mount_path(put_thumb(thumbs, uuid_of(1)), root=root_of(thumbs))
    assert path is not None
    assert read_thumb(path) == Path(path).read_bytes()


def test_a_symlink_as_the_file_is_refused_without_being_read(thumbs: Path, os_reads: list[int]) -> None:
    target = Path(mount_path(put_thumb(thumbs, uuid_of(1)), root=root_of(thumbs)) or "")
    link = target.with_name(f"{uuid_of(2)}_thumbnail.webp")
    link.symlink_to(target.name)
    with pytest.raises(CellError) as err:
        read_thumb(str(link))
    assert err.value.reason == c.NOT_REGULAR
    assert os_reads == []


def test_a_directory_is_refused_without_being_read(thumbs: Path, os_reads: list[int]) -> None:
    folder = thumbs / rel_path(uuid_of(1))
    folder.mkdir(parents=True)
    with pytest.raises(CellError) as err:
        read_thumb(str(folder))
    assert err.value.reason == c.NOT_REGULAR
    assert os_reads == []


def test_a_fifo_is_refused_without_being_read_or_blocking(thumbs: Path, os_reads: list[int]) -> None:
    fifo = thumbs / rel_path(uuid_of(1))
    fifo.parent.mkdir(parents=True)
    os.mkfifo(fifo)
    result: list[object] = []

    def attempt() -> None:
        try:
            read_thumb(str(fifo))
            result.append("read")
        except CellError as exc:
            result.append(exc.reason)

    t = threading.Thread(target=attempt, daemon=True)
    t.start()
    t.join(timeout=10)
    if t.is_alive():
        # The open blocked waiting for a writer: give it one so the thread ends, then fail.
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        t.join(timeout=10)
        pytest.fail("opening a FIFO blocked")
    assert result == [c.NOT_REGULAR]
    assert os_reads == []


def test_read_thumb_caps_the_bytes_read(thumbs: Path, os_reads: list[int]) -> None:
    path = mount_path(put_thumb(thumbs, uuid_of(1)), root=root_of(thumbs)) or ""
    size = Path(path).stat().st_size
    assert len(read_thumb(path, max_bytes=size)) == size
    with pytest.raises(CellError) as err:
        read_thumb(path, max_bytes=size - 1)
    assert err.value.reason == c.THUMB_TOO_LARGE
    # A file far over the cap is not read to its end: one byte past the cap is enough to know.
    os_reads.clear()
    with pytest.raises(CellError):
        read_thumb(path, max_bytes=size // 4)
    assert sum(os_reads) == size // 4 + 1


def test_a_missing_file_is_a_read_error(thumbs: Path) -> None:
    with pytest.raises(CellError) as err:
        read_thumb(str(thumbs / "missing_thumbnail.webp"))
    assert err.value.reason == c.READ_ERROR


# --- making a cell --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("size", "mode"),
    [
        ((390, 250), "RGB"),  # Immich's usual landscape thumbnail
        ((250, 390), "RGB"),
        ((250, 250), "RGB"),
        ((1000, 250), "RGB"),
        ((251, 250), "RGBA"),
        ((250, 333), "L"),
        ((333, 250), "P"),
        ((60, 41), "RGB"),  # smaller than a cell: scaled up to 128 on the long side as well
    ],
)
def test_a_cell_is_a_webp_with_128_px_on_the_long_side_and_the_same_aspect(size: tuple[int, int], mode: str) -> None:
    buf = io.BytesIO()
    draw(size, mode).save(buf, "WEBP", quality=80)
    cell = c.make_cell(buf.getvalue())
    with Image.open(io.BytesIO(cell)) as im:
        assert im.format == "WEBP"
        w, h = im.size
    src_w, src_h = size
    assert max(w, h) == 128
    if src_w >= src_h:
        assert w == 128 and abs(h - src_h * 128 / src_w) <= 1
    else:
        assert h == 128 and abs(w - src_w * 128 / src_h) <= 1


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"RIFF\x00\x00\x00\x00WEBPVP8 garbage",
        b"\xff\xd8\xff\xe0 not really a jpeg",
    ],
    ids=["empty", "broken webp", "broken jpeg"],
)
def test_bytes_that_do_not_decode_are_a_decode_error(data: bytes) -> None:
    with pytest.raises(CellError) as err:
        c.make_cell(data)
    assert err.value.reason == c.DECODE_ERROR


def test_only_webp_and_jpeg_are_decoded() -> None:
    for fmt, ok in (("JPEG", True), ("PNG", False), ("GIF", False), ("BMP", False)):
        buf = io.BytesIO()
        draw((300, 200)).save(buf, fmt)
        if ok:
            assert c.make_cell(buf.getvalue())
        else:
            with pytest.raises(CellError):
                c.make_cell(buf.getvalue())


def test_a_thumbnail_that_claims_too_many_pixels_is_not_decoded() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (2001, 2000), (10, 20, 30)).save(buf, "WEBP", quality=10)
    assert len(buf.getvalue()) < c.MAX_THUMB_BYTES
    with pytest.raises(CellError) as err:
        c.make_cell(buf.getvalue())
    assert err.value.reason == c.DECODE_ERROR


def test_a_webp_header_over_the_pixel_cap_never_reaches_pillow(monkeypatch: pytest.MonkeyPatch) -> None:
    # Pillow's WebP plugin allocates the whole canvas inside Image.open, so the cap is checked on the header first.
    opened: list[object] = []
    real_open = c.Image.open

    def spy(*args, **kwargs):
        opened.append(args)
        return real_open(*args, **kwargs)

    monkeypatch.setattr(c.Image, "open", spy)
    for lossless in (False, True):  # a VP8 and a VP8L first chunk
        buf = io.BytesIO()
        Image.new("RGB", (2001, 2000), (10, 20, 30)).save(buf, "WEBP", quality=10, lossless=lossless)
        with pytest.raises(CellError) as err:
            c.make_cell(buf.getvalue())
        assert err.value.reason == c.DECODE_ERROR
    # A VP8X header that claims a 16384 x 16384 canvas, and a first chunk Immich never writes.
    vp8x = b"RIFF" + (30).to_bytes(4, "little") + b"WEBPVP8X" + (10).to_bytes(4, "little") + bytes(4)
    for data in (vp8x + (16383).to_bytes(3, "little") * 2, b"RIFF\x00\x00\x00\x00WEBPALPH" + bytes(20)):
        with pytest.raises(CellError) as err:
            c.make_cell(data)
        assert err.value.reason == c.DECODE_ERROR
    assert opened == []
    # Under the cap the header check lets each kind through.
    for kwargs in ({"quality": 80}, {"lossless": True}, {"quality": 80, "exif": b"Exif\x00\x00"}):
        buf = io.BytesIO()
        draw((390, 250)).save(buf, "WEBP", **kwargs)
        assert c.make_cell(buf.getvalue())
    assert len(opened) == 3


def test_errors_writing_the_cache_carry_no_file_name(
    thumbs: Path, cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A caller may log what fill_cells or cleanup_cells raises; a file name there would be an asset UUID.
    src = sources(thumbs, 1)

    def full_disk(cells_dir: Path, name: str, data: bytes) -> None:
        raise OSError(28, "No space left on device", str(cells_dir / name))

    monkeypatch.setattr(c, "_write_atomic", full_disk)
    with pytest.raises(OSError) as err:
        fill_cells(src, cache, root=root_of(thumbs))
    assert err.value.errno == 28 and err.value.filename is None and src[0].uuid not in str(err.value)
    monkeypatch.undo()

    (cache / cell_name(uuid_of(5), 1)).write_bytes(b"x")
    folder = fixture.write(thumbs.parent / "a", seed=3, n=20)

    def refuse(self: Path, *args, **kwargs) -> None:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "unlink", refuse)
    with pytest.raises(PermissionError) as perm:
        c.cleanup_cells(cache, [folder])
    assert perm.value.filename is None and uuid_of(5) not in str(perm.value)


# --- filling --------------------------------------------------------------------------------------------------------


def test_a_fill_writes_one_cell_per_source(thumbs: Path, cache: Path) -> None:
    src = sources(thumbs, 12)
    report = fill_cells(src, cache, root=root_of(thumbs))
    assert (report.wanted, report.present, report.read, report.written, report.replaced) == (12, 0, 12, 12, 0)
    assert not report.failed and not report.stopped and report.remaining == 0
    assert cells_on_disk(cache) == {cell_name(s.uuid, s.thumb_version) for s in src}
    for s in src:
        path = cache / cell_name(s.uuid, s.thumb_version)
        assert stat.S_IMODE(path.stat().st_mode) == 0o644
        with Image.open(path) as im:
            assert im.format == "WEBP" and max(im.size) == 128


def test_cells_are_0644_whatever_the_umask(thumbs: Path, cache: Path) -> None:
    old = os.umask(0o077)
    try:
        fill_cells(sources(thumbs, 2), cache, root=root_of(thumbs))
    finally:
        os.umask(old)
    assert {stat.S_IMODE(p.stat().st_mode) for p in cache.iterdir()} == {0o644}


def test_a_cell_over_the_cap_is_not_written(thumbs: Path, cache: Path) -> None:
    src = sources(thumbs, 3)
    sizes = [len(c.make_cell((thumbs / rel_path(s.uuid)).read_bytes())) for s in src]
    cap = min(sizes)  # the smallest sits exactly on the cap and is written; the larger ones are over it
    over = [s for s, n in zip(src, sizes, strict=True) if n > cap]
    assert over, "the three drawings should not encode to the same size"
    report = fill_cells(src, cache, root=root_of(thumbs), max_cell_bytes=cap)
    assert report.failed == {c.TOO_LARGE: len(over)}
    assert report.written == 3 - len(over)
    assert cells_on_disk(cache) == {cell_name(s.uuid, 7) for s, n in zip(src, sizes, strict=True) if n <= cap}


def test_the_default_cap_is_64_kib() -> None:
    assert c.MAX_CELL_BYTES == 65_536


def test_failures_are_counted_per_reason_and_logs_carry_no_ids_or_paths(
    thumbs: Path, cache: Path, caplog: pytest.LogCaptureFixture
) -> None:
    good = sources(thumbs, 2)
    broken = thumbs / rel_path(uuid_of(10))
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_bytes(b"not an image")
    big = put_thumb(thumbs, uuid_of(11), size=(600, 600))
    (thumbs / rel_path(uuid_of(12))).mkdir(parents=True)
    link = thumbs / rel_path(uuid_of(13))
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(thumbs / rel_path(uuid_of(0)))
    bad = [
        CellSource(uuid_of(10), 3, PREFIX + rel_path(uuid_of(10))),  # decode
        CellSource(uuid_of(11), 3, big),  # thumbnail over the read cap
        CellSource(uuid_of(12), 3, PREFIX + rel_path(uuid_of(12))),  # a directory
        CellSource(uuid_of(13), 3, PREFIX + rel_path(uuid_of(13))),  # a symlink
        CellSource(uuid_of(14), 3, PREFIX + rel_path(uuid_of(14))),  # missing
        CellSource(uuid_of(15), 3, PREFIX + "../backups/dump.sql.gz"),  # unsafe
    ]
    max_thumb = max((thumbs / rel_path(s.uuid)).stat().st_size for s in good)
    assert (thumbs / rel_path(uuid_of(11))).stat().st_size > max_thumb
    caplog.set_level(logging.DEBUG, logger="constellation_builder.cells")
    report = fill_cells(good + bad, cache, root=root_of(thumbs), max_thumb_bytes=max_thumb)
    assert report.written == 2
    assert report.failed == {
        c.DECODE_ERROR: 1,
        c.THUMB_TOO_LARGE: 1,
        c.NOT_REGULAR: 2,
        c.READ_ERROR: 1,
        c.UNSAFE_PATH: 1,
    }
    assert report.read == 3  # the two good ones and the one that does not decode
    assert caplog.records
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert OWNER not in text and "thumbnail" not in text and str(thumbs) not in text
    assert not any(uuid_of(i) in text for i in range(16))


@pytest.mark.parametrize("magic", [b"\xff\x0a", b"\x00\x00\x00\x0cJXL \r\n\x87\n"], ids=["codestream", "container"])
def test_jpeg_xl_is_refused_and_the_log_says_so(
    thumbs: Path, cache: Path, caplog: pytest.LogCaptureFixture, magic: bytes
) -> None:
    good = sources(thumbs, 1)
    jxl, broken = thumbs / rel_path(uuid_of(10)), thumbs / rel_path(uuid_of(11))
    for path, data in ((jxl, magic + bytes(100)), (broken, b"not an image")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    caplog.set_level(logging.DEBUG, logger="constellation_builder.cells")
    report = fill_cells(good, cache, root=root_of(thumbs))
    assert report.jpeg_xl == 0 and "JPEG XL" not in caplog.text
    report = fill_cells(
        [CellSource(uuid_of(i), 3, PREFIX + rel_path(uuid_of(i))) for i in (10, 11)], cache, root=root_of(thumbs)
    )
    assert report.failed == {c.DECODE_ERROR: 2} and report.jpeg_xl == 1
    (warning,) = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert "1 of the images from Immich are JPEG XL" in warning and "WebP or JPEG" in warning
    assert not any(uuid_of(i) in caplog.text for i in (10, 11)) and str(thumbs) not in caplog.text


def test_a_mount_that_is_away_is_an_error_and_costs_no_cell(
    thumbs: Path, cache: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    src = sources(thumbs, 3)
    for root in (tmp_path / "missing", tmp_path / "empty"):
        report = fill_cells(src, cache, root=f"{root}/")
        assert report.stopped and "mounted" in str(report.stop_reason)
        (tmp_path / "empty").mkdir(exist_ok=True)
    fill_cells(src[:2], cache, root=root_of(thumbs))
    before = {p.name: p.read_bytes() for p in cache.iterdir()}
    report = fill_cells(src, cache, root=f"{tmp_path}/empty/")
    # The mount worked before, so this photo may just be gone: said, and not tried again at every run.
    assert not report.stopped and report.failed == {c.READ_ERROR: 1}
    assert "is the thumbs folder mounted" in caplog.text
    assert {p.name: p.read_bytes() for p in cache.iterdir()} == before


def test_one_asset_with_two_versions_in_one_fill_is_refused(thumbs: Path, cache: Path) -> None:
    s = sources(thumbs, 1)[0]
    with pytest.raises(ValueError):
        fill_cells([s, s._replace(thumb_version=8)], cache, root=root_of(thumbs))
    # The same source twice is one cell.
    assert fill_cells([s, s], cache, root=root_of(thumbs)).wanted == 1


def test_the_cache_must_not_be_inside_the_thumbs_mount(thumbs: Path) -> None:
    with pytest.raises(ValueError):
        fill_cells([], thumbs / "cache", root=root_of(thumbs))


def test_the_thumbs_root_is_never_listed_or_statted(thumbs: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = sources(thumbs, 10)
    root = str(thumbs)
    touched: list[str] = []
    opened: list[str] = []

    def under_root(arg: object) -> bool:
        return isinstance(arg, (str, os.PathLike)) and os.fspath(arg).startswith(root)

    def guard(name: str, real):
        def wrapper(*args, **kwargs):
            if (args and under_root(args[0])) or (not args and name == "scandir"):
                touched.append(name)
                raise AssertionError(f"{name} on the thumbs mount")
            return real(*args, **kwargs)

        return wrapper

    for module, name in ((os, "listdir"), (os, "scandir"), (os, "walk"), (os, "stat"), (os, "lstat")):
        monkeypatch.setattr(module, name, guard(name, getattr(module, name)))
    for name in ("glob", "iglob"):
        monkeypatch.setattr(glob, name, guard(name, getattr(glob, name)))
    real_open = os.open

    def spy_open(path, flags, *args, **kwargs):
        if under_root(path):
            opened.append(os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy_open)

    report = fill_cells(src, cache, root=root + "/")
    assert report.written == 10
    assert touched == []
    # Each thumbnail is opened exactly once, by its own name: no probing of anything else.
    assert sorted(opened) == sorted(str(thumbs / rel_path(s.uuid)) for s in src)


# --- resuming -------------------------------------------------------------------------------------------------------


def test_a_second_fill_reads_nothing(thumbs: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = sources(thumbs, 15)
    fill_cells(src, cache, root=root_of(thumbs))
    opened: list[str] = []
    real_open = os.open

    def spy_open(path, flags, *args, **kwargs):
        if os.fspath(path).startswith(str(thumbs)):
            opened.append(os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy_open)
    report = fill_cells(src, cache, root=root_of(thumbs))
    assert (report.wanted, report.present, report.read, report.written) == (15, 15, 0, 0)
    assert opened == []


def test_should_stop_ends_the_fill_and_the_next_fill_finishes_it(thumbs: Path, cache: Path) -> None:
    src = sources(thumbs, 25)
    calls = 0

    def stop_after_10() -> bool:
        nonlocal calls
        calls += 1
        return calls > 10

    first = fill_cells(src, cache, root=root_of(thumbs), should_stop=stop_after_10)
    assert first.stopped
    assert (first.read, first.written, first.remaining) == (10, 10, 15)
    assert len(cells_on_disk(cache)) == 10

    second = fill_cells(src, cache, root=root_of(thumbs), should_stop=lambda: False)
    assert not second.stopped
    assert (second.present, second.read, second.written, second.remaining) == (10, 15, 15, 0)
    assert cells_on_disk(cache) == {cell_name(s.uuid, s.thumb_version) for s in src}


def test_a_stop_before_the_first_file_reads_nothing(thumbs: Path, cache: Path) -> None:
    report = fill_cells(sources(thumbs, 3), cache, root=root_of(thumbs), should_stop=lambda: True)
    assert report.stopped and report.read == 0 and report.remaining == 3


def test_leftover_temporary_files_are_removed(thumbs: Path, cache: Path) -> None:
    cache.mkdir()
    tmp = cache / f".{cell_name(uuid_of(1), 7)}.0123456789abcdef.tmp"
    tmp.write_bytes(b"half a cell")
    other = cache / "notes.txt"
    other.write_text("not ours to delete")
    fill_cells(sources(thumbs, 2), cache, root=root_of(thumbs))
    assert not tmp.exists() and other.exists()


def test_a_changed_thumb_version_replaces_the_old_cell(thumbs: Path, cache: Path) -> None:
    src = sources(thumbs, 6, version=7)
    fill_cells(src, cache, root=root_of(thumbs))
    # Immich made new thumbnails for two assets: new content, a new thumbVersion.
    changed = {uuid_of(1), uuid_of(4)}
    newer = []
    for s in src:
        if s.uuid in changed:
            put_thumb(thumbs, s.uuid, size=(250, 390), seed=99)
            newer.append(s._replace(thumb_version=8))
        else:
            newer.append(s)
    report = fill_cells(newer, cache, root=root_of(thumbs))
    assert (report.present, report.read, report.written, report.replaced) == (4, 2, 2, 2)
    assert cells_on_disk(cache) == {cell_name(s.uuid, s.thumb_version) for s in newer}
    for u in changed:
        with Image.open(cache / cell_name(u, 8)) as im:
            assert im.size[1] == 128  # the new thumbnail is portrait


def test_an_old_cell_left_by_a_crash_goes_once_the_new_one_is_there(thumbs: Path, cache: Path) -> None:
    src = sources(thumbs, 1, version=8)
    fill_cells(src, cache, root=root_of(thumbs))
    stale = cache / cell_name(uuid_of(0), 7)
    stale.write_bytes(b"older cell")
    report = fill_cells(src, cache, root=root_of(thumbs))
    assert (report.present, report.replaced) == (1, 1)
    assert not stale.exists()


# --- cleanup --------------------------------------------------------------------------------------------------------


def expected_refs(seed: int, n: int) -> set[str]:
    fx = fixture.build(seed, n)
    return {cell_name(uuid_text(p.uuid), thumb_version(p.updated_at)) for p in fx.points if p.updated_at}


def test_referenced_cells_are_the_points_with_a_thumbnail(tmp_path: Path) -> None:
    folder = fixture.write(tmp_path / "a", seed=3, n=120)
    refs = c.referenced_cells(folder)
    assert refs == expected_refs(3, 120)
    assert 0 < len(refs) < 120  # the fixture has points without a thumbnail row


def test_the_cleanup_keeps_exactly_the_cells_the_kept_snapshots_refer_to(tmp_path: Path) -> None:
    a = fixture.write(tmp_path / "a", seed=3, n=120)
    b = fixture.write(tmp_path / "b", seed=4, n=90)
    ref_a, ref_b = expected_refs(3, 120), expected_refs(4, 90)
    assert ref_a and ref_b and not ref_a & ref_b
    cache = tmp_path / "cache"
    cache.mkdir()
    stale = {
        cell_name(next(iter(ref_a))[:36], 0x00ABCDEF),  # an older version of a kept asset
        cell_name(uuid_of(77), 5),  # an asset no kept snapshot has
    }
    tmp = f".{cell_name(uuid_of(78), 5)}.0123456789abcdef.tmp"
    foreign = {"README", "00000000-0000-4000-8000-000000000001-00000000.webp"}  # not a cell name: left alone
    for name in ref_a | ref_b | stale | foreign | {tmp}:
        (cache / name).write_bytes(b"x")

    removed = c.cleanup_cells(cache, [a, b])
    assert removed == len(stale) + 1
    assert cells_on_disk(cache) == ref_a | ref_b | foreign

    assert c.cleanup_cells(cache, [a]) == len(ref_b)
    assert cells_on_disk(cache) == ref_a | foreign


def test_the_cleanup_refuses_an_empty_list_of_snapshots(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / cell_name(uuid_of(1), 1)).write_bytes(b"x")
    with pytest.raises(ValueError):
        c.cleanup_cells(cache, [])
    assert cells_on_disk(cache) == {cell_name(uuid_of(1), 1)}

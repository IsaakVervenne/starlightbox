"""Cells through Immich's API: the client's manners, and that a cell is the same as one from the mount.

The fake Immich is a real HTTP server on a loopback port, because the client's connections (kept open, dropped, slow)
are half of what is tested.
"""

from __future__ import annotations

import http.server
import io
import itertools
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest
from constellation_builder import cells as c
from constellation_builder import cli, fit, incremental, pipeline, state
from constellation_builder.cells import CellSource, cell_name, fill_cells
from constellation_builder.immich_thumbs import REQUESTS, ImmichThumbs
from PIL import Image

KEY = "a-made-up-key"
OWNER = "00000000-0000-4000-8000-00000000000a"
Reply = tuple[int, dict[str, str], bytes]
JSON = {"Content-Type": "application/json; charset=utf-8"}


def uuid_of(i: int) -> str:
    return f"00000000-0000-4000-8000-{i:012x}"


def picture(i: int, kind: str = "WEBP", size: tuple[int, int] = (390, 250), mode: str = "RGB") -> bytes:
    img = Image.effect_noise(size, 30 + i % 50).convert(mode)
    buf = io.BytesIO()
    img.save(buf, kind, quality=80)
    return buf.getvalue()


class FakeImmich:
    """``GET /api/assets/{id}/thumbnail`` of Immich, for the pictures in ``pictures``. ``trouble`` may answer first."""

    def __init__(self) -> None:
        self.pictures: dict[str, tuple[bytes, str]] = {}
        self.trouble: Callable[[int, str], Reply | None] = lambda n, uuid: None  # n: 1 for the first request
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.connections = 0
        self.at_once = self.most_at_once = 0
        self.lock = threading.Lock()
        self.server: http.server.ThreadingHTTPServer | None = None
        self.port = 0
        self.start()

    def add(self, i: int, data: bytes | None = None, kind: str = "image/webp") -> CellSource:
        self.pictures[uuid_of(i)] = (picture(i) if data is None else data, kind)
        return source(i)

    def answer(self, target: str, headers: dict[str, str]) -> Reply:
        parts = urlsplit(target)
        uuid = parts.path.split("/")[-2]
        with self.lock:
            self.requests.append(("GET", target, headers))
            n = len(self.requests)
        if (reply := self.trouble(n, uuid)) is not None:
            return reply
        if headers.get("x-api-key") != KEY:
            return 401, {}, b"{}"
        asked = (parts.path, parse_qs(parts.query))
        right = (f"/api/assets/{uuid}/thumbnail", {"size": ["thumbnail"], "edited": ["true"]})
        if uuid not in self.pictures or asked != right:
            return 400, JSON, b'{"message":"Not found or no asset.view access"}'
        data, kind = self.pictures[uuid]
        return 200, {"Content-Type": kind}, data

    def start(self) -> None:
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self) -> None:
                super().setup()
                fake.connections += 1

            def do_GET(self) -> None:
                with fake.lock:
                    fake.at_once += 1
                    fake.most_at_once = max(fake.most_at_once, fake.at_once)
                status, headers, body = fake.answer(self.path, {k.lower(): v for k, v in self.headers.items()})
                with fake.lock:
                    fake.at_once -= 1
                if status == 0:  # the process dies
                    self.close_connection = True
                    return
                self.send_response(status)
                for name, value in ({"Content-Length": str(len(body))} | headers).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)
                if "Content-Length" in headers:  # a body that ends too early
                    self.close_connection = True

            def __getattr__(self, name: str) -> object:
                if name.startswith("do_"):
                    raise AssertionError(f"only GET may reach Immich, not {name}")
                raise AttributeError(name)

            def log_message(self, *args: object) -> None:
                pass

        class Server(http.server.ThreadingHTTPServer):
            def handle_error(self, *args: object) -> None:  # a client that hangs up is part of the tests
                pass

        self.server = Server(("127.0.0.1", self.port), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def source(i: int) -> CellSource:
    return CellSource(uuid_of(i), 7, f"/data/thumbs/{OWNER}/ab/cd/{uuid_of(i)}_thumbnail.webp")


@pytest.fixture
def immich() -> Iterator[FakeImmich]:
    fake = FakeImmich()
    yield fake
    fake.stop()


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return tmp_path / "cache"


def fill(immich: FakeImmich, src: list[CellSource], cache: Path, *, key: str = KEY, stop=lambda: False, **client):
    remote = ImmichThumbs(immich.url, key, **{"first_pause_s": 0.02, "give_up_s": 10, **client})
    try:
        return fill_cells(src, cache, remote=remote, should_stop=stop)
    finally:
        remote.close()


def names(cache: Path) -> set[str]:
    return {p.name for p in cache.iterdir()}


def test_a_cell_is_the_same_as_from_the_mount(immich: FakeImmich, tmp_path: Path) -> None:
    root = tmp_path / "thumbs"
    pictures = [
        picture(0),
        picture(1, size=(250, 444)),
        picture(2, "JPEG"),
        picture(3, mode="RGBA"),
        picture(4, "JPEG", mode="L"),
        picture(5, size=(100, 60)),
    ]
    src = [
        immich.add(i, data, "image/jpeg" if data[:2] == b"\xff\xd8" else "image/webp")
        for i, data in enumerate(pictures)
    ]
    for s, data in zip(src, pictures, strict=True):
        path = root / s.thumb_path.removeprefix("/data/thumbs/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    assert fill_cells(src, tmp_path / "a", root=f"{root}/").written == len(src)
    report = fill(immich, src, tmp_path / "b")
    assert (report.read, report.written, report.failed, report.stopped) == (len(src), len(src), {}, False)
    for s in src:
        name = cell_name(s.uuid, 7)
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()
        assert (tmp_path / "b" / name).stat().st_mode & 0o777 == 0o644


def test_only_gets_a_few_at_a_time_over_connections_that_stay_open(immich: FakeImmich, cache: Path) -> None:
    src = [immich.add(i) for i in range(30)]
    immich.trouble = lambda n, uuid: time.sleep(0.02)
    assert fill(immich, src, cache).written == 30
    assert immich.most_at_once == REQUESTS == 4
    assert immich.connections == REQUESTS
    assert len(immich.requests) == 30
    assert all(headers["x-api-key"] == KEY and KEY not in target for _, target, headers in immich.requests)
    # A second fill asks for nothing.
    assert fill(immich, src, cache).present == 30
    assert len(immich.requests) == 30


def test_a_path_in_the_address_is_kept(immich: FakeImmich) -> None:
    immich.trouble = lambda n, uuid: (200, {"Content-Type": "image/webp"}, b"x")
    remote = ImmichThumbs(immich.url + "/photos/", KEY)
    assert remote.fetch(uuid_of(1), 100) == b"x"
    remote.close()
    assert immich.requests[0][1].startswith(f"/photos/api/assets/{uuid_of(1)}/thumbnail?")


def test_what_immich_does_not_have_is_counted_and_the_rest_goes_on(immich: FakeImmich, cache: Path) -> None:
    good = [immich.add(i) for i in range(3)]
    odd = [
        immich.add(10, b"\xff\x0a" + bytes(50), "image/jxl"),
        immich.add(11, b"not a picture"),
        immich.add(12, b"RIFF" + bytes(c.MAX_THUMB_BYTES)),
        source(13),  # not there
        source(14),
    ]
    immich.trouble = lambda n, uuid: (404, JSON, b"{}") if uuid == uuid_of(14) else None
    report = fill(immich, good + odd, cache)
    assert (report.written, report.jpeg_xl, report.stopped) == (3, 1, False)
    assert report.failed == {c.DECODE_ERROR: 2, c.THUMB_TOO_LARGE: 1, c.READ_ERROR: 2}
    assert len(immich.requests) == 8  # nothing twice
    assert names(cache) == {cell_name(s.uuid, 7) for s in good}


def broken_body(data: bytes) -> Reply:
    return 200, {"Content-Type": "image/webp", "Content-Length": str(len(data) + 100)}, data


@pytest.mark.parametrize(
    "reply",
    [
        (503, {}, b""),
        (500, {}, b""),
        (502, {}, b""),
        (429, {}, b""),
        (0, {}, b""),
        broken_body(picture(1)),
        # A reverse proxy that answers for an Immich that is restarting.
        (404, {"Content-Type": "text/plain"}, b"404 page not found"),
        (200, {"Content-Type": "text/html"}, b"<html>back soon</html>"),
        (302, {"Location": "http://127.0.0.1:1/login", "Content-Type": "image/webp"}, b""),
    ],
    ids=["503", "500", "502", "429", "dropped", "cut-off", "proxy-404", "web-page", "redirect"],
)
def test_trouble_pauses_everybody_and_loses_no_cell(immich: FakeImmich, cache: Path, reply: Reply) -> None:
    src = [immich.add(i) for i in range(20)]
    times: list[float] = []

    def trouble(n: int, uuid: str) -> Reply | None:
        times.append(time.monotonic())
        return reply if 8 <= n <= 16 else None

    immich.trouble = trouble
    report = fill(immich, src, cache, first_pause_s=0.1)
    assert (report.written, report.failed, report.stopped) == (20, {}, False)
    assert len(times) == 29
    # Everybody was quiet at least once. A request that was on its way when the pause began cuts a bit off the gap.
    assert max(b - a for a, b in itertools.pairwise(times)) >= 0.05


def test_each_pause_is_twice_as_long_until_immich_answers(immich: FakeImmich, cache: Path) -> None:
    times: list[float] = []

    def trouble(n: int, uuid: str) -> Reply | None:
        times.append(time.monotonic())
        return (503, {}, b"") if n <= 4 else None

    src = [immich.add(0)]
    immich.trouble = trouble
    assert fill(immich, src, cache, first_pause_s=0.05).written == 1
    pauses = [b - a for a, b in itertools.pairwise(times)]
    assert all(pause >= least for pause, least in zip(pauses, (0.05, 0.1, 0.2, 0.4), strict=True))


def test_retry_after_is_kept(immich: FakeImmich, cache: Path) -> None:
    src = [immich.add(0)]
    immich.trouble = lambda n, uuid: (429, {"Retry-After": "1"}, b"") if n == 1 else None
    began = time.monotonic()
    assert fill(immich, src, cache).written == 1
    assert time.monotonic() - began >= 1


def test_a_restart_of_immich_costs_no_cell(immich: FakeImmich, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every step waits for the one before it and none for a clock, so a slow machine changes nothing."""
    src = [immich.add(i) for i in range(20)]
    turn = threading.Lock()
    seen: list[str] = []

    def trouble(n: int, uuid: str) -> Reply | None:
        if n == 7:
            immich.stop()
        # The connections that are open die with the process.
        return (0, {}, b"") if immich.server is None else None

    really_pause = ImmichThumbs._pause

    def pause(self: ImmichThumbs, asked: float, why: str, retry_after: int) -> None:
        really_pause(self, asked, why, retry_after)
        with turn:
            seen.append(why)
            if why == "ConnectionRefusedError" and immich.server is None:
                immich.start()

    immich.trouble = trouble
    monkeypatch.setattr(ImmichThumbs, "_pause", pause)
    report = fill(immich, src, cache, first_pause_s=0.01)
    assert "ConnectionRefusedError" in seen
    assert (report.written, report.failed, report.stopped) == (20, {}, False)


def test_an_idle_connection_that_immich_closed_is_no_trouble(
    immich: FakeImmich, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    immich.add(0)
    remote = ImmichThumbs(immich.url, KEY, first_pause_s=5)
    first = remote.fetch(uuid_of(0), 1 << 20)
    immich.stop()
    # The old handler thread still holds its socket; close it as Node does after 5 idle seconds.
    remote._mine.conn.sock.shutdown(2)
    immich.start()
    assert remote.fetch(uuid_of(0), 1 << 20) == first
    remote.close()
    assert "busy or away" not in caplog.text


def test_one_photo_that_always_fails_does_not_stop_the_others(immich: FakeImmich, cache: Path) -> None:
    src = [immich.add(i) for i in range(40)]

    def trouble(n: int, uuid: str) -> Reply | None:
        time.sleep(0.005)
        return (500, {}, b"") if uuid == uuid_of(3) else None

    immich.trouble = trouble
    report = fill(immich, src, cache, first_pause_s=0.001)
    assert (report.written, report.failed, report.stopped) == (39, {c.READ_ERROR: 1}, False)


def test_immich_away_for_too_long_stops_the_fill_and_the_next_goes_on(
    immich: FakeImmich, cache: Path, caplog: pytest.LogCaptureFixture
) -> None:
    src = [immich.add(i) for i in range(20)]
    immich.trouble = lambda n, uuid: (503, {}, b"") if n > 7 else None
    report = fill(immich, src, cache, give_up_s=0.2)
    assert report.stopped and report.stop_reason is not None and "status 503" in report.stop_reason
    assert (report.written, report.remaining, report.failed) == (7, 13, {})
    immich.trouble = lambda n, uuid: None
    immich.requests.clear()
    second = fill(immich, src, cache)
    assert (second.present, second.written, second.stopped) == (7, 13, False)
    assert len(immich.requests) == 13


def test_an_address_that_is_not_immich_stops_the_fill_and_no_redirect_is_followed(
    immich: FakeImmich, cache: Path
) -> None:
    src = [immich.add(i) for i in range(3)]
    elsewhere = {"Location": f"{immich.url}/elsewhere", "Content-Type": "image/webp"}
    immich.trouble = lambda n, uuid: (302, elsewhere, picture(0))
    report = fill(immich, src, cache, give_up_s=0.2)
    assert report.stopped and "status 302" in str(report.stop_reason) and URL in str(report.stop_reason)
    assert immich.url not in str(report.stop_reason)
    assert report.failed == {} and names(cache) == set()
    assert all("/thumbnail?" in target for _, target, _ in immich.requests)


def test_a_refused_key_stops_at_once_and_is_never_shown(
    immich: FakeImmich, cache: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    src = [immich.add(i) for i in range(50)]
    report = fill(immich, src, cache, key="another-made-up-key")
    assert report.stopped and "asset.view" in str(report.stop_reason)
    assert report.failed == {} and len(immich.requests) <= REQUESTS
    assert "another-made-up-key" not in caplog.text + str(report)


@pytest.mark.parametrize("photos", [5, 300])
def test_the_key_of_another_account_does_not_count_as_done(immich: FakeImmich, cache: Path, photos: int) -> None:
    src = [source(i) for i in range(photos)]
    report = fill(immich, src, cache)
    assert report.stopped and "belongs to the account" in str(report.stop_reason)
    assert len(immich.requests) <= c.ALL_REFUSED + REQUESTS
    # With one cell in the cache the key is known to work: these photos are just gone.
    (cache / cell_name(uuid_of(1000), 7)).write_bytes(b"x")
    report = fill(immich, [source(1000), *src], cache)
    assert not report.stopped and report.failed == {c.READ_ERROR: photos}


def test_a_stop_ends_a_pause(immich: FakeImmich, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(c, "POLL_S", 0.05)
    src = [immich.add(i) for i in range(2)]
    immich.trouble = lambda n, uuid: (503, {}, b"")
    began = time.monotonic()
    report = fill(immich, src, cache, first_pause_s=60, stop=lambda: time.monotonic() - began > 0.3)
    assert report.stopped and report.stop_reason is None and report.remaining == 2
    assert time.monotonic() - began < 10


def test_a_full_disk_does_not_wait_for_immich(immich: FakeImmich, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = [immich.add(i) for i in range(4)]
    immich.trouble = lambda n, uuid: None if uuid == uuid_of(0) else (503, {}, b"")

    def full(*_: object) -> None:
        time.sleep(0.1)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(c, "_write_atomic", full)
    began = time.monotonic()
    with pytest.raises(OSError, match="No space left"):
        fill(immich, src, cache, first_pause_s=60)
    assert time.monotonic() - began < 10


def test_a_slow_answer_is_followed_by_a_rest(immich: FakeImmich) -> None:
    immich.add(0)
    immich.trouble = lambda n, uuid: time.sleep(0.2)
    remote = ImmichThumbs(immich.url, KEY, slow_s=0.1)
    began = time.monotonic()
    remote.fetch(uuid_of(0), 1 << 20)
    remote.close()
    assert time.monotonic() - began >= 0.4


def test_progress_is_logged_without_ids(
    immich: FakeImmich, cache: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(c, "PROGRESS_S", 0.0)
    src = [immich.add(i) for i in range(6)]
    immich.trouble = lambda n, uuid: (503, {}, b"") if n == 2 else None
    fill(immich, src, cache)
    assert "left after" in caplog.text and "busy or away (status 503)" in caplog.text
    for secret in (KEY, immich.url, str(immich.port), "00000000-0000", OWNER):
        assert secret not in caplog.text


# --- the settings and the build ---------------------------------------------------------------------------------------

URL, API_KEY = "STARLIGHTBOX_IMMICH_URL", "STARLIGHTBOX_IMMICH_API_KEY"


def config_of(tmp_path: Path, **environ: str) -> cli.Config:
    return cli.load_config(cli.parser().parse_args(["build"]), {"STARLIGHTBOX_DATA": str(tmp_path), **environ})


def test_the_mount_stays_the_source_unless_the_api_is_set(tmp_path: Path) -> None:
    server = {URL: "http://immich-server:2283", API_KEY: KEY}
    # No variable at all: the mount at its default place. Then a named mount next to the API's settings: the mount wins.
    for environ in ({}, {"STARLIGHTBOX_THUMBS": "/data/thumbs"}, {"STARLIGHTBOX_THUMBS": "/photos/t", **server}):
        config = config_of(tmp_path, **environ)
        assert (config.immich_url, config.immich_api_key) == (None, None)
        assert config.thumbs == environ.get("STARLIGHTBOX_THUMBS", "/data/thumbs") + "/"
    for environ in (server, {"STARLIGHTBOX_THUMBS": "", **server}):
        config = config_of(tmp_path, **environ)
        assert (config.immich_url, config.immich_api_key) == ("http://immich-server:2283", KEY)
    assert KEY not in repr(config)


@pytest.mark.parametrize(
    ("environ", "names"),
    [
        ({URL: "http://immich:2283"}, API_KEY),
        ({API_KEY: KEY}, URL),
        ({URL: "immich:2283", API_KEY: KEY}, URL),
        ({URL: "ftp://immich", API_KEY: KEY}, URL),
        ({URL: "http://immich:99999", API_KEY: KEY}, URL),
        ({URL: "http://user:made-up@immich", API_KEY: KEY}, URL),
        ({URL: "http://immich/a b", API_KEY: KEY}, URL),
        ({URL: "http://immich:2283", API_KEY: "made-up\nX-Other: 1"}, API_KEY),
        ({URL: "http://immich:2283", API_KEY: "made-up-é"}, API_KEY),
    ],
)
def test_half_or_wrong_settings_are_a_config_error(tmp_path: Path, environ: dict[str, str], names: str) -> None:
    with pytest.raises(cli.ConfigError, match=names) as error:
        config_of(tmp_path, **environ)
    assert "made-up" not in str(error.value)


def quick_fit(x: np.ndarray, **_: object) -> fit.Fit:
    """Any layout will do here: the real one takes minutes and is tested in test_pipeline.py."""
    rng, n = np.random.default_rng(1), len(x)
    return fit.Fit(
        version="20261226T100000Z-abcdef",
        started_at="2026-12-26T10:00:00Z",
        pca={},
        umaps={"2d": {}, "3d": {}, "10d": {}},
        clusterer={},
        coords={s: rng.standard_normal((n, d)).astype(np.float32) for s, d in (("2d", 2), ("3d", 3), ("10d", 10))},
        labels=rng.integers(-1, 3, size=n).astype(np.int32),
        strength=np.full(n, 200, np.uint8),
        strength_source="soft",
        strength_seconds=0.0,
        strength_note="made up",
        params=fit.parameters(4, 1),
    )


class Moving:
    """A source whose signature, asked during the fill, is what the test says."""

    def __init__(self, now: Callable[[], str]) -> None:
        self.asked, self.now = 0, now

    def signature_now(self) -> str:
        self.asked += 1
        return self.now()


def broken_database() -> str:
    raise OSError(111, "Connection refused")


@pytest.mark.parametrize(
    ("if_changed", "now", "stopped"),
    [(True, "changed", True), (True, "same", False), (True, broken_database, False), (False, "changed", False)],
    ids=["something-new", "nothing-new", "no-database", "by-hand"],
)
def test_a_long_fill_makes_room_for_a_new_build(
    immich: FakeImmich,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extract_small,
    if_changed: bool,
    now: str | Callable[[], str],
    stopped: bool,
) -> None:
    monkeypatch.setattr(pipeline, "NEW_BUILD_CHECK_S", 0.0)
    (tmp_path / "snapshots").mkdir()
    small = picture(1, size=(24, 16))
    immich.trouble = lambda n, uuid: (200, {"Content-Type": "image/webp"}, small)
    table = pipeline.build_point_table(extract_small)
    config = cli.Config(data=tmp_path, immich_url=immich.url, immich_api_key=KEY, if_changed=if_changed)
    src = Moving(now if callable(now) else lambda: extract_small.signature if now == "same" else now)
    args = (config, extract_small, table, lambda: "free", lambda: 64 << 30, src)
    report = pipeline._fill_and_clean(*args)
    assert report is not None and report.stopped is stopped
    assert (src.asked > 0) is if_changed
    # Within the first half hour, and from a mount at any time, the database is not asked again.
    monkeypatch.setattr(pipeline, "NEW_BUILD_CHECK_S", 1800.0)
    src.asked = 0
    pipeline._fill_and_clean(*args)
    monkeypatch.setattr(pipeline, "NEW_BUILD_CHECK_S", 0.0)
    pipeline._fill_and_clean(cli.Config(data=tmp_path, thumbs=f"{tmp_path}/none/", if_changed=True), *args[1:])
    assert src.asked == 0


def test_a_look_during_the_fill_sees_new_source_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The build's own rules stay as they were read; the question during the fill is what a new build would find."""
    saved = iter(["old", "new"])
    monkeypatch.setattr(pipeline.sources, "read_rules", lambda path: SimpleNamespace(rules=next(saved)))
    monkeypatch.setattr(pipeline.PostgresSource, "signature", lambda self: self.rules)
    src = pipeline.PostgresSource(tmp_path / "sources.json")
    assert (src.signature(), src.signature_now(), src.signature()) == ("old", "new", "old")


def test_a_data_folder_of_another_user_says_what_to_do(tmp_path: Path) -> None:
    lock = tmp_path / pipeline.BUILD_LOCK
    lock.touch()
    lock.chmod(0o444)
    if os.access(lock, os.W_OK):
        pytest.skip("root can write everywhere")
    with pytest.raises(pipeline.BuildError, match=r"chown -R \d+:\d+") as error, pipeline.build_lock(tmp_path):
        pass
    assert str(tmp_path) not in str(error.value)


def test_a_build_publishes_first_and_the_next_run_finishes_the_cells(
    immich: FakeImmich, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extract_2000, caplog: pytest.LogCaptureFixture
) -> None:
    """The whole command without a mount: the map is there before the first request, and a fill that Immich breaks off
    stays pending until a run without a change finishes it."""
    caplog.set_level(logging.INFO)
    data = tmp_path / "data"
    data.mkdir()
    for name in ("STARLIGHTBOX_THUMBS", "STARLIGHTBOX_PAUSE_FILE", "STARLIGHTBOX_LOCK_STATE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STARLIGHTBOX_DATA", str(data))
    monkeypatch.setenv("STARLIGHTBOX_OVERRIDES", str(tmp_path / "none.toml"))
    monkeypatch.setenv("STARLIGHTBOX_THREADS", "4")
    monkeypatch.setenv(URL, immich.url)
    monkeypatch.setenv(API_KEY, KEY)
    for name in (*cli.THREAD_VARIABLES, "NUMBA_NUM_THREADS"):
        monkeypatch.setenv(name, "4")
    monkeypatch.setattr(pipeline.os, "nice", lambda inc: 0)
    monkeypatch.setattr(incremental, "full_fit", quick_fit)

    class Source:
        extracts = 0

        def signature(self) -> str:
            return extract_2000.signature

        def extract(self):
            self.extracts += 1
            return extract_2000

    small = picture(1, size=(24, 16))
    published: list[bool] = []

    def refuse_after_ten(n: int, uuid: str) -> Reply:
        published.append((data / "snapshots" / "current").exists() and state.load_state(data).cells_pending)
        return (200, {"Content-Type": "image/webp"}, small) if n <= 10 else (403, {}, b"")

    def run() -> int:
        options = {"seed": 1, "lock_state": lambda: "free", "mem_available": lambda: 64 << 30}
        return cli.main(["build", "--if-changed"], source=src, **options)

    src = Source()
    immich.trouble = refuse_after_ten
    assert run() == 0
    assert published and all(published)
    assert len(names(data / "cells")) == 10
    current = (data / "snapshots" / "current").readlink()
    assert state.load_state(data).cells_pending
    assert "fill stopped (Immich refused the API key (status 403)" in caplog.text

    immich.trouble = lambda n, uuid: (200, {"Content-Type": "image/webp"}, small)
    immich.requests.clear()
    assert run() == 0
    assert (data / "snapshots" / "current").readlink() == current and src.extracts == 2
    assert not state.load_state(data).cells_pending
    assert len(names(data / "cells")) == 10 + len(immich.requests) > 1000
    assert KEY not in caplog.text and immich.url not in caplog.text and "00000000-" not in caplog.text
    assert run() == 0 and src.extracts == 2

"""``GET /api/video/{uuid}`` (docs/specs/api.md §14) on the synthetic snapshot and a fake Immich.

What a browser does in the middle of an answer (leave, stop reading) is played on the ASGI interface itself: the test
client reads every answer to its end. The events decide the order; where a time limit is the subject, the clock is
virtual (``in_virtual_time``), so the real limits are tested and a busy server cannot change the outcome.
"""

from __future__ import annotations

import asyncio
import logging
import selectors
import tracemalloc
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from constellation_api import app as app_module
from constellation_api import cli, video
from constellation_api.auth import COOKIE
from constellation_api.errors import ERRORS, MESSAGES, ApiError
from constellation_api.video import VideoIds

CHUNK = 64 * 1024
MP4 = {"Content-Type": "video/mp4"}


def code_of(response: httpx.Response) -> str:
    code = response.json()["error"]["code"]
    assert response.json() == {"error": {"code": code, "message": MESSAGES["en"][code]}}
    assert response.status_code == ERRORS[code] and response.headers["cache-control"] == "no-store"
    return code


def sends(data: bytes, status: int = 200, **headers: str) -> httpx.Response:
    """Immich's answer. Not ``content=``: httpx counts that as read already, and the API passes the raw stream on."""
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return httpx.Response(
        status, stream=httpx.ByteStream(data), headers={**MP4, "Content-Length": str(len(data)), **named}
    )


@pytest.fixture
def films(snapshot) -> list[str]:
    return [u for u, f in zip(snapshot.uuids, snapshot.flags, strict=True) if f & 1]


# ---- what goes to Immich and what comes back ----


def test_a_video_is_passed_on_with_get_and_an_allow_list(client, films, immich) -> None:
    immich.answer = lambda _: sends(
        b"0123456789",
        ETag='W/"a-1"',
        Last_Modified="Sat, 26 Dec 2026 10:00:00 GMT",
        Set_Cookie="immich=1",
        Cache_Control="private, max-age=86400",
        Content_Disposition='inline; filename="private.mp4"',
        X_Powered_By="Express",
    )
    answer = client.get(f"/api/video/{films[0].upper()}?x=1", headers={"Referer": "http://a.test/", "X-Other": "1"})
    assert (answer.status_code, answer.content) == (200, b"0123456789")
    assert dict(answer.headers) == {
        "accept-ranges": "bytes",
        "cache-control": "no-store",
        "content-length": "10",
        "content-type": "video/mp4",
        "etag": 'W/"a-1"',
        "last-modified": "Sat, 26 Dec 2026 10:00:00 GMT",
        "referrer-policy": "no-referrer",
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
    }
    (request,) = immich.requests
    assert request.method == "GET"
    assert str(request.url) == f"http://immich.test:2283/api/assets/{films[0]}/video/playback"
    assert request.headers["x-api-key"] == "the-immich-key" and request.headers["accept-encoding"] == "identity"
    assert set(request.headers) == {"host", "accept", "accept-encoding", "connection", "user-agent", "x-api-key"}


def test_non_latin1_upstream_headers_are_dropped_instead_of_crashing(client, films, immich) -> None:
    raw_headers = [
        (b"content-type", b"video/mp4"),
        (b"content-length", b"10"),
        (b"etag", '"café—1"'.encode()),
        (b"last-modified", "Sat, 26 Dec 2026 — GMT".encode()),
    ]
    immich.answer = lambda _: httpx.Response(200, stream=httpx.ByteStream(b"0123456789"), headers=raw_headers)
    answer = client.get(f"/api/video/{films[0]}")
    assert (answer.status_code, answer.content) == (200, b"0123456789")
    assert "etag" not in answer.headers
    assert "last-modified" not in answer.headers


def test_a_range_is_passed_on_both_ways(client, films, immich) -> None:
    url = f"/api/video/{films[0]}"

    def part(request: httpx.Request) -> httpx.Response:
        assert request.headers["range"] == "bytes=2-4"
        return sends(b"234", 206, Content_Range="bytes 2-4/10")

    immich.answer = part
    answer = client.get(url, headers={"Range": "bytes=2-4", "If-Range": '"a-1"'})
    assert (answer.status_code, answer.content) == (206, b"234")
    assert answer.headers["content-range"] == "bytes 2-4/10" and answer.headers["content-length"] == "3"
    assert answer.headers["accept-ranges"] == "bytes"
    assert immich.requests[-1].headers["if-range"] == '"a-1"'

    immich.answer = lambda _: httpx.Response(
        416, content=b"<pre>private</pre>", headers={"Content-Range": "bytes */10", "Content-Type": "text/html"}
    )
    answer = client.get(url, headers={"Range": "bytes=10-"})
    assert (answer.status_code, answer.content) == (416, b"")
    assert answer.headers["content-range"] == "bytes */10" and "content-type" not in answer.headers


def test_a_range_that_is_not_one_plain_range_asks_for_the_whole_file(client, films, immich) -> None:
    for headers in (
        {"Range": "bytes=0-1,5-9"},
        {"Range": "items=0-1"},
        {"Range": "bytes=-"},
        {"Range": "bytes=" + "9" * 5000 + "-"},
        {"Range": "bytes=2-4", "If-Range": "x" * 300},  # a condition that cannot be passed on drops the range too
        {"If-Range": '"a-1"'},
    ):
        assert client.get(f"/api/video/{films[0]}", headers=headers).status_code == 200
        assert not {"range", "if-range"} & set(immich.requests[-1].headers), headers


def test_only_a_video_of_a_served_snapshot_reaches_immich(client, snapshot, films, immich) -> None:
    photo = next(u for u, f in zip(snapshot.uuids, snapshot.flags, strict=True) if not f & 1)
    for name in (
        photo,
        "00000000-0000-4000-8000-000000000001",
        "not-a-uuid",
        films[0].replace("-", ""),
        films[0] + "%0a",
    ):
        assert code_of(client.get(f"/api/video/{name}")) == "unknown_asset", name
    assert immich.requests == []
    assert code_of(client.post(f"/api/video/{films[0]}")) == "method_not_allowed"


def test_what_immich_can_answer(client, films, immich) -> None:
    def ask(answer, **headers: str) -> str:
        immich.answer = answer
        response = client.get(f"/api/video/{films[0]}", headers=headers)
        code = code_of(response)
        assert response.headers.get("retry-after") == ("30" if code == "immich_unavailable" else None)
        return code

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to immich.test")

    for status in (400, 404):
        assert ask(lambda _, s=status: httpx.Response(s, json={"message": "Not found"})) == "asset_gone"
    for status in (302, 401, 403, 416, 500, 503):
        redirect = {**MP4, "Location": "http://elsewhere.test/"}
        assert ask(lambda _, s=status, h=redirect: httpx.Response(s, headers=h)) == "immich_unavailable", status
    assert ask(down) == "immich_unavailable"
    assert ask(lambda _: httpx.Response(200, html="<script>")) == "immich_unavailable"
    assert ask(lambda _: httpx.Response(206, content=b"x", headers=MP4), Range="bytes=0-0") == "immich_unavailable"
    ranged = {**MP4, "Content-Range": "bytes 0-0/9"}
    assert ask(lambda _: httpx.Response(206, content=b"x", headers=ranged)) == "immich_unavailable"  # nobody asked it
    squeezed = {**MP4, "Content-Encoding": "br, gzip"}
    assert ask(lambda _: httpx.Response(200, stream=Film(1), headers=squeezed)) == "immich_unavailable"
    assert {r.url.host for r in immich.requests} == {"immich.test"}  # the redirect was not followed


# ---- the middle of an answer ----


class Film(httpx.AsyncByteStream):
    """A body of ``chunks`` chunks, made as they are asked for. ``wait`` runs before each one."""

    def __init__(self, chunks: int, wait: Callable[[int], Awaitable[None]] | None = None) -> None:
        self.chunks, self.wait = chunks, wait
        self.made = 0
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while self.made < self.chunks:
            if self.wait:
                await self.wait(self.made)
            self.made += 1
            yield bytes(CHUNK)

    async def aclose(self) -> None:
        self.closed = True


class Tab:
    """One request of a browser that can leave (``left``) or stop reading (``take``)."""

    def __init__(self, take: Callable[[int], Awaitable[None]] | None = None) -> None:
        self.left = asyncio.Event()
        self.take = take
        self.status = 0
        self.got = 0
        self.complete = False
        self.asked = False
        self.first = asyncio.Event()

    async def receive(self) -> dict:
        if not self.asked:
            self.asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self.left.wait()
        return {"type": "http.disconnect"}

    async def send(self, message: dict) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            return
        if self.take and message["body"]:
            await self.take(self.got)
        self.got += len(message["body"])
        self.first.set()
        self.complete = not message.get("more_body", False)


@pytest.fixture
def play(make_app, settings, clocks, immich, session_token) -> Callable:
    """``play(scenario)`` runs ``scenario(s)`` with the app started: ``s.get(path, tab)`` is one request, as a task."""

    @asynccontextmanager
    async def started() -> AsyncIterator[SimpleNamespace]:
        app = make_app()
        cookie = f"{COOKIE}={session_token(settings, clocks.wall)}"

        def get(path: str, tab: Tab, method: str = "GET") -> asyncio.Task:
            headers = [(b"host", b"192.0.2.10:2290"), (b"cookie", cookie.encode())]
            scope = {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "root_path": "",
                "headers": headers,
                "client": ("192.0.2.20", 50000),
                "server": ("192.0.2.10", 2290),
            }
            if "?" in path:
                scope["path"], query = path.split("?")
                scope["query_string"] = query.encode()
            return asyncio.create_task(app(scope, tab.receive, tab.send))

        async with app.router.lifespan_context(app):
            yield SimpleNamespace(get=get, immich=immich)

    def run(scenario: Callable[[SimpleNamespace], Awaitable[None]]) -> None:
        async def main() -> None:
            async with started() as s, asyncio.timeout(30):
                await scenario(s)

        asyncio.run(main())

    return run


def shows(film: Film) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _: httpx.Response(200, stream=film, headers=MP4)


async def never(_: int) -> None:
    await asyncio.Event().wait()


def test_a_large_video_is_never_held_in_memory(play, films, immich) -> None:
    film = Film(4096)  # 256 MB
    immich.answer = shows(film)
    ahead = 0

    async def take(got: int) -> None:
        nonlocal ahead
        ahead = max(ahead, film.made - got // CHUNK)
        await asyncio.sleep(0)

    async def scenario(s) -> None:
        tab = Tab(take)
        tracemalloc.start()
        try:
            await s.get(f"/api/video/{films[0]}", tab)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert (tab.status, tab.got, tab.complete) == (200, 4096 * CHUNK, True)
        assert ahead == 1  # nothing is read from Immich before the browser has taken what came before
        assert peak < 8 * 1024 * 1024
        assert film.closed

    play(scenario)


def test_head_reads_nothing_of_the_video(play, films, immich) -> None:
    film = Film(4096)
    immich.answer = shows(film)

    async def scenario(s) -> None:
        tab = Tab()
        await s.get(f"/api/video/{films[0]}", tab, "HEAD")
        assert (tab.status, tab.got, tab.complete) == (200, 0, True)
        assert film.made == 0 and film.closed
        assert immich.requests[0].method == "GET"

    play(scenario)


def test_a_browser_that_leaves_frees_the_connection_and_the_slot(play, films, immich) -> None:
    url = f"/api/video/{films[0]}"

    async def scenario(s) -> None:
        # In the middle, once while Immich is slow and once while the browser itself is.
        for film, tab in ((Film(9, lambda k: never(k) if k else asyncio.sleep(0)), Tab()), (Film(9), Tab(never))):
            immich.answer = shows(film)
            for _ in range(video.MAX_STREAMS + 1):  # more often than there are slots: every one came back
                film.made, film.closed, tab.left, tab.asked = 0, False, asyncio.Event(), False
                tab.first = asyncio.Event()
                request = s.get(url, tab)
                while not film.made:
                    await asyncio.sleep(0)
                if tab.take is None:
                    await tab.first.wait()
                tab.left.set()
                await request
                assert film.closed and not tab.complete

    play(scenario)


def test_leaving_before_immich_answers_frees_the_slot_too(play, films, immich, monkeypatch) -> None:
    """Fast seeking: most requests are dropped before they have an answer, or even a slot."""
    running = most = 0
    release = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        nonlocal running, most
        running += 1
        most = max(most, running)
        try:
            await release.wait()
        finally:
            running -= 1
        return sends(b"at last")

    # The app's own transport calls the fake as a plain function; this one waits.
    monkeypatch.setattr(app_module, "Videos", lambda url, key, _: video.Videos(url, key, httpx.MockTransport(slow)))

    async def scenario(s) -> None:
        tabs = [Tab() for _ in range(40)]
        requests = [s.get(f"/api/video/{films[0]}", tab) for tab in tabs]
        while running < video.MAX_STREAMS:
            await asyncio.sleep(0)
        for tab in tabs[:-1]:
            tab.left.set()
        await asyncio.gather(*requests[:-1])
        assert most == video.MAX_STREAMS and all(tab.status == 0 for tab in tabs[:-1])
        while running != 1:  # the last one, which waited behind all of them, has its turn
            await asyncio.sleep(0)
        release.set()
        await requests[-1]
        assert (tabs[-1].status, tabs[-1].got, tabs[-1].complete) == (200, 7, True)

    play(scenario)


def test_a_fifth_video_waits_and_then_hears_busy(play, films, immich, monkeypatch) -> None:
    monkeypatch.setattr(video, "SLOT_WAIT_S", 0.05)

    async def scenario(s) -> None:
        immich.answer = lambda _: httpx.Response(200, stream=Film(9), headers=MP4)
        tabs = [Tab(never) for _ in range(video.MAX_STREAMS)]
        requests = [s.get(f"/api/video/{films[0]}", tab) for tab in tabs]
        while len(immich.requests) < video.MAX_STREAMS:
            await asyncio.sleep(0)
        late = Tab()
        await s.get(f"/api/video/{films[0]}", late)
        assert late.status == 503 and len(immich.requests) == video.MAX_STREAMS
        # The thumbnails have slots of their own.
        thumb = Tab()
        immich.answer = lambda _: httpx.Response(200, content=b"webp", headers={"Content-Type": "image/webp"})
        await s.get(f"/api/thumb/{films[0]}?v=1", thumb)
        assert (thumb.status, thumb.got) == (200, 4)
        for tab in tabs:
            tab.left.set()
        await asyncio.gather(*requests)

    play(scenario)


def test_waiting_thumbnails_do_not_hold_up_a_video(play, films, immich, monkeypatch) -> None:
    from constellation_api import thumbs

    async def stuck(_: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError("not reached")

    monkeypatch.setattr(app_module, "Immich", lambda url, key, _: thumbs.Immich(url, key, httpx.MockTransport(stuck)))

    async def scenario(s) -> None:
        waiting = [s.get(f"/api/thumb/{uuid}?v=1", Tab()) for uuid in films[:8]]
        await asyncio.sleep(0.05)
        tab = Tab()
        await s.get(f"/api/video/{films[0]}", tab)
        assert (tab.status, tab.complete) == (200, True) and not any(w.done() for w in waiting)
        for w in waiting:
            w.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)

    play(scenario)


def test_a_shutdown_ends_a_stream(play, films, immich) -> None:
    """The server cancels what still runs after its grace period; a cancelled stream leaves nothing open."""
    film = Film(9)
    immich.answer = shows(film)

    async def scenario(s) -> None:
        tab = Tab(never)
        request = s.get(f"/api/video/{films[0]}", tab)
        while not film.made:
            await asyncio.sleep(0)
        request.cancel()
        await asyncio.wait((request,))
        assert request.cancelled() and film.closed and not tab.complete

    play(scenario)


# ---- the time limits ----


class _Jump(selectors.DefaultSelector):
    """Where the event loop would wait for its next timer, the time jumps there instead."""

    now = 0.0

    def select(self, timeout: float | None = None) -> list:
        ready = super().select(0)
        if not ready:
            assert timeout is not None, "everything waits and no limit is running"
            self.now += timeout
        return ready


class _VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self._jump = _Jump()
        super().__init__(self._jump)

    def time(self) -> float:
        return self._jump.now


def in_virtual_time(main: Coroutine) -> None:
    asyncio.run(main, loop_factory=_VirtualLoop)


async def watch(transport: httpx.MockTransport, tab: Tab) -> float:
    """One stream, without the app around it: that uses threads, which a virtual clock does not wait for. How long it
    took, in virtual seconds."""
    videos = video.Videos("http://immich.test:2283", "a-key", transport)
    started = asyncio.get_running_loop().time()
    try:
        answer = video.VideoResponse(videos, "00000000-0000-4000-8000-000000000001", {})
        await answer({"type": "http", "method": "GET"}, tab.receive, tab.send)
    finally:
        await videos.close()
    return asyncio.get_running_loop().time() - started


def almost(limit: float) -> Callable[[int], Awaitable[None]]:
    return lambda _: asyncio.sleep(limit - 1)


def test_there_is_no_limit_on_a_long_video() -> None:
    async def main() -> None:
        # Both sides are as slow as they may be, for hours.
        film, tab = Film(200, almost(video.IMMICH_STALL_S)), Tab(almost(video.BROWSER_STALL_S))
        lasted = await watch(httpx.MockTransport(shows(film)), tab)
        assert (tab.status, tab.got, tab.complete, film.closed) == (200, 200 * CHUNK, True, True)
        assert lasted == pytest.approx(200 * (video.IMMICH_STALL_S + video.BROWSER_STALL_S - 2))

    in_virtual_time(main())


def test_a_stall_ends_the_stream() -> None:
    async def main() -> None:
        # Immich stops after the first chunk; the browser takes nothing at all.
        for film, tab, got, limit in (
            (Film(9, lambda k: never(k) if k else asyncio.sleep(0)), Tab(), CHUNK, video.IMMICH_STALL_S),
            (Film(9), Tab(never), 0, video.BROWSER_STALL_S),
        ):
            # It returns without the last message, so the server breaks the connection.
            assert await watch(httpx.MockTransport(shows(film)), tab) == pytest.approx(limit)
            assert (tab.status, tab.got, tab.complete, film.closed) == (200, got, False, True)

    in_virtual_time(main())


def test_immich_that_sends_no_headers_is_unavailable() -> None:
    async def silent(_: httpx.Request) -> httpx.Response:
        await never(0)
        raise AssertionError("not reached")

    async def main() -> None:
        tab = Tab()
        with pytest.raises(ApiError) as error:
            await watch(httpx.MockTransport(silent), tab)
        assert (error.value.code, tab.status) == ("immich_unavailable", 0)
        assert asyncio.get_running_loop().time() == pytest.approx(video.IMMICH_STALL_S)

    in_virtual_time(main())


# ---- which assets are videos ----


def test_the_videos_follow_the_served_versions(snapshot, films, caplog) -> None:
    good = SimpleNamespace(
        name=snapshot.version,
        folder=snapshot.folder,
        ids=b"".join(bytes.fromhex(u.replace("-", "")) for u in snapshot.uuids),
    )
    gone = SimpleNamespace(name="20991231T235959Z-abcdef", folder=snapshot.folder / "nope", ids=b"")
    ids = VideoIds()
    assert films[0] not in ids
    ids.follow((gone, good))
    assert all(u in ids for u in films) and sum(u in ids for u in snapshot.uuids) == len(films)
    assert "cannot be read" in caplog.text and str(snapshot.folder) not in caplog.text
    ids.follow(())
    assert films[0] not in ids


# ---- nothing private in a log ----


def test_no_id_in_a_log(play, films, immich, environ, caplog, monkeypatch) -> None:
    cli.setup_logging()
    caplog.set_level(logging.DEBUG, logger="constellation_api")
    url = f"/api/video/{films[0]}"

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    async def breaks(k: int) -> None:
        if k:
            raise httpx.ReadError(f"lost {url}")

    async def scenario(s) -> None:
        for answer in (down, lambda r: httpx.Response(403, text=str(r.url)), shows(Film(3, breaks)), shows(Film(3))):
            immich.answer = answer
            await s.get(url, Tab())

    play(scenario)
    text = caplog.text + "".join(str(r.__dict__) for r in caplog.records if r.name.startswith("constellation_api"))
    assert "GET /api/video/{uuid} 200" in text and "GET /api/video/{uuid} 502" in text
    assert "check the API key" in text and "in the middle of a video: ReadError" in text
    assert films[0] not in text and environ["STARLIGHTBOX_IMMICH_API_KEY"] not in text


def test_visibility_change_stops_an_open_video(play, films, immich, postgres, clocks) -> None:
    from uuid import UUID

    from constellation_api.search import VISIBILITY_S

    async def scenario(s) -> None:
        async def lock_after_first_chunk(k: int) -> None:
            if k == 1:
                postgres.invisible.add(UUID(films[0]))
                clocks.advance(VISIBILITY_S)
                probe = Tab()
                await s.get(f"/api/video/{films[0]}", probe, "HEAD")
                assert probe.status == 404

        film, tab = Film(3, lock_after_first_chunk), Tab()
        immich.answer = shows(film)
        await s.get(f"/api/video/{films[0]}", tab)
        assert film.closed and tab.got == CHUNK and not tab.complete

    play(scenario)

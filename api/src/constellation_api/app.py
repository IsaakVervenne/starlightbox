"""The HTTP application of docs/specs/api.md: §3 login, §5 healthz, §6 web build, §7 snapshots, §8 cells, §9 thumbs,
§10 search and similar photos, §13 the source manager (its routes are in :mod:`constellation_api.sources`), §14 videos,
§15 the one Immich account (:class:`constellation_api.store.Account`), §16 how far the first build is, §17 how the
builds go, and the street-level map of docs/specs/map-tiles.md.

:class:`Gate` wraps every route, and it is what makes the rest safe by default: without a valid session cookie only
``/login``, ``/logout`` and ``/healthz`` get through, so a route that is added later is behind the login unless
somebody opens it here. It also writes the access log, adds the security headers and turns a crash into an answer and
a log line without private data.

Search and similar photos (§10) are on when their settings are there (:mod:`constellation_api.config`);
``/api/current`` says which in ``features``, and a route that is off answers ``404 not_found``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import stat
import time
import traceback
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote

import httpx
from constellation_core import APP_NAME
from constellation_core.immich import version_text
from constellation_core.lockstate import read_pause_state
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from constellation_api.auth import (
    COOKIE,
    DEVICE_COOKIE,
    DEVICE_SECONDS,
    AccountSessions,
    Credentials,
    Lockout,
    Sessions,
    client_of,
    cookie_header,
    device_sessions,
    is_private,
    lockout_key,
    over_https,
    safe_next,
    same_origin,
)
from constellation_api.config import Settings
from constellation_api.errors import ERRORS, MESSAGES, ApiError, error_headers, error_response, language_of
from constellation_api.maptiles import map_routes, open_map
from constellation_api.pages import TEXTS, error_page, locked_text, login_page
from constellation_api.search import (
    Database,
    Finder,
    LockCheck,
    TextModel,
    Visibility,
    connect_from_environment,
    parse_k,
    parse_query,
)
from constellation_api.smart import SmartSearch
from constellation_api.sources import SourcesApi
from constellation_api.store import (
    NO_PROGRESS,
    SERVED_FILES,
    Account,
    Rechecks,
    ServerVersion,
    SnapshotStore,
    cells_body,
    parse_uuid,
    read_progress,
    status_body,
)
from constellation_api.thumbs import SIZES, Immich, ThumbCache
from constellation_api.video import VideoIds, Videos
from constellation_api.web import INDEX, list_build

log = logging.getLogger(__name__)
access_log = logging.getLogger("constellation_api.access")


#: The only paths that answer without a session.
OPEN_PATHS = frozenset(("/login", "/logout", "/healthz"))
HTML_PATHS = frozenset(("/", "/login"))

POLL_S = 30.0
#: While somebody looks at the page that waits, Immich is asked whose key it is this often and not only at each poll.
ASK_S = 10.0
LOGIN_BODY = 4 * 1024
CELLS_BODY = 16 * 1024
MAX_INDICES = 256
MAX_THUMB_VERSION = 0xFFFF_FFFF

#: How search by meaning works (Settings.search_by), for the log at start.
SEARCH_LINES = {
    "model": "search: with text vectors from Immich ML (STARLIGHTBOX_ML_URL)",
    "immich": "search: through Immich's API; the API key needs the permission asset.read",
    None: "search: off, because PGHOST, PGDATABASE and PGUSER are not all set",
}

READ = ["GET", "HEAD"]
IMMUTABLE = "private, max-age=31536000, immutable"
#: Short enough that a locked or deleted photo does not linger in the browser's cache for long, long enough that
#: browsing a view does not re-ask for every picture; ETag revalidates cheaply afterwards.
THUMB_CACHE_CONTROL = "private, max-age=900"
NO_STORE = {"Cache-Control": "no-store"}

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' blob: data:; media-src 'self'; worker-src 'self' blob:; "
    "connect-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
)


class Gate:
    """The outermost layer: session check, security headers, access log, last-resort error handling."""

    def __init__(self, app: ASGIApp, sessions: Sessions, settings: Settings) -> None:
        self.app = app
        self.sessions = sessions
        self.trusted = settings.trusted_proxies

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # lifespan; there is no websocket route, so the router closes one
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 0
        renewal: str | None = None

        async def send_out(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if headers.get("content-type", "").startswith("text/html"):
                    headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
                if renewal:
                    headers.append("Set-Cookie", renewal)
            await send(message)

        request = Request(scope, receive)
        app = self.app
        try:
            if scope["path"] not in OPEN_PATHS:
                session = self.sessions.check(request.cookies.get(COOKIE))
                if session is None:
                    app = _no_session(request)
                else:
                    # A page visit does not say that it came over HTTPS, so the session remembers it from the login.
                    secure = session.secure or client_of(request, self.trusted).https
                    if token := self.sessions.renewal(session, secure=secure):
                        renewal = cookie_header(token, secure=secure)
            await app(scope, receive, send_out)
        except ClientDisconnect:
            pass
        except Exception as exc:
            log.error("unexpected error: %s", _where(exc))
            if status:
                # Half an answer is on its way: only breaking the connection tells the client. `from None` keeps the
                # original message, which may hold a path or an id, out of the server's own traceback.
                raise RuntimeError("the response was cut off by an unexpected error") from None
            await error_response("internal", _language(Request(scope)))(scope, receive, send_out)
        finally:
            # The route's template, never the path: a path holds asset ids, a query string a search text.
            template = getattr(scope.get("route"), "path", "-")
            # Asked again and again by health checks (including the Compose GET /login from loopback) and first-map
            # polling.
            health_login = (
                scope["method"] == "GET"
                and scope["path"] == "/login"
                and status == 200
                and _is_loopback(client_of(request, self.trusted).ip)
            )
            level = logging.DEBUG if scope["path"] in ("/healthz", "/api/progress") or health_login else logging.INFO
            ms = (time.perf_counter() - started) * 1000
            access_log.log(level, "%s %s %d %.0f ms", scope["method"], template, status, ms)


def _is_loopback(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return (getattr(addr, "ipv4_mapped", None) or addr).is_loopback


def _no_session(request: Request) -> Response:
    """api.md §3.1: a page visit goes to the login and comes back; everything else is a 401."""
    if request.scope["path"] == "/" and request.method in READ:
        query = request.scope["query_string"].decode("latin-1")
        target = "/" + (f"?{query}" if query else "")
        return RedirectResponse(f"/login?next={quote(target, safe='')}", 303, NO_STORE)
    return error_response("unauthenticated", _language(request))


def _language(request: Request) -> str:
    """The language of the pages and messages: what the browser asks for (errors.py)."""
    return language_of(request.headers.get("accept-language"))


def _where(exc: Exception) -> str:
    """The type and the place of an error, without its message: that may hold a path, an id or a value."""
    frames = traceback.extract_tb(exc.__traceback__)
    place = " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(frames[-3:]))
    return f"{type(exc).__name__} at {place}"


async def _body(request: Request, limit: int) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise ApiError("too_large")
    return bytes(body)


def _login_form(body: bytes) -> dict[str, str] | None:
    """The fields of the login form, or None when it is not one. No error in here may repeat what was typed."""
    try:
        pairs = parse_qsl(body.decode("ascii"), keep_blank_values=True, errors="strict", max_num_fields=3)
    except ValueError:
        return None
    form = dict(pairs)
    good = len(form) == len(pairs) and {"password"} <= set(form) <= {"username", "password", "next"}
    return form if good else None


def _cells_request(body: bytes) -> tuple[str, list[int]]:
    """``{version, indices}`` as api.md §8.1 allows it. Raises :class:`ApiError`."""
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        raise ApiError("bad_request") from None
    if not isinstance(value, dict) or set(value) != {"version", "indices"}:
        raise ApiError("bad_request")
    version, indices = value["version"], value["indices"]
    # type() and not isinstance(): JSON's true is a Python int, and 7.0 is not an index.
    if not isinstance(version, str) or not isinstance(indices, list) or any(type(i) is not int for i in indices):
        raise ApiError("bad_request")
    if not indices:
        raise ApiError("bad_request")
    if len(indices) > MAX_INDICES:
        raise ApiError("too_many_indices")
    return version, indices


def _etag_matches(request: Request, etag: str) -> bool:
    tags = [tag.strip().removeprefix("W/") for tag in request.headers.get("if-none-match", "").split(",")]
    return etag in tags or "*" in tags


def _not_modified(etag: str, cache: str) -> Response:
    return Response(status_code=304, headers={"ETag": etag, "Cache-Control": cache})


def _file(request: Request, path: Path, media_type: str, etag: str, cache: str, gone: str, **extra: str) -> Response:
    """A file with its ETag, or 304; ``gone`` is the error when the file is no longer there. A symlink counts as gone:
    it could lead to any file this process can read."""
    try:
        info = path.lstat()
    except OSError:
        raise ApiError(gone) from None
    if not stat.S_ISREG(info.st_mode):
        raise ApiError(gone)
    if _etag_matches(request, etag):
        return _not_modified(etag, cache)
    headers = {"ETag": etag, "Cache-Control": cache, **extra}
    return FileResponse(path, headers=headers, media_type=media_type, stat_result=info)


def create_app(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    ml_transport: httpx.AsyncBaseTransport | None = None,
    connect: Callable[[], Any] = connect_from_environment,
    now: Callable[[], float] = time.time,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """The application. ``transport`` (a fake Immich), ``ml_transport`` (a fake Immich ML), ``connect`` (a fake
    Postgres) and the two clocks are for tests.

    State that must be in one place (lock-out, the argon2 lock, the cache's size) lives in this process, so the server
    runs with exactly one worker.
    """
    account = Account(settings.owner, settings.database)
    sessions = AccountSessions(settings.session_secret, now, account, settings.immich_api_key)
    devices = device_sessions(settings.session_secret, now)
    credentials = Credentials(settings.user, settings.password_hash)
    lockout = Lockout(clock)
    one_login = asyncio.Lock()
    snapshots = settings.data / "snapshots"
    store = SnapshotStore(snapshots, account.allows, clock)
    cells_dir = settings.data / "cells"
    immich = Immich(settings.immich_url, settings.immich_api_key, transport)
    cache = ThumbCache(settings.thumb_cache, settings.thumb_cache_bytes)
    videos = Videos(settings.immich_url, settings.immich_api_key, transport)
    video_ids = VideoIds()
    build = list_build(settings.web)
    #: The optional parts of the contract this server has (api.md §7.2); the web app hides what is off.
    map_tiles = open_map(settings.map_file)
    features = {
        "search": settings.search,
        "similar": settings.similar,
        "sources": settings.database,
        "map": map_tiles is not None,
    }
    log.info(SEARCH_LINES[settings.search_by])
    model = TextModel(settings.ml_url, ml_transport) if settings.search_by == "model" and settings.ml_url else None
    smart = None
    if settings.search_by == "immich":
        smart = SmartSearch(settings.immich_url, settings.immich_api_key, transport)
    rechecks = Rechecks(clock)
    server_version = ServerVersion(settings.immich_url, transport, clock)

    def owner_now(cursor: Any) -> Any:
        """Whose photos, asked before every query, so also the moment to look what can still be read (§17)."""
        rechecks.look(cursor)
        return account.owner(cursor)

    database = Database(connect, owner_now) if settings.database else None
    visibility = Visibility(database, store, clock) if database is not None else None
    sources = SourcesApi(settings.sources, database, store, same_origin, lambda: account.confirmed, snapshots, clock)

    def no_map() -> ApiError:
        """Why there is nothing to show: "being built" would be wrong when a build cannot help."""
        nobody = store.withheld or account.unknown or account.trouble is not None
        return ApiError("account_unknown" if nobody else "no_snapshot")

    def on_the_map() -> frozenset[bytes]:
        versions = store.versions  # once: a refresh in another thread can empty it
        if not versions:
            raise no_map()
        return versions[0].known

    finder = None
    if database is not None:
        lock = LockCheck(lambda: read_pause_state(settings.pause_file, now()))
        finder = Finder(
            database,
            model,
            lock,
            lambda: store.versions[0].copies if store.versions else {},
            smart,
            on_the_map,
            lambda: store.hidden,
        )

    one_ask = asyncio.Lock()
    asked_at = float("-inf")
    legacy_pictures = cache.has_legacy  # until the first cleanup of the cache
    one_refresh = asyncio.Lock()  # the poll, and the page that waits for the first map
    prune_lock = asyncio.Lock()
    prune_tasks: set[asyncio.Task[None]] = set()
    pruned_generation = -1

    def refresh() -> None:
        store.refresh()
        video_ids.follow(store.versions)

    async def prune_cache(unedited: set[bytes] | None = None) -> None:
        nonlocal pruned_generation
        # Without an account no map is served. That does not make its pictures old: Immich may only be starting.
        if account.confirmed is None:
            return
        async with prune_lock:
            while pruned_generation != store.generation:
                generation = store.generation
                await run_in_threadpool(cache.prune, store.kept_thumbs, unedited)
                pruned_generation = generation

    def schedule_prune() -> None:
        if pruned_generation == store.generation:
            return
        task = asyncio.create_task(prune_cache())
        prune_tasks.add(task)
        task.add_done_callback(prune_tasks.discard)

    async def check_visibility() -> None:
        # The others go on with the last answer: a slow database or a new map must not hold up every picture.
        if visibility is None or one_refresh.locked():
            return
        async with one_refresh:
            if await visibility.refresh():
                schedule_prune()

    async def follow() -> None:
        """Whose photos to show (§15), then what there is of them."""
        nonlocal asked_at, legacy_pictures
        # Before Immich can say that the account is another one: this writes down whose the present rules are.
        await run_in_threadpool(sources.settle)
        if not one_ask.locked():
            async with one_ask:
                await account.ask(settings.immich_url, settings.immich_api_key, snapshots, transport)
                asked_at = clock()
        async with one_refresh:
            await run_in_threadpool(refresh)
            if account.unproven and database is not None:
                with suppress(ApiError):  # it is in the log; the next poll tries again
                    await database.run(lambda cursor, owner: None)
                await run_in_threadpool(refresh)
            unedited = set() if legacy_pictures else None
            if visibility is not None:
                await visibility.refresh(unedited)
        await run_in_threadpool(sources.settle)
        await prune_cache(unedited)
        if account.confirmed is not None:
            legacy_pictures = False

    async def poll() -> None:
        while True:
            await asyncio.sleep(POLL_S)
            try:
                await follow()
            except Exception as exc:  # or the API would never look again
                log.error("unexpected error while following the snapshots: %s", _where(exc))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await follow()  # before the first request, so a restart never answers no_snapshot
        polling = asyncio.create_task(poll())
        try:
            yield
        finally:
            polling.cancel()
            with suppress(asyncio.CancelledError):
                await polling
            for task in list(prune_tasks):
                task.cancel()
            if prune_tasks:
                await asyncio.gather(*prune_tasks, return_exceptions=True)
            await immich.close()
            await videos.close()
            if model is not None:
                await model.close()
            if smart is not None:
                await smart.close()
            if database is not None:
                await run_in_threadpool(database.close)
            if map_tiles is not None:
                map_tiles.close()

    # ---- §3: login and logout ----

    async def login(request: Request) -> Response:
        client = client_of(request, settings.trusted_proxies)
        language = _language(request)
        text = TEXTS[language]
        form_page = partial(
            login_page,
            language=language,
            private=is_private(request, client),
            ask_user=bool(settings.user),
            https_url=settings.https_url,
        )
        if request.method != "POST":
            target = safe_next(request.query_params.get("next"))
            if sessions.check(request.cookies.get(COOKIE)):
                return RedirectResponse(target, 303, NO_STORE)
            return form_page(next_path=target)

        if not same_origin(request):
            # Another site, or a proxy for plain HTTP that does not pass Host on. No names: a request wrote them.
            log.warning("login refused: neither Sec-Fetch-Site nor Host says that it came from this app's own page")
            raise ApiError("bad_origin")
        # A browser that signed in here before counts for itself, everybody else counts per address.
        device = devices.check(request.cookies.get(DEVICE_COOKIE))
        who = f"device {device.id.hex()}" if device else lockout_key(client.ip)

        def again(status: int, message: str, **more: Any) -> Response:
            more = {"next_path": "/", **more}
            return form_page(status=status, error=message, **more)

        def locked(wait: int, next_path: str = "/") -> Response:
            return again(429, locked_text(language, wait), next_path=next_path, headers={"Retry-After": str(wait)})

        if wait := lockout.wait(who):
            return locked(wait)
        try:
            form = _login_form(await _body(request, LOGIN_BODY))
        except ApiError:
            return again(413, MESSAGES[language]["bad_request"])
        if form is None:
            return again(400, MESSAGES[language]["bad_request"])
        target = safe_next(form.get("next"))
        # One argon2 at a time: each takes 64 MB, and a burst of tries must not eat the server's memory.
        async with one_login:
            # Again, now that it is this request's turn: the tries before it have been counted meanwhile.
            if wait := lockout.wait(who):
                return locked(wait, target)
            user = form.get("username", "")
            if not await run_in_threadpool(credentials.check, user, form["password"]):
                lockout.failed(who)
                log.warning("failed login")
                return again(401, text["wrong" if settings.user else "wrong_password"], next_path=target, user=user)
            lockout.clear(who)
        secure = over_https(request, client)
        answer = RedirectResponse(target, 303, NO_STORE)
        answer.headers.append("Set-Cookie", cookie_header(sessions.issue(secure=secure), secure=secure))
        known = devices.issue(device.id if device else None)
        cookie = cookie_header(known, secure=secure, max_age=DEVICE_SECONDS, name=DEVICE_COOKIE, path="/login")
        answer.headers.append("Set-Cookie", cookie)
        return answer

    async def logout(request: Request) -> Response:
        client = client_of(request, settings.trusted_proxies)
        if not same_origin(request):
            raise ApiError("bad_origin")
        headers = {**NO_STORE, "Set-Cookie": cookie_header("", secure=over_https(request, client), max_age=0)}
        return RedirectResponse("/login", 303, headers)

    # ---- §5: healthz ----

    async def healthz() -> Response:
        good = store.healthy
        return PlainTextResponse("ok" if good else "degraded", 200 if good else 503, NO_STORE)

    # ---- §6: the web build ----

    async def web_file(request: Request) -> Response:
        path = request.scope["path"]
        file = build.get(f"/{INDEX}" if path == "/" else path)
        if file is None:
            raise ApiError("not_found")
        cache = "private, max-age=86400"
        if path == "/":
            cache = "no-cache"
        elif path.startswith("/assets/"):
            cache = IMMUTABLE
        return _file(request, file.path, file.media_type, file.etag, cache, "not_found")

    # ---- §7: snapshots ----

    async def snapshot_file(request: Request, version: str, file: str) -> Response:
        served = store.get(version)
        if served is None:
            raise ApiError("snapshot_gone")
        if file not in SERVED_FILES:
            raise ApiError("not_found")
        extra = {"Content-Encoding": "gzip"} if file.endswith(".json.gz") else {}
        media_type = "application/octet-stream" if file.endswith(".bin") else "application/json"
        # A version never changes, so its name is as good as a hash of the file.
        return _file(request, served.folder / file, media_type, f'"{version}"', IMMUTABLE, "snapshot_gone", **extra)

    async def current() -> Response:
        versions = [v.name for v in store.versions]
        if not versions:
            raise no_map()
        return JSONResponse(
            {
                "version": versions[0],
                "manifest": f"/snapshots/{versions[0]}/manifest.json",
                "versions": versions,
                "immich": settings.immich_public_url,
                "features": features,
            },
            headers=NO_STORE,
        )

    # ---- §16: how far the first build is ----

    async def progress() -> Response:
        if not store.versions:
            # Not only at the next poll: somebody is looking at the page that waits. Without a map this reads one link.
            if account.confirmed is None and clock() - asked_at >= ASK_S:
                await follow()
            async with one_refresh:
                await run_in_threadpool(refresh)
                if visibility is not None:
                    await visibility.refresh()
                schedule_prune()
        if store.versions:
            body = {"ready": True, "stage": "done", "photos": None, "waiting": None, "tables": []}
        else:
            body = {"ready": False, **await run_in_threadpool(read_progress, settings.data)}
            if account.trouble is not None:  # as long as this is so, no map of the builder can be shown
                body = {"ready": False, **NO_PROGRESS, "stage": account.trouble}
            # The builder's own word is better, unless it is of before this start.
            elif body["stage"] in ("starting", "done"):
                if account.unknown:
                    body["stage"] = "account"
                elif store.withheld:  # a map and counts of another account; the build that replaces them comes now
                    body = {"ready": False, **NO_PROGRESS, "stage": "starting"}
            elif body["stage"] == "failed" and await run_in_threadpool(sources.damaged):
                body["stage"] = "sources"
            if body["stage"] == "version" and (version := await server_version.get()):
                body["version"] = version_text(version)
        return JSONResponse(body, headers=NO_STORE)

    # ---- §17: how the builds go ----

    async def status() -> Response:
        version = await server_version.get()
        served = store.versions[0] if store.versions else None
        schema_lost = visibility.schema_lost if visibility is not None else None
        damaged = await run_in_threadpool(sources.damaged)
        body = await run_in_threadpool(
            status_body, snapshots, served, version, settings.setup_command, schema_lost, damaged
        )
        return JSONResponse(body, headers=NO_STORE)

    def only_the_map(body: dict[str, Any], k: int) -> dict[str, Any]:
        # SQL still finds photos that Sources excluded from the new map.
        if not store.versions and not rechecks.stacks_off:
            return body
        return {"k": k, "results": [r for r in body["results"] if store.knows(r["id"])][:k]}

    # ---- §8: cells ----

    async def cells(request: Request) -> Response:
        if not same_origin(request):
            raise ApiError("bad_origin")
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise ApiError("bad_content_type")
        body = await _body(request, CELLS_BODY)
        if not store.versions:
            raise no_map()
        name, indices = _cells_request(body)
        version = store.get(name)
        if version is None:
            raise ApiError("snapshot_gone")
        if len(set(indices)) != len(indices) or not all(0 <= i < version.n for i in indices):
            raise ApiError("bad_index")
        while True:
            await check_visibility()
            if store.get(name) is not version:
                raise ApiError("snapshot_gone")
            generation = store.generation
            data = await run_in_threadpool(cells_body, version, indices, cells_dir, store.hidden)
            if generation == store.generation:
                break
        return Response(data, media_type="application/octet-stream", headers=NO_STORE)

    # ---- §9: thumbnails ----

    async def thumb(request: Request, uuid: str) -> Response:
        size = request.query_params.get("size", "thumbnail")
        if size not in SIZES:
            raise ApiError("bad_size")
        v_text = request.query_params.get("v", "")
        if not (v_text.isascii() and v_text.isdigit() and len(v_text) <= 10 and int(v_text) <= MAX_THUMB_VERSION):
            raise ApiError("bad_version")
        v = int(v_text)
        asset = parse_uuid(uuid)
        await check_visibility()
        # The key could fetch any photo; only those in a served snapshot and still visible may pass.
        if asset is None or not store.knows(asset):
            raise ApiError("unknown_asset")
        etag = f'"{size}-{v:08x}-e"'
        if _etag_matches(request, etag):
            return _not_modified(etag, THUMB_CACHE_CONTROL)
        image = await run_in_threadpool(cache.get, asset, size, v)
        if image is None:
            image = await immich.image(asset, size)
            if not store.knows(asset):
                raise ApiError("unknown_asset")
            await run_in_threadpool(cache.put, asset, size, v, image, store.knows)
        if not store.knows(asset):
            raise ApiError("unknown_asset")
        data, media_type = image
        return Response(data, media_type=media_type, headers={"ETag": etag, "Cache-Control": THUMB_CACHE_CONTROL})

    # ---- §10: search and similar photos ----

    async def search(request: Request) -> Response:
        if finder is None or not settings.search:
            raise ApiError("not_found")
        text = parse_query(request.query_params)
        k = parse_k(request.query_params)
        await check_visibility()
        body, timing = await finder.search(text, k, _language(request))
        return JSONResponse(only_the_map(body, k), headers={**NO_STORE, "Server-Timing": timing})

    async def similar(request: Request, uuid: str) -> Response:
        if finder is None:
            raise ApiError("not_found")
        asset = parse_uuid(uuid)
        if asset is None:
            raise ApiError("unknown_asset")
        k = parse_k(request.query_params)
        await check_visibility()
        if not store.knows(asset):
            raise ApiError("unknown_asset")
        body, timing = await finder.similar(asset, 2 * k if rechecks.stacks_off else k)
        if not store.knows(asset):
            raise ApiError("unknown_asset")
        return JSONResponse(only_the_map(body, k), headers={**NO_STORE, "Server-Timing": timing})

    # ---- §14: videos ----

    async def video(request: Request, uuid: str) -> Response:
        asset = parse_uuid(uuid)
        await check_visibility()
        # As for the thumbnails: only what a served snapshot still shows may pass, and here only a video.
        if asset is None or not store.knows(asset) or asset not in video_ids:
            raise ApiError("unknown_asset")
        return videos.answer(request, asset, lambda: store.knows(asset) and asset in video_ids)

    # ---- Errors (§2) ----

    def answer_error(request: Request, code: str, headers: dict[str, str] | None = None) -> Response:
        language = _language(request)
        if request.scope["path"] in HTML_PATHS and code != "bad_origin":
            message = MESSAGES[language][code]
            return error_page(ERRORS[code], message, {**error_headers(code), **(headers or {})}, language=language)
        response = error_response(code, language)
        response.headers.update(headers or {})
        return response

    async def on_api_error(request: Request, exc: ApiError) -> Response:
        return answer_error(request, exc.code)

    async def on_http_error(request: Request, exc: HTTPException) -> Response:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "bad_request")
        return answer_error(request, code, dict(exc.headers or {}))

    async def on_invalid(request: Request, _: RequestValidationError) -> Response:
        return answer_error(request, "bad_request")

    app = FastAPI(
        title=APP_NAME,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
        exception_handlers={
            ApiError: on_api_error,
            HTTPException: on_http_error,
            RequestValidationError: on_invalid,
        },
    )
    routes: list[tuple[str, Callable[..., Any], list[str]]] = [
        ("/login", login, [*READ, "POST"]),
        ("/logout", logout, ["POST"]),
        ("/healthz", healthz, READ),
        ("/api/current", current, READ),
        ("/api/progress", progress, READ),
        ("/api/status", status, READ),
        ("/api/cells", cells, ["POST"]),
        ("/api/thumb/{uuid}", thumb, READ),
        ("/api/video/{uuid}", video, READ),
        ("/api/search", search, READ),
        ("/api/similar/{uuid}", similar, READ),
        *sources.routes(),
        *map_routes(map_tiles),
        ("/snapshots/{version}/{file}", snapshot_file, READ),
        ("/", web_file, READ),
        ("/assets/{file}", web_file, READ),
        # The other files at the root of the build, one route each: a catch-all would hide a wrong method elsewhere.
        *((url, web_file, READ) for url in build if url.count("/") == 1 and url != f"/{INDEX}"),
    ]
    for path, endpoint, methods in routes:
        app.add_api_route(path, endpoint, methods=methods, response_model=None)
    app.add_middleware(Gate, sessions=sessions, settings=settings)
    return app

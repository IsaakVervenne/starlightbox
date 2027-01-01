"""What the API tests share: the fixture snapshot as a data folder, a tiny web build, a fake Immich, a fake Immich ML,
a fake Postgres that records every statement, the pause file and the app.

Nothing here opens a socket: the app runs in Starlette's test client, Immich and Immich ML are ``httpx.MockTransport``s
and Postgres is a recording fake connection.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest
from argon2 import PasswordHasher
from constellation_api.app import create_app
from constellation_api.auth import AccountSessions
from constellation_api.config import Settings, load_settings
from constellation_api.search import SESSION_SQL, VISIBLE_HITS_SQL
from constellation_api.store import Account
from constellation_core import immich as sql
from constellation_core.snapshot import check_snapshot, read_captions, read_file, read_sections, uuid_text
from starlette.testclient import TestClient

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "snapshot-2000"
USER = "the-user-name"
PASSWORD = "correct horse battery"
# argon2id with the smallest cost it allows: the tests check the flow, not the strength.
PASSWORD_HASH = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
#: The account all photos of these tests belong to; test_api_owner.py has a second one.
OWNER = UUID("00000000-0000-4000-8000-00000000ffff")
LAN = "http://192.0.2.10:2290"
WEBP = b"RIFF\x04\x00\x00\x00WEBP"


def immich_answer(request: httpx.Request | None) -> httpx.Response:
    """A thumbnail, or a video for the playback route."""
    if request is not None and request.url.path.endswith("/video/playback"):
        # stream= and not content=: httpx counts the latter as read already, and the API passes the raw stream on.
        headers = {"Content-Type": "video/mp4", "Content-Length": "7"}
        return httpx.Response(200, stream=httpx.ByteStream(b"a video"), headers=headers)
    return httpx.Response(200, content=WEBP, headers={"Content-Type": "image/webp"})


@dataclass
class FakeImmich:
    """Records every request; ``answer`` decides what comes back."""

    requests: list[httpx.Request] = field(default_factory=list)
    answer: Callable[[httpx.Request], httpx.Response] = immich_answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.answer(request)


#: The fake text vector: 1024 numbers, as Immich ML sends them (a JSON string inside JSON).
VECTOR = [((i * 37) % 101 - 50) / 1000 for i in range(1024)]
VECTOR_TEXT = "[" + ",".join(repr(float(v)) for v in VECTOR) + "]"


def predict_answer(values: list[Any] = VECTOR) -> httpx.Response:
    return httpx.Response(200, json={"clip": json.dumps(values)})


@dataclass
class FakeModel:
    """Immich ML: records every request; ``answer`` decides what comes back (it may raise, or be async)."""

    requests: list[httpx.Request] = field(default_factory=list)
    answer: Callable[[httpx.Request], Any] = lambda _: predict_answer()

    # For the tests, which cannot import this module (pytest's importlib mode).
    VECTOR = VECTOR
    VECTOR_TEXT = VECTOR_TEXT
    reply = staticmethod(predict_answer)

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        self.requests.append(request)
        answer = self.answer(request)
        if hasattr(answer, "__await__"):
            answer = await answer
        return answer


class FakeCursor:
    def __init__(self, db: FakePostgres, conn: FakeConnection) -> None:
        self.db, self.conn = db, conn
        self.connection = conn  # psycopg's name for it; core notes per connection what cannot be read
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def execute(self, query: str, params: Any = None) -> None:
        assert not self.conn.closed
        self.db.statements.append((query, params))
        if failure := self.db.fail.get(query):
            raise failure
        self._rows = list(self.db.answer(query, params))

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows.pop(0) if self._rows else None

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        out, self._rows = self._rows[:size], self._rows[size:]
        return out


class FakeConnection:
    def __init__(self, db: FakePostgres) -> None:
        self.db = db
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.db, self)

    def close(self) -> None:
        self.closed = True


@dataclass
class FakePostgres:
    """Immich's Postgres as the role sees it: the catalogue of ``expected_schema()``, and ``nearest`` and
    ``embeddings`` (asset id → vector text, missing → no row) for the search queries. Records every statement."""

    nearest: list[tuple[Any, float]] = field(default_factory=list)
    embeddings: dict[UUID, str] = field(default_factory=dict)
    #: Assets returned by ``VISIBLE_IDS_SQL`` (minus ``invisible``).
    visible: list[UUID] = field(default_factory=list)
    #: Assets the visibility filter (and the hits of Immich's own search) leaves out.
    invisible: set[UUID] = field(default_factory=set)
    facts: sql.SchemaFacts = field(default_factory=sql.expected_schema)
    #: statement → the exception it raises
    fail: dict[str, Exception] = field(default_factory=dict)
    connect_error: Exception | None = None
    statements: list[tuple[str, Any]] = field(default_factory=list)
    connections: list[FakeConnection] = field(default_factory=list)

    def connect(self) -> FakeConnection:
        if self.connect_error is not None:
            raise self.connect_error
        conn = FakeConnection(self)
        self.connections.append(conn)
        return conn

    def answer(self, query: str, params: Any) -> list[tuple[Any, ...]]:
        f = self.facts
        if query == SESSION_SQL:
            return []
        if query == sql.SHOW_READ_ONLY_SQL:
            return [(f.transaction_read_only,)]
        if query == sql.ROLE_CONFIG_SQL:
            return [(f.role_config,)]
        if query == sql.GRANTS_SQL:
            g = f.grants.get(params[0].removeprefix("public."))
            if g is None or not g.exists:
                return [(False, None, None, None, None, None)]
            return [(True, g.select, g.insert, g.update, g.delete, g.truncate)]
        if query == sql.COLUMNS_SQL:
            return [(t, c, u) for t, cols in f.columns.items() for c, u in cols.items()]
        if query == sql.EMBEDDING_TYPE_SQL:
            return [(f.embedding_type,)]
        if query == sql.PERSON_KEY_SQL:
            return [(f.person_key,)]
        if query == sql.OWNERS_SQL:
            return [(OWNER,)]
        if query == sql.ANY_EMBEDDING_SQL:
            return [(VECTOR_TEXT,)]
        if query == sql.NEAREST_SQL:
            return self.nearest[: params["k"]]
        if query == VISIBLE_HITS_SQL:
            return [(i,) for i in reversed(params["ids"]) if i not in self.invisible]
        if query in (sql.VISIBLE_IDS_SQL, sql.VISIBLE_IDS_SQL.replace(sql.STACK_RULE, "true")):
            return [(i,) for i in self.visible if i not in self.invisible]
        if query == sql.EMBEDDING_OF_SQL:
            vector = self.embeddings.get(params["id"])
            return [] if vector is None else [(vector,)]
        # The source manager: an empty library of choices; test_api_sources.py answers with rows.
        if query == sql.SUMMARY_SQL:
            return [(0, 0, None, None)]
        if query in (sql.FOLDERS_SQL, sql.PEOPLE_COUNTS_SQL):
            return []
        raise AssertionError("unexpected statement")

    def sql(self, query: str) -> list[Any]:
        """The parameters of every run of ``query``, in order."""
        return [params for q, params in self.statements if q == query]


@dataclass
class LockFile:
    """The lock helper's state file (lock-helper.md §2), written as the helper would, at the app's wall-clock time."""

    path: Path
    clocks: Clocks

    def set(self, state: str, age: float = 0) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"state": state, "at": int(self.clocks.wall - age)}))


@dataclass
class Clocks:
    """Both clocks of the app, moved by hand."""

    wall: float = 1_800_000_000.0
    steady: float = 1000.0

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.steady += seconds


@pytest.fixture(scope="session")
def snapshot() -> SimpleNamespace:
    """The committed synthetic snapshot: its version, asset ids, thumb versions, flags, captions and people's names."""
    folder = FIXTURE / (FIXTURE / "current").readlink()
    manifest = check_snapshot(folder)
    files = manifest["files"]
    ids = read_sections(read_file(folder, manifest, "ids.bin"), files["ids.bin"])["ids"]
    points = read_sections(read_file(folder, manifest, "points.bin"), files["points.bin"])
    n = manifest["counts"]["points"]
    return SimpleNamespace(
        version=folder.name,
        folder=folder,
        n=n,
        uuids=[uuid_text(ids[16 * i : 16 * i + 16]) for i in range(n)],
        thumb_versions=points["thumbVersion"],
        flags=points["flags"],
        captions=read_captions(read_file(folder, manifest, "captions.json.gz"), n),
        people=[p["name"] for p in manifest["dictionaries"]["people"] if p["name"]],
    )


@pytest.fixture
def data(tmp_path: Path, snapshot: SimpleNamespace) -> Path:
    """``<data>`` as the builder leaves it: one version, ``current``, the mark of the account and the fixture's 32 cells
    under their names."""
    root = tmp_path / "data"
    (root / "cells").mkdir(parents=True)
    shutil.copytree(snapshot.folder, root / "snapshots" / snapshot.version)
    (root / "snapshots" / "current").symlink_to(snapshot.version)
    (root / "snapshots" / sql.OWNER_FILE).write_text(json.dumps({"format": 1, "owner": sql.owner_mark(OWNER)}))
    for i, uuid in enumerate(snapshot.uuids):
        cell = FIXTURE / "cell-cache" / f"{uuid}.webp"
        if cell.exists():
            shutil.copy(cell, root / "cells" / f"{uuid}-{snapshot.thumb_versions[i]:08x}.webp")
    (root / "secret.txt").write_text("outside")
    return root


@pytest.fixture
def web(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>the web build</title>")
    (dist / "assets" / "index-abc123.js").write_text("console.log('the web build')")
    (dist / "robots.txt").write_text("the web build")
    return dist


@pytest.fixture
def environ(tmp_path: Path, data: Path, web: Path) -> dict[str, str]:
    """Every setting the API needs, search and similar included (the database and Immich ML are fakes)."""
    return {
        "STARLIGHTBOX_USER": USER,
        "STARLIGHTBOX_PASSWORD_HASH": PASSWORD_HASH,
        "STARLIGHTBOX_SESSION_SECRET": "0123456789abcdef" * 4,
        "STARLIGHTBOX_IMMICH_URL": "http://immich.test:2283",
        "STARLIGHTBOX_IMMICH_API_KEY": "the-immich-key",
        "IMMICH_PUBLIC_URL": "http://192.0.2.10:2283/",
        "STARLIGHTBOX_OWNER_ID": str(OWNER),
        "STARLIGHTBOX_DATA": str(data),
        "STARLIGHTBOX_THUMB_CACHE": str(tmp_path / "thumbs"),
        "STARLIGHTBOX_WEB": str(web),
        "STARLIGHTBOX_TRUSTED_PROXIES": "198.51.100.2",
        "PGHOST": "postgres.test",
        "PGDATABASE": "immich",
        "PGUSER": "constellation_ro",
        "PGPASSWORD": "the-database-password",
        "STARLIGHTBOX_ML_URL": "http://ml.test:3003",
        "STARLIGHTBOX_LOCK_STATE": str(tmp_path / "lock" / "lock-state"),
        "STARLIGHTBOX_SOURCES": str(tmp_path / "sources" / "sources.json"),
    }


@pytest.fixture
def owner() -> UUID:
    return OWNER


@pytest.fixture
def settings(environ: dict[str, str]) -> Settings:
    # The source rules' folder, as compose mounts it (writable for the API).
    Path(environ["STARLIGHTBOX_SOURCES"]).parent.mkdir(parents=True, exist_ok=True)
    return load_settings(environ)


@pytest.fixture
def immich() -> FakeImmich:
    return FakeImmich()


@pytest.fixture
def clocks() -> Clocks:
    return Clocks()


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


@pytest.fixture
def postgres(snapshot: SimpleNamespace) -> FakePostgres:
    """By default the first 80 points of the fixture, nearest first, and every point with an embedding."""
    ids = [UUID(u) for u in snapshot.uuids]
    manifest = check_snapshot(snapshot.folder)
    folded = read_sections(read_file(snapshot.folder, manifest, "copies.bin"), manifest["files"]["copies.bin"])[
        "folded"
    ]
    return FakePostgres(
        nearest=[(ids[i], 0.1 + i / 1000) for i in range(80)],
        embeddings=dict.fromkeys(ids, VECTOR_TEXT),
        visible=ids + [UUID(bytes=folded[i : i + 16]) for i in range(0, len(folded), 16)],
    )


@pytest.fixture
def lock(settings: Settings, clocks: Clocks) -> LockFile:
    """``free`` and fresh, as a running helper leaves it while nothing pauses."""
    state = LockFile(settings.pause_file, clocks)
    state.set("free")
    return state


@pytest.fixture
def make_app(
    settings: Settings, immich: FakeImmich, model: FakeModel, postgres: FakePostgres, lock: LockFile, clocks: Clocks
) -> Callable:
    def make(**changes):
        return create_app(
            replace(settings, **changes),
            transport=httpx.MockTransport(immich),
            ml_transport=httpx.MockTransport(model),
            connect=postgres.connect,
            now=lambda: clocks.wall,
            clock=lambda: clocks.steady,
        )

    return make


@pytest.fixture
def browser() -> Iterator[Callable]:
    """``browser(app, ip)``: a client that runs the app's start-up, follows no redirect and keeps its cookies."""
    opened: list[TestClient] = []

    def make(app, ip: str = "192.0.2.20", base: str = LAN, start: bool = True) -> TestClient:
        client = TestClient(
            app, base_url=base, client=(ip, 50000), follow_redirects=False, raise_server_exceptions=False
        )
        if start:
            client.__enter__()
            opened.append(client)
        return client

    yield make
    for client in opened:
        client.__exit__(None, None, None)


@pytest.fixture
def anonymous(make_app: Callable, browser: Callable) -> TestClient:
    return browser(make_app())


@pytest.fixture
def client(anonymous: TestClient) -> TestClient:
    """A logged-in browser."""
    assert log_in(anonymous).status_code == 303
    return anonymous


def log_in(client: TestClient, password: str = PASSWORD, **more) -> httpx.Response:
    data = {"username": USER, "password": password, "next": "/"} | more.pop("data", {})
    return client.post("/login", data=data, **more)


@pytest.fixture(name="log_in")
def log_in_fixture() -> Callable:
    return log_in


@pytest.fixture
def session_token() -> Callable[[Settings, float], str]:
    """A session as the app itself signs it at ``wall``, for the account of the settings."""

    def token(settings: Settings, wall: float) -> str:
        account = Account(settings.owner, settings.database)
        return AccountSessions(settings.session_secret, lambda: wall, account, settings.immich_api_key).issue()

    return token

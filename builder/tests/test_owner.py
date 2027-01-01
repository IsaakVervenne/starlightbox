"""One Immich account per installation: who it is, two owners in one library, a data folder that changes hands.

The two-owner library is a fake connection with synthetic rows of both accounts. It gives a query the rows of one
account only when its text has the filter on every table, and then those of the account in its parameters, so a query
that lost the filter brings the second account into the extract and the snapshot.
"""

from __future__ import annotations

import dataclasses
import gzip
import http.server
import json
import logging
import struct
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from constellation_builder import modelstore, pipeline, progress, source, state, words, writer
from constellation_builder.cli import Config
from constellation_builder.extract import EMBEDDING_DIM, Extract
from constellation_builder.synthetic import synthetic_extract
from constellation_core import immich, sources
from constellation_core.snapshot import check_snapshot

MINE = uuid.UUID("00000000-0000-4000-8000-00000000ffff")
OTHER = uuid.UUID("00000000-0000-4000-8000-00000000eeee")
SHARED_GROUP = uuid.UUID("00000000-0000-4000-8000-0000000000b1")
OTHER_GROUP = uuid.UUID("00000000-0000-4000-8000-0000000000b2")
DAY_US = 86_400_000_000


def photo(owner: uuid.UUID, i: int) -> uuid.UUID:
    return uuid.UUID(f"00000000-0000-4000-8000-{'aa' if owner == MINE else 'ee'}00000000{i:02x}")


def asset_row(owner: uuid.UUID, i: int) -> tuple[Any, ...]:
    whose = "My" if owner == MINE else "Someone Elses"
    values = {
        "id": photo(owner, i),
        "video": False,
        "favourite": False,
        "archived": False,
        "duplicate": False,
        "local_time": (19_000 + i) * DAY_US,
        "created_at": (19_000 + i) * DAY_US,
        "file_size": 1000 + i,
        "width": 40,
        "height": 30,
        "lat": 50.0,
        "lon": 4.0,
        "caption": f"{whose} caption {i}.",
        "thumb_path": f"/data/thumbs/{whose}/{i}.webp",
        "thumb_updated": "2026-01-02T03:04:05.000000Z",
        **{c: f"{whose} {c}" for c in ("city", "state", "country", "make", "model")},
    }
    return tuple(values.get(name) for name in immich.ASSET_COLUMNS)


def vector(owner: uuid.UUID, i: int) -> bytes:
    v = np.random.default_rng(i + (100 if owner == OTHER else 0)).standard_normal(EMBEDDING_DIM)
    return struct.pack(">hh", EMBEDDING_DIM, 0) + v.astype(">f4").tobytes()


class TwoOwners:
    """A connection, and its own cursor, on a library with 5 photos of ``MINE`` and 7 of ``OTHER``."""

    def __init__(self, owners: tuple[uuid.UUID, ...] = (MINE, OTHER)) -> None:
        self.owners = owners
        self.asked: list[tuple[str, Any]] = []
        self.autocommit = True
        self._rows: list[tuple[Any, ...]] = []

    def cursor(self, **_: Any) -> TwoOwners:
        return self

    def __enter__(self) -> TwoOwners:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass

    def execute(self, query: str, params: Any = None) -> None:
        self.asked.append((query, params))
        self._rows = self._answer(query, params)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows.pop(0) if self._rows else None

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        out, self._rows = self._rows[:size], self._rows[size:]
        return out

    def _answer(self, query: str, params: Any) -> list[tuple[Any, ...]]:
        facts = immich.expected_schema()
        catalogue = {
            source.SESSION_SQL: [],
            immich.SHOW_READ_ONLY_SQL: [(facts.transaction_read_only,)],
            immich.ROLE_CONFIG_SQL: [(facts.role_config,)],
            immich.COLUMNS_SQL: [(t, c, u) for t, cols in facts.columns.items() for c, u in cols.items()],
            immich.EMBEDDING_TYPE_SQL: [(facts.embedding_type,)],
            immich.PERSON_KEY_SQL: [(facts.person_key,)],
            immich.OWNERS_SQL: [(o,) for o in self.owners],
        }
        if query in catalogue:
            return catalogue[query]
        if query == immich.GRANTS_SQL:
            g = facts.grants[params[0].removeprefix("public.")]
            return [(g.exists, g.select, g.insert, g.update, g.delete, g.truncate)]
        filtered = not immich.unbound_tables(query) and "%(owner)s" in query
        shown = [o for o in self.owners if not filtered or o == params["owner"]]
        photos = sorted((photo(o, i), o, i) for o in shown for i in range(5 if o == MINE else 7))
        people = [
            (MINE, SHARED_GROUP, "My name for them"),
            (OTHER, SHARED_GROUP, "Someone Elses name"),
            (OTHER, OTHER_GROUP, "Someone Elses friend"),
        ]
        # The shared person is on the first photo of each library.
        faces = [(photo(o, 0), o, g, 100.0) for o, g, _ in people]
        return {
            immich.SIGNATURE_SQL: [(f"asset={len(photos)}:x",)],
            immich.WAITING_SQL: [(sum(1 if o == MINE else 3 for o in shown),)],
            immich.ASSETS_SQL: [asset_row(o, i) for _, o, i in photos],
            immich.EMBEDDINGS_SQL: [(p, vector(o, i)) for p, o, i in photos],
            immich.PEOPLE_SQL: [p for p in people if p[0] in shown],
            immich.FACES_SQL: [f for f in faces if f[1] in shown],
            immich.PROOF_SQL: [(p,) for p, _, _ in photos[: immich.PROOF_PHOTOS]],
        }[query]


@pytest.fixture(autouse=True)
def _same_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline.os, "nice", lambda inc: 0)
    for name in (immich.OWNER_ENV, *source.KEY_ENV):
        monkeypatch.delenv(name, raising=False)


def config(data: Path, **changes: Any) -> Config:
    plain = Config(data=data, overrides=data / "none.toml", sources=data / "none.json", threads=4, cells=False)
    return dataclasses.replace(plain, **changes)


def build(data: Path, src: Any, **changes: Any) -> pipeline.BuildResult:
    return pipeline.build(
        config(data, **changes), src, seed=1, lock_state=lambda: "free", mem_available=lambda: 64 << 30
    )


def from_library(monkeypatch: pytest.MonkeyPatch, conn: TwoOwners, owner: uuid.UUID | None) -> pipeline.PostgresSource:
    monkeypatch.setattr(source, "connect", lambda: conn)
    if owner is None:
        monkeypatch.delenv(immich.OWNER_ENV, raising=False)
    else:
        monkeypatch.setenv(immich.OWNER_ENV, str(owner))
    return pipeline.PostgresSource()


def everything_in(data: Path) -> bytes:
    """Every byte the build wrote, names of files and the unpacked captions included. Not the status of the builds,
    which changes at every run and holds nothing of a photo (test_parts.py)."""
    files = [p for p in data.rglob("*") if p.name != immich.STATUS_FILE]
    out = [str(p.relative_to(data)).encode() for p in files]
    for path in files:
        if path.is_file():
            raw = path.read_bytes()
            out.append(gzip.decompress(raw) if path.name.endswith(".gz") else raw)
    return b"\n".join(out)


# ---------------------------------------------------------------------------------------------------------------------
# Two owners in one library
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("owner", "n", "waiting"), [(MINE, 5, 1), (OTHER, 7, 3)])
def test_the_snapshot_holds_one_account(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    owner: uuid.UUID,
    n: int,
    waiting: int,
) -> None:
    caplog.set_level(logging.DEBUG)
    conn = TwoOwners()
    result = build(tmp_path, from_library(monkeypatch, conn, owner))
    assert result.outcome == "built"
    manifest = check_snapshot(tmp_path / "snapshots" / str(result.version))
    assert manifest["counts"] == {"points": n, "waiting": waiting, "folded": 0}
    # The person of both libraries has one entry: this account's, with this account's name.
    people = {p["key"]: p["name"] for p in manifest["dictionaries"]["people"]}
    if owner == MINE:
        assert people == {f"p:{MINE}:{SHARED_GROUP}": "My name for them"}
    else:
        assert people[f"p:{OTHER}:{SHARED_GROUP}"] == "Someone Elses name" and len(people) == 2
    theirs, whose = (OTHER, b"Someone Elses") if owner == MINE else (MINE, b"My ")
    written = everything_in(tmp_path)
    assert (b"My caption" if owner == MINE else b"Someone Elses caption") in written
    for secret in (whose, str(theirs).encode(), theirs.bytes, *(photo(theirs, i).bytes for i in range(7))):
        assert secret not in written
    # Every query on a table of Immich named the account, and no id of either one is in the log.
    asked = [(q, p) for q, p in conn.asked if "%(owner)s" in q]
    assert len(asked) >= 7 and all(p["owner"] == owner for _, p in asked)
    for account in (MINE, OTHER):
        assert str(account) not in caplog.text and account.hex not in caplog.text


# ---------------------------------------------------------------------------------------------------------------------
# Who it is
# ---------------------------------------------------------------------------------------------------------------------

KEY = {"STARLIGHTBOX_IMMICH_URL": "http://immich.test:2283", "STARLIGHTBOX_IMMICH_API_KEY": "the-key"}


def find(owners: tuple[uuid.UUID, ...], environ: dict[str, str], key_of: Any = None) -> source.Owner:
    def ask(url: str, key: str) -> uuid.UUID | None:
        assert (url, key) == tuple(KEY.values())
        assert key_of != "never"
        return key_of

    return source.find_owner(TwoOwners(owners), environ, ask, lambda url, key, asset: True)


def test_the_order_setting_then_key_then_the_only_account() -> None:
    setting = {immich.OWNER_ENV: str(MINE)}
    assert find((MINE, OTHER), setting | KEY, "never") == source.Owner(MINE, chosen=True, alone=False)
    assert find((MINE, OTHER), KEY, OTHER) == source.Owner(OTHER, chosen=True, alone=False)
    assert find((MINE,), KEY, MINE) == source.Owner(MINE, chosen=True, alone=True)
    # The key may not say it, or there is none: the only account.
    assert find((MINE,), KEY, None) == source.Owner(MINE, chosen=False, alone=True)
    assert find((MINE,), {}, "never") == source.Owner(MINE, chosen=False, alone=True)
    assert find((MINE,), {"STARLIGHTBOX_IMMICH_URL": KEY["STARLIGHTBOX_IMMICH_URL"]}, "never").id == MINE
    assert str(MINE) not in repr(find((MINE,), {}))


@pytest.mark.parametrize(
    ("owners", "environ", "key_of", "message"),
    [
        (
            (MINE, OTHER),
            {},
            None,
            "2 accounts have photos in this library and none is chosen: set STARLIGHTBOX_OWNER_ID",
        ),
        ((MINE, OTHER), KEY, None, "2 accounts have photos in this library and none is chosen"),
        ((), {}, None, "there is no photo in this library yet"),
        # Never the photos of the only account when somebody else was asked for.
        ((MINE,), {immich.OWNER_ENV: str(OTHER)}, None, "the account of STARLIGHTBOX_OWNER_ID has no photo"),
        ((MINE,), KEY, OTHER, "the account of the API key has no photo"),
        ((MINE,), {immich.OWNER_ENV: "someone@example.com"}, None, "STARLIGHTBOX_OWNER_ID is not the id"),
    ],
)
def test_no_build_when_nobody_can_tell(owners: Any, environ: dict[str, str], key_of: Any, message: str) -> None:
    with pytest.raises(source.SourceError, match=message) as info:
        find(owners, environ, key_of)
    for private in (str(MINE), str(OTHER), "someone@example.com"):
        assert private not in str(info.value)


@pytest.fixture
def immich_server() -> Iterator[Any]:
    """A server on localhost that answers what the test says, and records what it was asked."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.server.asked.append((self.path, self.headers.get("x-api-key")))  # type: ignore[attr-defined]
            status, headers, body = self.server.answer  # type: ignore[attr-defined]
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.asked, server.answer = [], (200, {}, b"")  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def test_the_account_of_a_key(immich_server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")  # must not be used
    url = f"http://127.0.0.1:{immich_server.server_port}"
    immich_server.answer = (200, {}, json.dumps({"id": str(MINE), "email": "x"}).encode())
    assert source.owner_of_key(url + "/", "the-key") == MINE
    assert immich_server.asked == [("/api/users/me", "the-key")]
    immich_server.answer = (403, {}, b'{"message": "Missing required permission: user.read"}')
    assert source.owner_of_key(url, "the-key") is None

    # Anything else is no answer, and no answer must not become "the only account in the library".
    for answer, message in (
        ((401, {}, b""), "refuses the API key"),
        ((500, {}, b""), "status 500"),
        ((302, {"Location": f"{url}/elsewhere"}, b""), "status 302"),
        ((200, {}, b"<html>"), "no account in it"),
    ):
        immich_server.asked.clear()
        immich_server.answer = answer
        with pytest.raises(source.SourceError, match=message) as info:
            source.owner_of_key(url, "the-key")
        assert len(immich_server.asked) == 1 and "the-key" not in str(info.value)
    with pytest.raises(source.SourceError) as info:
        source.owner_of_key(url, "the-key\nX-Evil: 1")
    assert "the-key" not in str(info.value)


class OneOwner(TwoOwners):
    """A library where only ``owner`` has photos: ``photos`` of them with an embedding, and ``waiting`` without."""

    def __init__(self, owner: uuid.UUID = OTHER, photos: int = 5, waiting: int = 0) -> None:
        super().__init__((owner,))
        self.photos, self.waiting = photos, waiting

    def _answer(self, query: str, params: Any) -> list[tuple[Any, ...]]:
        if query == immich.PROOF_SQL:
            assert params["owner"] == self.owners[0] and not immich.unbound_tables(query)
            return [(photo(self.owners[0], i),) for i in range(self.photos)]
        if query == immich.WAITING_SQL:
            return [(self.waiting,)]
        return super()._answer(query, params)


def silent(conn: TwoOwners, seen: int, environ: dict[str, str] = KEY) -> tuple[source.Owner, int]:
    """:func:`source.find_owner` with a key that may not say whose it is and sees the first ``seen`` photos."""
    asked: list[uuid.UUID] = []

    def sees(url: str, key: str, asset: uuid.UUID) -> bool:
        assert (url, key) == tuple(KEY.values())
        asked.append(asset)
        return len(asked) <= seen

    return source.find_owner(conn, environ, lambda url, key: None, sees), len(asked)


def test_a_silent_key_must_see_the_photos() -> None:
    owner = source.Owner(OTHER, chosen=False, alone=True)
    assert silent(OneOwner(), 5) == (owner, 3)
    assert silent(OneOwner(photos=1), 1) == (owner, 1)
    # Without a key, or with the setting, nobody is asked anything: nothing changes for a mount.
    assert silent(OneOwner(), 0, {}) == (owner, 0)
    chosen = {immich.OWNER_ENV: str(OTHER), **KEY}
    assert silent(OneOwner(), 0, chosen) == (source.Owner(OTHER, chosen=True, alone=True), 0)

    # The key of an account without photos: never the library of somebody else. One shared photo is not enough.
    for seen in (0, 1, 2):
        with pytest.raises(source.SourceError, match=r"user\.read, or set STARLIGHTBOX_OWNER_ID") as info:
            silent(OneOwner(), seen)
        assert str(OTHER) not in str(info.value)
        assert progress.of_source(info.value, {}) == {"stage": "account"}


def test_a_silent_key_while_there_is_nothing_to_show_yet() -> None:
    for conn, stage in (
        (OneOwner(photos=0, waiting=7), {"stage": "embeddings", "waiting": 7}),
        (OneOwner(photos=0), {"stage": "empty"}),
    ):
        with pytest.raises(source.SourceError) as info:
            silent(conn, 0)
        assert progress.of_source(info.value, {}) == stage


def test_what_a_key_sees(immich_server: Any) -> None:
    url, asset = f"http://127.0.0.1:{immich_server.server_port}", photo(OTHER, 1)
    as_json = {"Content-Type": "application/json"}
    immich_server.answer = (200, {"Content-Type": "image/webp"}, b"RIFF")
    assert source.key_sees(f"{url}/", "the-key", asset)
    assert immich_server.asked == [(f"/api/assets/{asset}/thumbnail?size=thumbnail&edited=true", "the-key")]
    for status in (400, 404):
        immich_server.answer = (status, as_json, b"{}")
        assert source.key_sees(url, "the-key", asset) is False
    for answer, stage in (
        ((401, as_json, b"{}"), "key"),
        ((403, as_json, b"{}"), "account"),
        ((404, {"Content-Type": "text/html"}, b"a proxy"), "immich"),
        ((302, {"Location": f"{url}/elsewhere"}, b""), "immich"),
        ((503, {}, b""), "immich"),
        ((200, {"Content-Type": "text/html"}, b"a sign-in page"), "immich"),
    ):
        immich_server.asked.clear()
        immich_server.answer = answer
        with pytest.raises(source.SourceError) as info:
            source.key_sees(url, "the-key", asset)
        assert progress.of_source(info.value, {}) == {"stage": stage}, answer
        assert len(immich_server.asked) == 1
        assert "the-key" not in str(info.value) and str(asset) not in str(info.value)


def test_a_key_with_a_strange_character() -> None:
    with pytest.raises(source.SourceError, match="holds a character that no API key has") as info:
        find((MINE,), {**KEY, "STARLIGHTBOX_IMMICH_API_KEY": "\u201cthe-key\u201d"}, "never")
    assert "the-key" not in str(info.value)


def test_no_proof_leaves_the_old_map_and_its_rules_alone(
    immich_server: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The whole build with a new key of an account without photos, which may not say whose it is."""
    build(tmp_path, Library(small(1), source.Owner(OTHER, chosen=True, alone=False)))
    before = everything_in(tmp_path)

    immich_server.answer = (400, {"Content-Type": "application/json"}, b"{}")
    src = from_library(monkeypatch, OneOwner(), None)
    monkeypatch.setenv("STARLIGHTBOX_IMMICH_URL", f"http://127.0.0.1:{immich_server.server_port}")
    monkeypatch.setenv("STARLIGHTBOX_IMMICH_API_KEY", "the-key")
    monkeypatch.setattr(source.find_owner, "__defaults__", (None, lambda url, key: None, source.key_sees))
    with pytest.raises(source.SourceError, match="does not see the photos"):
        build(tmp_path, src)
    assert everything_in(tmp_path) == before


def test_a_damaged_rules_file_keeps_the_present_map(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rules = tmp_path / "none.json"  # what config() names
    monkeypatch.setattr(source, "connect", TwoOwners)
    monkeypatch.setenv(immich.OWNER_ENV, str(MINE))
    first = build(tmp_path, pipeline.PostgresSource(rules))
    rules.write_bytes(b"{")
    with pytest.raises(source.SourceError, match="Sources is damaged"):
        build(tmp_path, pipeline.PostgresSource(rules))
    assert writer.current_version(tmp_path / "snapshots") == first.version
    assert state.load_status(tmp_path).result == "failed"
    # A change of account goes on: they are the choices of the other one.
    monkeypatch.setenv(immich.OWNER_ENV, str(OTHER))
    assert build(tmp_path, pipeline.PostgresSource(rules)).outcome == "built"
    assert marked(tmp_path) == immich.owner_mark(OTHER)


def test_immich_is_down(immich_server: Any) -> None:
    port = immich_server.server_port
    immich_server.shutdown()
    immich_server.server_close()
    with pytest.raises(source.SourceError, match="is it running"):
        source.owner_of_key(f"http://127.0.0.1:{port}", "the-key")


# ---------------------------------------------------------------------------------------------------------------------
# The data folder
# ---------------------------------------------------------------------------------------------------------------------


@dataclasses.dataclass
class Library:
    """A :class:`pipeline.Source` of one synthetic extract; ``owner`` None is a builder that knows no accounts."""

    data: Extract
    owner: source.Owner | None = None
    extracts: int = 0

    def signature(self) -> str:
        return self.data.signature

    def extract(self) -> Extract:
        self.extracts += 1
        return self.data


def small(seed: int) -> Extract:
    """Too few photos for constellations, so a build takes milliseconds."""
    return synthetic_extract(seed, n=40, clusters=4, planted=False)


def marked(data: Path) -> str | None:
    return immich.read_owner_mark(data / "snapshots")


def names_in(data: Path) -> dict[str, list[str]]:
    return {d: sorted(p.name for p in (data / d).glob("*")) for d in ("snapshots", "cells", "models")}


def test_the_map_of_the_only_account_stays_and_gets_the_mark(tmp_path: Path) -> None:
    """An installation of one account: nothing is configured, and the data folder has no mark yet."""
    e = small(1)
    old = build(tmp_path, Library(e))
    assert marked(tmp_path) is None
    before = everything_in(tmp_path)
    src = Library(e, source.Owner(MINE, chosen=False, alone=True))
    after = build(tmp_path, src, if_changed=True)
    # No build and no extract: the signature is the same, and so are the snapshot, the fit and the state.
    assert (after.outcome, after.version, src.extracts) == ("no change", old.version, 0)
    assert marked(tmp_path) == immich.owner_mark(MINE)
    (tmp_path / "snapshots" / immich.OWNER_FILE).unlink()
    assert everything_in(tmp_path) == before
    build(tmp_path, src, if_changed=True)

    # A build that has something to do is an ordinary one, on the same models.
    assert len(modelstore.versions(tmp_path)) == 1
    build(tmp_path, Library(dataclasses.replace(e, signature="moved"), src.owner), if_changed=True)
    assert old.version in names_in(tmp_path)["snapshots"]


def test_a_first_build_writes_the_mark(tmp_path: Path) -> None:
    build(tmp_path, Library(small(1), source.Owner(MINE, chosen=True, alone=False)))
    assert marked(tmp_path) == immich.owner_mark(MINE)
    text = (tmp_path / "snapshots" / immich.OWNER_FILE).read_text()
    assert json.loads(text) == {"format": 1, "owner": immich.owner_mark(MINE)}
    assert str(MINE) not in text


@pytest.mark.parametrize("before", [None, OTHER], ids=["made of everybody's photos", "another account's"])
def test_the_old_photos_go_when_the_account_changes(
    tmp_path: Path, before: uuid.UUID | None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    theirs, mine = small(1), small(2)
    owner = None if before is None else source.Owner(before, chosen=True, alone=False)
    first = build(tmp_path, Library(theirs, owner))
    build(tmp_path, Library(theirs, owner))
    cells = tmp_path / "cells"
    cells.mkdir(exist_ok=True)
    (cells / f"{uuid.UUID(bytes=theirs.ids[0].tobytes())}-0000abcd.webp").write_bytes(b"theirs")
    (cells / "README").write_text("not a cell")

    # The same signature would mean "no change"; the other account does not.
    src = Library(dataclasses.replace(mine, signature=theirs.signature), source.Owner(MINE, chosen=True, alone=False))
    result = build(tmp_path, src, if_changed=True)
    assert result.outcome == "built" and marked(tmp_path) == immich.owner_mark(MINE)
    left = names_in(tmp_path)
    assert left["snapshots"] == sorted(["current", immich.OWNER_FILE, immich.STATUS_FILE, str(result.version)])
    assert left["cells"] == ["README"]
    assert first.version not in left["snapshots"]
    written = everything_in(tmp_path)
    kept = {bytes(row) for row in mine.ids}
    assert any(i in written for i in kept)
    assert not any(bytes(row) in written for row in theirs.ids if bytes(row) not in kept)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("account:")]
    assert lines == ["account: another one from now on; deleted 2 snapshots, 1 cells, 2 fits"]

    # The next run is an ordinary one.
    assert build(tmp_path, src, if_changed=True).outcome == "no change"


def test_an_account_that_nobody_chose_never_takes_over(tmp_path: Path) -> None:
    build(tmp_path, Library(small(1), source.Owner(OTHER, chosen=False, alone=True)))
    before = everything_in(tmp_path)
    with pytest.raises(state.OwnerChanged, match="STARLIGHTBOX_OWNER_ID") as info:
        build(tmp_path, Library(small(2), source.Owner(MINE, chosen=False, alone=True)))
    assert str(MINE) not in str(info.value) and "STARLIGHTBOX_OWNER_ID" in pipeline.describe(info.value)
    assert everything_in(tmp_path) == before


def test_a_build_that_cannot_read_the_new_account_deletes_nothing(tmp_path: Path) -> None:
    build(tmp_path, Library(small(1), source.Owner(OTHER, chosen=True, alone=False)))
    before = everything_in(tmp_path)

    class Broken(Library):
        def extract(self) -> Extract:
            raise source.SourceError("gone")

    with pytest.raises(source.SourceError):
        build(tmp_path, Broken(small(2), source.Owner(MINE, chosen=True, alone=False)))
    assert everything_in(tmp_path) == before


def test_a_crash_while_the_old_photos_go(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    build(tmp_path, Library(small(1), source.Owner(OTHER, chosen=True, alone=False)))

    def crash(*_: Any) -> None:
        raise OSError("disk")

    with monkeypatch.context() as m:
        m.setattr(state, "mark_owner", crash)
        with pytest.raises(OSError):
            build(tmp_path, Library(small(2), source.Owner(MINE, chosen=True, alone=False)))
    # The old mark on an empty folder: the API shows nothing, and the next run starts over.
    assert marked(tmp_path) == immich.owner_mark(OTHER)
    assert writer.current_version(tmp_path / "snapshots") is None
    assert build(tmp_path, Library(small(2), source.Owner(MINE, chosen=True, alone=False))).outcome == "built"
    assert marked(tmp_path) == immich.owner_mark(MINE)


def test_no_id_or_name_of_the_old_constellations_comes_back(tmp_path: Path) -> None:
    """The override file names constellations by id, and it stays: no id of the old map may be given again."""
    models = tmp_path / "models"
    version = "20260101T000000Z-abcdef"
    build(tmp_path, Library(small(1), source.Owner(OTHER, chosen=True, alone=False)))
    [saved] = modelstore.versions(tmp_path)
    arrays = modelstore.load_arrays(tmp_path, saved)
    assert arrays is not None
    a = modelstore.load_assignment(arrays.path, arrays.ids.shape[0])
    assert a is not None
    named = dataclasses.replace(a, counter=7, names={7: "Someone Elses garden"})
    modelstore.save_assignment(arrays.path, named, arrays.ids.shape[0])
    assert version not in modelstore.versions(tmp_path)

    notes = [tmp_path / "state" / name for name in (words.FILE, words.METHODS_FILE)]  # how names were found
    for note in notes:
        note.write_bytes(b"of the old map")
    state.forget_photos(tmp_path, MINE, EMBEDDING_DIM)
    state.forget_photos(tmp_path, MINE, EMBEDDING_DIM)  # and again, as after a crash
    [empty] = modelstore.versions(tmp_path)
    assert not any(note.exists() for note in notes)
    assert b"Someone Elses" not in everything_in(models)

    # Enough photos for constellations: their ids go on after the old ones, and none has an old name.
    e = synthetic_extract(9, n=240, clusters=4, planted=False)
    result = build(tmp_path, Library(e, source.Owner(MINE, chosen=True, alone=False)))
    assert result.placement is not None and result.placement.mode.kind == "refit"
    ids = np.unique(result.placement.constellation[result.placement.constellation > 0])
    assert ids.size and int(ids.min()) == 8
    assert modelstore.newest(tmp_path) != empty
    keys = [
        c["key"] for c in check_snapshot(tmp_path / "snapshots" / str(result.version))["dictionaries"]["constellations"]
    ]
    assert "k:7" not in keys and "k:8" in keys


def test_the_source_rules_stay_as_they_are() -> None:
    # Without rules and with them, the query differs from the one of older versions only by the account.
    ex = immich.rules_exclusion(sources.Rules(types=("video",)), None)
    assert ex.query_params(MINE) == {"owner": MINE}
    assert "%(owner)s" not in ex.clause

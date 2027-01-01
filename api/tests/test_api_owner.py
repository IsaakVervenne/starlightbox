"""One Immich account per installation (docs/specs/api.md §15): a library with two owners, and nothing of the
second one in any answer.

The snapshot is the synthetic fixture, which is the first account's. The fake Postgres holds photos, people, folders and
albums of both. It gives a query the rows of one account only when its text has the filter on every table, and then
those of the account in its parameters: a query without the filter would bring the second account into an answer.
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import logging
import shutil
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from constellation_api import app as app_module
from constellation_api.config import ConfigError, load_settings
from constellation_api.errors import ERRORS, MESSAGES
from constellation_api.store import SnapshotStore
from constellation_core import immich as sql
from constellation_core import sources

ALBUMS = sql.AlbumAccess("albumId", "assetId")
#: Immich's groups of faces: the first one is the same person in both libraries.
SHARED_GROUP = UUID("00000000-0000-4000-8000-0000000000b1")
OTHER_GROUP = UUID("00000000-0000-4000-8000-0000000000b2")
SHARED_ALBUM = UUID("00000000-0000-4000-8000-0000000000c1")
OTHER_ALBUM = UUID("00000000-0000-4000-8000-0000000000c2")
SECRET_ALBUM = UUID("00000000-0000-4000-8000-0000000000c3")
#: No text of the second account may reach an answer or a log line.
OTHER = UUID("00000000-0000-4000-8000-00000000eeee")
OTHER_PHOTOS = [UUID(f"00000000-0000-4000-8000-0000000e{i:04x}") for i in range(30)]
SECRETS = [
    "Someone Elses",
    str(OTHER),
    str(OTHER_GROUP),
    str(OTHER_ALBUM),
    str(SECRET_ALBUM),
    "/upload/other",
    *map(str, OTHER_PHOTOS),
]


def code_of(response) -> str:
    error = response.json()["error"]
    assert ERRORS[error["code"]] == response.status_code
    assert error["message"] == MESSAGES["en"][error["code"]]
    return error["code"]


@pytest.fixture
def library(postgres, snapshot, owner):
    """The conftest fake with the photos of two accounts. ``library.owners`` is who has photos in it."""
    mine = [UUID(u) for u in snapshot.uuids]
    original = postgres.answer
    vector = next(iter(postgres.embeddings.values()))
    postgres.owners = [owner, OTHER]
    # The second account's photos are the nearest ones to every search.
    near = [(OTHER, p, 0.01 + i / 1000) for i, p in enumerate(OTHER_PHOTOS)]
    near += [(owner, p, 0.1 + i / 1000) for i, p in enumerate(mine[:80])]
    postgres.members = True  # the role may read who may open which album
    people = [
        (owner, SHARED_GROUP, "My Name For Them", 4),
        (OTHER, SHARED_GROUP, "Someone Elses Name", 9),
        (OTHER, OTHER_GROUP, "Someone Elses Friend", 7),
    ]
    folders = [(owner, "/upload/mine/2020", 12), (OTHER, "/upload/other/Someone Elses Folder", 30)]
    # Who has how many photos in which album: the first is shared, the second is not.
    # In the third, only the other account's, a partner put two photos of this one.
    in_albums = [(owner, SHARED_ALBUM, 3), (OTHER, SHARED_ALBUM, 8), (OTHER, OTHER_ALBUM, 5), (owner, SECRET_ALBUM, 2)]
    names = {SHARED_ALBUM: "Our Trip", OTHER_ALBUM: "Someone Elses Album", SECRET_ALBUM: "Someone Elses Surprise"}
    may_open = {owner: {SHARED_ALBUM}, OTHER: set(names)}

    def answer(query: str, params: Any) -> list[tuple[Any, ...]]:
        if query == sql.OWNERS_SQL:
            return [(o,) for o in postgres.owners]
        filtered = not sql.unbound_tables(query) and "%(owner)s" in query
        shown = {params["owner"]} if filtered else {owner, OTHER}
        if query == sql.ANY_EMBEDDING_SQL:
            return [(vector,)]
        if query in (sql.VISIBLE_IDS_SQL, sql.VISIBLE_IDS_SQL.replace(sql.STACK_RULE, "true")):
            out: list[tuple[Any, ...]] = []
            if owner in shown:
                out += [(p,) for p in mine if p not in postgres.invisible]
            if OTHER in shown:
                out += [(p,) for p in OTHER_PHOTOS if p not in postgres.invisible]
            return out
        if query == sql.NEAREST_SQL:
            return [(p, d) for o, p, d in near if o in shown][: params["k"]]
        if query == sql.EMBEDDING_OF_SQL:
            theirs = {p: o for o, p, _ in near}
            return [(vector,)] if theirs.get(params["id"], owner) in shown else []
        if query == sql.FOLDERS_SQL:
            return [(f, n) for o, f, n in folders if o in shown]
        if query == sql.PEOPLE_COUNTS_SQL:
            return [(o, g, name, n) for o, g, name, n in people if o in shown]
        if query == sql.SUMMARY_SQL:
            theirs_too = OTHER in shown
            return [(40 if theirs_too else 10, 0, dt.date(1999 if theirs_too else 2020, 1, 1), dt.date(2026, 1, 1))]
        if query == sql.GRANTS_SQL and params[0].removeprefix("public.") in sql.ALBUM_TABLES:
            return [(True, True, False, False, False, False)]
        if query == sql.ALBUM_COLUMNS_SQL and params[0] == sql.MEMBER_TABLE:
            return [(sql.MEMBER_TABLE, c) for c in sql.MEMBER_COLUMNS] if postgres.members else []
        if query == sql.ALBUM_COLUMNS_SQL:
            return [("album", c) for c in sql.ALBUM_COLUMNS] + [("album_asset", "albumId"), ("album_asset", "assetId")]
        if query in (sql.albums_sql(ALBUMS), sql.albums_sql(ALBUMS, members=True)):
            counts: Counter = Counter()
            for o, album, n in in_albums:
                if o in shown:
                    counts[album] += n
            opens = may_open[params["owner"]] if "album_user" in query else set(names)
            return [(album, names[album], n) for album, n in counts.items() if album in opens]
        if query.startswith("SELECT a.id\nFROM asset a\nWHERE"):  # what the source rules leave out: videos
            return [(p,) for o, p in [(owner, mine[7]), (OTHER, OTHER_PHOTOS[0])] if o in shown]
        return original(query, params)

    postgres.answer = answer
    return postgres


@pytest.fixture
def visit(make_app, browser, log_in, library) -> Callable:
    def make(**changes):
        client = browser(make_app(**changes))
        assert log_in(client).status_code == 303
        return client

    return make


def mark(data: Path, text: str | None) -> None:
    file = data / "snapshots" / sql.OWNER_FILE
    if text is None:
        file.unlink()
    else:
        file.write_text(json.dumps({"format": 1, "owner": text}))


def nothing_of_the_other(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


# ---- two accounts, one shown ----


def test_no_route_answers_anything_of_the_other_account(visit, snapshot, immich, owner, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "httpcore"):  # as cli.py does; here they would log this test's own requests
        caplog.set_level(logging.WARNING, logger=name)
    client = visit()
    v = snapshot.version

    found = client.get("/api/search", params={"q": "dog", "k": 60})
    assert [r["id"] for r in found.json()["results"]] == snapshot.uuids[:60]
    similar = client.get(f"/api/similar/{snapshot.uuids[0]}", params={"k": 20})
    assert [r["id"] for r in similar.json()["results"]] == snapshot.uuids[1:21]
    choices = client.get("/api/sources").json()["choices"]
    assert [f["path"] for f in choices["folders"]] == ["/upload", "/upload/mine", "/upload/mine/2020"]
    # A person Immich knows in both libraries shows under this account's name, with this account's photos.
    assert choices["people"] == [{"key": f"p:{owner}:{SHARED_GROUP}", "name": "My Name For Them", "count": 4}]
    # The shared album is there for the account's own three photos; the other one is not named.
    assert choices["albums"] == [{"id": str(SHARED_ALBUM), "name": "Our Trip", "count": 3}]
    assert choices["types"]["video"] == 10 and choices["dates"]["first"] == "2020-01-01"
    rules = {"revision": 0, "exclude": {"types": ["video"]}}
    assert client.put("/api/sources", json=rules).status_code == 200
    hidden = client.get("/api/hidden", params={"version": v})
    assert hidden.json()["count"] == 1

    answers = [found, similar, client.get("/api/sources"), hidden, client.get("/api/current")]
    for name in ("manifest.json", "captions.json.gz", "ids.bin", "points.bin", "people.bin"):
        answers.append(client.get(f"/snapshots/{v}/{name}"))
    for answer in answers:
        assert answer.status_code == 200
        nothing_of_the_other(answer.text)
        assert not any(p.bytes in answer.content for p in OTHER_PHOTOS)

    # Asked for by id, as somebody who knows one could: no picture, no video, no neighbours, and Immich is not asked.
    for photo in OTHER_PHOTOS[:2]:
        for path in (f"/api/thumb/{photo}?size=preview&v=1", f"/api/video/{photo}", f"/api/similar/{photo}"):
            assert code_of(client.get(path)) == "unknown_asset"
    assert immich.requests == []
    nothing_of_the_other(caplog.text)
    assert str(owner) not in caplog.text


def test_album_names_need_proof_that_the_account_may_see_them(visit, library, owner) -> None:
    library.members = False  # no grant on album_user
    client = visit()
    assert client.get("/api/sources").json()["choices"]["albums"] is None
    # With one account in the library there is nobody else whose name it could be: no new grant is needed.
    library.owners = [owner]
    albums = client.get("/api/sources").json()["choices"]["albums"]
    assert {a["id"] for a in albums} == {str(SHARED_ALBUM), str(SECRET_ALBUM)}


def test_every_query_names_the_account(visit, snapshot, library, owner) -> None:
    client = visit()
    client.get("/api/search", params={"q": "dog"})
    client.get(f"/api/similar/{snapshot.uuids[0]}")
    client.get("/api/sources")
    client.put("/api/sources", json={"revision": 0, "exclude": {"types": ["video"]}})
    client.get("/api/hidden", params={"version": snapshot.version})
    asked = [(q, p) for q, p in library.statements if any(f" {t} " in q or f" {t}\n" in q for t in ("asset", "person"))]
    assert len(asked) >= 9
    for query, params in asked:
        assert "%(owner)s" in query and params["owner"] == owner


# ---- another account from now on ----


def gone(client, snapshot, i: int, why: str = "account_unknown") -> None:
    """Nothing of the snapshot comes out, by any route, and the user reads ``why``."""
    v = snapshot.version
    assert code_of(client.get("/api/current")) == why
    for name in ("manifest.json", "ids.bin", "captions.json.gz"):
        assert code_of(client.get(f"/snapshots/{v}/{name}")) == "snapshot_gone"
    assert code_of(client.post("/api/cells", json={"version": v, "indices": [i]})) == why
    url = f"/api/thumb/{snapshot.uuids[i]}?size=thumbnail&v={snapshot.thumb_versions[i]}"
    assert code_of(client.get(url)) == "unknown_asset"
    assert code_of(client.get(f"/api/video/{snapshot.uuids[video_of(snapshot)]}")) == "unknown_asset"
    assert code_of(client.get(f"/api/similar/{snapshot.uuids[i]}")) == "unknown_asset"
    assert code_of(client.get("/api/hidden", params={"version": v})) == "snapshot_gone"
    assert client.get("/healthz").status_code == 503


def video_of(snapshot) -> int:
    return next(i for i, f in enumerate(snapshot.flags) if f & 1)


def with_cell(data: Path, snapshot) -> int:
    stored = {p.name[:36] for p in (data / "cells").iterdir()}
    return next(i for i, u in enumerate(snapshot.uuids) if u in stored and snapshot.thumb_versions[i])


def shown(client, snapshot, i: int) -> None:
    assert client.get("/api/current").json()["version"] == snapshot.version
    assert client.post("/api/cells", json={"version": snapshot.version, "indices": [i]}).status_code == 200
    url = f"/api/thumb/{snapshot.uuids[i]}?size=thumbnail&v={snapshot.thumb_versions[i]}"
    assert client.get(url).status_code == 200


def test_after_a_change_of_the_setting_the_old_map_and_its_pictures_are_gone(visit, snapshot, data) -> None:
    i = with_cell(data, snapshot)
    shown(visit(), snapshot, i)  # and now its thumbnail is in the cache on disk
    client = visit(owner=OTHER)
    gone(client, snapshot, i)
    # What the database answers is the new account's.
    ids = {r["id"] for r in client.get("/api/search", params={"q": "dog", "k": 20}).json()["results"]}
    assert ids == {str(p) for p in OTHER_PHOTOS[:20]}


def test_a_running_api_drops_the_old_map_when_the_builder_changes_the_account(
    visit, snapshot, data, immich, owner, monkeypatch
) -> None:
    immich.answer = me(403)
    monkeypatch.setattr(app_module, "POLL_S", 0.02)
    # The app looks before or after a change of the folder below, never halfway: a folder without its mark gives another
    # answer, and under load a look can fall between two of the steps.
    one_step = threading.Lock()
    look = SnapshotStore.refresh

    def refresh(store: SnapshotStore) -> None:
        with one_step:
            look(store)

    monkeypatch.setattr(SnapshotStore, "refresh", refresh)
    client = visit(owner=None)
    i = with_cell(data, snapshot)
    shown(client, snapshot, i)
    ids = {r["id"] for r in client.get("/api/search", params={"q": "dog", "k": 5}).json()["results"]}
    assert ids == set(snapshot.uuids[:5])  # the account it found by the mark; it must look again below

    # What the builder does: the old map goes, the mark says whose the next one is, and that one takes minutes. A map
    # that is only gone stays in memory (snapshot.md §2.4); with another mark it must not.
    kept = data / "kept"
    with one_step:
        (data / "snapshots").rename(kept)
        (data / "snapshots").mkdir()
        mark(data, sql.owner_mark(OTHER))
    until(client, 503)
    gone(client, snapshot, i, "no_snapshot")  # its map is being built
    # The key showed photos of the first account only. Until it shows one of this map, the database is not asked either.
    assert code_of(client.get("/api/search", params={"q": "dog", "k": 5})) == "account_unknown"
    with one_step:
        shutil.rmtree(data / "snapshots")
        kept.rename(data / "snapshots")
    until(client, 200)
    shown(client, snapshot, i)


def test_a_change_while_the_versions_are_read(data, owner) -> None:
    store = SnapshotStore(data / "snapshots", lambda m: m == sql.owner_mark(owner))
    store.refresh()
    assert store.healthy and len(store.versions) == 1
    load = store._load

    def late(name: str, reuse: bool):
        mark(data, sql.owner_mark(OTHER))
        return load(name, reuse)

    store._load = late  # type: ignore[method-assign]
    store.refresh()
    assert not store.healthy and store.versions == ()


def test_nothing_in_memory_is_used_again_after_a_new_mark(data) -> None:
    store = SnapshotStore(data / "snapshots", lambda m: True)
    store.refresh()
    [before] = store.versions
    store.refresh()
    assert store.versions[0] is before  # read once, as long as the account stays the same
    mark(data, sql.owner_mark(OTHER))
    store.refresh()
    assert store.versions[0].name == before.name and store.versions[0] is not before


@pytest.mark.parametrize("text", ["", "0" * 63, "nobody"])
def test_a_mark_that_cannot_be_read_shows_nothing(visit, snapshot, data, text: str) -> None:
    mark(data, text)
    gone(visit(owner=None), snapshot, with_cell(data, snapshot))


# ---- who it is ----


def me(status: int, body: Any = None) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/users/me":
            return httpx.Response(status, json=body)
        return httpx.Response(200, content=b"RIFF\x04\x00\x00\x00WEBP", headers={"Content-Type": "image/webp"})

    return answer


def test_the_key_tells_the_account(visit, snapshot, data, immich, owner, library) -> None:
    immich.answer = me(200, {"id": str(owner), "email": "someone@example.com"})
    shown(visit(owner=None), snapshot, with_cell(data, snapshot))
    first = immich.requests[0]
    assert (first.method, first.url.path, first.headers["x-api-key"]) == ("GET", "/api/users/me", "the-immich-key")
    assert library.sql(sql.OWNERS_SQL) == []  # the mark agrees: no need to look up who owns the library

    immich.answer = me(200, {"id": str(OTHER)})
    gone(visit(owner=None), snapshot, with_cell(data, snapshot))


def test_the_setting_wins_and_the_key_is_not_asked(visit, snapshot, data, immich) -> None:
    immich.answer = me(200, {"id": str(OTHER)})
    client = visit()
    assert client.get("/api/current").status_code == 200 and immich.requests == []


def test_immich_is_asked_again_until_it_answers(visit, snapshot, data, immich, owner, monkeypatch) -> None:
    monkeypatch.setattr(app_module, "POLL_S", 0.02)
    immich.answer = me(503)
    client = visit(owner=None)
    gone(client, snapshot, with_cell(data, snapshot))  # Immich is starting: nobody knows yet whose key this is
    immich.answer = me(200, {"id": str(owner)})
    until(client, 200)
    shown(client, snapshot, with_cell(data, snapshot))
    asked = len(immich.requests)
    immich.answer = me(503)  # away for a moment: it knows now, and does not ask again
    time.sleep(0.1)
    assert len(immich.requests) == asked and client.get("/healthz").status_code == 200


def until(client, status: int) -> None:
    deadline = time.monotonic() + 30
    while client.get("/healthz").status_code != status:
        assert time.monotonic() < deadline
        time.sleep(0.02)


# ---- another API key ----


def away(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no answer")


def not_mine(request: httpx.Request) -> httpx.Response:
    """Immich, for a key with only ``asset.view`` that is not of the account of the map."""
    if request.url.path == "/api/users/me":
        return httpx.Response(403, json={"message": "Missing required permission: user.read"})
    return httpx.Response(400, json={"message": "Not found or no asset.view access"})


def redirect(request: httpx.Request) -> httpx.Response:
    return httpx.Response(302, headers={"Location": "http://elsewhere.test/"})


FOLDER = "/upload/mine/Synthetic private"
#: What Immich says to the new key, and what the page then says (api.md §16).
NEW_KEY = {
    "away": (away, "immich"),
    "503": (me(503), "immich"),
    "401": (me(401), "key"),
    "404": (me(404), "address"),
    "302": (redirect, "address"),
    "200 without an account": (me(200, {}), "address"),
    "403": (not_mine, "account"),
    "403 for everything": (lambda _: httpx.Response(403, json={}), "account"),
}


@pytest.fixture
def before(visit, settings, immich, owner, data, snapshot) -> str:
    """The first account used the app with its own key, and left a folder out. Returns its session cookie."""
    immich.answer = me(200, {"id": str(owner)})
    client = visit(owner=None)
    shown(client, snapshot, with_cell(data, snapshot))
    saved = client.put("/api/sources", json={"revision": 0, "exclude": {"folders": [FOLDER]}})
    assert saved.status_code == 200
    return client.cookies["constellation_session"]


@pytest.mark.parametrize("case", NEW_KEY)
def test_a_new_key_shows_nothing_of_the_old_account(
    make_app, browser, log_in, before, settings, snapshot, data, immich, case: str
) -> None:
    immich.answer, stage = NEW_KEY[case]
    client = browser(make_app(owner=None, immich_api_key="another-key"))
    client.cookies.set("constellation_session", before)
    assert client.get("/api/current").status_code == 401  # not even its session
    client.cookies.clear()
    log_in(client)
    gone(client, snapshot, with_cell(data, snapshot))
    assert client.get("/api/progress").json() == {
        "ready": False,
        "stage": stage,
        "photos": None,
        "waiting": None,
        "tables": [],
    }
    for answer in (
        client.get("/api/sources"),
        client.put("/api/sources", json={"revision": 1, "exclude": {}}),
        client.get("/api/search", params={"q": "dog"}),
    ):
        assert code_of(answer) == "account_unknown" and FOLDER not in answer.text
    assert client.get("/api/status").json()["map"] is None
    # Nothing is lost while nobody knows: the first key brings it all back.
    assert sources.read_rules(settings.sources).rules.folders == (FOLDER,)


@pytest.mark.parametrize("photos", ["photos", "no photos"])
def test_the_new_account_starts_empty_and_the_old_sessions_end(
    make_app, browser, log_in, before, settings, library, snapshot, data, immich, owner, photos: str
) -> None:
    library.owners = [owner, OTHER] if photos == "photos" else [owner]
    immich.answer = away
    late = browser(make_app(owner=None, immich_api_key="another-key"))
    log_in(late)  # while nobody knows whose key it is
    immich.answer = me(200, {"id": str(OTHER)})
    client = browser(make_app(owner=None, immich_api_key="another-key"))
    client.cookies.set("constellation_session", before)
    assert client.get("/api/current").status_code == 401
    client.cookies.clear()
    log_in(client)
    gone(client, snapshot, with_cell(data, snapshot))
    note = {"format": 1, "stage": "done", "photos": 593, "waiting": 4, "tables": []}  # of the last build of the old one
    (data / "state").mkdir(exist_ok=True)
    (data / "state" / "progress.json").write_text(json.dumps(note))
    waits = client.get("/api/progress").json()
    assert (waits["stage"], waits["photos"], waits["waiting"]) == ("starting", None, None)
    body = client.get("/api/sources").json()
    assert (body["state"], body["revision"], body["exclude"]) == ("missing", 0, sources.NO_RULES.to_json())
    saved = client.put("/api/sources", json={"revision": 0, "exclude": {"types": ["video"]}})
    assert saved.json()["revision"] == 1
    # The old ones are put away with their history, in a folder that nothing reads.
    folder = settings.sources.parent
    [aside] = (folder / sources.ASIDE_DIR).iterdir()
    assert aside.name == sql.owner_mark(owner)
    assert sources.read_rules(aside / "sources.json").rules.folders == (FOLDER,)
    assert (aside / "history" / "sources-1.json").is_file()
    assert sources.rules_owner(settings.sources) == sql.owner_mark(OTHER)
    assert [p.name for p in (folder / "history").iterdir()] == ["sources-1.json"]


def test_the_choices_come_back_with_their_account(visit, before, settings, immich, owner, monkeypatch, caplog) -> None:
    """A wrong API key for a moment, then the right one again."""

    def rules_for(account: UUID, revision: int, exclude: dict[str, Any]) -> Any:
        immich.answer = me(200, {"id": str(account)})
        client = visit(owner=None)
        answer = client.get("/api/sources")
        body = answer.json()
        assert body["revision"] == revision and body["exclude"] == {**sources.NO_RULES.to_json(), **exclude}
        return client, answer.text

    mine, theirs = {"folders": [FOLDER]}, {"types": ["video"]}
    client, text = rules_for(OTHER, 0, {})
    assert FOLDER not in text
    assert client.put("/api/sources", json={"revision": 0, "exclude": theirs}).status_code == 200
    back, _ = rules_for(owner, 1, mine)
    assert back.put("/api/sources", json={"revision": 1, "exclude": mine}).json()["revision"] == 2
    _, text = rules_for(OTHER, 1, theirs)
    assert FOLDER not in text

    # They cannot be moved back for a moment: nobody reads or saves "nothing is left out" then.
    bring_back = sources.bring_back

    def refused(*_: Any) -> None:
        raise OSError("disk")

    monkeypatch.setattr(sources, "bring_back", refused)
    immich.answer = me(200, {"id": str(owner)})
    client = visit(owner=None)
    assert code_of(client.get("/api/sources")) == "sources_unwritable"
    assert code_of(client.put("/api/sources", json={"revision": 0, "exclude": {}})) == "sources_unwritable"
    assert sources.read_rules(settings.sources).state == "corrupt"
    monkeypatch.setattr(sources, "bring_back", bring_back)
    assert client.get("/api/sources").json()["exclude"]["folders"] == [FOLDER]
    assert "Synthetic" not in caplog.text


@pytest.mark.parametrize("lost", ["gone", "damaged"])
def test_rules_that_wait_come_back_without_the_owner_file(
    visit, before, settings, immich, owner, monkeypatch, lost: str
) -> None:
    """The other account saved nothing, so there is nothing here whose account is unknown."""
    immich.answer = me(200, {"id": str(OTHER)})
    assert visit(owner=None).get("/api/sources").json()["state"] == "missing"
    file = settings.sources.parent / sources.OWNER_FILE
    file.unlink() if lost == "gone" else file.write_text("{")
    immich.answer = me(200, {"id": str(owner)})
    with monkeypatch.context() as m:

        def refused(*_: Any) -> None:
            raise OSError("read-only")

        # Not without the owner: a build would then find neither the rules that wait nor whose these are.
        m.setattr(sources, "write_owner", refused)
        assert code_of(visit(owner=None).get("/api/sources")) == "sources_unwritable"
        assert sources.waiting(settings.sources, sql.owner_mark(owner))
    assert visit(owner=None).get("/api/sources").json()["exclude"]["folders"] == [FOLDER]
    assert sources.rules_owner(settings.sources) == sql.owner_mark(owner)


@pytest.mark.parametrize("shown", ["the first", "the other"])
def test_rules_of_two_accounts_are_never_mixed(visit, before, settings, immich, owner, shown: str) -> None:
    """The map is still of the first account, its rules wait, and nothing says whose the rules here are."""
    immich.answer = me(200, {"id": str(OTHER)})
    client = visit(owner=None)
    assert client.put("/api/sources", json={"revision": 0, "exclude": {"types": ["video"]}}).status_code == 200
    (settings.sources.parent / sources.OWNER_FILE).unlink()
    immich.answer = me(200, {"id": str(owner if shown == "the first" else OTHER)})
    client = visit(owner=None)
    for answer in (client.get("/api/sources"), client.put("/api/sources", json={"revision": 1, "exclude": {}})):
        assert code_of(answer) == "sources_unwritable" and FOLDER not in answer.text
    assert sources.read_aside(settings.sources, sql.owner_mark(owner)).rules.folders == (FOLDER,)
    assert sources.read_rules(settings.sources).rules.types == ("video",)
    # The way out of sources.md §4: without the rules that nobody can place, everything goes on.
    settings.sources.unlink()
    shutil.rmtree(settings.sources.parent / "history")
    folders = visit(owner=None).get("/api/sources").json()["exclude"]["folders"]
    assert folders == ([FOLDER] if shown == "the first" else [])


def test_a_few_shared_photos_are_no_proof(visit, before, snapshot, data, immich) -> None:
    asked = []

    def shared(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/users/me":
            asked.append(request)
            if len(asked) == 1:
                return httpx.Response(200, content=b"RIFF", headers={"Content-Type": "image/webp"})
        return not_mine(request)

    immich.answer = shared
    gone(visit(owner=None, immich_api_key="another-key"), snapshot, with_cell(data, snapshot))
    assert len(asked) == 4  # one of five seen, and the last one cannot change it
    for request in asked:
        assert request.method == "GET" and dict(request.url.params) == {"size": "thumbnail", "edited": "true"}


def test_a_restart_while_immich_is_away_keeps_the_session_the_rules_and_the_pictures(
    make_app, browser, before, settings, snapshot, data, immich, owner, clocks
) -> None:
    immich.answer = away
    pictures = {p.name for p in settings.thumb_cache.iterdir()}
    assert pictures
    client = browser(make_app(owner=None))
    client.cookies.set("constellation_session", before)
    gone(client, snapshot, with_cell(data, snapshot))
    assert client.get("/api/progress").json()["stage"] == "immich"
    asked = len(immich.requests)
    client.get("/api/progress")
    assert len(immich.requests) == asked  # not at every look of the page
    assert pictures <= {p.name for p in settings.thumb_cache.iterdir()}  # before a look at the map fetches them again
    immich.answer = me(200, {"id": str(owner)})
    clocks.advance(app_module.ASK_S)
    assert client.get("/api/progress").json()["ready"] is True  # and not only at the next poll
    shown(client, snapshot, with_cell(data, snapshot))
    assert client.get("/api/sources").json()["exclude"]["folders"] == [FOLDER]


def test_another_key_of_the_same_account_changes_nothing(
    make_app, browser, before, snapshot, data, immich, owner
) -> None:
    client = browser(make_app(owner=None, immich_api_key="another-key"))
    client.cookies.set("constellation_session", before)
    shown(client, snapshot, with_cell(data, snapshot))
    assert client.get("/api/sources").json()["exclude"]["folders"] == [FOLDER]


def test_an_update_keeps_the_map_the_rules_and_asks_for_no_setting(
    visit, settings, snapshot, data, immich, owner
) -> None:
    """The owner's installation: a key with only ``asset.view``, the builder's mark, and rules without an account."""
    immich.answer = me(403, {"message": "Missing required permission: user.read"})
    sources.write_rules(settings.sources, sources.Rules(types=("screenshot",)), 1)
    sources.write_rules(settings.sources, sources.Rules(folders=(FOLDER,)), 2)
    files = [settings.sources, *sorted((settings.sources.parent / "history").iterdir())]
    content = [f.read_bytes() for f in files]
    client = visit(owner=None)
    shown(client, snapshot, with_cell(data, snapshot))
    body = client.get("/api/sources").json()
    assert (body["state"], body["revision"], body["exclude"]["folders"]) == ("ok", 2, [FOLDER])
    assert [f.read_bytes() for f in files] == content
    assert sources.rules_owner(settings.sources) == sql.owner_mark(owner)
    assert not (settings.sources.parent / sources.ASIDE_DIR).exists()
    manifest = client.get(f"/snapshots/{snapshot.version}/manifest.json").json()
    assert manifest == json.loads((snapshot.folder / "manifest.json").read_text())  # the names are in here


def test_rules_from_before_are_of_the_account_of_the_map(visit, settings, immich) -> None:
    """The update and another key at once: the rules without an account are not the new one's."""
    sources.write_rules(settings.sources, sources.Rules(folders=(FOLDER,)), 1)
    immich.answer = me(200, {"id": str(OTHER)})
    assert visit(owner=None).get("/api/sources").json()["state"] == "missing"


def test_the_builder_can_change_the_map_while_immich_is_asked(visit, settings, data, immich) -> None:
    """The same, when the builder knows it first: its new mark does not make the old rules those of the new account."""
    sources.write_rules(settings.sources, sources.Rules(folders=(FOLDER,)), 1)

    def meanwhile(_: httpx.Request) -> httpx.Response:
        mark(data, sql.owner_mark(OTHER))
        return httpx.Response(200, json={"id": str(OTHER)})

    immich.answer = meanwhile
    assert visit(owner=None).get("/api/sources").json()["state"] == "missing"


def test_rules_that_cannot_be_put_away_are_not_offered(visit, before, settings, immich, monkeypatch) -> None:
    def full(*_: Any) -> None:
        raise OSError("disk")

    monkeypatch.setattr(sources, "set_aside", full)
    immich.answer = me(200, {"id": str(OTHER)})
    client = visit(owner=None)
    assert code_of(client.get("/api/sources")) == "sources_unwritable"
    assert code_of(client.put("/api/sources", json={"revision": 0, "exclude": {}})) == "sources_unwritable"
    assert sources.rules_owner(settings.sources) != sql.owner_mark(OTHER)


def test_a_rules_folder_that_cannot_be_written(visit, settings, data, immich, owner, monkeypatch) -> None:
    def refused(*_: Any) -> None:
        raise OSError("read-only")

    sources.write_rules(settings.sources, sources.Rules(folders=(FOLDER,)), 1)
    monkeypatch.setattr(sources, "write_owner", refused)
    immich.answer = me(200, {"id": str(owner)})
    assert visit(owner=None).get("/api/sources").json()["exclude"]["folders"] == [FOLDER]  # an update stops nothing
    immich.answer = me(200, {"id": str(OTHER)})
    client = visit(owner=None)
    assert code_of(client.get("/api/sources")) == "sources_unwritable"
    # Then the builder makes the map of the other account: the rules do not become its own by that.
    mark(data, sql.owner_mark(OTHER))
    assert code_of(client.get("/api/sources")) == "sources_unwritable"


def test_the_first_minutes_end_with_the_same_session(
    make_app, browser, log_in, snapshot, data, immich, clocks, monkeypatch
) -> None:
    """Signed in before the first map, when the key may not say whose it is."""
    immich.answer = me(403)
    later = data / "later"
    (data / "snapshots").rename(later)
    client = browser(make_app(owner=None))
    log_in(client)
    assert code_of(client.get("/api/current")) == "no_snapshot"
    later.rename(data / "snapshots")
    clocks.advance(app_module.ASK_S)
    assert client.get("/api/progress").json()["ready"] is True
    shown(client, snapshot, with_cell(data, snapshot))


# ---- an older installation: one account, no setting, a map without a mark ----


def test_one_account_and_no_setting_works_as_before(visit, snapshot, data, immich, library, owner) -> None:
    mark(data, None)
    immich.answer = me(403, {"message": "Missing required permission: user.read"})
    library.owners = [owner]
    client = visit(owner=None)
    shown(client, snapshot, with_cell(data, snapshot))
    assert client.get("/healthz").text == "ok"
    ids = [r["id"] for r in client.get("/api/search", params={"q": "dog", "k": 20}).json()["results"]]
    assert ids == snapshot.uuids[:20]
    assert [q for q, _ in library.statements].count(sql.OWNERS_SQL) == 1


def test_a_map_from_before_with_two_accounts_is_not_shown(visit, snapshot, data, immich, library, caplog) -> None:
    mark(data, None)
    immich.answer = me(403)
    client = visit(owner=None)
    gone(client, snapshot, with_cell(data, snapshot))
    # No account is chosen, so there is no query for one either.
    for path in ("/api/search?q=dog", "/api/sources"):
        assert code_of(client.get(path)) == "account_unknown"
    [line] = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert "2 account(s)" in line and "STARLIGHTBOX_OWNER_ID" in line
    nothing_of_the_other(caplog.text)

    # Choosing one does not make that old map this account's: it was made of everybody's photos.
    gone(visit(), snapshot, with_cell(data, snapshot))


def test_a_new_installation_with_two_accounts_says_why_there_is_no_map(
    visit, data, immich, library, owner, monkeypatch
) -> None:
    monkeypatch.setattr(app_module, "POLL_S", 0.02)
    shutil.rmtree(data / "snapshots")
    immich.answer = me(403)
    # The builder stops too, so "the map is being built" would stay on the screen for ever.
    client = visit(owner=None)
    assert code_of(client.get("/api/current")) == "account_unknown"
    # Then somebody chooses one for the builder, and its first build runs.
    (data / "snapshots").mkdir()
    mark(data, sql.owner_mark(owner))
    deadline = time.monotonic() + 10
    while code_of(client.get("/api/current")) != "no_snapshot":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    (data / "snapshots" / sql.OWNER_FILE).unlink()
    assert code_of(visit().get("/api/current")) == "no_snapshot"
    library.owners = [owner]
    assert code_of(visit(owner=None).get("/api/current")) == "no_snapshot"


def test_an_empty_immich_asks_for_no_setting(visit, data, immich, library, caplog) -> None:
    shutil.rmtree(data / "snapshots")
    immich.answer = me(403)
    library.owners = []
    assert code_of(visit(owner=None).get("/api/current")) == "no_snapshot"
    assert not [r for r in caplog.records if r.levelno == logging.ERROR]


def test_a_second_account_that_comes_later_shows_nothing_of_itself(
    visit, snapshot, data, immich, library, owner, monkeypatch
) -> None:
    """One account and nothing configured. Until somebody chooses, the first one's map stays, with its answers."""
    monkeypatch.setattr(app_module, "POLL_S", 0.02)
    immich.answer = me(403)
    i = with_cell(data, snapshot)
    for old_map in (False, True):  # with the builder's mark, and without one, from an older version
        library.owners = [owner]
        if old_map:
            mark(data, None)
        client = visit(owner=None)
        shown(client, snapshot, i)
        library.owners = [owner, OTHER]
        time.sleep(0.1)
        shown(client, snapshot, i)
        for path in ("/api/search?q=dog&k=60", "/api/sources", f"/api/similar/{snapshot.uuids[0]}"):
            answer = client.get(path)
            assert answer.status_code == 200
            nothing_of_the_other(answer.text)
    # A restart cannot tell any more whose the unmarked map is.
    gone(visit(owner=None), snapshot, i)


def test_the_only_account_is_not_the_chosen_one(visit, snapshot, data, library, owner) -> None:
    mark(data, None)
    library.owners = [owner]
    gone(visit(owner=OTHER), snapshot, with_cell(data, snapshot))


def test_the_database_does_not_answer_at_the_start(visit, snapshot, data, library, owner, monkeypatch) -> None:
    import psycopg

    monkeypatch.setattr(app_module, "POLL_S", 0.02)
    mark(data, None)
    library.owners = [owner]
    library.connect_error = psycopg.OperationalError("down")
    client = visit()
    assert client.get("/healthz").status_code == 503  # nobody could tell whose photos these are
    library.connect_error = None
    deadline = time.monotonic() + 10
    while client.get("/healthz").status_code != 200:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    shown(client, snapshot, with_cell(data, snapshot))


def test_without_a_database_a_map_without_a_mark_needs_nobody_chosen(visit, snapshot, data, immich) -> None:
    mark(data, None)
    immich.answer = me(403)
    assert visit(owner=None, database=False).get("/healthz").status_code == 200  # the demo
    gone_client = visit(database=False)
    assert code_of(gone_client.get("/api/current")) == "account_unknown"


def test_the_setting_must_be_an_id(environ, owner) -> None:
    assert load_settings(environ).owner == owner
    assert str(owner) not in repr(load_settings(environ))
    assert load_settings({**environ, "STARLIGHTBOX_OWNER_ID": ""}).owner is None
    with pytest.raises(ConfigError, match="STARLIGHTBOX_OWNER_ID") as info:
        load_settings({**environ, "STARLIGHTBOX_OWNER_ID": "someone@example.com"})
    assert "someone@example.com" not in str(info.value)


def test_the_fixture_has_the_captions_this_file_looks_through(snapshot) -> None:
    raw = (snapshot.folder / "captions.json.gz").read_bytes()
    assert len([c for c in json.loads(gzip.decompress(raw)) if c]) > 100

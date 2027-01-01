"""The source manager's routes (docs/specs/api.md §13) on the synthetic snapshot and a fake Postgres.

Every folder, album and person below is made up. The fake answers the choice queries with canned rows and the
"which assets do the rules leave out" query by the rule kinds in its parameters.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from constellation_api.errors import ERRORS, MESSAGES
from constellation_api.sources import MAX_FOLDERS, folder_tree
from constellation_core import immich as sql
from constellation_core import sources

FOLDER = "/library/Synthetic private folder"
ALBUM_ID = "00000000-0000-4000-8000-0000000000c1"
ALBUM_NAME = "Synthetic album name"
OWNER = "00000000-0000-4000-8000-00000000ffff"
GROUP = "00000000-0000-4000-8000-0000000000b1"
PERSON = f"p:{OWNER}:{GROUP}"
PERSON_NAME = "Synthetic Person"
PRIVATE = (FOLDER, "Synthetic private", ALBUM_ID, ALBUM_NAME, OWNER, GROUP, PERSON_NAME)

FOLDER_ROWS = [(FOLDER + "/2019", 7), (FOLDER, 3), ("/external/phone", 2), ("not a path", 9), ("", 1)]
PEOPLE_ROWS = [(UUID(OWNER), UUID(GROUP), f" {PERSON_NAME} ", 4)]
ALBUM_ROWS = [(UUID(ALBUM_ID), ALBUM_NAME, 5)]


def code_of(response) -> str:
    error = response.json()["error"]
    assert ERRORS[error["code"]] == response.status_code
    assert error["message"] == MESSAGES["en"][error["code"]]
    return error["code"]


@pytest.fixture
def rules_path(settings) -> Path:
    """The rules file of the app's settings; conftest made its folder."""
    return settings.sources


@pytest.fixture
def db(postgres, snapshot):
    """The conftest fake plus the source queries. ``db.albums`` switches the album grant on; ``db.left_out`` maps a
    rule kind to the snapshot points it leaves out."""
    original = postgres.answer
    postgres.albums = False
    postgres.left_out = {
        "folders": snapshot.uuids[0:10],
        "people": snapshot.uuids[5:15],
        "albums": snapshot.uuids[20:22],
        "periods": snapshot.uuids[30:31],
        "video": snapshot.uuids[40:43],
    }

    def answer(query: str, params: Any) -> list[tuple[Any, ...]]:
        if query == sql.GRANTS_SQL and params[0].removeprefix("public.") in sql.ALBUM_TABLES:
            readable = (True, True, False, False, False, False)
            return [readable] if postgres.albums else [(False, None, None, None, None, None)]
        if query == sql.ALBUM_COLUMNS_SQL:
            keys = [("album_asset", "albumsId"), ("album_asset", "assetsId")]
            return [("album", c) for c in sql.ALBUM_COLUMNS] + keys
        if query == sql.SUMMARY_SQL:
            return [(12, 3, dt.date(2004, 5, 6), dt.date(2026, 12, 1))]
        if query == sql.FOLDERS_SQL:
            return FOLDER_ROWS
        if query == sql.PEOPLE_COUNTS_SQL:
            return PEOPLE_ROWS
        if query == sql.albums_sql(sql.AlbumAccess("albumsId", "assetsId")):
            return ALBUM_ROWS
        if query != sql.VISIBLE_IDS_SQL and query.startswith("SELECT a.id\nFROM asset a\nWHERE"):
            sql.check_statement(query)
            params = params or {}
            out: list[str] = []
            for kind in ("folders", "people", "albums"):
                if f"src_{kind}" in params:
                    out += postgres.left_out[kind]
            if "src_from" in params:
                out += postgres.left_out["periods"]
            if "a.type = 'VIDEO'" in query:
                out += postgres.left_out["video"]
            return [(UUID(u),) for u in out]
        return original(query, params)

    postgres.answer = answer
    return postgres


@pytest.fixture
def app_client(make_app, browser, log_in, db, rules_path):
    client = browser(make_app(sources=rules_path))
    assert log_in(client).status_code == 303
    return client


def put(client, exclude: dict[str, Any], revision: int = 0, **headers: str):
    return client.put(
        "/api/sources",
        content=json.dumps({"revision": revision, "exclude": exclude}),
        headers={"Content-Type": "application/json", **headers},
    )


def hidden_indices(answer: dict[str, Any]) -> set[int]:
    bits = base64.b64decode(answer["bits"])
    assert len(bits) == (answer["n"] + 7) // 8
    return {i for i in range(answer["n"]) if bits[i >> 3] >> (i & 7) & 1}


# ---- GET /api/sources ----


def test_the_choices_with_their_counts(app_client, db) -> None:
    answer = app_client.get("/api/sources")
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert (body["state"], body["revision"], body["savedAt"]) == ("missing", 0, None)
    assert body["exclude"] == sources.NO_RULES.to_json()
    choices = body["choices"]
    assert choices["folders"] == [
        {"path": "/external", "count": 2},
        {"path": "/external/phone", "count": 2},
        {"path": "/library", "count": 10},
        {"path": FOLDER, "count": 10},
        {"path": FOLDER + "/2019", "count": 7},
    ]
    assert choices["foldersTruncated"] is False
    assert choices["albums"] is None  # no grant: albums are not offered
    assert choices["people"] == [{"key": PERSON, "name": PERSON_NAME, "count": 4}]
    assert choices["types"] == {"video": 12, "screenshot": 3}
    assert choices["dates"] == {"first": "2004-05-06", "last": "2026-12-01"}

    db.albums = True
    assert app_client.get("/api/sources").json()["choices"]["albums"] == [
        {"id": ALBUM_ID, "name": ALBUM_NAME, "count": 5}
    ]


def test_a_big_tree_loses_its_deepest_levels_first() -> None:
    rows = [(f"/a/b{i}/c{j}", 1) for i in range(60) for j in range(100)]
    nodes, cut = folder_tree(rows)
    assert cut and len(nodes) == 1 + 60  # /a and its 60 children; the 6,000 grandchildren went
    assert {"path": "/a", "count": 6000} in nodes
    assert all(n["path"].count("/") <= 2 for n in nodes)
    assert len(folder_tree(rows, limit=10_000)[0]) == 1 + 60 + 6000
    assert MAX_FOLDERS == 5000


# ---- PUT /api/sources ----


def test_saving_writes_the_file_and_the_next_revision(app_client, rules_path) -> None:
    exclude = {"folders": [FOLDER + "/"], "people": [PERSON], "types": ["video"]}
    answer = put(app_client, exclude)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["state"], body["revision"]) == ("ok", 1)
    assert body["exclude"]["folders"] == [FOLDER]  # normalised
    on_disk = sources.read_rules(rules_path)
    assert on_disk.state == "ok" and on_disk.rules.people == (PERSON,)
    assert (rules_path.parent / "history" / "sources-1.json").is_file()
    assert app_client.get("/api/sources").json()["revision"] == 1
    assert put(app_client, {}, revision=1).json()["revision"] == 2


def test_a_save_from_an_older_page_is_refused(app_client, rules_path) -> None:
    assert put(app_client, {"types": ["video"]}).status_code == 200
    stale = put(app_client, {"types": ["screenshot"]}, revision=0)
    assert stale.status_code == 409 and code_of(stale) == "sources_changed"
    assert sources.read_rules(rules_path).rules.types == ("video",)


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"exclude": {}}',
        b'{"revision": "0", "exclude": {}}',
        b'{"revision": -1, "exclude": {}}',
        b'{"revision": 0, "exclude": {}, "more": 1}',
        b'{"revision": 0, "exclude": {"folders": ["relative/path"]}}',
        b'{"revision": 0, "exclude": {"albums": ["Synthetic album name"]}}',
        b'{"revision": 0, "exclude": {"tags": []}}',
    ],
)
def test_a_bad_body_is_refused_without_writing(app_client, rules_path, body: bytes) -> None:
    answer = app_client.put("/api/sources", content=body, headers={"Content-Type": "application/json"})
    assert code_of(answer) == "bad_request"
    assert not rules_path.exists()


def test_origin_type_and_size_are_checked(app_client, rules_path) -> None:
    assert code_of(put(app_client, {}, Origin="http://elsewhere.test")) == "bad_origin"
    plain = app_client.put("/api/sources", content=b"{}", headers={"Content-Type": "text/plain"})
    assert code_of(plain) == "bad_content_type"
    big = json.dumps({"revision": 0, "exclude": {"folders": ["/x" * 140_000]}})
    assert (
        code_of(app_client.put("/api/sources", content=big, headers={"Content-Type": "application/json"}))
        == "too_large"
    )
    assert not rules_path.exists()


def test_a_folder_that_cannot_be_written_keeps_the_old_rules(make_app, browser, log_in, db, tmp_path) -> None:
    client = browser(make_app(sources=tmp_path / "missing-folder" / "sources.json"))
    log_in(client)
    answer = put(client, {"types": ["video"]})
    assert answer.status_code == 503 and code_of(answer) == "sources_unwritable"


# ---- GET /api/hidden ----


def test_hidden_marks_exactly_the_points_the_rules_leave_out(app_client, snapshot, db) -> None:
    v = snapshot.version
    empty = app_client.get("/api/hidden", params={"version": v})
    assert empty.status_code == 200 and empty.headers["cache-control"] == "no-store"
    assert empty.json()["count"] == 0 and hidden_indices(empty.json()) == set()
    assert not [
        q for q, _ in db.statements if q != sql.VISIBLE_IDS_SQL and q.startswith("SELECT a.id\nFROM")
    ]  # no rules: no query

    put(app_client, {"folders": [FOLDER], "types": ["video"]})
    body = app_client.get("/api/hidden", params={"version": v}).json()
    want = set(range(0, 10)) | set(range(40, 43))
    assert hidden_indices(body) == want and body["count"] == len(want)
    assert (body["version"], body["n"], body["revision"], body["state"]) == (v, snapshot.n, 1, "ok")


def test_each_kind_of_rule_reaches_the_query(app_client, snapshot, db) -> None:
    db.albums = True
    cases = [
        ({"people": [PERSON]}, set(range(5, 15))),
        ({"albums": [ALBUM_ID]}, {20, 21}),
        ({"periods": [{"from": "2010-01-01", "to": "2010-12-31"}]}, {30}),
        ({"types": ["video"]}, {40, 41, 42}),
    ]
    for revision, (exclude, want) in enumerate(cases):
        assert put(app_client, exclude, revision=revision).status_code == 200
        body = app_client.get("/api/hidden", params={"version": snapshot.version}).json()
        assert hidden_indices(body) == want, exclude


def test_album_rules_without_the_grant_hide_nothing_and_say_so(app_client, snapshot, db) -> None:
    put(app_client, {"albums": [ALBUM_ID]})
    body = app_client.get("/api/hidden", params={"version": snapshot.version}).json()
    assert body["count"] == 0 and body["albumsIgnored"] == 1


def test_hidden_is_reused_until_the_rules_change(app_client, snapshot, db) -> None:
    put(app_client, {"types": ["video"]})
    count = lambda: sum(  # noqa: E731
        1 for q, _ in db.statements if q != sql.VISIBLE_IDS_SQL and q.startswith("SELECT a.id\nFROM")
    )
    app_client.get("/api/hidden", params={"version": snapshot.version})
    app_client.get("/api/hidden", params={"version": snapshot.version})
    assert count() == 1
    put(app_client, {"types": ["video"], "folders": [FOLDER]}, revision=1)
    assert len(hidden_indices(app_client.get("/api/hidden", params={"version": snapshot.version}).json())) == 13
    assert count() == 2


def test_hidden_needs_one_served_version(app_client) -> None:
    assert code_of(app_client.get("/api/hidden")) == "bad_request"
    assert code_of(app_client.get("/api/hidden?version=a&version=b")) == "bad_request"
    assert code_of(app_client.get("/api/hidden", params={"version": "20200101T000000Z-abcdef"})) == "snapshot_gone"


DAMAGE = {
    "not JSON": b"{broken",
    "one bad entry": b'{"format": 1, "revision": 2, "exclude": {"types": ["audio"]}}',
    "gone": None,
}


@pytest.mark.parametrize("damage", DAMAGE)
def test_a_damaged_file_counts_as_its_newest_good_copy(app_client, snapshot, rules_path, db, damage: str) -> None:
    put(app_client, {"types": ["video"]})
    put(app_client, {"types": ["video"], "folders": [FOLDER]}, revision=1)
    put(app_client, {}, revision=2)
    (rules_path.parent / "history" / "sources-3.json").write_bytes(b"also broken")
    break_file(rules_path, DAMAGE[damage])
    body = app_client.get("/api/sources").json()
    assert (body["state"], body["revision"], body["exclude"]["folders"]) == ("restored", 2, [FOLDER])
    hidden = app_client.get("/api/hidden", params={"version": snapshot.version}).json()
    assert hidden["state"] == "restored" and hidden["count"] == 13
    assert app_client.get("/api/status").json()["notice"] is None  # new maps go on
    # Saving makes a good file again, with a revision past any the history knows.
    assert put(app_client, {"types": ["video"]}, revision=2).json()["revision"] == 4
    assert app_client.get("/api/sources").json()["state"] == "ok"


@pytest.mark.parametrize("damage", DAMAGE)
def test_a_damaged_file_without_a_copy_says_what_to_do(app_client, snapshot, rules_path, db, data, damage: str) -> None:
    put(app_client, {"types": ["video"]})
    (rules_path.parent / "history" / "sources-1.json").write_bytes(b"broken too")
    break_file(rules_path, DAMAGE[damage])
    body = app_client.get("/api/sources").json()
    assert body["state"] == "corrupt" and body["exclude"] == sources.NO_RULES.to_json()
    assert app_client.get("/api/current").json()["version"] == snapshot.version  # the map stays
    ended = {"format": 1, "running": None, "ended": "2026-12-30T05:15:00Z", "result": "failed", "why": "failed"}
    (data / "snapshots" / sql.STATUS_FILE).write_text(json.dumps(ended))
    status = app_client.get("/api/status").json()
    assert (status["build"]["why"], status["notice"]) == ("sources", "sources")
    assert put(app_client, {"types": ["video"]}, revision=0).json()["revision"] == 2
    status = app_client.get("/api/status").json()
    assert (status["build"]["why"], status["notice"]) == ("failed", None)


def test_a_damaged_file_and_no_map(make_app, browser, log_in, rules_path, db, data) -> None:
    rules_path.write_bytes(b"broken")
    (data / "state").mkdir()
    (data / "state" / "progress.json").write_text('{"format": 1, "stage": "failed"}')
    (data / "snapshots").rename(data / "gone")
    client = browser(make_app())
    log_in(client)
    assert client.get("/api/progress").json()["stage"] == "sources"
    rules_path.unlink()
    assert client.get("/api/progress").json()["stage"] == "failed"


def break_file(path: Path, content: bytes | None) -> None:
    if content is None:
        path.unlink()
    else:
        path.write_bytes(content)


# ---- on, off and private ----


def test_the_routes_are_off_without_a_database(make_app, browser, log_in, rules_path, snapshot) -> None:
    client = browser(make_app(database=False, sources=rules_path))
    log_in(client)
    assert client.get("/api/current").json()["features"]["sources"] is False
    assert code_of(client.get("/api/sources")) == "not_found"
    assert code_of(put(client, {})) == "not_found"
    assert code_of(client.get("/api/hidden", params={"version": snapshot.version})) == "not_found"


def test_the_routes_need_the_login(make_app, browser, rules_path, snapshot) -> None:
    client = browser(make_app(sources=rules_path))
    assert code_of(client.get("/api/sources")) == "unauthenticated"
    assert code_of(put(client, {})) == "unauthenticated"
    assert code_of(client.get("/api/hidden", params={"version": snapshot.version})) == "unauthenticated"
    assert not rules_path.exists()


def test_no_folder_album_or_person_reaches_a_log_line(app_client, snapshot, db, rules_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    db.albums = True
    app_client.get("/api/sources")
    exclude = {"folders": [FOLDER], "albums": [ALBUM_ID], "people": [PERSON], "types": ["video"]}
    put(app_client, exclude)
    put(app_client, exclude, revision=0)  # refused: stale
    put(app_client, {"folders": ["Synthetic private relative"]}, revision=1)  # refused: bad
    app_client.get("/api/hidden", params={"version": snapshot.version})
    rules_path.write_bytes(json.dumps({"format": 1, "revision": 9, "exclude": {"folders": [FOLDER + "\n"]}}).encode())
    app_client.get("/api/sources")
    assert "sources: saved revision 1 (1 folders, 1 albums, 1 people, 0 periods, 1 types)" in caplog.text
    assert "hidden" in caplog.text
    for value in PRIVATE:
        assert value not in caplog.text, value

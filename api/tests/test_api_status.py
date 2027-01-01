"""``GET /api/status`` (api.md §17): how the builds go, and what the API itself does without a part of Immich."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from constellation_api import store
from constellation_core import immich as sql
from constellation_core import sources

NO_SELECT = sql.Grant(exists=True, select=False)
GOOD = {
    "format": 1,
    "running": None,
    "ended": "2026-12-27T05:00:00Z",
    "result": "unchanged",
    "why": None,
    "lost": {},
    "failures": 0,
    "immich": "4.0.1",
    "off": {},
}
RAN = {"running": None, "ended": "2026-12-27T05:00:00Z", "result": "unchanged", "why": None, "lost": [], "failures": 0}


def note(data: Path, **changes: Any) -> None:
    (data / "snapshots" / sql.STATUS_FILE).write_text(json.dumps({**GOOD, **changes}))


def off(why: str = "right", holds: bool = False) -> dict[str, Any]:
    return {"why": why, "since": "2026-12-27T04:00:00Z", "holds": holds}


def versions(immich: Any, answer: Any) -> list[httpx.Request]:
    """Lets the fake Immich say its version; returns the requests for it, as they come."""
    asked: list[httpx.Request] = []
    other = immich.answer

    def said(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/server/version":
            return other(request)
        asked.append(request)
        return answer() if callable(answer) else answer

    immich.answer = said
    return asked


def of(major: int, minor: int, patch: int) -> httpx.Response:
    return httpx.Response(200, json={"major": major, "minor": minor, "patch": patch})


def test_a_healthy_installation(client, data, immich, snapshot) -> None:
    asked = versions(immich, of(4, 0, 1))
    note(data)
    answer = client.get("/api/status")
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    manifest = json.loads((snapshot.folder / "manifest.json").read_text())
    assert answer.json() == {
        "immich": {"version": "4.0.1", "tested": True},
        "map": {"builtAt": manifest["builtAt"], "waiting": manifest["counts"]["waiting"]},
        "build": RAN,
        "off": [],
        "notice": None,
        "setupCommand": False,
    }
    # No key goes with that question, because nobody has to give a right for it.
    (request,) = asked
    assert request.method == "GET" and "x-api-key" not in request.headers


def test_the_version_is_asked_again_after_a_while_only(client, data, immich, clocks) -> None:
    now = [of(4, 0, 1)]
    asked = versions(immich, lambda: now[0])

    def said() -> Any:
        return client.get("/api/status").json()["immich"]

    assert [said(), said()] == [{"version": "4.0.1", "tested": True}] * 2 and len(asked) == 1
    now[0] = of(5, 0, 0)
    clocks.advance(store.VERSION_S)
    # Outside the tested range it says so, and that is all.
    assert said() == {"version": "5.0.0", "tested": False} and client.get("/api/current").status_code == 200
    now[0] = httpx.Response(500)
    clocks.advance(store.VERSION_S)
    assert said() == {"version": "5.0.0", "tested": False} and len(asked) == 3
    clocks.advance(store.VERSION_RETRY_S)
    assert said() and len(asked) == 4


def test_an_immich_that_does_not_answer(client, data, immich) -> None:
    def silent() -> httpx.Response:
        raise httpx.ConnectError("a host that must not come out")

    versions(immich, silent)
    assert client.get("/api/status").json()["immich"] is None
    note(data, immich="3.4.3")  # what the builder heard at the last build
    assert client.get("/api/status").json()["immich"] == {"version": "3.4.3", "tested": True}


class Drip(httpx.AsyncByteStream):
    """An answer that never ends: ``chunk`` now and then."""

    def __init__(self, chunk: bytes, pause: float) -> None:
        self.chunk, self.pause, self.sent = chunk, pause, 0

    async def __aiter__(self) -> Any:
        while True:
            await asyncio.sleep(self.pause)
            self.sent += len(self.chunk)
            yield self.chunk


@pytest.mark.parametrize(("chunk", "pause"), [(b" " * 1000, 0), (b" ", 0.01)], ids=["very long", "very slow"])
def test_an_answer_without_an_end_keeps_no_page_waiting(
    client, data, immich, monkeypatch, chunk: bytes, pause: float
) -> None:
    monkeypatch.setattr(store, "VERSION_TIMEOUT_S", 0.2)
    drip = Drip(chunk, pause)
    versions(immich, lambda: httpx.Response(200, stream=drip))
    began = time.monotonic()
    assert client.get("/api/status").json()["immich"] is None
    assert time.monotonic() - began < 5 and drip.sent <= store.VERSION_BYTES + len(chunk)


def test_other_answers_than_a_version(client, data, immich, clocks) -> None:
    for answer in (
        httpx.Response(200, text="<html>Sign in</html>"),
        httpx.Response(302, headers={"Location": "http://elsewhere.example/"}),
        httpx.Response(200, json={"major": 4, "minor": 0, "patch": 1, "more": "x" * 5000}),
    ):
        asked = versions(immich, answer)
        clocks.advance(store.VERSION_S)
        assert client.get("/api/status").json()["immich"] is None and len(asked) == 1


def test_only_an_installation_with_the_setup_command_names_it(make_app, browser, log_in, data) -> None:
    client = browser(make_app(setup_command=True))
    log_in(client)
    assert client.get("/api/status").json()["setupCommand"] is True


def test_albums_that_nobody_ever_gave_are_not_mentioned(client, data) -> None:
    def said(**changes: Any) -> Any:
        note(data, off={"albums": {**off(), **changes}})
        return client.get("/api/status").json()["off"]

    assert said(since=None) == []
    assert said(since=None, holds=True) == [{"part": "albums", "why": "right", "holds": True}]
    assert said() == [{"part": "albums", "why": "right", "holds": False}]


def test_a_builder_from_before_this_note(client, data) -> None:
    body = client.get("/api/status").json()
    assert body["build"] == {**RAN, "ended": None, "result": None} and body["off"] == [] and body["notice"] is None
    assert body["map"]["builtAt"]


@pytest.mark.parametrize(
    ("changes", "notice"),
    [
        ({}, None),
        ({"result": "failed", "why": "setup", "lost": {"photos": "right"}, "failures": 1}, "setup"),
        ({"result": "failed", "why": "version", "lost": {"photos": "missing"}, "failures": 2}, None),
        ({"result": "failed", "why": "version", "lost": {"photos": "missing"}, "failures": 3}, "failing"),
        ({"result": "stopped", "failures": 3}, "failing"),
        ({"result": "failed", "why": "embeddings", "failures": 7}, None),
        # The runs since then could not start, so what was wrong still is.
        ({"result": "paused", "failures": 3}, "failing"),
        ({"result": "paused", "why": "setup", "lost": {"photos": "right"}, "failures": 1}, "setup"),
        ({"result": "low_memory", "why": "embeddings", "failures": 7}, None),
        ({"result": "paused"}, None),
        ({"off": {"faces": off()}}, None),
        ({"off": {"faces": off(holds=True)}}, "setup"),
        ({"off": {"faces": off("missing", holds=True)}}, "held"),
        (
            {"off": {"albums": off("missing", holds=True)}, "result": "failed", "why": "failed", "failures": 3},
            "failing",
        ),
    ],
)
def test_when_the_map_says_something(client, data, changes: dict[str, Any], notice: str | None) -> None:
    note(data, **changes)
    assert client.get("/api/status").json()["notice"] == notice


def test_only_codes_times_and_counts_come_out(client, data, snapshot) -> None:
    private = "/library/private"
    note(
        data,
        running=private,
        ended=f"2026-12-27T05:00:00Z {private}",
        result="failed",
        why=private,
        lost={private: "right", "photos": private, "files": "missing"},
        failures="3",
        immich=private,
        off={private: off(), "faces": {**off(), "why": private}, "places": {**off("missing"), "path": private}},
        path=private,
    )
    body = client.get("/api/status").json()
    assert private not in json.dumps(body)
    assert body["off"] == [{"part": "places", "why": "missing", "holds": False}]
    assert body["build"] == {**RAN, "ended": None, "result": "failed"} and body["immich"] is None
    note(data, result="failed", why="version", lost={private: "right", "photos": private, "files": "missing"})
    assert client.get("/api/status").json()["build"]["lost"] == ["files"]


@pytest.mark.parametrize(
    "text", ["", "{", "[]", "[" * 9000, '{"format": 2, "result": "failed"}', '{"format": 1, "off": 1}']
)
def test_a_note_that_cannot_be_used(client, data, text: str) -> None:
    (data / "snapshots" / sql.STATUS_FILE).write_text(text)
    body = client.get("/api/status").json()
    assert (body["build"]["result"], body["off"], body["notice"]) == (None, [], None)


def test_a_note_that_is_a_link_is_not_followed(client, data) -> None:
    (data / "other").write_text(json.dumps({**GOOD, "failures": 9}))
    (data / "snapshots" / sql.STATUS_FILE).symlink_to(data / "other")
    assert client.get("/api/status").json()["build"]["failures"] == 0


def test_the_first_minutes_name_a_version_that_does_not_work(make_app, browser, log_in, data, immich) -> None:
    versions(immich, of(5, 0, 0))
    (data / "snapshots").rename(data / "later")
    (data / "state").mkdir()
    client = browser(make_app())
    log_in(client)
    for stage, version in (("version", "5.0.0"), ("reading", None)):
        (data / "state" / "progress.json").write_text(json.dumps({"format": 1, "stage": stage}))
        assert client.get("/api/progress").json().get("version") == version


# ---- The last map goes on ----


@pytest.mark.parametrize("lost", ["asset_file", "asset_exif", "asset_face", "person"])
def test_similar_photos_go_on_without_what_they_do_not_need(
    make_app, browser, log_in, postgres, snapshot, lost: str
) -> None:
    postgres.facts.grants[lost] = NO_SELECT
    postgres.facts.columns.pop(lost)
    client = browser(make_app())
    assert log_in(client).status_code == 303
    answer = client.get(f"/api/similar/{snapshot.uuids[0]}?k=5")
    assert answer.status_code == 200 and len(answer.json()["results"]) == 5


@pytest.mark.parametrize("column", ["id", "ownerId", "visibility", "deletedAt", "isOffline", "status"])
def test_nothing_is_asked_when_nobody_can_tell_what_is_hidden(
    make_app, browser, log_in, postgres, snapshot, column: str
) -> None:
    del postgres.facts.columns["asset"][column]
    client = browser(make_app())
    assert log_in(client).status_code == 303
    answer = client.get(f"/api/similar/{snapshot.uuids[0]}?k=5")
    assert answer.json()["error"]["code"] == "database_unavailable"
    assert not postgres.sql(sql.NEAREST_SQL) and not postgres.sql(sql.EMBEDDING_OF_SQL)
    assert client.get("/api/current").status_code == 200
    assert client.get(f"/api/thumb/{snapshot.uuids[0]}?v=1").status_code == 200


@pytest.fixture
def stacks(postgres, snapshot) -> UUID:
    """Without its rule on stacks a search also finds ``hidden``, a photo that a stack hides, nearest of all."""
    hidden = UUID("00000000-0000-4000-8000-0000000000d1")
    original = postgres.answer

    def answer(query: str, params: Any) -> list[tuple[Any, ...]]:
        if query.replace("AND true", "") != query:
            assert not postgres.facts.grants["stack"].select
            rows = original(query.replace("AND true", f"AND {sql.STACK_RULE}"), params)
            return [(hidden, 0.01), *rows][: params["k"]] if "k" in params else rows
        if sql.STACK_RULE in query and not postgres.facts.grants["stack"].select:
            raise psycopg.errors.InsufficientPrivilege("permission denied for table stack")
        return original(query, params)

    postgres.answer = answer
    return hidden


def similar(client, snapshot, k: int = 5) -> Any:
    return client.get(f"/api/similar/{snapshot.uuids[0]}?k={k}")


def test_a_photo_that_a_stack_hides_stays_hidden(client, postgres, snapshot, stacks) -> None:
    whole = similar(client, snapshot).json()
    # The right goes away while a connection is open: one answer fails, and the next connection knows.
    postgres.facts.grants["stack"] = NO_SELECT
    assert similar(client, snapshot).json()["error"]["code"] == "database_unavailable"
    for _ in range(2):
        body = similar(client, snapshot).json()
        assert str(stacks) not in json.dumps(body)
    assert body == whole and len(body["results"]) == 5
    assert client.get("/api/search?q=beach&k=5").status_code == 200
    assert str(stacks) not in client.get("/api/search?q=beach&k=5").text


def test_an_open_connection_looks_again_after_a_while(
    make_app, browser, log_in, postgres, snapshot, clocks, stacks
) -> None:
    postgres.facts.grants["stack"] = NO_SELECT
    client = browser(make_app())
    assert log_in(client).status_code == 303
    similar(client, snapshot)
    checks = len(postgres.sql(sql.SHOW_READ_ONLY_SQL))
    similar(client, snapshot)
    assert len(postgres.sql(sql.SHOW_READ_ONLY_SQL)) == checks
    postgres.facts.grants["stack"] = sql.Grant(exists=True, select=True)
    clocks.advance(store.RECHECK_S)
    postgres.statements.clear()
    assert similar(client, snapshot).status_code == 200
    assert len(postgres.sql(sql.SHOW_READ_ONLY_SQL)) == 1 and postgres.sql(sql.NEAREST_SQL)
    # A required part that is gone meanwhile closes the connection.
    del postgres.facts.columns["asset"]["status"]
    clocks.advance(store.RECHECK_S)
    assert similar(client, snapshot).status_code == 503 and all(c.closed for c in postgres.connections)


# ---- Sources without the faces ----


def test_a_rule_on_a_person_still_hides_the_photos_of_the_map(
    make_app, browser, log_in, postgres, snapshot, settings
) -> None:
    postgres.facts.grants["person"] = NO_SELECT
    postgres.facts.columns.pop("person")
    client = browser(make_app())
    assert log_in(client).status_code == 303
    choices = client.get("/api/sources").json()["choices"]
    assert choices["people"] == [] and not postgres.sql(sql.PEOPLE_COUNTS_SQL)

    folder = snapshot.folder
    manifest = json.loads((folder / "manifest.json").read_text())
    csr = store.read_sections((folder / "people.bin").read_bytes(), manifest["files"]["people.bin"])
    spans = [csr["indices"][csr["offsets"][i] : csr["offsets"][i + 1]] for i in range(snapshot.n)]
    person = next(span[0] for span in spans if len(span))
    want = {i for i, span in enumerate(spans) if person in span}
    key = manifest["dictionaries"]["people"][person]["key"]

    sources.write_rules(settings.sources, sources.Rules(people=(key,)), 1)
    body = client.get(f"/api/hidden?version={snapshot.version}").json()
    bits = base64.b64decode(body["bits"])
    assert {i for i in range(snapshot.n) if bits[i >> 3] >> (i & 7) & 1} == want
    assert body["count"] == len(want) > 0

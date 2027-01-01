"""Search by meaning through Immich's own API (docs/specs/api.md §10.4) on a fake Immich and the recording fake
Postgres of conftest. Nothing reaches a network or a database; ``deploy/test-smart-search.py`` asks a real Immich."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from uuid import UUID

import httpx
import psycopg
import pytest
from constellation_api import search, smart
from constellation_api.app import SEARCH_LINES
from constellation_api.config import load_settings
from constellation_api.errors import ERRORS, MESSAGES, ApiError
from constellation_core import immich as sql
from constellation_core.snapshot import check_snapshot, read_file, read_sections, uuid_text

QUERY = "een hond op het strand"
KEY = "the-immich-key"


def own_log(caplog) -> str:
    """What this app logs. The HTTP clients log addresses at INFO, and ``cli.setup_logging`` keeps those out."""
    return "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("constellation"))


def code_of(response: httpx.Response) -> str:
    error = response.json()["error"]
    assert ERRORS[error["code"]] == response.status_code and error["message"] == MESSAGES["en"][error["code"]]
    return error["code"]


def stranger(n: int) -> UUID:
    """A photo that is not on the map: a partner's, or one that came in after the last build."""
    return UUID(int=(0xFFFF << 112) + n)


class Library:
    """What Immich's search finds, best first, in pages as Immich cuts them."""

    def __init__(self, found: list[UUID]) -> None:
        self.found = found
        self.asked: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != smart.SEARCH:
            return httpx.Response(404)
        body = json.loads(request.content)
        self.asked.append(body)
        start = (body["page"] - 1) * body["size"]
        items = self.found[start : start + body["size"]]
        more = start + body["size"] < len(self.found)
        assets = {"count": len(items), "items": [{"id": str(i), "ownerId": "x"} for i in items]}
        return httpx.Response(200, json={"assets": {**assets, "nextPage": str(body["page"] + 1) if more else None}})

    @property
    def pages(self) -> list[tuple[int, int]]:
        return [(b["size"], b["page"]) for b in self.asked]


@pytest.fixture(autouse=True)
def quick(monkeypatch) -> None:
    monkeypatch.setattr(search, "LOCK_WAIT_S", 0.1)
    monkeypatch.setattr(search, "LOCK_POLL_S", 0.02)


@pytest.fixture
def photos(snapshot) -> list[UUID]:
    return [UUID(u) for u in snapshot.uuids]


@pytest.fixture
def library(immich, photos) -> Library:
    library = Library(photos[:100])
    immich.answer = library
    return library


@pytest.fixture
def client(make_app, browser, log_in, library):
    """Somebody who configured no address for the machine learning."""
    client = browser(make_app(ml_url=None))
    log_in(client)
    return client


def ids(response: httpx.Response) -> list[UUID]:
    assert response.status_code == 200, response.text
    return [UUID(r["id"]) for r in response.json()["results"]]


# ---- which way ----


def test_the_settings_say_which_way_and_one_log_line_too(environ, make_app, caplog) -> None:
    caplog.set_level(logging.INFO)
    ml = environ.pop("STARLIGHTBOX_ML_URL")
    no_database = {k: v for k, v in environ.items() if k != "PGHOST"}
    for settings, way in (
        (environ | {"STARLIGHTBOX_ML_URL": ml}, "model"),
        (environ, "immich"),
        (environ | {"STARLIGHTBOX_ML_URL": " "}, "immich"),
        (no_database, None),
        (no_database | {"STARLIGHTBOX_ML_URL": ml}, None),
    ):
        loaded = load_settings(settings)
        assert (loaded.search_by, loaded.search) == (way, way is not None)
        caplog.clear()
        make_app(ml_url=loaded.ml_url, database=loaded.database)
        assert [r.getMessage() for r in caplog.records if r.getMessage().startswith("search:")] == [SEARCH_LINES[way]]
        assert KEY not in caplog.text and "immich.test" not in caplog.text


def test_with_the_address_of_the_machine_learning_immichs_api_is_not_asked(make_app, browser, log_in, immich, model):
    client = browser(make_app())
    log_in(client)
    assert client.get("/api/search", params={"q": QUERY}).status_code == 200
    assert immich.requests == [] and len(model.requests) == 1


def test_without_the_database_search_is_off(make_app, browser, log_in, library) -> None:
    client = browser(make_app(ml_url=None, database=False))
    log_in(client)
    assert client.get("/api/current").json()["features"]["search"] is False
    assert code_of(client.get("/api/search", params={"q": QUERY})) == "not_found"
    assert library.asked == []


# ---- the request and the answer ----


def test_one_request_and_the_answer_in_immichs_order(client, library, immich, model, postgres, photos, owner) -> None:
    assert client.get("/api/current").json()["features"]["search"] is True
    answer = client.get("/api/search", params={"q": f" {QUERY} "}, headers={"Accept-Language": "nl,en;q=0.5"})
    assert answer.headers["cache-control"] == "no-store"
    # The form of the other way (§10.1); the web app wants a number for the score, and Immich gives none.
    assert answer.json() == {"k": 50, "results": [{"id": str(p), "score": 0} for p in photos[:50]]}
    assert re.fullmatch(r"immich;dur=[\d.]+, db;dur=[\d.]+", answer.headers["server-timing"])

    [request] = immich.requests
    assert (request.method, str(request.url)) == ("POST", "http://immich.test:2283/api/search/smart")
    assert request.headers["x-api-key"] == KEY
    asked = {"query": QUERY, "language": "nl", "visibility": "timeline", "size": 50 + search.FOLD_MARGIN, "page": 1}
    assert library.asked == [asked]
    assert model.requests == [] and postgres.sql(sql.NEAREST_SQL)[1:] == []  # the first one warms the connection up
    assert postgres.sql(search.VISIBLE_HITS_SQL) == [{"owner": owner, "ids": photos[:66]}]

    client.get("/api/search", params={"q": QUERY, "k": "3"}, headers={"Accept-Language": "fr"})
    assert (library.asked[-1]["language"], library.asked[-1]["size"]) == ("en", 3 + search.FOLD_MARGIN)


def test_the_hits_go_through_the_filter_of_the_other_way() -> None:
    assert sql.VISIBLE_ASSETS in search.VISIBLE_HITS_SQL and sql.VISIBLE_ASSETS in sql.NEAREST_SQL
    sql.check_statement(search.VISIBLE_HITS_SQL)
    sql.check_owner(search.VISIBLE_HITS_SQL, {"owner": UUID(int=1), "ids": []})


def test_only_visible_photos_of_the_map_come_through(client, library, postgres, photos) -> None:
    library.found = [stranger(1), photos[5], photos[6], stranger(2), photos[7]]
    postgres.invisible = {photos[6]}  # archived, locked, trashed or somebody else's since the build
    assert ids(client.get("/api/search", params={"q": QUERY})) == [photos[5], photos[7]]
    # What is not on the map is not even looked up.
    assert postgres.sql(search.VISIBLE_HITS_SQL)[0]["ids"] == photos[5:8]


def test_a_folded_copy_becomes_its_winner_once(client, library, snapshot, photos) -> None:
    manifest = check_snapshot(snapshot.folder)
    copies = read_sections(read_file(snapshot.folder, manifest, "copies.bin"), manifest["files"]["copies.bin"])
    copy, winner = UUID(uuid_text(bytes(copies["folded"][:16]))), photos[copies["winner"][0]]
    other = next(p for p in photos if p != winner)
    library.found = [copy, other, winner]
    assert ids(client.get("/api/search", params={"q": QUERY})) == [winner, other]


def test_a_photo_hidden_since_the_last_build_is_dropped_without_asking_the_database_again(
    client, library, postgres, clocks, lock, photos
) -> None:
    postgres.invisible.add(photos[1])
    clocks.advance(search.VISIBILITY_S)
    lock.set("free")
    library.found = [photos[0], photos[1], photos[2]]
    assert ids(client.get("/api/search", params={"q": QUERY})) == [photos[0], photos[2]]
    assert photos[1] not in postgres.sql(search.VISIBLE_HITS_SQL)[-1]["ids"]


# ---- when many hits fall away ----


def test_it_asks_for_more_when_too_many_fall_away(client, library, photos, postgres) -> None:
    # One in thirty is on the map, as with the big library of a partner.
    mixed = [photos[i // 30] if i % 30 == 0 else stranger(i) for i in range(2900)]
    library.found = mixed
    assert ids(client.get("/api/search", params={"q": QUERY})) == photos[:50]
    assert library.pages == [(66, 1), (1000, 1), (1000, 2)]
    looked_up = [i for p in postgres.sql(search.VISIBLE_HITS_SQL) for i in p["ids"]]
    assert len(looked_up) == len(set(looked_up))


def test_it_stops_at_the_limit_and_shows_what_there_is(client, library, photos) -> None:
    far = [stranger(i) for i in range(9000)]
    library.found = [*far[:2998], photos[1], photos[0], *far[3000:], *photos[2:60]]
    assert ids(client.get("/api/search", params={"q": QUERY})) == [photos[1], photos[0]]
    assert library.pages == [(66, 1), (1000, 1), (1000, 2), (1000, 3)]


@pytest.mark.parametrize("first", [True, False])
def test_a_slow_immich_is_not_asked_for_more(client, library, photos, monkeypatch, caplog, first) -> None:
    monkeypatch.setattr(search, "MORE_S", 0)
    library.found = [photos[3]] * first + [stranger(i) for i in range(9000)]
    answer = client.get("/api/search", params={"q": QUERY})
    if first:
        assert ids(answer) == [photos[3]]
    else:  # not an empty list: that would say there are no such photos
        assert code_of(answer) == "busy" and "slow" in own_log(caplog)
    assert library.pages == [(66, 1)]


def test_it_does_not_ask_again_when_immich_has_no_more(client, library, photos, caplog) -> None:
    library.found = photos[:20]
    assert ids(client.get("/api/search", params={"q": QUERY})) == photos[:20]
    library.found = []
    assert ids(client.get("/api/search", params={"q": QUERY})) == []
    assert library.pages == [(66, 1)] * 2 and "of the account" not in caplog.text
    # Nothing at all on the map: probably the key of another account. The log says so, with a number only.
    library.found = [stranger(1), stranger(2)]
    assert ids(client.get("/api/search", params={"q": QUERY})) == []
    assert "none of the 2 photos" in caplog.text and str(stranger(1)) not in caplog.text


def test_without_a_map_nothing_is_asked(library) -> None:
    async def scenario() -> str:
        client_ = smart.SmartSearch("http://immich.test", KEY, httpx.MockTransport(library))
        finder = search.Finder(None, None, search.LockCheck(lambda: "free"), dict, client_)
        with pytest.raises(ApiError) as error:
            await finder.search(QUERY, 50, "en")
        await client_.close()
        return error.value.code

    assert asyncio.run(scenario()) == "no_snapshot" and library.asked == []


def test_a_map_of_another_account_is_not_one_being_built(make_app, browser, log_in, library) -> None:
    client = browser(make_app(ml_url=None, owner=UUID(int=7)))
    log_in(client)
    said = {code_of(client.get(path)) for path in ("/api/current", f"/api/search?q={QUERY}")}
    assert said == {"account_unknown"} and library.asked == []


# ---- what can go wrong ----


def raising(exc: Exception):
    def answer(_: httpx.Request) -> httpx.Response:
        raise exc

    return answer


def json_error(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"message": message, "error": "x", "statusCode": status})


@pytest.mark.parametrize(
    ("answer", "code", "retry"),
    [
        (lambda _: json_error(403, "Missing required permission: asset.read"), "search_not_allowed", None),
        (lambda _: json_error(401, "Invalid API key"), "search_not_allowed", None),
        (lambda _: json_error(400, "Smart search is not enabled"), "search_switched_off", None),
        (lambda _: json_error(400, "Validation failed"), "immich_unavailable", "30"),
        (lambda _: json_error(429, "Too many"), "busy", "5"),
        (lambda _: json_error(500, "Internal server error"), "model_unavailable", "60"),
        (lambda _: httpx.Response(502, text="<html>"), "immich_unavailable", "30"),
        (lambda _: httpx.Response(404), "immich_unavailable", "30"),
        (lambda _: httpx.Response(307, headers={"Location": "http://elsewhere.test/"}), "immich_unavailable", "30"),
        (lambda _: httpx.Response(200, text="<html>a login page"), "immich_unavailable", "30"),
        (lambda _: httpx.Response(200, json={"assets": {"items": [{"id": "x"}]}}), "immich_unavailable", "30"),
        (lambda _: httpx.Response(200, json=[]), "immich_unavailable", "30"),
        (raising(httpx.ReadTimeout("slow")), "model_timeout", "30"),
        (raising(httpx.ConnectTimeout("nobody")), "immich_unavailable", "30"),
        (raising(httpx.ConnectError("refused")), "immich_unavailable", "30"),
    ],
)
def test_what_immich_can_answer(client, immich, postgres, caplog, answer, code, retry) -> None:
    caplog.set_level(logging.DEBUG)
    immich.answer = answer
    response = client.get("/api/search", params={"q": QUERY})
    assert (code_of(response), response.headers.get("retry-after")) == (code, retry)
    assert len(immich.requests) == 1 and immich.requests[0].url.host == "immich.test"  # no redirect, no second try
    assert postgres.sql(search.VISIBLE_HITS_SQL) == []
    said = own_log(caplog)
    assert "search: " in said and not any(secret in said for secret in (KEY, "hond", "immich.test"))


def test_an_answer_without_end_is_cut_off(client, immich, monkeypatch) -> None:
    monkeypatch.setattr(smart, "MAX_ANSWER_BYTES", 1000)
    immich.answer = lambda _: httpx.Response(200, content=b'{"assets": {"items": []}}' + b" " * 5000)
    assert code_of(client.get("/api/search", params={"q": QUERY})) == "immich_unavailable"


def test_nothing_private_in_the_log_of_a_good_search(client, photos, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    assert len(ids(client.get("/api/search", params={"q": QUERY}))) == 50
    said = own_log(caplog)
    assert "/api/search 200" in said and not any(secret in said for secret in (KEY, "hond", str(photos[0])))


def test_a_database_that_fails_is_the_databases_error(client, postgres) -> None:
    postgres.fail[search.VISIBLE_HITS_SQL] = psycopg.OperationalError("x")
    assert code_of(client.get("/api/search", params={"q": QUERY})) == "database_unavailable"


def test_a_pause_counts_here_too(client, library, lock) -> None:
    lock.set("held")
    assert code_of(client.get("/api/search", params={"q": QUERY})) == "search_paused"
    assert library.asked == []


def test_the_pause_is_read_again_before_every_request(client, library, monkeypatch) -> None:
    from constellation_api import app as app_module

    library.found = [stranger(i) for i in range(5000)]
    reads = iter(["free", "free", "free", "held"])
    monkeypatch.setattr(app_module, "read_pause_state", lambda *_: next(reads))
    assert code_of(client.get("/api/search", params={"q": QUERY})) == "search_paused"
    assert library.pages == [(66, 1), (1000, 1)]


def test_a_slow_immich_is_cut_off_and_a_long_queue_is_busy(monkeypatch) -> None:
    monkeypatch.setattr(smart, "TIMEOUT_S", 0.4)
    monkeypatch.setattr(smart, "TURN_WAIT_S", 0.1)

    async def scenario() -> list[str]:
        async def hang(_: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5)
            raise AssertionError("not reached")

        immich = smart.SmartSearch("http://immich.test", KEY, httpx.MockTransport(hang))
        free = search.LockCheck(lambda: "free")
        asked = [immich.ask("x", "en", 10, 1, free) for _ in range(smart.REQUESTS + 1)]
        results = await asyncio.gather(*asked, return_exceptions=True)
        await immich.close()
        return [r.code for r in results]

    assert sorted(asyncio.run(scenario())) == ["busy"] + ["model_timeout"] * smart.REQUESTS


# ---- never write to Immich ----


def test_the_client_can_send_nothing_but_this_search() -> None:
    assert {("POST", "/api/search/smart")} == smart.ALLOWED
    seen: list[str] = []

    async def scenario() -> None:
        # Behind a path too, as some proxies have it.
        immich = smart.SmartSearch(
            "http://immich.test/photos", KEY, httpx.MockTransport(lambda r: seen.append(r.url.path) or Library([])(r))
        )
        for method, path in (
            ("DELETE", "/api/assets"),
            ("PUT", "/api/assets"),
            ("POST", "/api/search/metadata"),
            ("PUT", smart.SEARCH),
            ("POST", smart.SEARCH + "/x"),
            ("GET", smart.SEARCH),
        ):
            with pytest.raises(smart.NotAllowed):
                await immich._client.request(method, path)
        assert seen == []
        await immich._client.post(smart.SEARCH, json={"page": 1, "size": 1})
        await immich.close()

    asyncio.run(scenario())
    assert seen == ["/photos/api/search/smart"]


def test_no_other_module_of_the_api_sends_anything_but_a_get() -> None:
    """The other clients say ``GET`` or ``.get(``; the only other POST goes to Immich ML."""
    sends = re.compile(
        r"""\.(?:post|put|patch|delete)\(|\.(?:stream|request|build_request|send)\(\s*["'](?!GET["'])"""
        r"""|\.(?:stream|request|build_request)\(\s*[^"'\s)]"""  # request.stream() reads what the browser sent
    )
    found = {
        path.name: sends.findall(path.read_text(encoding="utf-8"))
        for path in Path(smart.__file__).parent.glob("*.py")
        if sends.search(path.read_text(encoding="utf-8"))
    }
    assert found == {"smart.py": ['.stream("'], "search.py": ['.stream("']}

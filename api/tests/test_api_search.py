"""Search by meaning and similar photos (docs/specs/api.md §10) on a fake Immich ML, a fake lock state file and the
recording fake Postgres of conftest. Nothing reaches a network or a database."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from pathlib import Path
from uuid import UUID

import httpx
import psycopg
import pytest
from constellation_api import cli, search
from constellation_api.errors import ERRORS, MESSAGES
from constellation_core import immich as sql
from constellation_core.snapshot import check_snapshot, read_file, read_sections, uuid_text

QUERY = "een hond op het strand"


def code_of(response: httpx.Response) -> str:
    error = response.json()["error"]
    assert set(response.json()) == {"error"} and set(error) == {"code", "message"}
    assert ERRORS[error["code"]] == response.status_code
    assert error["message"] == MESSAGES["en"][error["code"]]
    assert response.headers["cache-control"] == "no-store"
    return error["code"]


def form_of(request: httpx.Request) -> dict[str, str]:
    """The fields of a ``multipart/form-data`` request; each a plain field, without a file name or a type."""
    kind, _, boundary = request.headers["content-type"].partition("; boundary=")
    assert kind == "multipart/form-data"
    parts = request.content.split(b"--" + boundary.encode())
    assert parts[0] == b"" and parts[-1] == b"--\r\n"
    fields = {}
    for part in parts[1:-1]:
        head, _, value = part.removeprefix(b"\r\n").removesuffix(b"\r\n").partition(b"\r\n\r\n")
        name = re.fullmatch(rb'Content-Disposition: form-data; name="([a-z]+)"', head)
        assert name, head
        fields[name.group(1).decode()] = value.decode()
    return fields


@pytest.fixture(autouse=True)
def quick(monkeypatch) -> None:
    """Waits short enough for a test; the logic is the same."""
    monkeypatch.setattr(search, "LOCK_WAIT_S", 0.3)
    monkeypatch.setattr(search, "LOCK_POLL_S", 0.02)


# ---- search ----


def test_search_asks_the_text_model_once_and_answers_the_nearest(client, model, postgres, immich, owner) -> None:
    answer = client.get("/api/search", params={"q": f"  {QUERY} "})
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["k"] == 50 and len(body["results"]) == 50
    assert body["results"][0] == {"id": str(postgres.nearest[0][0]), "score": 0.9}
    assert body["results"][49] == {"id": str(postgres.nearest[49][0]), "score": round(1 - postgres.nearest[49][1], 4)}

    # Text model only, multipart, the trimmed text in the body and never in the URL.
    [request] = model.requests
    assert (request.method, request.url.path, request.url.query) == ("POST", "/predict", b"")
    assert form_of(request) == {
        "entries": json.dumps({"clip": {"textual": {"modelName": "ViT-L-16-SigLIP2-384__webli"}}}).replace(" ", ""),
        "text": QUERY,
    }
    assert immich.requests == []
    # The vector goes to Postgres as pgvector text, with room for folded copies.
    asked = {"owner": owner, "q": model.VECTOR_TEXT, "k": 50 + search.FOLD_MARGIN}
    assert postgres.sql(sql.NEAREST_SQL)[-1] == asked
    timing = answer.headers["server-timing"]
    assert [part.split(";")[0] for part in timing.split(", ")] == ["embed", "db"]
    assert all(part.split(";")[1].startswith("dur=") for part in timing.split(", "))


def test_k_and_q_are_checked_before_anything_runs(client, model, postgres, snapshot) -> None:
    postgres.statements.clear()
    for query in ({}, {"q": ""}, {"q": "   "}, {"q": "x" * 201}, {"q": ["a", "b"]}):
        assert code_of(client.get("/api/search", params=query)) == "bad_query", query
    for k in ("0", "501", "-1", "a", "5.0", " 5", "", "1" * 7, ["5", "6"]):
        assert code_of(client.get("/api/search", params={"q": "dog", "k": k})) == "bad_k", k
        assert code_of(client.get(f"/api/similar/{snapshot.uuids[0]}", params={"k": k})) == "bad_k", k
    assert model.requests == [] and postgres.statements == []

    assert client.get("/api/search", params={"q": " " + "x" * 200 + " ", "k": "500"}).json()["k"] == 500
    assert client.get("/api/search", params={"q": "dog", "k": "1"}).json()["k"] == 1
    assert len(client.get("/api/search", params={"q": "dog", "k": "3"}).json()["results"]) == 3


def test_a_held_lock_pauses_search_without_calling_the_model(client, model, postgres, lock) -> None:
    postgres.statements.clear()
    lock.set("held")
    answer = client.get("/api/search", params={"q": QUERY})
    assert code_of(answer) == "search_paused" and answer.status_code == 503
    assert answer.headers["retry-after"] == "30"
    assert model.requests == [] and postgres.sql(sql.NEAREST_SQL) == []


@pytest.mark.parametrize("state", ["stale free", "future free", "missing", "not json", "unknown word", "float at"])
def test_an_unknown_or_stale_state_counts_as_held(client, model, lock, state) -> None:
    if state == "stale free":
        lock.set("free", age=6)
    elif state == "future free":
        lock.set("free", age=-6)
    elif state == "missing":
        lock.path.unlink()
    elif state == "not json":
        lock.path.write_text("free")
    elif state == "unknown word":
        lock.set("maybe")
    else:
        lock.path.write_text(json.dumps({"state": "free", "at": lock.clocks.wall + 0.5}))
    assert code_of(client.get("/api/search", params={"q": QUERY})) == "search_paused"
    assert model.requests == []


def test_without_a_pause_file_search_is_never_paused(make_app, browser, log_in, environ, lock, model) -> None:
    from constellation_api.config import ConfigError, load_settings

    assert load_settings(environ).pause_file == lock.path  # the older name
    old = environ.pop("STARLIGHTBOX_LOCK_STATE")
    assert load_settings(environ | {"STARLIGHTBOX_PAUSE_FILE": "/p"}).pause_file == Path("/p")
    for wrong in ({"STARLIGHTBOX_PAUSE_FILE": ""}, {"STARLIGHTBOX_PAUSE_FLIE": old}):
        with pytest.raises(ConfigError, match="STARLIGHTBOX_PAUSE_F"):
            load_settings(environ | wrong)
    lock.set("held")
    client = browser(make_app(pause_file=None))
    log_in(client)
    assert client.get("/api/current").json()["features"]["search"] is True
    assert client.get("/api/search", params={"q": QUERY}).status_code == 200
    assert len(model.requests) == 1


def test_a_short_lock_is_waited_for(client, model, lock, monkeypatch) -> None:
    monkeypatch.setattr(search, "LOCK_WAIT_S", 3.0)
    lock.set("held")
    timer = threading.Timer(0.3, lock.set, ("free",))
    timer.start()
    try:
        assert client.get("/api/search", params={"q": QUERY}).status_code == 200
    finally:
        timer.cancel()
    assert len(model.requests) == 1


def test_the_lock_is_read_again_right_before_predict(client, model, monkeypatch) -> None:
    from constellation_api import app as app_module

    reads = iter(["free", "held"])
    monkeypatch.setattr(app_module, "read_pause_state", lambda *_: next(reads))
    assert code_of(client.get("/api/search", params={"q": QUERY})) == "search_paused"
    assert model.requests == []


def test_what_the_text_model_can_answer(client, model) -> None:
    def raising(exc: Exception):
        def answer(_: httpx.Request) -> httpx.Response:
            raise exc

        return answer

    cases = [
        (raising(httpx.ReadTimeout("slow")), "model_timeout", "30"),
        (raising(httpx.ConnectTimeout("nobody")), "model_unavailable", "60"),
        (raising(httpx.ConnectError("refused")), "model_unavailable", "60"),
        (lambda _: httpx.Response(500), "model_unavailable", "60"),
        (lambda _: httpx.Response(422, json={"detail": "x"}), "model_unavailable", "60"),
        (lambda _: httpx.Response(307, headers={"Location": "http://elsewhere.test/"}), "model_unavailable", "60"),
        (lambda _: model.reply(model.VECTOR[:512]), "model_unavailable", "60"),
        (lambda _: model.reply([*model.VECTOR[:-1], "x"]), "model_unavailable", "60"),
        (lambda _: httpx.Response(200, content=b"not json"), "model_unavailable", "60"),
        (lambda _: httpx.Response(200, json={"clip": "[1, 2"}), "model_unavailable", "60"),
    ]
    for answer, code, retry in cases:
        model.answer = answer
        response = client.get("/api/search", params={"q": QUERY})
        assert (code_of(response), response.headers["retry-after"]) == (code, retry)
    # The redirect was not followed.
    assert {r.url.host for r in model.requests} == {"ml.test"}
    # Immich ML's other answer shape (a list, not a string) works too.
    model.answer = lambda _: httpx.Response(200, json={"clip": model.VECTOR})
    assert client.get("/api/search", params={"q": QUERY}).status_code == 200


def test_a_hanging_model_is_cut_off_after_the_hard_timeout(client, model, monkeypatch) -> None:
    monkeypatch.setattr(search, "PREDICT_TIMEOUT_S", 0.2)

    async def hang(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        raise AssertionError("not reached")

    model.answer = hang
    response = client.get("/api/search", params={"q": QUERY})
    assert (code_of(response), response.headers["retry-after"]) == ("model_timeout", "30")


def test_one_predict_at_a_time_and_a_long_wait_is_busy(model, monkeypatch) -> None:
    monkeypatch.setattr(search, "TURN_WAIT_S", 0.3)
    monkeypatch.setattr(search, "PREDICT_TIMEOUT_S", 0.5)

    async def scenario() -> list[str]:
        running = most = 0

        async def slow(_: httpx.Request) -> httpx.Response:
            nonlocal running, most
            running += 1
            most = max(most, running)
            try:
                await asyncio.sleep(0.2)
            finally:
                running -= 1
            return model.reply()

        text_model = search.TextModel("http://ml.test", httpx.MockTransport(slow))
        lock = search.LockCheck(lambda: "free")
        results = await asyncio.gather(*(text_model.vector("x", lock) for _ in range(4)), return_exceptions=True)
        await text_model.close()
        assert most == 1
        return [r if isinstance(r, str) else r.code for r in results]

    outcome = asyncio.run(scenario())
    assert outcome.count(model.VECTOR_TEXT) >= 1 and "busy" in outcome
    assert set(outcome) <= {model.VECTOR_TEXT, "busy"}


def test_the_model_is_never_asked_while_the_lock_is_held(model) -> None:
    seen: list[httpx.Request] = []

    async def scenario() -> str:
        reply = model.reply()
        text_model = search.TextModel("http://ml.test", httpx.MockTransport(lambda r: seen.append(r) or reply))
        try:
            await text_model.vector("x", search.LockCheck(lambda: "held"))
        except search.ApiError as exc:
            return exc.code
        finally:
            await text_model.close()
        return "answered"

    assert asyncio.run(scenario()) == "search_paused" and seen == []


# ---- similar ----


def test_similar_uses_the_assets_own_vector_and_leaves_it_out(client, snapshot, postgres, model, lock, owner) -> None:
    lock.set("held")  # similar calls no model, so the lock does not matter
    own = UUID(snapshot.uuids[0])
    answer = client.get(f"/api/similar/{snapshot.uuids[0].upper()}", params={"k": "10"})
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["k"] == 10
    assert [r["id"] for r in body["results"]] == [str(postgres.nearest[i][0]) for i in range(1, 11)]
    assert postgres.sql(sql.EMBEDDING_OF_SQL) == [{"owner": owner, "id": own}]
    asked = {"owner": owner, "q": model.VECTOR_TEXT, "k": 10 + 1 + search.FOLD_MARGIN}
    assert postgres.sql(sql.NEAREST_SQL)[-1] == asked
    assert answer.headers["server-timing"].startswith("db;dur=")
    assert model.requests == []


def test_search_and_similar_accept_the_embeddings_of_immich_v4(client, snapshot, postgres) -> None:
    postgres.facts = sql.expected_schema("halfvec(1024)")
    assert client.get("/api/search", params={"q": QUERY}).status_code == 200
    assert client.get(f"/api/similar/{snapshot.uuids[0]}").status_code == 200


def test_a_connection_brings_the_index_setting_a_restored_backup_lacks(monkeypatch) -> None:
    """VectorChord refuses a search without ``vchordrq.probes``; only the database setting of a normal install hides
    that, and a backup does not hold it."""
    seen: dict = {}
    monkeypatch.setattr(psycopg, "connect", lambda **kwargs: seen.update(kwargs))
    search.connect_from_environment()
    assert "-c vchordrq.probes=1" in seen["options"]
    assert "-c default_transaction_read_only=on" in seen["options"] and "-c statement_timeout=5000" in seen["options"]


def test_similar_of_an_unknown_or_gone_asset(client, snapshot, postgres) -> None:
    postgres.statements.clear()
    for path in ("/api/similar/nonsense", "/api/similar/00000000-0000-4000-8000-00000000abcd"):
        assert code_of(client.get(path)) == "unknown_asset"
    assert postgres.statements == []
    del postgres.embeddings[UUID(snapshot.uuids[3])]
    assert code_of(client.get(f"/api/similar/{snapshot.uuids[3]}")) == "asset_gone"
    # No nearest search ran for the gone asset.
    assert [q for q, _ in postgres.statements][-1] == sql.EMBEDDING_OF_SQL
    assert postgres.sql(sql.NEAREST_SQL) == []


# ---- folded copies (§10.1) ----


def test_a_folded_copy_becomes_its_winner_once(client, snapshot, postgres) -> None:
    manifest = check_snapshot(snapshot.folder)
    copies = read_sections(read_file(snapshot.folder, manifest, "copies.bin"), manifest["files"]["copies.bin"])
    # Three copies of three different winners.
    first: dict[int, int] = {}
    for j, w in enumerate(copies["winner"]):
        first.setdefault(w, j)
    picked = list(first.items())[:3]
    folded = [UUID(uuid_text(bytes(copies["folded"][16 * j : 16 * j + 16]))) for _, j in picked]
    winners = [UUID(snapshot.uuids[w]) for w, _ in picked]
    other = next(UUID(u) for u in snapshot.uuids if UUID(u) not in winners)
    postgres.nearest = [(folded[0], 0.0), (winners[0], 0.0), (other, 0.25), (folded[1], 0.5), (winners[2], 0.75)]

    results = client.get("/api/search", params={"q": QUERY}).json()["results"]
    assert results == [
        {"id": str(winners[0]), "score": 1.0},
        {"id": str(other), "score": 0.75},
        {"id": str(winners[1]), "score": 0.5},
        {"id": str(winners[2]), "score": 0.25},
    ]
    assert not {r["id"] for r in results} & {str(f) for f in folded}

    # Similar to a winner: its own folded copy is the asset itself, so it is left out too.
    postgres.nearest = [(winners[0], 0.0), (folded[0], 0.0), (other, 0.25)]
    similar = client.get(f"/api/similar/{winners[0]}").json()["results"]
    assert similar == [{"id": str(other), "score": 0.75}]


def test_results_are_cut_at_k_and_scores_stay_in_range() -> None:
    ids = [UUID(int=i + 1) for i in range(6)]
    rows = [(ids[0], -1e-9), (ids[1], None), (ids[2], 2.0000001), (ids[3], float("nan")), (str(ids[4]), 1.0)]
    assert search.results(rows, {}, 2) == [{"id": str(ids[0]), "score": 1.0}, {"id": str(ids[2]), "score": -1.0}]
    assert search.results(rows, {}, 5)[-1] == {"id": str(ids[4]), "score": 0.0}


# ---- the database ----


def test_one_connection_is_opened_checked_and_reused(client, postgres) -> None:
    for _ in range(3):
        assert client.get("/api/search", params={"q": QUERY}).status_code == 200
    assert len(postgres.connections) == 1
    queries = [q for q, _ in postgres.statements]
    assert queries[0] == search.SESSION_SQL
    assert queries.count(search.SESSION_SQL) == 1 and queries.count(sql.SHOW_READ_ONLY_SQL) == 1
    # One warm-up search per new connection (api.md §12 point 4), then the three searches.
    assert queries.count(sql.ANY_EMBEDDING_SQL) == 1 and queries.count(sql.NEAREST_SQL) == 4


def test_every_statement_is_read_only_and_from_the_sql_module(client, snapshot, postgres) -> None:
    client.get("/api/search", params={"q": QUERY})
    client.get(f"/api/similar/{snapshot.uuids[0]}")
    module = {v for k, v in vars(sql).items() if k.endswith("_SQL") and isinstance(v, str)} | {search.SESSION_SQL}
    for query, _ in postgres.statements:
        sql.check_statement(query)
        assert query in module


def test_database_failures(make_app, browser, log_in, postgres, snapshot) -> None:
    postgres.connect_error = psycopg.OperationalError("connection to server at postgres.test failed")
    client = browser(make_app())
    assert log_in(client).status_code == 303
    for answer in (client.get("/api/search", params={"q": QUERY}), client.get(f"/api/similar/{snapshot.uuids[0]}")):
        assert (code_of(answer), answer.headers["retry-after"]) == ("database_unavailable", "30")
    postgres.connect_error = None
    assert client.get("/api/search", params={"q": QUERY}).status_code == 200

    # A statement that times out: the connection is closed, and the next request opens a new one.
    postgres.fail[sql.NEAREST_SQL] = psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
    assert code_of(client.get("/api/search", params={"q": QUERY})) == "database_unavailable"
    assert [c.closed for c in postgres.connections] == [True]
    del postgres.fail[sql.NEAREST_SQL]
    assert client.get("/api/search", params={"q": QUERY}).status_code == 200
    assert [c.closed for c in postgres.connections] == [True, False]


def test_a_failed_schema_check_reads_nothing(make_app, browser, log_in, postgres, caplog) -> None:
    postgres.facts.grants["smart_search"] = sql.Grant(exists=True, select=False)
    client = browser(make_app())
    log_in(client)
    caplog.set_level(logging.INFO, logger="constellation_api")
    assert code_of(client.get("/api/search", params={"q": QUERY})) == "database_unavailable"
    assert postgres.sql(sql.NEAREST_SQL) == [] and postgres.sql(sql.ANY_EMBEDDING_SQL) == []
    assert "smart_search: SELECT grant missing" in caplog.text
    assert all(c.closed for c in postgres.connections)


def test_a_full_pool_answers_database_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(search, "POOL_WAIT_S", 0.2)
    release = threading.Event()

    class Slow:
        closed = False

        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def execute(self, *_):
            pass

        def fetchone(self):
            return None

        def close(self):
            self.closed = True

    monkeypatch.setattr(sql, "check_schema", lambda cursor: None)

    async def scenario() -> list[str]:
        db = search.Database(Slow, lambda cursor: UUID(int=1))

        async def one() -> str:
            try:
                return await db.run(lambda *_: release.wait(2) and "done")
            except search.ApiError as exc:
                return exc.code

        tasks = [asyncio.create_task(one()) for _ in range(search.POOL_SIZE + 1)]
        await asyncio.sleep(0.5)
        release.set()
        return await asyncio.gather(*tasks)

    outcome = asyncio.run(scenario())
    assert sorted(outcome) == ["database_unavailable"] + ["done"] * search.POOL_SIZE


# ---- the switches ----


def test_without_the_database_both_routes_are_off(make_app, browser, log_in, snapshot, model, immich) -> None:
    for ml_url in (None, "http://ml.test:3003"):
        client = browser(make_app(database=False, ml_url=ml_url))
        log_in(client)
        features = {"search": False, "similar": False, "sources": False, "map": False}
        assert client.get("/api/current").json()["features"] == features
        assert code_of(client.get("/api/search", params={"q": QUERY})) == "not_found"
        assert code_of(client.get(f"/api/similar/{snapshot.uuids[0]}")) == "not_found"
    assert model.requests == [] and immich.requests == []


def test_the_settings_that_switch_them_on(environ) -> None:
    from constellation_api.config import ConfigError, load_settings

    on = load_settings(environ)
    assert (on.search, on.similar, on.ml_url) == (True, True, "http://ml.test:3003")
    for name in ("PGHOST", "PGDATABASE", "PGUSER"):
        off = load_settings({k: v for k, v in environ.items() if k != name})
        assert (off.search, off.similar) == (False, False), name
    no_model = load_settings({k: v for k, v in environ.items() if k != "STARLIGHTBOX_ML_URL"})
    assert (no_model.search, no_model.similar) == (True, True)  # through Immich's API: test_api_smart.py
    with pytest.raises(ConfigError, match="STARLIGHTBOX_ML_URL") as info:
        load_settings(environ | {"STARLIGHTBOX_ML_URL": "ml.test:3003"})
    assert "ml.test" not in str(info.value)


# ---- nothing private ----


def test_the_query_text_reaches_no_log_error_or_header(client, snapshot, model, postgres, lock, caplog) -> None:
    cli.setup_logging()  # as `serve` does
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="constellation_api")
    secret = "geheime zoekterm 7f3a"
    answers: list[httpx.Response] = []

    def ask(**params) -> None:
        answers.append(client.get("/api/search", params={"q": secret, **params}))

    ask()
    ask(k="0")
    lock.set("held")
    ask()
    lock.set("free")
    for failure in (
        httpx.ConnectError(f"cannot send {secret}"),
        httpx.ReadTimeout(f"no answer to {secret}"),
        RuntimeError(f"crash with {secret}"),
    ):

        def raising(_: httpx.Request, exc: Exception = failure) -> httpx.Response:
            raise exc

        model.answer = raising
        ask()
    model.answer = lambda _: model.reply()
    postgres.fail[sql.NEAREST_SQL] = psycopg.errors.DataException(f"bad value {secret}")
    ask()
    postgres.fail[sql.NEAREST_SQL] = ValueError(f"{secret} {snapshot.uuids[0]}")
    ask()
    answers.append(client.get(f"/api/similar/{snapshot.uuids[0]}"))

    codes = [a.status_code for a in answers]
    assert codes == [200, 400, 503, 503, 503, 500, 503, 500, 500]
    assert "GET /api/search 200" in caplog.text and "RuntimeError at" in caplog.text  # it does log
    for answer in answers:
        assert secret not in answer.text
        assert all(secret not in value for value in answer.headers.values())
        if answer.status_code != 200:
            assert snapshot.uuids[0] not in answer.text
    assert secret not in caplog.text and snapshot.uuids[0] not in caplog.text
    assert all(secret not in str(r.__dict__) for r in caplog.records)

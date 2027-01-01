"""The note for the page of the first minutes: from what really goes wrong to one stage."""

from __future__ import annotations

import inspect
import json
import socket
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from constellation_builder import incremental, progress, source
from constellation_core import immich


def failures(change: Any) -> immich.SchemaError:
    facts = immich.expected_schema()
    change(facts)
    return immich.SchemaError(immich.schema_failures(facts))


def test_a_table_without_a_grant_is_named() -> None:
    def no_grant(facts: Any) -> None:
        for table in ("asset", "person", "smart_search"):
            facts.grants[table] = immich.Grant(exists=True, select=False)

    # Not the people: the map does without them.
    assert progress.of_schema(failures(no_grant)) == {"stage": "setup", "tables": ("asset", "smart_search")}


def test_an_immich_without_tables_is_still_starting() -> None:
    def nothing(facts: Any) -> None:
        facts.grants = {}

    assert progress.of_schema(failures(nothing)) == {"stage": "immich"}


def test_another_immich_and_a_role_of_somebody_else() -> None:
    def older(facts: Any) -> None:
        del facts.columns["asset"]["visibility"]

    def one_table_gone(facts: Any) -> None:
        facts.grants["asset_file"] = immich.Grant(exists=False, select=None)

    def writes(facts: Any) -> None:
        facts.role_config = None

    assert progress.of_schema(failures(older)) == {"stage": "version"}
    assert progress.of_schema(failures(one_table_gone)) == {"stage": "version"}
    assert progress.of_schema(failures(writes)) == {"stage": "setup"}


def refused(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any] | None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(source.SourceError) as raised:
        source.connect()
    return progress.of_source(raised.value, env)


def test_no_database_and_a_database_that_refuses_us(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"PGHOST": "127.0.0.1", "PGDATABASE": "immich", "PGUSER": "starlightbox_ro", "PGCONNECT_TIMEOUT": "2"}
    with socket.create_server(("127.0.0.1", 0)) as server:
        env["PGPORT"] = str(server.getsockname()[1])
    assert refused(env, monkeypatch) == {"stage": "database"}
    # Something listens and says no, in Postgres' own words.
    for said, stage in (
        (b'no pg_hba.conf entry for "x"', "setup"),
        (b"the database system is starting up", "database"),
    ):
        with socket.create_server(("127.0.0.1", 0)) as server:
            env["PGPORT"] = str(server.getsockname()[1])

            def answer(server: socket.socket = server, said: bytes = said) -> None:
                while True:  # SSL and GSS requests, the start, and our own look at the port
                    try:
                        peer, _ = server.accept()
                    except OSError:  # the test is over
                        return
                    with peer:
                        while data := peer.recv(1024):
                            if len(data) == 8:
                                peer.sendall(b"N")
                                continue
                            body = b"SFATAL\0C57P03\0M" + said + b"\0\0"
                            peer.sendall(b"E" + (len(body) + 4).to_bytes(4) + body)
                            break

            threading.Thread(target=answer, daemon=True).start()
            assert refused(env, monkeypatch) == {"stage": stage}


def test_the_words_of_the_source_are_still_the_ones_we_look_for() -> None:
    text = inspect.getsource(source.read_extract)
    assert 'f"no photo has an embedding yet and {waiting} are waiting' in text
    assert "no photo to make a map of" in inspect.getsource(incremental)


@pytest.mark.parametrize(
    ("message", "found"),
    [
        ("no photo has an embedding yet and 1234 are waiting: Immich is …", {"stage": "embeddings", "waiting": 1234}),
        ("there is no photo in this library yet", {"stage": "empty"}),
        ("the account of the API key has no photo in this library; nothing to build", {"stage": "empty"}),
        ("Immich did not say whose API key it is (URLError); is it running?", {"stage": "immich"}),
        ("Immich refuses the API key to whose key it is (status 401)", {"stage": "key"}),
        ("2 accounts have photos in this library and none is chosen: set …", {"stage": "account"}),
        ("something else", None),
    ],
)
def test_messages(message: str, found: dict[str, Any] | None) -> None:
    assert progress.of_source(source.SourceError(message), {}) == found


def test_the_words_about_the_account_are_still_the_ones_we_look_for(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import urllib.error
    import urllib.request
    import uuid

    def stage(owners: list[uuid.UUID], env: dict[str, str], answer: Any = None) -> Any:
        def opened(*_: Any, **__: Any) -> Any:
            if isinstance(answer, int):
                raise urllib.error.HTTPError("http://x", answer, "x", None, None)  # type: ignore[arg-type]
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(answer)

        monkeypatch.setattr(urllib.request.OpenerDirector, "open", opened)
        monkeypatch.setattr(immich, "owners", lambda _: owners)
        with pytest.raises(source.SourceError) as raised:
            source.find_owner(None, env)
        found = progress.of_source(raised.value, {})
        return found and found["stage"]

    one, two = uuid.UUID(int=1), uuid.UUID(int=2)
    key = {"STARLIGHTBOX_IMMICH_URL": "http://x", "STARLIGHTBOX_IMMICH_API_KEY": "k"}
    assert stage([], {}) == "empty"
    assert stage([one, two], {}) == "account"
    assert stage([one, two], key, 403) == "account"
    assert stage([one, two], {"STARLIGHTBOX_OWNER_ID": "me"}) == "account"
    assert stage([one], {"STARLIGHTBOX_OWNER_ID": str(two)}) == "empty"
    assert stage([one], key, 401) == "key"
    assert stage([one], key, 502) == "immich"
    assert stage([one], key, OSError("refused")) == "immich"
    assert stage([one], key, b"<html>") == "account"


def test_the_watched_source_notes_and_changes_nothing() -> None:
    notes: list[tuple[str, dict[str, Any]]] = []
    extract = SimpleNamespace(n=300, waiting=12)
    inner = SimpleNamespace(signature=lambda: "s", extract=lambda: extract, signature_now=lambda: "n", owner="o")
    watched = progress.Watched(inner, lambda stage, **more: notes.append((stage, more)))
    assert (watched.signature(), watched.extract(), watched.signature_now(), watched.owner) == ("s", extract, "n", "o")
    assert notes == [("reading", {}), ("mapping", {"photos": 300, "waiting": 12})]
    assert getattr(progress.Watched(SimpleNamespace(), print), "owner", None) is None

    def broken() -> None:
        raise source.SourceError("no photo has an embedding yet and 5 are waiting")

    inner.extract = broken
    with pytest.raises(source.SourceError):
        watched.extract()
    assert notes[-1] == ("embeddings", {"waiting": 5})


def test_the_file(tmp_path: Path) -> None:
    assert progress.stage_of(tmp_path) is None
    progress.write(tmp_path, "setup", tables=("asset",))
    doc = json.loads(progress.path_of(tmp_path).read_text())
    assert doc.pop("at") and doc == {
        "format": 1,
        "stage": "setup",
        "photos": None,
        "waiting": None,
        "tables": ["asset"],
    }
    assert progress.stage_of(tmp_path) == "setup"
    assert not progress.many_waiting(tmp_path)
    for photos, waiting, many in ((950, 50, False), (940, 60, True), (0, 0, False)):
        progress.write(tmp_path, "done", photos=photos, waiting=waiting)
        assert progress.many_waiting(tmp_path) is many
    assert set(progress.STAGES) >= progress.WAITING
    progress.write(tmp_path / "nowhere" / "x\0", "done")  # a note that cannot be written fails nothing

"""``GET /api/progress`` (api.md §16): how far the first build is, for the page that waits for it."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

NOTHING = {"ready": False, "stage": None, "photos": None, "waiting": None, "tables": []}


def note(data: Path, text: str) -> None:
    (data / "state").mkdir(exist_ok=True)
    (data / "state" / "progress.json").write_text(text)


@pytest.fixture
def waiting(make_app, browser, log_in, data):
    shutil.move(data / "snapshots", data / "later")
    client = browser(make_app())
    log_in(client)
    return client


def test_it_is_behind_the_login(anonymous) -> None:
    assert anonymous.get("/api/progress").status_code == 401


def test_a_new_installation_is_no_mystery_about_accounts(make_app, browser, log_in, data, postgres, caplog) -> None:
    shutil.move(data / "snapshots", data / "later")
    caplog.set_level("INFO")
    log_in(browser(make_app(database=True)))
    assert "degraded: there is no current snapshot" in caplog.text
    assert "it is not known whose photos" not in caplog.text


def test_whose_photos_wins_over_a_note_from_before_this_start(make_app, browser, log_in, data) -> None:
    from constellation_core import immich

    # The map on disk is of an account that nobody can name.
    (data / "snapshots" / immich.OWNER_FILE).write_text("broken")
    client = browser(make_app())
    log_in(client)
    assert client.get("/api/current").json()["error"]["code"] == "account_unknown"
    assert client.get("/api/progress").json()["stage"] is None
    for stage, said in (("done", "starting"), ("reading", "reading"), ("key", "key")):
        note(data, json.dumps({"format": 1, "stage": stage}))
        assert client.get("/api/progress").json()["stage"] == said


def test_the_builders_note_and_nothing_else(waiting, data) -> None:
    answer = waiting.get("/api/progress")
    assert (answer.json(), answer.headers["cache-control"]) == (NOTHING, "no-store")
    doc = {"format": 1, "stage": "mapping", "photos": 312, "waiting": 5, "tables": [], "at": "x", "path": "/private"}
    note(data, json.dumps(doc))
    assert waiting.get("/api/progress").json() == {**NOTHING, "stage": "mapping", "photos": 312, "waiting": 5}
    note(data, json.dumps({"format": 1, "stage": "setup", "tables": ["asset", "../x", 3], "photos": True}))
    assert waiting.get("/api/progress").json() == {**NOTHING, "stage": "setup", "tables": ["asset"]}


@pytest.mark.parametrize(
    "text",
    ["", "{", "[]", '{"format": 2, "stage": "done"}', '{"format": 1}', '{"format": 1, "stage": "/data/x"}', "[" * 9000],
)
def test_a_note_that_cannot_be_used_says_nothing(waiting, data, text: str) -> None:
    note(data, text)
    assert waiting.get("/api/progress").json() == NOTHING


def test_a_note_that_is_a_link_is_not_followed(waiting, data) -> None:
    note(data, "")
    (data / "secret").write_text('{"format": 1, "stage": "done"}')
    (data / "state" / "progress.json").unlink()
    (data / "state" / "progress.json").symlink_to(data / "secret")
    assert waiting.get("/api/progress").json() == NOTHING


def test_the_map_is_there_at_once_and_not_at_the_next_poll(waiting, data, snapshot) -> None:
    assert waiting.get("/api/current").status_code == 503
    shutil.move(data / "later", data / "snapshots")
    assert waiting.get("/api/progress").json() == {**NOTHING, "ready": True, "stage": "done"}
    assert waiting.get("/api/current").json()["version"] == snapshot.version

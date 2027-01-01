"""constellation_core.lockstate: no pause file means no pause, and anything doubtful in a configured one
counts as `held` (docs/specs/lock-helper.md)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from constellation_core.lockstate import MAX_SKEW_S, PauseFileError, pause_file, read_lock_state, read_pause_state

NOW = 1_800_000_000


def _write(tmp_path: Path, content: bytes | str) -> Path:
    path = tmp_path / "lock-state"
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return path


def test_fresh_free_is_free(tmp_path: Path) -> None:
    assert read_lock_state(_write(tmp_path, f'{{"state":"free","at":{NOW}}}'), now=NOW) == "free"


@pytest.mark.parametrize("age", [-MAX_SKEW_S, -1, 0, 1, 2, MAX_SKEW_S])
def test_free_within_the_window_is_free(tmp_path: Path, age: int) -> None:
    assert read_lock_state(_write(tmp_path, f'{{"state":"free","at":{NOW - age}}}'), now=NOW) == "free"


def test_fractional_now_at_the_edge(tmp_path: Path) -> None:
    path = _write(tmp_path, f'{{"state":"free","at":{NOW}}}')
    assert read_lock_state(path, now=NOW + MAX_SKEW_S + 0.5) == "held"
    assert read_lock_state(path, now=NOW + MAX_SKEW_S - 0.5) == "free"


def test_fresh_held_is_held(tmp_path: Path) -> None:
    assert read_lock_state(_write(tmp_path, f'{{"state":"held","at":{NOW}}}'), now=NOW) == "held"


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(f'{{"state":"free","at":{NOW - 6}}}', id="stale-6s"),
        pytest.param(f'{{"state":"free","at":{NOW + 6}}}', id="future-6s"),
        pytest.param('{"state":"free","at":', id="invalid-json"),
        pytest.param("", id="empty"),
        pytest.param(f'{{"state":"unknown","at":{NOW}}}', id="unknown-state"),
        pytest.param(f'{{"state":"FREE","at":{NOW}}}', id="state-case"),
        pytest.param(f'{{"at":{NOW}}}', id="no-state"),
        pytest.param('{"state":"free"}', id="no-at"),
        pytest.param(f'{{"state":"free","at":"{NOW}"}}', id="at-string"),
        pytest.param(f'{{"state":"free","at":{NOW}.0}}', id="at-float"),
        pytest.param('{"state":"free","at":true}', id="at-bool"),
        pytest.param('{"state":"free","at":null}', id="at-null"),
        pytest.param(f'["free",{NOW}]', id="not-an-object"),
        pytest.param('"free"', id="bare-string"),
        pytest.param(b'{"state":"free","at":\xff}', id="not-utf8"),
        pytest.param(f'{{"state":"free","at":{NOW}}}' + " " * 5000, id="too-big"),
    ],
)
def test_doubtful_content_is_held(tmp_path: Path, content: str | bytes) -> None:
    assert read_lock_state(_write(tmp_path, content), now=NOW) == "held"


def test_bool_at_is_held_even_near_the_epoch(tmp_path: Path) -> None:
    # `true` == 1 in Python; without the bool check it would pass as a fresh time when now is 1.
    assert read_lock_state(_write(tmp_path, '{"state":"free","at":true}'), now=1) == "held"
    assert read_lock_state(_write(tmp_path, '{"state":"free","at":1}'), now=1) == "free"


def test_missing_file_is_held(tmp_path: Path) -> None:
    assert read_lock_state(tmp_path / "lock-state", now=NOW) == "held"


def test_unreadable_path_is_held(tmp_path: Path) -> None:
    # A folder where the file should be: open fails with an OSError.
    assert read_lock_state(tmp_path, now=NOW) == "held"


def test_default_now_is_the_clock(tmp_path: Path) -> None:
    path = _write(tmp_path, f'{{"state":"free","at":{int(time.time())}}}')
    assert read_lock_state(path) == "free"
    path = _write(tmp_path, f'{{"state":"free","at":{int(time.time()) - 60}}}')
    assert read_lock_state(path) == "held"


# --- the optional pause file ---


def test_nothing_configured_is_never_paused(tmp_path: Path) -> None:
    nowhere = tmp_path / "run" / "constellation" / "lock-state"
    assert pause_file({}, nowhere) is None
    # Every other setting of the images, and what a shell adds: none of them looks like a misspelt pause file.
    names = "USER HOST PORT DATA MAP WEB TAG SOURCES THREADS THUMBS MIN_MEM_MIB ML_URL LAN_IP PGHOST TRUSTED_PROXIES"
    assert (
        pause_file({f"STARLIGHTBOX_{n}": "x" for n in names.split()} | {"PATH": "/bin", "HOME": "/"}, nowhere) is None
    )
    # The API's password file is close to the name, but a setting; its misspelling is still an error.
    assert pause_file({"STARLIGHTBOX_PASSWORD_FILE": "/run/secrets/password"}, nowhere) is None
    with pytest.raises(PauseFileError, match="STARLIGHTBOX_PASWORD_FILE is not a setting"):
        pause_file({"STARLIGHTBOX_PASWORD_FILE": "/run/secrets/password"}, nowhere)
    assert read_pause_state(None) == "free"


def test_a_configured_file_is_as_strict_as_before(tmp_path: Path) -> None:
    path = pause_file({"STARLIGHTBOX_PAUSE_FILE": str(tmp_path / "lock-state")})
    assert path is not None
    assert read_pause_state(path, now=NOW) == "held"  # missing
    _write(tmp_path, f'{{"state":"free","at":{NOW}}}')
    assert read_pause_state(path, now=NOW) == "free"
    assert read_pause_state(path, now=NOW + MAX_SKEW_S + 1) == "held"  # stale
    _write(tmp_path, f'{{"state":"held","at":{NOW}}}')
    assert read_pause_state(path, now=NOW) == "held"


def test_the_old_variable_works_next_to_the_new_one(tmp_path: Path) -> None:
    nowhere = tmp_path / "missing" / "lock-state"
    assert pause_file({"STARLIGHTBOX_LOCK_STATE": "/old"}, nowhere) == Path("/old")
    assert pause_file({"STARLIGHTBOX_PAUSE_FILE": " /new "}, nowhere) == Path("/new")
    assert pause_file({"STARLIGHTBOX_LOCK_STATE": "/a", "STARLIGHTBOX_PAUSE_FILE": "/a"}, nowhere) == Path("/a")


@pytest.mark.parametrize(
    "environ",
    [
        {"STARLIGHTBOX_PAUSE_FILE": ""},
        {"STARLIGHTBOX_LOCK_STATE": " "},
        {"STARLIGHTBOX_PAUSE_FILE": "", "STARLIGHTBOX_LOCK_STATE": "/old"},
        {"STARLIGHTBOX_PAUSE_FILE": "/new", "STARLIGHTBOX_LOCK_STATE": "/old"},
        {"STARLIGHTBOX_PAUSE_FILE": "run/lock-state"},
        {"STARLIGHTBOX_PAUSE_FLIE": "/p"},
        {"CONSTELLATION_PAUSE_FLIE": "/p"},
        {"STARLIGHTBOX_PAUSE_PATH": "/p"},
        {"STARLIGHTBOX_PAUSE": "/p"},
        {"STARLIGHTBOX_LOCKSTATE": "/p"},
        {"CONSTELATION_PAUSE_FILE": "/p"},
        {"constellation_pause_file": "/p"},
    ],
    ids=lambda e: ",".join(f"{k}={v}" for k, v in e.items()),
)
def test_a_half_configured_pause_file_is_an_error_and_never_no_pause(tmp_path: Path, environ: dict[str, str]) -> None:
    with pytest.raises(PauseFileError) as error:
        pause_file(environ, tmp_path / "missing" / "lock-state")
    assert not any(value.strip() and value in str(error.value) for value in environ.values())


def test_a_configured_path_that_is_no_readable_file_is_held(tmp_path: Path) -> None:
    good = _write(tmp_path, f'{{"state":"free","at":{NOW}}}')
    link, dangling = tmp_path / "link", tmp_path / "dangling"
    link.symlink_to(good)
    dangling.symlink_to(tmp_path / "gone")
    states = [
        read_pause_state(pause_file({"STARLIGHTBOX_PAUSE_FILE": str(p)}), now=NOW) for p in (link, dangling, tmp_path)
    ]
    assert states == ["free", "held", "held"]


def test_a_mounted_folder_counts_as_configured(tmp_path: Path) -> None:
    # A container where the folder is mounted and no variable is set. A stopped helper leaves no file.
    default = tmp_path / "lock-state"
    assert pause_file({}, default) == default
    assert read_pause_state(pause_file({}, default)) == "held"
    # A link to a folder that is gone was meant as a mount too.
    (tmp_path / "run").symlink_to(tmp_path / "gone")
    assert pause_file({}, tmp_path / "run" / "lock-state") == tmp_path / "run" / "lock-state"

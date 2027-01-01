"""``starlightbox run``: the two processes, with small stand-ins for the web app and the build."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from constellation_builder import progress, run, state
from constellation_builder.synthetic import SyntheticExtract

VERSION = "20261226T100000Z-abcdef"
WEB = "import time; time.sleep(60)"


def start(
    tmp_path: Path, build: str, *, web: str = WEB, every: float = 60, soon: float = 60, most: float = 60
) -> subprocess.Popen[str]:
    """The supervisor in a process of its own, because it owns the signals."""
    (tmp_path / "web.py").write_text(textwrap.dedent(web))
    (tmp_path / "build.py").write_text(
        "import os, sys, time, pathlib\nhere = pathlib.Path(__file__).parent\n"
        "with (here / 'log').open('a') as f: print(' '.join(sys.argv[1:]) or 'photos', file=f)\n"
        "starts = len((here / 'log').read_text().splitlines())\n" + textwrap.dedent(build)
    )
    code = f"""if True:
        import sys, pathlib
        from constellation_builder import run
        run.setup_logging()
        here = pathlib.Path({str(tmp_path)!r})
        web, build = ([sys.executable, str(here / name)] for name in ("web.py", "build.py"))
        s = run.Supervisor(here, {every}, web, build, soon_s={soon}, stop_s=1.5, most_s={most})
        sys.exit(s.run())
    """
    env = {**os.environ, "STARLIGHTBOX_PASSWORD": "for-the-web-only", "PGPASSWORD": "for-both"}
    return subprocess.Popen([sys.executable, "-c", code], env=env, stderr=subprocess.PIPE, text=True)


def until(ready, seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.02)


def builds(tmp_path: Path) -> list[str]:
    log = tmp_path / "log"
    return log.read_text().splitlines() if log.exists() else []


def stop(process: subprocess.Popen[str]) -> tuple[int, str, float]:
    started = time.monotonic()
    process.send_signal(signal.SIGTERM)
    _, said = process.communicate(timeout=20)
    return process.returncode, said, time.monotonic() - started


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False


def test_a_build_at_start_and_again_after_the_interval(tmp_path: Path) -> None:
    process = start(tmp_path, "", every=0.2)
    until(lambda: len(builds(tmp_path)) >= 3)
    code, _, _ = stop(process)
    assert code == 0 and set(builds(tmp_path)) == {"--no-cells"}


@pytest.mark.parametrize("end", ["os.kill(os.getpid(), 9)", "sys.exit(1)", "1 / 0"])
def test_a_build_that_dies_leaves_the_web_app_alone_and_is_tried_again(tmp_path: Path, end: str) -> None:
    web = (
        "import os, pathlib, time\npathlib.Path(__file__).with_name('pid').write_text(str(os.getpid()))\ntime.sleep(60)"
    )
    process = start(tmp_path, end, web=web, every=0.2)
    until(lambda: len(builds(tmp_path)) >= 3 and (tmp_path / "pid").exists())
    assert process.poll() is None and alive(int((tmp_path / "pid").read_text()))
    code, said, _ = stop(process)
    assert code == 0
    if "kill" in end:
        assert "signal SIGKILL), most likely because memory ran out; the web app goes on" in said
        assert progress.stage_of(tmp_path) == "killed"


@pytest.mark.parametrize("missing", [True, False])
def test_the_small_photos_are_a_second_process_only_when_some_are_missing(tmp_path: Path, missing: bool) -> None:
    saved = state.BuildState("s", VERSION, VERSION, "2026-12-26T10:00:00Z", cells_pending=missing)
    state.save_state(tmp_path, saved)
    process = start(tmp_path, "", every=60)
    want = ["--no-cells", "photos"] if missing else ["--no-cells"]
    until(lambda: builds(tmp_path) == want)
    time.sleep(0.5)
    stop(process)
    assert builds(tmp_path) == want


def test_one_build_at_a_time(tmp_path: Path) -> None:
    process = start(tmp_path, "time.sleep(1)", every=0.01)
    until(lambda: len(builds(tmp_path)) == 1)
    time.sleep(0.5)
    assert len(builds(tmp_path)) == 1
    stop(process)


def test_it_looks_again_soon_while_it_waits_for_something_outside(tmp_path: Path) -> None:
    progress.write(tmp_path, "setup")
    note = "from constellation_builder import progress; progress.write(here, 'setup'); sys.exit(1)"
    process = start(tmp_path, note, every=60, soon=0.1)
    until(lambda: len(builds(tmp_path)) >= 3)
    stop(process)


def test_with_a_map_it_waits_the_whole_interval(tmp_path: Path) -> None:
    (tmp_path / "snapshots").mkdir()
    (tmp_path / "snapshots" / "current").symlink_to(VERSION)
    note = "from constellation_builder import progress; progress.write(here, 'setup'); sys.exit(1)"
    process = start(tmp_path, note, every=60, soon=0.05)
    until(lambda: progress.stage_of(tmp_path) == "setup")
    time.sleep(0.6)
    stop(process)
    assert len(builds(tmp_path)) == 1


def test_a_build_that_hangs_is_ended_and_the_next_one_starts(tmp_path: Path) -> None:
    process = start(tmp_path, "time.sleep(60 if starts == 1 else 0)", every=0.1, most=0.5)
    until(lambda: len(builds(tmp_path)) >= 2)
    assert progress.stage_of(tmp_path) == "failed"
    code, said, _ = stop(process)
    assert code == 0 and "did not end in" in said and "SIGKILL" not in said


def test_a_build_that_cannot_start_is_not_tried_in_a_tight_loop(tmp_path: Path, monkeypatch, caplog) -> None:
    web = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
    tries = []

    def popen(command: list[str], **_: object) -> subprocess.Popen[bytes]:
        if command == ["web"]:
            return web
        tries.append(command)
        raise BlockingIOError(11, "no process to spare")

    monkeypatch.setattr(run.subprocess, "Popen", popen)
    assert run.Supervisor(tmp_path, 60, ["web"], ["build"], soon_s=0.3).run() == 1
    assert 2 <= len(tries) <= 5


def test_a_stop_ends_everything_in_time(tmp_path: Path) -> None:
    stubborn = """
        import signal, subprocess
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        child = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(15, 1); time.sleep(60)"])
        (here / "pids").write_text(f"{os.getpid()} {child.pid}")
        time.sleep(60)
    """
    process = start(tmp_path, stubborn)
    until(lambda: (tmp_path / "pids").exists() and (tmp_path / "pids").read_text())
    code, _, took = stop(process)
    assert code == 0 and took < 4
    pids = [int(p) for p in (tmp_path / "pids").read_text().split()]
    until(lambda: not any(alive(p) for p in pids), 5)


@pytest.mark.parametrize(("ends", "code"), [("sys.exit(2)", 2), ("sys.exit(0)", 1), ("os.kill(os.getpid(), 9)", 1)])
def test_the_end_of_the_web_app_ends_the_container(tmp_path: Path, ends: str, code: int) -> None:
    process = start(tmp_path, "time.sleep(60)", web=f"import os, sys\n{ends}")
    process.communicate(timeout=20)
    assert process.returncode == code


def test_the_build_gives_way_and_does_not_get_the_web_password(tmp_path: Path) -> None:
    look = """
        env = {k: v for k, v in os.environ.items() if "PASSWORD" in k}
        (here / "seen").write_text(repr((pathlib.Path("/proc/self/oom_score_adj").read_text().strip(), env)))
    """
    process = start(tmp_path, look)
    until(lambda: (tmp_path / "seen").exists() and (tmp_path / "seen").read_text())
    stop(process)
    assert (tmp_path / "seen").read_text() == "('1000', {'PGPASSWORD': 'for-both'})"


# --- the settings and the build command -------------------------------------------------------------------------------


def test_the_interval() -> None:
    assert run.every_minutes({}) == run.every_minutes({"STARLIGHTBOX_BUILD_EVERY": " "}) == 15
    assert run.every_minutes({"STARLIGHTBOX_BUILD_EVERY": "60"}) == 60
    for wrong in ("0", "-5", "1.5", "1441", "soon", "٣"):
        with pytest.raises(ValueError, match="STARLIGHTBOX_BUILD_EVERY"):
            run.every_minutes({"STARLIGHTBOX_BUILD_EVERY": wrong})


def test_the_folders_are_made_and_a_missing_volume_is_named(tmp_path: Path) -> None:
    from constellation_builder.onebox import environment

    run.prepare(tmp_path, environment({"STARLIGHTBOX_DATA": str(tmp_path)}))
    assert {p.name for p in tmp_path.iterdir()} == {"sources", "config", "numba-cache", "thumb-cache"}
    with pytest.raises(ValueError, match="is the volume mounted"):
        run.prepare(tmp_path / "none", environment({}))


def test_a_full_disk_is_not_a_question_of_rights(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from constellation_builder.onebox import environment

    def full(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "touch", full)
    with pytest.raises(ValueError, match="disk with the data folder is full"):
        run.prepare(tmp_path, environment({"STARLIGHTBOX_DATA": str(tmp_path)}))


@pytest.fixture
def one_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from constellation_builder import cli, pipeline

    monkeypatch.setenv("STARLIGHTBOX_DATA", str(tmp_path))
    monkeypatch.setenv("STARLIGHTBOX_MIN_MEM_MIB", "1")
    monkeypatch.setenv("STARLIGHTBOX_THREADS", "4")
    monkeypatch.delenv("STARLIGHTBOX_PAUSE_FILE", raising=False)
    monkeypatch.setattr(os, "nice", lambda _: 0)
    monkeypatch.setattr(cli, "limit_threads", lambda *_: None)

    def go(source, *args: str) -> tuple[int, dict]:
        monkeypatch.setattr(pipeline, "PostgresSource", lambda _: source)
        source.close = lambda: None
        code = run.build(["--no-cells", *args])
        path = progress.path_of(tmp_path)
        return code, json.loads(path.read_text()) if path.exists() else {}

    return go


def test_a_build_leaves_the_right_note(one_build, extract_small: SyntheticExtract, monkeypatch, tmp_path: Path) -> None:
    from types import SimpleNamespace

    good = SimpleNamespace(signature=lambda: "s", extract=lambda: extract_small)
    seen: list[str] = []
    write = progress.write
    monkeypatch.setattr(progress, "write", lambda data, stage, **more: (seen.append(stage), write(data, stage, **more)))
    code, note = one_build(good)
    assert (code, note["stage"], seen) == (0, "done", ["reading", "mapping", "done"])
    counts = (extract_small.n, extract_small.waiting)
    assert (note["photos"], note["waiting"]) == counts
    code, note = one_build(good, "--if-changed")  # nothing new: no extract, and the counts stay
    assert (code, note["stage"], note["photos"], note["waiting"]) == (0, "done", *counts)

    def broken() -> None:
        raise RuntimeError("a bug")

    code, note = one_build(SimpleNamespace(signature=lambda: "t", extract=broken))
    assert (code, note["stage"]) == (1, "failed")
    monkeypatch.setenv("STARLIGHTBOX_MIN_MEM_MIB", str(1024 * 1024))
    code, note = one_build(good)
    assert (code, note["stage"]) == (0, "low_memory")


def test_a_second_build_leaves_the_note_of_the_first(
    one_build, extract_small: SyntheticExtract, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from constellation_builder import pipeline

    source = SimpleNamespace(signature=lambda: "s", extract=lambda: extract_small)
    progress.write(tmp_path, "mapping", photos=7)
    with pipeline.build_lock(tmp_path) as got:
        assert got
        code, note = one_build(source)
    assert (code, note["stage"], note["photos"]) == (0, "mapping", 7)


def test_a_wrong_setting_is_said_by_the_builders_own_command(one_build, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setenv("STARLIGHTBOX_THREADS", "many")
    assert one_build(SimpleNamespace())[0] == 2

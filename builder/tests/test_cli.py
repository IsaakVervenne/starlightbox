"""The ``constellation-builder build`` command: configuration, exit codes, the order of the cheap checks.

No test here fits anything: each one stops before the extract or feeds a source that fails on purpose. The end-to-end
builds on the synthetic extract are in test_pipeline.py.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from constellation_builder import cli, pipeline, state
from constellation_builder.cli import THREAD_VARIABLES, cgroup_memory
from constellation_core import lockstate
from constellation_core.immich import SchemaError

FREE = {"lock_state": lambda: "free", "mem_available": lambda: 64 << 30}


class FakeSource:
    """Records its calls. ``signature()`` may raise; ``extract()`` always fails (no test here builds)."""

    def __init__(self, fail: Exception | None = None) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def signature(self) -> str:
        self.calls.append("signature")
        if self.fail is not None:
            raise self.fail
        return "sig-1"

    def extract(self):
        self.calls.append("extract")
        raise RuntimeError("this test never extracts")


@pytest.fixture(autouse=True)
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data folder, the builder's variables pointing into tmp_path, the thread variables restored afterwards, and
    os.nice recorded instead of lowering the test worker's priority."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("STARLIGHTBOX_DATA", str(data))
    monkeypatch.delenv("STARLIGHTBOX_PAUSE_FILE", raising=False)
    monkeypatch.setenv("STARLIGHTBOX_LOCK_STATE", str(tmp_path / "lock-state"))
    monkeypatch.setenv("STARLIGHTBOX_OVERRIDES", str(tmp_path / "overrides.toml"))
    monkeypatch.setenv("STARLIGHTBOX_THUMBS", str(tmp_path / "thumbs"))
    monkeypatch.setenv("NUMBA_CACHE_DIR", str(tmp_path / "numba"))
    monkeypatch.delenv("STARLIGHTBOX_THREADS", raising=False)
    monkeypatch.delenv("STARLIGHTBOX_MIN_MEM_MIB", raising=False)
    for name in (*THREAD_VARIABLES, "NUMBA_NUM_THREADS"):
        monkeypatch.setenv(name, "1")  # main() overwrites them; monkeypatch puts the originals back
    monkeypatch.setattr(pipeline.os, "nice", lambda inc: 0)
    monkeypatch.setattr(cli, "cgroup_memory", lambda: None)  # not the limit of the machine that runs the tests
    return data


def publish(data: Path, points: int, folded: int = 0) -> None:
    """A current snapshot with as much of a manifest as the memory check reads."""
    version = "20261218T120000Z-abcdef"
    folder = data / "snapshots" / version
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"counts": {"points": points, "folded": folded, "waiting": 0}}))
    (data / "snapshots" / "current").symlink_to(version)


def write_lock_state(path: Path, state_word: str, at: int) -> None:
    path.write_text(json.dumps({"state": state_word, "at": at}))


# ---------------------------------------------------------------------------------------------------------------------
# Configuration: exit 2
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["17", "0", "-1", "sixteen", "4.5"])
def test_bad_thread_count_is_a_config_error(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("STARLIGHTBOX_THREADS", value)
    src = FakeSource()
    assert cli.main(["build"], source=src, **FREE) == 2
    assert src.calls == []


def test_sixteen_threads_is_allowed_and_reaches_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STARLIGHTBOX_THREADS", "16")
    write = {}
    cli.limit_threads(16, write)
    assert {write[v] for v in THREAD_VARIABLES} == {"16"}
    assert 1 <= int(write["NUMBA_NUM_THREADS"]) <= 16
    src = FakeSource(fail=RuntimeError("stop after the checks"))
    assert cli.main(["build"], source=src, **FREE) == 1
    # main() sets them in its own environment, so the spawned soft-membership child inherits the cap.
    assert all(os.environ[v] == "16" for v in THREAD_VARIABLES)


def test_missing_data_folder_and_usage_errors_exit_2(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert cli.main([]) == 2
    assert cli.main(["build", "--no-such-flag"]) == 2
    monkeypatch.setenv("STARLIGHTBOX_DATA", str(env / "missing"))
    assert cli.main(["build"], source=FakeSource()) == 2
    monkeypatch.setenv("STARLIGHTBOX_DATA", "relative/data")
    assert cli.main(["build"], source=FakeSource()) == 2


def test_missing_database_settings_exit_2(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    for name in ("PGHOST", "PGDATABASE", "PGUSER"):
        monkeypatch.delenv(name, raising=False)
    assert cli.main(["build"], **FREE) == 2
    assert "not set: PGHOST, PGDATABASE, PGUSER" in caplog.text


def test_thumbs_root_is_normalised_without_touching_it(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STARLIGHTBOX_THUMBS", "/data/thumbs//")
    config = cli.load_config(cli.parser().parse_args(["build", "--no-cells"]), os.environ)
    assert config.thumbs == "/data/thumbs/"
    assert (config.cells, config.full, config.if_changed) == (False, False, False)
    monkeypatch.setenv("STARLIGHTBOX_THUMBS", "thumbs")
    assert cli.main(["build"], source=FakeSource()) == 2


@pytest.mark.parametrize("value", ["0", "-1", "4.5", "4GiB", str(4 << 30)])
def test_a_bad_minimum_of_free_memory_is_a_config_error(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("STARLIGHTBOX_MIN_MEM_MIB", value)
    src = FakeSource()
    assert cli.main(["build"], source=src, **FREE) == 2
    assert src.calls == []


def test_the_minimum_of_free_memory(env: Path) -> None:
    gib = 1 << 30
    sizes = (0, 10_000, 10_001, 20_001, 75_000, 75_001, 100_000, 100_001)
    assert [pipeline.default_min_memory(n) // gib for n in sizes] == [2, 2, 3, 4, 4, 5, 5, 6]
    args, data = cli.parser().parse_args(["build"]), {"STARLIGHTBOX_DATA": str(env)}
    assert pipeline.min_memory(cli.load_config(args, data), 100_000) == 5 * gib
    config = cli.load_config(args, {**data, "STARLIGHTBOX_MIN_MEM_MIB": "4096"})
    assert pipeline.min_memory(config, 100) == pipeline.min_memory(config, 100_000) == 4 * gib
    assert pipeline.known_photos(env) is None
    publish(env, points=900, folded=100)
    assert pipeline.known_photos(env) == 1000


# --- the default number of threads: the CPUs of the container ---


def cgroup(tmp_path: Path, lines: str, files: dict[str, str]) -> tuple[Path, Path]:
    proc, mount = tmp_path / "cgroup", tmp_path / "sys"
    proc.write_text(lines)
    for name, content in files.items():
        (mount / name).parent.mkdir(parents=True, exist_ok=True)
        (mount / name).write_text(content + "\n")
    return proc, mount


V1 = "12:cpuset:/\n4:cpu,cpuacct:/docker/abc\n1:name=systemd:/docker/abc\n"


@pytest.mark.parametrize(
    ("lines", "files", "cpus"),
    [
        pytest.param("0::/\n", {"cpu.max": "400000 100000"}, 4, id="v2"),
        pytest.param("0::/\n", {"cpu.max": "150000 100000"}, 1.5, id="v2-part"),
        pytest.param("0::/\n", {"cpu.max": "max 100000"}, None, id="v2-no-limit"),
        pytest.param("0::/\n", {}, None, id="v2-no-file"),
        pytest.param("0::/\n", {"cpu.max": "what"}, None, id="v2-malformed"),
        pytest.param("0::/a/b\n", {"a/cpu.max": "200000 100000", "a/b/cpu.max": "max 100000"}, 2, id="v2-limit-above"),
        pytest.param("0::/host/path\n", {"cpu.max": "300000 100000"}, 3, id="v2-host-path"),
        pytest.param("0::/../other\n", {"cpu.max": "300000 100000"}, 3, id="v2-outside-namespace"),
        pytest.param(
            V1,
            {"cpu,cpuacct/docker/abc/cpu.cfs_quota_us": "600000", "cpu,cpuacct/docker/abc/cpu.cfs_period_us": "100000"},
            6,
            id="v1",
        ),
        pytest.param(V1, {"cpu/cpu.cfs_quota_us": "250000", "cpu/cpu.cfs_period_us": "100000"}, 2.5, id="v1-top"),
        pytest.param(V1, {"cpu/cpu.cfs_quota_us": "-1", "cpu/cpu.cfs_period_us": "100000"}, None, id="v1-no-limit"),
        pytest.param("garbage\n", {"cpu.max": "100000 100000"}, None, id="malformed-list"),
    ],
)
def test_the_cpu_limit_of_the_cgroup(tmp_path: Path, lines: str, files: dict[str, str], cpus: float | None) -> None:
    assert cli.cgroup_cpus(*cgroup(tmp_path, lines, files)) == cpus


@pytest.mark.parametrize(
    ("lines", "files", "limit"),
    [
        pytest.param("0::/\n", {"memory.max": "2147483648"}, 2 << 30, id="v2"),
        pytest.param("0::/\n", {"memory.max": "max"}, None, id="v2-no-limit"),
        pytest.param("0::/a/b\n", {"a/memory.max": "1024", "a/b/memory.max": "4096"}, 1024, id="v2-limit-above"),
        pytest.param("9:memory:/docker/abc\n", {"memory/memory.limit_in_bytes": "4096"}, 4096, id="v1"),
        pytest.param("4:cpu,cpuacct:/\n", {"memory/memory.limit_in_bytes": "4096"}, None, id="v1-other-controller"),
    ],
)
def test_the_memory_limit_of_the_cgroup(tmp_path: Path, lines: str, files: dict[str, str], limit: int | None) -> None:
    assert cgroup_memory(*cgroup(tmp_path, lines, files)) == limit


def test_a_container_limit_under_the_minimum_skips(
    env: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    publish(env, points=25_000)
    monkeypatch.setattr(cli, "cgroup_memory", lambda: 3 << 30)
    src = FakeSource()
    assert cli.main(["build"], source=src, **FREE) == 0 and src.calls == []
    assert "skipped: low memory (the container's limit is 3072 MiB, 4096 MiB needed)" in caplog.text
    monkeypatch.setattr(cli, "cgroup_memory", lambda: 8 << 30)  # enough
    assert cli.main(["build"], source=src, **FREE) == 1 and src.calls == ["signature", "extract"]


def test_the_threads_default_to_the_cpus_of_the_container(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli.os, "sched_getaffinity", lambda _: set(range(32)))
    assert cli.available_cpus(tmp_path / "missing", tmp_path) == 32
    for quota, cpus in (("50000", 1), ("350000", 3), ("9900000", 32)):
        assert cli.available_cpus(*cgroup(tmp_path, "0::/\n", {"cpu.max": f"{quota} 100000"})) == cpus

    args = cli.parser().parse_args(["build"])
    for cpus, threads in ((3, 3), (32, 16)):
        monkeypatch.setattr(cli, "available_cpus", lambda cpus=cpus: cpus)
        assert cli.load_config(args, {"STARLIGHTBOX_DATA": str(env)}).threads == threads
        assert cli.load_config(args, {"STARLIGHTBOX_DATA": str(env), "STARLIGHTBOX_THREADS": "8"}).threads == 8


def test_the_source_rules_path(env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    args = cli.parser().parse_args(["build"])
    monkeypatch.delenv("STARLIGHTBOX_SOURCES", raising=False)
    assert cli.load_config(args, os.environ).sources == Path("/sources/sources.json")
    monkeypatch.setenv("STARLIGHTBOX_SOURCES", str(tmp_path / "rules.json"))
    assert cli.load_config(args, os.environ).sources == tmp_path / "rules.json"


# ---------------------------------------------------------------------------------------------------------------------
# Skips: exit 0, the source is never called
# ---------------------------------------------------------------------------------------------------------------------


def test_lock_held_skips_without_calling_the_source(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    path = tmp_path / "lock-state"
    write_lock_state(path, "held", int(time.time()))
    src = FakeSource()
    assert cli.main(["build", "--if-changed"], source=src) == 0
    assert src.calls == []
    # The file tells us the state, never which program wrote it.
    assert (
        "skipped: paused by the pause file (it says held, or it is missing or out of date; docs/specs/lock-helper.md)"
        in caplog.messages
    )


def test_stale_or_missing_lock_state_skips(tmp_path: Path) -> None:
    path = tmp_path / "lock-state"
    src = FakeSource()
    assert cli.main(["build"], source=src) == 0  # no file at all
    write_lock_state(path, "free", int(time.time()) - 60)  # a stopped helper's last word
    assert cli.main(["build"], source=src) == 0
    assert src.calls == []


def test_low_memory_skips(env: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    publish(env, points=25_000, folded=500)
    src = FakeSource()
    assert cli.main(["build"], source=src, lock_state=lambda: "free", mem_available=lambda: (4 << 30) - 1) == 0
    assert cli.main(["build"], source=src, lock_state=lambda: "free", mem_available=lambda: None) == 0
    assert src.calls == []
    assert "skipped: low memory (MemAvailable 4095 MiB, 4096 MiB needed)" in caplog.text
    assert "skipped: low memory (MemAvailable unreadable, 4096 MiB needed)" in caplog.text
    assert cli.main(["build"], source=src, lock_state=lambda: "free", mem_available=lambda: 4 << 30) == 1
    assert src.calls == ["signature", "extract"]


def test_no_pause_file_builds_and_says_nothing_about_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.delenv("STARLIGHTBOX_LOCK_STATE")
    monkeypatch.setattr(lockstate.pause_file, "__defaults__", (tmp_path / "not-mounted" / "lock-state",))
    src = FakeSource()
    assert cli.main(["build"], source=src, mem_available=lambda: 64 << 30) == 1
    assert src.calls == ["signature", "extract"]
    assert "pause" not in caplog.text.lower() and "lock" not in caplog.text.lower()


def test_the_new_variable_pauses_too(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    write_lock_state(tmp_path / "lock-state", "free", int(time.time()))
    monkeypatch.setenv("STARLIGHTBOX_PAUSE_FILE", str(tmp_path / "pause"))
    src = FakeSource()
    assert cli.main(["build"], source=src, mem_available=lambda: 64 << 30) == 2  # two names, two files
    monkeypatch.delenv("STARLIGHTBOX_LOCK_STATE")
    assert cli.main(["build"], source=src, mem_available=lambda: 64 << 30) == 0
    assert src.calls == []


def test_the_settings_of_an_older_installation_mean_what_they_did(env: Path, tmp_path: Path) -> None:
    # From before the pause file had a variable: its folder is mounted, and nothing names it.
    before = {"STARLIGHTBOX_THREADS": "16", "NUMBA_CACHE_DIR": "/numba-cache", "STARLIGHTBOX_DATA": str(env)}
    config = cli.load_config(cli.parser().parse_args(["build", "--if-changed"]), before)
    assert config.threads == 16
    assert lockstate.pause_file(before, tmp_path / "lock-state") == tmp_path / "lock-state"
    assert Path("/run/constellation/lock-state") == lockstate.STATE_FILE
    # A large library stays in the 4 GiB tier, also when source rules leave out part of it.
    assert {pipeline.min_memory(config, n) for n in (25_000, 50_000, 60_000)} == {4 << 30}


def test_the_first_build_checks_the_memory_again_when_it_knows_the_number_of_photos(
    env: Path, caplog: pytest.LogCaptureFixture, extract_small
) -> None:
    caplog.set_level(logging.INFO)

    class Big(FakeSource):
        def extract(self):
            self.calls.append("extract")
            return extract_small

    times = iter(datetime(2026, 12, 26, 10, m, tzinfo=UTC) for m in range(60))

    def run(src: FakeSource, mib: int) -> int:
        options = {"lock_state": lambda: "free", "mem_available": lambda: mib << 20, "clock": lambda: next(times)}
        return cli.main(["build"], source=src, **options)

    src = Big()
    assert run(src, 2047) == 0 and src.calls == []
    with pytest.MonkeyPatch.context() as m:
        m.setattr(pipeline, "MIN_MEMORY", ((extract_small.n - 1, 2 << 30), (75_000, 4 << 30)))
        since = state.load_blocked(env)
        assert run(src, 3000) == 0 and src.calls == ["signature", "extract"]
        assert "skipped: low memory (MemAvailable 3000 MiB, 4096 MiB needed)" in caplog.text
        assert state.load_blocked(env) == since is not None  # the same reason, so still the first time
        # A current snapshot does not make the check final: wider source rules can bring in many more photos.
        publish(env, points=1)
        assert run(Big(), 3000) == 0
        assert state.load_blocked(env) == since
        # A setting is final: no second check.
        m.setenv("STARLIGHTBOX_MIN_MEM_MIB", "3000")
        m.setattr(pipeline, "build_point_table", lambda _: 1 / 0)
        assert run(Big(), 3000) == 1
    assert state.load_blocked(env) is None


def test_the_reason_no_build_can_start_is_saved_once(
    env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    times = iter(datetime(2026, 12, 26, 10, m, tzinfo=UTC) for m in range(60))

    def run(**more) -> int:
        return cli.main(["build"], source=FakeSource(), clock=lambda: next(times), **{**FREE, **more})

    publish(env, points=1000)
    path = env / "state" / "blocked.json"
    held = {"lock_state": lambda: "held"}
    assert run(**held) == 0
    first = path.read_bytes()
    assert json.loads(first) == {"format": 1, "reason": "paused", "since": "2026-12-26T10:00:00Z"}
    assert run(**held) == 0
    assert path.read_bytes() == first
    assert run(mem_available=lambda: 1) == 0
    assert state.load_blocked(env) == state.Blocked("low_memory", "2026-12-26T10:02:00Z")
    assert run() == 1  # it starts (and fails at the fake extract): nothing is in its way any more
    assert not path.exists() and state.load_blocked(env) is None

    # A run without a change removes the note too, also one that came while it ran.
    assert run(**held) == 0
    version = (env / "snapshots" / "current").readlink().name
    state.save_state(env, state.BuildState("sig", version, version, "2026-12-26T09:00:00Z", False))

    class Unchanged(FakeSource):
        def signature(self) -> str:
            state.note_blocked(env, "low_memory", datetime(2026, 12, 26, tzinfo=UTC))
            return "sig"

    assert cli.main(["build", "--if-changed"], source=Unchanged(), **FREE) == 0
    assert not path.exists()

    # A note that cannot be written never turns a skip into a failure.
    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(state, "_write", full)
    assert run(**held) == 0


@pytest.mark.parametrize("content", ["{", "[]", '{"format":2}', '{"format":1,"reason":"x","since":"y"}'])
def test_a_broken_note_is_no_note_and_is_replaced(env: Path, content: str) -> None:
    path = state.blocked_path(env)
    path.parent.mkdir()
    path.write_text(content)
    assert state.load_blocked(env) is None
    state.note_blocked(env, "paused", datetime(2026, 12, 26, 10, 0, tzinfo=UTC))
    assert state.load_blocked(env) == state.Blocked("paused", "2026-12-26T10:00:00Z")


def test_a_running_build_makes_the_next_one_skip(env: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    fd = os.open(env / pipeline.BUILD_LOCK, os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        src = FakeSource()
        assert cli.main(["build"], source=src, **FREE) == 0
        assert src.calls == []
        assert "skipped: another build is running" in caplog.text
    finally:
        os.close(fd)
    # Released: the next build gets past the lock (and fails at the fake extract).
    assert cli.main(["build"], source=src, **FREE) == 1
    assert src.calls == ["signature", "extract"]


# ---------------------------------------------------------------------------------------------------------------------
# Order and failures
# ---------------------------------------------------------------------------------------------------------------------


def test_build_lowers_its_priority_once_before_the_extract(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    def nice(inc: int) -> int:
        events.append(f"nice({inc})")
        return inc

    class Recording(FakeSource):
        def signature(self) -> str:
            events.append("signature")
            return "sig"

        def extract(self):
            events.append("extract")
            raise RuntimeError("stop here")

    monkeypatch.setattr(pipeline.os, "nice", nice)
    assert cli.main(["build"], source=Recording(), **FREE) == 1
    assert events == ["nice(10)", "signature", "extract"]


def test_failed_schema_check_exits_1_and_reads_nothing(env: Path, caplog: pytest.LogCaptureFixture) -> None:
    src = FakeSource(fail=SchemaError(["asset.updateId: missing"]))
    assert cli.main(["build"], source=src, **FREE) == 1
    assert src.calls == ["signature"]
    assert state.load_state(env) is None
    assert "build failed, current unchanged: SchemaError" in caplog.text


def test_clock_set_back_is_refused_with_one_actionable_line(env: Path, caplog: pytest.LogCaptureFixture) -> None:
    snapshots = env / "snapshots"
    snapshots.mkdir()
    (snapshots / "current").symlink_to("20991231T235959Z-abcdef")
    src = FakeSource()
    assert cli.main(["build"], source=src, **FREE) == 1
    assert src.calls == ["signature"]  # refused before the extract
    refused = [r for r in caplog.records if r.getMessage().startswith("refused:")]
    assert len(refused) == 1
    line = refused[0].getMessage()
    assert "clock was ahead" in line and "wait until the clock passes 20991231T235959Z" in line
    assert "repoint current by hand" in line
    assert (snapshots / "current").readlink() == Path("20991231T235959Z-abcdef")


def test_a_build_in_the_same_second_as_current_starts_in_the_next(monkeypatch: pytest.MonkeyPatch) -> None:
    times = iter([datetime(2026, 12, 18, 12, 0, 0, 600_000, tzinfo=UTC), datetime(2026, 12, 18, 12, 0, 1, tzinfo=UTC)])
    slept: list[float] = []
    monkeypatch.setattr(pipeline.time, "sleep", slept.append)
    started = pipeline.start_time("20261218T120000Z-ffffff", lambda: next(times))
    assert started == datetime(2026, 12, 18, 12, 0, 1, tzinfo=UTC)
    assert slept == [pytest.approx(0.401)]
    # A later second needs no wait; an earlier one is the refused clock.
    later = datetime(2026, 12, 18, 12, 0, 5, tzinfo=UTC)
    assert pipeline.start_time("20261218T120000Z-ffffff", lambda: later) == later
    with pytest.raises(pipeline.BuildError):
        pipeline.start_time("20261218T120006Z-000000", lambda: later)
    assert len(slept) == 1


def test_unknown_exceptions_are_logged_by_type_only() -> None:
    secret = "3f2a9c4e-1b2d-4e5f-8a9b-0c1d2e3f4a5b"
    assert pipeline.describe(KeyError(secret)) == "KeyError"
    assert pipeline.describe(FileNotFoundError(2, "No such file or directory", "/data/thumbs/" + secret)) == (
        "FileNotFoundError: No such file or directory"
    )
    assert "Override" in pipeline.describe(pipeline.BuildError("Override file"))


# ---------------------------------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------------------------------


def test_mem_available_reads_kilobytes(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       12000000 kB\nMemFree:  100 kB\nMemAvailable:    4194304 kB\n")
    assert pipeline.read_mem_available(meminfo) == 4 << 30
    meminfo.write_text("MemTotal: 1 kB\n")
    assert pipeline.read_mem_available(meminfo) is None
    assert pipeline.read_mem_available(tmp_path / "missing") is None


def test_build_state_round_trip_and_distrust(env: Path) -> None:
    s = state.BuildState("sig", "20261218T120000Z-abcdef", "20261218T120000Z-012345", "2026-12-18T12:00:00Z", True)
    state.save_state(env, s)
    assert state.load_state(env) == s
    assert not list((env / "state").glob("*.tmp"))
    path = state.state_path(env)
    for broken in (b"{", b"[]", b'{"format": 2}', json.dumps({**json.loads(path.read_bytes()), "snapshot": "x"})):
        path.write_bytes(broken if isinstance(broken, bytes) else broken.encode())
        assert state.load_state(env) is None

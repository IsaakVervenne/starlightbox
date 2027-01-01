"""``starlightbox run``: the web app and the builder in one container, without a timer on the host.

This process is small and only looks after two others:

- **the web app** (``constellation-api serve``), from start to stop. When it ends by itself, so does this process, with
  the same exit code, and Docker starts the container again;
- **a build**, at start and then ``STARLIGHTBOX_BUILD_EVERY`` minutes (15) after the last one ended. It is a process of
  its own, so its memory goes back when it ends, and whatever happens to it never reaches the web app. It gives way to
  everything else: the pipeline lowers its priority, and when memory runs out the kernel takes it first
  (:data:`OOM_SCORE`).

A build is two processes, one after the other: the map (``build --if-changed --no-cells``), and then the small photos
when some are missing (``build --if-changed``). Filling those can take hours, and the second one does not hold the
memory of the fit. Only one runs at a time, and the builder's own lock covers a build that somebody starts by hand.

While there is no map and the reason is outside this app (Immich is still starting, setup-db did not run), it looks
again after :data:`SOON_S` seconds, then after twice as long, up to :data:`SOON_MOST_S`. So the page that waits
(:mod:`constellation_builder.progress`) moves by itself. The same goes for a map that misses many photos because Immich
is still looking at them: the next one follows within :data:`SOON_MOST_S`.

A build that still runs after :data:`BUILD_MOST_S` hangs, and is stopped: else no other one would ever start.

On SIGTERM both get a SIGTERM, and after :data:`STOP_S` seconds a SIGKILL: Docker itself waits 10. A build that stops
halfway leaves the previous map in place.
"""

from __future__ import annotations

import errno
import logging
import os
import select
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from constellation_builder import __version__, progress, state
from constellation_builder.cli import EXIT_CONFIG, EXIT_FAILED, setup_logging

log = logging.getLogger(__name__)

DEFAULT_EVERY_MIN = 15
MAX_EVERY_MIN = 24 * 60
SOON_S = 30.0
SOON_MOST_S = 300.0
STOP_S = 8.0
#: Far more than a map needs. The small photos of a huge library may take longer; the next build goes on with them.
BUILD_MOST_S = 12 * 3600.0
#: The highest there is. A process may raise its own without any capability.
OOM_SCORE = 1000
#: Only the web app needs these; a build with a bug in it should not have them.
WEB_ONLY = (
    "STARLIGHTBOX_PASSWORD",
    "STARLIGHTBOX_PASSWORD_FILE",
    "STARLIGHTBOX_PASSWORD_HASH",
    "STARLIGHTBOX_SESSION_SECRET",
)

WEB = (sys.executable, "-m", "constellation_api.cli", "serve")
BUILD = (sys.executable, "-m", "constellation_builder.onebox", "build", "--if-changed")


# ---------------------------------------------------------------------------------------------------------------------
# One build, with notes for the page
# ---------------------------------------------------------------------------------------------------------------------


def has_map(data: Path) -> bool:
    return (data / "snapshots" / "current").is_symlink()


def build(argv: Sequence[str]) -> int:
    """``starlightbox build``: the same as ``constellation-builder build``, and it notes how far it is."""
    from constellation_builder import cli

    args = ["build", *argv]
    try:
        config = cli.load_config(cli.parser("starlightbox").parse_args(args), os.environ)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else EXIT_CONFIG
    except cli.ConfigError:
        return cli.main(args)  # says what is wrong
    # Before the pipeline comes in: numba and the BLAS libraries read these when they are imported (cli.py).
    cli.limit_threads(config.threads)
    from constellation_builder import pipeline

    last: dict[str, Any] = {}

    def note(stage: str, **more: Any) -> None:
        last.update(stage=stage, **more)
        progress.write(config.data, stage, **more)

    source = pipeline.PostgresSource(config.sources)
    try:
        code = cli.main(args, source=progress.Watched(source, note))
    finally:
        source.close()
    if code == 0:
        blocked = state.load_blocked(config.data)
        if blocked:
            note(blocked.reason)
        elif "photos" in last:
            note("done", photos=last["photos"], waiting=last["waiting"])
        elif progress.stage_of(config.data) != "done" and has_map(config.data):
            # Nothing new: the counts of the last build stay. Without a map this run did nothing, because another build
            # is making it, and that one's note stays.
            note("done")
    elif last.get("stage") in (None, "reading", "mapping"):
        note("failed")
    return code


# ---------------------------------------------------------------------------------------------------------------------
# The two processes
# ---------------------------------------------------------------------------------------------------------------------


def _yielding_child() -> None:  # pragma: no cover - runs between fork and exec
    with suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text(str(OOM_SCORE), encoding="ascii")


@dataclass
class Supervisor:
    data: Path
    every_s: float = DEFAULT_EVERY_MIN * 60
    web_command: Sequence[str] = WEB
    build_command: Sequence[str] = BUILD
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    soon_s: float = SOON_S
    stop_s: float = STOP_S
    most_s: float = BUILD_MOST_S

    _stopping: bool = False
    _web: subprocess.Popen[bytes] | None = None
    _build: subprocess.Popen[bytes] | None = None
    _soon: tuple[str, float] | None = None  #: the stage the last build waited in, and how long until the next look
    _until: float = 0.0  #: when the running build has had its time
    _photos: bool = False  #: the running build only fills in the small photos

    def run(self) -> int:
        """Until a signal or the end of the web app. Returns the exit code."""
        reader, writer = os.pipe()
        os.set_blocking(reader, False)
        os.set_blocking(writer, False)
        old = {s: signal.signal(s, self._on_signal) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGCHLD)}
        old_fd = signal.set_wakeup_fd(writer, warn_on_full_buffer=False)
        try:
            if not self._has_map():
                progress.write(self.data, "starting")
            self._web = subprocess.Popen(self.web_command, env=dict(self.environ), start_new_session=True)
            return self._loop(reader)
        finally:
            self._stop()
            signal.set_wakeup_fd(old_fd)
            for s, handler in old.items():
                signal.signal(s, handler)
            os.close(reader)
            os.close(writer)

    def _on_signal(self, number: int, _: Any) -> None:
        if number != signal.SIGCHLD:
            self._stopping = True

    def _loop(self, reader: int) -> int:
        assert self._web is not None
        due = time.monotonic()
        while True:
            if self._stopping:
                log.info("stopping")
                return 0
            code = self._web.poll()
            if code is not None:
                log.error("the web app ended by itself (%s); stopping, so that Docker starts it again", _how(code))
                return code if code > 0 else EXIT_FAILED
            if self._build is not None and (code := self._build.poll()) is not None:
                due = time.monotonic() + self._ended(code)
            if self._build is None and time.monotonic() >= due:
                self._start(photos=False)
                if self._build is None:  # it could not start; not again at once
                    due = time.monotonic() + self.soon_s
            if self._build is not None and time.monotonic() >= self._until:
                due = time.monotonic() + self._give_up()
            left = max(0.0, (due if self._build is None else self._until) - time.monotonic())
            # A signal writes a byte here, also the one for a child that ended.
            select.select([reader], [], [], left)
            with suppress(BlockingIOError):
                os.read(reader, 512)

    # --- the build

    def _start(self, *, photos: bool) -> None:
        command = [*self.build_command, *([] if photos else ["--no-cells"])]
        env = {k: v for k, v in self.environ.items() if k not in WEB_ONLY}
        self._photos = photos
        try:
            self._build = subprocess.Popen(command, env=env, start_new_session=True, preexec_fn=_yielding_child)
        except OSError as exc:  # no memory for a process, for example
            log.error("the build could not start (%s)", type(exc).__name__)
        self._until = time.monotonic() + self.most_s

    def _give_up(self) -> float:
        """The build hangs: end it, and return the seconds until the next one."""
        assert self._build is not None
        log.error("the build did not end in %.0f minutes and is stopped; the web app goes on", self.most_s / 60)
        _signal_group(self._build, signal.SIGKILL)
        self._build.wait()
        self._build = None
        if not self._photos:
            progress.write(self.data, "failed")
        return self.every_s

    def _ended(self, code: int) -> float:
        """The build ended: the seconds until the next one."""
        assert self._build is not None
        _signal_group(self._build, signal.SIGKILL)  # helpers it may have left behind
        self._build = None
        if code == 0 and not self._photos:
            saved = state.load_state(self.data)
            if saved is not None and saved.cells_pending:
                self._start(photos=True)
                return self.every_s
        if code < 0:
            log.error(
                "the build was stopped from outside (%s)%s; the web app goes on",
                _how(code),
                ", most likely because memory ran out" if code == -signal.SIGKILL else "",
            )
            if not self._photos:
                progress.write(self.data, "killed")
        stage = progress.stage_of(self.data)
        if self._has_map():
            return min(self.every_s, SOON_MOST_S) if code == 0 and progress.many_waiting(self.data) else self.every_s
        if stage not in progress.WAITING:
            return self.every_s
        # The same reason as last time: look less often, because this can last for hours.
        again = self._soon is not None and self._soon[0] == stage
        wait = min(self._soon[1] * 2, SOON_MOST_S) if again and self._soon else self.soon_s
        self._soon = (stage, wait)
        return min(wait, self.every_s)

    def _has_map(self) -> bool:
        return has_map(self.data)

    # --- the end

    def _stop(self) -> None:
        children = [p for p in (self._web, self._build) if p is not None and p.poll() is None]
        for child in children:
            _signal_group(child, signal.SIGTERM)
        until = time.monotonic() + self.stop_s
        for child in children:
            with suppress(subprocess.TimeoutExpired):
                child.wait(max(0.0, until - time.monotonic()))
        for child in children:
            _signal_group(child, signal.SIGKILL)
            child.wait()


def _signal_group(child: subprocess.Popen[bytes], number: int) -> None:
    """The child and what it started: each is the leader of a session of its own."""
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, number)


def _how(code: int) -> str:
    if code >= 0:
        return f"exit code {code}"
    try:
        return f"signal {signal.Signals(-code).name}"
    except ValueError:
        return f"signal {-code}"


# ---------------------------------------------------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------------------------------------------------


def every_minutes(environ: Mapping[str, str]) -> int:
    raw = environ.get("STARLIGHTBOX_BUILD_EVERY", "").strip()
    if not raw:
        return DEFAULT_EVERY_MIN
    if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= MAX_EVERY_MIN:
        raise ValueError(f"STARLIGHTBOX_BUILD_EVERY must be a number of minutes, 1 to {MAX_EVERY_MIN}")
    return int(raw)


def prepare(data: Path, environ: Mapping[str, str]) -> None:
    """The folders the two programs expect to find. Raises ``ValueError``."""
    if not data.is_dir():
        raise ValueError("STARLIGHTBOX_DATA is not an existing folder; is the volume mounted?")
    folders = [Path(environ[name]).parent for name in ("STARLIGHTBOX_SOURCES", "STARLIGHTBOX_OVERRIDES")]
    try:
        for folder in (*folders, Path(environ["NUMBA_CACHE_DIR"]), Path(environ["STARLIGHTBOX_THUMB_CACHE"])):
            if folder.is_relative_to(data):
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        probe = data / ".writable"
        probe.touch()
        probe.unlink(missing_ok=True)  # another container on the same volume may have done it
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise ValueError("the disk with the data folder is full; make room, and the app starts again") from None
        if exc.errno == errno.EROFS:
            raise ValueError("the data folder is read-only; is the volume mounted?") from None
        raise ValueError(
            f"user {os.getuid()} cannot write in the data folder ({type(exc).__name__}): give it the folder with"
            f" everything in it (chown -R {os.getuid()}:{os.getgid()})"
        ) from None


def main(argv: Sequence[str]) -> int:
    setup_logging()
    if argv:
        log.error("run takes no arguments; the settings are in the environment")
        return EXIT_CONFIG
    data = Path(os.environ["STARLIGHTBOX_DATA"])
    try:
        minutes = every_minutes(os.environ)
        prepare(data, os.environ)
    except ValueError as exc:
        log.error("configuration error: %s", exc)
        return EXIT_CONFIG
    log.info("version %s", __version__)
    log.info("the web app starts now, and a build now and %d minutes after each one", minutes)
    return Supervisor(data, minutes * 60).run()

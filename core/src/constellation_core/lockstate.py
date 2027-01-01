"""Read the pause file: while it says `held`, no build and no search by meaning runs (docs/specs/lock-helper.md).

The pause file is optional. :func:`pause_file` finds the configured path; without one there is no pause, and
:func:`read_pause_state` always answers `free`. With one, something outside Starlightbox writes it to keep the machine
for other work. For example a small helper on the host that publishes the lock of another program: inside a
container, /proc/locks cannot show the host's locks.

Anything doubtful in a configured file counts as `held`: a missing or unreadable file, invalid JSON, an unknown state,
or an `at` more than 5 s away from now in either direction. A stopped writer therefore makes the builder skip and the
API pause search, never run against the pause. Standard library only.
"""

from __future__ import annotations

import difflib
import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

#: The pause file in a container that only mounts its folder (see :func:`pause_file`).
STATE_FILE = Path("/run/constellation/lock-state")

#: The setting, then its older name.
PAUSE_FILE_VARIABLES = ("STARLIGHTBOX_PAUSE_FILE", "STARLIGHTBOX_LOCK_STATE")

_PAUSE_SPELLINGS = (*PAUSE_FILE_VARIABLES, "CONSTELLATION_PAUSE_FILE", "CONSTELLATION_LOCK_STATE")

#: How far `at` may be from now, in seconds, either way. The helper writes every second, so a fresh file is at most
#: about 2 s old (one period plus the truncation of `at` to whole seconds); 5 s leaves room for a slow write.
MAX_SKEW_S = 5

#: The file is a few dozen bytes; a cap keeps a broken writer from making the reader load something large.
_MAX_BYTES = 4096

#: From this similarity on, an unknown variable is a misspelt pause file: ``…_PAUSE_FLIE``, ``…_PAUSE_PATH``. The
#: nearest other setting, ``STARLIGHTBOX_USER``, is below the cutoff.
_TYPO_RATIO = 0.82

#: A real setting of the API that is over that limit. Only the exact name: a
#: misspelt one stays an error.
_NOT_A_TYPO = "STARLIGHTBOX_PASSWORD_FILE"

LockState = Literal["held", "free"]


class PauseFileError(ValueError):
    """The pause file is configured, but not in a way that says which file. The message names the variable only."""


def pause_file(environ: Mapping[str, str], default: Path = STATE_FILE) -> Path | None:
    """The configured pause file, or ``None`` for no pause. Raises :class:`PauseFileError`.

    Somebody who sets a pause file counts on it. So a value that is empty or relative, two names with two paths, and a
    misspelt name are errors, never "no pause".

    Without a variable, an existing folder of ``default`` counts as configured too. A container can mount
    `/run/constellation` and set no variable: without this rule it would silently start to build during a pause. Only
    the folder decides. When the file in it is missing, its writer has stopped, and that is `held`.
    """
    found: dict[str, Path] = {}
    for name in environ:
        if name in PAUSE_FILE_VARIABLES:
            value = environ[name].strip()
            if not value:
                raise PauseFileError(f"{name} is empty; remove it for no pause file")
            if not value.startswith("/"):
                raise PauseFileError(f"{name} is not an absolute path")
            found[name] = Path(value)
        elif name == _NOT_A_TYPO:
            continue
        elif difflib.get_close_matches(name.upper(), _PAUSE_SPELLINGS, n=1, cutoff=_TYPO_RATIO):
            raise PauseFileError(f"{name} is not a setting; did you mean {PAUSE_FILE_VARIABLES[0]}?")
    if len(set(found.values())) > 1:
        raise PauseFileError(f"{' and '.join(PAUSE_FILE_VARIABLES)} name two different files; keep the first")
    if found:
        return next(iter(found.values()))
    try:
        default.parent.lstat()  # not stat: a link to a folder that is gone is still configured
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:  # something is there that cannot be looked at: doubtful, so configured
        return default
    return default


def read_pause_state(path: Path | None, now: float | None = None) -> LockState:
    """The state of what :func:`pause_file` found: `free` without a pause file, else :func:`read_lock_state`."""
    return "free" if path is None else read_lock_state(path, now)


def read_lock_state(path: Path = STATE_FILE, now: float | None = None) -> LockState:
    """`free` only for a well-formed, fresh `free` state; `held` for everything else."""
    if now is None:
        now = time.time()
    try:
        with path.open("rb") as fh:
            raw = fh.read(_MAX_BYTES + 1)
    except OSError:
        return "held"
    if len(raw) > _MAX_BYTES:
        return "held"
    try:
        data = json.loads(raw)
    except ValueError:  # JSONDecodeError and UnicodeDecodeError are both ValueErrors
        return "held"
    if not isinstance(data, dict):
        return "held"
    state = data.get("state")
    at = data.get("at")
    # bool is an int subclass; `true` is not a time.
    if not isinstance(at, int) or isinstance(at, bool):
        return "held"
    if abs(now - at) > MAX_SKEW_S:
        return "held"
    return "free" if state == "free" else "held"

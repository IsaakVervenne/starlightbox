"""``starlightbox``: the one command of the one container next to Immich.

- ``starlightbox run``: the web app, and a build at start and every 15 minutes (:mod:`constellation_builder.run`);
- ``starlightbox setup-db``: the read-only database user, once (:mod:`constellation_builder.setup_db`);
- ``starlightbox build [--if-changed] [--full] [--no-cells]``: one build now, as ``constellation-builder build``;
- ``starlightbox serve``, ``starlightbox hash-password``: the web app alone, as ``constellation-api``.

``constellation-builder`` and ``constellation-api`` stay what they are, and so do the two images that hold one of them
each. This command only fills in what is the same in every one-container install: :func:`environment`.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

from constellation_core.environment import settings_env

EXIT_CONFIG = 2
DEFAULT_ROLE = "starlightbox_ro"

#: Where Immich's own compose file puts things, and our own choices. A setting in the environment wins.
DEFAULTS = {
    "PGHOST": "database",
    "PGPORT": "5432",
    "PGDATABASE": "immich",
    "PGUSER": DEFAULT_ROLE,
    "STARLIGHTBOX_IMMICH_URL": "http://immich-server:2283",
    "IMMICH_PUBLIC_URL": "http://127.0.0.1:2283",
    "STARLIGHTBOX_HOST": "0.0.0.0",
    "STARLIGHTBOX_DATA": "/data",
    # The web app may name the setup command of deploy/immich; another installation does not have it.
    "STARLIGHTBOX_SETUP_COMMAND": "yes",
}
#: Everything on the one volume: setting → path below the data folder.
FOLDERS = {
    "STARLIGHTBOX_THUMB_CACHE": "thumb-cache",
    "STARLIGHTBOX_SOURCES": "sources/sources.json",
    "STARLIGHTBOX_OVERRIDES": "config/overrides.toml",
    "STARLIGHTBOX_MAP": "map/starlightbox-map.pmtiles",
    "NUMBA_CACHE_DIR": "numba-cache",
}

USAGE = """usage: starlightbox <command>

  run             the web app, and a build now and every 15 minutes
  setup-db        once: make the database user that can only read (--undo, --print-sql)
  build           one build now (--if-changed, --full, --no-cells)
  serve           the web app alone
  hash-password   the hash for STARLIGHTBOX_PASSWORD_HASH
"""


class SettingError(Exception):
    """A setting this command cannot run with. The message names the variable, never its value."""

    def __init__(self, message: str, code: int = EXIT_CONFIG) -> None:
        super().__init__(message)
        self.code = code


def secret(environ: Mapping[str, str], name: str) -> str:
    """The value of ``name``, or the one line in the file that ``<name>_FILE`` names; empty when there is neither.
    Raises :class:`SettingError`, which names the variable and never the value."""
    value, path = environ.get(name, ""), environ.get(f"{name}_FILE", "").strip()
    if value and path:
        raise SettingError(f"set only one of {name} and {name}_FILE")
    if not path:
        return value
    try:
        return Path(path).read_bytes().decode("utf-8-sig").removesuffix("\n").removesuffix("\r")
    except (OSError, UnicodeDecodeError) as exc:
        raise SettingError(f"{name}_FILE: the file cannot be read ({type(exc).__name__})") from None


def environment(environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` with the defaults of one container, and with our database password under libpq's own name. An empty
    setting counts as none: a compose file writes one for a variable that is not set."""
    environ = settings_env(environ)
    env = {k: v for k, v in environ.items() if v.strip() or not (k in DEFAULTS or k in FOLDERS)}
    env = {**DEFAULTS, **env}
    data = Path(env["STARLIGHTBOX_DATA"])
    env = {**{name: str(data / path) for name, path in FOLDERS.items()}, **env}
    if "STARLIGHTBOX_MAP" not in environ and not Path(env["STARLIGHTBOX_MAP"]).exists():
        legacy = data / "map/constellation-map.pmtiles"
        if legacy.is_file():
            env["STARLIGHTBOX_MAP"] = str(legacy)
    if not env.get("PGPASSWORD") and (password := secret(env, "STARLIGHTBOX_DB_PASSWORD")):
        env["PGPASSWORD"] = password
    return env


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    command, rest = (args[0], args[1:]) if args else ("", [])
    if command not in ("run", "setup-db", "build", "serve", "hash-password"):
        asked = command in ("-h", "--help", "help")
        print(USAGE, end="", file=sys.stdout if asked else sys.stderr)
        return 0 if asked else EXIT_CONFIG
    try:
        env = environment(os.environ)
    except SettingError as exc:
        print(f"starlightbox: {exc}", file=sys.stderr)
        return exc.code
    if command == "setup-db":
        from constellation_builder import setup_db

        return setup_db.main(rest, env)
    # Both read os.environ, and libpq does too.
    os.environ.clear()
    os.environ.update(env)
    if command == "build":
        from constellation_builder import run

        return run.build(rest)
    if command == "run":
        from constellation_builder import run

        return run.main(rest)
    # Not a dependency of this package: only the one image has both.
    from constellation_api import cli as api

    return api.main([command, *rest], prog="starlightbox")


if __name__ == "__main__":
    # The guard matters: a build spawns a process that imports the main module again (cli.py).
    sys.exit(main())

"""The ``constellation-api`` command.

- ``constellation-api serve``: run the server; the settings are in :mod:`constellation_api.config`. Exit code 2 on a
  configuration error. When the app made the password itself, the log says in which file it is, never what it is.
- ``constellation-api hash-password``: ask for a password twice, without showing it, and print the argon2id hash for
  ``STARLIGHTBOX_PASSWORD_HASH``. Only the hash is printed; the password is never an argument, never logged and never
  written. It needs a terminal (``docker run -it``).
"""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
import warnings

from argon2 import PasswordHasher
from constellation_core import APP_NAME

from constellation_api.config import ConfigError, load_settings, password_problem

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_CONFIG = 2


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    # At INFO these write the URL of every request to Immich, asset ids included (api.md §1).
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def hash_password() -> int:
    try:
        with warnings.catch_warnings():
            # Without a terminal getpass falls back to reading with the echo on; refuse that.
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Password: ")
            repeated = getpass.getpass("Again: ")
    except (getpass.GetPassWarning, EOFError):
        print("hash-password needs a terminal that can hide what you type", file=sys.stderr)
        return EXIT_CONFIG
    if password != repeated:
        print("the two are not the same", file=sys.stderr)
        return EXIT_CONFIG
    if problem := password_problem(password):
        print(f"the password {problem}", file=sys.stderr)
        return EXIT_CONFIG
    print(PasswordHasher().hash(password))
    return EXIT_OK


def serve() -> int:
    import uvicorn

    from constellation_api.app import create_app

    setup_logging()
    try:
        settings = load_settings(os.environ)
        app = create_app(settings)
    except ConfigError as exc:
        log.error("configuration error: %s", exc)
        return EXIT_CONFIG
    finally:
        # Only the hash is needed from here on. A child process would inherit the password with the environment.
        os.environ.pop("STARLIGHTBOX_PASSWORD", None)
        os.environ.pop("CONSTELLATION_PASSWORD", None)
    if settings.made_password is not None:
        log.info("no password is configured; the one this app made is in the file %s", settings.made_password)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        # The app decides itself whose X-Forwarded-* headers count (api.md §4). Uvicorn's default would already
        # rewrite the peer address for anyone on localhost.
        proxy_headers=False,
        # The app writes its own access log, without paths and query strings (api.md §1).
        access_log=False,
        log_config=None,
        server_header=False,
        ws="none",
        timeout_graceful_shutdown=10,
    )
    return EXIT_OK


def main(argv: list[str] | None = None, *, prog: str = "constellation-api") -> int:
    parser = argparse.ArgumentParser(prog=prog, description=f"The {APP_NAME} web server.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    commands.add_parser("serve", help="run the server")
    commands.add_parser("hash-password", help="ask for a password and print its hash for STARLIGHTBOX_PASSWORD_HASH")
    args = parser.parse_args(argv)
    return hash_password() if args.command == "hash-password" else serve()


if __name__ == "__main__":
    sys.exit(main())

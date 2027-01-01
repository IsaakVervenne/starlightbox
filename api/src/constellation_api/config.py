"""The API's settings, all from the environment.

Required, the API refuses to start without them:

- ``STARLIGHTBOX_IMMICH_URL``: the Immich server as the API reaches it, for example ``http://immich-server:2283``;
- ``STARLIGHTBOX_IMMICH_API_KEY``: a read-only Immich API key: ``asset.view``, and ``asset.read`` when
  search goes through Immich's API (below);
- ``IMMICH_PUBLIC_URL``: the Immich server as the browser reaches it, for the "Open in Immich" links.

The login (ADR 0009). Nothing here is required: what is missing is made once and kept in ``login/`` in the data
folder, which must then be writable. At most one of the three passwords:

- ``STARLIGHTBOX_PASSWORD``: the password itself, 12 to 128 characters; hashed at start. Between single quotes in a
  compose env file, or compose fills in what follows a ``$``;
- ``STARLIGHTBOX_PASSWORD_FILE``: a file that holds it, for example a Docker secret;
- ``STARLIGHTBOX_PASSWORD_HASH``: an argon2id PHC string, made with ``constellation-api hash-password``. It holds ``$``
  signs, so single quotes here too;
- ``STARLIGHTBOX_USER``: a user name. Without one the login page asks only for the password;
- ``STARLIGHTBOX_SESSION_SECRET``: at least 32 random bytes in hex, the output of ``openssl rand -hex 32``. Anything
  else is refused. It signs the cookies together with the password, so changing either one ends every session;
- ``STARLIGHTBOX_HTTPS_URL``: this app's own https address, for the note that the login page shows on plain HTTP.
  Everybody who can open the login page can read it there.

Optional:

- ``STARLIGHTBOX_OWNER_ID`` (none): the id of the Immich account whose photos this installation shows (api.md
  §15). Without it the API key tells, when it has the permission ``user.read``; without that too, the snapshots the
  builder made do. The builder reads the same variable;
- ``STARLIGHTBOX_DATA`` (``/data``): the builder's data folder; the API reads ``snapshots/`` and ``cells/`` in it and
  writes only ``login/`` (above), so both can be mounted read-only;
- ``STARLIGHTBOX_THUMB_CACHE`` (``/cache/thumbs``): the folder of the thumbnail cache, writable;
- ``STARLIGHTBOX_THUMB_CACHE_BYTES`` (``2147483648``, 2 GiB): the most it holds;
- ``STARLIGHTBOX_WEB`` (``/app/web``): the web build, the contents of ``web/dist/``;
- ``STARLIGHTBOX_MAP`` (``/map/constellation-map.pmtiles``): the street-level map of *Map*
  (docs/specs/map-tiles.md), read-only. Without the file the map is off and ``features.map`` says so;
- ``STARLIGHTBOX_TRUSTED_PROXIES`` (empty): the exact addresses, separated by commas, whose ``X-Forwarded-For`` and
  ``X-Forwarded-Proto`` count (api.md §4): those of your own proxy. No ranges. The login works behind any proxy without
  it; with it, wrong passwords count per visitor and not for everybody behind the proxy together;
- ``STARLIGHTBOX_HOST`` (``127.0.0.1``) and ``STARLIGHTBOX_PORT`` (``2290``): where the server listens. A container
  needs ``STARLIGHTBOX_HOST=0.0.0.0``.

Search and similar photos (api.md §10), on only with the database; ``/api/current`` says so (``features``):

- ``PGHOST``, ``PGDATABASE`` and ``PGUSER`` (with ``PGPORT`` and ``PGPASSWORD``): Immich's Postgres as the read-only
  role ``starlightbox_ro``, in libpq's own variables, which psycopg reads itself. All three set → similar photos;
- ``STARLIGHTBOX_ML_URL``: Immich ML as the API reaches it, for example ``http://immich_machine_learning:3003``.
  With it, search by meaning asks Immich ML for the text's vector and searches in the database. Without it, Immich's own
  API searches, with the API key above and whatever model Immich has. One log line at start says which;
- ``STARLIGHTBOX_PAUSE_FILE`` (none; its older name ``STARLIGHTBOX_LOCK_STATE`` works too): the pause file
  (docs/specs/lock-helper.md). With one, search never makes Immich load its model unless the file says ``free``.
  Without one, search is never paused.

- ``STARLIGHTBOX_SETUP_COMMAND`` (none): ``yes`` when this installation has the command of ``deploy/immich`` that gives
  the app its right to read Immich's tables. The one container sets it. Without it the page says in words what to do.

The source manager (api.md §13), on with the database:

- ``STARLIGHTBOX_SOURCES`` (``/sources/sources.json``): the source rules file (docs/specs/sources.md). The API writes
  it and its ``history/`` folder, so its folder must be writable; the builder reads it.

Every :class:`ConfigError` names the variable and never its value.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import tempfile
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from argon2 import PasswordHasher, Type, extract_parameters
from argon2.exceptions import InvalidHashError
from constellation_core.environment import settings_env
from constellation_core.immich import OwnerUnknown, owner_setting
from constellation_core.lockstate import PauseFileError, pause_file

#: At least 32 bytes in hex. Only hex, because a placeholder left in an env file can be long enough too, and whoever
#: guesses it can sign a session without the password.
_SECRET = re.compile(r"(?:[0-9a-f]{2}){32,}", re.IGNORECASE)
#: 32 random bytes have fewer different hex digits than this less than once in 10^18; ``000…`` always does.
MIN_SECRET_DIGITS = 8

MIN_PASSWORD = 12
#: So that the login form always fits in its 4 KiB: a character is at most 12 bytes in there.
MAX_PASSWORD = 128
#: A made password: 4 groups of 5 out of 31 characters that are hard to mix up, 99 bits.
_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

#: The libpq variables without a safe default; with all three set the API reads the database.
DATABASE_ENV = ("PGHOST", "PGDATABASE", "PGUSER")


class ConfigError(ValueError):
    """A setting the API cannot run with. The message names the variable, never its value."""


@dataclass(frozen=True)
class Settings:
    user: str  # empty: there is no user name
    # Out of the repr, so a logged Settings cannot leak them.
    password_hash: str = field(repr=False)
    session_secret: bytes = field(repr=False)
    immich_url: str
    immich_api_key: str = field(repr=False)
    immich_public_url: str
    data: Path
    thumb_cache: Path
    web: Path
    map_file: Path = Path("/map/constellation-map.pmtiles")
    thumb_cache_bytes: int = 2 * 1024**3
    trusted_proxies: frozenset[IPAddress] = frozenset()
    host: str = "127.0.0.1"
    port: int = 2290
    #: PGHOST, PGDATABASE and PGUSER are set; the values stay in the environment, where libpq reads them.
    database: bool = False
    ml_url: str | None = None
    #: None: no pause file is configured, so search is never paused.
    pause_file: Path | None = None
    sources: Path = Path("/sources/sources.json")
    #: STARLIGHTBOX_OWNER_ID; out of the repr too, it is an id from the library.
    owner: uuid.UUID | None = field(default=None, repr=False)
    #: Where the password is that this app made itself; None when one is configured.
    made_password: Path | None = None
    https_url: str | None = None
    #: This installation has the setup command of deploy/immich, so the page may name it.
    setup_command: bool = False

    @property
    def similar(self) -> bool:
        return self.database

    @property
    def search(self) -> bool:
        return self.search_by is not None

    @property
    def search_by(self) -> Literal["model", "immich"] | None:
        """How search by meaning works: a vector from Immich ML and our own query, or Immich's API; None: it is off.
        Both need the database, which says whose photos the hits are and whether they may be shown."""
        if not self.database:
            return None
        if self.ml_url is not None:
            return "model"
        return "immich" if self.immich_api_key else None


# ---- the login ----


def password_problem(password: str) -> str | None:
    """What is wrong with a new password, or None. Never the password itself."""
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        return f"must have {MIN_PASSWORD} to {MAX_PASSWORD} characters"
    if any(c < " " or "\x7f" <= c <= "\x9f" for c in password):
        return "holds a line break or another control character"
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:
        return "is not UTF-8 text"
    return None


def _make_password() -> str:
    return "-".join("".join(secrets.choice(_LETTERS) for _ in range(5)) for _ in range(4))


def _read_line(path: Path) -> str:
    """The one line of a small secret file, without the line break an editor or ``echo`` puts after it."""
    return path.read_bytes().decode("utf-8-sig").removesuffix("\n").removesuffix("\r")


def _kept(path: Path, make: Callable[[], str]) -> str:
    """The secret in ``path``; the first time it is made and written, readable by this user only. Raises ``OSError``
    and ``UnicodeDecodeError``."""
    try:
        return _read_line(path)
    except FileNotFoundError:
        pass
    # Not the folder above it: when that is missing, the volume was not mounted and the secret would be gone tomorrow.
    path.parent.mkdir(mode=0o700, exist_ok=True)
    value = make()
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)  # mode 600 from the start
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(value + "\n")
            f.flush()
            os.fsync(f.fileno())
        # Whole or not at all: half a secret after a power cut would stop every later start. A link and not a rename,
        # which would replace the secret another process made meanwhile: that one would run with a secret in no file.
        try:
            os.link(temporary, path)
        except FileExistsError:
            value = _read_line(path)
        except OSError:  # a file system without hard links
            Path(temporary).replace(path)
        Path(temporary).unlink(missing_ok=True)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return value


def _login_settings(environ: Mapping[str, str], data: Path) -> dict[str, Any]:
    """The fields of :class:`Settings` about the login. Called last, because it can write two files."""
    folder = data / "login"

    def kept(name: str, make: Callable[[], str], instead: str) -> str:
        try:
            return _kept(folder / name, make)
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(
                f"{instead} is not set, and login/{name} in STARLIGHTBOX_DATA cannot be read or made"
                f" ({type(exc).__name__}); set {instead}, or make that folder writable for this user"
            ) from None

    names = ("STARLIGHTBOX_PASSWORD", "STARLIGHTBOX_PASSWORD_FILE", "STARLIGHTBOX_PASSWORD_HASH")
    given = [name for name in names if environ.get(name, "").strip()]
    if len(given) > 1:
        raise ConfigError(f"set only one of {' and '.join(given)}")
    source = given[0] if given else None

    secret = environ.get("STARLIGHTBOX_SESSION_SECRET", "").strip()
    if secret:
        _check_secret(secret, "STARLIGHTBOX_SESSION_SECRET")

    password = password_hash = ""
    made = None
    if source == "STARLIGHTBOX_PASSWORD_HASH":
        password_hash = environ[source].strip()
        try:
            argon2id = extract_parameters(password_hash).type is Type.ID
        except InvalidHashError:
            argon2id = False
        if not argon2id:
            raise ConfigError(f"{source} is not an argon2id hash; make one with hash-password")
    else:
        if source == "STARLIGHTBOX_PASSWORD_FILE":
            try:
                password = _read_line(Path(environ[source].strip()))
            except (OSError, UnicodeDecodeError) as exc:
                raise ConfigError(f"{source}: the file cannot be read ({type(exc).__name__})") from None
        elif source:
            password = environ[source]
        else:
            made = folder / "password"
            password = kept(made.name, _make_password, names[0])
        if problem := password_problem(password):
            raise ConfigError(f"the password in {source or 'login/password in STARLIGHTBOX_DATA'} {problem}")

    if not secret:
        secret = kept("session-secret", lambda: secrets.token_hex(32), "STARLIGHTBOX_SESSION_SECRET")
        _check_secret(secret, "login/session-secret in STARLIGHTBOX_DATA")
    # The password is part of the key, so another password ends every session. Not its new hash: the salt in there is
    # different at every start.
    message = b"constellation session\0" + (password or password_hash).encode("utf-8")
    return {
        "user": environ.get("STARLIGHTBOX_USER", "").strip(),
        "password_hash": password_hash or PasswordHasher().hash(password),
        "session_secret": hmac.new(bytes.fromhex(secret), message, hashlib.sha256).digest(),
        "made_password": made,
    }


def _check_secret(secret: str, where: str) -> None:
    if not _SECRET.fullmatch(secret) or len(set(secret.lower())) < MIN_SECRET_DIGITS:
        raise ConfigError(f"{where} is not 32 random bytes in hex; use openssl rand -hex 32")


# ---- all of them ----


def load_settings(environ: Mapping[str, str]) -> Settings:
    """The settings from ``environ``. Raises :class:`ConfigError`. The first start without a password or a session
    secret writes them to the data folder."""

    environ = settings_env(environ)

    def required(name: str) -> str:
        value = environ.get(name, "").strip()
        if not value:
            raise ConfigError(f"{name} is not set")
        return value

    def url(name: str) -> str:
        return checked_url(name, required(name))

    def checked_url(name: str, value: str) -> str:
        try:
            parts = urlsplit(value)
            good = parts.scheme in ("http", "https") and bool(parts.hostname) and not (parts.query or parts.fragment)
        except ValueError:
            good = False
        if not good:
            raise ConfigError(f"{name} is not an http(s) URL")
        return value.rstrip("/")

    def number(name: str, default: int, low: int, high: int) -> int:
        try:
            value = int(environ.get(name, "").strip() or default)
        except ValueError:
            raise ConfigError(f"{name} is not a whole number") from None
        if not low <= value <= high:
            raise ConfigError(f"{name} must be {low} to {high}")
        return value

    # It goes into a header. A character that cannot be in one is a mistake of pasting, such as a curly quote.
    api_key = required("STARLIGHTBOX_IMMICH_API_KEY")
    if not (api_key.isascii() and api_key.isprintable()) or " " in api_key:
        raise ConfigError("STARLIGHTBOX_IMMICH_API_KEY holds a character that no API key has")

    https_url = environ.get("STARLIGHTBOX_HTTPS_URL", "").strip()
    if https_url:
        https_url = checked_url("STARLIGHTBOX_HTTPS_URL", https_url)
        if not https_url.lower().startswith("https://"):
            raise ConfigError("STARLIGHTBOX_HTTPS_URL is not an https URL")

    ml_url = environ.get("STARLIGHTBOX_ML_URL", "").strip()

    try:
        pause = pause_file(environ)
    except PauseFileError as exc:
        raise ConfigError(str(exc)) from None

    try:
        owner = owner_setting(environ)
    except OwnerUnknown as exc:
        raise ConfigError(str(exc)) from None

    proxies = set()
    for part in environ.get("STARLIGHTBOX_TRUSTED_PROXIES", "").split(","):
        if part.strip():
            try:
                proxies.add(ipaddress.ip_address(part.strip()))
            except ValueError:
                raise ConfigError("STARLIGHTBOX_TRUSTED_PROXIES holds something that is not an IP address") from None

    return Settings(
        immich_url=url("STARLIGHTBOX_IMMICH_URL"),
        immich_api_key=api_key,
        immich_public_url=url("IMMICH_PUBLIC_URL"),
        data=Path(environ.get("STARLIGHTBOX_DATA") or "/data"),
        thumb_cache=Path(environ.get("STARLIGHTBOX_THUMB_CACHE") or "/cache/thumbs"),
        thumb_cache_bytes=number("STARLIGHTBOX_THUMB_CACHE_BYTES", 2 * 1024**3, 1, 2**50),
        web=Path(environ.get("STARLIGHTBOX_WEB") or "/app/web"),
        map_file=Path(environ.get("STARLIGHTBOX_MAP") or "/map/constellation-map.pmtiles"),
        trusted_proxies=frozenset(proxies),
        host=environ.get("STARLIGHTBOX_HOST", "").strip() or "127.0.0.1",
        port=number("STARLIGHTBOX_PORT", 2290, 1, 65535),
        database=all(environ.get(name, "").strip() for name in DATABASE_ENV),
        ml_url=checked_url("STARLIGHTBOX_ML_URL", ml_url) if ml_url else None,
        pause_file=pause,
        sources=Path(environ.get("STARLIGHTBOX_SOURCES") or "/sources/sources.json"),
        owner=owner,
        https_url=https_url or None,
        setup_command=environ.get("STARLIGHTBOX_SETUP_COMMAND", "").strip() == "yes",
        **_login_settings(environ, Path(environ.get("STARLIGHTBOX_DATA") or "/data")),
    )

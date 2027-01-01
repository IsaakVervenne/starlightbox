"""The pieces of the login on their own: the cookie's signature, the lock-out, the proxy rule, ``next``, the settings
and the command that hashes a password (docs/specs/api.md §3, §4)."""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import logging
import os
import re
import stat
import warnings
from dataclasses import dataclass
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from constellation_api import cli, config
from constellation_api.auth import (
    AccountSessions,
    Credentials,
    Lockout,
    Sessions,
    client_of,
    device_sessions,
    is_private,
    lockout_key,
    over_https,
    safe_next,
    same_origin,
)
from constellation_api.config import ConfigError, load_settings
from starlette.requests import HTTPConnection

DAY = 24 * 3600


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_a_session_is_valid_for_30_days_and_renewed_after_one() -> None:
    clock = Clock()
    sessions = Sessions(b"s" * 32, clock)
    token = sessions.issue()
    first = sessions.check(token)
    assert first is not None and sessions.renewal(first) is None

    clock.now += DAY + 1
    renewed = sessions.renewal(sessions.check(token))
    assert sessions.check(renewed).id == first.id  # the same session, a fresh date
    assert sessions.check(renewed).issued > first.issued

    clock.now += 29 * DAY
    assert sessions.check(token) is None
    assert sessions.check(renewed) is not None


def test_a_session_from_the_future_is_refused() -> None:
    clock = Clock()
    sessions = Sessions(b"s" * 32, clock)
    token = sessions.issue()
    clock.now -= 59
    assert sessions.check(token) is not None
    clock.now -= 10
    assert sessions.check(token) is None


def test_every_changed_character_breaks_a_session() -> None:
    sessions = Sessions(b"s" * 32, Clock())
    token = sessions.issue()
    for i, char in enumerate(token):
        for other in "Az-.":
            if other != char:
                assert sessions.check(token[:i] + other + token[i + 1 :]) is None, i


def test_a_session_signed_with_another_secret_or_not_at_all_is_refused() -> None:
    clock = Clock()
    sessions = Sessions(b"s" * 32, clock)
    token = sessions.issue()
    payload = token.split(".")[0]
    empty = base64.urlsafe_b64encode(bytes(32)).decode().rstrip("=")
    for bad in (
        None,
        "",
        ".",
        payload,
        f"{payload}.",
        f"{payload}.{empty}",
        f"{token}\n",
        Sessions(b"t" * 32, clock).issue(),
    ):
        assert sessions.check(bad) is None


def test_a_session_remembers_that_its_cookie_is_secure() -> None:
    clock = Clock()
    sessions = Sessions(b"s" * 32, clock)
    plain, secure = sessions.check(sessions.issue()), sessions.check(sessions.issue(secure=True))
    assert (plain.secure, secure.secure) == (False, True)
    assert plain.issued == secure.issued == int(clock.now)  # the flag does not leak into the time
    clock.now += DAY + 1
    assert sessions.check(sessions.renewal(secure, secure=True)).secure


@dataclass
class Shown:
    """What the app knows of the account that is shown."""

    confirmed: str | None = None
    first: str | None = None

    def becomes(self, account: str | None) -> None:
        self.confirmed = account
        self.first = self.first or account


def test_a_session_ends_when_another_account_is_shown() -> None:
    clock, shown = Clock(), Shown()
    shown.becomes("one")
    sessions = AccountSessions(b"s" * 32, clock, shown, "a key")
    token = sessions.issue(secure=True)
    session = sessions.check(token)
    assert session is not None and session.secure and sessions.renewal(session) is None
    shown.becomes("two")
    assert sessions.check(token) is None
    shown.becomes("one")
    assert sessions.check(token) is not None
    # A restart, and a day later a renewal for the same account.
    again = AccountSessions(b"s" * 32, clock, Shown("one", "one"), "a key")
    clock.now += 2 * DAY
    fresh = again.renewal(again.check(token))
    assert fresh is not None and again.check(fresh).id == session.id
    assert AccountSessions(b"s" * 32, clock, Shown("two", "two"), "a key").check(fresh) is None
    assert "one" not in base64.urlsafe_b64decode(token.partition(".")[0] + "==").decode("latin-1")


def test_a_session_while_nobody_knows_the_account() -> None:
    clock = Clock()
    before = AccountSessions(b"s" * 32, clock, Shown("one", "one"), "a key").issue()
    shown = Shown()
    sessions = AccountSessions(b"s" * 32, clock, shown, "a key")
    assert sessions.check(before) is not None  # the same key, so the same account
    assert AccountSessions(b"s" * 32, clock, Shown(), "another key").check(before) is None
    waiting = sessions.issue()
    assert sessions.check(waiting) is not None
    shown.becomes("one")
    session = sessions.check(waiting)
    renewed = sessions.renewal(session)  # at once, for the first account
    assert renewed is not None and sessions.renewal(sessions.check(renewed)) is None
    shown.becomes("two")
    for token in (before, waiting, renewed):
        assert sessions.check(token) is None
    # It does not outlive the process either: nobody can tell which account it waited for.
    assert AccountSessions(b"s" * 32, clock, Shown("one", "one"), "a key").check(waiting) is None


def test_another_key_of_the_same_account_renews_the_session_at_once() -> None:
    clock = Clock()
    token = AccountSessions(b"s" * 32, clock, Shown("one", "one"), "a key").issue()
    sessions = AccountSessions(b"s" * 32, clock, Shown("one", "one"), "another key")
    fresh = sessions.renewal(sessions.check(token))
    assert fresh is not None
    assert AccountSessions(b"s" * 32, clock, Shown(), "another key").check(fresh) is not None


def test_a_session_from_before_the_account_was_in_it_ends() -> None:
    clock = Clock()
    raw = int(clock.now).to_bytes(8, "big") + b"0123456789abcdef"  # written out: that version's format
    payload = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    signature = hmac.new(b"s" * 32, payload.encode(), hashlib.sha256).digest()
    token = f"{payload}.{base64.urlsafe_b64encode(signature).decode().rstrip('=')}"
    assert Sessions(b"s" * 32, clock).check(token) is not None  # still the form of a device's cookie
    for shown in (Shown(), Shown("one", "one")):
        assert AccountSessions(b"s" * 32, clock, shown, "a key").check(token) is None


def test_a_device_is_not_a_session_and_lasts_a_year() -> None:
    clock = Clock()
    secret = b"s" * 32
    devices, sessions = device_sessions(secret, clock), Sessions(secret, clock)
    device = devices.issue()
    assert sessions.check(device) is None and devices.check(sessions.issue()) is None
    clock.now += 364 * DAY
    assert devices.check(device) is not None
    clock.now += 2 * DAY
    assert devices.check(device) is None


def test_wrong_tries_wait_longer_and_longer_but_never_over_a_minute() -> None:
    clock = Clock(0)
    lockout = Lockout(clock)
    waits = []
    for _ in range(12):
        assert lockout.wait("a") == 0
        lockout.failed("a")
        waits.append(lockout.wait("a"))
        clock.now += waits[-1]
    assert waits == [0, 0, 0, 0, 5, 10, 20, 40, 60, 60, 60, 60]
    lockout.failed("a")
    clock.now += 59.5
    assert (lockout.wait("a"), lockout.wait("b")) == (1, 0)
    lockout.clear("a")
    assert lockout.wait("a") == 0
    for _ in range(3000):  # a very long attack
        lockout.failed("a")
    assert lockout.wait("a") == 60


@pytest.mark.parametrize("burst", range(1, 13))
def test_the_tries_a_day_are_what_the_spec_says(burst: int) -> None:
    """The fastest way through the rule: ``burst`` tries as soon as each is allowed, then waiting until it forgets."""
    clock = Clock(0)
    lockout = Lockout(clock)
    tries = 0
    while clock.now < DAY:
        for _ in range(burst):
            clock.now += lockout.wait("a")
            tries += clock.now < DAY
            lockout.failed("a")
        clock.now += 600
    without_a_pause = 0
    clock.now = 0
    lockout.clear("a")
    while clock.now < DAY:
        without_a_pause += 1
        lockout.failed("a")
        clock.now += lockout.wait("a")
    assert without_a_pause == 1447
    assert tries < without_a_pause


def test_lockout_forgets_addresses_that_stopped_trying() -> None:
    clock = Clock(0)
    lockout = Lockout(clock)
    for i in range(50):
        lockout.failed(f"192.0.2.{i}")
    clock.now = 601
    lockout.failed("b")
    assert list(lockout._failures) == ["b"]


def test_an_ipv6_network_counts_as_one() -> None:
    assert lockout_key("2001:db8:1:2::1") == lockout_key("2001:db8:1:2:ffff::9") != lockout_key("2001:db8:1:3::1")
    assert lockout_key("fe80::1%eth0") == "fe80::/64"
    assert [lockout_key(ip) for ip in ("192.0.2.1", "testclient", "")] == ["192.0.2.1", "testclient", ""]


def _connection(peer: str, *headers: tuple[str, str]) -> HTTPConnection:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers]
    return HTTPConnection({"type": "http", "client": (peer, 1), "headers": raw})


def test_forwarded_headers_count_only_from_a_trusted_peer() -> None:
    trusted = load_trusted("198.51.100.2")
    headers = (("X-Forwarded-For", "192.0.2.1, 203.0.113.9"), ("X-Forwarded-Proto", "https"))

    def seen(peer: str, *h: tuple[str, str]) -> tuple[str, bool]:
        c = client_of(_connection(peer, *h), trusted)
        return c.ip, c.https

    assert seen("198.51.100.2", *headers) == ("203.0.113.9", True)  # the right-most entry: the one the proxy added
    assert seen("::ffff:198.51.100.2", *headers) == ("203.0.113.9", True)
    assert seen("198.51.100.3", *headers) == ("198.51.100.3", False)
    assert seen("127.0.0.1", *headers) == ("127.0.0.1", False)
    assert seen("198.51.100.2") == ("198.51.100.2", False)
    assert seen("198.51.100.2", ("X-Forwarded-For", "192.0.2.1, nonsense")) == ("198.51.100.2", False)
    two = (("X-Forwarded-For", "192.0.2.1"), ("X-Forwarded-For", "203.0.113.9"), ("X-Forwarded-Proto", "https, http"))
    assert seen("198.51.100.2", *two) == ("203.0.113.9", False)


# What nginx 1.29.8, Caddy 2.11.9 and Traefik 3.8.3 sent on for one login over HTTPS with an echo server behind them
# (made-up names; the browser's part is Origin and Sec-Fetch-*).
_BROWSER = {
    "Origin": "https://photos.example",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "navigate",
    "Content-Type": "application/x-www-form-urlencoded",
}
PROXIES = {
    # `proxy_pass http://app:2290;` and nothing else: nginx then sends its own name for the server as Host.
    "nginx, Host rewritten": {"Host": "app:2290", **_BROWSER},
    "nginx, the usual headers": {
        "Host": "photos.example",
        "X-Real-IP": "198.51.100.1",
        "X-Forwarded-For": "198.51.100.1",
        "X-Forwarded-Proto": "https",
        **_BROWSER,
    },
    "caddy": {
        "Host": "photos.example",
        **_BROWSER,
        "Via": "1.1 Caddy",
        "X-Forwarded-For": "198.51.100.1",
        "X-Forwarded-Host": "photos.example",
        "X-Forwarded-Proto": "https",
        "Accept-Encoding": "gzip",
    },
    "traefik": {
        "Host": "photos.example",
        **_BROWSER,
        "X-Forwarded-For": "198.51.100.1",
        "X-Forwarded-Host": "photos.example",
        "X-Forwarded-Port": "443",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Server": "proxy.example",
        "X-Real-Ip": "198.51.100.1",
        "Accept-Encoding": "gzip",
    },
}


@pytest.mark.parametrize("headers", PROXIES.values(), ids=PROXIES)
def test_a_login_through_a_proxy_that_nobody_configured(headers: dict[str, str]) -> None:
    request = _connection("198.51.100.5", *headers.items())
    client = client_of(request, frozenset())
    assert (client.ip, client.https) == ("198.51.100.5", False)  # nothing forwarded is believed
    assert same_origin(request) and over_https(request, client) and is_private(request, client)
    # The visit before it: a browser sends no Origin with a GET.
    visit = {k: v for k, v in headers.items() if k != "Origin"} | {"Sec-Fetch-Site": "none"}
    assert is_private(_connection("198.51.100.5", *visit.items()), client)
    # Through the same proxy, a page of somebody else.
    for site in ("cross-site", "same-site", "none", "", "same-origin, cross-site"):
        assert not same_origin(_connection("198.51.100.5", *(headers | {"Sec-Fetch-Site": site}).items())), site


@pytest.mark.parametrize(
    ("headers", "allowed"),
    [
        ([], True),  # curl
        ([("Origin", "http://photos.example:2290")], True),
        ([("Origin", "https://PHOTOS.example:2290")], True),  # an older browser behind a proxy that ends HTTPS
        ([("Origin", "http://photos.example")], False),  # another port is another app
        ([("Origin", "http://evil.example")], False),
        ([("Origin", "http://photos.example:2290.evil.example")], False),
        ([("Origin", "http://evil.example@photos.example:2290")], False),
        ([("Origin", "null")], False),
        ([("Origin", "")], False),
        ([("Origin", "app://photos.example:2290")], False),
        ([("Origin", "http://photos.example:2290"), ("Origin", "http://evil.example")], False),
        ([("Origin", "http://evil.example"), ("X-Forwarded-Host", "evil.example")], False),
        # The browser's verdict wins over a name that fits: a page on http:// that posts to https://.
        ([("Origin", "http://photos.example:2290"), ("Sec-Fetch-Site", "cross-site")], False),
        ([("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Site", "cross-site")], False),
        ([("Sec-Fetch-Site", "cross-site")], False),
    ],
)
def test_the_origin_check(headers: list[tuple[str, str]], allowed: bool) -> None:
    assert same_origin(_connection("192.0.2.7", ("Host", "photos.example:2290"), *headers)) is allowed


def load_trusted(text: str) -> frozenset:
    import ipaddress

    return frozenset(ipaddress.ip_address(part) for part in text.split(","))


@pytest.mark.parametrize(
    ("target", "result"),
    [
        ("/", "/"),
        ("/?form=map&dims=2", "/?form=map&dims=2"),
        (None, "/"),
        ("", "/"),
        ("https://evil.example/", "/"),
        ("//evil.example/", "/"),
        ("/\\evil.example/", "/"),
        ("/\t/evil.example", "/"),
        ("/a\r\nSet-Cookie: x=y", "/"),
        ("/" + "a" * 511, "/" + "a" * 511),
        ("/" + "a" * 512, "/"),
    ],
)
def test_next_never_leaves_the_site(target: str | None, result: str) -> None:
    assert safe_next(target) == result


# ---- settings ----


def test_the_settings_need_no_database(environ: dict[str, str]) -> None:
    settings = load_settings(environ)  # nothing about Postgres in there
    assert settings.immich_public_url == "http://192.0.2.10:2283"  # without the trailing slash
    assert settings.thumb_cache_bytes == 2 * 1024**3
    assert settings.setup_command is False  # only the one container has it
    assert load_settings({**environ, "STARLIGHTBOX_SETUP_COMMAND": "yes"}).setup_command is True
    assert (
        load_settings({**environ, "STARLIGHTBOX_HTTPS_URL": "https://photos.example//"}).https_url
        == "https://photos.example"
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("STARLIGHTBOX_PASSWORD_HASH", "hunter2-in-plain-text"),
        ("STARLIGHTBOX_PASSWORD_HASH", "$argon2i$v=19$m=8,t=1,p=1$c29tZXNhbHQ$c29tZWhhc2hzb21laGFzaA"),
        ("STARLIGHTBOX_SESSION_SECRET", "3f9a1c" * 10),  # hex, but less than 32 bytes
        ("STARLIGHTBOX_SESSION_SECRET", "replace-this-with-the-output-of-openssl-rand-hex-32-before-you-start"),
        ("STARLIGHTBOX_SESSION_SECRET", "0" * 64),
        ("STARLIGHTBOX_IMMICH_API_KEY", ""),
        ("STARLIGHTBOX_IMMICH_URL", "immich-of-mine:2283"),
        ("IMMICH_PUBLIC_URL", "javascript:alert(1)"),
        ("STARLIGHTBOX_TRUSTED_PROXIES", "198.51.100.0/24"),
        ("STARLIGHTBOX_THUMB_CACHE_BYTES", "lots-of-bytes"),
        ("STARLIGHTBOX_HTTPS_URL", "http://photos.example"),
        ("STARLIGHTBOX_HTTPS_URL", "photos.example"),
    ],
)
def test_a_bad_setting_is_refused_by_name_and_never_shown(environ: dict[str, str], name: str, value: str) -> None:
    with pytest.raises(ConfigError) as error:
        load_settings({**environ, name: value})
    assert name in str(error.value)
    assert not value or value not in str(error.value)


def test_the_settings_do_not_print_their_secrets(environ: dict[str, str]) -> None:
    text = repr(load_settings(environ))
    for name in ("STARLIGHTBOX_PASSWORD_HASH", "STARLIGHTBOX_SESSION_SECRET", "STARLIGHTBOX_IMMICH_API_KEY"):
        assert environ[name] not in text


# ---- the login's settings ----

OWN = "a pass-phrase of my own"


@pytest.fixture
def bare(environ: dict[str, str]) -> dict[str, str]:
    """The settings of somebody who configured nothing about the login."""
    names = ("USER", "PASSWORD_HASH", "SESSION_SECRET")
    return {k: v for k, v in environ.items() if k not in {f"STARLIGHTBOX_{n}" for n in names}}


def _login_folder(environ: dict[str, str]) -> Path:
    return Path(environ["STARLIGHTBOX_DATA"]) / "login"


def test_the_api_env_of_an_older_version_works_as_before_and_writes_nothing(environ) -> None:
    data = Path(environ["STARLIGHTBOX_DATA"])
    before = sorted(data.rglob("*"))
    settings = load_settings(environ)
    assert (settings.user, settings.password_hash) == (
        environ["STARLIGHTBOX_USER"],
        environ["STARLIGHTBOX_PASSWORD_HASH"],
    )
    assert settings.made_password is None
    assert sorted(data.rglob("*")) == before


def test_without_settings_a_password_and_a_secret_are_made_once(bare) -> None:
    first = load_settings(bare)
    folder = _login_folder(bare)
    password = (folder / "password").read_text().strip()
    assert first.made_password == folder / "password" and first.user == ""
    assert re.fullmatch(r"[a-z2-9]{5}(-[a-z2-9]{5}){3}", password)
    assert Credentials(first.user, first.password_hash).check("", password)
    assert password not in repr(first)
    assert {p.name: stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()} == {
        "password": 0o600,
        "session-secret": 0o600,
    }
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    # The next start: the same password and the same sessions, although the hash has a new salt.
    second = load_settings(bare)
    assert (folder / "password").read_text().strip() == password
    assert second.session_secret == first.session_secret and second.password_hash != first.password_hash


def test_two_starts_at_once_agree_on_the_secrets(bare, monkeypatch) -> None:
    folder = _login_folder(bare)
    make = config._make_password

    def while_another_process_is_faster() -> str:
        (folder / "password").write_text(f"{OWN}\n")
        return make()

    monkeypatch.setattr(config, "_make_password", while_another_process_is_faster)
    settings = load_settings(bare)
    # The log points to that file, so what is in it must open the app.
    assert (folder / "password").read_text() == f"{OWN}\n"
    assert Credentials("", settings.password_hash).check("", OWN)
    assert sorted(p.name for p in folder.iterdir()) == ["password", "session-secret"]


def test_the_secrets_are_kept_where_hard_links_do_not_exist(bare, monkeypatch) -> None:
    def no_links(*_: object) -> None:
        raise PermissionError

    monkeypatch.setattr(os, "link", no_links)
    old_umask = os.umask(0)
    try:
        first = load_settings(bare)
    finally:
        os.umask(old_umask)
    folder = _login_folder(bare)
    assert {p.name: stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()} == {
        "password": 0o600,
        "session-secret": 0o600,
    }
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert load_settings(bare).session_secret == first.session_secret


def test_every_installation_makes_its_own(bare, tmp_path) -> None:
    seen = set()
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        environ = {**bare, "STARLIGHTBOX_DATA": str(tmp_path / name)}
        load_settings(environ)
        seen |= {p.read_text() for p in _login_folder(environ).iterdir()}
    assert len(seen) == 4


def test_the_password_itself_as_a_setting_or_in_a_file(bare, tmp_path) -> None:
    file = tmp_path / "secret"
    for content in (OWN, f"{OWN}\n", f"{OWN}\r\n", f"\ufeff{OWN}"):
        file.write_bytes(content.encode())
        settings = load_settings({**bare, "STARLIGHTBOX_PASSWORD_FILE": str(file)})
        assert Credentials("", settings.password_hash).check("", OWN), repr(content)
    direct = load_settings({**bare, "STARLIGHTBOX_PASSWORD": OWN})
    assert Credentials("", direct.password_hash).check("anything", OWN)
    assert not Credentials("", direct.password_hash).check("", OWN + " ")
    assert direct.session_secret == settings.session_secret  # the same password, so nobody has to sign in again
    assert direct.made_password is None and not (_login_folder(bare) / "password").exists()
    assert OWN not in repr(direct)


def test_another_password_ends_every_session(environ, bare) -> None:
    clock = Clock()
    other_hash = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash("x")
    for base, changed in (
        ({**bare, "STARLIGHTBOX_PASSWORD": OWN}, {"STARLIGHTBOX_PASSWORD": f"{OWN}!"}),
        (environ, {"STARLIGHTBOX_PASSWORD_HASH": other_hash}),
    ):
        before, after = load_settings(base), load_settings({**base, **changed})
        token = Sessions(before.session_secret, clock).issue()
        assert Sessions(after.session_secret, clock).check(token) is None


@pytest.mark.parametrize(
    "value", ["eleven-char", "x" * 129, "two lines\nof text", "tab\tin the password", "\udc80" * 12]
)
def test_a_password_that_cannot_be_used_is_refused_and_never_shown(bare, tmp_path, value) -> None:
    file = tmp_path / "secret"
    file.write_bytes(value.encode("utf-8", "surrogateescape"))
    folder = _login_folder(bare)
    folder.mkdir()
    for name, setting in (("STARLIGHTBOX_PASSWORD", value), ("STARLIGHTBOX_PASSWORD_FILE", str(file)), (None, "")):
        if name is None:
            (folder / "password").write_bytes(file.read_bytes())  # somebody chose another one in there
        with pytest.raises(ConfigError) as error:
            load_settings({**bare, **({name: setting} if name else {})})
        assert (name or "STARLIGHTBOX_DATA") in str(error.value)
        assert value not in str(error.value)
        # Nor in the traceback, which would print the error this one came from.
        assert error.value.__context__ is None or error.value.__suppress_context__


def test_a_password_file_that_is_not_there_and_two_passwords_at_once(bare, environ, tmp_path) -> None:
    for path in (tmp_path / "nothing", tmp_path):
        with pytest.raises(ConfigError, match="STARLIGHTBOX_PASSWORD_FILE"):
            load_settings({**bare, "STARLIGHTBOX_PASSWORD_FILE": str(path)})
    with pytest.raises(ConfigError, match="only one of STARLIGHTBOX_PASSWORD and STARLIGHTBOX_PASSWORD_HASH"):
        load_settings({**environ, "STARLIGHTBOX_PASSWORD": OWN})
    assert not _login_folder(bare).exists()


def test_a_data_folder_that_cannot_keep_the_secrets_stops_the_start(bare, tmp_path) -> None:
    (tmp_path / "file").write_text("")
    for data in (tmp_path / "not-mounted", tmp_path / "file"):
        with pytest.raises(ConfigError, match="STARLIGHTBOX_PASSWORD is not set"):
            load_settings({**bare, "STARLIGHTBOX_DATA": str(data)})
        with pytest.raises(ConfigError, match="STARLIGHTBOX_SESSION_SECRET is not set"):
            load_settings({**bare, "STARLIGHTBOX_DATA": str(data), "STARLIGHTBOX_PASSWORD": OWN})
    assert not (tmp_path / "not-mounted").exists()


def test_a_damaged_session_secret_is_not_used(bare) -> None:
    folder = _login_folder(bare)
    folder.mkdir()
    (folder / "session-secret").write_text("")
    with pytest.raises(ConfigError, match="login/session-secret"):
        load_settings({**bare, "STARLIGHTBOX_PASSWORD": OWN})


def test_nothing_is_written_when_another_setting_is_wrong(bare) -> None:
    with pytest.raises(ConfigError):
        load_settings({**bare, "STARLIGHTBOX_IMMICH_API_KEY": ""})
    assert not _login_folder(bare).exists()


# ---- the command ----


def _type(monkeypatch: pytest.MonkeyPatch, *typed: str) -> None:
    answers = iter(typed)
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: next(answers))


def test_hash_password_prints_only_a_hash_that_fits(monkeypatch, capsys, environ) -> None:
    _type(monkeypatch, "s3cret phrase", "s3cret phrase")
    assert cli.main(["hash-password"]) == 0
    out, err = capsys.readouterr()
    assert "s3cret" not in out + err
    assert PasswordHasher().verify(out.strip(), "s3cret phrase")
    load_settings({**environ, "STARLIGHTBOX_PASSWORD_HASH": out.strip()})


def test_hash_password_refuses_a_typo_and_a_visible_prompt(monkeypatch, capsys) -> None:
    _type(monkeypatch, "s3cret phrase", "s3cret phrasr")
    assert cli.main(["hash-password"]) == 2

    def visible(_prompt: str) -> str:
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
        return "s3cret phrase"

    monkeypatch.setattr(getpass, "getpass", visible)
    assert cli.main(["hash-password"]) == 2
    out, err = capsys.readouterr()
    assert out == "" and "s3cret" not in err


def test_hash_password_refuses_a_short_one(monkeypatch, capsys) -> None:
    _type(monkeypatch, "eleven-char", "eleven-char")
    assert cli.main(["hash-password"]) == 2
    out, err = capsys.readouterr()
    assert out == "" and "12 to 128 characters" in err and "eleven" not in err


def test_serve_says_where_the_password_is_and_forgets_the_one_it_was_given(monkeypatch, caplog, bare, environ) -> None:
    import uvicorn

    seen = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **_: seen.append(dict(os.environ)))
    caplog.set_level(logging.DEBUG)
    for name in environ:
        monkeypatch.delenv(name, raising=False)
    for name, value in bare.items():
        monkeypatch.setenv(name, value)
    assert cli.main(["serve"]) == 0
    path = _login_folder(bare) / "password"
    assert str(path) in caplog.text
    assert path.read_text().strip() not in caplog.text
    assert (path.parent / "session-secret").read_text().strip() not in caplog.text

    caplog.clear()
    monkeypatch.setenv("STARLIGHTBOX_PASSWORD", OWN)
    assert cli.main(["serve"]) == 0
    assert "STARLIGHTBOX_PASSWORD" not in seen[1]  # what a child process would get
    assert OWN not in caplog.text and str(path) not in caplog.text


def test_serve_leaves_the_proxy_rule_and_the_access_log_to_the_app(monkeypatch, environ) -> None:
    import uvicorn

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: calls.append(options))
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    assert cli.main(["serve"]) == 0
    assert (calls[0]["proxy_headers"], calls[0]["access_log"]) == (False, False)
    assert (calls[0]["host"], calls[0]["port"]) == ("127.0.0.1", 2290)

    monkeypatch.setenv("STARLIGHTBOX_SESSION_SECRET", "short")
    assert cli.main(["serve"]) == 2
    assert len(calls) == 1


@pytest.mark.parametrize("key", ["\u201cpasted-with-quotes\u201d", "k\u00e9y", "two words", "a\tkey", "line\nbreak"])
def test_a_key_that_cannot_be_in_a_header_is_a_configuration_error(environ, key: str) -> None:
    with pytest.raises(ConfigError, match="STARLIGHTBOX_IMMICH_API_KEY holds a character") as info:
        load_settings({**environ, "STARLIGHTBOX_IMMICH_API_KEY": key})
    assert key not in str(info.value)

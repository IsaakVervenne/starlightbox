"""Who may come in (docs/specs/api.md §3 and §4, ADR 0009): the signed cookies, the password check, the lock-out, the
origin check and the rule for whose ``X-Forwarded-*`` headers count. No web framework here, and every clock is passed
in, so the tests can move time.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import math
import re
import secrets
import struct
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from typing import Protocol

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from starlette.requests import HTTPConnection

from constellation_api.config import IPAddress

COOKIE = "constellation_session"
SESSION_SECONDS = 30 * 24 * 3600
RENEW_SECONDS = 24 * 3600
CLOCK_SKEW = 60

#: The browser that signed in here before (api.md §3.4). It opens nothing: it only gives that browser its own count of
#: wrong tries, so a stranger behind the same proxy cannot lock it out.
DEVICE_COOKIE = "constellation_device"
DEVICE_SECONDS = 365 * 24 * 3600

WAIT_FROM = 5  # the first wrong try that costs a wait
FIRST_WAIT = 5.0
MAX_WAIT = 60.0
FORGET_SECONDS = 600.0

_PAYLOAD = struct.Struct(">Q16s")  # issue time with _SECURE in its top bit, session id
#: Set in the issue time of a session whose cookie is ``Secure``. A cookie from before this flag has it off, and so do
#: all plain ones: the times themselves stay below 2^63 for ever.
_SECURE = 1 << 63
#: What an :class:`AccountSessions` token holds after that: a tag of the account and one of the API key.
_TAG_BYTES = 8
#: The payload and 32 signature bytes in base64url without padding.
_TOKEN = re.compile(r"([A-Za-z0-9_-]{32,54})\.([A-Za-z0-9_-]{43})")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class Session:
    issued: int
    id: bytes
    #: The cookie was set over HTTPS, so every renewal is ``Secure`` too.
    secure: bool = False
    #: The two tags of :class:`AccountSessions`; empty in a cookie that has none.
    tags: bytes = b""
    #: The tags are no longer those a new session gets, so the cookie is renewed at once.
    old_tags: bool = False


class Sessions:
    """Makes and checks a signed cookie's value. Stateless: the signature is the whole proof (api.md §3.1)."""

    def __init__(self, secret: bytes, now: Callable[[], float] = time.time, *, seconds: int = SESSION_SECONDS) -> None:
        self._secret = secret
        self._now = now
        self._seconds = seconds

    @staticmethod
    def _sign(secret: bytes, payload: str) -> str:
        return _b64(hmac.new(secret, payload.encode("ascii"), hashlib.sha256).digest())

    def issue(self, session_id: bytes | None = None, *, secure: bool = False, tags: bytes = b"") -> str:
        time_and_flag = int(self._now()) | (_SECURE if secure else 0)
        payload = _b64(_PAYLOAD.pack(time_and_flag, session_id or secrets.token_bytes(16)) + tags)
        return f"{payload}.{self._sign(self._secret, payload)}"

    def check(self, token: str | None) -> Session | None:
        """The session of a valid token, or None."""
        match = _TOKEN.fullmatch(token or "")
        if not match:
            return None
        # The signature first: nothing in the payload is read before it is known to be ours.
        if not hmac.compare_digest(self._sign(self._secret, match[1]), match[2]):
            return None
        payload = base64.urlsafe_b64decode(match[1] + "=" * (-len(match[1]) % 4))
        time_and_flag, session_id = _PAYLOAD.unpack_from(payload)
        issued = time_and_flag & ~_SECURE
        if not -CLOCK_SKEW <= self._now() - issued <= self._seconds:
            return None
        return Session(issued, session_id, bool(time_and_flag & _SECURE), payload[_PAYLOAD.size :])

    def renewal(self, session: Session, *, secure: bool = False) -> str | None:
        """A fresh token for the same session once it is over a day old, so a session ends after 30 days unused; at
        once when its tags are old."""
        if not session.old_tags and self._now() - session.issued <= RENEW_SECONDS:
            return None
        return self.issue(session.id, secure=secure, tags=session.tags)


class ShownAccount(Protocol):
    """What :class:`constellation_api.store.Account` knows: the account that is shown now, None while nobody can tell,
    and the first one since the start."""

    @property
    def confirmed(self) -> str | None: ...
    @property
    def first(self) -> str | None: ...


class AccountSessions(Sessions):
    """The sessions of :data:`COOKIE`. Each belongs to the Immich account that was shown when it began, and ends when
    another one is (api.md §3.1).

    While nobody can tell which account that is, there is nothing to show, and the API key stands in for it: a session
    made with the same key goes on. A session that began in such a time gets a tag of this process alone. It becomes one
    of the first account this process shows, and of no other.
    """

    def __init__(self, secret: bytes, now: Callable[[], float], account: ShownAccount, api_key: str) -> None:
        super().__init__(secret, now)
        self._account = account
        self._key = self._tag(b"key", api_key)
        self._waiting = secrets.token_bytes(_TAG_BYTES)

    def _tag(self, kind: bytes, text: str) -> bytes:
        # What the signature covers is base64url, so a tag can never be one of those.
        return hmac.new(self._secret, kind + b"\0" + text.encode("utf-8"), hashlib.sha256).digest()[:_TAG_BYTES]

    def issue(self, session_id: bytes | None = None, *, secure: bool = False, tags: bytes = b"") -> str:
        shown = self._account.confirmed
        new = self._waiting if shown is None else self._tag(b"account", shown)
        return super().issue(session_id, secure=secure, tags=tags or new + self._key)

    def check(self, token: str | None) -> Session | None:
        session = super().check(token)
        if session is None or len(session.tags) != 2 * _TAG_BYTES:  # a cookie from before the tags says no account
            return None
        account, key = session.tags[:_TAG_BYTES], session.tags[_TAG_BYTES:]
        shown = self._account.confirmed
        if shown is None:
            return session if key == self._key else None
        wanted = self._tag(b"account", shown)
        if account != wanted and not (account == self._waiting and shown == self._account.first):
            return None
        tags = wanted + self._key
        return replace(session, tags=tags, old_tags=tags != session.tags)


def device_sessions(secret: bytes, now: Callable[[], float] = time.time) -> Sessions:
    """The signer of :data:`DEVICE_COOKIE`. Its own key, so a device's value is never a session."""
    return Sessions(hmac.new(secret, b"device", hashlib.sha256).digest(), now, seconds=DEVICE_SECONDS)


def cookie_header(
    value: str, *, secure: bool, max_age: int = SESSION_SECONDS, name: str = COOKIE, path: str = "/"
) -> str:
    """The ``Set-Cookie`` value; an empty ``value`` with ``max_age=0`` clears the cookie."""
    header = f"{name}={value}; Path={path}; Max-Age={max_age}; HttpOnly; SameSite=Lax"
    return f"{header}; Secure" if secure else header


class Credentials:
    """The one password, and the user name when there is one (an empty ``user``: whatever was typed there is fine)."""

    def __init__(self, user: str, password_hash: str) -> None:
        self._user = user.encode("utf-8")
        self._hash = password_hash
        self._hasher = PasswordHasher()

    def check(self, user: str, password: str) -> bool:
        """Slow on purpose (argon2). The password is verified also for a wrong user name, so timing tells nothing."""
        right_user = not self._user or hmac.compare_digest(user.encode("utf-8"), self._user)
        try:
            self._hasher.verify(self._hash, password)
        except VerificationError:
            return False
        return right_user


class Lockout:
    """Wrong tries make the next one wait (api.md §3.4): from the 5th on 5, 10, 20, 40 and then 60 seconds, counted from
    the last wrong try. 10 minutes without one, or a right password, and the count starts again."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._failures: dict[str, tuple[int, float]] = {}  # who -> wrong tries, time of the last

    def wait(self, who: str) -> int:
        """Whole seconds until ``who`` may try again; 0 when it may now."""
        count, last = self._failures.get(who, (0, 0.0))
        if count < WAIT_FROM:
            return 0
        # The exponent stops growing long after the longest wait is reached, so the number stays small.
        delay = min(MAX_WAIT, FIRST_WAIT * 2 ** min(count - WAIT_FROM, 10))
        return max(0, math.ceil(last + delay - self._clock()))

    def failed(self, who: str) -> None:
        now = self._clock()
        # Whoever stopped trying goes, so the table cannot grow without end and an old mistake is not held against you.
        self._failures = {k: v for k, v in self._failures.items() if now - v[1] < FORGET_SECONDS}
        self._failures[who] = (self._failures.get(who, (0, 0.0))[0] + 1, now)

    def clear(self, who: str) -> None:
        self._failures.pop(who, None)


def lockout_key(ip: str) -> str:
    """The address whose wrong tries count together: an IPv6 address counts as its /64, because one device can take any
    address in there."""
    address = _address(ip)
    if isinstance(address, ipaddress.IPv6Address):
        return str(ipaddress.ip_network((address, 64), strict=False))
    return ip


def _address(text: str) -> IPAddress | None:
    try:
        ip = ipaddress.ip_address(text.strip())
    except ValueError:
        return None
    # A dual-stack socket shows an IPv4 peer as ::ffff:a.b.c.d; it is the same address.
    return getattr(ip, "ipv4_mapped", None) or ip


@dataclass(frozen=True)
class Client:
    """Where a request came from, after the trusted-proxy rule."""

    ip: str
    https: bool


def client_of(request: HTTPConnection, trusted: Collection[IPAddress]) -> Client:
    """api.md §4: ``X-Forwarded-*`` counts only when the TCP peer is exactly one of ``trusted``. The one place that
    decides whom to believe; uvicorn's own proxy handling is off."""
    peer_text = request.client.host if request.client else ""
    peer = _address(peer_text)
    if peer is None or peer not in trusted:
        return Client(str(peer or peer_text), False)
    # The right-most entry is the one the proxy added; the client wrote whatever is left of it.
    last = ",".join(request.headers.getlist("x-forwarded-for")).rpartition(",")[2]
    https = request.headers.getlist("x-forwarded-proto") == ["https"]
    return Client(str(_address(last) or peer), https)


def same_origin(request: HTTPConnection) -> bool:
    """api.md §3.5: whether a request that changes something comes from this app's own page. It needs no setting behind
    a proxy, because no answer here depends on the scheme or on a forwarded header."""
    sites = request.headers.getlist("sec-fetch-site")
    if sites:
        # The browser's own verdict, which a page cannot write. It compared the addresses as it knows them, so a proxy
        # may rewrite Host. Browsers send it to https and localhost only.
        return sites == ["same-origin"]
    origins = request.headers.getlist("origin")
    if not origins:
        return True  # not a browser's cross-site POST: those always have an Origin
    match = re.fullmatch(r"https?://([^/?#@\s]+)", origins[0], re.IGNORECASE)
    return len(origins) == 1 and match is not None and match[1].lower() == request.headers.get("host", "").lower()


def over_https(request: HTTPConnection, client: Client) -> bool:
    """Whether the browser came over HTTPS, for the ``Secure`` flag: a trusted proxy says so, or the browser itself in
    ``Origin``. Whoever makes that header up only loses their own cookie. Ask after :func:`same_origin`."""
    return client.https or request.headers.get("origin", "").lower().startswith("https://")


def is_private(request: HTTPConnection, client: Client) -> bool:
    """Whether nobody on the way can read along, for the note on the login page. A visit has no ``Origin``, but browsers
    send ``Sec-Fetch-Site`` over https and to localhost only."""
    return over_https(request, client) or "sec-fetch-site" in request.headers


def safe_next(target: str | None) -> str:
    """api.md §3.2: where to go after the login; anything that could leave this site becomes ``/``."""
    if (
        target
        and len(target) <= 512
        and target.startswith("/")
        and not target.startswith(("//", "/\\"))
        and not re.search(r"[\x00-\x1f\x7f-\x9f]", target)
    ):
        return target
    return "/"

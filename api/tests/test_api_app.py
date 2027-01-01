"""The whole API over HTTP, on the synthetic snapshot and a fake Immich (docs/specs/api.md)."""

from __future__ import annotations

import gzip
import json
import logging
import re
import shutil
import struct
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from constellation_api import app as app_module
from constellation_api import cli, pages, search, thumbs
from constellation_api.auth import COOKIE, DEVICE_COOKIE, Sessions
from constellation_api.errors import APP_NAME, ERRORS, MESSAGES, language_of
from constellation_api.store import SnapshotStore
from constellation_api.thumbs import ThumbCache
from constellation_core import immich as sql
from constellation_core import snapshot as snap_core

DAY = 24 * 3600
OPEN = {"/login", "/logout", "/healthz"}
DUTCH = {"Accept-Language": "nl,en;q=0.8"}


def code_of(response: httpx.Response) -> str:
    """The error code, after checking that the answer is exactly the api.md §2 shape."""
    error = response.json()["error"]
    assert set(response.json()) == {"error"} and set(error) == {"code", "message"}
    assert ERRORS[error["code"]] == response.status_code
    assert error["message"] == MESSAGES["en"][error["code"]]
    assert response.headers["cache-control"] == "no-store"
    return error["code"]


def photo(snapshot, has_thumb: bool = True) -> int:
    return next(i for i, v in enumerate(snapshot.thumb_versions) if (v != 0) == has_thumb)


def thumb_url(snapshot, i: int, size: str = "thumbnail") -> str:
    return f"/api/thumb/{snapshot.uuids[i]}?size={size}&v={snapshot.thumb_versions[i]}"


# ---- nothing without a session ----


def _fill(template: str, snapshot) -> list[str]:
    """Real URLs for a route template: the ones that would answer with data for a logged-in browser."""
    if template == "/api/thumb/{uuid}":
        return [thumb_url(snapshot, photo(snapshot))]
    if template == "/api/video/{uuid}":
        return [f"/api/video/{next(u for u, f in zip(snapshot.uuids, snapshot.flags, strict=True) if f & 1)}"]
    if template == "/api/search":
        return ["/api/search?q=dog&k=5"]
    if template == "/api/similar/{uuid}":
        return [f"/api/similar/{snapshot.uuids[0]}?k=5"]
    if template == "/api/hidden":
        return [f"/api/hidden?version={snapshot.version}"]
    if template == "/api/map/{version}/{z}/{x}/{y}":
        return [f"/api/map/{MAP.version}/15/17303/14515.mvt"]
    if template == "/snapshots/{version}/{file}":
        names = ("manifest.json", "points.bin", "people.bin", "ids.bin", "thumbhash.bin", "copies.bin")
        return [f"/snapshots/{snapshot.version}/{name}" for name in (*names, "captions.json.gz")]
    return [template.replace("{file}", "index-abc123.js")]


def _refused(response: httpx.Response, template: str) -> None:
    assert response.status_code in (401, 303), template
    if response.status_code == 303:
        assert template == "/" and response.headers["location"] == "/login?next=%2F"
        assert response.content == b""
    else:
        assert "set-cookie" not in response.headers
        if response.request.method != "HEAD":
            assert code_of(response) == "unauthenticated"


#: A stand-in for the street-level map's file, so its routes have something to answer with.
MAP = SimpleNamespace(
    version="0123456789ab",
    header=SimpleNamespace(bounds=(10.0, 20.0, 10.2, 20.2), min_zoom=0, max_zoom=15, tile_compression="gzip"),
    tile=lambda z, x, y: gzip.compress(b"a tile"),
    close=lambda: None,
)


def test_no_route_answers_without_a_valid_session(
    make_app, browser, snapshot, immich, clocks, settings, session_token, monkeypatch
) -> None:
    monkeypatch.setattr(app_module, "open_map", lambda _: MAP)
    anonymous = browser(make_app())
    good = session_token(settings, clocks.wall)
    expired = session_token(settings, clocks.wall - 31 * DAY)
    forged = session_token(replace(settings, session_secret=b"another secret of at least 32 bytes"), clocks.wall)
    tampered = ("B" if good[0] == "A" else "A") + good[1:]
    cells = {"version": snapshot.version, "indices": [0]}

    walked = set()
    for route in anonymous.app.routes:
        walked.add(route.path)
        if route.path in OPEN:
            continue
        for url in _fill(route.path, snapshot):
            for method in route.methods:
                for cookie in (None, "", "nonsense", expired, forged, tampered):
                    headers = {} if cookie is None else {"Cookie": f"{COOKIE}={cookie}"}
                    body = {"json": cells} if method == "POST" else {}
                    if method == "PUT":
                        body = {"json": {"revision": 0, "exclude": {}}}
                    _refused(anonymous.request(method, url, headers=headers, **body), route.path)
                # The same request with a session does answer, so the refusals above were about the session.
                headers = {"Cookie": f"{COOKIE}={good}"}
                answer = anonymous.request(method, url, headers=headers, **body)
                assert answer.status_code == 200, url
                if route.path == "/api/video/{uuid}":  # a stream can still break after its status
                    assert answer.content == (b"" if method == "HEAD" else b"a video")

    assert walked == OPEN | {
        "/",
        "/assets/{file}",
        "/robots.txt",
        "/snapshots/{version}/{file}",
        "/api/current",
        "/api/progress",
        "/api/status",
        "/api/cells",
        "/api/thumb/{uuid}",
        "/api/video/{uuid}",
        "/api/search",
        "/api/similar/{uuid}",
        "/api/sources",
        "/api/hidden",
        "/api/map",
        "/api/map/{version}/{z}/{x}/{y}",
    }
    # A path nobody knows tells an anonymous visitor nothing either, nor do FastAPI's own pages.
    for path in (
        "/docs",
        "/openapi.json",
        "/redoc",
        "/index.html",
        "/login/",
        "/x//login",
        "/healthz/x",
        "/api/search?q=a",
        "/api/similar/x",
    ):
        assert code_of(anonymous.get(path)) == "unauthenticated", path


def test_the_open_routes_give_nothing_away(anonymous) -> None:
    page = anonymous.get("/login")
    assert page.status_code == 200 and "the web build" not in page.text and "<script" not in page.text
    health = anonymous.get("/healthz", headers={"Cookie": f"{COOKIE}=x"})
    assert (health.status_code, health.text) == (200, "ok")
    assert health.headers["cache-control"] == "no-store" and "set-cookie" not in health.headers


def test_the_web_app_and_the_login_page_have_the_same_inline_icon(anonymous) -> None:
    index = (Path(__file__).parents[2] / "web" / "index.html").read_text(encoding="utf-8")
    icons = re.findall(r'<link rel="icon" href="([^"]*)"', index)
    assert icons == [pages.ICON] and pages.ICON.startswith("data:image/svg+xml,%3Csvg")
    login = anonymous.get("/login").text
    assert re.findall(r'<link rel="icon" href="([^"]*)"', login) == [pages.ICON]
    # Inline, so the tab asks for nothing before login (the open routes: test_no_route_answers_without_a_valid_session),
    # and safe inside a double-quoted attribute.
    assert '"' not in pages.ICON and " " not in pages.ICON and "<" not in pages.ICON


def test_the_web_app_and_the_pages_have_the_same_name(anonymous) -> None:
    assert APP_NAME == "Starlightbox"
    assert f"<title>Sign in to {APP_NAME}</title>" in anonymous.get("/login").text


# ---- the language ----


def test_the_messages_are_those_of_the_spec_in_both_languages() -> None:
    spec = (Path(__file__).parents[2] / "docs" / "specs" / "api.md").read_text(encoding="utf-8")
    table = spec[spec.index("## 2. Errors") : spec.index("## 3. Authentication")]
    rows = re.findall(r"^\| (\d{3}) \| `([a-z_]+)` \| (.+?) \| (.+?) \| .+ \|$", table, re.MULTILINE)
    login = {code: texts for _, code, *texts in rows if code == "too_many_attempts"}
    assert login == {"too_many_attempts": [pages.TEXTS["en"]["locked"], pages.TEXTS["nl"]["locked"]]}
    assert pages.locked_text("nl", 1).endswith(" 1 seconde opnieuw.") and "2 seconden" in pages.locked_text("nl", 2)
    assert pages.locked_text("en", 1).endswith("Wait 1 s and try again.")
    answered = [row for row in rows if row[1] not in login]
    assert {code: int(status) for status, code, *_ in answered} == ERRORS
    assert {code: en for _, code, en, _ in answered} == MESSAGES["en"]
    assert {code: nl for _, code, _, nl in answered} == MESSAGES["nl"]
    # Every language has every text of the pages too.
    assert pages.TEXTS.keys() == MESSAGES.keys()
    assert all(texts.keys() == pages.TEXTS["en"].keys() for texts in pages.TEXTS.values())


@pytest.mark.parametrize(
    ("header", "language"),
    [
        (None, "en"),
        ("", "en"),
        ("*", "en"),
        ("nl", "nl"),
        ("NL-nl", "nl"),
        ("nl-NL,nl;q=0.9,en-US;q=0.8,en;q=0.7", "nl"),
        ("en-US,en;q=0.9,nl;q=0.8", "en"),
        ("en;q=0.5, nl;q=0.8", "nl"),
        ("fr-FR,fr;q=0.9,nl;q=0.8,en;q=0.7", "nl"),  # the first there is, as pickLanguage in the web app
        ("fr,de;q=0.9", "en"),
        ("nl;q=0", "en"),
        ("nl;q=x,;;,=", "en"),
        ("nl;q=nan", "en"),
        ("fr;q=0.1," * 5000 + "nl", "nl"),
        ("nlx", "en"),
    ],
)
def test_the_language_is_what_the_browser_asks_for(header, language) -> None:
    assert language_of(header) == language


def test_pages_and_messages_follow_the_browser(anonymous) -> None:
    english, dutch = anonymous.get("/login").text, anonymous.get("/login", headers=DUTCH).text
    assert '<html lang="en">' in english and "Username" in english and "is not encrypted" in english
    assert '<html lang="nl">' in dutch and "<h1>Inloggen bij Starlightbox</h1>" in dutch
    assert "Gebruikersnaam</label>" in dutch and "Wachtwoord</label>" in dutch and ">Inloggen</button>" in dutch
    # An error page: HTML, in the language, with a way back.
    page = anonymous.put("/login", headers=DUTCH).text
    assert '<html lang="nl">' in page and "Deze actie kan hier niet." in page and "Naar de sterrenkaart" in page
    page = anonymous.put("/login").text
    assert '<html lang="en">' in page and "This action is not possible here." in page and "To the star map" in page
    # JSON: the code never changes, the message does; both from the session gate and from a route.
    for path, code in (("/api/current", "unauthenticated"), ("/api/cells", "unauthenticated")):
        error = anonymous.get(path, headers=DUTCH).json()["error"]
        assert error == {"code": code, "message": MESSAGES["nl"][code]}


def test_an_error_of_a_route_follows_the_browser_too(client, monkeypatch) -> None:
    assert client.get("/nothing", headers=DUTCH).json()["error"]["message"] == "Deze pagina bestaat niet."
    assert client.get("/nothing").json()["error"]["message"] == "This page does not exist."

    def crash(*_args) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(SnapshotStore, "versions", property(crash))
    answer = client.get("/api/current", headers=DUTCH)
    assert answer.status_code == 500 and answer.json()["error"]["message"] == MESSAGES["nl"]["internal"]


def test_unknown_paths_and_wrong_methods(client) -> None:
    assert code_of(client.get("/nothing")) == "not_found"
    assert code_of(client.get("/index.html")) == "not_found"
    for method, path, allow in (("PUT", "/api/current", {"GET", "HEAD"}), ("GET", "/api/cells", {"POST"})):
        answer = client.request(method, path)
        assert code_of(answer) == "method_not_allowed"
        assert set(answer.headers["allow"].split(", ")) == allow
    page = client.put("/login")
    assert page.status_code == 405 and page.headers["content-type"].startswith("text/html")


def test_every_answer_has_the_security_headers(client, snapshot) -> None:
    for path in (
        "/",
        "/login",
        "/healthz",
        "/api/current",
        "/nothing",
        "/robots.txt",
        f"/snapshots/{snapshot.version}/x",
    ):
        headers = client.get(path).headers
        assert headers["x-content-type-options"] == "nosniff", path
        assert headers["x-frame-options"] == "DENY", path
        assert headers["referrer-policy"] == "no-referrer", path
        assert "access-control-allow-origin" not in headers
    policy = client.get("/").headers["content-security-policy"].split("; ")
    assert "default-src 'self'" in policy and "media-src 'self'" in policy


# ---- login ----


def test_login_gives_a_session_and_goes_back(anonymous, log_in) -> None:
    anonymous.headers.update(DUTCH)
    first = anonymous.get("/?form=map&dims=2")
    assert first.headers["location"] == "/login?next=%2F%3Fform%3Dmap%26dims%3D2"
    page = anonymous.get(first.headers["location"])
    assert 'name="next" value="/?form=map&amp;dims=2"' in page.text
    assert "Je verbinding is niet versleuteld" in page.text
    # Under `no-referrer` a browser sends `Origin: null` with the form, and the origin check would refuse it.
    assert page.headers["referrer-policy"] == "same-origin"

    answer = log_in(anonymous, data={"next": "/?form=map&dims=2"}, headers={"Origin": "http://192.0.2.10:2290"})
    assert (answer.status_code, answer.headers["location"]) == (303, "/?form=map&dims=2")
    session, device = answer.headers.get_list("set-cookie")
    # No Secure on the LAN's plain HTTP, or the browser would drop it.
    assert re.fullmatch(rf"{COOKIE}=[\w-]+\.[\w-]+; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax", session)
    assert re.fullmatch(
        rf"{DEVICE_COOKIE}=[\w-]+\.[\w-]+; Path=/login; Max-Age=31536000; HttpOnly; SameSite=Lax", device
    )
    assert anonymous.get("/").text.endswith("the web build</title>")
    assert anonymous.get("/login?next=//evil.example").headers["location"] == "/"


def test_login_refuses_a_wrong_password_and_a_wrong_name(anonymous, log_in) -> None:
    assert "The username or password is incorrect." in log_in(anonymous, password="wrong-password").text
    anonymous.headers.update(DUTCH)
    for answer in (
        log_in(anonymous, password="wrong-password"),
        log_in(anonymous, data={"username": '"><script>alert(1)</script>'}),
    ):
        assert answer.status_code == 401 and "set-cookie" not in answer.headers
        assert "Gebruikersnaam of wachtwoord klopt niet." in answer.text
        assert "wrong-password" not in answer.text and "<script" not in answer.text
    assert "&quot;&gt;&lt;script&gt;" in answer.text  # the name is filled in again, escaped


def test_login_refuses_what_is_not_the_form(anonymous, log_in) -> None:
    def post(body: bytes) -> int:
        return anonymous.post("/login", content=body).status_code

    assert post(b"") == 400
    assert post(b"username=a") == 400
    assert post(b"username=a&password=b&password=c") == 400
    assert post(b"username=%ff&password=b") == 400
    assert post(b"username=a&password=" + b"x" * 4096) == 413
    for origin in ("http://evil.example", "null", "http://192.0.2.10"):
        assert code_of(log_in(anonymous, headers={"Origin": origin})) == "bad_origin"


def test_wrong_tries_slow_down_one_address(make_app, browser, log_in, clocks) -> None:
    app = make_app()
    client, other = browser(app), browser(app, ip="192.0.2.21", start=False)
    for _ in range(5):
        assert log_in(client, password="wrong").status_code == 401
    clocks.advance(5)
    assert log_in(client, password="wrong").status_code == 401
    clocks.advance(2)
    locked = log_in(client, headers=DUTCH)  # the right password does not help now
    assert (locked.status_code, locked.headers["retry-after"]) == (429, "8")
    assert "Te veel mislukte pogingen. Probeer het over 8 seconden opnieuw." in locked.text
    assert "Too many failed attempts. Wait 8 s and try again." in log_in(client).text
    # The address is the peer's: a header it writes itself gives no fresh start.
    forged = {"X-Forwarded-For": "192.0.2.99", "X-Real-IP": "192.0.2.99", "Forwarded": "for=192.0.2.99"}
    assert log_in(client, headers=forged).status_code == 429
    assert log_in(other).status_code == 303
    clocks.advance(7)
    assert "over 1 seconde opnieuw" in log_in(client, headers=DUTCH).text
    clocks.advance(1)
    assert log_in(client).status_code == 303


def test_a_stranger_behind_the_same_proxy_cannot_keep_a_known_browser_out(make_app, browser, log_in, clocks) -> None:
    app = make_app(trusted_proxies=frozenset())
    owner, stranger = browser(app, ip="198.51.100.5"), browser(app, ip="198.51.100.5", start=False)
    assert log_in(owner).status_code == 303
    owner.post("/logout")
    for _ in range(4):
        assert log_in(stranger, password="wrong").status_code == 401
    waits = []
    for _ in range(12):  # as soon as it may, for as long as you like
        assert log_in(stranger, password="wrong").status_code == 401
        waits.append(int(log_in(stranger).headers["retry-after"]))
        clocks.advance(waits[-1])
    assert waits == [5, 10, 20, 40] + [60] * 8
    assert log_in(stranger, password="wrong").status_code == 401
    assert log_in(stranger).status_code == 429
    # This browser signed in here before, so their tries count apart; and the stranger's own count stays.
    assert log_in(owner).status_code == 303
    assert log_in(stranger).status_code == 429
    # A known browser gets no free guesses either, and a made-up one is nobody.
    owner.post("/logout")
    assert [log_in(owner, password="wrong").status_code for _ in range(6)] == [401] * 5 + [429]
    made_up = Sessions(b"x" * 32, lambda: clocks.wall).issue()
    assert log_in(stranger, headers={"Cookie": f"{DEVICE_COOKIE}={made_up}"}).status_code == 429


def test_the_page_for_a_password_alone(make_app, browser, log_in) -> None:
    client = browser(make_app(user=""))
    page = client.get("/login").text
    assert "Username" not in page and '<label for="username">' not in page
    # For password managers: a name to save the password under, which nobody sees.
    assert f'<input name="username" autocomplete="username" value="{APP_NAME}" readonly hidden>' in page
    assert re.search(r'type="password" autocomplete="current-password" required autofocus>', page)
    wrong = client.post("/login", data={"password": "wrong", "next": "/"})
    assert wrong.status_code == 401 and "The password is incorrect." in wrong.text
    assert "Het wachtwoord klopt niet." in log_in(client, password="wrong", headers=DUTCH).text
    # With the name a password manager filled in, or without any.
    assert log_in(client, data={"username": "somebody else"}).status_code == 303
    assert client.post("/login", data={"password": "correct horse battery"}).status_code == 303


def test_with_a_user_name_the_page_asks_for_both(anonymous) -> None:
    page = anonymous.get("/login").text
    assert '<label for="username">Username</label>' in page and "hidden>" not in page
    assert 'autocomplete="username"' in page and 'autocomplete="current-password"' in page
    assert anonymous.post("/login", data={"password": "correct horse battery"}).status_code == 401


def test_the_note_about_plain_http(make_app, browser, log_in) -> None:
    client = browser(make_app())
    page = client.get("/login").text
    # Without a configured HTTPS address the warning must not suggest any particular network or host.
    warning = "Your connection is not encrypted. Others on this network can read your password."
    assert f'<p class="note">{warning}</p>' in page
    https = {"Sec-Fetch-Site": "none"}  # which a browser sends over https and to localhost only
    assert "encrypted" not in client.get("/login", headers=https).text
    over = {"Origin": "https://192.0.2.10:2290"}
    assert "encrypted" not in log_in(client, password="wrong", headers=over).text

    app = make_app(https_url="https://photos.example/?a=1&b=2")
    pointing = browser(app).get("/login", headers=DUTCH).text
    link = "https://photos.example/?a=1&amp;b=2"
    assert f'Je verbinding is niet versleuteld. Gebruik <a href="{link}">{link}</a> voor gevoelige dingen.' in pointing


def test_behind_a_trusted_proxy_the_lockout_follows_the_real_client(make_app, browser, log_in) -> None:
    proxy = browser(make_app(), ip="198.51.100.2")
    for n in range(5):
        forwarded = {"X-Forwarded-For": f"192.0.2.{n}, 203.0.113.9"}  # the left part is the client's own invention
        assert log_in(proxy, password="wrong", headers=forwarded).status_code == 401
    assert log_in(proxy, headers={"X-Forwarded-For": "192.0.2.99, 203.0.113.9"}).status_code == 429
    assert log_in(proxy, headers={"X-Forwarded-For": "203.0.113.10"}).status_code == 303


def test_a_burst_of_parallel_logins_is_locked_out_too(make_app, browser, log_in, monkeypatch) -> None:
    from constellation_api.auth import Credentials

    checked = []
    real = Credentials.check

    def count(self, user: str, password: str) -> bool:
        checked.append(1)
        return real(self, user, password)

    monkeypatch.setattr(Credentials, "check", count)
    client = browser(make_app())
    statuses: list[int] = []
    threads = [
        threading.Thread(target=lambda: statuses.append(log_in(client, password="wrong").status_code))
        for _ in range(12)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert (len(checked), sorted(statuses)) == (5, [401] * 5 + [429] * 7)


def test_https_from_a_trusted_proxy_makes_the_cookie_secure(make_app, browser, log_in) -> None:
    app = make_app()
    forwarded = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.9", **DUTCH}
    proxy = browser(app, ip="198.51.100.2", base="http://constellation.proxy.test")
    assert "niet versleuteld" not in proxy.get("/login", headers=forwarded).text
    origin = {"Origin": "https://constellation.proxy.test"}
    answer = log_in(proxy, headers={**forwarded, **origin})
    assert answer.status_code == 303 and answer.headers["set-cookie"].endswith("; Secure")
    # The same headers from anybody else are ignored.
    lan = browser(app, start=False)
    assert "niet versleuteld" in lan.get("/login", headers=forwarded).text
    assert not log_in(lan, headers=forwarded).headers["set-cookie"].endswith("Secure")


def test_through_a_proxy_that_nobody_configured_the_cookie_is_and_stays_secure(
    make_app, browser, log_in, clocks
) -> None:
    client = browser(make_app(trusted_proxies=frozenset()), ip="198.51.100.5", base="https://app:2290")
    headers = {"Origin": "https://photos.example", "Sec-Fetch-Site": "same-origin"}  # nginx rewrote Host
    answer = log_in(client, headers=headers)
    assert answer.status_code == 303
    assert all(cookie.endswith("; Secure") for cookie in answer.headers.get_list("set-cookie"))
    for _ in range(3):  # a GET does not say https, and the renewal is still Secure
        clocks.advance(2 * DAY)
        renewed = client.get("/api/current", headers={"Sec-Fetch-Site": "same-origin"})
        assert renewed.status_code == 200 and renewed.headers["set-cookie"].endswith("; Secure")
    assert code_of(client.post("/logout", headers={**headers, "Sec-Fetch-Site": "same-site"})) == "bad_origin"
    assert client.post("/logout", headers=headers).headers["set-cookie"].endswith("; Secure")


def test_an_old_session_is_renewed_and_an_expired_one_ends(client, clocks) -> None:
    assert "set-cookie" not in client.get("/api/current").headers
    clocks.advance(2 * DAY)
    assert client.get("/api/current").headers["set-cookie"].startswith(f"{COOKIE}=")
    assert "set-cookie" not in client.get("/api/current").headers
    clocks.advance(31 * DAY)
    assert code_of(client.get("/api/current")) == "unauthenticated"


def test_logout_clears_the_cookie(client) -> None:
    assert code_of(client.post("/logout", headers={"Origin": "http://evil.example"})) == "bad_origin"
    answer = client.post("/logout")
    assert (answer.status_code, answer.headers["location"]) == (303, "/login")
    assert answer.headers["set-cookie"] == f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"
    assert code_of(client.get("/api/current")) == "unauthenticated"


# ---- the web build and the snapshots ----


@pytest.mark.parametrize(
    ("path", "media_type", "cache"),
    [
        ("/", "text/html; charset=utf-8", "no-cache"),
        ("/assets/index-abc123.js", "text/javascript; charset=utf-8", "private, max-age=31536000, immutable"),
        ("/robots.txt", "text/plain; charset=utf-8", "private, max-age=86400"),
    ],
)
def test_the_web_build(client, path: str, media_type: str, cache: str) -> None:
    answer = client.get(path)
    assert "the web build" in answer.text
    assert (answer.headers["content-type"], answer.headers["cache-control"]) == (media_type, cache)
    again = client.get(path, headers={"If-None-Match": answer.headers["etag"]})
    assert (again.status_code, again.content) == (304, b"")
    assert client.head(path).headers["content-length"] == str(len(answer.content))


def test_current_names_the_versions_and_the_features(client, snapshot) -> None:
    answer = client.get("/api/current")
    assert answer.headers["cache-control"] == "no-store"
    assert answer.json() == {
        "version": snapshot.version,
        "manifest": f"/snapshots/{snapshot.version}/manifest.json",
        "versions": [snapshot.version],
        "immich": "http://192.0.2.10:2283",
        "features": {"search": True, "similar": True, "sources": True, "map": False},
    }


def test_snapshot_files(client, snapshot) -> None:
    for name in (*json.loads((snapshot.folder / "manifest.json").read_text())["files"], "manifest.json"):
        answer = client.get(f"/snapshots/{snapshot.version}/{name}")
        raw = (snapshot.folder / name).read_bytes()
        assert answer.content == (gzip.decompress(raw) if name.endswith(".gz") else raw), name
        assert answer.headers["content-length"] == str(len(raw))
        assert answer.headers["cache-control"] == "private, max-age=31536000, immutable"
        kind = "application/octet-stream" if name.endswith(".bin") else "application/json"
        assert answer.headers["content-type"] == kind
        same = client.get(answer.request.url, headers={"If-None-Match": answer.headers["etag"]})
        assert same.status_code == 304
    assert client.get(f"/snapshots/{snapshot.version}/captions.json.gz").json() == snapshot.captions


def test_no_path_leaves_the_version_folder(client, data, snapshot) -> None:
    (data / "snapshots" / snapshot.version / "extra.txt").write_text("outside")  # on disk, not in the format
    (data / "snapshots" / f"{snapshot.version}.tmp").mkdir()
    (data / "snapshots" / f"{snapshot.version}.tmp" / "manifest.json").write_text("outside")
    v = snapshot.version
    for path in (
        f"/snapshots/{v}/../../secret.txt",
        f"/snapshots/{v}/..%2f..%2fsecret.txt",
        f"/snapshots/{v}/%2e%2e/%2e%2e/secret.txt",
        f"/snapshots/{v}/..%5c..%5csecret.txt",
        f"/snapshots/{v}/%2Fetc%2Fpasswd",
        f"/snapshots/{v}/..",
        f"/snapshots/{v}/extra.txt",
        f"/snapshots/{v}/manifest.json%00.bin",
        f"/snapshots/{v}/",
        "/snapshots/..%2fsecret.txt",
        "/snapshots/../secret.txt",
        "/snapshots/%2e%2e/secret.txt",
        "/snapshots/current/manifest.json",
        f"/snapshots/{v}.tmp/manifest.json",
        f"/snapshots/{v.upper()}/manifest.json",
        "/snapshots/20200101T000000Z-000000/manifest.json",
        "/assets/..%2f..%2fdata%2fsecret.txt",
        "/assets/%2e%2e/index.html",
    ):
        # As raw bytes: the client would tidy up `..` itself before sending.
        url = httpx.URL("http://192.0.2.10:2290").copy_with(raw_path=path.encode())
        answer = client.get(url)
        assert answer.status_code == 404, path
        assert code_of(answer) in ("not_found", "snapshot_gone")
        assert "outside" not in answer.text


def test_a_symlink_is_never_followed_out_of_the_snapshots(client, data, snapshot, clocks) -> None:
    folder = data / "snapshots" / snapshot.version
    (folder / "people.bin").unlink()
    (folder / "people.bin").symlink_to(data / "secret.txt")
    assert code_of(client.get(f"/snapshots/{snapshot.version}/people.bin")) == "snapshot_gone"

    # Nor is a version served that is a link itself, however good what it points at.
    shutil.rmtree(folder)
    folder.symlink_to(snapshot.folder)
    store = SnapshotStore(data / "snapshots", lambda mark: True, lambda: clocks.steady)
    store.refresh()
    assert not store.healthy and store.versions == ()


def _copy_version(data: Path, snapshot, name: str, broken: bool = False) -> None:
    folder = data / "snapshots" / name
    shutil.copytree(snapshot.folder, folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest["version"] = name
    (folder / "manifest.json").write_text(json.dumps(manifest))
    if broken:
        (folder / "ids.bin").write_bytes(bytes((folder / "ids.bin").stat().st_size))


def _point(data: Path, name: str) -> None:
    link = data / "snapshots" / "current"
    link.unlink()
    link.symlink_to(name)


def test_the_store_follows_current_and_serves_three_versions(data, snapshot, clocks) -> None:
    store = SnapshotStore(data / "snapshots", lambda mark: True, lambda: clocks.steady)
    store.refresh()
    assert store.healthy and [v.name for v in store.versions] == [snapshot.version]

    names = [f"202612{d}T120000Z-00000{d % 10}" for d in (10, 11, 12, 13)]
    for name in names:
        _copy_version(data, snapshot, name, broken=name == names[3])
    _point(data, names[1])  # a rollback: current is not the newest
    store.refresh()
    assert store.healthy and [v.name for v in store.versions] == [names[1], names[2], names[0]]

    # A current that cannot be used keeps what was served, and says so.
    _point(data, names[3])
    store.refresh()
    assert not store.healthy and [v.name for v in store.versions] == [names[1], names[2], names[0]]
    for target in ("../data", f"../snapshots/{names[2]}", "20200101T000000Z-000000"):
        _point(data, target)
        store.refresh()
        assert not store.healthy and store.versions[0].name == names[1]

    _point(data, names[2])
    shutil.rmtree(data / "snapshots" / names[0])
    store.refresh()
    assert store.healthy and [v.name for v in store.versions] == [names[2], names[1], snapshot.version]


def test_before_the_first_build(make_app, browser, log_in, data, snapshot) -> None:
    shutil.rmtree(data / "snapshots")
    client = browser(make_app())
    health = client.get("/healthz")
    assert (health.status_code, health.text) == (503, "degraded")
    log_in(client)
    current = client.get("/api/current")
    assert code_of(current) == "no_snapshot" and current.headers["retry-after"] == "60"
    assert code_of(client.post("/api/cells", json={"version": snapshot.version, "indices": [0]})) == "no_snapshot"
    assert code_of(client.get(thumb_url(snapshot, photo(snapshot)))) == "unknown_asset"


def test_a_version_deleted_between_two_polls_is_gone(client, data, snapshot) -> None:
    shutil.rmtree(data / "snapshots" / snapshot.version)
    assert code_of(client.get(f"/snapshots/{snapshot.version}/points.bin")) == "snapshot_gone"


# ---- cells ----


def read_cells(body: bytes) -> list[tuple[int, int, bytes]]:
    magic, version, count = struct.unpack_from("<4sHH", body)
    assert (magic, version) == (b"CELL", 1)
    out, at = [], 8
    for _ in range(count):
        index, status, length = struct.unpack_from("<IB3xI", body, at)
        out.append((index, status, body[at + 12 : at + 12 + length]))
        at += 12 + length
    assert at == len(body)
    return out


def test_cells_of_every_status(client, data, snapshot) -> None:
    def name(i: int) -> Path:
        return data / "cells" / f"{snapshot.uuids[i]}-{snapshot.thumb_versions[i]:08x}.webp"

    stored = [i for i in range(snapshot.n) if snapshot.thumb_versions[i] and name(i).exists()]
    missing = [i for i in range(snapshot.n) if snapshot.thumb_versions[i] and not name(i).exists()]
    none = photo(snapshot, has_thumb=False)
    link, big, empty, full = missing[:4]
    name(link).symlink_to(data / "secret.txt")
    name(big).write_bytes(b"x" * 65_537)
    name(empty).write_bytes(b"")
    name(full).write_bytes(b"x" * 65_536)

    indices = [stored[1], none, missing[4], link, stored[0], big, empty, full]
    answer = client.post("/api/cells", json={"version": snapshot.version, "indices": indices})
    assert answer.status_code == 200
    assert answer.headers["content-type"] == "application/octet-stream"
    assert answer.headers["cache-control"] == "no-store"
    records = read_cells(answer.content)
    assert [i for i, _, _ in records] == indices
    assert [status for _, status, _ in records] == [0, 1, 2, 3, 0, 3, 3, 0]
    assert records[0][2] == name(stored[1]).read_bytes() and records[0][2][:4] == b"RIFF"
    assert [len(payload) for _, status, payload in records if status] == [0] * 5


def test_a_map_without_a_single_cell_works_and_fills_while_it_is_open(client, data, snapshot) -> None:
    """The builder publishes first and makes the cells later: same page, same version, no restart."""
    import shutil

    shutil.rmtree(data / "cells")
    current = client.get("/api/current")
    assert current.status_code == 200 and current.json()["version"] == snapshot.version
    i, j = [i for i in range(snapshot.n) if snapshot.thumb_versions[i]][:2]
    ask = {"version": snapshot.version, "indices": [i, j]}
    assert [status for _, status, _ in read_cells(client.post("/api/cells", json=ask).content)] == [2, 2]
    (data / "cells").mkdir()
    (data / "cells" / f"{snapshot.uuids[i]}-{snapshot.thumb_versions[i]:08x}.webp").write_bytes(b"new")
    assert [record[1:] for record in read_cells(client.post("/api/cells", json=ask).content)] == [(0, b"new"), (2, b"")]


def test_cells_refuses_bad_requests(client, snapshot) -> None:
    v = snapshot.version

    def ask(value=None, raw: bytes | None = None, **headers: str) -> str:
        content = json.dumps(value).encode() if raw is None else raw
        return code_of(
            client.post("/api/cells", content=content, headers={"Content-Type": "application/json", **headers})
        )

    assert ask({"version": v, "indices": list(range(257))}) == "too_many_indices"
    assert ask({"version": v, "indices": [snapshot.n]}) == "bad_index"
    assert ask({"version": v, "indices": [-1]}) == "bad_index"
    assert ask({"version": v, "indices": [3, 4, 3]}) == "bad_index"
    assert ask({"version": "20200101T000000Z-000000", "indices": [0]}) == "snapshot_gone"
    for bad in ([], {}, None, {"version": v}, {"version": v, "indices": []}, {"version": v, "indices": "7"}):
        assert ask(bad) == "bad_request", bad
    for index in (True, "7", 7.0, None, [7]):
        assert ask({"version": v, "indices": [index]}) == "bad_request", index
    assert ask({"version": v, "indices": [0], "more": 1}) == "bad_request"
    assert ask({"version": 1, "indices": [0]}) == "bad_request"
    assert ask(raw=b"{") == "bad_request"
    assert ask(raw=b"\xff\xfe") == "bad_request"
    assert ask(raw=b"[" * 16_000) == "bad_request"
    assert ask(raw=b" " * 16_385) == "too_large"
    good = {"version": v, "indices": [0]}
    assert ask(good, **{"Content-Type": "text/plain"}) == "bad_content_type"
    assert ask(good, Origin="http://evil.example") == "bad_origin"
    ok = client.post(
        "/api/cells", content=json.dumps(good), headers={"Content-Type": "Application/JSON; charset=utf-8"}
    )
    assert ok.status_code == 200


# ---- thumbnails ----


def test_a_thumbnail_is_fetched_once_with_get_and_then_comes_from_disk(client, snapshot, immich, settings) -> None:
    i = photo(snapshot)
    for _ in range(2):
        answer = client.get(thumb_url(snapshot, i))
        assert (answer.status_code, answer.content) == (200, immich.answer(None).content)
        assert answer.headers["content-type"] == "image/webp"
        assert answer.headers["cache-control"] == app_module.THUMB_CACHE_CONTROL
    not_mod = client.get(answer.request.url, headers={"If-None-Match": answer.headers["etag"]})
    assert (not_mod.status_code, not_mod.headers["cache-control"]) == (304, app_module.THUMB_CACHE_CONTROL)
    (request,) = immich.requests
    assert request.method == "GET"
    assert (
        str(request.url)
        == f"http://immich.test:2283/api/assets/{snapshot.uuids[i]}/thumbnail?size=thumbnail&edited=true"
    )
    assert request.headers["x-api-key"] == "the-immich-key" and "cookie" not in request.headers

    assert client.get(thumb_url(snapshot, i, "preview")).status_code == 200
    assert client.get(thumb_url(snapshot, i).replace(snapshot.uuids[i], snapshot.uuids[i].upper())).status_code == 200
    assert [(r.url.params["size"], r.url.params["edited"]) for r in immich.requests] == [
        ("thumbnail", "true"),
        ("preview", "true"),
    ]
    (first, *_) = settings.thumb_cache.iterdir()
    assert first.stat().st_mode & 0o077 == 0  # private photos: nobody else on the host reads the cache


def test_only_assets_of_a_served_snapshot_reach_immich(client, snapshot, immich) -> None:
    uuid = snapshot.uuids[photo(snapshot)]
    for path in (
        "/api/thumb/00000000-0000-4000-8000-000000000001?v=1",
        "/api/thumb/not-a-uuid?v=1",
        f"/api/thumb/{uuid.replace('-', '')}?v=1",
        f"/api/thumb/{uuid}%0a?v=1",
    ):
        assert code_of(client.get(path)) == "unknown_asset", path
    assert code_of(client.get(f"/api/thumb/{uuid}?v=1&size=fullsize")) == "bad_size"
    for query in ("", "?v=", "?v=-1", "?v=1.0", "?v=x", "?v=4294967296", "?v=%D9%A1", "?v=" + "9" * 5000):
        assert code_of(client.get(f"/api/thumb/{uuid}{query}")) == "bad_version", query
    assert immich.requests == []


def test_what_immich_can_answer(client, snapshot, immich, settings) -> None:
    url = thumb_url(snapshot, photo(snapshot))

    def ask(answer) -> str:
        immich.answer = answer
        response = client.get(url)
        code = code_of(response)
        assert response.headers.get("retry-after") == ("30" if code == "immich_unavailable" else None)
        return code

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to immich.test")

    image = {"Content-Type": "image/webp"}
    for status in (400, 404):
        assert ask(lambda _, s=status: httpx.Response(s, json={"message": "Not found"})) == "asset_gone"
    for status in (302, 401, 403, 500, 503):
        redirect = {**image, "Location": "http://elsewhere.test/"}
        assert ask(lambda _, s=status, h=redirect: httpx.Response(s, headers=h)) == "immich_unavailable", status
    assert ask(lambda _: httpx.Response(200, html="<script>")) == "immich_unavailable"
    assert ask(lambda _: httpx.Response(200, content=b"", headers=image)) == "immich_unavailable"
    assert ask(down) == "immich_unavailable"
    assert {r.url.host for r in immich.requests} == {"immich.test"}  # the redirect was not followed
    assert list(settings.thumb_cache.iterdir()) == []  # nothing of this was kept

    immich.answer = lambda _: httpx.Response(200, content=b"jpeg", headers={"Content-Type": "image/jpeg"})
    assert client.get(url).headers["content-type"] == "image/jpeg"
    immich.answer = down
    assert client.get(url).content == b"jpeg"


def test_a_jpeg_xl_image_is_named_in_the_log(client, snapshot, immich, settings, caplog) -> None:
    immich.answer = lambda _: httpx.Response(200, content=b"\xff\x0a", headers={"Content-Type": "image/jxl"})
    i = photo(snapshot)
    assert code_of(client.get(thumb_url(snapshot, i))) == "immich_unavailable"
    assert "immich answered 200 with image/jxl, not a WebP or JPEG image" in caplog.text
    assert snapshot.uuids[i] not in caplog.text
    assert list(settings.thumb_cache.iterdir()) == []


def test_a_jpeg_xl_preview_becomes_the_thumbnail(client, snapshot, immich, settings, caplog) -> None:
    jxl = httpx.Response(200, content=b"\xff\x0a", headers={"Content-Type": "image/jxl"})
    small = httpx.Response(200, content=b"small", headers={"Content-Type": "image/webp"})
    immich.answer = lambda request: jxl if request.url.params["size"] == "preview" else small
    url = thumb_url(snapshot, photo(snapshot), "preview")
    for _ in range(2):
        answer = client.get(url)
        assert (answer.status_code, answer.content, answer.headers["content-type"]) == (200, b"small", "image/webp")
    assert [(r.method, r.url.params["size"]) for r in immich.requests] == [("GET", "preview"), ("GET", "thumbnail")]

    # Both in JPEG XL: one try each, and the clear line in the log.
    immich.answer = lambda _: jxl
    immich.requests.clear()
    url = thumb_url(snapshot, next(i for i in range(snapshot.n - 1, 0, -1) if snapshot.thumb_versions[i]), "preview")
    assert code_of(client.get(url)) == "immich_unavailable"
    assert len(immich.requests) == 2
    assert "immich answered 200 with image/jxl, not a WebP or JPEG image" in caplog.text


def test_a_fifth_fetch_waits_for_its_turn(monkeypatch) -> None:
    import asyncio

    monkeypatch.setattr(thumbs, "TIMEOUT_S", 0.2)

    async def scenario() -> list[str]:
        running = most = 0

        async def slow(_: httpx.Request) -> httpx.Response:
            nonlocal running, most
            running += 1
            most = max(most, running)
            try:
                await asyncio.sleep(5)
            finally:
                running -= 1
            raise AssertionError("not reached: the fetch is stopped after TIMEOUT_S")

        immich = thumbs.Immich("http://immich.test", "key", httpx.MockTransport(slow))
        results = await asyncio.gather(*(immich.image("u", "thumbnail") for _ in range(9)), return_exceptions=True)
        await immich.close()
        assert most == 4
        return [getattr(r, "code", repr(r)) for r in results]

    codes = asyncio.run(scenario())
    assert codes[:4] == ["immich_unavailable"] * 4 and "busy" in codes


def test_the_cache_drops_the_least_recently_used(tmp_path: Path) -> None:
    import os

    cache = ThumbCache(tmp_path / "c", 100)
    for v in (1, 2, 3):
        cache.put("u", "thumbnail", v, (b"x" * 30, "image/webp"))
        os.utime(tmp_path / "c" / f"u-{v:08x}-thumbnail-e.webp", (v, v))
    assert cache.get("u", "thumbnail", 1) is not None  # used now, so 2 is the oldest
    (tmp_path / "c" / ".half.tmp").write_bytes(b"x")
    cache = ThumbCache(tmp_path / "c", 100)  # a restart counts what is there and clears half-written files
    cache.put("u", "thumbnail", 4, (b"x" * 30, "image/jpeg"))
    assert [cache.get("u", "thumbnail", v) is not None for v in (1, 2, 3, 4)] == [True, False, True, True]
    assert not (tmp_path / "c" / ".half.tmp").exists()


# ---- nothing private in a log or an error ----


def test_no_private_data_in_a_log_or_an_error(
    make_app, browser, log_in, snapshot, immich, environ, caplog, monkeypatch
) -> None:
    cli.setup_logging()  # as `serve` does: it silences the HTTP client, whose lines hold the URLs
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="constellation_api")
    i, other = [k for k in range(snapshot.n) if snapshot.thumb_versions[k]][:2]
    uuid = snapshot.uuids[i]
    caption = next(c for c in snapshot.captions if c)
    app = make_app()
    client = browser(app)
    bodies: list[str] = []

    def get(url: str, **options) -> httpx.Response:
        response = client.get(url, **options)
        if response.status_code >= 400:
            bodies.append(response.text)
        return response

    get(thumb_url(snapshot, i))
    log_in(client, password="wrong-password")
    assert log_in(client).status_code == 303
    session = client.cookies[COOKIE]
    assert get(thumb_url(snapshot, i)).status_code == 200
    get(f"/nothing/{uuid}?q={caption}")
    get(f"/snapshots/{uuid}/{uuid}")
    get(f"/api/thumb/{uuid}?v={uuid}")
    get(f"/api/thumb/{uuid}?v=1&size={uuid}")
    bodies.append(client.post("/api/cells", json={"version": uuid, "indices": [0]}).text)
    bodies.append(client.post("/api/cells", json={"version": snapshot.version, "indices": [uuid]}).text)

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    immich.answer = down
    assert get(thumb_url(snapshot, other)).status_code == 502
    immich.answer = lambda r: httpx.Response(403, text=str(r.url))
    assert get(thumb_url(snapshot, other)).status_code == 502

    # A crash whose message holds an id and a caption: the answer and the log say neither.
    def crash(*_: object) -> None:
        raise RuntimeError(f"{uuid} {caption}")

    monkeypatch.setattr(ThumbCache, "get", crash)
    failed = get(thumb_url(snapshot, other))
    assert code_of(failed) == "internal"

    text = caplog.text + "".join(str(r.__dict__) for r in caplog.records if r.name.startswith("constellation_api"))
    assert "GET /api/thumb/{uuid} 200" in text and "RuntimeError at test_api_app.py" in text  # it does log
    assert "check the API key" in text
    private = [environ[k] for k in environ if "SECRET" in k or "HASH" in k or "KEY" in k]
    private += ["wrong-password", "correct horse", "the-user-name", session, caption, uuid, snapshot.uuids[other]]
    for value in (*private, *snapshot.people):
        assert value not in text
        assert all(value not in body for body in bodies)


# ---- hidden, locked, deleted or excluded photos leave the map everywhere ----


def _write_mini_snapshot(
    snapshots_dir: Path,
    version: str,
    ids: list[str],
    *,
    thumb_versions: list[int] | None = None,
    flags: list[int] | None = None,
    folded: list[tuple[str, int]] = (),
) -> Path:
    """Write a valid format-1 snapshot folder with the given point UUIDs and optional folded copies."""
    n = len(ids)
    tv = list(thumb_versions) if thumb_versions is not None else [100 + i for i in range(n)]
    fl = list(flags) if flags is not None else [0] * n
    points_data, points_sec = snap_core.pack_sections(
        [
            ("umap2", "float32", 2, [0.0] * (2 * n)),
            ("umap3", "float32", 3, [0.0] * (3 * n)),
            ("lat", "float32", 1, [float("nan")] * n),
            ("lon", "float32", 1, [float("nan")] * n),
            ("aspect", "float32", 1, [1.5] * n),
            ("date", "int32", 1, [20000] * n),
            ("thumbVersion", "uint32", 1, tv),
            ("primaryPerson", "uint16", 1, [snap_core.NONE] * n),
            ("city", "uint16", 1, [snap_core.NONE] * n),
            ("country", "uint16", 1, [snap_core.NONE] * n),
            ("camera", "uint16", 1, [snap_core.NONE] * n),
            ("constellation", "uint16", 1, [snap_core.NONE] * n),
            ("strength", "uint8", 1, [0] * n),
            ("copies", "uint8", 1, [1 + sum(1 for _, w in folded if w == i) for i in range(n)]),
            ("flags", "uint8", 1, fl),
        ]
    )
    people_data, people_sec = snap_core.pack_sections(
        [("offsets", "uint32", 1, [0] * (n + 1)), ("indices", "uint16", 1, [])]
    )
    id_bytes = b"".join(bytes.fromhex(u.replace("-", "")) for u in ids)
    ids_data, ids_sec = snap_core.pack_sections([("ids", "uint8", 16, id_bytes)])
    th_data, th_sec = snap_core.pack_sections([("offsets", "uint32", 1, [0] * (n + 1)), ("bytes", "uint8", 1, b"")])
    sorted_folded = sorted(((bytes.fromhex(u.replace("-", "")), w) for u, w in folded), key=lambda pair: pair[0])
    copies_data, copies_sec = snap_core.pack_sections(
        [
            ("folded", "uint8", 16, b"".join(raw for raw, _ in sorted_folded)),
            ("winner", "uint32", 1, [w for _, w in sorted_folded]),
        ]
    )
    captions_data = snap_core.captions_bytes([None] * n)
    raw_files = {
        "points.bin": (points_data, points_sec),
        "people.bin": (people_data, people_sec),
        "ids.bin": (ids_data, ids_sec),
        "thumbhash.bin": (th_data, th_sec),
        "copies.bin": (copies_data, copies_sec),
        "captions.json.gz": (captions_data, None),
    }
    manifest = {
        "format": snap_core.FORMAT,
        "version": version,
        "builtAt": "2026-12-29T12:00:00Z",
        "builder": "0.1.0",
        "counts": {"points": n, "waiting": 0, "folded": len(sorted_folded)},
        "fit": {"version": "20261201T090000Z-000001", "stars": n, "placed": 0},
        "strength": {"source": "probabilities"},
        "files": {
            name: {
                "bytes": len(raw),
                "sha256": snap_core.sha256_hex(raw),
                **({"sections": sec} if sec is not None else {}),
            }
            for name, (raw, sec) in raw_files.items()
        },
        "dictionaries": {"constellations": [], "people": [], "cities": [], "countries": [], "cameras": []},
    }
    folder = snapshots_dir / version
    folder.mkdir(parents=True, exist_ok=True)
    for name, (raw, _) in raw_files.items():
        (folder / name).write_bytes(raw)
    (folder / snap_core.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    snap_core.check_snapshot(folder)
    return folder


def test_locked_photo_in_map_1_disappears_everywhere_after_map_2_is_built(
    make_app, browser, log_in, data, settings, postgres, owner, monkeypatch
) -> None:
    """Acceptance 1: map 1 has photo A (and video); A is locked and map 2 is built without A.
    No route serves anything of map 1 or of A, and A's files are gone from thumb-cache and snapshots/."""
    import time as time_mod
    from uuid import UUID

    from constellation_builder import writer as builder_writer

    monkeypatch.setattr(app_module, "POLL_S", 0.02)
    snaps = data / "snapshots"
    shutil.rmtree(snaps)
    snaps.mkdir()
    (snaps / sql.OWNER_FILE).write_text(json.dumps({"format": 1, "owner": sql.owner_mark(owner)}))
    u_locked = "00000000-0000-4000-8000-00000000a001"
    u_kept = "00000000-0000-4000-8000-00000000a002"
    v1 = "20261229T100000Z-000001"
    v2 = "20261229T110000Z-000002"
    _write_mini_snapshot(snaps, v1, [u_locked, u_kept], thumb_versions=[11, 22], flags=[1, 0])
    (snaps / "current").symlink_to(v1)
    postgres.visible = [UUID(u_locked), UUID(u_kept)]
    postgres.nearest = [(UUID(u_locked), 0.1), (UUID(u_kept), 0.2)]
    postgres.embeddings = {UUID(u_locked): "[]", UUID(u_kept): "[]"}

    client = browser(make_app())
    assert log_in(client).status_code == 303
    # Fetch thumbnail & preview of u_locked and u_kept so both land in thumb-cache, plus a pre-edit leftover file.
    assert client.get(f"/api/thumb/{u_locked}?size=thumbnail&v=11").status_code == 200
    assert client.get(f"/api/thumb/{u_locked}?size=preview&v=11").status_code == 200
    assert client.get(f"/api/thumb/{u_kept}?size=thumbnail&v=22").status_code == 200
    legacy = settings.thumb_cache / f"{u_kept}-00000016-thumbnail.webp"
    legacy.write_bytes(b"old-unedited")
    assert len(list(settings.thumb_cache.iterdir())) == 4

    # Photo is locked; map 2 is built without u_locked, and builder cleanup runs on snapshots/.
    postgres.invisible.add(UUID(u_locked))
    # An exclusion can still be among the nearest SQL hits after the map drops it.
    _write_mini_snapshot(snaps, v2, [u_kept], thumb_versions=[22], flags=[0])
    (snaps / "current.new").symlink_to(v2)
    (snaps / "current.new").rename(snaps / "current")
    assert builder_writer.cleanup(snaps) == [v1]
    assert not (snaps / v1).exists()

    # Wait for the API poll to pick up v2 and prune thumb-cache.
    deadline = time_mod.monotonic() + 10
    while client.get("/api/current").json()["version"] != v2:
        assert time_mod.monotonic() < deadline
        time_mod.sleep(0.02)

    assert client.get("/api/current").json()["versions"] == [v2]
    assert code_of(client.get(f"/snapshots/{v1}/manifest.json")) == "snapshot_gone"
    assert code_of(client.get(f"/snapshots/{v1}/ids.bin")) == "snapshot_gone"
    assert code_of(client.post("/api/cells", json={"version": v1, "indices": [0]})) == "snapshot_gone"
    assert code_of(client.get("/api/hidden", params={"version": v1})) == "snapshot_gone"
    assert code_of(client.get(f"/api/thumb/{u_locked}?size=thumbnail&v=11")) == "unknown_asset"
    assert code_of(client.get(f"/api/thumb/{u_locked}?size=preview&v=11")) == "unknown_asset"
    assert code_of(client.get(f"/api/video/{u_locked}")) == "unknown_asset"
    assert code_of(client.get(f"/api/similar/{u_locked}")) == "unknown_asset"
    search_answer = client.get("/api/search", params={"q": "dog"})
    assert search_answer.status_code == 200 and u_locked not in search_answer.text
    # Only the current -e file of u_kept remains in thumb-cache; u_locked and the legacy file are gone.
    remaining = sorted(p.name for p in settings.thumb_cache.iterdir())
    assert remaining == [f"{u_kept}-00000016-thumbnail-e.webp"]


def test_store_drops_older_version_on_disk_even_before_builder_cleanup(data, owner) -> None:
    """Even if an older version is still on disk, SnapshotStore refuses to serve it once current misses any asset."""
    snaps = data / "snapshots"
    shutil.rmtree(snaps)
    snaps.mkdir()
    (snaps / sql.OWNER_FILE).write_text(json.dumps({"format": 1, "owner": sql.owner_mark(owner)}))
    u1 = "00000000-0000-4000-8000-00000000b001"
    u2 = "00000000-0000-4000-8000-00000000b002"
    v1 = "20261229T100000Z-000001"
    v2 = "20261229T110000Z-000002"
    _write_mini_snapshot(snaps, v1, [u1, u2])
    _write_mini_snapshot(snaps, v2, [u2])
    (snaps / "current").symlink_to(v2)
    store = SnapshotStore(snaps, lambda mark: True)
    store.refresh()
    assert [v.name for v in store.versions] == [v2]
    assert not store.knows(u1) and store.knows(u2)


def test_older_map_stays_served_when_library_only_grew(make_app, browser, log_in, data, postgres, owner) -> None:
    """Acceptance 3: when map 2 has all assets of map 1 plus new ones, an open tab on map 1 still works."""
    from uuid import UUID

    snaps = data / "snapshots"
    shutil.rmtree(snaps)
    snaps.mkdir()
    (snaps / sql.OWNER_FILE).write_text(json.dumps({"format": 1, "owner": sql.owner_mark(owner)}))
    u1 = "00000000-0000-4000-8000-00000000c001"
    u2 = "00000000-0000-4000-8000-00000000c002"
    v1 = "20261229T100000Z-000001"
    v2 = "20261229T110000Z-000002"
    _write_mini_snapshot(snaps, v1, [u1], thumb_versions=[11])
    _write_mini_snapshot(snaps, v2, [u1, u2], thumb_versions=[11, 22])
    (snaps / "current").symlink_to(v2)
    postgres.visible = [UUID(u1), UUID(u2)]

    client = browser(make_app())
    assert log_in(client).status_code == 303
    assert client.get("/api/current").json()["versions"] == [v2, v1]
    assert client.get(f"/snapshots/{v1}/manifest.json").status_code == 200
    assert client.post("/api/cells", json={"version": v1, "indices": [0]}).status_code == 200


def test_locked_photo_without_a_build_is_refused_within_one_check_interval(
    client, snapshot, postgres, clocks, lock, settings, data
) -> None:
    """Acceptance 2: a photo (and a video) is locked while no build succeeds; within VISIBILITY_S on the fake clock
    every route by id refuses it, cells returns CELL_NONE, and ETag does not bypass the check."""
    from uuid import UUID

    vid_i = next(i for i, f in enumerate(snapshot.flags) if (f & 1) and snapshot.thumb_versions[i])
    vid_u = snapshot.uuids[vid_i]
    vid_v = snapshot.thumb_versions[vid_i]
    # Make sure there is a cell on disk for vid_i so we prove cells refuses to serve it once hidden.
    (data / "cells" / f"{vid_u}-{vid_v:08x}.webp").write_bytes(b"RIFF\x04\x00\x00\x00WEBP")
    # Put vid_u first in nearest so we also prove search/similar filter out hidden assets even if a row arrived.
    postgres.nearest = [(UUID(vid_u), 0.01), *postgres.nearest]

    # Before locking: every route works and caches the thumbnail on disk.
    first = client.get(thumb_url(snapshot, vid_i))
    assert first.status_code == 200
    etag = first.headers["etag"]
    assert client.get(thumb_url(snapshot, vid_i, "preview")).status_code == 200
    assert client.get(f"/api/video/{vid_u}").status_code == 200
    assert client.get(f"/api/similar/{vid_u}").status_code == 200
    assert (
        read_cells(client.post("/api/cells", json={"version": snapshot.version, "indices": [vid_i]}).content)[0][1] == 0
    )

    # Lock the asset in Immich; no new build runs. Before the interval passes, it is still cached in memory.
    postgres.invisible.add(UUID(vid_u))
    clocks.advance(search.VISIBILITY_S - 1)
    assert client.get(thumb_url(snapshot, vid_i)).status_code == 200

    # Cross the 5-minute check interval: every route by id refuses it, even with matching ETag!
    clocks.advance(1)
    lock.set("free")
    assert code_of(client.get(thumb_url(snapshot, vid_i), headers={"If-None-Match": etag})) == "unknown_asset"
    assert code_of(client.get(thumb_url(snapshot, vid_i, "preview"))) == "unknown_asset"
    assert client.head(thumb_url(snapshot, vid_i), headers={"If-None-Match": etag}).status_code == 404
    assert client.head(f"/api/video/{vid_u}").status_code == 404
    assert code_of(client.get(f"/api/video/{vid_u}", headers={"Range": "bytes=0-10"})) == "unknown_asset"
    assert code_of(client.get(f"/api/video/{vid_u}")) == "unknown_asset"
    assert code_of(client.get(f"/api/similar/{vid_u}")) == "unknown_asset"
    search_answer = client.get("/api/search", params={"q": "dog"})
    assert search_answer.status_code == 200 and vid_u not in search_answer.text
    # Similar of another photo does not return the locked one either.
    other_u = next(u for u, v in zip(snapshot.uuids, snapshot.thumb_versions, strict=True) if u != vid_u and v)
    similar_answer = client.get(f"/api/similar/{other_u}")
    assert similar_answer.status_code == 200 and vid_u not in similar_answer.text
    # /api/cells returns status 1 (CELL_NONE) and empty bytes instead of the WebP file.
    other_i = snapshot.uuids.index(other_u)
    other_cell = data / "cells" / f"{other_u}-{snapshot.thumb_versions[other_i]:08x}.webp"
    other_cell.write_bytes(b"other")
    indices = [vid_i, other_i]
    cell_records = read_cells(client.post("/api/cells", json={"version": snapshot.version, "indices": indices}).content)
    assert cell_records == [(vid_i, 1, b""), (other_i, 0, b"other")]

    # Unlocking brings it back after the next interval.
    postgres.invisible.discard(UUID(vid_u))
    clocks.advance(search.VISIBILITY_S)
    assert client.get(thumb_url(snapshot, vid_i)).status_code == 200


def test_visibility_database_failure_keeps_last_answer_and_logs_once(
    client, snapshot, postgres, clocks, caplog
) -> None:
    """Acceptance 4: when the database stops answering, nothing crashes, the last known visibility stays, and
    only one warning is logged until the database recovers."""
    from uuid import UUID

    import psycopg

    i = photo(snapshot)
    u = snapshot.uuids[i]
    # First mark u as invisible and let one check pick it up.
    postgres.invisible.add(UUID(u))
    clocks.advance(search.VISIBILITY_S)
    assert code_of(client.get(thumb_url(snapshot, i))) == "unknown_asset"

    # Now Postgres fails (e.g. statement timeout / unreachable) across three intervals.
    caplog.clear()
    caplog.set_level(logging.INFO, logger="constellation_api")
    postgres.fail[sql.VISIBLE_IDS_SQL] = psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
    postgres.invisible.clear()  # would be visible if the DB answered, but it cannot
    for _ in range(3):
        clocks.advance(search.VISIBILITY_S)
        # Last known answer stays: u stays refused, another photo still works.
        assert code_of(client.get(thumb_url(snapshot, i))) == "unknown_asset"
        other = next(k for k in range(snapshot.n) if k != i and snapshot.thumb_versions[k])
        assert client.get(thumb_url(snapshot, other)).status_code == 200

    warnings = [
        r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "visibility:" in r.getMessage()
    ]
    assert len(warnings) == 1 and "QueryCanceled" in warnings[0]

    # Recovery logs once and updates visibility.
    del postgres.fail[sql.VISIBLE_IDS_SQL]
    clocks.advance(search.VISIBILITY_S)
    assert client.get(thumb_url(snapshot, i)).status_code == 200
    assert any("visibility: database check recovered" in r.getMessage() for r in caplog.records)


def test_visibility_schema_failure_is_not_silent(make_app, browser, log_in, postgres, caplog) -> None:
    """A schema check that fails during the visibility check logs an ERROR and sets notice=setup in /api/status."""
    postgres.facts.grants["asset"] = sql.Grant(exists=True, select=False)
    postgres.facts.columns.pop("asset")
    caplog.set_level(logging.INFO, logger="constellation_api")
    client = browser(make_app())
    assert log_in(client).status_code == 303
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR and "visibility:" in r.getMessage()]
    assert len(errors) == 1 and "asset: SELECT grant missing" in errors[0]
    assert client.get("/api/status").json()["notice"] == "setup"


def test_thumb_cache_prune_deletes_removed_outdated_and_legacy_files(tmp_path: Path) -> None:
    cache = ThumbCache(tmp_path / "c", 1024 * 1024)
    u_keep = "00000000-0000-4000-8000-00000000d001"
    u_gone = "00000000-0000-4000-8000-00000000d002"
    cache.put(u_keep, "thumbnail", 10, (b"a" * 100, "image/webp"))
    cache.put(u_keep, "preview", 10, (b"b" * 100, "image/jpeg"))
    cache.put(u_keep, "thumbnail", 9, (b"c" * 100, "image/webp"))  # outdated thumbVersion (pre-edit)
    cache.put(u_gone, "thumbnail", 10, (b"d" * 100, "image/webp"))  # removed asset
    (tmp_path / "c" / f"{u_keep}-0000000a-thumbnail.webp").write_bytes(b"e" * 100)  # pre-edited=true file
    (tmp_path / "c" / ".in-flight.tmp").write_bytes(b"f" * 50)  # active write: untouched

    raw_keep = bytes.fromhex(u_keep.replace("-", ""))
    removed = cache.prune(lambda uuids: {(raw_keep, 10)} if raw_keep in uuids else set())
    assert removed == 3
    names = sorted(p.name for p in (tmp_path / "c").iterdir())
    assert names == [
        ".in-flight.tmp",
        f"{u_keep}-0000000a-preview-e.jpg",
        f"{u_keep}-0000000a-thumbnail-e.webp",
    ]


def test_loopback_healthcheck_get_login_logs_at_debug_only(make_app, browser, log_in, caplog) -> None:
    """Requirement 5: successful GET /login from loopback logs at DEBUG; everything else logs at INFO."""
    import ipaddress

    app = make_app(trusted_proxies=frozenset({ipaddress.ip_address("127.0.0.1")}))
    caplog.set_level(logging.DEBUG, logger="constellation_api.access")

    def level_of(resp) -> int:
        assert resp.status_code in (200, 303, 401)
        recs = [r for r in caplog.records if r.name == "constellation_api.access"]
        assert recs
        return recs[-1].levelno

    loop4 = browser(app, ip="127.0.0.1")
    loop6 = browser(app, ip="::1", start=False)
    lan = browser(app, ip="192.0.2.20", start=False)

    caplog.clear()
    assert level_of(loop4.get("/login")) == logging.DEBUG
    assert level_of(loop6.get("/login")) == logging.DEBUG
    assert level_of(lan.get("/login")) == logging.INFO
    # A real visitor forwarded through a trusted loopback proxy still logs at INFO.
    assert level_of(loop4.get("/login", headers={"X-Forwarded-For": "192.0.2.20"})) == logging.INFO
    # POST /login and a 303 redirect on GET /login (already logged in) still log at INFO.
    assert level_of(log_in(loop4, password="wrong")) == logging.INFO
    assert level_of(log_in(loop4)) == logging.INFO
    assert level_of(loop4.get("/login")) == logging.INFO


def test_concurrent_requests_wait_for_the_same_visibility_check(data, clocks, postgres, snapshot, owner) -> None:
    import asyncio
    from uuid import UUID

    async def scenario() -> None:
        store = SnapshotStore(data / "snapshots", lambda _: True)
        store.refresh()
        entered, release = asyncio.Event(), asyncio.Event()

        class SlowDatabase:
            async def run(self, work, **kwargs):
                entered.set()
                await release.wait()
                return work(postgres.connect().cursor(), owner)

        asset = snapshot.uuids[0]
        postgres.invisible.add(UUID(asset))
        visibility = search.Visibility(SlowDatabase(), store, lambda: clocks.steady)
        first = asyncio.create_task(visibility.refresh())
        await entered.wait()
        second = asyncio.create_task(visibility.refresh())
        await asyncio.sleep(0)
        assert not second.done()
        release.set()
        assert await asyncio.gather(first, second) == [True, False]
        assert not store.knows(asset)
        assert len(postgres.sql(sql.VISIBLE_IDS_SQL)) == 1

    asyncio.run(scenario())


def test_cache_write_finishing_after_prune_does_not_restore_a_hidden_photo(tmp_path, monkeypatch) -> None:
    cache = ThumbCache(tmp_path, 1024)
    visible = True

    def prune_during_write(_):
        nonlocal visible
        visible = False
        cache.prune(lambda _: set())

    monkeypatch.setattr(thumbs.os, "fsync", prune_during_write)
    cache.put("u", "preview", 1, (b"img", "image/jpeg"), lambda _: visible)
    assert not list(tmp_path.iterdir())
    assert cache._bytes == 0


def test_empty_visibility_answer_withholds_pictures_and_recovers(client, postgres, snapshot, clocks, caplog) -> None:
    visible, postgres.visible = postgres.visible, []
    clocks.advance(search.VISIBILITY_S)
    url = thumb_url(snapshot, photo(snapshot))
    assert code_of(client.get(url)) == "unknown_asset"
    assert "no map photos are visible" in caplog.text
    postgres.visible = visible
    clocks.advance(search.VISIBILITY_S)
    assert client.get(url).status_code == 200


def test_upgrade_reuses_only_visible_unedited_cache_entries(
    make_app, browser, log_in, settings, postgres, snapshot, immich, clocks
) -> None:
    from uuid import UUID

    cache = settings.thumb_cache
    cache.mkdir(exist_ok=True)
    indices = [i for i, v in enumerate(snapshot.thumb_versions) if v][:3]
    kept, cropped, locked = indices
    for i in indices:
        (cache / f"{snapshot.uuids[i]}-{snapshot.thumb_versions[i]:08x}-thumbnail.webp").write_bytes(b"legacy")
    answer = postgres.answer

    def upgrade(query, params):
        if query == sql.VISIBLE_CACHE_SQL:
            return [(UUID(snapshot.uuids[i]), i == kept) for i in (kept, cropped)]
        return answer(query, params)

    postgres.answer = upgrade
    client = browser(make_app())
    assert log_in(client).status_code == 303
    assert client.get(thumb_url(snapshot, kept)).content == b"legacy"
    assert code_of(client.get(thumb_url(snapshot, locked))) == "unknown_asset"
    assert not immich.requests
    assert client.get(thumb_url(snapshot, cropped)).content == immich.answer(None).content
    assert len(immich.requests) == 1
    assert not list(cache.glob("*-thumbnail.webp"))
    clocks.advance(search.VISIBILITY_S)
    assert client.get(thumb_url(snapshot, kept)).status_code == 200
    assert len(postgres.sql(sql.VISIBLE_CACHE_SQL)) == len(postgres.sql(sql.VISIBLE_IDS_SQL)) == 1


def test_a_slow_visibility_check_does_not_hold_up_the_pictures(
    make_app, browser, log_in, postgres, snapshot, clocks, monkeypatch
) -> None:
    monkeypatch.setattr(app_module, "POLL_S", 0.02)
    client = browser(make_app())
    assert log_in(client).status_code == 303
    entered, release, answer = threading.Event(), threading.Event(), postgres.answer
    gave_up = []

    def slow(query, params):
        if query == sql.VISIBLE_IDS_SQL:
            entered.set()
            gave_up.append(not release.wait(5))
        return answer(query, params)

    postgres.answer = slow
    clocks.advance(search.VISIBILITY_S)
    try:
        assert entered.wait(5)  # the poll is waiting for the database now
        assert client.get(thumb_url(snapshot, photo(snapshot))).status_code == 200
        assert gave_up == []
    finally:
        release.set()


def test_a_failed_first_visibility_check_is_repeated_soon(
    make_app, browser, log_in, postgres, snapshot, clocks
) -> None:
    from uuid import UUID

    import psycopg

    i = photo(snapshot)
    postgres.invisible.add(UUID(snapshot.uuids[i]))
    postgres.connect_error = psycopg.OperationalError("the database is starting")
    client = browser(make_app())
    assert log_in(client).status_code == 303
    postgres.connect_error = None
    assert client.get(thumb_url(snapshot, i)).status_code == 200
    clocks.advance(search.VISIBILITY_RETRY_S)
    assert code_of(client.get(thumb_url(snapshot, i))) == "unknown_asset"

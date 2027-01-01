"""The two HTML pages the API renders itself (docs/specs/api.md §3.2): the login page and a small error page.

No JavaScript and nothing loaded from anywhere: the login page cannot live in the web build, which sits behind the
cookie. Every value that came from the request is escaped. The colours are those of ``web/src/styles/tokens.css``.
"""

from __future__ import annotations

from collections.abc import Mapping
from html import escape

from constellation_core import APP_NAME
from starlette.responses import HTMLResponse

# language -> key -> text, for the languages of errors.py MESSAGES.
TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "title": f"Sign in to {APP_NAME}",
        "username": "Username",
        "password": "Password",
        "submit": "Sign in",
        "unencrypted": "Your connection is not encrypted. Others on this network can read your password.",
        "use_https": "Your connection is not encrypted. Use {url} for anything sensitive.",
        "locked": "Too many failed attempts. Wait {n} s and try again.",
        "locked_one": "Too many failed attempts. Wait {n} s and try again.",
        "wrong": "The username or password is incorrect.",
        "wrong_password": "The password is incorrect.",
        "back": "To the star map",
    },
    "nl": {
        "title": f"Inloggen bij {APP_NAME}",
        "username": "Gebruikersnaam",
        "password": "Wachtwoord",
        "submit": "Inloggen",
        "unencrypted": "Je verbinding is niet versleuteld. Anderen op dit netwerk kunnen je wachtwoord lezen.",
        "use_https": "Je verbinding is niet versleuteld. Gebruik {url} voor gevoelige dingen.",
        "locked": "Te veel mislukte pogingen. Probeer het over {n} seconden opnieuw.",
        "locked_one": "Te veel mislukte pogingen. Probeer het over {n} seconde opnieuw.",
        "wrong": "Gebruikersnaam of wachtwoord klopt niet.",
        "wrong_password": "Het wachtwoord klopt niet.",
        "back": "Naar de sterrenkaart",
    },
}

# Not the site-wide `no-referrer`: under that policy a browser sends `Origin: null` with the login form, and the origin
# check (api.md §3.5) would refuse every login.
LOGIN_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "same-origin"}

# The tab icon: five stars joined by lines, inline so nothing has to be reachable before login (the CSP
# allows data: images). web/index.html carries the same URL; api/tests/test_api_app.py checks that they are equal.
ICON = (
    "data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20viewBox='0%200%2032%2032'%3E%3Crect"
    "%20width='32'%20height='32'%20rx='7'%20fill='%2317122e'/%3E%3Cpath%20d='M7%2022%2013%2011%2021%2015%"
    "2025%207M21%2015%2023%2025'%20fill='none'%20stroke='%23a898ff'%20stroke-width='2.6'%20stroke-linecap"
    "='round'%20stroke-linejoin='round'/%3E%3Cg%20fill='%23fff'%3E%3Ccircle%20cx='7'%20cy='22'%20r='2.4'/"
    "%3E%3Ccircle%20cx='13'%20cy='11'%20r='2.7'/%3E%3Ccircle%20cx='21'%20cy='15'%20r='3'/%3E%3Ccircle%20c"
    "x='25'%20cy='7'%20r='2.2'/%3E%3Ccircle%20cx='23'%20cy='25'%20r='2.4'/%3E%3C/g%3E%3C/svg%3E"
)

_STYLE = """
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:16px;background:#000;
color:#ece9ff;font:14px/1.4 system-ui,-apple-system,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif}
main{width:100%;max-width:340px;padding:24px;background:#12111c;border:1px solid #2a2839;border-radius:2px}
h1{margin:0 0 16px;font-size:18px;line-height:1.2}
p{margin:0 0 16px}
label{display:block;margin:0 0 4px;font-size:13px}
input{width:100%;height:36px;margin:0 0 16px;padding:0 8px;font:inherit;color:inherit;background:#050508;
border:1px solid #77738f;border-radius:2px}
input:hover{border-color:#a8a4c4}
button{width:100%;height:36px;font:inherit;font-weight:600;color:#07060d;background:#f4f2ff;border:1px solid #f4f2ff;
border-radius:2px;cursor:pointer}
button:hover{background:#ece9ff}
:focus-visible{outline:2px solid #8c6cf2;outline-offset:2px}
a{color:#b99bff}
.error{color:#ff8f9f}
.note{margin:16px 0 0;font-size:13px;color:#aaa6c4;overflow-wrap:anywhere}
"""


def _page(language: str, title: str, body: str, status: int, headers: Mapping[str, str]) -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html>
<html lang="{language}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<link rel="icon" href="{ICON}">
<title>{title}</title>
<style>{_STYLE}</style>
</head>
<body>
<main>
<h1>{title}</h1>
{body}
</main>
</body>
</html>
""",
        status,
        dict(headers),
    )


def locked_text(language: str, seconds: int) -> str:
    return TEXTS[language]["locked_one" if seconds == 1 else "locked"].format(n=seconds)


def login_page(
    *,
    language: str,
    next_path: str,
    private: bool,
    ask_user: bool = True,
    https_url: str | None = None,
    status: int = 200,
    error: str | None = None,
    user: str = "",
    headers: Mapping[str, str] | None = None,
) -> HTMLResponse:
    """The form, with ``error`` above it and the user name filled in after a failed try (never the password). Unless the
    connection is ``private``, a note under it says so and points to ``https_url`` when there is one."""
    text = TEXTS[language]
    alert = f'<p class="error" role="alert">{escape(error)}</p>' if error else ""
    on_user, on_password = ("", " autofocus") if user or not ask_user else (" autofocus", "")
    warning = ""
    if not private:
        link = f'<a href="{escape(https_url)}">{escape(https_url)}</a>' if https_url else ""
        warning = f'<p class="note">{text["use_https"].format(url=link) if link else text["unencrypted"]}</p>'
    if ask_user:
        user_field = f"""<label for="username">{text["username"]}</label>
<input id="username" name="username" autocomplete="username" autocapitalize="none" spellcheck="false" required
 value="{escape(user)}"{on_user}>"""
    else:
        # Nobody sees or types it, and the server ignores it: a password manager saves the password under this name
        # and not under none, or under whatever field it finds elsewhere.
        user_field = f'<input name="username" autocomplete="username" value="{APP_NAME}" readonly hidden>'
    body = f"""{alert}
<form method="post" action="/login">
<input type="hidden" name="next" value="{escape(next_path)}">
{user_field}
<label for="password">{text["password"]}</label>
<input id="password" name="password" type="password" autocomplete="current-password" required{on_password}>
<button type="submit">{text["submit"]}</button>
</form>
{warning}"""
    return _page(language, text["title"], body, status, {**LOGIN_HEADERS, **(headers or {})})


def error_page(status: int, message: str, headers: Mapping[str, str], *, language: str) -> HTMLResponse:
    back = TEXTS[language]["back"]
    body = f'<p class="error" role="alert">{escape(message)}</p>\n<p><a href="/">{back}</a></p>'
    return _page(language, APP_NAME, body, status, {"Cache-Control": "no-store", **headers})

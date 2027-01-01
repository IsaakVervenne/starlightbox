# API contract (v1)

The HTTP contract between `constellation-api` and the web app. The reasons behind it are in
[ADR 0003](../decisions/0003-search-via-vectorchord.md) (search in Postgres),
[ADR 0004](../decisions/0004-home-network-and-vpn-one-login.md) and
[ADR 0009](../decisions/0009-login-without-proxy-settings.md) (access and login),
[ADR 0005](../decisions/0005-api-text-embedding-without-gpu-lock.md) (text embeddings) and
[ADR 0012](../decisions/0012-search-through-immichs-own-api.md) (search through Immich's own API).

This file is the contract: a change to it is a PR that changes this file first. Search, similar photos and the sources
are on only when their settings are there (`api/src/constellation_api/config.py`); otherwise their paths answer `404
not_found` and `features` (§7.2) says so.

Out of scope: the contents of the snapshot files ([`snapshot.md`](snapshot.md)) and the `contracts.js` interface
([`contracts.md`](contracts.md)).

## Contents

1. [Conventions](#1-conventions)
2. [Errors](#2-errors)
3. [Authentication: session cookie, login, lock-out](#3-authentication-session-cookie-login-lock-out)
4. [Trusted proxy: the `X-Forwarded-*` rule](#4-trusted-proxy-the-x-forwarded--rule)
5. [`GET /healthz`](#5-get-healthz)
6. [Web build: `GET /` and static assets](#6-web-build-get--and-static-assets)
7. [Snapshots: `GET /snapshots/{version}/{file}` and `GET /api/current`](#7-snapshots)
8. [`POST /api/cells`](#8-post-apicells)
9. [`GET /api/thumb/{uuid}`](#9-get-apithumbuuid)
10. [`GET /api/search` and `GET /api/similar/{uuid}`](#10-get-apisearch-and-get-apisimilaruuid)
11. [Limits, timeouts and caching at a glance](#11-limits-timeouts-and-caching-at-a-glance)
12. [Settled points](#12-settled-points)
13. [Sources: `GET`/`PUT /api/sources` and `GET /api/hidden`](#13-sources-getput-apisources-and-get-apihidden)
14. [`GET /api/video/{uuid}`](#14-get-apivideouuid)
15. [One Immich account](#15-one-immich-account)
16. [`GET /api/progress`](#16-get-apiprogress)
17. [`GET /api/status`](#17-get-apistatus)

## 1. Conventions

- **Base.** Any origin: `http://127.0.0.1:2290` on the same computer, the computer's address on a home network, or the
  name of an HTTPS proxy. The web build calls the API with relative URLs only, so the same build works on all of them.
- **Routes.** Exactly the routes in this file. Every `GET` route also answers `HEAD`. Any other path → `404 not_found`;
  a known path with another method → `405 method_not_allowed` with an `Allow` header. Both only behind the login:
  without a valid cookie an unknown path is a `401` like the known ones (§3.1), so nobody can find out which paths
  exist.
- **JSON.** UTF-8, `Content-Type: application/json`. Keys are lower-case single words where possible; there is no
  key that needs a case convention in v1.
- **Binary.** Little-endian, like the snapshot binaries. A `DataView` reader must pass `littleEndian = true` (its
  default is big-endian).
- **UUIDs.** Asset ids are Immich's asset UUIDs, written in canonical lower-case form
  (`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`). The API accepts upper-case input and returns
  lower-case.
- **Snapshot version.** The build time in UTC plus 6 random hex digits, `^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$` (for
  example `20261208T141500Z-3f9a1c`, [snapshot.md §2.2](snapshot.md#22-version-string)). The client treats it as
  opaque. The API accepts exactly this pattern and treats anything else as unknown (`404 snapshot_gone`).
- **Point index.** The 0-based position of a point in one snapshot version (the order of `ids.bin`). An index means
  nothing without its version.
- **"Known" asset.** A UUID that appears in `ids.bin` of at least one served snapshot version and has not been marked
  no longer visible by the periodic database check (§17). The API keeps these id sets in memory (at most 3 versions,
  3 × 50k × 16 B ≈ 2.4 MB).
- **Security headers on every response:** `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `X-Frame-Options: DENY`. HTML responses also carry
  `Content-Security-Policy: default-src 'self'; img-src 'self' blob: data:; media-src 'self'; worker-src 'self' blob:;
  connect-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'`.
  `no-referrer` keeps the app's URLs out of Immich's logs when "Open in Immich" is clicked. The login page is the one
  exception (§3.2).
- **Logging.** The access log records method, route *template* (`/api/thumb/{uuid}`), status and duration. It never
  records query strings, UUIDs, point indices, search text, cookies or the `Authorization`/`Cookie` headers. *Why:*
  search text and asset ids are private data (AGENTS.md, Limits). This app log replaces uvicorn's own
  access log (`--no-access-log`), which writes the full path with the query string. The HTTP client's loggers
  (`httpx`, `httpcore`) stay at `WARNING`: at `INFO` they log every request URL to Immich, UUIDs included. Repeated
  health checks (`/healthz`, `/api/progress`, and a `200` `GET /login` from loopback) log at `DEBUG`.

## 2. Errors

Every error from a route under `/api/`, from `/snapshots/` and from `/logout` is JSON with one shape (one exception:
the `416` of §14 has no body):

```json
{
  "error": {
    "code": "model_unavailable",
    "message": "The Immich search model cannot be reached. Try again in a minute."
  }
}
```

- `code`: a stable machine code from the table below. The client branches on `code`, never on `message`.
- `message`: a sentence for the user that says what they can do, in English or Dutch: the first of the two that the
  request's `Accept-Language` asks for, else English. The web app has a language setting of its own, so it shows its own
  text for the `code` (`web/src/lib/i18n.js`, the same words) and uses `message` only for a code it does not know.
- No other fields. No stack traces, SQL, file paths, UUIDs or search text in an error.
- Errors that the client may retry carry a `Retry-After` header (seconds). `busy` always carries `Retry-After: 5`.
- Validation errors are `400` with this shape. FastAPI's default `422` body is replaced by an exception handler.

HTML routes (`/`, `/login`) answer errors with an HTML page in that language instead, except where §3 and §6 say
otherwise.

| Status | `code` | English `message` | Dutch `message` | Used by |
|---|---|---|---|---|
| 400 | `bad_request` | This request is not valid. Reload the page and try again. | Dit verzoek klopt niet. Herlaad de pagina en probeer het opnieuw. | any malformed body or parameter not covered below |
| 400 | `bad_index` | One or more photos do not exist in this version. Reload the page. | Een of meer foto's bestaan niet in deze versie. Herlaad de pagina. | `/api/cells` |
| 400 | `too_many_indices` | Too many photos requested at once (at most 256). | Te veel foto's in één keer gevraagd (maximaal 256). | `/api/cells` |
| 400 | `bad_query` | Type a search of 1 to 200 characters. | Typ een zoekterm van 1 tot 200 tekens. | `/api/search` |
| 400 | `bad_k` | The number of results must be between 1 and 500. | Het aantal resultaten moet tussen 1 en 500 liggen. | `/api/search`, `/api/similar` |
| 400 | `bad_size` | Unknown size. Use thumbnail or preview. | Onbekend formaat. Gebruik thumbnail of preview. | `/api/thumb` |
| 400 | `bad_version` | The version number of this thumbnail is missing or wrong. Reload the page. | Het versienummer van deze miniatuur ontbreekt of klopt niet. Herlaad de pagina. | `/api/thumb` (`v`) |
| 401 | `unauthenticated` | Your session has expired. Sign in again. | Je sessie is verlopen. Log opnieuw in. | every route behind the cookie |
| 403 | `bad_origin` | This request did not come from Starlightbox itself and was refused. | Dit verzoek komt niet van Starlightbox zelf en is geweigerd. | `POST` routes (§3.5), `PUT /api/sources` |
| 404 | `not_found` | This page does not exist. | Deze pagina bestaat niet. | unknown paths |
| 404 | `snapshot_gone` | This version of the star map no longer exists. Reload the page. | Deze versie van de sterrenkaart bestaat niet meer. Herlaad de pagina. | `/snapshots/…`, `/api/cells` |
| 404 | `unknown_asset` | This photo is not in the star map. Reload the page. | Deze foto staat niet in de sterrenkaart. Herlaad de pagina. | `/api/thumb`, `/api/similar`, `/api/video` |
| 404 | `asset_gone` | This photo no longer exists in Immich. | Deze foto bestaat niet meer in Immich. | `/api/similar`, `/api/thumb`, `/api/video` |
| 405 | `method_not_allowed` | This action is not possible here. | Deze actie kan hier niet. | any route |
| 409 | `sources_changed` | The sources were changed elsewhere in the meantime. Open them again and redo your changes. | De bronnen zijn intussen ergens anders gewijzigd. Open ze opnieuw en kies nog eens. | `PUT /api/sources` (§13.2) |
| 413 | `too_large` | This request is too large. | Dit verzoek is te groot. | bodies over the limits in §11 |
| 415 | `bad_content_type` | This request has the wrong format. Reload the page. | Dit verzoek heeft een verkeerd formaat. Herlaad de pagina. | `POST /api/cells`, `PUT /api/sources` |
| 429 | `too_many_attempts` | Too many failed attempts. Wait {n} s and try again. | Te veel mislukte pogingen. Probeer het over {n} seconden opnieuw. | `POST /login` (HTML, §3.3) |
| 500 | `internal` | Something went wrong in Starlightbox. Try again; if it keeps happening, check the API log. | Er ging iets mis in Starlightbox. Probeer het opnieuw; blijft het, kijk in de log van de API. | unexpected errors |
| 502 | `immich_unavailable` | Immich cannot be reached. Try again in a minute. | Immich is niet bereikbaar. Probeer het over een minuut opnieuw. | `/api/thumb`, `/api/video`, `/api/search` (§10.4) |
| 503 | `no_snapshot` | The star map is being built for the first time. Try again in a few minutes. | De sterrenkaart wordt nog voor het eerst gebouwd. Probeer het over een paar minuten opnieuw. | `/api/current`, `/api/cells` |
| 503 | `account_unknown` | Starlightbox has no star map to show for this Immich account, or it does not know which account to show. The API log says what to do. | Starlightbox heeft geen sterrenkaart om te tonen voor dit Immich-account, of weet niet welk account. In de log van de API staat wat je kunt doen. | `/api/current`, `/api/cells`, `/api/search`, `/api/similar`, `/api/sources`, `/api/hidden` (§15) |
| 503 | `database_unavailable` | The Immich database cannot be reached. Try again in a minute. | De database van Immich is niet bereikbaar. Probeer het over een minuut opnieuw. | `/api/search`, `/api/similar`, `/api/sources`, `/api/hidden` |
| 503 | `model_unavailable` | The Immich search model cannot be reached. Try again in a minute. | Het zoekmodel van Immich is niet bereikbaar. Probeer het over een minuut opnieuw. | `/api/search` |
| 503 | `model_timeout` | The search model is still loading. Try again in half a minute. | Het zoekmodel laadt nog. Probeer het over een halve minuut opnieuw. | `/api/search` (20 s, §10.2; 30 s, §10.4) |
| 503 | `search_paused` | Search is paused for now. Try again later. | Zoeken is even gepauzeerd. Probeer het later opnieuw. | `/api/search` (§10.2 steps 1 and 2) |
| 503 | `search_not_allowed` | Immich does not let Starlightbox search. Check its API key in Immich: it needs the permission asset.read. | Immich laat Starlightbox niet zoeken. Kijk in Immich de API-sleutel na: die heeft het recht asset.read nodig. | `/api/search` (§10.4) |
| 503 | `search_switched_off` | Smart search is switched off in Immich. An administrator can switch it on in Immich's machine learning settings. | Slim zoeken staat uit in Immich. Een beheerder kan het aanzetten in de instellingen voor machine learning van Immich. | `/api/search` (§10.4) |
| 503 | `sources_unwritable` | The sources could not be saved; the previous choice still applies. If it keeps happening, check the API log. | De bronnen konden niet bewaard worden; de vorige keuze blijft gelden. Blijft het, kijk in de log van de API. | `PUT /api/sources` (§13.2) |
| 503 | `busy` | Starlightbox is busy. Try again in a moment. | Starlightbox is even druk. Probeer het zo meteen opnieuw. | any route that waits for a pool or queue (§11) |

The `{n}` in `too_many_attempts` is the same number as the `Retry-After` header. For 1 the Dutch says "1 seconde".

## 3. Authentication: session cookie, login, lock-out

One password for everybody who uses this installation, and a user name when one is set
([ADR 0009](../decisions/0009-login-without-proxy-settings.md)). No setting is required:

| Setting | Meaning | When it is not set |
|---|---|---|
| `STARLIGHTBOX_PASSWORD` | the password, 12 to 128 characters | see below the table |
| `STARLIGHTBOX_PASSWORD_FILE` | a file that holds it (a Docker secret); one line break at the end is dropped | |
| `STARLIGHTBOX_PASSWORD_HASH` | an argon2id PHC string (`$argon2id$v=19$m=…,t=…,p=…$…$…`), from `constellation-api hash-password` or `starlightbox hash-password` | |
| `STARLIGHTBOX_USER` | the user name | the page asks only for the password |
| `STARLIGHTBOX_SESSION_SECRET` | at least 32 random bytes in hex (`openssl rand -hex 32`) | made once, kept in `<data>/login/session-secret` |
| `STARLIGHTBOX_HTTPS_URL` | this app's https address, for the note of §3.2 | the note names no address |

- **At most one password.** The API refuses to start with two of the three, with a password outside the limits or with a
  control character in it, and with a secret in any other form. It names the setting, never its value. *Why for the
  secret:* a placeholder that stayed in a file can be 32 bytes long too, and whoever guesses it can sign a session.
- **None of the three.** The API makes a password (20 characters out of 31, 99 bits), writes it to
  `<data>/login/password` and logs at every start where it is, never what it is. Another password in that file, 12
  characters or more, works from the next start.
- **The files** have mode 600 in a folder with mode 700, and are written whole or not at all. `<data>` itself must be
  there and writable for them, else the API refuses to start: in a container without the volume they would be gone at
  the next update. With a password (or hash) and a secret configured, nothing is written, so `<data>` can be read-only.
- **In memory** there is only the argon2id hash. The password is hashed at start and `STARLIGHTBOX_PASSWORD` is taken
  out of the environment that a child process would inherit. `docker inspect` and `/proc/1/environ` still show the value
  the container started with; `STARLIGHTBOX_PASSWORD_FILE` avoids that.

### 3.1 The session cookie

| Attribute | Value |
|---|---|
| Name | `constellation_session` |
| Value | opaque to the client: `<payload>.<signature>`, both base64url without padding. Payload: issue time (Unix seconds; the top bit of its 64 says "`Secure`"), a random 128-bit session id, and two tags of 8 bytes, one of the account that is shown and one of the API key. Signature: HMAC-SHA256 over the payload with the session key |
| `Path` | `/` |
| `Max-Age` | `2592000` (30 days) |
| `HttpOnly` | always |
| `SameSite` | `Lax` |
| `Secure` | when the login came over HTTPS: a trusted `X-Forwarded-Proto: https` (§4), or an `Origin` that starts with `https://`. Not over plain HTTP: the browser would drop the cookie |
| `Domain` | not set (host-only cookie) |

- **Session key:** HMAC-SHA256 with the session secret over the password, or over `STARLIGHTBOX_PASSWORD_HASH` when
  that is the setting. So another password ends every session, and a restart ends none.
- **One account (§15).** A session belongs to the Immich account that was shown when it began, so a change of account
  ends every session. The tags are the first 8 bytes of an HMAC-SHA256 with the session key over the account's mark
  ([snapshot.md §2.5](snapshot.md#25-whose-photos-ownerjson)) and over the API key; neither can be read from the cookie.
  - While nobody can tell which account it is (Immich is away after a restart), there is nothing to show. A session made
    with the present API key then stays valid; one made with another key does not.
  - A session that began in such a time belongs to the first account that this process shows. The next request gives it
    a new cookie. A restart before that request ends it.
  - Another key of the same account ends nothing.
- **Cookies of an older version** name no account and are refused: one more login after that update.
- **Valid** means: the signature checks out with a constant-time compare, the issue time is at most 30 days old
  and not in the future (60 s of clock skew allowed), and the account is the right one.
- **Rolling.** When a request carries a valid cookie older than 24 hours, the response re-issues it with a fresh issue
  time (same session id). So a session ends after 30 days *without use*. The new cookie is `Secure` when the old one was
  (the bit in the payload): a `GET` has no `Origin`, so behind a proxy that is not trusted nothing else says it.
- **Revocation.** Sessions are stateless. `POST /logout` clears the cookie in that browser only. To end every
  session, change the password or the session secret and restart the API. A change of account ends them too, but whoever
  knows the password can sign in again.
- Two addresses of the app are two hosts for a browser, so each has its own cookie and its own login. A `Secure` cookie
  of the HTTPS address is never sent over plain HTTP.
- **One host name for both HTTPS and plain HTTP** (`https://nas.example` and `http://nas.example:2290`): cookies do not
  know ports, and a browser does not let a plain page replace a `Secure` cookie. After a login over HTTPS, a login over
  HTTP on that name does not stick. Use one of the two, or the IP address for the other.

**Missing or invalid cookie:**

| Route | Answer |
|---|---|
| `GET /` (browser navigation) | `303 See Other`, `Location: /login?next=<"/" plus the request's query string, URL-encoded>`, so the state in the URL survives the login |
| `GET /login` | the login page (it needs no cookie) |
| everything else (`/assets/…`, `/snapshots/…`, `/api/…`, unknown paths), except `/logout` and `/healthz` | `401 unauthenticated` (JSON). The client then navigates to `/login?next=<current path and query, URL-encoded>` |

A `401` never sets or clears a cookie.

### 3.2 `GET /login`

- Auth: none. Query: `next` (optional, see below).
- With a valid cookie: `303` to the validated `next`.
- Otherwise `200`, `text/html; charset=utf-8`, `Cache-Control: no-store`. A small server-rendered page in the
  language of §2's `message` (and `<html lang>`), with no JavaScript and no external resources (inline CSS only): title
  "Sign in to Starlightbox" ("Inloggen bij Starlightbox"), fields "Username" ("Gebruikersnaam"; `name="username"`,
  `autocomplete="username"`) and "Password" ("Wachtwoord"; `name="password"`, `type="password"`,
  `autocomplete="current-password"`), a hidden `next`, and a button "Sign in" ("Inloggen"). The page does not
  live in the web build because the web build sits behind the cookie.
- Without `STARLIGHTBOX_USER` there is no "Username" to see. The field is still in the form, `hidden`, with the app's
  name in it, so a password manager has a name to save the password under. The server ignores what it says.
- Every value the page echoes (the hidden `next`, the user name after a failed attempt) is HTML-escaped, attribute
  context included. *Why:* both come from the request, so an unescaped echo is a reflected XSS on the login origin.
- The page carries `Referrer-Policy: same-origin`, not the `no-referrer` of §1. *Why:* under `no-referrer` a browser
  sends `Origin: null` with a form `POST`, and the origin check (§3.5) would refuse every login.
- Over plain HTTP the page shows one extra line: "Your connection is not encrypted. Others on this network can read
  your password." ("Je verbinding is niet versleuteld. Anderen op dit netwerk kunnen je wachtwoord lezen."). With
  `STARLIGHTBOX_HTTPS_URL` its second sentence is "Use {link} for anything sensitive." ("Gebruik {link} voor gevoelige
  dingen."). Everybody who can open the page can read that address.
- The line stays away when the request came over HTTPS (§3.1, `Secure`) or has a `Sec-Fetch-Site` header. *Why that
  header:* browsers send it to https addresses and to localhost only, and a `GET` has no `Origin`. A browser from before
  2023 behind a proxy that is not trusted gets the line without need.

**`next` rule.** Accepted only when it is at most 512 characters, starts with `/`, does not start with `//` or `/\`,
and contains no control characters. Anything else becomes `/`. *Why:* an open redirect after login is a phishing aid.

### 3.3 `POST /login`

- Auth: none. Body: `application/x-www-form-urlencoded`, at most 4 KiB, with the field `password` and optionally
  `username` and `next`.
- Origin check (§3.5) first, then the lock-out check (§3.4), then the credentials. Without `STARLIGHTBOX_USER`
  any `username` is right.
- The password is always verified with argon2, also when the user name is wrong, and the user name is compared in
  constant time. *Why:* no timing difference tells a wrong user name from a wrong password.
- At most one argon2 verification runs at a time (a process-wide lock); others wait. *Why:* an argon2id hash with the
  usual 64 MiB memory cost, run in parallel by a burst of attempts, would break the API's 400 MB limit.
- The lock-out check runs again after the argon2 lock is acquired, right before the verification. *Why:* failures are
  recorded only after a verification, so a burst of parallel attempts would all pass a check made before the wait and
  then be verified one by one, far beyond the 5. A request that fails the second check answers like
  "Locked out" below.

| Outcome | Answer |
|---|---|
| Correct | `303`, `Location:` the validated `next`, `Set-Cookie` with a new session (new session id) and one with the device cookie (§3.4). The count of wrong tries of this browser or address is cleared |
| Wrong user name or password | `401`, the login page again with "The username or password is incorrect." ("Gebruikersnaam of wachtwoord klopt niet.") and the user name filled in (never the password). Without `STARLIGHTBOX_USER`: "The password is incorrect." ("Het wachtwoord klopt niet."). Counts as a failure |
| Locked out | `429`, `Retry-After: <n>`, the login page with the message of `too_many_attempts` (§2). The password is not checked, and the attempt does not count as a failure |
| Body malformed or too big | `400` or `413`, the login page with the message of `bad_request` |
| Bad origin | `403`, JSON `bad_origin` |

### 3.4 Lock-out

- **Rule:** the first 4 wrong tries cost nothing. After the 5th the next try must wait 5 s, then 10, 20, 40, and from
  the 9th on 60 s, counted from the last wrong try. A right password, or 10 minutes without a wrong one, starts the
  count again. `n` in `Retry-After` is the wait that is left, in whole seconds, at least 1.
- **Who counts together:** one client IP address (§4), an IPv6 address with the rest of its /64. Behind a proxy that is
  not in `STARLIGHTBOX_TRUSTED_PROXIES` that is everybody behind it together.
- **A browser that signed in here before counts for itself**, not with its address. It has the cookie
  `constellation_device`: the same form as §3.1 under a key of its own, `Path=/login`, 365 days, new at every login, not
  cleared by a logout. It opens nothing and gives no free tries; it only has its own count, with the same rule. *Why:*
  otherwise a stranger behind the same proxy who never stops trying would keep everybody else out for as long as they
  like, a minute at a time.
- **What an attacker gets:** 1447 tries on the first day and 1440 on every day after, per address. Behind an
  untrusted proxy all attackers together get that number. Against the 12 characters that is nothing for a random
  password, and little for one that is not on a list.
- **What an attacker can still do:** keep a browser that never signed in here out while they keep trying from the same
  address. Trusting the proxy (§4) ends that.
- **State:** in memory, per address or device a number and the time of the last wrong try. Lost on a restart; acceptable
  for one password. Entries older than 10 minutes are dropped.
- **Only `POST /login` counts.** A `401` on other routes is not a failure, nor is a try that was told to wait.

### 3.5 Origin check on `POST` routes

`POST /login`, `POST /logout`, `POST /api/cells` and `PUT /api/sources` (§13.2) refuse with `403 bad_origin` what does
not come from the app's own page. The first header that is there decides:

1. **`Sec-Fetch-Site`:** exactly `same-origin` is accepted, everything else refused. The browser compared the two
   addresses itself and a page cannot write this header, so it holds behind every proxy, also one that rewrites `Host`.
   Browsers have it since March 2023, for https addresses and localhost.
2. **`Origin`:** accepted when it is `http://` or `https://` followed by exactly the `Host` header (port included, upper
   and lower case the same). The scheme does not count: behind a proxy that ends HTTPS the API cannot know it.
3. **Neither:** accepted (`curl`, very old clients).

No setting and no `X-Forwarded-*` header has a part in this. *Why the check:* `SameSite=Lax` already keeps the cookie
off cross-site `POST`s; the origin check also stops login CSRF, which needs no cookie.

What a proxy must do: nothing for HTTPS. For plain HTTP (or browsers from before 2023) it must pass the browser's `Host`
on, port included; nginx does so with `proxy_set_header Host $http_host;`, Caddy and Traefik by themselves.

`POST /api/cells` also demands `Content-Type: application/json` (`415 bad_content_type` otherwise), which forces a CORS
preflight that the API never answers with an allow. The media type is compared case-insensitively; parameters such as
`; charset=utf-8` are allowed.

### 3.6 `POST /logout`

- Auth: none needed. Body: empty. Origin check (§3.5).
- Always `303`, `Location: /login`, `Set-Cookie: constellation_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax`
  (plus `Secure` under the same rule as §3.1).
- The web build calls it with `fetch(…, {method: 'POST'})` and then sets `location.href = '/login'`.
  It tells the other tabs of this browser over a `BroadcastChannel`, and they go to `/login` too. A page that Back
  restores from the browser's memory loads itself again, so the cookie check runs.

There is no CORS: the API sends no `Access-Control-*` headers on any route.

## 4. Trusted proxy: the `X-Forwarded-*` rule

The API reads `X-Forwarded-For` and `X-Forwarded-Proto` **only** when the TCP peer address of the request is exactly one
of the addresses in `STARLIGHTBOX_TRUSTED_PROXIES` (comma-separated IP addresses, no CIDR ranges, default empty). Give
the proxy a fixed address for that (`ipv4_address` in compose). From any other peer the headers are ignored as if
absent.

From a trusted peer:

- **Client IP** = the right-most entry of `X-Forwarded-For` (the one the proxy appended). Entries further left were
  written by the client and are never used. A missing or unparsable header → the peer address.
- **Scheme** = `X-Forwarded-Proto` when it is exactly `http` or `https`; otherwise `http`.
- `X-Forwarded-Host`, `Forwarded`, `X-Real-IP` and the identity headers of a proxy (such as `Tailscale-User-*`) are
  ignored. *Why:* nothing here needs them, and there is one login, not one per person.

The scheme feeds the cookie's `Secure` flag (§3.1) and the note on the login page (§3.2). The client IP feeds the
lock-out (§3.4). Nothing else uses them, and the origin check (§3.5) does not.

**The setting is optional.** Without it the login works behind any proxy, and `Secure` follows the browser's `Origin`.
What it adds is the visitor's own address for the lock-out. Never put the Docker gateway in it, or an address that
visitors can have themselves: with a published port, LAN visitors can arrive from the gateway, and then each of them
could write its own `X-Forwarded-For` and get new tries without end.

The API runs as **one process** (one Uvicorn worker): the lock-out counts, the argon2 lock and the size of the thumb
cache live in its memory, so a second worker would double every limit.

Uvicorn runs with `--proxy-headers` **off** (or `--forwarded-allow-ips` empty). The rule above is implemented once in
the app, so there is exactly one place that decides whom to trust.

**Tried with real proxies:** `deploy/test-proxies.sh` logs in through nginx (with `Host` kept and rewritten) and Caddy
in front of the API image, without any proxy setting.

## 5. `GET /healthz`

For an HTTP monitor. Auth: none. No cookie is read or set. Never logged at info level.

| State | Status | Body (`text/plain; charset=utf-8`) |
|---|---|---|
| everything below holds | `200` | `ok` |
| anything below fails | `503` | `degraded` |

Headers: `Cache-Control: no-store`. The body is exactly one of those two words, without a newline, and never contains
details. The reason for `degraded` goes to the API log (one line per state change, no private data).

`ok` means all of:

1. The schema check passed at start-up.
2. A `current` snapshot is loaded and its `manifest.json` is readable. It is of the account this installation shows
   (§15). So after a restart it is `degraded` until Immich has said whose the API key is.
3. Postgres answered `SELECT 1` within 2 s at the last probe.

Points 1 and 3 count only when the API has database settings. Without them `ok` is point 2 alone.

Probes run at most once per 30 s; `/healthz` answers from the last result, so calling it often costs nothing.

Not part of the check, on purpose:

- **Immich ML.** Any request to `/predict` can load the text model, which takes up to a few GB. `/healthz` never calls
  it. Search reports its own trouble (§10).
- **The Immich server**, once the account is known. Thumbnails fall back to thumbhash and cells; a slow Immich is not an
  outage of Starlightbox.
- **The cell cache.** A partly filled cache is normal (§8, status `2`).

`degraded` with status `503` (and not `200`) lets a plain HTTP monitor flag it without a keyword rule.

## 6. Web build: `GET /` and static assets

The Vite build output (`web/dist/`) is served behind the cookie.

| Path | Answer | `Cache-Control` |
|---|---|---|
| `GET /` | `index.html`, `text/html; charset=utf-8` | `no-cache` |
| `GET /assets/{file}` (Vite's hashed file names) | the file, content type from the extension | `private, max-age=31536000, immutable` |
| other files at the root of `dist/` (for example a favicon) | the file | `private, max-age=86400` |

- There is no SPA fallback: `GET /anything-else` is `404`. The state in the URL lives in the query string or the hash
  of `/`.
- Without a valid cookie: `/` redirects to the login page, the rest answers `401` (§3.1).
- `private` because the files sit behind a login; a shared cache must not keep them.
- The API serves the files with `ETag` and answers `If-None-Match` with `304`.

## 7. Snapshots

### 7.1 `GET /snapshots/{version}/{file}`

- Auth: cookie.
- `version`: one of the versions the API currently serves (`current` and up to 2 older versions whose assets are all
  still in `current`). Anything else → `404 snapshot_gone`.
- `file`: a plain file name (no `/`, no `..`) that is listed in that version's `manifest.json`, or `manifest.json`
  itself. Anything else → `404 not_found`. Format 1 lists six files ([snapshot.md
  §4.2](snapshot.md#42-files-the-file-and-section-table)): `points.bin`, `people.bin`, `ids.bin`, `thumbhash.bin`,
  `copies.bin` and `captions.json.gz`.
- A symlink is never followed: a version folder that is one, or that holds one, is not served.

| File type | `Content-Type` | Extra |
|---|---|---|
| `*.json` | `application/json` | |
| `*.bin` | `application/octet-stream` | |
| `*.json.gz` | `application/json` | `Content-Encoding: gzip`, so the browser decompresses natively and the client reads plain JSON |

For every snapshot file: `Cache-Control: private, max-age=31536000, immutable`, an `ETag`, `Content-Length`, and
`304` on a matching `If-None-Match`. A version folder never changes after the builder renamed it into place, so the
URL alone identifies the content.

The API does not compress responses on the fly (no `GZipMiddleware`). *Why:* CPU on a shared host, and the `.gz`
file must not be compressed twice. The builder writes no precompressed `.bin` files
([snapshot.md §2.1](snapshot.md#21-layout)).

`HEAD` and `Range` requests work (Starlette's `FileResponse`); the client does not need them.

If the builder deletes a version while a download from it runs, the open file stays readable until the response ends
(Linux keeps the inode); the next request for that version gets `404 snapshot_gone`.

### 7.2 `GET /api/current`

- Auth: cookie. No query.
- `200`, `application/json`, `Cache-Control: no-store`:

```json
{
  "version": "20261208T141500Z-a1b2c3",
  "manifest": "/snapshots/20261208T141500Z-a1b2c3/manifest.json",
  "versions": ["20261208T141500Z-a1b2c3", "20261207T090012Z-d4e5f6"],
  "immich": "http://immich.example:2283",
  "features": { "search": false, "similar": false, "sources": false, "map": false }
}
```

| Field | Type | Meaning |
|---|---|---|
| `version` | string | what `current` points at now |
| `manifest` | string | relative URL of that version's manifest |
| `versions` | string[] | every version the API serves, newest first, 1 to 3 entries, `version` first |
| `immich` | string | `IMMICH_PUBLIC_URL`, without a trailing slash; the client builds "Open in Immich" links as `<immich>/photos/<uuid>` |
| `features` | object | which optional parts this server has: `search` (§10.2), `similar` (§10.3) and `sources` (§13), each a boolean; `map`, the street-level map of *Map* ([map-tiles.md](map-tiles.md)) |

**`features` in the client.** `false` → the client shows no control for that part: no search by meaning (caption search
runs in the browser and stays), no "Similar photos". A missing field or key counts as `true`, except `sources`
and `map`. The client shows "Sources" only for an explicit `true`, because an older server has no such
routes, and asks for map tiles only for an explicit `true`, so a server without the key never gets a tile request.

The version strings above follow §1's pattern. Which versions the API serves, and how it finds them, is
[snapshot.md §2.4](snapshot.md#24-how-the-api-finds-the-versions-it-serves).

- No snapshot yet (first build still running) → `503 no_snapshot`, `Retry-After: 60`. A map that may not be shown, or no
  known account (§15) → `503 account_unknown`, `Retry-After: 60`.
- The API re-reads the `current` symlink every 30 s. The client may poll `/api/current` to notice a new version, at
  most once a minute; on a change it says that there is a new version and
  keeps working on its own version until the user reloads.

## 8. `POST /api/cells`

Returns the 128 px cells for up to 256 points of one snapshot version, in one response.

### 8.1 Request

- Auth: cookie. Origin check (§3.5). `Content-Type: application/json` (`415` otherwise). Body at most 16 KiB.

```json
{ "version": "20261208T141500Z-a1b2c3", "indices": [7, 42, 1093] }
```

| Field | Rule | Error |
|---|---|---|
| `version` | one of the served versions | `404 snapshot_gone` |
| `indices` | array of 1 to 256 integers | empty, not an array, or not integers → `400 bad_request`; more than 256 → `400 too_many_indices` |
| each index | `0 ≤ index < point count` of that version, and no index twice | out of range or repeated → `400 bad_index` (the whole request fails) |

Unknown extra fields → `400 bad_request`. No snapshot at all → `503 no_snapshot`. Integers are validated strictly:
`true`, `"7"` and `7.0` are not integers (`400 bad_request`). *Why:* Pydantic's default lax mode would accept them, and
Python's `bool` is an `int`.

### 8.2 Response

`200`, `Content-Type: application/octet-stream`, `Cache-Control: no-store`, `Content-Length` set. One record per
requested index, **in request order**. All integers little-endian.

**Header, 8 bytes:**

| Offset | Size | Type | Field | Value |
|---|---|---|---|---|
| 0 | 4 | 4 × u8 | `magic` | ASCII `CELL` = `43 45 4C 4C` |
| 4 | 2 | u16 | `format` | `1` |
| 6 | 2 | u16 | `count` | number of records = number of requested indices (1–256) |

**Then `count` records, back to back. Each record is a 12-byte header followed by `length` payload bytes:**

| Offset in record | Size | Type | Field | Value |
|---|---|---|---|---|
| 0 | 4 | u32 | `index` | the point index this record answers (echo of the request) |
| 4 | 1 | u8 | `status` | see below |
| 5 | 3 | 3 × u8 | `reserved` | `0`; readers ignore it |
| 8 | 4 | u32 | `length` | payload length in bytes; `0` unless `status` is `0` |
| 12 | `length` | bytes | `payload` | the cell as a complete WebP file (`RIFF…WEBP`) |

There is no padding: the next record starts at `record offset + 12 + length`. A record's offset is therefore not
aligned, which is fine for `DataView` and `Uint8Array.subarray`.

| `status` | Name | Payload | What the client does |
|---|---|---|---|
| `0` | `ok` | WebP, `length` ≥ 1 | decode (`createImageBitmap`) and put it in the texture pool |
| `1` | `none` | empty | the asset has no thumbnail in Immich: keep the thumbhash; do not ask again for this version |
| `2` | `pending` | empty | the cell cache does not have it yet: keep the thumbhash, ask again later or use `/api/thumb` on hover |
| `3` | `error` | empty | the cell exists but could not be read, or is larger than 64 KiB: keep the thumbhash, do not retry in this session |
| `4`–`255` | reserved | — | a reader treats an unknown status as `3` |

How the API tells `none` from `pending`: a point whose `thumbVersion` in `points.bin` is `0` has no thumbnail row
([snapshot.md §5](snapshot.md#5-pointsbin)), so a missing cell for it is `none`; a point whose asset is no longer
visible in Immich (§17) also answers `none` with an empty payload; a missing cell for any other point is `pending`.

**Asking again.** The web app asks for the `pending` points in view again by itself: after 30 s, then after waits twice
as long up to 5 minutes, and after 30 s again once a picture came or the view changed. It stops when none is pending or
the tab is hidden, so a library with all its cells gets no extra request.

**Reader rules.** A reader rejects the whole response when: the magic is wrong, `format` is not `1`, `count` differs
from the number of indices it sent, a record's `index` is not the index it sent at that position, or the records do not
end exactly at the end of the body. A rejected body, a network error and any non-`200` answer leave every requested
index as `pending` (status `2`): a truncated download must not mark 256 cells as "do not retry in this session". The
exceptions are `401` (go to the login page, §3.1) and `404 snapshot_gone` (offer a reload). A new format number means
a new layout; the API and web build ship together, so there is no negotiation.

**Size.** Typical cell ≈ 2.5 kB (for 128 px WebP at quality 80), so 256 cells ≈ 0.65 MB. Hard maximum:
`8 + 256 × (12 + 65,536) = 16,780,296` bytes.

**Example.** Request `{"version": "…", "indices": [7, 42]}`; index 7 has a cell of 4,812 bytes, index 42 has no
thumbnail. Body (4,844 bytes):

```
offset  bytes                                   meaning
0       43 45 4C 4C                             magic "CELL"
4       01 00                                   format 1
6       02 00                                   count 2
8       07 00 00 00                             record 1: index 7
12      00                                      status 0 (ok)
13      00 00 00                                reserved
16      CC 12 00 00                             length 4812 (0x12CC)
20      52 49 46 46 … (4,812 bytes)             WebP file, starts with "RIFF"
4832    2A 00 00 00                             record 2: index 42
4836    01                                      status 1 (none)
4837    00 00 00                                reserved
4840    00 00 00 00                             length 0
4844    (end of body)
```

Reference reader:

```js
function readCells(buf, sentIndices) {
  if (buf.byteLength < 8) throw new Error('cells: short body');
  const dv = new DataView(buf);
  const magic = String.fromCharCode(dv.getUint8(0), dv.getUint8(1), dv.getUint8(2), dv.getUint8(3));
  if (magic !== 'CELL' || dv.getUint16(4, true) !== 1) throw new Error('cells: bad header');
  const count = dv.getUint16(6, true);
  if (count !== sentIndices.length) throw new Error('cells: bad count');
  const out = [];
  let p = 8;
  for (let i = 0; i < count; i++) {
    if (p + 12 > buf.byteLength) throw new Error('cells: short body');
    const index = dv.getUint32(p, true);
    const status = dv.getUint8(p + 4);
    const length = dv.getUint32(p + 8, true);
    if (index !== sentIndices[i] || p + 12 + length > buf.byteLength) throw new Error('cells: bad record');
    out.push({ index, status: status <= 3 ? status : 3, bytes: new Uint8Array(buf, p + 12, length) });
    p += 12 + length;
  }
  if (p !== buf.byteLength) throw new Error('cells: trailing bytes');
  return out;
}
```

### 8.3 Why a length-prefixed binary and not multipart

- **Parsing.** The Worker reads it with a `DataView` in a dozen lines and no copies (`subarray` views into one
  buffer). Multipart needs a boundary scan; `Response.formData()` could do it natively, but it buffers the whole
  body, makes a `File` per part and puts the per-part metadata (index, status) into text headers that must be parsed
  again.
- **Overhead.** 12 bytes per cell against roughly 100–150 bytes of boundary and part headers per cell; at 256 cells of
  ≈ 2.5 kB that is 0.5 % against 4–6 %.
- **No boundary risk.** Binary WebP data can never collide with a length prefix.
- **Statuses fit naturally.** "No thumbnail" and "not cached yet" are a byte, not an empty part with a custom header.
- **Server side** it is one `bytes` join of files the API already reads; no multipart writer.
- **Streaming stays possible.** Because each record says its own length, a later client can read records as they
  arrive from `response.body` without changing the format. v1 reads the whole body.
- It carries no cell size or image dimensions: WebP has them in its own header and the aspect ratio is in
  `points.bin`. So the format does not change if the cell size changes (§12).

Cells are not versioned by snapshot: the cell cache is keyed by asset id, so the same cell serves every
version, and the API maps `version + index → asset id → cell file`.

## 9. `GET /api/thumb/{uuid}`

The 250 px thumbnail or the preview of one asset, fetched from Immich with the read-only key and kept in a disk
cache.

- Auth: cookie.
- Path: `uuid` (§1). Not a known asset (§1) → `404 unknown_asset`. *Why:* the API key could fetch any asset;
  only assets that a snapshot shows may pass.
- Query:

| Parameter | Rule | Error |
|---|---|---|
| `size` | `thumbnail` (default, 250 px WebP) or `preview` (Immich's preview, used by the detail panel) | `400 bad_size` |
| `v` | required; the point's thumb version from `points.bin`, a decimal integer `0 … 4294967295` | missing or not a number → `400 bad_version` |

- The disk cache is keyed by `(uuid, size, v)` (with an `-e` suffix for `edited=true` fetches). A new or edited
  thumbnail in Immich gets a new `v` in the next snapshot, so a new URL and cache key. Files of assets or thumbnail
  versions that are no longer served are deleted at start-up and in the background after each change of the served set.
  On upgrade, the first visibility query also checks for edited files if the role can read `asset_file`. Only a
  visible, unedited asset with a served version can reuse a cache file from before the upgrade.
- Cache hit → the file. Miss → `GET <immich>/api/assets/{uuid}/thumbnail?size=<size>&edited=true` with the read-only
  API key, stored (if the asset is still served), then returned. The API sends nothing else to Immich.
- **A preview in JPEG XL.** Immich v4 can write its previews as `image/jxl`, which most browsers cannot show, and its
  route has no parameter for the format. For `size=preview` the API then asks once more with `size=thumbnail`, within
  the same 15 s and the same slot. It returns that smaller image with its own `Content-Type` and caches it as the
  preview of that `v`. When the thumbnail is JPEG XL too: `502 immich_unavailable`, and the log names the format.

| Outcome | Answer |
|---|---|
| Found | `200`, the `Content-Type` Immich returned if it is `image/webp` or `image/jpeg` (anything else → `502 immich_unavailable`), `Cache-Control: private, max-age=900`, an `ETag` (revalidating after 15 minutes returns `304` while still visible, or `404 unknown_asset` once hidden) |
| Immich answers `404`, or `400` (Immich's access check answers a missing or deleted asset with `400 "Not found or no asset.view access"`) | `404 asset_gone`. Not cached |
| Immich unreachable, `5xx`, any other status (for example `401`/`403` after the key lost its permission), or no answer within 15 s | `502 immich_unavailable`, `Retry-After: 30`. Not cached; a `401`/`403` is logged as a configuration error (status only) |
| More than 4 fetches to Immich already running and the wait for a slot passes 15 s | `503 busy`, `Retry-After: 5` |

- At most 4 concurrent fetches to Immich (a thumbnail is normally fast, but can take several seconds while Immich is busy).
- The cache is capped at 2 GiB (`STARLIGHTBOX_THUMB_CACHE_BYTES`); the least recently used files go first. Writes
  are atomic (temp file + rename), so a crash never leaves half an image.
- The client asks for `thumbnail` on hover (after the cell) and `preview` in the detail panel. It never
  sends a `v` it did not read from `points.bin`.

## 10. `GET /api/search` and `GET /api/similar/{uuid}`

A server without the database settings answers `404 not_found` on both paths and reports them as `false`
in `features` (§7.2). The search field then says that search by meaning is off.

Both return the `k` nearest assets by cosine distance on Immich's `smart_search` embeddings, joined with the asset
filter (ADR 0003). Both use the same response shape. "Similar" always asks the VectorChord index `clip_index` itself.

**Search has two ways, and the settings choose one at start.** One line in the log says which.

| Settings | How | Spec |
|---|---|---|
| the database and `STARLIGHTBOX_ML_URL` | a text vector from Immich ML, and our own query | §10.2 |
| the database, without `STARLIGHTBOX_ML_URL` | Immich's own API searches, with the API key; the database says which hits may be shown | §10.4 |
| no database | off | |

### 10.1 Response

`200`, `application/json`, `Cache-Control: no-store`:

```json
{
  "k": 50,
  "results": [
    { "id": "00000000-0000-4000-8000-000000000001", "score": 0.4182 },
    { "id": "00000000-0000-4000-8000-000000000002", "score": 0.4021 }
  ]
}
```

| Field | Type | Meaning |
|---|---|---|
| `k` | integer | the `k` the API used (the requested one, or the default) |
| `results` | array, length ≤ `k` | best first |
| `results[].id` | string | asset UUID (§1) |
| `results[].score` | number | cosine similarity = `1 − (embedding <=> query)`, rounded to 4 decimals; higher is closer; in `[-1, 1]`. Always `0` for a search through Immich's API (§10.4): only the order says something |

- With a map loaded, both search paths and similar photos return only known assets (§1). This keeps photos excluded
  in Sources out of the results. Newly imported photos can appear after the next build. Before the first map,
  the database path can return visible hits for the account if stacks are available. Fewer than `k` results is normal.
- An asset folded into another star as an exact copy is not a point of any snapshot, so it
  would be left out too. The API maps a folded copy's UUID to its winner's UUID with the version's `copies.bin`
  ([snapshot.md §9](snapshot.md#9-copiesbin)) and drops the duplicate. It uses the `copies.bin` of `current`.
- `Server-Timing` header with the parts that ran, for example `embed;dur=132, db;dur=41`. Durations only, never the
  query.

### 10.2 `GET /api/search`

- Auth: cookie.
- Query: `q` (required), `k` (optional, default `50`).

| Parameter | Rule | Error |
|---|---|---|
| `q` | after trimming whitespace 1 to 200 characters; in the languages of the model | `400 bad_query` |
| `k` | integer `1 … 500` | `400 bad_k` |

This section is the way with `STARLIGHTBOX_ML_URL`; the parameters are the same for §10.4.

**Text embeddings only.** The API sends `POST /predict` to Immich's machine learning for search queries and nothing
else: the text half of the model, never an image, with a hard timeout ([ADR
0005](../decisions/0005-api-text-embedding-without-gpu-lock.md)).

**The pause file is optional.** With one configured (`STARLIGHTBOX_PAUSE_FILE`, or the older name
`STARLIGHTBOX_LOCK_STATE`; [`lock-helper.md`](lock-helper.md)), search is off while it does not say `free`. A missing,
unreadable, unknown or stale state counts as `held`, so the API never makes Immich load a model when it cannot tell.
Without a pause file nothing pauses search: both checks below count as `free`, and `search_paused` is never answered.

Steps:

1. **Pause check.** After validation, the API reads the state from the pause file. `free` → step 2. `held` → it reads
   the state again until it is `free` or 5 s have passed, without calling Immich ML. Still `held` after 5 s → `503
   search_paused`, `Retry-After: 30`. *Why the wait:* a short-lived job holds its lock for only a few
   seconds, and a search during such a moment should not fail. *Why the check:* it keeps a text model from loading
   while another program needs the GPU (ADR 0005).
2. **Text vector.** `POST <immich-ml>/predict` (multipart: `entries={"clip":{"textual":{"modelName":
   "ViT-L-16-SigLIP2-384__webli"}}}`, `text=<q>`), with a hard client timeout of 20 s. Text model only: the API never
   asks for an image embedding. One call at a time: the API serialises its `/predict` calls, so
   there is never more than one cold load. A request that waits longer than 20 s for its turn
   gets `503 busy`. Immich ML unreachable or `5xx` → `503 model_unavailable`, `Retry-After: 60`. Timeout →
   `503 model_timeout`, `Retry-After: 30`. *Why 20 s:* it leaves room for
   a slow cold load (§12 point 2), and a turn rarely waits that long.

   **The pause again, before `/predict`.** Once the search has its turn, the API reads the state again, immediately
   before it sends `/predict`. `held` → `503 search_paused`, `Retry-After: 30`, without a second wait of 5 s; the turn
   passes to the next search. *Why:* a search can wait up to 20 s for its turn, and another program can start in that
   time. What is left is the time from this check until the text model's load shows in the GPU's memory: 0.5–1 s with
   the model file cached.
3. **Search.** `ORDER BY embedding <=> $1 LIMIT k` joined with the filter, with a `statement_timeout` of 5 s and
   `vchordrq.probes = 1` as options of the connection. *Why the second:* VectorChord refuses a search without it, and
   Immich's own database setting is not in a backup, so it is gone after a restore. Postgres unreachable,
   timeout, or no free pool connection within 5 s → `503 database_unavailable`, `Retry-After: 30`.

**"Loading model…" on the page.** The API cannot see whether Immich ML has the model loaded (`MACHINE_LEARNING_MODEL_TTL
= 300` unloads it after 5 idle minutes). The client shows "Searching…" at once and switches to "Loading model…" when
there is no answer after 1 s (§12 point 3). The API never warms the model on its own; a load happens only when the user
searches.

The query text never reaches a log, an error body or `Server-Timing`.

**Worst-case duration.** Up to 5 s waiting for the pause to end, 20 s waiting for a
turn, 20 s for `/predict` and 5 s (plus up to 5 s for a pool connection) in Postgres: about 55 s. The client does not
abort a search earlier; it may drop the answer when the user has typed a new query meanwhile.

### 10.3 `GET /api/similar/{uuid}`

- Auth: cookie.
- Path: `uuid` (§1), a known asset, else `404 unknown_asset`.
- Query: `k` (optional, default `50`, `1 … 500`, else `400 bad_k`). The detail panel's "Similar photos" uses
  50.
- The asset's own embedding from `smart_search` is the query vector. No row (the asset was deleted or lost its
  embedding since the snapshot) → `404 asset_gone`.
- The asset itself is left out of `results`.
- No Immich ML call, so no pause and no `model_*` errors. Database errors as in §10.2 step 3.

### 10.4 `GET /api/search` through Immich's own API

The way without `STARLIGHTBOX_ML_URL` ([ADR 0012](../decisions/0012-search-through-immichs-own-api.md)). Parameters and
response are those of §10.2 and §10.1. Immich computes the vector of the text with the model it is set to, so there is
no address and no model to configure. The API key needs the permission `asset.read` next to those of §9 and §15.

`POST <immich>/api/search/smart`, a search that changes nothing:

```json
{"query": "a dog on the beach", "language": "en", "visibility": "timeline", "size": 66, "page": 1}
```

The client (`smart.py`) refuses to send any other method or path, and follows no redirect.

- **Language.** `en` or `nl`: the interface language as far as the server knows it, from `Accept-Language` (§2).
  Somebody who chose another language in the settings of the web app than the browser asks for, sends the browser's.
  Immich v3.3.4 to v4.0.1 accept the field, and only its `nllb` models use it.
- **Which hits come through.** Immich also searches the photos of partners who share their timeline, and members of a
  stack. A hit is shown when its star is in the current snapshot and the asset filter lets it through now: the filter of
  §10.2 step 3, with the owner of §15. A folded copy becomes its winner (§10.1). `visibility: timeline` leaves out the
  archive, locked photos and the hidden video parts of live photos, and Immich leaves out the trash. So unlike §10.2
  this way never finds an archived photo, also when the page shows the archive, and it never reports photos that are
  newer than the map.
- **When many hits fall away** the API asks for more until it has `k`: first `k + 16` hits, then up to three pages of
  1,000. After the best 3,000 hits of Immich, or when Immich has no more, it answers with what there is, which can be
  fewer than `k` or nothing. When nothing Immich found is on the map, the log says that the key may be of another
  account.
- **When that takes long.** 30 s after the search began no further page is asked, and it answers with what there is;
  with nothing yet, `503 busy`. So one search takes 90 s at most, also at an Immich that needs its full time for every
  page.
- **Order.** Immich gives no similarity, only an order: the best photo first. `score` is `0` for every result, because
  the client wants a number and an invented one would look like a similarity.
- **Pause.** With a pause file the checks of §10.2 hold here too: a wait of up to 5 s before the first request, and one
  more look right before each request, because Immich can load its model for it.
- **Limits.** Two requests to Immich at a time, 20 s wait for a turn, 30 s for each request. *Why 30 s:* a warm search
  finishes quickly and a cached model loads within a few seconds, but the very first search can take longer than
  30 s, because Immich then prepares the model for the processor. It goes on after the
  timeout, so "try again in half a minute" is right. `Server-Timing` has `immich;dur` and `db;dur` once per round.

| Immich | Answer |
|---|---|
| `401`, `403`: the key is wrong or lacks `asset.read` | `503 search_not_allowed`, no `Retry-After` |
| `400 "Smart search is not enabled"` | `503 search_switched_off`, no `Retry-After` |
| `429`, or 30 s of searching without one photo that may be shown | `503 busy` |
| `500`: what Immich says when its machine learning gives no vector | `503 model_unavailable` |
| nothing within 30 s: often a model that is still loading | `503 model_timeout` |
| not there, `502` and higher, a redirect, any other status, or an answer that is not a search result | `502 immich_unavailable` |

The log gets one line with the status or the type of the error, never the text, an id, the address or the key.

## 11. Limits, timeouts and caching at a glance

| What | Limit | When exceeded |
|---|---|---|
| `POST /login` body | 4 KiB | `413` (login page) |
| `POST /api/cells` body | 16 KiB | `413 too_large` |
| `PUT /api/sources` body | 256 KiB | `413 too_large` |
| rules per kind | 1000 (periods: 100); the file at most 1 MiB | `400 bad_request` |
| folders in `GET /api/sources` | 5000 nodes; deeper levels are cut whole | `foldersTruncated: true` |
| `GET /api/hidden` answer | reused for 300 s per version and rules, 4 kept | — |
| indices per `/api/cells` | 1–256, unique, in range | `400 too_many_indices` / `bad_index` |
| bytes per cell | 64 KiB | that record gets status `3` |
| `k` for search and similar | 1–500, default 50 | `400 bad_k` |
| `q` | 1–200 characters after trimming | `400 bad_query` |
| failed logins | from the 5th on a wait of 5, 10, 20, 40, then 60 s, per address or known browser (§3.4) | `429`, `Retry-After` |
| argon2 verifications | 1 at a time | waits |
| `/api/search/smart` requests to Immich (§10.4) | 2 at a time, 30 s each, 20 s wait for a turn, 4 per search and none after 30 s | `503 model_timeout` / `busy` |
| `/predict` calls | text model only; 1 at a time, 20 s hard timeout, 20 s wait for a turn | `503 model_timeout` / `busy` |
| pause file configured and not `free` | no `/predict` call; the API waits up to 5 s for `free` before a search and checks once more, without waiting, right before `/predict` | `503 search_paused`, `Retry-After: 30` |
| Immich thumbnail fetches | 4 at a time, 15 s timeout, 15 s wait for a slot | `502 immich_unavailable` / `503 busy` |
| Immich video streams | 4 at a time (not shared with the thumbnails), 15 s wait for a slot, 30 s without a byte from Immich, 60 s without the browser taking one; no limit on the whole answer | `502 immich_unavailable` / `503 busy` before the first byte; after it the connection is broken |
| Postgres pool | 3 connections (the role allows 8; the builder needs the rest), 5 s statement timeout, 5 s wait | `503 database_unavailable` |
| thumb disk cache | 2 GiB, LRU; stale assets pruned at start-up and on served-set changes | oldest or unserved files deleted |
| visibility check (with database) | at start-up (every 30 s until the first answer), on a new map, and every 5 minutes (5 s statement timeout) | keeps last answer, logs once |
| `/healthz` probes | once per 30 s | answers from the last result |
| `current` re-read | every 30 s | — |

| Response | `Cache-Control` |
|---|---|
| `index.html`, `GET /login` | `no-cache` / `no-store` |
| `/assets/*` (hashed) | `private, max-age=31536000, immutable` |
| `/snapshots/{version}/*` | `private, max-age=31536000, immutable` |
| `/api/thumb/{uuid}?v=` | `private, max-age=900` |
| `/api/current`, `/api/progress`, `/api/cells`, `/api/search`, `/api/similar`, `/api/sources`, `/api/hidden`, `/api/video`, `/healthz`, every error | `no-store` |

## 12. Settled points

Choices that code or another spec refers to by number.
Point 1 became §10.2.

2. **Cold load of `/predict`** (§10.2 step 2): the hard timeout and the wait for a turn are **20 s**, leaving ample
   headroom for a cold model load so `model_timeout` comes only from a stalled or far slower load.
3. **"Loading model…" after 1 s** (§10.2). Warm searches finish well under a second, while cold model loads exceed 1 s.
4. **Search backend** (§10): VectorChord with its default settings and one warm-up search per pooled connection gives
   fast top-50 search with near-exact recall.
5. **Cell size and per-cell cap** (§8): 128 px on the long side, WebP quality 80, at most 64 KiB. A cell takes 2.5 kB on
   average and about 6 kB at most.
6. **The snapshot version string** and its pattern (§1, §7.2): [snapshot.md §2.2](snapshot.md#22-version-string).
7. **The files in a version** (§7.1): the six files in the manifest's `files` plus `manifest.json`; no precompressed
   `.bin` files ([snapshot.md §2.1, §4.2](snapshot.md#21-layout)).
8. **An asset without a thumbnail** (§8.2): `thumbVersion = 0` in `points.bin` ([snapshot.md
   §5](snapshot.md#5-pointsbin)).
9. **Folded exact copies to their winner** (§10.1): `copies.bin` ([snapshot.md §9](snapshot.md#9-copiesbin)).

## 13. Sources: `GET`/`PUT /api/sources` and `GET /api/hidden`

Photos can be left out of the map by folder, album, person, period or type. The rules, their file and how the
builder applies them are in [`sources.md`](sources.md). This section is the HTTP part.

- All three routes sit behind the cookie and answer `Cache-Control: no-store`.
- They are on only when the API has database settings, like search (`features.sources`, §7.2). Off → `404 not_found`.
- Folder paths, album names and person names appear in these answers only. They never go into a log line (§1).
- A database error → `503 database_unavailable`, as in §10.2 step 3.
- The rules belong to one account ([sources.md §4](sources.md#4-writing-history-and-whose-rules)). While nobody knows
  which account is shown → `503 account_unknown`. When the rules of another account cannot be put away,
  those of this account cannot be moved back, or nobody knows any more whose they are → `503 sources_unwritable`, and
  no answer holds any rules.

### 13.1 `GET /api/sources`

- Auth: cookie. No query.
- `200`, `application/json`:

```json
{
  "state": "ok",
  "revision": 3,
  "savedAt": "2026-12-20T10:00:00Z",
  "exclude": { "folders": ["/library/old"], "albums": [], "people": [], "periods": [], "types": ["screenshot"] },
  "choices": {
    "folders": [{ "path": "/library", "count": 1200 }, { "path": "/library/old", "count": 300 }],
    "foldersTruncated": false,
    "albums": null,
    "people": [{ "key": "p:<ownerId>:<personGroupId>", "name": "Person 1", "count": 80 }],
    "types": { "video": 40, "screenshot": 12 },
    "dates": { "first": "2009-05-01", "last": "2026-12-19" }
  }
}
```

| Field | Meaning |
|---|---|
| `state` | `ok`; `missing`: no file yet, so nothing is left out; `restored`: the file is damaged and `exclude` is of its newest good copy; `corrupt`: damaged without a good copy, so `exclude` is empty and no new map comes until somebody saves ([sources.md §2](sources.md#2-the-rules-file)) |
| `revision` | the saved revision, with `restored` that of the copy, and `0` with `missing` and `corrupt`. `PUT` sends it back (§13.2) |
| `savedAt` | when that revision was saved, UTC, or `null` |
| `exclude` | the rules now in force, every kind sorted ([sources.md §2](sources.md#2-the-rules-file)) |
| `choices.folders` | every folder that holds a visible asset, with the stars at or below it, parents before children |
| `choices.foldersTruncated` | `true` when the tree had more than 5000 nodes and its deepest levels were cut |
| `choices.albums` | albums that are not deleted and hold a visible asset of the account (§15), with the number of those; `null` when the API has no `SELECT` on `album` and `album_asset`, or on `album_user` with several accounts (§15; the web app then explains the grant) |
| `choices.people` | named, visible people with their number of assets, most first; empty while Immich gives no people (§17) |
| `choices.types` | the number of videos and of screenshots |
| `choices.dates` | the first and last local day in the library, or `null` |

Counts are of visible assets ([sources.md §3](sources.md#3-what-a-rule-leaves-out)), the same set the builder reads.

### 13.2 `PUT /api/sources`

- Auth: cookie. Origin check (§3.5). `Content-Type: application/json` (`415 bad_content_type`). Body at most
  256 KiB (`413 too_large`).
- Body: exactly `{"revision": <int ≥ 0>, "exclude": {…}}`. Anything else, or an `exclude` that breaks
  [sources.md §2](sources.md#2-the-rules-file), → `400 bad_request`. The message never repeats the body.
- `revision` is the one the page read. Another revision is saved now → `409 sources_changed`; nothing is written.
  *Why:* two open tabs must not overwrite each other's choice without seeing it.
- The file cannot be written → `503 sources_unwritable`; the old rules stay in force.
- `200` with the new `state`, `revision`, `savedAt` and `exclude`, as in §13.1 without `choices`.

### 13.3 `GET /api/hidden?version=<v>`

- Auth: cookie. Query: exactly one `version` (else `400 bad_request`), one the API serves (else `404 snapshot_gone`).
- Which points of that version the current rules leave out, so the web app hides them at once. The next build leaves
  them out of the snapshot itself.
- `200`, `application/json`:

```json
{ "version": "20261208T141500Z-a1b2c3", "n": 50000, "count": 300, "albumsIgnored": 0,
  "bits": "<base64>", "revision": 3, "state": "ok" }
```

| Field | Meaning |
|---|---|
| `n` | the number of points in that version |
| `bits` | base64 of `ceil(n / 8)` bytes; point `i` is hidden when `byte[i >> 3] >> (i & 7) & 1` |
| `count` | the number of set bits |
| `albumsIgnored` | album rules this answer does not apply because the API cannot read albums (§13.1). The builder then shows no new photo ([ADR 0013](../decisions/0013-what-happens-when-a-part-of-immich-is-gone.md)) |
| `revision`, `state` | the rules the answer is for |

- Rules on people work from the map itself while Immich gives no people (§17): the points that show one of them.
- An asset that was folded into an exact copy's winner has no point; the winner hides only when a rule takes it too.
- The answer is reused for 300 s per version and rules. A new photo in an excluded folder shows until then.

## 14. `GET /api/video/{uuid}`

One video, passed on from Immich while it arrives, for the player in the detail panel. Immich's playback route
gives its transcode when there is one, else the original file.

- Auth: cookie.
- Path: `uuid` (§1). Not a known asset (§1), or a known one that is not a video (`flags` in `points.bin`,
  [snapshot.md §5](snapshot.md#5-pointsbin)) → `404 unknown_asset`, and nothing goes to Immich. *Why:* as in §9, the
  API key could fetch any asset.
- No query; there is no `v`, because nothing is cached.
- The API sends Immich one `GET <immich>/api/assets/{uuid}/video/playback` with the read-only API key, also for a
  `HEAD`, whose answer it closes before the body. It follows no redirect.
- **Headers to Immich:** `Range` and `If-Range`, nothing else of the request. Only one plain `bytes` range is passed on;
  any other `Range`, or one with an `If-Range` that is not a tag or a date, is left out, and the answer is the whole
  file (RFC 9110 allows that).
- **Headers back:** `Content-Type`, `Content-Length`, `Content-Range`, `ETag` and `Last-Modified` from Immich;
  `Accept-Ranges: bytes` and `Cache-Control: no-store` from the API. *Why `no-store`:* the URL has no version, and
  Immich can replace the file by a new transcode.

| Outcome | Answer |
|---|---|
| No range asked | `200` and the whole file |
| A range | `206` with `Content-Range`, or `200` with the whole file when Immich answers that (the file changed: `If-Range`) |
| A range outside the file | `416` with Immich's `Content-Range` and no body |
| Immich answers `404` or `400` (§9) | `404 asset_gone` |
| Immich unreachable, no headers within 30 s, any other status, a `Content-Type` that is not `video/*`, a compressed body, a `206` nobody asked for or without `Content-Range` | `502 immich_unavailable`, `Retry-After: 30`; a `401`/`403` is logged as a configuration error (status only) |
| 4 streams already running and the wait for a slot passes 15 s | `503 busy`, `Retry-After: 5` |

- **Streaming.** A chunk (at most 64 KiB) is read from Immich only after the browser has taken the one before it.
  Nothing is written to disk, and a video of any length takes a few hundred kB of memory.
- **Slots.** At most 4 streams at a time, separate from the 4 thumbnail fetches of §9, so neither holds up the other.
  A browser that closes the connection frees the slot and the connection to Immich at once, also while the request
  still waits for a slot or for Immich. *Why:* a player that seeks drops one request after another.
- **Stalls.** There is no limit on the whole answer. When Immich sends nothing for 30 s, or the browser takes nothing
  for 60 s (usually a paused video with a full buffer), the API breaks the connection. `Content-Length` tells the player
  that the answer was cut off, and it asks for the rest with a new `Range`.
- **When it does not play.** A `<video>` element does not say why it failed. The client then asks for `bytes=0-0`: an
  error answer has the reason in its body (§2); a `206` means that the browser cannot play this file, for example an
  HEVC original without a transcode.

## 15. One Immich account

An installation shows the photos of one Immich account, the *owner*. An Immich server can hold several, and the
one login of §3 must not open the others. Photos that a partner or a shared album brings into the owner's Immich are not
the owner's, so they are not shown either.

**Which account.** The first that gives an answer:

1. `STARLIGHTBOX_OWNER_ID`, the account's id. Set the same value for the API and the builder. Anything but a UUID is a
   configuration error.
2. The API key: `GET <immich>/api/users/me`, at the start. `200` with an account in it settles it. **Only `403` leads to
   point 3**: Immich says that the key lacks the permission `user.read`. After any other answer nothing is shown, and the
   API asks again (below).
3. The builder's choice. Its mark in `snapshots/owner.json` ([snapshot.md §2.5](snapshot.md#25-whose-photos-ownerjson))
   says whose photos the snapshots show; the account in the library with that mark is the owner. The builder finds the
   owner in the same order, and as its last step takes the only account that has photos. With several accounts and none
   chosen it does not build, and says what to set.

   With point 3 **the key must also see the photos**: it can be a new key of another account, also of one without photos.
   Both sides ask for up to 5 thumbnails (`GET /api/assets/{id}/thumbnail`, for which `asset.view` is enough) and stop
   as soon as half of them came. The API takes them from the current map, once for each mark. The builder takes them from
   the database, at every build, and only when it has a key; thumbnails from a mount need none. *Why half and not one:* a
   photo can be gone since the last map, and a key of another account sees what is in an album it shares. *What it cannot
   tell:* a partner with whom the account shares its whole timeline. The permission `user.read` can.

So a library of one account needs no setting.

**Until the account is known** no map, no photo, no rule and no search result comes out. `/api/current` answers `503
account_unknown` and `/api/progress` says why (§16):

| Immich's answer | `stage` |
|---|---|
| none, `429` or `5xx` | `immich` |
| `401` | `key` |
| `403`, and the key does not see the photos of the map | `account` |
| anything else: `404`, a redirect, `200` without an account | `address` |

The API asks again every 30 s, and every 10 s while somebody looks at that page. Once the account is known, it stays
known for as long as the process runs, also when Immich is away.

**A restart** starts over: nothing on disk says which account it was. While Immich is down the map stays away too, and
it comes back by itself as soon as Immich answers. Sessions stay (§3.1), and so do the pictures in the cache. *Why not
remember it:* the key can be another one since the stop, larger pictures need Immich anyway, and Immich is seldom away
for longer than its own start. With `STARLIGHTBOX_OWNER_ID` the API asks nothing, so the map is there at once.

**What it covers.**

| Part | How |
|---|---|
| `/snapshots/…`, `/api/current`, `/api/cells`, `/api/thumb`, `/api/video`, `/api/hidden` | They answer only from served versions, and no version is served when its mark is of another account, cannot be read, or is missing without proof (below). Pictures in the cache on disk are behind the same check |
| `/api/search`, `/api/similar`, `/api/sources` and the rules in `/api/hidden` | Every query has `"ownerId" = <owner>`. `constellation_core.immich.execute` refuses a statement that reads a table of Immich without it |

- **What belongs to the account** and ends with it: the sessions (§3.1) and the rules of Sources
  ([sources.md §4](sources.md#4-writing-history-and-whose-rules)).
- When the mark changes while the API runs, everything it had in memory goes at the next poll (at most 30 s). That is
  stricter than snapshot.md §2.4, where a problem with `current` keeps the old versions.
- A person Immich groups over several accounts shows under the owner's own name for them, with the owner's photos.
- A shared album is offered in §13.1 for the owner's own photos in it. An album without one is not offered, also when it
  is the owner's own empty album.
- **Album names.** A photo of the owner in an album does not mean that the owner may see the album: a partner can put it
  in one of their own. Who may open an album stands in `album_user`. With `SELECT` on that table, only albums of which
  the owner is a member are offered. Without it, albums are offered only while no other account has a photo in the
  library; else `choices.albums` is `null`.
- **No mark** (a snapshot of an older version): served only when the database says that no other account has a photo in
  this library, and the key passes the test of point 3. Until the database has answered, it is not served. Without a database and without a chosen account there
  is nothing to compare with, and it is served: that is the synthetic snapshot of the demo.
- When the owner is not known, or the map on disk may not be shown, `/api/current` and `/api/cells` answer `503
  account_unknown`, and so do the routes that read the database when they cannot tell the owner. One line in the log
  says what to set.
- No answer, error or log line holds the id of an account, except the person keys of
  [snapshot.md §4.4](snapshot.md#44-dictionary-keys-and-names), which are the owner's.

## 16. `GET /api/progress`

How far the first build is, for the page that waits for it.

- Auth: cookie, as everything in `/api/`. Never cached.
- The client asks every 3 s while the page is visible and `/api/current` says `no_snapshot` or `account_unknown`, and
  opens the map when `ready` is `true`. While there is no map each request looks for one, so it does not wait for the
  poll of §7.2.

```json
{"ready": false, "stage": "mapping", "photos": 12345, "waiting": 12, "tables": []}
```

| Field | Meaning |
|---|---|
| `ready` | `/api/current` has a version now |
| `stage` | one of the table below, or `null` when nobody has said anything: the builder of a separate container writes no note |
| `photos` | the photos on the map that is being made; `null` when not known yet |
| `waiting` | photos that Immich's smart search has not looked at yet; `null` when not known |
| `tables` | with `setup`: the tables of Immich that cannot be read |
| `version` | only with stage `version`: Immich's version, or `null` when it did not say (§17) |

| `stage` | What is going on | Who has to act |
|---|---|---|
| `starting` | no build has said anything yet | |
| `database` | Immich's database does not answer | |
| `setup` | it answers and does not let us in, or not at every table | run `starlightbox-setup` |
| `immich` | Immich has no tables yet, or its server does not answer | |
| `version` | a table or column is not what this version knows | the user: see the log |
| `key` | Immich does not accept the API key | the user: a new key |
| `address` | something answers that is not Immich (§15) | the user, when it stays: `STARLIGHTBOX_IMMICH_URL` |
| `account` | it is not clear whose photos to show | the user: see the log |
| `empty` | there is no photo yet | |
| `embeddings` | there are photos and smart search has not finished one yet | |
| `reading`, `mapping` | the build runs | |
| `paused`, `low_memory` | [lock-helper.md §8](lock-helper.md) | |
| `killed` | the build was stopped from outside, nearly always for memory | |
| `failed` | anything else | the user: see the log |
| `sources` | the rules file is damaged without a good copy ([sources.md §2](sources.md#2-the-rules-file)) | the user: see there |
| `done` | the last build ended well | |

**Where it comes from.** `starlightbox build`, which `starlightbox run` starts, writes `<data>/state/progress.json`:
`{"format": 1, "stage", "photos", "waiting", "tables", "at"}`, replaced whole at every change
(`builder/src/constellation_builder/progress.py`). The API passes on the five fields above and nothing else, and only
when they have the right shape: a stage and tables of lower-case letters and `_`, counts from 0. No id, name, path or
setting can come out. Three stages can come from the API itself. While §15 gives a reason why no account is known, that
reason is the stage, whatever the note says, and the counts are `null`. `sources` replaces `failed` when the API sees
that the rules file is damaged. And when the note is of before this start (`starting`, `done`) and §15 has no map to show, the API
itself says `account` when nobody can tell the owner, else `starting`: the build that replaces the map of another
account is next, and the counts are `null`. When `stage` is `null`, the page shows the message of `/api/current`. A later build of an existing map
writes the same file; the page then does not ask.

## 17. `GET /api/status`

How the map keeps up with Immich, for "Status" in the settings and for the notice on the map
([ADR 0013](../decisions/0013-what-happens-when-a-part-of-immich-is-gone.md)).

- Auth: cookie. `Cache-Control: no-store`. No query. It never waits for the database.
- The client asks when the map opens, every 5 minutes while the page is visible, and when "Status" opens.

```json
{
  "immich": { "version": "4.0.1", "tested": true },
  "map": { "builtAt": "2026-12-27T04:15:00Z", "waiting": 3 },
  "build": { "running": null, "ended": "2026-12-27T05:15:00Z", "result": "unchanged", "why": null, "lost": [], "failures": 0 },
  "off": [{ "part": "faces", "why": "right", "holds": false }],
  "notice": null,
  "setupCommand": true
}
```

| Field | Meaning |
|---|---|
| `immich` | Immich's version, and whether it is in the range this app was tested with (3.3.4 up to and including 4.0.x); `null` when nobody knows. It never stops anything |
| `map` | when the map that is served was made, and the photos that then waited for Immich's smart search; `null` without a map |
| `build.running` | the start of the run that is going on, or `null` |
| `build.ended` | when the last run ended; for `paused` and `low_memory`, since when |
| `build.result` | `built`, `unchanged`, `failed`, `stopped` (from outside), `paused`, `low_memory` ([lock-helper.md §8](lock-helper.md)), or `null` when there was none yet |
| `build.why` | why the last run that started failed: a `stage` of §16. It stays while later runs are `paused` or have too little memory. The API says `sources` for `failed` while the rules file is damaged without a good copy |
| `build.lost` | with it: the required parts that are gone, of `photos`, `files` and `embeddings` |
| `build.failures` | runs in a row that failed or were stopped |
| `off` | the optional parts that were gone at the last look: `faces`, `places`, `captions`, `cameras` (with exact copies), `stacks`, `albums`. The albums are left out when nobody ever gave the right to read them and no rule needs them |
| `off[].why` | `right`: the app may not read it, and that right can be given back. `missing`: a table or column is not there, or is of another type |
| `off[].holds` | a rule of §13 needs it, so new photos stay away |
| `notice` | what the map itself says: `setup` (something the map needs may not be read), `sources` (the rules file is damaged without a good copy, so no new map comes), `failing` (3 or more failures in a row, apart from `embeddings`), `held` (`holds` for a part that is `missing`), or `null` |
| `setupCommand` | `true` when this installation has the command of `deploy/immich` that gives the rights back (`STARLIGHTBOX_SETUP_COMMAND=yes`, which the one container sets), so the page may name it. Else the page says in words what to do |

**Where it comes from.** The builder writes `<data>/snapshots/status.json`, replaced whole, at the start and at the end
of every run (`builder/src/constellation_builder/state.py`). It is in `snapshots/` because the API of a two-container
installation can read only that folder and the cells. The API passes on the codes above, times and counts, and drops
everything else, so no id, name, path, host or database text can come out. Without the file, `build` has no result.

**The version** is `GET /api/server/version` on Immich, without a key. The API asks when somebody asks it, at most every
10 minutes (every minute while Immich does not answer), and waits 2 seconds at most for the whole answer. A builder that
knows Immich's address asks at every build, and waits 5 seconds at most.

**The API's own reading.** A map that exists stays served when something is lost. Thumbnails need no table. Search and
similar photos need the embeddings and the columns that say whose a photo is and whether it may be shown (`id`,
`ownerId`, `visibility`, `deletedAt`, `isOffline`, `status`); without one of those they answer `503
database_unavailable`. Each database connection looks again every 5 minutes. While the stacks are off, results that are
not on the map are left out.

**Between two builds.** When the API has the database, it checks at start-up, on a new map, and at most every 5 minutes
which assets of the current map are still visible for the account (`VISIBLE_IDS_SQL`, the same visibility rule as the
builder without requiring `smart_search`). Any asset that is no longer visible becomes unknown to `/api/thumb`,
`/api/video`, `/api/similar` and `/api/search`, answers `none` in `/api/cells`, and is pruned from the thumbnail disk
cache. A successful empty answer withholds every picture and logs a warning. A failed check keeps the last answer
and logs once per failure type. Until the first successful check after a restart the last map determines access, and
the API asks again every 30 s. While a check runs, other requests go on with the last answer.
Snapshot files, their counts and caption search remain unchanged until the builder publishes a replacement. If
the schema check fails, the API logs an error naming what failed and sets `notice: "setup"` in `/api/status` when a
read right is missing. Without a database (demo, tests) this check is off.

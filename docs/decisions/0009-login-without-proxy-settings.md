# 0009 — The login works behind any proxy without a setting, with one password

Status: accepted
Date: 2026-12-26
Refines: [ADR 0004](0004-home-network-and-vpn-one-login.md)

## Context

People run the app at home, next to their Immich. Many of them have an HTTPS reverse proxy already.
The login failed behind it: the origin check compared the scheme too, and only a proxy whose exact IP address was in
`STARLIGHTBOX_TRUSTED_PROXIES` could say that it was https. A container's address changes. They also had to make an
argon2 hash, a user name and a session secret by hand, and behind a proxy five wrong passwords locked everybody out.

This login is the only thing between a network and somebody's private photos, so a rule that is easy to get wrong in a
setting is worse than one that is a little stricter for everybody.

## Decision

1. **The browser says whether a POST is our own.** `Sec-Fetch-Site: same-origin`, else `Origin` against `Host` without
   the scheme, else (no header at all) accepted. Go's standard library has the same rule (`http.CrossOriginProtection`).
2. **`Secure` follows the login**: the browser's `Origin: https://…`, or a trusted proxy. One bit in the signed session
   keeps it for the renewals.
3. **One password**, 12 characters or more, as a setting, in a file, or made by the app at its first start. The user
   name is optional. The session secret is made and kept when it is not set. The password is part of the session key.
4. **Growing delays instead of a lock-out**: 4 free tries, then 5, 10, 20, 40 and at most 60 s after each wrong one. A
   browser that signed in before has its own count, through a second signed cookie that opens nothing.
5. **`STARLIGHTBOX_TRUSTED_PROXIES` stays**, exact addresses only, and only makes the count per visitor.

Details: [api.md §3 and §4](../specs/api.md#3-authentication-session-cookie-login-lock-out).

## What an attacker can still do

- **Guess, slowly.** 1447 passwords on the first day and 1440 on every next day, per address (IPv6: per /64). With many
  addresses, that many times more, up to what one argon2 check at a time allows. A made password has 99 bits, so this is
  hopeless. A chosen one of 12 characters that is on a list of leaked passwords is not safe: nothing checks for that.
- **Read along on plain HTTP.** The password, the session cookie and every photo. The login page says so. Whoever takes
  a session cookie can use it until it was unused for 30 days, or until the password or the secret changes. A logout
  does not end it. A cookie from before this change that was not used since is the exception: a new password alone does
  not end it, so in the first 30 days change the secret too.
- **Copy a device cookie** (from the same places as a session cookie) and get a count of its own with it: 1440 more
  tries a day, and the browser it came from then waits along. Only a right password gives such a cookie, and another
  password ends them all.
- **Keep a new browser out** by trying without end from the same address, or from behind the same untrusted proxy. A
  browser that signed in before is not affected.
- **Keep the API busy.** Every guess costs one argon2 check, one at a time. Many addresses at once make a login slow;
  the rest of the app does not wait for it.
- **Without `Sec-Fetch-Site`** (plain HTTP, or a browser from before March 2023): somebody who controls the network can
  let `http://photos.example` send a login form to `https://photos.example`, because the scheme does not count there.
  That signs the victim in to their own installation with a password the attacker must already know.
- **DNS rebinding on plain HTTP:** a page of the attacker can point its own name at the app and then passes the check.
  It has no cookie there, so it can only guess passwords, through the victim's address. The old check allowed this too.
- **Read the files.** Whoever can read `<data>/login/`, or a backup of it, has the password or can sign a session.

There is no moment without a password and no page that sets one, so being first gives nobody the app.

## Alternatives rejected, and why

- **A public base URL as a setting** (as many self-hosted apps have). One more thing to get wrong, it allows one address
  only, while a home network and a VPN are two, and the browser already knows the answer.
- **Trusting `X-Forwarded-Proto` or `X-Forwarded-Host` from everybody, or from the whole Docker network.** With a
  published port a LAN visitor can arrive from the Docker gateway, which is in that network, and could then also write
  its own `X-Forwarded-For` and get endless tries.
- **`Origin` against `Host` only.** nginx rewrites `Host` unless told otherwise, so the shortest nginx configuration
  would fail.
- **A CSRF token in the form.** It needs a cookie or state before the login, and says nothing that the two headers do
  not.
- **Growing delays without the device cookie.** Simpler, but somebody behind a shared proxy could then be kept out for
  ever by anyone who tries once a minute, because each wrong try starts the next wait.
- **Checking a right password during the wait.** Then the wait limits nothing: the attacker's right guess is let in too.
- **Refusing old session cookies after the update.** It saves about ten lines and signs everybody out once.
- **Asking for a password on the first visit** (as Immich does). Whoever comes first owns the app.
- **Signing in with the Immich account.** It sends the Immich password through this app and fails for accounts with only
  OAuth or a passkey. To look at again later.

## Consequences

- Somebody new sets nothing and reads the password from a file; every HTTPS proxy works.
- `<data>` must be writable for the API when a password or a secret is not configured. When both are configured
  it can be mounted read-only.
- A proxy for plain HTTP must pass `Host` on (api.md §3.5).
- A proxy that adds `Referrer-Policy: no-referrer` to our pages makes browsers send `Origin: null` with the form. The
  login still works, but the cookie is then not `Secure`, unless the proxy is trusted.
- The rule that still accepts cookies from before this change can go once nobody updates from a version that old.
- Going back to an older version signs everybody out once: it does not know the new session key.

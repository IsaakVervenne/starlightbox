# 0004 — Reachable on the home network and over a VPN, behind one login, never on the public internet

Status: accepted; the login itself is refined by [ADR 0009](0009-login-without-proxy-settings.md)
Date: 2026-12-08

## Context

The map can show a whole photo library. By default the Compose setup publishes the app on `127.0.0.1`, so only that
computer can reach it. Binding to a home network address can give other devices on that network access too.
People who want to open the app away from home can connect through a VPN.

## Decision

- Plain HTTP on the home network is possible. For access from outside: a VPN, or an HTTPS proxy inside it. The app is
  not made to be opened to the public internet.
- One password and an optional user name. The signed `HttpOnly`, `SameSite=Lax` session cookie lasts 30 days.
  The API renews it on use after a day and sets `Secure` when it detects HTTPS at login.
  After five wrong passwords the next try has to wait. `/healthz` is open and says only `ok` or `degraded`.

## Alternatives rejected, and why

- **Open to the internet:** not for a private photo library whose login nobody outside the project has checked.
- **VPN only:** many people want it on their home network without one.
- **No login on the home network:** everybody on that network would see every photo.

## Consequences

- On the home network the login travels as plain HTTP, unless there is an HTTPS proxy. The login page says so.
- "Open in Immich" links work only where Immich itself can be reached.

# 0012 — Search by meaning goes through Immich's own API, unless the address of its machine learning is configured

Status: accepted
Date: 2026-12-27
Adds an exception to the read-only Immich limit in [`AGENTS.md`](../../AGENTS.md).
[ADR 0005](0005-api-text-embedding-without-gpu-lock.md) stays valid for the other way.

## Context

Search by meaning gets the vector of the typed text from Immich's machine learning (`POST /predict`) and searches in
Immich's Postgres (ADR 0003, ADR 0005). That needs the address of the machine learning container and the exact name of
its model. Most people have neither at hand: Immich's compose file does not publish the port, the model is a setting
inside Immich, and with the wrong model the vectors mean nothing. The app must be installed with a key and two
passwords.

Immich's own search box uses `POST /api/search/smart`. That needs only an API key with `asset.read`, and Immich picks
the model. But it answers with ids in order and no distances, and it also searches the photos of partners.

## Decision

1. **The settings choose, not the user at search time.** With `STARLIGHTBOX_ML_URL` search works as before, pause check
   included. Without it, search goes through Immich's API. Both need the database. The log says at start which one it
   is.
2. **One request is allowed:** `POST /api/search/smart`. `smart.ALLOWED` holds that method and path. An event hook of
   the HTTP client checks every request against it right before it leaves, and no redirect is followed.
3. **Immich proposes, the database decides.** A hit is shown only when its star is in the current snapshot and the asset
   filter with the chosen account lets it through at that moment. It is the filter the other way uses.
4. **Too few left: ask for more, up to a limit.** First `k + 16` hits, then at most three pages of 1,000, and
   no further page once a search has taken 30 s. After that the user sees what there is.
5. **No invented score.** `score` is `0` for every result, and the order is Immich's.

## Alternatives rejected, and why

- **Always through Immich's API.** One way less to maintain. But it finds no archived photos and gives no scores, and a
  hit of a partner costs a round. Installations that know the address must keep their results.
- **Read the address and the model from Immich's settings.** They are in `system_metadata`, next to SMTP and OAuth
  secrets. We do not ask for access to that.
- **Fall back to the other way when one fails.** Two ways that find different photos, and nobody sees which one
  answered.
- **Trust the owner in Immich's answer** (each item has an `ownerId`). Saves a query of a few milliseconds. But the
  stack rule and the visibility would then be written a second time, and there must be one filter.
- **Look up the distances in the database.** There is no vector of the text to compare with.
- **No limit on the pages.** With a partner who has a hundred times as many photos, one search would read the whole
  library.

## Consequences

- A new installation has search by meaning without a setting, once the key has `asset.read`. That permission also lets
  the key read all details of the account's photos, which the database role can do already. Without it the page names
  the permission.
- Search uses the model Immich has, also after somebody changes it. The map follows at its next build.
- Archived photos are not found this way, and photos newer than the map are not reported.
- Somebody with few photos and a partner with very many can get fewer than 50 results for a subject that is mostly the
  partner's. The snapshot has no place for a remark on this, and the count on the page is true.
- The flat request fields are marked as deprecated in Immich v4. When they go, search answers `immich_unavailable` and
  the log says to check the version. `deploy/test-smart-search.py` shows it against a real Immich.
- Whoever adds another request to the Immich server from the API must change the allow-list, `AGENTS.md` and write a new
  decision, not only the code.

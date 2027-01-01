# 0011 — Read rights that survive a restore: through a role that every Postgres has

Status: accepted
Date: 2026-12-27

## Context

The app reads Immich's Postgres with a user that can only read. The obvious way to give that user its rights is
`GRANT SELECT … TO starlightbox_ro`. Immich backs up with a plain `pg_dump --clean --if-exists` and restores with
`--single-transaction` and `ON_ERROR_STOP=on`. A right on a table is part of the dump and a user is not. On an empty
Postgres the restore therefore stops at `role "starlightbox_ro" does not exist` and leaves nothing behind.

Nobody must find out, on the day they need their backup, that this app broke it.

## Decision

`starlightbox setup-db` gives the rights to **`pg_stat_scan_tables`**, a role that every Postgres since version 10 has,
and makes our user a **member** of it:

```sql
CREATE ROLE starlightbox_ro LOGIN CONNECTION LIMIT 8;
ALTER ROLE starlightbox_ro SET default_transaction_read_only = on;
GRANT pg_stat_scan_tables TO starlightbox_ro;
GRANT SELECT ON public.asset, … TO pg_stat_scan_tables;
```

A membership and a role's settings belong to the server, so `pg_dump` leaves them out. The dump names only
`pg_stat_scan_tables`, which the empty Postgres has too.

By itself that role allows only functions that look at how full a table is, from extensions that Immich does not
install.

The command signs in once with Immich's own user, in a container that then ends. It works in one transaction, marks the
role with a comment, and refuses to change or drop a role without that mark. `--undo` takes everything away. The
password goes to the server as a SCRAM verifier, so the server's log cannot hold it.

## Who can read those tables then

The 7 tables with photos, camera data and places, file paths, faces' boxes, people's names and birthdays, search vectors
and stacks, and the 3 of albums and who may open them:

- our user, Immich's own user and any other superuser;
- **any other user on that Postgres that is a member of `pg_stat_scan_tables` or of `pg_monitor`**, which includes it.
  That is a monitoring program, when somebody has set one up with `pg_monitor`. In a standard Immich there is none.
  Somebody with one that must not see this has to know, so `deploy/immich/README.md` says it and setup-db names every
  such user;
- nobody else. Passwords, API keys, sessions and face vectors stay closed to our user; its own check at every start
  refuses a user that can read `api_key` or `face_search`.

## Alternatives rejected, and why

- **`GRANT SELECT … TO PUBLIC`.** It survives a restore too and is easier to recognize. But then *every* user of that
  Postgres can read the photos' places and the people's names, and by default any user may connect to any database. On a
  Postgres that Immich shares with other programs, each of them could. The chosen way opens the tables to a part of
  those users only, and is never worse.
- **A right for our own user, with a warning to make the user before a restore.** The warning is needed at the moment
  nobody reads it.
- **`pg_read_all_data`.** Also only a membership, so also not in a dump, and one line. It opens everything: password
  hashes, API keys and sessions. The start-up check refuses it.
- **Immich's own database user for the app.** Nothing to set up and nothing in the dump, but a bug in this app could
  then change or delete the library. It is a superuser in a standard install.
- **Views or functions in a schema of our own.** They are in the dump with an owner and rights of their own, and Immich
  compares its schema with what it expects at every start.
- **Giving the rights again at every start of the app.** The app would need Immich's own password all the time.

## Consequences

- After a restore on a new server the user is missing and the rights are there. Running setup-db again makes the user.
- A table that an Immich update drops and makes again has lost the right. The log then names the table, and setup-db
  gives the right back. The page says it only while there is no map yet: an existing map stays, without the new photos.
- Someone who looks at the rights of a table sees `pg_stat_scan_tables` and may wonder. The comment on our role and this
  file explain it.
- `--undo` takes `SELECT` on those tables away from `pg_stat_scan_tables`, also when somebody else had given it.
- An installation that made its user by hand keeps it, with its rights. setup-db refuses to touch that user, because it
  has no mark.
- Proved with `deploy/test-one-container.py`: a real dump and restore on Postgres 14 and 19.

## Shared permissions and undo, 2026-12-29

The following rules replace the original checks and undo behaviour. Before granting anything, setup checks which
ordinary logins belong to `pg_stat_scan_tables`, including indirect members. `MEMBER` includes logins that can use
`SET ROLE` even when they do not inherit rights. Setup stops if a login would gain access, unless the operator
passes `--allow-other-readers`. A repeat run with the same grants needs no flag.

Setup and undo take the same transaction advisory lock. The login's comment identifies the database, the tables
that gained a grant and the schema if setup revoked `CREATE`. Object identifiers prevent undo from changing a
replacement table. The last installation reverses the recorded changes. If another installation remains, its login
takes over the record. Old comments identify the login alone, so undo leaves unrecorded grants in place.

Immich's Compose installation passes its database login to both the server and setup. In the standard installation
that login is a superuser. It can run migrations without the `CREATE` right that Postgres 14 gives everyone on
schema `public`. Setup revokes that public right only when the connecting user is a superuser and no other ordinary
login besides the app exists. Otherwise setup warns and leaves the schema alone. A separate migration login might
depend on the right, and naming a custom login in a schema grant would introduce another dependency in the dump.
The restriction names only PUBLIC, so a restore needs no app login.

The app warns if its login can create objects in `public`. Refusing to start would break existing installations
with hand-made logins. The app refuses write grants on the ten tables and read grants on `user`, `session`,
`shared_link`, `system_metadata`, `api_key` and `face_search` where present.

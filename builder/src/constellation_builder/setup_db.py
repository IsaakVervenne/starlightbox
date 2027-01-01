"""``starlightbox setup-db`` (ADR 0011): make the read-only database user, once, with Immich's own one.

    starlightbox setup-db               make it, or bring it up to date; safe to run again
    starlightbox setup-db --undo        remove the login and release tracked grants
    starlightbox setup-db --print-sql   show the SQL and connect to nothing

**The only code in this project that writes to Immich's database.** It manages a login and grants, and touches no
row and no table definition. Nothing that keeps running imports it, and only this command gets Immich's own password.

**Restore-safe.** A grant to our role would be in every backup Immich makes, and restoring that on an empty Postgres
stops at "role does not exist". So the tables are granted to :data:`READERS`, a role that every Postgres has, and ours
is a member of it. A membership belongs to the server and not to the database, so no backup of Immich names our role.

Settings, all from the environment. The two passwords can also come from a file, with ``_FILE`` behind the name:

- ``DB_USERNAME`` (``postgres``) and ``DB_PASSWORD``: Immich's own, as they are called in Immich's ``.env``;
- ``STARLIGHTBOX_DB_PASSWORD``: the password for the new user, which the app then signs in with;
- ``PGHOST``, ``PGPORT``, ``PGDATABASE``, ``PGUSER``: where the database is, and the name of the new user.

No password is an argument, is printed, or reaches the server in a readable form: the server gets the SCRAM verifier, so
its log cannot hold more than that.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from contextlib import suppress
from typing import Any

from constellation_core import immich

from constellation_builder.onebox import DEFAULT_ROLE, EXIT_CONFIG, SettingError, secret

EXIT_OK = 0
EXIT_FAILED = 1

#: Exists on every Postgres since 10 and opens no table by itself: it only allows a few functions that look at how full
#: a table is. ADR 0011 compares it with PUBLIC and with a grant to our own role.
READERS = "pg_stat_scan_tables"
#: What the app reads. The last three are for the albums, and the app works without them.
GRANTED = (*immich.TABLES, *immich.ALBUM_TABLES, immich.MEMBER_TABLE)
#: The comment on our role. A role without it was not made here, and is neither changed nor dropped.
MARK = "Made by starlightbox setup-db"
#: The builder uses 2 at most and the API 3; the rest is room for a second container during an update and for the check.
CONNECTIONS = 8
MIN_PASSWORD = 12
CONNECT_TIMEOUT_S = 10

_ROLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")


class SetupError(SettingError):
    """Something the user can solve. The message says what, and never holds a password."""

    def __init__(self, message: str, code: int = EXIT_FAILED) -> None:
        super().__init__(message, code)


# ---------------------------------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------------------------------


def role_name(environ: Mapping[str, str]) -> str:
    role = environ.get("PGUSER", "").strip() or DEFAULT_ROLE
    if not _ROLE_NAME.fullmatch(role) or role.startswith("pg_") or role == "public":
        raise SetupError("PGUSER may hold only a-z, 0-9 and _, and may not start with pg_", EXIT_CONFIG)
    return role


# ---------------------------------------------------------------------------------------------------------------------
# The SQL: one list for the command and for --print-sql
# ---------------------------------------------------------------------------------------------------------------------


def quoted(role: str) -> str:
    from psycopg import sql

    return sql.Identifier(role).as_string()


def rights_sql(role: str, tables: Sequence[str]) -> list[str]:
    name = quoted(role)
    statements = [
        f"ALTER ROLE {name} LOGIN INHERIT CONNECTION LIMIT {CONNECTIONS}",
        f"ALTER ROLE {name} SET default_transaction_read_only = on",
        f"GRANT {READERS} TO {name}",
    ]
    if tables:
        statements.append(f"GRANT SELECT ON {_list(tables)} TO {READERS}")
    return statements


def _list(tables: Sequence[str]) -> str:
    return ", ".join(f"public.{t}" for t in tables)


def printed_sql(role: str, *, undo: bool = False) -> str:
    """A first installation in psql. Leave decisions that need the catalogue to setup-db."""
    if undo:
        return "-- Stop the app and run starlightbox setup-db --undo to check ownership and shared grants.\n"
    name = quoted(role)
    statements = [
        f"CREATE ROLE {name} LOGIN CONNECTION LIMIT {CONNECTIONS}",
        f"COMMENT ON ROLE {name} IS '{MARK}'",
        *rights_sql(role, []),
    ]
    tables = ", ".join(f"'{t}'" for t in GRANTED)
    return (
        "-- First installation only. Run in psql as Immich's database user. Have a backup you can restore.\n"
        "-- This grants access to other members of pg_stat_scan_tables, including pg_monitor.\n"
        "-- This script skips the reader and schema checks, leaves CREATE unchanged and records no grants.\n"
        "-- Undo will leave these table grants in place. Use setup-db for the checks and reversible grants.\n"
        "\\set ON_ERROR_STOP on\nBEGIN;\n"
        + "".join(f"{statement};\n" for statement in statements)
        + f"SELECT format('GRANT SELECT ON public.%I TO {READERS}', t) FROM unnest(ARRAY[{tables}]) AS t\n"
        "WHERE to_regclass('public.' || t) IS NOT NULL \\gexec\nCOMMIT;\n"
        f"-- Enter STARLIGHTBOX_DB_PASSWORD when prompted.\n\\password {name}\n"
    )


# ---------------------------------------------------------------------------------------------------------------------
# The database
# ---------------------------------------------------------------------------------------------------------------------


def connect(environ: Mapping[str, str], user: str, password: str, *, options: str = "") -> Any:
    """A connection in autocommit. Raises ``psycopg.OperationalError``."""
    import psycopg

    return psycopg.connect(
        host=environ.get("PGHOST", ""),
        port=environ.get("PGPORT", "") or "5432",
        dbname=environ.get("PGDATABASE", ""),
        user=user,
        password=password,
        connect_timeout=CONNECT_TIMEOUT_S,
        application_name="starlightbox-setup",
        options=options,
        autocommit=True,
    )


def catalogue(cur: Any) -> dict[str, tuple[int, bool]]:
    """Object identities keep undo from revoking grants on replacement tables."""
    cur.execute(
        "SELECT relname, oid, has_table_privilege(%s, oid, 'SELECT') FROM pg_class"
        " WHERE relnamespace = 'public'::regnamespace AND relname = ANY(%s)",
        (READERS, list(GRANTED)),
    )
    return {name: (oid, granted) for name, oid, granted in cur.fetchall()}


def installation(cur: Any, role: str) -> tuple[int | None, dict[str, Any]]:
    # Serialize setup and undo so two installations cannot both claim the same grant.
    cur.execute("SET LOCAL lock_timeout = '10s'")
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('starlightbox setup-db'))")
    cur.execute("SELECT oid FROM pg_database WHERE datname = current_database()")
    database = cur.fetchone()[0]
    cur.execute("SELECT oid, shobj_description(oid, 'pg_authid') FROM pg_roles WHERE rolname = %s", (role,))
    row = cur.fetchone()
    if row is None or row[1] in (MARK, "Made by constellation setup-db"):
        return (row[0] if row else None), {"database": database, "tables": {}, "legacy": bool(row)}
    state = recorded(row[1])
    if not state:
        raise _refuse_foreign(role)
    if state["database"] != database:
        cur.execute("SELECT 1 FROM pg_database WHERE oid = %s", (state["database"],))
        if cur.fetchone():
            raise SetupError("This login belongs to another database. Check PGDATABASE and PGUSER.")
        return row[0], {"database": database, "tables": {}, "legacy": False}
    return row[0], state


def recorded(comment: str | None) -> dict[str, Any] | None:
    if comment and comment.startswith(MARK + ": "):
        with suppress(ValueError, RecursionError):
            state = json.loads(comment.removeprefix(MARK + ": "))
            if (
                isinstance(state, dict)
                and set(state) <= {"database", "tables", "schema", "legacy"}
                and type(state.get("database")) is int
                and isinstance(state.get("tables"), dict)
                and all(isinstance(k, str) and k in GRANTED and type(v) is int for k, v in state["tables"].items())
                and ("schema" not in state or type(state["schema"]) is int)
                and ("legacy" not in state or type(state["legacy"]) is bool)
            ):
                return state
    return None


def remember(cur: Any, role: str, state: dict[str, Any]) -> None:
    from psycopg import sql

    comment = sql.Literal(MARK + ": " + json.dumps(state)).as_string()
    cur.execute(f"COMMENT ON ROLE {quoted(role)} IS {comment}")


OTHERS_SQL = (
    "SELECT rolname FROM pg_roles WHERE rolcanlogin AND NOT rolsuper AND rolname <> %s"
    " AND pg_has_role(oid, %s, 'MEMBER')"
    " AND EXISTS (SELECT FROM unnest(%s::oid[]) AS t WHERE NOT has_table_privilege(oid, t, 'SELECT'))"
    " ORDER BY rolname"
)


def restrict_create(cur: Any, role: str, state: dict[str, Any]) -> str | None:
    # PUBLIC can include Immich's migration user. Only change the standard, isolated superuser installation.
    cur.execute(
        "SELECT oid, (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)"
        " AND NOT EXISTS (SELECT FROM pg_roles WHERE rolcanlogin AND NOT rolsuper AND rolname <> %s)"
        " FROM pg_namespace WHERE nspname = 'public' AND EXISTS"
        " (SELECT FROM aclexplode(nspacl) WHERE grantee = 0 AND privilege_type = 'CREATE')",
        (role,),
    )
    if row := cur.fetchone():
        if row[1]:
            cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            state["schema"] = row[0]
        else:
            return (
                "PUBLIC keeps CREATE on schema public because Immich or another login may need it."
                " The app can create objects."
            )
    return None


def _refuse_foreign(role: str) -> SetupError:
    return SetupError(
        f"There is a database user {role} already, and setup-db did not make it, so nothing was changed. Choose another"
        " name for the new user with PGUSER, for this command and for the app."
    )


def apply(conn: Any, role: str, password: str, allow: bool = False) -> tuple[bool, list[str]]:
    """Everything or nothing, in one transaction. Returns whether the role is new, and the tables it may read."""
    verifier = conn.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256").decode()
    with conn.transaction(), conn.cursor() as cur:
        oid, state = installation(cur, role)
        objects = catalogue(cur)
        tables = [t for t in GRANTED if t in objects]
        # The other tables are for a part that the map can do without; check() names it.
        needed = ("asset", "asset_file", "smart_search")
        missing = [t for t in needed if t not in tables]
        if len(missing) == len(needed):
            raise SetupError(
                "Immich has no tables in this database yet. Start Immich, open it once in the browser, and try again."
            )
        if missing:
            raise SetupError(f"This version of Immich is not supported: it has no table {', '.join(missing)}.")
        new = {t: objects[t][0] for t in tables if not objects[t][1]}
        if new:
            cur.execute(OTHERS_SQL, (role, READERS, list(new.values())))
            others = [name for (name,) in cur.fetchall()]
            if others and not allow:
                raise SetupError(
                    f"Members of {READERS} (including pg_monitor) would gain read access: {', '.join(others)}. "
                    "Nothing was changed. Run again with --allow-other-readers only if you accept this."
                )
        notice = restrict_create(cur, role, state)
        name = quoted(role)
        if oid is None:
            cur.execute(f"CREATE ROLE {name} LOGIN CONNECTION LIMIT {CONNECTIONS}")
        for statement in rights_sql(role, list(new)):
            cur.execute(statement)
        state["tables"].update(new)
        remember(cur, role, state)
        if "'" in verifier or "\\" in verifier:
            raise SetupError("The password could not be hashed.")
        cur.execute(f"ALTER ROLE {name} PASSWORD '{verifier}'")
    if notice:
        say(notice)
    return oid is None, tables


def release(cur: Any, role: str, state: dict[str, Any]) -> str | None:
    cur.execute(
        "SELECT rolname, shobj_description(oid, 'pg_authid') FROM pg_roles"
        " WHERE rolname <> %s AND NOT rolsuper AND pg_has_role(oid, %s, 'MEMBER')"
        " ORDER BY rolname",
        (role, READERS),
    )
    peers = cur.fetchall()
    objects = catalogue(cur)
    for name, comment in peers:
        other = recorded(comment)
        if other and other["database"] == state["database"]:
            merged = dict(other["tables"])
            for table, oid in state["tables"].items():
                if table not in merged or (table in objects and oid == objects[table][0]):
                    merged[table] = oid
            other["tables"] = merged
            if "schema" in state:
                other.setdefault("schema", state["schema"])
            remember(cur, name, other)
            return "Another installation still needs the shared grants. Its undo will handle them."
    if any(comment in (MARK, "Made by constellation setup-db") for _, comment in peers):
        return "An older installation may still need the grants. Shared rights stay in place."
    tables = [t for t, (oid, granted) in objects.items() if granted and state["tables"].get(t) == oid]
    if tables:
        cur.execute(f"REVOKE SELECT ON {_list(tables)} FROM {READERS}")
    if "schema" in state:
        cur.execute("SELECT 'public'::regnamespace::oid")
        if cur.fetchone()[0] == state["schema"]:
            cur.execute("GRANT CREATE ON SCHEMA public TO PUBLIC")
    return None


def undo(conn: Any, role: str) -> bool:
    """Drop only a marked login. Earlier versions did not record which grants were theirs."""
    import psycopg

    with conn.transaction(), conn.cursor() as cur:
        oid, state = installation(cur, role)
        if oid is None:
            return False
        note = release(cur, role, state)
        cur.execute(f"DROP ROLE {quoted(role)}")
    if state.get("legacy"):
        say("An older setup did not record its grants. Those grants stay in place.")
    if note:
        say(note)
    with suppress(psycopg.Error), conn.cursor() as cur:
        cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usesysid = %s", (oid,))
    return True


def check(environ: Mapping[str, str], role: str, password: str) -> tuple[immich.SchemaFacts, bool]:
    """Sign in as the new user and run the check that every build starts with. Returns what it saw, and whether the
    albums, and who may open them, can be read. Raises :class:`constellation_core.immich.SchemaError`."""
    with connect(environ, role, password, options="-c default_transaction_read_only=on") as conn, conn.cursor() as cur:
        return immich.check_schema(cur, build=True), immich.album_access(cur) is not None and immich.member_access(cur)


# ---------------------------------------------------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------------------------------------------------


def say(text: str = "") -> None:
    print(text, flush=True)


def _password(environ: Mapping[str, str], name: str) -> str:
    """The password in ``name`` or its file. Raises :class:`SetupError` for one that cannot work."""
    password = secret(environ, name)
    # libpq reads up to a NUL and leaves out the rest, without a word: the password would be a shorter one.
    if any(c < " " or "\x7f" <= c <= "\x9f" for c in password):
        raise SetupError(f"{name} holds a line break or another control character", EXIT_CONFIG)
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:
        raise SetupError(f"{name} is not UTF-8 text", EXIT_CONFIG) from None
    return password


def _admin(environ: Mapping[str, str]) -> Any:
    import psycopg

    for name in ("PGHOST", "PGDATABASE"):
        if not environ.get(name, "").strip():
            raise SetupError(f"{name} is not set", EXIT_CONFIG)
    user = environ.get("DB_USERNAME", "").strip() or "postgres"
    password = _password(environ, "DB_PASSWORD")
    if not password:
        raise SetupError(
            "DB_PASSWORD is not set: this command needs Immich's own database password, the one in Immich's .env.",
            EXIT_CONFIG,
        )
    try:
        conn = connect(environ, user, password)
    except psycopg.Error as exc:
        # libpq names the host, the user and the reason, never the password.
        raise SetupError(f"Signing in to Immich's database did not work: {str(exc).strip()}") from None
    say(f"Signed in to Immich's database as {user}, Immich's own database user. Only this command does that.")
    return conn


def make(environ: Mapping[str, str], allow: bool = False) -> None:
    import psycopg

    role = role_name(environ)
    password = _password(environ, "STARLIGHTBOX_DB_PASSWORD")
    if len(password) < MIN_PASSWORD:
        what = "is not set" if not password else f"is shorter than {MIN_PASSWORD} characters"
        raise SetupError(
            f"STARLIGHTBOX_DB_PASSWORD {what}. Make one up; you never have to type it again. For example:"
            " openssl rand -hex 24",
            EXIT_CONFIG,
        )
    if role == (environ.get("DB_USERNAME", "").strip() or "postgres"):
        raise SetupError("PGUSER is Immich's own database user; the app needs one of its own", EXIT_CONFIG)
    with _admin(environ) as conn:
        new, tables = apply(conn, role, password, allow)
    if new:
        say(f"Made a new database user, {role}, with the password from STARLIGHTBOX_DB_PASSWORD.")
    else:
        say(f"The database user {role} was there already; its password and rights are set again.")
    say(f"The setup transaction committed. Read access covers {len(tables)} tables: {', '.join(tables)}.")
    try:
        facts, albums = check(environ, role, password)
    except immich.SchemaError as exc:
        lines = "".join(f"\n  - {failure}" for failure in exc.failures)
        raise SetupError(
            f"But this version of Immich does not look as expected, so the app cannot use it yet:{lines}\n"
            "The new user stays; --undo takes it away."
        ) from None
    except psycopg.Error as exc:
        raise SetupError(
            f"Setup committed, but checking {role} failed ({type(exc).__name__}). Use --undo to remove it."
        ) from None
    off = [part for part in facts.off if part != "albums"]
    if off:
        say(f"Checked by signing in as {role}: the app can make a map, search vectors of {facts.embedding_width}.")
        say(f"This version of Immich keeps some things elsewhere, so the map goes without: {', '.join(off)}.")
    else:
        say(
            f"Checked by signing in as {role}: every table and column is there, search vectors of"
            f" {facts.embedding_width}."
        )
    if not albums:
        say("Albums cannot be read in this version of Immich, so the app may not offer them. The rest works.")
    say("Done. Start the app now; when it is running already, it notices within 5 minutes.")
    say("To remove the login: --undo")


def take_away(environ: Mapping[str, str]) -> None:
    role = role_name(environ)
    with _admin(environ) as conn:
        there = undo(conn, role)
    say(f"Removed the database user {role}." if there else f"There was no database user {role}.")


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    p = argparse.ArgumentParser(prog="starlightbox setup-db", description="Make the database login for the app.")
    p.add_argument("--undo", action="store_true", help="remove the login and release recorded grants")
    p.add_argument("--allow-other-readers", action="store_true", help="accept new readers through pg_stat_scan_tables")
    p.add_argument("--print-sql", action="store_true", help="show the SQL to run by hand, and connect to nothing")
    try:
        args = p.parse_args(list(argv))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else EXIT_CONFIG
    try:
        if args.print_sql:
            say(printed_sql(role_name(environ), undo=args.undo))
            return EXIT_OK
        import psycopg

        try:
            if args.undo:
                take_away(environ)
            else:
                make(environ, args.allow_other_readers)
        except psycopg.Error as exc:
            # Not str(exc): that can repeat the statement, and one of them holds the hash of the password.
            why = exc.diag.message_primary or type(exc).__name__
            if isinstance(exc, psycopg.errors.LockNotAvailable):
                why = f"{why}. Immich is changing its tables, as it does during an update; try again in a minute"
            # A disconnect can arrive after COMMIT, even when the client never received its reply.
            raise SetupError(f"Database error: {why}. Check the login and grants before retrying.") from None
    except SettingError as exc:
        print(f"setup-db: {exc}", file=sys.stderr, flush=True)
        return exc.code
    return EXIT_OK

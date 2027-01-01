"""``starlightbox setup-db`` without a database: what it asks, says and refuses.

``deploy/test-one-container.py`` runs it on a real Immich, with a dump and a restore.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from constellation_builder import onebox, setup_db
from constellation_core import immich

ADMIN, OURS = "immichs-own-password", "a-password-for-the-app"
ENV = {"PGHOST": "database", "PGDATABASE": "immich", "DB_PASSWORD": ADMIN, "STARLIGHTBOX_DB_PASSWORD": OURS}
VERIFIER = "SCRAM-SHA-256$4096:c2FsdA==$c3RvcmVk:c2VydmVy"
ALL = (*immich.TABLES, *immich.ALBUM_TABLES, immich.MEMBER_TABLE)


class Server:
    """As much of Postgres as the command asks for."""

    def __init__(self, tables: tuple[str, ...] = ALL, comment: str | None = "none") -> None:
        self.tables = tables
        self.role = None if comment == "none" else (4711, comment)
        self.ran: list[str] = []
        self.logins: list[tuple[str, str]] = []
        self.committed = 0
        self.others: list[str] = []
        self.peers: list[tuple[str, str | None]] = []
        self.databases: set[int] = {1}
        self.public_create: tuple[int, bool] | None = None
        self.granted: set[str] = set()
        self.pgconn = self
        self._rows: list[tuple[Any, ...]] = []

    def encrypt_password(self, password: bytes, user: bytes, algorithm: bytes) -> bytes:
        assert (password, algorithm) == (OURS.encode(), b"scram-sha-256")
        return VERIFIER.encode()

    # --- a connection that is also its own cursor
    def __enter__(self) -> Server:
        return self

    def __exit__(self, *_: Any) -> None: ...

    def cursor(self) -> Server:
        return self

    @contextmanager
    def transaction(self) -> Any:
        yield
        self.committed += 1

    def execute(self, sql: str, params: Any = None) -> None:
        if "pg_advisory_xact_lock" in sql or "FROM pg_database WHERE datname" in sql:
            self._rows = [(1,)]
        elif "FROM pg_database WHERE oid" in sql:
            self._rows = [(1,)] if params and params[0] in self.databases else []
        elif "FROM pg_class" in sql:
            self._rows = [(t, i, t in self.granted) for i, t in enumerate(self.tables)]
        elif "FROM pg_namespace" in sql:
            self._rows = [self.public_create] if self.public_create is not None else []
        elif "regnamespace::oid" in sql:
            self._rows = [(self.public_create[0] if self.public_create is not None else 2200,)]
        elif sql.startswith("SELECT rolname, shobj_description"):
            self._rows = list(self.peers)
        elif "pg_has_role" in sql:
            assert params[:2] == ("starlightbox_ro", setup_db.READERS)
            assert "MEMBER" in sql
            self._rows = [(name,) for name in self.others]
        elif "shobj_description" in sql:
            self._rows = [] if self.role is None else [self.role]
        else:
            self.ran.append(sql)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Any:
    def go(server: Server, *args: str, env: dict[str, str] | None = None) -> tuple[int, str]:
        def connect(_: Any, user: str, password: str, *, options: str = "") -> Server:
            server.logins.append((user, password))
            return server

        monkeypatch.setattr(setup_db, "connect", connect)
        monkeypatch.setattr(setup_db, "check", lambda *_: (immich.expected_schema("halfvec(768)"), True))
        code = setup_db.main(args, ENV if env is None else env)
        out = capsys.readouterr()
        said = out.out + out.err
        assert ADMIN not in said and OURS not in said and VERIFIER not in said
        return code, said

    return go


def test_a_first_run_makes_the_role_and_says_what_it_did(run: Any) -> None:
    server = Server()
    code, said = run(server)
    assert code == 0 and server.committed == 1
    assert server.logins == [("postgres", ADMIN)]
    assert server.ran[0].startswith("SET LOCAL lock_timeout")
    made = server.ran[1:]
    assert made[0] == 'CREATE ROLE "starlightbox_ro" LOGIN CONNECTION LIMIT 8'
    assert f"GRANT SELECT ON {', '.join(f'public.{t}' for t in ALL)} TO pg_stat_scan_tables" in made
    assert 'ALTER ROLE "starlightbox_ro" SET default_transaction_read_only = on' in made
    # The server never gets the password itself, which its log could keep.
    assert made[-1] == f"ALTER ROLE \"starlightbox_ro\" PASSWORD '{VERIFIER}'" and OURS not in "".join(made)
    for words in ("Made a new database user, starlightbox_ro", "10 tables", "vectors of 768", "--undo"):
        assert words in said


def test_other_users_who_can_read_the_tables_now_are_named(run: Any) -> None:
    server = Server()
    assert "Please note" not in run(server)[1]
    server.others = ["exporter"]
    code, said = run(server)
    assert code == 1 and "exporter" in said and "--allow-other-readers" in said
    assert server.committed == 1
    assert run(server, "--allow-other-readers")[0] == 0


def test_no_grant_names_our_role_because_a_backup_would_then_not_restore() -> None:
    # `GRANT <built-in role> TO ours` is a membership, which pg_dump leaves out; a right on a table is in every dump.
    for sql in setup_db.rights_sql("ours", ALL):
        if " ON " in sql:
            assert sql.startswith("GRANT SELECT ON public.") and sql.endswith(f" TO {setup_db.READERS}")


def test_a_second_run_sets_the_same_rights_again(run: Any) -> None:
    first, second = Server(), Server(comment=setup_db.MARK)
    run(first)
    code, said = run(second)
    assert code == 0 and "was there already" in said
    assert not [s for s in second.ran if s.startswith("CREATE")]
    assert [s for s in first.ran if not s.startswith(("CREATE", "COMMENT"))] == [
        s for s in second.ran if not s.startswith("COMMENT")
    ]


@pytest.mark.parametrize("args", [(), ("--undo",)])
@pytest.mark.parametrize(
    "comment",
    [
        None,
        "somebody else's",
        f"{setup_db.MARK}: not-json",
        f'{setup_db.MARK}: {{"database": true, "tables": {{}}}}',
        f'{setup_db.MARK}: {{"database": 1, "tables": {{"asset": "bad"}}}}',
        f'{setup_db.MARK}: {{"database": 1, "tables": {{"other_table": 1}}}}',
        f'{setup_db.MARK}: {{"database": 1, "tables": {{}}, "schema": null}}',
        f'{setup_db.MARK}: {{"database": 1, "tables": {{}}, "note": "edited"}}',
    ],
)
def test_a_role_that_is_not_ours_is_left_alone(run: Any, args: tuple[str, ...], comment: str | None) -> None:
    server = Server(comment=comment)
    code, said = run(server, *args)
    assert code == 1 and "did not make it, so nothing was changed" in said
    assert server.committed == 0 and [s for s in server.ran if not s.startswith("SET LOCAL")] == []


def test_undo_transfers_to_recorded_peer_even_when_legacy_peer_sorts_first(run: Any) -> None:
    mine = f'{setup_db.MARK}: {{"database": 1, "tables": {{"asset": 0}}, "legacy": false, "schema": 2200}}'
    peer = f'{setup_db.MARK}: {{"database": 1, "tables": {{"asset": 999}}, "legacy": false}}'
    server = Server(comment=mine)
    server.granted = set(ALL)
    server.peers = [("a_legacy", "Made by constellation setup-db"), ("z_peer", peer)]
    code, said = run(server, "--undo")
    assert code == 0 and "Another installation still needs the shared grants" in said
    assert not any("REVOKE" in sql or "GRANT CREATE" in sql for sql in server.ran)
    comments = [sql for sql in server.ran if sql.startswith('COMMENT ON ROLE "z_peer" IS ')]
    assert len(comments) == 1
    assert '"asset": 0' in comments[0] and '"schema": 2200' in comments[0]


def test_other_database_is_refused_unless_that_database_was_dropped(run: Any) -> None:
    comment = f'{setup_db.MARK}: {{"database": 2, "tables": {{"asset": 0}}, "legacy": false, "schema": 2200}}'
    still_there = Server(comment=comment)
    still_there.databases = {1, 2}
    for args in ((), ("--undo",)):
        code, said = run(still_there, *args)
        assert code == 1 and "belongs to another database" in said and still_there.committed == 0

    dropped = Server(comment=comment)
    dropped.databases = {1}
    dropped.granted = set(ALL)
    code, said = run(dropped, "--undo")
    assert code == 0 and "Removed the database user starlightbox_ro" in said
    assert not any("REVOKE" in sql or "GRANT CREATE" in sql for sql in dropped.ran)


def test_make_defaults_allow_to_false(monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server()
    monkeypatch.setattr(setup_db, "connect", lambda *a, **kw: server)
    monkeypatch.setattr(setup_db, "check", lambda *_: (immich.expected_schema("halfvec(768)"), True))
    setup_db.make(ENV)
    assert server.committed == 1


def test_restrict_create_revokes_only_for_isolated_superuser(run: Any) -> None:
    isolated = Server()
    isolated.public_create = (2200, True)
    code, said = run(isolated)
    assert code == 0 and "REVOKE CREATE ON SCHEMA public FROM PUBLIC" in isolated.ran
    assert "PUBLIC keeps CREATE" not in said

    shared = Server()
    shared.public_create = (2200, False)
    code, said = run(shared)
    assert code == 0 and "REVOKE CREATE ON SCHEMA public FROM PUBLIC" not in shared.ran
    assert "PUBLIC keeps CREATE on schema public" in said


def test_undo_keeps_untracked_grants_and_ignores_a_missing_role(run: Any) -> None:
    server = Server(comment=setup_db.MARK)
    code, said = run(server, "--undo", env={k: v for k, v in ENV.items() if k != "STARLIGHTBOX_DB_PASSWORD"})
    assert code == 0 and "Removed the database user starlightbox_ro" in said
    assert not any("REVOKE" in sql for sql in server.ran)
    assert "older" in said
    again = Server()
    code, said = run(again, "--undo")
    assert code == 0 and "There was no database user" in said
    assert not [s for s in again.ran if "DROP" in s or "REVOKE" in s]


@pytest.mark.parametrize(
    ("tables", "words"),
    [((), "Immich has no tables in this database yet"), (tuple(t for t in ALL if t != "asset"), "no table asset")],
)
def test_immich_is_not_ready_or_too_old(run: Any, tables: tuple[str, ...], words: str) -> None:
    server = Server(tables)
    code, said = run(server)
    assert code == 1 and words in said and server.committed == 0


def test_an_immich_without_a_table_the_map_can_do_without(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    facts = immich.expected_schema()
    facts.grants["stack"] = immich.Grant(exists=False, select=None)

    class Later(Server):
        """``run`` puts a good check in place; this one sees the table that is not there."""

        def __enter__(self) -> Server:
            monkeypatch.setattr(setup_db, "check", lambda *_: (facts, True))
            return self

    server = Later(tuple(t for t in ALL if t != "stack"))
    code, said = run(server)
    assert code == 0 and server.committed == 1 and "public.stack" not in "".join(server.ran)
    assert "the map goes without: stacks." in said and "every table and column" not in said


def test_an_immich_without_our_album_tables_still_works(run: Any) -> None:
    code, said = run(Server(immich.TABLES))
    assert code == 0 and "7 tables" in said


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"STARLIGHTBOX_DB_PASSWORD": ""}, "STARLIGHTBOX_DB_PASSWORD is not set"),
        ({"STARLIGHTBOX_DB_PASSWORD": "short"}, "shorter than 12"),
        ({"DB_PASSWORD": ""}, "DB_PASSWORD is not set"),
        ({"PGHOST": " "}, "PGHOST is not set"),
        ({"STARLIGHTBOX_DB_PASSWORD": f"{OURS}\0and more"}, "STARLIGHTBOX_DB_PASSWORD holds a line break or another"),
        ({"STARLIGHTBOX_DB_PASSWORD": f"{OURS}\udcff"}, "STARLIGHTBOX_DB_PASSWORD is not UTF-8"),
        ({"DB_PASSWORD": f"{ADMIN}\n"}, "DB_PASSWORD holds a line break"),
        ({"PGUSER": "postgres"}, "Immich's own database user"),
        ({"PGUSER": "x; DROP ROLE y"}, "PGUSER may hold only"),
        ({"PGUSER": "pg_monitor"}, "PGUSER may hold only"),
        ({"DB_PASSWORD_FILE": "/nowhere"}, "only one of DB_PASSWORD"),
        ({"DB_PASSWORD": "", "DB_PASSWORD_FILE": "/nowhere"}, "cannot be read (FileNotFoundError)"),
    ],
)
def test_wrong_settings_name_the_variable(run: Any, change: dict[str, str], words: str) -> None:
    server = Server()
    code, said = run(server, env={**ENV, **change})
    assert code == 2 and words in said and server.ran == []


def test_a_password_can_come_from_a_file(tmp_path: Path) -> None:
    file = tmp_path / "secret"
    file.write_text(f"{OURS}\n")
    assert onebox.secret({"X_FILE": str(file)}, "X") == OURS
    assert onebox.environment({"STARLIGHTBOX_DB_PASSWORD_FILE": str(file)})["PGPASSWORD"] == OURS
    assert onebox.environment({})["STARLIGHTBOX_SETUP_COMMAND"] == "yes"  # the page may name this command


def test_printed_sql_warns_and_skips_missing_tables(run: Any) -> None:
    code, printed = run(Server(), "--print-sql", env={"PGUSER": "group"})
    assert code == 0 and 'CREATE ROLE "group"' in printed and "pg_monitor" in printed
    assert "to_regclass" in printed and r'\password "group"' in printed
    code, printed = run(Server(), "--print-sql", "--undo", env={})
    assert code == 0 and "DROP ROLE" not in printed and "--undo" in printed


def test_disconnect_after_commit_does_not_claim_rollback(run: Any) -> None:
    import psycopg

    class Disconnect(Server):
        def __exit__(self, *_: Any) -> None:
            if self.committed:
                raise psycopg.OperationalError("connection lost")

    server = Disconnect()
    code, said = run(server)
    assert server.committed == 1 and code == 1
    assert "Nothing was changed" not in said


def test_a_refused_statement_is_not_repeated(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import psycopg

    def refuse(*_: Any) -> None:
        raise psycopg.errors.InsufficientPrivilege(f"permission denied\nLINE 1: ... PASSWORD '{VERIFIER}'")

    monkeypatch.setattr(setup_db, "apply", refuse)
    code, said = run(Server())
    assert code == 1 and "Database error: InsufficientPrivilege." in said


def test_immich_is_changing_its_tables(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import psycopg

    def refuse(*_: Any) -> None:
        raise psycopg.errors.LockNotAvailable("canceling statement due to lock timeout")

    monkeypatch.setattr(setup_db, "undo", refuse)
    code, said = run(Server(), "--undo")
    assert code == 1 and "try again in a minute." in said


def test_only_the_command_can_reach_the_code_that_writes() -> None:
    root = Path(setup_db.__file__).parents[3]
    users = {
        path.name
        for folder in ("builder", "api", "core")
        for path in (root / folder / "src").rglob("*.py")
        if re.search(r"^\s*(from|import) .*\bsetup_db\b", path.read_text(), re.M)
    }
    assert users == {"onebox.py"}


# --- the settings of the one container --------------------------------------------------------------------------------


def test_one_container_needs_three_settings() -> None:
    from constellation_api.config import load_settings

    env = onebox.environment(
        {
            "STARLIGHTBOX_IMMICH_API_KEY": "k",
            "STARLIGHTBOX_PASSWORD": "one two three",
            "STARLIGHTBOX_DB_PASSWORD": OURS,
            "STARLIGHTBOX_SESSION_SECRET": "0123456789abcdef" * 4,
            # As compose passes a variable that is not set.
            "PGHOST": "",
        }
    )
    settings = load_settings(env)
    assert settings.similar and settings.search_by == "immich" and settings.host == "0.0.0.0"
    assert (env["PGHOST"], env["PGUSER"], env["PGPASSWORD"]) == ("database", "starlightbox_ro", OURS)
    # One volume: whatever is written is below the data folder.
    for path in (settings.thumb_cache, settings.sources, settings.map_file, Path(env["NUMBA_CACHE_DIR"])):
        assert path.is_relative_to("/data")


def test_a_setting_wins_over_the_default_and_folders_follow_the_data_folder() -> None:
    env = onebox.environment({"STARLIGHTBOX_DATA": "/x", "PGHOST": "db", "PGPASSWORD": "p", "NUMBA_CACHE_DIR": "/n"})
    assert (env["PGHOST"], env["PGPASSWORD"], env["NUMBA_CACHE_DIR"]) == ("db", "p", "/n")
    assert env["STARLIGHTBOX_SOURCES"] == "/x/sources/sources.json"


@pytest.mark.parametrize(("argv", "code"), [([], 2), (["nonsense"], 2), (["--help"], 0)])
def test_the_command_explains_itself(argv: list[str], code: int, capsys: pytest.CaptureFixture[str]) -> None:
    assert onebox.main(argv) == code
    out = capsys.readouterr()
    assert "setup-db" in (out.err if code else out.out)


def test_old_settings_are_resolved_once_before_defaults_and_children(caplog) -> None:
    env = onebox.environment(
        {
            "CONSTELLATION_DATA": "/old",
            "STARLIGHTBOX_DATA": "/new",
            "CONSTELLATION_PASSWORD": "do-not-print",
            "STARLIGHTBOX_PASSWORD": "",
            "CONSTELLATION_DB_PASSWORD": OURS,
            "CONSTELLATION_HOST": "example.invalid",
        }
    )
    assert env["STARLIGHTBOX_SOURCES"] == "/new/sources/sources.json"
    assert env["STARLIGHTBOX_PASSWORD"] == "do-not-print" and env["PGPASSWORD"] == OURS
    assert env["STARLIGHTBOX_HOST"] == "example.invalid"
    assert not any(k.startswith("CONSTELLATION_") for k in env)
    assert onebox.environment(env) == env
    assert len(caplog.messages) == 1
    assert "CONSTELLATION_HOST" in caplog.text and "CONSTELLATION_DB_PASSWORD" in caplog.text
    assert "CONSTELLATION_PASSWORD" in caplog.text
    for hidden in ("CONSTELLATION_DATA", "do-not-print", OURS, "example.invalid"):
        assert hidden not in caplog.text


def test_street_map_keeps_working_after_the_rename(tmp_path: Path) -> None:
    env = {"STARLIGHTBOX_DATA": str(tmp_path)}
    old = tmp_path / "map/constellation-map.pmtiles"
    new = tmp_path / "map/starlightbox-map.pmtiles"
    old.parent.mkdir()
    assert onebox.environment(env)["STARLIGHTBOX_MAP"] == str(new)
    old.touch()
    assert onebox.environment(env)["STARLIGHTBOX_MAP"] == str(old)
    assert onebox.environment(env | {"CONSTELLATION_MAP": "/custom"})["STARLIGHTBOX_MAP"] == "/custom"
    new.touch()
    assert onebox.environment(env)["STARLIGHTBOX_MAP"] == str(new)

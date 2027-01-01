"""The Immich SQL module: the schema check against a synthetic description of the schema, the asset filter
clause by clause, and the read-only guard. No test touches a database: a fake cursor answers the catalogue queries
from a :class:`SchemaFacts`."""

from __future__ import annotations

import dataclasses
import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from constellation_core import immich, snapshot
from constellation_core.immich import Grant, SchemaError, SchemaFacts

OWNER = uuid.UUID("00000000-0000-4000-8000-00000000ffff")
OTHER = uuid.UUID("00000000-0000-4000-8000-00000000eeee")
MINE = 'a."ownerId" = %(owner)s::uuid'

# --------------------------------------------------------------------------------------------------------------------
# A fake cursor that answers the schema check's catalogue queries from SchemaFacts
# --------------------------------------------------------------------------------------------------------------------


class SchemaCursor:
    create = False

    def __init__(self, facts: SchemaFacts, extra: dict[str, list[tuple[Any, ...]]] | None = None) -> None:
        self.facts = facts
        self.extra = extra or {}
        self.statements: list[str] = []
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, query: str, params: Any = None) -> None:
        self.statements.append(query)
        self._rows = self._answer(query, params)

    def _answer(self, query: str, params: Any) -> list[tuple[Any, ...]]:
        f = self.facts
        if query == immich.SHOW_READ_ONLY_SQL:
            return [(f.transaction_read_only,)]
        if query == immich.ROLE_CONFIG_SQL:
            return [(f.role_config, True)] if self.create else [(f.role_config, False)]
        if query == immich.GRANTS_SQL:
            table = params[0].removeprefix("public.")
            g = f.grants.get(table)
            if g is None or not g.exists:
                return [(False, None, None, None, None, None)]
            return [(True, g.select, g.insert, g.update, g.delete, g.truncate)]
        if query == immich.COLUMNS_SQL:
            assert tuple(params) == immich.TABLES
            return [(t, c, u) for t, cols in f.columns.items() if t in params for c, u in cols.items()]
        if query == immich.EMBEDDING_TYPE_SQL:
            return [] if f.embedding_type is None else [(f.embedding_type,)]
        if query == immich.PERSON_KEY_SQL:
            return [(f.person_key,)]
        if query in self.extra:
            return list(self.extra[query])
        raise AssertionError("unexpected statement")

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows.pop(0) if self._rows else None

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        out, self._rows = self._rows[:size], self._rows[size:]
        return out


def facts(**changes: Any) -> SchemaFacts:
    return dataclasses.replace(immich.expected_schema(), **changes)


def with_grant(table: str, **changes: Any) -> SchemaFacts:
    f = immich.expected_schema()
    f.grants[table] = dataclasses.replace(f.grants[table], **changes)
    return f


def failures_of(f: SchemaFacts) -> list[str]:
    """Through the whole path: gather from the fake cursor, judge, raise."""
    with pytest.raises(SchemaError) as info:
        immich.check_schema(SchemaCursor(f), build=True)
    assert info.value.failures == immich.schema_failures(f)
    return info.value.failures


def goes_on_without(f: SchemaFacts, *parts: str, why: str) -> list[str]:
    """The check passes, for a build too, and notes on the connection that ``parts`` are off. Returns the notes."""
    cur = SchemaCursor(f)
    got = immich.check_schema(cur, build=True)
    assert got.off == {**{p: why for p in immich.OPTIONAL_PARTS if p in parts}, "albums": immich.MISSING}
    assert immich.parts_off(cur) == {*parts, "albums"} and immich.checked(cur) is got
    return immich.schema_notes(got)


#: The parts of a table, and of a column when that has fewer, written out once more: what ADR 0013 asks for.
NEEDED = {"asset": "photos", "asset_file": "files", "smart_search": "embeddings"}
OPTIONAL = {
    "asset_exif": ("places", "captions", "cameras"),
    "asset_face": ("faces",),
    "person": ("faces",),
    "stack": ("stacks",),
}
OPTIONAL_COLUMNS = {
    ("asset", "stackId"): ("stacks",),
    ("asset_exif", "description"): ("captions",),
    **{("asset_exif", c): ("places",) for c in ("latitude", "longitude", "city", "state", "country")},
    **{("asset_exif", c): ("cameras",) for c in ("make", "model", "fileSizeInByte")},
}


def parts_of(table: str, column: str) -> tuple[str, ...]:
    """The optional parts that need a column; none when a build does."""
    return OPTIONAL_COLUMNS.get((table, column), OPTIONAL.get(table, ()))


# --------------------------------------------------------------------------------------------------------------------
# Schema check
# --------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("embedding_type", "width"),
    [
        ("vector(1024)", 1024),
        ("halfvec(1024)", 1024),
        ("vector(512)", 512),
        ("halfvec(768)", 768),
        ("vector(128)", 128),
        ("halfvec(128)", 128),
        ("vector(2048)", 2048),
        ("halfvec(4000)", 4000),
    ],
)
def test_the_embedding_of_immich_v3_and_v4_passes_at_any_width(embedding_type: str, width: int) -> None:
    f = immich.expected_schema(embedding_type)
    assert f.columns["smart_search"]["embedding"] == embedding_type.partition("(")[0]
    got = immich.check_schema(SchemaCursor(f))
    assert (got.embedding_type, got.embedding_width) == (embedding_type, width)


def test_expected_schema_passes_and_round_trips() -> None:
    cur = SchemaCursor(immich.expected_schema())
    got = immich.check_schema(cur, build=True)
    assert got == immich.expected_schema()
    assert immich.schema_failures(got) == immich.schema_notes(got) == []
    assert immich.parts_off(cur) == {"albums"}  # those need a grant of their own
    assert immich.parts_off(SchemaCursor(got)) == set()  # nothing is off before a check


def test_create_in_public_only_warns(caplog: pytest.LogCaptureFixture) -> None:
    cur = SchemaCursor(facts())
    cur.create = True
    immich.check_schema(cur, build=True)
    assert "CREATE" in caplog.text and "public" in caplog.text


def test_session_not_read_only() -> None:
    assert failures_of(facts(transaction_read_only="off")) == [
        "session is not read-only (transaction_read_only is not on)"
    ]


@pytest.mark.parametrize("config", [None, [], ["default_transaction_read_only=off"], ["statement_timeout=0"]])
def test_role_default_off(config: list[str] | None) -> None:
    assert failures_of(facts(role_config=config)) == ["role setting default_transaction_read_only is not on"]


@pytest.mark.parametrize("table", immich.TABLES)
def test_missing_select_grant(table: str) -> None:
    f = with_grant(table, select=False)
    f.columns.pop(table)
    (msg,) = failures_of(f) if table in NEEDED else goes_on_without(f, *OPTIONAL[table], why="right")
    assert msg.startswith(f"{table}: SELECT grant missing")
    # The message says what to do. A GRANT to our own role would break Immich's backup (ADR 0011).
    assert "run starlightbox-setup" in msg and "GRANT SELECT" not in msg


@pytest.mark.parametrize("table", immich.TABLES)
def test_missing_table(table: str) -> None:
    f = with_grant(table, exists=False, select=None)
    notes = failures_of(f) if table in NEEDED else goes_on_without(f, *OPTIONAL[table], why="missing")
    assert notes == [f"{table}: table missing"]


@pytest.mark.parametrize(("table", "part"), NEEDED.items())
def test_the_error_names_the_lost_part(table: str, part: str) -> None:
    for changes, why in (({"select": False}, "right"), ({"exists": False, "select": None}, "missing")):
        with pytest.raises(SchemaError) as info:
            immich.check_schema(SchemaCursor(with_grant(table, **changes)), build=True)
        assert info.value.lost == {part: why}


@pytest.mark.parametrize("privilege", immich.WRITE_PRIVILEGES)
@pytest.mark.parametrize("table", (*immich.TABLES, *immich.ALBUM_TABLES, immich.MEMBER_TABLE))
def test_write_grant(table: str, privilege: str) -> None:
    f = facts()
    f.grants[table] = Grant(True, True, **{privilege.lower(): True})
    assert failures_of(f) == [f"{table}: role has a write grant ({privilege}); it must only read"]


@pytest.mark.parametrize("table", ("user", "session", "shared_link", "system_metadata", "api_key", "face_search"))
def test_refused_table_readable(table: str) -> None:
    assert failures_of(with_grant(table, select=True)) == [f"{table}: readable, must stay refused"]


@pytest.mark.parametrize("table", immich.REFUSED_TABLES)
def test_refused_table_may_be_absent(table: str) -> None:
    f = with_grant(table, exists=False, select=None)
    assert immich.schema_failures(f) == []


REQUIRED = [(t, c) for t, cols in immich.REQUIRED_COLUMNS.items() for c in cols]


def test_required_columns_cover_all_fields() -> None:
    # Also the place and camera columns of snapshot.md §4.4, the face box columns, and for the rules path and file name.
    for column in ("city", "state", "country", "make", "model"):
        assert ("asset_exif", column) in REQUIRED
    for column in ("boundingBoxX1", "boundingBoxY1", "boundingBoxX2", "boundingBoxY2"):
        assert ("asset_face", column) in REQUIRED
    for column in ("originalPath", "originalFileName"):
        assert ("asset", column) in REQUIRED
    assert ("asset", "ownerId") in REQUIRED  # the account filter
    assert len(REQUIRED) == 51 + 5 + 2 + 1 - 3


@pytest.mark.parametrize(("table", "column"), REQUIRED)
def test_required_column_missing(table: str, column: str) -> None:
    f = immich.expected_schema()
    del f.columns[table][column]
    parts = parts_of(table, column)
    notes = goes_on_without(f, *parts, why="missing") if parts else failures_of(f)
    assert notes == [f"{table}.{column}: column missing"]


@pytest.mark.parametrize(("table", "column"), REQUIRED)
def test_required_column_wrong_type(table: str, column: str) -> None:
    f = immich.expected_schema()
    f.columns[table][column] = "secret_type_from_db"
    parts = parts_of(table, column)
    (msg,) = goes_on_without(f, *parts, why="missing") if parts else failures_of(f)
    udt = immich.REQUIRED_COLUMNS[table][column]
    assert msg == f"{table}.{column}: type is not {udt if isinstance(udt, str) else ' or '.join(udt)}"
    assert "secret_type_from_db" not in msg


def test_embedding_dimension() -> None:
    too_far = ("vector(127)", "vector(2049)", "halfvec(127)", "halfvec(4001)", "vector(0)", "vector(99999999)")
    no_width = ("vector", "halfvec", "vector()", "sparsevec(1024)", "xvector(1024)", "vector(1024)[]", "", None)
    for wrong in too_far + no_width:
        assert failures_of(facts(embedding_type=wrong)) == [
            "smart_search.embedding: not vector(N) with N 128 to 2048 or halfvec(N) with N 128 to 4000"
        ], wrong


def test_person_key() -> None:
    notes = goes_on_without(facts(person_key=["id"]), "faces", why="missing")
    assert notes == ['person: primary key is not ("ownerId", "personGroupId")']


def test_every_failure_is_reported_at_once() -> None:
    f = with_grant("asset", insert=True)
    f.transaction_read_only = "off"
    del f.columns["asset"]["width"]
    assert len(failures_of(f)) == 3


def test_no_columns_checked_without_select() -> None:
    # information_schema hides the columns of a table the role cannot read: one failure, not one per column.
    f = with_grant("asset_file", select=False)
    f.columns.pop("asset_file")
    assert len(failures_of(f)) == 1


def test_failure_message_carries_no_database_value() -> None:
    marker = "00000000-dead-4000-8000-00000000beef"
    f = facts(transaction_read_only=marker, role_config=[marker], embedding_type=marker, person_key=[marker])
    f.columns["asset"]["id"] = marker
    with pytest.raises(SchemaError) as info:
        immich.check_schema(SchemaCursor(f))
    assert marker not in str(info.value)
    assert marker not in "".join(immich.schema_notes(f))


# --------------------------------------------------------------------------------------------------------------------
# Part by part
# --------------------------------------------------------------------------------------------------------------------

#: Whose photo it is, and whether it is hidden, archived, locked or trashed. Never optional, for any reader.
PRIVACY = ("id", "ownerId", "visibility", "deletedAt", "isOffline", "status")


@pytest.mark.parametrize("build", [True, False])
@pytest.mark.parametrize("column", PRIVACY)
def test_nothing_is_read_when_nobody_can_tell_whose_or_whether_hidden(column: str, build: bool) -> None:
    for udt in (None, "text"):
        f = immich.expected_schema()
        if udt is None:
            del f.columns["asset"][column]
        else:
            f.columns["asset"][column] = udt
        cur = SchemaCursor(f)
        with pytest.raises(SchemaError):
            immich.check_schema(cur, build=build)
        assert immich.checked(cur) is None


def test_an_existing_map_needs_less_than_a_build() -> None:
    """Similar photos of the last map go on when only a build is not possible (without ``build``)."""
    f = with_grant("asset_file", select=False)
    del f.columns["asset"]["width"]
    assert len(immich.schema_failures(f)) == 2
    assert immich.check_schema(SchemaCursor(f)) == f
    for changes in ({"select": False}, {"exists": False, "select": None}):
        for table in ("asset", "smart_search"):
            with pytest.raises(SchemaError):
                immich.check_schema(SchemaCursor(with_grant(table, **changes)))
    for f in (facts(transaction_read_only="off"), with_grant("stack", insert=True), with_grant("api_key", select=True)):
        with pytest.raises(SchemaError):
            immich.check_schema(SchemaCursor(f))


def test_a_missing_right_is_named_before_a_missing_column() -> None:
    f = with_grant("asset_face", select=False)
    del f.columns["person"]["name"]
    assert f.off["faces"] == "right"
    f = with_grant("person", select=False)
    del f.columns["asset_face"]["isVisible"]
    assert f.off["faces"] == "right"


def test_the_albums_are_a_part_with_a_grant_of_their_own() -> None:
    f = immich.expected_schema()
    for table in immich.ALBUM_TABLES:
        f.grants[table] = Grant(exists=True, select=True)
    columns = [("album", c) for c in immich.ALBUM_COLUMNS]
    for keys in immich.ALBUM_KEY_COLUMNS:
        rows = {immich.ALBUM_COLUMNS_SQL: columns + [("album_asset", c) for c in keys]}
        got = immich.check_schema(SchemaCursor(f, rows))
        assert (got.album, got.off) == (immich.AlbumAccess(*keys), {})
    assert immich.check_schema(SchemaCursor(f, {immich.ALBUM_COLUMNS_SQL: columns})).off == {"albums": "missing"}
    f.grants["album"] = Grant(exists=True, select=False)
    assert immich.check_schema(SchemaCursor(f)).off == {"albums": "right"}


def after_check(f: SchemaFacts, rows: dict[str, list[tuple[Any, ...]]]) -> SchemaCursor:
    cur = SchemaCursor(f, rows)
    immich.check_schema(cur)
    cur.statements.clear()
    return cur


def test_no_statement_reads_the_stacks_while_they_are_off() -> None:
    rules = immich.exclusion(folders=["/a"])
    asked = {
        immich.NEAREST_SQL: {"owner": OWNER, "q": "[1]", "k": 1},
        immich.EMBEDDING_OF_SQL: {"owner": OWNER, "id": OWNER},
        immich.WAITING_SQL: {"owner": OWNER},
        immich.FOLDERS_SQL: {"owner": OWNER},
        immich.excluded_ids_sql(rules): rules.query_params(OWNER),
    }
    without = {sql.replace(immich.STACK_RULE, "true"): [(1, 0.5)] for sql in asked}
    cur = after_check(with_grant("stack", select=False), without)
    for sql, params in asked.items():
        immich.execute(cur, sql, params)
        assert "stack" not in cur.statements[-1] and 'a."ownerId" = %(owner)s::uuid' in cur.statements[-1]
        for clause in ("a.visibility IN ('timeline', 'archive')", 'a."deletedAt" IS NULL', "a.status = 'active'"):
            assert clause in cur.statements[-1]
    assert immich.nearest(cur, OWNER, "[1]", 1) == [(1, 0.5)]
    # Every statement of the module that reads the table does so with the rule word for word, or is the signature.
    for name, sql in STATEMENTS.items():
        assert not re.search(r"\bstack\b", sql.replace(immich.STACK_RULE, "")) or "concat_ws" in sql, name


@pytest.mark.parametrize("part", ["places", "captions", "cameras"])
def test_the_photos_are_read_without_the_columns_of_a_part(part: str) -> None:
    columns = {"places": ("latitude", "city"), "captions": ("description",), "cameras": ("make", "fileSizeInByte")}
    f = immich.expected_schema()
    del f.columns["asset_exif"][columns[part][-1]]
    sql = immich.assets_sql(off=[part])
    cur = after_check(f, {sql: [("row",)]})
    assert list(immich.iter_assets(cur, OWNER)) == [("row",)]
    select = sql[: sql.index("FROM asset a")]
    gone = {n for n, p in immich.PART_OF_COLUMN.items() if p == part}
    assert set(re.findall(r"(?<!NOT )NULL AS (\w+)", select)) == gone
    assert tuple(re.findall(r" AS (\w+)(?:,|\n)", select)) == immich.ASSET_COLUMNS
    for name, of in OPTIONAL_COLUMNS.items():
        assert (name[0] == "asset_exif" and of != (part,)) == bool(re.search(rf'\be\."?{name[1]}\b', select))


def test_without_any_of_its_parts_a_table_is_not_read() -> None:
    cur = after_check(
        with_grant("asset_exif", select=False),
        {immich.assets_sql(off=["places", "captions", "cameras"]): [("row",)]},
    )
    assert list(immich.iter_assets(cur, OWNER)) == [("row",)] and "asset_exif" not in cur.statements[0]
    for table in ("asset_face", "person"):
        cur = after_check(with_grant(table, select=False), {})
        assert list(immich.iter_faces(cur, OWNER)) == immich.fetch_people(cur, OWNER) == []
        assert immich.people_counts(cur, OWNER) == [] and cur.statements == []


def test_the_signature_without_a_part() -> None:
    def signature(f: SchemaFacts, off: list[str]) -> str:
        return immich.change_signature(after_check(f, {immich.signature_sql(off): [("asset=9:x",)]}), OWNER)

    assert signature(immich.expected_schema(), []) == "asset=9:x"  # the albums alone change nothing
    exif = ["cameras", "captions", "places"]
    assert signature(with_grant("asset_exif", select=False), exif) == "asset=9:x;off=cameras,captions,places"
    assert signature(with_grant("person", select=False), ["faces"]) == "asset=9:x;off=faces"
    assert signature(with_grant("stack", select=False), ["stacks"]) == "asset=9:x;off=stacks"
    f = immich.expected_schema()
    del f.columns["asset_exif"]["city"]
    assert signature(f, ["places"]) == "asset=9:x;off=places"
    assert "asset_exif" in immich.signature_sql(["places"]) and "asset_exif" not in immich.signature_sql(exif)
    assert "person" not in immich.signature_sql(["faces"]) and "asset_face" not in immich.signature_sql(["faces"])


def test_photos_that_nobody_can_judge_are_held_back() -> None:
    known, since = [OWNER], datetime(2026, 12, 1, tzinfo=UTC)
    on_map = "a.id = ANY(%(known)s::uuid[])"
    rule = immich.exclusion(types=["video"])

    def gate(**how: Any) -> immich.Exclusion:
        ex = immich.held_back(rule, known, **{"rules": False, "stacks": False, **how})
        for make in (immich.assets_sql, immich.embeddings_sql, immich.faces_sql):
            assert immich.unbound_tables(make(ex)) == ()
            assert where_of(make(ex)).endswith(norm(f"AND NOT (a.type = 'VIDEO') AND ({ex.gate})") if ex.gate else "')")
        assert ex.gate == "" or ex.query_params(OWNER)["known"] == known
        return ex

    assert gate() == rule
    assert gate(stacks=True).gate == f'{on_map} OR a."stackId" IS NULL'
    ex = gate(since=since)
    assert (ex.gate, ex.params["since"]) == (f'{on_map} OR a."createdAt" > %(since)s::timestamptz', since)
    # A rule that cannot be asked wins: a new photo may be the one it takes.
    for how in ({"stacks": True}, {"since": since}, {}):
        assert gate(rules=True, **how).gate == on_map
    # What waits for Immich is counted all the same.
    cur = SchemaCursor(immich.expected_schema(), {immich.waiting_sql(rule): [(4,)]})
    assert immich.count_waiting(cur, OWNER, gate(rules=True)) == 4


def test_the_version_of_immich() -> None:
    assert immich.version_in_answer(b'{"major": 4, "minor": 0, "patch": 1}') == (4, 0, 1)
    for bad in (b"", b"[]", b"{}", b'{"major": 4, "minor": 0}', b'{"major": "4", "minor": 0, "patch": 1}', b"[" * 9999):
        assert immich.version_in_answer(bad) is None
    assert immich.version_in_answer(b'{"major": true, "minor": 0, "patch": -1}') is None
    assert immich.version_of(immich.version_text((4, 0, 1))) == (4, 0, 1)
    for bad in (None, 4, "", "4.0", "v4.0.1", "4.0.1 ", "4.0.1.2", "4.0.x"):
        assert immich.version_of(bad) is None
    tested = {(3, 3, 3): False, (3, 3, 4): True, (3, 4, 3): True, (4, 0, 1): True, (4, 0, 9): True, (4, 1, 0): False}
    assert {v: immich.version_tested(v) for v in tested} == tested
    assert not immich.version_tested((5, 0, 0)) and not immich.version_tested((2, 7, 5))


def test_schema_check_only_reads_the_catalogue() -> None:
    cur = SchemaCursor(immich.expected_schema())
    immich.check_schema(cur)
    for sql in cur.statements:
        immich.check_statement(sql)
        for table in immich.TABLES:
            # Immich's tables are never read here, only named (as a parameter or a to_regclass literal).
            assert not re.search(rf"\bFROM\s+{table}\b", sql)


# --------------------------------------------------------------------------------------------------------------------
# The asset filter, clause by clause. Each test names the clause as a literal, so removing it from the SQL turns it red.
# --------------------------------------------------------------------------------------------------------------------


def norm(sql: str) -> str:
    return " ".join(sql.split())


def where_of(sql: str) -> str:
    """The outer WHERE clause (outside every parenthesis), whitespace normalised; "" when there is none."""
    s = norm(sql)
    depth = 0
    for i, ch in enumerate(s):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth == 0 and s.startswith(" WHERE ", i):
            end = s.find(" ORDER BY ", i)
            return s[i : end if end >= 0 else len(s)]
    return ""


def test_where_of_finds_the_outer_clause() -> None:
    sql = "SELECT x FROM (SELECT 1 WHERE b) t WHERE a AND (c WHERE d) ORDER BY x"
    assert where_of(sql) == " WHERE a AND (c WHERE d)"


FILTERED = {
    "assets": immich.ASSETS_SQL,
    "embeddings": immich.EMBEDDINGS_SQL,
    "faces": immich.FACES_SQL,
    "nearest": immich.NEAREST_SQL,
    "embedding_of": immich.EMBEDDING_OF_SQL,
    "visible": immich.VISIBLE_ASSETS,
}
VISIBLE_CLAUSES = {
    "account": 'a."ownerId" = %(owner)s::uuid',
    "visibility": "a.visibility IN ('timeline', 'archive')",
    "deletedAt": 'a."deletedAt" IS NULL',
    "isOffline": 'a."isOffline" = false',
    "status": "a.status = 'active'",
    "smart_search": 'EXISTS (SELECT 1 FROM smart_search vis_ss WHERE vis_ss."assetId" = a.id)',
    "stack primary": (
        '(a."stackId" IS NULL OR EXISTS (SELECT 1 FROM stack vis_st WHERE vis_st.id = a."stackId" '
        'AND vis_st."primaryAssetId" = a.id))'
    ),
}


@pytest.mark.parametrize("clause", VISIBLE_CLAUSES)
@pytest.mark.parametrize("query", FILTERED)
def test_visible_clause(query: str, clause: str) -> None:
    sql = FILTERED[query]
    assert VISIBLE_CLAUSES[clause] in (norm(sql) if query == "visible" else where_of(sql))


@pytest.mark.parametrize("clause", [c for c in VISIBLE_CLAUSES if c != "smart_search"])
def test_waiting_uses_the_filter_without_an_embedding(clause: str) -> None:
    where = where_of(immich.WAITING_SQL)
    assert VISIBLE_CLAUSES[clause] in where
    assert 'AND NOT EXISTS (SELECT 1 FROM smart_search w WHERE w."assetId" = a.id)' in where
    assert "vis_ss" not in where


def test_never_hidden_or_locked() -> None:
    for sql in (*FILTERED.values(), immich.WAITING_SQL):
        assert "'hidden'" not in sql and "'locked'" not in sql


@pytest.mark.parametrize(
    "clause",
    [
        'f."isVisible"',
        'f."deletedAt" IS NULL',
        'NOT p."isHidden"',
        'p."ownerId" = %(owner)s::uuid',
        'JOIN person p ON p."ownerId" = f."ownerId" AND p."personGroupId" = f."personGroupId"',
    ],
)
def test_face_filter_clause(clause: str) -> None:
    assert clause in norm(immich.FACES_SQL)


def test_hidden_person_is_left_out_of_people() -> None:
    assert 'WHERE NOT p."isHidden"' in norm(immich.PEOPLE_SQL)


def test_face_area_is_the_pixel_box() -> None:
    assert '(f."boundingBoxX2" - f."boundingBoxX1")::float8 * (f."boundingBoxY2" - f."boundingBoxY1")' in norm(
        immich.FACES_SQL
    )


THUMBNAIL_CLAUSES = [
    "fi.type = 'thumbnail'",
    'ORDER BY fi."isEdited" DESC LIMIT 1',
    "LEFT JOIN LATERAL",  # no thumbnail row → NULL, the asset stays
]


@pytest.mark.parametrize("clause", THUMBNAIL_CLAUSES)
def test_thumbnail_row_edited_first(clause: str) -> None:
    assert clause in norm(immich.ASSETS_SQL)


def test_exif_is_optional() -> None:
    assert 'LEFT JOIN asset_exif e ON e."assetId" = a.id' in norm(immich.ASSETS_SQL)


def test_time_columns_follow_snapshot_spec() -> None:
    sql = norm(immich.ASSETS_SQL)
    assert '(extract(epoch FROM coalesce(a."localDateTime", a."fileCreatedAt")) * 1000000)::int8 AS local_time' in sql
    assert """to_char(t."updatedAt" AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')""" in sql


def _crop_version(edited: bool, revision: int) -> int:
    # Execute the builder's expression with a fixed result for Postgres's UTC formatting.
    expr = next(expr for expr, name in immich._ASSET_SELECT if name == "thumb_updated")
    utc = """to_char(t."updatedAt" AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')"""
    query = "SELECT " + expr.replace(utc, "?") + ' FROM (SELECT ? AS "isEdited") t, (SELECT ? AS "updateId") a'
    with sqlite3.connect(":memory:") as db:
        (key,) = db.execute(query, ("2024-03-10T08:00:00.000000Z", edited, str(uuid.UUID(int=revision)))).fetchone()
    return snapshot.thumb_version(key)


def test_second_crop_renews_the_version_even_if_the_file_row_did_not_change() -> None:
    assert _crop_version(True, 1) != _crop_version(True, 2)


def test_unedited_thumbnail_keeps_the_worked_example_version() -> None:
    assert _crop_version(False, 1) == _crop_version(False, 2) == 0xC743F192


def test_asset_columns_match_the_select_list() -> None:
    sql = norm(immich.ASSETS_SQL)
    select = sql[len("SELECT ") : sql.index(" FROM asset a")]
    aliases = re.findall(r" AS (\w+)(?:,|$)", select)
    assert tuple(aliases) == immich.ASSET_COLUMNS


def test_assets_and_embeddings_share_their_order() -> None:
    assert norm(immich.ASSETS_SQL).endswith("ORDER BY a.id")
    assert norm(immich.EMBEDDINGS_SQL).endswith("ORDER BY a.id")


def test_change_signature_tells_another_width_but_not_1024() -> None:
    def signature(embedding_type: str | None) -> str:
        rows = {immich.SIGNATURE_SQL: [("smart_search=9;asset=9:x",)]}
        return immich.change_signature(SchemaCursor(facts(embedding_type=embedding_type), rows), OWNER)

    # As older versions of the app saved it, on both Immich versions: an update forces no build.
    assert signature("vector(1024)") == signature("halfvec(1024)") == "smart_search=9;asset=9:x"
    # The same number of rows after another model has done all photos: still a change.
    assert signature("halfvec(768)") == signature("vector(768)") == "smart_search=9;asset=9:x;width=768"
    assert signature("halfvec(512)") != signature("halfvec(768)")


def test_change_signature_covers_tracked_tables() -> None:
    sql = norm(immich.SIGNATURE_SQL)
    # The text around the values is the one older versions of the app saved, so a saved signature still holds.
    assert sql.startswith("SELECT concat_ws(';', 'smart_search=' || (SELECT count(*) FROM smart_search ")
    for table in ("asset", "asset_exif", "asset_file", "asset_face", "person", "stack"):
        value = f"""count(*) || ':' || coalesce(max(sig_{table}."updateId"::text), '')"""
        assert f"""'{table}=' || (SELECT {value} FROM {table} sig_{table} """ in sql
    # Each part counts the rows of the account only, and each row once: the join is on the asset's own key.
    assert sql.count('"ownerId" = %(owner)s::uuid') == 7
    assert sql.count("JOIN") == sql.count(" ON own_") == 5


# --------------------------------------------------------------------------------------------------------------------
# Queries through a cursor
# --------------------------------------------------------------------------------------------------------------------


def test_query_functions_stream_and_return() -> None:
    rows = [(i,) for i in range(5)]
    extra = {
        immich.ASSETS_SQL: rows,
        immich.WAITING_SQL: [(38,)],
        immich.SIGNATURE_SQL: [("smart_search=1;asset=1:x",)],
        immich.PEOPLE_SQL: [("o", "g", None)],
    }
    cur = SchemaCursor(immich.expected_schema(), extra)
    assert list(immich._rows(cur, immich.ASSETS_SQL, {"owner": OWNER}, batch=2)) == rows
    assert immich.count_waiting(cur, OWNER) == 38
    assert immich.change_signature(cur, OWNER) == "smart_search=1;asset=1:x"
    assert immich.fetch_people(cur, OWNER) == [("o", "g", None)]


def test_iterators_execute_at_once() -> None:
    cur = SchemaCursor(immich.expected_schema(), {immich.FACES_SQL: [], immich.EMBEDDINGS_SQL: []})
    immich.iter_faces(cur, OWNER)
    immich.iter_embeddings(cur, OWNER)
    assert cur.statements == [immich.FACES_SQL, immich.EMBEDDINGS_SQL]


def test_search_queries_take_named_parameters() -> None:
    vector = "[0.5,0.25]"
    cur = SchemaCursor(
        immich.expected_schema(),
        {
            immich.NEAREST_SQL: [("a", 0.25), ("b", 0.5)],
            immich.EMBEDDING_OF_SQL: [(vector,)],
            immich.ANY_EMBEDDING_SQL: [(vector,)],
        },
    )
    params: list[object] = []
    original = cur.execute

    def execute(query: str, p: object = None) -> None:
        params.append(p)
        original(query, p)

    cur.execute = execute  # type: ignore[method-assign]
    assert immich.nearest(cur, OWNER, vector, 7) == [("a", 0.25), ("b", 0.5)]
    assert immich.embedding_of(cur, OWNER, "x") == vector
    immich.warm_up(cur, OWNER)
    assert cur.statements == [immich.NEAREST_SQL, immich.EMBEDDING_OF_SQL, immich.ANY_EMBEDDING_SQL, immich.NEAREST_SQL]
    mine = {"owner": OWNER}
    assert params == [{**mine, "q": vector, "k": 7}, {**mine, "id": "x"}, mine, {**mine, "q": vector, "k": 1}]


def test_nearest_orders_by_the_distance_it_returns() -> None:
    # One placeholder for both: psycopg sends a repeated named parameter once, and the index answers the ORDER BY.
    sql = norm(immich.NEAREST_SQL)
    assert "SELECT a.id, ss.embedding <=> %(q)s::vector AS distance" in sql
    assert sql.endswith("ORDER BY ss.embedding <=> %(q)s::vector LIMIT %(k)s")
    assert 'JOIN asset a ON a.id = ss."assetId"' in sql
    assert where_of(immich.EMBEDDING_OF_SQL).startswith(" WHERE a.id = %(id)s AND ")


def test_embedding_of_a_gone_asset_and_a_warm_up_on_an_empty_table() -> None:
    cur = SchemaCursor(immich.expected_schema(), {immich.EMBEDDING_OF_SQL: [], immich.ANY_EMBEDDING_SQL: []})
    assert immich.embedding_of(cur, OWNER, "x") is None
    immich.warm_up(cur, OWNER)
    assert cur.statements == [immich.EMBEDDING_OF_SQL, immich.ANY_EMBEDDING_SQL]


# --------------------------------------------------------------------------------------------------------------------
# One account
# --------------------------------------------------------------------------------------------------------------------

ALBUMS = [immich.AlbumAccess(*columns) for columns in immich.ALBUM_KEY_COLUMNS]
EVERY_RULE = {
    "folders": ["/a"],
    "albums": ["c1"],
    "people": ["p:x:y"],
    "periods": [("2020-01-01", "2020-12-31")],
    "types": ["video", "screenshot"],
}


def every_statement() -> dict[str, str]:
    """Every SQL statement of the module by name: each ``*_SQL`` constant, and what each ``*_sql`` function makes, with
    and without source rules. Found by name, so a new one is in here by itself; one of another shape fails here."""
    found = {n: v for n, v in vars(immich).items() if n.endswith("_SQL") and isinstance(v, str)}
    rules = [immich.exclusion(**EVERY_RULE, album=a) for a in ALBUMS]
    for name, make in vars(immich).items():
        if not name.endswith("_sql") or not callable(make):
            continue
        if name == "signature_sql":
            found |= {f"{name} {part}": make([part]) for part in immich.OPTIONAL_PARTS}
            continue
        arguments = (
            ALBUMS if name == "albums_sql" else rules if name == "excluded_ids_sql" else [immich.NO_EXCLUSION, *rules]
        )
        found |= {f"{name} {i}": make(a) for i, a in enumerate(arguments)}
        if name == "albums_sql":
            found |= {f"{name} members {i}": make(a, True) for i, a in enumerate(arguments)}
    return found


STATEMENTS = every_statement()


def test_the_list_of_statements_is_complete() -> None:
    assert len([n for n in STATEMENTS if n.endswith("_SQL")]) == 23
    assert {n.split()[0] for n in STATEMENTS if "_sql" in n} == {
        "assets_sql",
        "embeddings_sql",
        "faces_sql",
        "waiting_sql",
        "excluded_ids_sql",
        "albums_sql",
        "signature_sql",
    }
    # And no function of the module runs SQL that is not in that list.
    source = Path(immich.__file__).read_text()
    assert not re.findall(r"""(?:_rows|_one|execute)\(cursor, f?["']""", source)
    # Nor does any other module go around the guard.
    root = Path(__file__).parents[2]
    files = [f for part in ("core", "builder", "api") for f in (root / part / "src").rglob("*.py")]
    assert len(files) > 20
    host_files = list((root / "host").glob("*.py")) if (root / "host").is_dir() else []
    for file in [*files, *host_files]:
        if file.name == "setup_db.py":
            # It writes on purpose, as Immich's own user, and reads only the catalogue. Only its command imports
            # it (test_setup_db.py).
            assert not re.search(r"\bFROM (?!pg_|unnest\(|aclexplode\(|PUBLIC\b|\{READERS\})", file.read_text())
            continue
        calls = re.findall(r"(\w+)\.(?:execute|executemany)\(", file.read_text())
        assert {c for c in calls if c != "immich"} <= ({"cursor"} if file.name == "immich.py" else set())


@pytest.mark.parametrize("name", STATEMENTS)
def test_every_statement_reads_one_account(name: str) -> None:
    sql = STATEMENTS[name]
    immich.check_statement(sql)
    loose = immich.unbound_tables(sql)
    # Which accounts there are is the one question about all of them, and its answer holds nothing else.
    assert loose == (("asset",) if name == "OWNERS_SQL" else ())
    if name == "OWNERS_SQL":
        assert norm(sql) == 'SELECT DISTINCT own."ownerId" FROM asset own ORDER BY 1'
        return
    tables = (*immich.TABLES, *immich.ALBUM_TABLES, immich.MEMBER_TABLE)
    reads = any(re.search(rf"\b(?:FROM|JOIN) {t}\b", sql) for t in tables)
    assert reads == ("%(owner)s" in sql)
    if (
        reads
    ):  # each occurrence of the filter counts: without any one of them something is loose or the test above fails
        with pytest.raises(immich.OwnerMissing):
            immich.check_owner(sql.replace('"ownerId" = %(owner)s::uuid', "true"), {"owner": OWNER})


@pytest.mark.parametrize(
    ("sql", "loose"),
    [
        ("SELECT id FROM asset", ("asset",)),
        ("SELECT a.id FROM asset a WHERE a.status = 'active'", ("asset",)),
        ('SELECT 1 FROM "asset" AS a', ("asset",)),
        ('SELECT 1 FROM public.asset a JOIN "public"."person" p ON true', ("asset", "person")),
        ("""SELECT 1 FROM asset a WHERE a.x = '"ownerId" = %(owner)s::uuid'""", ("asset",)),
        ('SELECT 1 FROM asset a -- a."ownerId" = %(owner)s::uuid', ("asset",)),
        # Bound here, forgotten there.
        ('SELECT 1 FROM asset a, person p WHERE a."ownerId" = %(owner)s::uuid', ("person",)),
        ('SELECT (SELECT count(*) FROM stack), a.id FROM asset a WHERE a."ownerId" = %(owner)s::uuid', ("stack",)),
        (
            'SELECT (SELECT count(*) FROM asset a), (SELECT count(*) FROM asset a WHERE a."ownerId" = %(owner)s::uuid)',
            ("asset",),
        ),
        # Immich groups people over accounts: the same group is not the same account.
        (
            'SELECT p.name FROM asset_face f JOIN person p ON p."personGroupId" = f."personGroupId" '
            'JOIN asset a ON a.id = f."assetId" WHERE a."ownerId" = %(owner)s::uuid',
            ("person",),
        ),
        # The filter is there and does not filter.
        (f"SELECT 1 FROM asset a WHERE {MINE} OR true", ("asset",)),
        (f"SELECT 1 FROM asset a WHERE (a.x OR {MINE})", ("asset",)),
        (f"SELECT 1 FROM asset a WHERE a.x OR a.y AND {MINE}", ("asset",)),
        (f"SELECT 1 FROM asset a WHERE NOT ({MINE})", ("asset",)),
        (f"SELECT 1 FROM asset a WHERE NOT {MINE}", ("asset",)),
        (f"SELECT 1 FROM asset a WHERE {MINE} IS NOT NULL", ("asset",)),
        (f"SELECT {MINE} FROM asset a", ("asset",)),
        (f"SELECT count(*) FILTER (WHERE {MINE}) FROM asset a", ("asset",)),
        (f"SELECT 1 FROM asset a WHERE CASE WHEN true AND {MINE} AND true THEN true ELSE true END", ("asset",)),
        (f"SELECT 1 FROM asset b LEFT JOIN asset a ON a.id = b.id AND {MINE}", ("asset",)),
        (f'SELECT 1 FROM asset a RIGHT JOIN stack s ON s.id = a."stackId" AND {MINE}', ("asset", "stack")),
        (f"SELECT 1 FROM asset b WHERE b.x OR EXISTS (SELECT 1 FROM asset a WHERE a.id = b.id AND {MINE})", ("asset",)),
        (f'SELECT 1 FROM stack s JOIN asset a ON true WHERE {MINE} AND (s.id = a."stackId" OR true)', ("stack",)),
        (f"SELECT 1 FROM asset a LEFT JOIN (stack s JOIN asset b ON true) ON {MINE}", ("asset", "stack", "asset")),
        # Good ones.
        (f'SELECT 1 FROM asset a LEFT JOIN asset_exif e ON e."assetId" = a.id WHERE (a.x OR a.y) AND {MINE}', ()),
        (f'SELECT 1 FROM asset a WHERE {MINE} AND EXISTS (SELECT 1 FROM stack s WHERE s.id = a."stackId")', ()),
        ('SELECT 1 FROM asset WHERE asset."ownerId" = %(owner)s::uuid', ()),
        ('SELECT 1 FROM asset_exif e JOIN asset a ON e."assetId" = a.id WHERE a."ownerId" = %(owner)s::uuid', ()),
        ("SELECT has_table_privilege('asset', 'SELECT')", ()),
    ],
)
def test_the_guard_finds_a_forgotten_filter(sql: str, loose: tuple[str, ...]) -> None:
    assert immich.unbound_tables(sql) == loose
    cur = SchemaCursor(immich.expected_schema(), {sql: []})
    if loose:
        with pytest.raises(immich.OwnerMissing) as info:
            immich.execute(cur, sql, {"owner": OWNER})
        assert cur.statements == [] and str(OWNER) not in str(info.value)
    else:
        immich.execute(cur, sql, {"owner": OWNER})


@pytest.mark.parametrize("params", [None, {}, {"owner": None}, {"owner": str(OWNER)}, [OWNER]])
def test_a_query_without_an_account_never_runs(params: Any) -> None:
    cur = SchemaCursor(immich.expected_schema(), {immich.PEOPLE_SQL: []})
    with pytest.raises(immich.OwnerMissing, match="no account given"):
        immich.execute(cur, immich.PEOPLE_SQL, params)
    assert cur.statements == []


def test_only_albums_with_a_photo_of_the_account_are_named() -> None:
    for access in ALBUMS:
        sql = norm(immich.albums_sql(access))
        # Inner joins and the filter in the outer WHERE: an album without a photo of the account gives no row.
        assert f'FROM album al JOIN album_asset aa ON aa."{access.album_column}" = al.id JOIN asset a' in sql
        assert 'WHERE al."deletedAt" IS NULL AND a."ownerId" = %(owner)s::uuid AND' in sql


def test_an_album_of_somebody_else_is_not_named() -> None:
    """A partner may put this account's photos in an album of their own, which Immich does not show this account."""
    for access in ALBUMS:
        member = 'EXISTS (SELECT 1 FROM album_user mem WHERE mem."albumId" = al.id AND mem."userId" = %(owner)s::uuid)'
        assert norm(immich.albums_sql(access, members=True)).count(f"AND {member} GROUP BY") == 1
        rows = {immich.albums_sql(access): [("a", "x", 1)], immich.albums_sql(access, members=True): [("b", "y", 2)]}
        members = {immich.ALBUM_COLUMNS_SQL: [(immich.MEMBER_TABLE, c) for c in immich.MEMBER_COLUMNS]}

        def counts(extra: dict[str, Any], rows: Any = rows, access: Any = access) -> Any:
            return immich.album_counts(SchemaCursor(immich.expected_schema(), {**rows, **extra}), OWNER, access)

        assert counts(members) == [("b", "y", 2)]
        nothing = {immich.ALBUM_COLUMNS_SQL: []}
        assert counts({**nothing, immich.OWNERS_SQL: [(OWNER,)]}) == [("a", "x", 1)]
        for others in ([(OWNER,), (OTHER,)], [(OTHER,)], []):
            assert counts({**nothing, immich.OWNERS_SQL: others}) is None


def test_owners_come_as_uuids() -> None:
    cur = SchemaCursor(immich.expected_schema(), {immich.OWNERS_SQL: [(OTHER,), (str(OWNER),)]})
    assert immich.owners(cur) == [OTHER, OWNER]


def test_the_owner_setting() -> None:
    assert immich.owner_setting({}) is None and immich.owner_setting({immich.OWNER_ENV: "  "}) is None
    assert immich.owner_setting({immich.OWNER_ENV: f" {str(OWNER).upper()} "}) == OWNER
    for bad in ("me@example.com", OWNER.hex, f"{{{OWNER}}}", f"{OWNER}, {OTHER}"):
        with pytest.raises(immich.OwnerUnknown, match="STARLIGHTBOX_OWNER_ID") as info:
            immich.owner_setting({immich.OWNER_ENV: bad})
        assert bad not in str(info.value)


def test_the_account_in_an_answer_of_immich() -> None:
    assert immich.owner_in_answer(json.dumps({"id": str(OWNER), "name": "x"}).encode()) == OWNER
    for bad in (b"", b"RIFF", b"[]", b"null", b'{"id": 7}', b'{"id": "me"}', b'{"message": "Forbidden"}', b"[" * 9999):
        assert immich.owner_in_answer(bad) is None


def test_the_mark_of_a_data_folder(tmp_path: Path) -> None:
    assert immich.read_owner_mark(tmp_path) is None
    mark = immich.owner_mark(OWNER)
    assert re.fullmatch("[0-9a-f]{64}", mark) and mark != immich.owner_mark(OTHER)
    assert OWNER.hex not in mark
    file = tmp_path / immich.OWNER_FILE
    file.write_text(json.dumps({"format": 1, "owner": mark}))
    assert immich.read_owner_mark(tmp_path) == mark
    # A file that is there and cannot be used is no missing file: nobody's mark, so nothing is served.
    for bad in (
        "",
        "{",
        "[]",
        "{}",
        '{"format": 1}',
        f'{{"format": 2, "owner": "{mark}"}}',
        '{"format": 1, "owner": ""}',
    ):
        file.write_text(bad)
        assert immich.read_owner_mark(tmp_path) == immich.BAD_MARK
    file.unlink()
    file.mkdir()
    assert immich.read_owner_mark(tmp_path) == immich.BAD_MARK


# --------------------------------------------------------------------------------------------------------------------
# The read-only guard
# --------------------------------------------------------------------------------------------------------------------

MODULE_SQL = [
    immich.OWNERS_SQL,
    immich.ASSETS_SQL,
    immich.EMBEDDINGS_SQL,
    immich.FACES_SQL,
    immich.PEOPLE_SQL,
    immich.WAITING_SQL,
    immich.SIGNATURE_SQL,
    immich.SHOW_READ_ONLY_SQL,
    immich.ROLE_CONFIG_SQL,
    immich.GRANTS_SQL,
    immich.COLUMNS_SQL,
    immich.EMBEDDING_TYPE_SQL,
    immich.PERSON_KEY_SQL,
    immich.NEAREST_SQL,
    immich.EMBEDDING_OF_SQL,
    immich.ANY_EMBEDDING_SQL,
    immich.VISIBLE_IDS_SQL,
    immich.VISIBLE_CACHE_SQL,
]


def test_visible_ids_uses_the_visibility_rule_and_streams_uuids() -> None:
    assert immich._VISIBLE_WITHOUT_EMBEDDING in immich.VISIBLE_IDS_SQL
    assert "smart_search" not in immich.VISIBLE_IDS_SQL
    assert immich.unbound_tables(immich.VISIBLE_IDS_SQL) == ()
    a, b = uuid.UUID(int=10), uuid.UUID(int=11)
    cur = SchemaCursor(immich.expected_schema(), {immich.VISIBLE_IDS_SQL: [(a,), (str(b),)]})
    assert list(immich.iter_visible_ids(cur, OWNER)) == [a, b]
    assert cur.statements == [immich.VISIBLE_IDS_SQL]

    # Without stacks, execute() drops STACK_RULE so visibility checks still run.
    no_stacks = with_grant("stack", select=False)
    no_stacks.columns.pop("stack")
    stripped = immich.VISIBLE_IDS_SQL.replace(immich.STACK_RULE, "true")
    cur2 = SchemaCursor(no_stacks, {stripped: [(a,)]})
    immich.check_schema(cur2)
    assert list(immich.iter_visible_ids(cur2, OWNER)) == [a]


@pytest.mark.parametrize("sql", MODULE_SQL)
def test_every_module_statement_is_read_only(sql: str) -> None:
    immich.check_statement(sql)
    assert re.match(r"\s*(SELECT|WITH|SHOW)\b", sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "  select a.id from asset a;",
        "WITH x AS (SELECT 1) SELECT * FROM x",
        "SHOW transaction_read_only",
        "SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
        "SET TRANSACTION READ ONLY",
        "SET statement_timeout = 600000",
        "SELECT 'INSERT INTO x' AS s, \"updateId\" FROM asset -- DELETE in a comment",
        "SELECT 'it''s; DELETE', \"deletedAt\" FROM asset /* ; UPDATE */",
    ],
)
def test_guard_allows(sql: str) -> None:
    immich.check_statement(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO asset (id) VALUES (NULL)",
        "UPDATE asset SET status = 'trashed'",
        "DELETE FROM asset",
        "TRUNCATE asset",
        "CREATE TEMP TABLE t AS SELECT 1",
        "DROP TABLE asset",
        "ALTER TABLE asset ADD COLUMN x int",
        "GRANT SELECT ON api_key TO PUBLIC",
        "COPY asset TO STDOUT",
        "WITH gone AS (DELETE FROM asset RETURNING id) SELECT count(*) FROM gone",
        "SELECT * INTO new_table FROM asset",
        "SELECT * FROM asset FOR UPDATE",
        "SELECT 1; DELETE FROM asset",
        "SELECT nextval('seq')",
        "SET transaction_read_only = off",
        "SET SESSION CHARACTERISTICS AS TRANSACTION READ WRITE",
        "SET ROLE postgres",
        "SET default_transaction_read_only = off",
        "DO $$ BEGIN END $$",
        "",
        # Lexing tricks: each hides a second statement or a write from a guard that misreads where a literal ends.
        "SELECT E'\\'' ; DELETE FROM asset; --'",
        "SELECT $$'$$; DELETE FROM asset; SELECT $$'$$",
        "SELECT \"a'b\" ; DELETE FROM asset; SELECT 'c'",
        "SELECT 1 /* ; DELETE FROM asset",
        # Quoted function names are still the function.
        "SELECT \"set_config\"('default_transaction_read_only', 'off', false)",
        "SELECT \"nextval\"('seq')",
        "SELECT set_config('default_transaction_read_only', 'off', false)",
        # Row locks and side effects a read-only transaction would refuse anyway.
        "SELECT * FROM asset FOR SHARE",
        "SELECT * FROM asset FOR KEY SHARE",
        "SELECT * FROM asset FOR NO KEY UPDATE",
        "SELECT pg_notify('c', 'x')",
        "SELECT pg_advisory_lock(1)",
        "SELECT query_to_xml('DELETE FROM asset', true, true, '')",
        "SET statement_timeout = 0",
    ],
)
def test_guard_refuses(sql: str) -> None:
    with pytest.raises(immich.WriteRefused):
        immich.check_statement(sql)


def test_execute_refuses_before_the_cursor_sees_it() -> None:
    cur = SchemaCursor(immich.expected_schema())
    with pytest.raises(immich.WriteRefused):
        immich.execute(cur, "DELETE FROM asset")
    assert cur.statements == []


def test_grant_defaults_are_no_write() -> None:
    g = Grant(exists=True, select=True)
    assert (g.insert, g.update, g.delete, g.truncate) == (False, False, False, False)

"""The builder's database source against a recording fake connection with canned, synthetic rows.

No test touches Immich, Postgres or the network. Every UUID, caption, name and place below is made up.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import re
import struct
import uuid
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from constellation_builder import incremental, source
from constellation_builder.copies import copy_groups
from constellation_builder.extract import EMBEDDING_DIM, ROW_ARRAYS, ROW_BYTES, ROW_TEXTS, Extract
from constellation_builder.synthetic import grow, synthetic_extract
from constellation_core import immich, sources

# --------------------------------------------------------------------------------------------------------------------
# Canned rows (synthetic)
# --------------------------------------------------------------------------------------------------------------------

A1 = uuid.UUID("00000000-0000-4000-8000-0000000000a1")
A2 = uuid.UUID("00000000-0000-4000-8000-0000000000a2")
A3 = uuid.UUID("00000000-0000-4000-8000-0000000000a3")
OWNER = uuid.UUID("00000000-0000-4000-8000-00000000ffff")
P_NAMED = uuid.UUID("00000000-0000-4000-8000-0000000000b1")
P_UNNAMED = uuid.UUID("00000000-0000-4000-8000-0000000000b2")
P_NO_FACE = uuid.UUID("00000000-0000-4000-8000-0000000000b3")

DAY_US = 86_400_000_000
SIGNATURE = "smart_search=3;asset=3:x;asset_exif=3:y;asset_file=2:z;asset_face=3:w;person=3:v;stack=0:"


def vector_bytes(seed: int) -> tuple[bytes, np.ndarray]:
    """pgvector's binary format: int16 dim, int16 unused, big-endian float32s."""
    vec = np.random.default_rng(seed).standard_normal(EMBEDDING_DIM).astype(np.float32)
    return struct.pack(">hh", EMBEDDING_DIM, 0) + vec.astype(">f4").tobytes(), vec


def halfvec_bytes(vec: np.ndarray) -> bytes:
    """``vec`` as Immich v4 stores it (``l2_normalize(embedding)::halfvec(N)``), in pgvector's binary format: int16
    dim, int16 unused, big-endian float16s."""
    unit = vec.astype(np.float64) / np.linalg.norm(vec.astype(np.float64))
    return struct.pack(">hh", vec.size, 0) + unit.astype(np.float32).astype(">f2").tobytes()


VEC = [vector_bytes(i) for i in range(3)]

ASSET_ROWS: list[tuple[Any, ...]] = [
    # A1: everything present, a named and an unnamed person.
    (
        A1,
        False,
        True,
        False,
        True,
        19_000 * DAY_US + 3_600_000_000,
        19_001 * DAY_US,
        2_000_000,
        4000,
        3000,
        50.5,
        4.25,
        "  Place 1 ",
        "Region 1",
        "Country 1",
        "Examplemake",
        "Examplemake Z5",
        "A synthetic caption about a beach.",
        b"\x01\x02\x03",
        "/data/thumbs/x/a1_thumbnail.webp",
        "2026-01-02T03:04:05.123456Z",
    ),
    # A2: NULL city/state/country/camera/GPS/size, a video, archived; its localDateTime was NULL, so local_time is the
    # fileCreatedAt fallback the SQL's coalesce gave (before 1970, to keep the sign honest).
    (
        A2,
        True,
        False,
        True,
        False,
        -12 * DAY_US,
        -11 * DAY_US,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        "/data/thumbs/x/a2_thumbnail.webp",
        "2026-01-02T03:04:05.000000Z",
    ),
    # A3: no thumbnail row (NULL path and time), no thumbhash, only an unnamed person.
    (
        A3,
        False,
        False,
        False,
        False,
        19_500 * DAY_US,
        19_500 * DAY_US,
        123,
        1080,
        1920,
        0.0,
        0.0,
        None,
        None,
        "Country 2",
        None,
        "Phone 11",
        "",
        None,
        None,
        None,
    ),
]
PEOPLE_ROWS = [
    (OWNER, P_NAMED, "Person 1"),
    (OWNER, P_UNNAMED, None),
    (OWNER, P_NO_FACE, "Person 3"),  # not hidden, but no counted face here: not in person_keys
]
FACE_ROWS = [
    (A1, OWNER, P_NAMED, 2500.0),
    (A1, OWNER, P_UNNAMED, 10_000.0),
    (A3, OWNER, P_UNNAMED, 900.0),
]
EMBEDDING_ROWS = [(A1, VEC[0][0]), (A2, VEC[1][0]), (A3, VEC[2][0])]

PRIVATE_STRINGS = [
    *(str(u) for u in (A1, A2, A3, OWNER, P_NAMED, P_UNNAMED, P_NO_FACE)),
    "Place 1",
    "Region 1",
    "Country 1",
    "Country 2",
    "Examplemake",
    "Phone 11",
    "beach",
    "Person 1",
    "Person 3",
    "a1_thumbnail",
    SIGNATURE,
]


def expected_extract() -> Extract:
    key = f"p:{OWNER}:"
    return Extract(
        ids=np.array([np.frombuffer(u.bytes, np.uint8) for u in (A1, A2, A3)], dtype=np.uint8),
        embedding=np.stack([v for _, v in VEC]),
        video=np.array([False, True, False]),
        favourite=np.array([True, False, False]),
        archived=np.array([False, True, False]),
        duplicate=np.array([True, False, False]),
        local_time=np.array([19_000 * DAY_US + 3_600_000_000, -12 * DAY_US, 19_500 * DAY_US], dtype=np.int64),
        created_at=np.array([19_001 * DAY_US, -11 * DAY_US, 19_500 * DAY_US], dtype=np.int64),
        file_size=np.array([2_000_000, -1, 123], dtype=np.int64),
        width=np.array([4000, 0, 1080], dtype=np.int32),
        height=np.array([3000, 0, 1920], dtype=np.int32),
        lat=np.array([50.5, np.nan, 0.0]),
        lon=np.array([4.25, np.nan, 0.0]),
        city=["  Place 1 ", None, None],
        state=["Region 1", None, None],
        country=["Country 1", None, "Country 2"],
        make=["Examplemake", None, None],
        model=["Examplemake Z5", None, "Phone 11"],
        caption=["A synthetic caption about a beach.", None, ""],
        thumbhash=[b"\x01\x02\x03", None, None],
        thumb_path=["/data/thumbs/x/a1_thumbnail.webp", "/data/thumbs/x/a2_thumbnail.webp", None],
        thumb_updated=["2026-01-02T03:04:05.123456Z", "2026-01-02T03:04:05.000000Z", None],
        face_asset=np.array([0, 0, 2], dtype=np.int32),
        face_person=np.array([0, 1, 1], dtype=np.int32),
        face_area=np.array([2500.0, 10_000.0, 900.0]),
        person_keys=[key + str(P_NAMED), key + str(P_UNNAMED)],
        person_names=["Person 1", None],
        waiting=2,
        signature=SIGNATURE,
    )


def assert_extract_equal(got: Extract, want: Extract) -> None:
    for name in (*ROW_ARRAYS, "face_asset", "face_person", "face_area"):
        a, b = getattr(got, name), getattr(want, name)
        assert a.dtype == b.dtype, name
        np.testing.assert_array_equal(a, b, err_msg=name)
    for name in (*ROW_TEXTS, *ROW_BYTES, "person_keys", "person_names", "waiting", "signature"):
        assert getattr(got, name) == getattr(want, name), name


# --------------------------------------------------------------------------------------------------------------------
# A recording fake connection
# --------------------------------------------------------------------------------------------------------------------


def schema_answer(facts: immich.SchemaFacts, query: str, params: Any) -> list[tuple[Any, ...]] | None:
    if query == immich.SHOW_READ_ONLY_SQL:
        return [(facts.transaction_read_only,)]
    if query == immich.ROLE_CONFIG_SQL:
        return [(facts.role_config,)]
    if query == immich.GRANTS_SQL:
        g = facts.grants.get(params[0].removeprefix("public."))
        if g is None or not g.exists:
            return [(False, None, None, None, None, None)]
        return [(True, g.select, g.insert, g.update, g.delete, g.truncate)]
    if query == immich.COLUMNS_SQL:
        return [(t, c, u) for t, cols in facts.columns.items() for c, u in cols.items()]
    if query == immich.EMBEDDING_TYPE_SQL:
        return [(facts.embedding_type,)]
    if query == immich.PERSON_KEY_SQL:
        return [(facts.person_key,)]
    return None


class FakeCursor:
    def __init__(self, conn: FakeConnection, name: str | None, binary: bool) -> None:
        self.conn, self.name, self.binary = conn, name, binary
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def execute(self, query: str, params: Any = None) -> None:
        self.conn.statements.append((query, self.conn.autocommit, self.name, self.binary))
        rows = schema_answer(self.conn.facts, query, params)
        if rows is None:
            if query not in self.conn.answers:
                raise AssertionError("unexpected statement")
            rows = self.conn.answers[query]
        self._rows = list(rows)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows.pop(0) if self._rows else None

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        out, self._rows = self._rows[:size], self._rows[size:]
        return out


class FakeConnection:
    def __init__(self, facts: immich.SchemaFacts | None = None) -> None:
        self.facts = facts or immich.expected_schema()
        self.autocommit = True
        self.statements: list[tuple[str, bool, str | None, bool]] = []
        self.rollbacks = 0
        self.answers: dict[str, list[tuple[Any, ...]]] = {
            source.SESSION_SQL: [],
            immich.OWNERS_SQL: [(OWNER,)],
            immich.SIGNATURE_SQL: [(SIGNATURE,)],
            immich.WAITING_SQL: [(2,)],
            immich.ASSETS_SQL: ASSET_ROWS,
            immich.PEOPLE_SQL: PEOPLE_ROWS,
            immich.FACES_SQL: FACE_ROWS,
            immich.EMBEDDINGS_SQL: EMBEDDING_ROWS,
        }

    def cursor(self, name: str | None = None, binary: bool = False) -> FakeCursor:
        return FakeCursor(self, name, binary)

    def rollback(self) -> None:
        self.rollbacks += 1

    def commit(self) -> None:
        raise AssertionError("the source never commits")

    @property
    def sql(self) -> list[str]:
        return [s for s, *_ in self.statements]


READ_ONLY = re.compile(r"\s*(SELECT|WITH\b.*\bSELECT|SHOW|SET)\b", re.DOTALL | re.IGNORECASE)


def read_only(sql: str) -> bool:
    """What a read is, independent of the module's own guard: starts with SELECT, WITH … SELECT, SHOW or SET, and
    no write keyword outside quotes."""
    bare = re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", "''", sql)
    return bool(READ_ONLY.match(bare)) and not re.search(r"\b(INSERT|UPDATE|DELETE|MERGE|TRUNCATE)\b", bare, re.I)


# --------------------------------------------------------------------------------------------------------------------
# Tests
# --------------------------------------------------------------------------------------------------------------------


def test_canned_rows_give_the_expected_extract() -> None:
    conn = FakeConnection()
    got = source.read_extract(conn)
    got.validate()
    assert_extract_equal(got, expected_extract())


def test_read_only_proof() -> None:
    conn = FakeConnection()
    source.read_extract(conn)
    assert conn.statements, "nothing recorded"
    for sql in conn.sql:
        assert read_only(sql), sql[:60]
    # The session statement and the schema check come first, in autocommit; the data in one transaction after them.
    assert conn.sql[0] == source.SESSION_SQL
    # (which accounts there are is no data of anybody's photos, and comes before that transaction)
    first_data = conn.sql.index(immich.SIGNATURE_SQL)
    assert all(auto for _, auto, *_ in conn.statements[:first_data])
    assert not any(auto for _, auto, *_ in conn.statements[first_data:])
    assert conn.rollbacks == 1 and conn.autocommit
    # Embeddings stream through a binary server-side cursor.
    (emb,) = [s for s in conn.statements if s[0] == immich.EMBEDDINGS_SQL]
    assert emb[2] == source.EMBEDDINGS_CURSOR and emb[3] is True


def test_a_sneaked_insert_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    sneaky = "INSERT INTO asset (id) VALUES (NULL) RETURNING 0"
    monkeypatch.setattr(immich, "WAITING_SQL", sneaky)
    conn = FakeConnection()
    conn.answers[sneaky] = [(0,)]
    with pytest.raises(immich.WriteRefused):
        source.read_extract(conn)
    assert sneaky not in conn.sql


def test_the_proof_sees_an_insert_past_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    # Second line: with the module's guard switched off, the read-only proof above catches the statement itself.
    sneaky = "INSERT INTO asset (id) VALUES (NULL) RETURNING 0"
    monkeypatch.setattr(immich, "WAITING_SQL", sneaky)
    monkeypatch.setattr(immich, "check_statement", lambda sql: None)
    monkeypatch.setattr(immich, "check_owner", lambda sql, params: None)
    conn = FakeConnection()
    conn.answers[sneaky] = [(0,)]
    source.read_extract(conn)
    assert not all(read_only(sql) for sql in conn.sql)


@pytest.mark.parametrize(
    "sql",
    ["WITH gone AS (DELETE FROM asset RETURNING id) SELECT count(*) FROM gone", "UPDATE asset SET x = 1", "VACUUM"],
)
def test_the_proof_rule_rejects_writes(sql: str) -> None:
    assert not read_only(sql)


def test_schema_failure_stops_before_any_data() -> None:
    facts = immich.expected_schema()
    del facts.columns["asset"]["visibility"]
    conn = FakeConnection(facts)
    with pytest.raises(immich.SchemaError) as info:
        source.read_extract(conn)
    assert info.value.failures == ["asset.visibility: column missing"]
    data = {immich.SIGNATURE_SQL, immich.WAITING_SQL, immich.ASSETS_SQL, immich.PEOPLE_SQL, immich.FACES_SQL}
    assert not data & set(conn.sql)
    assert immich.EMBEDDINGS_SQL not in conn.sql


def test_logs_carry_no_private_value(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    source.read_extract(FakeConnection())
    assert caplog.records, "the source logged nothing"
    text = caplog.text
    for value in PRIVATE_STRINGS:
        assert value not in text


def test_connect_options_and_no_setting_in_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import psycopg

    caplog.set_level(logging.DEBUG)
    secret_host, secret_password = "host-name-not-for-logs.example", "pw-not-for-logs"
    monkeypatch.setenv("PGHOST", secret_host)
    monkeypatch.setenv("PGDATABASE", "db-not-for-logs")
    monkeypatch.setenv("PGUSER", "user-not-for-logs")
    monkeypatch.setenv("PGPASSWORD", secret_password)
    seen: dict[str, Any] = {}

    def refuse(**kwargs: Any) -> None:
        seen.update(kwargs)
        raise psycopg.OperationalError(f'connection to server at "{secret_host}" failed, password {secret_password}')

    monkeypatch.setattr(psycopg, "connect", refuse)
    with pytest.raises(source.SourceError) as info:
        source.connect()
    message = str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__
    for value in (secret_host, secret_password, "db-not-for-logs", "user-not-for-logs"):
        assert value not in message
        assert value not in caplog.text
    # The connection itself asks for read-only, a statement timeout and the application name.
    assert "-c default_transaction_read_only=on" in seen["options"]
    assert f"-c statement_timeout={source.STATEMENT_TIMEOUT_MS}" in seen["options"]
    assert "-c idle_in_transaction_session_timeout=600000" in seen["options"]
    assert seen["application_name"] == "constellation-builder"
    assert seen["autocommit"] is True
    # Settings come from the libpq environment only, never as arguments the code could log.
    assert not {"host", "password", "user", "dbname", "port"} & set(seen)


def test_connect_names_missing_variables_only(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in source.REQUIRED_ENV:
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(source.SourceError, match="PGHOST, PGDATABASE, PGUSER"):
        source.connect()


def test_embeddings_must_line_up() -> None:
    conn = FakeConnection()
    conn.answers[immich.EMBEDDINGS_SQL] = [EMBEDDING_ROWS[1], EMBEDDING_ROWS[0], EMBEDDING_ROWS[2]]
    with pytest.raises(source.SourceError, match="line up"):
        source.read_extract(conn)
    conn = FakeConnection()
    conn.answers[immich.EMBEDDINGS_SQL] = EMBEDDING_ROWS[:2]
    with pytest.raises(source.SourceError, match="fewer rows"):
        source.read_extract(conn)


def test_a_wrong_embedding_width_is_refused() -> None:
    conn = FakeConnection()
    short = struct.pack(">hh", 768, 0) + np.zeros(768, ">f4").tobytes()
    conn.answers[immich.EMBEDDINGS_SQL] = [EMBEDDING_ROWS[0], (A2, short), EMBEDDING_ROWS[2]]
    with pytest.raises(source.SourceError, match="1024 dimensions"):
        source.read_extract(conn)


def numbers(kind: str, width: int) -> tuple[list[tuple[uuid.UUID, bytes]], np.ndarray]:
    """The three canned assets with embeddings of ``width`` numbers, as the column type ``kind`` sends them."""
    vec = np.random.default_rng(width).standard_normal((3, width)).astype(np.float32)
    vec /= np.linalg.norm(vec, axis=1, keepdims=True)
    raw = [
        halfvec_bytes(v) if kind == "halfvec" else struct.pack(">hh", width, 0) + v.astype(">f4").tobytes() for v in vec
    ]
    return [(asset, r) for (asset, _), r in zip(EMBEDDING_ROWS, raw, strict=True)], vec


@pytest.mark.parametrize(
    ("kind", "width"), [("vector", 512), ("halfvec", 512), ("halfvec", 768), ("vector", 2048), ("halfvec", 4000)]
)
def test_the_width_comes_from_the_column(kind: str, width: int) -> None:
    conn = FakeConnection(immich.expected_schema(f"{kind}({width})"))
    conn.answers[immich.EMBEDDINGS_SQL], vec = numbers(kind, width)
    got = source.read_extract(conn)
    assert got.embedding.shape == (3, width) and got.embedding_width == width
    np.testing.assert_allclose(got.embedding, vec, rtol=2**-10, atol=2**-24)


def test_one_row_of_another_width_is_refused() -> None:
    # Every row is checked against the column: 1024 numbers, fine elsewhere, are an error in a halfvec(768) column.
    conn = FakeConnection(immich.expected_schema("halfvec(768)"))
    rows, _ = numbers("halfvec", 768)
    conn.answers[immich.EMBEDDINGS_SQL] = [*rows[:2], (A3, halfvec_bytes(VEC[2][1]))]
    with pytest.raises(source.SourceError, match="not 768 dimensions"):
        source.read_extract(conn)


def test_parse_vector_reads_a_halfvec() -> None:
    # Known bits, so the expected bytes do not come from numpy: 1.0 is 0x3C00, -0.5 is 0xB800, 2^-24 is 0x0001.
    raw = struct.pack(">hh", 1024, 0) + b"\x3c\x00\xb8\x00\x00\x01" + bytes(2 * 1021)
    got = source.parse_vector(raw)
    assert got.dtype == np.float32 and got.shape == (1024,)
    assert got[:4].tolist() == [1.0, -0.5, 2.0**-24, 0.0]
    vec = VEC[0][1] / np.linalg.norm(VEC[0][1])
    back = source.parse_vector(memoryview(halfvec_bytes(VEC[0][1])))
    np.testing.assert_allclose(back, vec, rtol=2**-10, atol=2**-24)


@pytest.mark.parametrize(
    "raw",
    [
        struct.pack(">hh", 512, 0) + bytes(4 * 512),  # a vector(512) is exactly as long as a halfvec(1024)
        struct.pack(">hh", 768, 0) + bytes(2 * 768),
        struct.pack(">hh", 1024, 0) + bytes(2 * 1024 - 1),
        struct.pack(">hh", 1024, 0) + bytes(2 * 1024 + 2),
        struct.pack(">hh", 1024, 0) + bytes(3 * 1024),
        struct.pack(">hh", 1024, 0) + bytes(4 * 1024 + 1),
        struct.pack(">hh", 1024, 0),
        b"",
    ],
    ids=["vector(512)", "halfvec(768)", "short half", "long half", "between", "long", "no numbers", "empty"],
)
def test_parse_vector_refuses_any_other_length(raw: bytes) -> None:
    with pytest.raises(source.SourceError, match="1024 dimensions"):
        source.parse_vector(raw)


def test_an_extract_from_immich_v4_differs_only_by_rounding() -> None:
    conn = FakeConnection(immich.expected_schema("halfvec(1024)"))
    conn.answers[immich.EMBEDDINGS_SQL] = [
        (asset, halfvec_bytes(vec)) for (asset, _), (_, vec) in zip(EMBEDDING_ROWS, VEC, strict=True)
    ]
    got, want = source.read_extract(conn), expected_extract()
    unit = want.embedding / np.linalg.norm(want.embedding, axis=1, keepdims=True)
    np.testing.assert_allclose(got.embedding, unit, rtol=2**-10, atol=2**-24)
    assert_extract_equal(dataclasses.replace(got, embedding=want.embedding), want)


def test_a_fit_from_immich_v3_stays_incremental_on_v4(tmp_path: Path) -> None:
    """The conversion to halfvec rounds every embedding. The saved fit must survive that: no refit, every star keeps
    its place, constellation and name, and a new photo lands where it would have landed without the rounding."""

    def on_v4(embedding: np.ndarray) -> np.ndarray:
        return np.stack([source.parse_vector(halfvec_bytes(row)) for row in embedding])

    v3 = synthetic_extract(45)
    v3 = v3.take(np.flatnonzero(v3.copy_group < 0))
    first = incremental.run(tmp_path, v3.ids, v3.embedding, threads=4, seed=1)
    incremental.commit(tmp_path, first, {i: f"name {i}" for i in first.need_names})

    same = incremental.run(tmp_path, v3.ids, on_v4(v3.embedding), threads=4, seed=1)
    assert (same.mode.kind, same.placed, same.need_names) == ("incremental", 0, [])
    assert same.names == {i: f"name {i}" for i in np.unique(first.constellation[first.constellation > 0]).tolist()}
    np.testing.assert_array_equal(same.constellation, first.constellation)
    for space, coords in first.coords.items():
        np.testing.assert_array_equal(same.coords[space], coords)

    grown = grow(v3, added=60, removed=0, seed=1)
    before = incremental.run(tmp_path, grown.ids, grown.embedding, threads=4, seed=1)
    after = incremental.run(tmp_path, grown.ids, on_v4(grown.embedding), threads=4, seed=1)
    assert after.mode.kind == before.mode.kind == "incremental" and after.placed == before.placed == 60
    np.testing.assert_array_equal(after.constellation[after.in_fit], before.constellation[before.in_fit])
    new = ~after.in_fit
    assert (after.constellation[new] == before.constellation[new]).mean() >= 0.95
    # The exact-copy rule (cosine >= 0.999) finds the same copies.
    full = synthetic_extract(45)
    np.testing.assert_array_equal(
        copy_groups(on_v4(full.embedding), full.file_size), copy_groups(full.embedding, full.file_size)
    )


def test_parse_vector_text_form() -> None:
    vec = np.arange(EMBEDDING_DIM, dtype=np.float32) / 7
    text = "[" + ",".join(repr(float(x)) for x in vec) + "]"
    np.testing.assert_array_equal(source.parse_vector(text), vec)
    np.testing.assert_array_equal(source.parse_vector(memoryview(VEC[0][0])), VEC[0][1])


def test_a_face_outside_the_extract_is_refused() -> None:
    conn = FakeConnection()
    stray = uuid.UUID("00000000-0000-4000-8000-0000000000c9")
    conn.answers[immich.FACES_SQL] = [*FACE_ROWS, (stray, OWNER, P_NAMED, 1.0)]
    with pytest.raises(source.SourceError, match="not in the extract") as info:
        source.read_extract(conn)
    assert str(stray) not in str(info.value)


def test_null_local_time_is_refused_by_name() -> None:
    conn = FakeConnection()
    row = list(ASSET_ROWS[0])
    row[immich.ASSET_COLUMNS.index("local_time")] = None
    conn.answers[immich.ASSETS_SQL] = [tuple(row), *ASSET_ROWS[1:]]
    with pytest.raises(source.SourceError, match="local_time"):
        source.read_extract(conn)


def test_an_empty_library_gives_an_empty_extract() -> None:
    conn = FakeConnection()
    for sql in (immich.ASSETS_SQL, immich.PEOPLE_SQL, immich.FACES_SQL, immich.EMBEDDINGS_SQL):
        conn.answers[sql] = []
    # Photos without any embedding are no empty library: Immich just changed its model, or never ran Smart Search.
    with pytest.raises(source.SourceError, match="no photo has an embedding yet and 2 are waiting"):
        source.read_extract(conn)
    assert conn.rollbacks == 1 and conn.autocommit
    conn.answers[immich.WAITING_SQL] = [(0,)]
    got = source.read_extract(conn)
    assert (got.n, got.n_faces, got.n_people) == (0, 0, 0)
    assert got.embedding.shape == (0, EMBEDDING_DIM)


def test_columns_fill_every_extract_field() -> None:
    # Every per-row field of Extract is a column of the query (by name), or derived from one (ids from id).
    fields = {f.name for f in dataclasses.fields(Extract)}
    per_row = set(ROW_ARRAYS) | set(ROW_TEXTS) | set(ROW_BYTES)
    assert per_row <= fields
    assert per_row - {"ids", "embedding"} <= set(immich.ASSET_COLUMNS)


# --------------------------------------------------------------------------------------------------------------------
# The source rules: each kind leaves out the right assets, in every data query
# --------------------------------------------------------------------------------------------------------------------

ALBUM_1 = uuid.UUID("00000000-0000-4000-8000-0000000000c1")
ALBUM_2 = uuid.UUID("00000000-0000-4000-8000-0000000000c2")


@dataclasses.dataclass(frozen=True)
class Facts:
    """What the rules look at, per canned asset: synthetic paths, names, dates, albums and people."""

    path: str
    file_name: str
    video: bool
    day: int  #: the local date as days since 1970 (snapshot.md §5)
    albums: frozenset[uuid.UUID]
    people: frozenset[str]


KEY_NAMED = f"p:{OWNER}:{P_NAMED}"
KEY_UNNAMED = f"p:{OWNER}:{P_UNNAMED}"
FACTS = {
    A1: Facts("/library/2019/trip/a1.jpg", "a1.jpg", False, 19_000, frozenset({ALBUM_1}), frozenset({KEY_NAMED})),
    # A folder name that starts like A1's: a rule on ".../trip" must not take ".../trips".
    A2: Facts("/library/2019/trips/a2.mp4", "VID_0002.mp4", True, -12, frozenset(), frozenset()),
    A3: Facts("/external/phone/Screenshot_7.png", "Screenshot_7.png", False, 19_500, frozenset(), frozenset()),
}
# The faces' people per asset, as FACE_ROWS has them: A1 also has the unnamed person, A3 only that one.
FACTS[A1] = dataclasses.replace(FACTS[A1], people=frozenset({KEY_NAMED, KEY_UNNAMED}))
FACTS[A3] = dataclasses.replace(FACTS[A3], people=frozenset({KEY_UNNAMED}))


def epoch_day(d: Any) -> int:
    return (d - dt.date(1970, 1, 1)).days


def left_out(ex: immich.Exclusion) -> set[uuid.UUID]:
    """The assets the rules leave out, decided from the statement's parameters and clauses like Postgres would."""
    p = ex.params
    out = set()
    for asset, f in FACTS.items():
        if any(f.path.startswith(prefix) for prefix in p.get("src_folders", [])):
            out.add(asset)
        if f.albums & {uuid.UUID(str(a)) for a in p.get("src_albums", [])}:
            out.add(asset)
        if f.people & set(p.get("src_people", [])):
            out.add(asset)
        periods = zip(p.get("src_from", []), p.get("src_to", []), strict=True)
        if any(epoch_day(a) <= f.day <= epoch_day(b) for a, b in periods):
            out.add(asset)
        if "a.type = 'VIDEO'" in ex.match and f.video:
            out.add(asset)
        if "originalFileName" in ex.match and any(w in f.file_name.lower() for w in immich.SCREENSHOT_WORDS):
            out.add(asset)
    return out


class RulesConnection(FakeConnection):
    """The canned rows behind the queries of one set of rules: the statements must be exactly the module's, with the
    rules' clause, and they answer only the assets the rules keep."""

    def __init__(self, rules: sources.Rules, albums: bool = False) -> None:
        facts = immich.expected_schema()
        if albums:
            for table in immich.ALBUM_TABLES:
                facts.grants[table] = immich.Grant(exists=True, select=True)
        super().__init__(facts)
        access = immich.AlbumAccess("albumsId", "assetsId") if albums else None
        self.ex = immich.rules_exclusion(rules, access)
        out = left_out(self.ex)
        self.answers.update(
            {
                immich.ALBUM_COLUMNS_SQL: [("album", c) for c in immich.ALBUM_COLUMNS]
                + [("album_asset", "albumsId"), ("album_asset", "assetsId")],
                # None waiting when the rules leave no photo: an extract without rows is then no unfinished one.
                immich.waiting_sql(self.ex): [(2 if len(out) < len(ASSET_ROWS) else 0,)],
                immich.assets_sql(self.ex): [r for r in ASSET_ROWS if r[0] not in out],
                immich.faces_sql(self.ex): [r for r in FACE_ROWS if r[0] not in out],
                immich.embeddings_sql(self.ex): [r for r in EMBEDDING_ROWS if r[0] not in out],
            }
        )


def kept_ids(rules: sources.Rules, albums: bool = False) -> set[uuid.UUID]:
    conn = RulesConnection(rules, albums)
    got = source.read_extract(conn, rules)
    got.validate()
    # Every data query carried the rules' clause and parameters (the people list is not filtered: hidden faces only).
    for sql in (immich.assets_sql, immich.faces_sql, immich.embeddings_sql, immich.waiting_sql):
        assert sql(conn.ex) in conn.sql
    return {uuid.UUID(bytes=bytes(row)) for row in got.ids}


RULE_CASES = {
    "folder": (sources.Rules(folders=("/library/2019/trip",)), {A2, A3}),
    "folder, trailing slash in the file": (sources.check_rules({"folders": ["/library/2019/"]}), {A3}),
    "album": (sources.Rules(albums=(str(ALBUM_1),)), {A2, A3}),
    "person": (sources.Rules(people=(KEY_UNNAMED,)), {A2}),
    "period": (
        sources.Rules(periods=(sources.Period(dt.date(1969, 12, 1), dt.date(1969, 12, 31)),)),
        {A1, A3},
    ),
    "type video": (sources.Rules(types=("video",)), {A1, A3}),
    "type screenshot": (sources.Rules(types=("screenshot",)), {A1, A2}),
    "all kinds together": (
        sources.Rules(
            folders=("/external",),
            people=(KEY_NAMED,),
            periods=(sources.Period(dt.date(1969, 12, 20), dt.date(1969, 12, 20)),),
        ),
        set(),
    ),
}


@pytest.mark.parametrize("case", RULE_CASES)
def test_each_kind_of_rule_leaves_out_the_right_assets(case: str) -> None:
    rules, kept = RULE_CASES[case]
    assert kept_ids(rules, albums=True) == kept


def test_without_rules_the_queries_are_unchanged() -> None:
    conn = FakeConnection()
    source.read_extract(conn, sources.NO_RULES)
    assert immich.ASSETS_SQL in conn.sql and immich.WAITING_SQL in conn.sql
    assert immich.ALBUM_COLUMNS_SQL not in conn.sql


def test_an_album_rule_that_cannot_be_asked_lets_nothing_new_in(caplog: pytest.LogCaptureFixture) -> None:
    """Ignoring the rule would bring the photos it leaves out back on the map. So there is no first map without it,
    and an existing one takes no new photos (test_parts.py)."""
    caplog.set_level(logging.INFO)
    rules = sources.Rules(albums=(str(ALBUM_1),), types=("video",))
    conn = RulesConnection(rules, albums=False)
    with pytest.raises(source.SourceError, match="a rule in Sources needs the albums"):
        source.read_extract(conn, rules)
    assert not any("FROM asset a" in s for s in conn.sql)
    assert "1 album rule(s) cannot be asked" in caplog.text
    assert str(ALBUM_1) not in caplog.text


def test_the_signature_carries_the_rules() -> None:
    plain = source.read_extract(FakeConnection())
    rules = sources.Rules(types=("video",))
    ruled = source.read_extract(RulesConnection(rules), rules)
    assert plain.signature == SIGNATURE
    assert ruled.signature == f"{SIGNATURE};sources={rules.digest()}"
    # The same rules in another order or saved again give the same signature; other rules another one.
    assert source.with_rules(SIGNATURE, sources.check_rules({"types": ["video"]})) == ruled.signature
    assert source.with_rules(SIGNATURE, sources.Rules(types=("screenshot",))) != ruled.signature


def test_rule_logs_carry_no_rule_value(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    rules = sources.Rules(folders=("/library/2019/trip",), people=(KEY_NAMED,), albums=(str(ALBUM_1),))
    kept_ids(rules, albums=True)
    assert "sources: leaving out by 1 folders, 1 albums, 1 people" in caplog.text
    for value in ("/library", "trip", str(OWNER), str(P_NAMED), str(ALBUM_1), *PRIVATE_STRINGS):
        assert value not in caplog.text


def test_postgres_source_reads_the_rules_file_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    from constellation_builder import pipeline

    path = tmp_path / "sources.json"
    rules = sources.Rules(types=("video",))
    sources.write_rules(path, rules, 1)
    conn = RulesConnection(rules)
    conn.answers[immich.SIGNATURE_SQL] = [(SIGNATURE,)]
    monkeypatch.setattr(source, "connect", lambda: conn)
    src = pipeline.PostgresSource(path)
    # A save during the build changes nothing for this build: the rules were read at the start.
    sources.write_rules(path, sources.NO_RULES, 2)
    assert src.signature() == f"{SIGNATURE};sources={rules.digest()}"
    got = src.extract()
    assert {uuid.UUID(bytes=bytes(r)) for r in got.ids} == {A1, A3}
    assert got.signature == src.signature()


def rules_source(monkeypatch: pytest.MonkeyPatch, path: Any, rules: sources.Rules) -> Any:
    """A source of the one account ``OWNER`` on a library that knows ``rules``."""
    from constellation_builder import pipeline

    conn = RulesConnection(rules)
    conn.answers[immich.SIGNATURE_SQL] = [(SIGNATURE,)]
    conn.close = lambda: None
    monkeypatch.setattr(source, "connect", lambda: conn)
    return pipeline.PostgresSource(path)


def test_a_missing_rules_file_leaves_nothing_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    src = rules_source(monkeypatch, tmp_path / "sources.json", sources.NO_RULES)
    assert src.signature() == SIGNATURE and src.rules == sources.NO_RULES


@pytest.mark.parametrize("content", [None, b"{not json", b'{"format": 2}'])
def test_a_damaged_rules_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, content: bytes | None) -> None:
    from constellation_builder import progress

    path = tmp_path / "sources.json"
    rules = sources.Rules(types=("video",))
    sources.write_rules(path, rules, 1)
    path.unlink()
    if content is not None:
        path.write_bytes(content)
    # The newest good copy counts.
    src = rules_source(monkeypatch, path, rules)
    assert src.signature() == f"{SIGNATURE};sources={rules.digest()}"
    # Without one there is no build: photos that somebody left out would come back.
    (tmp_path / "history" / "sources-1.json").write_bytes(b"{")
    src = rules_source(monkeypatch, path, rules)
    with pytest.raises(source.SourceError, match="Sources is damaged") as info:
        src.signature()
    assert progress.of_source(info.value, {}) is None  # "failed"; the API knows what to say (api.md §17)
    # The file of another account says nothing about this one.
    sources.write_owner(path, "a" * 64)
    assert rules_source(monkeypatch, path, rules).signature() == SIGNATURE


def test_the_rules_of_an_account_that_is_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """The API moves them, and a build can run before, during and after that. It never leaves nothing out."""
    path, mine = tmp_path / "sources.json", immich.owner_mark(OWNER)
    rules = sources.Rules(types=("video",))
    used = f"{SIGNATURE};sources={rules.digest()}"
    sources.write_rules(path, rules, 1)
    sources.set_aside(path, mine)
    sources.write_owner(path, "a" * 64)
    # Before: the other account has no rules, then it has.
    assert rules_source(monkeypatch, path, rules).signature() == used
    sources.write_rules(path, sources.Rules(folders=("/theirs",)), 1)
    assert rules_source(monkeypatch, path, rules).signature() == used
    # The API does all of it between two readings of the builder.
    src, read_aside = rules_source(monkeypatch, path, rules), sources.read_aside

    def first_the_api(*args: Any) -> sources.Loaded:
        sources.set_aside(path, "a" * 64)
        sources.write_owner(path, mine)
        sources.bring_back(path, mine)
        return read_aside(*args)

    with monkeypatch.context() as m:
        m.setattr(sources, "read_aside", first_the_api)
        assert src.signature() == used
    # During: the API wrote the owner and moved nothing yet.
    sources.set_aside(path, mine)
    with pytest.raises(source.SourceError, match="nobody knows which photos to leave out"):
        rules_source(monkeypatch, path, rules).signature()
    # After.
    sources.bring_back(path, mine)
    assert rules_source(monkeypatch, path, rules).signature() == used


def test_the_account_changes_while_a_build_starts(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """The API does all of a change between the two first readings of a build of the old account."""
    path, mine, read_rules = tmp_path / "sources.json", immich.owner_mark(OWNER), sources.read_rules
    rules = sources.Rules(types=("video",))
    sources.write_rules(path, rules, 1)
    sources.write_owner(path, mine)

    def first_the_api(file: Any) -> sources.Loaded:
        if file == path and sources.rules_owner(path) == mine:
            sources.set_aside(path, mine)
            sources.write_owner(path, "a" * 64)
            sources.write_rules(path, sources.Rules(folders=("/theirs",)), 1)
        return read_rules(file)

    monkeypatch.setattr(sources, "read_rules", first_the_api)
    assert rules_source(monkeypatch, path, rules).signature() == f"{SIGNATURE};sources={rules.digest()}"


@pytest.mark.parametrize("map_of", [None, "mine", "theirs"])
@pytest.mark.parametrize("theirs", ["rules", "no rules"])
def test_rules_that_wait_while_nothing_says_whose_the_others_are(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, map_of: str | None, theirs: str
) -> None:
    path, mine, snapshots = tmp_path / "sources.json", immich.owner_mark(OWNER), tmp_path / "snapshots"
    rules = sources.Rules(types=("video",))
    sources.write_rules(path, rules, 1)
    sources.set_aside(path, mine)
    if theirs == "rules":
        sources.write_rules(path, sources.Rules(folders=("/theirs",)), 1)
    if map_of is not None:
        snapshots.mkdir()
        mark = mine if map_of == "mine" else "a" * 64
        (snapshots / immich.OWNER_FILE).write_text(json.dumps({"format": 1, "owner": mark}))
    src = rules_source(monkeypatch, path, rules)
    src.follow_map(snapshots)
    if map_of == "theirs":  # then they are of that account, and these are ours
        assert src.signature() == f"{SIGNATURE};sources={rules.digest()}"
    else:
        with pytest.raises(source.SourceError, match="nobody knows which photos to leave out"):
            src.signature()


def test_the_rules_of_another_account_are_not_used(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    path, snapshots = tmp_path / "sources.json", tmp_path / "snapshots"
    rules = sources.Rules(types=("video",))
    sources.write_rules(path, rules, 1)
    used = f"{SIGNATURE};sources={rules.digest()}"

    def signature() -> str:
        src = rules_source(monkeypatch, path, rules)
        src.follow_map(snapshots)
        out = src.signature()
        assert src.signature_now() == out
        return out

    def map_of(mark: str) -> None:
        snapshots.mkdir(exist_ok=True)
        (snapshots / immich.OWNER_FILE).write_text(json.dumps({"format": 1, "owner": mark}))

    # A file from before that says no account: of the one whose map is here.
    assert signature() == used
    map_of(immich.owner_mark(OWNER))
    assert signature() == used
    map_of("a" * 64)
    assert signature() == SIGNATURE
    sources.write_owner(path, immich.owner_mark(OWNER))
    assert signature() == used
    sources.write_owner(path, "a" * 64)
    map_of(immich.owner_mark(OWNER))
    assert signature() == SIGNATURE

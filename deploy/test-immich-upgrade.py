"""Upgrade a real Immich from v3.3.4 to v4.0.1 and check at every step that Starlightbox still works.

    uv run python deploy/test-immich-upgrade.py [--keep]     # never next to an Immich that is in use

Everything is made up: the account, the password, the photos, the vectors. It starts its own compose project with its
own volumes, publishes two ports on 127.0.0.1 only, and removes containers, volumes and its work folder at the end
(``--keep`` leaves them for a look). The images stay; the last line prints how to remove them.

1. Immich v3.3.4 with its own database image (Postgres 14, VectorChord 0.4.3): an account, three uploaded pictures, the
   vector width of our model, the synthetic library, and the role ``starlightbox_ro`` with the grants it needs.
   A first build saves a fit.
2. The same database under v4.0.1, still on Postgres 14.
3. The same database moved to Postgres 19 with the ``-upgrade`` image, as Immich's migration guide says.
4. Immich's documented backup and restore on an empty Postgres, without and with our role, and search on the result.

After 1, 2 and 3 the same checks run, through the code the builder and the API run: the schema check, the whole extract
compared with what went in, nearest and similar photos (and whether the vector index answers), a build, a thumbnail.
Nobody configures an account here: with one in the library, everything finds it by itself.
``test-owner-filter.py`` has a library of two.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import io
import logging
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import psycopg
from constellation_api import search, thumbs
from constellation_api.errors import ApiError
from constellation_builder import cells, pipeline, setup_db, source, state
from constellation_builder.cli import Config
from constellation_builder.extract import EMBEDDING_DIM, Extract
from constellation_builder.synthetic import SyntheticExtract, synthetic_extract
from constellation_core import immich
from PIL import Image

PROJECT = "constellation-upgrade-test"
SERVER = "ghcr.io/immich-app/immich-server"
POSTGRES = "ghcr.io/immich-app/postgres"
VALKEY = "docker.io/valkey/valkey:9"
V3, V4 = "v3.3.4", "v4.0.1"
PG14, PG19 = "14-vectorchord0.4.3-pgvectors0.2.0", "19-vectorchord1.5.0-upgrade"
IMAGES = (f"{SERVER}:{V3}", f"{SERVER}:{V4}", f"{POSTGRES}:{PG14}", f"{POSTGRES}:{PG19}", VALKEY)

ROLE = "starlightbox_ro"
MANAGED = "managed_reader"
PASSWORD = "synthetic-password"  # of everything here
ADMIN = {"email": "admin@example.com", "password": PASSWORD, "name": "Test Admin"}
SEED = 45
#: Hidden assets with a random vector. No query of ours returns them, but they are in the vector index, so the planner
#: sees a library of a realistic size instead of a table it can read in one go.
FILLER = 20_000
UPLOADS = 3
WAIT_S = 420

ROLE_SQL = (
    f"CREATE ROLE {ROLE} LOGIN PASSWORD '{PASSWORD}' CONNECTION LIMIT 8",
    f"ALTER ROLE {ROLE} SET default_transaction_read_only = on",
)
GRANT_SQL = f"GRANT SELECT ON {', '.join((*immich.TABLES, *immich.ALBUM_TABLES))} TO {ROLE}"

COMPOSE = """
services:
  server:
    image: {server}:${{SERVER_TAG}}
    environment:
      DB_HOSTNAME: database
      DB_USERNAME: postgres
      DB_PASSWORD: {password}
      DB_DATABASE_NAME: immich
      REDIS_HOSTNAME: redis
    volumes: ["upload:/data"]
    ports: ["127.0.0.1:{http}:2283"]
    depends_on: [redis, database]
    restart: always  # as Immich's own file: the server gives up while Postgres 19 converts the database
    mem_limit: 2g
  redis:
    image: {valkey}
    tmpfs: ["/data"]  # else each start leaves a volume without a name behind
    mem_limit: 128m
  database:
    image: {postgres}:${{POSTGRES_TAG}}
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: {password}
      POSTGRES_DB: immich
      POSTGRES_INITDB_ARGS: --data-checksums
    volumes: ["database:/var/lib/postgresql/data"]
    ports: ["127.0.0.1:{pg}:5432"]
    shm_size: 128mb
    mem_limit: 1g
volumes: {{upload: {{}}, database: {{}}}}
"""

failed: list[str] = []


def check(name: str, got: Any, want: Any = True) -> None:
    good = got == want
    print(f"{'ok   ' if good else 'FAIL '} {name}" + ("" if good else f": got {got!r}, expected {want!r}"), flush=True)
    if not good:
        failed.append(name)


def note(text: str) -> None:
    print(f"      {text}", flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def sh(*args: str, stdin: bytes | None = None, ok: bool = True) -> subprocess.CompletedProcess[bytes]:
    done = subprocess.run(args, input=stdin, capture_output=True, check=False)
    if ok and done.returncode:
        raise SystemExit(f"{' '.join(args[:6])} … failed: {done.stderr.decode(errors='replace')[-2000:]}")
    return done


def wait_for(what: str, ready: Any, seconds: float = WAIT_S) -> float:
    started = time.monotonic()
    while True:
        try:
            if ready():
                return time.monotonic() - started
        except (httpx.HTTPError, psycopg.Error, KeyError, ValueError):
            pass
        if time.monotonic() - started > seconds:
            raise SystemExit(f"waited {seconds:.0f} s for {what}")
        time.sleep(1)


class Stack:
    """The compose project: Immich's server, its database and Valkey. No machine learning."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.http, self.pg = free_port(), free_port()
        self.file = work / "compose.yaml"
        self.file.write_text(
            COMPOSE.format(
                server=SERVER, postgres=POSTGRES, valkey=VALKEY, password=PASSWORD, http=self.http, pg=self.pg
            )
        )
        self.tags = {"SERVER_TAG": V3, "POSTGRES_TAG": PG14}
        self.api = httpx.Client(base_url=f"http://127.0.0.1:{self.http}/api", timeout=60)

    def compose(self, *args: str, ok: bool = True) -> str:
        env = {**os.environ, **self.tags}
        done = subprocess.run(
            ["docker", "compose", "-p", PROJECT, "-f", str(self.file), *args], env=env, capture_output=True, check=False
        )
        if ok and done.returncode:
            raise SystemExit(f"docker compose {args[0]} failed: {done.stderr.decode(errors='replace')[-2000:]}")
        return done.stdout.decode(errors="replace") + done.stderr.decode(errors="replace")

    def admin(self) -> psycopg.Connection:
        """The database superuser: only this script's own set-up and look-ups, never Starlightbox's code."""
        return psycopg.connect(
            host="127.0.0.1", port=self.pg, dbname="immich", user="postgres", password=PASSWORD, autocommit=True
        )

    def one(self, sql: str) -> Any:
        with self.admin() as conn:
            row = conn.execute(sql).fetchone()
        return None if row is None else row[0]

    def start(self, version: str, embedding: str | None) -> None:
        """Start, and wait until the server of ``version`` answers and both vector indexes are there."""
        self.compose("up", "-d")

        def ready() -> bool:
            v = self.api.get("/server/version").json()
            indexes = "SELECT count(*) FROM pg_indexes WHERE indexname IN ('clip_index', 'face_index')"
            return (
                f"v{v['major']}.{v['minor']}.{v['patch']}" == version
                and self.one(indexes) == 2
                and (embedding is None or self.one(immich.EMBEDDING_TYPE_SQL) == embedding)
            )

        took = wait_for(f"Immich {version}", ready)
        note(f"Immich {version} ready after {took:.0f} s on Postgres {self.one('SHOW server_version')}")


# ----------------------------------------------------------------------------------------------------------------------
# Step 1: a v3.3.4 library
# ----------------------------------------------------------------------------------------------------------------------


def picture(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    small = Image.fromarray(rng.integers(0, 255, (6, 8, 3), dtype=np.uint8))
    out = io.BytesIO()
    small.resize((1600, 1200), Image.Resampling.BICUBIC).save(out, "JPEG", quality=85)
    return out.getvalue()


def account(stack: Stack) -> tuple[str, str]:
    """The admin (whose session the client then uses) and a read-only API key with ``asset.view`` only."""
    stack.api.post("/auth/admin-sign-up", json=ADMIN).raise_for_status()
    login = stack.api.post("/auth/login", json={k: ADMIN[k] for k in ("email", "password")}).raise_for_status().json()
    stack.api.headers["Authorization"] = f"Bearer {login['accessToken']}"
    key = stack.api.post("/api-keys", json={"name": "starlightbox-ro", "permissions": ["asset.view"]})
    return login["userId"], key.raise_for_status().json()["secret"]


def upload(stack: Stack) -> list[str]:
    ids = []
    for i in range(UPLOADS):
        when = datetime(2026, 1, 1 + i, 12, tzinfo=UTC).isoformat()
        answer = stack.api.post(
            "/assets",
            data={"fileCreatedAt": when, "fileModifiedAt": when},
            files={"assetData": (f"synthetic-{i}.jpg", picture(i), "image/jpeg")},
        )
        ids.append(answer.raise_for_status().json()["id"])
    done = "SELECT count(*) FROM asset_file WHERE type = 'thumbnail'"
    wait_for("the thumbnails of the uploads", lambda: stack.one(done) == UPLOADS)
    return ids


def set_config(stack: Stack, change: Any) -> None:
    """Read Immich's settings, change them, write them back."""
    config = stack.api.get("/system-config").raise_for_status().json()
    change(config)
    stack.api.put("/system-config", json=config).raise_for_status()


def our_model(config: dict[str, Any]) -> None:
    config["machineLearning"]["clip"]["modelName"] = search.MODEL


def vector_text(v: np.ndarray) -> str:
    return "[" + ",".join(f"{x:.9g}" for x in v) + "]"


def insert_library(stack: Stack, owner: str, e: SyntheticExtract, uploads: list[str]) -> np.ndarray:
    """The synthetic extract as Immich rows, plus vectors for the uploads and the hidden filler. Returns the uploads'
    vectors."""
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    ids = [uuid.UUID(bytes=row.tobytes()) for row in e.ids]
    rng = np.random.default_rng(1)

    def unit(n: int) -> np.ndarray:
        x = rng.standard_normal((n, EMBEDDING_DIM)).astype(np.float32)
        return x / np.linalg.norm(x, axis=1, keepdims=True)

    up, filler = unit(UPLOADS), unit(FILLER)
    filler_ids = [uuid.UUID(bytes=rng.bytes(16), version=4) for _ in range(FILLER)]
    asset_columns = (
        '"id", "ownerId", "type", "originalPath", "originalFileName", "fileCreatedAt", "fileModifiedAt", '
        '"localDateTime", "createdAt", "isFavorite", "visibility", "duplicateId", "thumbhash", "width", "height", '
        '"checksum", "checksumAlgorithm"'
    )
    with stack.admin() as conn, conn.transaction(), conn.cursor() as cur:
        with cur.copy(f"COPY asset ({asset_columns}) FROM STDIN") as copy:
            for i, asset in enumerate(ids):
                local = epoch + timedelta(microseconds=int(e.local_time[i]))
                copy.write_row(
                    (
                        asset,
                        owner,
                        "VIDEO" if e.video[i] else "IMAGE",
                        f"/data/upload/synthetic/{i}.jpg",
                        f"synthetic-{i}.jpg",
                        local,
                        local,
                        local,
                        epoch + timedelta(microseconds=int(e.created_at[i])),
                        bool(e.favourite[i]),
                        "archive" if e.archived[i] else "timeline",
                        uuid.uuid4() if e.duplicate[i] else None,
                        e.thumbhash[i],
                        int(e.width[i]) or None,
                        int(e.height[i]) or None,
                        hashlib.sha1(asset.bytes).digest(),
                        "sha1",
                    )
                )
            for i, asset in enumerate(filler_ids):
                copy.write_row(
                    (
                        *(asset, owner, "VIDEO", f"/data/upload/filler/{i}.mp4", f"filler-{i}.mp4"),
                        *(epoch, epoch, epoch, epoch, False, "hidden", None, None, None, None),
                        *(hashlib.sha1(asset.bytes).digest(), "sha1"),
                    )
                )
        with cur.copy(
            'COPY asset_exif ("assetId", description, latitude, longitude, "fileSizeInByte", city, state, country, '
            "make, model) FROM STDIN"
        ) as copy:
            for i, asset in enumerate(ids):
                place = [None if np.isnan(v) else float(v) for v in (e.lat[i], e.lon[i])]
                size = None if e.file_size[i] < 0 else int(e.file_size[i])
                texts = (e.city[i], e.state[i], e.country[i], e.make[i], e.model[i])
                copy.write_row((asset, e.caption[i] or "", *place, size, *texts))
        with cur.copy('COPY asset_file ("assetId", type, path, "updatedAt") FROM STDIN') as copy:
            for i, asset in enumerate(ids):
                if e.thumb_path[i] is not None:
                    copy.write_row((asset, "thumbnail", e.thumb_path[i], e.thumb_updated[i]))
        # pgvector's binary form: 23 million numbers as text take a minute to write.
        with cur.copy('COPY smart_search ("assetId", embedding) FROM STDIN (FORMAT BINARY)') as copy:
            head = struct.pack(">hh", EMBEDDING_DIM, 0)
            for some, vectors in ((ids, e.embedding), ([uuid.UUID(u) for u in uploads], up), (filler_ids, filler)):
                for asset, v in zip(some, vectors.astype(">f4"), strict=True):
                    copy.write_row((asset, head + v.tobytes()))

        # People: the keys of the extract name owners of their own; here everybody belongs to the one account.
        group = cur.execute('SELECT "clusterGroupId" FROM "user" WHERE id = %s', (owner,)).fetchone()
        groups = [uuid.UUID(key.split(":")[2]) for key in e.person_keys]
        for g, name in zip(groups, e.person_names, strict=True):
            cur.execute('INSERT INTO person_group (id, "clusterGroupId") VALUES (%s, %s)', (g, group[0]))
            cur.execute(
                'INSERT INTO person ("ownerId", "personGroupId", name) VALUES (%s, %s, %s)', (owner, g, name or "")
            )
        for a, p, area in zip(e.face_asset, e.face_person, e.face_area, strict=True):
            cur.execute(
                'INSERT INTO asset_face ("assetId", "personGroupId", "boundingBoxX2", "boundingBoxY2") '
                "VALUES (%s, %s, %s, 1)",
                (ids[a], groups[p], int(area)),
            )
    with stack.admin() as conn:
        conn.execute("VACUUM ANALYZE")
    return up


# ----------------------------------------------------------------------------------------------------------------------
# The checks after every step
# ----------------------------------------------------------------------------------------------------------------------


def use_role(port: int) -> None:
    """The builder and the API read libpq's variables; from here on they are our read-only role's."""
    os.environ |= {
        "PGHOST": "127.0.0.1",
        "PGPORT": str(port),
        "PGDATABASE": "immich",
        "PGUSER": ROLE,
        "PGPASSWORD": PASSWORD,
    }


def can_create(conn: psycopg.Connection) -> bool:
    return conn.execute("SELECT has_schema_privilege(%s, 'public', 'CREATE')", (setup_db.READERS,)).fetchone()[0]


def check_role(conn: psycopg.Connection) -> None:
    row = conn.execute(
        "SELECT rolconnlimit, rolconfig, rolcanlogin, rolsuper FROM pg_roles WHERE rolname = %s", (ROLE,)
    ).fetchone()
    check("the role, its limit and its read-only setting", row, (8, [immich.ROLE_READ_ONLY], True, False))
    may = {
        t: conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (ROLE, f"public.{t}")).fetchone()[0]
        for t in (*immich.TABLES, *immich.ALBUM_TABLES, *immich.REFUSED_TABLES)
    }
    check("SELECT on our 7 tables and the 2 of albums", [t for t, yes in may.items() if yes], list(may)[:9])


def check_no_write() -> None:
    with source.connect() as conn:
        for sql, error in (
            ('UPDATE asset SET "isFavorite" = true', psycopg.errors.ReadOnlySqlTransaction),
            ("SELECT count(*) FROM api_key", psycopg.errors.InsufficientPrivilege),
        ):
            try:
                conn.execute(sql)
                check(f"the role is refused: {sql[:20]}", "allowed", "refused")
            except error:
                check(f"the role is refused: {sql[:20]}", True)
        # Without its read-only setting the role still has no right to write.
        conn.execute("SET default_transaction_read_only = off")
        try:
            conn.execute('UPDATE asset SET "isFavorite" = true')
            check("the grants alone refuse a write", "allowed", "refused")
        except psycopg.errors.InsufficientPrivilege:
            check("the grants alone refuse a write", True)


def by_id(e: Extract) -> dict[bytes, int]:
    return {row.tobytes(): i for i, row in enumerate(e.ids)}


def check_extract(want: SyntheticExtract, uploads: dict[bytes, np.ndarray], kind: str) -> Extract:
    conn = source.connect()
    try:
        started = time.perf_counter()
        got = source.read_extract(conn)
        note(f"extract of {got.n} assets in {time.perf_counter() - started:.2f} s")
        with conn.cursor() as cur:
            check("the album grant is seen", immich.album_access(cur) is not None)
    finally:
        conn.close()
    check("schema check, and every visible asset read", got.n, want.n + UPLOADS)
    rows = by_id(got)
    order = np.array([rows.get(r.tobytes(), -1) for r in want.ids])
    check("the synthetic ids", bool((order >= 0).all()))
    for name in ("video", "favourite", "archived", "duplicate", "local_time", "created_at", "width", "height"):
        check(f"column {name}", bool(np.array_equal(getattr(got, name)[order], getattr(want, name))))
    for name in ("city", "state", "country", "make", "model", "thumb_path", "thumb_updated"):
        value = getattr(got, name)
        check(f"column {name}", [value[i] for i in order] == getattr(want, name))
    check("faces and people", (got.n_faces, got.n_people), (want.n_faces, want.n_people))
    expected = np.vstack([want.embedding, *uploads.values()])
    unit = expected / np.linalg.norm(expected, axis=1, keepdims=True)
    mine = got.embedding[np.concatenate([order, [rows[u] for u in uploads]])]
    error = float(np.abs(mine - unit).max())
    both = np.linalg.norm(mine.astype(np.float64), axis=1) * np.linalg.norm(unit.astype(np.float64), axis=1)
    cosine = float((1 - (mine.astype(np.float64) * unit).sum(axis=1) / both).max())
    note(f"embeddings as {kind}: largest difference per number {error:.1e}, largest cosine distance {cosine:.1e}")
    check("embeddings equal within the rounding", error < (1e-6 if kind == "vector" else 1.3e-4))
    paths = [got.thumb_path[rows[u]] for u in uploads]
    check("Immich's own thumbnails are where the builder looks", all(cells.mount_path(p) for p in paths))
    return got


def check_search(got: Extract) -> float:
    """Search and similar photos through the API's own pool, against the exact answer of numpy. Returns the recall.

    A result counts as right when it is no further away than the last exact one, give or take 1e-5: the copies in the
    library tie, and the rounding of ``halfvec`` may swap two photos that are equally far.
    """
    x = got.embedding.astype(np.float64)
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    row = by_id(got)
    picks = np.random.default_rng(3).choice(got.n, 40, replace=False)
    k = 50
    with source.connect() as conn, conn.cursor() as cur:
        owner = source.find_owner(cur).id
    db = search.Database(search.connect_from_environment, lambda cursor: owner)
    finder = search.Finder(db, None, search.LockCheck(lambda: "held"), dict)

    async def ask() -> tuple[list[float], int, int, float, list[float]]:
        recall, own, similar, wrong, times = [], 0, 0, 0.0, []
        for i in picks:
            distance = 1 - x @ x[i]
            last = np.sort(distance)[k]
            text = vector_text(x[i])
            started = time.perf_counter()
            near = await db.run(lambda cursor, mine, q=text: immich.nearest(cursor, mine, q, k + 1))
            times.append((time.perf_counter() - started) * 1000)
            found = {row[a.bytes]: float(d) for a, d in near}
            own += abs(near[0][1]) < 1e-5  # itself or a copy: the library has a group of more than 51 copies
            wrong = max(wrong, *(abs(d - distance[j]) for j, d in found.items()))
            recall.append(np.mean([distance[j] <= last + 1e-5 for j in found]))
            body, _ = await finder.similar(str(uuid.UUID(bytes=got.ids[i].tobytes())), k)
            best = 1 - float(np.delete(distance, i).min())
            similar += len(body["results"]) == k and abs(body["results"][0]["score"] - best) < 2e-4
        return recall, own, similar, wrong, times

    recall, own, similar, wrong, times = asyncio.run(ask())
    db.close()
    check("nearest: every photo finds itself or its copy first", own, len(picks))
    note(f"nearest {k + 1}: {np.mean(recall):.1%} of the exact answer, median {np.median(times):.1f} ms")
    note(f"the largest error of a distance: {wrong:.1e}")
    check("the distances are right", wrong < 1e-5)
    # The index is approximate and made anew in each upgrade, so now and then it misses a photo; more than 1 in 20 is
    # not that. Without the index Postgres must give the exact answer: that shows the vectors themselves are right.
    note(f"similar photos: the nearest one first for {similar} of {len(picks)}")
    check("similar photos answer", similar >= 0.95 * len(picks))
    with search.connect_from_environment() as conn:
        conn.execute("SET enable_indexscan = off")
        exact = 0
        for i in picks:
            distance = 1 - x @ x[i]
            rows = conn.execute(immich.NEAREST_SQL, {"owner": owner, "q": vector_text(x[i]), "k": k + 1}).fetchall()
            exact += all(distance[row[a.bytes]] <= np.sort(distance)[k] + 1e-5 for a, _ in rows)
        check("nearest without the index is exact", exact, len(picks))
    with search.connect_from_environment() as conn:
        sql = f"EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF) {immich.NEAREST_SQL}"
        plan = [row[0] for row in conn.execute(sql, {"owner": owner, "q": vector_text(x[picks[0]]), "k": 66})]
    for line in plan:
        if "clip_index" in line or "Order By" in line or "Execution Time" in line:
            # The vector itself is a thousand numbers.
            note(f"plan: {line.strip()[:70]}")
    check("the vector index answers", any("Index Scan using clip_index" in line for line in plan))
    return float(np.mean(recall))


def check_thumbnail(stack: Stack, key: str, asset: str) -> None:
    async def get(size: str) -> tuple[bytes, str]:
        server = thumbs.Immich(f"http://127.0.0.1:{stack.http}", key)
        try:
            return await server.image(asset, size)
        finally:
            await server.close()

    for size in thumbs.SIZES:
        data, media_type = asyncio.run(get(size))
        with Image.open(io.BytesIO(data)) as image:
            note(f"{size}: {media_type}, {image.size[0]} x {image.size[1]}")
        if size == "thumbnail":
            check("a cell from Immich's thumbnail", bool(cells.make_cell(data)))


def build(data: Path, *, if_changed: bool = False) -> pipeline.BuildResult:
    src = pipeline.PostgresSource()
    config = Config(data=data, threads=4, cells=False, if_changed=if_changed, overrides=data / "none", sources=data)
    try:
        return pipeline.build(config, src, seed=1, lock_state=lambda: "free", mem_available=lambda: 64 << 30)
    finally:
        src.close()


def view(data: Path, version: str) -> tuple[dict[bytes, str | None], dict[str, str | None], str]:
    """Star → constellation key, key → name, and the fit of one snapshot."""
    from constellation_core.snapshot import NONE, check_snapshot, read_file, read_sections

    folder = data / "snapshots" / version
    manifest = check_snapshot(folder)
    files = manifest["files"]
    ids = read_sections(read_file(folder, manifest, "ids.bin"), files["ids.bin"])["ids"]
    column = read_sections(read_file(folder, manifest, "points.bin"), files["points.bin"])["constellation"]
    words = manifest["dictionaries"]["constellations"]
    stars = {bytes(ids[i * 16 : i * 16 + 16]): None if c == NONE else words[c]["key"] for i, c in enumerate(column)}
    return stars, {w["key"]: w["name"] for w in words}, manifest["fit"]["version"]


def check_build(data: Path, before: pipeline.BuildResult) -> None:
    """The library did not change, so the saved fit, every id and every name must come through."""
    signature = state.load_state(data).signature
    quiet = build(data, if_changed=True)
    note(f"--if-changed right after the step: {quiet.outcome}")
    if quiet.outcome == "built":
        now = state.load_state(data).signature
        parts = [a.split("=")[0] for a, b in zip(signature.split(";"), now.split(";"), strict=True) if a != b]
        note(f"because the change signature moved for: {', '.join(parts)}")
    after = build(data)
    check("the build is incremental, with no new stars", (after.reason, after.placement.placed), ("incremental", 0))
    old, new = view(data, before.version), view(data, after.version)
    check("the same fit, constellation of every star, and names", new == old)


def step(stack: Stack, name: str, kind: str, world: dict[str, Any]) -> None:
    print(f"\n=== {name}", flush=True)
    check("the embedding column", stack.one(immich.EMBEDDING_TYPE_SQL), f"{kind}({EMBEDDING_DIM})")
    with stack.admin() as conn:
        check_role(conn)
    check_no_write()
    got = check_extract(world["want"], world["uploads"], kind)
    recall = check_search(got)
    # VectorChord's index is approximate on both versions, so v3 is the measure for v4.
    check("nearest: as good as on v3", recall >= world.setdefault("recall", recall) - 0.02)
    check_thumbnail(stack, world["key"], str(uuid.UUID(bytes=next(iter(world["uploads"])))))
    if "first" not in world:
        world["first"] = build(world["data"])
        stars = len(view(world["data"], world["first"].version)[0])
        names = view(world["data"], world["first"].version)[1]
        named = sum(n is not None for n in names.values())
        note(f"first build: {stars} stars, {len(names)} constellations, {named} named")
    else:
        check_build(world["data"], world["first"])


def check_jpeg_xl(stack: Stack, key: str, asset: str) -> None:
    print("\n=== JPEG XL thumbnails, the new choice in v4", flush=True)

    def jxl(config: dict[str, Any]) -> None:
        config["image"]["thumbnail"]["format"] = "jxl"

    set_config(stack, jxl)
    stack.api.post("/assets/jobs", json={"assetIds": [asset], "name": "regenerate-thumbnail"}).raise_for_status()
    where = f"SELECT path FROM asset_file WHERE type = 'thumbnail' AND \"assetId\" = '{asset}'"
    wait_for("a JPEG XL thumbnail", lambda: str(stack.one(where)).endswith(".jxl"))
    raw = httpx.get(f"http://127.0.0.1:{stack.http}/api/assets/{asset}/thumbnail", headers={"x-api-key": key})
    check("Immich says image/jxl", raw.headers["content-type"], "image/jxl")
    check("its first bytes are ones we know", raw.content.startswith(cells.JPEG_XL_MAGIC))
    try:
        check_thumbnail(stack, key, asset)
        check("the API refuses it", "accepted", "refused")
    except ApiError as exc:
        check("the API refuses it", exc.code, "immich_unavailable")


# ----------------------------------------------------------------------------------------------------------------------
# Step 4: Immich's documented backup and restore
# ----------------------------------------------------------------------------------------------------------------------

SEARCH_PATH = "SELECT pg_catalog.set_config('search_path', '', false);"
SEARCH_PATH_FIX = "SELECT pg_catalog.set_config('search_path', 'public, pg_catalog', true);"
#: What Immich's own restore (Administration > Maintenance) runs first (database-backup.service.ts).
RESET_SQL = (
    "DROP SCHEMA public CASCADE; CREATE SCHEMA public; GRANT ALL ON SCHEMA public TO postgres; "
    "GRANT ALL ON SCHEMA public TO public;"
)


def dump(stack: Stack, path: Path) -> None:
    """Immich's documented command: ``pg_dump --clean --if-exists``. Without the rows of Immich's place names: a
    restore spends minutes on their text indexes, and nothing here reads them."""
    with stack.admin() as conn:
        conn.execute("TRUNCATE geodata_places")
    out = subprocess.run(
        [
            *("docker", "compose", "-p", PROJECT, "-f", str(stack.file), "exec", "-T", "database"),
            *("pg_dump", "--clean", "--if-exists", "--dbname=immich", "--username=postgres"),
        ],
        env={**os.environ, **stack.tags},
        capture_output=True,
        check=True,
    ).stdout
    path.write_bytes(gzip.compress(out, 1))
    grants = sum(line.startswith(b"GRANT") and ROLE.encode() in line for line in out.splitlines())
    note(f"backup: {len(out) / 1e6:.0f} MB, {grants} GRANT lines name {ROLE}")
    check("the role itself is not in the backup", b"CREATE ROLE" in out, False)


def check_restore(name: str, tag: str, backup: Path, kind: str, world: dict[str, Any]) -> None:
    print(f"\n=== restore: {name}", flush=True)
    box, volume, port = f"{PROJECT}-restore", f"{PROJECT}-restore", free_port()
    label = f"com.docker.compose.project={PROJECT}"
    sh("docker", "volume", "create", "--label", label, volume)
    sh(
        *("docker", "run", "-d", "--name", box, "--label", label, "--memory", "1g", "--shm-size", "128m"),
        *("-p", f"127.0.0.1:{port}:5432", "-v", f"{volume}:/var/lib/postgresql/data"),
        *("-e", "POSTGRES_USER=postgres", "-e", f"POSTGRES_PASSWORD={PASSWORD}", "-e", "POSTGRES_DB=immich"),
        *("-e", "POSTGRES_INITDB_ARGS=--data-checksums", f"{POSTGRES}:{tag}"),
    )

    def admin() -> psycopg.Connection:
        return psycopg.connect(
            host="127.0.0.1", port=port, dbname="immich", user="postgres", password=PASSWORD, autocommit=True
        )

    def restore() -> subprocess.CompletedProcess[bytes]:
        sql = gzip.decompress(backup.read_bytes()).replace(SEARCH_PATH.encode(), SEARCH_PATH_FIX.encode())
        psql = ("psql", "--dbname=immich", "--username=postgres", "--single-transaction", "--set", "ON_ERROR_STOP=on")
        return sh("docker", "exec", "-i", box, *psql, stdin=sql, ok=False)

    def tables() -> int:
        with admin() as conn:
            return conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'").fetchone()[0]

    try:
        wait_for("the empty Postgres", lambda: admin().close() is None)
        time.sleep(3)  # the image restarts Postgres once after its first set-up
        wait_for("the empty Postgres", lambda: admin().close() is None)
        first = restore()
        errors = [line for line in first.stderr.decode(errors="replace").splitlines() if "ERROR" in line]
        note(f"without our role: psql exit {first.returncode}, {errors[-1:] or 'no error'}")
        check("without our role the restore fails", first.returncode != 0)
        check("and names the role", any(f'role "{ROLE}" does not exist' in line for line in errors))
        check("and leaves nothing behind", tables(), 0)
        with admin() as conn:
            for sql in ROLE_SQL:
                conn.execute(sql)
        again = restore()
        # VectorChord tells how it builds its index, at level INFO.
        said = [line for line in again.stderr.decode().splitlines() if not line.startswith("INFO:")]
        check("with the role created first it works", (again.returncode, said), (0, []))
        use_role(port)
        with admin() as conn:
            check_role(conn)
            # A fresh restore has no statistics, and our queries then get a bad plan (0.2 s becomes a minute) until
            # Postgres gathers them by itself.
            conn.execute("ANALYZE")
        # A backup has no settings of the database, so Immich's `vchordrq.probes` is gone; the API must bring its own.
        check_search(check_extract(world["want"], world["uploads"], kind))
        with admin() as conn:
            conn.execute(RESET_SQL)
        third = restore()
        check("a restore over a running install, as Immich's own page does it", third.returncode, 0)
        with admin() as conn:
            check_role(conn)
    finally:
        sh("docker", "rm", "-f", box, ok=False)
        sh("docker", "volume", "rm", volume, ok=False)


# ----------------------------------------------------------------------------------------------------------------------


def refuse_wrong_host() -> None:
    # A deployment under /data is a reason to stop. An unrelated data disk is common on test machines.
    data = Path("/data")
    if data.is_dir() and (
        not os.access(data, os.R_OK | os.X_OK) or any(data.glob("*/constellation")) or any(data.glob("*/starlightbox"))
    ):
        raise SystemExit("cannot rule out a Starlightbox deployment under /data; not starting")
    names = sh("docker", "ps", "-a", "--format", "{{.Names}}").stdout.decode().split()
    # A volume of an interrupted run would be used again, with its half-done database.
    names += sh("docker", "volume", "ls", "--format", "{{.Name}}").stdout.decode().split()
    taken = [n for n in names if n.startswith(("immich", PROJECT))]
    if taken:
        raise SystemExit(f"containers or volumes in the way: {', '.join(taken)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--keep", action="store_true", help="leave the containers, volumes and work folder")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    refuse_wrong_host()
    # On disk, not in a /tmp that may be memory.
    work = Path(tempfile.mkdtemp(prefix="constellation-upgrade.", dir=Path.home()))
    stack = Stack(work)
    started = time.monotonic()
    try:
        print(f"=== set-up: Immich {V3}", flush=True)
        stack.start(V3, None)
        owner, key = account(stack)
        uploads = upload(stack)
        set_config(stack, our_model)
        wait_for("1024 dimensions", lambda: stack.one(immich.EMBEDDING_TYPE_SQL) == immich.EMBEDDING_TYPES[0])
        want = synthetic_extract(SEED)
        vectors = insert_library(stack, owner, want, uploads)
        with stack.admin() as conn:
            # Exercise the managed role across both upgrades alongside the original hand-made login.
            setup_db.apply(conn, MANAGED, PASSWORD)
            check("setup restricts CREATE on Postgres 14", can_create(conn), False)
            for sql in (*ROLE_SQL, GRANT_SQL):
                conn.execute(sql)
        use_role(stack.pg)
        (work / "data").mkdir()
        world: dict[str, Any] = {
            "want": want,
            "uploads": {uuid.UUID(u).bytes: v for u, v in zip(uploads, vectors, strict=True)},
            "key": key,
            "data": work / "data",
        }
        step(stack, f"Immich {V3}, Postgres 14", "vector", world)
        dump(stack, work / "v3.sql.gz")

        stack.compose("stop", "-t", "60")
        stack.tags["SERVER_TAG"] = V4
        stack.start(V4, immich.EMBEDDING_TYPES[1])
        step(stack, f"Immich {V4}, still Postgres 14", "halfvec", world)

        stack.compose("down", "-t", "60")  # keeps the volumes
        stack.tags["POSTGRES_TAG"] = PG19
        stack.start(V4, immich.EMBEDDING_TYPES[1])
        step(stack, f"Immich {V4}, moved to Postgres 19", "halfvec", world)
        ls = stack.compose("exec", "-T", "database", "ls", "/var/lib/postgresql/data")
        note(f"the database folder now holds: {', '.join(ls.split())}")
        log = re.sub(r"\x1b\[[0-9;]*m", "", stack.compose("logs", "server"))
        said = [line.split("] ")[-1].strip() for line in log.splitlines()]
        # Immich compares its own schema at every start. This short-lived server may miss the indexes of its place names
        # (their import was cut off); a line on a table of ours or on the role would be about us.
        ours = [m for m in said if m.startswith("- ") and any(f'"{t}"' in m for t in (*immich.TABLES, ROLE))]
        check("Immich's own schema check says nothing about our tables or role", ours, [])
        with stack.admin() as conn:
            check("the upgraded login still lacks CREATE", can_create(conn), False)
            check("setup recognises the upgraded login", setup_db.apply(conn, MANAGED, PASSWORD)[0], False)
            check("undo recognises the upgraded login", setup_db.undo(conn, MANAGED))
            check("undo restores CREATE after the upgrade", can_create(conn), True)
            check(
                "undo releases SELECT after the upgrade",
                conn.execute("SELECT has_table_privilege(%s, 'asset', 'SELECT')", (setup_db.READERS,)).fetchone()[0],
                False,
            )
        dump(stack, work / "v4.sql.gz")
        check_jpeg_xl(stack, key, uploads[0])

        stack.compose("stop", "-t", "60")  # room for the second Postgres
        check_restore(f"a {V3} backup on an empty Postgres 14", PG14, work / "v3.sql.gz", "vector", world)
        check_restore(f"a {V4} backup on an empty Postgres 19", PG19, work / "v4.sql.gz", "halfvec", world)
    finally:
        if args.keep:
            print(f"\nkept: compose project {PROJECT}, {work}")
        else:
            stack.compose("down", "-v", "--remove-orphans", ok=False)
            shutil.rmtree(work, ignore_errors=True)
    print(f"\n{'all checks passed' if not failed else f'{len(failed)} checks failed: ' + '; '.join(failed)}", end="")
    print(f" in {time.monotonic() - started:.0f} s\nremove the images: docker rmi {' '.join(IMAGES)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""Two accounts in a real Immich: only the chosen one shows, and search stays good for a small part of a library.

    uv run python deploy/test-owner-filter.py [v3|v4] [--keep]     # never next to an Immich in use; v3 and v4 may run
                                                                   # at the same time

Everything is made up, as in ``test-immich-upgrade.py``, whose set-up this borrows. One Immich with its own database
image: v3.3.4 on Postgres 14 with ``vector``, or v4.0.1 on Postgres 19 with ``halfvec``.

1. A library of one account with 98,000 photos: the queries give the rows and the change signature they gave before
   there was an account filter.
2. A second account with 2,000 photos comes in, with everything that ties two accounts together: a person both know, a
   shared album, partner sharing. Then, for each account: the builder's extract, "Sources", hidden points, search and
   similar photos, the change signature, and what Immich says about the API keys. Nothing of the other one may show.
3. Search for both: the recall against the exact answer of numpy, the time, and how Postgres answers.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import logging
import os
import re
import shutil
import struct
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from constellation_api import search, sources
from constellation_builder import source
from constellation_builder.extract import EMBEDDING_DIM
from constellation_core import immich
from constellation_core.sources import Rules

spec = importlib.util.spec_from_file_location("upgrade", Path(__file__).with_name("test-immich-upgrade.py"))
assert spec is not None and spec.loader is not None
up: Any = importlib.util.module_from_spec(spec)
sys.modules["upgrade"] = up
spec.loader.exec_module(up)
check, note = up.check, up.note

PG19 = "19-vectorchord1.5.0"
SETUPS = {"v3": (up.V3, up.PG14, "vector"), "v4": (up.V4, PG19, "halfvec")}
BIG, SMALL = 98_000, 2_000
QUERIES, K = 40, 50
CLUSTERS = 300
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
CLAUSE = '"ownerId" = %(owner)s::uuid'

#: The change signature from before there was an account filter. Installations have it saved, so it must stay the same.
OLD_SIGNATURE_SQL = (
    "SELECT concat_ws(';', 'smart_search=' || (SELECT count(*) FROM smart_search), "
    + ", ".join(
        f"""'{t}=' || (SELECT count(*) || ':' || coalesce(max("updateId"::text), '') FROM {t})"""
        for t in immich.SIGNATURE_TABLES
    )
    + ")"
)


def vectors(n: int, seed: int) -> np.ndarray:
    """``n`` unit vectors like those of photos: both accounts photograph the same ``CLUSTERS`` kinds of things, and
    what differs within a kind lies in a few dozen directions, not in all 1024."""
    fixed = np.random.default_rng(0)
    basis = fixed.standard_normal((64, EMBEDDING_DIM)).astype(np.float32)
    kinds = fixed.standard_normal((CLUSTERS, 64)).astype(np.float32)
    rng = np.random.default_rng(seed)
    latent = kinds[rng.integers(0, CLUSTERS, n)] + 0.7 * rng.standard_normal((n, 64)).astype(np.float32)
    x = latent @ basis + 1.5 * rng.standard_normal((n, EMBEDDING_DIM)).astype(np.float32)
    return x / np.linalg.norm(x, axis=1, keepdims=True)


class Person:
    """One account of the library: its id, its photos and their vectors, by row."""

    def __init__(self, name: str, n: int, seed: int) -> None:
        rng = np.random.default_rng(seed)
        self.name = name
        self.x = vectors(n, seed)
        self.ids = [uuid.UUID(bytes=rng.bytes(16), version=4) for _ in range(n)]
        self.id = uuid.UUID(int=0)
        self.key = ""
        self.quiet_key = ""

    def rows(self) -> dict[uuid.UUID, int]:
        return {u: i for i, u in enumerate(self.ids)}


def join(stack: Any, person: Person, admin: bool) -> None:
    """Make the account in Immich, with a key that may say whose it is and one that may not."""
    login = {"email": f"{person.name}@example.com", "password": up.PASSWORD}
    if admin:
        stack.api.post("/auth/admin-sign-up", json={**login, "name": person.name}).raise_for_status()
    else:
        stack.api.post("/admin/users", json={**login, "name": person.name}).raise_for_status()
    own = httpx.Client(base_url=stack.api.base_url, timeout=60)
    answer = own.post("/auth/login", json=login).raise_for_status().json()
    person.id = uuid.UUID(answer["userId"])
    own.headers["Authorization"] = f"Bearer {answer['accessToken']}"
    if admin:
        stack.api.headers["Authorization"] = own.headers["Authorization"]
    made = []
    for permissions in (["asset.view", "user.read"], ["asset.view"]):
        key = own.post("/api-keys", json={"name": "constellation", "permissions": permissions})
        made.append(key.raise_for_status().json()["secret"])
    person.key, person.quiet_key = made


def insert(stack: Any, person: Person) -> None:
    """The person's photos, with their vectors. The vector index is made again afterwards, as Immich does it."""
    with stack.admin() as conn, conn.transaction(), conn.cursor() as cur:
        [index] = cur.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'clip_index'").fetchone()
        cur.execute("DROP INDEX clip_index")
        columns = (
            '"id", "ownerId", "type", "originalPath", "originalFileName", "fileCreatedAt", "fileModifiedAt", '
            '"localDateTime", "createdAt", "visibility", "width", "height", "checksum", "checksumAlgorithm"'
        )
        with cur.copy(f"COPY asset ({columns}) FROM STDIN") as copy:
            for i, asset in enumerate(person.ids):
                when = EPOCH + timedelta(days=15_000 + i % 4000, seconds=i)
                file = f"{person.name}-{i}.jpg"
                path = f"/data/library/{person.name}/{i % 7}/{file}"
                kind = "VIDEO" if i % 50 == 0 else "IMAGE"
                digest = hashlib.sha1(asset.bytes).digest()
                copy.write_row((asset, person.id, kind, path, file, *([when] * 4), "timeline", 40, 30, digest, "sha1"))
        with cur.copy('COPY asset_exif ("assetId", description, city) FROM STDIN') as copy:
            for i, asset in enumerate(person.ids):
                copy.write_row((asset, f"{person.name} caption {i}", f"{person.name}ville"))
        with cur.copy('COPY smart_search ("assetId", embedding) FROM STDIN (FORMAT BINARY)') as copy:
            head = struct.pack(">hh", EMBEDDING_DIM, 0)
            big_endian = person.x.astype(">f4")
            if stack.kind == "halfvec":
                big_endian = person.x.astype(">f2")
            for asset, v in zip(person.ids, big_endian, strict=True):
                copy.write_row((asset, head + v.tobytes()))
        cur.execute(index)
    with stack.admin() as conn:
        conn.execute("VACUUM ANALYZE")


def tie(stack: Any, big: Person, small: Person) -> None:
    """What makes two accounts touch in Immich. The names say whose they are."""
    group, other_group = uuid.uuid4(), uuid.uuid4()
    with stack.admin() as conn, conn.transaction(), conn.cursor() as cur:
        [cluster] = cur.execute('SELECT "clusterGroupId" FROM "user" WHERE id = %s', (big.id,)).fetchone()
        for g in (group, other_group):
            cur.execute('INSERT INTO person_group (id, "clusterGroupId") VALUES (%s, %s)', (g, cluster))
        for owner, g, name in (
            (big, group, "big: a friend"),
            (small, group, "small: a friend"),
            (big, other_group, "big: somebody"),
        ):
            cur.execute(
                'INSERT INTO person ("ownerId", "personGroupId", name) VALUES (%s, %s, %s)', (owner.id, g, name)
            )
        for photo, g in ((big.ids[1], group), (big.ids[2], other_group), (small.ids[1], group), (small.ids[2], group)):
            cur.execute(
                'INSERT INTO asset_face ("assetId", "personGroupId", "boundingBoxX2", "boundingBoxY2") '
                "VALUES (%s, %s, 10, 10)",
                (photo, g),
            )
        for name, whose, photos in (
            ("shared album", big, [*big.ids[:8], *small.ids[:3]]),
            ("big: an album", big, big.ids[:5]),
            ("small: a secret", small, big.ids[:2]),  # Immich lets a partner do this, and does not show it to big
        ):
            album = uuid.uuid4()
            cur.execute('INSERT INTO album (id, "albumName") VALUES (%s, %s)', (album, name))
            cur.execute(
                """INSERT INTO album_user ("albumId", "userId", role) VALUES (%s, %s, 'owner')""", (album, whose.id)
            )
            if name == "shared album":
                cur.execute(
                    """INSERT INTO album_user ("albumId", "userId", role) VALUES (%s, %s, 'editor')""",
                    (album, small.id),
                )
            for photo in photos:
                cur.execute('INSERT INTO album_asset ("albumId", "assetId") VALUES (%s, %s)', (album, photo))
        cur.execute('INSERT INTO partner ("sharedById", "sharedWithId") VALUES (%s, %s)', (big.id, small.id))


# ----------------------------------------------------------------------------------------------------------------------


def check_single_account(big: Person) -> None:
    """A library of one account: the same rows and the same signature as without the filter."""
    with source.connect() as conn, conn.cursor() as cur:
        found = source.find_owner(cur, {})
        check("the only account is found without a setting", (found.id, found.chosen), (big.id, False))
        started = time.perf_counter()
        new = immich.change_signature(cur, big.id)
        note(f"change signature in {(time.perf_counter() - started) * 1000:.0f} ms")
        check("the change signature is the old one", new == cur.execute(OLD_SIGNATURE_SQL).fetchone()[0])
        for name in ("ASSETS_SQL", "FACES_SQL", "PEOPLE_SQL", "WAITING_SQL", "FOLDERS_SQL", "SUMMARY_SQL"):
            sql = getattr(immich, name)
            old = re.sub(r'\w+\."ownerId" = %\(owner\)s::uuid', "true", sql)
            same = cur.execute(sql, {"owner": big.id}).fetchall() == cur.execute(old).fetchall()
            check(f"{name}: the same rows as without the filter", CLAUSE not in old and same)


def compare_speed(big: Person) -> None:
    """Search in a library of one account, with and without the filter, in turns."""
    old = re.sub(r'\w+\."ownerId" = %\(owner\)s::uuid', "true", immich.NEAREST_SQL)
    took: dict[str, list[float]] = {"with": [], "without": []}
    same = 0
    with search.connect_from_environment() as conn:
        for i in range(QUERIES):
            values = {"q": up.vector_text(big.x[i * 7]), "k": K}
            rows = {}
            for name in ("with", "without") if i % 2 else ("without", "with"):
                started = time.perf_counter()
                if name == "with":
                    rows[name] = conn.execute(immich.NEAREST_SQL, {**values, "owner": big.id}).fetchall()
                else:
                    rows[name] = conn.execute(old, values).fetchall()
                took[name].append((time.perf_counter() - started) * 1000)
            same += rows["with"] == rows["without"]
    note(f"search with the filter {np.median(took['with']):.1f} ms, without it {np.median(took['without']):.1f} ms")
    check("search: the same answers as without the filter", same, QUERIES)


def check_album_names(stack: Any, big: Person) -> None:
    """Without a grant on ``album_user`` nobody can tell whose an album is, so none is named."""
    with source.connect() as conn, conn.cursor() as cur:
        check("no album is named without the grant on album_user", sources.choices_of(cur, big.id)["albums"], None)
    with stack.admin() as conn:
        conn.execute(f"GRANT SELECT ON {immich.MEMBER_TABLE} TO {up.ROLE}")


def check_account(me: Person, other: Person, url: str) -> None:
    """Everything the builder and the API read, for one account of the two."""
    check("a key with user.read says whose it is", source.owner_of_key(url, me.key) == me.id)
    check("a key without it may not, and that is no error", source.owner_of_key(url, me.quiet_key), None)
    os.environ[immich.OWNER_ENV] = str(me.id)
    conn = source.connect()
    try:
        started = time.perf_counter()
        got = source.read_extract(conn)
        note(f"extract of {got.n} assets in {time.perf_counter() - started:.1f} s")
        ids = {uuid.UUID(bytes=row.tobytes()) for row in got.ids}
        check("extract: exactly the account's photos", ids == set(me.ids))
        check("extract: only its captions and places", {c.split()[0] for c in got.caption if c}, {me.name})
        check("extract: only its names of people", all(n and n.startswith(me.name) for n in got.person_names))
        check("extract: only its keys of people", {k.split(":")[1] for k in got.person_keys}, {str(me.id)})
        check("extract: faces", got.n_faces, 2)
        with conn.cursor() as cur:
            choices = sources.choices_of(cur, me.id)
            check(
                "folders", {f["path"].split("/")[3] for f in choices["folders"] if f["path"].count("/") > 2}, {me.name}
            )
            albums = {a["name"]: a["count"] for a in choices["albums"]}
            check(
                "albums", albums, {"shared album": 3} if me.name == "small" else {"shared album": 8, "big: an album": 5}
            )
            check("people", all(p["name"].startswith(me.name) for p in choices["people"]))
            check("videos", choices["types"]["video"], len(range(0, len(me.ids), 50)))
            ex = immich.rules_exclusion(Rules(types=("video",)), None)
            hidden = set(immich.excluded_ids(cur, me.id, ex))
            check("hidden points", hidden == set(me.ids[::50]))
            mine, theirs = me.ids[3], other.ids[3]
            check("its photo has an embedding", immich.embedding_of(cur, me.id, mine) is not None)
            check("a photo of the other account has none", immich.embedding_of(cur, me.id, theirs), None)
    finally:
        conn.close()


def check_signature(stack: Any, me: Person, other: Person) -> None:
    def signature() -> str:
        with source.connect() as conn, conn.cursor() as cur:
            return immich.change_signature(cur, me.id)

    before = signature()
    touch = 'UPDATE asset SET "isFavorite" = NOT "isFavorite" WHERE id = %s'
    with stack.admin() as conn:
        conn.execute(touch, (other.ids[9],))
        check("a change of the other account starts no build", signature() == before)
        conn.execute(touch, (me.ids[9],))
        check("a change of its own does", signature() != before)


def check_nobody_chosen() -> None:
    with source.connect() as conn, conn.cursor() as cur:
        try:
            source.find_owner(cur, {})
            check("with two accounts and no choice the build stops", "went on", "stopped")
        except source.SourceError as exc:
            check("with two accounts and no choice the build stops", "2 accounts have photos" in str(exc))


def measure_search(me: Person, other: Person) -> None:
    """Half of the questions are the account's own photos (similar photos), half are the other's: a search can be about
    anything, also about what this account has little of."""
    rng = np.random.default_rng(5)
    rows = me.rows()
    db = search.Database(search.connect_from_environment, lambda cursor: me.id)

    async def ask(q: np.ndarray) -> tuple[float, float, int]:
        text = up.vector_text(q)
        started = time.perf_counter()
        near = await db.run(lambda cursor, owner: immich.nearest(cursor, owner, text, K))
        took = (time.perf_counter() - started) * 1000
        distance = 1 - me.x @ q
        last = np.partition(distance, K - 1)[K - 1]
        right = sum(distance[rows[a]] <= last + 1e-5 for a, _ in near if a in rows)
        return right / K, took, sum(a not in rows for a, _ in near)

    async def all_of(questions: np.ndarray) -> list[tuple[float, float, int]]:
        return [await ask(q) for q in questions]

    questions = {
        "its own photos": me.x[rng.choice(len(me.ids), QUERIES, replace=False)],
        "anything else": other.x[rng.choice(len(other.ids), QUERIES, replace=False)],
    }

    async def everything() -> dict[str, list[tuple[float, float, int]]]:
        return {name: await all_of(q) for name, q in questions.items()}

    for name, out in asyncio.run(everything()).items():
        recall, took, strangers = (np.array(column) for column in zip(*out, strict=True))
        note(
            f"{me.name} ({len(me.ids)} photos), {name}: recall@{K} {recall.mean():.1%} (lowest {recall.min():.0%}), "
            f"median {np.median(took):.0f} ms, slowest {took.max():.0f} ms"
        )
        check(f"{me.name}, {name}: no photo of the other account", int(strangers.sum()), 0)
        check(f"{me.name}, {name}: recall of at least 95 %", bool(recall.mean() >= 0.95))
    db.close()
    with search.connect_from_environment() as conn:
        values = {"owner": me.id, "q": up.vector_text(questions["its own photos"][0]), "k": K}
        plan = conn.execute(f"EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF) {immich.NEAREST_SQL}", values).fetchall()
        lines = [line for (line,) in plan]
        for line in lines:
            if re.search(r"Scan|Rows Removed|Execution|Sort Method", line):
                note(f"plan: {line.strip()[:100]}")
        used = any("Index Scan using clip_index" in line for line in lines)
        note(f"{me.name}: {'the vector index answers' if used else 'an exact search of the account answers'}")
        # Postgres chooses between the two by its statistics. So the index must be good for a small account as well: it
        # then goes past all the photos of the other one.
        conn.execute("SET enable_sort = off")
        text = "\n".join(line for (line,) in conn.execute(f"EXPLAIN {immich.NEAREST_SQL}", values))
        check(f"{me.name}: the vector index can answer the query", "Index Scan using clip_index" in text)
        for name, some in questions.items():
            recall, times = [], []
            for q in some:
                started = time.perf_counter()
                near = conn.execute(immich.NEAREST_SQL, {**values, "q": up.vector_text(q)}).fetchall()
                times.append((time.perf_counter() - started) * 1000)
                distance = 1 - me.x @ q
                recall.append(sum(distance[rows[a]] <= np.sort(distance)[K - 1] + 1e-5 for a, _ in near) / K)
            note(f"through the index, {name}: recall@{K} {np.mean(recall):.1%}, median {np.median(times):.0f} ms")
            check(f"{me.name}, {name}: recall of at least 95 % through the index", bool(np.mean(recall) >= 0.95))


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("version", choices=SETUPS, nargs="?", default="v4")
    parser.add_argument("--keep", action="store_true", help="leave the containers, volumes and work folder")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    server, postgres, kind = SETUPS[args.version]
    up.PROJECT = f"constellation-owner-test-{args.version}"
    up.refuse_wrong_host()
    for name in (immich.OWNER_ENV, *source.KEY_ENV):
        os.environ.pop(name, None)
    work = Path(tempfile.mkdtemp(prefix="constellation-owner.", dir=Path.home()))
    stack = up.Stack(work)
    stack.kind = kind
    stack.tags = {"SERVER_TAG": server, "POSTGRES_TAG": postgres}
    started = time.monotonic()
    try:
        stack.start(server, None)
        big, small = Person("big", BIG, 1), Person("small", SMALL, 2)
        join(stack, big, admin=True)
        join(stack, small, admin=False)
        up.set_config(stack, up.our_model)
        up.wait_for("1024 numbers", lambda: stack.one(immich.EMBEDDING_TYPE_SQL) == f"{kind}({EMBEDDING_DIM})")
        with stack.admin() as conn:
            for sql in (*up.ROLE_SQL, up.GRANT_SQL):
                conn.execute(sql)
        up.use_role(stack.pg)
        print(f"\n=== {server}, {kind}: one account", flush=True)
        insert(stack, big)
        note(f"{BIG} photos in after {time.monotonic() - started:.0f} s")
        check_single_account(big)
        compare_speed(big)
        print(f"\n=== {server}, {kind}: two accounts", flush=True)
        insert(stack, small)
        tie(stack, big, small)
        check_nobody_chosen()
        check_album_names(stack, big)
        for me, other in ((small, big), (big, small)):
            print(f"\n=== {me.name}", flush=True)
            check_account(me, other, f"http://127.0.0.1:{stack.http}")
            check_signature(stack, me, other)
            measure_search(me, other)
    finally:
        if args.keep:
            print(f"\nkept: compose project {up.PROJECT}, {work}")
        else:
            stack.compose("down", "-v", "--remove-orphans", ok=False)
            shutil.rmtree(work, ignore_errors=True)
    failed = up.failed
    print(f"\n{'all checks passed' if not failed else f'{len(failed)} checks failed: ' + '; '.join(failed)}", end="")
    print(f" in {time.monotonic() - started:.0f} s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

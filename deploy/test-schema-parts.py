"""Take one right or one column of a real, empty Immich away at a time, and check what Starlightbox does.

    uv run python deploy/test-schema-parts.py --immich v4.0.1 --dumps ~/.cache/constellation-dumps

Everything is made up: the account, the photos, the people. Immich itself runs once per version, for about a minute, to
make its tables; ``--dumps`` keeps them, and every later run needs only a Postgres of 1 GB. Containers, volumes and the
work folder are removed at the end; the dumps and the images stay.

- every table of ours, without the right to read it, and every column we name, gone;
- something required: no build, the last map untouched, and similar photos still answer unless nobody can tell any more
  whose or how hidden a photo is;
- something optional: a build that is not a refit, with a map that is the same byte for byte;
- it comes back by itself; for a right, after ``setup-db``;
- new photos in a stack and in an album that is left out, while nobody can ask about stacks or albums;
- two accounts with everything between them that Immich allows, and each part off in turn and all at once: nothing of
  the other account, and no hidden, locked, trashed or offline photo, in the builder or in what the API reads;
- ``--earlier DIR``, a checkout of the code from before parts could be missing: the new code finds nothing to do after a
  build of the old one.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import psycopg
from constellation_api import search
from constellation_api import sources as api_sources
from constellation_builder import pipeline, setup_db, source, state
from constellation_builder.cli import Config
from constellation_builder.synthetic import SyntheticExtract, synthetic_extract
from constellation_core import immich, sources
from constellation_core.snapshot import check_snapshot


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), Path(__file__).with_name(f"{name}.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


up = _load("test-immich-upgrade")
up.PROJECT = PROJECT = "constellation-parts-test"
up.UPLOADS = up.FILLER = 0
check, note, sh = up.check, up.note, up.sh

#: The Postgres of each version's own compose file.
POSTGRES = {"v3.3.4": up.PG14, "v3.4.3": up.PG14, "v4.0.1": "19-vectorchord1.5.0"}
SEED = 45
PRIVACY = ("id", "ownerId", "visibility", "deletedAt", "isOffline", "status")
EXIF = {
    **dict.fromkeys(("latitude", "longitude", "city", "state", "country"), ("places",)),
    **dict.fromkeys(("make", "model", "fileSizeInByte"), ("cameras",)),
    "description": ("captions",),
}


def expected(table: str, column: str | None) -> tuple[str, ...]:
    """The optional parts that must be off; none when there may be no build. Written out here on its own, so a wrong
    entry in the app's list is found."""
    if table == "asset":
        return ("stacks",) if column == "stackId" else ()
    if table in ("asset_file", "smart_search"):
        return ()
    if table == "asset_exif":
        return EXIF.get(column or "", ("places", "captions", "cameras"))
    return {"asset_face": ("faces",), "person": ("faces",), "stack": ("stacks",)}.get(table, ("albums",))


# ----------------------------------------------------------------------------------------------------------------------
# An empty Immich of one version, as a dump
# ----------------------------------------------------------------------------------------------------------------------


def make_dump(version: str, path: Path, work: Path) -> None:
    """Start Immich, sign up, choose our model, write its database down. Checks the version call on the way."""
    stack = up.Stack(work)
    stack.tags = {"SERVER_TAG": version, "POSTGRES_TAG": POSTGRES[version]}
    try:
        stack.start(version, None)
        asked = source.server_version({"STARLIGHTBOX_IMMICH_URL": f"http://127.0.0.1:{stack.http}"})
        check("Immich says its version, without a key", asked and f"v{immich.version_text(asked)}", version)
        check("and we tested that one", asked is not None and immich.version_tested(asked))
        up.account(stack)
        up.set_config(stack, up.our_model)
        up.wait_for("1024 dimensions", lambda: "(1024)" in stack.one(immich.EMBEDDING_TYPE_SQL))
        stack.compose("stop", "-t", "30", "server", "redis")
        up.dump(stack, path)
    finally:
        stack.compose("down", "-v", "--remove-orphans", ok=False)


class Box:
    """A Postgres of our own with the dump in it. Looks enough like ``Stack`` for ``insert_library``."""

    def __init__(self, version: str, dump: Path) -> None:
        self.port, self.tag = up.free_port(), POSTGRES[version]
        label = f"com.docker.compose.project={PROJECT}"
        sh(
            *("docker", "run", "-d", "--name", PROJECT, "--label", label, "--memory", "1g", "--shm-size", "128m"),
            *("--cpus", "2", "--tmpfs", "/tmp", "-p", f"127.0.0.1:{self.port}:5432"),
            *("-e", "POSTGRES_USER=postgres", "-e", f"POSTGRES_PASSWORD={up.PASSWORD}", "-e", "POSTGRES_DB=immich"),
            f"{up.POSTGRES}:{self.tag}",
        )
        up.wait_for("the empty Postgres", lambda: self.admin().close() is None)
        time.sleep(3)  # the image restarts Postgres once after its first set-up
        up.wait_for("the empty Postgres", lambda: self.admin().close() is None)
        sql = gzip.decompress(dump.read_bytes()).replace(up.SEARCH_PATH.encode(), up.SEARCH_PATH_FIX.encode())
        psql = ("psql", "--dbname=immich", "--username=postgres", "--single-transaction", "--set", "ON_ERROR_STOP=on")
        sh("docker", "exec", "-i", PROJECT, *psql, stdin=sql)

    def admin(self) -> psycopg.Connection:
        return psycopg.connect(
            host="127.0.0.1", port=self.port, dbname="immich", user="postgres", password=up.PASSWORD, autocommit=True
        )

    def run(self, *statements: str) -> None:
        with self.admin() as conn:
            for sql in statements:
                conn.execute(sql)

    def setup_db(self) -> str:
        """What somebody new types; returns what it printed."""
        said = io.StringIO()
        names = {"DB_USERNAME": "postgres", "DB_PASSWORD": up.PASSWORD, "STARLIGHTBOX_DB_PASSWORD": up.PASSWORD}
        with contextlib.redirect_stdout(said):
            setup_db.make({**os.environ, **names})
        return said.getvalue()


# ----------------------------------------------------------------------------------------------------------------------
# A library, and the map of it
# ----------------------------------------------------------------------------------------------------------------------


@contextlib.contextmanager
def full_precision(box: Box) -> Iterator[None]:
    """``insert_library`` writes vectors as Immich v3 has them; v4 has ``halfvec``, so the column changes a moment."""
    with box.admin() as conn:
        kind = conn.execute(immich.EMBEDDING_TYPE_SQL).fetchone()[0]
        index = conn.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'clip_index'").fetchone()[0]
    column = "ALTER TABLE smart_search ALTER COLUMN embedding TYPE"
    box.run("DROP INDEX clip_index", f"{column} vector({up.EMBEDDING_DIM})")
    yield
    box.run(f"{column} {kind}", index)


def add_groups(box: Box, owner: str, stacked: list[uuid.UUID], in_album: list[uuid.UUID]) -> uuid.UUID:
    """A stack of ``stacked`` (its first photo is the one to show) and an album. Returns the album."""
    album = uuid.uuid4()
    with box.admin() as conn, conn.transaction():
        stack = uuid.uuid4()
        conn.execute(
            'INSERT INTO stack (id, "primaryAssetId", "ownerId") VALUES (%s, %s, %s)', (stack, stacked[0], owner)
        )
        conn.execute('UPDATE asset SET "stackId" = %s WHERE id = ANY(%s)', (stack, stacked))
        conn.execute('INSERT INTO album (id, "albumName") VALUES (%s, %s)', (album, "synthetic album"))
        conn.execute(
            """INSERT INTO album_user ("albumId", "userId", role) VALUES (%s, %s, 'owner')""",
            (album, owner),
        )
        for photo in in_album:
            conn.execute('INSERT INTO album_asset ("albumId", "assetId") VALUES (%s, %s)', (album, photo))
    return album


def add_photo(box: Box, like: uuid.UUID, *, stack_of: uuid.UUID | None = None, album: uuid.UUID | None = None) -> bytes:
    """A new photo of the same account that looks like ``like``, just uploaded."""
    new, now = uuid.uuid4(), datetime.now(UTC)
    columns = '"ownerId", type, "originalPath", "originalFileName", visibility, "thumbhash", width, height'
    with box.admin() as conn, conn.transaction():
        conn.execute(
            f'INSERT INTO asset (id, {columns}, "fileCreatedAt", "fileModifiedAt", "localDateTime", "createdAt", '
            f'checksum, "checksumAlgorithm", "stackId") SELECT %s, {columns}, %s, %s, %s, %s, %s, \'sha1\', '
            '(SELECT "stackId" FROM asset WHERE id = %s) FROM asset WHERE id = %s',
            (new, now, now, now, now, hashlib.sha1(new.bytes).digest(), stack_of, like),
        )
        conn.execute(
            'INSERT INTO asset_exif ("assetId", description, city) VALUES (%s, %s, %s)', (new, "new", "Nowhere")
        )
        conn.execute(
            'INSERT INTO asset_file ("assetId", type, path, "updatedAt") VALUES (%s, \'thumbnail\', %s, now())',
            (new, f"/data/thumbs/{new}.webp"),
        )
        conn.execute(
            'INSERT INTO smart_search ("assetId", embedding) SELECT %s, embedding FROM smart_search '
            'WHERE "assetId" = %s',
            (new, like),
        )
        if album is not None:
            conn.execute('INSERT INTO album_asset ("albumId", "assetId") VALUES (%s, %s)', (album, new))
    return new.bytes


def config_of(data: Path, *, if_changed: bool = True) -> Config:
    return Config(
        data=data, threads=4, cells=False, if_changed=if_changed, overrides=data / "none", sources=data / "sources.json"
    )


def build(data: Path) -> pipeline.BuildResult:
    src = pipeline.PostgresSource(data / "sources.json")
    try:
        return pipeline.build(config_of(data), src, seed=1, lock_state=lambda: "free", mem_available=lambda: 64 << 30)
    finally:
        src.close()


OLD_BUILD = """
import sys, pathlib
from constellation_builder import pipeline
from constellation_builder.cli import Config
data = pathlib.Path(sys.argv[1])
rules = data / "sources.json"
config = Config(data=data, threads=4, cells=False, if_changed=False, overrides=data / "none", sources=rules)
src = pipeline.PostgresSource(rules)
print(pipeline.__file__)
print(pipeline.build(config, src, seed=1, lock_state=lambda: "free", mem_available=lambda: 64 << 30).outcome)
src.close()
"""


def build_with(earlier: Path, data: Path) -> None:
    paths = [str(earlier / part / "src") for part in ("core", "builder")]
    done = subprocess.run(
        [sys.executable, "-c", OLD_BUILD, str(data)],
        env={**os.environ, "PYTHONPATH": ":".join(paths)},
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        raise SystemExit(f"the earlier code did not build: {done.stderr[-2000:]}")
    where, outcome = done.stdout.split()
    check("the first map is made by the earlier code", (where.startswith(paths[1]), outcome), (True, "built"))


def shown(data: Path) -> dict[str, Any]:
    """The map as the app gets it: the content of each file, the dictionaries and the fit."""
    folder = (data / "snapshots" / "current").resolve()
    manifest = check_snapshot(folder)
    return {
        "files": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.name in manifest["files"]
        },
        "dictionaries": manifest["dictionaries"],
        "fit": manifest["fit"]["version"],
    }


def on_map(data: Path) -> set[bytes]:
    last = source.LastMap.load(data / "snapshots")
    assert last is not None
    return {row.tobytes() for row in (*last.ids, *last.folded)}


def similar_works(owner: str, photo: uuid.UUID) -> bool:
    """Similar photos over a new connection, as the API opens it (the check without ``build``)."""
    with search.connect_from_environment() as conn, conn.cursor() as cur:
        try:
            immich.check_schema(cur)
        except immich.SchemaError:
            return False
        vector = immich.embedding_of(cur, uuid.UUID(owner), photo)
        return vector is not None and len(immich.nearest(cur, uuid.UUID(owner), vector, 5)) == 5


# ----------------------------------------------------------------------------------------------------------------------
# The checks
# ----------------------------------------------------------------------------------------------------------------------


def one_case(box: Box, data: Path, owner: str, photo: uuid.UUID, table: str, column: str | None) -> list[str]:
    """Take one thing away, look, give it back, look. Returns what was wrong."""
    wrong: list[str] = []

    def want(what: str, got: Any, expect: Any) -> None:
        if got != expect:
            wrong.append(f"{what}: {got!r} instead of {expect!r}")

    before, off = shown(data), expected(table, column)
    if column is None:
        box.run(f"REVOKE SELECT ON {table} FROM {setup_db.READERS}")
    else:
        box.run(f'ALTER TABLE {table} RENAME COLUMN "{column}" TO "{column}_gone"')
    why = "right" if column is None else "missing"
    try:
        try:
            result = build(data)
            want("a build", bool(off), True)
            # Without the names of an album's members nothing changes for a library of one account.
            if table not in (*immich.ALBUM_TABLES, immich.MEMBER_TABLE):
                want(
                    "the kind of build",
                    (result.outcome, result.placement and result.placement.mode.kind),
                    ("built", "incremental"),
                )
        except immich.SchemaError as exc:
            want("no build", off, ())
            want("no row or name in the error", str(photo) in str(exc), False)
        status = state.load_status(data)
        if off:
            want(
                "what is off",
                {p: o.why for p, o in status.off.items()},
                dict.fromkeys(off, why) if table != immich.MEMBER_TABLE else {},
            )
        else:
            want("how it ended", (status.result, status.why), ("failed", "setup" if column is None else "version"))
        want("the map", shown(data) == before, True)
        lost = table == "smart_search" or (table == "asset" and (column is None or column in PRIVACY))
        want("similar photos", similar_works(owner, photo), not lost)
    finally:
        if column is None:
            said = box.setup_db()
            want("setup-db", "every table and column is there" in said, True)
        else:
            box.run(f'ALTER TABLE {table} RENAME COLUMN "{column}_gone" TO "{column}"')
    result = build(data)
    want("no refit", result.placement is None or result.placement.mode.kind == "incremental", True)
    status = state.load_status(data)
    want("everything back", (dict(status.off), status.failures, status.why), ({}, 0, None))
    want("the map after it", shown(data) == before, True)
    return wrong


def check_each(box: Box, data: Path, owner: str, photo: uuid.UUID) -> None:
    print("\n=== one right or column at a time", flush=True)
    cases: list[tuple[str, str | None]] = [
        (t, None) for t in (*immich.TABLES, *immich.ALBUM_TABLES, immich.MEMBER_TABLE)
    ]
    cases += [(t, c) for t, columns in immich.REQUIRED_COLUMNS.items() for c in columns]
    good = {"required": 0, "optional": 0}
    for table, column in cases:
        wrong = one_case(box, data, owner, photo, table, column)
        name = f"{table}.{column}" if column else f"the right on {table}"
        if wrong:
            check(name, wrong, [])
        else:
            good["optional" if expected(table, column) else "required"] += 1
    check(f"{good['required']} required and {good['optional']} optional ones", sum(good.values()), len(cases))


def check_gates(box: Box, data: Path, stacked: list[uuid.UUID], like: uuid.UUID, album: uuid.UUID) -> None:
    print("\n=== new photos while nobody can ask about stacks or albums", flush=True)
    rules = sources.RulesFile(data / "sources.json")
    rules.write(sources.Rules(albums=(str(album),)))
    build(data)
    start = on_map(data)
    fit = shown(data)["fit"]

    box.run(f"REVOKE SELECT ON stack FROM {setup_db.READERS}")
    plain, hidden = add_photo(box, like), add_photo(box, like, stack_of=stacked[0])
    build(data)
    check("without stacks: the plain photo comes, the one in a stack waits", on_map(data) - start, {plain})
    check("and nothing goes", start - on_map(data), set())
    box.setup_db()
    build(data)
    check("with stacks: it is not the first of its stack, so it stays away", on_map(data) - start, {plain})

    box.run('ALTER TABLE asset RENAME COLUMN "stackId" TO "stackId_gone"')
    later = add_photo_without_stack(box, like)
    build(data)
    check("without the column: a photo from after the last map comes", on_map(data) - start, {plain, later})
    check("and the ones behind a stack stay away", {hidden, *(p.bytes for p in stacked[1:])} & on_map(data), set())
    box.run('ALTER TABLE asset RENAME COLUMN "stackId_gone" TO "stackId"')
    build(data)

    box.run(f"REVOKE SELECT ON album_asset FROM {setup_db.READERS}")
    secret = add_photo(box, like, album=album)
    free = add_photo(box, like)
    build(data)
    check("a rule on an album nobody can read: no new photo at all", {secret, free} & on_map(data), set())
    check("and the status says so", sorted(p for p, o in state.load_status(data).off.items() if o.holds), ["albums"])
    empty = data / "another"
    empty.mkdir()
    shutil.copy(data / "sources.json", empty)
    try:
        build(empty)
        check("no first map without the rule", "built", "refused")
    except source.SourceError:
        check("no first map without the rule", (empty / "snapshots" / "current").exists(), False)
    box.setup_db()
    build(data)
    check("with albums: the free one comes, the other one never", {secret, free} & on_map(data), {free})
    check("all of this without a refit", shown(data)["fit"], fit)


def add_other_account(box: Box, owner: str, mine: list[uuid.UUID]) -> tuple[str, set[bytes]]:
    """A partner in the same library, with photos that look like ``mine``, a face of the same person, a stack and an
    album that also holds photos of ``owner``. Every text of theirs starts with "theirs"."""
    other, album = str(uuid.uuid4()), uuid.uuid4()
    with box.admin() as conn:
        conn.execute(
            """INSERT INTO "user" SELECT (jsonb_populate_record(u, jsonb_build_object('id', %s::text, 'email',
            'theirs@example.com', 'name', 'theirs', 'isAdmin', false, 'storageLabel', NULL))).* FROM "user" u
            WHERE id = %s""",
            (other, owner),
        )
    photos = [uuid.UUID(bytes=add_photo(box, like)) for like in mine]
    with box.admin() as conn, conn.transaction():
        conn.execute(
            """UPDATE asset SET "ownerId" = %s, "originalPath" = '/theirs/' || id || '.jpg' WHERE id = ANY(%s)""",
            (other, photos),
        )
        conn.execute(
            """UPDATE asset_exif SET description = 'theirs', city = 'theirs', country = 'theirs', make = 'theirs',
            model = 'theirs' WHERE "assetId" = ANY(%s)""",
            (photos,),
        )
        group = conn.execute('SELECT "personGroupId" FROM person WHERE "ownerId" = %s LIMIT 1', (owner,)).fetchone()[0]
        conn.execute(
            'INSERT INTO person ("ownerId", "personGroupId", name) VALUES (%s, %s, %s)', (other, group, "theirs")
        )
        for photo in photos[:5]:
            conn.execute(
                'INSERT INTO asset_face ("assetId", "personGroupId", "boundingBoxX2", "boundingBoxY2") '
                "VALUES (%s, %s, 10, 10)",
                (photo, group),
            )
        stack = uuid.uuid4()
        conn.execute(
            'INSERT INTO stack (id, "primaryAssetId", "ownerId") VALUES (%s, %s, %s)', (stack, photos[0], other)
        )
        conn.execute('UPDATE asset SET "stackId" = %s WHERE id = ANY(%s)', (stack, photos[:3]))
        conn.execute('INSERT INTO album (id, "albumName") VALUES (%s, %s)', (album, "theirs"))
        conn.execute("""INSERT INTO album_user ("albumId", "userId", role) VALUES (%s, %s, 'owner')""", (album, other))
        for photo in (*photos[:4], *mine[:2]):
            conn.execute('INSERT INTO album_asset ("albumId", "assetId") VALUES (%s, %s)', (album, photo))
        conn.execute('INSERT INTO partner ("sharedById", "sharedWithId") VALUES (%s, %s)', (other, owner))
    return other, {photo.bytes for photo in photos}


def add_secrets(box: Box, like: uuid.UUID) -> set[bytes]:
    """New photos that Immich shows nowhere in its timeline, one per reason."""
    out = set()
    for change in (
        "visibility = 'hidden'",
        "visibility = 'locked'",
        """"deletedAt" = now()""",
        '"isOffline" = true',
        "status = 'trashed'",
    ):
        new = uuid.UUID(bytes=add_photo(box, like))
        box.run(f"UPDATE asset SET {change} WHERE id = '{new}'")
        out.add(new.bytes)
    return out


def texts_of(data: Path) -> str:
    """Every name and caption of the map."""
    folder = (data / "snapshots" / "current").resolve()
    captions = gzip.decompress((folder / "captions.json.gz").read_bytes()).decode()
    return json.dumps(check_snapshot(folder)["dictionaries"]) + captions


def check_two_accounts(box: Box, work: Path, version: str, owner: str, mine: list[uuid.UUID]) -> None:
    print("\n=== two accounts, and a part off", flush=True)
    other, theirs = add_other_account(box, owner, mine)
    secret = add_secrets(box, mine[0])
    os.environ[immich.OWNER_ENV] = owner
    data = work / f"two-{version}"
    data.mkdir()
    build(data)
    before, photos = shown(data), on_map(data)
    check(
        "the first map has nothing of the other account", (photos & theirs, "theirs" in texts_of(data)), (set(), False)
    )

    def look() -> list[str]:
        """What the API reads now that it may not show."""
        wrong = []
        me = uuid.UUID(owner)
        with search.connect_from_environment() as conn, conn.cursor() as cur:
            immich.check_schema(cur)
            if "theirs" in json.dumps(api_sources.choices_of(cur, me)):
                wrong.append("a name or folder in Sources")
            near = {row[0].bytes for row in immich.nearest(cur, me, immich.embedding_of(cur, me, mine[0]), 500)}
            if near & (theirs | secret):
                wrong.append("a photo in similar")
            if any(immich.embedding_of(cur, me, uuid.UUID(bytes=raw)) for raw in theirs | secret):
                wrong.append("an embedding")
        return wrong

    parts: list[tuple[str, str | None]] = [
        *(
            (t, None)
            for t in ("asset_exif", "asset_face", "person", "stack", *immich.ALBUM_TABLES, immich.MEMBER_TABLE)
        ),
        *(("asset", "stackId"), ("person", "isHidden"), ("asset_face", "isVisible"), ("asset_exif", "description")),
    ]
    for lost in (*([p] for p in parts), parts[:7]):
        for table, column in lost:
            box.run(
                f"REVOKE SELECT ON {table} FROM {setup_db.READERS}"
                if column is None
                else f'ALTER TABLE {table} RENAME COLUMN "{column}" TO "{column}_gone"'
            )
        build(data)
        name = " and ".join(f"{t}.{c}" if c else t for t, c in lost)
        check(f"without {name}", (shown(data) == before, on_map(data) == photos, look()), (True, True, []))
        for table, column in lost:
            if column is not None:
                box.run(f'ALTER TABLE {table} RENAME COLUMN "{column}_gone" TO "{column}"')
        box.setup_db()
    build(data)
    check("and everything back", shown(data) == before)

    # The other account is chosen while parts are off: the last map is not theirs, so nothing of it may come along.
    names = {p["name"] for p in before["dictionaries"]["people"] if p["name"]}
    for table in ("asset_exif", "asset_face", "stack"):
        box.run(f"REVOKE SELECT ON {table} FROM {setup_db.READERS}")
    os.environ[immich.OWNER_ENV] = other
    build(data)
    text = texts_of(data)
    check("another account chosen: only its photos", on_map(data) <= theirs and bool(on_map(data)))
    check(
        "and no name of the first one",
        ([n for n in names if n in text], shown(data)["dictionaries"]["people"]),
        ([], []),
    )
    box.setup_db()
    del os.environ[immich.OWNER_ENV]


def add_photo_without_stack(box: Box, like: uuid.UUID) -> bytes:
    """:func:`add_photo` while ``stackId`` has another name."""
    box.run('ALTER TABLE asset RENAME COLUMN "stackId_gone" TO "stackId"')
    try:
        return add_photo(box, like)
    finally:
        box.run('ALTER TABLE asset RENAME COLUMN "stackId" TO "stackId_gone"')


def test(version: str, dump: Path, work: Path, earlier: Path | None) -> None:
    print(f"\n=== Immich {version}, its tables on Postgres {POSTGRES[version]}", flush=True)
    box = Box(version, dump)
    data = work / f"data-{version}"
    data.mkdir()
    with box.admin() as conn:
        owner = str(conn.execute('SELECT id FROM "user"').fetchone()[0])
        assets = conn.execute("SELECT count(*) FROM asset").fetchone()[0]
    check("an empty Immich", assets, 0)
    want: SyntheticExtract = synthetic_extract(SEED)
    # Everything was in the library well before the first map.
    want.created_at = np.full(want.n, int((datetime.now(UTC) - timedelta(days=30)).timestamp() * 1e6), dtype=np.int64)
    with full_precision(box):
        up.insert_library(box, owner, want, [])
    alone = [uuid.UUID(bytes=want.ids[i].tobytes()) for i in np.flatnonzero(want.copy_group < 0)[:20]]
    stacked, in_album = alone[:3], alone[3:6]
    album = add_groups(box, owner, stacked, in_album)
    os.environ |= {
        "PGHOST": "127.0.0.1",
        "PGPORT": str(box.port),
        "PGDATABASE": "immich",
        "PGUSER": up.ROLE,
        "PGPASSWORD": up.PASSWORD,
    }
    check("setup-db finds everything", "every table and column is there" in box.setup_db())

    if earlier is not None:
        build_with(earlier, data)
        old = shown(data)
        check("the new code has nothing to do after it", build(data).outcome, "no change")
        check("and the map is the same", shown(data) == old)
    else:
        check("a first build", build(data).outcome, "built")
    check("two photos are behind a stack", {p.bytes for p in stacked[1:]} & on_map(data), set())
    names = [c["name"] for c in shown(data)["dictionaries"]["constellations"]]
    note(f"{len(on_map(data))} photos, {len(names)} constellations")
    check("everything is on", dict(state.load_status(data).off), {})

    started = time.monotonic()
    check_each(box, data, owner, alone[7])
    note(f"in {time.monotonic() - started:.0f} s")
    check_gates(box, data, stacked, alone[8], album)
    started = time.monotonic()
    check_two_accounts(box, work, version, owner, alone[9:])
    note(f"in {time.monotonic() - started:.0f} s")
    # The status goes to the app, which shows it: no path, no id, no text of the database.
    text = (data / "snapshots" / immich.STATUS_FILE).read_text()
    check(
        "no id, path or name in the status file",
        [s for s in (owner, str(album), str(data), "127.0.0.1") if s in text],
        [],
    )
    json.loads(text)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--immich", action="append", choices=sorted(POSTGRES), help="default: all three")
    parser.add_argument("--dumps", type=Path, required=True, help="where the empty databases are kept")
    parser.add_argument("--earlier", type=Path, help="a checkout of the code from before parts could be missing")
    args = parser.parse_args()
    logging.basicConfig(level=logging.CRITICAL)  # each lost part is an error in the log, as it should be
    up.refuse_wrong_host()
    args.dumps.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="constellation-parts.", dir=Path.home()))
    started = time.monotonic()
    try:
        for version in args.immich or sorted(POSTGRES):
            dump = args.dumps / f"{version}.sql.gz"
            if not dump.exists():
                print(f"\n=== the empty database of Immich {version}", flush=True)
                make_dump(version, dump, work)
            try:
                test(version, dump, work, args.earlier)
            finally:
                sh("docker", "rm", "-f", "-v", PROJECT, ok=False)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(
        f"\n{'all checks passed' if not up.failed else f'{len(up.failed)} checks failed: ' + '; '.join(up.failed)}",
        end="",
    )
    print(f" in {time.monotonic() - started:.0f} s")
    return 1 if up.failed else 0


if __name__ == "__main__":
    sys.exit(main())

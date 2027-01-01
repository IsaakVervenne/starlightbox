"""Names for a library without captions, with a real Immich and its machine learning.

    uv run python deploy/test-names.py <judge|tune> <folder with pictures> <output folder> [--keep]
                                                               # never next to an Immich that is in use

The pictures are public domain or CC0. ``test-names-pictures.tsv`` lists them with their source and licence; the first
run downloads them into the folder, four at a time, and keeps them small. ``judge`` is the library whose names somebody
judges; ``tune`` has other subjects, to try a change on. Dates and places are made up, one or two trips per subject.

1. Immich v4.0.1 with the model a new installation gets (on the processor), one account, the pictures.
2. A build with a key without ``asset.read``: facts, one warning, one request.
3. A build with the right key: the same constellations get their words. Only ``POST /api/search/smart`` goes out.
4. A refit of the unchanged library, and a build of the same library with captions: no request at all.

The output folder gets ``names.tsv`` and one contact sheet per constellation, for the judging, and ``hits.npz``.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import importlib.util
import io
import logging
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from constellation_builder import names, pipeline, words
from constellation_builder.cli import Config
from constellation_core.snapshot import NONE, check_snapshot, read_file, read_sections
from PIL import Image, ImageDraw, ImageOps

spec = importlib.util.spec_from_file_location("upgrade", Path(__file__).with_name("test-immich-upgrade.py"))
assert spec is not None and spec.loader is not None
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)

LIST = Path(__file__).with_name("test-names-pictures.tsv")
PICTURES = "https://pd12m.s3.us-west-2.amazonaws.com/images/"
ML = "ghcr.io/immich-app/immich-machine-learning"
up.PROJECT = "constellation-names-test"
up.COMPOSE = up.COMPOSE.replace(
    "volumes: {{upload",
    f"""  immich-machine-learning:
    image: {ML}:{up.V4}
    volumes: ["models:/cache"]
    cpus: 4
    mem_limit: 2g
volumes: {{{{models: {{{{}}}}, upload""",
)
#: (city, country, latitude, longitude) for the made-up trips; None is a library's photos without GPS.
PLACES = (
    ("Vienna", "Austria", 48.21, 16.37),
    None,
    ("Lisbon", "Portugal", 38.72, -9.14),
    ("Cape Town", "South Africa", -33.92, 18.42),
    None,
    ("Oslo", "Norway", 59.91, 10.75),
)

#: What the four containers and a build need. With less, a shared machine starts to swap and everybody waits.
NEEDED = 7 << 30

#: (method, path, body) of every request of the word search.
sent: list[tuple[str, str, bytes]] = []
warnings: list[str] = []


def fetch(rows: list[list[str]], folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    web = httpx.Client(
        headers={"User-Agent": "photo-name-test/1.0"}, timeout=60, transport=httpx.HTTPTransport(retries=3)
    )

    def one(row: list[str]) -> None:
        target = folder / row[2]
        if target.exists():
            return
        answer = web.get(PICTURES + row[2])
        image = Image.open(io.BytesIO(answer.raise_for_status().content)).convert("RGB")
        image.thumbnail((1280, 1280))
        image.save(target.with_suffix(".tmp"), "JPEG", quality=88)
        target.with_suffix(".tmp").rename(target)

    with web, ThreadPoolExecutor(4) as pool:
        list(pool.map(one, rows))


def trip(subject: str, i: int) -> tuple[datetime, tuple[Any, ...] | None]:
    """The made-up moment and place of picture ``i`` of a subject."""
    seed = int(hashlib.sha256(subject.encode()).hexdigest()[:8], 16)
    second = i % 3 == 0 and seed % 2  # half of the subjects come back a year later
    start = datetime(2015 + seed % 9, 1 + seed // 9 % 12, 1 + seed // 108 % 20, 9, tzinfo=UTC)
    when = start + timedelta(days=(370 if second else 0) + i % 8, minutes=i)
    return when, PLACES[seed // 7 % len(PLACES)]


def account(stack: Any) -> tuple[str, str]:
    """An API key without and one with ``asset.read``; the client keeps the admin's session."""
    stack.api.post("/auth/admin-sign-up", json=up.ADMIN).raise_for_status()
    who = {k: up.ADMIN[k] for k in ("email", "password")}
    login = stack.api.post("/auth/login", json=who).raise_for_status().json()
    stack.api.headers["Authorization"] = f"Bearer {login['accessToken']}"

    def key(*permissions: str) -> str:
        answer = stack.api.post("/api-keys", json={"name": "test", "permissions": permissions})
        return str(answer.raise_for_status().json()["secret"])

    return key("asset.view"), key("asset.view", "asset.read")


def only_search(config: dict[str, Any]) -> None:
    """No faces, text recognition or duplicates: they cost minutes and nothing here reads them."""
    for part in ("facialRecognition", "ocr", "duplicateDetection"):
        config["machineLearning"][part]["enabled"] = False


def upload(stack: Any, rows: list[list[str]], folder: Path) -> dict[bytes, list[str]]:
    nth: collections.Counter[str] = collections.Counter()
    jobs = []
    for row in rows:
        jobs.append((row, *trip(row[1], nth[row[1]])))
        nth[row[1]] += 1

    def one(job: Any) -> tuple[str, Any]:
        row, when, place = job
        answer = stack.api.post(
            "/assets",
            data={"fileCreatedAt": when.isoformat(), "fileModifiedAt": when.isoformat()},
            files={"assetData": (row[2], (folder / row[2]).read_bytes(), "image/jpeg")},
        )
        return answer.raise_for_status().json()["id"], place

    started = time.monotonic()
    with ThreadPoolExecutor(4) as pool:
        done = list(pool.map(one, jobs))
    n = len({a for a, _ in done})
    up.note(f"{n} pictures sent in {time.monotonic() - started:.0f} s")
    took = up.wait_for("the embeddings", lambda: stack.one("SELECT count(*) FROM smart_search") >= n, 1500)
    up.wait_for("the thumbnails", lambda: stack.one("SELECT count(*) FROM asset_file WHERE type = 'thumbnail'") >= n)
    up.note(f"embeddings of all pictures {took:.0f} s later")
    with stack.admin() as conn:
        for asset, place in done:
            if place is not None:
                conn.execute(
                    'UPDATE asset_exif SET city = %s, country = %s, latitude = %s, longitude = %s WHERE "assetId" = %s',
                    (*place, asset),
                )
    return {up.uuid.UUID(a).bytes: row for (a, _), (row, *_) in zip(done, jobs, strict=True)}


def build(data: Path, url: str, key: str | None, *, full: bool = False) -> dict[str, Any]:
    data.mkdir(exist_ok=True)
    src = pipeline.PostgresSource()
    config = Config(
        data=data,
        threads=4,
        cells=False,
        full=full,
        overrides=data / "none",
        sources=data / "none",
        immich_url=url if key else None,
        immich_api_key=key,
    )
    try:
        done = pipeline.build(config, src, seed=1, lock_state=lambda: "free", mem_available=lambda: 64 << 30)
    finally:
        src.close()
    folder = data / "snapshots" / str(done.version)
    manifest = check_snapshot(folder)
    files = manifest["files"]
    ids = read_sections(read_file(folder, manifest, "ids.bin"), files["ids.bin"])["ids"]
    column = read_sections(read_file(folder, manifest, "points.bin"), files["points.bin"])["constellation"]
    entries = manifest["dictionaries"]["constellations"]
    return {
        "ids": [bytes(ids[i * 16 : i * 16 + 16]) for i in range(len(column))],
        "constellation": np.array([-1 if c == NONE else int(entries[c]["key"][2:]) for c in column]),
        "names": {int(e["key"][2:]): e["name"] for e in entries},
        "how": words.Methods.load(data),
    }


def sheet(path: Path, title: str, files: list[Path]) -> None:
    across, side = 6, 170
    down = -(-len(files) // across)
    page = Image.new("RGB", (across * side, 26 + down * side), "white")
    ImageDraw.Draw(page).text((6, 6), title, fill="black")
    for i, file in enumerate(files):
        with Image.open(file) as image:
            page.paste(
                ImageOps.fit(image.convert("RGB"), (side - 4, side - 4)), (i % across * side, 26 + i // across * side)
            )
    page.save(path, "JPEG", quality=80)


def report(out: Path, got: dict[str, Any], facts: dict[int, str | None], world: dict[bytes, list[str]], folder: Path,
           hits: list[np.ndarray]) -> None:  # fmt: skip
    fits = words.best_words(hits, got["constellation"], sorted(got["names"]))
    lines = ["constellation\tphotos\tname\tby\tfacts\tnext words\tsubjects"]
    for c, name in sorted(got["names"].items()):
        rows = [world[got["ids"][i]] for i in np.flatnonzero(got["constellation"] == c)]
        subjects = ", ".join(f"{s} {k}" for s, k in collections.Counter(r[1] for r in rows).most_common(4))
        others = ", ".join(f"{w} {score:.2f}" for score, w in fits[c][:5])
        lines.append(f"{c}\t{len(rows)}\t{name}\t{got['how'].of(c)}\t{facts[c]}\t{others}\t{subjects}")
        sheet(out / f"{c:03}.jpg", f"{c}: {name}  ({len(rows)} photos)", [folder / r[2] for r in rows[:24]])
    (out / "names.tsv").write_text("\n".join(lines) + "\n")
    np.savez(out / "hits.npz", hits=np.concatenate(hits), ends=np.cumsum([h.size for h in hits]),
             constellation=got["constellation"], words=np.array(words.WORDS))  # fmt: skip
    print("\n".join(lines), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("part", choices=("judge", "tune"))
    parser.add_argument("pictures", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--keep", action="store_true", help="leave the containers, volumes and work folder")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("constellation_builder").setLevel(logging.INFO)

    class Warned(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "no words" in record.getMessage():
                warnings.append(record.getMessage())

    logging.getLogger("constellation_builder").addHandler(Warned())
    really_send = words.SmartSearch._send

    def counted(self: Any, method: str, path: str, body: bytes) -> tuple[int, bytes]:
        sent.append((method, path, body))
        return really_send(self, method, path, body)

    words.SmartSearch._send = counted  # type: ignore[method-assign]

    up.refuse_wrong_host()
    if (pipeline.read_mem_available(Path("/proc/meminfo")) or 0) < NEEDED:
        raise SystemExit(f"less than {NEEDED >> 30} GiB of memory free; try again later")
    rows = [line.split("\t") for line in LIST.read_text().splitlines() if not line.startswith("#")]
    rows = [row for row in rows if row[0] == args.part]
    fetch(rows, args.pictures)
    args.out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="constellation-names.", dir=Path.home()))
    stack = up.Stack(work)
    stack.tags = {"SERVER_TAG": up.V4, "POSTGRES_TAG": up.PG19}
    url = f"http://127.0.0.1:{stack.http}"
    started = time.monotonic()
    try:
        print(f"=== Immich {up.V4} and {len(rows)} pictures of {len({r[1] for r in rows})} subjects", flush=True)
        stack.start(up.V4, None)
        weak, right = account(stack)
        up.set_config(stack, only_search)
        world = upload(stack, rows, args.pictures)
        with stack.admin() as conn:
            for sql in (*up.ROLE_SQL, up.GRANT_SQL):
                conn.execute(sql)
        up.use_role(stack.pg)

        def signature() -> str:
            src = pipeline.PostgresSource()
            try:
                return src.signature()
            finally:
                src.close()

        before = signature()
        print("\n=== a key without asset.read", flush=True)
        first = build(work / "data", url, weak)
        up.check("one request, and one warning", (len(sent), len(warnings)), (1, 1))
        up.check("the warning names the permission", "asset.read" in warnings[0])
        up.check("only facts", set(first["how"].methods.values()), {"facts"})

        print("\n=== the right key", flush=True)
        mark, t = len(sent), time.monotonic()
        got = build(work / "data", url, right)
        up.note(f"{time.monotonic() - t:.0f} s for this build, {len(sent) - mark} requests")
        up.check(
            "nothing but the search went out",
            {(method, path) for method, path, _ in sent[mark:]},
            {("POST", "/api/search/smart")},
        )
        # One word may go twice when Immich did not answer in time.
        up.check("every word went out", len({body for *_, body in sent[mark:]}), len(words.WORDS))
        up.check("and hardly any twice", len(sent) - mark <= len(words.WORDS) + 5)
        up.check("the same constellations", bool((got["constellation"] == first["constellation"]).all()))
        up.check(
            "no two names the same", len({n for n in got["names"].values() if n}), sum(map(bool, got["names"].values()))
        )
        up.check("the search changed nothing in Immich", signature(), before)
        src = pipeline.PostgresSource()
        extract = src.extract()
        src.close()
        table = pipeline._points(extract)
        nobody = words.SmartSearch("http://127.0.0.1:1", "none")  # the kept results, or an error
        args_ = (table.ids, table.folded, table.folded_winner, extract.embedding, table.embedding_rows)
        report(args.out, got, first["names"], world, args.pictures, words.word_hits(work / "data", *args_, nobody))

        print("\n=== the same library again", flush=True)
        mark = len(sent)
        build(work / "data", url, right, full=True)
        up.check("a refit of an unchanged library sends nothing", len(sent) - mark, 0)

        print("\n=== with captions", flush=True)
        with stack.admin() as conn:
            for asset, row in world.items():
                text = f"The image shows a {row[1]} in the light of {row[3][:6]}"
                conn.execute(
                    'UPDATE asset_exif SET description = %s WHERE "assetId" = %s', (text, up.uuid.UUID(bytes=asset))
                )
        said = build(work / "captioned", url, right)
        up.check("captions name it, without a request", len(sent) - mark, 0)
        caption = [f"The image shows a {world[i][1]} in the light of {world[i][3][:6]}" for i in said["ids"]]
        want = names.name_constellations(caption, said["constellation"], sorted(said["names"]))
        up.check("with the names captions always gave", said["names"], want)
    finally:
        if args.keep:
            print(f"\nkept: compose project {up.PROJECT}, {work}")
        else:
            stack.compose("down", "-v", "--remove-orphans", ok=False)
            shutil.rmtree(work, ignore_errors=True)
    print(
        f"\n{'all checks passed' if not up.failed else f'{len(up.failed)} checks failed: ' + '; '.join(up.failed)}",
        end="",
    )
    print(f" in {time.monotonic() - started:.0f} s")
    return 1 if up.failed else 0


if __name__ == "__main__":
    sys.exit(main())

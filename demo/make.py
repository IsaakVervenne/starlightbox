"""Makes the demo again: the pictures, a library in a real Immich, the map, and a website of plain files.

    docker build -f deploy/Dockerfile --target one -t starlightbox-demo .
    uv run python demo/make.py pictures <folder>     # downloads what pictures.tsv lists; go on by running it again
    uv run python demo/make.py library <folder>      # Immich and our container for about twenty minutes
    uv run python demo/make.py site <folder>         # <folder>/site, for any static host

Everything stays in the folder, outside git. ``pictures`` writes the date, place and camera of the list into each file,
so Immich reads them as it reads anybody's photos. ``library`` installs Immich and the one container the way
deploy/immich/README.md says (through deploy/test-one-container.py), uploads the pictures, waits for the map, writes
down what the app's own API answers, and removes the containers and volumes. ``site`` needs only what that wrote.
"""

from __future__ import annotations

import argparse
import csv
import html
import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from itertools import accumulate
from pathlib import Path
from typing import Any

import httpx
from constellation_builder.pipeline import read_mem_available
from constellation_core import snapshot
from PIL import Image

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
Row = dict[str, str]

#: The prepared searches. Only what the app would send to Immich: the words, nothing more.
SEARCHES = tuple(line for line in (HERE / "searches.txt").read_text().splitlines() if line)
HITS = 50  #: as many as the app asks for (web/src/lib/search.js API_K)
SIDE, QUALITY = 720, 65  #: of the one larger picture per photo: together under 150 MB
NEEDED = 8 << 30  #: free memory for the containers; with less a shared machine starts to swap
#: Tags of EXIF
DESCRIPTION, MAKE, MODEL, TAKEN, EXIF, GPS = 0x010E, 0x010F, 0x0110, 0x9003, 0x8769, 0x8825


def rows() -> list[Row]:
    with (HERE / "pictures.tsv").open(newline="") as file:
        return list(csv.DictReader(file, delimiter="\t", quoting=csv.QUOTE_NONE))


def each(what: str, do: Any, items: Any, workers: int = 4) -> list[Any]:
    """``do`` for every item, some at a time, with a line now and then."""
    items, out, begin = list(items), [], time.monotonic()
    with ThreadPoolExecutor(workers) as pool:
        for i, answer in enumerate(pool.map(do, items), 1):
            out.append(answer)
            if i % 500 == 0 or i == len(items):
                print(f"{what}: {i} of {len(items)} after {time.monotonic() - begin:.0f} s", flush=True)
    return out


# ----------------------------------------------------------------------------------------------------------------------
# The pictures
# ----------------------------------------------------------------------------------------------------------------------


def exif(row: Row) -> Image.Exif:
    def degrees(value: float) -> tuple[float, float, float]:
        value = abs(value)
        return int(value), int(value * 60 % 60), round(value * 3600 % 60, 3)

    out = Image.Exif()
    make, _, model = row["camera"].partition("|")
    if model:
        out[MAKE], out[MODEL] = make, model
    out.get_ifd(EXIF)[TAKEN] = datetime.fromisoformat(row["taken"]).strftime("%Y:%m:%d %H:%M:%S")
    lat, lon = float(row["lat"]), float(row["lon"])
    out.get_ifd(GPS).update(
        {1: "N" if lat >= 0 else "S", 2: degrees(lat), 3: "E" if lon >= 0 else "W", 4: degrees(lon)}
    )
    return out


def pictures(folder: Path) -> None:
    target = folder / "pictures"
    target.mkdir(parents=True, exist_ok=True)
    web = httpx.Client(headers={"User-Agent": "public-domain-demo/1.0"}, timeout=60, follow_redirects=True)
    failed, gone = [], []

    def one(row: Row) -> None:
        file = target / row["file"]
        if file.exists():
            return
        for wait in (2, 10, 30, 0):
            try:
                answer = web.get(row["image"])
                if answer.status_code == 200:
                    break
                if answer.status_code in (404, 410):  # asking again does not bring it back
                    gone.append(row["file"])
                    return
                why = str(answer.status_code)
                wait = max(wait, int(answer.headers.get("Retry-After") or 0)) if wait else 0
            except httpx.HTTPError as err:
                why = type(err).__name__
            print(f"{row['file']}: {why}", flush=True)
            if not wait:
                failed.append(row["file"])
                return
            time.sleep(wait)
        with Image.open(io.BytesIO(answer.content)) as image:
            image = image.convert("RGB")
        image.thumbnail((1440, 1440))
        part = file.with_suffix(".part")
        image.save(part, "JPEG", quality=88, exif=exif(row))
        part.rename(file)

    commons, met = ([r for r in rows() if r["file"][0] == site] for site in "cm")
    # Commons answers 429 after a burst; The Met allows 80 a second.
    with web, ThreadPoolExecutor(2) as sites:
        list(sites.map(lambda part: each(part[0], one, *part[1:]), (("Commons", commons, 2), ("The Met", met, 4))))
    if gone:
        print(f"gone from their site, take them out of pictures.tsv: {' '.join(gone)}")
    if failed:
        print(f"{len(failed)} did not come, run it again: {' '.join(failed[:10])}")
    if gone or failed:
        raise SystemExit(1)


# ----------------------------------------------------------------------------------------------------------------------
# The library: a real Immich, our container, and what its API answers
# ----------------------------------------------------------------------------------------------------------------------


def one_container() -> Any:
    """deploy/test-one-container.py, which knows how to install both."""
    spec = importlib.util.spec_from_file_location("one_container", REPO / "deploy" / "test-one-container.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.PROJECT = "starlightbox-demo"
    return module


def upload(box: Any, folder: Path) -> dict[str, str]:
    """Asset id → file, for every picture of the list."""

    def one(row: Row) -> tuple[str, str]:
        answer = box.immich.post(
            "/assets",
            data={"fileCreatedAt": f"{row['taken']}Z", "fileModifiedAt": f"{row['taken']}Z"},
            files={"assetData": (row["file"], (folder / "pictures" / row["file"]).read_bytes(), "image/jpeg")},
        )
        return answer.raise_for_status().json()["id"], row["file"]

    return dict(each("uploads", one, rows()))


def record(one: Any, box: Any, files: dict[str, str], out: Path) -> None:
    """Writes down the answers of the app's API (docs/specs/api.md) that the web app asks for."""
    shutil.rmtree(out, ignore_errors=True)
    for name in ("snapshot", "cells", "similar"):
        (out / name).mkdir(parents=True)
    current = box.web.get("/api/current").raise_for_status().json()
    version = current["version"]
    manifest, _, ids = one.points(box)
    for name in ("manifest.json", *manifest["files"]):
        if name not in ("captions.json.gz", "copies.bin"):  # ours, below; and only for the server
            answer = box.web.get(f"/snapshots/{version}/{name}").raise_for_status()
            (out / "snapshot" / name).write_bytes(answer.content)

    for low in range(0, len(ids), 256):
        indices = list(range(low, min(len(ids), low + 256)))
        body = box.web.post("/api/cells", json={"version": version, "indices": indices}).raise_for_status().content
        at = 8
        for i in indices:
            status, length = body[at + 4], int.from_bytes(body[at + 8 : at + 12], "little")
            assert status == 0, "a cell is missing"
            (out / "cells" / f"{i}.webp").write_bytes(body[at + 12 : at + 12 + length])
            at += 12 + length

    def similar(asset: str) -> None:
        answer = box.web.get(f"/api/similar/{asset}", params={"k": HITS}).raise_for_status().json()
        results = [{"id": r["id"], "score": round(r["score"], 3)} for r in answer["results"]]
        said = json.dumps({"k": HITS, "results": results}, separators=(",", ":"))
        (out / "similar" / f"{asset}.json").write_text(said)

    each("similar photos", similar, ids)

    def search(query: str) -> list[str]:
        asked = {"query": query, "size": HITS}
        answer = box.immich.post("/search/smart", json=asked).raise_for_status().json()
        return [a["id"] for a in answer["assets"]["items"] if a["id"] in known]

    known = set(ids)
    (out / "searches.json").write_text(json.dumps({q: search(q) for q in SEARCHES}))
    # No address of an Immich: then the app shows no link to it.
    features = {"search": True, "similar": True, "sources": False, "map": False}
    served = {"version": version, "versions": [version], "immich": "", "features": features}
    (out / "current.json").write_text(json.dumps(served))
    (out.parent / "files.json").write_text(json.dumps([files[asset] for asset in ids]))
    (out.parent / "ids.json").write_text(json.dumps(ids))
    names = [c["name"] for c in manifest["dictionaries"]["constellations"]]
    print(f"{len(ids)} photos, {len(names)} constellations: {', '.join(map(str, names))}")


def library(folder: Path, version: str, image: str, keep: bool) -> None:
    missing = [row["file"] for row in rows() if not (folder / "pictures" / row["file"]).exists()]
    if missing:
        raise SystemExit(f"{len(missing)} pictures are not there; run `pictures` first: {' '.join(missing[:10])}")
    if (read_mem_available(Path("/proc/meminfo")) or 0) < NEEDED:
        raise SystemExit(f"less than {NEEDED >> 30} GiB of memory free; try again later")
    one = one_container()
    one.refuse_wrong_host()
    work = Path(tempfile.mkdtemp(prefix="starlightbox-demo.", dir=folder))
    box = one.Install(work, version, image)
    try:
        box.compose("up", "-d", "immich-server", "immich-machine-learning", "redis", "database")
        one.wait_for("Immich", lambda: box.immich.get("/server/ping").status_code == 200)
        box.first_setup()
        box.account()
        config = box.immich.get("/system-config").raise_for_status().json()
        for part in ("facialRecognition", "ocr", "duplicateDetection"):  # nothing here reads them
            config["machineLearning"][part]["enabled"] = False
        box.immich.put("/system-config", json=config).raise_for_status()
        files = upload(box, folder)
        done = "SELECT count(*) FROM smart_search"
        took = one.wait_for("the embeddings", lambda: box.one(done) >= len(files), 3600, 5)
        one.note(f"embeddings {took:.0f} s after the last upload")
        # Only now: the first map is made of everything, not of the photos that happened to be ready.
        box.compose("up", "-d", "starlightbox")
        one.log_in(box)
        one.wait_for("the map", lambda: box.web.get("/api/progress").json().get("ready"), 1800)
        one.note("the map is ready")
        n = len(one.points(box)[2])
        one.wait_for("the small pictures", lambda: one.cells_filled(box, n) == n, 1800, 5)
        record(one, box, files, folder / "data")
        one.note("written down")
    finally:
        if keep:
            print(f"kept: compose project {one.PROJECT}, {work}")
        else:
            box.compose("--profile", "*", "down", "-v", "--remove-orphans", ok=False)
            # Immich's files belong to root: a container removes them.
            one.sh("docker", "run", "--rm", "--user", "0", "--entrypoint", "rm", "-v", f"{work}:/work", image,
                   "-rf", "/work/library", "/work/postgres", ok=False)  # fmt: skip
            shutil.rmtree(work, ignore_errors=True)


# ----------------------------------------------------------------------------------------------------------------------
# The website
# ----------------------------------------------------------------------------------------------------------------------

CREDITS = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>Picture credits</title>
<style>
body {{ font: 15px/1.5 system-ui, sans-serif; margin: 2rem auto; max-width: 70rem; padding: 0 1rem;
  background: #0b0d16; color: #f2f4fc }}
a {{ color: #bcb2ff }} td, th {{ text-align: left; vertical-align: top; padding: .2rem 1rem .2rem 0 }}
td {{ overflow-wrap: anywhere }}
</style>
<h1>Picture credits</h1>
<p>The {n} pictures of this demo come from Wikimedia Commons and from the open access collection of The Metropolitan
Museum of Art, New York. Their makers or owners gave them to the public domain with
<a href="https://creativecommons.org/publicdomain/zero/1.0/">CC0 1.0</a>. They are made smaller here. Dates, places
and cameras are those of the photos; the visits to the museum are made up. Nobody named here has anything to do with
this app. The code in the page has <a href="licences.txt">licences</a> of its own.</p>
<table>
<tr><th>Picture</th><th>By</th><th>Licence</th></tr>
{rows}
</table>
</html>
"""


def leave_out(data: Path, ids: list[str], stay: list[int]) -> None:
    """Takes every picture but ``stay`` out of the recorded answers in ``data``. No star moves.

    For a picture that leaves the list after the library was made: somebody asks for it, or it should never have been
    there. A new library would take twenty minutes and move every star.
    """
    folder = data / "snapshot"
    manifest = snapshot.load_manifest(folder)

    def take(values: Any, width: int) -> Any:
        return [v for i in stay for v in values[width * i : width * (i + 1)]]

    for name in ("points.bin", "ids.bin", "people.bin", "thumbhash.bin"):
        entry = manifest["files"][name]
        read = snapshot.read_sections((folder / name).read_bytes(), entry)
        if name in ("points.bin", "ids.bin"):
            new = {s["name"]: take(read[s["name"]], s["components"]) for s in entry["sections"]}
        else:  # offsets, and what they point at
            (_, offsets), (second, values) = read.items()
            parts = [values[offsets[i] : offsets[i + 1]] for i in stay]
            new = {"offsets": [0, *accumulate(map(len, parts))], second: [v for part in parts for v in part]}
        raw, table = snapshot.pack_sections(
            [(s["name"], s["dtype"], s["components"], new[s["name"]]) for s in entry["sections"]]
        )
        (folder / name).write_bytes(raw)
        manifest["files"][name] = {"bytes": len(raw), "sha256": snapshot.sha256_hex(raw), "sections": table}
        if name == "points.bin":
            sizes = Counter(new["constellation"])
    for i, constellation in enumerate(manifest["dictionaries"]["constellations"]):
        if not sizes[i]:
            raise SystemExit("a constellation has no picture left; run `library` again")
        constellation["size"] = sizes[i]
    manifest["counts"]["points"] = len(stay)
    (folder / "manifest.json").write_text(json.dumps(manifest))

    (data / "cells").rename(data / "all")
    (data / "cells").mkdir()
    for new_index, i in enumerate(stay):
        (data / "all" / f"{i}.webp").rename(data / "cells" / f"{new_index}.webp")
    shutil.rmtree(data / "all")
    known = {ids[i] for i in stay}
    for file in (data / "similar").iterdir():
        if file.stem not in known:
            file.unlink()
            continue
        answer = json.loads(file.read_text())
        answer["results"] = [r for r in answer["results"] if r["id"] in known]
        file.write_text(json.dumps(answer, separators=(",", ":")))
    searches = json.loads((data / "searches.json").read_text())
    (data / "searches.json").write_text(
        json.dumps({q: [a for a in found if a in known] for q, found in searches.items()})
    )


def site(folder: Path, out: Path) -> None:
    by_file = {row["file"]: row for row in rows()}
    files, ids = (json.loads((folder / name).read_text()) for name in ("files.json", "ids.json"))
    npx = ["npx", "vite", "build", "--mode", "demo", "--outDir", str(out.resolve()), "--emptyOutDir"]
    subprocess.run(npx, cwd=REPO / "web", check=True)
    shutil.copytree(folder / "data", out / "data")
    stay = [i for i, file in enumerate(files) if file in by_file]
    if len(stay) < len(files):
        leave_out(out / "data", ids, stay)
        print(f"{len(files) - len(stay)} pictures are not in the list any more and stay out")
        files, ids = [files[i] for i in stay], [ids[i] for i in stay]
    (out / "data" / "photos").mkdir()
    # A title and its maker as the caption. The map did not see these: its names come from the pictures alone.
    captions = [f"{by_file[f]['title']}. {by_file[f]['author']}." for f in files]
    (out / "data" / "snapshot" / "captions.json").write_text(json.dumps(captions, ensure_ascii=False))

    def photo(asset_and_file: tuple[str, str]) -> None:
        asset, file = asset_and_file
        with Image.open(folder / "pictures" / file) as image:
            image.thumbnail((SIDE, SIDE))
            image.save(out / "data" / "photos" / f"{asset}.webp", quality=QUALITY)

    each("photos", photo, zip(ids, files, strict=True))
    line = '<tr><td><a href="{page}">{title}</a></td><td>{author}</td><td>{licence}</td></tr>'
    listed = [line.format(**{k: html.escape(v or "") for k, v in by_file[f].items()}) for f in sorted(files)]
    (out / "credits.html").write_text(CREDITS.format(n=len(files), rows="\n".join(listed)))
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    first = sum(f.stat().st_size for d in (out / "assets", out / "data" / "snapshot") for f in d.iterdir())
    print(f"{out}: {size / 1e6:.0f} MB, of which {first / 1e6:.1f} MB for the map without its photos")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("part", choices=("pictures", "library", "site"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--immich", default="v4.0.1")
    parser.add_argument("--image", default="starlightbox-demo")
    parser.add_argument("--keep", action="store_true", help="leave the containers of `library` running")
    args = parser.parse_args()
    folder = args.folder.resolve()
    if args.part == "pictures":
        pictures(folder)
    elif args.part == "library":
        library(folder, args.immich, args.image, args.keep)
    else:
        site(folder, folder / "site")


if __name__ == "__main__":
    main()

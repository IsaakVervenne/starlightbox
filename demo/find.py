"""Looks for the pictures of the demo and writes them down in pictures.tsv.

    uv run --no-project --with httpx python demo/find.py <folder for the answers> [subject ...]

Run it only to change the choice: the list is in git, and make.py works from the list. It asks Wikimedia Commons for
photos that are CC0 and say where they were taken, and The Met for objects of its open access collection. One request at
a time for Commons and four for The Met, which allows 80 a second; it waits when a site is busy. Every answer is kept in
the folder, so a second run asks nothing again.

A photo keeps its own date, place and camera. An object of The Met has none of these, so it gets a made-up visit to the
museum. Somebody has to look at the result: rejected.txt, one file name per line, leaves pictures out for good.
"""

from __future__ import annotations

import collections
import csv
import hashlib
import html
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).resolve().parent
LIST, REJECTED = HERE / "pictures.tsv", HERE / "rejected.txt"
COLUMNS = ("file", "subject", "title", "author", "licence", "page", "image", "taken", "lat", "lon", "camera")
COMMONS = "https://commons.wikimedia.org/w/api.php"
MET = "https://collectionapi.metmuseum.org/public/collection"
PAUSE_S = 0.4
WIDTH = 960  #: one of the widths Commons keeps ready
#: CC0, with a location, a photo, and large enough
ONLY = "haswbstatement:P275=Q6938433 hastemplate:Location filemime:image/jpeg filew:>1500"
PER_AUTHOR = 8  #: of one subject: a day out gives a few photos of the same thing, not all of them

#: Subject → (its category on Commons, how many). The tree below the category counts too.
PHOTOS = {
    "lighthouse": ("Lighthouses", 45),
    "waterfall": ("Waterfalls", 50),
    "sunset": ("Sunsets", 60),
    "beach": ("Beaches", 50),
    "mountain": ("Mountains", 60),
    "glacier": ("Glaciers", 35),
    "sand dunes": ("Dunes", 40),
    "autumn": ("Autumn", 50),
    "lake": ("Lakes", 45),
    "cat": ("Domestic cats", 50),
    "dog": ("Dogs", 40),
    "horse": ("Horses", 40),
    "cow": ("Cattle", 40),
    "sheep": ("Ovis aries", 35),
    "butterfly": ("Butterflies", 50),
    "bee": ("Apoidea", 35),
    "dragonfly": ("Odonata", 35),
    "duck": ("Ducks", 45),
    "swan": ("Cygnus", 35),
    "owl": ("Strigiformes", 30),
    "flamingo": ("Phoenicopteridae", 30),
    "penguin": ("Spheniscidae", 30),
    "elephant": ("Elephantidae", 35),
    "giraffe": ("Giraffa", 30),
    "deer": ("Cervidae", 35),
    "squirrel": ("Sciuridae", 30),
    "tulip": ("Tulipa", 40),
    "rose": ("Rosa", 40),
    "sunflower": ("Helianthus annuus", 40),
    "orchid": ("Orchidaceae", 40),
    "mushroom": ("Agaricales", 50),
    "cactus": ("Cactaceae", 40),
    "church interior": ("Interiors of churches", 45),
    "stained glass": ("Stained-glass windows", 40),
    "castle": ("Castles", 50),
    "bridge": ("Bridges", 50),
    "windmill": ("Windmills", 40),
    "skyline": ("Skylines", 40),
    "city at night": ("Cities at night", 45),
    "steam train": ("Steam locomotives", 45),
    "tram": ("Trams", 45),
    "vintage car": ("Vintage cars", 45),
    "bicycle": ("Bicycles", 35),
    "sailing boat": ("Sailboats", 45),
    "airplane": ("Airplanes", 45),
    "balloon": ("Hot air balloons", 40),
    "fruit": ("Fruit", 40),
    "cake": ("Cakes", 40),
    "bread": ("Breads", 30),
    "fireworks": ("Fireworks", 40),
    "christmas lights": ("Christmas lights", 40),
    "snow": ("Snow", 45),
    "graffiti": ("Graffiti", 35),
    "library": ("Interiors of libraries", 35),
    "greenhouse": ("Greenhouses", 30),
    "rainbow": ("Rainbows", 35),
}

#: Subject → (the words for the search of The Met, its department, how many). The map places a photo by its 14 nearest
#: ones. Twenty paintings only have each other: an island, so far out that the rest of the map becomes small. So no more
#: than 14 of what looks like nothing else here.
OBJECTS = {
    "greek vase": ("terracotta vase", 13, 45),
    "armour": ("armor", 4, 45),
    "japanese print": ("landscape woodblock print", 6, 50),
    "porcelain": ("porcelain vase", 6, 40),
    "landscape painting": ("landscape", 11, 14),
    "still life": ("still life flowers fruit", 11, 14),
    "musical instrument": ("instrument", 18, 45),
    "egyptian amulet": ("faience amulet", 10, 40),
    "clock": ("clock", 12, 35),
    "tile": ("tile", 14, 40),
    "jewellery": ("necklace", 5, 25),
}
MUSEUM = ("40.77940", "-73.96320")

#: Words that say: not in a demo. What would hurt or shock, for everything ...
SHOCKING = (
    r"nud(e|es|ity)|naked|erotic\w*|sex\w*|penis|vulva|breasts?|dead|death|corpses?|carcass\w*|taxiderm\w*|skeletons?"
    r"|skulls?|slaughter\w*|butcher\w*|blood\w*|kill\w*|injur\w*|accidents?|disasters?|wars?|warfare|guns?|rifles?"
    r"|missiles?|bomb\w*|terror\w*|nazi\w*|swastikas?|holocaust|memorials?|cemeter\w*|graves?|slave\w*"
)
#: ... and for photos also people, who live now, and what is no photo.
NO_PHOTO = (
    r"people|persons?|m[ae]n|wom[ae]n|girls?|boys?|child(ren)?|bab(y|ies)|famil(y|ies)|portraits? of|selfies?|crowds?"
    r"|musicians?|politicians?|players?|tourists?|visitors|wedding|weapons?|protests?|demonstrations?|election\w*"
    r"|flags? of|maps?|diagrams?|logos?|scans?|drawings?|paintings?|postcards?|ai-generated|screenshots?|microscop\w*"
    r"|coats? of arms|x-rays?"
)
NOT_OBJECTS = re.compile(rf"\b({SHOCKING})\b", re.IGNORECASE)
NOT_PHOTOS = re.compile(rf"\b({SHOCKING}|{NO_PHOTO})\b", re.IGNORECASE)
TAG = re.compile(r"<[^>]+>")
CAMERA_NAME = re.compile(r"^(dscn?|dscf|img|imgp|pict|p|pxl|cimg|sam|gopro)?[\s_-]*\d{3,}", re.IGNORECASE)


def text(value: Any) -> str:
    """One line without markup, tabs or double spaces."""
    return " ".join(html.unescape(TAG.sub(" ", str(value or ""))).split())


def caption(title: str) -> str:
    """A title without the number of another site at its end ("Heron (10438069615)", "Heron - 440935431")."""
    return re.sub(r"[\s(-]*\b\d{7,}\)?$", "", title).strip(" -") or title


def shorten(value: str, most: int) -> str:
    """``value``, or its first words that fit in ``most`` characters."""
    return value if len(value) <= most else value[:most].rsplit(" ", 1)[0].rstrip(" ,;(") + "…"


class Asker:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.web = httpx.Client(headers={"User-Agent": "public-domain-demo/1.0"}, timeout=60)

    def json(self, url: str, **params: Any) -> Any:
        kept = self.folder / f"{hashlib.sha256(json.dumps([url, params]).encode()).hexdigest()[:24]}.json"
        if kept.exists():
            return json.loads(kept.read_text())
        for wait in (4, 8, 15, 30, 60, 0):
            time.sleep(PAUSE_S)
            answer = self.web.get(url, params=params)
            if answer.status_code == 404:
                body: Any = {}
                break
            busy = answer.status_code in (403, 429, 500, 502, 503) or "too-busy" in answer.text[:300]
            if not busy:
                body = answer.raise_for_status().json()
                break
            if not wait:
                raise SystemExit(f"{url}: still busy ({answer.status_code}). Run it again later; what came in is kept.")
            time.sleep(max(wait, int(answer.headers.get("Retry-After") or 0)))
        kept.write_text(json.dumps(body))
        return body


def taken_at(value: str) -> str | None:
    match = re.search(r"\b(20[0-2]\d)[-:](\d\d)[-:](\d\d)(?:[ T](\d\d):(\d\d)(?::(\d\d))?)?", value)
    if match is None:
        return None
    y, m, d, hh, mm, ss = (int(x) if x else None for x in match.groups())
    try:
        # Without a time: noon, so no time zone moves it to another day.
        return datetime(y or 0, m or 0, d or 0, 12 if hh is None else hh, mm or 0, ss or 0).isoformat()
    except ValueError:
        return None


def photos(ask: Asker, subject: str, category: str, wanted: int, rejected: set[str]) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    authors: collections.Counter[str] = collections.Counter()
    more: dict[str, Any] = {}
    for _ in range(8):
        answer = ask.json(
            COMMONS,
            action="query",
            format="json",
            formatversion=2,
            generator="search",
            gsrnamespace=6,
            gsrlimit=50,
            gsrsearch=f'deepcat:"{category}" {ONLY}',
            prop="imageinfo",
            iiprop="url|size|extmetadata|commonmetadata",
            iiextmetadatalanguage="en",
            iiurlwidth=WIDTH,
            **more,
        )
        pages = sorted(answer.get("query", {}).get("pages", []), key=lambda p: p["index"])
        for page in pages:
            info = (page.get("imageinfo") or [{}])[0]
            meta = {k: v.get("value") for k, v in info.get("extmetadata", {}).items()}
            exif = {x["name"]: x["value"] for x in info.get("commonmetadata") or []}
            author, title = text(meta.get("Artist"))[:80], shorten(caption(text(meta.get("ObjectName"))), 120)
            name, taken = f"c{page['pageid']}.jpg", taken_at(str(meta.get("DateTimeOriginal")))
            shape = info.get("width", 0) / max(info.get("height", 1), 1)
            if (
                name in rejected
                or meta.get("License") != "cc0"
                or meta.get("Restrictions")
                or not (author and title and taken and info.get("thumburl"))
                or not 0.5 <= shape <= 2.4
                or CAMERA_NAME.match(title)
                or NOT_PHOTOS.search(f"{title} | {meta.get('Categories')} | {text(meta.get('ImageDescription'))}")
                or authors[author] >= PER_AUTHOR
            ):
                continue
            try:
                lat, lon = float(meta["GPSLatitude"]), float(meta["GPSLongitude"])
            except (KeyError, TypeError, ValueError):
                continue
            authors[author] += 1
            found.append(
                {
                    "file": name,
                    "subject": subject,
                    "title": title,
                    "author": author,
                    "licence": "CC0 1.0",
                    "page": info["descriptionurl"],
                    "image": info["thumburl"].split("?")[0],
                    "taken": taken,
                    "lat": f"{lat:.5f}",
                    "lon": f"{lon:.5f}",
                    "camera": "|".join(text(exif.get(k)) for k in ("Make", "Model")) if exif.get("Model") else "",
                }
            )
            if len(found) == wanted:
                return found
        more = answer.get("continue") or {}
        if not more:
            break
    return found


def objects(
    ask: Asker, subject: str, words: str, department: int, wanted: int, rejected: set[str]
) -> list[dict[str, str]]:
    # Two visits per subject, some years apart, on made-up days.
    seed = int(hashlib.sha256(subject.encode()).hexdigest()[:8], 16)
    first = datetime(2009 + seed % 8, 1 + seed // 8 % 12, 1 + seed // 96 % 28, 10)
    found: list[dict[str, str]] = []
    search = ask.json(f"{MET}/v1.1/search", q=words, departmentId=department, hasImages="true", isPublicDomain="true")
    numbers = (search.get("objectIDs") or [])[: wanted * 2]
    with ThreadPoolExecutor(4) as pool:
        things = list(pool.map(lambda number: ask.json(f"{MET}/v1/objects/{number}"), numbers))
    for number, thing in zip(numbers, things, strict=True):
        name, image = f"m{number}.jpg", thing.get("primaryImageSmall")
        said = f"{thing.get('title')} | {thing.get('objectName')} | {[t.get('term') for t in thing.get('tags') or []]}"
        if name in rejected or not image or not thing.get("isPublicDomain") or NOT_OBJECTS.search(said):
            continue
        culture = text(thing.get("culture")) or "The Met"
        when = first + timedelta(days=1100 * (len(found) % 2), minutes=3 * len(found))
        made = ", ".join(x for x in (text(thing.get("artistDisplayName")), text(thing.get("objectDate"))) if x)
        found.append(
            {
                "file": name,
                "subject": subject,
                "title": shorten(text(thing.get("title")), 90) + (f" ({shorten(made, 60)})" if made else ""),
                "author": text(thing.get("artistDisplayName"))[:80] or f"Unknown maker, {culture[:60]}",
                "licence": "CC0 1.0",
                "page": thing["objectURL"],
                "image": image,
                "taken": when.isoformat(),
                "lat": MUSEUM[0],
                "lon": MUSEUM[1],
                "camera": "",
            }
        )
        if len(found) == wanted:
            break
    return found


def main() -> int:
    ask, only = Asker(Path(sys.argv[1])), set(sys.argv[2:])
    rejected = set(REJECTED.read_text().split()) if REJECTED.exists() else set()
    rows: dict[str, dict[str, str]] = {}
    for subject, spec in {**PHOTOS, **OBJECTS}.items():
        if only and subject not in only:
            continue
        find = photos if subject in PHOTOS else objects
        got = find(ask, subject, *spec, rejected)  # type: ignore[operator]
        for row in got:
            rows.setdefault(row["file"], row)
        print(f"{len(got):4} of {spec[-1]:3}  {subject}", flush=True)
    if only:
        return 0
    with LIST.open("w", newline="") as out:
        writer = csv.DictWriter(
            out, COLUMNS, delimiter="\t", lineterminator="\n", quoting=csv.QUOTE_NONE, quotechar=None
        )
        writer.writeheader()
        writer.writerows(rows.values())
    print(f"{len(rows)} pictures in {LIST.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The demo's list of pictures and what make.py writes into them. Nothing is downloaded here."""

from __future__ import annotations

import importlib.util
import io
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import ModuleType

import httpx
import pytest
from constellation_core import snapshot
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
FIXTURE = next((ROOT / "fixtures" / "snapshot-2000").glob("*/manifest.json")).parent
HOSTS = {
    "c": (
        r"https://commons\.wikimedia\.org/wiki/File:.+",
        r"https://(thumb|upload)\.wikimedia\.org/wikipedia/commons/.+",
    ),
    "m": (r"https://www\.metmuseum\.org/art/collection/search/\d+", r"https://images\.metmuseum\.org/CRDImages/.+"),
}


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"demo_{name}", DEMO / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def make() -> ModuleType:
    return load("make")


def test_every_picture_has_its_source_author_and_a_free_licence(make: ModuleType) -> None:
    rows = make.rows()
    assert 2000 <= len(rows) <= 4000
    assert [f for f, n in Counter(r["file"] for r in rows).items() if n > 1] == []
    for row in rows:
        page, image = HOSTS[row["file"][0]]
        assert re.fullmatch(page, row["page"]), row["file"]
        assert re.fullmatch(image, row["image"]), row["file"]
        assert row["title"] and row["author"] and row["subject"], row["file"]
        assert row["licence"] == "CC0 1.0", row["file"]
        assert None not in row.values() and None not in row, row["file"]  # a tab in a text


def test_every_picture_has_a_moment_and_a_place(make: ModuleType) -> None:
    for row in make.rows():
        assert 2000 <= datetime.fromisoformat(row["taken"]).year <= 2026, row["file"]
        assert abs(float(row["lat"])) <= 90 and abs(float(row["lon"])) <= 180, row["file"]


def test_nothing_that_was_rejected_is_in_the_list(make: ModuleType) -> None:
    rejected = (DEMO / "rejected.txt").read_text().split()
    assert rejected
    assert sorted({r["file"] for r in make.rows()}.intersection(rejected)) == []


def test_the_prepared_searches_differ_as_the_page_compares_them(make: ModuleType) -> None:
    # web/src/lib/staticSource.js looks a query up without capitals and double spaces.
    assert 15 <= len(make.SEARCHES) <= 25
    assert len({" ".join(q.split()).lower() for q in make.SEARCHES}) == len(make.SEARCHES)


def test_immich_can_read_the_date_place_and_camera_from_the_file(make: ModuleType) -> None:
    row = {"camera": "Maker|Model 5", "taken": "2019-07-04T08:09:10", "lat": "-33.92500", "lon": "18.42400"}
    file = io.BytesIO()
    Image.new("RGB", (8, 8)).save(file, "JPEG", exif=make.exif(row))
    read = Image.open(file).getexif()
    assert (read[0x010F], read[0x0110]) == ("Maker", "Model 5")
    assert read.get_ifd(0x8769)[0x9003] == "2019:07:04 08:09:10"
    gps = read.get_ifd(0x8825)
    assert (gps[1], gps[3]) == ("S", "E")
    for value, want in ((gps[2], 33.925), (gps[4], 18.424)):
        d, m, s = map(float, value)
        assert d + m / 60 + s / 3600 == pytest.approx(want, abs=1e-5)


@pytest.mark.parametrize(
    ("title", "good"),
    [("Lighthouse at dusk", True), ("Portrait of a man", False), ("War memorial", False), ("Warsaw skyline", True)],
)
def test_the_search_leaves_out_people_and_what_would_shock(title: str, good: bool) -> None:
    assert (load("find").NOT_PHOTOS.search(title) is None) == good


@pytest.mark.parametrize(
    ("title", "want"),
    [
        ("Heron (10438069615)", "Heron"),
        ("Heron - 440935431", "Heron"),
        ("Apollo 11 launch 1969", "Apollo 11 launch 1969"),
        ("20190704", "20190704"),
    ],
)
def test_a_title_loses_the_number_of_another_site(title: str, want: str) -> None:
    assert load("find").caption(title) == want


def test_a_picture_that_leaves_the_list_leaves_the_site_and_nothing_else_moves(
    make: ModuleType, tmp_path: Path
) -> None:
    """The recorded answers with some points out of them are still a snapshot, and every index still means its photo."""
    source = snapshot.load_manifest(FIXTURE)
    files = {name: snapshot.read_file(FIXTURE, source, name) for name in snapshot.FILE_NAMES}
    raw = snapshot.read_sections(files["ids.bin"], source["files"]["ids.bin"])["ids"]
    n = source["counts"]["points"]
    ids = [snapshot.uuid_text(raw[16 * i : 16 * i + 16]) for i in range(n)]
    data = tmp_path / "data"
    for name in ("snapshot", "cells", "similar"):
        (data / name).mkdir(parents=True)
    for name in ("manifest.json", "points.bin", "ids.bin", "people.bin", "thumbhash.bin"):
        (data / "snapshot" / name).write_bytes((FIXTURE / name).read_bytes())
    for i, asset in enumerate(ids):
        (data / "cells" / f"{i}.webp").write_text(asset)
    for asset in (ids[0], ids[5]):
        found = [{"id": ids[7], "score": 0.9}, {"id": ids[8], "score": 0.8}]
        (data / "similar" / f"{asset}.json").write_text(json.dumps({"k": 50, "results": found}))
    (data / "searches.json").write_text(json.dumps({"cats": [ids[5], ids[9]], "dogs": [ids[1]]}))

    out = {5, 7, n - 1}
    stay = [i for i in range(n) if i not in out]
    make.leave_out(data, ids, stay)

    manifest = snapshot.load_manifest(data / "snapshot")
    snapshot.check_manifest(manifest)
    assert manifest["counts"]["points"] == n - 3
    for name in ("points.bin", "ids.bin", "people.bin", "thumbhash.bin"):
        entry = manifest["files"][name]
        before = snapshot.read_sections(files[name], source["files"][name])
        after = snapshot.read_sections(snapshot.read_file(data / "snapshot", manifest, name), entry)
        if name in ("points.bin", "ids.bin"):
            for s in entry["sections"]:
                was, now, w = before[s["name"]], after[s["name"]], s["components"]
                for new, old in enumerate(stay):
                    assert repr(now[w * new : w * new + w]) == repr(was[w * old : w * old + w]), s["name"]  # NaN too
        else:
            second = entry["sections"][1]["name"]
            for new, old in enumerate(stay):
                was, now = before["offsets"], after["offsets"]
                assert after[second][now[new] : now[new + 1]] == before[second][was[old] : was[old + 1]]
    column = snapshot.read_sections((data / "snapshot" / "points.bin").read_bytes(), manifest["files"]["points.bin"])
    sizes = Counter(column["constellation"])
    assert [c["size"] for c in manifest["dictionaries"]["constellations"]] == [sizes[i] for i in range(len(sizes) - 1)]
    assert [(data / "cells" / f"{i}.webp").read_text() for i in range(n - 3)] == [ids[i] for i in stay]
    assert len(list((data / "cells").iterdir())) == n - 3
    assert [f.stem for f in (data / "similar").iterdir()] == [ids[0]]
    assert json.loads((data / "similar" / f"{ids[0]}.json").read_text())["results"] == [{"id": ids[8], "score": 0.8}]
    assert json.loads((data / "searches.json").read_text()) == {"cats": [ids[9]], "dogs": [ids[1]]}


def test_a_picture_that_is_gone_is_said_at_once_and_the_rest_comes(
    make: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    picture = io.BytesIO()
    Image.new("RGB", (8, 8)).save(picture, "JPEG")
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(404) if request.url.path == "/c1" else httpx.Response(200, content=picture.getvalue())

    client = httpx.Client
    monkeypatch.setattr(make.httpx, "Client", lambda **_: client(transport=httpx.MockTransport(answer)))
    row = {"camera": "", "taken": "2019-07-04T08:09:10", "lat": "1", "lon": "2"}
    monkeypatch.setattr(
        make, "rows", lambda: [{**row, "file": f"{x}.jpg", "image": f"https://x.test/{x}"} for x in ("c1", "c2", "m3")]
    )
    with pytest.raises(SystemExit):
        make.pictures(tmp_path)
    assert sorted(asked) == ["/c1", "/c2", "/m3"]  # the missing one only once
    assert sorted(f.name for f in (tmp_path / "pictures").iterdir()) == ["c2.jpg", "m3.jpg"]
    assert "take them out of pictures.tsv: c1.jpg" in capsys.readouterr().out
    with pytest.raises(SystemExit, match=r"1 pictures are not there.*c1\.jpg"):
        make.library(tmp_path, "v0", "image", False)

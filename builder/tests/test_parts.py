"""An optional part of Immich goes away and comes back (ADR 0013): the map stays what it was.

The library is a fake connection on a synthetic extract. It refuses a statement that names a table without a grant or a
column that is not there, as Postgres would, and it applies the conditions of the statement it gets.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import http.server
import json
import logging
import re
import struct
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from constellation_builder import pipeline, progress, source, state
from constellation_builder.cli import Config
from constellation_builder.points import build_point_table
from constellation_builder.synthetic import SyntheticExtract, grow, synthetic_extract
from constellation_core import immich, sources
from constellation_core.snapshot import NONE, check_snapshot, read_captions, read_file, read_sections

OWNER = uuid.UUID("00000000-0000-4000-8000-00000000ffff")
ALBUM = "00000000-0000-4000-8000-0000000000c1"
NO_SELECT = immich.Grant(exists=True, select=False)
NOW = dt.datetime(2026, 12, 27, 5, 0, tzinfo=dt.UTC)


class Refused(RuntimeError):
    """What Postgres would answer."""


class Library:
    """A connection to Immich's database with the photos of ``e``, all of one account."""

    def __init__(self, e: SyntheticExtract) -> None:
        self.e = e
        self.facts = immich.expected_schema()
        self.autocommit = True
        self.asked: list[str] = []
        self.moved = 0
        #: Rows in a stack, and those of them that are not its primary photo.
        self.in_stack: set[int] = set()
        self.behind: set[int] = set()

    def lose(self, table: str, column: str | None = None) -> None:
        if column is None:
            self.facts.grants[table] = NO_SELECT
            self.facts.columns.pop(table)
        else:
            del self.facts.columns[table][column]

    def back(self) -> None:
        self.facts = immich.expected_schema()

    def cursor(self, name: str | None = None, binary: bool = False) -> Cursor:
        return Cursor(self)

    def rollback(self) -> None: ...

    def close(self) -> None: ...

    # --- the answers

    def _check(self, query: str) -> None:
        for table, columns in immich.REQUIRED_COLUMNS.items():
            if not re.search(rf"\b{table}\b", query):
                continue
            if table not in self.facts.columns:
                raise Refused(f"permission denied for table {table}")
            for column in set(columns) - set(self.facts.columns[table]):
                if re.search(rf'\."?{column}\b', query):
                    raise Refused(f"no column {column}")

    def _visible(self, query: str, params: Any) -> list[int]:
        rows = set(range(self.e.n))
        if "vis_st" in query:
            rows -= self.behind
        if "%(known)s" in query:
            known = {u.bytes for u in params["known"]}
            may = {i for i in rows if self.e.ids[i].tobytes() in known}
            if 'OR a."stackId" IS NULL' in query:
                may |= rows - self.in_stack
            if "%(since)s" in query:
                since = params["since"].timestamp() * 1e6
                may |= {i for i in rows if self.e.created_at[i] > since}
            rows &= may
        return sorted(rows, key=lambda i: self.e.ids[i].tobytes())

    def answer(self, query: str, params: Any) -> list[tuple[Any, ...]]:
        f, e = self.facts, self.e
        catalogue = {
            source.SESSION_SQL: [],
            immich.SHOW_READ_ONLY_SQL: [(f.transaction_read_only,)],
            immich.ROLE_CONFIG_SQL: [(f.role_config,)],
            immich.COLUMNS_SQL: [(t, c, u) for t, cols in f.columns.items() for c, u in cols.items()],
            immich.EMBEDDING_TYPE_SQL: [(f.embedding_type,)],
            immich.PERSON_KEY_SQL: [(f.person_key,)],
            immich.OWNERS_SQL: [(OWNER,)],
        }
        if query in catalogue:
            return catalogue[query]
        if query == immich.GRANTS_SQL:
            g = f.grants[params[0].removeprefix("public.")]
            return [(g.exists, g.select, g.insert, g.update, g.delete, g.truncate)]
        self._check(query)
        self.asked.append(query)
        if "concat_ws" in query:
            return [(f"moved={self.moved}",)]
        if query == immich.PEOPLE_SQL:
            return [(*key.split(":")[1:], name) for key, name in zip(e.person_keys, e.person_names, strict=True)]
        rows = self._visible(query, params)
        ids = [uuid.UUID(bytes=e.ids[i].tobytes()) for i in range(e.n)]
        if query.startswith("SELECT count(*)"):
            return [(e.waiting,)]
        if query.startswith("SELECT a.id, ss.embedding"):
            head = struct.pack(">hh", e.embedding_width, 0)
            return [(ids[i], head + e.embedding[i].astype(">f4").tobytes()) for i in rows]
        if query.startswith('SELECT f."assetId"'):
            people = [key.split(":")[1:] for key in e.person_keys]
            faces = zip(e.face_asset.tolist(), e.face_person.tolist(), e.face_area.tolist(), strict=True)
            shown = set(rows)
            return [(ids[a], *people[p], area) for a, p, area in faces if a in shown]
        assert query.startswith("SELECT\n    a.id AS id")
        null = set(re.findall(r"(?<!NOT )NULL AS (\w+)", query))
        out = []
        for i in rows:
            values = [ids[i]]
            for name in immich.ASSET_COLUMNS[1:]:
                value = getattr(e, name)[i]
                value = value.item() if isinstance(value, np.generic) else value
                values.append(None if name in null or value != value else value)
            out.append(tuple(values))
        return out


class Cursor:
    def __init__(self, library: Library) -> None:
        self.connection = library
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> Cursor:
        return self

    def __exit__(self, *_: object) -> None: ...

    def execute(self, query: str, params: Any = None) -> None:
        self._rows = list(self.connection.answer(query, params))

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows.pop(0) if self._rows else None

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        out, self._rows = self._rows[:size], self._rows[size:]
        return out


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline.os, "nice", lambda inc: 0)
    for name in (immich.OWNER_ENV, *source.KEY_ENV):
        monkeypatch.delenv(name, raising=False)


@dataclasses.dataclass
class House:
    """One installation: its data folder, its library, and a clock that goes on a minute per build."""

    data: Path
    library: Library
    monkeypatch: pytest.MonkeyPatch
    minutes: int = 0

    def build(self, *, lock: str = "free", **changes: Any) -> pipeline.BuildResult:
        self.minutes += 1
        self.library.asked.clear()
        self.monkeypatch.setattr(source, "connect", lambda: self.library)
        rules = self.data / "sources.json"
        plain = Config(data=self.data, overrides=self.data / "none.toml", sources=rules, threads=4, cells=False)
        return pipeline.build(
            dataclasses.replace(plain, if_changed=True, **changes),
            pipeline.PostgresSource(rules),
            seed=1,
            lock_state=lambda: lock,
            mem_available=lambda: 64 << 30,
            clock=lambda: NOW + dt.timedelta(minutes=self.minutes),
        )

    @property
    def status(self) -> state.Status:
        return state.load_status(self.data)

    def off(self) -> dict[str, str]:
        return {part: o.why for part, o in self.status.off.items() if part != "albums"}

    def map(self) -> dict[bytes, dict[str, Any]]:
        """Everything the current snapshot says of each photo, with the keys and names of its dictionaries."""
        folder = (self.data / "snapshots" / "current").resolve()
        manifest = check_snapshot(folder)
        files, entries = manifest["files"], manifest["dictionaries"]

        def sections(name: str) -> dict[str, Any]:
            return read_sections(read_file(folder, manifest, name), files[name])

        points, people, copies = sections("points.bin"), sections("people.bin"), sections("copies.bin")
        ids = sections("ids.bin")["ids"]
        n = manifest["counts"]["points"]
        captions = read_captions(read_file(folder, manifest, "captions.json.gz"), n)
        out: dict[bytes, dict[str, Any]] = {}
        for i in range(n):
            span = people["indices"][people["offsets"][i] : people["offsets"][i + 1]]
            named = {
                column: None if points[column][i] == NONE else entries[dictionary][points[column][i]]
                for column, dictionary in (
                    ("primaryPerson", "people"),
                    ("city", "cities"),
                    ("country", "countries"),
                    ("camera", "cameras"),
                    ("constellation", "constellations"),
                )
            }
            if named["constellation"]:
                named["constellation"] = {k: named["constellation"][k] for k in ("key", "name", "nameSource")}
            out[bytes(ids[16 * i : 16 * i + 16])] = {
                **named,
                "people": [entries["people"][p] for p in span],
                "at": None if points["lat"][i] != points["lat"][i] else (points["lat"][i], points["lon"][i]),
                "place": tuple(points["umap2"][2 * i : 2 * i + 2]),
                "caption": captions[i],
                "flags": points["flags"][i],
                "copies": sorted(
                    bytes(copies["folded"][16 * j : 16 * j + 16]) for j, w in enumerate(copies["winner"]) if w == i
                ),
            }
        return out


@pytest.fixture
def house(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    def make(e: SyntheticExtract) -> House:
        return House(tmp_path, Library(e), monkeypatch)

    return make


def small(seed: int = 7) -> SyntheticExtract:
    """All kinds of photos, and too few stars for constellations, so a build takes milliseconds."""
    return synthetic_extract(seed, n=500, clusters=4)


CASES: dict[str, tuple[tuple[str, str | None], dict[str, str]]] = {
    "faces": (("asset_face", None), {"faces": "right"}),
    "people": (("person", None), {"faces": "right"}),
    "a column of the people": (("person", "isHidden"), {"faces": "missing"}),
    "places": (("asset_exif", "city"), {"places": "missing"}),
    "captions": (("asset_exif", "description"), {"captions": "missing"}),
    "cameras and sizes": (("asset_exif", "fileSizeInByte"), {"cameras": "missing"}),
    "all of exif": (("asset_exif", None), {"places": "right", "captions": "right", "cameras": "right"}),
    "stacks": (("stack", None), {"stacks": "right"}),
    "which photos are in a stack": (("asset", "stackId"), {"stacks": "missing"}),
}


def test_a_part_that_goes_away_does_not_change_the_map(house: Any, extract_2000: SyntheticExtract) -> None:
    """One library with constellations, and each part in turn: same stars, places, ids, names, people and copies."""
    h = house(extract_2000)
    stars = np.flatnonzero(extract_2000.copy_group < 0)[:12].tolist()
    h.library.in_stack, h.library.behind = set(stars), set(stars[4:])
    assert h.build().placement.mode.kind == "first"
    before = h.map()
    assert not {extract_2000.ids[i].tobytes() for i in stars[4:]} & before.keys()
    for wanted in ("primaryPerson", "city", "camera", "caption", "at", "copies"):
        assert any(photo[wanted] for photo in before.values()), wanted
    names = {photo["constellation"]["name"] for photo in before.values() if photo["constellation"]}
    assert len(names) >= 4

    for case, (lost, off) in CASES.items():
        h.library.lose(*lost)
        result = h.build()
        assert (result.outcome, result.placement.mode.kind) == ("built", "incremental"), case
        assert (h.map() == before, h.off()) == (True, off), case
        # Again, from a map that has it from the map before; a new photo in Immich makes the build run.
        h.library.moved += 1
        assert h.build().placement.mode.kind == "incremental"
        assert h.map() == before, case
        assert h.build().outcome == "no change"
        h.library.back()
        result = h.build()
        assert (result.outcome, result.placement.mode.kind) == ("built", "incremental"), case
        assert (h.map() == before, h.off()) == (True, {}), case


# Written out, so a column that leaves the app's own list is missed here.
@pytest.mark.parametrize("column", ["id", "ownerId", "visibility", "deletedAt", "isOffline", "status"])
def test_no_build_when_nobody_can_tell_whose_or_whether_hidden(house: Any, column: str) -> None:
    h = house(small())
    h.build()
    before = h.map()
    h.library.moved += 1
    h.library.lose("asset", column)
    with pytest.raises(immich.SchemaError):
        h.build()
    assert h.library.asked == [] and h.map() == before
    assert (h.status.result, h.status.why, dict(h.status.lost)) == ("failed", "version", {"photos": "missing"})


@pytest.mark.parametrize("table", ["asset", "asset_file", "smart_search"])
def test_a_required_right_that_is_lost(house: Any, table: str) -> None:
    h = house(small())
    h.build()
    h.library.lose(table)
    for n in (1, 2, 3):
        with pytest.raises(immich.SchemaError):
            h.build()
        part = {"asset": "photos", "asset_file": "files", "smart_search": "embeddings"}[table]
        assert (h.status.why, h.status.failures, dict(h.status.lost)) == ("setup", n, {part: "right"})
    h.library.back()
    assert h.build().outcome == "no change"
    assert (h.status.result, h.status.why, h.status.failures, dict(h.status.lost)) == ("unchanged", None, 0, {})


def test_a_new_photo_comes_without_the_part_that_is_off(house: Any) -> None:
    e = small()
    h = house(e)
    h.build()
    before = h.map()
    later = grow(e, added=30, removed=5, seed=2)
    h.library.e = later
    h.library.moved += 1
    h.library.lose("asset_face")
    h.library.lose("asset_exif")
    h.build()
    now = h.map()
    new = now.keys() - before.keys()
    assert len(new) >= 20 and len(before.keys() - now.keys()) >= 1
    for i in new:
        photo = now[i]
        assert (photo["people"], photo["city"], photo["camera"], photo["caption"], photo["at"]) == ([], *[None] * 4)
    ignore = {"constellation", "place", "copies"}  # so few photos are laid out again at every build
    for i in now.keys() & before.keys():
        assert {k: v for k, v in now[i].items() if k not in ignore} == {
            k: v for k, v in before[i].items() if k not in ignore
        }
    h.library.back()
    h.build()
    assert any(h.map()[i]["city"] for i in new if i in h.map())


def add(h: House, e: SyntheticExtract, *, added: int) -> tuple[SyntheticExtract, set[bytes]]:
    """``added`` more photos in the library; returns it and their ids."""
    later = grow(e, added=added, removed=0, seed=3)
    # The library was fully there at the first build, and these came after it.
    created = np.full(later.n, int((NOW - dt.timedelta(days=9)).timestamp() * 1e6), dtype=np.int64)
    created[e.n :] = int((NOW + dt.timedelta(minutes=h.minutes, seconds=30)).timestamp() * 1e6)
    later.created_at = created
    later.file_size = np.arange(1, later.n + 1, dtype=np.int64)  # no copies, so each photo is a star
    h.library.e = later
    h.library.moved += 1
    return later, {row.tobytes() for row in later.ids[e.n :]}


@pytest.fixture
def plain() -> SyntheticExtract:
    e = synthetic_extract(3, n=60, clusters=4, planted=False)
    e.created_at = np.full(e.n, int((NOW - dt.timedelta(days=9)).timestamp() * 1e6), dtype=np.int64)
    e.file_size = np.arange(1, e.n + 1, dtype=np.int64)
    return e


def test_without_the_stacks_a_hidden_photo_of_a_stack_stays_hidden(house: Any, plain: SyntheticExtract) -> None:
    h = house(plain)
    h.library.in_stack, h.library.behind = {0, 1, 2}, {1, 2}
    h.build()
    ids = [row.tobytes() for row in plain.ids]
    assert ids[0] in h.map() and not {ids[1], ids[2]} & h.map().keys()

    h.library.lose("stack")
    later, new = add(h, plain, added=6)
    h.library.in_stack |= {plain.n, plain.n + 1}
    h.library.behind |= {plain.n + 1}
    h.build()
    # The first photo of the old stack stays; of the new stack nobody knows which one is first, so none shows.
    stacked = {later.ids[plain.n].tobytes(), later.ids[plain.n + 1].tobytes()}
    assert h.map().keys() == {*ids, *new} - {ids[1], ids[2]} - stacked
    h.library.back()
    h.build()
    assert h.map().keys() == {*ids, *new} - {ids[1], ids[2], later.ids[plain.n + 1].tobytes()}


def test_without_the_column_of_the_stacks_only_newer_photos_come(house: Any, plain: SyntheticExtract) -> None:
    h = house(plain)
    h.library.in_stack, h.library.behind = {0, 1, 2}, {1, 2}
    h.build()
    ids = [row.tobytes() for row in plain.ids]
    h.library.lose("asset", "stackId")
    _, new = add(h, plain, added=6)
    h.build()
    shown = {*ids, *new} - {ids[1], ids[2]}
    assert h.map().keys() == shown
    # Two builds later the moment is still that of the last map with stacks.
    first = h.status.off["stacks"].since
    h.library.moved += 1
    h.build()
    h.library.moved += 1
    h.build()
    assert h.map().keys() == shown and h.status.off["stacks"].since == first
    assert first == f"{NOW + dt.timedelta(minutes=1):%Y-%m-%dT%H:%M:%SZ}"


def test_a_first_map_without_stacks(house: Any, plain: SyntheticExtract) -> None:
    h = house(plain)
    h.library.in_stack, h.library.behind = {0, 1, 2}, {1, 2}
    h.library.lose("stack")
    h.build()
    assert len(h.map()) == plain.n - 3
    # Without the column there is no difference to see; a first map then has them all.
    other = house(plain)
    other.data = h.data / "other"
    other.data.mkdir()
    other.library.lose("asset", "stackId")
    other.build()
    other.library.moved += 1
    other.build()
    assert len(other.map()) == plain.n


def rule(h: House, **rules: Any) -> None:
    sources.write_rules(h.data / "sources.json", sources.Rules(**rules), h.minutes + 1)


@pytest.mark.parametrize("lost", ["asset_face", "person"])
def test_a_rule_on_a_person_that_cannot_be_asked(house: Any, lost: str, caplog: pytest.LogCaptureFixture) -> None:
    """The photos it leaves out stay out, those of the map stay, and nobody knows who is on a new one."""
    e = small()
    e.file_size = np.arange(1, e.n + 1, dtype=np.int64)
    h = house(e)
    h.build()
    everyone = h.map()
    person = next(p["key"] for photo in everyone.values() for p in photo["people"])
    has = {i for i, photo in everyone.items() if any(p["key"] == person for p in photo["people"])}
    # The rule is new, and the faces go before the first build with it: the last map knows who is on its photos.
    rule(h, people=(person,))
    h.library.lose(lost)
    add(h, e, added=6)
    h.build()
    assert has and h.map().keys() == everyone.keys() - has
    assert h.status.off["faces"].holds and "1 rule(s) on people cannot be asked" in caplog.text
    assert person not in caplog.text
    # Without the rule the new photos come, and without another one they do not wait any more.
    rule(h, types=("screenshot",))
    h.build()
    assert len(h.map()) == e.n + 6 and not h.status.off["faces"].holds


def test_a_rule_on_an_album_that_cannot_be_asked(house: Any, plain: SyntheticExtract) -> None:
    h = house(plain)
    h.build()
    before = h.map().keys()
    rule(h, albums=(ALBUM,))
    _, new = add(h, plain, added=6)
    h.build()
    assert h.map().keys() == before and not new & before and h.status.off["albums"].holds
    # And there is no first map without it.
    other = house(plain)
    other.data = h.data / "other"
    other.data.mkdir()
    rule(other, albums=(ALBUM,))
    with pytest.raises(source.SourceError, match="needs the albums"):
        other.build()
    assert other.status.why == "version" and not (other.data / "snapshots" / "current").exists()


def test_albums_that_were_never_there_are_no_loss(house: Any, plain: SyntheticExtract) -> None:
    h = house(plain)
    for _ in range(3):
        h.library.moved += 1
        h.build()
        assert h.status.off["albums"].since is None and not h.status.off["albums"].holds
    # The same for a map from before there was a status, and not once the albums could be read.
    state.status_path(h.data).unlink()
    h.build()
    assert h.status.off["albums"].since is None
    state.save_status(h.data, dataclasses.replace(h.status, off={}))
    h.build()
    assert h.status.off["albums"].since is not None


def test_a_rule_that_is_taken_out_lets_the_new_photos_come(house: Any, plain: SyntheticExtract) -> None:
    """Also one on an album that Immich deleted long ago: without the albums nobody can tell that."""
    h = house(plain)
    h.build()
    rule(h, albums=(ALBUM,))
    _, new = add(h, plain, added=6)
    h.build()
    assert not new & h.map().keys()
    rule(h)
    assert h.build().placement is not None
    assert new <= h.map().keys() and not h.status.off["albums"].holds


def test_two_parts_that_go_and_come_back_at_different_builds(house: Any, extract_2000: SyntheticExtract) -> None:
    """Each build is a new process here. A full layout falls due while both are off, and everything is still there."""
    h = house(extract_2000)
    h.build()
    before = h.map()
    faces, exif = ("asset_face", None), ("asset_exif", None)
    for lost in ([faces], [faces, exif], [exif], []):
        h.library.back()
        for table, column in lost:
            h.library.lose(table, column)
        assert h.build().placement.mode.kind == "incremental"
        assert h.map() == before, lost
    h.library.lose(*faces)
    h.library.lose(*exif)
    assert h.build(full=True).placement.mode.kind != "incremental"
    layout = {"place", "constellation"}
    for i, photo in h.map().items():
        assert {k: v for k, v in photo.items() if k not in layout} == {
            k: v for k, v in before[i].items() if k not in layout
        }
    assert h.map().keys() == before.keys()
    names = {p["constellation"]["name"] for p in before.values() if p["constellation"]}
    assert len(names & {p["constellation"]["name"] for p in h.map().values() if p["constellation"]}) >= len(names) - 1


def test_the_map_of_another_account_gives_nothing(house: Any, plain: SyntheticExtract) -> None:
    """The last map is only asked when it is of the account that is read now."""
    h = house(plain)
    h.library.lose("asset_exif", "description")
    h.build()
    (h.data / "snapshots" / immich.OWNER_FILE).write_text(json.dumps({"format": 1, "owner": "0" * 64}))
    h.monkeypatch.setenv(immich.OWNER_ENV, str(OWNER))
    seen: list[Any] = []
    h.monkeypatch.setattr(source.LastMap, "load", classmethod(lambda cls, folder: seen.append(folder)))
    h.build()
    assert seen == [] and h.status.off["captions"].since is None


def test_a_part_that_goes_while_the_build_reads(house: Any, plain: SyntheticExtract) -> None:
    h = house(plain)
    h.build()
    h.library.moved += 1
    h.monkeypatch.setattr(source, "connect", lambda: h.library)
    src = pipeline.PostgresSource()
    src.signature()
    src.remember(h.data / "snapshots", None)
    h.library.lose("asset", "stackId")
    with pytest.raises(source.SourceError, match="changed its tables just now"):
        src.extract()


def test_restore_gives_back_every_column(extract_small: SyntheticExtract, tmp_path: Path, house: Any) -> None:
    h = house(extract_small)
    h.build()
    last = source.LastMap.load(h.data / "snapshots")
    assert last is not None
    whole = build_point_table(extract_small)
    n = extract_small.n
    nothing: list[None] = [None] * n
    bare = dataclasses.replace(
        extract_small,
        **{name: list(nothing) for name in ("city", "state", "country", "make", "model", "caption")},
        lat=np.full(n, np.nan),
        lon=np.full(n, np.nan),
        file_size=last.file_sizes(row.tobytes() for row in extract_small.ids),
        face_asset=np.empty(0, np.int32),
        face_person=np.empty(0, np.int32),
        face_area=np.empty(0),
        person_keys=[],
        person_names=[],
    )
    table = build_point_table(bare)
    assert table.captions != whole.captions and table.people == [] and int(table.folded.shape[0]) > 200
    got = last.restore(table, ("places", "cameras", "captions", "faces"))
    for f in dataclasses.fields(whole):
        a, b = getattr(got, f.name), getattr(whole, f.name)
        if isinstance(b, np.ndarray):
            assert a.dtype == b.dtype, f.name
            np.testing.assert_array_equal(a, b, err_msg=f.name)
        else:
            assert a == b, f.name
    assert not (h.data / "nothing").exists() and source.LastMap.load(h.data / "nothing") is None


# ---------------------------------------------------------------------------------------------------------------------
# The status
# ---------------------------------------------------------------------------------------------------------------------


def test_what_the_status_says_after_each_way_a_run_can_end(house: Any, plain: SyntheticExtract) -> None:
    h = house(plain)

    def said() -> tuple[Any, ...]:
        s = h.status
        return s.result, s.why, s.failures, s.running

    h.build()
    assert said() == ("built", None, 0, None) and h.status.ended == "2026-12-27T05:01:00Z"
    h.build()
    assert said() == ("unchanged", None, 0, None) and h.status.ended == "2026-12-27T05:02:00Z"
    # Paused: the moment it began, however many runs skip.
    h.build(lock="held")
    h.build(lock="held")
    assert said() == ("paused", None, 0, None) and h.status.ended == "2026-12-27T05:03:00Z"
    # A skip halfway a run is the same skip: the moment stays.
    state.save_status(h.data, dataclasses.replace(h.status, running="2026-12-27T05:04:30Z"))
    progress.note_skip(h.data, "paused", NOW + dt.timedelta(minutes=9))
    assert said() == ("paused", None, 0, None) and h.status.ended == "2026-12-27T05:03:00Z"
    # A run that was killed says nothing; the next one finds that out.
    state.save_status(h.data, dataclasses.replace(h.status, running="2026-12-27T05:05:00Z"))
    h.library.lose("asset")
    with pytest.raises(immich.SchemaError):
        h.build()
    assert said() == ("failed", "setup", 2, None)
    # Paused after that: the right is still gone.
    failed = h.status
    h.build(lock="held")
    assert said() == ("paused", "setup", 2, None) and dict(h.status.lost) == {"photos": "right"}
    state.save_status(h.data, failed)
    runs = progress.Runs(h.data, lambda: NOW)
    runs.begin((4, 0, 1))
    runs = progress.Runs(h.data, lambda: NOW)
    runs.begin(None)
    assert said() == ("stopped", None, 3, "2026-12-27T05:00:00Z") and h.status.immich == "4.0.1"
    h.library.back()
    h.build()
    assert said() == ("unchanged", None, 0, None)


def test_waiting_for_immich_is_no_failure(house: Any, plain: SyntheticExtract) -> None:
    from constellation_builder import incremental

    h = house(plain)
    h.build()
    h.library.moved += 1

    def recomputing(*args: Any, **kwargs: Any) -> None:
        incremental._check_computed("another model", 10, 50, 60, 50)

    h.monkeypatch.setattr(incremental, "run", recomputing)
    with pytest.raises(incremental.StillComputing):
        h.build()
    assert (h.status.result, h.status.why, h.status.failures) == ("failed", "embeddings", 0)


@pytest.mark.parametrize("text", ["", "{", "[]", '{"format": 2}', '{"format": 1}', '{"format": 1, "off": 3}'])
def test_a_status_that_cannot_be_used_is_none(tmp_path: Path, text: str) -> None:
    (tmp_path / "snapshots").mkdir()
    state.status_path(tmp_path).write_text(text)
    assert state.load_status(tmp_path) == state.Status()


def test_a_status_that_cannot_be_written_fails_no_build(house: Any, plain: SyntheticExtract) -> None:
    h = house(plain)
    state.status_path(h.data).mkdir(parents=True)
    assert h.build().outcome == "built"


def test_the_status_and_the_log_hold_nothing_private(house: Any, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="constellation_builder")
    e = small()
    h = house(e)
    h.build()
    h.library.lose("asset_face")
    h.library.lose("asset_exif", "city")
    h.build()
    assert "asset_exif.city: column missing" in caplog.text and "kept from the last map: faces, places" in caplog.text
    written = state.status_path(h.data).read_text()
    for text in (caplog.text, written):
        assert not re.search(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}", text)
        for value in {*e.caption, *e.city, *e.country, *e.person_names} - {None}:
            assert not value.strip() or value.strip() not in text
    assert set(json.loads(written)) == {
        "format",
        "running",
        "ended",
        "result",
        "why",
        "lost",
        "failures",
        "immich",
        "off",
    }


# ---------------------------------------------------------------------------------------------------------------------
# Immich's version
# ---------------------------------------------------------------------------------------------------------------------


@pytest.fixture
def server() -> Iterator[Any]:
    """An Immich that knows only its version; ``server.body`` and ``server.status`` are what it says."""

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            it.asked.append((self.path, dict(self.headers)))
            self.send_response(it.status)
            self.send_header("Location", "/elsewhere")
            self.end_headers()
            if not it.drip:
                self.wfile.write(it.body)
            with contextlib.suppress(OSError):  # the other side does not wait for all of it
                for byte in it.body if it.drip else b"":
                    self.wfile.write(bytes([byte]))
                    time.sleep(it.drip)

        def log_message(self, *_: Any) -> None: ...

    it = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    it.drip = 0.0
    it.asked, it.status, it.body = [], 200, b'{"major": 4, "minor": 0, "patch": 1}'
    thread = threading.Thread(target=it.serve_forever, daemon=True)
    thread.start()
    yield it
    it.shutdown()
    it.server_close()


def test_the_version_is_asked_without_a_key_and_never_stops_a_build(
    server: Any,
    house: Any,
    plain: SyntheticExtract,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.INFO)
    url = f"http://127.0.0.1:{server.server_port}"
    env = {source.KEY_ENV[0]: f"{url}/", source.KEY_ENV[1]: "the-key"}
    assert source.server_version(env) == (4, 0, 1)
    ((path, headers),) = server.asked
    assert path == "/api/server/version" and "the-key" not in str(headers) and "x-api-key" not in str(headers).lower()
    assert "immich: version 4.0.1" in caplog.text and "not a version" not in caplog.text
    server.body = b'{"major": 5, "minor": 0, "patch": 0}'
    assert source.server_version(env) == (5, 0, 0)
    assert "immich: version 5.0.0; not a version this app was tested with, the build goes on" in caplog.text
    for status, body in ((200, b"<html>"), (500, b""), (302, b"")):
        server.status, server.body = status, body
        assert source.server_version(env) is None
    assert [p for p, _ in server.asked] == ["/api/server/version"] * 5  # no redirect followed
    # An answer that drips in holds the build no longer than the whole question may take.
    whole = source.VERSION_TIMEOUT_S
    monkeypatch.setattr(source, "VERSION_TIMEOUT_S", 0.3)
    server.asked.clear()
    server.status, server.body, server.drip = 200, b" " * 100, 0.1
    began = time.monotonic()
    assert source.server_version(env) is None and time.monotonic() - began < 3
    monkeypatch.setattr(source, "VERSION_TIMEOUT_S", whole)
    server.drip, server.body = 0, b" " * source.VERSION_BYTES + b'{"major": 4, "minor": 0, "patch": 1}'
    assert source.server_version(env) is None
    # A builder with a mount has no address of Immich: it asks nobody.
    assert source.server_version({}) is None
    assert source.server_version({source.KEY_ENV[0]: "http://127.0.0.1:1"}) is None
    assert "127.0.0.1" not in caplog.text

    h = house(plain)
    h.monkeypatch.setenv(source.KEY_ENV[0], url)
    server.status, server.body = 200, b'{"major": 5, "minor": 0, "patch": 0}'
    assert h.build().outcome == "built" and h.status.immich == "5.0.0"
    server.status = 500
    assert h.build().outcome == "no change" and h.status.immich == "5.0.0"

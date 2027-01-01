"""Names without captions: words through a fake Immich, facts, and which method wins. Made-up data only."""

# ruff: noqa: RUF001  (years are joined by an en dash)

from __future__ import annotations

import contextlib
import http.server
import json
import logging
import re
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from constellation_builder import cli, names, pipeline, words
from constellation_builder.points import PointTable, build_point_table
from constellation_builder.wordlist import WORDS
from constellation_core.snapshot import NONE

KEY = "a-made-up-key"
LIST = ("beach", "dog", "snowy mountain", "animal")
JSON = {"Content-Type": "application/json"}
Reply = tuple[int, dict[str, str], bytes]


class FakeImmich:
    """``POST /api/search/smart``: the ids in ``found[word]``. ``trouble(n)`` may answer the n-th request instead."""

    def __init__(self) -> None:
        self.found: dict[str, list[str]] = {}
        self.trouble: Callable[[int], Reply | None] = lambda n: None
        self.requests: list[tuple[str, str, dict, str | None]] = []
        self.at_once = self.most_at_once = 0
        self.first_done = False
        self.overtaken = False
        self.delay = 0.0
        self.lock = threading.Lock()
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def answer(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                with fake.lock:
                    fake.requests.append(
                        (self.command, self.path, json.loads(body or b"{}"), self.headers["x-api-key"])
                    )
                    n = len(fake.requests)
                    fake.overtaken |= n > 1 and not fake.first_done
                    fake.at_once += 1
                    fake.most_at_once = max(fake.most_at_once, fake.at_once)
                time.sleep(fake.delay)
                status, headers, data = fake.trouble(n) or fake.photos(json.loads(body)["query"])
                with fake.lock:
                    fake.at_once -= 1
                    fake.first_done = True
                self.send_response(status)
                for name, value in ({"Content-Length": str(len(data))} | headers).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            do_POST = do_GET = do_DELETE = do_PUT = answer

            def log_message(self, *args: object) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def photos(self, word: str) -> Reply:
        items = [{"id": i, "type": "IMAGE"} for i in self.found.get(word, [])]
        return 200, JSON, json.dumps({"assets": {"items": items, "nextPage": None}}).encode()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def search(self, **options: object) -> words.SmartSearch:
        return words.SmartSearch(self.url, KEY, **{"first_pause_s": 0.01, **options})  # type: ignore[arg-type]


@pytest.fixture
def immich() -> Iterator[FakeImmich]:
    fake = FakeImmich()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def text(i: int) -> str:
    return str(uuid.UUID(int=i + 1))


def raw(n: int) -> np.ndarray:
    return np.array([list(uuid.UUID(text(i)).bytes) for i in range(n)], dtype=np.uint8)


# --- the client ------------------------------------------------------------------------------------------------------


def test_each_word_goes_once_and_a_few_at_a_time(immich: FakeImmich) -> None:
    immich.delay = 0.03
    immich.found = {"dog": [text(3), text(1)]}
    many = [f"word {i}" for i in range(20)] + ["dog"]
    answers = immich.search().ask(many, 150)
    assert sorted(body["query"] for _, _, body, _ in immich.requests) == sorted(many)
    assert {(m, p, k) for m, p, _, k in immich.requests} == {("POST", "/api/search/smart", KEY)}
    assert all(set(body) == {"query", "size"} and body["size"] == 150 for _, _, body, _ in immich.requests)
    assert not immich.overtaken  # Immich may be loading its model for the first one
    assert immich.most_at_once == 3
    assert answers[-1] == [uuid.UUID(text(3)).bytes, uuid.UUID(text(1)).bytes]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("DELETE", "/api/assets"),
        ("PUT", "/api/assets"),
        ("GET", words.SEARCH),
        ("POST", "/api/search/metadata"),
        ("POST", words.SEARCH + "/../../assets"),
    ],
)
def test_nothing_but_the_search_can_be_sent(immich: FakeImmich, method: str, path: str) -> None:
    with pytest.raises(words.NotAllowed):
        immich.search()._send(method, path, b"{}")
    assert immich.requests == []


def test_no_other_module_of_the_builder_sends_anything_but_get() -> None:
    """AGENTS.md: the word search is the only POST of the builder to the Immich server."""
    writes = re.compile(r"""["'](POST|PUT|PATCH|DELETE)["']|Request\([^)]*\b(data|method)=""")
    found = {p.name for p in Path(words.__file__).parent.glob("*.py") if writes.search(p.read_text(encoding="utf-8"))}
    assert found == {"words.py"}
    assert {("POST", "/api/search/smart")} == words.ALLOWED


@pytest.mark.parametrize(
    ("reply", "says"),
    [
        ((401, JSON, b"{}"), "asset.read"),
        ((403, JSON, b"{}"), "asset.read"),
        ((400, JSON, b"{}"), "smart search turned on"),
        ((404, {}, b"<html>"), "STARLIGHTBOX_IMMICH_URL"),
        ((302, {"Location": "http://127.0.0.1:1/elsewhere"}, b""), "STARLIGHTBOX_IMMICH_URL"),
        ((200, {}, b"<html>a login page</html>"), "STARLIGHTBOX_IMMICH_URL"),
        ((200, JSON, b'{"assets": {"items": [{"id": "x"}]}}'), "STARLIGHTBOX_IMMICH_URL"),
    ],
)
def test_an_error_ends_the_search_at_once(immich: FakeImmich, reply: Reply, says: str) -> None:
    immich.trouble = lambda n: reply
    with pytest.raises(words.Unavailable, match=re.escape(says)) as error:
        immich.search().ask(LIST, 100)
    assert len(immich.requests) == 1
    assert KEY not in str(error.value) and "127.0.0.1" not in str(error.value)


def test_an_error_halfway_stops_the_other_words(immich: FakeImmich) -> None:
    immich.trouble = lambda n: (403, JSON, b"{}") if n >= 5 else None
    with pytest.raises(words.Unavailable, match=r"asset\.read"):
        immich.search().ask([f"word {i}" for i in range(200)], 100)
    assert len(immich.requests) <= 5 + words.REQUESTS


def test_trouble_that_passes_is_tried_again(immich: FakeImmich) -> None:
    immich.found = {w: [text(0)] for w in LIST}
    immich.trouble = lambda n: (503, {}, b"") if n in (1, 2, 5) else None
    assert immich.search().ask(LIST, 100) == [[uuid.UUID(text(0)).bytes]] * len(LIST)
    assert len(immich.requests) == len(LIST) + 3


def test_an_immich_that_stays_away_is_given_up(immich: FakeImmich) -> None:
    immich.trouble = lambda n: (500, {}, b"")
    with pytest.raises(words.Unavailable, match="4 tries, last: status 500"):
        immich.search().ask(LIST, 100)
    assert len(immich.requests) == words.TRIES
    gone = words.SmartSearch("http://127.0.0.1:1", KEY, first_pause_s=0.01)
    with pytest.raises(words.Unavailable, match="ConnectionRefusedError"):
        gone.ask(LIST, 100)


def test_an_answer_that_breaks_off_is_asked_again(immich: FakeImmich) -> None:
    immich.found = {w: [text(0)] for w in LIST}
    half = (200, JSON | {"Content-Length": "500", "Connection": "close"}, b'{"assets": {"items": [')
    immich.trouble = lambda n: half if n == 2 else None
    assert immich.search().ask(LIST, 100) == [[uuid.UUID(text(0)).bytes]] * len(LIST)
    assert len(immich.requests) == len(LIST) + 1


def test_an_answer_that_comes_byte_by_byte_is_given_up() -> None:
    """Every byte starts the socket's own timeout again."""
    with socket.create_server(("127.0.0.1", 0)) as server:

        def drip() -> None:
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn, contextlib.suppress(OSError):
                    conn.recv(4096)
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
                    for _ in range(200):
                        conn.sendall(b" ")
                        time.sleep(0.05)

        threading.Thread(target=drip, daemon=True).start()
        search = words.SmartSearch(
            f"http://127.0.0.1:{server.getsockname()[1]}", KEY, timeout_s=0.3, first_pause_s=0.01
        )
        started = time.monotonic()
        with pytest.raises(words.Unavailable, match="TimeoutError"):
            search.ask(LIST[:1], 100)
        assert time.monotonic() - started < 8  # four times 0.3 s; one answer takes 10 s
        server.shutdown(socket.SHUT_RDWR)


def test_the_key_goes_to_no_other_address(immich: FakeImmich) -> None:
    other = FakeImmich()
    try:
        immich.trouble = lambda n: (307, {"Location": other.url + words.SEARCH}, b"")
        with pytest.raises(words.Unavailable, match="status 307"):
            immich.search().ask(LIST, 100)
        assert len(immich.requests) == 1 and other.requests == []
    finally:
        other.server.shutdown()
        other.server.server_close()


def test_an_address_with_a_path_and_a_slash(immich: FakeImmich) -> None:
    words.SmartSearch(immich.url + "/photos/", KEY).ask(LIST[:1], 100)
    words.SmartSearch(immich.url + "/", KEY).ask(LIST[:1], 100)
    assert [path for _, path, _, _ in immich.requests] == ["/photos" + words.SEARCH, words.SEARCH]


def test_a_pause_and_a_spent_budget_send_nothing(immich: FakeImmich) -> None:
    with pytest.raises(words.Unavailable, match="pause file"):
        immich.search(paused=lambda: True).ask(LIST, 100)
    with pytest.raises(words.Unavailable, match="minutes"):
        immich.search(budget_s=-1.0).ask(LIST, 100)
    assert immich.requests == []


# --- the kept results ------------------------------------------------------------------------------------------------


def library(n: int = 40) -> dict[str, np.ndarray]:
    return {
        "ids": raw(n),
        "folded": raw(n + 2)[n:],
        "folded_winner": np.array([5, 7], np.uint32),
        "embedding": np.random.default_rng(1).standard_normal((n, 8)).astype(np.float32),
        "rows": np.arange(n),
    }


def test_an_unchanged_library_sends_nothing(tmp_path: Path, immich: FakeImmich) -> None:
    lib = library()
    # A copy counts for its winner, once; a photo that is not on the map is dropped.
    immich.found = {"beach": [text(41), text(900), text(3), text(7)], "dog": [text(39)]}
    first = words.word_hits(tmp_path, **lib, search=immich.search(), words=LIST)
    assert [h.tolist() for h in first] == [[7, 3], [39], [], []]
    assert len(immich.requests) == len(LIST)

    # The same photos in another order (a date was corrected): the same answer, in the new numbers.
    turn = np.arange(40)[::-1]
    moved = lib | {"ids": lib["ids"][turn], "rows": lib["rows"][turn]}
    again = words.word_hits(tmp_path, **moved, search=immich.search(), words=LIST)
    assert [h.tolist() for h in again] == [[32, 36], [0], [], []]
    assert len(immich.requests) == len(LIST)
    kept = tmp_path / "state" / words.FILE
    assert b"0000-0000" not in kept.read_bytes() and kept.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("change", ["photo", "embedding", "words", "damaged"])
def test_a_changed_library_is_asked_again(tmp_path: Path, immich: FakeImmich, change: str) -> None:
    lib = library()
    immich.found = {"dog": [text(3)]}
    words.word_hits(tmp_path, **lib, search=immich.search(), words=LIST)
    asked: tuple[str, ...] = LIST
    if change == "photo":
        lib["ids"][39, 15] = 200  # still the last one in order
    elif change == "embedding":  # another model in Immich
        lib["embedding"][3, 0] += 1
    elif change == "words":
        asked = (*LIST[:3], "cat")
    else:
        (tmp_path / "state" / words.FILE).write_bytes(b"PK\x03\x04 half a file")
    words.word_hits(tmp_path, **lib, search=immich.search(), words=asked)
    assert len(immich.requests) == len(LIST) + len(asked)


def test_a_key_of_another_account_is_named(tmp_path: Path, immich: FakeImmich) -> None:
    immich.found = {"dog": [text(700)]}
    with pytest.raises(words.Unavailable, match="same account"):
        words.word_hits(tmp_path, **library(), search=immich.search(), words=LIST)


# --- which word fits -------------------------------------------------------------------------------------------------


def test_the_precise_word_wins_and_chance_names_nothing() -> None:
    # 1: ten dogs, 2: ten cats, 3: eighty other photos, and five lonely dogs without a constellation.
    label = np.array([1] * 10 + [2] * 10 + [3] * 80 + [-1] * 5)
    dog = np.array([100, 101, 102, 0, 1, 2, 3, 4, 5, 6, 7, 30, 31, 8, 9])
    animal = np.array([0, 10, 1, 11, 2, 12, 3, 13, 4, 14, 5, 15])
    anything = np.random.default_rng(3).permutation(100)
    fits = words.best_words([animal, dog, anything], label, [1, 2, 3], ("animal", "dog", "anything"))
    assert [w for _, w in fits[1]] == ["dog", "animal"]
    assert fits[1][0][0] == pytest.approx(0.8)  # the lonely dogs do not count against it
    assert [w for _, w in fits[2]] == ["animal"]
    assert fits[3] == []  # 80 % of the photos hold 80 % of any word's


def test_a_few_photos_left_of_an_answer_name_nothing() -> None:
    """Most of what Immich finds can be off the map: a partner's photos, or those that "Sources" leaves out."""
    label = np.array([1] * 40 + [2] * 60 + [3] * 4 + [-1] * 10)
    left = np.array([0, 104, 1, 105])  # two photos of 1, and two without a constellation
    enough = np.arange(10)
    small = np.array([100, 101, 102, 103])  # all that 3 has
    fits = words.best_words([left, enough, small], label, [1, 2, 3], ("left", "enough", "small"))
    assert {c: [w for _, w in found] for c, found in fits.items()} == {1: ["enough"], 2: [], 3: ["small"]}


def test_the_word_list_is_fit_to_be_sent() -> None:
    assert 200 <= len(WORDS) <= 500 and len({w.casefold() for w in WORDS}) == len(WORDS)
    assert all(re.fullmatch(r"[A-Za-z][A-Za-z' ]*", w) for w in WORDS)
    # The search always answers, so these would one day land on somebody's family (wordlist.py).
    assert not {"monkey", "ape", "gorilla", "chimpanzee", "pig", "funeral", "hospital", "prison"} & set(WORDS)


# --- facts -----------------------------------------------------------------------------------------------------------


def days(*when: str) -> np.ndarray:
    return np.array([(date.fromisoformat(d) - date(1970, 1, 1)).days for d in when], np.int32)


def make_table(when: np.ndarray, *, city: list[int] | None = None, people: list[list[int]] | None = None,
               lat: float = np.nan) -> PointTable:  # fmt: skip
    """The columns facts read: cities 0 "Porto" and 1 "Lisbon" (country 0), people 0 "Ada", 1 unnamed, 2 "Bo"."""
    n = when.size
    of = people or [[] for _ in range(n)]
    place = np.array(city if city is not None else [NONE] * n, np.uint16)
    return SimpleNamespace(  # type: ignore[return-value]
        date=when,
        lat=np.full(n, lat, np.float32),
        city=place,
        country=np.where(place == NONE, NONE, 0).astype(np.uint16),
        cities=[{"key": "ci:0", "name": "Porto"}, {"key": "ci:1", "name": "Lisbon"}],
        countries=[{"key": "co:0", "name": "Exampleland"}],
        people=[{"key": "p:0", "name": "Ada"}, {"key": "p:1", "name": None}, {"key": "p:2", "name": "Bo"}],
        people_offsets=np.cumsum([0, *map(len, of)]),
        people_indices=np.array([p for ps in of for p in ps], np.int64),
    )


def fact(table: PointTable) -> str | None:
    return names.fact_names(table, np.ones(table.date.size, int), [1], set()).get(1)


@pytest.mark.parametrize(
    ("when", "lat", "want"),
    [
        (("2019-06-02",), 51.0, "June 2019"),
        (("2019-06-02", "2019-06-30"), 51.0, "June 2019"),
        (("2019-06-02", "2019-08-30"), 51.0, "summer 2019"),
        (("2019-06-02", "2019-08-30"), -34.0, "winter 2019"),
        (("2019-06-02", "2019-08-30"), 5.0, "2019"),
        (("2019-06-02", "2019-08-30"), np.nan, "2019"),
        (("2018-12-02", "2019-02-20"), 51.0, "winter 2018–2019"),
        (("2018-12-02", "2019-02-20"), -34.0, "summer 2018–2019"),
        (("2019-01-02", "2019-12-20"), 51.0, "2019"),
        (("2016-03-02", "2019-06-20"), 51.0, "2016–2019"),
        (("1969-07-20", "1969-07-21"), np.nan, "July 1969"),
    ],
)
def test_the_period(when: tuple[str, ...], lat: float, want: str) -> None:
    assert fact(make_table(np.sort(days(*when)), lat=lat)) == want


def test_one_wrong_date_does_not_make_a_period() -> None:
    when = np.sort(days("1980-01-01", *["2019-07-04"] * 18, "2024-01-01"))
    assert fact(make_table(when)) == "July 2019"


def test_a_date_outside_the_calendar_is_no_error() -> None:
    assert fact(make_table(np.array([-(10**7), 10**7], np.int32), lat=51.0)) == "1–9999"


def test_the_main_person_and_place_and_nobody_without_a_name() -> None:
    when = days(*["2019-07-04"] * 4)
    assert fact(make_table(when, city=[0, 0, 0, 1], lat=51.0)) == "Porto, July 2019"
    assert fact(make_table(when, city=[0, 0, 1, NONE])) == "Porto, July 2019"  # exactly half counts
    # No city has half of the photos, but the country has.
    assert fact(make_table(days(*["2019-07-04"] * 5), city=[0, 0, 1, 1, NONE])) == "Exampleland, July 2019"
    assert fact(make_table(when, city=[0, NONE, NONE, NONE])) == "July 2019"
    # The unnamed person 1 is on every photo.
    assert fact(make_table(when, people=[[1, 0], [1, 0], [1], [1, 2]])) == "Ada, July 2019"
    assert fact(make_table(when, people=[[1], [1], [1], [1, 2]])) == "July 2019"


def test_the_same_facts_are_numbered_but_a_bare_period_is_not() -> None:
    label = np.repeat([1, 2, 3], [4, 3, 2])
    when = days(*["2019-07-04"] * 9)
    taken: set[str] = set()
    porto = names.fact_names(make_table(when, city=[0] * 9), label, [1, 2, 3], taken)
    assert porto == {1: "Porto, July 2019", 2: "Porto, July 2019 (2)", 3: "Porto, July 2019 (3)"}
    assert names.fact_names(make_table(when), label, [1, 2, 3], set()) == {1: "July 2019"}


# --- no two the same -------------------------------------------------------------------------------------------------


def test_a_second_beach_gets_something_of_its_own() -> None:
    label = np.repeat([1, 2, 3, 4, 5], 2)
    long = ("2015-01-01", "2020-01-01")
    when = days("2019-07-04", "2019-07-05", "2021-02-01", "2021-11-01", *long * 3)
    table = make_table(when, city=[NONE] * 4 + [1, 1] + [NONE] * 4)
    fits = {
        1: [(0.9, "beach")],
        2: [(0.8, "beach")],
        3: [(0.7, "beach")],
        4: [(0.6, "beach"), (0.59, "sandy beach"), (0.58, "kite"), (0.1, "dog")],
        5: [(0.5, "beach"), (0.1, "dog")],
        6: [],
    }
    taken = {"kite"}
    got = names.word_names(table, label, fits, taken)
    assert got == {1: "Beach", 2: "Beach, 2021", 3: "Beach, Lisbon", 4: "Beach & Kite", 5: "Beach, 2015–2020"}
    assert taken == {"kite"} | {n.casefold() for n in got.values()}
    # The user has a "Beach" already, and every other way is taken too.
    full = {n.casefold() for n in got.values()}
    assert names.word_names(table, label, {5: fits[5]}, full) == {5: "Beach, 2015–2020 (2)"}


# --- which method wins -----------------------------------------------------------------------------------------------


def test_enough_captions() -> None:
    label = np.repeat([1, 2, 3], 10)
    some = ["a dog"] * 3 + [None] * 7 + ["a dog"] * 2 + [None] * 8 + ["OLYMPUS DIGITAL CAMERA"] * 9 + ["a cat"]
    assert names.enough_captions(some, label) == {1}
    # Half of the library has one: captions are what names it, everywhere, as it always was.
    most = ["a dog"] * 15 + [None] * 14 + ["a cat"]
    assert names.enough_captions(most, label) == {1, 2, 3}


class World:
    """:func:`pipeline._names` on the synthetic extract, with its clusters as constellations and no fit."""

    def __init__(self, extract, data: Path, immich: FakeImmich | None, *, captions: bool) -> None:
        if not captions:
            extract.caption = [None] * extract.n
        self.extract, self.table = extract, build_point_table(extract)
        cluster = extract.cluster[self.table.embedding_rows]
        self.label = np.where(cluster >= 0, cluster + 1, -1)
        self.config = cli.Config(
            data=data,
            overrides=data / "overrides.toml",
            immich_url=immich.url if immich else None,
            immich_api_key=KEY if immich else None,
        )
        self.carried: dict[int, str | None] = {}
        self.ids = sorted(int(c) for c in np.unique(self.label) if c > 0)
        if immich:  # word i finds constellation i + 1
            for i, word in enumerate(LIST):
                rows = np.flatnonzero(self.label == i + 1)
                immich.found[word] = [str(uuid.UUID(bytes=self.table.ids[r].tobytes())) for r in rows]

    def names(self) -> dict[int, tuple[str | None, str | None]]:
        """One build: the final names with their method, and what the next build finds saved."""
        placement = SimpleNamespace(
            constellation=self.label,
            names=dict(self.carried),
            predecessors={},
            need_names=[c for c in self.ids if c not in self.carried],
        )
        fresh, named, how = pipeline._names(self.config, self.extract, self.table, placement, lambda: "free")
        assert set(placement.need_names) <= set(fresh)
        self.carried |= fresh
        how.save(self.config.data)
        return {c: (n.name, how.of(c)) for c, n in named.items()}


@pytest.fixture(autouse=True)
def few_words(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(words.word_hits, "__defaults__", (LIST,))
    monkeypatch.setattr(words.best_words, "__defaults__", (LIST,))
    monkeypatch.setattr(words, "FIRST_PAUSE_S", 0.01)
    for name in ("STARLIGHTBOX_IMMICH_URL", "STARLIGHTBOX_IMMICH_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("with_key", [False, True])
def test_a_library_with_captions_keeps_its_names_and_sends_nothing(
    tmp_path: Path, immich: FakeImmich, extract_2000, with_key: bool
) -> None:
    """An installation with captions: the same names as ever, and not one request, also with a key."""
    world = World(extract_2000, tmp_path, immich if with_key else None, captions=True)
    before = names.name_constellations(world.table.captions, world.label, world.ids)
    assert all(before.values()) and len(before) == 8
    assert world.names() == {c: (n, "captions") for c, n in before.items()}
    assert world.names() == {c: (n, "captions") for c, n in before.items()}
    assert immich.requests == []


def test_words_then_facts_and_the_users_name_on_top(tmp_path: Path, immich: FakeImmich, extract_2000) -> None:
    world = World(extract_2000, tmp_path, immich, captions=False)
    (tmp_path / "overrides.toml").write_text('["k:1"]\nname = "Our Coast"\n\n["k:6"]\nname = "Dog"\n')
    got = world.names()
    assert got[1] == ("Our Coast", "words") and world.carried[1] == "Beach"
    assert got[2][1] == "words" and got[2][0].startswith("Dog, ")  # the user has a "Dog"
    assert got[3] == ("Snowy Mountain", "words")
    assert {got[c][1] for c in (5, 7, 8)} <= {"facts", None}
    final = [n for n, _ in got.values() if n]
    assert len(final) == len(set(final))
    assert len(immich.requests) == len(LIST)
    assert world.names() == got and len(immich.requests) == len(LIST)  # nothing left to name


def test_without_a_key_there_are_facts_and_no_request(tmp_path: Path, immich: FakeImmich, extract_2000) -> None:
    world = World(extract_2000, tmp_path, None, captions=False)
    got = world.names()
    assert {how for _, how in got.values()} <= {"facts", None}
    assert sum(name is not None for name, _ in got.values()) >= 2  # its clusters lie in many years and places
    assert all(name is None or re.search(r"\d{4}$", name) for name, _ in got.values())
    assert immich.requests == []


def test_a_refused_key_gives_facts_until_it_works(
    tmp_path: Path, immich: FakeImmich, extract_2000, caplog: pytest.LogCaptureFixture
) -> None:
    world = World(extract_2000, tmp_path, immich, captions=False)
    immich.trouble = lambda n: (403, JSON, b"{}")
    first = world.names()
    assert {how for _, how in first.values()} <= {"facts", None}
    said = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(said) == 1 and "asset.read" in said[0] and "facts instead" in said[0]
    assert len(immich.requests) == 1

    assert world.names() == first  # still refused: the names stay as they are
    # No key at all for one build does not forget it either.
    config, world.config = world.config, cli.Config(data=tmp_path)
    assert world.names() == first
    world.config = config
    immich.trouble = lambda n: None
    second = world.names()
    assert [second[c][0] for c in (1, 2, 3, 4)] == ["Beach", "Dog", "Snowy Mountain", "Animal"]
    assert {c: second[c] for c in (5, 6, 7, 8)} == {c: first[c] for c in (5, 6, 7, 8)}
    asked = len(immich.requests)
    assert world.names() == second and len(immich.requests) == asked


@pytest.mark.parametrize("part", ["words.word_hits", "words.best_words", "names.word_names"])
def test_an_unexpected_error_costs_the_words_and_not_the_map(
    tmp_path: Path,
    immich: FakeImmich,
    extract_2000,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    part: str,
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("a text that may hold anything")

    monkeypatch.setattr(f"constellation_builder.{part}", broken)
    got = World(extract_2000, tmp_path, immich, captions=False).names()
    assert {how for _, how in got.values()} <= {"facts", None}
    assert "(RuntimeError)" in caplog.text and "may hold anything" not in caplog.text

    monkeypatch.setattr(names, "fact_names", broken)
    assert set(World(extract_2000, tmp_path / "2", None, captions=False).names().values()) == {(None, None)}


def test_a_key_next_to_a_mount_still_asks_for_words() -> None:
    env = {
        "STARLIGHTBOX_IMMICH_URL": "http://immich:2283",
        "STARLIGHTBOX_IMMICH_API_KEY": KEY,
        "STARLIGHTBOX_THUMBS": "/data/thumbs",
    }
    assert words.server(None, None, env) == ("http://immich:2283", KEY)
    assert words.server("http://other", "k", {}) == ("http://other", "k")
    assert words.server(None, None, {}) is None
    assert words.server(None, None, {"STARLIGHTBOX_IMMICH_URL": "http://immich:2283"}) is None


def test_how_a_name_was_found_follows_its_new_id(tmp_path: Path) -> None:
    how = words.Methods({3: "facts", 4: "words", 5: "captions"}, unasked={3, 9})
    how.save(tmp_path)
    back = words.Methods.load(tmp_path)
    assert back == how
    assert back.follow([4, 11, 12], {11: (8, 3), 12: (7,)}) == words.Methods({4: "words", 11: "facts"}, {11})
    file = tmp_path / "state" / words.METHODS_FILE
    assert file.stat().st_mode & 0o777 == 0o600
    for damaged in ("[]", "", '{"format": 1', '{"format": 1, "methods": {}, "unasked": [1e999]}', "[" * 100_000):
        file.write_text(damaged)
        assert words.Methods.load(tmp_path) == words.Methods()
    file.unlink()
    assert words.Methods.load(tmp_path) == words.Methods()

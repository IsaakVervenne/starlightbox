"""The source rules: the rules file (format, checks, atomic write, history) and the SQL they become in
``immich.py``. Every path, id and name below is made up."""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from constellation_core import immich, sources
from constellation_core.sources import Period, Rules

ALBUM = "00000000-0000-4000-8000-0000000000c1"
PERSON = "p:00000000-0000-4000-8000-00000000ffff:00000000-0000-4000-8000-0000000000b1"
FOLDER = "/library/Synthetic trip"

FULL = {
    "folders": [FOLDER, "/external/old/"],
    "albums": [ALBUM],
    "people": [PERSON],
    "periods": [{"from": "2010-01-01", "to": "2010-12-31"}],
    "types": ["video", "screenshot"],
}


def doc(exclude: Any = None, **changes: Any) -> bytes:
    body = {
        "format": 1,
        "revision": 3,
        "savedAt": "2026-12-20T10:00:00Z",
        "exclude": FULL if exclude is None else exclude,
    }
    body.update(changes)
    return json.dumps(body).encode()


# --------------------------------------------------------------------------------------------------------------------
# The file
# --------------------------------------------------------------------------------------------------------------------


def test_a_good_file_reads_back_sorted_and_normalised() -> None:
    loaded = sources.parse_file(doc())
    assert loaded.state == "ok" and loaded.revision == 3 and loaded.problem is None
    r = loaded.rules
    assert r.folders == ("/external/old", FOLDER)  # sorted, trailing slash gone
    assert r.albums == (ALBUM,) and r.people == (PERSON,)
    assert r.periods == (Period(dt.date(2010, 1, 1), dt.date(2010, 12, 31)),)
    assert r.types == ("screenshot", "video")
    assert r.counts() == {"folders": 2, "albums": 1, "people": 1, "periods": 1, "types": 2}
    assert sources.check_rules(r.to_json()) == r


def test_an_empty_object_is_no_rules() -> None:
    assert sources.check_rules({}) == sources.NO_RULES and sources.NO_RULES.empty


def test_the_digest_follows_the_rules_not_their_order() -> None:
    a = sources.check_rules(FULL)
    b = sources.check_rules({k: list(reversed(v)) for k, v in FULL.items()})
    assert a.digest() == b.digest()
    assert a.digest() != sources.check_rules({**FULL, "types": ["video"]}).digest()


CORRUPT = {
    "not JSON": b"{nope",
    "not UTF-8": b'{"format": 1, "x": "\xff"}',
    "not an object": b"[1, 2]",
    "another format": doc(format=2),
    "no revision": doc(revision=None),
    "revision 0": doc(revision=0),
    "revision as text": doc(revision="3"),
    "savedAt not text": doc(savedAt=7),
    "no exclude": doc(exclude=[]),
    "unknown kind": doc(exclude={"tags": ["x"]}),
    "folders not a list": doc(exclude={"folders": FOLDER}),
    "relative folder": doc(exclude={"folders": ["library/x"]}),
    "folder with a newline": doc(exclude={"folders": ["/library/x\ny"]}),
    "folder with //": doc(exclude={"folders": ["/library//x"]}),
    "root only": doc(exclude={"folders": ["/"]}),
    "album not a UUID": doc(exclude={"albums": ["Holiday"]}),
    "album in upper case": doc(exclude={"albums": [ALBUM.upper()]}),
    "person without p:": doc(exclude={"people": [PERSON[2:]]}),
    "period from after to": doc(exclude={"periods": [{"from": "2011-01-01", "to": "2010-01-01"}]}),
    "period not a date": doc(exclude={"periods": [{"from": "2010-02-30", "to": "2010-03-01"}]}),
    "period extra field": doc(exclude={"periods": [{"from": "2010-01-01", "to": "2010-01-02", "x": 1}]}),
    "unknown type": doc(exclude={"types": ["audio"]}),
    "too many": doc(exclude={"people": [PERSON] * (sources.MAX_ENTRIES + 1)}),
    "too big": b" " * (sources.MAX_BYTES + 1),
}


@pytest.mark.parametrize("case", CORRUPT)
def test_a_corrupt_file_has_no_rules_and_says_so(case: str) -> None:
    loaded = sources.parse_file(CORRUPT[case])
    assert loaded.state == "corrupt" and loaded.rules == sources.NO_RULES and loaded.problem


def with_history(path: Path, revisions: int = 3) -> None:
    for revision in range(1, revisions + 1):
        sources.write_rules(path, Rules(folders=(f"/library/{revision}",)), revision)


@pytest.mark.parametrize("damage", [b"{nope", None, "folder"])
def test_the_newest_good_copy_counts_for_a_damaged_file(tmp_path: Path, damage: Any, caplog: Any) -> None:
    path = tmp_path / "sources.json"
    with_history(path)
    (tmp_path / "history" / "sources-3.json").write_bytes(b"")
    path.unlink()
    if damage == "folder":
        path.mkdir()
    elif damage is not None:
        path.write_bytes(damage)
    loaded = sources.read_rules(path)
    assert (loaded.state, loaded.revision, loaded.rules.folders) == ("restored", 2, ("/library/2",))
    assert "the copy of revision 2 counts" in caplog.text and "/library" not in caplog.text


def test_without_a_good_copy_nobody_knows_the_rules(tmp_path: Path, caplog: Any) -> None:
    path = tmp_path / "sources.json"
    with_history(path)
    for copy in (tmp_path / "history").iterdir():
        copy.write_bytes(b"{")
    path.write_bytes(b"{")
    assert sources.read_rules(path).state == "corrupt"
    path.unlink()
    loaded = sources.read_rules(path)
    assert loaded.state == "corrupt" and loaded.rules == sources.NO_RULES
    assert "no new map" in caplog.text
    for copy in (tmp_path / "history").iterdir():
        copy.unlink()
    assert sources.read_rules(path).state == "missing"  # an empty folder is no history


def test_a_history_that_cannot_be_read_is_damage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(_: Path) -> Any:
        raise PermissionError("no")

    monkeypatch.setattr(Path, "iterdir", refused)
    assert sources.read_rules(tmp_path / "sources.json").state == "corrupt"
    assert sources.any_rules(tmp_path / "sources.json")


def test_a_damaged_file_is_logged_once_and_a_save_repairs_it(tmp_path: Path, caplog: Any) -> None:
    path = tmp_path / "sources.json"
    with_history(path)
    file = sources.RulesFile(path)
    assert file.read().state == "ok"
    path.write_bytes(b"{")
    for _ in range(3):
        assert file.read().state == "restored"
    assert len(caplog.records) == 1
    assert file.write(Rules()).revision == 4 and file.read().state == "ok"


MINE, THEIRS = "a" * 64, "b" * 64


def copies(path: Path) -> list[str]:
    return sorted(p.name for p in (path.parent / "history").glob("*"))


def test_each_account_gets_its_own_rules_back(tmp_path: Path) -> None:
    path = tmp_path / "sources.json"
    assert sources.rules_owner(path) is None and not sources.any_rules(path)
    with_history(path)
    sources.write_owner(path, MINE)
    assert sources.any_rules(path) and sources.rules_owner(path) == MINE
    for turn in range(3):  # there and back, again and again
        sources.set_aside(path, MINE)
        sources.write_owner(path, THEIRS)
        assert not sources.any_rules(path) and sources.read_aside(path, MINE).revision == 3
        assert sources.bring_back(path, THEIRS) is (turn > 0)
        assert sources.read_rules(path).state == ("ok" if turn else "missing")
        sources.write_rules(path, Rules(types=("video",)), 1)
        sources.set_aside(path, THEIRS)
        sources.write_owner(path, MINE)
        assert sources.bring_back(path, MINE) and not sources.bring_back(path, MINE)
        back = sources.read_rules(path)
        assert (back.state, back.revision, back.rules.folders) == ("ok", 3, ("/library/3",))
        assert copies(path) == ["sources-1.json", "sources-2.json", "sources-3.json"]
    assert [p.name for p in (tmp_path / "other-accounts").iterdir() if sources.any_rules(p / path.name)] == [THEIRS]
    (tmp_path / sources.OWNER_FILE).write_text("broken")
    assert sources.rules_owner(path) is None


@pytest.mark.parametrize("step", range(4))
@pytest.mark.parametrize("move", ["away", "back"])
def test_a_move_that_stops_halfway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, move: str, step: int) -> None:
    path = tmp_path / "sources.json"
    with_history(path)
    sources.write_owner(path, MINE)
    if move == "back":
        sources.set_aside(path, MINE)
    renames, replace = [], Path.replace  # four steps: the file and its three copies

    def stops(source: Path, target: Path) -> Path:
        if len(renames) == step:
            raise OSError("power")
        renames.append(source)
        return replace(source, target)

    with monkeypatch.context() as m, pytest.raises(OSError, match="power"):
        m.setattr(Path, "replace", stops)
        (sources.set_aside if move == "away" else sources.bring_back)(path, MINE)
    # Never "nothing is left out", and never the rules of an older copy.
    halfway = sources.read_rules(path)
    assert halfway.state == ("ok" if (move, step) == ("away", 0) else "corrupt")
    # The account is still here, or here again: everything comes back.
    sources.bring_back(path, MINE)
    assert (sources.read_rules(path).state, sources.read_rules(path).revision) == ("ok", 3)
    assert copies(path) == ["sources-1.json", "sources-2.json", "sources-3.json"]
    assert not sources.any_rules(tmp_path / "other-accounts" / MINE / path.name)


def test_rules_that_leave_while_they_are_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The builder reads without a lock: the API can put everything away between two of its looks."""
    path, read_file = tmp_path / "sources.json", sources._read_file
    with_history(path)
    sources.write_owner(path, MINE)

    def first_the_api(file: Path) -> sources.Loaded:
        if file == path and path.exists():
            sources.set_aside(path, MINE)
        return read_file(file)

    monkeypatch.setattr(sources, "_read_file", first_the_api)
    assert sources.read_rules(path).state == "corrupt"


def test_a_move_is_on_disk_before_the_next_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Else a power cut can leave the history of one account here under the mark of the next one."""
    path, synced = tmp_path / "sources.json", []
    with_history(path)
    monkeypatch.setattr(sources, "_sync", lambda folder: synced.append((folder, sources.any_rules(path))))
    sources.set_aside(path, MINE)
    aside = tmp_path / "other-accounts" / MINE
    for folder in (tmp_path, tmp_path / "history", aside, aside / "history"):
        assert (folder, False) in synced  # after everything moved


def test_the_builder_can_read_what_waits_whatever_the_umask(tmp_path: Path) -> None:
    """It is root without capabilities in the set-up with two images: no more than any other user."""
    path = tmp_path / "sources.json"
    with_history(path)
    old = os.umask(0o077)
    try:
        sources.set_aside(path, MINE)
    finally:
        os.umask(old)
    aside = tmp_path / "other-accounts"
    for folder in (aside, aside / MINE, aside / MINE / "history"):
        assert folder.stat().st_mode & 0o777 == 0o755


def test_a_missing_file_is_missing(tmp_path: Path) -> None:
    assert sources.read_rules(tmp_path / "sources.json") == sources.Loaded("missing")


def test_a_folder_or_a_link_is_not_a_rules_file(tmp_path: Path) -> None:
    (tmp_path / "dir").mkdir()
    assert sources.read_rules(tmp_path / "dir").state == "corrupt"
    (tmp_path / "real.json").write_bytes(doc())
    (tmp_path / "link.json").symlink_to(tmp_path / "real.json")
    assert sources.read_rules(tmp_path / "link.json").state == "corrupt"


def test_the_corrupt_log_line_names_the_field_never_a_value(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    path = tmp_path / "sources.json"
    path.write_bytes(doc(exclude={**FULL, "folders": ["Synthetic relative folder"]}))
    assert sources.read_rules(path).state == "corrupt"
    assert "folders" in caplog.text and "no new map" in caplog.text
    for value in ("Synthetic", ALBUM, PERSON, "2010"):
        assert value not in caplog.text


def test_write_then_read_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "sources.json"
    rules = sources.check_rules(FULL)
    at = dt.datetime(2026, 12, 20, 10, 0, tzinfo=dt.UTC)
    saved = sources.write_rules(path, rules, 1, now=at)
    assert saved == sources.Loaded("ok", rules, 1, "2026-12-20T10:00:00Z")
    assert sources.read_rules(path) == saved
    # Nothing but the file and its history copy: the temporary file is gone.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["history", "sources.json"]
    # The builder reads it as root without capabilities, and the API (uid 10001) wrote it: world-readable.
    assert path.stat().st_mode & 0o777 == 0o644
    assert (tmp_path / "history" / "sources-1.json").stat().st_mode & 0o777 == 0o644


def test_the_history_keeps_the_last_five(tmp_path: Path) -> None:
    store = sources.RulesFile(tmp_path / "sources.json")
    for i in range(8):
        saved = store.write(Rules(types=("video",) if i % 2 else ()))
        assert saved.revision == i + 1
    names = sorted(p.name for p in (tmp_path / "history").iterdir())
    assert names == [f"sources-{r}.json" for r in sorted(range(4, 9), key=str)]
    assert store.read().revision == 8
    for name in names:
        assert sources.parse_file((tmp_path / "history" / name).read_bytes()).state == "ok"


def test_after_a_corrupt_file_the_revision_still_goes_up(tmp_path: Path) -> None:
    store = sources.RulesFile(tmp_path / "sources.json")
    store.write(Rules())
    store.write(Rules())
    (tmp_path / "sources.json").write_bytes(b"broken")
    assert store.read().state == "restored"
    assert store.write(Rules(types=("video",))).revision == 3


def test_a_failed_write_keeps_the_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "sources.json"
    sources.write_rules(path, Rules(types=("video",)), 1)
    before = path.read_bytes()

    def broken(fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(sources.os, "fsync", broken)
    with pytest.raises(OSError):
        sources.write_rules(path, Rules(), 2)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_the_reader_sees_a_new_save(tmp_path: Path) -> None:
    store = sources.RulesFile(tmp_path / "sources.json")
    assert store.read().state == "missing"
    other = sources.RulesFile(tmp_path / "sources.json")
    other.write(Rules(types=("video",)))
    assert store.read().rules.types == ("video",)


# --------------------------------------------------------------------------------------------------------------------
# The SQL of the rules (immich.py)
# --------------------------------------------------------------------------------------------------------------------


def norm(sql: str) -> str:
    return " ".join(sql.split())


ACCESS = immich.AlbumAccess("albumsId", "assetsId")


OWNER = UUID("00000000-0000-4000-8000-00000000aaaa")


def test_no_rules_change_no_query() -> None:
    assert immich.NO_EXCLUSION.clause == "" and immich.NO_EXCLUSION.query_params(OWNER) == {"owner": OWNER}
    assert immich.assets_sql() == immich.ASSETS_SQL
    assert immich.faces_sql(immich.NO_EXCLUSION) == immich.FACES_SQL
    assert immich.waiting_sql() == immich.WAITING_SQL
    assert immich.excluded_ids(object(), OWNER, immich.NO_EXCLUSION) == []


KIND_CLAUSES = {
    "folders": (
        Rules(folders=(FOLDER,)),
        "EXISTS (SELECT 1 FROM unnest(%(src_folders)s::text[]) AS src_d(prefix) "
        'WHERE starts_with(a."originalPath", src_d.prefix))',
        {"src_folders": [FOLDER + "/"]},
    ),
    "albums": (
        Rules(albums=(ALBUM,)),
        'EXISTS (SELECT 1 FROM album_asset src_aa JOIN album src_al ON src_al.id = src_aa."albumsId" '
        'WHERE src_aa."assetsId" = a.id AND src_al."deletedAt" IS NULL AND src_al.id = ANY(%(src_albums)s::uuid[]))',
        {"src_albums": [ALBUM]},
    ),
    "people": (
        Rules(people=(PERSON,)),
        'EXISTS (SELECT 1 FROM asset_face src_f WHERE src_f."assetId" = a.id AND src_f."isVisible" '
        "AND src_f.\"deletedAt\" IS NULL AND ('p:' || src_f.\"ownerId\"::text || ':' || "
        'src_f."personGroupId"::text) = ANY(%(src_people)s::text[]))',
        {"src_people": [PERSON]},
    ),
    "periods": (
        Rules(periods=(Period(dt.date(2010, 1, 1), dt.date(2010, 12, 31)),)),
        "EXISTS (SELECT 1 FROM unnest(%(src_from)s::date[], %(src_to)s::date[]) AS src_p(first_day, last_day) "
        'WHERE (coalesce(a."localDateTime", a."fileCreatedAt") AT TIME ZONE \'UTC\')::date '
        "BETWEEN src_p.first_day AND src_p.last_day)",
        {"src_from": [dt.date(2010, 1, 1)], "src_to": [dt.date(2010, 12, 31)]},
    ),
    "video": (Rules(types=("video",)), "a.type = 'VIDEO'", {}),
    "screenshot": (
        Rules(types=("screenshot",)),
        '(strpos(lower(a."originalFileName"), \'screenshot\') > 0 OR strpos(lower(a."originalFileName"), '
        "'screen shot') > 0 OR strpos(lower(a.\"originalFileName\"), 'schermafbeelding') > 0 OR "
        "strpos(lower(a.\"originalFileName\"), 'schermopname') > 0)",
        {},
    ),
}


@pytest.mark.parametrize("kind", KIND_CLAUSES)
def test_each_kind_becomes_its_clause_with_values_in_parameters(kind: str) -> None:
    rules, clause, params = KIND_CLAUSES[kind]
    ex = immich.rules_exclusion(rules, ACCESS)
    assert norm(ex.match) == clause
    assert dict(ex.params) == params
    for value in (FOLDER, ALBUM, PERSON, "2010"):
        assert value not in ex.match
    for sql in (
        immich.assets_sql(ex),
        immich.embeddings_sql(ex),
        immich.faces_sql(ex),
        immich.waiting_sql(ex),
    ):
        immich.check_statement(sql)
        assert f"AND NOT ({clause})" in norm(sql)
    immich.check_statement(immich.excluded_ids_sql(ex))
    assert norm(immich.excluded_ids_sql(ex)).endswith(f"AND ({clause})")


def test_the_kinds_are_joined_with_or() -> None:
    ex = immich.rules_exclusion(sources.check_rules(FULL), ACCESS)
    assert norm(ex.match).count(" OR ") == 3 + 5  # 5 between the 6 parts, 3 inside the screenshot test
    assert set(ex.params) == {"src_folders", "src_albums", "src_people", "src_from", "src_to"}


def test_album_rules_need_album_access() -> None:
    ex = immich.rules_exclusion(Rules(albums=(ALBUM,), types=("video",)), None)
    assert ex.albums_dropped == 1 and "album" not in ex.match and "src_albums" not in ex.params


def test_the_other_album_column_names_are_used() -> None:
    ex = immich.rules_exclusion(Rules(albums=(ALBUM,)), immich.AlbumAccess("albumId", "assetId"))
    assert 'src_aa."albumId"' in ex.match and 'src_aa."assetId" = a.id' in ex.match


class CatalogueCursor:
    """Answers the album check from a grant table and a column list."""

    def __init__(self, grants: dict[str, tuple[Any, ...]], columns: list[tuple[str, str]]) -> None:
        self.grants, self.columns = grants, columns
        self.statements: list[str] = []
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, query: str, params: Any = None) -> None:
        self.statements.append(query)
        if query == immich.GRANTS_SQL:
            self._rows = [self.grants.get(params[0].removeprefix("public."), (False, None, None, None, None, None))]
        elif query == immich.ALBUM_COLUMNS_SQL:
            assert tuple(params) == immich.ALBUM_TABLES
            self._rows = list(self.columns)
        else:
            raise AssertionError("unexpected statement")

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows.pop(0) if self._rows else None

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        out, self._rows = self._rows[:size], self._rows[size:]
        return out


READABLE = (True, True, False, False, False, False)
ALBUM_COLS = [("album", c) for c in immich.ALBUM_COLUMNS]


@pytest.mark.parametrize(
    ("grants", "columns", "want"),
    [
        (
            {"album": READABLE, "album_asset": READABLE},
            [*ALBUM_COLS, ("album_asset", "albumsId"), ("album_asset", "assetsId")],
            ACCESS,
        ),
        (
            {"album": READABLE, "album_asset": READABLE},
            [*ALBUM_COLS, ("album_asset", "albumId"), ("album_asset", "assetId")],
            immich.AlbumAccess("albumId", "assetId"),
        ),
        ({"album": READABLE}, ALBUM_COLS, None),
        ({"album": READABLE, "album_asset": (True, False, False, False, False, False)}, ALBUM_COLS, None),
        ({"album": READABLE, "album_asset": READABLE}, [*ALBUM_COLS, ("album_asset", "assetsId")], None),
        (
            {"album": READABLE, "album_asset": READABLE},
            [("album", "id"), ("album_asset", "albumsId"), ("album_asset", "assetsId")],
            None,
        ),
    ],
)
def test_album_access_reads_only_the_catalogue(grants: Any, columns: Any, want: Any) -> None:
    cur = CatalogueCursor(grants, columns)
    assert immich.album_access(cur) == want
    for sql in cur.statements:
        immich.check_statement(sql)
        assert not re.search(r"\bFROM\s+album", sql)


@pytest.mark.parametrize(
    "sql",
    [
        immich.FOLDERS_SQL,
        immich.PEOPLE_COUNTS_SQL,
        immich.SUMMARY_SQL,
        immich.albums_sql(ACCESS),
        immich.ALBUM_COLUMNS_SQL,
    ],
)
def test_the_choice_queries_are_read_only_and_count_stars(sql: str) -> None:
    immich.check_statement(sql)
    if sql != immich.ALBUM_COLUMNS_SQL:
        assert norm(immich.VISIBLE_ASSETS) in norm(sql)


def test_the_folder_of_a_path_is_everything_before_the_last_slash() -> None:
    assert (
        """left(a."originalPath", length(a."originalPath") - strpos(reverse(a."originalPath"), '/')) AS folder"""
        in immich.FOLDERS_SQL
    )


def test_people_choices_are_named_and_counted_per_asset() -> None:
    sql = norm(immich.PEOPLE_COUNTS_SQL)
    assert "p.name IS NOT NULL AND btrim(p.name) <> ''" in sql and "count(DISTINCT a.id)" in sql


def test_the_rule_columns_are_in_the_schema_check() -> None:
    assert immich.REQUIRED_COLUMNS["asset"]["originalPath"] == "varchar"
    assert immich.REQUIRED_COLUMNS["asset"]["originalFileName"] == "varchar"

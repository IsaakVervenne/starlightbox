"""The one door into Immich's Postgres: the asset filter, the schema check and every query the builder and the API run.

Standard library only (``core`` declares no dependencies, so the API stays small). Every function takes a DB-API cursor
with ``%s`` or ``%(name)s`` parameters (psycopg 3 in the builder and the API) and runs its SQL through :func:`execute`,
which refuses anything but ``SELECT``, ``WITH … SELECT``, ``SHOW`` and a short list of read-only ``SET`` statements.
The role is read-only too (``default_transaction_read_only = on``); the guard here is the line in front of it.

Immich's schema is internal and changes on upgrades, so a caller runs :func:`check_schema` before anything else. Its
:class:`SchemaError` names the failed check, never a value read from the database.

**Part by part (ADR 0013).** What the app reads is in :data:`PARTS`. Without a required one there is no build. An
optional one switches off alone: :func:`check_schema` notes it for the connection, and from then on the functions here
leave it out of their statements, also when the caller knows nothing about it. Whose photo it is, and whether it is
hidden, locked, archived or trashed, is never optional.

**One account.** An Immich server can hold the photos of several people. Every query on a table of Immich is
bound to one account, the ``owner`` each function asks for, and :func:`execute` refuses a statement that is not: a new
query without the filter fails at its first run and never answers with somebody else's photos.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

# --------------------------------------------------------------------------------------------------------------------
# The read-only guard
# --------------------------------------------------------------------------------------------------------------------


class WriteRefused(ValueError):
    """A statement that is not plainly read-only. Raised before it reaches the database."""


# Comments and literals are blanked, a quoted identifier keeps its text. One pass, left to right, as Postgres lexes:
# a `'` inside `"…"` (or a `--` inside `'…'`) must not start anything.
_LEXEME = re.compile(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|" + r'"((?:[^"]|"")*)"', re.DOTALL)
# The lexing above only knows plain literals. `$$…$$`, `E'\''` and `U&"…"` would let it misread where a literal ends,
# and none of this module's SQL needs them, so a `$` or a backslash anywhere refuses the statement.
_UNLEXED = re.compile(r"[$\\]")
# Words that write, lock, run code or change the session. Checked outside string literals, so
# `has_table_privilege(r, 'INSERT')` passes. A quoted identifier keeps its text (`"set_config"(…)` is still
# set_config), and `"updateId"` passes because UPDATE must end at a word boundary. `INTO` catches
# `SELECT … INTO new_table`; `SHARE` catches `FOR SHARE` / `FOR KEY SHARE`.
_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|UPSERT|CREATE|ALTER|DROP|TRUNCATE|GRANT|REVOKE|COPY|CALL|DO|LOCK|SHARE|VACUUM|"
    r"ANALYZE|REINDEX|CLUSTER|COMMENT|REFRESH|IMPORT|EXECUTE|PREPARE|DISCARD|LISTEN|NOTIFY|INTO|NEXTVAL|SETVAL|"
    r"DBLINK\w*|LO_\w+|PG_NOTIFY|PG_ADVISORY\w*|PG_LOGICAL_\w+|QUERY_TO_\w+|CURSOR_TO_\w+|PG_TERMINATE_BACKEND|"
    r"PG_CANCEL_BACKEND|PG_RELOAD_CONF|SET_CONFIG)\b",
    re.IGNORECASE,
)
# The only SET statements allowed: ones that make the session stricter. Never `READ WRITE`, a role, another setting
# or a statement_timeout of 0 (no limit).
_ALLOWED_SET = (
    re.compile(r"SET\s+SESSION\s+CHARACTERISTICS\s+AS\s+TRANSACTION\s+[A-Z ,]+", re.IGNORECASE),
    re.compile(r"SET\s+TRANSACTION\s+[A-Z ,]+", re.IGNORECASE),
    re.compile(r"SET\s+(SESSION\s+|LOCAL\s+)?statement_timeout\s*(=|TO)\s*[1-9]\d*", re.IGNORECASE),
)


def check_statement(sql: str) -> None:
    """Raise :class:`WriteRefused` unless ``sql`` is one ``SELECT``, ``WITH … SELECT``, ``SHOW`` or allowed ``SET``."""
    if _UNLEXED.search(sql):
        raise WriteRefused("dollar quoting, an escape string or a backslash; this guard cannot read it")
    bare = _LEXEME.sub(lambda m: " " if m.group(1) is None else f" {m.group(1).replace('"', '')} ", sql).strip()
    if re.search(r"['\"]|/\*", bare):
        raise WriteRefused("an unterminated literal, identifier or comment")
    bare = bare.removesuffix(";").strip()
    if ";" in bare:
        raise WriteRefused("more than one statement")
    first = bare.split(None, 1)[0].upper() if bare else ""
    if first not in ("SELECT", "WITH", "SHOW", "SET"):
        raise WriteRefused(f"statement starts with {first or 'nothing'}, not SELECT, WITH, SHOW or SET")
    if first == "SET":
        if not any(p.fullmatch(bare) for p in _ALLOWED_SET) or re.search(r"\bWRITE\b", bare, re.IGNORECASE):
            raise WriteRefused("a SET statement other than a read-only transaction mode or statement_timeout")
        return
    if first == "WITH" and not re.search(r"\bSELECT\b", bare, re.IGNORECASE):
        raise WriteRefused("WITH without SELECT")
    hit = _FORBIDDEN.search(bare)
    if hit:
        raise WriteRefused(f"statement contains {hit.group(1).upper()}")


#: Positional (``%s``) or named (``%(name)s``) parameters, as DB-API's ``pyformat`` takes them.
Params = Sequence[Any] | Mapping[str, Any]


def execute(cursor: Any, sql: str, params: Params | None = None) -> None:
    """Run one statement after :func:`check_statement` and :func:`check_owner`. Every statement of this module goes
    through here. While Immich's stacks cannot be read, :data:`STACK_RULE` is taken out of it (:func:`parts_off`)."""
    if STACK_RULE in sql and "stacks" in parts_off(cursor):
        sql = sql.replace(STACK_RULE, "true")
    check_statement(sql)
    check_owner(sql, params)
    if params is None:
        cursor.execute(sql)
    else:
        cursor.execute(sql, params)


#: Rows per ``fetchmany``: big enough to keep round trips few, small enough to stream tens of thousands of embeddings.
BATCH = 2000


def _rows(cursor: Any, sql: str, params: Params | None = None, batch: int = BATCH) -> Iterator[tuple[Any, ...]]:
    # Executes now, not on the first next(), so statements run in the order the caller calls these functions.
    execute(cursor, sql, params)

    def fetch() -> Iterator[tuple[Any, ...]]:
        while True:
            chunk = cursor.fetchmany(batch)
            if not chunk:
                return
            yield from (tuple(r) for r in chunk)

    return fetch()


def _one(cursor: Any, sql: str, params: Params | None = None) -> tuple[Any, ...] | None:
    execute(cursor, sql, params)
    row = cursor.fetchone()
    return None if row is None else tuple(row)


# --------------------------------------------------------------------------------------------------------------------
# One account
# --------------------------------------------------------------------------------------------------------------------

#: The 7 tables the role may read.
TABLES = ("asset", "asset_exif", "asset_face", "asset_file", "person", "smart_search", "stack")
#: Album membership is outside the role's 7 tables: ``album`` and ``album_asset`` need their own grant.
ALBUM_TABLES = ("album", "album_asset")
#: Who may open which album, the owner of it included. Optional, with a grant of its own (:func:`album_counts`).
MEMBER_TABLE = "album_user"
MEMBER_COLUMNS = ("albumId", "userId")

#: The account's id in every statement: always this parameter, so a statement without a value for it cannot run.
_OWNER = "%(owner)s::uuid"

#: The accounts that have a photo, in any state: trashed, hidden and locked ones count too. The only statement that may
#: read a table of Immich without the account filter; it returns account ids and nothing about a photo.
OWNERS_SQL = 'SELECT DISTINCT own."ownerId" FROM asset own ORDER BY 1'


class OwnerMissing(ValueError):
    """A statement that could read the photos of every account. Raised before it reaches the database."""


class OwnerUnknown(RuntimeError):
    """Nobody can tell whose photos to show. The message says what to set; it never holds an id."""


# A table of Immich in a statement and its alias; a word before a dot is a column's prefix, not a table.
_TABLE = re.compile(
    rf"""(?<![\w."])"?({"|".join(sorted((*TABLES, *ALBUM_TABLES, MEMBER_TABLE), key=len, reverse=True))})\b"""
    r""""?(?!\s*\.)"""
    r"""(?:\s+(?:AS\s+)?"?(?!(?:ON|WHERE|JOIN|LEFT|RIGHT|FULL|INNER|CROSS|NATURAL|ORDER|GROUP|HAVING|LIMIT|UNION|"""
    r"""INTERSECT|EXCEPT|USING)\b)(\w+)"?)?""",
    re.IGNORECASE,
)
# The account's parameter without its brackets, which would read as a subquery.
_ACCOUNT = ":owner"
_BOUND = re.compile(rf"""(\w+)\."ownerId" = {_ACCOUNT}""")
# What ties a row to the row of another table that belongs to the same account. Never `personGroupId` alone: Immich
# groups the faces of one person over several accounts, and each account has its own `person` row for the group.
_KEY = r'(?:id|"(?:id|ownerId|assetId|assetsId|albumId|albumsId|stackId|primaryAssetId)")'
_TIE = re.compile(rf"(\w+)\.{_KEY} = (\w+)\.{_KEY}")
# Where a list of conditions starts or ends, at one depth of brackets.
_CLAUSE = re.compile(
    r"\b(SELECT|FROM|WHERE|ON|(?:NATURAL\s+)?(?:(?:INNER|CROSS|(?:LEFT|RIGHT|FULL)(?:\s+OUTER)?)\s+)?JOIN|"
    r"GROUP|ORDER|HAVING|LIMIT|OFFSET|FETCH|WINDOW|UNION|INTERSECT|EXCEPT)\b",
    re.IGNORECASE,
)


def _levels(bare: str) -> list[tuple[int, str]]:
    """The text at each depth of brackets, as ``(index of the text around it, text)``. What is in brackets inside a
    text is blank there and a text of its own, so a condition in a subquery never counts for the query around it."""
    texts: list[tuple[int, list[str]]] = [(-1, [])]
    here = 0
    for char in bare:
        if char == "(":
            texts[here][1].append(" ( ")  # a mark, so `NOT (…)` or `f(…)` does not close up to nothing
            texts.append((here, []))
            here = len(texts) - 1
        elif char == ")":
            here = max(texts[here][0], 0)
        else:
            texts[here][1].append(char)
    return [(around, "".join(text)) for around, text in texts]


def _conditions(text: str) -> Iterator[tuple[str, str | None]]:
    """Every condition a row at this depth must meet, with the alias of the joined table when it is one of a LEFT
    JOIN (those only decide what is joined) and else None. A list with an OR in it gives nothing."""
    clauses = list(_CLAUSE.finditer(text))
    joined: str | None = None
    for i, clause in enumerate(clauses):
        word = clause.group(1).upper()
        body = text[clause.end() : clauses[i + 1].start() if i + 1 < len(clauses) else len(text)]
        if word.endswith("JOIN"):
            table = _TABLE.search(body)
            outer = re.search(r"\b(LEFT|RIGHT|FULL)\b", word)
            # "" is no alias: nothing is bound by the conditions of a RIGHT or FULL JOIN.
            joined = (
                None if outer is None else (table.group(2) or table.group(1)) if table and outer[1] == "LEFT" else ""
            )
        elif word in ("WHERE", "ON") and not re.search(r"\b(OR|CASE|BETWEEN)\b", body, re.IGNORECASE):
            for condition in re.split(r"\bAND\b", body, flags=re.IGNORECASE):
                yield condition.strip(), joined if word == "ON" else None
        if word == "ON":
            joined = ""  # a second ON belongs to an earlier JOIN, and this does not look which


@lru_cache(maxsize=256)
def unbound_tables(sql: str) -> tuple[str, ...]:
    """The tables of Immich that ``sql`` reads without a tie to the one account; empty for a good statement.

    A table is bound when ``"ownerId" = %(owner)s::uuid`` on its alias is a condition of its own query, or when one
    makes it equal to a bound table on a key column. Only a condition that every row must meet counts: not one next to
    an OR, under a NOT, in the select list or in a subquery, and in a LEFT JOIN only for the joined table. A good
    statement of another shape is refused too; write it plainly.
    """
    bare = _LEXEME.sub(lambda m: " " if m.group(1) is None else m.group(0), sql)
    bare = re.sub(r'(?<!\w)"?public"?\s*\.\s*', "", bare, flags=re.IGNORECASE).replace(_OWNER, _ACCOUNT)
    levels = _levels(bare)
    # Table by (depth, alias): the same alias in two subqueries is two tables.
    tables = [
        (m.group(1).lower(), (level, m.group(2) or m.group(1)))
        for level, (_, text) in enumerate(levels)
        for m in _TABLE.finditer(text)
    ]
    known = {place for _, place in tables}

    def place_of(level: int, alias: str) -> tuple[int, str] | None:
        while level >= 0:
            if (level, alias) in known:
                return level, alias
            level = levels[level][0]
        return None

    bound: set[tuple[int, str]] = set()
    ties: list[tuple[tuple[int, str], tuple[int, str]]] = []  # (bound by, table)
    for level, (_, text) in enumerate(levels):
        for condition, only in _conditions(text):
            if m := _BOUND.fullmatch(condition):
                if only in (None, m[1]) and (level, m[1]) in known:
                    bound.add((level, m[1]))
            elif m := _TIE.fullmatch(condition):
                for by, table in ((m[1], m[2]), (m[2], m[1])):
                    source = place_of(level, by)
                    if source is not None and (level, table) in known and only in (None, table):
                        ties.append((source, (level, table)))
    while more := {table for by, table in ties if by in bound} - bound:
        bound |= more
    places = [place for _, place in tables]
    return tuple(table for table, place in tables if place not in bound or places.count(place) > 1)


def check_owner(sql: str, params: Params | None) -> None:
    """Raise :class:`OwnerMissing` when ``sql`` reads a table of Immich without the filter on one account, or when
    ``params`` names no account."""
    if sql == OWNERS_SQL:
        return
    loose = unbound_tables(sql)
    if loose:
        raise OwnerMissing(f"no filter on one account for: {', '.join(loose)}")
    if _OWNER in sql and not (isinstance(params, Mapping) and isinstance(params.get("owner"), uuid.UUID)):
        raise OwnerMissing("no account given")


def owners(cursor: Any) -> list[uuid.UUID]:
    """The accounts with a photo in this library (:data:`OWNERS_SQL`)."""
    return [row[0] if isinstance(row[0], uuid.UUID) else uuid.UUID(str(row[0])) for row in _rows(cursor, OWNERS_SQL)]


#: The setting that names the account, for the builder and the API.
OWNER_ENV = "STARLIGHTBOX_OWNER_ID"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def owner_setting(environ: Mapping[str, str]) -> uuid.UUID | None:
    """:data:`OWNER_ENV`, or None when it is not set or empty. Raises :class:`OwnerUnknown` on anything but a UUID."""
    text = environ.get(OWNER_ENV, "").strip()
    if not text:
        return None
    if not _UUID.fullmatch(text):
        raise OwnerUnknown(f"{OWNER_ENV} is not the id of an Immich account (a UUID, as GET /api/users/me gives it)")
    return uuid.UUID(text)


def owner_in_answer(body: bytes) -> uuid.UUID | None:
    """The account id in Immich's answer to ``GET /api/users/me``, or None when it is no such answer."""
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return None
    text = value.get("id") if isinstance(value, dict) else None
    return uuid.UUID(text) if isinstance(text, str) and _UUID.fullmatch(text) else None


#: ``<data>/snapshots/owner.json``: whose photos everything below ``snapshots/`` and ``cells/`` shows (snapshot.md
#: §2.5). It lies there because that is the folder the builder and the API share.
OWNER_FILE = "owner.json"
OWNER_FORMAT = 1
#: What :func:`read_owner_mark` returns for a file it cannot use. No account has this mark.
BAD_MARK = ""


def owner_mark(owner: uuid.UUID) -> str:
    """The account as it is written down: a hash, so the file gives no id away."""
    return hashlib.sha256(b"constellation-owner:" + owner.bytes).hexdigest()


def read_owner_mark(folder: Path, name: str = OWNER_FILE) -> str | None:
    """The mark in ``folder``/``name``; None without the file, :data:`BAD_MARK` when it cannot be used."""
    try:
        with (Path(folder) / name).open("rb") as f:
            doc = json.loads(f.read(4096))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return BAD_MARK
    mark = doc.get("owner") if isinstance(doc, dict) and doc.get("format") == OWNER_FORMAT else None
    return mark if isinstance(mark, str) and re.fullmatch(r"[0-9a-f]{64}", mark) else BAD_MARK


# --------------------------------------------------------------------------------------------------------------------
# The asset filter. `a` is the alias of `asset` wherever these fragments go.
# --------------------------------------------------------------------------------------------------------------------

#: Tables with credentials, private links, server settings or face embeddings.
REFUSED_TABLES = ("face_search", "api_key", "user", "session", "shared_link", "system_metadata")

#: A stack is shown by its primary asset only. The one condition of the filter that is no matter of privacy, so the only
#: one that may fall away (:func:`execute`): the builder then keeps to the photos of the last map (:func:`held_back`),
#: and the API drops what is not on it.
STACK_RULE = """(a."stackId" IS NULL
         OR EXISTS (SELECT 1 FROM stack vis_st WHERE vis_st.id = a."stackId" AND vis_st."primaryAssetId" = a.id))"""

# Of the one account (not a partner's, nor what others share) and visible, without the embedding rule. Never
# `hidden` (the video parts of live photos) or `locked`. The subquery aliases are prefixed `vis_` so they never shadow a
# caller's alias.
_VISIBLE_WITHOUT_EMBEDDING = f"""
    a."ownerId" = {_OWNER}
    AND a.visibility IN ('timeline', 'archive')
    AND a."deletedAt" IS NULL
    AND a."isOffline" = false
    AND a.status = 'active'
    AND {STACK_RULE}"""

#: The asset filter as one fragment (alias ``a``): every asset that becomes a star. The API reuses it for search and
#: similar photos; there the ``smart_search`` join makes the last clause redundant, which costs nothing.
VISIBLE_ASSETS = (
    _VISIBLE_WITHOUT_EMBEDDING
    + """
    AND EXISTS (SELECT 1 FROM smart_search vis_ss WHERE vis_ss."assetId" = a.id)"""
)

# --------------------------------------------------------------------------------------------------------------------
# The source rules (docs/specs/sources.md): what the user leaves out, as one more clause next to VISIBLE_ASSETS.
# --------------------------------------------------------------------------------------------------------------------

#: Words in a file name that make a photo a screenshot (lower case). Immich has no flag for it: Android and Windows
#: write "Screenshot…", older macOS "Screen Shot…", Dutch macOS "Schermafbeelding…" and Dutch Windows "Schermopname…".
SCREENSHOT_WORDS = ("screenshot", "screen shot", "schermafbeelding", "schermopname")
_SCREENSHOT = "(" + " OR ".join(f"""strpos(lower(a."originalFileName"), '{w}') > 0""" for w in SCREENSHOT_WORDS) + ")"
#: The local date of a photo, as snapshot.md §5 defines it (the date column, the Calendar form).
_LOCAL_DATE = """(coalesce(a."localDateTime", a."fileCreatedAt") AT TIME ZONE 'UTC')::date"""

#: ``album_asset``'s two key columns, (album, asset): Immich named them ``albumsId``/``assetsId`` for a long time and
#: may rename them; the check below picks whichever pair the database has.
ALBUM_KEY_COLUMNS = (("albumsId", "assetsId"), ("albumId", "assetId"))
ALBUM_COLUMNS = ("id", "albumName", "deletedAt")
ALBUM_COLUMNS_SQL = (
    "SELECT table_name, column_name FROM information_schema.columns"
    " WHERE table_schema = 'public' AND table_name IN (%s, %s)"
)


@dataclass(frozen=True)
class AlbumAccess:
    """The role can read album membership; the names of ``album_asset``'s key columns."""

    album_column: str
    asset_column: str


def album_access(cursor: Any) -> AlbumAccess | None:
    """Whether the role may read ``album`` and ``album_asset`` with the columns the album rules need, or None.

    Only the catalogue is read. Without the grant this is None, and albums are simply not offered (sources.md §5):
    the grant is a choice of whoever installs it.
    """
    for table in ALBUM_TABLES:
        row = _one(cursor, GRANTS_SQL, (f"public.{table}",))
        if row is None or not row[0] or row[1] is not True:
            return None
    return _album_columns(cursor)


def _album_columns(cursor: Any) -> AlbumAccess | None:
    have: dict[str, set[str]] = {}
    for table, column in _rows(cursor, ALBUM_COLUMNS_SQL, ALBUM_TABLES):
        have.setdefault(str(table), set()).add(str(column))
    if not set(ALBUM_COLUMNS) <= have.get("album", set()):
        return None
    for album_column, asset_column in ALBUM_KEY_COLUMNS:
        if {album_column, asset_column} <= have.get("album_asset", set()):
            return AlbumAccess(album_column, asset_column)
    return None


@dataclass(frozen=True)
class Exclusion:
    """The source rules as SQL for the alias ``a``: ``match`` is true for an asset a rule leaves out ("" when there is
    no rule), ``params`` its named parameters. :data:`NO_EXCLUSION` changes no query."""

    match: str = ""
    params: Mapping[str, Any] = field(default_factory=dict)
    #: Album rules dropped because the role cannot read albums (the caller logs the count).
    albums_dropped: int = 0
    #: The same for the rules on people, while faces are off.
    people_dropped: int = 0
    #: True for an asset that may be shown while a part is off (:func:`held_back`); "" is every asset.
    gate: str = ""

    @property
    def clause(self) -> str:
        """``AND NOT (…)`` to append to a WHERE that already holds :data:`VISIBLE_ASSETS`, or ""."""
        out = f"\n    AND NOT ({self.match})" if self.match else ""
        return f"{out}\n    AND ({self.gate})" if self.gate else out

    def query_params(self, owner: uuid.UUID) -> Mapping[str, Any]:
        """The parameters of a query with this exclusion, for the photos of ``owner``."""
        return {"owner": owner, **self.params}


NO_EXCLUSION = Exclusion()


def exclusion(
    *,
    folders: Sequence[str] = (),
    albums: Sequence[Any] = (),
    people: Sequence[str] = (),
    periods: Sequence[tuple[Any, Any]] = (),
    types: Sequence[str] = (),
    album: AlbumAccess | None = None,
) -> Exclusion:
    """The rules of sources.md §3 as one :class:`Exclusion`. Values go in parameters only, never into the SQL text.

    - ``folders``: absolute folder paths without a trailing slash; a photo is out when its ``originalPath`` starts with
      the folder and a ``/`` (so ``/a/b`` never takes ``/a/bc``);
    - ``albums``: album ids; out when the photo is in one of those albums (and the album is not trashed). Dropped,
      and counted, without :class:`AlbumAccess`;
    - ``people``: ``p:<ownerId>:<personGroupId>`` keys (snapshot.md §4.4); out when the photo has a visible face of
      that person, also a person Immich hides;
    - ``periods``: ``(first, last)`` dates, both included, of the local date of snapshot.md §5;
    - ``types``: ``video`` (``asset.type``) and ``screenshot`` (:data:`SCREENSHOT_WORDS` in the file name).
    """
    parts: list[str] = []
    params: dict[str, Any] = {}
    if folders:
        params["src_folders"] = [f"{f}/" for f in folders]
        parts.append(
            """EXISTS (SELECT 1 FROM unnest(%(src_folders)s::text[]) AS src_d(prefix)
        WHERE starts_with(a."originalPath", src_d.prefix))"""
        )
    dropped = 0
    if albums and album is None:
        dropped = len(albums)
    elif albums:
        assert album is not None
        params["src_albums"] = list(albums)
        parts.append(
            f"""EXISTS (SELECT 1 FROM album_asset src_aa JOIN album src_al ON src_al.id = src_aa."{album.album_column}"
        WHERE src_aa."{album.asset_column}" = a.id AND src_al."deletedAt" IS NULL
            AND src_al.id = ANY(%(src_albums)s::uuid[]))"""
        )
    if people:
        params["src_people"] = list(people)
        parts.append(
            """EXISTS (SELECT 1 FROM asset_face src_f
        WHERE src_f."assetId" = a.id AND src_f."isVisible" AND src_f."deletedAt" IS NULL
            AND ('p:' || src_f."ownerId"::text || ':' || src_f."personGroupId"::text) = ANY(%(src_people)s::text[]))"""
        )
    if periods:
        params["src_from"] = [p[0] for p in periods]
        params["src_to"] = [p[1] for p in periods]
        parts.append(
            f"""EXISTS (SELECT 1 FROM unnest(%(src_from)s::date[], %(src_to)s::date[]) AS src_p(first_day, last_day)
        WHERE {_LOCAL_DATE} BETWEEN src_p.first_day AND src_p.last_day)"""
        )
    if "video" in types:
        parts.append("a.type = 'VIDEO'")
    if "screenshot" in types:
        parts.append(_SCREENSHOT)
    return Exclusion(" OR ".join(parts), params, dropped)


def rules_exclusion(rules: Any, album: AlbumAccess | None, *, faces: bool = True) -> Exclusion:
    """:func:`exclusion` of a :class:`constellation_core.sources.Rules`. Without ``faces`` the rules on people are
    dropped and counted, as those on albums are without ``album``."""
    ex = exclusion(
        folders=rules.folders,
        albums=rules.albums,
        people=rules.people if faces else (),
        periods=[(p.start, p.end) for p in rules.periods],
        types=rules.types,
        album=album,
    )
    return ex if faces else replace(ex, people_dropped=len(rules.people))


def held_back(
    ex: Exclusion, known: Sequence[uuid.UUID], *, rules: bool, stacks: bool, since: datetime | None = None
) -> Exclusion:
    """``ex``, and only the photos that may be shown while a part is off. ``known`` are those of the last map.

    - ``rules``: a source rule cannot be asked, so nobody knows whether it takes a new photo: only ``known``;
    - ``stacks``: whether a photo is the one that shows its stack is not known, so those in a stack only when ``known``;
    - ``since``: not even which photos are in a stack is known. The last map was made at that moment, so an older photo
      that is not on it was left out for a reason: only ``known`` and newer ones.
    """
    gates, params = [], dict(ex.params)
    on_map = "a.id = ANY(%(known)s::uuid[])"
    if rules:
        gates.append(on_map)
    elif since is not None:
        gates.append(f"""{on_map} OR a."createdAt" > %(since)s::timestamptz""")
        params["since"] = since
    elif stacks:
        gates.append(f"""{on_map} OR a."stackId" IS NULL""")
    if not gates:
        return ex
    return replace(ex, gate=gates[0], params={**params, "known": list(known)})


# Faces that count: visible, not deleted, of a person who is not hidden. `asset_face` has no foreign key to `person`
# (both point at `person_group`), so the join is on both key columns. Immich copies the face's `ownerId` from its
# asset, and other accounts can have a `person` of the same group: only the one account's person counts.
_FACE_JOIN = """JOIN person p ON p."ownerId" = f."ownerId" AND p."personGroupId" = f."personGroupId\""""
_FACE_FILTER = f"""f."isVisible" AND f."deletedAt" IS NULL AND NOT p."isHidden" AND p."ownerId" = {_OWNER}"""

# --------------------------------------------------------------------------------------------------------------------
# The queries
# --------------------------------------------------------------------------------------------------------------------

# (expression, name) per column of ASSETS_SQL, so the names below can never drift from the SELECT list.
_ASSET_SELECT: tuple[tuple[str, str], ...] = (
    ("a.id", "id"),
    ("a.type = 'VIDEO'", "video"),
    ('a."isFavorite"', "favourite"),
    ("a.visibility = 'archive'", "archived"),
    ('a."duplicateId" IS NOT NULL', "duplicate"),
    # µs since 1970 of the local wall-clock time, which Immich stores as if it were UTC (snapshot.md §5): the epoch of
    # that timestamptz is the wall-clock time read as UTC, so `local_time // 86_400_000_000` is §5's
    # `("localDateTime" AT TIME ZONE 'UTC')::date - DATE '1970-01-01'`. NULL → `fileCreatedAt` (§1, §5).
    ("""(extract(epoch FROM coalesce(a."localDateTime", a."fileCreatedAt")) * 1000000)::int8""", "local_time"),
    ("""(extract(epoch FROM a."createdAt") * 1000000)::int8""", "created_at"),
    ('e."fileSizeInByte"', "file_size"),
    ("a.width", "width"),
    ("a.height", "height"),
    ("e.latitude", "lat"),
    ("e.longitude", "lon"),
    ("e.city", "city"),
    ("e.state", "state"),
    ("e.country", "country"),
    ("e.make", "make"),
    ("e.model", "model"),
    ("e.description", "caption"),
    ("a.thumbhash", "thumbhash"),
    ("t.path", "thumb_path"),
    # Immich overwrites a second crop without touching the file row. Only edited photos need the asset revision.
    (
        """to_char(t."updatedAt" AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')"""
        """ || CASE WHEN t."isEdited" THEN ':' || CAST(a."updateId" AS text) ELSE '' END""",
        "thumb_updated",
    ),
)
#: Column names of :data:`ASSETS_SQL`, in order; the names of the builder's ``Extract`` fields they fill.
ASSET_COLUMNS = tuple(name for _, name in _ASSET_SELECT)
#: Which of them belong to an optional part (:data:`PARTS`); all of these come from ``asset_exif``.
PART_OF_COLUMN = {
    **dict.fromkeys(("lat", "lon", "city", "state", "country"), "places"),
    **dict.fromkeys(("make", "model", "file_size"), "cameras"),
    "caption": "captions",
}


def assets_sql(ex: Exclusion = NO_EXCLUSION, off: Collection[str] = ()) -> str:
    """One row per visible asset of the account that the source rules keep, by id. One ``thumbnail`` row of
    ``asset_file`` per asset, edited first (``asset_file`` is unique on ``("assetId", type, "isEdited")``); none → NULL
    path and time (thumbhash only, the build goes on). The columns of a part in ``off`` are NULL."""
    columns = [("NULL" if PART_OF_COLUMN.get(name) in off else expr, name) for expr, name in _ASSET_SELECT]
    exif = "" if set(PART_OF_COLUMN.values()) <= set(off) else 'LEFT JOIN asset_exif e ON e."assetId" = a.id\n'
    return f"""SELECT
    {", ".join(f"{expr} AS {name}" for expr, name in columns)}
FROM asset a
{exif}LEFT JOIN LATERAL (
    SELECT fi.path, fi."updatedAt", fi."isEdited"
    FROM asset_file fi
    WHERE fi."assetId" = a.id AND fi.type = 'thumbnail'
    ORDER BY fi."isEdited" DESC
    LIMIT 1
) t ON true
WHERE {VISIBLE_ASSETS}{ex.clause}
ORDER BY a.id"""


def embeddings_sql(ex: Exclusion = NO_EXCLUSION) -> str:
    """``(id, embedding)`` per asset of :func:`assets_sql`, in the same order. Read it with a binary cursor: the
    embedding then arrives in pgvector's binary format of its type (:data:`EMBEDDING_WIDTHS`)."""
    return f"""SELECT a.id, ss.embedding
FROM asset a
JOIN smart_search ss ON ss."assetId" = a.id
WHERE {VISIBLE_ASSETS}{ex.clause}
ORDER BY a.id"""


def faces_sql(ex: Exclusion = NO_EXCLUSION) -> str:
    """One row per counted face of an asset of :func:`assets_sql`: ``(assetId, ownerId, personGroupId, area)``. The
    area is the box in pixels, ``(X2 - X1) * (Y2 - Y1)`` (snapshot.md §6), never below 0."""
    return f"""SELECT f."assetId", f."ownerId", f."personGroupId",
    greatest(coalesce(
        (f."boundingBoxX2" - f."boundingBoxX1")::float8 * (f."boundingBoxY2" - f."boundingBoxY1"), 0), 0) AS area
FROM asset_face f
{_FACE_JOIN}
JOIN asset a ON a.id = f."assetId"
WHERE {_FACE_FILTER}
    AND {VISIBLE_ASSETS}{ex.clause}
ORDER BY f."assetId", f."ownerId", f."personGroupId\""""


#: :func:`assets_sql` without source rules.
ASSETS_SQL = assets_sql()
#: :func:`embeddings_sql` without source rules.
EMBEDDINGS_SQL = embeddings_sql()
#: :func:`faces_sql` without source rules.
FACES_SQL = faces_sql()

#: Every person of the account who is not hidden: ``(ownerId, personGroupId, name)``, by key.
PEOPLE_SQL = f"""SELECT p."ownerId", p."personGroupId", p.name
FROM person p
WHERE NOT p."isHidden"
    AND p."ownerId" = {_OWNER}
ORDER BY p."ownerId", p."personGroupId\""""


def waiting_sql(ex: Exclusion = NO_EXCLUSION) -> str:
    """Visible assets still without an embedding that the source rules keep (snapshot.md §4.1 ``counts.waiting``)."""
    return f"""SELECT count(*)
FROM asset a
WHERE {_VISIBLE_WITHOUT_EMBEDDING}
    AND NOT EXISTS (SELECT 1 FROM smart_search w WHERE w."assetId" = a.id){ex.clause}"""


#: :func:`waiting_sql` without source rules.
WAITING_SQL = waiting_sql()

#: How many photos an API key that may not say whose it is has to show at most (:func:`proof_enough`).
PROOF_PHOTOS = 5
#: Photos of the account that Immich has made a thumbnail of: it needs one for the embedding.
PROOF_SQL = f"""SELECT a.id
FROM asset a
WHERE {VISIBLE_ASSETS}
ORDER BY a.id
LIMIT {PROOF_PHOTOS}"""


def proof_photos(cursor: Any, owner: uuid.UUID) -> list[uuid.UUID]:
    """Rows of :data:`PROOF_SQL`."""
    return [
        r[0] if isinstance(r[0], uuid.UUID) else uuid.UUID(str(r[0]))
        for r in _rows(cursor, PROOF_SQL, {"owner": owner})
    ]


def proof_enough(photos: int) -> int:
    """How many of ``photos`` thumbnails a key must get to count as the account's. Half of them: one can be gone from
    Immich's disk, and somebody else's key can see the few that are in a shared album."""
    return (photos + 1) // 2


# --- The parts ---

#: What the app reads, part by part. A build needs all of :data:`REQUIRED_PARTS`; each other one can be missing alone.
#: ``cameras`` is make, model and file size (which finds exact copies).
REQUIRED_PARTS = ("photos", "files", "embeddings")
OPTIONAL_PARTS = ("faces", "places", "captions", "cameras", "stacks", "albums")
PARTS = (*REQUIRED_PARTS, *OPTIONAL_PARTS)
#: Why a part is gone: the role may not read a table of it, or a table or column is not there (or of another type).
NO_RIGHT, MISSING = "right", "missing"
#: What a table is for. A table of several parts, as far as :data:`_COLUMN_PARTS` does not say more.
_TABLE_PARTS = {
    "asset": ("photos",),
    "asset_file": ("files",),
    "smart_search": ("embeddings",),
    "asset_face": ("faces",),
    "person": ("faces",),
    "asset_exif": ("places", "captions", "cameras"),
    "stack": ("stacks",),
}
_COLUMN_PARTS = {
    ("asset", "stackId"): ("stacks",),
    ("asset_exif", "description"): ("captions",),
    **{("asset_exif", c): ("places",) for c in ("latitude", "longitude", "city", "state", "country")},
    **{("asset_exif", c): ("cameras",) for c in ("make", "model", "fileSizeInByte")},
}
#: The columns of ``asset`` that say whose a photo is and whether it may be shown. Reading anything needs these; the
#: other ones only a build does.
PRIVACY_COLUMNS = ("id", "ownerId", "visibility", "deletedAt", "isOffline", "status")

#: What the last check found, per connection. Kept here and not handed around, so no statement can forget to ask.
_CHECKED: WeakKeyDictionary[Any, SchemaFacts] = WeakKeyDictionary()


def _connection(cursor: Any) -> Any:
    return getattr(cursor, "connection", None) or cursor


def checked(cursor: Any) -> SchemaFacts | None:
    """What :func:`check_schema` found on this connection the last time it passed."""
    return _CHECKED.get(_connection(cursor))


def parts_off(cursor: Any) -> frozenset[str]:
    """The optional parts that :func:`check_schema` found missing on this connection; none before a check."""
    facts = checked(cursor)
    return frozenset() if facts is None else frozenset(facts.off)


#: Tables whose ``count(*)`` and ``max("updateId")`` make the change signature.
SIGNATURE_TABLES = ("asset", "asset_exif", "asset_file", "asset_face", "person", "stack")

# `max("updateId"::text)`: Postgres has no max(uuid) before 17, and the canonical lower-case text of a UUIDv7 sorts
# like its bytes. smart_search has no updateId, so only its count. Only rows of the account count, or an upload to
# another one would start a build. For a stack its primary asset tells the account.
_SIGNATURE_KEY = {"stack": "primaryAssetId"}


def _signature_rows(table: str) -> str:
    """``FROM … WHERE …`` for the account's rows of ``table``, each once, as ``sig_<table>``."""
    if table in ("asset", "person"):
        return f'FROM {table} sig_{table} WHERE sig_{table}."ownerId" = {_OWNER}'
    key = _SIGNATURE_KEY.get(table, "assetId")
    return (
        f'FROM {table} sig_{table} JOIN asset own_{table} ON own_{table}.id = sig_{table}."{key}"'
        f' WHERE own_{table}."ownerId" = {_OWNER}'
    )


def signature_sql(off: Collection[str] = ()) -> str:
    """The change signature over every table that is still read: one whose parts are all in ``off`` is left out."""
    return (
        f"SELECT concat_ws(';', 'smart_search=' || (SELECT count(*) {_signature_rows('smart_search')}), "
        + ", ".join(
            f"""'{t}=' || (SELECT count(*) || ':' || coalesce(max(sig_{t}."updateId"::text), '') """
            f"""{_signature_rows(t)})"""
            for t in SIGNATURE_TABLES
            if not set(_TABLE_PARTS[t]) <= set(off)
        )
        + ")"
    )


#: :func:`signature_sql` with every part there.
SIGNATURE_SQL = signature_sql()


# The API's search and similar photos (api spec §10). The vector is pgvector text, cast once; psycopg sends a repeated
# named placeholder once, so the ORDER BY and the distance use the same value. `ORDER BY <=>` on
# `smart_search.embedding` is what the VectorChord index `clip_index` answers. The cast stays `::vector` for both
# column types: pgvector casts a `vector` to `halfvec` implicitly and not the other way round, so on Immich v4 Postgres
# converts the parameter and leaves the column alone, which is what lets the index answer.
# `deploy/test-immich-upgrade.py` checks both plans.

#: ``(id, distance)`` of the ``k`` visible assets nearest to the vector ``q`` (pgvector text ``[x,y,…]``), nearest
#: first. Parameters: ``owner``, ``q``, ``k``.
NEAREST_SQL = f"""SELECT a.id, ss.embedding <=> %(q)s::vector AS distance
FROM smart_search ss
JOIN asset a ON a.id = ss."assetId"
WHERE {VISIBLE_ASSETS}
ORDER BY ss.embedding <=> %(q)s::vector
LIMIT %(k)s"""

#: The embedding of one visible asset as pgvector text; no row when the asset is gone, hidden or has no embedding.
#: Parameters: ``owner``, ``id``.
EMBEDDING_OF_SQL = f"""SELECT ss.embedding::text
FROM asset a
JOIN smart_search ss ON ss."assetId" = a.id
WHERE a.id = %(id)s AND {VISIBLE_ASSETS}"""

#: Any one embedding of the account, for the warm-up search of a new connection (api spec §12 point 4).
ANY_EMBEDDING_SQL = f"""SELECT ss.embedding::text
FROM asset a
JOIN smart_search ss ON ss."assetId" = a.id
WHERE {VISIBLE_ASSETS}
LIMIT 1"""

#: ``(id)`` of every asset of the account that may be shown: the visibility rule of :data:`VISIBLE_ASSETS` without
#: asking ``smart_search``, so an embedding rebuild in Immich does not hide the existing map.
VISIBLE_IDS_SQL = f"""SELECT a.id
FROM asset a
WHERE {_VISIBLE_WITHOUT_EMBEDDING}"""


# Only at the upgrade from the original cache. Even a single edited file rules out reusing an uncropped image.
VISIBLE_CACHE_SQL = f"""SELECT a.id, NOT EXISTS (
    SELECT 1 FROM asset_file fi WHERE fi."assetId" = a.id AND fi."isEdited"
)
FROM asset a
WHERE {_VISIBLE_WITHOUT_EMBEDDING}"""


# The API's Sources (api.md §13): what can be left out, with counts of stars, and which stars the rules hide.
# Counts are over the assets of VISIBLE_ASSETS: the stars a build could show.


def excluded_ids_sql(ex: Exclusion) -> str:
    """``(id)`` of every visible asset the rules leave out. Only for an :class:`Exclusion` with rules."""
    if not ex.match:
        raise ValueError("excluded_ids_sql: no rules")
    return f"""SELECT a.id
FROM asset a
WHERE {VISIBLE_ASSETS}
    AND ({ex.match})"""


def excluded_ids(cursor: Any, owner: uuid.UUID, ex: Exclusion) -> list[Any]:
    """The ids of :func:`excluded_ids_sql`; none without rules (and no statement runs)."""
    if not ex.match:
        return []
    return [row[0] for row in _rows(cursor, excluded_ids_sql(ex), ex.query_params(owner))]


#: ``(folder, count)``: the folder of each visible asset's ``originalPath`` (everything before the last ``/``) and how
#: many there are. The API builds the tree from it (sums per parent).
FOLDERS_SQL = f"""SELECT
    left(a."originalPath", length(a."originalPath") - strpos(reverse(a."originalPath"), '/')) AS folder,
    count(*)
FROM asset a
WHERE {VISIBLE_ASSETS}
GROUP BY 1"""

#: ``(ownerId, personGroupId, name, count)`` per named person with a visible face on a visible asset; the count is of
#: assets. Unnamed people are not offered: a long list of nameless faces tells nobody anything.
PEOPLE_COUNTS_SQL = f"""SELECT p."ownerId", p."personGroupId", p.name, count(DISTINCT a.id)
FROM asset_face f
{_FACE_JOIN}
JOIN asset a ON a.id = f."assetId"
WHERE {_FACE_FILTER}
    AND p.name IS NOT NULL AND btrim(p.name) <> ''
    AND {VISIBLE_ASSETS}
GROUP BY p."ownerId", p."personGroupId", p.name"""

#: ``(videos, screenshots, first day, last day)`` over the visible assets.
SUMMARY_SQL = f"""SELECT count(*) FILTER (WHERE a.type = 'VIDEO'),
    count(*) FILTER (WHERE {_SCREENSHOT}),
    min({_LOCAL_DATE}),
    max({_LOCAL_DATE})
FROM asset a
WHERE {VISIBLE_ASSETS}"""


def albums_sql(album: AlbumAccess, members: bool = False) -> str:
    """``(id, albumName, count)`` per album that is not trashed and holds a visible asset of the account; the count is
    of those. That includes a shared album of somebody else, for the account's own photos in it. An album without any
    is not listed.

    With ``members`` only albums the account may open. A photo of the account is no proof of that: a partner can put it
    in an album of their own, and Immich shows the account neither that album nor its name."""
    own = (
        f"""
    AND EXISTS (SELECT 1 FROM {MEMBER_TABLE} mem WHERE mem."albumId" = al.id AND mem."userId" = {_OWNER})"""
        if members
        else ""
    )
    return f"""SELECT al.id, al."albumName", count(*)
FROM album al
JOIN album_asset aa ON aa."{album.album_column}" = al.id
JOIN asset a ON a.id = aa."{album.asset_column}"
WHERE al."deletedAt" IS NULL
    AND {VISIBLE_ASSETS}{own}
GROUP BY al.id, al."albumName\""""


def folder_counts(cursor: Any, owner: uuid.UUID) -> list[tuple[Any, ...]]:
    return list(_rows(cursor, FOLDERS_SQL, {"owner": owner}))


def people_counts(cursor: Any, owner: uuid.UUID) -> list[tuple[Any, ...]]:
    if "faces" in parts_off(cursor):
        return []
    return list(_rows(cursor, PEOPLE_COUNTS_SQL, {"owner": owner}))


def member_access(cursor: Any) -> bool:
    """Whether the role may read who may open which album (:data:`MEMBER_TABLE`)."""
    # Without a grant on the table, information_schema shows none of its columns.
    columns = {str(c) for _, c in _rows(cursor, ALBUM_COLUMNS_SQL, (MEMBER_TABLE, MEMBER_TABLE))}
    return set(MEMBER_COLUMNS) <= columns


def album_counts(cursor: Any, owner: uuid.UUID, album: AlbumAccess) -> list[tuple[Any, ...]] | None:
    """Rows of :func:`albums_sql`, or None when other accounts have photos here and the role cannot read who may open
    which album: a name could then be somebody else's secret."""
    members = member_access(cursor)
    if not members and owners(cursor) != [owner]:
        return None
    return list(_rows(cursor, albums_sql(album, members), {"owner": owner}))


def source_summary(cursor: Any, owner: uuid.UUID) -> tuple[Any, ...]:
    row = _one(cursor, SUMMARY_SQL, {"owner": owner})
    return row if row is not None else (0, 0, None, None)


def nearest(cursor: Any, owner: uuid.UUID, vector: str, k: int) -> list[tuple[Any, float | None]]:
    """Rows of :data:`NEAREST_SQL`: ``(id, cosine distance)``, nearest first."""
    return list(_rows(cursor, NEAREST_SQL, {"owner": owner, "q": vector, "k": k}))


def embedding_of(cursor: Any, owner: uuid.UUID, asset_id: Any) -> str | None:
    """The embedding of a visible asset as pgvector text, or None (:data:`EMBEDDING_OF_SQL`)."""
    row = _one(cursor, EMBEDDING_OF_SQL, {"owner": owner, "id": asset_id})
    return None if row is None or row[0] is None else str(row[0])


def warm_up(cursor: Any, owner: uuid.UUID) -> None:
    """One small search, so the first real search on this connection does not pay for loading the index."""
    row = _one(cursor, ANY_EMBEDDING_SQL, {"owner": owner})
    if row is not None and row[0] is not None:
        nearest(cursor, owner, str(row[0]), 1)


def iter_visible_ids(cursor: Any, owner: uuid.UUID, unedited: set[bytes] | None = None) -> Iterator[uuid.UUID]:
    """Stream visible ids. On upgrade, also identify which old pictures are safe to reuse."""
    facts = checked(cursor)
    migrate = unedited is not None and facts is not None and not _gone(facts, ("files",))
    query = VISIBLE_CACHE_SQL if migrate else VISIBLE_IDS_SQL
    for row in _rows(cursor, query, {"owner": owner}):
        asset_id = row[0] if isinstance(row[0], uuid.UUID) else uuid.UUID(str(row[0]))
        if migrate and row[1] and unedited is not None:
            unedited.add(asset_id.bytes)
        yield asset_id


def iter_assets(cursor: Any, owner: uuid.UUID, ex: Exclusion = NO_EXCLUSION) -> Iterator[tuple[Any, ...]]:
    """Rows of :func:`assets_sql`, named by :data:`ASSET_COLUMNS`."""
    off = parts_off(cursor)
    return _rows(cursor, assets_sql(ex, off) if ex.clause or off else ASSETS_SQL, ex.query_params(owner))


def iter_embeddings(cursor: Any, owner: uuid.UUID, ex: Exclusion = NO_EXCLUSION) -> Iterator[tuple[Any, ...]]:
    """Rows of :func:`embeddings_sql`. Use a binary (ideally server-side) cursor; parsing is the caller's (numpy)."""
    return _rows(cursor, embeddings_sql(ex) if ex.clause else EMBEDDINGS_SQL, ex.query_params(owner))


def iter_faces(cursor: Any, owner: uuid.UUID, ex: Exclusion = NO_EXCLUSION) -> Iterator[tuple[Any, ...]]:
    """Rows of :func:`faces_sql`."""
    if "faces" in parts_off(cursor):
        return iter(())
    return _rows(cursor, faces_sql(ex) if ex.clause else FACES_SQL, ex.query_params(owner))


def fetch_people(cursor: Any, owner: uuid.UUID) -> list[tuple[Any, ...]]:
    """Rows of :data:`PEOPLE_SQL`."""
    if "faces" in parts_off(cursor):
        return []
    return list(_rows(cursor, PEOPLE_SQL, {"owner": owner}))


def count_waiting(cursor: Any, owner: uuid.UUID, ex: Exclusion = NO_EXCLUSION) -> int:
    ex = replace(ex, gate="")  # all of them wait for Immich, also those that will not be shown yet
    # Without rules the module constant, read at call time.
    row = _one(cursor, waiting_sql(ex) if ex.match else WAITING_SQL, ex.query_params(owner))
    return int(row[0]) if row else 0


def change_signature(cursor: Any, owner: uuid.UUID) -> str:
    """One opaque string that is equal when nothing the build reads of this account has changed.

    The width of the embeddings is part of it: once Immich has computed every photo again with another model,
    the number of rows is what it was, and nothing else would tell. 1024 is left out, so signatures saved before still
    hold. A model of the same width shows at the first build after any other change.

    A part that is off is named in it, so its return starts a build. Not the albums, which only a rule can need
    (the caller adds that).
    """
    off = sorted(parts_off(cursor) - {"albums"})
    row = _one(cursor, signature_sql(off) if off else SIGNATURE_SQL, {"owner": owner})
    if not row:
        return ""
    kind = _one(cursor, EMBEDDING_TYPE_SQL)
    width = embedding_width(kind[0] if kind else None)
    signature = f"{row[0]};off={','.join(off)}" if off else str(row[0])
    return signature if width in (None, 1024) else f"{signature};width={width}"


# --------------------------------------------------------------------------------------------------------------------
# The schema check
# --------------------------------------------------------------------------------------------------------------------

#: The types ``smart_search.embedding`` may have, each with its smallest and largest width: ``vector`` on Immich v3,
#: ``halfvec`` from v4.0.0 on, whose first start converts the column. The width follows from the model chosen in Immich:
#: 512 with the old default, 768 with v4's, 1024 with the larger SigLIP2 ones. The upper bounds are VectorChord's and
#: pgvector's limits for an index, so Immich cannot have a wider column.
EMBEDDING_WIDTHS: dict[str, tuple[int, int]] = {"vector": (128, 2048), "halfvec": (128, 4000)}
#: Both types at the width of the model this project was measured with; :func:`expected_schema` defaults to the first.
EMBEDDING_TYPES = ("vector(1024)", "halfvec(1024)")
_EMBEDDING_TYPE = re.compile(r"(vector|halfvec)\(([1-9][0-9]{0,4})\)")


def embedding_width(embedding_type: str | None) -> int | None:
    """N of ``vector(N)`` or ``halfvec(N)`` as ``format_type`` shows it, ``None`` for any other type, for a column
    without a width, and for a width outside :data:`EMBEDDING_WIDTHS`."""
    m = _EMBEDDING_TYPE.fullmatch(embedding_type or "")
    if m is None:
        return None
    low, high = EMBEDDING_WIDTHS[m[1]]
    width = int(m[2])
    return width if low <= width <= high else None


#: Every column the queries use, with the Postgres type name (``udt_name``) it has on Immich v3.3.4 and v4.0.1; two
#: names when the versions differ. All seen on a running Immich of both versions (`deploy/test-immich-upgrade.py`).
REQUIRED_COLUMNS: dict[str, dict[str, str | tuple[str, ...]]] = {
    "asset": {
        "id": "uuid",
        # The account filter. In both versions, and older than any other column here.
        "ownerId": "uuid",
        "type": "varchar",
        "visibility": "asset_visibility_enum",
        "deletedAt": "timestamptz",
        "isOffline": "bool",
        "status": "assets_status_enum",
        "width": "int4",
        "height": "int4",
        "thumbhash": "bytea",
        "duplicateId": "uuid",
        "updateId": "uuid",
        "stackId": "uuid",
        "isFavorite": "bool",
        "createdAt": "timestamptz",
        "fileCreatedAt": "timestamptz",
        "localDateTime": "timestamptz",
        # The source rules: folders and screenshots. varchar on both versions.
        "originalPath": "varchar",
        "originalFileName": "varchar",
    },
    "asset_exif": {
        "assetId": "uuid",
        "description": "text",
        "latitude": "float8",
        "longitude": "float8",
        "fileSizeInByte": "int8",
        "city": "varchar",
        "state": "varchar",
        "country": "varchar",
        "make": "varchar",
        "model": "varchar",
        "updateId": "uuid",
    },
    "asset_file": {
        "assetId": "uuid",
        "type": "varchar",
        "isEdited": "bool",
        "path": "varchar",
        "updatedAt": "timestamptz",
        "updateId": "uuid",
    },
    "asset_face": {
        "assetId": "uuid",
        "ownerId": "uuid",
        "personGroupId": "uuid",
        "isVisible": "bool",
        "deletedAt": "timestamptz",
        "boundingBoxX1": "int4",
        "boundingBoxY1": "int4",
        "boundingBoxX2": "int4",
        "boundingBoxY2": "int4",
        "updateId": "uuid",
    },
    "person": {"ownerId": "uuid", "personGroupId": "uuid", "isHidden": "bool", "name": "varchar", "updateId": "uuid"},
    "smart_search": {"assetId": "uuid", "embedding": ("vector", "halfvec")},
    "stack": {"id": "uuid", "primaryAssetId": "uuid", "updateId": "uuid"},
}
#: ``person``'s primary key, which the face join relies on.
PERSON_KEY = ("ownerId", "personGroupId")
#: The setting the role must have, so a session starts read-only.
ROLE_READ_ONLY = "default_transaction_read_only=on"
#: Write privileges the role must not have on any of :data:`TABLES`.
WRITE_PRIVILEGES = ("INSERT", "UPDATE", "DELETE", "TRUNCATE")

SHOW_READ_ONLY_SQL = "SHOW transaction_read_only"
ROLE_CONFIG_SQL = (
    "SELECT rolconfig, has_schema_privilege('public', 'CREATE') FROM pg_roles WHERE rolname = current_user"
)
#: Per table (parameter: ``public.<table>``): exists, then SELECT and each of :data:`WRITE_PRIVILEGES`.
GRANTS_SQL = (
    "SELECT r IS NOT NULL, has_table_privilege(r, 'SELECT'), "
    + ", ".join(f"has_table_privilege(r, '{p}')" for p in WRITE_PRIVILEGES)
    + " FROM (SELECT to_regclass(%s) AS r) AS t"
)
COLUMNS_SQL = (
    "SELECT table_name, column_name, udt_name FROM information_schema.columns"
    f" WHERE table_schema = 'public' AND table_name IN ({', '.join(['%s'] * len(TABLES))})"
)
EMBEDDING_TYPE_SQL = (
    "SELECT format_type(atttypid, atttypmod) FROM pg_attribute"
    " WHERE attrelid = to_regclass('public.smart_search') AND attname = 'embedding' AND NOT attisdropped"
)
PERSON_KEY_SQL = (
    "SELECT array_agg(a.attname::text ORDER BY k.ord) FROM pg_index i"
    " CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)"
    " JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum"
    " WHERE i.indrelid = to_regclass('public.person') AND i.indisprimary"
)


@dataclass(frozen=True)
class Grant:
    """What the role may do with one table. ``None`` for a table that does not exist."""

    exists: bool
    select: bool | None
    insert: bool | None = False
    update: bool | None = False
    delete: bool | None = False
    truncate: bool | None = False


@dataclass
class SchemaFacts:
    """What the catalogue says, gathered by :func:`gather_schema` and judged by :func:`schema_failures`."""

    transaction_read_only: str | None
    role_config: list[str] | None
    grants: dict[str, Grant] = field(default_factory=dict)
    columns: dict[str, dict[str, str]] = field(default_factory=dict)
    embedding_type: str | None = None
    person_key: list[str] | None = None
    album: AlbumAccess | None = None

    @property
    def off(self) -> dict[str, str]:
        """The optional parts that cannot be read → :data:`NO_RIGHT` or :data:`MISSING`."""
        return _gone(self, OPTIONAL_PARTS)

    @property
    def embedding_width(self) -> int | None:
        """How many numbers each embedding has; never ``None`` after :func:`check_schema`."""
        return embedding_width(self.embedding_type)


class SchemaError(RuntimeError):
    """The schema check failed. ``failures`` names each failed check; no message carries a value from the database.
    ``lost`` holds the required parts that are gone, as :attr:`SchemaFacts.off` does the optional ones."""

    def __init__(self, failures: Sequence[str], lost: Mapping[str, str] | None = None) -> None:
        self.failures = list(failures)
        self.lost = dict(lost or {})
        super().__init__(f"Immich schema check failed ({len(self.failures)}): " + "; ".join(self.failures))


def expected_schema(embedding_type: str = EMBEDDING_TYPES[0]) -> SchemaFacts:
    """The facts of a database the queries work on: what :func:`schema_failures` accepts, with ``embedding_type`` as
    the column's type. Every part is there but the albums, which need a grant of their own."""
    columns = {
        t: {c: udt if isinstance(udt, str) else udt[0] for c, udt in cols.items()}
        for t, cols in REQUIRED_COLUMNS.items()
    }
    columns["smart_search"]["embedding"] = embedding_type.partition("(")[0]
    return SchemaFacts(
        transaction_read_only="on",
        role_config=[ROLE_READ_ONLY],
        grants={
            **{t: Grant(exists=True, select=True) for t in TABLES},
            **{t: Grant(exists=True, select=False) for t in REFUSED_TABLES},
            **{t: Grant(False, None, None, None, None, None) for t in (*ALBUM_TABLES, MEMBER_TABLE)},
        },
        columns=columns,
        embedding_type=embedding_type,
        person_key=list(PERSON_KEY),
    )


def gather_schema(cursor: Any) -> SchemaFacts:
    """Read the catalogue. Only ``SHOW`` and ``SELECT`` on catalogue views; no table of Immich is read."""
    ro = _one(cursor, SHOW_READ_ONLY_SQL)
    cfg = _one(cursor, ROLE_CONFIG_SQL)
    if cfg and any(cfg[1:]):
        logging.getLogger(__name__).warning(
            "The database user has CREATE on schema public and can make tables and functions. Review its grants."
        )
    grants: dict[str, Grant] = {}
    for table in (*TABLES, *REFUSED_TABLES, *ALBUM_TABLES, MEMBER_TABLE):
        row = _one(cursor, GRANTS_SQL, (f"public.{table}",))
        grants[table] = Grant(*row) if row else Grant(exists=False, select=None)
    columns: dict[str, dict[str, str]] = {}
    for table, column, udt in _rows(cursor, COLUMNS_SQL, TABLES):
        columns.setdefault(str(table), {})[str(column)] = str(udt)
    album = _album_columns(cursor) if all(grants[t].select is True for t in ALBUM_TABLES) else None
    emb = _one(cursor, EMBEDDING_TYPE_SQL)
    pk = _one(cursor, PERSON_KEY_SQL)
    return SchemaFacts(
        transaction_read_only=None if ro is None else str(ro[0]),
        role_config=None if cfg is None or cfg[0] is None else [str(c) for c in cfg[0]],
        grants=grants,
        columns=columns,
        embedding_type=None if emb is None or emb[0] is None else str(emb[0]),
        person_key=None if pk is None or pk[0] is None else [str(c) for c in pk[0]],
        album=album,
    )


@dataclass(frozen=True)
class _Problem:
    """One failed check. Without ``parts`` it concerns the role itself, and nothing may be read."""

    text: str
    parts: tuple[str, ...] = ()
    why: str = MISSING
    #: Only a build needs it; the photos of the last map can be shown and searched without it.
    build_only: bool = False


def _problems(facts: SchemaFacts) -> Iterator[_Problem]:
    if facts.transaction_read_only != "on":
        yield _Problem("session is not read-only (transaction_read_only is not on)")
    if ROLE_READ_ONLY not in (facts.role_config or []):
        yield _Problem("role setting default_transaction_read_only is not on")

    for table in TABLES:
        parts = _TABLE_PARTS[table]
        build_only = table == "asset_file"
        g = facts.grants.get(table, Grant(exists=False, select=None))
        if not g.exists:
            yield _Problem(f"{table}: table missing", parts, build_only=build_only)
            continue
        if g.select is not True:
            yield _Problem(
                # Never the GRANT itself: one to our own role ends up in Immich's backup, which then does not restore on
                # a Postgres without that role (ADR 0011).
                f"{table}: SELECT grant missing; an Immich update can drop it. Give it back the way it was given: run "
                "starlightbox-setup, or where that was not used, the same statement as then",
                parts,
                NO_RIGHT,
                build_only,
            )
        if g.select is not True:
            continue  # without SELECT, information_schema hides the columns: one failure is enough
        have = facts.columns.get(table, {})
        for column, udt in REQUIRED_COLUMNS[table].items():
            mine = _COLUMN_PARTS.get((table, column), parts)
            only = build_only or (table == "asset" and column not in PRIVACY_COLUMNS)
            if column not in have:
                yield _Problem(f"{table}.{column}: column missing", mine, build_only=only)
                continue
            allowed = (udt,) if isinstance(udt, str) else udt
            if have[column] not in allowed:
                yield _Problem(f"{table}.{column}: type is not {' or '.join(allowed)}", mine, build_only=only)

    for table in (*TABLES, *ALBUM_TABLES, MEMBER_TABLE):
        g = facts.grants.get(table)
        if not g or not g.exists:
            continue
        writes = [p for p in WRITE_PRIVILEGES if getattr(g, p.lower()) is not False]
        if writes:
            yield _Problem(f"{table}: role has a write grant ({', '.join(writes)}); it must only read")

    for table in REFUSED_TABLES:
        g = facts.grants.get(table, Grant(exists=False, select=None))
        if g.select is True:
            yield _Problem(f"{table}: readable, must stay refused")

    if facts.embedding_width is None:
        allowed_types = " or ".join(f"{t}(N) with N {low} to {high}" for t, (low, high) in EMBEDDING_WIDTHS.items())
        yield _Problem(f"smart_search.embedding: not {allowed_types}", ("embeddings",))
    if facts.person_key != list(PERSON_KEY):
        yield _Problem('person: primary key is not ("ownerId", "personGroupId")', ("faces",))
    if facts.album is None:
        grants = [facts.grants.get(t, Grant(exists=False, select=None)) for t in ALBUM_TABLES]
        no_right = any(g.exists and g.select is not True for g in grants)
        yield _Problem("album, album_asset: cannot be read", ("albums",), NO_RIGHT if no_right else MISSING)


def _gone(facts: SchemaFacts, parts: Sequence[str]) -> dict[str, str]:
    """Those of ``parts`` that have a problem, and why. A missing right wins: it is the one the user can do something
    about, and it hides whether the columns are there."""
    out: dict[str, str] = {}
    for problem in _problems(facts):
        for part in problem.parts:
            if part in parts and out.get(part) != NO_RIGHT:
                out[part] = problem.why
    return {p: out[p] for p in parts if p in out}


def schema_failures(facts: SchemaFacts, *, build: bool = True) -> list[str]:
    """Each failed check that stops a build, by name; without ``build`` only those that stop any reading. Our own
    expected values may appear; a value read from the database never."""
    return [
        p.text
        for p in _problems(facts)
        if not p.parts or (set(p.parts) & set(REQUIRED_PARTS) and (build or not p.build_only))
    ]


def schema_notes(facts: SchemaFacts) -> list[str]:
    """What is wrong with the optional parts, by table and column, for a log. Not the albums: many never had them."""
    return [p.text for p in _problems(facts) if set(p.parts) & set(OPTIONAL_PARTS) - {"albums"}]


def check_schema(cursor: Any, *, build: bool = False) -> SchemaFacts:
    """Run the schema check and note for this connection which optional parts are off.

    Raises :class:`SchemaError` naming every failed check. Without ``build`` it asks only for what showing and searching
    the photos of an existing map needs: whose they are, whether they may be seen, and the embeddings."""
    facts = gather_schema(cursor)
    failures = schema_failures(facts, build=build)
    if failures:
        raise SchemaError(failures, _gone(facts, REQUIRED_PARTS))
    _CHECKED[_connection(cursor)] = facts
    return facts


# --------------------------------------------------------------------------------------------------------------------
# Immich's version
# --------------------------------------------------------------------------------------------------------------------

Version = tuple[int, int, int]

#: Anybody may ask this; no key goes with it.
VERSION_PATH = "/api/server/version"
#: The oldest version this was run against, and the newest major and minor one. Outside them it runs too: the schema
#: check decides, and never this.
TESTED_FROM: Version = (3, 3, 4)
TESTED_TO = (4, 0)


def version_in_answer(body: bytes) -> Version | None:
    """The version in Immich's answer to ``GET /api/server/version``, or None when it is no such answer."""
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return None
    numbers = [value.get(k) for k in ("major", "minor", "patch")] if isinstance(value, dict) else []
    if len(numbers) != 3 or not all(type(n) is int and 0 <= n < 100_000 for n in numbers):
        return None
    return (numbers[0], numbers[1], numbers[2])


def version_text(version: Version) -> str:
    return ".".join(map(str, version))


def version_of(text: Any) -> Version | None:
    """The inverse of :func:`version_text`."""
    if not isinstance(text, str) or not re.fullmatch(r"\d{1,5}\.\d{1,5}\.\d{1,5}", text, re.ASCII):
        return None
    major, minor, patch = map(int, text.split("."))
    return (major, minor, patch)


def version_tested(version: Version) -> bool:
    return version >= TESTED_FROM and version[:2] <= TESTED_TO


#: ``<data>/snapshots/status.json``: how the builds go, written by the builder for the API (api.md §17). In the folder
#: of the snapshots, because the two containers of a split installation share nothing else.
STATUS_FILE = "status.json"
STATUS_FORMAT = 1

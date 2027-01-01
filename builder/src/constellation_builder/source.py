"""The builder's read-only database source: Immich's Postgres in, one validated :class:`Extract` out.

Every statement comes from :mod:`constellation_core.immich` (the one SQL module) and goes through its
read-only guard. On top of the role's own ``default_transaction_read_only = on`` the connection asks for it
again in its options and with ``SET SESSION CHARACTERISTICS``, so a misconfigured role still cannot write.

One connection only: the role allows 8 and the API takes 3. The schema check runs first; when it fails nothing else
is read. All data queries run in one repeatable-read transaction, so the assets, faces, people, ``waiting`` and the
change signature describe the same moment.

**Whose photos.** A build reads the photos of one Immich account, found by :func:`find_owner`, in this order:

1. ``STARLIGHTBOX_OWNER_ID``, the account's id;
2. the account of the API key, when ``STARLIGHTBOX_IMMICH_URL`` and ``STARLIGHTBOX_IMMICH_API_KEY`` are set and the
   key has the permission ``user.read`` (``GET /api/users/me``);
3. the only account that has photos in this library. With more than one, the build stops and says what to set. With a
   key that may not say whose it is, that key must also see photos of this account (:func:`prove_key`): it can be of
   an account without photos.

**A part that is gone (ADR 0013).** Faces, places, captions, cameras and stacks can each be missing, after an
update of Immich for example. A photo of the last map then keeps what that map says about it (:class:`LastMap`), and a
photo that nobody can judge without the missing part stays away. So the map does not change, and nothing shows that did
not before.

Logs carry counts and timings only: never a connection setting, an id, a caption, a name or a place.
"""

from __future__ import annotations

import http.client
import logging
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from constellation_core import immich
from constellation_core.environment import settings_env
from constellation_core.snapshot import (
    FLAG_GPS,
    NONE,
    VERSION_PATTERN,
    SnapshotError,
    check_snapshot,
    read_captions,
    read_file,
    read_sections,
)
from constellation_core.sources import NO_RULES, Rules

from constellation_builder.extract import EMBEDDING_DIM, Extract
from constellation_builder.points import PointTable

log = logging.getLogger(__name__)

APPLICATION_NAME = "constellation-builder"
#: Per statement. A full extract of tens of thousands of photos takes well under a minute; this only stops a hang.
STATEMENT_TIMEOUT_MS = 600_000
CONNECT_TIMEOUT_S = 10
#: libpq reads these itself; these three have no safe default.
REQUIRED_ENV = ("PGHOST", "PGDATABASE", "PGUSER")
#: ``-c`` options sent at connection start: the role's read-only default again, and the statement timeout.
# Only in-memory assembly separates the reads. Allow a full statement budget before releasing a stalled snapshot.
CONNECTION_OPTIONS = (
    f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT_MS}"
    f" -c idle_in_transaction_session_timeout={STATEMENT_TIMEOUT_MS}"
)
SESSION_SQL = "SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
#: Name of the server-side cursor that streams the embeddings (roughly 200 MB for 50,000 1024-dim photos).
EMBEDDINGS_CURSOR = "constellation_embeddings"


class SourceError(RuntimeError):
    """The source could not produce an extract. The message names what failed, never a value or a setting."""


def connect(environ: Mapping[str, str] | None = None) -> Any:
    """One read-only psycopg connection from the libpq environment (``PGHOST``, ``PGPORT``, ``PGDATABASE``,
    ``PGUSER``, ``PGPASSWORD``), in autocommit until :func:`read_extract` opens its transaction."""
    import psycopg

    env = os.environ if environ is None else environ
    missing = [k for k in REQUIRED_ENV if not env.get(k)]
    if missing:
        raise SourceError(f"not set: {', '.join(missing)} (the libpq environment variables)")
    try:
        return psycopg.connect(
            application_name=APPLICATION_NAME,
            connect_timeout=CONNECT_TIMEOUT_S,
            options=CONNECTION_OPTIONS,
            autocommit=True,
        )
    except psycopg.Error as exc:
        # libpq's message names the host and port; `from None` keeps it (and the frame holding it) out of the log.
        raise SourceError(
            f"connecting to Immich's Postgres failed ({type(exc).__name__}); is Immich running, and did "
            "starlightbox-setup run (or are the database settings right)?"
        ) from None


# ---------------------------------------------------------------------------------------------------------------------
# Whose photos
# ---------------------------------------------------------------------------------------------------------------------

#: The settings of the server for the thumbnails (cli.py) and of the API. Here they are read also when a mount gives the
#: thumbnails: the key can still say whose it is.
KEY_ENV = ("STARLIGHTBOX_IMMICH_URL", "STARLIGHTBOX_IMMICH_API_KEY")
KEY_TIMEOUT_S = 15


@dataclass(frozen=True)
class Owner:
    """The account a build reads."""

    id: uuid.UUID = field(repr=False)  #: private: out of the repr, so out of every log
    chosen: bool  #: named by the setting or the API key; else it is the only account with photos
    alone: bool  #: no other account has a photo in this library


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The key must not travel to another address."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def owner_of_key(url: str, key: str) -> uuid.UUID | None:
    """The account of an Immich API key, or None when the key may not ask (it lacks ``user.read``).

    Raises :class:`SourceError` when Immich gives no usable answer: the photos of the only account in the library could
    then be those of somebody else than the key's owner.
    """
    # No proxy from the environment either.
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        request = urllib.request.Request(f"{url.rstrip('/')}/api/users/me", headers={"x-api-key": key})
        with opener.open(request, timeout=KEY_TIMEOUT_S) as answer:
            owner = immich.owner_in_answer(answer.read(1 << 20))
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            return None
        why = "refuses the API key" if exc.code == 401 else "gave no answer"
        raise SourceError(f"Immich {why} to whose key it is (status {exc.code})") from None
    except (OSError, ValueError, http.client.HTTPException) as exc:  # the type only: a message may hold the key
        raise SourceError(f"Immich did not say whose API key it is ({type(exc).__name__}); is it running?") from None
    if owner is None:
        raise SourceError(
            "Immich's answer to whose API key it is has no account in it; is STARLIGHTBOX_IMMICH_URL right?"
        )
    return owner


def key_sees(url: str, key: str, asset: uuid.UUID) -> bool:
    """Whether Immich gives the thumbnail of ``asset`` for this key: one GET, for which ``asset.view`` is enough.

    Raises :class:`SourceError` when the answer says nothing about the account.
    """
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    address = f"{url.rstrip('/')}/api/assets/{asset}/thumbnail?size=thumbnail&edited=true"
    try:
        request = urllib.request.Request(address, headers={"x-api-key": key})
        with opener.open(request, timeout=KEY_TIMEOUT_S) as answer:
            if answer.headers.get_content_maintype() == "image":
                return True
            status = answer.status
    except urllib.error.HTTPError as exc:
        # In JSON, as Immich answers: the photo is not this account's, or gone. A proxy's page says nothing.
        if exc.code in (400, 404) and exc.headers.get_content_type() == "application/json":
            return False
        if exc.code == 401:
            raise SourceError("Immich refuses the API key (status 401)") from None
        if exc.code == 403:
            raise SourceError(
                "the API key may not say whose it is and may not show a photo either: give it the permissions "
                f"user.read and asset.view, or set {immich.OWNER_ENV} to the id of the account to show"
            ) from None
        status = exc.code
    except (OSError, ValueError, http.client.HTTPException) as exc:  # the type only: a message may hold the key
        raise SourceError(f"Immich gave no answer about a photo ({type(exc).__name__}); is it running?") from None
    raise SourceError(f"Immich gave no answer about a photo (status {status}); is STARLIGHTBOX_IMMICH_URL right?")


def prove_key(
    cur: Any, url: str, key: str, owner: uuid.UUID, sees: Callable[[str, str, uuid.UUID], bool] = key_sees
) -> None:
    """Raise :class:`SourceError` unless the key sees the photos of ``owner``. For a key that may not say whose it is:
    without this a new key of an account without photos would give the library of somebody else.

    The key of a partner with whom ``owner`` shares the timeline sees them too. Only ``user.read`` tells them apart.
    """
    photos = immich.proof_photos(cur, owner)
    if not photos:  # the same words as read_extract and points.py, because nothing else is wrong
        waiting = immich.count_waiting(cur, owner)
        if waiting:
            raise SourceError(
                f"no photo has an embedding yet and {waiting} are waiting: Immich is still computing them"
            )
        raise SourceError("there is no photo to make a map of")
    seen = 0
    for i, photo in enumerate(photos):
        seen += sees(url, key, photo)
        if seen >= immich.proof_enough(len(photos)):
            return
        if seen + len(photos) - i - 1 < immich.proof_enough(len(photos)):
            break
    raise SourceError(
        "the API key may not say whose it is, and it does not see the photos of the only account that has any: give it "
        f"the permission user.read, or set {immich.OWNER_ENV} to the id of the account to show"
    )


def find_owner(
    cur: Any,
    environ: Mapping[str, str] | None = None,
    ask: Callable[[str, str], uuid.UUID | None] = owner_of_key,
    sees: Callable[[str, str, uuid.UUID], bool] = key_sees,
) -> Owner:
    """The account to build for (module docstring). Raises :class:`SourceError` when nobody can tell."""
    env = settings_env(os.environ if environ is None else environ, warn=False)
    try:
        wanted = immich.owner_setting(env)
    except immich.OwnerUnknown as exc:
        raise SourceError(str(exc)) from None
    how = immich.OWNER_ENV
    url, key = (env.get(name, "").strip() for name in KEY_ENV)
    silent_key = False
    if wanted is None and url and key:
        # The clients below refuse such a header with an error that names the wrong cause.
        if not (key.isascii() and key.isprintable()) or " " in key:
            raise SourceError(f"{KEY_ENV[1]} holds a character that no API key has")
        wanted, how = ask(url, key), "the API key"
        silent_key = wanted is None
    owners = immich.owners(cur)
    if wanted is not None:
        if wanted not in owners:
            raise SourceError(f"the account of {how} has no photo in this library; nothing to build")
        log.info("account: from %s; %d account(s) have photos in this library", how, len(owners))
        return Owner(wanted, chosen=True, alone=len(owners) == 1)
    if not owners:
        raise SourceError("there is no photo in this library yet")
    if len(owners) > 1:
        raise SourceError(
            f"{len(owners)} accounts have photos in this library and none is chosen: set {immich.OWNER_ENV} to the id "
            "of the account to show, or give the API key the permission user.read"
        )
    if silent_key:
        prove_key(cur, url, key, owners[0], sees)
    return Owner(owners[0], chosen=False, alone=True)


# ---------------------------------------------------------------------------------------------------------------------
# Immich's version
# ---------------------------------------------------------------------------------------------------------------------

#: For the whole question, the name lookup too. A build waits no longer, however slowly the answer drips in.
VERSION_TIMEOUT_S = 5.0
VERSION_BYTES = 4096


def _ask_version(url: str) -> immich.Version | str | None:
    """Immich's version, the type of the error, or None for an answer that is no version."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"{url.rstrip('/')}{immich.VERSION_PATH}", timeout=VERSION_TIMEOUT_S) as answer:
            return immich.version_in_answer(answer.read(VERSION_BYTES))
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return type(exc).__name__


def server_version(environ: Mapping[str, str] | None = None) -> immich.Version | None:
    """The version of the Immich server at ``STARLIGHTBOX_IMMICH_URL``, asked without a key. None without that setting
    or without a usable answer: nothing depends on it, so this never raises."""
    env = settings_env(os.environ if environ is None else environ, warn=False)
    url = env.get(KEY_ENV[0], "").strip()
    if not url:
        return None
    said: list[immich.Version | str | None] = []
    # In a thread, because urllib's own timeout starts again at every byte. A late answer is not read any more.
    asking = threading.Thread(target=lambda: said.append(_ask_version(url)), name="immich-version", daemon=True)
    asking.start()
    asking.join(VERSION_TIMEOUT_S)
    version = said[0] if said else "TimeoutError"
    if not isinstance(version, tuple):
        log.info("immich: it did not say its version (%s)", version or "another answer")
        return None
    note = "" if immich.version_tested(version) else "; not a version this app was tested with, the build goes on"
    log.info("immich: version %s%s", immich.version_text(version), note)
    return version


# ---------------------------------------------------------------------------------------------------------------------
# The last map, for a part that is gone
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(eq=False)
class LastMap:
    """What the current snapshot says about its photos. It holds the photos of the account that is read now, or it is
    not loaded at all (the caller's job)."""

    folder: Path
    manifest: dict[str, Any] = field(repr=False)
    ids: np.ndarray  #: (n, 16) uint8, per point
    folded: np.ndarray  #: (f, 16) uint8, the exact copies, and
    winner: np.ndarray  #: (f,) the point each of them is folded into

    @classmethod
    def load(cls, snapshots: Path) -> LastMap | None:
        """The snapshot ``current`` points at; None without one that can be read."""
        try:
            name = str((snapshots / "current").readlink())
            if not VERSION_PATTERN.fullmatch(name):
                return None
            folder = snapshots / name
            manifest = check_snapshot(folder)
            files = manifest["files"]
            ids = read_sections(read_file(folder, manifest, "ids.bin"), files["ids.bin"])["ids"]
            copies = read_sections(read_file(folder, manifest, "copies.bin"), files["copies.bin"])
        except (OSError, SnapshotError) as exc:
            log.warning("the last map cannot be read (%s); nothing is kept of it", type(exc).__name__)
            return None
        return cls(
            folder,
            manifest,
            np.frombuffer(bytes(ids), np.uint8).reshape(-1, 16),
            np.frombuffer(bytes(copies["folded"]), np.uint8).reshape(-1, 16),
            np.asarray(copies["winner"], dtype=np.int64),
        )

    def _sections(self, name: str) -> dict[str, Any]:
        return read_sections(read_file(self.folder, self.manifest, name), self.manifest["files"][name])

    def _dictionary(self, name: str) -> list[dict[str, str | None]]:
        return self.manifest["dictionaries"][name]

    def _people(self) -> tuple[np.ndarray, np.ndarray]:
        csr = self._sections("people.bin")
        return np.asarray(csr["offsets"], dtype=np.int64), np.asarray(csr["indices"], dtype=np.int64)

    def points_of(self, ids: Iterable[bytes]) -> np.ndarray:
        """The point that showed each photo, itself or as its exact copy; -1 for one that was not on the map."""
        row = {raw.tobytes(): int(w) for raw, w in zip(self.folded, self.winner, strict=True)}
        row.update((raw.tobytes(), i) for i, raw in enumerate(self.ids))
        return np.array([row.get(raw, -1) for raw in ids], dtype=np.int64)

    def known(self, without: Collection[str] = ()) -> list[uuid.UUID]:
        """The photos that were on the map, but not those with one of the people ``without`` (keys of §4.4)."""
        out = np.zeros(self.ids.shape[0], dtype=bool)
        if without:
            wanted = [i for i, person in enumerate(self._dictionary("people")) if person["key"] in without]
            offsets, indices = self._people()
            point = np.repeat(np.arange(self.ids.shape[0]), np.diff(offsets))
            out[point[np.isin(indices, wanted)]] = True
        rows = (*self.ids[~out], *self.folded[~out[self.winner]])
        return [uuid.UUID(bytes=raw.tobytes()) for raw in rows]

    def file_sizes(self, ids: Iterable[bytes]) -> np.ndarray:
        """Made-up sizes with which :mod:`~constellation_builder.copies` finds the copies of the last map again: one per
        group, and -1 (unknown) for a photo that had none. Without them each copy would be a star of its own."""
        point = self.points_of(ids)
        grouped = np.isin(point, self.winner) & (point >= 0)
        return np.where(grouped, point + 1, -1).astype(np.int64)

    def restore(self, table: PointTable, off: Collection[str]) -> PointTable:
        """``table`` with what the last map says of the parts in ``off``. A photo that is new since then has nothing."""
        at = self.points_of(raw.tobytes() for raw in table.ids)
        on_map = at >= 0
        columns = self._sections("points.bin")
        changes: dict[str, Any] = {}

        def column(name: str, dictionary: str) -> None:
            old = np.asarray(columns[name], dtype=np.int64)
            values = np.where(on_map, old[at] if old.size else NONE, NONE)
            entries, index = _still_used(self._dictionary(dictionary), values[values != NONE])
            changes[dictionary] = entries
            changes[name] = np.where(values != NONE, index[np.minimum(values, index.size - 1)], NONE).astype(np.uint16)

        if "places" in off:
            for name in ("lat", "lon"):
                old = np.asarray(columns[name], dtype=np.float32)
                changes[name] = np.where(on_map, old[at] if old.size else np.nan, np.nan).astype(np.float32)
            gps = np.where(np.isfinite(changes["lat"]), FLAG_GPS, 0).astype(np.uint8)
            changes["flags"] = (table.flags & np.uint8(0xFF ^ FLAG_GPS)) | gps
            column("city", "cities")
            column("country", "countries")
        if "cameras" in off:
            column("camera", "cameras")
        if "captions" in off:
            captions = read_captions(read_file(self.folder, self.manifest, "captions.json.gz"), self.ids.shape[0])
            changes["captions"] = [captions[i] if i >= 0 else None for i in at]
        if "faces" in off:
            offsets, indices = self._people()
            each = [indices[offsets[i] : offsets[i + 1]] if i >= 0 else indices[:0] for i in at]
            all_of_them = np.concatenate(each) if each else indices[:0]
            changes["people"], index = _still_used(self._dictionary("people"), all_of_them)
            changes["people_indices"] = index[all_of_them].astype(np.uint16)
            changes["people_offsets"] = np.cumsum([0, *(e.size for e in each)]).astype(np.uint32)
            primary = np.asarray(columns["primaryPerson"], dtype=np.int64)
            values = np.where(on_map, primary[at] if primary.size else NONE, NONE)
            changes["primary_person"] = np.where(
                values != NONE, index[np.minimum(values, index.size - 1)], NONE
            ).astype(np.uint16)
        log.info("kept from the last map: %s, for %d of %d points", ", ".join(sorted(off)), on_map.sum(), table.n)
        return replace(table, **changes)


def _still_used(
    entries: list[dict[str, str | None]], values: np.ndarray
) -> tuple[list[dict[str, str | None]], np.ndarray]:
    """The dictionary entries among ``values`` in their old order (by key), and the new index of each old one."""
    used = np.unique(values)
    index = np.zeros(max(len(entries), 1), dtype=np.int64)
    index[used] = np.arange(used.size)
    return [entries[i] for i in used], index


@dataclass(frozen=True)
class Before:
    """What a build knows from before, for the parts that are off (:data:`constellation_core.immich.OPTIONAL_PARTS`)."""

    off: frozenset[str] = frozenset()  #: as the build started; it must not change while it reads
    last: LastMap | None = None
    since: datetime | None = None  #: when the last map was made that still had its stacks


NOTHING_BEFORE = Before()


def rules_held(facts: immich.SchemaFacts, rules: Rules) -> frozenset[str]:
    """The parts that are off while a source rule needs them."""
    needed = {"albums": rules.albums, "faces": rules.people}
    return frozenset(part for part, those in needed.items() if those and part in facts.off)


def hold_back(ex: immich.Exclusion, facts: immich.SchemaFacts, rules: Rules, before: Before) -> immich.Exclusion:
    """``ex``, and only the photos that may be shown without the parts that are off
    (:func:`constellation_core.immich.held_back`)."""
    held = rules_held(facts, rules)
    if not held and "stacks" not in facts.off:
        return ex
    if held and before.last is None:
        # Never without the rule: its photos would be on the first map there is.
        may_not = any(facts.off[part] == immich.NO_RIGHT for part in held)
        raise SourceError(
            f"a rule in Sources needs the {' and the '.join(sorted(held))}, which "
            + (
                "the app may not read: give the right back the way it was given"
                if may_not
                else "this version of Immich has elsewhere"
            )
        )
    known = [] if before.last is None else before.last.known(rules.people if "faces" in held else ())
    if "stackId" in facts.columns.get("asset", {}):
        return immich.held_back(ex, known, rules=bool(held), stacks=True)
    return immich.held_back(ex, known, rules=bool(held), stacks=False, since=before.since)


# ---------------------------------------------------------------------------------------------------------------------


def load_extract(rules: Rules = NO_RULES) -> Extract:
    """Connect, read, close: the whole source in one call."""
    conn = connect()
    try:
        return read_extract(conn, rules)
    finally:
        conn.close()


def with_rules(signature: str, rules: Rules, albums: bool = True) -> str:
    """The change signature with the source rules in it: new rules make ``--if-changed`` build again. Without
    rules it is Immich's signature unchanged, so a deploy of this code alone forces no build. ``albums``: they can be
    read; that matters only to a rule on one."""
    if rules.empty:
        return signature
    return f"{signature};sources={rules.digest()}" + (";albums=off" if rules.albums and not albums else "")


def exclusion_for(cur: Any, rules: Rules) -> immich.Exclusion:
    """The rules as SQL, after checking whether the role can read albums when an album rule needs it. Logs the number
    of rules per kind, never a rule."""
    album = immich.album_access(cur) if rules.albums else None
    ex = immich.rules_exclusion(rules, album, faces="faces" not in immich.parts_off(cur))
    if not rules.empty:
        log.info("sources: leaving out by %s", ", ".join(f"{n} {kind}" for kind, n in rules.counts().items() if n))
    if ex.albums_dropped:
        log.warning(
            "sources: %d album rule(s) cannot be asked: no SELECT on album and album_asset; only photos of the last "
            "map stay",
            ex.albums_dropped,
        )
    if ex.people_dropped:
        log.warning(
            "sources: %d rule(s) on people cannot be asked: faces are off; only photos of the last map stay",
            ex.people_dropped,
        )
    return ex


def read_extract(
    conn: Any, rules: Rules = NO_RULES, owner: uuid.UUID | None = None, before: Before | None = None
) -> Extract:
    """Check the schema, then read everything a build needs into a validated :class:`Extract`.

    ``conn`` is a psycopg connection in autocommit (as :func:`connect` returns it). ``rules`` are the source rules:
    what they leave out is not read at all. ``owner`` is the account to read; without it :func:`find_owner`
    looks for one. ``before`` is for the parts that are off; without it nothing is known. Raises
    :class:`constellation_core.immich.SchemaError` when the schema check fails, before any table is read.
    """
    t0 = time.perf_counter()
    with conn.cursor() as cur:
        immich.execute(cur, SESSION_SQL)
        try:
            facts = immich.check_schema(cur, build=True)
        except immich.SchemaError as exc:
            log.error("Immich schema check failed (%d checks); nothing was read", len(exc.failures))
            raise
        width = facts.embedding_width
        assert width is not None  # the schema check refuses a column without a usable width
        if owner is None:
            owner = find_owner(cur).id
        if before is not None and before.off != set(facts.off):
            raise SourceError("Immich changed its tables just now; the next build looks again")
        before = before or NOTHING_BEFORE
        ex = hold_back(exclusion_for(cur, rules), facts, rules, before)
    log.info("schema check passed in %.2f s; embeddings are %d wide", time.perf_counter() - t0, width)

    # One transaction (repeatable read, read only, from SESSION_SQL), so every query sees the same snapshot.
    conn.autocommit = False
    try:
        t1 = time.perf_counter()
        with conn.cursor() as cur:
            signature = with_rules(immich.change_signature(cur, owner), rules, "albums" not in facts.off)
            waiting = immich.count_waiting(cur, owner, ex)
            cols = _assets(immich.iter_assets(cur, owner, ex))
            people = immich.fetch_people(cur, owner)
            faces = list(immich.iter_faces(cur, owner, ex))
        t2 = time.perf_counter()
        # Binary, so the embedding arrives as pgvector bytes; server-side, so large libraries stream in batches.
        with conn.cursor(name=EMBEDDINGS_CURSOR, binary=True) as cur:
            embedding = _embeddings(immich.iter_embeddings(cur, owner, ex), cols["id"], width)
        t3 = time.perf_counter()
    finally:
        conn.rollback()  # nothing to commit: end the read-only transaction
        conn.autocommit = True

    if not cols["id"] and waiting:
        # Immich empties smart_search when its model changes, and Postgres shows the table as empty to a transaction
        # that started just before a rewrite of the column. Either way this is no library without photos.
        raise SourceError(
            f"no photo has an embedding yet and {waiting} are waiting: Immich is still computing them (Smart Search, "
            "in Immich's job queue), or it was never started; nothing to build until then"
        )

    face_asset, face_person, face_area, person_keys, person_names = _faces(faces, people, cols["id"])
    extract = Extract(
        ids=np.array([np.frombuffer(u.bytes, np.uint8) for u in cols["id"]], dtype=np.uint8).reshape(-1, 16),
        embedding=embedding,
        video=np.array(cols["video"], dtype=np.bool_),
        favourite=np.array(cols["favourite"], dtype=np.bool_),
        archived=np.array(cols["archived"], dtype=np.bool_),
        duplicate=np.array(cols["duplicate"], dtype=np.bool_),
        local_time=_required_int(cols["local_time"], "local_time"),
        created_at=_required_int(cols["created_at"], "created_at"),
        file_size=(
            before.last.file_sizes(u.bytes for u in cols["id"])
            if "cameras" in facts.off and before.last is not None
            else np.array([-1 if v is None else v for v in cols["file_size"]], dtype=np.int64)
        ),
        # Immich's sizes as stored; a missing or negative one is 0, which the aspect rule reads as unknown (§5).
        width=np.array([0 if v is None or v < 0 else v for v in cols["width"]], dtype=np.int32),
        height=np.array([0 if v is None or v < 0 else v for v in cols["height"]], dtype=np.int32),
        lat=np.array([np.nan if v is None else v for v in cols["lat"]], dtype=np.float64),
        lon=np.array([np.nan if v is None else v for v in cols["lon"]], dtype=np.float64),
        city=cols["city"],
        state=cols["state"],
        country=cols["country"],
        make=cols["make"],
        model=cols["model"],
        caption=cols["caption"],
        thumbhash=[None if v is None else bytes(v) for v in cols["thumbhash"]],
        thumb_path=cols["thumb_path"],
        thumb_updated=cols["thumb_updated"],
        face_asset=face_asset,
        face_person=face_person,
        face_area=face_area,
        person_keys=person_keys,
        person_names=person_names,
        waiting=waiting,
        signature=signature,
    )
    extract.validate()
    log.info(
        "read %d assets (%.2f s), %d embeddings (%.2f s), %d faces of %d people, %d waiting; %.2f s in all",
        extract.n,
        t2 - t1,
        extract.n,
        t3 - t2,
        extract.n_faces,
        extract.n_people,
        waiting,
        time.perf_counter() - t0,
    )
    return extract


# --------------------------------------------------------------------------------------------------------------------


def _uuid(value: Any, what: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise SourceError(f"{what}: not a UUID") from None


def _assets(rows: Any) -> dict[str, list[Any]]:
    cols: dict[str, list[Any]] = {name: [] for name in immich.ASSET_COLUMNS}
    for row in rows:
        if len(row) != len(immich.ASSET_COLUMNS):
            raise SourceError("assets: unexpected number of columns")
        for name, value in zip(immich.ASSET_COLUMNS, row, strict=True):
            cols[name].append(value)
    cols["id"] = [_uuid(v, "assets.id") for v in cols["id"]]
    return cols


def _required_int(values: list[Any], name: str) -> np.ndarray:
    if any(v is None for v in values):
        raise SourceError(f"{name}: NULL in a visible asset")
    return np.array(values, dtype=np.int64)


def parse_vector(raw: Any, width: int = EMBEDDING_DIM) -> np.ndarray:
    """One ``smart_search.embedding`` of ``width`` numbers as float32, from pgvector's binary format or its text form
    ``[x,y,…]``. ``width`` is the column's (:func:`constellation_core.immich.embedding_width`); any other is an error.

    Both binary formats start with int16 dim and int16 unused. ``vector`` (Immich v3) goes on with big-endian
    float32s, ``halfvec`` (from v4) with big-endian float16s. With the width fixed, the length alone tells them
    apart, so nothing is guessed from the values.
    """
    if isinstance(raw, str):
        vec = np.array(raw.strip().strip("[]").split(","), dtype=np.float32)
    else:
        buf = bytes(raw)
        dim = int.from_bytes(buf[:2], "big")
        number = {4 + 4 * dim: ">f4", 4 + 2 * dim: ">f2"}.get(len(buf))
        if dim != width or number is None:
            raise SourceError(f"embedding: not {width} dimensions")
        vec = np.frombuffer(buf, dtype=number, count=dim, offset=4).astype(np.float32)
    if vec.shape != (width,):
        raise SourceError(f"embedding: not {width} dimensions")
    return vec


def _embeddings(rows: Any, ids: list[uuid.UUID], width: int) -> np.ndarray:
    """Fill an (n, width) matrix in asset order; both queries sort by id, so row j must be asset j."""
    out = np.empty((len(ids), width), dtype=np.float32)
    j = -1
    for j, (asset_id, raw) in enumerate(rows):
        if j >= len(ids) or _uuid(asset_id, "embeddings.id") != ids[j]:
            raise SourceError("embeddings: rows do not line up with the assets")
        out[j] = parse_vector(raw, width)
    if j + 1 != len(ids):
        raise SourceError("embeddings: fewer rows than assets")
    return out


def _faces(
    faces: list[tuple[Any, ...]], people: list[tuple[Any, ...]], ids: list[uuid.UUID]
) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[str], list[str | None]]:
    """Counted faces as rows of the extract; ``person_keys`` lists only people with a face here, in key order."""
    row_of = {u: i for i, u in enumerate(ids)}
    name_of: dict[tuple[uuid.UUID, uuid.UUID], str | None] = {
        (_uuid(o, "people.ownerId"), _uuid(g, "people.personGroupId")): name for o, g, name in people
    }
    keyed = []
    for asset_id, owner, group, area in faces:
        row = row_of.get(_uuid(asset_id, "faces.assetId"))
        if row is None:
            raise SourceError("faces: a face of an asset that is not in the extract")
        person = (_uuid(owner, "faces.ownerId"), _uuid(group, "faces.personGroupId"))
        if person not in name_of:
            raise SourceError("faces: a face of a person that is not in the people list")
        keyed.append((row, person, 0.0 if area is None else float(area)))
    # UUID order is byte order, and the key text of canonical UUIDs sorts the same way (snapshot.md §4.4, §6).
    used = sorted({person for _, person, _ in keyed})
    index = {person: i for i, person in enumerate(used)}
    return (
        np.array([r for r, _, _ in keyed], dtype=np.int32),
        np.array([index[p] for _, p, _ in keyed], dtype=np.int32),
        np.array([a for _, _, a in keyed], dtype=np.float64),
        [f"p:{o}:{g}" for o, g in used],
        [name_of[p] for p in used],
    )

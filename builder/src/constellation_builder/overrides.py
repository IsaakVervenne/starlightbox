"""The hand-edited override file: rename a constellation, or mute it.

Format: ``docs/specs/overrides.md``. TOML, one table per constellation key::

    ["k:12"]
    name = "Blurred and blank shots"
    hide = true

The builder reads the file and never writes it. Reading forgives: a missing file is no overrides, a syntax error
ignores the whole file, and a bad entry ignores only that entry. Every problem is one log line that names the line, the
key or the field, never a value: an override's name is somebody's own text and stays out of the logs (AGENTS.md, private
data).
"""

from __future__ import annotations

import logging
import re
import tomllib
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from constellation_builder.names import NAME_MAX_CHARS

log = logging.getLogger(__name__)

#: ``k:<id>`` with ``id`` a positive integer without leading zeros (snapshot.md §11.2). Nine digits at most: ids
#: count up by one per new cluster, and a longer run of digits would make ``int()`` refuse past 4,300 digits.
KEY_RE = re.compile(r"k:([1-9][0-9]{0,8})")
FIELDS = ("name", "dim", "hide")
#: A hand-edited file of a few hundred entries is a few kB; anything this big is not an override file.
MAX_FILE_BYTES = 1 << 20
# A bad key is repeated in its log line only when it has the shape of a mistyped id ("12", "k:012", "c:12"). An unknown
# field is repeated only when it is a near miss of a known field or a field name people are likely to try ("colour",
# "muted"): any other word may be a place or a name typed in the wrong place, so it is reported by its length only.
_SHOW_KEY_RE = re.compile(r"[A-Za-z]{0,2}[:_-]?[0-9]{0,12}")
_LIKELY_FIELDS = ("color", "colour", "hidden", "label", "mute", "muted", "rename", "title")
_SHOW_FIELD_RE = re.compile(
    "|".join(re.escape(f) for f in _LIKELY_FIELDS + tuple(f"{f}s" for f in FIELDS) + tuple(f.upper() for f in FIELDS))
)

NAME_SOURCE_CTFIDF = "ctfidf"
NAME_SOURCE_OVERRIDE = "override"


@dataclass(frozen=True)
class Override:
    """One valid entry of the file."""

    name: str | None = None  #: trimmed, 1 to 200 characters; ``None`` keeps the c-TF-IDF name
    dim: bool = False
    hide: bool = False

    @property
    def muted(self) -> bool:
        # snapshot.md §11.5: "dim" and "hide" both become the one `muted` flag.
        return self.dim or self.hide


@dataclass(frozen=True)
class Named:
    """A constellation's dictionary fields after the overrides (snapshot.md §11.2)."""

    name: str | None
    name_source: str | None  #: "ctfidf", "override", or None exactly when ``name`` is None
    muted: bool


def load_overrides(path: str | Path) -> dict[int, Override]:
    """The valid entries of the override file at ``path``, by constellation id.

    A missing file → ``{}`` without a log line (no overrides is the normal case). An unreadable file, a file that is
    not UTF-8 or a TOML syntax error → ``{}`` and one log line. A bad entry → left out, one log line each.
    """
    try:
        with Path(path).open("rb") as f:
            raw = f.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return {}
    except OSError as e:
        log.warning("overrides: cannot read the file (%s); no overrides apply", type(e).__name__)
        return {}
    if len(raw) > MAX_FILE_BYTES:
        log.warning("overrides: the file is over %d bytes; no overrides apply", MAX_FILE_BYTES)
        return {}
    try:
        # utf-8-sig: an editor's byte order mark is not a syntax error.
        doc = tomllib.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        log.warning("overrides: the file is not UTF-8; no overrides apply")
        return {}
    except tomllib.TOMLDecodeError as e:
        # The message can quote the file's text in later Pythons; keep only where it went wrong.
        where = re.search(r"at line (\d+)", str(e))
        at = f"at line {where.group(1)}" if where else "at the end of the file"
        log.warning("overrides: syntax error %s; the whole file is ignored", at)
        return {}
    except RecursionError:
        # tomllib recurses per nested array or inline table; a few thousand levels exhaust the stack.
        log.warning("overrides: the file nests too deep; the whole file is ignored")
        return {}

    out: dict[int, Override] = {}
    for key, entry in doc.items():
        cid = _parse_key(key)
        if cid is None:
            log.warning('overrides: bad key %s (expected "k:<id>"); entry ignored', _shown(key, _SHOW_KEY_RE))
            continue
        if not isinstance(entry, dict):
            log.warning("overrides: %s is not a table; entry ignored", key)
            continue
        override = _parse_entry(key, entry)
        if override is not None:
            out[cid] = override
    return out


def apply_overrides(
    names: Mapping[int, str | None],
    overrides: Mapping[int, Override],
    predecessors: Mapping[int, Sequence[int]] | None = None,
) -> dict[int, Named]:
    """The final name, ``nameSource`` and ``muted`` of every constellation in ``names`` (its c-TF-IDF name or None).

    An override with a name replaces the name and sets ``nameSource: "override"``; ``dim`` or ``hide`` sets ``muted``.
    A constellation without an entry of its own uses the entry of its nearest predecessor that has one
    (``predecessors``: id → older ids, nearest first; a refit that gave it a fresh id at Jaccard ≥ 0.3, ADR 0007). The
    whole entry applies, never a mix of two. Overrides no constellation uses are counted in one log line: their
    constellation lost its match in a refit (snapshot.md §11.5), and whoever wrote them may want to re-key them.
    """
    predecessors = predecessors or {}
    out: dict[int, Named] = {}
    used: set[int] = set()
    inherited = 0
    for cid, name in names.items():
        key = next((k for k in (cid, *predecessors.get(cid, ())) if k in overrides), None)
        o = overrides[key] if key is not None else None
        if key is not None:
            used.add(key)
            inherited += key != cid
        if o is not None and o.name is not None:
            out[cid] = Named(o.name, NAME_SOURCE_OVERRIDE, o.muted)
        else:
            out[cid] = Named(name, NAME_SOURCE_CTFIDF if name is not None else None, o.muted if o else False)
    if inherited:
        log.info("overrides: %d applied through an older id (a refit's looser match)", inherited)
    orphans = sum(1 for cid in overrides if cid not in used)
    if orphans:
        log.info("overrides: %d override%s without a constellation", orphans, "" if orphans == 1 else "s")
    return out


def _shown(text: str, shape: re.Pattern[str]) -> str:
    """``text`` quoted for a log line when it has ``shape``; otherwise only its length."""
    if text and shape.fullmatch(text):
        return repr(text)
    return f"({len(text)} characters, not shown)"


def _parse_key(key: str) -> int | None:
    m = KEY_RE.fullmatch(key)
    return int(m.group(1)) if m else None


def _parse_entry(key: str, entry: dict) -> Override | None:
    for field in entry:
        if field not in FIELDS:
            log.warning("overrides: %s has an unknown field %s; entry ignored", key, _shown(field, _SHOW_FIELD_RE))
            return None
    name = entry.get("name")
    if name is not None:
        if not isinstance(name, str):
            log.warning("overrides: %s field name is not a string; entry ignored", key)
            return None
        name = name.strip()
        if not 1 <= len(name) <= NAME_MAX_CHARS:
            log.warning(
                "overrides: %s field name must be 1-%d characters after trimming; entry ignored", key, NAME_MAX_CHARS
            )
            return None
        if any(unicodedata.category(c) == "Cc" for c in name):
            # A tab, newline or NUL inside a label is a paste accident, and the UI draws a name on one line.
            log.warning("overrides: %s field name has a control character; entry ignored", key)
            return None
    flags = {}
    for field in ("dim", "hide"):
        value = entry.get(field, False)
        if not isinstance(value, bool):
            log.warning("overrides: %s field %s is not true or false; entry ignored", key, field)
            return None
        flags[field] = value
    return Override(name=name, **flags)

"""Reader and check for snapshot format 1, as specified in ``docs/specs/snapshot.md``.

Standard library only: the manifest check is hand-written (snapshot.md §13.2), so the API that runs it stays small.
The JSON Schema in ``docs/specs/manifest.schema.json`` is a test oracle, not a dependency.

Every failure raises :class:`SnapshotError`, which names the rule of snapshot.md §13.2 that failed and never a value
from the data (a caption, a name, a UUID), so the message is safe for a log.

Also here, because the builder needs the same definitions: the section packer (§1), the dictionary keys and names
(§4.4) and ``thumbVersion`` (§5).
"""

from __future__ import annotations

import array
import gzip
import hashlib
import json
import math
import re
import sys
import unicodedata
import zlib
from collections.abc import Mapping, Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any

FORMAT = 1
#: "None" in every uint16 dictionary column (§1).
NONE = 0xFFFF
#: Entries per dictionary: indices 0..65,533 (§4.3, §12).
MAX_ENTRIES = 65_534
MAX_UINT32 = 0xFFFF_FFFF
MAX_NAME = 200
MAX_COPIES = 255

FLAG_VIDEO = 0x01
FLAG_FAVOURITE = 0x02
FLAG_GPS = 0x04
FLAG_DUPLICATE = 0x08
FLAG_ARCHIVED = 0x10
FLAG_RESERVED = 0xE0

VERSION_PATTERN = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}")
_BUILT_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

#: dtype -> (array type code, bytes per value). uint8 sections are handed out as ``bytes``.
DTYPES: dict[str, tuple[str, int]] = {
    "float32": ("f", 4),
    "int32": ("i", 4),
    "uint32": ("I", 4),
    "uint16": ("H", 2),
    "uint8": ("B", 1),
}
for _code, _size in DTYPES.values():
    # array's "i" and "I" are C int: 4 bytes on every platform Python supports today, but say so if not.
    assert array.array(_code).itemsize == _size, f"array type {_code!r} is not {_size} bytes here"

#: points.bin, in file order (§5): name, dtype, components.
POINT_COLUMNS: tuple[tuple[str, str, int], ...] = (
    ("umap2", "float32", 2),
    ("umap3", "float32", 3),
    ("lat", "float32", 1),
    ("lon", "float32", 1),
    ("aspect", "float32", 1),
    ("date", "int32", 1),
    ("thumbVersion", "uint32", 1),
    ("primaryPerson", "uint16", 1),
    ("city", "uint16", 1),
    ("country", "uint16", 1),
    ("camera", "uint16", 1),
    ("constellation", "uint16", 1),
    ("strength", "uint8", 1),
    ("copies", "uint8", 1),
    ("flags", "uint8", 1),
)

#: uint16 column of points.bin -> its dictionary (§4.3).
DICTIONARY_COLUMNS: dict[str, str] = {
    "primaryPerson": "people",
    "city": "cities",
    "country": "countries",
    "camera": "cameras",
    "constellation": "constellations",
}

DICTIONARIES = ("constellations", "people", "cities", "countries", "cameras")

_KEY_PATTERNS: dict[str, re.Pattern[str]] = {
    "constellations": re.compile(r"k:[1-9][0-9]{0,9}"),
    "people": re.compile(rf"p:{_UUID}:{_UUID}"),
    "cities": re.compile(r"ci:[0-9a-f]{16}"),
    "countries": re.compile(r"co:[0-9a-f]{16}"),
    "cameras": re.compile(r"ca:[0-9a-f]{16}"),
}

#: The six data files in the order the builder writes them; ``manifest.json`` is the seventh (§2.1).
FILE_NAMES = ("points.bin", "people.bin", "ids.bin", "thumbhash.bin", "copies.bin", "captions.json.gz")
MANIFEST = "manifest.json"

# Section layout of each .bin (§4.2): name, dtype, components, count rule. The count rule is "n", "n+1", "folded",
# or None when the count follows from the data (offsets[n]) and is checked by rule 6.
_LAYOUTS: dict[str, tuple[tuple[str, str, int, str | None], ...]] = {
    "points.bin": tuple((name, dtype, comp, "n") for name, dtype, comp in POINT_COLUMNS),
    "people.bin": (("offsets", "uint32", 1, "n+1"), ("indices", "uint16", 1, None)),
    "ids.bin": (("ids", "uint8", 16, "n"),),
    "thumbhash.bin": (("offsets", "uint32", 1, "n+1"), ("bytes", "uint8", 1, None)),
    "copies.bin": (("folded", "uint8", 16, "folded"), ("winner", "uint32", 1, "folded")),
}

_TOP_FIELDS = ("format", "version", "builtAt", "builder", "counts", "fit", "strength", "files", "dictionaries")
_CONSTELLATION_FIELDS = ("key", "name", "nameSource", "muted", "size", "centroid2", "centroid3")
_SECTION_FIELDS = ("name", "dtype", "components", "offset", "count")

#: Relative tolerance of the centroid check (rule 9), with a floor of 1 so a mean near 0 is not held to 1e-4 of itself.
CENTROID_TOLERANCE = 1e-4


class SnapshotError(ValueError):
    """A snapshot breaks a rule of snapshot.md §13.2. The message names the rule, never a value from the data."""

    def __init__(self, rule: int, what: str) -> None:
        super().__init__(f"snapshot rule {rule}: {what}")
        self.rule = rule


def _fail(rule: int, what: str) -> None:
    raise SnapshotError(rule, what)


# --- packing and small helpers (shared with the builder and the fixture) ----------------------------------------------


def align8(x: int) -> int:
    return (x + 7) & ~7


def pack_sections(sections: Sequence[tuple[str, str, int, Any]]) -> tuple[bytes, list[dict[str, Any]]]:
    """Lay out ``(name, dtype, components, values)`` sections as §1 says; return the file and its manifest sections.

    ``values`` is a flat sequence of ``count * components`` numbers (or ``bytes`` for uint8). Little-endian, every
    offset a multiple of 8, zero padding, no trailing padding.
    """
    out = bytearray()
    table: list[dict[str, Any]] = []
    for name, dtype, components, values in sections:
        code = DTYPES[dtype][0]
        if len(values) % components:
            raise ValueError(f"section {name}: value count is not a multiple of {components}")
        offset = align8(len(out))
        out.extend(b"\x00" * (offset - len(out)))
        if dtype == "uint8":
            out.extend(bytes(values))
        else:
            arr = array.array(code, values)
            if sys.byteorder == "big":
                arr.byteswap()
            out.extend(arr.tobytes())
        table.append(
            {
                "name": name,
                "dtype": dtype,
                "components": components,
                "offset": offset,
                "count": len(values) // components,
            }
        )
    return bytes(out), table


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash16(*parts: str | None) -> str:
    """§4.4: the first 16 hex digits of SHA-256 over the NFC-normalised, trimmed parts joined with U+001F."""
    s = "\x1f".join((p or "").strip() for p in parts)
    return hashlib.sha256(unicodedata.normalize("NFC", s).encode("utf-8")).hexdigest()[:16]


def city_key(country: str | None, state: str | None, city: str | None) -> str:
    return "ci:" + hash16(country, state, city)


def country_key(country: str | None) -> str:
    return "co:" + hash16(country)


def camera_key(make: str | None, model: str | None) -> str:
    return "ca:" + hash16(make, model)


def camera_name(make: str | None, model: str | None) -> str | None:
    """§4.4: the display name of a camera, or None when make and model are both empty (``NO_CAMERA``)."""
    make, model = (make or "").strip(), (model or "").strip()
    if not make and not model:
        return None
    if not make or model.casefold().startswith(make.casefold()):
        return model
    if not model:
        return make
    return f"{make} {model}"


def thumb_version(updated_at: str) -> int:
    """§5: ``thumbVersion`` from the thumbnail row's ``updatedAt`` text (``YYYY-MM-DDTHH:MM:SS.ffffffZ``); never 0."""
    v = int.from_bytes(hashlib.sha256(updated_at.encode("utf-8")).digest()[:4], "little")
    return v or 1


def uuid_text(raw: bytes) -> str:
    """Canonical lower-case text of 16 UUID bytes in RFC 9562 order (§7)."""
    h = raw.hex()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def captions_bytes(captions: Sequence[str | None]) -> bytes:
    """§10: compact UTF-8 JSON, gzip level 9, mtime 0, no file name."""
    raw = json.dumps(list(captions), ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return gzip.compress(raw, compresslevel=9, mtime=0)


# --- reading --------------------------------------------------------------------------------------------------------


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("duplicate key")
    return out


def _strict_json(data: bytes) -> Any:
    # UTF-8 only (a BOM stays a character and json refuses it), no NaN/Infinity, no duplicate keys.
    return json.loads(data.decode("utf-8"), parse_constant=_reject_constant, object_pairs_hook=_no_duplicate_keys)


def load_manifest(folder: Path) -> Any:
    """Read ``folder/manifest.json``. Not checked yet: pass the result to :func:`check_manifest`."""
    try:
        data = (folder / MANIFEST).read_bytes()
    except OSError:
        _fail(1, "manifest.json cannot be read")
    try:
        return _strict_json(data)
    except ValueError:
        _fail(1, "manifest.json is not valid UTF-8 JSON")


def read_sections(data: bytes, entry: Mapping[str, Any]) -> dict[str, Sequence[Any]]:
    """One sequence per section of a checked manifest entry: ``bytes`` for uint8, ``array.array`` for the rest.

    Checks the byte layout as the reference reader of §15 does (size, offsets, nothing past the end).
    """
    if len(data) != entry["bytes"]:
        _fail(5, "file size differs from the manifest")
    out: dict[str, Sequence[Any]] = {}
    end = 0
    for s in entry["sections"]:
        code, size = DTYPES[s["dtype"]]
        if s["offset"] != align8(end):
            _fail(3, "section offset breaks the alignment rule")
        length = s["count"] * s["components"]
        start, end = s["offset"], s["offset"] + length * size
        if end > len(data):
            _fail(3, "section runs past the end of the file")
        if s["dtype"] == "uint8":
            out[s["name"]] = data[start:end]
        else:
            arr = array.array(code)
            arr.frombytes(data[start:end])
            if sys.byteorder == "big":
                arr.byteswap()
            out[s["name"]] = arr
    if end != len(data):
        _fail(3, "trailing bytes after the last section")
    return out


def read_file(folder: Path, manifest: Mapping[str, Any], name: str) -> bytes:
    """The bytes of one data file of a checked manifest, after rule 5 (size and SHA-256)."""
    try:
        data = (folder / name).read_bytes()
    except OSError:
        _fail(5, f"{name} cannot be read")
    entry = manifest["files"][name]
    if len(data) != entry["bytes"]:
        _fail(5, f"{name}: file size differs from the manifest")
    if sha256_hex(data) != entry["sha256"]:
        _fail(5, f"{name}: SHA-256 differs from the manifest")
    return data


def read_captions(data: bytes, n: int) -> list[str | None]:
    """Rule 12: the captions of ``captions.json.gz``, one per point."""
    try:
        captions = _strict_json(gzip.decompress(data))
    except (OSError, EOFError, zlib.error, ValueError):
        _fail(12, "captions.json.gz is not gzip of UTF-8 JSON")
    if not isinstance(captions, list) or len(captions) != n:
        _fail(12, "captions is not an array of n elements")
    for c in captions:
        if c is not None and (not isinstance(c, str) or not c):
            _fail(12, "a caption is neither a non-empty string nor null")
    return captions


# --- the manifest check (rules 1-4, no file reads) -------------------------------------------------------------------


def _is_int(v: Any) -> bool:
    return type(v) is int  # bool is an int subclass in Python, and JSON true is not a number


def _is_number(v: Any) -> bool:
    return type(v) in (int, float)


def _finite(v: int | float) -> bool:
    # A JSON integer too large for a float makes math.isfinite raise OverflowError; it is not a finite float either.
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def _object(value: Any, where: str, fields: Sequence[str], rule: int = 1) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(1, f"{where} is not an object")
    for f in fields:
        if f not in value:
            _fail(rule, f"{where} lacks {f}")
    if len(value) != len(fields):
        _fail(rule, f"{where} has an unknown field")
    return value


def _int(value: Any, where: str, low: int, high: int | None = None) -> int:
    if not _is_int(value) or value < low or (high is not None and value > high):
        _fail(1, f"{where} is not an integer in range")
    return value


def _name(value: Any, where: str, nullable: bool) -> None:
    if value is None and nullable:
        return
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_NAME:
        _fail(4, f"{where} name is not a string of 1-{MAX_NAME} characters" + (" or null" if nullable else ""))


def _check_files_table(files: Any, n: int, folded: int) -> None:
    if not isinstance(files, dict):
        _fail(1, "files is not an object")
    if sorted(files) != sorted(FILE_NAMES):
        _fail(3, "files does not have exactly the six data files")
    for name in FILE_NAMES:
        binary = name in _LAYOUTS
        entry = _object(
            files[name], f"files.{name}", ("bytes", "sha256", "sections") if binary else ("bytes", "sha256")
        )
        _int(entry["bytes"], f"files.{name}.bytes", 0)
        if not isinstance(entry["sha256"], str) or not _SHA256.fullmatch(entry["sha256"]):
            _fail(1, f"files.{name}.sha256 is not 64 lower-case hex digits")
        if not binary:
            continue
        sections = entry["sections"]
        if not isinstance(sections, list):
            _fail(1, f"files.{name}.sections is not an array")
        layout = _LAYOUTS[name]
        if len(sections) != len(layout):
            _fail(3, f"{name} does not have its {len(layout)} sections")
        end = 0
        for s, (want_name, want_dtype, want_comp, count_rule) in zip(sections, layout, strict=True):
            where = f"{name} section {want_name}"
            _object(s, where, _SECTION_FIELDS)
            # isinstance first: a list or object as dtype is unhashable and would raise TypeError on the dict test.
            if not isinstance(s["name"], str) or not isinstance(s["dtype"], str) or s["dtype"] not in DTYPES:
                _fail(1, f"{where} has a bad name or dtype")
            _int(s["components"], f"{where} components", 1)
            _int(s["offset"], f"{where} offset", 0)
            _int(s["count"], f"{where} count", 0)
            if (s["name"], s["dtype"], s["components"]) != (want_name, want_dtype, want_comp):
                _fail(3, f"{where}: name, dtype or components differ from §4.2")
            expected = {"n": n, "n+1": n + 1, "folded": folded, None: s["count"]}[count_rule]
            if s["count"] != expected:
                _fail(3, f"{where}: count differs from §4.2")
            if s["count"] > MAX_UINT32:
                _fail(3, f"{where}: count beyond the uint32 limit")
            if s["offset"] != align8(end):
                _fail(3, f"{where}: offset breaks the alignment rule")
            end = s["offset"] + s["count"] * s["components"] * DTYPES[s["dtype"]][1]
        if entry["bytes"] != end:
            _fail(3, f"files.{name}.bytes is not the end of the last section")


def _check_dictionaries(dicts: Any) -> None:
    dicts = _object(dicts, "dictionaries", DICTIONARIES)
    for name in DICTIONARIES:
        entries = dicts[name]
        if not isinstance(entries, list):
            _fail(1, f"dictionaries.{name} is not an array")
        if len(entries) > MAX_ENTRIES:
            _fail(4, f"dictionaries.{name} has more than {MAX_ENTRIES} entries")
        constellations = name == "constellations"
        fields = _CONSTELLATION_FIELDS if constellations else ("key", "name")
        previous: int | bytes | None = None
        for e in entries:
            _object(e, f"a {name} entry", fields)
            key = e["key"]
            if not isinstance(key, str) or not _KEY_PATTERNS[name].fullmatch(key):
                _fail(4, f"a {name} key does not match its pattern")
            # Unique and in the order of §4.3 in one test: constellations by id, the others by key bytes.
            order: int | bytes = int(key[2:]) if constellations else key.encode("utf-8")
            if previous is not None and order <= previous:  # type: ignore[operator]
                _fail(4, f"{name} keys are not unique and in §4.3 order")
            previous = order
            _name(e["name"], f"a {name}", nullable=name in ("people", "constellations"))
            if constellations:
                _check_constellation(e)


def _check_constellation(e: dict[str, Any]) -> None:
    if e["nameSource"] not in ("ctfidf", "override", None):
        _fail(1, "a constellation nameSource is not ctfidf, override or null")
    if (e["nameSource"] is None) != (e["name"] is None):
        _fail(4, "a constellation nameSource is not null exactly when its name is")
    if type(e["muted"]) is not bool:
        _fail(1, "a constellation muted is not a boolean")
    if not _is_int(e["size"]):
        _fail(1, "a constellation size is not an integer")
    if e["size"] < 1:
        _fail(4, "a constellation size is below 1")
    for field, length in (("centroid2", 2), ("centroid3", 3)):
        c = e[field]
        if not isinstance(c, list) or len(c) != length or not all(_is_number(x) for x in c):
            _fail(1, f"a constellation {field} is not {length} numbers")
        if not all(_finite(x) for x in c):
            _fail(4, f"a constellation {field} is not finite")


def check_manifest(manifest: Any, *, folder_name: str | None = None) -> None:
    """Rules 1-4 of snapshot.md §13.2. ``folder_name`` is the version folder's name (rule 2); None skips that test."""
    if not isinstance(manifest, dict):
        _fail(1, "the manifest is not an object")
    # The format first: a reader refuses a format it does not know before it looks at anything else (§3).
    if "format" not in manifest or not _is_int(manifest["format"]) or manifest["format"] != FORMAT:
        _fail(2, f"format is not {FORMAT}")
    m = _object(manifest, "manifest", _TOP_FIELDS)

    if not isinstance(m["version"], str) or not VERSION_PATTERN.fullmatch(m["version"]):
        _fail(2, "version does not match the version pattern")
    if folder_name is not None and m["version"] != folder_name:
        _fail(2, "version differs from the folder name")
    if not isinstance(m["builtAt"], str) or not _BUILT_AT.fullmatch(m["builtAt"]):
        _fail(1, "builtAt is not YYYY-MM-DDTHH:MM:SSZ")
    if not isinstance(m["builder"], str) or not 1 <= len(m["builder"]) <= 64:
        _fail(1, "builder is not a string of 1-64 characters")

    counts = _object(m["counts"], "counts", ("points", "waiting", "folded"))
    n = _int(counts["points"], "counts.points", 1, MAX_UINT32)
    _int(counts["waiting"], "counts.waiting", 0)
    folded = _int(counts["folded"], "counts.folded", 0)

    fit = _object(m["fit"], "fit", ("version", "stars", "placed"))
    if not isinstance(fit["version"], str) or not VERSION_PATTERN.fullmatch(fit["version"]):
        _fail(2, "fit.version does not match the version pattern")
    _int(fit["stars"], "fit.stars", 1)
    _int(fit["placed"], "fit.placed", 0)

    strength = _object(m["strength"], "strength", ("source",))
    if strength["source"] not in ("soft", "probabilities"):
        _fail(1, "strength.source is not soft or probabilities")

    _check_files_table(m["files"], n, folded)
    _check_dictionaries(m["dictionaries"])


# --- the data check (rules 5-12, reads every file) -------------------------------------------------------------------


def _check_csr(sections: Mapping[str, Sequence[int]], second: str, n: int, file: str) -> None:
    offsets = sections["offsets"]
    if offsets[0] != 0 or offsets[n] != len(sections[second]):
        _fail(6, f"{file}: offsets do not start at 0 and end at the {second} count")
    if any(a > b for a, b in pairwise(offsets)):
        _fail(6, f"{file}: offsets decrease")


def _close(mean: float, centroid: float) -> bool:
    return abs(centroid - mean) <= CENTROID_TOLERANCE * max(1.0, abs(mean))


def check_files(folder: Path, manifest: Mapping[str, Any]) -> None:
    """Rules 5-12 of snapshot.md §13.2 on the files of ``folder``. Run :func:`check_manifest` first."""
    n = manifest["counts"]["points"]
    dicts = manifest["dictionaries"]
    files = manifest["files"]
    data = {name: read_file(folder, manifest, name) for name in FILE_NAMES}  # rule 5
    pts = read_sections(data["points.bin"], files["points.bin"])
    ppl = read_sections(data["people.bin"], files["people.bin"])
    ids = read_sections(data["ids.bin"], files["ids.bin"])["ids"]
    th = read_sections(data["thumbhash.bin"], files["thumbhash.bin"])
    cps = read_sections(data["copies.bin"], files["copies.bin"])

    # Rule 6: the CSR offsets.
    _check_csr(ppl, "indices", n, "people.bin")
    _check_csr(th, "bytes", n, "thumbhash.bin")

    # Rule 7: dictionary indices, people per point, primaryPerson.
    for column, dictionary in DICTIONARY_COLUMNS.items():
        size = len(dicts[dictionary])
        if any(v != NONE and v >= size for v in set(pts[column])):
            _fail(7, f"{column} holds an index outside {dictionary}")
    n_people = len(dicts["people"])
    if any(v >= n_people for v in set(ppl["indices"])):
        _fail(7, "people.bin holds an index outside people")
    offsets, indices, primary = ppl["offsets"], ppl["indices"], pts["primaryPerson"]
    for i in range(n):
        mine = indices[offsets[i] : offsets[i + 1]]
        if len(set(mine)) != len(mine):
            _fail(7, "a point lists a person twice")
        if (primary[i] == NONE) != (not mine) or (mine and primary[i] not in mine):
            _fail(7, "primaryPerson is not none exactly when the point has no people, else one of them")

    # Rule 8: coordinates, aspect, flags, date.
    lat, lon, flags = pts["lat"], pts["lon"], pts["flags"]
    for i in range(n):
        a, b = lat[i], lon[i]
        if math.isnan(a) or math.isnan(b):
            if not (math.isnan(a) and math.isnan(b)):
                _fail(8, "lat and lon are not both NaN or both finite")
            gps = False
        else:
            if not (math.isfinite(a) and math.isfinite(b) and abs(a) <= 90 and abs(b) <= 180):
                _fail(8, "lat or lon is not finite and in range")
            if a == 0 and b == 0:
                _fail(8, "lat and lon are both 0")
            gps = True
        if bool(flags[i] & FLAG_GPS) != gps:
            _fail(8, "the GPS flag differs from lat and lon")
    if not all(math.isfinite(x) for x in pts["umap2"]) or not all(math.isfinite(x) for x in pts["umap3"]):
        _fail(8, "umap2 or umap3 is not finite")
    if not all(math.isfinite(x) and x > 0 for x in pts["aspect"]):
        _fail(8, "aspect is not finite and positive")
    if any(f & FLAG_RESERVED for f in flags):
        _fail(8, "a reserved flag bit is set")
    if any(a > b for a, b in pairwise(pts["date"])):
        _fail(8, "date decreases")

    # Rule 9: every dictionary entry used; constellation sizes and centroids.
    for column, dictionary in DICTIONARY_COLUMNS.items():
        used = set(indices) if dictionary == "people" else set(pts[column])
        used.discard(NONE)
        if len(used) != len(dicts[dictionary]):
            _fail(9, f"an entry of {dictionary} is not used")
    constellations = dicts["constellations"]
    sizes = [0] * len(constellations)
    sum2 = [[0.0, 0.0] for _ in constellations]
    sum3 = [[0.0, 0.0, 0.0] for _ in constellations]
    umap2, umap3, column = pts["umap2"], pts["umap3"], pts["constellation"]
    for i in range(n):
        c = column[i]
        if c == NONE:
            continue
        sizes[c] += 1
        for k in range(2):
            sum2[c][k] += umap2[2 * i + k]
        for k in range(3):
            sum3[c][k] += umap3[3 * i + k]
    for c, entry in enumerate(constellations):
        if entry["size"] != sizes[c]:
            _fail(9, "a constellation size differs from its number of points")
        means = [s / sizes[c] for s in sum2[c]] + [s / sizes[c] for s in sum3[c]]
        if not all(_close(m, e) for m, e in zip(means, entry["centroid2"] + entry["centroid3"], strict=True)):
            _fail(9, "a constellation centroid differs from the mean of its points")

    # Rule 10: no strength for noise when it is hdbscan's probabilities.
    if manifest["strength"]["source"] == "probabilities" and any(
        s for s, c in zip(pts["strength"], column, strict=True) if c == NONE
    ):
        _fail(10, "a noise point has a strength while strength.source is probabilities")

    # Rule 11: UUIDs and exact copies.
    id_set = {ids[16 * i : 16 * i + 16] for i in range(n)}
    if len(id_set) != n:
        _fail(11, "ids.bin holds a UUID twice")
    folded, winner = cps["folded"], cps["winner"]
    rows = len(winner)
    keys = [folded[16 * r : 16 * r + 16] for r in range(rows)]
    if any(a >= b for a, b in pairwise(keys)):
        _fail(11, "copies.bin folded is not strictly ascending")
    if any(k in id_set for k in keys):
        _fail(11, "a folded copy is also a point in ids.bin")
    per_point = [0] * n
    for w in winner:
        if w >= n:
            _fail(11, "a copies.bin winner is not a point index")
        per_point[w] += 1
    if any(c != min(MAX_COPIES, 1 + extra) for c, extra in zip(pts["copies"], per_point, strict=True)):
        _fail(11, "copies differs from 1 + the point's rows in copies.bin")

    # Rule 12: captions.
    read_captions(data["captions.json.gz"], n)


def check_snapshot(folder: Path) -> dict[str, Any]:
    """Every rule of snapshot.md §13.2 on one version folder; returns its manifest."""
    manifest = load_manifest(folder)
    check_manifest(manifest, folder_name=folder.name)
    check_files(folder, manifest)
    return manifest

"""The reader and check against the worked example of docs/specs/snapshot.md §14, read from the spec itself.

If the spec's example and the code disagree, one of them is wrong; these tests say which bytes differ.
"""

from __future__ import annotations

import gzip
import json
import math
import re
from pathlib import Path
from typing import Any

import pytest
from constellation_core import snapshot as s

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "docs" / "specs" / "snapshot.md"
EXAMPLE_VERSION = "20261208T141500Z-3f9a1c"
NONE = s.NONE


def spec_manifest() -> dict[str, Any]:
    """The manifest JSON block of §14, as written in the spec."""
    text = SPEC.read_text(encoding="utf-8")
    section = text[text.index("### `manifest.json`") :]
    block = re.search(r"```json\n(.*?)\n```", section, re.DOTALL)
    assert block, "no JSON block under §14 manifest.json"
    return json.loads(block.group(1))


def _uuid(last: int) -> bytes:
    return bytes.fromhex(f"00000000000040008000{last:012x}")


EXAMPLE_CAPTIONS = ["A dog runs along a sandy beach.", None, "A blurred, dark photo."]


def example_binaries() -> dict[str, bytes]:
    """The four .bin files of §14 (and copies.bin), packed from the values in its table."""
    nan = math.nan
    v0, v1 = (s.thumb_version(t) for t in ("2024-03-10T08:00:00.000000Z", "2024-03-10T08:00:01.250000Z"))
    points, _ = s.pack_sections(
        [
            ("umap2", "float32", 2, [1.5, -2, 2.5, -1, -4, 3]),
            ("umap3", "float32", 3, [1.5, -2, 0.5, 2.5, -1, 0.25, -4, 3, -1]),
            ("lat", "float32", 1, [40.0, nan, nan]),
            ("lon", "float32", 1, [10.0, nan, nan]),
            ("aspect", "float32", 1, [1.5, 0.5625, 1.0]),
            ("date", "int32", 1, [19791, 19791, 20089]),
            ("thumbVersion", "uint32", 1, [v0, v1, 0]),
            ("primaryPerson", "uint16", 1, [0, 0, NONE]),
            ("city", "uint16", 1, [0, NONE, NONE]),
            ("country", "uint16", 1, [0, NONE, NONE]),
            ("camera", "uint16", 1, [1, 0, NONE]),
            ("constellation", "uint16", 1, [0, 0, NONE]),
            ("strength", "uint8", 1, bytes([255, 128, 51])),
            ("copies", "uint8", 1, bytes([1, 2, 1])),
            ("flags", "uint8", 1, bytes([0x06, 0x01, 0x18])),
        ]
    )
    people, _ = s.pack_sections([("offsets", "uint32", 1, [0, 1, 3, 3]), ("indices", "uint16", 1, [0, 0, 1])])
    ids, _ = s.pack_sections([("ids", "uint8", 16, _uuid(1) + _uuid(2) + _uuid(3))])
    thumbs, _ = s.pack_sections(
        [("offsets", "uint32", 1, [0, 5, 8, 8]), ("bytes", "uint8", 1, bytes.fromhex("1122334455667788"))]
    )
    copies, _ = s.pack_sections([("folded", "uint8", 16, _uuid(4)), ("winner", "uint32", 1, [1])])
    return {"points.bin": points, "people.bin": people, "ids.bin": ids, "thumbhash.bin": thumbs, "copies.bin": copies}


def write_example(root: Path) -> Path:
    """The §14 snapshot as a folder. The captions' gzip bytes may differ by zlib build (the spec allows it), so the
    manifest takes their size and hash from what was written."""
    folder = root / EXAMPLE_VERSION
    folder.mkdir()
    for name, data in example_binaries().items():
        (folder / name).write_bytes(data)
    captions = s.captions_bytes(EXAMPLE_CAPTIONS)
    (folder / "captions.json.gz").write_bytes(captions)
    manifest = spec_manifest()
    manifest["files"]["captions.json.gz"] = {"bytes": len(captions), "sha256": s.sha256_hex(captions)}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


# --- helpers of §4.4 and §5 --------------------------------------------------------------------------------------


def test_dictionary_keys_match_the_spec_examples() -> None:
    assert s.city_key("Exampleland", "Example Province", "Exampleville") == "ci:4c7045bf3decaa82"
    assert s.country_key("Exampleland") == "co:705e215a7e07d65a"
    assert s.camera_key("ExampleMake", "Cam 1") == "ca:f5a2adfafde18bf7"
    assert s.camera_key("ExamplePhone", "ExamplePhone 9") == "ca:61f50a5ee9a8a327"
    # Parts are trimmed and NFC-normalised; NULL is the empty string.
    assert s.country_key("  Exampleland ") == s.country_key("Exampleland")
    assert s.hash16("Café") == s.hash16("Café")
    assert s.city_key("A", None, "B") == s.city_key("A", "", "B")


@pytest.mark.parametrize(
    ("make", "model", "name"),
    [
        ("Apple", "iPhone 12", "Apple iPhone 12"),
        ("Canon", "Canon EOS 80D", "Canon EOS 80D"),
        ("canon", "CANON EOS 80D", "CANON EOS 80D"),
        (None, "Model Q", "Model Q"),
        ("Lonemake", "  ", "Lonemake"),
        (" ", None, None),
    ],
)
def test_camera_names_follow_section_4_4(make: str | None, model: str | None, name: str | None) -> None:
    assert s.camera_name(make, model) == name


def test_thumb_version_matches_the_spec_example() -> None:
    assert s.thumb_version("2024-03-10T08:00:00.000000Z") == 0xC743F192
    assert s.thumb_version("2024-03-10T08:00:01.250000Z") == 0x67C71A7C


# --- the worked example ----------------------------------------------------------------------------------------------


def test_packing_the_example_gives_the_spec_bytes() -> None:
    manifest = spec_manifest()
    for name, data in example_binaries().items():
        entry = manifest["files"][name]
        assert len(data) == entry["bytes"], name
        assert s.sha256_hex(data) == entry["sha256"], name
    # Two spots of the hex dump: NaN is 00 00 C0 7F, and points.bin ends right after the flags.
    points = example_binaries()["points.bin"]
    assert points[68:72] == bytes.fromhex("0000c07f")
    assert points[200:] == bytes([0x06, 0x01, 0x18])


def test_the_example_captions_are_the_spec_json() -> None:
    raw = gzip.decompress(s.captions_bytes(EXAMPLE_CAPTIONS))
    assert raw == b'["A dog runs along a sandy beach.",null,"A blurred, dark photo."]'
    assert len(raw) == 65


def test_the_example_passes_the_full_check(tmp_path: Path) -> None:
    folder = write_example(tmp_path)
    manifest = s.check_snapshot(folder)
    pts = s.read_sections((folder / "points.bin").read_bytes(), manifest["files"]["points.bin"])
    assert list(pts["camera"]) == [1, 0, NONE]
    assert math.isnan(pts["lat"][1])
    assert s.uuid_text(
        s.read_sections((folder / "ids.bin").read_bytes(), manifest["files"]["ids.bin"])["ids"][16:32]
    ) == ("00000000-0000-4000-8000-000000000002")


def test_the_spec_example_manifest_passes_the_manifest_check() -> None:
    s.check_manifest(spec_manifest(), folder_name=EXAMPLE_VERSION)


def test_probabilities_forbid_strength_on_noise(tmp_path: Path) -> None:
    # Point 2 of the example is noise with strength 51: fine for "soft", rule 10 for "probabilities".
    folder = write_example(tmp_path)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    manifest["strength"]["source"] = "probabilities"
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(s.SnapshotError) as err:
        s.check_snapshot(folder)
    assert err.value.rule == 10


def test_an_empty_last_section_takes_no_bytes() -> None:
    # §4.2: an empty copies.bin is 0 bytes; people.bin with n = 2 and no people is 16 bytes.
    copies, table = s.pack_sections([("folded", "uint8", 16, b""), ("winner", "uint32", 1, [])])
    assert copies == b""
    assert [t["offset"] for t in table] == [0, 0]
    people, table = s.pack_sections([("offsets", "uint32", 1, [0, 0, 0]), ("indices", "uint16", 1, [])])
    assert len(people) == 16  # 12 bytes of offsets, then the padding before the empty indices section
    assert table[1]["offset"] == 16
    assert s.read_sections(people, {"bytes": 16, "sections": table})["indices"].tolist() == []


def test_a_snapshot_without_copies_passes_the_full_check(tmp_path: Path) -> None:
    # §4.2: with no folded copies, copies.bin is 0 bytes and both its sections sit at offset 0.
    folder = write_example(tmp_path)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    points = bytearray((folder / "points.bin").read_bytes())
    points[193] = 1  # point 1's copies: 2 -> 1 (the copies section starts at 192)
    copies, table = s.pack_sections([("folded", "uint8", 16, b""), ("winner", "uint32", 1, [])])
    for name, data in (("points.bin", bytes(points)), ("copies.bin", copies)):
        (folder / name).write_bytes(data)
        manifest["files"][name].update(bytes=len(data), sha256=s.sha256_hex(data))
    manifest["files"]["copies.bin"]["sections"] = table
    manifest["counts"]["folded"] = 0
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert (folder / "copies.bin").stat().st_size == 0
    s.check_snapshot(folder)


def test_the_folder_name_must_equal_the_version(tmp_path: Path) -> None:
    folder = write_example(tmp_path)
    renamed = folder.rename(tmp_path / "20261208T141500Z-000000")
    with pytest.raises(s.SnapshotError) as err:
        s.check_snapshot(renamed)
    assert err.value.rule == 2

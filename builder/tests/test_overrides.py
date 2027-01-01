"""The override file: format, forgiving reading, and what it does to names and `muted`."""

from __future__ import annotations

import logging

import numpy as np
import pytest
from constellation_builder.matching import Assignment, carry, match, predecessors
from constellation_builder.overrides import Named, Override, apply_overrides, load_overrides

#: Override names in these tests. None may ever show up in a log line.
SECRET_NAMES = ("Blurred and blank shots", "Secret Override Text", "Another Private Label")

GOOD = """\
["k:12"]
name = "Blurred and blank shots"
hide = true

["k:40"]
dim = true

["k:41"]
name = "  Secret Override Text  "
"""


@pytest.fixture
def write(tmp_path):
    def _write(text: str | bytes):
        p = tmp_path / "overrides.toml"
        p.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        return p

    return _write


@pytest.fixture
def logs(caplog):
    caplog.set_level(logging.DEBUG, logger="constellation_builder.overrides")
    return caplog


def _no_name_in_logs(caplog) -> None:
    text = "\n".join(r.getMessage() for r in caplog.records)
    for name in SECRET_NAMES:
        assert name not in text
        assert name.split()[0] not in text  # not even part of it


def test_good_file(write, logs):
    o = load_overrides(write(GOOD))
    assert o == {
        12: Override(name="Blurred and blank shots", hide=True),
        40: Override(dim=True),
        41: Override(name="Secret Override Text"),
    }
    assert logs.records == []


def test_rename_dim_and_hide_in_the_dictionary():
    names = {12: "Pocket & Blur", 40: "Beach & Wave", 41: "Cat & Sofa", 50: "Lake & Swan", 51: None}
    overrides = {
        12: Override(name="Blurred and blank shots", hide=True),
        40: Override(dim=True),
        41: Override(name="Secret Override Text"),
        51: Override(name="Named by hand"),
    }
    out = apply_overrides(names, overrides)
    assert out == {
        12: Named("Blurred and blank shots", "override", True),
        40: Named("Beach & Wave", "ctfidf", True),
        41: Named("Secret Override Text", "override", False),
        50: Named("Lake & Swan", "ctfidf", False),
        51: Named("Named by hand", "override", False),
    }
    # dim and hide each mute on their own.
    assert Override(dim=True).muted and Override(hide=True).muted and not Override().muted
    # No name and no override: no source either (the UI's placeholder case).
    assert apply_overrides({7: None}, {7: Override(dim=True)}) == {7: Named(None, None, True)}


def test_missing_file_is_no_overrides(tmp_path, logs):
    assert load_overrides(tmp_path / "nope.toml") == {}
    assert logs.records == []


def test_syntax_error_ignores_the_whole_file(write, logs):
    text = GOOD + '\n["k:50"]\nname = "Another Private Label\n'  # unterminated string on line 12
    assert load_overrides(write(text)) == {}
    assert len(logs.records) == 1
    msg = logs.records[0].getMessage()
    assert "syntax error at line 12" in msg
    _no_name_in_logs(logs)


def test_duplicate_key_is_a_syntax_error(write, logs):
    assert load_overrides(write('["k:1"]\ndim = true\n["k:1"]\nhide = true\n')) == {}
    assert "syntax error" in logs.records[0].getMessage()


def test_not_utf8_ignores_the_file(write, logs):
    assert load_overrides(write(b'["k:1"]\nname = "\xff"\n')) == {}
    assert "not UTF-8" in logs.records[0].getMessage()


def test_unreadable_file_ignores_it(tmp_path, logs):
    assert load_overrides(tmp_path) == {}  # a folder
    assert len(logs.records) == 1


@pytest.mark.parametrize(
    ("entry", "names_in_log"),
    [
        ('["k:7"]\nname = "Another Private Label"\ncolour = "red"\n', ("k:7", "colour")),  # unknown field
        ('["k:7"]\nname = 12\n', ("k:7", "name")),  # wrong type
        ('["k:7"]\nname = "Another Private Label"\nhide = "yes"\n', ("k:7", "hide")),  # wrong type
        ('["k:7"]\ndim = 1\n', ("k:7", "dim")),  # an integer is not a boolean
        ('["k:7"]\nname = "   "\n', ("k:7", "name")),  # empty after trimming
        ('["k:7"]\nname = "' + "x" * 201 + '"\n', ("k:7", "name")),  # too long after trimming
        ('["12"]\nname = "Another Private Label"\n', ("12",)),  # bad key
        ('["k:0"]\nhide = true\n', ("k:0",)),
        ('["k:012"]\nhide = true\n', ("k:012",)),
        ('["c:12"]\nhide = true\n', ("c:12",)),
        ('"k:7" = "Another Private Label"\n', ("k:7", "not a table")),
        ('["k:7"]\nname = "Another\\u0000Private Label"\n', ("k:7", "control character")),
        ('["k:7"]\nname = """Another\nPrivate Label"""\n', ("k:7", "control character")),
        # A name typed where the key or a field goes: reported by its length, never repeated.
        ('["Another Private Label"]\nhide = true\n', ("21 characters, not shown",)),
        ('["k:7"]\n"Another Private Label" = true\n', ("k:7", "21 characters, not shown")),
        ('["k:7"]\nZorlandia = true\n', ("k:7", "9 characters, not shown")),  # a one-word made-up place is not echoed
        # Too many digits for an id; int() would refuse 5,000 of them.
        ('["k:' + "1" * 5000 + '"]\nhide = true\n', ("5002 characters, not shown",)),
        ('["k:1234567890"]\nhide = true\n', ("'k:1234567890'",)),
    ],
)
def test_a_bad_entry_is_ignored_and_the_others_apply(write, logs, entry, names_in_log):
    # First in the file: a bare `key = value` after a table header would belong to that table.
    o = load_overrides(write(entry + "\n" + GOOD))
    assert set(o) == {12, 40, 41}
    assert 7 not in o
    assert len(logs.records) == 1
    msg = logs.records[0].getMessage()
    for part in names_in_log:
        assert part in msg
    _no_name_in_logs(logs)


def test_deep_nesting_ignores_the_file(write, logs):
    assert load_overrides(write('["k:1"]\nx = ' + "[" * 100_000 + "]" * 100_000 + "\n")) == {}
    assert load_overrides(write("a = " + "{b=" * 50_000 + "1" + "}" * 50_000 + "\n")) == {}
    deep = "overrides: the file nests too deep; the whole file is ignored"
    assert [r.getMessage() for r in logs.records] == [deep, deep]


def test_huge_file_ignores_it(write, logs):
    assert load_overrides(write(GOOD + "#" * (1 << 20) + "\n")) == {}
    assert len(logs.records) == 1
    assert "over 1048576 bytes" in logs.records[0].getMessage()


def test_byte_order_mark_is_accepted(write, logs):
    assert set(load_overrides(write(b"\xef\xbb\xbf" + GOOD.encode()))) == {12, 40, 41}
    assert logs.records == []


def test_name_of_200_characters_after_trimming_is_kept(write):
    name = "y" * 200
    assert load_overrides(write(f'["k:3"]\nname = "  {name}  "\n')) == {3: Override(name=name)}


def test_overrides_without_a_constellation_are_counted(logs):
    overrides = {1: Override(dim=True), 2: Override(name="Secret Override Text"), 3: Override(hide=True)}
    out = apply_overrides({1: "Beach & Wave"}, overrides)
    assert out == {1: Named("Beach & Wave", "ctfidf", True)}
    assert [r.getMessage() for r in logs.records] == ["overrides: 2 overrides without a constellation"]
    logs.clear()
    apply_overrides({1: "Beach & Wave", 2: None}, overrides)
    assert [r.getMessage() for r in logs.records] == ["overrides: 1 override without a constellation"]
    _no_name_in_logs(logs)


# ---------------------------------------------------------------------------------------------------------------------
# Overrides through a refit's looser match (ADR 0007)
# ---------------------------------------------------------------------------------------------------------------------


def _assign(groups: dict[int, range]) -> Assignment:
    """Label → star indices; the index is the UUID's last 8 bytes, so UUID order is index order."""
    index = np.concatenate([np.asarray(g, np.int64) for g in groups.values()])
    ids = np.zeros((len(index), 16), np.uint8)
    ids[:, 8:] = index.astype(">u8").view(np.uint8).reshape(-1, 8)
    labels = np.concatenate([np.full(len(g), label, np.int64) for label, g in groups.items()])
    return Assignment(ids=ids, labels=labels)


def test_override_survives_a_refit_that_keeps_40_percent(logs):
    # Constellation 12 (1,000 stars) carries an override. A refit keeps 400 of its stars together and turns the
    # rest into noise: Jaccard 0.4, below the 0.5 that keeps an id, so the cluster gets the fresh id 13. Once the
    # override (and the name) stayed behind on the lost id 12; now id 13 inherits both, and its id stays 13.
    old = _assign({12: range(0, 1000), 7: range(1000, 1300)})
    new = _assign({0: range(0, 400), 1: range(1000, 1300), -1: range(400, 1000)})
    m = match(old, new, 12)
    assert m.ids == {1: 7, 0: 13}
    # As the build does it: every present id has a name, carried or (for the other fresh ids) newly made.
    names = dict.fromkeys(m.ids.values(), "Fresh & Name") | carry({12: "Pocket & Blur", 7: "Beach & Wave"}, m)
    entries = {12: Override(name="Blurred and blank shots", hide=True)}
    out = apply_overrides(names, entries, predecessors({}, m))
    assert out[13] == Named("Blurred and blank shots", "override", True)
    assert out[7] == Named("Beach & Wave", "ctfidf", False)
    lines = [r.getMessage() for r in logs.records]
    assert lines == ["overrides: 1 applied through an older id (a refit's looser match)"]
    _no_name_in_logs(logs)


def test_own_entry_wins_over_a_predecessor_and_the_nearest_predecessor_wins(logs):
    entries = {
        3: Override(name="Secret Override Text"),
        5: Override(dim=True),
        8: Override(name="Another Private Label"),
        9: Override(hide=True),
    }
    preds = {8: (5, 3), 11: (5, 3), 12: (9,), 14: (4, 2)}
    out = apply_overrides({8: "A", 11: "B", 12: None, 14: "C"}, entries, preds)
    assert out == {
        8: Named("Another Private Label", "override", False),  # its own entry; 5 and 3 are not used for it
        11: Named("B", "ctfidf", True),  # the whole entry of 5 (dim only), not 3's name: never a mix of two
        12: Named(None, None, True),
        14: Named("C", "ctfidf", False),  # no predecessor has an entry
    }
    # 3 is used by nobody (5 comes first for 11): one override without a constellation.
    assert [r.getMessage() for r in logs.records] == [
        "overrides: 2 applied through an older id (a refit's looser match)",
        "overrides: 1 override without a constellation",
    ]
    _no_name_in_logs(logs)

"""Extract.validate() and Extract.take()."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest
from constellation_builder.extract import ExtractError
from constellation_builder.synthetic import SyntheticExtract


def test_synthetic_extracts_validate(extract_2000: SyntheticExtract, extract_small: SyntheticExtract) -> None:
    extract_2000.validate()
    extract_small.validate()


def test_rejects_wrong_dtype(extract_small: SyntheticExtract) -> None:
    bad = dataclasses.replace(extract_small, embedding=extract_small.embedding.astype(np.float64))
    with pytest.raises(ExtractError, match=r"^embedding: expected dtype float32"):
        bad.validate()


def test_rejects_wrong_shape(extract_small: SyntheticExtract) -> None:
    bad = dataclasses.replace(extract_small, width=extract_small.width[:-1])
    with pytest.raises(ExtractError, match=r"^width: expected shape"):
        bad.validate()
    bad = dataclasses.replace(extract_small, ids=extract_small.ids[:, :8])
    with pytest.raises(ExtractError, match=r"^ids: expected shape"):
        bad.validate()


def test_any_embedding_width_but_one_per_extract(extract_small: SyntheticExtract) -> None:
    e = extract_small
    assert e.embedding_width == 1024
    narrow = dataclasses.replace(e, embedding=e.embedding[:, :512].copy(), centres=e.centres[:, :512].copy())
    narrow.validate()
    assert narrow.embedding_width == 512 and narrow.take([3, 1]).embedding.shape == (2, 512)
    for wrong in (e.embedding[:, :0], e.embedding[:, 0], e.embedding[:-1]):
        with pytest.raises(ExtractError, match=r"^embedding: "):
            dataclasses.replace(e, embedding=wrong).validate()


@pytest.mark.parametrize("value", [-1, "n"])
def test_rejects_face_person_out_of_range(extract_small: SyntheticExtract, value: int | str) -> None:
    face_person = extract_small.face_person.copy()
    face_person[0] = extract_small.n_people if value == "n" else value
    bad = dataclasses.replace(extract_small, face_person=face_person)
    with pytest.raises(ExtractError, match=r"^face_person: index out of range$"):
        bad.validate()


def test_rejects_face_asset_out_of_range(extract_small: SyntheticExtract) -> None:
    face_asset = extract_small.face_asset.copy()
    face_asset[-1] = extract_small.n
    bad = dataclasses.replace(extract_small, face_asset=face_asset)
    with pytest.raises(ExtractError, match=r"^face_asset: index out of range$"):
        bad.validate()


def test_rejects_other_broken_contracts(extract_small: SyntheticExtract) -> None:
    e = extract_small
    ids = e.ids.copy()
    ids[1] = ids[0]
    with_thumb = e.thumb_path.index(next(p for p in e.thumb_path if p is not None))
    thumb_updated = list(e.thumb_updated)
    thumb_updated[with_thumb] = None
    cases = {
        "ids: not unique": dataclasses.replace(e, ids=ids),
        "caption: expected": dataclasses.replace(e, caption=[*e.caption[:-1], 7]),
        "city: expected 500 values": dataclasses.replace(e, city=e.city[:-1]),
        "thumb_path, thumb_updated": dataclasses.replace(e, thumb_updated=thumb_updated),
        "person_keys: not unique": dataclasses.replace(e, person_keys=[e.person_keys[1], *e.person_keys[1:]]),
        "person_names: expected": dataclasses.replace(e, person_names=e.person_names[:-1]),
        "waiting: expected": dataclasses.replace(e, waiting=-1),
        "file_size: below -1": dataclasses.replace(e, file_size=np.full(e.n, -2, dtype=np.int64)),
    }
    for prefix, bad in cases.items():
        with pytest.raises(ExtractError) as info:
            bad.validate()
        assert str(info.value).startswith(prefix), (prefix, str(info.value))


def test_error_never_carries_a_value(extract_small: SyntheticExtract) -> None:
    # A value is private data in production; the message may only name the field.
    secret = "Private Caption 0123456789"
    bad = dataclasses.replace(extract_small, caption=[secret.encode(), *extract_small.caption[1:]])
    with pytest.raises(ExtractError) as info:
        bad.validate()
    assert "caption" in str(info.value)
    assert "0123456789" not in str(info.value)


def test_take_remaps_faces_and_drops_unused_people(extract_2000: SyntheticExtract) -> None:
    e = extract_2000
    rng = np.random.default_rng(1)
    rows = rng.choice(e.n, size=300, replace=False)
    sub = e.take(rows)
    sub.validate()
    assert sub.n == 300
    assert np.array_equal(sub.ids, e.ids[rows])
    assert sub.caption == [e.caption[i] for i in rows]
    assert np.array_equal(sub.cluster, e.cluster[rows])

    def faces(x: SyntheticExtract) -> list[tuple[bytes, str, float]]:
        return sorted(
            (x.ids[a].tobytes(), x.person_keys[p], float(area))
            for a, p, area in zip(x.face_asset, x.face_person, x.face_area, strict=True)
        )

    kept = {e.ids[r].tobytes() for r in rows}
    want = [f for f in faces(e) if f[0] in kept]
    assert faces(sub) == want
    used = {sub.person_keys[p] for p in sub.face_person}
    assert set(sub.person_keys) == used
    # People keep their relative order and their names.
    order = [e.person_keys.index(k) for k in sub.person_keys]
    assert order == sorted(order)
    assert all(sub.person_names[i] == e.person_names[j] for i, j in enumerate(order))


def test_take_rejects_bad_rows(extract_small: SyntheticExtract) -> None:
    with pytest.raises(ExtractError, match="rows: not unique"):
        extract_small.take([0, 0])
    with pytest.raises(ExtractError, match="rows: out of range"):
        extract_small.take([extract_small.n])

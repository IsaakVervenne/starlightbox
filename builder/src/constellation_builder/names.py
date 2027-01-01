"""Constellation names: from captions, and without them from words or facts.

The first method that gives a name wins, per constellation (docs/specs/snapshot.md §11.4):

1. captions, when enough photos of the constellation have one (:func:`enough_captions`);
2. words of Immich's own search (:mod:`constellation_builder.words`), made distinct by :func:`word_names`;
3. facts: the main person, place and period (:func:`fact_names`).

A name the user set is put on top of all this by :mod:`constellation_builder.overrides`.

**Captions: class-based TF-IDF.**

This method needs no language model, network or GPU.

:func:`name_constellations` takes one caption and one constellation id per **star** (exact copies folded by the
caller: a copy group is one star, so its caption counts once) and the ids that need a name. The
weights use every constellation and the noise; only the requested ids are named, because a refit keeps the names of
matched ids (snapshot.md §11.4). A name is trimmed and cut at :data:`NAME_MAX_CHARS` code points; an empty name is
``None``, and the front end shows the "Constellation <id>" placeholder for it.

Deterministic: the vocabulary is sorted, the counts are sums of ones, and ties between terms go to the term that sorts
first. Captions are data: nothing in them is acted on, and this module logs nothing about them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta

import numpy as np
import scipy.sparse as sp
from constellation_core.snapshot import NONE
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, CountVectorizer

from constellation_builder.points import PointTable

#: The longest name the snapshot holds (snapshot.md §11.4, §12), in code points.
NAME_MAX_CHARS = 200
#: A term must occur in at least this many captions (drops typos and one-off words).
MIN_DF = 5
#: Ranked terms a name is built from.
TOP_TERMS = 10
#: A name joins at most this many distinct terms ...
NAME_MAX_PARTS = 2
#: ... of at most this many words together.
NAME_MAX_WORDS = 4

# Words that say nothing about what a group of photos shows: the captioner's frame ("the image shows …"), generic
# people words (the "A person…" / "A young…" boilerplate), and position words. Added to scikit-learn's English
# stop list. Colours and objects stay: "black cat" or "red car" can be what a constellation is about.
CAPTION_STOP = frozenset({
    # the captioner's frame
    "image", "images", "photo", "photos", "photograph", "picture", "pictures", "shot", "scene", "view", "shows",
    "showing", "show", "depicts", "depicting", "features", "featuring", "captured", "captures", "capturing",
    "visible", "appears", "appear", "seen", "displayed", "displaying", "background", "foreground", "setting",
    "close", "closeup", "various", "several", "large", "small", "big", "little", "possibly", "likely", "looks",
    "looking", "appearing", "image's", "overall", "atmosphere", "suggests", "suggesting", "creating", "set",
    # people boilerplate
    "person", "persons", "people", "man", "men", "woman", "women", "young", "individual", "individuals", "someone",
    "adult", "adults", "group", "wearing", "wears", "dressed", "standing", "sitting", "holding", "posing", "smiling",
    "stands", "sits", "holds", "poses", "smiles", "facing", "faces",
    # position
    "left", "right", "middle", "center", "centre", "near", "next", "beside", "located", "positioned", "corner",
    "area", "part", "edge",
})  # fmt: skip
#: The full stop list, sorted so the vectoriser sees the same list on every run.
STOP_WORDS: tuple[str, ...] = tuple(sorted(CAPTION_STOP | ENGLISH_STOP_WORDS))

# Leading phrases removed before counting: the captioner's frame, then the "A person…/A young…" subject phrase. Both
# run at the start of a caption only; the stop list handles the same words elsewhere.
LEAD_RE = re.compile(
    r"^\s*(?:(?:the|this)\s+(?:image|photo|picture|photograph)\s+(?:shows|depicts|features|captures)\s+"
    r"|in\s+(?:the|this)\s+(?:image|photo|picture)\s*,?\s+"
    r"|(?:a|an)\s+(?:close-up|closeup|photo|picture|photograph|image|view)\s+(?:of|shows)\s+)",
    re.IGNORECASE,
)
SUBJECT_RE = re.compile(
    r"^\s*(?:a|an|the|two|three|four|several|some|a\s+group\s+of)\s+"
    r"(?:(?:young|little|small|older|elderly|smiling|happy)\s+)*"
    r"(?:person|people|man|men|woman|women|boy|boys|girl|girls|child|children|kid|kids|couple|individual|adult)\b",
    re.IGNORECASE,
)
YOUNG_RE = re.compile(r"^\s*(?:a|an)\s+young\b", re.IGNORECASE)

#: Letters only, at least two: no numbers, years or file-name fragments.
TOKEN_PATTERN = r"(?u)\b[^\W\d_]{2,}\b"


def clean_caption(text: str) -> str:
    """Strip the captioner's lead phrase and the leading people-subject phrase."""
    out = LEAD_RE.sub("", text, count=1)
    out = SUBJECT_RE.sub("", out, count=1)
    return YOUNG_RE.sub("", out, count=1)


def stem(word: str) -> str:
    """Crude plural fold, only to decide whether two terms say the same thing ("dog" / "dogs")."""
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def clip_name(text: str | None) -> str | None:
    """Trim, cut at :data:`NAME_MAX_CHARS` code points, trim again; ``None`` when nothing is left.

    A Python ``str`` is a sequence of code points, so a slice never splits one (a UTF-16 surrogate pair in the JSON
    reader is the front end's business, not a code point boundary).
    """
    if text is None:
        return None
    out = text.strip()[:NAME_MAX_CHARS].strip()
    return out or None


def ctfidf(docs: Sequence[str], classes: np.ndarray, n_classes: int) -> tuple[sp.csr_matrix, np.ndarray]:
    """Class-based TF-IDF (BERTopic's form).

    Per class the L1-normalised term counts times ``log(1 + A / f_t)``, with ``A`` the mean number of term occurrences
    per class and ``f_t`` the term's count over all classes. Counts are per caption (binary), so a caption that repeats
    a word counts it once. Unigrams and bigrams. Returns (weights, vocabulary); raises ``ValueError`` when no term
    occurs in :data:`MIN_DF` captions.
    """
    vec = CountVectorizer(
        lowercase=True,
        token_pattern=TOKEN_PATTERN,
        stop_words=list(STOP_WORDS),
        ngram_range=(1, 2),
        min_df=MIN_DF,
        binary=True,
        dtype=np.float32,
    )
    x = vec.fit_transform(docs)
    onehot = sp.csr_matrix(
        (np.ones(len(classes), np.float32), (classes, np.arange(len(classes)))), shape=(n_classes, len(classes))
    )
    counts = (onehot @ x).tocsr()
    row = np.asarray(counts.sum(axis=1)).ravel()
    tf = sp.diags(1.0 / np.maximum(row, 1.0)) @ counts
    f_t = np.asarray(counts.sum(axis=0)).ravel()
    avg = float(counts.sum()) / n_classes
    idf = np.log(1.0 + avg / np.maximum(f_t, 1.0)).astype(np.float32)
    weights = (tf @ sp.diags(idf)).tocsr()
    weights.sort_indices()
    return weights, vec.get_feature_names_out()


def top_terms(weights: sp.csr_matrix, vocab: np.ndarray, row: int, k: int = TOP_TERMS) -> list[str]:
    """The ``k`` highest-weighted terms of one class; a tie goes to the term that sorts first."""
    start, end = weights.indptr[row], weights.indptr[row + 1]
    data, cols = weights.data[start:end], weights.indices[start:end]
    order = np.lexsort((cols, -data))[:k]
    return [str(vocab[cols[i]]) for i in order]


def short_name(terms: Sequence[str]) -> str:
    """At most two distinct terms, at most four words, Title Case, joined by " & ".

    A term whose words are all in the name already is skipped; a bigram that contains a unigram already picked replaces
    it ("tree" → "christmas tree").
    """
    parts: list[str] = []
    seen: set[str] = set()
    for term in terms:
        words = term.split()
        stems = {stem(w) for w in words}
        if stems <= seen:
            continue
        replaced = False
        if len(words) == 2:
            for i, p in enumerate(parts):
                if len(p.split()) == 1 and stem(p) in stems:
                    parts[i] = term
                    replaced = True
                    break
        if not replaced:
            if sum(len(p.split()) for p in parts) + len(words) > NAME_MAX_WORDS:
                continue
            parts.append(term)
        seen |= stems
        if len(parts) >= NAME_MAX_PARTS:
            break
    return " & ".join(p.title() for p in parts)


def name_constellations(
    captions: Sequence[str | None], constellation: Sequence[int] | np.ndarray, wanted: Iterable[int]
) -> dict[int, str | None]:
    """A c-TF-IDF name for each id in ``wanted``.

    ``captions[i]`` and ``constellation[i]`` belong to star ``i`` (copies folded by the caller). A constellation id is
    a positive integer (snapshot.md §11.2); a negative value marks a noise star, which takes part in the weights and
    gets no name. A ``None`` or blank caption is left out. Every id in ``wanted`` is a key of the result; its value is
    ``None`` when the constellation has no caption or no term survives (the UI's placeholder case).
    """
    labels = np.asarray(constellation, dtype=np.int64)
    if labels.ndim != 1 or labels.shape[0] != len(captions):
        raise ValueError("captions and constellation must have one entry per star")
    want = sorted({int(w) for w in wanted})
    if want and want[0] < 1:
        raise ValueError("constellation ids are positive integers; noise gets no name")
    names: dict[int, str | None] = dict.fromkeys(want)
    if not want:
        return names

    docs: list[str] = []
    doc_label: list[int] = []
    for caption, label in zip(captions, labels.tolist(), strict=True):
        text = caption.strip() if caption is not None else ""
        if text:
            docs.append(clean_caption(text))
            doc_label.append(label if label > 0 else -1)  # every noise value is the one noise class
    if not docs:
        return names

    # One class per distinct id, noise included: noise counts in f_t and in A.
    present, doc_class = np.unique(np.asarray(doc_label, dtype=np.int64), return_inverse=True)
    try:
        weights, vocab = ctfidf(docs, doc_class.astype(np.int64), len(present))
    except ValueError:
        # No term occurs in MIN_DF captions (a tiny library): nothing to name.
        return names
    row_of = {int(c): r for r, c in enumerate(present)}
    for cid in want:
        row = row_of.get(cid)
        if row is not None:
            names[cid] = clip_name(short_name(top_terms(weights, vocab, row)))
    return names


def enough_captions(captions: Sequence[str | None], constellation: np.ndarray) -> set[int]:
    """The constellations whose captions may name them.

    In a library where at least :data:`CAPTIONED` of all photos has a caption, that is every constellation: captions are
    how this library is described, and its names stay what they were before there was another method. Elsewhere a few
    captions say little about the other photos, so a constellation needs :data:`MIN_CAPTIONED` of its own.
    """
    labels = np.asarray(constellation, dtype=np.int64)
    said = np.array([c is not None and not _CAMERA_TEXT.fullmatch(c.strip()) for c in captions], dtype=bool)
    every = {int(c) for c in np.unique(labels[labels > 0])}
    if said.size and said.mean() >= CAPTIONED:
        return every
    return {c for c in every if said[labels == c].mean() >= MIN_CAPTIONED}


# ---------------------------------------------------------------------------------------------------------------------
# Facts, and names that are not the same
# ---------------------------------------------------------------------------------------------------------------------

#: From this share of all photos on, a library counts as captioned; else a constellation needs this share itself.
CAPTIONED, MIN_CAPTIONED = 0.5, 0.3
#: What cameras and phones write into the caption field by themselves.
_CAMERA_TEXT = re.compile(
    r"|(?:.* )?digital camera|sony dsc|minolta dsc|samsung camera pictures|exif[_ ]jpeg[_ ]picture|dcim.*|default|"
    r"dav|sdr|hdr|cof|hdrpl|oznor.*|created with gimp|screenshot|untitled",
    re.IGNORECASE,
)
#: A person or a place is "main" when it is on, or of, at least this share of the photos.
MAIN = 0.5
#: The period leaves out this share of the photos at each end: one photo with a wrong date must not make it "1970-2024".
PERIOD_TAIL = 0.1
#: Between the tropics there is no summer and no winter to speak of.
TROPIC = 23.5
_EPOCH = date(1970, 1, 1)
_MONTHS = (
    *("January", "February", "March", "April", "May", "June", "July"),
    *("August", "September", "October", "November", "December"),
)
_SEASONS = ("winter", "spring", "summer", "autumn")


class Facts:
    """What the snapshot's own data says about one constellation: ``rows`` are its points."""

    def __init__(self, table: PointTable, rows: np.ndarray) -> None:
        self.person = _main_person(table, rows)
        self.place = _main(table.city[rows], table.cities) or _main(table.country[rows], table.countries)
        lat = table.lat[rows]
        lat = lat[np.isfinite(lat)]
        self.period, self.long = _period(np.sort(table.date[rows]), float(np.median(lat)) if lat.size else None)

    def join(self, *parts: str | None) -> str | None:
        """The parts that are there as one name: "Lisbon, summer 2019"."""
        return ", ".join(p for p in parts if p) or None


def _main(column: np.ndarray, dictionary: Sequence[Mapping[str, str | None]]) -> str | None:
    """The name most rows have, when that is at least :data:`MAIN` of all of them; the first by key in a tie."""
    count = np.bincount(column[column != NONE], minlength=1)
    best = int(count.argmax())
    if count[best] < MAIN * column.size or not count[best]:
        return None
    return " ".join((dictionary[best]["name"] or "").split()) or None


def _main_person(table: PointTable, rows: np.ndarray) -> str | None:
    """The named person on most of the photos. Somebody without a name never appears, nor hides somebody with one."""
    count: dict[int, int] = {}
    for r in rows.tolist():
        for p in table.people_indices[table.people_offsets[r] : table.people_offsets[r + 1]].tolist():
            if table.people[p]["name"]:
                count[p] = count.get(p, 0) + 1
    if not count:
        return None
    best = min(count, key=lambda p: (-count[p], p))
    return " ".join((table.people[best]["name"] or "").split()) if count[best] >= MAIN * rows.size else None


def _period(days: np.ndarray, lat: float | None) -> tuple[str, bool]:
    """When most of the photos were taken, and whether that is longer than a year. ``days`` are sorted day numbers.

    A month, else a season (only when the photos say on which half of the earth), else a year or years.
    """
    days = np.clip(days, (date.min - _EPOCH).days, (date.max - _EPOCH).days)  # a broken date must not stop a build
    cut = int(PERIOD_TAIL * days.size)
    first, last = (_EPOCH + timedelta(days=int(d)) for d in (days[cut], days[days.size - 1 - cut]))
    if (first.year, first.month) == (last.year, last.month):
        return f"{_MONTHS[first.month - 1]} {first.year}", False
    if lat is not None and abs(lat) > TROPIC and _season(first) == _season(last):
        year, quarter = _season(first)
        name = _SEASONS[quarter if lat > 0 else (quarter + 2) % 4]
        # The quarter that starts in December lies in two years.
        return f"{name} {year}" if quarter else f"{name} {year - 1}\u2013{year}", False
    if first.year == last.year:
        return str(first.year), False
    return f"{first.year}\u2013{last.year}", True


def _season(day: date) -> tuple[int, int]:
    """(year, quarter) with quarter 0 from December to February; December counts for the next year."""
    return day.year + (day.month == 12), day.month % 12 // 3


def fact_names(table: PointTable, constellation: np.ndarray, wanted: Iterable[int], taken: set[str]) -> dict[int, str]:
    """ "Person, place, period" per constellation in ``wanted``, the largest first; ``taken`` gets every name given.

    Two constellations with the same facts are numbered. A period alone is not: "2015-2024 (7)" says less than the
    placeholder with the constellation's number, so then there is no name.
    """
    out: dict[int, str] = {}
    for c, rows in _largest_first(constellation, wanted):
        f = Facts(table, rows)
        name = clip_name(f.join(f.person, f.place, f.period))
        if name is None:
            continue
        known = f.person is not None or f.place is not None
        if known or name.casefold() not in taken:
            out[c] = _free([name], taken)
    return out


def word_names(
    table: PointTable,
    constellation: np.ndarray,
    fits: Mapping[int, Sequence[tuple[float, str]]],
    taken: set[str],
) -> dict[int, str]:
    """The best word per constellation (``fits``: words.best_words), no two the same; ``taken`` gets every name given.

    The constellation that fits a word best gets it alone. The next one gets a year or a season with it, its place, its
    own second word, or its years, whichever it has first.
    """
    out: dict[int, str] = {}
    order = sorted((c for c in fits if fits[c]), key=lambda c: (-fits[c][0][0], c))
    for c in order:
        words = [_title(w) for _, w in fits[c]]
        f = Facts(table, np.flatnonzero(constellation == c))
        second = next((w for (score, _), w in zip(fits[c], words, strict=True) if _other(w, words[0])
                       and score >= SECOND_WORD * fits[c][0][0]), None)  # fmt: skip
        options = [
            words[0],
            None if f.long else f.join(words[0], f.period),
            f.place and f.join(words[0], f.place),
            second and f"{words[0]} & {second}",
            f.join(words[0], f.period),
        ]
        out[c] = _free([o for o in options if o], taken)
    return out


#: A second word must fit nearly as well as the first.
SECOND_WORD = 0.7


def _title(word: str) -> str:
    return " ".join(w[:1].upper() + w[1:] for w in word.split())


def _other(word: str, first: str) -> bool:
    """Whether the two share no word: "Snow & Snowy Mountain" says one thing twice."""
    return not {stem(w) for w in word.lower().split()} & {stem(w) for w in first.lower().split()}


def _largest_first(constellation: np.ndarray, wanted: Iterable[int]) -> list[tuple[int, np.ndarray]]:
    found = [(int(c), np.flatnonzero(constellation == c)) for c in wanted]
    return sorted(((c, rows) for c, rows in found if rows.size), key=lambda x: (-x[1].size, x[0]))


def _free(options: Sequence[str], taken: set[str]) -> str:
    """The first option nobody has, else the last one with a number."""
    names = [str(clip_name(o)) for o in options]
    name = next((n for n in names if n.casefold() not in taken), None)
    number = 2
    while name is None:
        tail = f" ({number})"
        numbered = names[-1][: NAME_MAX_CHARS - len(tail)] + tail
        name = numbered if numbered.casefold() not in taken else None
        number += 1
    taken.add(name.casefold())
    return name

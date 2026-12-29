"""Relevance ranking for memories and notes: BM25 with heavier title and heading matches.

Standard library only and stateless. The caller passes only documents the assistant may read and
that passed screening, so nothing else can influence word statistics, scores or the cutoff.
"""

from __future__ import annotations

import bisect
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable, Iterator

STOP_WORDS = frozenset("""
a about am an and any are as at be been but by can could did do does for from had has have how i if in into is it its
me my of on or our please shall should so some tell that the their them there these they this those to use used user
was we were what when where which who why will with would you your like need want get
""".split())
# Scripts written without spaces between words: matched as overlapping character pairs.
_UNSPACED = "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"
_TOKEN = re.compile(rf"[{_UNSPACED}]+|[^\W_{_UNSPACED}]+")
_SUFFIXES = ("ations", "ation", "ences", "ence", "ments", "ment", "ings", "ing", "ions", "ion", "ies", "ied", "ers", "ic",
             "er", "ed", "es", "s", "y", "e")
K1, B = 1.2, 0.5
TITLE_WEIGHT, HEADING_WEIGHT = 4.0, 2.0  # a word in the title counts like four in the text
LABEL_WEIGHT = 0.5  # a scope or kind such as "work" or "goal" is weaker evidence than the text
RELATIVE_CUTOFF = 0.2


@dataclass
class Document:
    title: str
    heading: str
    body: str
    payload: Any
    boost: float = 1.0
    labels: str = ""
    similarity: float | None = None  # to the query, when search by meaning is available
    focus: int | None = None  # where the best piece starts, for a match on meaning alone


def fold(text: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def _stem(word: str) -> str:
    for suffix in _SUFFIXES:
        minimum = 3 if suffix == "s" else 4
        if word.endswith(suffix) and len(word) - len(suffix) >= minimum:
            return word[: -len(suffix)]
    return word


def query_terms(query: str) -> list[str]:
    terms: list[str] = []
    for token in _TOKEN.findall(fold(query)):
        if re.match(rf"[{_UNSPACED}]", token):
            terms.extend(token[i:i + 2] for i in range(max(1, len(token) - 1)))
        else:
            terms.append(token)
    unique = list(dict.fromkeys(terms))
    return [t for t in unique if t not in STOP_WORDS] or unique


class _Term:
    """Matches one query word in folded text: exact or inflected forms fully, longer words partly."""

    def __init__(self, word: str) -> None:
        self.word = word
        self.unspaced = bool(re.match(rf"[{_UNSPACED}]", word))
        self.stem = word if self.unspaced or word.isdigit() else _stem(word)
        self.pattern = re.compile(re.escape(self.stem) if self.unspaced else
                                  rf"(?<![^\W_{_UNSPACED}]){re.escape(self.stem)}[^\W_{_UNSPACED}]*")

    def matches(self, text: str) -> Iterator[tuple[int, float]]:
        """Offset and weight of every match. Scoring and excerpts both use this one rule."""
        if self.stem not in text:
            return
        for match in self.pattern.finditer(text):
            token = match.group(0)
            if self.unspaced or token == self.word or _stem(token) == self.stem:
                yield match.start(), 1.0
            elif len(self.stem) >= 4 and not self.word.isdigit():
                yield match.start(), 0.4

    def count(self, text: str) -> float:
        return sum((weight for _, weight in self.matches(text)), 0.0)


def _original_offset(text: str, folded: str, position: int) -> int:
    """Offset in `text` of the character that produced `folded[position]`.

    Folding can lengthen or shorten text but never touches line breaks, so find the line, then the
    longest start of that line whose folded form ends at or before the position.
    """
    if text.isascii():
        return position
    line_number = folded.count("\n", 0, position)
    column = position - (folded.rfind("\n", 0, position) + 1)
    start = 0
    for _ in range(line_number):
        start = text.index("\n", start) + 1
    end = text.find("\n", start)
    line = text[start:] if end < 0 else text[start:end]
    return start + bisect.bisect_right(range(len(line) + 1), column, key=lambda n: len(fold(line[:n]))) - 1


def first_match(terms: list[str], text: str) -> int:
    """Offset in `text` of the first full match of a query word, else the first partial one, else 0."""
    folded = fold(text)
    best = min(((-weight, start) for term in terms for start, weight in _Term(term).matches(folded)), default=None)
    return _original_offset(text, folded, best[1]) if best else 0


def rank(query: str, documents: Iterable[Document]) -> list[Document]:
    """Documents that match `query`, best first. A query without any words matches nothing."""
    return [document for document, _ in rank_with_strength(query, documents)]


def rank_with_strength(query: str, documents: Iterable[Document]) -> list[tuple[Document, float]]:
    """As `rank`, with the share from 0 to 1 of the highest score this query could reach in the text."""
    terms = [_Term(word) for word in query_terms(query)]
    if not terms:
        return []
    total, length_sum = 0, 0
    frequency = [0] * len(terms)
    hits: list[tuple[Document, list[float], int]] = []
    for document in documents:
        total += 1
        title, heading, body = fold(document.title), fold(document.heading), fold(document.body)
        labels = fold(document.labels)
        length = len(body) + len(heading)
        length_sum += length
        counts = [TITLE_WEIGHT * min(1.0, t.count(title)) + HEADING_WEIGHT * min(1.0, t.count(heading))
                  + LABEL_WEIGHT * min(1.0, t.count(labels)) + t.count(body)
                  for t in terms]
        if any(counts):
            hits.append((document, counts, length))
            for i, value in enumerate(counts):
                frequency[i] += value > 0
    if not hits:
        return []
    average = max(1.0, length_sum / total)
    idf = [math.log(1 + (total - n + 0.5) / (n + 0.5)) for n in frequency]
    # A query word that appears nowhere still counts against coverage, at the weight of a rare word.
    weight_sum = sum(idf)
    scored = []
    for document, counts, length in hits:
        norm = K1 * (1 - B + B * length / average)
        base = sum(w * c * (K1 + 1) / (c + norm) for w, c in zip(idf, counts))
        coverage = sum(w for w, c in zip(idf, counts) if c) / weight_sum
        scored.append((base * (0.5 + 0.5 * coverage) * document.boost, document))
    scored.sort(key=lambda row: (-row[0], row[1].title, row[1].heading))
    floor = scored[0][0] * RELATIVE_CUTOFF
    best = weight_sum * (K1 + 1)
    return [(document, min(1.0, score / best)) for score, document in scored if score >= floor]

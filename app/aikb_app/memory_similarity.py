"""Find a same-scope active memory that makes auto-save worth reviewing."""
from difflib import SequenceMatcher
import math
import unicodedata

from aikb_app import ranking, semantic

WORD_SIMILARITY = 2 / 3
# Bound local inference for large scopes. The word search ranks this shortlist.
SEMANTIC_CANDIDATES = 12
# Compare passage vectors symmetrically. The E5 cutoff comes from the corrections
# and same-subject controls in test_memory_similarity.py.
SEMANTIC_SIMILARITY = {"e5": 0.955, "bge": 0.87, "granite": 0.90, "minilm": 0.84}


def normalized(text):
    text = " ".join(ranking.fold(text).split())
    while text and (text[-1].isspace() or unicodedata.category(text[-1]).startswith("P")):
        text = text[:-1]
    return text


def _name_or_date(words):
    return bool(words) and (any(c.isdigit() for word in words for c in word)
                            or all(word[0].isupper() for word in words))


def find(text, topic, values):
    """Return a memory ID from recall's topic rows. Errors go to the review queue."""
    query = normalized(text)
    words = query.split()
    original = text.split()
    word_set = set(words)
    terms = set(ranking.query_terms(query))
    documents = []
    best = (0.0, None)
    topic_key = ranking.fold(topic).split() if topic else []
    same_topic = None
    for memory, (_, saved, saved_topic, _) in values.items():
        other = normalized(saved)
        if query == other:
            return memory
        if topic_key and topic_key == ranking.fold(saved_topic).split():
            same_topic = memory

        shared = terms.intersection(ranking.query_terms(other))
        other_words = other.split()
        if not shared and word_set.isdisjoint(other_words):
            continue
        larger = max(len(words), len(other_words))
        if min(len(words), len(other_words)) * 2 >= larger:
            alignment = SequenceMatcher(None, words, other_words)
            ratio = alignment.ratio()
            # One changed phrase can be a correction. Keep stop words and negation
            # in the alignment, even though word search drops some of them.
            changes = [span[1:] for span in alignment.get_opcodes() if span[0] != "equal"]
            one_change = False
            if len(changes) == 1:
                i, end, j, other_end = changes[0]
                size = max(end - i, other_end - j)
                name_or_date = (size <= 3 and _name_or_date(original[i:end])
                                and _name_or_date(saved.split()[j:other_end]))
                negation = "not" in words[i:end] or "not" in other_words[j:other_end]
                one_change = name_or_date or (size == 1 and (shared or negation)
                                              and (larger <= 3 or ratio >= WORD_SIMILARITY))
            if (one_change or (len(shared) >= 2 and ratio >= WORD_SIMILARITY)) and ratio > best[0]:
                best = (ratio, memory)
        if shared:
            documents.append(ranking.Document("", "", saved, memory))

    if best[1] is not None or same_topic is not None:
        return best[1] or same_topic
    if not documents or not semantic.installed():
        return None
    model = semantic.embedder(local_only=True)
    if model is None:
        raise RuntimeError("Installed meaning model could not be loaded")

    shortlist = ranking.rank(query, documents)[:SEMANTIC_CANDIDATES]
    if not shortlist:
        return None
    vector = model.vector(query, model.spec.text_prefix)
    floor = SEMANTIC_SIMILARITY[semantic.model_name().split("-", 1)[0]]
    best = (floor, None)
    for document in shortlist:
        score = float(vector @ model.vector(normalized(document.body), model.spec.text_prefix))
        if not math.isfinite(score):
            raise ValueError("Invalid meaning similarity")
        if score >= best[0]:
            best = (score, document.payload)
    return best[1]

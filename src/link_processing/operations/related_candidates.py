"""Deterministic candidate prioritization over complete saved source text.

Lexical scores select work; they never establish semantic relationships, duplicate
claims or obsolescence. Every body is tokenized in full. Pointers contribute only
their saved label. No source text or learned vocabulary leaves this module.
"""
from collections import Counter, defaultdict
from itertools import combinations
from math import log, sqrt
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from .inventory import url_identity

DEFAULT_NEIGHBORS = 5
DEFAULT_SMALL_GROUP_SIZE = 8
CONTAINMENT_WEIGHT = 0.85
STOP_WORDS = frozenset("""a an and are as at be been being but by can could did do
does doing for from had has have having he her hers him his how i if in into is
it its itself just may me more most my no nor not of on once only or other our
ours out over own same she should so some such than that the their theirs them
themselves then there these they this those through to too under until up very
was we were what when where which while who why will with would you your yours""".split())


def candidate_policy(*, neighbors=DEFAULT_NEIGHBORS, small_group_size=DEFAULT_SMALL_GROUP_SIZE):
    """Bind selection implementation/configuration independently of inference."""
    return sha256_bytes(canonical_json({"implementation_sha256": sha256_bytes(Path(__file__).read_bytes()),
        "neighbors": neighbors, "small_group_size": small_group_size, "containment_weight": CONTAINMENT_WEIGHT}))


def source_fields(document):
    """Decode the supervisor's exact source-only capsule without exposing prose."""
    text = "".join(block.text for block in document["capsule"].blocks)
    if document["representation"] == "interest":
        metadata = strict_json(text.encode())
        return metadata.get("resource_label", ""), metadata.get("source_url", "")
    prefix, separator, body = text.partition("\n\n")
    if separator and prefix.startswith("{"):
        metadata = strict_json(prefix.encode())
        if isinstance(metadata, dict) and "source_url" in metadata:
            return body, metadata["source_url"]
    # Synthetic/test capsules may contain body blocks without a metadata prefix.
    return text, ""


def version_family(url):
    """Only explicit version syntax; never erase post IDs, dates or numeric paths."""
    value = urlsplit(url_identity(url))
    path = re.sub(r"(?i)(?<=/)(?:v\d+(?:\.\d+){0,3}|\d+\.\d+(?:\.\d+){0,2})(?=/|$)", "{version}", value.path)
    query = urlencode([(key, part) for key, part in parse_qsl(value.query, keep_blank_values=True)
        if key.casefold() not in {"version", "api-version", "api_version"}])
    return urlunsplit((value.scheme, value.netloc, path, query, ""))


def _vectors(texts):
    counts, frequencies = {}, Counter()
    for identifier, text in texts.items():
        words = Counter(word for word in re.findall(r"[^\W_]{2,}", text.casefold()) if word not in STOP_WORDS)
        counts[identifier] = words
        frequencies.update(words.keys())
    size = len(texts)
    vectors, norms, masses = {}, {}, {}
    for identifier, words in counts.items():
        vector = {word: (1 + log(number)) * (log((size + 1) / (frequencies[word] + 1)) + 1) for word, number in words.items()}
        vectors[identifier] = vector
        norms[identifier] = sqrt(sum(weight * weight for weight in vector.values()))
        masses[identifier] = sum(vector.values())
    return vectors, norms, masses


def select_candidates(documents, broad_pairs, *, neighbors=DEFAULT_NEIGHBORS, small_group_size=DEFAULT_SMALL_GROUP_SIZE):
    """Top-neighbor union, all small subjects, and exact/version source families.

    A missing pair is unexamined. Ranking does not rule out paraphrases or changed
    terminology. Source families may add pairs outside shared taxonomy groups.
    """
    if type(neighbors) is not int or not 1 <= neighbors <= 100 or type(small_group_size) is not int or not 1 <= small_group_size <= 100:
        raise PipelineError("invalid-related-candidate-options")
    fields = {identifier: source_fields(document) for identifier, document in documents.items()}
    vectors, norms, masses = _vectors({identifier: value[0] for identifier, value in fields.items()})
    nearest = defaultdict(list)
    for left, right in broad_pairs.values():
        smaller, larger = vectors[left], vectors[right]
        if len(smaller) > len(larger):
            smaller, larger = larger, smaller
        dot, overlap = 0.0, 0.0
        for word, weight in smaller.items():
            other = larger.get(word, 0.0)
            dot += weight * other
            overlap += min(weight, other)
        cosine = dot / (norms[left] * norms[right]) if norms[left] and norms[right] else 0.0
        containment = overlap / min(masses[left], masses[right]) if masses[left] and masses[right] else 0.0
        score = max(cosine, CONTAINMENT_WEIGHT * containment)
        nearest[left].append((score, right))
        nearest[right].append((score, left))
    selected = {tuple(sorted((left, right))) for left, values in nearest.items()
        for _, right in sorted(values, key=lambda value: (-value[0], value[1]))[:neighbors]}
    groups, identities, versions = defaultdict(list), defaultdict(list), defaultdict(list)
    for identifier, document in documents.items():
        for topic in document.get("topics", []):
            if topic not in {"other", "unknown"}:
                groups[topic].append(identifier)
        url = fields[identifier][1]
        if url:
            identities[url_identity(url)].append(identifier)
            versions[version_family(url)].append(identifier)
    for members in groups.values():
        if len(members) <= small_group_size:
            selected.update(tuple(sorted(pair)) for pair in combinations(members, 2))
    for family in (identities, versions):
        for members in family.values():
            selected.update(tuple(sorted(pair)) for pair in combinations(members, 2))
    return {sha256_bytes(canonical_json(pair))[:32]: pair for pair in sorted(selected)}

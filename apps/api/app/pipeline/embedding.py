"""Local, dependency-free text embedder for log templates.

A signed feature-hashing vectoriser ("hashing trick") over word unigrams, word bigrams and
CamelCase sub-words, with sublinear term frequency (1 + ln tf) and per-feature weights, L2-normalised.
Deterministic across processes and machines (BLAKE2b, not Python's salted `hash`), so vectors
written by one worker are comparable with vectors written by another, and storable in pgvector.

    "Could not acquire connection from pool HikariPool-<NUM> after <NUM>ms"
      -> could, not, acquire, connection, from, pool, hikaripool, hikari, pool, after, ms, <num>,
         could_not, not_acquire, …

Mask tokens (<NUM>, <IP>, …) and wildcards carry little meaning, so they are down-weighted.
"""

import hashlib
import itertools
import math
import re
from collections import Counter

EMBEDDING_DIM = 256

_WORD_RE = re.compile(r"<[A-Z*]+>|HTTP_\d{3}|[A-Za-z][A-Za-z0-9_]*")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_ANCHOR_RE = re.compile(r"HTTP_\d{3}|\b(?:[a-z_]\w*\.)*[A-Z]\w*(?:Exception|Error)\b")
MASK_WEIGHT = 0.3
BIGRAM_WEIGHT = 0.5
SUBWORD_WEIGHT = 0.5


def features(text: str) -> Counter[str]:
    words = _WORD_RE.findall(text)
    feats: Counter[str] = Counter()
    norm: list[str] = []
    for w in words:
        if w.startswith("<"):
            norm.append(w)
            continue
        lw = w.lower()
        norm.append(lw)
        parts = _CAMEL_RE.findall(w) if not w.startswith("HTTP_") else []
        if len(parts) > 1:
            for p in parts:
                if not p.isdigit():
                    feats["s:" + p.lower()] += 1
    for w in norm:
        feats["u:" + w] += 1
    for a, b in itertools.pairwise(norm):
        feats[f"b:{a}_{b}"] += 1
    return feats


def _weight(feature: str) -> float:
    kind, _, value = feature.partition(":")
    if kind == "b":
        return BIGRAM_WEIGHT
    if kind == "s":
        return SUBWORD_WEIGHT
    return MASK_WEIGHT if value.startswith("<") else 1.0


def _slot(feature: str) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
    value = int.from_bytes(digest, "big")
    return value % EMBEDDING_DIM, 1.0 if (value >> 63) & 1 else -1.0


def embed(text: str) -> list[float]:
    vec = [0.0] * EMBEDDING_DIM
    feats = features(text) or Counter({"u:__empty__": 1})
    for feat, tf in feats.items():
        idx, sign = _slot(feat)
        vec[idx] += sign * (1.0 + math.log(tf)) * _weight(feat)
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:  # every feature cancelled out (vanishingly unlikely); fall back to a fixed direction
        vec[0] = 1.0
        return vec
    return [v / norm for v in vec]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def anchors(template: str) -> frozenset[str]:
    """Discriminative tokens that must match exactly for two signatures to be merged: HTTP status
    codes and exception class names. `GET /x HTTP_200` and `GET /x HTTP_503` are lexically close but
    mean opposite things; so are `NullPointerException` and `IllegalStateException` messages."""
    return frozenset(m.split(".")[-1] for m in _ANCHOR_RE.findall(template))

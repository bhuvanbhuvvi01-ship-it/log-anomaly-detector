"""Drain: online log template mining with a fixed-depth parse tree.

He et al., "Drain: An Online Log Parsing Approach with Fixed Depth Tree" (ICWS 2017).

    root ─ token count ─ 1st token ─ … ─ (depth-2)th token ─ leaf: [clusters]

A (pre-masked) message is routed by its token count and its first `depth - 2` tokens; tokens that
contain digits (or are already wildcards) are routed through a shared `<*>` child so variable values
can't explode the tree, and each node holds at most `max_children` children. In the leaf, the most
similar cluster is chosen by positional token similarity

    sim(template, tokens) = |{i : template[i] == tokens[i], template[i] != <*>}| / n

(ties broken by the number of wildcards). Anchor tokens (HTTP_<status>) must be equal or sim = 0. If sim >= threshold the message joins the cluster and the
positions where it differs become `<*>`; otherwise a new cluster is created.
"""

import re
from dataclasses import dataclass, field
from enum import Enum

PARAM = "<*>"
# Tokens that must match exactly and are never generalised into <*>: HTTP status codes produced by the
# access-log parser (`GET /x HTTP_200` vs `GET /x HTTP_503` share 2 of 3 tokens but mean opposite things).
ANCHOR_RE = re.compile(r"^HTTP_\d{3}$")
MAX_TOKENS = 80


class Change(Enum):
    NONE = "none"
    CREATED = "created"
    UPDATED = "updated"


@dataclass(eq=False)
class LogCluster:
    cluster_id: int
    tokens: list[str]
    size: int = 0
    signature_id: str | None = None

    @property
    def template(self) -> str:
        return " ".join(self.tokens)


@dataclass(eq=False)
class _Node:
    children: dict[str, "_Node"] = field(default_factory=dict)
    clusters: list[LogCluster] = field(default_factory=list)


def tokenize(message: str) -> list[str]:
    tokens = message.split()
    if len(tokens) > MAX_TOKENS:
        tokens = [*tokens[: MAX_TOKENS - 1], PARAM]
    return tokens


def _has_digit(token: str) -> bool:
    return any(c.isdigit() for c in token)


class Drain:
    def __init__(self, depth: int = 4, similarity: float = 0.5, max_children: int = 100) -> None:
        if depth < 3:
            raise ValueError("depth must be at least 3")
        self.max_node_depth = depth - 2  # token layers below the length layer
        self.similarity = similarity
        self.max_children = max_children
        self.root = _Node()
        self.clusters: list[LogCluster] = []

    # ---- public API ----

    def add(self, message: str) -> tuple[LogCluster, Change]:
        """Assigns a (masked) message to a cluster, creating or generalising one as needed."""
        tokens = tokenize(message)
        match = self.match(tokens)
        if match is None:
            cluster = self._new_cluster(tokens)
            cluster.size = 1
            return cluster, Change.CREATED
        match.size += 1
        merged = self._generalise(match.tokens, tokens)
        if merged != match.tokens:
            match.tokens = merged
            return match, Change.UPDATED
        return match, Change.NONE

    def add_template(self, template: str, signature_id: str | None = None) -> LogCluster:
        """Restores a previously mined template (e.g. loaded from the database) without matching."""
        cluster = self._new_cluster(tokenize(template))
        cluster.signature_id = signature_id
        return cluster

    def match(self, tokens: list[str]) -> LogCluster | None:
        leaf = self._search_leaf(tokens)
        if leaf is None:
            return None
        best: LogCluster | None = None
        best_key = (-1.0, -1)
        for cluster in leaf.clusters:
            sim, params = self.similarity_of(cluster.tokens, tokens)
            if (sim, params) > best_key:
                best, best_key = cluster, (sim, params)
        if best is not None and best_key[0] >= self.similarity:
            return best
        return None

    @staticmethod
    def similarity_of(template: list[str], tokens: list[str]) -> tuple[float, int]:
        if len(template) != len(tokens):
            return 0.0, 0
        if not tokens:
            return 1.0, 0
        same = 0
        params = 0
        for t, tok in zip(template, tokens, strict=True):
            if t != tok and (ANCHOR_RE.match(t) or ANCHOR_RE.match(tok)):
                return 0.0, 0
            if t == PARAM:
                params += 1
            elif t == tok:
                same += 1
        return same / len(tokens), params

    # ---- internals ----

    @staticmethod
    def _generalise(template: list[str], tokens: list[str]) -> list[str]:
        return [t if t == tok else PARAM for t, tok in zip(template, tokens, strict=True)]

    def _search_leaf(self, tokens: list[str]) -> _Node | None:
        node = self.root.children.get(str(len(tokens)))
        if node is None:
            return None
        for token in tokens[: self.max_node_depth]:
            nxt = node.children.get(token) or node.children.get(PARAM)
            if nxt is None:
                return None
            node = nxt
        return node

    def _new_cluster(self, tokens: list[str]) -> LogCluster:
        cluster = LogCluster(cluster_id=len(self.clusters) + 1, tokens=list(tokens))
        self.clusters.append(cluster)
        node = self.root.children.setdefault(str(len(tokens)), _Node())
        for token in tokens[: self.max_node_depth]:
            if token in node.children:
                node = node.children[token]
                continue
            if _has_digit(token) or token == PARAM:
                key = PARAM
            elif len(node.children) + (0 if PARAM in node.children else 1) < self.max_children:
                key = token  # keep one slot free for the wildcard child
            else:
                key = PARAM
            node = node.children.setdefault(key, _Node())
        node.clusters.append(cluster)
        return cluster

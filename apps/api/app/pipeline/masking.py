"""Variable-token masking applied before template mining.

Order matters: specific shapes (UUIDs, timestamps, IPs, hex ids) are replaced before the generic
number mask so that `2026-12-06T10:00:00Z` becomes `<TS>` rather than `<NUM>-<NUM>-...`.
Numbers glued to a word character (`HTTP_503`, `v2`, `sha256`) are kept: they are part of the
vocabulary, not variables. Numbers after `/`, `=`, `-`, `:` or whitespace are masked, so
`/api/orders/123` -> `/api/orders/<NUM>` and `took 30000ms` -> `took <NUM>ms`.
"""

import re

_MASKS: list[tuple[str, re.Pattern[str]]] = [
    ("<UUID>", re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")),
    ("<EMAIL>", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
    (
        "<TS>",
        re.compile(
            r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
            r"|\b\d{2}/[A-Z][a-z]{2}/\d{4}:\d{2}:\d{2}:\d{2}(?: [+-]\d{4})?"
            r"|\b\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b"
        ),
    ),
    ("<IP>", re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?![\w.])")),
    (
        "<IP>",
        re.compile(
            r"(?<![\w:])(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}(?![\w:])|(?<![\w:])(?:[0-9a-fA-F]{1,4}:){1,6}:[0-9a-fA-F]{0,4}(?![\w:])"
        ),
    ),
    ("<HEX>", re.compile(r"\b0x[0-9a-fA-F]+\b|\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{8,}\b")),
    (
        "<NUM>",
        re.compile(r"(?<![A-Za-z0-9_.<])[-+]?\d+(?:\.\d+)?(?=(?:ms|us|ns|s|m|h|d|b|kb|mb|gb|k|x|%)?(?![A-Za-z0-9_]))", re.IGNORECASE),
    ),
]

MASK_TOKENS = frozenset(name for name, _ in _MASKS)


def mask(text: str) -> str:
    for name, pattern in _MASKS:
        text = pattern.sub(name, text)
    return text


def mask_path(path: str) -> str:
    """Normalise a URL path for use as an endpoint facet: drop the query string, mask ids."""
    return mask(path.split("?", 1)[0].split("#", 1)[0]) or "/"

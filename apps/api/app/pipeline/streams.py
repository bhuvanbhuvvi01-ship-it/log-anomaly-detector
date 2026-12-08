"""Redis Streams transport between the ingestion API and the processing workers.

* Producer: `XADD` one entry per ingested batch (approximate MAXLEN cap as a last-resort guard).
* Consumers: one consumer group; each worker `XREADGROUP`s new entries (`>`), processes, then `XACK`s.
* Recovery: entries left pending by a crashed consumer are taken over with `XAUTOCLAIM` once idle for
  `claim_idle_ms`; entries delivered more than `max_deliveries` times are moved to a dead-letter stream.
* Backpressure: `backlog()` = entries not yet delivered (consumer-group lag) + delivered but unacked
  (pending). The ingestion API refuses new batches with 503 + Retry-After above a threshold.
"""

import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from redis import Redis
from redis.exceptions import ResponseError


@dataclass(frozen=True)
class StreamEntry:
    id: str
    fields: dict[str, str]


def _entries(raw: Any) -> list[StreamEntry]:
    out: list[StreamEntry] = []
    for item in raw or []:
        if item is None:
            continue
        entry_id, fields = item
        if fields is None:  # entry trimmed/deleted while pending
            continue
        out.append(StreamEntry(str(entry_id), {str(k): str(v) for k, v in dict(fields).items()}))
    return out


class LogStream:
    def __init__(self, redis: Redis, stream: str, group: str, dead_letter: str, maxlen: int = 200_000) -> None:
        self.redis = redis
        self.stream = stream
        self.group = group
        self.dead_letter = dead_letter
        self.maxlen = maxlen

    # ---- producer side ----

    def ensure_group(self) -> None:
        try:
            self.redis.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def publish(self, fields: Mapping[str, str | int | float]) -> str:
        data: Any = dict(fields)
        return str(self.redis.xadd(self.stream, data, maxlen=self.maxlen, approximate=True))

    def backlog(self) -> int:
        """Undelivered (lag) + unacknowledged (pending) entries for the consumer group."""
        try:
            groups = self.redis.xinfo_groups(self.stream)
        except ResponseError:  # stream does not exist yet
            return 0
        for g in groups:
            if str(g.get("name")) == self.group:
                lag = g.get("lag")
                pending = int(g.get("pending") or 0)
                if lag is None:  # Redis cannot compute lag after some deletions: fall back to length
                    return int(self.redis.xlen(self.stream))
                return int(lag) + pending
        return int(self.redis.xlen(self.stream))

    def info(self) -> dict[str, int]:
        try:
            length = int(self.redis.xlen(self.stream))
            groups = self.redis.xinfo_groups(self.stream)
        except ResponseError:
            return {"length": 0, "pending": 0, "lag": 0, "consumers": 0, "deadLetters": int(self.redis.xlen(self.dead_letter))}
        g = next((g for g in groups if str(g.get("name")) == self.group), {})
        return {
            "length": length,
            "pending": int(g.get("pending") or 0),
            "lag": int(g.get("lag") or 0),
            "consumers": int(g.get("consumers") or 0),
            "deadLetters": int(self.redis.xlen(self.dead_letter)),
        }

    # ---- consumer side ----

    def read(self, consumer: str, count: int, block_ms: int | None) -> list[StreamEntry]:
        raw: Any = self.redis.xreadgroup(self.group, consumer, {self.stream: ">"}, count=count, block=block_ms)
        if not raw:
            return []
        if isinstance(raw, dict):  # RESP3 shape: {stream: [entries]}
            return _entries(next(iter(raw.values())))
        return _entries(raw[0][1])

    def claim_stale(self, consumer: str, min_idle_ms: int, count: int) -> list[StreamEntry]:
        """XAUTOCLAIM: take ownership of entries idle for at least `min_idle_ms` (crashed consumers)."""
        claimed: list[StreamEntry] = []
        start = "0-0"
        while len(claimed) < count:
            res = self.redis.xautoclaim(self.stream, self.group, consumer, min_idle_ms, start_id=start, count=count)
            start = str(res[0])
            claimed += _entries(res[1])
            if start == "0-0":
                break
        return claimed

    def delivery_counts(self, ids: list[str]) -> dict[str, int]:
        if not ids:
            return {}
        rows = self.redis.xpending_range(
            self.stream, self.group, min=min(ids, key=_sort_key), max=max(ids, key=_sort_key), count=len(ids) * 4 + 10
        )
        wanted = set(ids)
        return {str(r["message_id"]): int(r["times_delivered"]) for r in rows if str(r["message_id"]) in wanted}

    def ack(self, ids: list[str]) -> int:
        if not ids:
            return 0
        return int(self.redis.xack(self.stream, self.group, *ids))

    def to_dead_letter(self, entry: StreamEntry, reason: str) -> None:
        fields: Any = {
            **entry.fields,
            "original_id": entry.id,
            "reason": reason[:300],
            "dead_at": f"{time.time():.3f}",
        }
        pipe = self.redis.pipeline()
        pipe.xadd(self.dead_letter, fields, maxlen=10_000, approximate=True)
        pipe.xack(self.stream, self.group, entry.id)
        pipe.execute()

    def consumers(self) -> list[dict[str, Any]]:
        try:
            return self.redis.xinfo_consumers(self.stream, self.group)
        except ResponseError:
            return []

    def prune_consumers(self, idle_ms: int) -> int:
        """Deletes consumers with no pending entries that have been idle longer than `idle_ms`."""
        removed = 0
        for c in self.consumers():
            if int(c.get("pending") or 0) == 0 and int(c.get("idle") or 0) > idle_ms:
                self.redis.xgroup_delconsumer(self.stream, self.group, str(c["name"]))
                removed += 1
        return removed


def _sort_key(entry_id: str) -> tuple[int, int]:
    ms, _, seq = entry_id.partition("-")
    return int(ms), int(seq or 0)

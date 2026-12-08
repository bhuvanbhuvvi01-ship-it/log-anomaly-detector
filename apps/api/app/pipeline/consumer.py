"""Stream consumer: XAUTOCLAIM stale entries, XREADGROUP new ones, process, XACK."""

import logging
import os
import secrets
import socket
import time

from redis import Redis
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.redis import dead_letter_key, stream_key
from app.pipeline import metrics
from app.pipeline.processor import BatchProcessor
from app.pipeline.registry import SignatureRegistry
from app.pipeline.streams import LogStream, StreamEntry

logger = logging.getLogger("lad.consumer")


def consumer_name() -> str:
    return f"{socket.gethostname()[:40]}-{os.getpid()}-{secrets.token_hex(3)}"


class StreamConsumer:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], redis: Redis, name: str | None = None) -> None:
        self.settings = settings
        self.redis = redis
        self.name = name or consumer_name()
        self.stream = LogStream(redis, stream_key(), settings.consumer_group, dead_letter_key(), settings.stream_maxlen)
        self.registry = SignatureRegistry(
            settings.drain_depth, settings.drain_similarity, settings.drain_max_children, settings.registry_sync_seconds
        )
        self.processor = BatchProcessor(sessions, self.registry, settings.bucket_seconds)
        self._group_ready = False
        self._last_claim = 0.0
        self.claim_every = max(0.0, settings.claim_idle_ms / 2000)

    def step(self, block_ms: int | None = None) -> int:
        """One iteration: reclaim stale entries (periodically), then read and process new ones."""
        if not self._group_ready:
            self.stream.ensure_group()
            self._group_ready = True
        handled = 0
        if time.monotonic() - self._last_claim >= self.claim_every:
            self._last_claim = time.monotonic()
            claimed = self.stream.claim_stale(self.name, self.settings.claim_idle_ms, self.settings.consumer_batch)
            if claimed:
                logger.info("reclaimed pending entries", extra={"count": len(claimed), "consumer": self.name})
                handled += self.handle(claimed, reclaimed=True)
        entries = self.stream.read(self.name, self.settings.consumer_batch, block_ms)
        handled += self.handle(entries)
        return handled

    def handle(self, entries: list[StreamEntry], reclaimed: bool = False) -> int:
        if not entries:
            return 0
        if reclaimed:
            deliveries = self.stream.delivery_counts([e.id for e in entries])
            poison = [e for e in entries if deliveries.get(e.id, 1) > self.settings.max_deliveries]
            for e in poison:
                logger.error("moving entry to dead-letter stream", extra={"entry": e.id, "deliveries": deliveries.get(e.id)})
                self.stream.to_dead_letter(e, f"failed {deliveries.get(e.id)} deliveries")
            entries = [e for e in entries if e not in poison]
        try:
            outcome = self.processor.process_entries(entries)
        except Exception:
            logger.exception("batch failed; retrying entries one by one", extra={"entries": len(entries)})
            if len(entries) == 1:
                return 0  # stays pending; reclaimed later, dead-lettered after max_deliveries
            done = 0
            for e in entries:
                try:
                    done += self.handle([e])
                except Exception:  # noqa: S112 - isolate poison entries, keep the rest flowing
                    continue
            return done
        self.stream.ack(outcome.processed + outcome.duplicates)
        metrics.record(self.redis, "out", outcome.records)
        return len(entries)

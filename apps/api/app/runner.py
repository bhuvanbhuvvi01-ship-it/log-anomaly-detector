"""Runs the stream consumer and the detection engine as background threads.

Used by `python -m app.worker` (dedicated worker process) and by the API itself when
PIPELINE_IN_PROCESS=true (single-service deployments). Any number of consumers can run (consumer
group); the detector is guarded by a Redis lock so only one process evaluates buckets at a time.
"""

import logging
import secrets
import threading
import time

from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.redis import key
from app.detection.engine import DetectionEngine
from app.pipeline.consumer import StreamConsumer

logger = logging.getLogger("lad.runner")

_RENEW = """
if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('pexpire', KEYS[1], ARGV[2]) end
if redis.call('set', KEYS[1], ARGV[1], 'NX', 'PX', ARGV[2]) then return 1 end
return 0
"""


class LeaderLock:
    """A renewable Redis lease (SET NX PX + compare-and-renew in Lua)."""

    def __init__(self, redis: Redis, name: str, ttl_ms: int) -> None:
        self.redis = redis
        self.key = key("lock", name)
        self.ttl_ms = ttl_ms
        self.token = secrets.token_hex(8)

    def acquire_or_renew(self) -> bool:
        try:
            return bool(self.redis.eval(_RENEW, 1, self.key, self.token, str(self.ttl_ms)))
        except RedisError:
            return False

    def release(self) -> None:
        try:
            if self.redis.get(self.key) == self.token:
                self.redis.delete(self.key)
        except RedisError:
            pass


class PipelineRunner:
    def __init__(
        self, settings: Settings, sessions: sessionmaker[Session], redis: Redis, consumers: int = 1, detector: bool = True
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.redis = redis
        self.n_consumers = consumers
        self.run_detector = detector
        self.stop_event = threading.Event()
        self.threads: list[threading.Thread] = []

    def start(self) -> None:
        for i in range(self.n_consumers):
            t = threading.Thread(target=self._consume, name=f"lad-consumer-{i}", daemon=True)
            t.start()
            self.threads.append(t)
        if self.run_detector:
            t = threading.Thread(target=self._detect, name="lad-detector", daemon=True)
            t.start()
            self.threads.append(t)
        logger.info("pipeline started", extra={"consumers": self.n_consumers, "detector": self.run_detector})

    def stop(self, timeout: float = 10.0) -> None:
        self.stop_event.set()
        for t in self.threads:
            t.join(timeout)

    def _consume(self) -> None:
        consumer = StreamConsumer(self.settings, self.sessions, self.redis)
        block = min(self.settings.consumer_block_ms, 2_000)
        last_prune = 0.0
        while not self.stop_event.is_set():
            try:
                consumer.step(block_ms=block)
                if time.monotonic() - last_prune > 600:
                    # Forget consumers of dead processes once they hold nothing (their pending entries
                    # were XAUTOCLAIMed by now) so XINFO reflects the live fleet.
                    consumer.stream.prune_consumers(idle_ms=3_600_000)
                    last_prune = time.monotonic()
            except Exception:
                logger.exception("consumer iteration failed; backing off")
                self.stop_event.wait(2.0)

    def _detect(self) -> None:
        engine = DetectionEngine(self.settings, self.sessions, self.redis)
        interval = self.settings.detector_interval_seconds
        lock = LeaderLock(self.redis, "detector", int(max(interval * 6, 30) * 1000))
        while not self.stop_event.is_set():
            started = time.monotonic()
            if lock.acquire_or_renew():
                try:
                    report = engine.run_cycle(max_buckets=1440)
                    if report.anomalies or report.merged or report.resolved:
                        logger.info(
                            "detector cycle",
                            extra={
                                "buckets": report.buckets,
                                "anomalies": report.anomalies,
                                "merged": report.merged,
                                "resolved": len(report.resolved),
                            },
                        )
                except Exception:
                    logger.exception("detector cycle failed")
            self.stop_event.wait(max(0.5, interval - (time.monotonic() - started)))
        lock.release()

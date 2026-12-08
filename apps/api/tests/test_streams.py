"""Redis Streams consumer group behaviour against a real Redis: XREADGROUP/XACK, XAUTOCLAIM recovery of a
crashed consumer's pending entries, idempotent redelivery, dead-lettering and backlog accounting."""

import json
import time
from typing import Any

import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.redis import get_redis
from app.pipeline.consumer import StreamConsumer
from app.pipeline.streams import StreamEntry

ORDERS = [
    "2026-12-06 10:00:01.000 ERROR 1 --- [x] c.s.Guard : Could not acquire connection from pool HikariPool-1 after 30000ms",
    "2026-12-06 10:00:02.000 ERROR 1 --- [x] c.s.Guard : Could not acquire connection from pool HikariPool-1 after 30000ms",
    "2026-12-06 10:00:03.000 INFO 1 --- [x] c.s.Repo : Order 17 persisted in 12 ms",
]


def fields(lines: list[str], service: str = "orders-service", fmt: str = "plain") -> dict[str, Any]:
    return {
        "v": 1,
        "format": fmt,
        "service": service,
        "received_at": f"{time.time():.3f}",
        "encoding": "json",
        "lines": json.dumps(lines),
        "n": len(lines),
    }


def consumer(name: str) -> StreamConsumer:
    return StreamConsumer(get_settings(), get_sessionmaker(), get_redis(), name=name)


def total_events() -> int:
    with get_sessionmaker()() as db:
        return int(db.scalar(text("SELECT coalesce(sum(count), 0) FROM signature_counts")) or 0)


def counts_by_template() -> dict[str, int]:
    with get_sessionmaker()() as db:
        rows = db.execute(text("SELECT template, total_count FROM signatures WHERE merged_into_id IS NULL")).all()
    return {str(t): int(n) for t, n in rows}


class TestConsumerGroup:
    def test_read_process_ack(self) -> None:
        c = consumer("worker-a")
        c.stream.ensure_group()
        c.stream.publish(fields(ORDERS))
        c.stream.publish(fields(['{"level":"warn","message":"Card declined for order 9","service":"payments"}'], "payments", "json"))
        assert c.stream.backlog() == 2
        assert c.step(block_ms=None) == 2
        info = c.stream.info()
        assert info["pending"] == 0 and info["lag"] == 0 and c.stream.backlog() == 0
        assert counts_by_template() == {
            "Could not acquire connection from pool HikariPool-<NUM> after <NUM>ms": 2,
            "Order <NUM> persisted in <NUM> ms": 1,
            "Card declined for order <NUM>": 1,
        }

    def test_xautoclaim_recovers_entries_of_a_crashed_consumer(self) -> None:
        crashed = consumer("worker-crashed")
        crashed.stream.ensure_group()
        ids = [crashed.stream.publish(fields(ORDERS)) for _ in range(3)]
        # worker-crashed reads (entries become pending for it) and dies before processing / XACK.
        taken = crashed.stream.read("worker-crashed", 10, None)
        assert [e.id for e in taken] == ids
        pending = get_redis().xpending(crashed.stream.stream, crashed.stream.group)
        assert pending["pending"] == 3 and pending["consumers"][0]["name"] == "worker-crashed"

        survivor = consumer("worker-b")  # CLAIM_IDLE_MS=0 in tests: anything pending is claimable
        assert survivor.step(block_ms=None) == 3
        assert get_redis().xpending(survivor.stream.stream, survivor.stream.group)["pending"] == 0
        assert total_events() == 9

    def test_redelivery_after_commit_is_idempotent(self) -> None:
        c = consumer("worker-a")
        c.stream.ensure_group()
        c.stream.publish(fields(ORDERS))
        entries = c.stream.read("worker-a", 10, None)
        first = c.processor.process_entries(entries)
        assert first.processed == [entries[0].id] and first.records == 3
        # Crash between COMMIT and XACK: the entry is delivered again (e.g. via XAUTOCLAIM).
        again = c.processor.process_entries(entries)
        assert again.processed == [] and again.duplicates == [entries[0].id]
        assert total_events() == 3

    def test_poison_entries_are_dead_lettered_after_max_deliveries(self, monkeypatch: pytest.MonkeyPatch) -> None:
        c = consumer("worker-a")
        c.stream.ensure_group()
        good = c.stream.publish(fields(ORDERS[:1]))
        bad = c.stream.publish(fields(["poison"]))

        real = c.processor.process_entries

        def flaky(entries: list[StreamEntry]) -> Any:
            if any(e.id == bad for e in entries):
                raise RuntimeError("cannot process")
            return real(entries)

        monkeypatch.setattr(c.processor, "process_entries", flaky)
        c.step(block_ms=None)  # batch fails, retried one by one: the good entry is acked, the bad one stays pending
        assert total_events() == 1
        for _ in range(get_settings().max_deliveries + 1):
            c.step(block_ms=None)  # each XAUTOCLAIM increments the delivery count
        info = c.stream.info()
        assert info["pending"] == 0 and info["deadLetters"] == 1
        dead: Any = get_redis().xrange(c.stream.dead_letter)
        assert dead[0][1]["original_id"] == bad and "deliveries" in dead[0][1]["reason"]
        assert good != bad

    def test_idle_consumers_without_pending_entries_are_pruned(self) -> None:
        c = consumer("worker-a")
        c.stream.ensure_group()
        c.stream.publish(fields(ORDERS[:1]))
        c.step(block_ms=None)
        assert [x["name"] for x in c.stream.consumers()] == ["worker-a"]
        assert c.stream.prune_consumers(idle_ms=60_000) == 0  # still fresh
        assert c.stream.prune_consumers(idle_ms=-1) == 1
        assert c.stream.consumers() == []

    def test_ensure_group_is_idempotent_and_backlog_without_stream(self) -> None:
        c = consumer("worker-a")
        assert c.stream.backlog() == 0
        c.stream.ensure_group()
        c.stream.ensure_group()
        assert c.stream.consumers() == []

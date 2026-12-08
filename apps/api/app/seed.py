"""Seeds a demo workspace: users, an ingestion API key, ~26 hours of generated microservice logs
(processed through the real parse → Drain → aggregate pipeline), then runs the detector over the
whole history so the injected incidents are detected, merged and summarised exactly as live ones.

Idempotent: does nothing if the workspace already has users or signatures, unless --force is given
(which wipes this application's tables first).

    SEED_PASSWORD=… python -m app.seed               # default: 26 hours at normal traffic
    python -m app.seed --hours 6 --scale 0.5           # smaller
    python -m app.seed --force                         # wipe and reseed
"""

import argparse
import os
import sys
import time
from datetime import UTC, datetime, timedelta

from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.redis import get_redis
from app.core.security import generate_api_key, hash_password
from app.detection.engine import DetectionEngine
from app.generator import LogGenerator, default_incidents
from app.models import ApiKey, Role, Signature, User
from app.pipeline.parsers import ParsedRecord, parse_lines
from app.pipeline.processor import BatchProcessor
from app.pipeline.registry import SignatureRegistry

TABLES = "anomalies, incidents, samples, signature_facets, signature_counts, signatures, processed_entries, kv, api_keys, users"
USERS = [
    ("admin@lad.dev", "Ada Admin", Role.ADMIN),
    ("analyst@lad.dev", "Sam Analyst", Role.ANALYST),
    ("viewer@lad.dev", "Vic Viewer", Role.VIEWER),
]


def has_data() -> bool:
    with get_sessionmaker()() as db:
        users = db.scalar(select(func.count()).select_from(User)) or 0
        sigs = db.scalar(select(func.count()).select_from(Signature)) or 0
    return users > 0 or sigs > 0


def wipe() -> None:
    with get_sessionmaker()() as db:
        db.execute(text(f"TRUNCATE {TABLES} CASCADE"))
        db.commit()


def create_users(password: str) -> str:
    """Creates the demo users and an ingestion key; returns the plaintext key."""
    with get_sessionmaker()() as db:
        pw = hash_password(password)
        users = [User(email=e, name=n, role=r, password_hash=pw) for e, n, r in USERS]
        db.add_all(users)
        db.flush()
        plaintext, prefix, digest = generate_api_key()
        db.add(ApiKey(name="demo log generator", prefix=prefix, key_hash=digest, created_by=users[0].id))
        db.commit()
    return plaintext


def load_history(hours: float, scale: float, seed: int, now: datetime) -> int:
    settings = get_settings()
    registry = SignatureRegistry(
        settings.drain_depth, settings.drain_similarity, settings.drain_max_children, settings.registry_sync_seconds
    )
    processor = BatchProcessor(get_sessionmaker(), registry, settings.bucket_seconds)
    end = now.replace(second=0, microsecond=0)
    start = end - timedelta(minutes=int(hours * 60))
    gen = LogGenerator(seed=seed, scale=scale, incidents=default_incidents(end))
    pending: list[ParsedRecord] = []
    total = 0
    for minute, batches in gen.history(start, end):
        for b in batches:
            pending += parse_lines(b.lines, b.format, b.service, now=minute + timedelta(minutes=1)).records  # type: ignore[arg-type]
        if len(pending) >= 5_000:
            total += processor.process_records(pending)
            pending = []
            print(f"\r  processed {total:,} log events (up to {minute:%H:%M} UTC)", end="", flush=True)
    if pending:
        total += processor.process_records(pending)
    print(f"\r  processed {total:,} log events{' ' * 30}")
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed demo data")
    parser.add_argument("--force", action="store_true", help="wipe existing data first")
    parser.add_argument("--hours", type=float, default=26.0)
    parser.add_argument("--scale", type=float, default=1.0, help="traffic multiplier")
    parser.add_argument("--seed", type=int, default=7, help="random seed for reproducible data")
    args = parser.parse_args()

    password = os.environ.get("SEED_PASSWORD")
    if not password:
        sys.exit("SEED_PASSWORD is required (password for the demo users)")
    if has_data() and not args.force:
        print("Database already contains data; skipping seed (use --force to wipe and reseed).")
        return
    if args.force:
        wipe()

    started = time.monotonic()
    now = datetime.now(UTC)
    key = create_users(password)
    print("Generating and processing log history…")
    load_history(args.hours, args.scale, args.seed, now)
    print("Running the detector over the history…")
    settings = get_settings()
    redis: Redis | None = get_redis()
    try:
        redis.ping()  # type: ignore[union-attr]
    except RedisError:
        redis = None  # live events are optional for the seed
    report = DetectionEngine(settings, get_sessionmaker(), redis).run_cycle(now=now, max_buckets=10**6)
    print(
        f"  evaluated {report.buckets:,} buckets: {report.anomalies} anomalies, {len(report.new_incidents)} incidents, "
        f"{report.merged} near-duplicate signatures merged, {len(report.summarized)} summaries drafted"
    )
    print(f"Done in {time.monotonic() - started:.1f}s.")
    print(f"Users: {', '.join(e for e, _, _ in USERS)} (password from SEED_PASSWORD)")
    print(f"Ingestion API key (shown once): {key}")


if __name__ == "__main__":
    main()

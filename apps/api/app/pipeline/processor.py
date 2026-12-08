"""Turns stream entries into persisted per-signature time series.

parse -> mask + Drain (signature id) -> aggregate in memory -> one transaction:
    new/changed signatures, bucket counts, facet counts, capped samples, signature totals,
    and the ids of the stream entries consumed.

Recording consumed entry ids in the same transaction makes redelivery (after a crash between COMMIT
and XACK, or an XAUTOCLAIM takeover) idempotent: already-committed entries are skipped.
"""

import json
import logging
import random
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.pipeline.parsers import FORMATS, LogFormat, ParsedRecord, clean_service, parse_lines
from app.pipeline.registry import SignatureRegistry
from app.pipeline.streams import StreamEntry

logger = logging.getLogger("lad.processor")

SAMPLES_PER_BUCKET = 3
FACETS = ("status", "endpoint", "host", "version")


def bucket_floor(ts: datetime, seconds: int) -> datetime:
    epoch = int(ts.timestamp())
    return datetime.fromtimestamp(epoch - epoch % seconds, UTC)


@dataclass
class Aggregate:
    counts: Counter[tuple[str, datetime]] = field(default_factory=Counter)
    facets: Counter[tuple[str, datetime, str, str]] = field(default_factory=Counter)
    samples: dict[tuple[str, datetime], list[tuple[datetime, str]]] = field(default_factory=dict)
    seen: Counter[tuple[str, datetime]] = field(default_factory=Counter)
    first: dict[str, datetime] = field(default_factory=dict)
    last: dict[str, datetime] = field(default_factory=dict)
    records: int = 0

    def add(self, sid: str, bucket: datetime, record: ParsedRecord) -> None:
        key = (sid, bucket)
        self.records += 1
        self.counts[key] += 1
        for facet in FACETS:
            value = record.attrs.get(facet)
            if value:
                self.facets[(sid, bucket, facet, value[:200])] += 1
        self._sample(key, record.ts, record.raw)
        self.first[sid] = min(self.first.get(sid, record.ts), record.ts)
        self.last[sid] = max(self.last.get(sid, record.ts), record.ts)

    def _sample(self, key: tuple[str, datetime], ts: datetime, line: str) -> None:
        """Reservoir sampling: each line of the bucket has an equal chance to be kept."""
        self.seen[key] += 1
        bucket_samples = self.samples.setdefault(key, [])
        if len(bucket_samples) < SAMPLES_PER_BUCKET:
            bucket_samples.append((ts, line))
        else:
            j = random.randrange(self.seen[key])
            if j < SAMPLES_PER_BUCKET:
                bucket_samples[j] = (ts, line)

    def remap(self, fn: Callable[[str], str]) -> "Aggregate":
        out = Aggregate(records=self.records)
        for (sid, b), n in self.counts.items():
            out.counts[(fn(sid), b)] += n
        for (sid, b, f, v), n in self.facets.items():
            out.facets[(fn(sid), b, f, v)] += n
        for (sid, b), lines in self.samples.items():
            target = out.samples.setdefault((fn(sid), b), [])
            target.extend(lines[: max(0, SAMPLES_PER_BUCKET - len(target))])
        for sid, ts in self.first.items():
            k = fn(sid)
            out.first[k] = min(out.first.get(k, ts), ts)
        for sid, ts in self.last.items():
            k = fn(sid)
            out.last[k] = max(out.last.get(k, ts), ts)
        return out


@dataclass
class ProcessOutcome:
    processed: list[str] = field(default_factory=list)  # entry ids committed now
    duplicates: list[str] = field(default_factory=list)  # entry ids committed by an earlier delivery
    records: int = 0
    fallbacks: int = 0


def entry_lines(entry: StreamEntry) -> tuple[list[str], LogFormat, str, datetime]:
    fmt_raw = entry.fields.get("format", "auto")
    fmt: LogFormat = fmt_raw if fmt_raw in FORMATS else "auto"
    service = clean_service(entry.fields.get("service") or "unknown", "unknown")
    try:
        received = datetime.fromtimestamp(float(entry.fields.get("received_at", "0")), UTC)
    except ValueError:
        received = datetime.now(UTC)
    if received.year < 2000:
        received = datetime.now(UTC)
    payload = entry.fields.get("lines", "")
    lines = json.loads(payload) if entry.fields.get("encoding") == "json" else payload.split("\n")
    return [str(x) for x in lines], fmt, service, received


class BatchProcessor:
    def __init__(self, sessions: sessionmaker[Session], registry: SignatureRegistry, bucket_seconds: int) -> None:
        self.sessions = sessions
        self.registry = registry
        self.bucket_seconds = bucket_seconds

    def process_entries(self, entries: Sequence[StreamEntry]) -> ProcessOutcome:
        outcome = ProcessOutcome()
        if not entries:
            return outcome
        with self.sessions() as db:
            ids = [e.id for e in entries]
            done = {
                str(r[0]) for r in db.execute(text("SELECT stream_id FROM processed_entries WHERE stream_id = ANY(:ids)"), {"ids": ids})
            }
            db.rollback()
        outcome.duplicates = [e.id for e in entries if e.id in done]
        fresh = [e for e in entries if e.id not in done]
        records: list[ParsedRecord] = []
        for entry in fresh:
            lines, fmt, service, received = entry_lines(entry)
            parsed = parse_lines(lines, fmt, service, received)
            records += parsed.records
            outcome.fallbacks += parsed.fallbacks
        outcome.records = self.process_records(records, [e.id for e in fresh])
        outcome.processed = [e.id for e in fresh]
        return outcome

    def process_records(self, records: Iterable[ParsedRecord], entry_ids: Sequence[str] = ()) -> int:
        with self.sessions() as db:
            try:
                self.registry.maybe_sync(db)
                agg = Aggregate()
                for record in records:
                    sid = self.registry.assign(record)
                    agg.add(sid, bucket_floor(record.ts, self.bucket_seconds), record)
                remap = self.registry.flush(db)
                if remap:
                    agg = agg.remap(lambda s: remap.get(s, s))
                agg = agg.remap(_canonical_resolver(db, list(agg.first)))
                persist(db, agg, entry_ids)
                db.commit()
            except Exception:
                db.rollback()
                self.registry.invalidate()
                raise
        return agg.records


def _canonical_resolver(db: Session, ids: list[str]) -> Callable[[str], str]:
    """Locks the touched signature rows (in id order, as the merger does) and resolves aliases, so a
    concurrent merge can never leave counts attached to a signature that was just folded away."""
    mapping: dict[str, str] = {}
    pending = sorted(set(ids))
    while pending:
        rows = db.execute(
            text("SELECT id, merged_into_id FROM signatures WHERE id = ANY(:ids) ORDER BY id FOR UPDATE"), {"ids": pending}
        ).all()
        nxt: list[str] = []
        for sid, merged_into in rows:
            mapping[str(sid)] = str(merged_into) if merged_into else str(sid)
            if merged_into and merged_into not in mapping:
                nxt.append(str(merged_into))
        pending = sorted(set(nxt))

    def resolve(sid: str) -> str:
        seen: set[str] = set()
        while mapping.get(sid, sid) != sid and sid not in seen:
            seen.add(sid)
            sid = mapping[sid]
        return sid

    return resolve


def persist(db: Session, agg: Aggregate, entry_ids: Sequence[str]) -> None:
    if agg.counts:
        keys = sorted(agg.counts)
        db.execute(
            text(
                "INSERT INTO signature_counts (signature_id, bucket, count) "
                "SELECT * FROM unnest(CAST(:s AS text[]), CAST(:b AS timestamptz[]), CAST(:c AS int[])) "
                "ON CONFLICT (signature_id, bucket) DO UPDATE SET count = signature_counts.count + EXCLUDED.count"
            ),
            {"s": [k[0] for k in keys], "b": [k[1] for k in keys], "c": [agg.counts[k] for k in keys]},
        )
    if agg.facets:
        fkeys = sorted(agg.facets)
        db.execute(
            text(
                "INSERT INTO signature_facets (signature_id, bucket, facet, value, count) "
                "SELECT * FROM unnest(CAST(:s AS text[]), CAST(:b AS timestamptz[]), CAST(:f AS text[]), CAST(:v AS text[]), CAST(:c AS int[])) "
                "ON CONFLICT (signature_id, bucket, facet, value) DO UPDATE SET count = signature_facets.count + EXCLUDED.count"
            ),
            {
                "s": [k[0] for k in fkeys],
                "b": [k[1] for k in fkeys],
                "f": [k[2] for k in fkeys],
                "v": [k[3] for k in fkeys],
                "c": [agg.facets[k] for k in fkeys],
            },
        )
    if agg.samples:
        skeys = list(agg.samples)
        existing = {
            (str(r[0]), r[1]): int(r[2])
            for r in db.execute(
                text(
                    "SELECT s.signature_id, s.bucket, count(*) FROM samples s "
                    "JOIN unnest(CAST(:s AS text[]), CAST(:b AS timestamptz[])) AS k(sid, bucket) ON s.signature_id = k.sid AND s.bucket = k.bucket "
                    "GROUP BY s.signature_id, s.bucket"
                ),
                {"s": [k[0] for k in skeys], "b": [k[1] for k in skeys]},
            )
        }
        rows = [
            (sid, b, ts, line)
            for (sid, b), lines in agg.samples.items()
            for ts, line in lines[: max(0, SAMPLES_PER_BUCKET - existing.get((sid, b), 0))]
        ]
        if rows:
            db.execute(
                text(
                    "INSERT INTO samples (signature_id, bucket, ts, line) "
                    "SELECT * FROM unnest(CAST(:s AS text[]), CAST(:b AS timestamptz[]), CAST(:t AS timestamptz[]), CAST(:l AS text[]))"
                ),
                {"s": [r[0] for r in rows], "b": [r[1] for r in rows], "t": [r[2] for r in rows], "l": [r[3] for r in rows]},
            )
    if agg.first:
        sids = sorted(agg.first)
        totals: Counter[str] = Counter()
        for (sid, _), n in agg.counts.items():
            totals[sid] += n
        db.execute(
            text(
                "UPDATE signatures s SET total_count = s.total_count + x.n, first_seen = LEAST(s.first_seen, x.f), last_seen = GREATEST(s.last_seen, x.l) "
                "FROM unnest(CAST(:s AS text[]), CAST(:n AS bigint[]), CAST(:f AS timestamptz[]), CAST(:l AS timestamptz[])) AS x(id, n, f, l) "
                "WHERE s.id = x.id"
            ),
            {"s": sids, "n": [totals[s] for s in sids], "f": [agg.first[s] for s in sids], "l": [agg.last[s] for s in sids]},
        )
    if entry_ids:
        db.execute(
            text(
                "INSERT INTO processed_entries (stream_id, processed_at) SELECT unnest(CAST(:ids AS text[])), now() ON CONFLICT DO NOTHING"
            ),
            {"ids": list(entry_ids)},
        )

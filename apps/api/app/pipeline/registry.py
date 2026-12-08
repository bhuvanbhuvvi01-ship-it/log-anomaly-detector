"""In-memory Drain trees backed by the `signatures` table.

Each worker process keeps one Drain tree per (service, level) and maps clusters to persistent
signature ids. New clusters get a provisional id immediately and are written in the same transaction
as the counts that reference them (`flush`). Template generalisations are written back too. Workers
periodically re-read rows changed by other workers or by the merger (`sync`), so every process
converges on the same signature set; residual divergence (two workers mining near-identical templates
concurrently) is exactly what the embedding merger cleans up.
"""

import hashlib
import time
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import new_id
from app.pipeline.drain import Change, Drain, LogCluster
from app.pipeline.embedding import embed
from app.pipeline.masking import mask
from app.pipeline.merge import merge_signatures
from app.pipeline.parsers import ParsedRecord


def template_hash(template: str) -> str:
    return hashlib.sha1(template.encode(), usedforsecurity=False).hexdigest()


@dataclass
class _NewSignature:
    cluster: LogCluster
    service: str
    level: str
    kind: str
    first_seen: datetime
    last_seen: datetime


class SignatureRegistry:
    def __init__(self, depth: int = 4, similarity: float = 0.5, max_children: int = 100, sync_seconds: float = 15.0) -> None:
        self.depth = depth
        self.similarity = similarity
        self.max_children = max_children
        self.sync_seconds = sync_seconds
        self._reset()

    def _reset(self) -> None:
        self._trees: dict[tuple[str, str], Drain] = {}
        self._clusters: dict[str, LogCluster] = {}
        self._merged: dict[str, str] = {}
        self._new: dict[str, _NewSignature] = {}
        self._dirty: dict[str, LogCluster] = {}
        self._synced_at: datetime | None = None
        self._last_sync = 0.0
        self.loaded = False

    def tree(self, service: str, level: str) -> Drain:
        key = (service, level)
        if key not in self._trees:
            self._trees[key] = Drain(self.depth, self.similarity, self.max_children)
        return self._trees[key]

    # ---- database synchronisation ----

    def load(self, db: Session) -> None:
        self._reset()
        self._apply(db, None)
        self.loaded = True
        self._last_sync = time.monotonic()

    def invalidate(self) -> None:
        """Call after a failed flush: in-memory provisional state no longer matches the database."""
        self._reset()

    def maybe_sync(self, db: Session) -> None:
        if not self.loaded:
            self.load(db)
        elif time.monotonic() - self._last_sync >= self.sync_seconds:
            self.sync(db)

    def sync(self, db: Session) -> None:
        self._apply(db, self._synced_at)
        self._last_sync = time.monotonic()

    def _apply(self, db: Session, since: datetime | None) -> None:
        sql = "SELECT id, service, level, template, merged_into_id, updated_at FROM signatures"
        rows = db.execute(text(sql + (" WHERE updated_at >= :since" if since else "") + " ORDER BY created_at, id"), {"since": since}).all()
        for sid, service, level, template, merged_into, updated_at in rows:
            if merged_into:
                self._merged[sid] = merged_into
            cluster = self._clusters.get(sid)
            if cluster is None:
                cluster = self.tree(service, level).add_template(template, sid)
                self._clusters[sid] = cluster
            elif cluster.template != template and template.count("<*>") >= cluster.template.count("<*>"):
                cluster.tokens = template.split()  # another worker generalised it further
            if self._synced_at is None or updated_at > self._synced_at:
                self._synced_at = updated_at

    # ---- assignment ----

    def assign(self, record: ParsedRecord) -> str:
        """Maps a parsed record to a signature id (possibly provisional until `flush`)."""
        cluster, change = self.tree(record.service, record.level).add(mask(record.message))
        if change is Change.CREATED or cluster.signature_id is None:
            sid = new_id("sig")
            cluster.signature_id = sid
            self._clusters[sid] = cluster
            self._new[sid] = _NewSignature(cluster, record.service, record.level, record.kind, record.ts, record.ts)
            return sid
        sid = cluster.signature_id
        pending = self._new.get(sid)
        if pending is not None:
            pending.first_seen = min(pending.first_seen, record.ts)
            pending.last_seen = max(pending.last_seen, record.ts)
        elif change is Change.UPDATED:
            self._dirty[sid] = cluster
        return self.canonical(sid)

    def canonical(self, sid: str) -> str:
        seen: set[str] = set()
        while sid in self._merged and sid not in seen:
            seen.add(sid)
            sid = self._merged[sid]
        return sid

    def flush(self, db: Session) -> dict[str, str]:
        """Writes new signatures and template changes. Returns provisional-id -> stored-id remaps."""
        remap: dict[str, str] = {}
        for sid, info in self._new.items():
            template = info.cluster.template
            row = db.execute(
                text(
                    "INSERT INTO signatures (id, service, level, kind, template, template_hash, token_count, embedding, first_seen, last_seen, "
                    "total_count, created_at, updated_at) VALUES (:id, :service, :level, :kind, :template, :hash, :tokens, :embedding, :first, :last, "
                    "0, now(), now()) ON CONFLICT (service, level, template_hash) DO NOTHING RETURNING id"
                ),
                {
                    "id": sid,
                    "service": info.service,
                    "level": info.level,
                    "kind": info.kind,
                    "template": template,
                    "hash": template_hash(template),
                    "tokens": len(info.cluster.tokens),
                    "embedding": embed(template),
                    "first": info.first_seen,
                    "last": info.last_seen,
                },
            ).first()
            if row is None:  # another worker mined the identical template first: adopt its id
                existing = db.scalar(
                    text("SELECT id FROM signatures WHERE service = :s AND level = :l AND template_hash = :h"),
                    {"s": info.service, "l": info.level, "h": template_hash(template)},
                )
                if existing is None:  # the conflicting row vanished in between: retry the batch
                    raise RuntimeError("signature insert conflicted with a row that no longer exists")
                remap[sid] = str(existing)
                info.cluster.signature_id = str(existing)
                self._clusters[str(existing)] = info.cluster
                self._clusters.pop(sid, None)
        for sid, cluster in self._dirty.items():
            template = cluster.template
            h = template_hash(template)
            meta = db.execute(text("SELECT service, level FROM signatures WHERE id = :id"), {"id": sid}).first()
            if meta is None:
                continue
            clash = db.scalar(
                text("SELECT id FROM signatures WHERE service = :s AND level = :l AND template_hash = :h AND id <> :id"),
                {"s": meta[0], "l": meta[1], "h": h, "id": sid},
            )
            if clash is not None:
                # Generalisation made this template identical to an existing signature: fold into it.
                merge_signatures(db, sid, str(clash), 1.0)
                self._merged[sid] = str(clash)
                continue
            db.execute(
                text(
                    "UPDATE signatures SET template = :t, template_hash = :h, token_count = :n, embedding = :e, updated_at = now() WHERE id = :id"
                ),
                {"t": template, "h": h, "n": len(cluster.tokens), "e": embed(template), "id": sid},
            )
        self._new.clear()
        self._dirty.clear()
        return remap

"""Embedding-based merging of near-duplicate signatures.

Drain only compares messages with the same token count and prefix, so `Could not acquire connection
from pool …` and `Could not acquire a database connection from pool …` become two signatures. The
merger embeds every template (see `embedding.py`), finds nearest neighbours with the vector store, and
folds the younger signature into the older one when

  * cosine similarity >= merge_threshold,
  * same service, level and kind (only free-text `app` signatures; HTTP templates are already structured),
  * identical anchor tokens (HTTP status codes, exception class names).
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import KeyValue, Signature, utcnow
from app.pipeline.embedding import anchors
from app.pipeline.merge import merge_signatures
from app.pipeline.vectorstore import VectorFilter, VectorStore

logger = logging.getLogger("lad.merger")
WATERMARK_KEY = "merger.watermark"


@dataclass(frozen=True)
class MergeDecision:
    source_id: str
    target_id: str
    similarity: float


def find_merge(db: Session, store: VectorStore, sig: Signature, threshold: float) -> MergeDecision | None:
    if sig.kind != "app" or sig.merged_into_id is not None:
        return None
    neighbours = store.nearest(
        db, list(sig.embedding), k=10, where=VectorFilter(service=sig.service, level=sig.level, kind="app", exclude_id=sig.id)
    )
    mine = anchors(sig.template)
    for other_id, sim in neighbours:
        if sim < threshold:
            break
        other = db.get(Signature, other_id)
        if other is None or other.merged_into_id is not None or anchors(other.template) != mine:
            continue
        # Fold the younger signature into the older (established) one.
        older, younger = (other, sig) if (other.first_seen, other.id) <= (sig.first_seen, sig.id) else (sig, other)
        return MergeDecision(source_id=younger.id, target_id=older.id, similarity=round(sim, 4))
    return None


def merge_pass(db: Session, store: VectorStore, threshold: float, limit: int = 500) -> list[MergeDecision]:
    """Checks signatures created or changed since the last pass. Commits each merge separately."""
    mark = db.get(KeyValue, WATERMARK_KEY)
    since = datetime.fromisoformat(mark.value["at"]) if mark else None
    started = utcnow()
    q = select(Signature).where(Signature.merged_into_id.is_(None), Signature.kind == "app")
    if since is not None:
        q = q.where(Signature.updated_at >= since)
    candidates = db.scalars(q.order_by(Signature.updated_at).limit(limit)).all()
    ids = [c.id for c in candidates]
    decisions: list[MergeDecision] = []
    for sid in ids:
        sig = db.get(Signature, sid)
        if sig is None or sig.merged_into_id is not None:
            continue
        decision = find_merge(db, store, sig, threshold)
        if decision is None:
            continue
        merge_signatures(db, decision.source_id, decision.target_id, decision.similarity)
        db.commit()
        db.expire_all()
        decisions.append(decision)
        logger.info(
            "merged signature", extra={"source": decision.source_id, "target": decision.target_id, "similarity": decision.similarity}
        )
    if len(ids) < limit:  # caught up: advance the watermark
        row = db.get(KeyValue, WATERMARK_KEY)
        if row is None:
            db.add(KeyValue(key=WATERMARK_KEY, value={"at": started.isoformat()}))
        else:
            row.value = {"at": started.isoformat()}
        db.commit()
    return decisions

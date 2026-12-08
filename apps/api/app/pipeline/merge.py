"""Folding one signature into another (used by the embedding merger and by template-collision handling)."""

from sqlalchemy import text
from sqlalchemy.orm import Session


def merge_signatures(db: Session, src: str, dst: str, similarity: float) -> None:
    """Moves all history of `src` onto `dst` and marks `src` as an alias. Runs inside the caller's
    transaction; both rows are locked in id order so concurrent stream workers (which lock the
    signatures they write in the same order) see either the before or the after state, never half."""
    if src == dst:
        return
    db.execute(text("SELECT id FROM signatures WHERE id IN (:a, :b) ORDER BY id FOR UPDATE"), {"a": src, "b": dst})
    p = {"src": src, "dst": dst, "sim": similarity}
    db.execute(
        text(
            "INSERT INTO signature_counts (signature_id, bucket, count) SELECT :dst, bucket, count FROM signature_counts "
            "WHERE signature_id = :src ON CONFLICT (signature_id, bucket) DO UPDATE SET count = signature_counts.count + EXCLUDED.count"
        ),
        p,
    )
    db.execute(text("DELETE FROM signature_counts WHERE signature_id = :src"), p)
    db.execute(
        text(
            "INSERT INTO signature_facets (signature_id, bucket, facet, value, count) "
            "SELECT :dst, bucket, facet, value, count FROM signature_facets WHERE signature_id = :src "
            "ON CONFLICT (signature_id, bucket, facet, value) DO UPDATE SET count = signature_facets.count + EXCLUDED.count"
        ),
        p,
    )
    db.execute(text("DELETE FROM signature_facets WHERE signature_id = :src"), p)
    db.execute(text("UPDATE samples SET signature_id = :dst WHERE signature_id = :src"), p)

    # A "never seen before" signature that turns out to be a variant of a known one was a false positive.
    affected = [str(r[0]) for r in db.execute(text("SELECT DISTINCT incident_id FROM anomalies WHERE signature_id = :src"), p).all()]
    db.execute(text("DELETE FROM anomalies WHERE signature_id = :src AND kind = 'NEW_SIGNATURE'"), p)
    db.execute(text("UPDATE anomalies SET signature_id = :dst WHERE signature_id = :src"), p)
    if affected:
        db.execute(
            text("DELETE FROM incidents i WHERE i.id = ANY(:ids) AND NOT EXISTS (SELECT 1 FROM anomalies a WHERE a.incident_id = i.id)"),
            {"ids": affected},
        )
        db.execute(text("UPDATE incidents SET summary_stale = true, updated_at = now() WHERE id = ANY(:ids)"), {"ids": affected})

    db.execute(
        text(
            "UPDATE signatures d SET total_count = d.total_count + s.total_count, first_seen = LEAST(d.first_seen, s.first_seen), "
            "last_seen = GREATEST(d.last_seen, s.last_seen), updated_at = now() FROM signatures s WHERE d.id = :dst AND s.id = :src"
        ),
        p,
    )
    db.execute(
        text(
            "UPDATE signatures SET merged_into_id = :dst, merged_similarity = :sim, merged_at = now(), total_count = 0, updated_at = now() "
            "WHERE id = :src"
        ),
        p,
    )
    # Flatten chains: aliases of src become aliases of dst.
    db.execute(text("UPDATE signatures SET merged_into_id = :dst, updated_at = now() WHERE merged_into_id = :src"), p)

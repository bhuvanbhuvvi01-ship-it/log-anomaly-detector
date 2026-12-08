"""Read-side helpers shared by the dashboard endpoints."""

import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session


def floor_to(dt: datetime, seconds: int) -> datetime:
    e = int(dt.timestamp())
    return datetime.fromtimestamp(e - e % seconds, UTC)


def pick_step(hours: int, bucket_seconds: int, max_points: int) -> int:
    """Smallest multiple of the bucket width that keeps the series at or below `max_points`."""
    span = hours * 3600
    return max(1, math.ceil(span / max_points / bucket_seconds)) * bucket_seconds


def time_axis(now: datetime, hours: int, step: int) -> list[datetime]:
    """`hours` worth of complete steps ending with the last *finished* one (a step still filling up
    would read as a sudden drop)."""
    end = floor_to(now, step) - timedelta(seconds=step)
    n = (hours * 3600) // step
    return [end - timedelta(seconds=step * (n - 1 - i)) for i in range(n)]


def signature_series(db: Session, ids: list[str], axis: list[datetime], step: int) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {i: [0] * len(axis) for i in ids}
    if not ids or not axis:
        return out
    index = {t: i for i, t in enumerate(axis)}
    rows = db.execute(
        text(
            "SELECT signature_id, to_timestamp(floor(extract(epoch FROM bucket) / :step) * :step) AS t, sum(count) "
            "FROM signature_counts WHERE signature_id = ANY(:ids) AND bucket >= :lo AND bucket < :hi GROUP BY 1, 2"
        ),
        {"ids": ids, "step": step, "lo": axis[0], "hi": axis[-1] + timedelta(seconds=step)},
    ).all()
    for sid, t, c in rows:
        i = index.get(t.astimezone(UTC))
        if i is not None:
            out[str(sid)][i] = int(c)
    return out


def volume_series(db: Session, axis: list[datetime], step: int) -> list[dict[str, object]]:
    totals: dict[datetime, dict[str, int]] = defaultdict(lambda: {"total": 0, "errors": 0, "warnings": 0})
    if axis:
        rows = db.execute(
            text(
                "SELECT to_timestamp(floor(extract(epoch FROM c.bucket) / :step) * :step) AS t, "
                "sum(c.count), sum(c.count) FILTER (WHERE s.level IN ('ERROR', 'FATAL')), sum(c.count) FILTER (WHERE s.level = 'WARN') "
                "FROM signature_counts c JOIN signatures s ON s.id = c.signature_id "
                "WHERE c.bucket >= :lo AND c.bucket < :hi GROUP BY 1"
            ),
            {"step": step, "lo": axis[0], "hi": axis[-1] + timedelta(seconds=step)},
        ).all()
        for t, total, errors, warnings in rows:
            totals[t.astimezone(UTC)] = {"total": int(total or 0), "errors": int(errors or 0), "warnings": int(warnings or 0)}
    return [{"t": t, **totals[t]} for t in axis]

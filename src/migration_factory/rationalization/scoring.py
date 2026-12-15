from __future__ import annotations

import hashlib
import hmac
import math
from typing import Sequence

from migration_factory.models import UsageMetrics


def hash_actor_id(raw_actor_id: str, secret_salt: str) -> str:
    """Privacy control: HMAC-SHA-256 hash of Power BI actor ID at ingestion; raw IDs never stored."""
    return hmac.new(
        secret_salt.encode("utf-8"),
        raw_actor_id.strip().lower().encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _percentile_ranks(values: Sequence[int]) -> list[float]:
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [1.0 if values[0] > 0 else 0.0]
    sorted_vals = sorted(values)
    ranks: list[float] = []
    for v in values:
        if v <= 0:
            ranks.append(0.0)
            continue
        less_count = sum(1 for s in sorted_vals if s < v)
        equal_count = sum(1 for s in sorted_vals if s == v)
        rank = (less_count + 0.5 * (equal_count - 1)) / max(1, n - 1)
        ranks.append(round(min(1.0, max(0.0, rank)), 4))
    return ranks


def compute_confidence(complete_days: int, join_rate: float) -> str:
    if complete_days <= 0:
        return "None"
    if complete_days >= 28 and join_rate >= 0.95:
        return "High"
    if complete_days >= 14 and join_rate >= 0.80:
        return "Medium"
    return "Low"


def score_cohort(
    raw_items: list[dict],
    complete_days: int = 28,
    join_rate: float = 0.98,
) -> dict[str, UsageMetrics]:
    """
    Transparent versioned usage score:
      S = 0.40*v + 0.25*u + 0.15*r + 0.10*t + 0.10*c
    If criticality (c) is unknown, its 0.10 weight is redistributed proportionally across v, u, r, t.
    """
    views_pct = _percentile_ranks([int(i.get("views_28d", 0)) for i in raw_items])
    viewers_pct = _percentile_ranks([int(i.get("unique_viewers_28d", 0)) for i in raw_items])
    confidence = compute_confidence(complete_days, join_rate)

    scored: list[tuple[str, UsageMetrics]] = []
    for idx, item in enumerate(raw_items):
        v = views_pct[idx]
        u = viewers_pct[idx]
        days_since = item.get("days_since_last_view")
        r = math.exp(-float(days_since) / 7.0) if days_since is not None else 0.0
        t = min(1.0, max(0.0, float(item.get("trend_ratio", 0.5))))
        c = item.get("criticality")

        if c is None:
            # Redistribute 0.10 weight proportionally across 0.90 base
            score = (0.40 * v + 0.25 * u + 0.15 * r + 0.10 * t) / 0.90
        else:
            c_clamped = min(1.0, max(0.0, float(c)))
            score = 0.40 * v + 0.25 * u + 0.15 * r + 0.10 * t + 0.10 * c_clamped

        if int(item.get("views_28d", 0)) == 0 and (c is None or float(c) < 0.5):
            score = 0.0

        metrics = UsageMetrics(
            views_28d=int(item.get("views_28d", 0)),
            unique_viewers_28d=int(item.get("unique_viewers_28d", 0)),
            days_since_last_view=days_since,
            trend_ratio=round(t, 4),
            criticality=c,
            score=round(score, 4),
            confidence=confidence,
            review_tier=3,
        )
        scored.append((item["report_id"], metrics))

    # Assign review tiers: Top 20% or criticality >= 0.9 -> Tier 1; next 15% -> Tier 2; rest -> Tier 3
    ranked = sorted(scored, key=lambda pair: (-pair[1].score, -pair[1].views_28d, pair[0]))
    tier1_cutoff = max(1, math.ceil(len(ranked) * 0.20))
    for rank_idx, (_, m) in enumerate(ranked):
        if rank_idx < tier1_cutoff or (m.criticality is not None and m.criticality >= 0.9):
            m.review_tier = 1
        elif rank_idx < tier1_cutoff + max(1, math.ceil(len(ranked) * 0.15)):
            m.review_tier = 2
        else:
            m.review_tier = 3

    return dict(scored)


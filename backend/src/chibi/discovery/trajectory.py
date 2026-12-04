"""Bounded rank trajectory and advisory threshold-crossing tracker.

Tracks how a token's opportunity rating changes over time across compatible
(mint, pair_address, methodology_version) observations. Never fabricates points,
never compares incompatible scoring versions or different pools, and never executes trades.
"""

from __future__ import annotations

import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

from chibi.domain.models import RankTrajectorySummary, RankedTokenItem

MAX_TRAJECTORY_KEYS = 300
MAX_POINTS_PER_KEY = 24
MIN_SPACING_SECONDS = 15.0
MAX_GAP_FOR_VELOCITY_SECONDS = 900.0


def _iso_to_epoch(iso_str: str) -> Optional[float]:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


class RankTrajectoryTracker:
    """In-memory bounded ring buffer (optionally hydrated from DB) for rank trajectory."""

    def __init__(self, *, threshold: float = 65.0) -> None:
        self._threshold = float(threshold)
        self._history: dict[tuple[str, str, str], deque[dict[str, Any]]] = {}

    def record_and_summarize(
        self,
        item: RankedTokenItem,
        *,
        threshold: Optional[float] = None,
        now_ts: Optional[float] = None,
    ) -> RankTrajectorySummary:
        """Record a valid, non-stale observation and return its RankTrajectorySummary."""
        thresh = self._threshold if threshold is None else float(threshold)
        now = time.time() if now_ts is None else now_ts
        obs_ts = _iso_to_epoch(item.observed_at) or now
        obs_iso = item.observed_at or datetime.fromtimestamp(obs_ts, tz=timezone.utc).isoformat()
        key = (item.mint, item.pair_address, item.methodology_version)

        buf = self._history.get(key)
        if buf is None:
            if len(self._history) >= MAX_TRAJECTORY_KEYS:
                oldest = min(
                    self._history.keys(),
                    key=lambda k: float(self._history[k][-1]["ts"]) if self._history[k] else 0.0,
                )
                self._history.pop(oldest, None)
            buf = deque(maxlen=MAX_POINTS_PER_KEY)
            self._history[key] = buf

        # Only record fresh/valid observations; respect minimum spacing to avoid duplicate noise
        if not item.is_stale and item.freshness_status != "STALE":
            should_append = True
            if buf:
                last_ts = float(buf[-1]["ts"])
                if (obs_ts - last_ts) < MIN_SPACING_SECONDS:
                    should_append = False
            if should_append:
                buf.append(
                    {
                        "ts": obs_ts,
                        "observed_at": obs_iso,
                        "rank_score": float(item.rank_score),
                        "market_state": item.market_state,
                        "methodology_version": item.methodology_version,
                        "evidence_quality_score": float(item.evidence_quality.score),
                        "has_enrichment": bool(
                            item.evidence.get("candle_count", 0) >= 3 or item.evidence.get("tx_count")
                        ),
                        "warning_count": len(item.risk_warnings),
                        "safety_status": item.safety_status,
                    }
                )

        points = list(buf)
        qualifies_now = float(item.rank_score) >= thresh

        # Count consecutive qualifying observations from most recent backwards
        consec = 0
        for pt in reversed(points):
            if float(pt["rank_score"]) >= thresh:
                consec += 1
            else:
                break

        history_out = [
            {
                "ts": pt["observed_at"],
                "rank_score": pt["rank_score"],
                "market_state": pt["market_state"],
                "methodology_version": pt["methodology_version"],
            }
            for pt in points[-12:]
        ]

        if len(points) < 2:
            return RankTrajectorySummary(
                current_rank_score=float(item.rank_score),
                current_observed_at=obs_iso,
                history_count=len(points),
                consecutive_qualifying_observations=consec,
                threshold=thresh,
                qualifies_threshold=qualifies_now,
                signal_label="INSUFFICIENT_HISTORY",
                methodology_version=item.methodology_version,
                history_points=history_out,
            )

        prev = points[-2]
        curr = points[-1]
        dt_gap = float(curr["ts"]) - float(prev["ts"])
        if dt_gap < MIN_SPACING_SECONDS or dt_gap > MAX_GAP_FOR_VELOCITY_SECONDS:
            return RankTrajectorySummary(
                previous_rank_score=float(prev["rank_score"]),
                current_rank_score=float(curr["rank_score"]),
                rank_change=None,
                previous_observed_at=str(prev["observed_at"]),
                current_observed_at=str(curr["observed_at"]),
                history_count=len(points),
                consecutive_qualifying_observations=consec,
                threshold=thresh,
                qualifies_threshold=qualifies_now,
                signal_label="INSUFFICIENT_HISTORY",
                methodology_version=item.methodology_version,
                history_points=history_out,
            )

        prev_score = float(prev["rank_score"])
        curr_score = float(curr["rank_score"])
        rank_change = round(curr_score - prev_score, 2)
        prev_qual = prev_score >= thresh
        curr_qual = curr_score >= thresh

        if not prev_qual and curr_qual:
            crossing = "UPWARD"
        elif prev_qual and not curr_qual:
            crossing = "DOWNWARD"
        else:
            crossing = "NONE"

        prev_state = str(prev["market_state"])
        curr_state = str(curr["market_state"])
        state_transition = f"{prev_state} -> {curr_state}" if prev_state != curr_state else None

        enrichment_induced = (
            rank_change >= 5.0
            and not bool(prev.get("has_enrichment"))
            and bool(curr.get("has_enrichment"))
        )
        eq_drop = float(curr.get("evidence_quality_score") or 0.0) - float(prev.get("evidence_quality_score") or 0.0)
        new_warning = int(curr.get("warning_count") or 0) > int(prev.get("warning_count") or 0)

        if new_warning or (curr.get("safety_status") == "WARNINGS" and prev.get("safety_status") != "WARNINGS"):
            signal = "RISK_WARNING_EMERGING"
        elif eq_drop <= -15.0 or item.evidence_quality.freshness_status == "STALE":
            signal = "DETERIORATING_EVIDENCE"
        elif consec >= 2 and curr_qual and rank_change >= -3.0:
            signal = "SUSTAINED_ACTIVITY"
        elif rank_change >= 3.0 and not enrichment_induced:
            signal = "RISING_ACTIVITY"
        elif rank_change <= -4.0 or crossing == "DOWNWARD":
            signal = "COOLING_ACTIVITY"
        else:
            signal = "NEUTRAL"

        return RankTrajectorySummary(
            previous_rank_score=prev_score,
            current_rank_score=curr_score,
            rank_change=rank_change,
            previous_observed_at=str(prev["observed_at"]),
            current_observed_at=str(curr["observed_at"]),
            history_count=len(points),
            consecutive_qualifying_observations=consec,
            threshold=thresh,
            qualifies_threshold=qualifies_now,
            threshold_crossing=crossing,  # type: ignore[arg-type]
            market_state_transition=state_transition,
            signal_label=signal,  # type: ignore[arg-type]
            enrichment_induced_change=enrichment_induced,
            methodology_version=item.methodology_version,
            history_points=history_out,
        )

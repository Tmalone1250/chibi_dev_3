"""Forward market outcome tracker (+1m, +5m, +15m, +30m) and signal-quality analytics.

Distinguishes PENDING, OBSERVED, and MISSING horizons without fabricating prices.
Uses pool-specific outcome identity (mint, pair_address) throughout.
Tracks forward market price movements only — never represents executable trading profits.
"""

from __future__ import annotations

import asyncio
import logging
import statistics
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Literal, Optional

import httpx

from chibi.clients.dexscreener import (
    fetch_dexscreener_pairs_batched,
    select_pinned_dexscreener_pair,
)
from chibi.config import TerminalConfig
from chibi.discovery.provider_health import ProviderHealthTracker
from chibi.domain.models import RANKING_METHODOLOGY_VERSION, RankedTokenItem
from chibi.domain.pool_identity import is_valid_pool_address
from chibi.storage.database import TerminalDatabase

EnrollmentStatus = Literal["ENROLLED", "DEDUPLICATED", "CAPACITY_EXCLUDED", "NO_BASELINE_PRICE"]

logger = logging.getLogger("chibi.discovery.outcomes")

MAX_ACTIVE_OUTCOMES = 90
DEDUP_WINDOW_SECONDS = 900.0
# Tightened observation windows: (label, intended_seconds, min_seconds, max_seconds)
HORIZONS: tuple[tuple[str, float, float, float], ...] = (
    ("1m", 60.0, 45.0, 95.0),
    ("5m", 300.0, 270.0, 360.0),
    ("15m", 900.0, 840.0, 990.0),
    ("30m", 1800.0, 1740.0, 1920.0),
)

SCORE_BANDS: tuple[tuple[str, float, float], ...] = (
    ("Below 40", 0.0, 40.0),
    ("40-49", 40.0, 50.0),
    ("50-59", 50.0, 60.0),
    ("60-64", 60.0, 65.0),
    ("65-69", 65.0, 70.0),
    ("70-79", 70.0, 80.0),
    ("80-100", 80.0, 100.01),
)


def classify_score_band(rank_score: Optional[float]) -> str:
    if rank_score is None:
        return "UNKNOWN"
    s = float(rank_score)
    for label, lo, hi in SCORE_BANDS:
        if lo <= s < hi:
            return label
    return "Below 40" if s < 0 else "80-100"


def select_representative_outcome_candidates(
    ranked_items: list[RankedTokenItem],
    *,
    max_per_cycle: int = 12,
) -> list[tuple[RankedTokenItem, str]]:
    """Select a bounded representative sample across all available score bands.

    Ensures candidates below the user threshold (>=65) are represented alongside top-scoring
    candidates without increasing provider request volume.
    """
    eligible = [r for r in ranked_items if r.price_usd > 0]
    if not eligible:
        return []

    by_band: dict[str, list[RankedTokenItem]] = {label: [] for label, _, _ in SCORE_BANDS}
    for item in eligible:
        band = classify_score_band(item.rank_score)
        by_band.setdefault(band, []).append(item)

    selected: list[tuple[RankedTokenItem, str]] = []
    seen_keys: set[tuple[str, str]] = set()

    # Round-robin 1 item per populated band first to guarantee representative band coverage
    for label, _, _ in reversed(SCORE_BANDS):
        if len(selected) >= max_per_cycle:
            break
        bucket = by_band.get(label) or []
        if bucket:
            it = bucket[0]
            k = (it.mint, it.pair_address)
            if k not in seen_keys:
                seen_keys.add(k)
                selected.append((it, f"representative_band:{label}"))

    # Fill remaining capacity with highest-ranked items
    for it in eligible:
        if len(selected) >= max_per_cycle:
            break
        k = (it.mint, it.pair_address)
        if k not in seen_keys:
            seen_keys.add(k)
            selected.append((it, "top_ranked"))

    return selected


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iso_to_epoch(iso_str: str) -> float:
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return time.time()


class RecommendationOutcomeTracker:
    """Bounded forward market observer backed by DuckDB recommendation_outcomes."""

    def __init__(
        self,
        db: TerminalDatabase,
        health_tracker: Optional[ProviderHealthTracker] = None,
    ) -> None:
        self._db = db
        self._health = health_tracker
        self._last_recorded_by_pool: dict[tuple[str, str], float] = {}
        self._active: dict[str, dict[str, Any]] = {}
        self._hydrate_pending()

    def _hydrate_pending(self) -> None:
        """Reload unfinalized outcomes from DuckDB on startup."""
        for row in self._db.list_pending_outcomes(limit=MAX_ACTIVE_OUTCOMES):
            rec = dict(row)
            rec["_ts"] = _iso_to_epoch(str(rec.get("recommended_at") or ""))
            self._active[str(rec["id"])] = rec
            pool_key = (str(rec["mint"]), str(rec.get("pair_address") or ""))
            self._last_recorded_by_pool[pool_key] = max(
                self._last_recorded_by_pool.get(pool_key, 0.0),
                float(rec["_ts"]),
            )

    @property
    def active_count(self) -> int:
        return len(self._active)

    def record_recommendation(
        self,
        *,
        recommendation_id: str,
        mint: str,
        symbol: str,
        pair_address: str = "",
        rank_score: Optional[float] = None,
        market_state: Optional[str] = None,
        methodology_version: str = RANKING_METHODOLOGY_VERSION,
        enrollment_reason: str = "top_ranked",
        evidence_quality_score: Optional[float] = None,
        evidence_quality_band: Optional[str] = None,
        safety_status: Optional[str] = None,
        baseline_price_source: str = "dexscreener_pinned_pair",
        threshold_crossing: Optional[str] = None,
        baseline_price_usd: Optional[float] = None,
        baseline_mc_usd: Optional[float] = None,
        baseline_liq_usd: Optional[float] = None,
        recommended_at: Optional[str] = None,
        now_ts: Optional[float] = None,
        persist: bool = True,
    ) -> tuple[Optional[str], EnrollmentStatus]:
        """Enroll a persisted recommendation snapshot for pool-pinned forward outcome observation."""
        oid, status, _rec = self.prepare_recommendation(
            recommendation_id=recommendation_id,
            mint=mint,
            symbol=symbol,
            pair_address=pair_address,
            rank_score=rank_score,
            market_state=market_state,
            methodology_version=methodology_version,
            enrollment_reason=enrollment_reason,
            evidence_quality_score=evidence_quality_score,
            evidence_quality_band=evidence_quality_band,
            safety_status=safety_status,
            baseline_price_source=baseline_price_source,
            threshold_crossing=threshold_crossing,
            baseline_price_usd=baseline_price_usd,
            baseline_mc_usd=baseline_mc_usd,
            baseline_liq_usd=baseline_liq_usd,
            recommended_at=recommended_at,
            now_ts=now_ts,
        )
        if persist and _rec is not None:
            self._db.upsert_outcome(_rec)
        return oid, status

    def prepare_recommendation(
        self,
        *,
        recommendation_id: str,
        mint: str,
        symbol: str,
        pair_address: str = "",
        rank_score: Optional[float] = None,
        market_state: Optional[str] = None,
        methodology_version: str = RANKING_METHODOLOGY_VERSION,
        enrollment_reason: str = "top_ranked",
        evidence_quality_score: Optional[float] = None,
        evidence_quality_band: Optional[str] = None,
        safety_status: Optional[str] = None,
        baseline_price_source: str = "dexscreener_pinned_pair",
        threshold_crossing: Optional[str] = None,
        baseline_price_usd: Optional[float] = None,
        baseline_mc_usd: Optional[float] = None,
        baseline_liq_usd: Optional[float] = None,
        recommended_at: Optional[str] = None,
        now_ts: Optional[float] = None,
    ) -> tuple[Optional[str], EnrollmentStatus, Optional[dict[str, Any]]]:
        """Prepare a pool-specific outcome enrollment record in memory."""
        now = time.time() if now_ts is None else now_ts
        pool_key = (mint, pair_address)
        last = self._last_recorded_by_pool.get(pool_key, 0.0)
        if (now - last) < DEDUP_WINDOW_SECONDS:
            return None, "DEDUPLICATED", None

        has_base = isinstance(baseline_price_usd, (int, float)) and float(baseline_price_usd) > 0
        if not has_base:
            return None, "NO_BASELINE_PRICE", None

        if len(self._active) >= MAX_ACTIVE_OUTCOMES:
            return None, "CAPACITY_EXCLUDED", None

        oid = f"out-{uuid.uuid4().hex[:12]}"
        rec_iso = recommended_at or datetime.fromtimestamp(now, tz=timezone.utc).isoformat()
        rec: dict[str, Any] = {
            "id": oid,
            "recommendation_id": recommendation_id,
            "mint": mint,
            "symbol": symbol,
            "pair_address": pair_address,
            "rank_score": rank_score,
            "market_state": market_state,
            "methodology_version": methodology_version,
            "enrollment_band": classify_score_band(rank_score),
            "enrollment_reason": enrollment_reason,
            "evidence_quality_score": evidence_quality_score,
            "evidence_quality_band": evidence_quality_band,
            "safety_status": safety_status,
            "baseline_price_source": baseline_price_source,
            "threshold_crossing": threshold_crossing,
            "baseline_price_usd": float(baseline_price_usd),
            "baseline_mc_usd": baseline_mc_usd,
            "baseline_liq_usd": baseline_liq_usd,
            "recommended_at": rec_iso,
            "price_1m_usd": None,
            "return_1m_pct": None,
            "status_1m": "PENDING",
            "observed_at_1m": None,
            "elapsed_seconds_1m": None,
            "timing_deviation_seconds_1m": None,
            "observed_price_source_1m": None,
            "price_5m_usd": None,
            "return_5m_pct": None,
            "status_5m": "PENDING",
            "observed_at_5m": None,
            "elapsed_seconds_5m": None,
            "timing_deviation_seconds_5m": None,
            "observed_price_source_5m": None,
            "price_15m_usd": None,
            "return_15m_pct": None,
            "status_15m": "PENDING",
            "observed_at_15m": None,
            "elapsed_seconds_15m": None,
            "timing_deviation_seconds_15m": None,
            "observed_price_source_15m": None,
            "price_30m_usd": None,
            "return_30m_pct": None,
            "status_30m": "PENDING",
            "observed_at_30m": None,
            "elapsed_seconds_30m": None,
            "timing_deviation_seconds_30m": None,
            "observed_price_source_30m": None,
            "mfe_pct": None,
            "mae_pct": None,
            "finalized": False,
            "last_checked_at": rec_iso,
            "_ts": now,
        }
        self._last_recorded_by_pool[pool_key] = now
        self._active[oid] = rec
        return oid, "ENROLLED", rec

    @staticmethod
    def _finalize_missing(rec: dict[str, Any], now_ts: float) -> None:
        for label, _intended, _start, _end in HORIZONS:
            if rec.get(f"status_{label}") == "PENDING":
                rec[f"status_{label}"] = "MISSING"
        rec["finalized"] = True
        rec["last_checked_at"] = datetime.fromtimestamp(now_ts, tz=timezone.utc).isoformat()

    def apply_price_observations(
        self,
        prices_by_mint: Optional[dict[str, float]] = None,
        *,
        prices_by_pool: Optional[dict[tuple[str, str], float]] = None,
        price_source: str = "dexscreener_pinned_pair",
        now_ts: Optional[float] = None,
    ) -> int:
        """Update active outcome records from observed pool-specific market prices."""
        now = time.time() if now_ts is None else now_ts
        now_iso = datetime.fromtimestamp(now, tz=timezone.utc).isoformat()
        updated = 0
        to_remove: list[str] = []
        by_mint = prices_by_mint or {}

        dirty: list[dict[str, Any]] = []
        for oid, rec in list(self._active.items()):
            elapsed = max(0.0, now - float(rec["_ts"]))
            base_px = rec.get("baseline_price_usd")
            pool_key = (str(rec["mint"]), str(rec.get("pair_address") or ""))
            if prices_by_pool is not None:
                obs_px = prices_by_pool.get(pool_key)
            else:
                obs_px = by_mint.get(rec["mint"])
            changed = False

            if isinstance(base_px, (int, float)) and base_px > 0 and isinstance(obs_px, (int, float)) and obs_px > 0:
                pct = round(((obs_px - float(base_px)) / float(base_px)) * 100.0, 2)
                rec["mfe_pct"] = pct if rec["mfe_pct"] is None else max(float(rec["mfe_pct"]), pct)
                rec["mae_pct"] = pct if rec["mae_pct"] is None else min(float(rec["mae_pct"]), pct)
                changed = True

                for label, intended_sec, min_sec, max_sec in HORIZONS:
                    if rec.get(f"status_{label}") == "PENDING":
                        if min_sec <= elapsed <= max_sec:
                            rec[f"price_{label}_usd"] = obs_px
                            rec[f"return_{label}_pct"] = pct
                            rec[f"status_{label}"] = "OBSERVED"
                            rec[f"observed_at_{label}"] = now_iso
                            rec[f"elapsed_seconds_{label}"] = round(elapsed, 1)
                            rec[f"timing_deviation_seconds_{label}"] = round(elapsed - intended_sec, 1)
                            rec[f"observed_price_source_{label}"] = price_source
                        elif elapsed > max_sec:
                            rec[f"status_{label}"] = "MISSING"
            else:
                for label, _intended_sec, _min_sec, max_sec in HORIZONS:
                    if rec.get(f"status_{label}") == "PENDING" and elapsed > max_sec:
                        rec[f"status_{label}"] = "MISSING"
                        changed = True

            all_resolved = all(rec.get(f"status_{label}") != "PENDING" for label, _, _, _ in HORIZONS)
            if all_resolved or elapsed >= 2100.0:
                self._finalize_missing(rec, now)
                to_remove.append(oid)
                changed = True

            if changed:
                rec["last_checked_at"] = now_iso
                dirty.append(dict(rec))
                updated += 1

        if dirty:
            self._db.upsert_outcomes_batch(dirty)

        for oid in to_remove:
            self._active.pop(oid, None)
        return updated

    async def poll_once(
        self,
        config: TerminalConfig,
        http_client: httpx.AsyncClient,
        *,
        now_ts: Optional[float] = None,
    ) -> int:
        """Fetch latest pool-pinned DexScreener prices for active outcomes (never substituting pools)."""
        if not self._active:
            return 0
        mints = list({str(r["mint"]) for r in self._active.values()})
        pairs = await fetch_dexscreener_pairs_batched(http_client, config, mints)
        if pairs and self._health:
            self._health.record_success("dexscreener")

        prices_by_pool: dict[tuple[str, str], float] = {}
        for rec in self._active.values():
            mint = str(rec["mint"])
            pair_addr = str(rec.get("pair_address") or "").strip()
            if not is_valid_pool_address(pair_addr, mint):
                continue
            pair, match_status = select_pinned_dexscreener_pair(
                pairs,
                mint=mint,
                pair_address=pair_addr,
            )
            if pair is not None and match_status in ("MATCHED", "INCOMPLETE_DATA"):
                try:
                    px = float(pair.get("priceUsd") or 0.0)
                    if px > 0:
                        prices_by_pool[(mint, pair_addr)] = px
                except (TypeError, ValueError):
                    pass
        return await asyncio.to_thread(
            self.apply_price_observations,
            None,
            prices_by_pool=prices_by_pool,
            price_source="dexscreener_pinned_pair",
            now_ts=now_ts,
        )


def _summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute bounded descriptive statistics over a cohort of persisted outcome rows."""
    n = len(rows)
    if n == 0:
        return {
            "sample_count": 0,
            "horizons": {},
            "median_mfe_pct": None,
            "median_mae_pct": None,
            "severe_drawdown_freq_pct": None,
        }

    horizons_out: dict[str, Any] = {}
    for label, _, _, _ in HORIZONS:
        obs_vals = [
            float(r[f"return_{label}_pct"])
            for r in rows
            if r.get(f"status_{label}") == "OBSERVED" and r.get(f"return_{label}_pct") is not None
        ]
        obs_n = len(obs_vals)
        pos_n = sum(1 for v in obs_vals if v > 0.0)
        horizons_out[label] = {
            "observed_count": obs_n,
            "missing_count": sum(1 for r in rows if r.get(f"status_{label}") == "MISSING"),
            "pending_count": sum(1 for r in rows if r.get(f"status_{label}") == "PENDING"),
            "coverage_pct": round((obs_n / n) * 100.0, 1),
            "median_return_pct": round(statistics.median(obs_vals), 2) if obs_vals else None,
            "mean_return_pct": round(sum(obs_vals) / obs_n, 2) if obs_vals else None,
            "positive_return_freq_pct": round((pos_n / obs_n) * 100.0, 1) if obs_n > 0 else None,
        }

    mfe_vals = [float(r["mfe_pct"]) for r in rows if r.get("mfe_pct") is not None]
    mae_vals = [float(r["mae_pct"]) for r in rows if r.get("mae_pct") is not None]
    severe_dd = sum(1 for v in mae_vals if v <= -15.0)
    return {
        "sample_count": n,
        "horizons": horizons_out,
        "median_mfe_pct": round(statistics.median(mfe_vals), 2) if mfe_vals else None,
        "median_mae_pct": round(statistics.median(mae_vals), 2) if mae_vals else None,
        "severe_drawdown_freq_pct": round((severe_dd / len(mae_vals)) * 100.0, 1) if mae_vals else None,
    }


def compute_outcome_analytics(
    rows: list[dict[str, Any]],
    *,
    methodology_version: Optional[str] = None,
) -> dict[str, Any]:
    """Compute lightweight signal-quality analytics across score bands, states, quality, and risk."""
    filtered = rows
    if methodology_version:
        filtered = [r for r in rows if (r.get("methodology_version") or "rank-v1.0") == methodology_version]

    cohorts: dict[str, int] = {}
    for r in rows:
        mv = str(r.get("methodology_version") or "rank-v1.0")
        cohorts[mv] = cohorts.get(mv, 0) + 1

    by_band: dict[str, list[dict[str, Any]]] = {label: [] for label, _, _ in SCORE_BANDS}
    by_state: dict[str, list[dict[str, Any]]] = {}
    by_eq: dict[str, list[dict[str, Any]]] = {}
    by_risk: dict[str, list[dict[str, Any]]] = {}
    upward_crossings: list[dict[str, Any]] = []

    for r in filtered:
        band = str(r.get("enrollment_band") or classify_score_band(r.get("rank_score")))
        by_band.setdefault(band, []).append(r)

        st = str(r.get("market_state") or "UNKNOWN")
        by_state.setdefault(st, []).append(r)

        eq = str(r.get("evidence_quality_band") or "UNRECORDED")
        by_eq.setdefault(eq, []).append(r)

        rk = str(r.get("safety_status") or "UNRECORDED")
        by_risk.setdefault(rk, []).append(r)

        if r.get("threshold_crossing") == "UPWARD":
            upward_crossings.append(r)

    return {
        "total_outcomes": len(filtered),
        "methodology_filter": methodology_version,
        "methodology_cohorts": cohorts,
        "overall": _summarize_group(filtered),
        "by_score_band": {k: _summarize_group(v) for k, v in by_band.items()},
        "by_market_state": {k: _summarize_group(v) for k, v in sorted(by_state.items())},
        "by_evidence_quality": {k: _summarize_group(v) for k, v in sorted(by_eq.items())},
        "by_risk_category": {k: _summarize_group(v) for k, v in sorted(by_risk.items())},
        "upward_threshold_crossings": _summarize_group(upward_crossings),
        "sampling_limitations": [
            "Bounded representative sampling across score bands; subject to deduplication (15m) and capacity limits.",
            "Forward market price changes are not executable trading profits (exclude slippage, fees, and liquidity impact).",
            "Small sample sizes should not be interpreted as established predictive relationships.",
        ],
    }

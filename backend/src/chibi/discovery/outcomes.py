"""Forward market outcome tracker (+1m, +5m, +15m, +30m) for persisted recommendations.

Distinguishes PENDING, OBSERVED, and MISSING horizons without fabricating prices.
Tracks forward market price movements only — never represents executable trading profits.
"""

from __future__ import annotations

import asyncio
import logging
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
from chibi.domain.pool_identity import is_valid_pool_address
from chibi.storage.database import TerminalDatabase

EnrollmentStatus = Literal["ENROLLED", "DEDUPLICATED", "CAPACITY_EXCLUDED", "NO_BASELINE_PRICE"]

logger = logging.getLogger("chibi.discovery.outcomes")

MAX_ACTIVE_OUTCOMES = 90
DEDUP_WINDOW_SECONDS = 900.0
HORIZONS: tuple[tuple[str, float, float], ...] = (
    ("1m", 60.0, 180.0),
    ("5m", 300.0, 480.0),
    ("15m", 900.0, 1200.0),
    ("30m", 1800.0, 2400.0),
)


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
        self._last_recorded_by_mint: dict[str, float] = {}
        self._active: dict[str, dict[str, Any]] = {}
        self._hydrate_pending()

    def _hydrate_pending(self) -> None:
        """Reload unfinalized outcomes from DuckDB on startup."""
        for row in self._db.list_pending_outcomes(limit=MAX_ACTIVE_OUTCOMES):
            rec = dict(row)
            rec["_ts"] = _iso_to_epoch(str(rec.get("recommended_at") or ""))
            self._active[str(rec["id"])] = rec
            self._last_recorded_by_mint[str(rec["mint"])] = max(
                self._last_recorded_by_mint.get(str(rec["mint"]), 0.0),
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
        baseline_price_usd: Optional[float] = None,
        baseline_mc_usd: Optional[float] = None,
        baseline_liq_usd: Optional[float] = None,
        recommended_at: Optional[str] = None,
        now_ts: Optional[float] = None,
    ) -> tuple[Optional[str], EnrollmentStatus, Optional[dict[str, Any]]]:
        """Prepare an outcome enrollment record in memory (caller can batch-persist it)."""
        now = time.time() if now_ts is None else now_ts
        last = self._last_recorded_by_mint.get(mint, 0.0)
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
            "baseline_price_usd": float(baseline_price_usd),
            "baseline_mc_usd": baseline_mc_usd,
            "baseline_liq_usd": baseline_liq_usd,
            "recommended_at": rec_iso,
            "price_1m_usd": None,
            "return_1m_pct": None,
            "status_1m": "PENDING",
            "price_5m_usd": None,
            "return_5m_pct": None,
            "status_5m": "PENDING",
            "price_15m_usd": None,
            "return_15m_pct": None,
            "status_15m": "PENDING",
            "price_30m_usd": None,
            "return_30m_pct": None,
            "status_30m": "PENDING",
            "mfe_pct": None,
            "mae_pct": None,
            "finalized": False,
            "last_checked_at": rec_iso,
            "_ts": now,
        }
        self._last_recorded_by_mint[mint] = now
        self._active[oid] = rec
        return oid, "ENROLLED", rec

    @staticmethod
    def _finalize_missing(rec: dict[str, Any], now_ts: float) -> None:
        for label, _start, _end in HORIZONS:
            if rec.get(f"status_{label}") == "PENDING":
                rec[f"status_{label}"] = "MISSING"
        rec["finalized"] = True
        rec["last_checked_at"] = datetime.fromtimestamp(now_ts, tz=timezone.utc).isoformat()

    def apply_price_observations(
        self,
        prices_by_mint: dict[str, float],
        *,
        now_ts: Optional[float] = None,
    ) -> int:
        """Update active outcome records from observed market prices."""
        now = time.time() if now_ts is None else now_ts
        now_iso = datetime.fromtimestamp(now, tz=timezone.utc).isoformat()
        updated = 0
        to_remove: list[str] = []

        dirty: list[dict[str, Any]] = []
        for oid, rec in list(self._active.items()):
            elapsed = max(0.0, now - float(rec["_ts"]))
            base_px = rec.get("baseline_price_usd")
            obs_px = prices_by_mint.get(rec["mint"])
            changed = False

            if isinstance(base_px, (int, float)) and base_px > 0 and isinstance(obs_px, (int, float)) and obs_px > 0:
                pct = round(((obs_px - float(base_px)) / float(base_px)) * 100.0, 2)
                rec["mfe_pct"] = pct if rec["mfe_pct"] is None else max(float(rec["mfe_pct"]), pct)
                rec["mae_pct"] = pct if rec["mae_pct"] is None else min(float(rec["mae_pct"]), pct)
                changed = True

                for label, min_sec, max_sec in HORIZONS:
                    if rec.get(f"status_{label}") == "PENDING":
                        if min_sec <= elapsed <= max_sec:
                            rec[f"price_{label}_usd"] = obs_px
                            rec[f"return_{label}_pct"] = pct
                            rec[f"status_{label}"] = "OBSERVED"
                        elif elapsed > max_sec:
                            rec[f"status_{label}"] = "MISSING"
            else:
                for label, _min_sec, max_sec in HORIZONS:
                    if rec.get(f"status_{label}") == "PENDING" and elapsed > max_sec:
                        rec[f"status_{label}"] = "MISSING"
                        changed = True

            all_resolved = all(rec.get(f"status_{label}") != "PENDING" for label, _, _ in HORIZONS)
            if all_resolved or elapsed >= 2400.0:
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

        prices_by_mint: dict[str, float] = {}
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
                        prices_by_mint[mint] = px
                except (TypeError, ValueError):
                    pass
        return await asyncio.to_thread(self.apply_price_observations, prices_by_mint, now_ts=now_ts)

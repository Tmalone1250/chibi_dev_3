"""Interpretable deterministic opportunity ranking for CHIBI Step 2 Discovery.

Prioritizes emerging momentum, increasing trading activity, liquidity stability,
and early expansion characteristics. Explicitly surfaces supporting evidence,
ranking rationale, risk warnings, and missing/stale data.

Ranking scores (0-100) are deterministic market-activity indicators — NOT probabilities of profit.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Optional

from chibi.domain.models import CandidateToken, RankedTokenItem, SafetyReport, ScoreBreakdown


def _parse_iso_age_seconds(iso_str: str, now_ts: float) -> Optional[float]:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return round(max(0.0, now_ts - dt.timestamp()), 1)
    except Exception:
        return None


def rank_candidate(
    cand: CandidateToken,
    *,
    market_state_summary: Optional[dict[str, Any]] = None,
    safety: Optional[SafetyReport] = None,
    in_watchlist: bool = False,
    stale_threshold_seconds: float = 180.0,
    now_ts: Optional[float] = None,
) -> RankedTokenItem:
    """Compute a transparent, deterministic opportunity rank and full evidence bundle."""
    now = time.time() if now_ts is None else now_ts
    ms = market_state_summary or {}
    market_state = str(ms.get("market_state") or "INSUFFICIENT_EVIDENCE")

    rationale: list[str] = []
    risk_warnings: list[str] = []
    missing_data: list[str] = []

    # 1. Market-state trajectory (0..22 pts, or penalty for overextended/distribution)
    state_pts_map = {
        "EARLY_EXPANSION": 22.0,
        "CONTINUATION": 18.0,
        "EMERGING": 12.0,
        "DORMANT": 4.0,
        "INSUFFICIENT_EVIDENCE": 5.0,
        "OVEREXTENDED": -10.0,
        "DISTRIBUTION": -16.0,
    }
    market_state_pts = state_pts_map.get(market_state, 4.0)
    if market_state == "EARLY_EXPANSION":
        rationale.append("Early expansion: rising volume with constructive short-term price progression.")
    elif market_state == "CONTINUATION":
        rationale.append("Continuation structure: sustained advance or pullback recovery with healthy flow.")
    elif market_state == "EMERGING":
        rationale.append("Emerging activity: initial momentum or buy participation uptick.")
    elif market_state == "OVEREXTENDED":
        risk_warnings.append("Overextended short-term move near recent highs.")
    elif market_state == "DISTRIBUTION":
        risk_warnings.append("Distribution signals: heavy selling pressure or sharp 5m drawdown.")
    elif market_state == "INSUFFICIENT_EVIDENCE":
        missing_data.append("trajectory_insufficient_history")

    # 2. Volume acceleration (0..20 pts)
    vol_accel_x = (
        round((cand.volume_5m_usd * 12.0) / max(cand.volume_1h_usd, 1.0), 2)
        if cand.volume_1h_usd > 0
        else 0.0
    )
    volume_accel_pts = min(14.0, max(0.0, vol_accel_x * 4.5))
    vol_prog = ms.get("sampled_vol_1h_change_pct")
    if isinstance(vol_prog, (int, float)) and vol_prog > 0:
        volume_accel_pts += min(6.0, vol_prog / 15.0)
    volume_accel_pts = round(volume_accel_pts, 2)
    if vol_accel_x >= 1.5 and cand.volume_5m_usd >= 500.0:
        rationale.append(f"Volume accelerating at {vol_accel_x:.2f}x hourly pace (${cand.volume_5m_usd:,.0f} in 5m).")
    elif cand.volume_1h_usd < 1000.0:
        risk_warnings.append("Thin hourly volume (< $1,000).")

    # 3. Emerging price momentum (sweet spot +2%..+25% 5m; penalize >35% vertical spikes)
    if cand.price_change_5m_pct <= 0:
        mom_5m = max(-6.0, cand.price_change_5m_pct * 0.35)
    elif cand.price_change_5m_pct <= 25.0:
        mom_5m = min(14.0, cand.price_change_5m_pct * 0.6)
    elif cand.price_change_5m_pct <= 40.0:
        mom_5m = 12.0 - (cand.price_change_5m_pct - 25.0) * 0.4
    else:
        mom_5m = max(-6.0, 6.0 - (cand.price_change_5m_pct - 40.0) * 0.3)
        risk_warnings.append(f"Vertical 5m spike (+{cand.price_change_5m_pct:.1f}%) increases chase risk.")
    mom_1h = max(-4.0, min(6.0, cand.price_change_1h_pct * 0.08))
    momentum_pts = round(mom_5m + mom_1h, 2)
    if 2.0 <= cand.price_change_5m_pct <= 25.0:
        rationale.append(f"Constructive 5m momentum (+{cand.price_change_5m_pct:.1f}%).")

    # 4. Trading activity & buy/sell balance (0..18 pts)
    tot_5m = cand.buys_5m + cand.sells_5m
    buy_ratio_5m = round(cand.buys_5m / tot_5m, 3) if tot_5m > 0 else None
    activity_pts = 0.0
    if tot_5m >= 5 and buy_ratio_5m is not None:
        activity_pts += max(0.0, min(10.0, (buy_ratio_5m - 0.40) * 28.0))
        activity_pts += min(4.0, tot_5m / 15.0)
        if buy_ratio_5m >= 0.58:
            rationale.append(f"Active buy skew: {cand.buys_5m} buys vs {cand.sells_5m} sells in 5m ({buy_ratio_5m*100:.0f}% buys).")
    else:
        risk_warnings.append("Low recent 5m transaction count.")

    imbal = ms.get("buy_sell_imbalance")
    buyers = ms.get("distinct_buyers")
    if isinstance(imbal, (int, float)):
        activity_pts += max(-4.0, min(4.0, imbal * 8.0))
    if isinstance(buyers, int) and buyers >= 8:
        activity_pts += min(4.0, buyers * 0.25)
        rationale.append(f"Broad swap participation ({buyers} distinct buyers observed).")
    activity_pts = round(activity_pts, 2)

    # 5. Liquidity depth & stability (0..16 pts)
    liquidity_stability_pts = 0.0
    if cand.liquidity_usd > 0:
        liquidity_stability_pts += min(10.0, (cand.liquidity_usd / 30_000.0) * 6.0)
        if cand.liquidity_usd < 5_000.0:
            risk_warnings.append(f"Low pool liquidity (${cand.liquidity_usd:,.0f}).")
        elif cand.liquidity_usd >= 20_000.0:
            rationale.append(f"Healthy pool liquidity (${cand.liquidity_usd:,.0f}).")
    else:
        missing_data.append("liquidity_missing")
        risk_warnings.append("Liquidity is missing or zero.")

    excess_liq = ms.get("excess_liq_change_pct")
    if isinstance(excess_liq, (int, float)):
        if excess_liq > 1.0:
            liquidity_stability_pts += min(6.0, excess_liq * 0.6)
            rationale.append(f"Net liquidity growing (+{excess_liq:.1f}% above AMM price scaling).")
        elif excess_liq < -5.0:
            liquidity_stability_pts -= min(8.0, abs(excess_liq) * 0.5)
            risk_warnings.append(f"Liquidity withdrawal detected ({excess_liq:.1f}% vs AMM baseline).")
    liquidity_stability_pts = round(liquidity_stability_pts, 2)

    # 6. Recency / early-discovery characteristics (0..10 pts)
    recency_pts = 0.0
    if cand.pair_age_seconds is not None:
        if 180.0 <= cand.pair_age_seconds <= 7200.0:
            recency_pts += 6.0
        elif cand.pair_age_seconds < 180.0:
            recency_pts += 3.0
            risk_warnings.append("Very new pool (< 3 minutes old).")
        elif cand.pair_age_seconds <= 86400.0:
            recency_pts += 3.0
    else:
        missing_data.append("pair_age_missing")
    if cand.is_new_discovery or cand.discovery_source in ("GECKO_NEW_POOLS", "BIRDEYE_NEW_LISTINGS"):
        recency_pts += 4.0
    if len(cand.discovery_sources) >= 2:
        recency_pts += 2.0
        rationale.append(f"Multi-source confirmation ({', '.join(cand.discovery_sources)}).")
    recency_pts = round(min(10.0, recency_pts), 2)

    # 7. Safety & data completeness adjustments (transparent, never silently drops)
    risk_adjustment_pts = 0.0
    safety_status = "UNKNOWN"
    if safety is not None:
        safety_status = safety.status
        for w in safety.warnings:
            risk_warnings.append(w)
        for mc in safety.missing_checks:
            missing_data.append(mc)
        if safety.status == "VERIFIED_CLEAR":
            risk_adjustment_pts += 4.0
            rationale.append("RugCheck and Jupiter Shield verified clear.")
        elif safety.status == "WARNINGS":
            risk_adjustment_pts -= min(25.0, 8.0 * len(safety.warnings))
        elif safety.status in ("PARTIAL", "UNKNOWN"):
            risk_adjustment_pts -= 3.0
    else:
        missing_data.append("safety_not_checked")

    if cand.pool_identity_status != "PINNED":
        missing_data.append("unpinned_pool_address")
        risk_warnings.append("Selected pool address could not be strictly validated.")
        risk_adjustment_pts -= 6.0
    if not ms.get("has_genuine_candles"):
        missing_data.append("ohlcv_not_enriched")
    if cand.price_usd <= 0:
        missing_data.append("price_missing")

    data_age_seconds = _parse_iso_age_seconds(cand.observed_at, now)
    if data_age_seconds is None:
        freshness_status = "UNKNOWN"
        is_stale = False
        missing_data.append("observation_freshness_unknown")
        risk_adjustment_pts -= 3.0
    elif data_age_seconds > stale_threshold_seconds:
        freshness_status = "STALE"
        is_stale = True
        missing_data.append("observation_stale")
        risk_warnings.append(f"Observation is stale ({int(data_age_seconds)}s old).")
        risk_adjustment_pts -= 5.0
    else:
        freshness_status = "FRESH"
        is_stale = False

    raw_total = (
        market_state_pts
        + volume_accel_pts
        + momentum_pts
        + activity_pts
        + liquidity_stability_pts
        + recency_pts
        + risk_adjustment_pts
    )
    rank_score = round(max(0.0, min(100.0, raw_total)), 2)

    if not rationale:
        rationale.append(f"Discovered via {cand.discovery_source}; awaiting stronger momentum or enrichment.")

    breakdown = ScoreBreakdown(
        market_state_pts=market_state_pts,
        volume_accel_pts=volume_accel_pts,
        momentum_pts=momentum_pts,
        activity_pts=activity_pts,
        liquidity_stability_pts=liquidity_stability_pts,
        recency_pts=recency_pts,
        risk_adjustment_pts=round(risk_adjustment_pts, 2),
    )

    evidence = {
        "market_state": market_state,
        "vol_accel_x": vol_accel_x,
        "buy_ratio_5m": buy_ratio_5m,
        "tx_count_5m": tot_5m,
        "sampled_vol_1h_change_pct": ms.get("sampled_vol_1h_change_pct"),
        "excess_liq_change_pct": ms.get("excess_liq_change_pct"),
        "distinct_buyers": ms.get("distinct_buyers"),
        "buy_sell_imbalance": ms.get("buy_sell_imbalance"),
        "pullback_count": ms.get("pullback_count"),
        "dist_from_recent_high_pct": ms.get("dist_from_recent_high_pct"),
        "snapshot_count": ms.get("snapshot_count", 0),
        "jup_organic_score": cand.jup_organic_score,
    }

    return RankedTokenItem(
        mint=cand.mint,
        symbol=cand.symbol,
        name=cand.name,
        image_url=cand.image_url,
        pair_address=cand.pair_address,
        dex_id=cand.dex_id,
        pool_identity_status=cand.pool_identity_status,
        price_usd=cand.price_usd,
        price_native=cand.price_native,
        market_cap_usd=cand.market_cap_usd,
        liquidity_usd=cand.liquidity_usd,
        volume_5m_usd=cand.volume_5m_usd,
        volume_1h_usd=cand.volume_1h_usd,
        volume_24h_usd=cand.volume_24h_usd,
        buys_5m=cand.buys_5m,
        sells_5m=cand.sells_5m,
        buys_1h=cand.buys_1h,
        sells_1h=cand.sells_1h,
        price_change_5m_pct=cand.price_change_5m_pct,
        price_change_1h_pct=cand.price_change_1h_pct,
        price_change_24h_pct=cand.price_change_24h_pct,
        pair_age_seconds=cand.pair_age_seconds,
        pair_created_at=cand.pair_created_at,
        token_age_seconds=cand.token_age_seconds,
        discovery_source=cand.discovery_source,
        discovery_sources=list(cand.discovery_sources or [cand.discovery_source]),
        is_new_discovery=cand.is_new_discovery,
        observed_at=cand.observed_at,
        data_age_seconds=data_age_seconds,
        freshness_status=freshness_status,  # type: ignore[arg-type]
        is_stale=is_stale,
        rank_score=rank_score,
        score_breakdown=breakdown,
        market_state=market_state,
        rationale=list(dict.fromkeys(rationale)),
        evidence=evidence,
        risk_warnings=list(dict.fromkeys(risk_warnings)),
        missing_data=list(dict.fromkeys(missing_data)),
        safety_status=safety_status,  # type: ignore[arg-type]
        safety=safety,
        in_watchlist=in_watchlist,
    )

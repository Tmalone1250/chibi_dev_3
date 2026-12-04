"""Interpretable deterministic opportunity ranking for CHIBI Step 2 Discovery.

Prioritizes emerging momentum, increasing trading activity, liquidity stability,
and early expansion characteristics. Explicitly separates:
1. Opportunity Rating (`rank_score` 0-100): market-activity indicator (NOT probability of profit).
2. Evidence Quality (`evidence_quality` 0-100): completeness, freshness, and consistency.
3. Risk Assessment (`risk_summary` / `safety`): detected security/market warnings and unknown checks.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Optional

from chibi.domain.models import (
    EVIDENCE_QUALITY_METHODOLOGY_VERSION,
    RANKING_METHODOLOGY_VERSION,
    CandidateToken,
    EvidenceProvenance,
    EvidenceQualitySummary,
    RankedTokenItem,
    RiskSummary,
    SafetyReport,
    ScoreBreakdown,
)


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


def compute_evidence_quality(
    cand: CandidateToken,
    *,
    ms: dict[str, Any],
    safety: Optional[SafetyReport],
    freshness_status: str,
    conflicting_evidence: list[str],
) -> EvidenceQualitySummary:
    """Compute transparent deterministic evidence-quality score (0-100) independent of rank_score."""
    prov_raw: dict[str, Any] = ms.get("evidence_provenance") or {}
    present: list[str] = []
    missing: list[str] = []
    stale: list[str] = []
    score = 0.0

    # 1. Pool identity (15 pts)
    if cand.pool_identity_status == "PINNED":
        score += 15.0
        present.append("pinned_pool_identity")
    else:
        missing.append("pinned_pool_identity")

    # 2. Market snapshot freshness & multi-point trajectory (25 pts)
    snap_prov = prov_raw.get("market_snapshot") or {}
    snap_fresh = snap_prov.get("freshness_status") == "FRESH" or freshness_status == "FRESH"
    fresh_snap_cnt = int(ms.get("fresh_snapshot_count") if ms.get("fresh_snapshot_count") is not None else (ms.get("snapshot_count") or 0))
    if freshness_status == "STALE" or snap_prov.get("freshness_status") in ("STALE", "EXPIRED"):
        stale.append("market_snapshot")
        score += 5.0
    elif snap_fresh and cand.price_usd > 0:
        present.append("market_snapshot")
        score += 20.0
        if fresh_snap_cnt >= 2:
            score += 5.0
    else:
        missing.append("market_snapshot")

    # 3. Validated closed OHLCV candles (20 pts)
    ohlcv_prov = prov_raw.get("ohlcv_1m") or {}
    ohlcv_f = ohlcv_prov.get("freshness_status")
    if ms.get("has_genuine_candles"):
        present.append("ohlcv_1m")
        cov_pct = float(ms.get("candle_coverage_pct") or 50.0)
        gaps = int(ms.get("candle_gap_count") or 0)
        pts = 12.0 + min(8.0, (cov_pct / 100.0) * 8.0) - min(4.0, gaps * 1.0)
        score += max(8.0, pts)
    elif ohlcv_f in ("STALE", "EXPIRED"):
        stale.append("ohlcv_1m")
    else:
        missing.append("ohlcv_1m")

    # 4. Pair transaction flow (20 pts)
    tx_prov = prov_raw.get("pair_trades") or {}
    tx_f = tx_prov.get("freshness_status")
    if ms.get("has_tx_events"):
        present.append("pair_trades")
        tx_cnt = int(ms.get("tx_count") or 0)
        score += 14.0 + min(6.0, (tx_cnt / 30.0) * 6.0)
    elif tx_f in ("STALE", "EXPIRED"):
        stale.append("pair_trades")
    else:
        missing.append("pair_trades")

    # 5. Safety coverage (15 pts)
    if safety is not None:
        cov = float(getattr(safety, "coverage_pct", 0.0) or 0.0)
        if cov <= 0.0 and safety.status in ("NO_DETECTED_WARNINGS", "VERIFIED_CLEAR"):
            cov = 100.0
        elif cov <= 0.0 and safety.status in ("PARTIAL", "WARNINGS"):
            cov = 50.0
        if cov > 0.0:
            present.append("safety_checks")
            score += round((cov / 100.0) * 15.0, 2)
        else:
            missing.append("safety_checks")
    else:
        missing.append("safety_checks")

    # 6. Structural / supplemental metadata (5 pts)
    holders_prov = prov_raw.get("token_holders") or {}
    if ms.get("top10_holder_pct") is not None or cand.jup_organic_score is not None:
        present.append("structural_metadata")
        score += 5.0
    elif holders_prov.get("freshness_status") in ("STALE", "EXPIRED"):
        stale.append("token_holders")

    if conflicting_evidence:
        score -= min(10.0, 5.0 * len(conflicting_evidence))

    final_score = round(max(0.0, min(100.0, score)), 1)
    completeness_pct = round((len(present) / 6.0) * 100.0, 1)

    if final_score >= 75.0 and not stale:
        band = "HIGH"
    elif final_score >= 50.0:
        band = "MEDIUM"
    elif final_score >= 25.0:
        band = "LOW"
    else:
        band = "INSUFFICIENT"

    if stale and present:
        eq_fresh = "PARTIAL"
    elif stale and not present:
        eq_fresh = "STALE"
    elif present:
        eq_fresh = "FRESH"
    else:
        eq_fresh = "UNKNOWN"

    consistency = "CONFLICTING" if conflicting_evidence else ("CONSISTENT" if len(present) >= 3 else "UNVERIFIED")

    return EvidenceQualitySummary(
        score=final_score,
        band=band,  # type: ignore[arg-type]
        completeness_pct=completeness_pct,
        freshness_status=eq_fresh,  # type: ignore[arg-type]
        consistency_status=consistency,  # type: ignore[arg-type]
        present_categories=present,
        missing_categories=missing,
        stale_categories=stale,
        methodology_version=EVIDENCE_QUALITY_METHODOLOGY_VERSION,
        inputs_summary={
            "pool_pinned": cand.pool_identity_status == "PINNED",
            "fresh_snapshots": fresh_snap_cnt,
            "has_closed_candles": bool(ms.get("has_genuine_candles")),
            "has_tx_flow": bool(ms.get("has_tx_events")),
            "safety_coverage_pct": float(getattr(safety, "coverage_pct", 0.0) or 0.0) if safety else 0.0,
            "conflict_count": len(conflicting_evidence),
        },
    )


def build_risk_summary(safety: Optional[SafetyReport], risk_warnings: list[str]) -> RiskSummary:
    """Build an independent risk summary highlighting warnings and unknown checks."""
    if safety is None:
        return RiskSummary(
            status="UNKNOWN",
            display_label="Safety not checked",
            warning_count=len(risk_warnings),
            critical_warning_count=0,
            unknown_check_count=9,
            unavailable_check_count=0,
            coverage_pct=0.0,
        )
    checks = getattr(safety, "checks", []) or []
    crit_cnt = sum(1 for c in checks if c.status == "WARNING" and c.severity == "CRITICAL")
    unk_cnt = sum(1 for c in checks if c.status == "UNKNOWN")
    unavail_cnt = sum(1 for c in checks if c.status == "UNAVAILABLE")
    label = getattr(safety, "display_label", "") or (
        "No detected warnings"
        if safety.status in ("NO_DETECTED_WARNINGS", "VERIFIED_CLEAR")
        else ("Warnings detected" if safety.status == "WARNINGS" else "Partial / unknown safety coverage")
    )
    return RiskSummary(
        status=safety.status,
        display_label=label,
        warning_count=len(risk_warnings),
        critical_warning_count=crit_cnt,
        unknown_check_count=unk_cnt,
        unavailable_check_count=unavail_cnt,
        coverage_pct=float(getattr(safety, "coverage_pct", 0.0) or 0.0),
    )


def rank_candidate(
    cand: CandidateToken,
    *,
    market_state_summary: Optional[dict[str, Any]] = None,
    safety: Optional[SafetyReport] = None,
    in_watchlist: bool = False,
    stale_threshold_seconds: float = 180.0,
    now_ts: Optional[float] = None,
) -> RankedTokenItem:
    """Compute a transparent, deterministic opportunity rank, evidence quality, and risk bundle."""
    now = time.time() if now_ts is None else now_ts
    ms = market_state_summary or {}
    market_state = str(ms.get("market_state") or "INSUFFICIENT_EVIDENCE")

    rationale: list[str] = []
    risk_warnings: list[str] = []
    missing_data: list[str] = []
    conflicting_evidence: list[str] = []

    imbal = ms.get("buy_sell_imbalance")

    # 1. Market-state trajectory (-16..+22 pts)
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
        if isinstance(imbal, (int, float)) and imbal > 0.05:
            rationale.append("Continuation structure: sustained advance or pullback recovery with positive net buy flow.")
        else:
            rationale.append("Continuation structure: sustained price advance or pullback recovery (transaction flow unconfirmed).")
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

    # 3. Emerging price momentum (-6..+20 pts; sweet spot +2%..+25% 5m; penalize >40% spikes)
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

    # 4. Trading activity & buy/sell balance (-4..+22 pts)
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

    buyers = ms.get("distinct_buyers")
    if isinstance(imbal, (int, float)):
        activity_pts += max(-4.0, min(4.0, imbal * 8.0))
        if cand.price_change_5m_pct >= 5.0 and imbal <= -0.15:
            conflicting_evidence.append(
                f"5m price up (+{cand.price_change_5m_pct:.1f}%) while dollar-weighted swap flow is net negative ({imbal:+.2f})."
            )
    if isinstance(buyers, int) and buyers >= 8:
        activity_pts += min(4.0, buyers * 0.25)
        rationale.append(f"Swap participation: {buyers} distinct buyer wallets observed in bounded sample.")
    activity_pts = round(activity_pts, 2)

    # 5. Liquidity depth & stability (-8..+16 pts)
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
    liq_mode = str(ms.get("liq_assumption_mode") or "unavailable")
    if isinstance(excess_liq, (int, float)) and liq_mode == "constant_product_amm_estimate":
        if excess_liq > 1.0:
            liquidity_stability_pts += min(6.0, excess_liq * 0.6)
            rationale.append(f"Observed liquidity +{excess_liq:.1f}% above constant-product AMM price scaling estimate.")
        elif excess_liq < -5.0:
            liquidity_stability_pts -= min(8.0, abs(excess_liq) * 0.5)
            risk_warnings.append(f"Observed liquidity lag vs AMM price scaling estimate ({excess_liq:.1f}%).")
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
    if cand.is_new_discovery or cand.discovery_source == "BIRDEYE_NEW_LISTINGS":
        recency_pts += 4.0
    if len(cand.discovery_sources) >= 2:
        recency_pts += 2.0
        rationale.append(
            f"Multi-source discovery ({', '.join(cand.discovery_sources)}); "
            "overlapping feeds do not independently confirm organic activity."
        )
    recency_pts = round(min(10.0, recency_pts), 2)

    # 7. Safety & data completeness adjustments (-34..+4 pts)
    risk_adjustment_pts = 0.0
    safety_status = "UNKNOWN"
    if safety is not None:
        safety_status = safety.status
        for w in safety.warnings:
            risk_warnings.append(w)
        for mc in safety.missing_checks:
            missing_data.append(mc)
        if safety.status in ("NO_DETECTED_WARNINGS", "VERIFIED_CLEAR"):
            risk_adjustment_pts += 4.0
            rationale.append("RugCheck and Jupiter Shield: no detected warnings.")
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
    if not ms.get("has_tx_events"):
        missing_data.append("txs_not_enriched")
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
        "observed_liq_change_pct": ms.get("observed_liq_change_pct"),
        "excess_liq_change_pct": ms.get("excess_liq_change_pct"),
        "liq_assumption_mode": liq_mode,
        "price_change_1m_pct": ms.get("price_change_1m_pct"),
        "price_change_5m_pct_candles": ms.get("price_change_5m_pct"),
        "price_change_15m_pct": ms.get("price_change_15m_pct"),
        "candle_count": ms.get("candle_count", 0),
        "candle_gap_count": ms.get("candle_gap_count", 0),
        "candle_coverage_pct": ms.get("candle_coverage_pct"),
        "tx_count": ms.get("tx_count"),
        "buys_count": ms.get("buys_count"),
        "sells_count": ms.get("sells_count"),
        "buy_volume_usd": ms.get("buy_volume_usd"),
        "sell_volume_usd": ms.get("sell_volume_usd"),
        "net_flow_usd": ms.get("net_flow_usd"),
        "buy_sell_imbalance": imbal,
        "distinct_buyers": buyers,
        "distinct_sellers": ms.get("distinct_sellers"),
        "avg_buy_usd": ms.get("avg_buy_usd"),
        "avg_sell_usd": ms.get("avg_sell_usd"),
        "avg_tx_size_usd": ms.get("avg_tx_size_usd"),
        "avg_tx_size_change_pct": ms.get("avg_tx_size_change_pct"),
        "large_sell_count": ms.get("large_sell_count", 0),
        "large_sell_usd": ms.get("large_sell_usd"),
        "tx_observation_window_seconds": ms.get("tx_observation_window_seconds"),
        "tx_latest_age_seconds": ms.get("tx_latest_age_seconds"),
        "tx_is_bounded_sample": ms.get("tx_is_bounded_sample"),
        "top10_holder_pct": ms.get("top10_holder_pct"),
        "top1_holder_pct": ms.get("top1_holder_pct"),
        "top_holders_classified": ms.get("top_holders_classified", False),
        "pullback_count": ms.get("pullback_count"),
        "dist_from_recent_high_pct": ms.get("dist_from_recent_high_pct"),
        "recovery_from_low_pct": ms.get("recovery_from_low_pct"),
        "snapshot_count": ms.get("snapshot_count", 0),
        "fresh_snapshot_count": ms.get("fresh_snapshot_count", 0),
        "supporting_evidence": ms.get("supporting_evidence", []),
        "missing_supporting_evidence": ms.get("missing_supporting_evidence", []),
        "multi_source_compatible": ms.get("multi_source_compatible", False),
        "jup_organic_score": cand.jup_organic_score,
    }

    evidence_quality = compute_evidence_quality(
        cand,
        ms=ms,
        safety=safety,
        freshness_status=freshness_status,
        conflicting_evidence=conflicting_evidence,
    )
    dedup_warnings = list(dict.fromkeys(risk_warnings))
    risk_summary = build_risk_summary(safety, dedup_warnings)

    prov_models: dict[str, EvidenceProvenance] = {}
    for k, v in (ms.get("evidence_provenance") or {}).items():
        if isinstance(v, dict):
            try:
                prov_models[k] = EvidenceProvenance.model_validate(v)
            except Exception:
                pass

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
        methodology_version=RANKING_METHODOLOGY_VERSION,
        rank_score=rank_score,
        score_breakdown=breakdown,
        market_state=market_state,
        rationale=list(dict.fromkeys(rationale)),
        evidence=evidence,
        conflicting_evidence=conflicting_evidence,
        risk_warnings=dedup_warnings,
        missing_data=list(dict.fromkeys(missing_data)),
        evidence_quality=evidence_quality,
        risk_summary=risk_summary,
        evidence_provenance=prov_models,
        safety_status=safety_status,  # type: ignore[arg-type]
        safety=safety,
        in_watchlist=in_watchlist,
    )

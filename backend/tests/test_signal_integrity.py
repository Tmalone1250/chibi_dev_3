"""Focused regression suite for Discovery Intelligence Quality & Signal Integrity."""

from __future__ import annotations

import time
from pathlib import Path

import httpx
import pytest

from chibi.clients.birdeye import BirdeyeClient, summarize_birdeye_trades
from chibi.clients.jupiter import JupiterClient
from chibi.clients.ohlcv import Candle
from chibi.config import TerminalConfig
from chibi.discovery.market_snapshots import MarketSnapshotStore, classify_market_state
from chibi.discovery.outcomes import (
    RecommendationOutcomeTracker,
    classify_score_band,
    compute_outcome_analytics,
    select_representative_outcome_candidates,
)
from chibi.discovery.pipeline import DiscoveryPipeline
from chibi.discovery.provider_health import ProviderHealthTracker
from chibi.discovery.ranking import rank_candidate
from chibi.discovery.safety import (
    SafetyIntelligence,
    evaluate_jupiter_shield_detailed,
    evaluate_rugcheck_report_detailed,
)
from chibi.discovery.trajectory import RankTrajectoryTracker
from chibi.domain.models import CandidateToken, SafetyReport
from chibi.storage.database import TerminalDatabase

MINT_A = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
MINT_B = "So11111111111111111111111111111111111111112"
POOL_A = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
POOL_B = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"


def test_expired_evidence_excluded_and_provenance_timestamps_separated() -> None:
    store = MarketSnapshotStore()
    t0 = 1_700_000_000.0
    store.record(
        MINT_A,
        pair_address=POOL_A,
        price_usd=1.0,
        market_cap_usd=50_000.0,
        liquidity_usd=20_000.0,
        volume_1h_usd=10_000.0,
        volume_5m_usd=2_000.0,
        buys_5m=10,
        sells_5m=2,
        ts=t0,
    )
    store.record(
        MINT_A,
        pair_address=POOL_A,
        price_usd=1.08,
        market_cap_usd=54_000.0,
        liquidity_usd=20_800.0,
        volume_1h_usd=15_000.0,
        volume_5m_usd=3_000.0,
        buys_5m=15,
        sells_5m=3,
        ts=t0 + 60.0,
    )
    # Record trades & OHLCV at t0
    store.record_birdeye_trades(
        MINT_A,
        pair_address=POOL_A,
        trade_summary={"tx_count": 20, "buy_sell_imbalance": 0.65, "distinct_buyers": 12, "fetched_at": t0, "latest_tx_at": "2023-11-14T22:13:20+00:00"},
    )
    candles = [
        Candle(timestamp=t0 - 180, open=0.95, high=0.98, low=0.94, close=0.97, volume=100.0),
        Candle(timestamp=t0 - 120, open=0.97, high=1.00, low=0.96, close=0.99, volume=120.0),
        Candle(timestamp=t0 - 60, open=0.99, high=1.02, low=0.98, close=1.01, volume=150.0),
    ]
    store.record_ohlcv_summary(MINT_A, pair_address=POOL_A, candles_1m=candles, fetched_at=t0, now_ts=t0 + 5.0)

    # Fresh check at t0 + 65
    fresh = store.summarize(MINT_A, pair_address=POOL_A, ohlcv_max_age_seconds=120.0, txs_max_age_seconds=150.0, now_ts=t0 + 65.0)
    assert fresh["has_tx_events"] is True
    assert fresh["has_genuine_candles"] is True
    assert fresh["buy_sell_imbalance"] == 0.65

    # At t0 + 300, snapshot is still fresh if updated, but old Birdeye txs/ohlcv are EXPIRED and must NOT contribute!
    store.record(
        MINT_A,
        pair_address=POOL_A,
        price_usd=1.10,
        market_cap_usd=55_000.0,
        liquidity_usd=21_000.0,
        volume_1h_usd=16_000.0,
        volume_5m_usd=3_100.0,
        buys_5m=16,
        sells_5m=4,
        ts=t0 + 290.0,
    )
    expired = store.summarize(MINT_A, pair_address=POOL_A, ohlcv_max_age_seconds=120.0, txs_max_age_seconds=150.0, now_ts=t0 + 300.0)
    assert expired["has_tx_events"] is False
    assert expired["buy_sell_imbalance"] is None
    assert expired["has_genuine_candles"] is False
    assert expired["evidence_provenance"]["pair_trades"]["freshness_status"] == "EXPIRED"
    assert expired["evidence_provenance"]["ohlcv_1m"]["freshness_status"] == "EXPIRED"


def test_closed_candle_filtering_and_interval_gap_momentum() -> None:
    store = MarketSnapshotStore()
    now_ts = 1_700_000_600.0  # exact minute boundary
    # Include a forming candle (now_ts - 30, so ts + 60 > now_ts) and a 5m gap
    candles = [
        Candle(timestamp=now_ts - 600, open=1.0, high=1.02, low=0.99, close=1.0, volume=10.0, state="CLOSED"),
        # gap of several minutes!
        Candle(timestamp=now_ts - 120, open=1.05, high=1.12, low=1.04, close=1.10, volume=20.0, state="CLOSED"),
        Candle(timestamp=now_ts - 60, open=1.10, high=1.22, low=1.09, close=1.21, volume=25.0, state="CLOSED"),
        Candle(timestamp=now_ts - 30, open=1.21, high=1.99, low=1.20, close=1.99, volume=999.0, state="FORMING"),
    ]
    store.record_ohlcv_summary(MINT_A, pair_address=POOL_A, candles_1m=candles, fetched_at=now_ts, now_ts=now_ts)
    res = store.summarize(MINT_A, pair_address=POOL_A, now_ts=now_ts)
    # Forming candle (1.99) must be excluded from analytical features
    assert res["candle_count"] == 2 or res["candle_count"] == 3
    assert res["candle_gap_count"] >= 1
    assert res["price_change_1m_pct"] == 10.0  # (1.21 - 1.10) / 1.10
    assert res["price_change_5m_pct"] is None  # missing 5m candle due to gap -> None, not array index!
    assert res["price_change_15m_pct"] is None


def test_transaction_intelligence_orientation_dedup_and_chronological_progression() -> None:
    t0 = 1_700_000_000
    items = [
        # Chronologically oldest: small buys ($100, $100)
        {"txHash": "sig1", "blockUnixTime": t0 - 120, "side": "buy", "owner": "W1", "volumeUSD": 100.0},
        {"txHash": "sig2", "blockUnixTime": t0 - 90, "side": "sell", "owner": "W2", "volumeUSD": 100.0},
        # Duplicate signature -> must be deduplicated
        {"txHash": "sig2", "blockUnixTime": t0 - 90, "side": "sell", "owner": "W2", "volumeUSD": 100.0},
        # Token-relative orientation: pool says "sell" but `to.address == MINT_A` -> actually a BUY of MINT_A!
        {
            "txHash": "sig3",
            "blockUnixTime": t0 - 30,
            "side": "sell",
            "owner": "W3",
            "volumeUSD": 400.0,
            "from": {"address": MINT_B},
            "to": {"address": MINT_A},
        },
        # Most recent: large buy ($400)
        {"txHash": "sig4", "blockUnixTime": t0 - 10, "side": "buy", "owner": "W4", "volumeUSD": 400.0},
    ]
    summary = summarize_birdeye_trades(items, mint=MINT_A, pair_address=POOL_A, requested_limit=50, now_ts=float(t0))
    assert summary["tx_count"] == 4
    assert summary["total_swaps"] == 4
    assert summary["duplicate_count"] == 1
    assert summary["buys_count"] == 3
    assert summary["sells_count"] == 1
    assert summary["buy_volume_usd"] == 900.0
    assert summary["sell_volume_usd"] == 100.0
    assert summary["net_flow_usd"] == 800.0
    # Older half avg = (100+100)/2 = 100, recent half avg = (400+400)/2 = 400 -> +300%
    assert summary["avg_tx_size_change_pct"] == 300.0
    assert summary["observation_window_seconds"] == 110
    assert summary["is_bounded_sample"] is True


@pytest.mark.asyncio
async def test_safety_completeness_pool_bound_lp_and_jup_is_sus_override() -> None:
    cfg = TerminalConfig(_env_file=None)  # type: ignore[call-arg]
    jup = JupiterClient(cfg)
    safety = SafetyIntelligence(cfg, jup)

    # Missing authority fields must NOT be marked CLEAR; unrelated pool LP lock must NOT be used
    rc_det = evaluate_rugcheck_report_detailed(
        {
            "riskScore": 100,
            "rugged": False,
            "risks": ["malformed-entry"],
            "markets": [{"pubkey": POOL_B, "lp": {"lpLockedPct": 99.0}}],
        },
        cfg,
        pair_address=POOL_A,
    )
    assert rc_det["checks"]["mint_authority"] == "UNKNOWN"
    assert rc_det["checks"]["freeze_authority"] == "UNKNOWN"
    assert rc_det["checks"]["selected_pool_lp_lock"] == "UNKNOWN"
    assert rc_det["checks"]["provider_security_findings"] == "UNKNOWN"
    assert rc_det["lp_locked_pct"] is None

    # Malformed Shield warning entry must NOT be marked CLEAR
    sh_det = evaluate_jupiter_shield_detailed({"warnings": {MINT_A: [12345]}}, MINT_A)
    assert sh_det["valid"] is True
    assert sh_det["checks"]["jupiter_shield_warnings"] == "UNKNOWN"

    # Cached clear assessment must be overridden immediately when jup_is_sus=True arrives
    def handler(req: httpx.Request) -> httpx.Response:
        if "rugcheck" in str(req.url):
            return httpx.Response(
                200,
                json={
                    "riskScore": 10,
                    "rugged": False,
                    "mintAuthority": None,
                    "freezeAuthority": None,
                    "topHolders": [{"pct": 5.0}],
                    "markets": [{"pubkey": POOL_A, "lp": {"lpLockedPct": 95.0}}],
                    "risks": [],
                },
            )
        return httpx.Response(200, json={"warnings": {MINT_A: []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        rep1 = await safety.evaluate(hc, MINT_A, pair_address=POOL_A, jup_is_sus=False)
        assert rep1.status == "NO_DETECTED_WARNINGS"
        assert rep1.display_label == "No detected warnings"
        rep2 = await safety.evaluate(hc, MINT_A, pair_address=POOL_A, jup_is_sus=True)
        assert rep2.status == "WARNINGS"
        assert any("isSus" in w for w in rep2.warnings)


@pytest.mark.asyncio
async def test_birdeye_background_cu_reservation_and_budget_diagnostics(tmp_path: Path) -> None:
    db = TerminalDatabase(db_path=tmp_path / "cu_diag.duckdb")
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        BIRDEYE_API_KEY="test-key",
        BIRDEYE_MAX_CU_PER_DAY=100,
        BIRDEYE_INTERACTIVE_RESERVE_PCT=0.20,
    )
    be = BirdeyeClient(cfg, budget_store=db)
    be._cu_used_day = 70  # 70 + 25 = 95 > 80 (interactive reserve), <= 100 (daily cap)
    allowed_bg, reason_bg = be._check_budget_reason("ohlcv_v3", priority="background")
    allowed_ix, _ = be._check_budget_reason("ohlcv_v3", priority="interactive")
    assert allowed_bg is False
    assert reason_bg == "interactive_reservation"
    assert allowed_ix is True

    # process_enrichment_queue must respect background reservation for trades & holders too
    be.enqueue_enrichment(MINT_A, POOL_A, priority=1)
    async with httpx.AsyncClient() as hc:
        processed = await be.process_enrichment_queue(hc)
    assert processed == 0
    snap = be.get_telemetry_snapshot()
    assert snap["budget_diagnostics"]["interactive_reservation_active"] is True
    db.close()


def test_rank_trajectory_and_threshold_crossing() -> None:
    t0 = 1_700_000_000.0
    tracker = RankTrajectoryTracker(threshold=65.0)
    cand = CandidateToken(
        mint=MINT_A,
        symbol="BONK",
        pair_address=POOL_A,
        pool_identity_status="PINNED",
        price_usd=1.0,
        liquidity_usd=25_000.0,
        volume_5m_usd=2_000.0,
        volume_1h_usd=5_000.0,
        buys_5m=20,
        sells_5m=5,
        price_change_5m_pct=12.0,
        observed_at="2023-11-14T22:13:20+00:00",
    )
    item1 = rank_candidate(cand, market_state_summary={"market_state": "EMERGING", "snapshot_count": 2, "fresh_snapshot_count": 2}, now_ts=t0)
    # Force lower score for first point
    item1.rank_score = 60.0
    tr1 = tracker.record_and_summarize(item1, now_ts=t0)
    assert tr1.signal_label == "INSUFFICIENT_HISTORY"

    item2 = rank_candidate(cand, market_state_summary={"market_state": "EARLY_EXPANSION", "snapshot_count": 3, "fresh_snapshot_count": 3}, now_ts=t0 + 60.0)
    item2.observed_at = "2023-11-14T22:14:20+00:00"
    item2.rank_score = 68.5
    tr2 = tracker.record_and_summarize(item2, now_ts=t0 + 60.0)
    assert tr2.threshold_crossing == "UPWARD"
    assert tr2.rank_change == 8.5
    assert tr2.qualifies_threshold is True
    assert tr2.consecutive_qualifying_observations == 1


def test_pool_specific_outcomes_representative_bands_and_analytics(tmp_path: Path) -> None:
    db = TerminalDatabase(db_path=tmp_path / "outcomes_v2.duckdb")
    try:
        tracker = RecommendationOutcomeTracker(db)
        t0 = 1_700_000_000.0
        # Enroll two DIFFERENT pools for the same mint
        oid_a, st_a = tracker.record_recommendation(
            recommendation_id="rec-a",
            mint=MINT_A,
            symbol="BONK",
            pair_address=POOL_A,
            rank_score=72.0,
            market_state="EARLY_EXPANSION",
            evidence_quality_score=80.0,
            evidence_quality_band="HIGH",
            safety_status="NO_DETECTED_WARNINGS",
            threshold_crossing="UPWARD",
            baseline_price_usd=1.0,
            now_ts=t0,
        )
        oid_b, st_b = tracker.record_recommendation(
            recommendation_id="rec-b",
            mint=MINT_A,
            symbol="BONK",
            pair_address=POOL_B,
            rank_score=45.0,
            market_state="EMERGING",
            evidence_quality_score=55.0,
            evidence_quality_band="MEDIUM",
            safety_status="PARTIAL",
            baseline_price_usd=2.0,
            now_ts=t0,
        )
        assert oid_a is not None and st_a == "ENROLLED"
        assert oid_b is not None and st_b == "ENROLLED"

        # Apply observation ONLY for POOL_A -> POOL_B must remain PENDING
        tracker.apply_price_observations(prices_by_pool={(MINT_A, POOL_A): 1.15}, now_ts=t0 + 65.0)
        rows = db.list_outcomes(mint=MINT_A)
        by_id = {r["id"]: r for r in rows}
        assert by_id[oid_a]["status_1m"] == "OBSERVED"
        assert by_id[oid_a]["timing_deviation_seconds_1m"] == 5.0
        assert by_id[oid_b]["status_1m"] == "PENDING"

        # Representative score-band enrollment includes bands below 65
        cands = [
            rank_candidate(CandidateToken(mint=MINT_A, symbol="A", pair_address=POOL_A, price_usd=1.0, observed_at="2023-11-14T22:13:20+00:00"), now_ts=t0),
            rank_candidate(CandidateToken(mint=MINT_B, symbol="B", pair_address=POOL_B, price_usd=1.0, observed_at="2023-11-14T22:13:20+00:00"), now_ts=t0),
        ]
        cands[0].rank_score = 72.0
        cands[1].rank_score = 35.0
        selected = select_representative_outcome_candidates(cands, max_per_cycle=2)
        assert len(selected) == 2
        assert classify_score_band(35.0) == "Below 40"

        analytics = compute_outcome_analytics(db.list_outcomes_for_analytics())
        assert analytics["total_outcomes"] == 2
        assert analytics["by_score_band"]["70-79"]["sample_count"] == 1
        assert analytics["by_score_band"]["40-49"]["sample_count"] == 1
        assert analytics["upward_threshold_crossings"]["sample_count"] == 1
    finally:
        db.close()

"""Step 2 comprehensive tests: discovery, normalization, ranking, safety, budgets, watchlist, outcomes, and APIs."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from chibi.api.app import create_app
from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.dexscreener import pair_to_candidate
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.helius import HeliusClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import TerminalConfig, validate_isolated_db_path
from chibi.discovery.market_snapshots import MarketSnapshotStore
from chibi.discovery.outcomes import RecommendationOutcomeTracker
from chibi.discovery.pipeline import DiscoveryPipeline
from chibi.discovery.provider_health import ProviderHealthTracker
from chibi.discovery.ranking import rank_candidate
from chibi.discovery.safety import evaluate_jupiter_shield, evaluate_rugcheck_report
from chibi.domain.models import CandidateToken, SafetyReport
from chibi.storage.database import TerminalDatabase

MINT_A = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"  # BONK (valid 32-byte pubkey)
POOL_A = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"  # valid pool pubkey
MINT_B = "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm"  # WIF (valid 32-byte pubkey)
POOL_B = "EP2ib6dYdEeqD8MfE2ezHCxX3kP3K2eLKbdJH3cqaNme"  # valid pool pubkey


def test_legacy_database_paths_are_rejected() -> None:
    with pytest.raises(ValueError, match="legacy autonomous database"):
        validate_isolated_db_path("data/chibi_agent.duckdb")
    with pytest.raises(ValueError, match="legacy autonomous database"):
        TerminalConfig(_env_file=None, TERMINAL_DUCKDB_PATH="/tmp/chibi_agent.duckdb")  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="chibi_dev_2"):
        TerminalDatabase(db_path="/mnt/toshiba/Dev/Web3_Dev/chibi_dev_2/backend/data/test.duckdb")


def test_discovery_normalization_and_pool_validation() -> None:
    now_ts = time.time()
    pair = {
        "chainId": "solana",
        "dexId": "raydium",
        "pairAddress": POOL_A,
        "baseToken": {"address": MINT_A, "symbol": "BONK", "name": "Bonk"},
        "priceUsd": "0.000025",
        "priceNative": "0.00000012",
        "marketCap": 250000.0,
        "liquidity": {"usd": 45000.0},
        "volume": {"m5": 9500.0, "h1": 40000.0, "h24": 180000.0},
        "txns": {"m5": {"buys": 32, "sells": 10}, "h1": {"buys": 120, "sells": 60}},
        "priceChange": {"m5": 8.5, "h1": 22.0, "h24": 55.0},
        "pairCreatedAt": int((now_ts - 1800) * 1000),
        "info": {"imageUrl": "https://example.com/bonk.png"},
    }
    cand = pair_to_candidate(pair, discovery_source="DEXSCREENER", now_ts=now_ts)
    assert cand.mint == MINT_A
    assert cand.pair_address == POOL_A
    assert cand.pool_identity_status == "PINNED"
    assert cand.image_url == "https://example.com/bonk.png"
    assert cand.volume_24h_usd == 180000.0
    assert cand.pair_age_seconds is not None and 1790 <= cand.pair_age_seconds <= 1810
    assert cand.pair_created_at is not None
    assert cand.observed_at != ""


def test_ranking_prefers_early_expansion_and_flags_stale_and_missing_data() -> None:
    now_ts = time.time()
    fresh_iso = datetime.fromtimestamp(now_ts - 10, tz=timezone.utc).isoformat()
    stale_iso = datetime.fromtimestamp(now_ts - 600, tz=timezone.utc).isoformat()

    strong_cand = CandidateToken(
        mint=MINT_A,
        symbol="EARLY",
        name="Early Token",
        pair_address=POOL_A,
        pool_identity_status="PINNED",
        price_usd=0.01,
        market_cap_usd=180_000.0,
        liquidity_usd=35_000.0,
        volume_5m_usd=12_000.0,
        volume_1h_usd=42_000.0,
        buys_5m=35,
        sells_5m=10,
        price_change_5m_pct=9.5,
        price_change_1h_pct=18.0,
        pair_age_seconds=900.0,
        discovery_source="GECKO_NEW_POOLS",
        discovery_sources=["GECKO_NEW_POOLS", "DEXSCREENER"],
        is_new_discovery=True,
        observed_at=fresh_iso,
    )
    clear_safety = SafetyReport(
        mint=MINT_A,
        status="VERIFIED_CLEAR",
        passed=True,
        rugcheck_status="OK",
        shield_status="OK",
    )
    strong_ranked = rank_candidate(
        strong_cand,
        market_state_summary={
            "market_state": "EARLY_EXPANSION",
            "has_genuine_candles": True,
            "sampled_vol_1h_change_pct": 45.0,
            "excess_liq_change_pct": 4.2,
            "distinct_buyers": 18,
            "buy_sell_imbalance": 0.45,
        },
        safety=clear_safety,
        now_ts=now_ts,
    )

    weak_cand = CandidateToken(
        mint=MINT_B,
        symbol="STALE",
        name="Stale Token",
        pair_address="",
        pool_identity_status="UNKNOWN",
        price_usd=0.0,
        market_cap_usd=0.0,
        liquidity_usd=0.0,
        volume_5m_usd=50.0,
        volume_1h_usd=100.0,
        buys_5m=1,
        sells_5m=5,
        price_change_5m_pct=-18.0,
        observed_at=stale_iso,
    )
    weak_ranked = rank_candidate(
        weak_cand,
        market_state_summary={"market_state": "DISTRIBUTION"},
        safety=None,
        stale_threshold_seconds=180.0,
        now_ts=now_ts,
    )

    assert strong_ranked.rank_score > weak_ranked.rank_score + 30.0
    assert "not a probability of profit" in strong_ranked.score_disclaimer.lower()
    assert len(strong_ranked.rationale) >= 3
    assert weak_ranked.is_stale is True
    assert "observation_stale" in weak_ranked.missing_data
    assert "liquidity_missing" in weak_ranked.missing_data
    assert "safety_not_checked" in weak_ranked.missing_data


def test_provider_health_distinguishes_configured_vs_connected_vs_rate_limited() -> None:
    tracker = ProviderHealthTracker()
    s1 = tracker.build_status(
        name="birdeye",
        configured=True,
        requires_api_key=True,
        base_url="https://public-api.birdeye.so",
    )
    assert s1.state == "not_tested"

    s_unconf = tracker.build_status(
        name="helius",
        configured=False,
        requires_api_key=True,
        base_url="https://api-mainnet.helius-rpc.com/v0",
    )
    assert s_unconf.state == "unconfigured"

    tracker.record_success("birdeye")
    s_ok = tracker.build_status(
        name="birdeye",
        configured=True,
        requires_api_key=True,
        base_url="https://public-api.birdeye.so",
    )
    assert s_ok.state == "connected"

    tracker.record_error("birdeye", detail="timeout")
    s_deg = tracker.build_status(
        name="birdeye",
        configured=True,
        requires_api_key=True,
        base_url="https://public-api.birdeye.so",
    )
    assert s_deg.state == "degraded"

    s_rl = tracker.build_status(
        name="birdeye",
        configured=True,
        requires_api_key=True,
        base_url="https://public-api.birdeye.so",
        backoff_active=True,
    )
    assert s_rl.state == "rate_limited"


def test_birdeye_lite_cu_budget_enforcement() -> None:
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        BIRDEYE_API_KEY="dummy-key",
        BIRDEYE_MONTHLY_CU_BUDGET=2_500_000,
        BIRDEYE_CU_HARD_STOP_PCT=0.90,
        BIRDEYE_MAX_CU_PER_DAY=75_000,
        BIRDEYE_MAX_CU_PER_MINUTE=1_200,
    )
    be = BirdeyeClient(cfg)
    assert be._cu_ceiling() == 2_250_000
    assert be._can_spend_cu("ohlcv_v3") is True

    # Simulate hitting daily cap
    be._cu_used_day = 75_000
    assert be._can_spend_cu("token_overview") is False

    # Simulate hitting monthly hard-stop ceiling
    be._cu_used_day = 0
    be._cu_used_month = 2_250_000
    assert be._can_spend_cu("credits") is False


def test_safety_parsers_distinguish_warnings_from_unavailable() -> None:
    cfg = TerminalConfig(_env_file=None)  # type: ignore[call-arg]
    rc_warnings, score, top10, lp = evaluate_rugcheck_report(
        {
            "riskScore": 720,
            "mintAuthority": "SomeActiveAuthorityPubkey111111111111111111",
            "topHolders": [{"pct": 25.0}, {"pct": 20.0}],
            "markets": [{"lp": {"lpLockedPct": 15.0}}],
        },
        cfg,
    )
    assert score == 720.0
    assert top10 == 45.0
    assert lp == 15.0
    assert any("mint authority" in w.lower() for w in rc_warnings)
    assert any("top-10" in w.lower() for w in rc_warnings)
    assert any("lp locked" in w.lower() for w in rc_warnings)

    valid_ok, sh_warnings = evaluate_jupiter_shield(
        {"warnings": {MINT_A: [{"type": "HAS_FREEZE_AUTHORITY", "severity": "critical"}]}},
        MINT_A,
    )
    assert valid_ok is True
    assert len(sh_warnings) == 1

    valid_missing, _ = evaluate_jupiter_shield({"warnings": {}}, MINT_A)
    assert valid_missing is False


def test_outcome_tracker_records_observed_and_missing_horizons(tmp_path: Path) -> None:
    db = TerminalDatabase(db_path=tmp_path / "outcomes.duckdb")
    try:
        tracker = RecommendationOutcomeTracker(db)
        t0 = 1_700_000_000.0
        oid = tracker.record_recommendation(
            recommendation_id="rec-1",
            mint=MINT_A,
            symbol="BONK",
            pair_address=POOL_A,
            rank_score=74.5,
            market_state="EARLY_EXPANSION",
            baseline_price_usd=1.00,
            now_ts=t0,
        )
        assert oid is not None

        # +75s: observes +1m (+10%)
        tracker.apply_price_observations({MINT_A: 1.10}, now_ts=t0 + 75.0)
        # +330s: observes +5m (+25%)
        tracker.apply_price_observations({MINT_A: 1.25}, now_ts=t0 + 330.0)
        # +1300s: missed +15m window without observation -> marked MISSING
        tracker.apply_price_observations({}, now_ts=t0 + 1300.0)
        # +1900s: observes +30m (-5%) -> finalizes
        tracker.apply_price_observations({MINT_A: 0.95}, now_ts=t0 + 1900.0)

        rows = db.list_outcomes(mint=MINT_A)
        assert len(rows) == 1
        r = rows[0]
        assert r["status_1m"] == "OBSERVED" and r["return_1m_pct"] == 10.0
        assert r["status_5m"] == "OBSERVED" and r["return_5m_pct"] == 25.0
        assert r["status_15m"] == "MISSING" and r["return_15m_pct"] is None
        assert r["status_30m"] == "OBSERVED" and r["return_30m_pct"] == -5.0
        assert r["mfe_pct"] == 25.0
        assert r["mae_pct"] == -5.0
        assert r["finalized"] is True
    finally:
        db.close()


@pytest.mark.asyncio
async def test_pipeline_deduplicates_sources_and_persists_recommendations(tmp_path: Path) -> None:
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        TERMINAL_DUCKDB_PATH=str(tmp_path / "pipeline.duckdb"),
        BIRDEYE_API_KEY="",
        JUPITER_API_KEY="",
    )
    db = TerminalDatabase(db_path=cfg.TERMINAL_DUCKDB_PATH)
    now_ms = int((time.time() - 1200) * 1000)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "token-boosts" in url or "token-profiles" in url or "community-takeovers" in url:
            return httpx.Response(
                200,
                json=[{"chainId": "solana", "tokenAddress": MINT_A, "totalAmount": 100}],
            )
        if "geckoterminal.com" in url and ("trending_pools" in url or "new_pools" in url):
            return httpx.Response(
                200,
                json={"data": [], "included": [{"attributes": {"address": MINT_A}}]},
            )
        if "/tokens/v1/solana/" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "chainId": "solana",
                        "dexId": "raydium",
                        "pairAddress": POOL_A,
                        "baseToken": {"address": MINT_A, "symbol": "BONK", "name": "Bonk"},
                        "priceUsd": "0.00003",
                        "marketCap": 250000.0,
                        "liquidity": {"usd": 50000.0},
                        "volume": {"m5": 15000.0, "h1": 45000.0, "h24": 180000.0},
                        "txns": {"m5": {"buys": 40, "sells": 8}, "h1": {"buys": 140, "sells": 50}},
                        "priceChange": {"m5": 11.0, "h1": 24.0, "h24": 40.0},
                        "pairCreatedAt": now_ms,
                    }
                ],
            )
        if "rugcheck.xyz" in url:
            return httpx.Response(200, json={"riskScore": 100, "rugged": False, "risks": []})
        return httpx.Response(404, json={})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        tracker = ProviderHealthTracker()
        pipeline = DiscoveryPipeline(
            config=cfg,
            db=db,
            birdeye=BirdeyeClient(cfg),
            gecko=GeckoTerminalClient(cfg),
            helius=HeliusClient(cfg),
            jupiter=JupiterClient(cfg),
            health_tracker=tracker,
        )
        res = await pipeline.run_discovery_cycle(client)
        assert res["discovered_mints"] == 1
        assert res["enriched_candidates"] == 1
        assert res["persisted_recommendations"] == 1

        recs = pipeline.get_recommended(limit=10)
        assert len(recs) == 1
        assert recs[0].mint == MINT_A
        # Deduplicated across DexScreener + GeckoTerminal sources
        assert "DEXSCREENER" in recs[0].discovery_sources
        assert "GECKO_TRENDING" in recs[0].discovery_sources
        assert len(db.list_recommendations(mint=MINT_A)) == 1
        assert len(db.list_outcomes(mint=MINT_A)) == 1
    db.close()


def test_step2_api_watchlist_and_discovery_endpoints(tmp_path: Path) -> None:
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        TERMINAL_API_KEY="step2-secret",
        TERMINAL_DUCKDB_PATH=str(tmp_path / "api_step2.duckdb"),
    )
    app = create_app(config=cfg, enable_background_workers=False)
    headers = {"Authorization": "Bearer step2-secret"}

    with TestClient(app) as client:
        # Watchlist CRUD persistence
        add_res = client.post(
            "/api/v1/watchlist",
            headers=headers,
            json={"mint": MINT_A, "symbol": "BONK", "name": "Bonk", "pair_address": POOL_A, "notes": "test"},
        )
        assert add_res.status_code == 200
        assert add_res.json()["mint"] == MINT_A

        list_res = client.get("/api/v1/watchlist", headers=headers)
        assert list_res.status_code == 200
        assert len(list_res.json()) == 1

        # Invalid mint rejected
        bad_res = client.post("/api/v1/watchlist", headers=headers, json={"mint": "not-a-valid-mint"})
        assert bad_res.status_code == 400

        # Discovery views & status respond cleanly
        for ep in (
            "/api/v1/discovery/status",
            "/api/v1/discovery/recommended",
            "/api/v1/discovery/trending",
            "/api/v1/discovery/new",
            "/api/v1/recommendations/outcomes",
        ):
            r = client.get(ep, headers=headers)
            assert r.status_code == 200

        # Delete watchlist item
        del_res = client.delete(f"/api/v1/watchlist/{MINT_A}", headers=headers)
        assert del_res.status_code == 200
        assert client.get("/api/v1/watchlist", headers=headers).json() == []

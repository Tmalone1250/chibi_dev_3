"""Regression tests for market data synchronization, Birdeye OHLCV v3, CU prioritization, and protection freshness."""

from __future__ import annotations

import importlib
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.helius import HeliusClient
from chibi.clients.jupiter import JupiterClient
from chibi.clients.ohlcv import (
    Candle,
    OhlcvFetchResult,
    evaluate_ohlcv_provenance,
    normalize_and_filter_candles,
    prepare_visual_candles,
)
from chibi.config import TerminalConfig
from chibi.discovery.pipeline import DiscoveryPipeline
from chibi.discovery.provider_health import ProviderHealthTracker
from chibi.storage.database import TerminalDatabase
from chibi.trading.models import PaperQuoteRequest, PaperTradeConfirmRequest, ProtectionConfig, StopLossConfig
from chibi.trading.protection import PositionProtectionMonitor, compute_net_lifecycle_pnl_pct
from chibi.trading.repo import TradingRepository
from chibi.trading.service import PaperTradingService

MINT_A = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
PAIR_A = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
WSOL = "So11111111111111111111111111111111111111112"


def test_geckoterminal_module_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("chibi.clients.geckoterminal")


@pytest.mark.asyncio
async def test_birdeye_ohlcv_timeframes_windows_and_unsupported_rejection() -> None:
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        TERMINAL_DUCKDB_PATH=":memory:",
        BIRDEYE_ENABLED=True,
        BIRDEYE_API_KEY="birdeye-test-key",
    )
    birdeye = BirdeyeClient(cfg)
    seen_windows: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        tf = request.url.params.get("type", "")
        t_from = int(request.url.params.get("time_from", "0"))
        t_to = int(request.url.params.get("time_to", "0"))
        seen_windows[tf] = t_to - t_from
        step = {"1m": 60, "5m": 300, "15m": 900}[tf]
        now_s = int(time.time())
        base = (now_s // step) * step - step
        return httpx.Response(
            200,
            json={"data": {"items": [{"unix_time": base, "o": 1.0, "h": 1.1, "l": 0.9, "c": 1.05, "v": 50.0}]}},
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for tf, step in (("1m", 60), ("5m", 300), ("15m", 900)):
            res = await birdeye.fetch_ohlcv_v3(client, PAIR_A, is_pair=True, interval=tf, limit=60)
            assert res.source == "birdeye_200"
            assert seen_windows[tf] == 62 * step

        bad = await birdeye.fetch_ohlcv_v3(client, PAIR_A, is_pair=True, interval="2h", limit=60)
        assert bad.source == "unavailable"
        assert bad.error == "unsupported_timeframe"


@pytest.mark.asyncio
async def test_birdeye_cache_fresh_and_stale_fallback_provenance() -> None:
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        TERMINAL_DUCKDB_PATH=":memory:",
        BIRDEYE_ENABLED=True,
        BIRDEYE_API_KEY="birdeye-test-key",
        BIRDEYE_OHLCV_CACHE_SECONDS=25.0,
    )
    birdeye = BirdeyeClient(cfg)
    calls = 0
    fail_mode = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if fail_mode:
            return httpx.Response(503, request=request)
        now_s = int(time.time())
        return httpx.Response(
            200,
            json={"data": {"items": [{"unix_time": now_s - 300, "o": 1.0, "h": 1.2, "l": 0.9, "c": 1.1, "v": 10.0}]}},
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res1 = await birdeye.fetch_ohlcv_v3(client, PAIR_A, is_pair=True, interval="5m", limit=60)
        assert res1.source == "birdeye_200"
        orig_ts = res1.last_ok_at
        assert orig_ts is not None

        # Fresh cache hit preserves original fetch timestamp and uses birdeye_cache_fresh
        res2 = await birdeye.fetch_ohlcv_v3(client, PAIR_A, is_pair=True, interval="5m", limit=60)
        assert res2.source == "birdeye_cache_fresh"
        assert res2.last_ok_at == orig_ts
        assert calls == 1

        # Distinct address_type (token vs pair) does not collide in cache
        assert birdeye.get_cached_ohlcv(PAIR_A, is_pair=False, interval="5m", limit=60) is None

        # Expire cache and simulate provider failure -> returns birdeye_cache_stale with failure reason
        cache_key = birdeye._ohlcv_cache_key(PAIR_A, is_pair=True, interval="5m")
        birdeye._ohlcv_cache[cache_key]["fetched_at"] = time.time() - 120.0
        fail_mode = True
        res3 = await birdeye.fetch_ohlcv_v3(client, PAIR_A, is_pair=True, interval="5m", limit=60)
        assert res3.source == "birdeye_cache_stale"
        assert len(res3.candles) == 1
        assert res3.error == "http_503"
        eligible, reason = evaluate_ohlcv_provenance(res3, max_cache_age_seconds=60.0)
        assert eligible is False
        assert "ineligible_source:birdeye_cache_stale" in reason


def test_visual_vs_analytical_candle_separation() -> None:
    now = 1_700_000_120.0  # 120s into a 300s bucket starting at 1_700_000_000? Wait:
    bucket_start = int(now // 300) * 300
    closed_ts = float(bucket_start - 300)
    forming_ts = float(bucket_start)
    future_ts = float(bucket_start + 600)

    raw = [
        Candle(timestamp=forming_ts, open=1.1, high=1.3, low=1.0, close=1.25, volume=20.0),
        Candle(timestamp=closed_ts, open=1.0, high=1.15, low=0.95, close=1.1, volume=50.0),
        Candle(timestamp=future_ts, open=2.0, high=2.0, low=2.0, close=2.0, volume=1.0),
    ]
    analytical = normalize_and_filter_candles(raw, bar_seconds=300, decision_ts=now)
    assert [c.timestamp for c in analytical] == [closed_ts]
    assert analytical[0].state == "CLOSED"

    visual = prepare_visual_candles(raw, bar_seconds=300, now_ts=now)
    assert [c.timestamp for c in visual] == [closed_ts, forming_ts]
    assert visual[0].state == "CLOSED"
    assert visual[1].state == "FORMING"


@pytest.mark.asyncio
async def test_interactive_cu_reservation_defers_background_enrichment() -> None:
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        TERMINAL_DUCKDB_PATH=":memory:",
        BIRDEYE_ENABLED=True,
        BIRDEYE_API_KEY="birdeye-test-key",
        BIRDEYE_MONTHLY_CU_BUDGET=1000,
        BIRDEYE_CU_HARD_STOP_PCT=0.90,  # ceiling = 900
        BIRDEYE_INTERACTIVE_RESERVE_PCT=0.20,  # reserve = 180 -> background cap = 720
        BIRDEYE_MAX_CU_PER_DAY=1000,
        BIRDEYE_MAX_CU_PER_MINUTE=1000,
    )
    birdeye = BirdeyeClient(cfg)
    birdeye._cu_used_month = 710
    birdeye._cu_used_day = 710

    assert birdeye._can_spend_cu("ohlcv_v3", priority="background") is False
    assert birdeye._can_spend_cu("ohlcv_v3", priority="interactive") is True

    birdeye.enqueue_enrichment(MINT_A, PAIR_A, priority=2)
    async with httpx.AsyncClient() as client:
        done = await birdeye.process_enrichment_queue(client)
        assert done == 0
        assert birdeye._background_enrichment_deferred == 1


@pytest.mark.asyncio
async def test_protection_unknown_freshness_blocks_execution_and_tracks_net_pnl(tmp_path: Path) -> None:
    cfg = TerminalConfig(_env_file=None, TERMINAL_DUCKDB_PATH=str(tmp_path / "fresh.duckdb"))  # type: ignore[call-arg]
    db = TerminalDatabase(db_path=cfg.TERMINAL_DUCKDB_PATH)
    repo = TradingRepository(db, initial_sol=3.0)
    jupiter = JupiterClient(cfg)
    svc = PaperTradingService(config=cfg, repo=repo, jupiter=jupiter)

    def jup_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "order" in url:
            return httpx.Response(
                200,
                json={
                    "requestId": "req-1",
                    "inAmount": "1000000000",
                    "outAmount": "100000000",
                    "slippageBps": 100,
                    "priceImpactPct": "0.1",
                },
                request=request,
            )
        if "price/v3" in url:
            return httpx.Response(
                200,
                json={WSOL: {"usdPrice": 100.0}, MINT_A: {"usdPrice": 0.50, "decimals": 6}},
                request=request,
            )
        return httpx.Response(404, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(jup_handler)) as hc:
        q = await svc.request_quote(
            user_id="operator",
            req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=1.0),
            http_client=hc,
        )
        buy = await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(
                quote_id=q.quote_id, mint=MINT_A, side="BUY", input_amount_atomic=q.input_amount_atomic
            ),
            http_client=hc,
        )
        pos = repo.get_position(buy.position.position_id)
        assert pos is not None
        repo.upsert_protection(
            position=pos,
            config=ProtectionConfig(stop_loss=StopLossConfig(enabled=True, pnl_pct=10.0)),
            authorized_by="operator",
        )

        # DexScreener pair WITHOUT an explicit provider observation timestamp -> freshness is UNKNOWN
        monitor = PositionProtectionMonitor(config=cfg, trading_service=svc)
        pair_without_ts = [
            {
                "chainId": "solana",
                "dexId": "raydium",
                "pairAddress": PAIR_A,
                "baseToken": {"address": MINT_A, "symbol": "BONK"},
                "quoteToken": {"address": WSOL, "symbol": "SOL"},
                "priceUsd": "0.50",
                "priceNative": "0.005",
                "liquidity": {"usd": 50_000.0},
            }
        ]
        with patch("chibi.trading.protection.fetch_dexscreener_pairs_batched", return_value=pair_without_ts):
            tick = await monitor.poll_once(hc)
            assert tick["protections_executed"] == 0

        plan_after = repo.get_protection_for_position(pos["position_id"])
        assert plan_after is not None
        assert plan_after["state"]["last_freshness"]["freshness_status"] == "UNKNOWN"
        assert plan_after["state"]["last_freshness"]["actual_observation_age_seconds"] is None
        assert any(w["code"] == "STALE_OR_UNKNOWN_FRESHNESS" for w in plan_after["warnings"])

        # Shared backend net_lifecycle_pnl_pct matches compute_net_lifecycle_pnl_pct
        formatted = svc.format_position(repo.get_position(pos["position_id"]) or pos)
        expected_net = compute_net_lifecycle_pnl_pct(
            repo.get_position(pos["position_id"]) or pos,
            current_value_lamports=formatted.current_value_lamports or 0,
            estimated_exit_fee_lamports=cfg.PAPER_ESTIMATED_NETWORK_FEE_LAMPORTS,
        )
        assert formatted.net_lifecycle_pnl_pct == expected_net
    db.close()

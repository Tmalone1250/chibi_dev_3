"""Regression tests for runtime stabilization: secret redaction, single-flight dedupe,
non-blocking Birdeye backoff, and batched discovery persistence.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.helius import HeliusClient
from chibi.clients.jupiter import JupiterClient
from chibi.clients.ohlcv import Candle, OhlcvFetchResult
from chibi.config import TerminalConfig
from chibi.discovery.pipeline import DiscoveryPipeline
from chibi.discovery.provider_health import ProviderHealthTracker
from chibi.logging_utils import SecretRedactingFilter, configure_safe_logging, redact_secrets
from chibi.storage.database import TerminalDatabase


def test_secret_redaction_scrubs_query_headers_cookies_and_literals() -> None:
    raw = (
        "GET https://api-mainnet.helius-rpc.com/v0/addresses/Pool111/transactions"
        "?api-key=secret-helius-key-12345&type=SWAP "
        "Authorization: Bearer super-secret-jwt-999 "
        "X-Terminal-User-Token: op-secret-token-777 "
        "Cookie: chibi_operator_session=cookie-val-888 "
        "raw=my-custom-secret-literal"
    )
    redacted = redact_secrets(raw, extra_secrets=["my-custom-secret-literal"])
    assert "secret-helius-key-12345" not in redacted
    assert "super-secret-jwt-999" not in redacted
    assert "op-secret-token-777" not in redacted
    assert "cookie-val-888" not in redacted
    assert "my-custom-secret-literal" not in redacted
    assert "api-key=[REDACTED]" in redacted
    assert "Cookie: [REDACTED]" in redacted
    assert "chibi_operator_session=[REDACTED]" in redact_secrets("chibi_operator_session=cookie-val-888")


def test_configure_safe_logging_suppresses_httpx_info_and_redacts_warnings(caplog: pytest.LogCaptureFixture) -> None:
    cfg = TerminalConfig(
        HELIUS_API_KEY="helius-live-key-abcdef",
        TERMINAL_OPERATOR_TOKEN="op-token-xyz123",
    )
    flt = configure_safe_logging(cfg)
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING

    record = logging.LogRecord(
        name="httpx",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="Request failed for %s",
        args=("https://api-mainnet.helius-rpc.com/v0/addresses/abc?api-key=helius-live-key-abcdef",),
        exc_info=None,
    )
    assert flt.filter(record) is True
    assert "helius-live-key-abcdef" not in record.getMessage()
    assert "api-key=[REDACTED]" in record.getMessage()


@pytest.mark.asyncio
async def test_token_detail_and_ohlcv_single_flight_deduplication() -> None:
    cfg = TerminalConfig(
        TERMINAL_DUCKDB_PATH=":memory:",
        HELIUS_API_KEY="helius-test-key-123456",
        BIRDEYE_ENABLED=True,
        BIRDEYE_API_KEY="birdeye-test-key-123456",
    )
    db = TerminalDatabase(":memory:")
    health = ProviderHealthTracker()
    helius = HeliusClient(cfg)
    birdeye = BirdeyeClient(cfg, budget_store=db)
    jupiter = JupiterClient(cfg)
    pipeline = DiscoveryPipeline(
        config=cfg,
        db=db,
        birdeye=birdeye,
        helius=helius,
        jupiter=jupiter,
        health_tracker=health,
    )

    mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
    pair_addr = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
    dex_calls = 0
    helius_calls = 0
    birdeye_calls = 0

    async def fake_dex(_client: Any, _cfg: Any, _mints: list[str]) -> list[dict[str, Any]]:
        nonlocal dex_calls
        dex_calls += 1
        await asyncio.sleep(0.05)
        return [
            {
                "chainId": "solana",
                "dexId": "raydium",
                "pairAddress": pair_addr,
                "baseToken": {"address": mint, "symbol": "BONK", "name": "Bonk"},
                "quoteToken": {"address": "So11111111111111111111111111111111111111112", "symbol": "SOL"},
                "priceUsd": "0.00002",
                "priceNative": "0.0000001",
                "liquidity": {"usd": 500000},
                "fdv": 100000000,
                "volume": {"m5": 10000, "h1": 80000, "h24": 1000000},
                "txns": {"m5": {"buys": 10, "sells": 5}, "h1": {"buys": 80, "sells": 40}},
                "priceChange": {"m5": 1.2, "h1": 4.5, "h24": 8.0},
            }
        ]

    async def fake_helius(_client: Any, **_kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        nonlocal helius_calls
        helius_calls += 1
        await asyncio.sleep(0.05)
        return [], 1

    async def fake_birdeye_ohlcv(_client: Any, _pair: str, **_kwargs: Any) -> OhlcvFetchResult:
        nonlocal birdeye_calls
        birdeye_calls += 1
        await asyncio.sleep(0.05)
        return OhlcvFetchResult(
            candles=[Candle(timestamp=1700000000.0, open=1.0, high=1.1, low=0.9, close=1.05, volume=100.0)],
            timeframe="5m",
            source="birdeye_200",
            last_status=200,
            last_ok_at=1700000000.0,
        )

    async with httpx.AsyncClient() as client:
        with (
            patch("chibi.discovery.pipeline.fetch_dexscreener_pairs_batched", side_effect=fake_dex),
            patch.object(helius, "fetch_pool_swaps", side_effect=fake_helius),
            patch.object(pipeline.safety, "evaluate", new=AsyncMock(return_value=None)),
            patch.object(birdeye, "fetch_ohlcv_v3", side_effect=fake_birdeye_ohlcv),
        ):
            # 5 concurrent detail calls for the same mint must coalesce into 1 upstream fetch
            details = await asyncio.gather(*[pipeline.get_token_detail(client, mint) for _ in range(5)])
            assert all(d is not None and d.token.symbol == "BONK" for d in details)
            assert dex_calls == 1
            assert helius_calls == 1

            # Subsequent call within 5s hits short-lived cache (still 1 upstream call)
            cached_detail = await pipeline.get_token_detail(client, mint)
            assert cached_detail is not None and dex_calls == 1

            # 5 concurrent OHLCV calls for the same (mint, pair, timeframe) coalesce into 1 upstream fetch
            charts = await asyncio.gather(
                *[pipeline.get_ohlcv(client, mint=mint, timeframe="5m", pair_address=pair_addr) for _ in range(5)]
            )
            assert all(len(c.candles) == 1 for c in charts)
            assert birdeye_calls == 1

    db.close()


@pytest.mark.asyncio
async def test_birdeye_429_shared_backoff_is_non_blocking() -> None:
    cfg = TerminalConfig(
        TERMINAL_DUCKDB_PATH=":memory:",
        BIRDEYE_ENABLED=True,
        BIRDEYE_API_KEY="birdeye-test-key-123456",
    )
    birdeye = BirdeyeClient(cfg)
    pair_addr = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "30"}, request=request)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        # 1. Discovery call hits 429 -> activates shared backoff
        mints = await birdeye.fetch_new_listings(client)
        assert mints == []
        assert birdeye.is_backoff_active() is True
        assert calls == 1

        # 2. Subsequent OHLCV & trades calls immediately honor shared backoff without issuing HTTP requests
        ohlcv = await birdeye.fetch_ohlcv_v3(client, pair_addr, is_pair=True, interval="5m", limit=30)
        trades = await birdeye.fetch_pair_trades(client, pair_addr)
        assert trades is None
        assert ohlcv.source == "unavailable"
        assert ohlcv.error == "rate_limited"
        assert calls == 1  # zero extra requests issued during backoff!


@pytest.mark.asyncio
async def test_open_position_mints_and_detail_snapshots_synchronized() -> None:
    cfg = TerminalConfig(
        TERMINAL_DUCKDB_PATH=":memory:",
        BIRDEYE_ENABLED=False,
        JUPITER_API_KEY="",
    )
    db = TerminalDatabase(":memory:")
    health = ProviderHealthTracker()
    birdeye = BirdeyeClient(cfg, budget_store=db)
    helius = HeliusClient(cfg)
    jupiter = JupiterClient(cfg)
    pipeline = DiscoveryPipeline(
        config=cfg,
        db=db,
        birdeye=birdeye,
        helius=helius,
        jupiter=jupiter,
        health_tracker=health,
    )

    pos_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
    pair_addr = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO paper_positions (
                position_id, account_id, mint, symbol, name, pair_address, dex_id,
                token_decimals, status, initial_token_amount, remaining_token_amount,
                initial_cost_lamports, remaining_cost_lamports, accumulated_fees_lamports,
                realized_proceeds_lamports, realized_pnl_lamports, opened_at, updated_at
            ) VALUES (
                'pos-sync-1', 'default', ?, 'BONK', 'Bonk', ?, 'raydium',
                5, 'OPEN', 1000, 1000, 100000000, 100000000, 5000, 0, 0,
                '2026-12-04T00:00:00Z', '2026-12-04T00:00:00Z'
            )
            """,
            [pos_mint, pair_addr],
        )

    assert pos_mint in db.get_open_position_mints()

    async def fake_dex(_client: Any, _cfg: Any, mints: list[str]) -> list[dict[str, Any]]:
        assert pos_mint in mints
        return [
            {
                "chainId": "solana",
                "dexId": "raydium",
                "pairAddress": pair_addr,
                "baseToken": {"address": pos_mint, "symbol": "BONK", "name": "Bonk"},
                "quoteToken": {"address": "So11111111111111111111111111111111111111112", "symbol": "SOL"},
                "priceUsd": "0.000025",
                "priceNative": "0.00000012",
                "liquidity": {"usd": 500000},
                "fdv": 100000000,
                "volume": {"m5": 12000, "h1": 90000, "h24": 1000000},
                "txns": {"m5": {"buys": 12, "sells": 4}, "h1": {"buys": 80, "sells": 40}},
                "priceChange": {"m5": 2.1, "h1": 5.5, "h24": 9.0},
            }
        ]

    async with httpx.AsyncClient() as client:
        with (
            patch("chibi.discovery.pipeline.fetch_dexscreener_discovery_mints", new=AsyncMock(return_value=([], {}))),
            patch("chibi.discovery.pipeline.fetch_dexscreener_pairs_batched", side_effect=fake_dex),
            patch.object(pipeline.safety, "evaluate", new=AsyncMock(return_value=None)),
        ):
            res = await pipeline.run_discovery_cycle(client)
            assert res["discovered_mints"] == 1
            obs = db.get_token_observation(pos_mint)
            assert obs is not None
            assert float(obs["price_usd"]) == pytest.approx(0.000025)
            pos_snap = pipeline._snapshots.summarize(pos_mint, pair_address=pair_addr)
            assert pos_snap["snapshot_count"] == 1

            # Calling get_token_detail on a fresh mint also records a market snapshot
            pipeline._snapshots._series.clear()
            detail = await pipeline.get_token_detail(client, pos_mint)
            assert detail is not None
            snap_summary = pipeline._snapshots.summarize(pos_mint, pair_address=pair_addr)
            assert snap_summary["snapshot_count"] == 1

    db.close()

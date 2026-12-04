"""Regression tests for runtime stabilization: secret redaction, single-flight dedupe,
non-blocking GeckoTerminal backoff, and batched discovery persistence.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.geckoterminal import Candle, GeckoTerminalClient, OhlcvFetchResult
from chibi.clients.helius import HeliusClient
from chibi.clients.jupiter import JupiterClient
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
        BIRDEYE_ENABLED=False,
    )
    db = TerminalDatabase(":memory:")
    health = ProviderHealthTracker()
    gecko = GeckoTerminalClient(cfg)
    helius = HeliusClient(cfg)
    birdeye = BirdeyeClient(cfg, budget_store=db)
    jupiter = JupiterClient(cfg)
    pipeline = DiscoveryPipeline(
        config=cfg,
        db=db,
        birdeye=birdeye,
        gecko=gecko,
        helius=helius,
        jupiter=jupiter,
        health_tracker=health,
    )

    mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
    pair_addr = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
    dex_calls = 0
    helius_calls = 0
    gecko_calls = 0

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

    async def fake_gecko_ohlcv(_client: Any, _pair: str, **_kwargs: Any) -> OhlcvFetchResult:
        nonlocal gecko_calls
        gecko_calls += 1
        await asyncio.sleep(0.05)
        return OhlcvFetchResult(
            candles=[Candle(timestamp=1700000000.0, open=1.0, high=1.1, low=0.9, close=1.05, volume=100.0)],
            timeframe="5m",
            source="network_200",
            last_status=200,
            last_ok_at=1700000000.0,
        )

    async with httpx.AsyncClient() as client:
        with (
            patch("chibi.discovery.pipeline.fetch_dexscreener_pairs_batched", side_effect=fake_dex),
            patch.object(helius, "fetch_pool_swaps", side_effect=fake_helius),
            patch.object(pipeline.safety, "evaluate", new=AsyncMock(return_value=None)),
            patch.object(gecko, "fetch_ohlcv", side_effect=fake_gecko_ohlcv),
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
            assert gecko_calls == 1

    db.close()


@pytest.mark.asyncio
async def test_geckoterminal_429_shared_backoff_is_non_blocking() -> None:
    cfg = TerminalConfig(
        TERMINAL_DUCKDB_PATH=":memory:",
        BIRDEYE_ENABLED=False,
    )
    gecko = GeckoTerminalClient(cfg)
    pair_addr = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
    mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "30"}, request=request)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        # 1. Discovery call hits 429 -> activates shared backoff
        mints = await gecko.fetch_trending_mints(client)
        assert mints == []
        assert gecko.is_backoff_active() is True
        assert calls == 1

        # 2. Subsequent new_pools & OHLCV calls immediately honor shared backoff without issuing HTTP requests
        new_mints = await gecko.fetch_new_pools_mints(client)
        ohlcv = await gecko.fetch_ohlcv(client, pair_addr, aggregate=5, limit=30, wait_for_budget=False)
        assert new_mints == []
        assert ohlcv.source == "unavailable"
        assert ohlcv.error == "global_429_backoff"
        assert calls == 1  # zero extra requests issued during backoff!

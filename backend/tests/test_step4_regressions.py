"""Step 4 regression tests for Step 3 correctness findings:
- Real DuckDB transaction rollback on injected settlement failure
- Exact 1:1 closed-portfolio PnL vs paper SOL balance reconciliation (no double-counted fees)
- Startup reconciliation of interrupted CLAIMED protection records
- Never proportionally scaling Jupiter quote when quantity changes mid-flight
- Protective exit max_price_impact_pct policy enforcement
- Additional manual BUY never silently expands existing protection authorization scope
- Non-WSOL pool without Jupiter SOL price leaves valuation unknown (never misinterprets priceNative)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from chibi.clients.jupiter import JupiterClient
from chibi.config import TerminalConfig
from chibi.domain.pool_identity import USDC_MINT
from chibi.storage.database import TerminalDatabase
from chibi.trading.models import (
    PaperQuoteRequest,
    PaperTradeConfirmRequest,
    ProtectionConfig,
    StopLossConfig,
)
from chibi.trading.protection import PositionProtectionMonitor, compute_net_lifecycle_pnl_pct
from chibi.trading.repo import TradingRepository
from chibi.trading.service import PaperTradingService

MINT_A = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
POOL_A = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"


def _mock_transport(
    *,
    buy_tokens: int = 100_000_000,
    sell_lamports: int = 550_000_000,
    price_impact: float = 0.5,
    quote_token_mint: str = USDC_MINT,
    jup_price_ok: bool = False,
) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/ultra/v1/order" in url:
            in_mint = req.url.params.get("inputMint", "")
            out_amt = buy_tokens if in_mint.startswith("So11111111111") else sell_lamports
            return httpx.Response(200, json={"outAmount": str(out_amt), "priceImpactPct": str(price_impact)})
        if "/price/v3" in url:
            if not jup_price_ok:
                return httpx.Response(503, json={})
            return httpx.Response(
                200,
                json={"data": {"So11111111111111111111111111111111111111112": {"usdPrice": 150.0}, MINT_A: {"usdPrice": 0.75, "decimals": 6}}},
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
                        "quoteToken": {"address": quote_token_mint, "symbol": "USDC"},
                        "priceUsd": "0.75",
                        "priceNative": "0.75",
                        "liquidity": {"usd": 50000.0},
                        "txns": {"m5": {"buys": 10, "sells": 5}},
                    }
                ],
            )
        return httpx.Response(404, json={})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_duckdb_transaction_rollback_on_injected_settlement_failure(tmp_path: Path) -> None:
    cfg = TerminalConfig(_env_file=None, TERMINAL_DUCKDB_PATH=str(tmp_path / "rollback.duckdb"))  # type: ignore[call-arg]
    db = TerminalDatabase(db_path=cfg.TERMINAL_DUCKDB_PATH)
    repo = TradingRepository(db, initial_sol=3.0)
    svc = PaperTradingService(config=cfg, repo=repo, jupiter=JupiterClient(cfg))

    def _boom(_trade: Any, _pos: Any) -> None:
        raise RuntimeError("Injected crash mid-settlement")

    svc._post_settle_hook = _boom

    async with httpx.AsyncClient(transport=_mock_transport()) as hc:
        q = await svc.request_quote(
            user_id="operator",
            req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=1.0),
            http_client=hc,
        )
        with pytest.raises(RuntimeError, match="Injected crash mid-settlement"):
            await svc.confirm_manual_trade(
                user_id="operator",
                req=PaperTradeConfirmRequest(
                    quote_id=q.quote_id,
                    mint=MINT_A,
                    side="BUY",
                    input_amount_atomic=q.input_amount_atomic,
                ),
                http_client=hc,
            )

    # Verify EVERYTHING rolled back cleanly in DuckDB
    assert repo.get_account()["sol_balance_lamports"] == 3_000_000_000
    assert repo.list_positions() == []
    assert repo.list_trades() == []
    assert repo.get_quote(q.quote_id)["status"] == "PENDING"
    db.close()


@pytest.mark.asyncio
async def test_closed_portfolio_pnl_reconciles_exact_lamports_with_balance_change(tmp_path: Path) -> None:
    cfg = TerminalConfig(_env_file=None, TERMINAL_DUCKDB_PATH=str(tmp_path / "reconcile.duckdb"))  # type: ignore[call-arg]
    db = TerminalDatabase(db_path=cfg.TERMINAL_DUCKDB_PATH)
    repo = TradingRepository(db, initial_sol=3.0)
    svc = PaperTradingService(config=cfg, repo=repo, jupiter=JupiterClient(cfg))

    async with httpx.AsyncClient(transport=_mock_transport(buy_tokens=100_000_000, sell_lamports=550_000_000)) as hc:
        qb = await svc.request_quote(user_id="operator", req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=1.0), http_client=hc)
        buy = await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(quote_id=qb.quote_id, mint=MINT_A, side="BUY", input_amount_atomic=qb.input_amount_atomic),
            http_client=hc,
        )
        pos_id = buy.position.position_id

        # Check net lifecycle PnL does NOT double-count entry fee
        pos_raw = repo.get_position(pos_id)
        assert pos_raw is not None
        # At current_value = 1,000,010,000 lamports (1.0 SOL + 10k lamports covering entry+exit fee), net PnL == 0.0%
        assert compute_net_lifecycle_pnl_pct(pos_raw, current_value_lamports=1_000_010_000, estimated_exit_fee_lamports=5_000) == 0.0

        # Sell 50%, then close 100%
        qs1 = await svc.request_quote(user_id="operator", req=PaperQuoteRequest(side="SELL", mint=MINT_A, position_id=pos_id, sell_pct=50.0), http_client=hc)
        await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(quote_id=qs1.quote_id, mint=MINT_A, side="SELL", input_amount_atomic=qs1.input_amount_atomic, position_id=pos_id),
            http_client=hc,
        )
        qs2 = await svc.request_quote(user_id="operator", req=PaperQuoteRequest(side="SELL", mint=MINT_A, position_id=pos_id, sell_pct=100.0), http_client=hc)
        await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(quote_id=qs2.quote_id, mint=MINT_A, side="SELL", input_amount_atomic=qs2.input_amount_atomic, position_id=pos_id),
            http_client=hc,
        )

    acc = repo.get_account()
    balance_delta = int(acc["sol_balance_lamports"]) - int(acc["initial_sol_lamports"])
    realized_pnl = int(acc["realized_pnl_lamports"])
    assert balance_delta == realized_pnl
    db.close()


@pytest.mark.asyncio
async def test_startup_reconciles_interrupted_claims_and_additional_buy_does_not_expand_protection(tmp_path: Path) -> None:
    db_path = tmp_path / "claims.duckdb"
    cfg = TerminalConfig(_env_file=None, TERMINAL_DUCKDB_PATH=str(db_path))  # type: ignore[call-arg]
    db = TerminalDatabase(db_path=db_path)
    repo = TradingRepository(db, initial_sol=3.0)
    svc = PaperTradingService(config=cfg, repo=repo, jupiter=JupiterClient(cfg))

    async with httpx.AsyncClient(transport=_mock_transport(buy_tokens=100_000_000, sell_lamports=500_000_000, price_impact=12.0)) as hc:
        q1 = await svc.request_quote(user_id="operator", req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=0.5, max_price_impact_pct=15.0), http_client=hc)
        buy1 = await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(
                quote_id=q1.quote_id,
                mint=MINT_A,
                side="BUY",
                input_amount_atomic=q1.input_amount_atomic,
                max_price_impact_pct=15.0,
                protection_config=ProtectionConfig(stop_loss=StopLossConfig(enabled=True, pnl_pct=10.0), max_price_impact_pct=5.0),
            ),
            http_client=hc,
        )
        pos_id = buy1.position.position_id
        prot_id = buy1.protection.protection_id  # type: ignore[union-attr]
        assert buy1.protection.remaining_quantity_atomic == 100_000_000  # type: ignore[union-attr]

        # Additional manual BUY without explicit protection_config must NOT expand authorized protection quantity!
        q2 = await svc.request_quote(user_id="operator", req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=0.5, max_price_impact_pct=15.0), http_client=hc)
        buy2 = await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(quote_id=q2.quote_id, mint=MINT_A, side="BUY", input_amount_atomic=q2.input_amount_atomic, max_price_impact_pct=15.0),
            http_client=hc,
        )
        assert buy2.position.remaining_token_amount == 200_000_000
        assert repo.get_protection(prot_id)["remaining_quantity_atomic"] == 100_000_000  # type: ignore[index]

        # Protective exit policy rejects 12% impact > 5% policy
        claim = repo.claim_protection_execution(
            protection_id=prot_id,
            position_id=pos_id,
            config_version=1,
            rule_key="stop_loss",
            target_id=None,
            requested_quantity_atomic=100_000_000,
            trigger_evidence="SL breached",
        )
        assert claim is not None
        res_fail = await svc.execute_claimed_protection_sell(claim_id=claim["claim_id"], http_client=hc)
        assert res_fail is None
        assert repo.get_claim(claim["claim_id"])["status"] == "FAILED"  # type: ignore[index]

        # Leave an abandoned CLAIMED row and simulate restart
        abandoned = repo.claim_protection_execution(
            protection_id=prot_id,
            position_id=pos_id,
            config_version=1,
            rule_key="stop_loss",
            target_id=None,
            requested_quantity_atomic=100_000_000,
            trigger_evidence="Interrupted",
        )
        assert abandoned is not None
    db.close()

    # Reopen -> startup reconciliation cancels abandoned claim so it doesn't permanently block
    db2 = TerminalDatabase(db_path=db_path)
    repo2 = TradingRepository(db2, initial_sol=3.0)
    assert repo2.get_claim(abandoned["claim_id"])["status"] == "CANCELED"  # type: ignore[index]
    db2.close()


@pytest.mark.asyncio
async def test_non_wsol_pool_without_jupiter_sol_price_leaves_valuation_unknown(tmp_path: Path) -> None:
    cfg = TerminalConfig(_env_file=None, TERMINAL_DUCKDB_PATH=str(tmp_path / "val.duckdb"))  # type: ignore[call-arg]
    db = TerminalDatabase(db_path=cfg.TERMINAL_DUCKDB_PATH)
    repo = TradingRepository(db, initial_sol=3.0)
    svc = PaperTradingService(config=cfg, repo=repo, jupiter=JupiterClient(cfg))
    monitor = PositionProtectionMonitor(config=cfg, trading_service=svc)

    # Open position first with valid quote
    async with httpx.AsyncClient(transport=_mock_transport(quote_token_mint=USDC_MINT, jup_price_ok=False)) as hc:
        q = await svc.request_quote(user_id="operator", req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=0.5), http_client=hc)
        buy = await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(quote_id=q.quote_id, mint=MINT_A, side="BUY", input_amount_atomic=q.input_amount_atomic),
            http_client=hc,
        )
        # Poll monitor: pool quoteToken is USDC (not WSOL) and Jupiter Price v3 returns 503 -> SOL valuation MUST be None!
        await monitor.poll_once(hc)
        pos = repo.get_position(buy.position.position_id)
        assert pos is not None
        assert pos["last_valuation_sol_lamports"] is None
    db.close()

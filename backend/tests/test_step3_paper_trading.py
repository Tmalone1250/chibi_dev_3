"""Comprehensive Step 3 tests: Step 2 corrections, manual paper trading, portfolio accounting,
position protection rules, concurrency/cancellation races, price alerts, presets, and auth boundaries.
"""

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
from chibi.clients.jupiter import JupiterClient
from chibi.config import TerminalConfig
from chibi.discovery.outcomes import MAX_ACTIVE_OUTCOMES, RecommendationOutcomeTracker
from chibi.discovery.ranking import rank_candidate
from chibi.discovery.safety import SafetyIntelligence, is_valid_rugcheck_schema
from chibi.domain.models import CandidateToken
from chibi.storage.database import TerminalDatabase
from chibi.trading.models import (
    LAMPORTS_PER_SOL,
    BreakEvenConfig,
    PaperQuoteRequest,
    PaperTradeConfirmRequest,
    ProtectionConfig,
    StopLossConfig,
    TakeProfitTargetConfig,
    TrailingStopLossConfig,
    TrailingTakeProfitConfig,
)
from chibi.trading.protection import evaluate_price_alerts, evaluate_protection_plan
from chibi.trading.repo import TradingRepository
from chibi.trading.service import PaperTradingService, TradingError

MINT_A = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
POOL_A = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
POOL_OTHER = "EP2ib6dYdEeqD8MfE2ezHCxX3kP3K2eLKbdJH3cqaNme"


def _mock_jupiter_transport(
    *,
    buy_out_tokens: int = 100_000_000,  # 100 tokens (6 decimals)
    sell_out_lamports: int = 500_000_000,  # 0.5 SOL
    quote_status: int = 200,
    price_impact: float = 0.4,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/ultra/v1/order" in url:
            if quote_status != 200:
                return httpx.Response(quote_status, json={"error": "unavailable"})
            in_mint = request.url.params.get("inputMint", "")
            out_amt = buy_out_tokens if in_mint.startswith("So11111111111") else sell_out_lamports
            return httpx.Response(
                200,
                json={"outAmount": str(out_amt), "priceImpactPct": str(price_impact)},
            )
        if "/price/v3" in url:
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
                        "priceUsd": "0.75",
                        "priceNative": "0.005",
                        "liquidity": {"usd": 50000.0},
                        "txns": {"m5": {"buys": 10, "sells": 5}},
                    }
                ],
            )
        return httpx.Response(404, json={})

    return httpx.MockTransport(handler)


# --- 1. Bounded Step 2 Corrections ---


def test_birdeye_cu_budget_persists_across_restarts(tmp_path: Path) -> None:
    db_path = tmp_path / "budget.duckdb"
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        TERMINAL_DUCKDB_PATH=str(db_path),
        BIRDEYE_API_KEY="test-key",
        BIRDEYE_MONTHLY_CU_BUDGET=2_500_000,
    )
    db1 = TerminalDatabase(db_path=db_path)
    be1 = BirdeyeClient(cfg, budget_store=db1)
    be1._record_cu("ohlcv_v3")  # 25 CU
    be1._record_cu("new_listing")  # 25 CU
    snap1 = be1.get_telemetry_snapshot()
    assert snap1["local_estimated_cu_month"] == 50
    assert snap1["local_estimated_cu_day"] == 50
    assert snap1["usage_source"] == "local_estimate"
    db1.close()

    # Restart with fresh DB & client instances
    db2 = TerminalDatabase(db_path=db_path)
    be2 = BirdeyeClient(cfg, budget_store=db2)
    snap2 = be2.get_telemetry_snapshot()
    assert snap2["local_estimated_cu_month"] == 50
    assert snap2["local_estimated_cu_day"] == 50
    db2.close()


@pytest.mark.asyncio
async def test_pool_pinned_recommendation_outcomes_never_substitute_other_pool(tmp_path: Path) -> None:
    db = TerminalDatabase(db_path=tmp_path / "pinned_out.duckdb")
    cfg = TerminalConfig(_env_file=None)  # type: ignore[call-arg]
    tracker = RecommendationOutcomeTracker(db)
    t0 = 1_700_000_000.0
    oid, status = tracker.record_recommendation(
        recommendation_id="rec-pin",
        mint=MINT_A,
        symbol="BONK",
        pair_address=POOL_A,
        baseline_price_usd=1.0,
        now_ts=t0,
    )
    assert oid is not None and status == "ENROLLED"

    # Deduplicated within 15m window
    oid2, status2 = tracker.record_recommendation(
        recommendation_id="rec-pin-2",
        mint=MINT_A,
        symbol="BONK",
        pair_address=POOL_A,
        baseline_price_usd=1.0,
        now_ts=t0 + 10.0,
    )
    assert oid2 is None and status2 == "DEDUPLICATED"

    # DexScreener returns ONLY POOL_OTHER (not POOL_A) -> must NOT substitute!
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "chainId": "solana",
                    "pairAddress": POOL_OTHER,
                    "baseToken": {"address": MINT_A, "symbol": "BONK"},
                    "priceUsd": "9.99",
                    "liquidity": {"usd": 90000.0},
                    "txns": {"m5": {"buys": 5, "sells": 5}},
                }
            ],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        await tracker.poll_once(cfg, hc, now_ts=t0 + 75.0)

    row = db.list_outcomes(mint=MINT_A)[0]
    assert row["status_1m"] == "PENDING"
    assert row["return_1m_pct"] is None
    db.close()


@pytest.mark.asyncio
async def test_strict_safety_schema_validation_and_unknown_freshness() -> None:
    assert is_valid_rugcheck_schema({"unknownKey": 1}) is False
    assert is_valid_rugcheck_schema({"risks": "not-a-list"}) is False
    assert is_valid_rugcheck_schema({"rugged": False, "risks": []}) is True

    cfg = TerminalConfig(_env_file=None)  # type: ignore[call-arg]
    jup = JupiterClient(cfg)
    safety = SafetyIntelligence(cfg, jup)

    # Malformed RugCheck + missing Shield -> must NOT be VERIFIED_CLEAR
    def handler(req: httpx.Request) -> httpx.Response:
        if "rugcheck" in str(req.url):
            return httpx.Response(200, json={"risks": "malformed-string"})
        return httpx.Response(200, json={"warnings": {MINT_A: "not-a-list"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        rep = await safety.evaluate(hc, MINT_A)
        assert rep.status == "UNKNOWN"
        assert rep.passed is False

    # Missing observed_at -> freshness_status must be UNKNOWN, not FRESH
    cand = CandidateToken(mint=MINT_A, symbol="BONK", observed_at="")
    ranked = rank_candidate(cand)
    assert ranked.freshness_status == "UNKNOWN"
    assert "observation_freshness_unknown" in ranked.missing_data


# --- 2. Manual Paper Trading, Quote Integrity & Lifecycle Accounting ---


@pytest.mark.asyncio
async def test_manual_paper_buy_partial_sell_full_close_and_restart_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "paper_life.duckdb"
    cfg = TerminalConfig(_env_file=None, TERMINAL_DUCKDB_PATH=str(db_path), PAPER_INITIAL_SOL=3.0)  # type: ignore[call-arg]
    db = TerminalDatabase(db_path=db_path)
    repo = TradingRepository(db, initial_sol=cfg.PAPER_INITIAL_SOL)
    jup = JupiterClient(cfg)
    svc = PaperTradingService(config=cfg, repo=repo, jupiter=jup)

    async with httpx.AsyncClient(transport=_mock_jupiter_transport(buy_out_tokens=100_000_000, sell_out_lamports=600_000_000)) as hc:
        # 1. Request BUY quote for 1.0 SOL -> 100 tokens
        q_buy = await svc.request_quote(
            user_id="operator",
            req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=1.0),
            http_client=hc,
        )
        assert q_buy.expected_output_atomic == 100_000_000

        # 2. Confirm BUY with explicit confirmation
        buy_res = await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(
                quote_id=q_buy.quote_id,
                mint=MINT_A,
                side="BUY",
                input_amount_atomic=q_buy.input_amount_atomic,
            ),
            http_client=hc,
        )
        assert buy_res.account.sol_balance_lamports == 3_000_000_000 - 1_000_000_000 - 5_000
        assert buy_res.position.remaining_token_amount == 100_000_000

        # Duplicate confirmation rejected (409)
        with pytest.raises(TradingError) as dup_exc:
            await svc.confirm_manual_trade(
                user_id="operator",
                req=PaperTradeConfirmRequest(
                    quote_id=q_buy.quote_id,
                    mint=MINT_A,
                    side="BUY",
                    input_amount_atomic=q_buy.input_amount_atomic,
                ),
                http_client=hc,
            )
        assert dup_exc.value.status_code == 409

        # 3. Partial SELL 50% (50 tokens -> 0.6 SOL => +0.1 SOL - fee realized PnL)
        q_sell1 = await svc.request_quote(
            user_id="operator",
            req=PaperQuoteRequest(side="SELL", mint=MINT_A, position_id=buy_res.position.position_id, sell_pct=50.0),
            http_client=hc,
        )
        assert q_sell1.input_amount_atomic == 50_000_000
        sell1 = await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(
                quote_id=q_sell1.quote_id,
                mint=MINT_A,
                side="SELL",
                input_amount_atomic=q_sell1.input_amount_atomic,
                position_id=buy_res.position.position_id,
            ),
            http_client=hc,
        )
        assert sell1.position.status == "OPEN"
        assert sell1.position.remaining_token_amount == 50_000_000
        # Entry cost includes 5,000 lamport simulated entry fee -> 1,000,005,000 / 2 = 500,002,500
        assert sell1.position.remaining_cost_lamports == 500_002_500
        assert sell1.trade.realized_pnl_lamports == (600_000_000 - 5_000) - 500_002_500

        # 4. Full close remaining 100%
        q_sell2 = await svc.request_quote(
            user_id="operator",
            req=PaperQuoteRequest(side="SELL", mint=MINT_A, position_id=buy_res.position.position_id, sell_pct=100.0),
            http_client=hc,
        )
        sell2 = await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(
                quote_id=q_sell2.quote_id,
                mint=MINT_A,
                side="SELL",
                input_amount_atomic=q_sell2.input_amount_atomic,
                position_id=buy_res.position.position_id,
            ),
            http_client=hc,
        )
        assert sell2.position.status == "CLOSED"
        assert sell2.position.remaining_token_amount == 0
        final_bal = sell2.account.sol_balance_lamports
    db.close()

    # 5. Restart must NOT reset existing paper balance
    db_reopened = TerminalDatabase(db_path=db_path)
    repo_reopened = TradingRepository(db_reopened, initial_sol=3.0)
    assert repo_reopened.get_account()["sol_balance_lamports"] == final_bal
    db_reopened.close()


@pytest.mark.asyncio
async def test_quote_rejections_insufficient_expired_mismatched_and_missing_quote(tmp_path: Path) -> None:
    cfg = TerminalConfig(_env_file=None, TERMINAL_DUCKDB_PATH=str(tmp_path / "rej.duckdb"), PAPER_INITIAL_SOL=1.0)  # type: ignore[call-arg]
    db = TerminalDatabase(db_path=cfg.TERMINAL_DUCKDB_PATH)
    repo = TradingRepository(db, initial_sol=1.0)
    svc = PaperTradingService(config=cfg, repo=repo, jupiter=JupiterClient(cfg))

    # Insufficient SOL balance
    async with httpx.AsyncClient(transport=_mock_jupiter_transport()) as hc:
        with pytest.raises(TradingError) as bal_err:
            await svc.request_quote(
                user_id="operator",
                req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=2.5),
                http_client=hc,
            )
        assert bal_err.value.code == "INSUFFICIENT_BALANCE"

        # Mismatched quote confirmation rejected
        q = await svc.request_quote(
            user_id="operator",
            req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=0.5),
            http_client=hc,
        )
        with pytest.raises(TradingError) as mis_err:
            await svc.confirm_manual_trade(
                user_id="operator",
                req=PaperTradeConfirmRequest(
                    quote_id=q.quote_id,
                    mint=MINT_A,
                    side="BUY",
                    input_amount_atomic=q.input_amount_atomic + 1,
                ),
                http_client=hc,
            )
        assert mis_err.value.code == "QUOTE_AMOUNT_MISMATCH"

        # Expired quote rejected
        past = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
        db._conn.execute("UPDATE paper_quotes SET expires_at = ? WHERE quote_id = ?", [past, q.quote_id])
        with pytest.raises(TradingError) as exp_err:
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
        assert exp_err.value.code == "QUOTE_EXPIRED"

    # Missing/unavailable Jupiter quote must NOT fabricate a paper trade
    async with httpx.AsyncClient(transport=_mock_jupiter_transport(quote_status=503)) as hc_fail:
        with pytest.raises(TradingError) as q_err:
            await svc.request_quote(
                user_id="operator",
                req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=0.2),
                http_client=hc_fail,
            )
        assert q_err.value.code == "QUOTE_UNAVAILABLE"
    assert repo.list_trades() == []
    db.close()


# --- 3. Deterministic Position Protection, Races, Alerts, and Presets ---


@pytest.mark.asyncio
async def test_protection_rules_sl_be_tsl_ttp_multi_tp_and_stale_rejection(tmp_path: Path) -> None:
    cfg = TerminalConfig(_env_file=None, TERMINAL_DUCKDB_PATH=str(tmp_path / "prot.duckdb"))  # type: ignore[call-arg]
    db = TerminalDatabase(db_path=cfg.TERMINAL_DUCKDB_PATH)
    repo = TradingRepository(db, initial_sol=3.0)
    svc = PaperTradingService(config=cfg, repo=repo, jupiter=JupiterClient(cfg))

    async with httpx.AsyncClient(transport=_mock_jupiter_transport(buy_out_tokens=100_000_000, sell_out_lamports=500_000_000)) as hc:
        q = await svc.request_quote(
            user_id="operator",
            req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=1.0),
            http_client=hc,
        )
        buy = await svc.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(quote_id=q.quote_id, mint=MINT_A, side="BUY", input_amount_atomic=q.input_amount_atomic),
            http_client=hc,
        )
        pos = repo.get_position(buy.position.position_id)
        assert pos is not None

        # Configure SL (-10%), BE (arm +10%, floor +2%), TTP (arm +20%, 10% pullback), TSL (15% pullback), 2 TP targets
        prot_cfg = ProtectionConfig(
            stop_loss=StopLossConfig(enabled=True, pnl_pct=10.0),
            breakeven=BreakEvenConfig(enabled=True, activation_pnl_pct=10.0, protected_net_return_pct=2.0),
            trailing_take_profit=TrailingTakeProfitConfig(enabled=True, activation_pnl_pct=20.0, pullback_from_peak_price_pct=10.0),
            trailing_stop_loss=TrailingStopLossConfig(enabled=True, pullback_from_peak_price_pct=15.0),
            take_profit_targets=[
                TakeProfitTargetConfig(target_id="tp-1", enabled=True, trigger_mode="PNL_PCT", trigger_value=25.0, sell_pct=50.0, quantity_basis="ORIGINAL"),
                TakeProfitTargetConfig(target_id="tp-2", enabled=True, trigger_mode="PNL_PCT", trigger_value=50.0, sell_pct=100.0, quantity_basis="REMAINING"),
            ],
        )
        plan = repo.upsert_protection(position=pos, config=prot_cfg, authorized_by="operator")

        # Stale & replay market data must NEVER trigger
        assert (
            evaluate_protection_plan(
                repo=repo,
                pos=pos,
                plan=plan,
                current_price_usd=0.10,
                current_value_lamports=500_000_000,
                current_liquidity_usd=50_000.0,
                observation_age_seconds=999.0,
                price_source="dexscreener_pinned_pair",
                config=cfg,
            )
            is None
        )
        assert (
            evaluate_protection_plan(
                repo=repo,
                pos=pos,
                plan=plan,
                current_price_usd=0.10,
                current_value_lamports=500_000_000,
                current_liquidity_usd=50_000.0,
                observation_age_seconds=1.0,
                price_source="dexscreener_pinned_pair",
                config=cfg,
                is_historical_replay=True,
            )
            is None
        )

        # +26% net PnL: arms BE, arms TTP (peak $1.00), and triggers TP1 (50% of ORIGINAL = 50M tokens)
        plan = repo.get_protection(plan["protection_id"])
        assert plan is not None
        trig_tp1 = evaluate_protection_plan(
            repo=repo,
            pos=pos,
            plan=plan,
            current_price_usd=1.00,
            current_value_lamports=1_265_000_000,
            current_liquidity_usd=50_000.0,
            observation_age_seconds=2.0,
            price_source="dexscreener_pinned_pair",
            config=cfg,
        )
        assert trig_tp1 is not None
        assert trig_tp1.rule_key == "take_profit_target" and trig_tp1.target_id == "tp-1"
        assert trig_tp1.sell_quantity_atomic == 50_000_000

        # Claim & execute TP1
        claim = repo.claim_protection_execution(
            protection_id=trig_tp1.protection_id,
            position_id=trig_tp1.position_id,
            config_version=trig_tp1.config_version,
            rule_key=trig_tp1.rule_key,
            target_id=trig_tp1.target_id,
            requested_quantity_atomic=trig_tp1.sell_quantity_atomic,
        )
        assert claim is not None
        # Duplicate claim while inflight is blocked!
        assert (
            repo.claim_protection_execution(
                protection_id=trig_tp1.protection_id,
                position_id=trig_tp1.position_id,
                config_version=trig_tp1.config_version,
                rule_key=trig_tp1.rule_key,
                target_id=trig_tp1.target_id,
                requested_quantity_atomic=trig_tp1.sell_quantity_atomic,
            )
            is None
        )

        trade_tp1 = await svc.execute_claimed_protection_sell(claim_id=claim["claim_id"], http_client=hc, current_price_usd=1.00)
        assert trade_tp1 is not None
        assert trade_tp1.execution_authority == "USER_PROTECTION"
        assert trade_tp1.protection_target_id == "tp-1"

        # Already-filled TP1 must NOT re-trigger; pullback to $0.88 (-12% from $1.00 peak) triggers TTP!
        pos2 = repo.get_position(pos["position_id"])
        plan2 = repo.get_protection(plan["protection_id"])
        assert pos2 is not None and plan2 is not None
        trig_ttp = evaluate_protection_plan(
            repo=repo,
            pos=pos2,
            plan=plan2,
            current_price_usd=0.88,
            current_value_lamports=700_000_000,
            current_liquidity_usd=50_000.0,
            observation_age_seconds=2.0,
            price_source="dexscreener_pinned_pair",
            config=cfg,
        )
        assert trig_ttp is not None
        assert trig_ttp.rule_key == "trailing_take_profit"
        assert trig_ttp.sell_quantity_atomic == 50_000_000
    db.close()


@pytest.mark.asyncio
async def test_cancellation_race_and_non_executing_alerts_and_auth_boundaries(tmp_path: Path) -> None:
    cfg = TerminalConfig(
        _env_file=None,  # type: ignore[call-arg]
        TERMINAL_API_KEY="svc-key",
        TERMINAL_OPERATOR_TOKEN="op-secret",
        TERMINAL_DUCKDB_PATH=str(tmp_path / "race.duckdb"),
    )
    app = create_app(config=cfg, enable_background_workers=False)

    # 1. Unauthenticated trading request rejected (even with service Bearer key!)
    with TestClient(app) as client:
        r_no_op = client.get("/api/v1/paper/portfolio", headers={"Authorization": "Bearer svc-key"})
        assert r_no_op.status_code == 401
        r_ok = client.get(
            "/api/v1/paper/portfolio",
            headers={"Authorization": "Bearer svc-key", "X-Terminal-User-Token": "op-secret"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["account"]["sol_balance"] == 3.0

        # Presets exist and carry explicit non-authorization disclaimer
        presets = client.get(
            "/api/v1/paper/presets",
            headers={"Authorization": "Bearer svc-key", "X-Terminal-User-Token": "op-secret"},
        ).json()
        assert len(presets) >= 2
        assert "never authorize" in presets[0]["authorization_disclaimer"].lower()

        # Non-executing price alert triggers without creating any trades
        alrt = client.post(
            "/api/v1/paper/alerts",
            headers={"Authorization": "Bearer svc-key", "X-Terminal-User-Token": "op-secret"},
            json={"mint": MINT_A, "symbol": "BONK", "direction": "ABOVE", "target_price_usd": 0.5},
        ).json()
        triggered = evaluate_price_alerts(repo=app.state.trading_repo, prices_by_mint={MINT_A: 0.75})
        assert len(triggered) == 1
        assert app.state.trading_repo.list_trades() == []

    # 2. Cancellation race: claim created -> user cancels plan before settlement -> executor aborts cleanly
    db2 = TerminalDatabase(db_path=tmp_path / "race2.duckdb")
    repo2 = TradingRepository(db2, initial_sol=3.0)
    svc2 = PaperTradingService(config=cfg, repo=repo2, jupiter=JupiterClient(cfg))
    async with httpx.AsyncClient(transport=_mock_jupiter_transport()) as hc:
        q = await svc2.request_quote(user_id="operator", req=PaperQuoteRequest(side="BUY", mint=MINT_A, sol_amount=0.5), http_client=hc)
        buy = await svc2.confirm_manual_trade(
            user_id="operator",
            req=PaperTradeConfirmRequest(quote_id=q.quote_id, mint=MINT_A, side="BUY", input_amount_atomic=q.input_amount_atomic),
            http_client=hc,
        )
        pos = repo2.get_position(buy.position.position_id)
        assert pos is not None
        plan = repo2.upsert_protection(
            position=pos,
            config=ProtectionConfig(stop_loss=StopLossConfig(enabled=True, pnl_pct=5.0)),
            authorized_by="operator",
        )
        claim = repo2.claim_protection_execution(
            protection_id=plan["protection_id"],
            position_id=pos["position_id"],
            config_version=plan["config_version"],
            rule_key="stop_loss",
            target_id=None,
            requested_quantity_atomic=pos["remaining_token_amount"],
        )
        assert claim is not None
        # User cancels protection plan before executor runs
        repo2.set_protection_status(plan["protection_id"], "CANCELED", bump_version=True)
        res = await svc2.execute_claimed_protection_sell(claim_id=claim["claim_id"], http_client=hc)
        assert res is None
        assert repo2.get_position(pos["position_id"])["status"] == "OPEN"
    db2.close()

"""Manual paper trading service with strict execution authority, quote binding, and atomic settlement.

Execution authorities permitted by architecture:
1. Explicit authenticated manual user trade confirmations (`confirm_manual_trade`).
2. Deterministic execution of persisted, explicitly user-authorized protective SELL claims
   (`execute_claimed_protection_sell`).

Zero background BUY paths, zero autonomous strategies, zero wallet signing, zero live submission.
"""

from __future__ import annotations

import logging
import math
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from chibi.clients.dexscreener import fetch_dexscreener_pairs_batched, select_best_solana_pair
from chibi.clients.jupiter import JupiterClient
from chibi.config import TerminalConfig
from chibi.discovery.provider_health import ProviderHealthTracker
from chibi.domain.pool_identity import WSOL_MINT, is_valid_pool_address, is_valid_pubkey, resolve_pool_identity_status
from chibi.trading.models import (
    LAMPORTS_PER_SOL,
    PaperAccountSummary,
    PaperPositionRecord,
    PaperQuoteRequest,
    PaperQuoteResponse,
    PaperTradeConfirmRequest,
    PaperTradeConfirmResponse,
    PaperTradeRecord,
    PortfolioResponse,
    ProtectionConfig,
    ProtectionPlanRecord,
)
from chibi.trading.repo import DEFAULT_ACCOUNT_ID, TradingRepository

logger = logging.getLogger("chibi.trading.service")


class TradingError(Exception):
    """Domain error mapped cleanly to HTTP status codes in API routes."""

    def __init__(self, detail: str, *, status_code: int = 400, code: str = "TRADING_ERROR") -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.code = code


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(val: str) -> datetime:
    dt = datetime.fromisoformat(val)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _extract_quote_out_amount(payload: dict[str, Any]) -> int:
    raw = payload.get("outAmount") or payload.get("outputAmount") or 0
    try:
        return int(str(raw))
    except (TypeError, ValueError):
        return 0


def _extract_price_impact_pct(payload: dict[str, Any]) -> Optional[float]:
    raw = payload.get("priceImpactPct")
    if raw is None:
        raw = payload.get("priceImpact")
    if raw is None:
        return None
    try:
        v = float(raw)
        if not math.isfinite(v):
            return None
        return round(abs(v), 4)
    except (TypeError, ValueError):
        return None


class PaperTradingService:
    """Paper-only trade quoting, explicit confirmation, atomic settlement, and portfolio accounting."""

    def __init__(
        self,
        *,
        config: TerminalConfig,
        repo: TradingRepository,
        jupiter: JupiterClient,
        health_tracker: Optional[ProviderHealthTracker] = None,
    ) -> None:
        self._config = config
        self._repo = repo
        self._jupiter = jupiter
        self._health = health_tracker
        self._post_settle_hook: Optional[Any] = None

    @property
    def repo(self) -> TradingRepository:
        return self._repo

    # --- Formatting helpers ---

    def format_position(self, row: dict[str, Any]) -> PaperPositionRecord:
        dec = int(row.get("token_decimals") or 6)
        scale = 10**dec
        rem_tok = int(row.get("remaining_token_amount") or 0)
        init_cost = int(row.get("initial_cost_lamports") or 0)
        rem_cost = int(row.get("remaining_cost_lamports") or 0)
        fees = int(row.get("accumulated_fees_lamports") or 0)
        fee_status = str(row.get("fee_status") or "KNOWN")
        realized = int(row.get("realized_pnl_lamports") or 0)
        val_lam = row.get("last_valuation_sol_lamports")
        val_px = row.get("last_valuation_price_usd")

        unrealized_lam: Optional[int] = None
        unrealized_sol: Optional[float] = None
        unrealized_pct: Optional[float] = None
        net_lifecycle_pct: Optional[float] = None
        if row.get("status") == "OPEN" and val_lam is not None:
            unrealized_lam = int(val_lam) - rem_cost
            unrealized_sol = round(unrealized_lam / LAMPORTS_PER_SOL, 6)
            if rem_cost > 0:
                unrealized_pct = round((unrealized_lam / rem_cost) * 100.0, 2)
            if init_cost > 0:
                realized_proceeds = int(row.get("realized_proceeds_lamports") or 0)
                est_exit_fee = int(self._config.PAPER_ESTIMATED_NETWORK_FEE_LAMPORTS)
                net_val = realized_proceeds + int(val_lam) - est_exit_fee
                net_lifecycle_pct = round(((net_val - init_cost) / init_cost) * 100.0, 2)

        prot_row = self._repo.get_protection_for_position(str(row["position_id"]))
        prot_model = ProtectionPlanRecord.model_validate(prot_row) if prot_row else None

        return PaperPositionRecord(
            position_id=str(row["position_id"]),
            account_id=str(row["account_id"]),
            mint=str(row["mint"]),
            symbol=str(row.get("symbol") or ""),
            name=str(row.get("name") or ""),
            pair_address=str(row.get("pair_address") or ""),
            dex_id=str(row.get("dex_id") or ""),
            pool_identity_status=str(row.get("pool_identity_status") or "UNKNOWN"),
            token_decimals=dec,
            status=row["status"],
            initial_token_amount=int(row["initial_token_amount"]),
            remaining_token_amount=rem_tok,
            remaining_token_ui=round(rem_tok / scale, 6),
            entry_price_usd=row.get("entry_price_usd"),
            entry_price_sol=row.get("entry_price_sol"),
            initial_cost_lamports=init_cost,
            initial_cost_sol=round(init_cost / LAMPORTS_PER_SOL, 6),
            remaining_cost_lamports=rem_cost,
            remaining_cost_sol=round(rem_cost / LAMPORTS_PER_SOL, 6),
            accumulated_fees_lamports=fees,
            accumulated_fees_sol=round(fees / LAMPORTS_PER_SOL, 6) if fee_status == "KNOWN" else None,
            fee_status=fee_status,  # type: ignore[arg-type]
            realized_pnl_lamports=realized,
            realized_pnl_sol=round(realized / LAMPORTS_PER_SOL, 6),
            realized_proceeds_lamports=int(row.get("realized_proceeds_lamports") or 0),
            current_price_usd=float(val_px) if val_px is not None else None,
            current_value_lamports=int(val_lam) if val_lam is not None else None,
            current_value_sol=round(int(val_lam) / LAMPORTS_PER_SOL, 6) if val_lam is not None else None,
            unrealized_pnl_lamports=unrealized_lam,
            unrealized_pnl_sol=unrealized_sol,
            unrealized_pnl_pct=unrealized_pct,
            net_lifecycle_pnl_pct=net_lifecycle_pct,
            last_valuation_at=row.get("last_valuation_at"),
            opened_at=str(row["opened_at"]),
            closed_at=row.get("closed_at"),
            updated_at=str(row["updated_at"]),
            protection=prot_model,
        )

    def format_trade(self, row: dict[str, Any]) -> PaperTradeRecord:
        dec = int(row.get("token_decimals") or 6)
        sol_lam = int(row.get("sol_amount_lamports") or 0)
        tok_atom = int(row.get("token_amount_atomic") or 0)
        rpnl = row.get("realized_pnl_lamports")
        return PaperTradeRecord(
            trade_id=str(row["trade_id"]),
            account_id=str(row["account_id"]),
            position_id=str(row["position_id"]),
            quote_id=row.get("quote_id"),
            mint=str(row["mint"]),
            symbol=str(row.get("symbol") or ""),
            pair_address=str(row.get("pair_address") or ""),
            side=row["side"],
            execution_authority=row["execution_authority"],
            authorized_by=str(row["authorized_by"]),
            protection_id=row.get("protection_id"),
            protection_config_version=row.get("protection_config_version"),
            protection_rule_key=row.get("protection_rule_key"),
            protection_target_id=row.get("protection_target_id"),
            sol_amount_lamports=sol_lam,
            sol_amount=round(sol_lam / LAMPORTS_PER_SOL, 6),
            token_amount_atomic=tok_atom,
            token_decimals=dec,
            token_amount_ui=round(tok_atom / (10**dec), 6),
            execution_price_usd=row.get("execution_price_usd"),
            fee_lamports=row.get("fee_lamports"),
            fee_known=bool(row.get("fee_known", True)),
            slippage_bps=row.get("slippage_bps"),
            price_impact_pct=row.get("price_impact_pct"),
            realized_pnl_lamports=int(rpnl) if rpnl is not None else None,
            realized_pnl_sol=round(int(rpnl) / LAMPORTS_PER_SOL, 6) if rpnl is not None else None,
            status=row["status"],
            error_detail=row.get("error_detail"),
            created_at=str(row["created_at"]),
        )

    def get_account_summary(self, account_id: str = DEFAULT_ACCOUNT_ID) -> PaperAccountSummary:
        acc = self._repo.get_account(account_id)
        open_rows = self._repo.list_positions(status="OPEN", account_id=account_id, limit=200)
        closed_rows = self._repo.list_positions(status="CLOSED", account_id=account_id, limit=200)
        total_open_cost_lam = sum(int(r["remaining_cost_lamports"]) for r in open_rows)

        valuation_complete = True
        open_val_lam = 0
        for r in open_rows:
            v = r.get("last_valuation_sol_lamports")
            if v is None:
                valuation_complete = False
            else:
                open_val_lam += int(v)

        est_val_sol = round(open_val_lam / LAMPORTS_PER_SOL, 6) if (valuation_complete and open_rows) else (0.0 if not open_rows else None)
        est_unrealized = (
            round((open_val_lam - total_open_cost_lam) / LAMPORTS_PER_SOL, 6)
            if (valuation_complete and open_rows)
            else (0.0 if not open_rows else None)
        )

        return PaperAccountSummary(
            account_id=str(acc["account_id"]),
            initial_sol_lamports=int(acc["initial_sol_lamports"]),
            initial_sol=round(int(acc["initial_sol_lamports"]) / LAMPORTS_PER_SOL, 6),
            sol_balance_lamports=int(acc["sol_balance_lamports"]),
            sol_balance=round(int(acc["sol_balance_lamports"]) / LAMPORTS_PER_SOL, 6),
            realized_pnl_lamports=int(acc["realized_pnl_lamports"]),
            realized_pnl_sol=round(int(acc["realized_pnl_lamports"]) / LAMPORTS_PER_SOL, 6),
            open_positions_count=len(open_rows),
            closed_positions_count=len(closed_rows),
            total_open_cost_sol=round(total_open_cost_lam / LAMPORTS_PER_SOL, 6),
            estimated_open_value_sol=est_val_sol,
            estimated_unrealized_pnl_sol=est_unrealized,
            valuation_complete=valuation_complete,
            created_at=str(acc["created_at"]),
            updated_at=str(acc["updated_at"]),
        )

    def get_portfolio(self, account_id: str = DEFAULT_ACCOUNT_ID) -> PortfolioResponse:
        open_rows = self._repo.list_positions(status="OPEN", account_id=account_id, limit=100)
        closed_rows = self._repo.list_positions(status="CLOSED", account_id=account_id, limit=100)
        return PortfolioResponse(
            account=self.get_account_summary(account_id),
            open_positions=[self.format_position(r) for r in open_rows],
            closed_positions=[self.format_position(r) for r in closed_rows],
        )

    # --- Quote Retrieval (Read-Only Jupiter Quote; Never Fabricates) ---

    async def _resolve_token_metadata(
        self,
        mint: str,
        http_client: httpx.AsyncClient,
        *,
        pair_address: Optional[str] = None,
    ) -> dict[str, Any]:
        obs = self._repo.db.get_token_observation(mint)
        symbol = str(obs.get("symbol") or "") if obs else ""
        name = str(obs.get("name") or "") if obs else ""
        resolved_pair = (pair_address or (str(obs.get("pair_address") or "") if obs else "")).strip()
        dex_id = str(obs.get("dex_id") or "") if obs else ""
        price_usd: Optional[float] = float(obs["price_usd"]) if (obs and float(obs.get("price_usd") or 0) > 0) else None
        decimals = 6

        # Enrich decimals via Jupiter Price v3 when available
        try:
            _prices, dec_map = await self._jupiter.fetch_prices_in_sol(http_client, [mint])
            if mint in dec_map:
                decimals = int(dec_map[mint])
        except Exception:
            pass

        if not symbol or not resolved_pair or price_usd is None:
            try:
                pairs = await fetch_dexscreener_pairs_batched(http_client, self._config, [mint])
                pair = select_best_solana_pair(pairs, mint)
                if pair:
                    base = pair.get("baseToken") or {}
                    symbol = symbol or str(base.get("symbol") or mint[:6])
                    name = name or str(base.get("name") or symbol)
                    resolved_pair = resolved_pair or str(pair.get("pairAddress") or "").strip()
                    dex_id = dex_id or str(pair.get("dexId") or "").strip()
                    px = float(pair.get("priceUsd") or 0.0)
                    if px > 0:
                        price_usd = px
            except Exception:
                pass

        return {
            "symbol": symbol or mint[:6],
            "name": name or symbol or mint[:6],
            "pair_address": resolved_pair,
            "dex_id": dex_id,
            "price_usd": price_usd,
            "token_decimals": decimals,
        }

    async def request_quote(
        self,
        *,
        user_id: str,
        req: PaperQuoteRequest,
        http_client: httpx.AsyncClient,
        account_id: str = DEFAULT_ACCOUNT_ID,
    ) -> PaperQuoteResponse:
        mint = req.mint.strip()
        if not is_valid_pubkey(mint) or mint == WSOL_MINT:
            raise TradingError("Invalid Solana token mint address.", status_code=400, code="INVALID_MINT")

        acc = self._repo.get_account(account_id)
        fee_lam = int(self._config.PAPER_ESTIMATED_NETWORK_FEE_LAMPORTS)
        slippage_bps = int(req.max_slippage_bps or self._config.PAPER_DEFAULT_MAX_SLIPPAGE_BPS)
        max_impact = float(req.max_price_impact_pct or self._config.PAPER_DEFAULT_MAX_PRICE_IMPACT_PCT)

        position: Optional[dict[str, Any]] = None
        if req.side == "BUY":
            if req.sol_amount is None or req.sol_amount <= 0:
                raise TradingError("sol_amount is required for BUY quotes.", status_code=400, code="INVALID_AMOUNT")
            input_amount_atomic = int(round(req.sol_amount * LAMPORTS_PER_SOL))
            if input_amount_atomic <= 0:
                raise TradingError("sol_amount must be positive.", status_code=400, code="INVALID_AMOUNT")
            if (input_amount_atomic + fee_lam) > int(acc["sol_balance_lamports"]):
                raise TradingError(
                    f"Insufficient paper SOL balance (available {int(acc['sol_balance_lamports'])/LAMPORTS_PER_SOL:.6f} SOL).",
                    status_code=400,
                    code="INSUFFICIENT_BALANCE",
                )
            input_mint = WSOL_MINT
            output_mint = mint
            meta = await self._resolve_token_metadata(mint, http_client, pair_address=req.pair_address)
        else:
            position = (
                self._repo.get_position(req.position_id)
                if req.position_id
                else self._repo.get_open_position_by_mint(mint, account_id)
            )
            if not position or position["status"] != "OPEN" or position["mint"] != mint:
                raise TradingError("No open paper position found for this mint.", status_code=404, code="POSITION_NOT_FOUND")
            rem = int(position["remaining_token_amount"])
            if rem <= 0:
                raise TradingError("Position has zero remaining token quantity.", status_code=400, code="INSUFFICIENT_TOKENS")

            if req.token_amount_atomic is not None:
                input_amount_atomic = int(req.token_amount_atomic)
            elif req.sell_pct is not None:
                input_amount_atomic = rem if req.sell_pct >= 100.0 else max(1, int(math.floor(rem * (req.sell_pct / 100.0))))
            else:
                raise TradingError("Specify token_amount_atomic or sell_pct for SELL quotes.", status_code=400, code="INVALID_AMOUNT")

            if input_amount_atomic > rem:
                raise TradingError(
                    f"Requested sell quantity ({input_amount_atomic}) exceeds remaining position ({rem}).",
                    status_code=400,
                    code="INSUFFICIENT_TOKENS",
                )
            input_mint = mint
            output_mint = WSOL_MINT
            meta = await self._resolve_token_metadata(
                mint, http_client, pair_address=req.pair_address or position.get("pair_address")
            )
            meta["token_decimals"] = int(position.get("token_decimals") or meta["token_decimals"])

        # Fetch real read-only Jupiter quote (no fabrication on failure!)
        raw_quote = await self._jupiter.fetch_swap_quote(
            http_client,
            input_mint=input_mint,
            output_mint=output_mint,
            amount_atomic=input_amount_atomic,
        )
        if not raw_quote:
            if self._health:
                self._health.record_error("jupiter", detail="Jupiter quote unavailable")
            raise TradingError(
                "No valid executable quote available from Jupiter. Paper trade cannot be fabricated.",
                status_code=503,
                code="QUOTE_UNAVAILABLE",
            )
        if self._health:
            self._health.record_success("jupiter")

        out_atomic = _extract_quote_out_amount(raw_quote)
        if out_atomic <= 0:
            raise TradingError(
                "Jupiter quote returned zero output amount. Paper trade cannot be fabricated.",
                status_code=503,
                code="INVALID_QUOTE",
            )

        impact_pct = _extract_price_impact_pct(raw_quote)
        if impact_pct is not None and impact_pct > max_impact:
            raise TradingError(
                f"Quote price impact ({impact_pct:.2f}%) exceeds authorized limit ({max_impact:.2f}%).",
                status_code=400,
                code="PRICE_IMPACT_EXCEEDED",
            )

        now = _utc_now()
        expires = now + timedelta(seconds=float(self._config.PAPER_QUOTE_TTL_SECONDS))
        quote_id = f"qt-{uuid.uuid4().hex[:14]}"
        dec = int(meta["token_decimals"])

        saved = self._repo.insert_quote(
            {
                "quote_id": quote_id,
                "account_id": account_id,
                "user_id": user_id,
                "side": req.side,
                "mint": mint,
                "symbol": meta["symbol"],
                "pair_address": meta["pair_address"],
                "position_id": position["position_id"] if position else None,
                "input_mint": input_mint,
                "output_mint": output_mint,
                "input_amount_atomic": input_amount_atomic,
                "expected_output_atomic": out_atomic,
                "token_decimals": dec,
                "price_usd": meta["price_usd"],
                "estimated_fee_lamports": fee_lam,
                "fee_known": True,
                "slippage_bps": slippage_bps,
                "price_impact_pct": impact_pct,
                "quote_source": "jupiter_read_only",
                "quote_payload": raw_quote,
                "status": "PENDING",
                "created_at": now.isoformat(),
                "expires_at": expires.isoformat(),
            }
        )

        sol_amt = (
            input_amount_atomic / LAMPORTS_PER_SOL
            if req.side == "BUY"
            else out_atomic / LAMPORTS_PER_SOL
        )
        tok_ui = (
            out_atomic / (10**dec)
            if req.side == "BUY"
            else input_amount_atomic / (10**dec)
        )
        return PaperQuoteResponse(
            quote_id=saved["quote_id"],
            side=req.side,
            mint=mint,
            symbol=meta["symbol"],
            pair_address=meta["pair_address"],
            position_id=saved["position_id"],
            input_mint=input_mint,
            output_mint=output_mint,
            input_amount_atomic=input_amount_atomic,
            expected_output_atomic=out_atomic,
            token_decimals=dec,
            sol_amount=round(sol_amt, 6),
            token_amount_ui=round(tok_ui, 6),
            price_usd=meta["price_usd"],
            estimated_fee_lamports=fee_lam,
            fee_known=True,
            slippage_bps=slippage_bps,
            price_impact_pct=impact_pct,
            quote_source="jupiter_read_only",
            status="PENDING",
            created_at=saved["created_at"],
            expires_at=saved["expires_at"],
        )

    # --- Execution Authority 1: Explicit Authenticated Manual User Confirmation ---

    async def confirm_manual_trade(
        self,
        *,
        user_id: str,
        req: PaperTradeConfirmRequest,
        http_client: httpx.AsyncClient,
    ) -> PaperTradeConfirmResponse:
        if not user_id or user_id.upper() in ("SYSTEM", "BOT", "AI", "DISCOVERY"):
            raise TradingError("Authenticated user session required.", status_code=401, code="UNAUTHORIZED")

        quote = self._repo.get_quote(req.quote_id)
        if not quote:
            raise TradingError("Quote not found.", status_code=404, code="QUOTE_NOT_FOUND")
        if quote["user_id"] != user_id:
            raise TradingError("Quote does not belong to the authenticated user.", status_code=403, code="QUOTE_OWNER_MISMATCH")
        if quote["status"] == "CONSUMED":
            raise TradingError("Quote has already been confirmed (duplicate confirmation rejected).", status_code=409, code="DUPLICATE_CONFIRMATION")
        if quote["status"] != "PENDING":
            raise TradingError(f"Quote is no longer confirmable (status={quote['status']}).", status_code=409, code="QUOTE_NOT_PENDING")

        now = _utc_now()
        if now > _parse_iso(str(quote["expires_at"])):
            self._repo.mark_quote_status(quote["quote_id"], "EXPIRED")
            raise TradingError("Quote has expired. Request a fresh quote before confirming.", status_code=409, code="QUOTE_EXPIRED")

        # Strict quote binding checks
        if quote["mint"] != req.mint.strip() or quote["side"] != req.side:
            raise TradingError("Confirmation mint or side does not match the authorized quote.", status_code=400, code="QUOTE_MISMATCH")
        if int(quote["input_amount_atomic"]) != int(req.input_amount_atomic):
            raise TradingError("Confirmation amount does not match the authorized quote.", status_code=400, code="QUOTE_AMOUNT_MISMATCH")
        if req.position_id and quote.get("position_id") and req.position_id != quote["position_id"]:
            raise TradingError("Confirmation position_id does not match the authorized quote.", status_code=400, code="QUOTE_POSITION_MISMATCH")

        max_impact = float(req.max_price_impact_pct or self._config.PAPER_DEFAULT_MAX_PRICE_IMPACT_PCT)
        if quote.get("price_impact_pct") is not None and float(quote["price_impact_pct"]) > max_impact:
            raise TradingError("Quote price impact exceeds authorized limit.", status_code=400, code="PRICE_IMPACT_EXCEEDED")

        settled_out = int(quote["expected_output_atomic"])
        settled_impact = quote.get("price_impact_pct")
        if req.verify_live_drift:
            fresh = await self._jupiter.fetch_swap_quote(
                http_client,
                input_mint=quote["input_mint"],
                output_mint=quote["output_mint"],
                amount_atomic=int(quote["input_amount_atomic"]),
            )
            if not fresh:
                raise TradingError("Live quote refresh failed; cannot confirm.", status_code=503, code="QUOTE_UNAVAILABLE")
            fresh_out = _extract_quote_out_amount(fresh)
            if fresh_out <= 0:
                raise TradingError("Refreshed quote returned zero output.", status_code=503, code="INVALID_QUOTE")
            fresh_impact = _extract_price_impact_pct(fresh)
            if fresh_impact is not None and fresh_impact > max_impact:
                self._repo.mark_quote_status(quote["quote_id"], "EXPIRED")
                raise TradingError(
                    f"Refreshed quote price impact ({fresh_impact:.2f}%) exceeds authorized limit ({max_impact:.2f}%).",
                    status_code=400,
                    code="PRICE_IMPACT_EXCEEDED",
                )
            drift_pct = abs(fresh_out - settled_out) / max(settled_out, 1) * 100.0
            if drift_pct > float(self._config.PAPER_MAX_QUOTE_DRIFT_PCT):
                self._repo.mark_quote_status(quote["quote_id"], "EXPIRED")
                raise TradingError(
                    f"Refreshed quote drifted {drift_pct:.2f}% from authorized quote (limit {self._config.PAPER_MAX_QUOTE_DRIFT_PCT:.1f}%). Please re-quote.",
                    status_code=409,
                    code="QUOTE_DRIFT_EXCEEDED",
                )
            settled_out = fresh_out
            settled_impact = fresh_impact

        # Atomic settlement inside a real DuckDB transaction (all-or-nothing commit/rollback)
        now_commit = _utc_now()
        now_iso = now_commit.isoformat()
        with self._repo.db.transaction():
            # Re-verify quote status AND expiration atomically immediately before settlement
            q_live = self._repo.get_quote(quote["quote_id"])
            if not q_live or q_live["status"] != "PENDING":
                raise TradingError("Quote already consumed or expired.", status_code=409, code="DUPLICATE_CONFIRMATION")
            if now_commit > _parse_iso(str(q_live["expires_at"])):
                self._repo.mark_quote_status(str(q_live["quote_id"]), "EXPIRED")
                raise TradingError("Quote expired before settlement commit.", status_code=409, code="QUOTE_EXPIRED")

            trade_row, pos_row = self._settle_locked(
                account_id=str(quote["account_id"]),
                side=str(quote["side"]),
                mint=str(quote["mint"]),
                symbol=str(quote.get("symbol") or quote["mint"][:6]),
                pair_address=str(quote.get("pair_address") or ""),
                position_id=quote.get("position_id"),
                input_amount_atomic=int(quote["input_amount_atomic"]),
                output_amount_atomic=settled_out,
                token_decimals=int(quote.get("token_decimals") or 6),
                price_usd=quote.get("price_usd"),
                fee_lamports=int(quote["estimated_fee_lamports"]) if quote.get("estimated_fee_lamports") is not None else None,
                fee_known=bool(quote.get("fee_known", True)),
                slippage_bps=int(req.max_slippage_bps or quote.get("slippage_bps") or 300),
                price_impact_pct=settled_impact,
                execution_authority="MANUAL_USER",
                authorized_by=user_id,
                quote_id=str(quote["quote_id"]),
                now_iso=now_iso,
            )
            self._repo.mark_quote_status(str(quote["quote_id"]), "CONSUMED", consumed_at=now_iso)

            prot_row: Optional[dict[str, Any]] = None
            if req.side == "BUY" and req.protection_config is not None:
                prot_row = self._repo.upsert_protection(
                    position=pos_row,
                    config=req.protection_config,
                    authorized_by=user_id,
                )
            elif req.side == "SELL":
                prot_row = self._repo.reconcile_protection_after_position_change(
                    str(pos_row["position_id"]),
                    new_remaining_tokens=int(pos_row["remaining_token_amount"]),
                )
            # Note: additional manual BUY without explicit protection_config NEVER expands existing protection scope!
            if self._post_settle_hook is not None:
                self._post_settle_hook(trade_row, pos_row)

        return PaperTradeConfirmResponse(
            trade=self.format_trade(trade_row),
            position=self.format_position(pos_row),
            account=self.get_account_summary(str(quote["account_id"])),
            protection=ProtectionPlanRecord.model_validate(prot_row) if prot_row else None,
        )

    # --- Execution Authority 2: Persisted User-Authorized Protective SELL Claim ---

    async def execute_claimed_protection_sell(
        self,
        *,
        claim_id: str,
        http_client: httpx.AsyncClient,
        current_price_usd: Optional[float] = None,
    ) -> Optional[PaperTradeRecord]:
        """Execute a persisted, atomically claimed user-authorized protective SELL.

        Independently verifies persisted authorization, config_version, lifecycle, and cancellation boundary.
        Never executes a BUY and never fabricates a fill when Jupiter quote is unavailable.
        """
        claim = self._repo.get_claim(claim_id)
        if not claim or claim["status"] != "CLAIMED":
            return None

        plan = self._repo.get_protection(str(claim["protection_id"]))
        pos = self._repo.get_position(str(claim["position_id"]))
        if not plan or not pos:
            self._repo.finalize_claim(claim_id, status="CANCELED", error_detail="Protection or position missing")
            return None

        if str(plan.get("authorized_by") or "").upper() in ("", "SYSTEM", "BOT", "AI", "DISCOVERY"):
            self._repo.finalize_claim(claim_id, status="CANCELED", error_detail="Invalid authorization provenance")
            return None
        if str(plan.get("status")) not in ("ACTIVE", "PARTIALLY_FILLED"):
            self._repo.finalize_claim(claim_id, status="CANCELED", error_detail=f"Plan status is {plan.get('status')}")
            return None
        if int(plan["config_version"]) != int(claim["config_version"]):
            self._repo.finalize_claim(claim_id, status="CANCELED", error_detail="Protection config modified before execution")
            return None
        if pos["status"] != "OPEN" or int(pos["remaining_token_amount"]) <= 0:
            self._repo.finalize_claim(claim_id, status="CANCELED", error_detail="Position already closed")
            return None

        sell_qty = min(
            int(claim["claimed_quantity_atomic"]),
            int(pos["remaining_token_amount"]),
            int(plan.get("remaining_quantity_atomic") or 0),
        )
        if sell_qty <= 0:
            self._repo.finalize_claim(claim_id, status="CANCELED", error_detail="Zero sellable authorized quantity")
            return None

        # Fetch real read-only Jupiter quote for the exact authorized sell_qty (no fabricated fills!)
        raw_quote = await self._jupiter.fetch_swap_quote(
            http_client,
            input_mint=str(pos["mint"]),
            output_mint=WSOL_MINT,
            amount_atomic=sell_qty,
        )
        out_lamports = _extract_quote_out_amount(raw_quote) if raw_quote else 0
        if not raw_quote or out_lamports <= 0:
            self._repo.finalize_claim(claim_id, status="FAILED", error_detail="Jupiter quote unavailable for protective sell")
            return None

        # Enforce user-authorized protective exit execution policy
        plan_cfg = ProtectionConfig.model_validate(plan.get("config") or {})
        impact_pct = _extract_price_impact_pct(raw_quote)
        if impact_pct is not None and impact_pct > float(plan_cfg.max_price_impact_pct):
            self._repo.finalize_claim(
                claim_id,
                status="FAILED",
                error_detail=f"Protective sell quote impact {impact_pct:.2f}% exceeds policy {plan_cfg.max_price_impact_pct:.2f}%",
            )
            return None

        fee_lam = int(self._config.PAPER_ESTIMATED_NETWORK_FEE_LAMPORTS)
        now_iso = _utc_now().isoformat()

        # Cancellation, quantity-change, & version boundary check inside a real DuckDB transaction
        with self._repo.db.transaction():
            live_claim = self._repo.get_claim(claim_id)
            live_plan = self._repo.get_protection(str(claim["protection_id"]))
            live_pos = self._repo.get_position(str(claim["position_id"]))
            if (
                not live_claim
                or live_claim["status"] != "CLAIMED"
                or not live_plan
                or live_plan["status"] not in ("ACTIVE", "PARTIALLY_FILLED")
                or int(live_plan["config_version"]) != int(claim["config_version"])
                or not live_pos
                or live_pos["status"] != "OPEN"
                or int(live_pos["remaining_token_amount"]) <= 0
            ):
                self._repo.finalize_claim(
                    claim_id,
                    status="CANCELED",
                    error_detail="Canceled or superseded before settlement commit",
                )
                return None

            live_rem = int(live_pos["remaining_token_amount"])
            live_auth_rem = int(live_plan.get("remaining_quantity_atomic") or 0)
            if sell_qty > live_rem or sell_qty > live_auth_rem:
                # Never proportionally scale a Jupiter quote; cancel claim so monitor re-quotes actual qty
                self._repo.finalize_claim(
                    claim_id,
                    status="CANCELED",
                    error_detail="Authorized or remaining quantity changed during quote retrieval; re-quote required",
                )
                return None

            actual_qty = sell_qty
            trade_row, updated_pos = self._settle_locked(
                account_id=str(live_pos["account_id"]),
                side="SELL",
                mint=str(live_pos["mint"]),
                symbol=str(live_pos.get("symbol") or ""),
                pair_address=str(live_pos.get("pair_address") or ""),
                position_id=str(live_pos["position_id"]),
                input_amount_atomic=actual_qty,
                output_amount_atomic=out_lamports,
                token_decimals=int(live_pos.get("token_decimals") or 6),
                price_usd=current_price_usd or live_pos.get("last_valuation_price_usd"),
                fee_lamports=fee_lam,
                fee_known=True,
                slippage_bps=int(plan_cfg.max_slippage_bps),
                price_impact_pct=impact_pct,
                execution_authority="USER_PROTECTION",
                authorized_by=str(live_plan["authorized_by"]),
                quote_id=f"pqt-{claim_id}",
                protection_id=str(live_plan["protection_id"]),
                protection_config_version=int(live_plan["config_version"]),
                protection_rule_key=str(claim["rule_key"]),
                protection_target_id=claim.get("target_id"),
                now_iso=now_iso,
            )

            self._repo.finalize_claim(claim_id, status="SETTLED", trade_id=str(trade_row["trade_id"]))

            # Update protection plan runtime state atomically under same config_version
            state = dict(live_plan.get("state") or {})
            rule_key = str(claim["rule_key"])
            target_id = claim.get("target_id")
            if rule_key == "take_profit_target" and target_id:
                tmap = dict(state.get("take_profit_targets") or {})
                tentry = dict(tmap.get(target_id) or {})
                tentry["status"] = "FILLED"
                tentry["filled_tokens"] = actual_qty
                tentry["filled_at"] = now_iso
                tmap[target_id] = tentry
                state["take_profit_targets"] = tmap
            elif rule_key in state and isinstance(state[rule_key], dict):
                rentry = dict(state[rule_key])
                rentry["status"] = "FILLED"
                rentry["triggered_at"] = now_iso
                state[rule_key] = rentry

            new_rem = int(updated_pos["remaining_token_amount"])
            new_auth_rem = max(0, min(new_rem, live_auth_rem - actual_qty))
            new_status = "FILLED" if (new_rem <= 0 or new_auth_rem <= 0) else "PARTIALLY_FILLED"
            self._repo.save_protection_runtime_state(
                protection_id=str(live_plan["protection_id"]),
                expected_config_version=int(live_plan["config_version"]),
                status=new_status,
                remaining_quantity_atomic=new_auth_rem,
                peak_price_usd=live_plan.get("peak_price_usd"),
                peak_net_pnl_pct=live_plan.get("peak_net_pnl_pct"),
                state=state,
                warnings=list(live_plan.get("warnings") or []),
            )
            if self._post_settle_hook is not None:
                self._post_settle_hook(trade_row, updated_pos)

        return self.format_trade(trade_row)

    # --- Internal Atomic Settlement (caller MUST hold self._repo.db._lock) ---

    def _settle_locked(
        self,
        *,
        account_id: str,
        side: str,
        mint: str,
        symbol: str,
        pair_address: str,
        position_id: Optional[str],
        input_amount_atomic: int,
        output_amount_atomic: int,
        token_decimals: int,
        price_usd: Optional[float],
        fee_lamports: Optional[int],
        fee_known: bool,
        slippage_bps: int,
        price_impact_pct: Optional[float],
        execution_authority: str,
        authorized_by: str,
        quote_id: str,
        protection_id: Optional[str] = None,
        protection_config_version: Optional[int] = None,
        protection_rule_key: Optional[str] = None,
        protection_target_id: Optional[str] = None,
        now_iso: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        conn = self._repo.db._conn
        acc = self._repo.get_account(account_id)
        bal = int(acc["sol_balance_lamports"])
        realized_total = int(acc["realized_pnl_lamports"])
        known_fee = int(fee_lamports) if (fee_known and fee_lamports is not None) else 0
        trade_id = f"trd-{uuid.uuid4().hex[:14]}"

        if side == "BUY":
            sol_spent = int(input_amount_atomic)
            tok_received = int(output_amount_atomic)
            # Cost basis includes known entry fee so closed realized PnL reconciles 1:1 with balance change
            total_debit = sol_spent + known_fee
            if total_debit > bal:
                raise TradingError("Insufficient paper SOL balance at settlement.", status_code=400, code="INSUFFICIENT_BALANCE")

            new_bal = bal - total_debit
            conn.execute(
                "UPDATE paper_accounts SET sol_balance_lamports = ?, updated_at = ? WHERE account_id = ?",
                [new_bal, now_iso, account_id],
            )

            existing = self._repo.get_open_position_by_mint(mint, account_id)
            scale = 10**token_decimals
            entry_price_sol = (sol_spent / LAMPORTS_PER_SOL) / max(tok_received / scale, 1e-12)
            obs = self._repo.db.get_token_observation(mint)
            name = str(obs.get("name") or symbol) if obs else symbol
            dex_id = str(obs.get("dex_id") or "") if obs else ""
            pool_status = resolve_pool_identity_status(pair_address, mint)

            if existing:
                pid = str(existing["position_id"])
                new_init_tok = int(existing["initial_token_amount"]) + tok_received
                new_rem_tok = int(existing["remaining_token_amount"]) + tok_received
                new_init_cost = int(existing["initial_cost_lamports"]) + total_debit
                new_rem_cost = int(existing["remaining_cost_lamports"]) + total_debit
                new_fees = int(existing["accumulated_fees_lamports"]) + known_fee
                new_fee_status = "KNOWN" if (existing["fee_status"] == "KNOWN" and fee_known) else "UNKNOWN"
                avg_sol = (new_rem_cost / LAMPORTS_PER_SOL) / max(new_rem_tok / scale, 1e-12)
                conn.execute(
                    """
                    UPDATE paper_positions
                    SET initial_token_amount = ?,
                        remaining_token_amount = ?,
                        initial_cost_lamports = ?,
                        remaining_cost_lamports = ?,
                        accumulated_fees_lamports = ?,
                        fee_status = ?,
                        entry_price_sol = ?,
                        entry_price_usd = COALESCE(?, entry_price_usd),
                        last_valuation_price_usd = COALESCE(?, last_valuation_price_usd),
                        last_valuation_sol_lamports = ?,
                        last_valuation_at = ?,
                        updated_at = ?
                    WHERE position_id = ?
                    """,
                    [
                        new_init_tok,
                        new_rem_tok,
                        new_init_cost,
                        new_rem_cost,
                        new_fees,
                        new_fee_status,
                        avg_sol,
                        price_usd,
                        price_usd,
                        new_rem_cost,
                        now_iso,
                        now_iso,
                        pid,
                    ],
                )
            else:
                pid = f"pos-{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO paper_positions (
                        position_id, account_id, mint, symbol, name, pair_address, dex_id, pool_identity_status,
                        token_decimals, status, initial_token_amount, remaining_token_amount,
                        entry_price_usd, entry_price_sol, initial_cost_lamports, remaining_cost_lamports,
                        accumulated_fees_lamports, fee_status, realized_pnl_lamports, realized_proceeds_lamports,
                        last_valuation_price_usd, last_valuation_sol_lamports, last_valuation_at,
                        opened_at, closed_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, NULL, ?)
                    """,
                    [
                        pid,
                        account_id,
                        mint,
                        symbol,
                        name,
                        pair_address,
                        dex_id,
                        pool_status,
                        token_decimals,
                        tok_received,
                        tok_received,
                        price_usd,
                        entry_price_sol,
                        total_debit,
                        total_debit,
                        known_fee,
                        "KNOWN" if fee_known else "UNKNOWN",
                        price_usd,
                        sol_spent,
                        now_iso,
                        now_iso,
                        now_iso,
                    ],
                )

            conn.execute(
                """
                INSERT INTO paper_trades (
                    trade_id, account_id, position_id, quote_id, mint, symbol, pair_address, side,
                    execution_authority, authorized_by, protection_id, protection_config_version,
                    protection_rule_key, protection_target_id, sol_amount_lamports, token_amount_atomic,
                    token_decimals, execution_price_usd, fee_lamports, fee_known, slippage_bps,
                    price_impact_pct, realized_pnl_lamports, status, error_detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'BUY', ?, ?, NULL, NULL, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'SETTLED', NULL, ?)
                """,
                [
                    trade_id,
                    account_id,
                    pid,
                    quote_id,
                    mint,
                    symbol,
                    pair_address,
                    execution_authority,
                    authorized_by,
                    sol_spent,
                    tok_received,
                    token_decimals,
                    price_usd,
                    fee_lamports,
                    fee_known,
                    slippage_bps,
                    price_impact_pct,
                    now_iso,
                ],
            )
            pos_row = self._repo.get_position(pid)
            assert pos_row is not None
        else:
            pos = (
                self._repo.get_position(position_id)
                if position_id
                else self._repo.get_open_position_by_mint(mint, account_id)
            )
            if not pos or pos["status"] != "OPEN":
                raise TradingError("Open position not found at settlement.", status_code=404, code="POSITION_NOT_FOUND")
            rem_tok = int(pos["remaining_token_amount"])
            sell_tok = int(input_amount_atomic)
            if sell_tok <= 0 or sell_tok > rem_tok:
                raise TradingError("Sell quantity exceeds remaining token balance.", status_code=400, code="INSUFFICIENT_TOKENS")

            gross_sol = int(output_amount_atomic)
            net_sol = max(0, gross_sol - known_fee)
            rem_cost = int(pos["remaining_cost_lamports"])
            if sell_tok == rem_tok:
                sold_cost = rem_cost
                new_rem_tok = 0
                new_rem_cost = 0
                new_status = "CLOSED"
                closed_at = now_iso
                new_val_lam = 0
            else:
                sold_cost = int(round(rem_cost * (sell_tok / rem_tok)))
                new_rem_tok = rem_tok - sell_tok
                new_rem_cost = max(0, rem_cost - sold_cost)
                new_status = "OPEN"
                closed_at = None
                # Proportional valuation update until next market poll
                prev_val = pos.get("last_valuation_sol_lamports")
                new_val_lam = int(round(int(prev_val) * (new_rem_tok / rem_tok))) if prev_val is not None else None

            trade_realized = net_sol - sold_cost
            new_pos_realized = int(pos["realized_pnl_lamports"]) + trade_realized
            new_proceeds = int(pos["realized_proceeds_lamports"]) + net_sol
            new_fees = int(pos["accumulated_fees_lamports"]) + known_fee
            new_fee_status = "KNOWN" if (pos["fee_status"] == "KNOWN" and fee_known) else "UNKNOWN"
            new_bal = bal + net_sol
            new_acc_realized = realized_total + trade_realized

            conn.execute(
                """
                UPDATE paper_accounts
                SET sol_balance_lamports = ?, realized_pnl_lamports = ?, updated_at = ?
                WHERE account_id = ?
                """,
                [new_bal, new_acc_realized, now_iso, account_id],
            )
            conn.execute(
                """
                UPDATE paper_positions
                SET status = ?,
                    remaining_token_amount = ?,
                    remaining_cost_lamports = ?,
                    accumulated_fees_lamports = ?,
                    fee_status = ?,
                    realized_pnl_lamports = ?,
                    realized_proceeds_lamports = ?,
                    last_valuation_price_usd = COALESCE(?, last_valuation_price_usd),
                    last_valuation_sol_lamports = ?,
                    closed_at = COALESCE(?, closed_at),
                    updated_at = ?
                WHERE position_id = ?
                """,
                [
                    new_status,
                    new_rem_tok,
                    new_rem_cost,
                    new_fees,
                    new_fee_status,
                    new_pos_realized,
                    new_proceeds,
                    price_usd,
                    new_val_lam,
                    closed_at,
                    now_iso,
                    pos["position_id"],
                ],
            )
            conn.execute(
                """
                INSERT INTO paper_trades (
                    trade_id, account_id, position_id, quote_id, mint, symbol, pair_address, side,
                    execution_authority, authorized_by, protection_id, protection_config_version,
                    protection_rule_key, protection_target_id, sol_amount_lamports, token_amount_atomic,
                    token_decimals, execution_price_usd, fee_lamports, fee_known, slippage_bps,
                    price_impact_pct, realized_pnl_lamports, status, error_detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'SELL', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'SETTLED', NULL, ?)
                """,
                [
                    trade_id,
                    account_id,
                    pos["position_id"],
                    quote_id,
                    mint,
                    symbol,
                    pair_address,
                    execution_authority,
                    authorized_by,
                    protection_id,
                    protection_config_version,
                    protection_rule_key,
                    protection_target_id,
                    gross_sol,
                    sell_tok,
                    token_decimals,
                    price_usd,
                    fee_lamports,
                    fee_known,
                    slippage_bps,
                    price_impact_pct,
                    trade_realized,
                    now_iso,
                ],
            )
            pos_row = self._repo.get_position(str(pos["position_id"]))
            assert pos_row is not None

        cur = conn.execute("SELECT * FROM paper_trades WHERE trade_id = ?", [trade_id])
        cols = [d[0] for d in cur.description]
        trade_row = dict(zip(cols, cur.fetchone()))
        return trade_row, pos_row

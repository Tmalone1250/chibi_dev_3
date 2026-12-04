"""Authenticated Step 3 Paper Trading, Portfolio, Position Protection, Presets, and Price Alerts API router.

Requires BOTH service authentication (verify_api_auth) AND explicit authenticated operator
user authorization (verify_operator_user via X-Terminal-User-Token).
Paper-only: zero live trading, zero wallet signing, zero autonomous entry authority.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from chibi.domain.pool_identity import is_valid_pubkey
from chibi.trading.models import (
    PaperPositionRecord,
    PaperQuoteRequest,
    PaperQuoteResponse,
    PaperTradeConfirmRequest,
    PaperTradeConfirmResponse,
    PaperTradeRecord,
    PortfolioResponse,
    PriceAlertCreateRequest,
    PriceAlertRecord,
    ProtectionPlanRecord,
    ProtectionPresetCreateRequest,
    ProtectionPresetRecord,
    ProtectionUpsertRequest,
)
from chibi.trading.service import PaperTradingService, TradingError


def build_trading_router(
    *,
    trading_service: PaperTradingService,
    get_http_client: Callable[[], httpx.AsyncClient],
    verify_operator_user: Callable[..., str],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/paper", tags=["paper-trading"])
    repo = trading_service.repo

    # --- Portfolio, Positions, and Transaction History ---

    @router.get("/portfolio", response_model=PortfolioResponse)
    def get_portfolio(_user: str = Depends(verify_operator_user)) -> PortfolioResponse:
        return trading_service.get_portfolio()

    @router.get("/positions", response_model=list[PaperPositionRecord])
    def list_positions(
        status: Optional[str] = Query(default=None, pattern="^(OPEN|CLOSED)$"),
        limit: int = Query(default=100, ge=1, le=200),
        _user: str = Depends(verify_operator_user),
    ) -> list[PaperPositionRecord]:
        rows = repo.list_positions(status=status, limit=limit)
        return [trading_service.format_position(r) for r in rows]

    @router.get("/positions/{position_id}", response_model=PaperPositionRecord)
    def get_position(
        position_id: str,
        _user: str = Depends(verify_operator_user),
    ) -> PaperPositionRecord:
        row = repo.get_position(position_id)
        if not row:
            raise HTTPException(status_code=404, detail="Position not found")
        return trading_service.format_position(row)

    @router.get("/trades", response_model=list[PaperTradeRecord])
    def list_trades(
        mint: Optional[str] = Query(default=None),
        position_id: Optional[str] = Query(default=None),
        limit: int = Query(default=100, ge=1, le=200),
        _user: str = Depends(verify_operator_user),
    ) -> list[PaperTradeRecord]:
        rows = repo.list_trades(mint=mint, position_id=position_id, limit=limit)
        return [trading_service.format_trade(r) for r in rows]

    # --- Manual Paper Quote & Explicit Confirmation ---

    @router.post("/quotes", response_model=PaperQuoteResponse)
    async def request_quote(
        req: PaperQuoteRequest,
        user_id: str = Depends(verify_operator_user),
    ) -> PaperQuoteResponse:
        try:
            return await trading_service.request_quote(
                user_id=user_id,
                req=req,
                http_client=get_http_client(),
            )
        except TradingError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/trades/confirm", response_model=PaperTradeConfirmResponse)
    async def confirm_trade(
        req: PaperTradeConfirmRequest,
        user_id: str = Depends(verify_operator_user),
    ) -> PaperTradeConfirmResponse:
        try:
            return await trading_service.confirm_manual_trade(
                user_id=user_id,
                req=req,
                http_client=get_http_client(),
            )
        except TradingError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    # --- User-Authorized Position Protections ---

    @router.get("/positions/{position_id}/protection", response_model=Optional[ProtectionPlanRecord])
    def get_position_protection(
        position_id: str,
        _user: str = Depends(verify_operator_user),
    ) -> Optional[ProtectionPlanRecord]:
        row = repo.get_protection_for_position(position_id)
        return ProtectionPlanRecord.model_validate(row) if row else None

    @router.put("/positions/{position_id}/protection", response_model=ProtectionPlanRecord)
    def upsert_position_protection(
        position_id: str,
        req: ProtectionUpsertRequest,
        user_id: str = Depends(verify_operator_user),
    ) -> ProtectionPlanRecord:
        pos = repo.get_position(position_id)
        if not pos or pos["status"] != "OPEN":
            raise HTTPException(status_code=404, detail="Open position not found")
        plan = repo.upsert_protection(position=pos, config=req.config, authorized_by=user_id)
        return ProtectionPlanRecord.model_validate(plan)

    @router.post("/protections/{protection_id}/disable", response_model=ProtectionPlanRecord)
    def disable_protection(
        protection_id: str,
        _user: str = Depends(verify_operator_user),
    ) -> ProtectionPlanRecord:
        updated = repo.set_protection_status(protection_id, "DISABLED", bump_version=True)
        if not updated:
            raise HTTPException(status_code=404, detail="Protection plan not found")
        return ProtectionPlanRecord.model_validate(updated)

    @router.post("/protections/{protection_id}/enable", response_model=ProtectionPlanRecord)
    def enable_protection(
        protection_id: str,
        _user: str = Depends(verify_operator_user),
    ) -> ProtectionPlanRecord:
        existing = repo.get_protection(protection_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Protection plan not found")
        pos = repo.get_position(str(existing["position_id"]))
        if not pos or pos["status"] != "OPEN":
            raise HTTPException(status_code=409, detail="Cannot enable protection on a closed position")
        updated = repo.set_protection_status(protection_id, "ACTIVE", bump_version=True)
        assert updated is not None
        return ProtectionPlanRecord.model_validate(updated)

    @router.delete("/protections/{protection_id}", response_model=ProtectionPlanRecord)
    def cancel_protection(
        protection_id: str,
        _user: str = Depends(verify_operator_user),
    ) -> ProtectionPlanRecord:
        updated = repo.set_protection_status(protection_id, "CANCELED", bump_version=True)
        if not updated:
            raise HTTPException(status_code=404, detail="Protection plan not found")
        return ProtectionPlanRecord.model_validate(updated)

    # --- Reusable Protection Presets (Templates Only; Never Auto-Authorize) ---

    @router.get("/presets", response_model=list[ProtectionPresetRecord])
    def list_presets(_user: str = Depends(verify_operator_user)) -> list[ProtectionPresetRecord]:
        return [ProtectionPresetRecord.model_validate(r) for r in repo.list_presets()]

    @router.post("/presets", response_model=ProtectionPresetRecord)
    def create_preset(
        req: ProtectionPresetCreateRequest,
        _user: str = Depends(verify_operator_user),
    ) -> ProtectionPresetRecord:
        saved = repo.create_preset(name=req.name, description=req.description, config=req.config)
        return ProtectionPresetRecord.model_validate(saved)

    @router.delete("/presets/{preset_id}")
    def delete_preset(
        preset_id: str,
        _user: str = Depends(verify_operator_user),
    ) -> dict[str, Any]:
        deleted = repo.delete_preset(preset_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Custom preset not found or is a system template")
        return {"status": "deleted", "preset_id": preset_id}

    # --- Non-Executing Price Alerts ---

    @router.get("/alerts", response_model=list[PriceAlertRecord])
    def list_alerts(
        status: Optional[str] = Query(default=None, pattern="^(ACTIVE|TRIGGERED|CANCELED)$"),
        mint: Optional[str] = Query(default=None),
        _user: str = Depends(verify_operator_user),
    ) -> list[PriceAlertRecord]:
        return [PriceAlertRecord.model_validate(r) for r in repo.list_alerts(status=status, mint=mint)]

    @router.post("/alerts", response_model=PriceAlertRecord)
    def create_alert(
        req: PriceAlertCreateRequest,
        _user: str = Depends(verify_operator_user),
    ) -> PriceAlertRecord:
        mint = req.mint.strip()
        if not is_valid_pubkey(mint):
            raise HTTPException(status_code=400, detail="Invalid Solana token mint address")
        saved = repo.create_alert(
            mint=mint,
            symbol=req.symbol.strip() or mint[:6],
            pair_address=req.pair_address.strip(),
            direction=req.direction,
            target_price_usd=req.target_price_usd,
            note=req.note.strip(),
        )
        return PriceAlertRecord.model_validate(saved)

    @router.delete("/alerts/{alert_id}")
    def cancel_alert(
        alert_id: str,
        _user: str = Depends(verify_operator_user),
    ) -> dict[str, Any]:
        if not repo.cancel_alert(alert_id):
            raise HTTPException(status_code=404, detail="Alert not found")
        return {"status": "canceled", "alert_id": alert_id}

    return router

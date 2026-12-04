"""Pydantic models for Step 3 Paper Trading, Portfolio Accounting, Position Protection, and Price Alerts.

Paper-only models: zero wallet keys, zero live transaction signing, zero autonomous entry authority.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

LAMPORTS_PER_SOL = 1_000_000_000

TradeSide = Literal["BUY", "SELL"]
ExecutionAuthority = Literal["MANUAL_USER", "USER_PROTECTION"]
ProtectionStatus = Literal["ACTIVE", "PARTIALLY_FILLED", "FILLED", "DISABLED", "CANCELED"]
QuantityBasis = Literal["REMAINING", "ORIGINAL"]
TargetTriggerMode = Literal["PNL_PCT", "PRICE_USD"]
AlertDirection = Literal["ABOVE", "BELOW"]


# --- Protection Configuration Schemas ---


class StopLossConfig(BaseModel):
    enabled: bool = False
    pnl_pct: Optional[float] = Field(default=None, gt=0.0, le=99.0)
    price_usd: Optional[float] = Field(default=None, gt=0.0)


class BreakEvenConfig(BaseModel):
    enabled: bool = False
    activation_pnl_pct: float = Field(default=10.0, gt=0.0, le=5000.0)
    protected_net_return_pct: float = Field(default=1.0, ge=-50.0, le=500.0)


class TrailingTakeProfitConfig(BaseModel):
    enabled: bool = False
    activation_pnl_pct: float = Field(default=20.0, gt=0.0, le=5000.0)
    pullback_from_peak_price_pct: float = Field(default=10.0, gt=0.1, le=95.0)


class TrailingStopLossConfig(BaseModel):
    enabled: bool = False
    pullback_from_peak_price_pct: float = Field(default=12.0, gt=0.1, le=95.0)


class TakeProfitTargetConfig(BaseModel):
    target_id: str = Field(..., min_length=1, max_length=64)
    enabled: bool = True
    trigger_mode: TargetTriggerMode = "PNL_PCT"
    trigger_value: float = Field(..., gt=0.0)
    sell_pct: float = Field(..., gt=0.0, le=100.0)
    quantity_basis: QuantityBasis = "REMAINING"


class ProtectionConfig(BaseModel):
    """User-configured optional position protection parameters and exit execution policy."""

    stop_loss: StopLossConfig = Field(default_factory=StopLossConfig)
    breakeven: BreakEvenConfig = Field(default_factory=BreakEvenConfig)
    trailing_take_profit: TrailingTakeProfitConfig = Field(default_factory=TrailingTakeProfitConfig)
    trailing_stop_loss: TrailingStopLossConfig = Field(default_factory=TrailingStopLossConfig)
    take_profit_targets: list[TakeProfitTargetConfig] = Field(default_factory=list)
    max_slippage_bps: int = Field(default=300, ge=10, le=5000)
    max_price_impact_pct: float = Field(default=10.0, ge=0.1, le=50.0)


class ProtectionUpsertRequest(BaseModel):
    config: ProtectionConfig


class ProtectionPresetCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    config: ProtectionConfig


class ProtectionPresetRecord(BaseModel):
    preset_id: str
    name: str
    description: str
    is_system_template: bool
    config: ProtectionConfig
    created_at: str
    updated_at: str
    authorization_disclaimer: str = (
        "Presets populate configuration fields only; they never authorize or execute orders automatically."
    )


class ProtectionPlanRecord(BaseModel):
    protection_id: str
    position_id: str
    mint: str
    symbol: str
    pair_address: str = ""
    authorized_by: str
    config_version: int
    status: ProtectionStatus
    initial_quantity_atomic: int
    remaining_quantity_atomic: int
    peak_price_usd: Optional[float] = None
    peak_net_pnl_pct: Optional[float] = None
    config: ProtectionConfig
    state: dict[str, Any] = Field(default_factory=dict)
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    last_evaluated_at: Optional[str] = None
    last_error: Optional[str] = None
    created_at: str
    updated_at: str
    execution_disclaimer: str = (
        "Trigger prices and break-even floors are not guaranteed execution prices under slippage, price gaps, or thin liquidity."
    )


# --- Non-Executing Price Alerts ---


class PriceAlertCreateRequest(BaseModel):
    mint: str
    symbol: str = ""
    pair_address: str = ""
    direction: AlertDirection
    target_price_usd: float = Field(..., gt=0.0)
    note: str = Field(default="", max_length=300)


class PriceAlertRecord(BaseModel):
    alert_id: str
    mint: str
    symbol: str
    pair_address: str = ""
    direction: AlertDirection
    target_price_usd: float
    note: str = ""
    status: Literal["ACTIVE", "TRIGGERED", "CANCELED"]
    triggered_price_usd: Optional[float] = None
    triggered_at: Optional[str] = None
    created_at: str
    updated_at: str
    execution_authority: Literal["NONE"] = "NONE"


# --- Manual Paper Trading & Portfolio Models ---


class PaperQuoteRequest(BaseModel):
    side: TradeSide
    mint: str
    pair_address: Optional[str] = None
    position_id: Optional[str] = None
    sol_amount: Optional[float] = Field(default=None, gt=0.0)
    token_amount_atomic: Optional[int] = Field(default=None, gt=0)
    sell_pct: Optional[float] = Field(default=None, gt=0.0, le=100.0)
    max_slippage_bps: Optional[int] = Field(default=None, ge=10, le=5000)
    max_price_impact_pct: Optional[float] = Field(default=None, ge=0.1, le=50.0)


class PaperQuoteResponse(BaseModel):
    mode: Literal["PAPER"] = "PAPER"
    quote_id: str
    side: TradeSide
    mint: str
    symbol: str
    pair_address: str = ""
    position_id: Optional[str] = None
    input_mint: str
    output_mint: str
    input_amount_atomic: int
    expected_output_atomic: int
    token_decimals: int
    sol_amount: float
    token_amount_ui: float
    price_usd: Optional[float] = None
    estimated_fee_lamports: Optional[int] = None
    fee_known: bool = True
    fee_note: str = "Estimated simulated paper network fee (not an on-chain blockchain fee)."
    slippage_bps: int
    price_impact_pct: Optional[float] = None
    quote_source: str
    status: str
    created_at: str
    expires_at: str


class PaperTradeConfirmRequest(BaseModel):
    quote_id: str
    mint: str
    side: TradeSide
    input_amount_atomic: int = Field(..., gt=0)
    position_id: Optional[str] = None
    max_slippage_bps: Optional[int] = Field(default=None, ge=10, le=5000)
    max_price_impact_pct: Optional[float] = Field(default=None, ge=0.1, le=50.0)
    verify_live_drift: bool = False
    protection_config: Optional[ProtectionConfig] = None


class PaperTradeRecord(BaseModel):
    mode: Literal["PAPER"] = "PAPER"
    trade_id: str
    account_id: str
    position_id: str
    quote_id: Optional[str] = None
    mint: str
    symbol: str
    pair_address: str = ""
    side: TradeSide
    execution_authority: ExecutionAuthority
    authorized_by: str
    protection_id: Optional[str] = None
    protection_config_version: Optional[int] = None
    protection_rule_key: Optional[str] = None
    protection_target_id: Optional[str] = None
    sol_amount_lamports: int
    sol_amount: float
    token_amount_atomic: int
    token_decimals: int
    token_amount_ui: float
    execution_price_usd: Optional[float] = None
    fee_lamports: Optional[int] = None
    fee_known: bool = True
    fee_note: str = "Estimated simulated paper network fee (not an on-chain blockchain fee)."
    slippage_bps: Optional[int] = None
    price_impact_pct: Optional[float] = None
    realized_pnl_lamports: Optional[int] = None
    realized_pnl_sol: Optional[float] = None
    status: Literal["SETTLED", "FAILED"]
    error_detail: Optional[str] = None
    created_at: str


class PaperPositionRecord(BaseModel):
    mode: Literal["PAPER"] = "PAPER"
    position_id: str
    account_id: str
    mint: str
    symbol: str
    name: str = ""
    pair_address: str = ""
    dex_id: str = ""
    pool_identity_status: str = "UNKNOWN"
    token_decimals: int = 6
    status: Literal["OPEN", "CLOSED"]
    initial_token_amount: int
    remaining_token_amount: int
    remaining_token_ui: float
    entry_price_usd: Optional[float] = None
    entry_price_sol: Optional[float] = None
    initial_cost_lamports: int
    initial_cost_sol: float
    remaining_cost_lamports: int
    remaining_cost_sol: float
    accumulated_fees_lamports: int
    accumulated_fees_sol: Optional[float] = None
    fee_status: Literal["KNOWN", "UNKNOWN"] = "KNOWN"
    realized_pnl_lamports: int
    realized_pnl_sol: float
    realized_proceeds_lamports: int
    current_price_usd: Optional[float] = None
    current_value_lamports: Optional[int] = None
    current_value_sol: Optional[float] = None
    unrealized_pnl_lamports: Optional[int] = None
    unrealized_pnl_sol: Optional[float] = None
    unrealized_pnl_pct: Optional[float] = None
    net_lifecycle_pnl_pct: Optional[float] = None
    last_valuation_at: Optional[str] = None
    opened_at: str
    closed_at: Optional[str] = None
    updated_at: str
    protection: Optional[ProtectionPlanRecord] = None


class PaperAccountSummary(BaseModel):
    mode: Literal["PAPER"] = "PAPER"
    account_id: str
    initial_sol_lamports: int
    initial_sol: float
    sol_balance_lamports: int
    sol_balance: float
    realized_pnl_lamports: int
    realized_pnl_sol: float
    open_positions_count: int
    closed_positions_count: int
    total_open_cost_sol: float
    estimated_open_value_sol: Optional[float] = None
    estimated_unrealized_pnl_sol: Optional[float] = None
    valuation_complete: bool = True
    created_at: str
    updated_at: str


class PortfolioResponse(BaseModel):
    mode: Literal["PAPER"] = "PAPER"
    live_trading_enabled: Literal[False] = False
    account: PaperAccountSummary
    open_positions: list[PaperPositionRecord] = Field(default_factory=list)
    closed_positions: list[PaperPositionRecord] = Field(default_factory=list)


class PaperTradeConfirmResponse(BaseModel):
    mode: Literal["PAPER"] = "PAPER"
    trade: PaperTradeRecord
    position: PaperPositionRecord
    account: PaperAccountSummary
    protection: Optional[ProtectionPlanRecord] = None

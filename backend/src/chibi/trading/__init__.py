"""Step 3 manual paper trading, portfolio accounting, position protection, presets, and price alerts."""

from chibi.trading.protection import (
    PositionProtectionMonitor,
    ProtectionTrigger,
    compute_net_lifecycle_pnl_pct,
    evaluate_price_alerts,
    evaluate_protection_plan,
)
from chibi.trading.repo import DEFAULT_ACCOUNT_ID, TradingRepository
from chibi.trading.service import PaperTradingService, TradingError

__all__ = [
    "DEFAULT_ACCOUNT_ID",
    "PaperTradingService",
    "PositionProtectionMonitor",
    "ProtectionTrigger",
    "TradingError",
    "TradingRepository",
    "compute_net_lifecycle_pnl_pct",
    "evaluate_price_alerts",
    "evaluate_protection_plan",
]

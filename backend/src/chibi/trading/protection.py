"""Deterministic user-authorized position protection evaluator, non-executing price alerts, and bounded monitor.

Explicit Semantics:
- Net Lifecycle PnL % = ((realized_proceeds + current_value_lamports - estimated_exit_fee - initial_cost - accumulated_fees) / initial_cost) * 100
- Stop Loss: triggers full remaining SELL when net PnL <= -pnl_pct OR current_price_usd <= price_usd.
- Break-Even: arms when net PnL >= activation_pnl_pct; once armed, triggers full remaining SELL when net PnL <= protected_net_return_pct.
- Trailing Stop Loss: tracks high-water mark peak_price_usd from entry/arming; triggers full remaining SELL when pullback >= pullback_from_peak_price_pct.
- Trailing Take Profit: arms when net PnL >= activation_pnl_pct; tracks post-activation peak_price_usd; triggers full remaining SELL when pullback >= pullback_from_peak_price_pct.
- Multiple Take-Profit Targets: ordered deterministically by ascending trigger_value; supports quantity_basis ('REMAINING' or 'ORIGINAL'); skips already-filled targets.
- Price Alerts: strictly non-executing notifications only.

Trigger prices and break-even floors are NOT guaranteed execution prices.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from chibi.clients.dexscreener import (
    fetch_dexscreener_pairs_batched,
    select_best_solana_pair,
    select_pinned_dexscreener_pair,
)
from chibi.config import TerminalConfig
from chibi.domain.pool_identity import WSOL_MINT, is_valid_pool_address
from chibi.trading.models import LAMPORTS_PER_SOL, ProtectionConfig
from chibi.trading.repo import TradingRepository
from chibi.trading.service import PaperTradingService

logger = logging.getLogger("chibi.trading.protection")

_INVALID_PRICE_SOURCES = frozenset({"", "unavailable", "fabricated", "stale", "replay"})


@dataclass
class ProtectionTrigger:
    protection_id: str
    position_id: str
    config_version: int
    rule_key: str
    target_id: Optional[str]
    priority: int
    sell_quantity_atomic: int
    reason: str
    superseded_rules: list[str] = field(default_factory=list)


def _utc_now(now: Optional[datetime] = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _append_warning(warnings: list[dict[str, Any]], code: str, detail: str, now_iso: str) -> None:
    if warnings and warnings[-1].get("code") == code and warnings[-1].get("detail") == detail:
        return
    warnings.append({"code": code, "detail": detail, "at": now_iso})
    if len(warnings) > 25:
        del warnings[:-25]


def _extract_provider_observation_ts(pair: dict[str, Any]) -> Optional[float]:
    """Extract an explicit provider observation epoch timestamp (seconds) if present; never fabricate."""
    for key in ("updatedAt", "lastUpdatedAt", "priceUpdatedAt", "observedAt"):
        raw = pair.get(key)
        if raw is None:
            continue
        if isinstance(raw, (int, float)) and math.isfinite(raw) and raw > 0:
            val = float(raw)
            return val / 1000.0 if val > 1e12 else val
        if isinstance(raw, str) and raw.strip():
            try:
                dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.timestamp()
            except ValueError:
                pass
    return None


def compute_net_lifecycle_pnl_pct(
    pos: dict[str, Any],
    *,
    current_value_lamports: int,
    estimated_exit_fee_lamports: int,
) -> float:
    """Compute net lifecycle PnL % without double-counting fees.

    initial_cost_lamports already includes entry fees, and realized_proceeds_lamports
    already reflects net proceeds after prior sell fees; only the estimated exit fee
    for the remaining tokens is deducted here.
    """
    init_cost = int(pos.get("initial_cost_lamports") or 0)
    if init_cost <= 0:
        return 0.0
    realized_proceeds = int(pos.get("realized_proceeds_lamports") or 0)
    net_value = realized_proceeds + int(current_value_lamports) - int(estimated_exit_fee_lamports)
    return round(((net_value - init_cost) / init_cost) * 100.0, 2)


def evaluate_protection_plan(
    *,
    repo: TradingRepository,
    pos: dict[str, Any],
    plan: dict[str, Any],
    current_price_usd: Optional[float],
    current_value_lamports: Optional[int],
    current_liquidity_usd: Optional[float],
    observation_age_seconds: Optional[float],
    price_source: Optional[str],
    config: TerminalConfig,
    is_historical_replay: bool = False,
    freshness_meta: Optional[dict[str, Any]] = None,
    now_dt: Optional[datetime] = None,
) -> Optional[ProtectionTrigger]:
    """Deterministically evaluate a persisted user-authorized protection plan.

    Never creates a BUY, never modifies user thresholds, and uses version-bound state updates.
    """
    now = _utc_now(now_dt)
    now_iso = now.isoformat()

    if str(plan.get("authorized_by") or "").upper() in ("", "SYSTEM", "BOT", "AI", "DISCOVERY", "RECOMMENDATION"):
        return None
    if str(plan.get("status") or "") not in ("ACTIVE", "PARTIALLY_FILLED"):
        return None
    if str(pos.get("status") or "") != "OPEN":
        return None

    rem_tokens = int(pos.get("remaining_token_amount") or 0)
    auth_rem_tokens = min(rem_tokens, int(plan.get("remaining_quantity_atomic") or 0))
    init_tokens = int(plan.get("initial_quantity_atomic") or rem_tokens)
    if rem_tokens <= 0 or auth_rem_tokens <= 0:
        return None

    cfg = ProtectionConfig.model_validate(plan.get("config") or {})
    state = dict(plan.get("state") or {})
    if freshness_meta is not None:
        state["last_freshness"] = dict(freshness_meta)
    warnings = list(plan.get("warnings") or [])
    prev_peak_px = plan.get("peak_price_usd")
    prev_peak_net = plan.get("peak_net_pnl_pct")
    expected_ver = int(plan["config_version"])

    # 1. Anti-replay, validity, and freshness guards (provider observation age != request duration)
    src_norm = str(price_source or "").strip().lower()
    if is_historical_replay:
        _append_warning(warnings, "HISTORICAL_REPLAY_BLOCKED", "Historical replay data cannot trigger protection.", now_iso)
        repo.save_protection_runtime_state(
            protection_id=plan["protection_id"],
            expected_config_version=expected_ver,
            status=plan["status"],
            remaining_quantity_atomic=rem_tokens,
            peak_price_usd=prev_peak_px,
            peak_net_pnl_pct=prev_peak_net,
            state=state,
            warnings=warnings,
            now=now,
        )
        return None

    if (
        src_norm in _INVALID_PRICE_SOURCES
        or current_price_usd is None
        or not math.isfinite(current_price_usd)
        or current_price_usd <= 0.0
        or current_value_lamports is None
        or current_value_lamports <= 0
    ):
        _append_warning(warnings, "UNAVAILABLE_MARKET_DATA", f"Valid market valuation unavailable (source={price_source or 'missing'}).", now_iso)
        repo.save_protection_runtime_state(
            protection_id=plan["protection_id"],
            expected_config_version=expected_ver,
            status=plan["status"],
            remaining_quantity_atomic=rem_tokens,
            peak_price_usd=prev_peak_px,
            peak_net_pnl_pct=prev_peak_net,
            state=state,
            warnings=warnings,
            now=now,
        )
        return None

    if observation_age_seconds is None or observation_age_seconds > float(config.PROTECTION_MAX_MARKET_DATA_AGE_SECONDS):
        detail = (
            "Market observation age is UNKNOWN (provider response lacks a verifiable observation timestamp); protective execution blocked."
            if observation_age_seconds is None
            else f"Market observation age {observation_age_seconds:.1f}s exceeds {config.PROTECTION_MAX_MARKET_DATA_AGE_SECONDS:.0f}s limit."
        )
        if "last_freshness" in state and isinstance(state["last_freshness"], dict):
            state["last_freshness"]["freshness_status"] = "UNKNOWN" if observation_age_seconds is None else "STALE"
        _append_warning(warnings, "STALE_OR_UNKNOWN_FRESHNESS", detail, now_iso)
        repo.save_protection_runtime_state(
            protection_id=plan["protection_id"],
            expected_config_version=expected_ver,
            status=plan["status"],
            remaining_quantity_atomic=rem_tokens,
            peak_price_usd=prev_peak_px,
            peak_net_pnl_pct=prev_peak_net,
            state=state,
            warnings=warnings,
            now=now,
        )
        return None

    # 2. Operational risk warnings
    if current_liquidity_usd is not None and current_liquidity_usd < float(config.PROTECTION_LOW_LIQUIDITY_WARN_USD):
        _append_warning(
            warnings,
            "LOW_LIQUIDITY",
            f"Pool liquidity ${current_liquidity_usd:,.0f} below ${config.PROTECTION_LOW_LIQUIDITY_WARN_USD:,.0f} floor.",
            now_iso,
        )

    # 3. Compute net lifecycle PnL & update high-water marks
    net_pnl_pct = compute_net_lifecycle_pnl_pct(
        pos,
        current_value_lamports=current_value_lamports,
        estimated_exit_fee_lamports=int(config.PAPER_ESTIMATED_NETWORK_FEE_LAMPORTS),
    )
    peak_px = max(float(prev_peak_px), float(current_price_usd)) if prev_peak_px else float(current_price_usd)
    peak_net = max(float(prev_peak_net), net_pnl_pct) if prev_peak_net is not None else net_pnl_pct

    # Arming updates
    be_state = dict(state.get("breakeven") or {})
    if cfg.breakeven.enabled:
        if not be_state.get("armed") and net_pnl_pct >= cfg.breakeven.activation_pnl_pct:
            be_state["armed"] = True
            be_state["status"] = "ARMED"
            be_state["armed_at"] = now_iso
        state["breakeven"] = be_state

    ttp_state = dict(state.get("trailing_take_profit") or {})
    if cfg.trailing_take_profit.enabled:
        if not ttp_state.get("armed") and net_pnl_pct >= cfg.trailing_take_profit.activation_pnl_pct:
            ttp_state["armed"] = True
            ttp_state["status"] = "ARMED"
            ttp_state["armed_at"] = now_iso
            ttp_state["peak_price_usd"] = float(current_price_usd)
        elif ttp_state.get("armed"):
            prev_ttp_pk = ttp_state.get("peak_price_usd")
            ttp_state["peak_price_usd"] = (
                max(float(prev_ttp_pk), float(current_price_usd)) if prev_ttp_pk else float(current_price_usd)
            )
        state["trailing_take_profit"] = ttp_state

    tsl_state = dict(state.get("trailing_stop_loss") or {})
    if cfg.trailing_stop_loss.enabled:
        prev_tsl_pk = tsl_state.get("peak_price_usd")
        tsl_state["armed"] = True
        tsl_state["status"] = "ARMED"
        tsl_state["peak_price_usd"] = (
            max(float(prev_tsl_pk), float(current_price_usd)) if prev_tsl_pk else float(current_price_usd)
        )
        state["trailing_stop_loss"] = tsl_state

    # 4. Evaluate deterministic triggers in strict priority order
    candidates: list[ProtectionTrigger] = []

    # Priority 1: Stop Loss
    if cfg.stop_loss.enabled:
        sl_hit = False
        sl_reason = ""
        if cfg.stop_loss.pnl_pct is not None and net_pnl_pct <= -abs(cfg.stop_loss.pnl_pct):
            sl_hit = True
            sl_reason = f"Stop loss triggered: net PnL {net_pnl_pct:.2f}% <= -{abs(cfg.stop_loss.pnl_pct):.2f}%."
        elif cfg.stop_loss.price_usd is not None and current_price_usd <= cfg.stop_loss.price_usd:
            sl_hit = True
            sl_reason = f"Stop loss triggered: price ${current_price_usd:.6f} <= ${cfg.stop_loss.price_usd:.6f}."
        if sl_hit:
            candidates.append(
                ProtectionTrigger(
                    protection_id=plan["protection_id"],
                    position_id=pos["position_id"],
                    config_version=expected_ver,
                    rule_key="stop_loss",
                    target_id=None,
                    priority=1,
                    sell_quantity_atomic=auth_rem_tokens,
                    reason=sl_reason,
                )
            )

    # Priority 2: Break-Even
    if cfg.breakeven.enabled and be_state.get("armed"):
        if net_pnl_pct <= cfg.breakeven.protected_net_return_pct:
            candidates.append(
                ProtectionTrigger(
                    protection_id=plan["protection_id"],
                    position_id=pos["position_id"],
                    config_version=expected_ver,
                    rule_key="breakeven",
                    target_id=None,
                    priority=2,
                    sell_quantity_atomic=auth_rem_tokens,
                    reason=f"Break-even triggered: net PnL {net_pnl_pct:.2f}% <= floor {cfg.breakeven.protected_net_return_pct:.2f}%.",
                )
            )

    # Priority 3: Trailing Stop Loss
    if cfg.trailing_stop_loss.enabled and tsl_state.get("peak_price_usd"):
        pk = float(tsl_state["peak_price_usd"])
        pullback = ((pk - current_price_usd) / pk) * 100.0 if pk > 0 else 0.0
        if pullback >= cfg.trailing_stop_loss.pullback_from_peak_price_pct:
            candidates.append(
                ProtectionTrigger(
                    protection_id=plan["protection_id"],
                    position_id=pos["position_id"],
                    config_version=expected_ver,
                    rule_key="trailing_stop_loss",
                    target_id=None,
                    priority=3,
                    sell_quantity_atomic=auth_rem_tokens,
                    reason=f"Trailing stop loss triggered: {pullback:.2f}% pullback from peak ${pk:.6f}.",
                )
            )

    # Priority 4: Trailing Take Profit
    if cfg.trailing_take_profit.enabled and ttp_state.get("armed") and ttp_state.get("peak_price_usd"):
        pk = float(ttp_state["peak_price_usd"])
        pullback = ((pk - current_price_usd) / pk) * 100.0 if pk > 0 else 0.0
        if pullback >= cfg.trailing_take_profit.pullback_from_peak_price_pct:
            candidates.append(
                ProtectionTrigger(
                    protection_id=plan["protection_id"],
                    position_id=pos["position_id"],
                    config_version=expected_ver,
                    rule_key="trailing_take_profit",
                    target_id=None,
                    priority=4,
                    sell_quantity_atomic=auth_rem_tokens,
                    reason=f"Trailing take profit triggered: {pullback:.2f}% pullback from post-activation peak ${pk:.6f}.",
                )
            )

    # Priority 5: Multiple Take-Profit Targets (deterministic ascending order)
    target_states = dict(state.get("take_profit_targets") or {})
    ordered_targets = sorted(
        [t for t in cfg.take_profit_targets if t.enabled],
        key=lambda t: (t.trigger_value, t.target_id),
    )
    for t in ordered_targets:
        tstate = target_states.get(t.target_id) or {}
        if tstate.get("status") == "FILLED":
            continue
        hit = (
            net_pnl_pct >= t.trigger_value
            if t.trigger_mode == "PNL_PCT"
            else current_price_usd >= t.trigger_value
        )
        if hit:
            basis_qty = init_tokens if t.quantity_basis == "ORIGINAL" else auth_rem_tokens
            qty = auth_rem_tokens if t.sell_pct >= 100.0 else max(1, int(math.floor(basis_qty * (t.sell_pct / 100.0))))
            qty = min(qty, auth_rem_tokens)
            candidates.append(
                ProtectionTrigger(
                    protection_id=plan["protection_id"],
                    position_id=pos["position_id"],
                    config_version=expected_ver,
                    rule_key="take_profit_target",
                    target_id=t.target_id,
                    priority=5,
                    sell_quantity_atomic=qty,
                    reason=f"Take-profit target {t.target_id} triggered ({t.trigger_mode} >= {t.trigger_value}).",
                )
            )
            break

    # Persist version-bound runtime state (preserving authorized remaining quantity without expanding it)
    saved = repo.save_protection_runtime_state(
        protection_id=plan["protection_id"],
        expected_config_version=expected_ver,
        status=plan["status"],
        remaining_quantity_atomic=auth_rem_tokens,
        peak_price_usd=peak_px,
        peak_net_pnl_pct=peak_net,
        state=state,
        warnings=warnings,
        now=now,
    )
    if not saved:
        # User modified config concurrently — do not trigger on stale config_version
        return None

    if not candidates:
        return None

    candidates.sort(key=lambda c: c.priority)
    winner = candidates[0]
    winner.superseded_rules = [c.rule_key for c in candidates[1:]]
    return winner


def evaluate_price_alerts(
    *,
    repo: TradingRepository,
    prices_by_mint: dict[str, float],
    now_dt: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    """Evaluate active non-executing price alerts against fresh validated prices."""
    triggered: list[dict[str, Any]] = []
    for alert in repo.list_alerts(status="ACTIVE"):
        px = prices_by_mint.get(str(alert["mint"]))
        if px is None or not math.isfinite(px) or px <= 0:
            continue
        target = float(alert["target_price_usd"])
        direction = str(alert["direction"]).upper()
        if (direction == "ABOVE" and px >= target) or (direction == "BELOW" and px <= target):
            repo.trigger_alert(str(alert["alert_id"]), triggered_price_usd=px, now=now_dt)
            triggered.append(alert)
    return triggered


class PositionProtectionMonitor:
    """Bounded monitor for position valuation, non-executing price alerts, and user-authorized protective SELLs.

    Never creates BUYs, never increases exposure, never modifies user protection parameters.
    """

    def __init__(
        self,
        *,
        config: TerminalConfig,
        trading_service: PaperTradingService,
    ) -> None:
        self._config = config
        self._trading = trading_service
        self._repo = trading_service.repo
        self._lock = asyncio.Lock()
        self._running = False
        self._tick_count = 0
        self._last_tick_at: Optional[str] = None

    def set_running(self, running: bool) -> None:
        self._running = running

    @property
    def is_running(self) -> bool:
        return self._running

    async def poll_once(self, http_client: httpx.AsyncClient) -> dict[str, Any]:
        """Run one bounded valuation + alert + protective-SELL evaluation tick."""
        if self._lock.locked():
            return {"skipped": True}
        async with self._lock:
            now_dt = _utc_now()
            now_iso = now_dt.isoformat()
            open_positions = self._repo.list_positions(status="OPEN", limit=100)
            active_alerts = self._repo.list_alerts(status="ACTIVE")
            mints = list({str(p["mint"]) for p in open_positions} | {str(a["mint"]) for a in active_alerts})

            if not mints:
                self._tick_count += 1
                self._last_tick_at = now_iso
                return {"valued": 0, "alerts_triggered": 0, "protections_executed": 0}

            fetch_started = time.time()
            pairs = await fetch_dexscreener_pairs_batched(http_client, self._config, mints)
            jup_sol_prices: dict[str, float] = {}
            try:
                jup_sol_prices, _ = await self._trading._jupiter.fetch_prices_in_sol(http_client, mints)
            except Exception:
                jup_sol_prices = {}
            fetch_elapsed = max(0.0, time.time() - fetch_started)

            prices_by_mint: dict[str, float] = {}
            valued = 0
            executed = 0

            for pos in open_positions:
                mint = str(pos["mint"])
                pair_addr = str(pos.get("pair_address") or "").strip()
                pair = None
                price_source = "unavailable"
                if is_valid_pool_address(pair_addr, mint):
                    pair, status = select_pinned_dexscreener_pair(pairs, mint=mint, pair_address=pair_addr)
                    if status in ("MATCHED", "INCOMPLETE_DATA"):
                        price_source = "dexscreener_pinned_pair"
                    else:
                        pair = None
                else:
                    pair = select_best_solana_pair(pairs, mint)
                    if pair is not None:
                        price_source = "dexscreener_best_pair"

                if not pair:
                    continue
                px_usd = float(pair.get("priceUsd") or 0.0)
                liq_usd = float((pair.get("liquidity") or {}).get("usd") or 0.0)
                if px_usd <= 0:
                    continue
                prices_by_mint[mint] = px_usd

                # Reliable SOL-denominated valuation: Jupiter Price v3 SOL price, or DexScreener priceNative
                # ONLY when quoteToken.address is verified WSOL. Never estimate from historical entry USD ratios.
                rem_tok = int(pos["remaining_token_amount"])
                dec = int(pos.get("token_decimals") or 6)
                val_lamports: Optional[int] = None
                sol_per_token = jup_sol_prices.get(mint)
                if sol_per_token is not None and sol_per_token > 0:
                    val_lamports = int(round((rem_tok / (10**dec)) * sol_per_token * LAMPORTS_PER_SOL))
                else:
                    quote_addr = str((pair.get("quoteToken") or {}).get("address") or "").strip()
                    px_native = float(pair.get("priceNative") or 0.0)
                    if quote_addr == WSOL_MINT and px_native > 0:
                        val_lamports = int(round((rem_tok / (10**dec)) * px_native * LAMPORTS_PER_SOL))

                self._repo.update_position_valuation(
                    str(pos["position_id"]),
                    price_usd=px_usd,
                    value_sol_lamports=val_lamports,
                    observed_at=now_iso,
                )
                valued += 1

                plan = self._repo.get_protection_for_position(str(pos["position_id"]))
                if plan and plan["status"] in ("ACTIVE", "PARTIALLY_FILLED"):
                    local_receipt_ts = time.time()
                    provider_obs_ts = _extract_provider_observation_ts(pair) if val_lamports is not None else None
                    obs_age_s: Optional[float] = (
                        round(max(0.0, local_receipt_ts - provider_obs_ts), 2)
                        if (provider_obs_ts is not None and val_lamports is not None)
                        else None
                    )
                    freshness_status = (
                        "UNKNOWN"
                        if obs_age_s is None
                        else ("STALE" if obs_age_s > float(self._config.PROTECTION_MAX_MARKET_DATA_AGE_SECONDS) else "VERIFIED")
                    )
                    freshness_meta = {
                        "provider_observation_ts": provider_obs_ts,
                        "local_receipt_ts": round(local_receipt_ts, 3),
                        "request_duration_seconds": round(fetch_elapsed, 3),
                        "cache_age_seconds": 0.0,
                        "actual_observation_age_seconds": obs_age_s,
                        "freshness_status": freshness_status,
                        "market_data_provenance": price_source,
                    }
                    trigger = evaluate_protection_plan(
                        repo=self._repo,
                        pos=pos,
                        plan=plan,
                        current_price_usd=px_usd,
                        current_value_lamports=val_lamports,
                        current_liquidity_usd=liq_usd,
                        observation_age_seconds=obs_age_s,
                        price_source=price_source,
                        config=self._config,
                        freshness_meta=freshness_meta,
                        now_dt=now_dt,
                    )
                    if trigger is not None:
                        claim = self._repo.claim_protection_execution(
                            protection_id=trigger.protection_id,
                            position_id=trigger.position_id,
                            config_version=trigger.config_version,
                            rule_key=trigger.rule_key,
                            target_id=trigger.target_id,
                            requested_quantity_atomic=trigger.sell_quantity_atomic,
                            trigger_evidence=trigger.reason,
                            now=now_dt,
                        )
                        if claim is not None:
                            trade = await self._trading.execute_claimed_protection_sell(
                                claim_id=str(claim["claim_id"]),
                                http_client=http_client,
                                current_price_usd=px_usd,
                            )
                            if trade is not None:
                                executed += 1

            # Also populate alert prices for any non-position alert mints
            for alert in active_alerts:
                amint = str(alert["mint"])
                if amint not in prices_by_mint:
                    apair = select_best_solana_pair(pairs, amint)
                    if apair and float(apair.get("priceUsd") or 0.0) > 0:
                        prices_by_mint[amint] = float(apair["priceUsd"])

            triggered_alerts = evaluate_price_alerts(
                repo=self._repo,
                prices_by_mint=prices_by_mint,
                now_dt=now_dt,
            )
            self._tick_count += 1
            self._last_tick_at = now_iso
            return {
                "valued": valued,
                "alerts_triggered": len(triggered_alerts),
                "protections_executed": executed,
            }

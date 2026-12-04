"""Thread-safe DuckDB repository for paper accounts, positions, quotes, trades, protections, claims, presets, and alerts."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from chibi.storage.database import TerminalDatabase
from chibi.trading.models import LAMPORTS_PER_SOL, ProtectionConfig

DEFAULT_ACCOUNT_ID = "paper-default"

SYSTEM_PROTECTION_PRESETS: list[dict[str, Any]] = [
    {
        "preset_id": "preset-conservative-be",
        "name": "Conservative Guard",
        "description": "10% SL, Break-even (+2% net) armed at +10% net PnL, 50% TP1 at +25% PnL, 100% TP2 at +60% PnL.",
        "is_system_template": True,
        "config": {
            "stop_loss": {"enabled": True, "pnl_pct": 10.0, "price_usd": None},
            "breakeven": {"enabled": True, "activation_pnl_pct": 10.0, "protected_net_return_pct": 2.0},
            "trailing_take_profit": {"enabled": False, "activation_pnl_pct": 20.0, "pullback_from_peak_price_pct": 10.0},
            "trailing_stop_loss": {"enabled": False, "pullback_from_peak_price_pct": 12.0},
            "take_profit_targets": [
                {"target_id": "tp-1", "enabled": True, "trigger_mode": "PNL_PCT", "trigger_value": 25.0, "sell_pct": 50.0, "quantity_basis": "REMAINING"},
                {"target_id": "tp-2", "enabled": True, "trigger_mode": "PNL_PCT", "trigger_value": 60.0, "sell_pct": 100.0, "quantity_basis": "REMAINING"},
            ],
        },
    },
    {
        "preset_id": "preset-runner-trail",
        "name": "Runner Trail",
        "description": "12% SL, Break-even (+1% net) armed at +8% net PnL, 35% TP1 at +20% PnL, Trailing TP (10% pullback) armed at +18% PnL.",
        "is_system_template": True,
        "config": {
            "stop_loss": {"enabled": True, "pnl_pct": 12.0, "price_usd": None},
            "breakeven": {"enabled": True, "activation_pnl_pct": 8.0, "protected_net_return_pct": 1.0},
            "trailing_take_profit": {"enabled": True, "activation_pnl_pct": 18.0, "pullback_from_peak_price_pct": 10.0},
            "trailing_stop_loss": {"enabled": False, "pullback_from_peak_price_pct": 15.0},
            "take_profit_targets": [
                {"target_id": "tp-1", "enabled": True, "trigger_mode": "PNL_PCT", "trigger_value": 20.0, "sell_pct": 35.0, "quantity_basis": "REMAINING"},
            ],
        },
    },
]


def _utc_iso(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()


def default_protection_state(cfg: ProtectionConfig) -> dict[str, Any]:
    """Initialize deterministic per-rule runtime status from user-configured ProtectionConfig."""
    target_states: dict[str, dict[str, Any]] = {}
    for t in cfg.take_profit_targets:
        target_states[t.target_id] = {
            "status": "ACTIVE" if t.enabled else "DISABLED",
            "filled_tokens": 0,
            "filled_at": None,
            "last_error": None,
        }
    return {
        "stop_loss": {"status": "ACTIVE" if cfg.stop_loss.enabled else "DISABLED", "triggered_at": None, "last_error": None},
        "breakeven": {
            "status": "PENDING" if cfg.breakeven.enabled else "DISABLED",
            "armed": False,
            "armed_at": None,
            "triggered_at": None,
            "last_error": None,
        },
        "trailing_take_profit": {
            "status": "PENDING" if cfg.trailing_take_profit.enabled else "DISABLED",
            "armed": False,
            "armed_at": None,
            "peak_price_usd": None,
            "triggered_at": None,
            "last_error": None,
        },
        "trailing_stop_loss": {
            "status": "ARMED" if cfg.trailing_stop_loss.enabled else "DISABLED",
            "armed": bool(cfg.trailing_stop_loss.enabled),
            "peak_price_usd": None,
            "triggered_at": None,
            "last_error": None,
        },
        "take_profit_targets": target_states,
    }


def _loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


class TradingRepository:
    """Thread-safe persistence layer for Step 3 paper trading & position protection."""

    def __init__(self, db: TerminalDatabase, *, initial_sol: float = 3.0) -> None:
        self._db = db
        self._initial_sol_lamports = max(1, int(round(initial_sol * LAMPORTS_PER_SOL)))
        self.ensure_account()
        self._seed_system_presets()
        self.reconcile_interrupted_claims_on_startup()

    def reconcile_interrupted_claims_on_startup(self) -> int:
        """Reconcile any CLAIMED protection execution records left behind by an interrupted process.

        If a settled paper_trade exists for the claim, mark it SETTLED to prevent duplicate execution.
        Otherwise cancel the abandoned claim so it cannot permanently block future valid triggers.
        """
        now_iso = _utc_iso()
        reconciled = 0
        with self._db._lock:
            rows = self._db._conn.execute(
                "SELECT claim_id FROM protection_execution_claims WHERE status = 'CLAIMED'"
            ).fetchall()
            for (claim_id,) in rows:
                trade_row = self._db._conn.execute(
                    "SELECT trade_id FROM paper_trades WHERE quote_id = ? AND status = 'SETTLED' LIMIT 1",
                    [f"pqt-{claim_id}"],
                ).fetchone()
                if trade_row:
                    self._db._conn.execute(
                        """
                        UPDATE protection_execution_claims
                        SET status = 'SETTLED', trade_id = ?, error_detail = 'Reconciled settled trade on startup', updated_at = ?
                        WHERE claim_id = ?
                        """,
                        [str(trade_row[0]), now_iso, str(claim_id)],
                    )
                else:
                    self._db._conn.execute(
                        """
                        UPDATE protection_execution_claims
                        SET status = 'CANCELED', error_detail = 'Canceled abandoned claim on startup', updated_at = ?
                        WHERE claim_id = ?
                        """,
                        [now_iso, str(claim_id)],
                    )
                reconciled += 1
        return reconciled

    @property
    def db(self) -> TerminalDatabase:
        return self._db

    def _seed_system_presets(self) -> None:
        now_iso = _utc_iso()
        with self._db._lock:
            for p in SYSTEM_PROTECTION_PRESETS:
                self._db._conn.execute(
                    """
                    INSERT INTO protection_presets (
                        preset_id, name, description, is_system_template, config_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (preset_id) DO NOTHING
                    """,
                    [
                        p["preset_id"],
                        p["name"],
                        p["description"],
                        True,
                        json.dumps(p["config"]),
                        now_iso,
                        now_iso,
                    ],
                )

    # --- Paper Account (never reset existing balance on restart) ---

    def ensure_account(self, account_id: str = DEFAULT_ACCOUNT_ID) -> dict[str, Any]:
        now_iso = _utc_iso()
        with self._db._lock:
            cur = self._db._conn.execute(
                "SELECT * FROM paper_accounts WHERE account_id = ?",
                [account_id],
            )
            row = cur.fetchone()
            if row:
                cols = [d[0] for d in cur.description]
                return dict(zip(cols, row))
            self._db._conn.execute(
                """
                INSERT INTO paper_accounts (
                    account_id, initial_sol_lamports, sol_balance_lamports, realized_pnl_lamports, created_at, updated_at
                ) VALUES (?, ?, ?, 0, ?, ?)
                """,
                [account_id, self._initial_sol_lamports, self._initial_sol_lamports, now_iso, now_iso],
            )
            cur2 = self._db._conn.execute("SELECT * FROM paper_accounts WHERE account_id = ?", [account_id])
            cols = [d[0] for d in cur2.description]
            return dict(zip(cols, cur2.fetchone()))

    def get_account(self, account_id: str = DEFAULT_ACCOUNT_ID) -> dict[str, Any]:
        return self.ensure_account(account_id)

    # --- Quotes ---

    def insert_quote(self, q: dict[str, Any]) -> dict[str, Any]:
        with self._db._lock:
            self._db._conn.execute(
                """
                INSERT INTO paper_quotes (
                    quote_id, account_id, user_id, side, mint, symbol, pair_address, position_id,
                    input_mint, output_mint, input_amount_atomic, expected_output_atomic, token_decimals,
                    price_usd, estimated_fee_lamports, fee_known, slippage_bps, price_impact_pct,
                    quote_source, quote_payload_json, status, created_at, expires_at, consumed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    q["quote_id"],
                    q["account_id"],
                    q["user_id"],
                    q["side"],
                    q["mint"],
                    q.get("symbol", ""),
                    q.get("pair_address", ""),
                    q.get("position_id"),
                    q["input_mint"],
                    q["output_mint"],
                    int(q["input_amount_atomic"]),
                    int(q["expected_output_atomic"]),
                    int(q.get("token_decimals", 6)),
                    q.get("price_usd"),
                    q.get("estimated_fee_lamports"),
                    bool(q.get("fee_known", True)),
                    int(q.get("slippage_bps", 300)),
                    q.get("price_impact_pct"),
                    q.get("quote_source", "jupiter"),
                    json.dumps(q.get("quote_payload")) if q.get("quote_payload") is not None else None,
                    q.get("status", "PENDING"),
                    q["created_at"],
                    q["expires_at"],
                    q.get("consumed_at"),
                ],
            )
        return q

    def get_quote(self, quote_id: str) -> Optional[dict[str, Any]]:
        with self._db._lock:
            cur = self._db._conn.execute("SELECT * FROM paper_quotes WHERE quote_id = ?", [quote_id])
            row = cur.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cur.description]
            d = dict(zip(cols, row))
            d["quote_payload"] = _loads(d.pop("quote_payload_json", None), None)
            return d

    def mark_quote_status(self, quote_id: str, status: str, *, consumed_at: Optional[str] = None) -> None:
        with self._db._lock:
            self._db._conn.execute(
                "UPDATE paper_quotes SET status = ?, consumed_at = COALESCE(?, consumed_at) WHERE quote_id = ?",
                [status, consumed_at, quote_id],
            )

    # --- Positions ---

    def get_position(self, position_id: str) -> Optional[dict[str, Any]]:
        with self._db._lock:
            cur = self._db._conn.execute("SELECT * FROM paper_positions WHERE position_id = ?", [position_id])
            row = cur.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cur.description]
            return dict(zip(cols, row))

    def get_open_position_by_mint(self, mint: str, account_id: str = DEFAULT_ACCOUNT_ID) -> Optional[dict[str, Any]]:
        with self._db._lock:
            cur = self._db._conn.execute(
                "SELECT * FROM paper_positions WHERE account_id = ? AND mint = ? AND status = 'OPEN' ORDER BY opened_at DESC LIMIT 1",
                [account_id, mint],
            )
            row = cur.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cur.description]
            return dict(zip(cols, row))

    def list_positions(
        self,
        *,
        status: Optional[str] = None,
        account_id: str = DEFAULT_ACCOUNT_ID,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._db._lock:
            if status:
                cur = self._db._conn.execute(
                    "SELECT * FROM paper_positions WHERE account_id = ? AND status = ? ORDER BY updated_at DESC LIMIT ?",
                    [account_id, status, int(limit)],
                )
            else:
                cur = self._db._conn.execute(
                    "SELECT * FROM paper_positions WHERE account_id = ? ORDER BY updated_at DESC LIMIT ?",
                    [account_id, int(limit)],
                )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def update_position_valuation(
        self,
        position_id: str,
        *,
        price_usd: Optional[float],
        value_sol_lamports: Optional[int],
        observed_at: str,
    ) -> None:
        with self._db._lock:
            self._db._conn.execute(
                """
                UPDATE paper_positions
                SET last_valuation_price_usd = ?,
                    last_valuation_sol_lamports = ?,
                    last_valuation_at = ?,
                    updated_at = ?
                WHERE position_id = ? AND status = 'OPEN'
                """,
                [price_usd, value_sol_lamports, observed_at, _utc_iso(), position_id],
            )

    # --- Trades ---

    def list_trades(
        self,
        *,
        mint: Optional[str] = None,
        position_id: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._db._lock:
            if position_id:
                cur = self._db._conn.execute(
                    "SELECT * FROM paper_trades WHERE position_id = ? ORDER BY created_at DESC LIMIT ?",
                    [position_id, int(limit)],
                )
            elif mint:
                cur = self._db._conn.execute(
                    "SELECT * FROM paper_trades WHERE mint = ? ORDER BY created_at DESC LIMIT ?",
                    [mint, int(limit)],
                )
            else:
                cur = self._db._conn.execute(
                    "SELECT * FROM paper_trades ORDER BY created_at DESC LIMIT ?",
                    [int(limit)],
                )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    # --- Position Protections & Atomic Claims ---

    def _row_to_protection(self, cols: list[str], row: tuple[Any, ...]) -> dict[str, Any]:
        d = dict(zip(cols, row))
        d["config"] = _loads(d.pop("config_json", None), {})
        d["state"] = _loads(d.pop("state_json", None), {})
        d["warnings"] = _loads(d.pop("warnings_json", None), [])
        return d

    def get_protection(self, protection_id: str) -> Optional[dict[str, Any]]:
        with self._db._lock:
            cur = self._db._conn.execute(
                "SELECT * FROM position_protections WHERE protection_id = ?",
                [protection_id],
            )
            row = cur.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cur.description]
            return self._row_to_protection(cols, row)

    def get_protection_for_position(self, position_id: str) -> Optional[dict[str, Any]]:
        with self._db._lock:
            cur = self._db._conn.execute(
                "SELECT * FROM position_protections WHERE position_id = ? ORDER BY updated_at DESC LIMIT 1",
                [position_id],
            )
            row = cur.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cur.description]
            return self._row_to_protection(cols, row)

    def list_active_protections(self) -> list[dict[str, Any]]:
        with self._db._lock:
            cur = self._db._conn.execute(
                "SELECT * FROM position_protections WHERE status IN ('ACTIVE', 'PARTIALLY_FILLED') ORDER BY updated_at DESC"
            )
            cols = [d[0] for d in cur.description]
            return [self._row_to_protection(cols, r) for r in cur.fetchall()]

    def upsert_protection(
        self,
        *,
        position: dict[str, Any],
        config: ProtectionConfig,
        authorized_by: str,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Create or update a user-authorized protection plan, bumping config_version atomically."""
        if not authorized_by or authorized_by.upper() in ("SYSTEM", "BOT", "AI", "RECOMMENDATION", "DISCOVERY"):
            raise PermissionError("Protection plans may only be authorized by an authenticated user.")
        now_iso = _utc_iso(now)
        pos_id = str(position["position_id"])
        rem_qty = int(position["remaining_token_amount"])
        init_qty = int(position["initial_token_amount"])

        with self._db._lock:
            existing = self.get_protection_for_position(pos_id)
            new_state = default_protection_state(config)
            if existing:
                new_ver = int(existing["config_version"]) + 1
                old_state = existing.get("state") or {}
                # Preserve already-filled TP targets so editing other rules cannot re-trigger them
                old_targets = old_state.get("take_profit_targets") or {}
                for tid, tstate in new_state["take_profit_targets"].items():
                    if tid in old_targets and old_targets[tid].get("status") == "FILLED":
                        new_state["take_profit_targets"][tid] = dict(old_targets[tid])
                # Preserve armed HWM if rule remains enabled
                if config.breakeven.enabled and (old_state.get("breakeven") or {}).get("armed"):
                    new_state["breakeven"]["armed"] = True
                    new_state["breakeven"]["status"] = "ARMED"
                    new_state["breakeven"]["armed_at"] = old_state["breakeven"].get("armed_at")
                if config.trailing_take_profit.enabled and (old_state.get("trailing_take_profit") or {}).get("armed"):
                    new_state["trailing_take_profit"]["armed"] = True
                    new_state["trailing_take_profit"]["status"] = "ARMED"
                    new_state["trailing_take_profit"]["armed_at"] = old_state["trailing_take_profit"].get("armed_at")
                    new_state["trailing_take_profit"]["peak_price_usd"] = old_state["trailing_take_profit"].get("peak_price_usd")
                if config.trailing_stop_loss.enabled and (old_state.get("trailing_stop_loss") or {}).get("peak_price_usd"):
                    new_state["trailing_stop_loss"]["peak_price_usd"] = old_state["trailing_stop_loss"].get("peak_price_usd")

                self._db._conn.execute(
                    """
                    UPDATE position_protections
                    SET authorized_by = ?,
                        config_version = ?,
                        status = 'ACTIVE',
                        remaining_quantity_atomic = ?,
                        config_json = ?,
                        state_json = ?,
                        last_error = NULL,
                        updated_at = ?
                    WHERE protection_id = ?
                    """,
                    [
                        authorized_by,
                        new_ver,
                        rem_qty,
                        json.dumps(config.model_dump()),
                        json.dumps(new_state),
                        now_iso,
                        existing["protection_id"],
                    ],
                )
                return self.get_protection(existing["protection_id"])  # type: ignore[return-value]

            pid = f"prot-{uuid.uuid4().hex[:12]}"
            peak_px = position.get("last_valuation_price_usd") or position.get("entry_price_usd")
            if config.trailing_stop_loss.enabled and peak_px:
                new_state["trailing_stop_loss"]["peak_price_usd"] = float(peak_px)
            self._db._conn.execute(
                """
                INSERT INTO position_protections (
                    protection_id, position_id, mint, symbol, pair_address, authorized_by,
                    config_version, status, initial_quantity_atomic, remaining_quantity_atomic,
                    peak_price_usd, peak_net_pnl_pct, config_json, state_json, warnings_json,
                    last_evaluated_at, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, 'ACTIVE', ?, ?, ?, NULL, ?, ?, '[]', NULL, NULL, ?, ?)
                """,
                [
                    pid,
                    pos_id,
                    position["mint"],
                    position.get("symbol", ""),
                    position.get("pair_address", ""),
                    authorized_by,
                    init_qty,
                    rem_qty,
                    float(peak_px) if peak_px else None,
                    json.dumps(config.model_dump()),
                    json.dumps(new_state),
                    now_iso,
                    now_iso,
                ],
            )
            return self.get_protection(pid)  # type: ignore[return-value]

    def set_protection_status(
        self,
        protection_id: str,
        status: str,
        *,
        bump_version: bool = True,
        now: Optional[datetime] = None,
    ) -> Optional[dict[str, Any]]:
        """Disable, re-enable, or cancel a protection plan (bumping config_version to invalidate in-flight claims)."""
        now_iso = _utc_iso(now)
        with self._db._lock:
            existing = self.get_protection(protection_id)
            if not existing:
                return None
            new_ver = int(existing["config_version"]) + (1 if bump_version else 0)
            self._db._conn.execute(
                """
                UPDATE position_protections
                SET status = ?, config_version = ?, updated_at = ?
                WHERE protection_id = ?
                """,
                [status, new_ver, now_iso, protection_id],
            )
            if status in ("DISABLED", "CANCELED"):
                self._db._conn.execute(
                    """
                    UPDATE protection_execution_claims
                    SET status = 'CANCELED', updated_at = ?
                    WHERE protection_id = ? AND status = 'CLAIMED'
                    """,
                    [now_iso, protection_id],
                )
            return self.get_protection(protection_id)

    def save_protection_runtime_state(
        self,
        *,
        protection_id: str,
        expected_config_version: int,
        status: str,
        remaining_quantity_atomic: int,
        peak_price_usd: Optional[float],
        peak_net_pnl_pct: Optional[float],
        state: dict[str, Any],
        warnings: list[dict[str, Any]],
        last_error: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> bool:
        """Version-bound runtime state update: returns False if user edited config_version concurrently."""
        now_iso = _utc_iso(now)
        with self._db._lock:
            cur = self._db._conn.execute(
                "SELECT config_version FROM position_protections WHERE protection_id = ?",
                [protection_id],
            )
            row = cur.fetchone()
            if not row or int(row[0]) != int(expected_config_version):
                return False
            self._db._conn.execute(
                """
                UPDATE position_protections
                SET status = ?,
                    remaining_quantity_atomic = ?,
                    peak_price_usd = ?,
                    peak_net_pnl_pct = ?,
                    state_json = ?,
                    warnings_json = ?,
                    last_evaluated_at = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE protection_id = ? AND config_version = ?
                """,
                [
                    status,
                    int(remaining_quantity_atomic),
                    peak_price_usd,
                    peak_net_pnl_pct,
                    json.dumps(state),
                    json.dumps(warnings[-25:]),
                    now_iso,
                    last_error,
                    now_iso,
                    protection_id,
                    int(expected_config_version),
                ],
            )
            return True

    def claim_protection_execution(
        self,
        *,
        protection_id: str,
        position_id: str,
        config_version: int,
        rule_key: str,
        target_id: Optional[str],
        requested_quantity_atomic: int,
        trigger_evidence: str = "",
        now: Optional[datetime] = None,
    ) -> Optional[dict[str, Any]]:
        """Atomically claim a protection SELL execution with strict lifecycle, mint, rule, and quantity binding."""
        now_iso = _utc_iso(now)
        with self._db._lock:
            plan = self.get_protection(protection_id)
            pos = self.get_position(position_id)
            if not plan or not pos:
                return None
            # Strict lifecycle and mint binding
            if str(plan.get("position_id")) != str(pos.get("position_id")):
                return None
            if str(plan.get("mint")) != str(pos.get("mint")):
                return None
            if str(pos.get("status")) != "OPEN" or int(pos.get("remaining_token_amount") or 0) <= 0:
                return None
            if str(plan.get("status")) not in ("ACTIVE", "PARTIALLY_FILLED"):
                return None
            if int(plan.get("config_version") or 0) != int(config_version):
                return None

            # Verify rule or target is actually enabled in persisted config
            cfg_model = ProtectionConfig.model_validate(plan.get("config") or {})
            if rule_key == "stop_loss" and not cfg_model.stop_loss.enabled:
                return None
            if rule_key == "breakeven" and not cfg_model.breakeven.enabled:
                return None
            if rule_key == "trailing_stop_loss" and not cfg_model.trailing_stop_loss.enabled:
                return None
            if rule_key == "trailing_take_profit" and not cfg_model.trailing_take_profit.enabled:
                return None
            if rule_key == "take_profit_target":
                matching = [t for t in cfg_model.take_profit_targets if t.target_id == target_id and t.enabled]
                if not matching:
                    return None

            # Reject if another execution claim is already in flight for this position
            inflight = self._db._conn.execute(
                "SELECT 1 FROM protection_execution_claims WHERE position_id = ? AND status = 'CLAIMED' LIMIT 1",
                [position_id],
            ).fetchone()
            if inflight:
                return None

            # Reject if this exact target_id already settled
            if target_id:
                already_filled = self._db._conn.execute(
                    """
                    SELECT 1 FROM protection_execution_claims
                    WHERE protection_id = ? AND target_id = ? AND status = 'SETTLED'
                    LIMIT 1
                    """,
                    [protection_id, target_id],
                ).fetchone()
                if already_filled:
                    return None

            # Cap to BOTH authorized protection remaining quantity AND actual position remaining quantity
            rem = int(pos["remaining_token_amount"])
            auth_rem = int(plan.get("remaining_quantity_atomic") or 0)
            claim_qty = min(int(requested_quantity_atomic), rem, auth_rem)
            if claim_qty <= 0:
                return None

            claim_id = f"clm-{uuid.uuid4().hex[:12]}"
            self._db._conn.execute(
                """
                INSERT INTO protection_execution_claims (
                    claim_id, protection_id, position_id, config_version, rule_key, target_id,
                    claimed_quantity_atomic, status, trade_id, error_detail, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'CLAIMED', NULL, ?, ?, ?)
                """,
                [
                    claim_id,
                    protection_id,
                    position_id,
                    int(config_version),
                    rule_key,
                    target_id,
                    claim_qty,
                    trigger_evidence[:240] if trigger_evidence else None,
                    now_iso,
                    now_iso,
                ],
            )
            return self.get_claim(claim_id)

    def get_claim(self, claim_id: str) -> Optional[dict[str, Any]]:
        with self._db._lock:
            cur = self._db._conn.execute(
                "SELECT * FROM protection_execution_claims WHERE claim_id = ?",
                [claim_id],
            )
            row = cur.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cur.description]
            return dict(zip(cols, row))

    def finalize_claim(
        self,
        claim_id: str,
        *,
        status: str,
        trade_id: Optional[str] = None,
        error_detail: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> None:
        now_iso = _utc_iso(now)
        with self._db._lock:
            self._db._conn.execute(
                """
                UPDATE protection_execution_claims
                SET status = ?, trade_id = COALESCE(?, trade_id), error_detail = ?, updated_at = ?
                WHERE claim_id = ?
                """,
                [status, trade_id, error_detail, now_iso, claim_id],
            )

    def reconcile_protection_after_position_change(
        self,
        position_id: str,
        *,
        new_remaining_tokens: int,
        now: Optional[datetime] = None,
    ) -> Optional[dict[str, Any]]:
        """Update remaining protection quantity or cancel/finalize protection when position is fully closed."""
        now_iso = _utc_iso(now)
        with self._db._lock:
            plan = self.get_protection_for_position(position_id)
            if not plan:
                return None
            if new_remaining_tokens <= 0:
                final_status = "FILLED" if plan["status"] == "PARTIALLY_FILLED" else "CANCELED"
                new_ver = int(plan["config_version"]) + 1
                self._db._conn.execute(
                    """
                    UPDATE position_protections
                    SET status = ?, remaining_quantity_atomic = 0, config_version = ?, updated_at = ?
                    WHERE protection_id = ?
                    """,
                    [final_status, new_ver, now_iso, plan["protection_id"]],
                )
                self._db._conn.execute(
                    """
                    UPDATE protection_execution_claims
                    SET status = 'CANCELED', error_detail = 'Position closed', updated_at = ?
                    WHERE protection_id = ? AND status = 'CLAIMED'
                    """,
                    [now_iso, plan["protection_id"]],
                )
            else:
                self._db._conn.execute(
                    """
                    UPDATE position_protections
                    SET remaining_quantity_atomic = ?, updated_at = ?
                    WHERE protection_id = ?
                    """,
                    [int(new_remaining_tokens), now_iso, plan["protection_id"]],
                )
            return self.get_protection(plan["protection_id"])

    # --- Presets ---

    def list_presets(self) -> list[dict[str, Any]]:
        with self._db._lock:
            cur = self._db._conn.execute(
                "SELECT * FROM protection_presets ORDER BY is_system_template DESC, name ASC"
            )
            cols = [d[0] for d in cur.description]
            out: list[dict[str, Any]] = []
            for r in cur.fetchall():
                d = dict(zip(cols, r))
                d["config"] = _loads(d.pop("config_json", None), {})
                out.append(d)
            return out

    def create_preset(self, *, name: str, description: str, config: ProtectionConfig) -> dict[str, Any]:
        now_iso = _utc_iso()
        pid = f"preset-{uuid.uuid4().hex[:10]}"
        with self._db._lock:
            self._db._conn.execute(
                """
                INSERT INTO protection_presets (
                    preset_id, name, description, is_system_template, config_json, created_at, updated_at
                ) VALUES (?, ?, ?, FALSE, ?, ?, ?)
                """,
                [pid, name.strip(), description.strip(), json.dumps(config.model_dump()), now_iso, now_iso],
            )
            cur = self._db._conn.execute("SELECT * FROM protection_presets WHERE preset_id = ?", [pid])
            cols = [d[0] for d in cur.description]
            d = dict(zip(cols, cur.fetchone()))
            d["config"] = _loads(d.pop("config_json", None), {})
            return d

    def delete_preset(self, preset_id: str) -> bool:
        with self._db._lock:
            row = self._db._conn.execute(
                "SELECT is_system_template FROM protection_presets WHERE preset_id = ?",
                [preset_id],
            ).fetchone()
            if not row or bool(row[0]):
                return False
            self._db._conn.execute("DELETE FROM protection_presets WHERE preset_id = ?", [preset_id])
            return True

    # --- Non-Executing Price Alerts ---

    def create_alert(
        self,
        *,
        mint: str,
        symbol: str,
        pair_address: str,
        direction: str,
        target_price_usd: float,
        note: str = "",
    ) -> dict[str, Any]:
        now_iso = _utc_iso()
        aid = f"alrt-{uuid.uuid4().hex[:12]}"
        with self._db._lock:
            self._db._conn.execute(
                """
                INSERT INTO price_alerts (
                    alert_id, mint, symbol, pair_address, direction, target_price_usd,
                    note, status, triggered_price_usd, triggered_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', NULL, NULL, ?, ?)
                """,
                [aid, mint, symbol, pair_address, direction, float(target_price_usd), note, now_iso, now_iso],
            )
            cur = self._db._conn.execute("SELECT * FROM price_alerts WHERE alert_id = ?", [aid])
            cols = [d[0] for d in cur.description]
            return dict(zip(cols, cur.fetchone()))

    def list_alerts(self, *, status: Optional[str] = None, mint: Optional[str] = None) -> list[dict[str, Any]]:
        with self._db._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if status:
                clauses.append("status = ?")
                params.append(status)
            if mint:
                clauses.append("mint = ?")
                params.append(mint)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            cur = self._db._conn.execute(
                f"SELECT * FROM price_alerts {where} ORDER BY created_at DESC LIMIT 200",
                params,
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def trigger_alert(self, alert_id: str, *, triggered_price_usd: float, now: Optional[datetime] = None) -> None:
        now_iso = _utc_iso(now)
        with self._db._lock:
            self._db._conn.execute(
                """
                UPDATE price_alerts
                SET status = 'TRIGGERED', triggered_price_usd = ?, triggered_at = ?, updated_at = ?
                WHERE alert_id = ? AND status = 'ACTIVE'
                """,
                [float(triggered_price_usd), now_iso, now_iso, alert_id],
            )

    def cancel_alert(self, alert_id: str) -> bool:
        now_iso = _utc_iso()
        with self._db._lock:
            row = self._db._conn.execute(
                "SELECT 1 FROM price_alerts WHERE alert_id = ?",
                [alert_id],
            ).fetchone()
            if not row:
                return False
            self._db._conn.execute(
                "UPDATE price_alerts SET status = 'CANCELED', updated_at = ? WHERE alert_id = ?",
                [now_iso, alert_id],
            )
            return True

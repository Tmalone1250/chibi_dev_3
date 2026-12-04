"""Non-executing token safety intelligence (RugCheck + Jupiter Shield + Jupiter isSus).

Distinguishes verified safety findings from unknown or unavailable provider results.
Never executes trades or silently discards tokens solely for failing retired entry rules.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from chibi.clients.jupiter import JupiterClient
from chibi.clients.rugcheck import fetch_rugcheck_summary
from chibi.config import TerminalConfig
from chibi.discovery.provider_health import ProviderHealthTracker
from chibi.domain.models import SafetyReport, SafetyStatus
from chibi.domain.pool_identity import SYSTEM_PROGRAM_ID
from chibi.storage.memory_guard import prune_timestamped_cache

MAX_SAFETY_CACHE_ENTRIES = 256
_NULL_AUTHORITIES = frozenset({"", "null", "none", SYSTEM_PROGRAM_ID})
_CRITICAL_SHIELD_TYPES = frozenset(
    {
        "HAS_MINT_AUTHORITY",
        "HAS_FREEZE_AUTHORITY",
        "NOT_SELLABLE",
        "HONEYPOT",
        "MUTABLE_TRANSFER_FEES",
        "HIGH_PRICE_IMPACT",
        "CRITICAL",
    }
)
_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def _is_active_authority(val: Any) -> bool:
    if val is None:
        return False
    return str(val).strip().lower() not in _NULL_AUTHORITIES


def is_valid_rugcheck_schema(report: Any) -> bool:
    """Strictly validate RugCheck summary payload before trusting a VERIFIED_CLEAR result."""
    if not isinstance(report, dict):
        return False
    has_risks = isinstance(report.get("risks"), list)
    has_rugged = isinstance(report.get("rugged"), bool)
    has_score = isinstance(report.get("riskScore"), (int, float)) or isinstance(report.get("score"), (int, float))
    if not (has_risks or has_rugged or has_score):
        return False
    if "risks" in report and not isinstance(report.get("risks"), list):
        return False
    if "topHolders" in report and report.get("topHolders") is not None and not isinstance(report.get("topHolders"), list):
        return False
    if "markets" in report and report.get("markets") is not None and not isinstance(report.get("markets"), list):
        return False
    return True


def evaluate_rugcheck_report(
    report: dict[str, Any],
    config: TerminalConfig,
) -> tuple[list[str], Optional[float], Optional[float], Optional[float]]:
    """Evaluate a structurally valid RugCheck summary dict.

    Returns (warnings, rugcheck_score, top10_holders_pct, lp_locked_pct).
    """
    warnings: list[str] = []
    raw_score = report.get("riskScore") if report.get("riskScore") is not None else report.get("score")
    try:
        rugcheck_score = float(raw_score) if raw_score is not None else None
    except (TypeError, ValueError):
        rugcheck_score = None

    if report.get("rugged") is True:
        warnings.append("RugCheck: token flagged as rugged")
    if _is_active_authority(report.get("mintAuthority")):
        warnings.append("RugCheck: mint authority is active")
    if _is_active_authority(report.get("freezeAuthority")):
        warnings.append("RugCheck: freeze authority is active")

    top10_pct: Optional[float] = None
    top_holders = report.get("topHolders")
    if isinstance(top_holders, list) and top_holders:
        top10_pct = round(sum(float(h.get("pct") or 0.0) for h in top_holders[:10] if isinstance(h, dict)), 2)
        if top10_pct > config.SAFETY_MAX_TOP10_HOLDERS_PCT:
            warnings.append(f"RugCheck: top-10 holders control {top10_pct:.1f}%")

    lp_locked_pct: Optional[float] = None
    markets = report.get("markets")
    if isinstance(markets, list) and markets:
        locked_vals = [
            float((m.get("lp") or {}).get("lpLockedPct") or 0.0)
            for m in markets
            if isinstance(m, dict) and isinstance(m.get("lp"), dict)
        ]
        if locked_vals:
            lp_locked_pct = round(max(locked_vals), 2)
            if lp_locked_pct < config.SAFETY_MIN_LP_LOCKED_PCT:
                warnings.append(f"RugCheck: LP locked is low ({lp_locked_pct:.1f}%)")

    for risk in report.get("risks") or []:
        if not isinstance(risk, dict):
            continue
        name = str(risk.get("name") or risk.get("description") or "").strip()
        name_l = name.lower()
        level = str(risk.get("level") or "").lower()
        if "mint authority" in name_l:
            warnings.append("RugCheck risk: mint authority active")
        elif "freeze authority" in name_l:
            warnings.append("RugCheck risk: freeze authority active")
        elif "lp" in name_l and any(k in name_l for k in ("unlocked", "unburned", "not locked")):
            warnings.append("RugCheck risk: LP unlocked or unburned")
        elif any(k in name_l for k in ("top 10", "top holders")):
            m = _PCT_RE.search(str(risk.get("value") or name))
            if (m and float(m.group(1)) > config.SAFETY_MAX_TOP10_HOLDERS_PCT) or level in ("danger", "critical"):
                warnings.append(f"RugCheck risk: concentrated holders ({name[:50]})")
        elif level in ("danger", "critical"):
            warnings.append(f"RugCheck critical risk: {name[:50]}")

    return list(dict.fromkeys(warnings)), rugcheck_score, top10_pct, lp_locked_pct


def evaluate_jupiter_shield(payload: dict[str, Any], mint: str) -> tuple[bool, list[str]]:
    """Return (valid_structure, warnings) for a Jupiter Ultra Shield payload."""
    entry: Any = None
    warnings_map = payload.get("warnings")
    mints_map = payload.get("mints")
    if isinstance(warnings_map, dict) and mint in warnings_map:
        entry = {"warnings": warnings_map[mint]}
    elif isinstance(mints_map, dict) and mint in mints_map:
        entry = mints_map[mint]
    elif isinstance(payload.get("data"), list):
        entry = next((x for x in payload["data"] if isinstance(x, dict) and x.get("mint") == mint), None)

    if not isinstance(entry, dict):
        return False, []
    raw_warnings = entry.get("warnings")
    if raw_warnings is not None and not isinstance(raw_warnings, list):
        return False, []

    warnings: list[str] = []
    if entry.get("isFrozen") is True:
        warnings.append("Jupiter Shield: token is frozen")
    if _is_active_authority(entry.get("freezeAuthority")):
        warnings.append("Jupiter Shield: freeze authority active")
    if _is_active_authority(entry.get("mintAuthority")):
        warnings.append("Jupiter Shield: mint authority active")

    raw_warnings = entry.get("warnings") or []
    if isinstance(raw_warnings, list):
        for w in raw_warnings:
            if isinstance(w, dict):
                w_type = str(w.get("type") or "").upper()
                sev = str(w.get("severity") or "").lower()
                msg = str(w.get("message") or w_type or sev).strip()
                if w_type in _CRITICAL_SHIELD_TYPES or sev in ("critical", "danger", "warning"):
                    warnings.append(f"Jupiter Shield: {msg[:60]}")
            elif isinstance(w, str) and w.strip():
                warnings.append(f"Jupiter Shield: {w.strip()[:60]}")

    return True, list(dict.fromkeys(warnings))


class SafetyIntelligence:
    """TTL-cached non-executing safety evaluator combining RugCheck and Jupiter Shield."""

    def __init__(
        self,
        config: TerminalConfig,
        jupiter: JupiterClient,
        health_tracker: Optional[ProviderHealthTracker] = None,
    ) -> None:
        self._config = config
        self._jupiter = jupiter
        self._health = health_tracker
        self._cache: dict[str, dict[str, Any]] = {}

    def get_cached(self, mint: str) -> Optional[SafetyReport]:
        entry = self._cache.get(mint)
        if not entry:
            return None
        if (time.time() - float(entry["fetched_at"])) <= self._config.SAFETY_CACHE_TTL_SECONDS:
            return entry["report"]
        return None

    async def evaluate(
        self,
        client: httpx.AsyncClient,
        mint: str,
        *,
        jup_is_sus: Optional[bool] = None,
        prefetched_shield: Optional[dict[str, Any]] = None,
        force_refresh: bool = False,
    ) -> SafetyReport:
        now_ts = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()
        ttl = self._config.SAFETY_CACHE_TTL_SECONDS

        prune_timestamped_cache(
            self._cache,
            max_entries=MAX_SAFETY_CACHE_ENTRIES,
            ttl_seconds=ttl * 2.0,
            now=now_ts,
        )
        if not force_refresh:
            cached = self.get_cached(mint)
            if cached is not None:
                return cached

        warnings: list[str] = []
        missing_checks: list[str] = []
        rugcheck_score: Optional[float] = None
        top10_pct: Optional[float] = None
        lp_locked_pct: Optional[float] = None

        if jup_is_sus is True:
            warnings.append("Jupiter Token v2: flagged as suspicious (isSus)")

        # 1. RugCheck summary (strictly schema-validated)
        rc_data = await fetch_rugcheck_summary(client, self._config, mint)
        if rc_data is not None and is_valid_rugcheck_schema(rc_data):
            rugcheck_status = "OK"
            if self._health:
                self._health.record_success("rugcheck")
            rc_warnings, rugcheck_score, top10_pct, lp_locked_pct = evaluate_rugcheck_report(rc_data, self._config)
            warnings.extend(rc_warnings)
        else:
            rugcheck_status = "UNAVAILABLE"
            missing_checks.append("rugcheck_unavailable" if rc_data is None else "rugcheck_malformed_schema")
            if self._health:
                self._health.record_error("rugcheck", detail="RugCheck summary unavailable or malformed schema")

        # 2. Jupiter Shield
        shield_payload = prefetched_shield
        if shield_payload is None:
            shield_payload = await self._jupiter.fetch_shield(client, mint)
        if shield_payload is not None:
            valid_shield, shield_warnings = evaluate_jupiter_shield(shield_payload, mint)
            if valid_shield:
                shield_status = "OK"
                if self._health:
                    self._health.record_success("jupiter")
                warnings.extend(shield_warnings)
            else:
                shield_status = "UNAVAILABLE"
                missing_checks.append("jupiter_shield_unavailable")
        else:
            shield_status = "UNAVAILABLE"
            missing_checks.append("jupiter_shield_unavailable")

        dedup_warnings = list(dict.fromkeys(warnings))
        transient_error = rugcheck_status == "UNAVAILABLE" and shield_status == "UNAVAILABLE"

        status: SafetyStatus
        if dedup_warnings:
            status = "WARNINGS"
        elif rugcheck_status == "OK" and shield_status == "OK":
            status = "VERIFIED_CLEAR"
        elif rugcheck_status == "OK" or shield_status == "OK":
            status = "PARTIAL"
        else:
            status = "UNKNOWN"

        report = SafetyReport(
            mint=mint,
            status=status,
            passed=(status == "VERIFIED_CLEAR"),
            reasons=dedup_warnings,
            warnings=dedup_warnings,
            missing_checks=missing_checks,
            rugcheck_status=rugcheck_status,  # type: ignore[arg-type]
            shield_status=shield_status,  # type: ignore[arg-type]
            transient_error=transient_error,
            checked_at=now_iso,
            rugcheck_score=rugcheck_score,
            top10_holders_pct=top10_pct,
            lp_locked_pct=lp_locked_pct,
        )
        self._cache[mint] = {"report": report, "fetched_at": now_ts}
        return report

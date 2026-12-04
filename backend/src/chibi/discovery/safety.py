"""Non-executing token safety intelligence (RugCheck + Jupiter Shield + Jupiter isSus).

Distinguishes verified safety findings from unknown, stale, unavailable, or non-applicable checks.
Never executes trades or silently discards tokens solely for failing retired entry rules.
Never implies a token is guaranteed safe or incapable of rugging.
"""

from __future__ import annotations

import math
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from chibi.clients.jupiter import JupiterClient
from chibi.clients.rugcheck import fetch_rugcheck_summary
from chibi.config import TerminalConfig
from chibi.discovery.provider_health import ProviderHealthTracker
from chibi.domain.models import RiskCheckResult, SafetyReport, SafetyStatus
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
_SELLABILITY_SHIELD_TYPES = frozenset({"NOT_SELLABLE", "HONEYPOT", "HIGH_PRICE_IMPACT", "TRANSFER_FEE"})
_NON_TRADITIONAL_LP_DEX_SUBSTRINGS = ("clmm", "dlmm", "whirlpool", "orca", "meteora")
_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def _is_active_authority(val: Any) -> bool:
    if val is None:
        return False
    return str(val).strip().lower() not in _NULL_AUTHORITIES


def _is_revoked_authority_field(container: dict[str, Any], key: str) -> Optional[bool]:
    """Return True if authority is active, False if explicitly null/revoked, None if field is absent."""
    if key not in container:
        return None
    return _is_active_authority(container.get(key))


def is_valid_rugcheck_schema(report: Any) -> bool:
    """Strictly validate RugCheck summary payload before trusting any field."""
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


def _match_selected_market(markets: list[Any], pair_address: str) -> tuple[Optional[dict[str, Any]], str]:
    """Bind LP-lock evaluation strictly to `pair_address` without cross-market max() substitution."""
    cleaned_pair = (pair_address or "").strip()
    valid_markets = [m for m in markets if isinstance(m, dict)]
    if not valid_markets:
        return None, "NO_MARKETS_REPORTED"
    if cleaned_pair:
        for m in valid_markets:
            m_addr = str(
                m.get("pubkey")
                or m.get("address")
                or m.get("marketAddress")
                or m.get("pairAddress")
                or ""
            ).strip()
            if m_addr == cleaned_pair:
                return m, "MATCHED_SELECTED_POOL"
        return None, "SELECTED_POOL_NOT_FOUND"
    # Legacy caller without pair_address: only inspect if unambiguously 1 market
    if len(valid_markets) == 1:
        return valid_markets[0], "SINGLE_MARKET_FALLBACK"
    return None, "AMBIGUOUS_MULTIPLE_MARKETS"


def evaluate_rugcheck_report(
    report: dict[str, Any],
    config: TerminalConfig,
    *,
    pair_address: str = "",
    dex_id: str = "",
) -> tuple[list[str], Optional[float], Optional[float], Optional[float]]:
    """Evaluate a structurally valid RugCheck summary dict.

    Returns (warnings, rugcheck_score, top10_holders_pct, lp_locked_pct).
    """
    details = evaluate_rugcheck_report_detailed(
        report, config, pair_address=pair_address, dex_id=dex_id
    )
    return (
        details["warnings"],
        details["rugcheck_score"],
        details["top10_holders_pct"],
        details["lp_locked_pct"],
    )


def evaluate_rugcheck_report_detailed(
    report: dict[str, Any],
    config: TerminalConfig,
    *,
    pair_address: str = "",
    dex_id: str = "",
) -> dict[str, Any]:
    """Field-level RugCheck evaluation returning warnings, metrics, and explicit check statuses."""
    warnings: list[str] = []
    missing_fields: list[str] = []
    malformed_risks = False

    raw_score = report.get("riskScore") if report.get("riskScore") is not None else report.get("score")
    try:
        rugcheck_score = float(raw_score) if raw_score is not None and math.isfinite(float(raw_score)) else None
    except (TypeError, ValueError):
        rugcheck_score = None

    # 1. Known rug status
    if "rugged" not in report or not isinstance(report.get("rugged"), bool):
        rug_status = "UNKNOWN"
        missing_fields.append("rugcheck_rugged_field_missing")
    elif report.get("rugged") is True:
        rug_status = "WARNING"
        warnings.append("RugCheck: token flagged as rugged")
    else:
        rug_status = "CLEAR"

    # 2. Mint authority (missing field != revoked)
    mint_auth = _is_revoked_authority_field(report, "mintAuthority")
    if mint_auth is None:
        mint_auth_status = "UNKNOWN"
        missing_fields.append("rugcheck_mint_authority_missing")
    elif mint_auth is True:
        mint_auth_status = "WARNING"
        warnings.append("RugCheck: mint authority is active")
    else:
        mint_auth_status = "CLEAR"

    # 3. Freeze authority (missing field != revoked)
    freeze_auth = _is_revoked_authority_field(report, "freezeAuthority")
    if freeze_auth is None:
        freeze_auth_status = "UNKNOWN"
        missing_fields.append("rugcheck_freeze_authority_missing")
    elif freeze_auth is True:
        freeze_auth_status = "WARNING"
        warnings.append("RugCheck: freeze authority is active")
    else:
        freeze_auth_status = "CLEAR"

    # 4. Holder concentration (do not fabricate adjusted concentration without reliable classification)
    top10_pct: Optional[float] = None
    holder_classification_available = False
    holder_status = "UNKNOWN"
    top_holders = report.get("topHolders")
    if isinstance(top_holders, list) and top_holders:
        valid_pcts: list[float] = []
        for h in top_holders[:10]:
            if not isinstance(h, dict):
                continue
            if any(k in h for k in ("isPool", "isProgram", "isBurn", "accountType")):
                holder_classification_available = True
            try:
                pct_val = float(h.get("pct"))
                if math.isfinite(pct_val) and 0.0 <= pct_val <= 100.0:
                    valid_pcts.append(pct_val)
            except (TypeError, ValueError):
                continue
        if valid_pcts:
            top10_pct = round(min(100.0, sum(valid_pcts)), 2)
            if top10_pct > config.SAFETY_MAX_TOP10_HOLDERS_PCT:
                holder_status = "WARNING"
                warnings.append(f"RugCheck: top-10 holders control {top10_pct:.1f}%")
            else:
                holder_status = "CLEAR"
        else:
            missing_fields.append("rugcheck_top_holders_invalid")
    else:
        missing_fields.append("rugcheck_top_holders_missing")

    # 5. Selected-pool LP lock
    lp_locked_pct: Optional[float] = None
    lp_status = "UNKNOWN"
    lp_applicability = "UNKNOWN"
    dex_l = (dex_id or "").strip().lower()
    markets = report.get("markets")
    if any(sub in dex_l for sub in _NON_TRADITIONAL_LP_DEX_SUBSTRINGS) or dex_l == "pumpfun":
        lp_applicability = "NOT_APPLICABLE"
        lp_status = "NOT_APPLICABLE"
    elif isinstance(markets, list):
        matched_market, match_reason = _match_selected_market(markets, pair_address)
        if matched_market is not None:
            lp_obj = matched_market.get("lp")
            if isinstance(lp_obj, dict) and lp_obj.get("lpLockedPct") is not None:
                try:
                    lp_val = float(lp_obj.get("lpLockedPct"))
                    if math.isfinite(lp_val) and 0.0 <= lp_val <= 100.0:
                        lp_locked_pct = round(lp_val, 2)
                        lp_applicability = "APPLICABLE"
                        if lp_locked_pct < config.SAFETY_MIN_LP_LOCKED_PCT:
                            lp_status = "WARNING"
                            warnings.append(f"RugCheck: LP locked is low ({lp_locked_pct:.1f}%)")
                        else:
                            lp_status = "CLEAR"
                except (TypeError, ValueError):
                    missing_fields.append("rugcheck_selected_pool_lp_invalid")
            else:
                m_type = str(matched_market.get("marketType") or "").lower()
                if any(sub in m_type for sub in _NON_TRADITIONAL_LP_DEX_SUBSTRINGS) or "bonding" in m_type:
                    lp_applicability = "NOT_APPLICABLE"
                    lp_status = "NOT_APPLICABLE"
                else:
                    missing_fields.append("rugcheck_selected_pool_lp_missing")
        else:
            missing_fields.append(f"rugcheck_pool_lp_{match_reason.lower()}")
    else:
        missing_fields.append("rugcheck_markets_missing")

    # 6. Provider security findings (`risks` list)
    findings_status = "UNKNOWN"
    raw_risks = report.get("risks")
    if isinstance(raw_risks, list):
        findings_status = "CLEAR"
        for risk in raw_risks:
            if not isinstance(risk, dict):
                malformed_risks = True
                continue
            name = str(risk.get("name") or risk.get("description") or "").strip()
            if not name:
                malformed_risks = True
                continue
            name_l = name.lower()
            level = str(risk.get("level") or "").lower()
            if "mint authority" in name_l:
                warnings.append("RugCheck risk: mint authority active")
                mint_auth_status = "WARNING"
            elif "freeze authority" in name_l:
                warnings.append("RugCheck risk: freeze authority active")
                freeze_auth_status = "WARNING"
            elif "lp" in name_l and any(k in name_l for k in ("unlocked", "unburned", "not locked")):
                warnings.append("RugCheck risk: LP unlocked or unburned")
                if lp_status != "NOT_APPLICABLE":
                    lp_status = "WARNING"
            elif any(k in name_l for k in ("top 10", "top holders")):
                m = _PCT_RE.search(str(risk.get("value") or name))
                if (m and float(m.group(1)) > config.SAFETY_MAX_TOP10_HOLDERS_PCT) or level in ("danger", "critical"):
                    warnings.append(f"RugCheck risk: concentrated holders ({name[:50]})")
                    holder_status = "WARNING"
            elif level in ("danger", "critical", "warn", "warning"):
                warnings.append(f"RugCheck risk ({level}): {name[:50]}")
                findings_status = "WARNING"
        if malformed_risks:
            missing_fields.append("rugcheck_malformed_risk_entry")
            if findings_status == "CLEAR":
                findings_status = "UNKNOWN"
    else:
        missing_fields.append("rugcheck_risks_missing")

    return {
        "warnings": list(dict.fromkeys(warnings)),
        "missing_fields": list(dict.fromkeys(missing_fields)),
        "rugcheck_score": rugcheck_score,
        "top10_holders_pct": top10_pct,
        "holder_classification_available": holder_classification_available,
        "lp_locked_pct": lp_locked_pct,
        "lp_applicability": lp_applicability,
        "checks": {
            "known_rug_status": rug_status,
            "mint_authority": mint_auth_status,
            "freeze_authority": freeze_auth_status,
            "holder_concentration": holder_status,
            "selected_pool_lp_lock": lp_status,
            "provider_security_findings": findings_status,
        },
    }


def evaluate_jupiter_shield(payload: dict[str, Any], mint: str) -> tuple[bool, list[str]]:
    """Return (valid_structure, warnings) for a Jupiter Ultra Shield payload."""
    details = evaluate_jupiter_shield_detailed(payload, mint)
    return details["valid"], details["warnings"]


def evaluate_jupiter_shield_detailed(payload: dict[str, Any], mint: str) -> dict[str, Any]:
    """Field-level Jupiter Ultra Shield evaluation distinguishing malformed entries from clear checks."""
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
        return {"valid": False, "warnings": [], "malformed_entries": False, "checks": {}}
    raw_warnings = entry.get("warnings")
    if raw_warnings is not None and not isinstance(raw_warnings, list):
        return {"valid": False, "warnings": [], "malformed_entries": True, "checks": {}}

    warnings: list[str] = []
    malformed_entries = False
    mint_auth = _is_revoked_authority_field(entry, "mintAuthority")
    freeze_auth = _is_revoked_authority_field(entry, "freezeAuthority")
    if entry.get("isFrozen") is True:
        warnings.append("Jupiter Shield: token is frozen")
        freeze_auth = True
    if freeze_auth is True:
        warnings.append("Jupiter Shield: freeze authority active")
    if mint_auth is True:
        warnings.append("Jupiter Shield: mint authority active")

    sellability_status = "CLEAR"
    shield_warn_status = "CLEAR"
    for w in raw_warnings or []:
        if isinstance(w, dict):
            w_type = str(w.get("type") or "").upper()
            sev = str(w.get("severity") or "").lower()
            msg = str(w.get("message") or w_type or sev).strip()
            if not msg:
                malformed_entries = True
                continue
            if w_type in _SELLABILITY_SHIELD_TYPES:
                sellability_status = "WARNING"
            if w_type in _CRITICAL_SHIELD_TYPES or sev in ("critical", "danger", "warning", "info"):
                warnings.append(f"Jupiter Shield: {msg[:60]}")
                shield_warn_status = "WARNING"
        elif isinstance(w, str) and w.strip():
            warnings.append(f"Jupiter Shield: {w.strip()[:60]}")
            shield_warn_status = "WARNING"
        else:
            malformed_entries = True

    if malformed_entries and shield_warn_status == "CLEAR":
        shield_warn_status = "UNKNOWN"

    return {
        "valid": True,
        "warnings": list(dict.fromkeys(warnings)),
        "malformed_entries": malformed_entries,
        "checks": {
            "mint_authority": "WARNING" if mint_auth is True else ("CLEAR" if mint_auth is False else "UNKNOWN"),
            "freeze_authority": "WARNING" if freeze_auth is True else ("CLEAR" if freeze_auth is False else "UNKNOWN"),
            "jupiter_shield_warnings": shield_warn_status,
            "token_sellability": sellability_status if not malformed_entries else (
                "WARNING" if sellability_status == "WARNING" else "UNKNOWN"
            ),
        },
    }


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

    def get_cached(
        self,
        mint: str,
        *,
        jup_is_sus: Optional[bool] = None,
        pair_address: Optional[str] = None,
    ) -> Optional[SafetyReport]:
        entry = self._cache.get(mint)
        if not entry:
            return None
        if (time.time() - float(entry["fetched_at"])) > self._config.SAFETY_CACHE_TTL_SECONDS:
            return None
        rep: SafetyReport = entry["report"]
        # Newly received jup_is_sus=True must override a previously cached clear assessment immediately
        if jup_is_sus is True and not any(c.check_id == "jupiter_is_sus" and c.status == "WARNING" for c in rep.checks):
            return None
        if pair_address and rep.selected_pool_address and rep.selected_pool_address != pair_address:
            return None
        return rep

    async def evaluate(
        self,
        client: httpx.AsyncClient,
        mint: str,
        *,
        pair_address: str = "",
        dex_id: str = "",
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
            cached = self.get_cached(mint, jup_is_sus=jup_is_sus, pair_address=pair_address or None)
            if cached is not None:
                return cached

        warnings: list[str] = []
        missing_checks: list[str] = []
        providers_checked: list[str] = []
        rugcheck_score: Optional[float] = None
        top10_pct: Optional[float] = None
        lp_locked_pct: Optional[float] = None
        holder_classified = False
        lp_applicability = "UNKNOWN"

        # 1. RugCheck summary (strictly schema-validated)
        rc_data = await fetch_rugcheck_summary(client, self._config, mint)
        rc_details: dict[str, Any] = {}
        if rc_data is not None and is_valid_rugcheck_schema(rc_data):
            rugcheck_status = "OK"
            providers_checked.append("rugcheck")
            if self._health:
                self._health.record_success("rugcheck")
            rc_details = evaluate_rugcheck_report_detailed(
                rc_data, self._config, pair_address=pair_address, dex_id=dex_id
            )
            warnings.extend(rc_details["warnings"])
            missing_checks.extend(rc_details["missing_fields"])
            rugcheck_score = rc_details["rugcheck_score"]
            top10_pct = rc_details["top10_holders_pct"]
            lp_locked_pct = rc_details["lp_locked_pct"]
            holder_classified = bool(rc_details.get("holder_classification_available"))
            lp_applicability = str(rc_details.get("lp_applicability") or "UNKNOWN")
        else:
            rugcheck_status = "UNAVAILABLE"
            missing_checks.append("rugcheck_unavailable" if rc_data is None else "rugcheck_malformed_schema")
            if self._health:
                self._health.record_error("rugcheck", detail="RugCheck summary unavailable or malformed schema")

        # 2. Jupiter Shield
        shield_payload = prefetched_shield
        if shield_payload is None:
            shield_payload = await self._jupiter.fetch_shield(client, mint)
        sh_details: dict[str, Any] = {"valid": False, "checks": {}}
        if shield_payload is not None:
            sh_details = evaluate_jupiter_shield_detailed(shield_payload, mint)
            if sh_details["valid"]:
                shield_status = "OK"
                providers_checked.append("jupiter_shield")
                if self._health:
                    self._health.record_success("jupiter")
                warnings.extend(sh_details["warnings"])
                if sh_details.get("malformed_entries"):
                    missing_checks.append("jupiter_shield_malformed_warning_entry")
            else:
                shield_status = "UNAVAILABLE"
                missing_checks.append("jupiter_shield_unavailable")
        else:
            shield_status = "UNAVAILABLE"
            missing_checks.append("jupiter_shield_unavailable")

        # 3. Jupiter Token v2 isSus
        if jup_is_sus is True:
            warnings.append("Jupiter Token v2: flagged as suspicious (isSus)")
            providers_checked.append("jupiter_tokens_v2")
            jup_sus_status = "WARNING"
        elif jup_is_sus is False:
            providers_checked.append("jupiter_tokens_v2")
            jup_sus_status = "CLEAR"
        else:
            jup_sus_status = "UNKNOWN"
            missing_checks.append("jupiter_is_sus_unknown")

        # Combine explicit per-check statuses
        rc_c = rc_details.get("checks") or {}
        sh_c = sh_details.get("checks") or {}

        def _combine_auth(rc_s: Optional[str], sh_s: Optional[str]) -> str:
            if rc_s == "WARNING" or sh_s == "WARNING":
                return "WARNING"
            if rc_s == "CLEAR" or sh_s == "CLEAR":
                return "CLEAR"
            if rugcheck_status == "UNAVAILABLE" and shield_status == "UNAVAILABLE":
                return "UNAVAILABLE"
            return "UNKNOWN"

        checks: list[RiskCheckResult] = [
            RiskCheckResult(
                check_id="mint_authority",
                label="Mint Authority",
                status=_combine_auth(rc_c.get("mint_authority"), sh_c.get("mint_authority")),  # type: ignore[arg-type]
                severity="CRITICAL" if _combine_auth(rc_c.get("mint_authority"), sh_c.get("mint_authority")) == "WARNING" else "NONE",
                provider="rugcheck/jupiter_shield",
                detail="Mint authority revoked" if _combine_auth(rc_c.get("mint_authority"), sh_c.get("mint_authority")) == "CLEAR" else (
                    "Mint authority is active" if _combine_auth(rc_c.get("mint_authority"), sh_c.get("mint_authority")) == "WARNING" else "Mint authority field missing or provider unavailable"
                ),
                observed_at=now_iso,
            ),
            RiskCheckResult(
                check_id="freeze_authority",
                label="Freeze Authority",
                status=_combine_auth(rc_c.get("freeze_authority"), sh_c.get("freeze_authority")),  # type: ignore[arg-type]
                severity="CRITICAL" if _combine_auth(rc_c.get("freeze_authority"), sh_c.get("freeze_authority")) == "WARNING" else "NONE",
                provider="rugcheck/jupiter_shield",
                detail="Freeze authority revoked" if _combine_auth(rc_c.get("freeze_authority"), sh_c.get("freeze_authority")) == "CLEAR" else (
                    "Freeze authority is active" if _combine_auth(rc_c.get("freeze_authority"), sh_c.get("freeze_authority")) == "WARNING" else "Freeze authority field missing or provider unavailable"
                ),
                observed_at=now_iso,
            ),
            RiskCheckResult(
                check_id="known_rug_status",
                label="Known Rug Status",
                status=rc_c.get("known_rug_status", "UNAVAILABLE" if rugcheck_status == "UNAVAILABLE" else "UNKNOWN"),  # type: ignore[arg-type]
                severity="CRITICAL" if rc_c.get("known_rug_status") == "WARNING" else "NONE",
                provider="rugcheck",
                detail="Not flagged as rugged" if rc_c.get("known_rug_status") == "CLEAR" else (
                    "Flagged as rugged" if rc_c.get("known_rug_status") == "WARNING" else "RugCheck status unavailable"
                ),
                observed_at=now_iso,
            ),
            RiskCheckResult(
                check_id="holder_concentration",
                label="Top-10 Holder Concentration",
                status=rc_c.get("holder_concentration", "UNAVAILABLE" if rugcheck_status == "UNAVAILABLE" else "UNKNOWN"),  # type: ignore[arg-type]
                severity="WARNING" if rc_c.get("holder_concentration") == "WARNING" else "NONE",
                provider="rugcheck",
                value=top10_pct,
                detail=(
                    f"Top-10 holders: {top10_pct:.1f}% ({'classified' if holder_classified else 'unclassified; may include pool/program accounts'})"
                    if top10_pct is not None
                    else "Holder distribution unavailable"
                ),
                observed_at=now_iso,
            ),
            RiskCheckResult(
                check_id="selected_pool_lp_lock",
                label="Selected-Pool LP Lock",
                status=rc_c.get("selected_pool_lp_lock", "UNAVAILABLE" if rugcheck_status == "UNAVAILABLE" else "UNKNOWN"),  # type: ignore[arg-type]
                severity="WARNING" if rc_c.get("selected_pool_lp_lock") == "WARNING" else "NONE",
                provider="rugcheck",
                value=lp_locked_pct,
                pool_address=pair_address or None,
                detail=(
                    f"Selected pool LP locked: {lp_locked_pct:.1f}%"
                    if lp_locked_pct is not None
                    else ("Conventional LP lock not applicable to this pool type" if lp_applicability == "NOT_APPLICABLE" else "Selected pool LP lock not reported")
                ),
                observed_at=now_iso,
            ),
            RiskCheckResult(
                check_id="jupiter_is_sus",
                label="Jupiter Suspicious Flag",
                status=jup_sus_status,  # type: ignore[arg-type]
                severity="CRITICAL" if jup_sus_status == "WARNING" else "NONE",
                provider="jupiter_tokens_v2",
                detail="Not flagged as suspicious" if jup_sus_status == "CLEAR" else (
                    "Flagged as suspicious (isSus)" if jup_sus_status == "WARNING" else "Jupiter Token v2 isSus metadata unavailable"
                ),
                observed_at=now_iso,
            ),
            RiskCheckResult(
                check_id="jupiter_shield_warnings",
                label="Jupiter Shield Warnings",
                status=sh_c.get("jupiter_shield_warnings", "UNAVAILABLE" if shield_status == "UNAVAILABLE" else "UNKNOWN"),  # type: ignore[arg-type]
                severity="WARNING" if sh_c.get("jupiter_shield_warnings") == "WARNING" else "NONE",
                provider="jupiter_shield",
                detail="No Shield warnings reported" if sh_c.get("jupiter_shield_warnings") == "CLEAR" else (
                    "Jupiter Shield warnings present" if sh_c.get("jupiter_shield_warnings") == "WARNING" else "Jupiter Shield unavailable or malformed"
                ),
                observed_at=now_iso,
            ),
            RiskCheckResult(
                check_id="token_sellability",
                label="Token Sellability",
                status=sh_c.get("token_sellability", "UNAVAILABLE" if shield_status == "UNAVAILABLE" else "UNKNOWN"),  # type: ignore[arg-type]
                severity="CRITICAL" if sh_c.get("token_sellability") == "WARNING" else "NONE",
                provider="jupiter_shield",
                detail="No sellability warnings" if sh_c.get("token_sellability") == "CLEAR" else (
                    "Sellability/honeypot warning reported" if sh_c.get("token_sellability") == "WARNING" else "Sellability check unavailable"
                ),
                observed_at=now_iso,
            ),
            RiskCheckResult(
                check_id="provider_security_findings",
                label="Provider Security Findings",
                status=rc_c.get("provider_security_findings", "UNAVAILABLE" if rugcheck_status == "UNAVAILABLE" else "UNKNOWN"),  # type: ignore[arg-type]
                severity="WARNING" if rc_c.get("provider_security_findings") == "WARNING" else "NONE",
                provider="rugcheck",
                detail="No critical RugCheck risk entries" if rc_c.get("provider_security_findings") == "CLEAR" else (
                    "RugCheck reported security risks" if rc_c.get("provider_security_findings") == "WARNING" else "RugCheck findings unavailable or malformed"
                ),
                observed_at=now_iso,
            ),
        ]

        dedup_warnings = list(dict.fromkeys(warnings))
        dedup_missing = list(dict.fromkeys(missing_checks))
        transient_error = rugcheck_status == "UNAVAILABLE" and shield_status == "UNAVAILABLE"

        applicable_checks = [c for c in checks if c.status != "NOT_APPLICABLE"]
        resolved_checks = [c for c in applicable_checks if c.status in ("CLEAR", "WARNING")]
        coverage_pct = round((len(resolved_checks) / max(1, len(applicable_checks))) * 100.0, 1)

        has_unresolved = any(c.status in ("UNKNOWN", "UNAVAILABLE", "STALE") for c in applicable_checks)
        status: SafetyStatus
        display_label: str
        if dedup_warnings or any(c.status == "WARNING" for c in checks):
            status = "WARNINGS"
            display_label = "Warnings detected"
        elif rugcheck_status == "OK" and shield_status == "OK" and not has_unresolved:
            status = "NO_DETECTED_WARNINGS"
            display_label = "No detected warnings"
        elif rugcheck_status == "OK" or shield_status == "OK":
            status = "PARTIAL"
            display_label = "No detected warnings (partial coverage)"
        else:
            status = "UNKNOWN"
            display_label = "Safety unknown"

        report = SafetyReport(
            mint=mint,
            status=status,
            display_label=display_label,
            passed=(status == "NO_DETECTED_WARNINGS"),
            reasons=dedup_warnings,
            warnings=dedup_warnings,
            missing_checks=dedup_missing,
            checks=checks,
            coverage_pct=coverage_pct,
            holder_classification_available=holder_classified,
            selected_pool_address=pair_address or None,
            lp_lock_applicability=lp_applicability,  # type: ignore[arg-type]
            providers_checked=list(dict.fromkeys(providers_checked)),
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

"""Runtime provider health tracker distinguishing configured vs. verified operational states.

Never labels a provider 'connected' solely because its API key is present.
States: unconfigured | not_tested | connected | degraded | rate_limited | unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from chibi.domain.models import ProviderRuntimeState, ProviderStatus


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class _ProviderRecord:
    last_success_at: Optional[str] = None
    last_error_at: Optional[str] = None
    last_error: Optional[str] = None
    last_status_code: Optional[int] = None
    success_count: int = 0
    error_count: int = 0
    rate_limit_count: int = 0
    consecutive_errors: int = 0


class ProviderHealthTracker:
    """In-memory runtime health registry for all market data providers."""

    def __init__(self) -> None:
        self._records: dict[str, _ProviderRecord] = {}

    def _rec(self, provider: str) -> _ProviderRecord:
        key = provider.lower()
        if key not in self._records:
            self._records[key] = _ProviderRecord()
        return self._records[key]

    def record_success(self, provider: str, *, status_code: int = 200) -> None:
        r = self._rec(provider)
        r.last_success_at = _utc_now_iso()
        r.last_status_code = int(status_code)
        r.success_count += 1
        r.consecutive_errors = 0

    def record_rate_limit(self, provider: str, *, detail: str = "HTTP 429 rate limited") -> None:
        r = self._rec(provider)
        r.last_error_at = _utc_now_iso()
        r.last_error = detail
        r.last_status_code = 429
        r.rate_limit_count += 1
        r.error_count += 1
        r.consecutive_errors += 1

    def record_error(
        self,
        provider: str,
        *,
        detail: str,
        status_code: Optional[int] = None,
    ) -> None:
        r = self._rec(provider)
        r.last_error_at = _utc_now_iso()
        r.last_error = detail[:200]
        r.last_status_code = status_code
        r.error_count += 1
        r.consecutive_errors += 1

    def resolve_state(
        self,
        provider: str,
        *,
        configured: bool,
        backoff_active: bool = False,
        budget_exhausted: bool = False,
    ) -> ProviderRuntimeState:
        """Determine honest runtime state without conflating configuration with connectivity."""
        if not configured:
            return "unconfigured"
        if backoff_active or budget_exhausted:
            return "rate_limited"
        r = self._rec(provider)
        if r.success_count == 0 and r.error_count == 0:
            return "not_tested"
        if r.consecutive_errors >= 3 and r.success_count == 0:
            return "unavailable"
        if r.consecutive_errors >= 3:
            return "degraded"
        if r.consecutive_errors > 0:
            return "unavailable" if r.success_count == 0 else "degraded"
        return "connected"

    def build_status(
        self,
        *,
        name: str,
        configured: bool,
        requires_api_key: bool,
        base_url: str,
        backoff_active: bool = False,
        budget_exhausted: bool = False,
        capabilities: Optional[list[str]] = None,
        telemetry: Optional[dict[str, Any]] = None,
    ) -> ProviderStatus:
        r = self._rec(name)
        state = self.resolve_state(
            name,
            configured=configured,
            backoff_active=backoff_active,
            budget_exhausted=budget_exhausted,
        )
        return ProviderStatus(
            name=name,
            state=state,
            configured=configured,
            requires_api_key=requires_api_key,
            base_url=base_url,
            backoff_active=backoff_active,
            last_success_at=r.last_success_at,
            last_error_at=r.last_error_at,
            last_error=r.last_error,
            last_status_code=r.last_status_code,
            success_count=r.success_count,
            error_count=r.error_count,
            rate_limit_count=r.rate_limit_count,
            capabilities=list(capabilities or []),
            telemetry=dict(telemetry or {}),
        )

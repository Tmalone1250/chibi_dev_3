"""Shared OHLCV candle models, provenance validation, and HTTP retry-after utilities."""

from __future__ import annotations

import email.utils
import math
import time
from dataclasses import dataclass, field
from datetime import timezone
from typing import Literal, Optional

ELIGIBLE_OHLCV_SOURCES = frozenset(
    {
        "network_200",
        "cache_fresh",
        "birdeye_200",
        "birdeye_cache_fresh",
        "pre_attached_verified",
    }
)


@dataclass
class Candle:
    timestamp: float
    open: float
    high: float
    low: float
    close: float
    volume: float
    state: Literal["CLOSED", "FORMING"] = "CLOSED"


@dataclass
class OhlcvFetchResult:
    candles: list[Candle] = field(default_factory=list)
    timeframe: str = "5m"
    source: str = "unavailable"
    last_status: int = 0
    last_ok_at: Optional[float] = None
    error: Optional[str] = None
    requested_limit: int = 0


def parse_retry_after_seconds(raw_value: Optional[str], *, now_epoch: Optional[float] = None) -> Optional[float]:
    """Parse RFC 7231 Retry-After header supporting both delta-seconds and HTTP-date."""
    if not raw_value:
        return None
    val = raw_value.strip()
    if not val:
        return None
    try:
        secs = float(val)
        if math.isfinite(secs) and secs > 0:
            return min(3600.0, secs)
        return None
    except ValueError:
        pass

    try:
        dt = email.utils.parsedate_to_datetime(val)
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ref_now = now_epoch if (now_epoch is not None and now_epoch > 1e9) else time.time()
        delta = dt.timestamp() - ref_now
        if math.isfinite(delta) and delta > 0:
            return min(3600.0, delta)
    except Exception:
        return None
    return None


def normalize_and_filter_candles(
    candles: list[Candle],
    *,
    bar_seconds: int,
    decision_ts: Optional[float] = None,
) -> list[Candle]:
    """Analytical path: strip forming/unclosed candles (timestamp + bar_seconds > decision_ts) and sort ascending."""
    now = time.time() if decision_ts is None else decision_ts
    by_ts: dict[int, Candle] = {}
    for c in candles:
        if (c.timestamp + bar_seconds) <= now:
            ts_int = int(c.timestamp)
            by_ts[ts_int] = Candle(
                timestamp=float(ts_int),
                open=c.open,
                high=c.high,
                low=c.low,
                close=c.close,
                volume=c.volume,
                state="CLOSED",
            )
    return [by_ts[k] for k in sorted(by_ts)]


def prepare_visual_candles(
    candles: list[Candle],
    *,
    bar_seconds: int,
    now_ts: Optional[float] = None,
) -> list[Candle]:
    """Visual chart path: preserve validated closed candles plus at most the current forming candle.

    - Aligns and deduplicates by UTC candle-open timestamp.
    - Labels candles with (timestamp + bar_seconds) <= now as CLOSED.
    - Labels the active bucket candle (timestamp <= now < timestamp + bar_seconds) as FORMING.
    - Rejects future timestamps beyond a small 5s clock-skew tolerance.
    """
    now = time.time() if now_ts is None else now_ts
    by_ts: dict[int, Candle] = {}
    for c in candles:
        ts_int = int(c.timestamp)
        if ts_int <= 0 or ts_int > (now + 5.0):
            continue
        state: Literal["CLOSED", "FORMING"] = "CLOSED" if (ts_int + bar_seconds) <= now else "FORMING"
        by_ts[ts_int] = Candle(
            timestamp=float(ts_int),
            open=c.open,
            high=c.high,
            low=c.low,
            close=c.close,
            volume=c.volume,
            state=state,
        )
    return [by_ts[k] for k in sorted(by_ts)]


def evaluate_ohlcv_provenance(
    result: OhlcvFetchResult,
    *,
    max_cache_age_seconds: float = 90.0,
    now_ts: Optional[float] = None,
) -> tuple[bool, str]:
    """Fail-closed provenance check for OHLCV data."""
    if result.source not in ELIGIBLE_OHLCV_SOURCES:
        return False, f"ineligible_source:{result.source}"
    if result.last_status != 200:
        return False, f"bad_status:{result.last_status}"
    if result.last_ok_at is None:
        return False, "missing_timestamp"
    now = time.time() if now_ts is None else now_ts
    if result.last_ok_at > (now + 5.0):
        return False, "future_timestamp"
    if (now - result.last_ok_at) > max_cache_age_seconds:
        return False, "stale_ohlcv"
    return True, "ok"

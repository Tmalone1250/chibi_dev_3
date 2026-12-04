"""Bounded in-memory pool-bound market trajectory store & descriptive market-state classifier."""

from __future__ import annotations

import math
import time
from collections import deque
from typing import Any, Optional

MAX_SNAPSHOT_MINTS = 250


def _horizon_pct(
    series: list[tuple[float, float]],
    *,
    now_ts: float,
    horizon_seconds: float,
    tolerance_seconds: float,
) -> Optional[float]:
    """Return % price change over `horizon_seconds` from real timestamped points without fabricating data."""
    if len(series) < 2:
        return None
    latest_ts, latest_px = series[-1]
    if latest_px <= 0 or (now_ts - latest_ts) > 180.0:
        return None
    target_ts = latest_ts - horizon_seconds
    best_px: Optional[float] = None
    best_dist = float("inf")
    for ts, px in series[:-1]:
        if px <= 0:
            continue
        dist = abs(ts - target_ts)
        if dist <= tolerance_seconds and dist < best_dist:
            best_dist = dist
            best_px = px
    if best_px is None or best_px <= 0:
        return None
    return round(((latest_px - best_px) / best_px) * 100.0, 2)


def classify_market_state(features: dict[str, Any]) -> str:
    """Classify descriptive market state for transparent market intelligence."""
    snap_count = int(features.get("snapshot_count") or 0)
    has_candles = bool(features.get("has_genuine_candles"))
    has_tx = bool(features.get("has_tx_events"))
    if snap_count < 2 and not has_candles:
        return "INSUFFICIENT_EVIDENCE"

    p5 = features.get("price_change_5m_pct")
    p1 = features.get("price_change_1m_pct")
    p15 = features.get("price_change_15m_pct")
    vol_chg = features.get("sampled_vol_1h_change_pct")
    imbal = features.get("buy_sell_imbalance")
    lg_sell_cnt = int(features.get("large_sell_count") or 0)
    dist_hi = features.get("dist_from_recent_high_pct")
    pb_cnt = int(features.get("pullback_count") or 0)
    recov = features.get("recovery_from_low_pct")

    if has_tx and imbal is not None and imbal <= -0.25 and (lg_sell_cnt >= 2 or (p5 is not None and p5 < 0)):
        return "DISTRIBUTION"
    if p5 is not None and p5 <= -15.0 and (imbal is None or imbal < 0.0):
        return "DISTRIBUTION"

    if p5 is not None and p5 >= 40.0 and (dist_hi is None or dist_hi >= -2.0):
        return "OVEREXTENDED"
    if p15 is not None and p15 >= 90.0 and (dist_hi is None or dist_hi >= -2.5):
        return "OVEREXTENDED"

    if pb_cnt >= 1 and recov is not None and recov >= 4.0 and (p5 is None or p5 >= 3.0) and (imbal is None or imbal > 0.05):
        return "CONTINUATION"
    if p15 is not None and 12.0 <= p15 < 90.0 and (p5 is not None and 3.0 <= p5 < 40.0) and (imbal is None or imbal > 0.05):
        return "CONTINUATION"

    vol_rising = (vol_chg is not None and vol_chg >= 20.0) or (features.get("vol_accel_x") or 0.0) >= 1.5
    px_rising = (p1 is not None and p1 >= 2.0) or (p5 is not None and 4.0 <= p5 < 35.0)
    if vol_rising and px_rising and (imbal is None or imbal >= 0.0):
        return "EARLY_EXPANSION"

    if (p5 is not None and p5 > 0.5) or (vol_chg is not None and vol_chg >= 10.0) or (has_tx and (imbal or 0.0) > 0.10):
        return "EMERGING"

    return "DORMANT"


class MarketSnapshotStore:
    """Stores bounded rolling pool-specific observations, Birdeye tx/holder enrichment, and 1m candle summaries."""

    def __init__(self, *, max_points_per_mint: int = 45, max_mints: int = MAX_SNAPSHOT_MINTS) -> None:
        self._max_points = max(2, int(max_points_per_mint))
        self._max_mints = max(10, int(max_mints))
        self._series: dict[tuple[str, str], deque[dict[str, Any]]] = {}
        self._trades: dict[tuple[str, str], dict[str, Any]] = {}
        self._holders: dict[str, dict[str, Any]] = {}
        self._ohlcv_1m: dict[tuple[str, str], dict[str, Any]] = {}

    def record(
        self,
        mint: str,
        *,
        pair_address: str,
        market_data_source: str = "dexscreener_pinned_pair",
        price_usd: float,
        market_cap_usd: float,
        liquidity_usd: float,
        volume_1h_usd: float,
        volume_5m_usd: float,
        buys_5m: int,
        sells_5m: int,
        ts: Optional[float] = None,
    ) -> None:
        if not mint or not pair_address or market_cap_usd <= 0 or liquidity_usd <= 0:
            return
        now = time.time() if ts is None else ts
        key = (mint, pair_address)
        buf = self._series.get(key)
        if buf is not None and buf and buf[-1].get("source") != market_data_source:
            buf = None
        if buf is None:
            if len(self._series) >= self._max_mints:
                oldest_key = min(
                    self._series.keys(),
                    key=lambda k: float(self._series[k][-1]["ts"]) if self._series[k] else 0.0,
                )
                self._series.pop(oldest_key, None)
                self._trades.pop(oldest_key, None)
                self._ohlcv_1m.pop(oldest_key, None)
            buf = deque(maxlen=self._max_points)
            self._series[key] = buf
        if buf and (now - float(buf[-1]["ts"])) < 5.0:
            return
        total_5m = buys_5m + sells_5m
        buf.append(
            {
                "ts": now,
                "source": market_data_source,
                "price_usd": price_usd,
                "mc_usd": market_cap_usd,
                "liq_usd": liquidity_usd,
                "vol_1h_usd": volume_1h_usd,
                "vol_5m_usd": volume_5m_usd,
                "buy_ratio_5m": (buys_5m / total_5m) if total_5m > 0 else None,
            }
        )

    def record_birdeye_trades(
        self,
        mint: str,
        *,
        pair_address: str,
        trade_summary: dict[str, Any],
    ) -> None:
        if mint and pair_address and isinstance(trade_summary, dict):
            self._trades[(mint, pair_address)] = dict(trade_summary)

    def record_birdeye_holders(
        self,
        mint: str,
        *,
        holder_summary: dict[str, Any],
    ) -> None:
        if mint and isinstance(holder_summary, dict):
            self._holders[mint] = dict(holder_summary)

    def record_ohlcv_summary(
        self,
        mint: str,
        *,
        pair_address: str,
        candles_1m: list[Any],
        now_ts: Optional[float] = None,
    ) -> None:
        if not mint or not pair_address or not candles_1m:
            return
        now = time.time() if now_ts is None else now_ts
        closes = [float(c.close) for c in candles_1m if float(c.close) > 0]
        highs = [float(c.high) for c in candles_1m if float(c.high) > 0]
        lows = [float(c.low) for c in candles_1m if float(c.low) > 0]
        if not closes:
            return
        latest = closes[-1]
        recent_high = max(highs[-30:]) if highs else latest
        recent_low = min(lows[-30:]) if lows else latest
        dist_hi = round(((latest - recent_high) / recent_high) * 100.0, 2) if recent_high > 0 else None
        recov_lo = round(((latest - recent_low) / recent_low) * 100.0, 2) if recent_low > 0 else None

        p1 = round(((closes[-1] - closes[-2]) / closes[-2]) * 100.0, 2) if len(closes) >= 2 else None
        p5 = round(((closes[-1] - closes[-6]) / closes[-6]) * 100.0, 2) if len(closes) >= 6 else None
        p15 = round(((closes[-1] - closes[-16]) / closes[-16]) * 100.0, 2) if len(closes) >= 16 else None

        pullbacks = 0
        running_max = closes[0]
        in_pullback = False
        for px in closes[1:]:
            if px > running_max:
                if in_pullback:
                    pullbacks += 1
                    in_pullback = False
                running_max = px
            elif running_max > 0 and ((px - running_max) / running_max) <= -0.04:
                in_pullback = True

        self._ohlcv_1m[(mint, pair_address)] = {
            "ts": now,
            "candle_count": len(closes),
            "price_change_1m_pct": p1,
            "price_change_5m_pct": p5,
            "price_change_15m_pct": p15,
            "dist_from_recent_high_pct": dist_hi,
            "recovery_from_low_pct": recov_lo,
            "pullback_count": pullbacks,
        }

    def summarize(
        self,
        mint: str,
        *,
        pair_address: str,
        fallback_vol_5m_usd: float = 0.0,
        fallback_vol_1h_usd: float = 0.0,
        fallback_price_change_5m_pct: Optional[float] = None,
        now_ts: Optional[float] = None,
    ) -> dict[str, Any]:
        """Return descriptive trajectory & market state summary for (mint, pair_address)."""
        now = time.time() if now_ts is None else now_ts
        key = (mint, pair_address)
        buf = list(self._series.get(key) or ())
        ohlcv = self._ohlcv_1m.get(key)
        trades = self._trades.get(key)
        holders = self._holders.get(mint)

        series_px = [(float(pt["ts"]), float(pt["price_usd"])) for pt in buf if float(pt.get("price_usd") or 0) > 0]
        p1 = (ohlcv or {}).get("price_change_1m_pct")
        if p1 is None:
            p1 = _horizon_pct(series_px, now_ts=now, horizon_seconds=60.0, tolerance_seconds=45.0)
        p5 = (ohlcv or {}).get("price_change_5m_pct")
        if p5 is None:
            p5 = _horizon_pct(series_px, now_ts=now, horizon_seconds=300.0, tolerance_seconds=120.0)
        if p5 is None:
            p5 = fallback_price_change_5m_pct
        p15 = (ohlcv or {}).get("price_change_15m_pct")
        if p15 is None:
            p15 = _horizon_pct(series_px, now_ts=now, horizon_seconds=900.0, tolerance_seconds=240.0)

        sampled_vol_1h_change_pct: Optional[float] = None
        excess_liq_change_pct: Optional[float] = None
        if len(buf) >= 2:
            first, last = buf[0], buf[-1]
            v0 = float(first.get("vol_1h_usd") or 0.0)
            v1 = float(last.get("vol_1h_usd") or 0.0)
            if v0 > 0:
                sampled_vol_1h_change_pct = round(((v1 - v0) / v0) * 100.0, 2)
            l0 = float(first.get("liq_usd") or 0.0)
            l1 = float(last.get("liq_usd") or 0.0)
            px0 = float(first.get("price_usd") or 0.0)
            px1 = float(last.get("price_usd") or 0.0)
            if l0 > 0 and px0 > 0 and px1 > 0:
                expected_amm_liq = l0 * math.sqrt(px1 / px0)
                if expected_amm_liq > 0:
                    excess_liq_change_pct = round(((l1 - expected_amm_liq) / expected_amm_liq) * 100.0, 2)

        vol_accel_x = round((fallback_vol_5m_usd * 12.0) / max(fallback_vol_1h_usd, 1.0), 2) if fallback_vol_1h_usd > 0 else 0.0

        features: dict[str, Any] = {
            "snapshot_count": len(buf),
            "has_genuine_candles": bool(ohlcv and (ohlcv.get("candle_count") or 0) >= 3),
            "has_tx_events": bool(trades and (trades.get("total_swaps") or 0) > 0),
            "price_change_1m_pct": p1,
            "price_change_5m_pct": p5,
            "price_change_15m_pct": p15,
            "sampled_vol_1h_change_pct": sampled_vol_1h_change_pct,
            "excess_liq_change_pct": excess_liq_change_pct,
            "vol_accel_x": vol_accel_x,
            "dist_from_recent_high_pct": (ohlcv or {}).get("dist_from_recent_high_pct"),
            "recovery_from_low_pct": (ohlcv or {}).get("recovery_from_low_pct"),
            "pullback_count": int((ohlcv or {}).get("pullback_count") or 0),
            "buy_sell_imbalance": (trades or {}).get("buy_sell_imbalance"),
            "distinct_buyers": (trades or {}).get("distinct_buyers"),
            "distinct_sellers": (trades or {}).get("distinct_sellers"),
            "large_sell_count": int((trades or {}).get("large_sell_count") or 0),
            "top10_holder_pct": (holders or {}).get("top10_holder_pct"),
        }
        features["market_state"] = classify_market_state(features)
        return features

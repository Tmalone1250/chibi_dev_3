"""Bounded in-memory pool-bound market trajectory store & descriptive market-state classifier."""

from __future__ import annotations

import math
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

from chibi.clients.ohlcv import Candle

MAX_SNAPSHOT_MINTS = 250

_CONSTANT_PRODUCT_DEX_IDS = frozenset({"raydium", "pumpswap", "pumpfun", "raydium_amm"})
_CONCENTRATED_OR_CUSTOM_DEX_SUBSTRINGS = ("clmm", "dlmm", "whirlpool", "orca", "meteora", "cpmm_cl")


def _ts_to_iso(ts: Optional[float]) -> Optional[str]:
    if ts is None or ts <= 0:
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()
    except Exception:
        return None


def _iso_to_ts(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        return v if v > 0 and math.isfinite(v) else None
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val.strip())
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            return None
    return None


def _is_constant_product_amm(dex_id: str) -> bool:
    d = (dex_id or "").strip().lower()
    if not d:
        return False
    if any(sub in d for sub in _CONCENTRATED_OR_CUSTOM_DEX_SUBSTRINGS):
        return False
    return d in _CONSTANT_PRODUCT_DEX_IDS


def _horizon_pct(
    series: list[tuple[float, float]],
    *,
    now_ts: float,
    horizon_seconds: float,
    tolerance_seconds: float,
    max_latest_age_seconds: float = 180.0,
) -> Optional[float]:
    """Return % price change over `horizon_seconds` from real timestamped points without fabricating data."""
    if len(series) < 2:
        return None
    latest_ts, latest_px = series[-1]
    if latest_px <= 0 or (now_ts - latest_ts) > max_latest_age_seconds:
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
    snap_count = int(features.get("fresh_snapshot_count") if features.get("fresh_snapshot_count") is not None else (features.get("snapshot_count") or 0))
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
        self._enrichment_errors: dict[tuple[str, str, str], dict[str, Any]] = {}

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

    def record_enrichment_status(
        self,
        mint: str,
        *,
        pair_address: str,
        category: str,
        provider: str,
        reason: str,
        now_ts: Optional[float] = None,
    ) -> None:
        if not mint or not pair_address or not category:
            return
        now = time.time() if now_ts is None else now_ts
        self._enrichment_errors[(mint, pair_address, category)] = {
            "provider": provider,
            "reason": reason,
            "ts": now,
        }

    def record_birdeye_trades(
        self,
        mint: str,
        *,
        pair_address: str,
        trade_summary: dict[str, Any],
    ) -> None:
        if mint and pair_address and isinstance(trade_summary, dict):
            stored = dict(trade_summary)
            # Ensure consistent field contract
            tx_cnt = int(stored.get("tx_count") or stored.get("total_swaps") or 0)
            stored["tx_count"] = tx_cnt
            stored["total_swaps"] = tx_cnt
            self._trades[(mint, pair_address)] = stored
            self._enrichment_errors.pop((mint, pair_address, "pair_trades"), None)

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
        fetched_at: Optional[float] = None,
        expected_candles: int = 60,
        source: str = "birdeye_200",
        provenance_ok: bool = True,
        unavailable_reason: Optional[str] = None,
        now_ts: Optional[float] = None,
    ) -> None:
        if not mint or not pair_address:
            return
        now = time.time() if now_ts is None else now_ts
        fetch_ts = fetched_at if fetched_at is not None else now

        if not provenance_ok or not candles_1m:
            self._ohlcv_1m[(mint, pair_address)] = {
                "ts": fetch_ts,
                "fetched_at": fetch_ts,
                "source": source,
                "provenance_ok": False,
                "unavailable_reason": unavailable_reason or "insufficient_candle_coverage",
                "candle_count": 0,
                "expected_candles": expected_candles,
                "coverage_pct": 0.0,
                "candle_gap_count": 0,
                "latest_candle_ts": None,
                "earliest_candle_ts": None,
                "price_change_1m_pct": None,
                "price_change_5m_pct": None,
                "price_change_15m_pct": None,
                "dist_from_recent_high_pct": None,
                "recovery_from_low_pct": None,
                "pullback_count": 0,
            }
            return

        # Strict closed-candle validation: finite positive OHLC, ascending unique timestamps, (ts + 60) <= now
        by_ts: dict[int, Candle] = {}
        for c in candles_1m:
            try:
                ts_val = float(c.timestamp)
                o = float(c.open)
                h = float(c.high)
                lo = float(c.low)
                cl = float(c.close)
                vol = float(c.volume)
            except (AttributeError, TypeError, ValueError):
                continue
            if not (math.isfinite(ts_val) and math.isfinite(o) and math.isfinite(h) and math.isfinite(lo) and math.isfinite(cl) and math.isfinite(vol)):
                continue
            if ts_val <= 0 or min(o, h, lo, cl) <= 0.0 or vol < 0.0:
                continue
            if h < max(o, cl, lo) or lo > min(o, cl, h):
                continue
            if getattr(c, "state", "CLOSED") == "FORMING":
                continue
            ts_int = int(ts_val)
            if (ts_int + 60) > now:
                continue
            by_ts[ts_int] = Candle(
                timestamp=float(ts_int),
                open=o,
                high=h,
                low=lo,
                close=cl,
                volume=vol,
                state="CLOSED",
            )

        sorted_ts = sorted(by_ts.keys())
        closed = [by_ts[k] for k in sorted_ts]
        if not closed:
            self._ohlcv_1m[(mint, pair_address)] = {
                "ts": fetch_ts,
                "fetched_at": fetch_ts,
                "source": source,
                "provenance_ok": False,
                "unavailable_reason": "no_closed_candles",
                "candle_count": 0,
                "expected_candles": expected_candles,
                "coverage_pct": 0.0,
                "candle_gap_count": 0,
                "latest_candle_ts": None,
                "earliest_candle_ts": None,
                "price_change_1m_pct": None,
                "price_change_5m_pct": None,
                "price_change_15m_pct": None,
                "dist_from_recent_high_pct": None,
                "recovery_from_low_pct": None,
                "pullback_count": 0,
            }
            return

        # Count gaps between consecutive closed 1m candles
        gap_count = 0
        for prev_ts, cur_ts in zip(sorted_ts, sorted_ts[1:]):
            diff = cur_ts - prev_ts
            if diff > 60:
                gap_count += max(1, (diff // 60) - 1)

        px_series = [(c.timestamp, c.close) for c in closed]
        closes = [c.close for c in closed]
        highs = [c.high for c in closed]
        lows = [c.low for c in closed]
        latest = closes[-1]
        recent_high = max(highs[-30:]) if highs else latest
        recent_low = min(lows[-30:]) if lows else latest
        dist_hi = round(((latest - recent_high) / recent_high) * 100.0, 2) if recent_high > 0 else None
        recov_lo = round(((latest - recent_low) / recent_low) * 100.0, 2) if recent_low > 0 else None

        # Timestamp-accurate momentum (never assume consecutive array indices are consecutive 1m bars)
        p1 = _horizon_pct(px_series, now_ts=now, horizon_seconds=60.0, tolerance_seconds=30.0, max_latest_age_seconds=240.0)
        p5 = _horizon_pct(px_series, now_ts=now, horizon_seconds=300.0, tolerance_seconds=60.0, max_latest_age_seconds=240.0)
        p15 = _horizon_pct(px_series, now_ts=now, horizon_seconds=900.0, tolerance_seconds=120.0, max_latest_age_seconds=240.0)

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

        cov_pct = round(min(100.0, (len(closed) / max(1, expected_candles)) * 100.0), 1)
        self._ohlcv_1m[(mint, pair_address)] = {
            "ts": fetch_ts,
            "fetched_at": fetch_ts,
            "source": source,
            "provenance_ok": True,
            "unavailable_reason": None,
            "candle_count": len(closed),
            "expected_candles": expected_candles,
            "coverage_pct": cov_pct,
            "candle_gap_count": gap_count,
            "earliest_candle_ts": sorted_ts[0],
            "latest_candle_ts": sorted_ts[-1],
            "price_change_1m_pct": p1,
            "price_change_5m_pct": p5,
            "price_change_15m_pct": p15,
            "dist_from_recent_high_pct": dist_hi,
            "recovery_from_low_pct": recov_lo,
            "pullback_count": pullbacks,
        }
        self._enrichment_errors.pop((mint, pair_address, "ohlcv_1m"), None)

    def has_fresh_enrichment(
        self,
        mint: str,
        pair_address: str,
        *,
        ohlcv_max_age_seconds: float = 120.0,
        txs_max_age_seconds: float = 150.0,
        now_ts: Optional[float] = None,
    ) -> bool:
        """Return True if both OHLCV and pair-trade enrichment are present and fresh."""
        now = time.time() if now_ts is None else now_ts
        key = (mint, pair_address)
        ohlcv = self._ohlcv_1m.get(key)
        trades = self._trades.get(key)
        if not ohlcv or not ohlcv.get("provenance_ok") or int(ohlcv.get("candle_count") or 0) < 3:
            return False
        if (now - float(ohlcv.get("fetched_at") or ohlcv.get("ts") or 0.0)) > ohlcv_max_age_seconds:
            return False
        if not trades or int(trades.get("tx_count") or trades.get("total_swaps") or 0) <= 0:
            return False
        if (now - float(trades.get("fetched_at") or 0.0)) > txs_max_age_seconds:
            return False
        return True

    def summarize(
        self,
        mint: str,
        *,
        pair_address: str,
        dex_id: str = "",
        fallback_vol_5m_usd: float = 0.0,
        fallback_vol_1h_usd: float = 0.0,
        fallback_price_change_5m_pct: Optional[float] = None,
        snapshot_max_age_seconds: float = 180.0,
        ohlcv_max_age_seconds: float = 120.0,
        txs_max_age_seconds: float = 150.0,
        holders_max_age_seconds: float = 600.0,
        now_ts: Optional[float] = None,
    ) -> dict[str, Any]:
        """Return descriptive trajectory, provenance, & market state summary for (mint, pair_address)."""
        now = time.time() if now_ts is None else now_ts
        key = (mint, pair_address)
        raw_buf = list(self._series.get(key) or ())
        fresh_buf = [pt for pt in raw_buf if (now - float(pt.get("ts") or 0.0)) <= snapshot_max_age_seconds]

        ohlcv = self._ohlcv_1m.get(key)
        trades = self._trades.get(key)
        holders = self._holders.get(mint)

        provenance: dict[str, dict[str, Any]] = {}

        # 1. Market snapshot provenance
        if raw_buf:
            latest_snap_ts = float(raw_buf[-1]["ts"])
            snap_age = round(max(0.0, now - latest_snap_ts), 1)
            snap_fresh = snap_age <= snapshot_max_age_seconds
            provenance["market_snapshot"] = {
                "category": "market_snapshot",
                "provider": str(raw_buf[-1].get("source") or "dexscreener_pinned_pair"),
                "mint": mint,
                "pool_address": pair_address,
                "observation_timestamp": _ts_to_iso(latest_snap_ts),
                "fetch_timestamp": _ts_to_iso(latest_snap_ts),
                "observation_window": "rolling_snapshots",
                "cache_age_seconds": snap_age,
                "freshness_status": "FRESH" if snap_fresh else "EXPIRED",
                "coverage": {"total_points": len(raw_buf), "fresh_points": len(fresh_buf)},
                "validation_status": "VALID" if len(fresh_buf) >= 2 else ("PARTIAL" if fresh_buf else "INVALID"),
                "missing_or_unavailable_reason": None if snap_fresh else "snapshot_expired",
            }
        else:
            provenance["market_snapshot"] = {
                "category": "market_snapshot",
                "provider": "dexscreener",
                "mint": mint,
                "pool_address": pair_address,
                "freshness_status": "UNAVAILABLE",
                "validation_status": "UNAVAILABLE",
                "missing_or_unavailable_reason": "no_snapshots_recorded",
            }

        # 2. OHLCV provenance & freshness gating
        ohlcv_usable = False
        if ohlcv is not None:
            ohlcv_fetch_ts = float(ohlcv.get("fetched_at") or ohlcv.get("ts") or 0.0)
            ohlcv_age = round(max(0.0, now - ohlcv_fetch_ts), 1) if ohlcv_fetch_ts > 0 else None
            latest_candle_ts = ohlcv.get("latest_candle_ts")
            candle_age = round(max(0.0, now - float(latest_candle_ts)), 1) if latest_candle_ts else None
            prov_ok = bool(ohlcv.get("provenance_ok"))
            within_age = ohlcv_age is not None and ohlcv_age <= ohlcv_max_age_seconds
            ohlcv_usable = prov_ok and within_age and int(ohlcv.get("candle_count") or 0) >= 3
            if not prov_ok:
                f_status = "UNAVAILABLE"
                v_status = "INVALID" if ohlcv.get("unavailable_reason") else "UNAVAILABLE"
            elif within_age:
                f_status = "FRESH"
                v_status = "VALID" if int(ohlcv.get("candle_gap_count") or 0) == 0 else "PARTIAL"
            else:
                f_status = "EXPIRED"
                v_status = "VALID"
            provenance["ohlcv_1m"] = {
                "category": "ohlcv_1m",
                "provider": "birdeye",
                "mint": mint,
                "pool_address": pair_address,
                "observation_timestamp": _ts_to_iso(latest_candle_ts),
                "fetch_timestamp": _ts_to_iso(ohlcv_fetch_ts),
                "observation_window": f"1m_x{ohlcv.get('expected_candles') or 60}",
                "cache_age_seconds": ohlcv_age,
                "freshness_status": f_status,
                "coverage": {
                    "closed_candles": int(ohlcv.get("candle_count") or 0),
                    "expected_candles": int(ohlcv.get("expected_candles") or 60),
                    "coverage_pct": ohlcv.get("coverage_pct") or 0.0,
                    "candle_gap_count": int(ohlcv.get("candle_gap_count") or 0),
                    "latest_candle_age_seconds": candle_age,
                },
                "validation_status": v_status,
                "missing_or_unavailable_reason": ohlcv.get("unavailable_reason") or (None if within_age else "ohlcv_expired"),
            }
        else:
            err_info = self._enrichment_errors.get((mint, pair_address, "ohlcv_1m"))
            provenance["ohlcv_1m"] = {
                "category": "ohlcv_1m",
                "provider": (err_info or {}).get("provider", "birdeye"),
                "mint": mint,
                "pool_address": pair_address,
                "freshness_status": "UNAVAILABLE",
                "validation_status": "UNAVAILABLE",
                "missing_or_unavailable_reason": (err_info or {}).get("reason", "not_enriched"),
            }

        # 3. Pair trades provenance & freshness gating (fixes tx_count vs total_swaps mismatch)
        trades_usable = False
        if trades is not None:
            tx_cnt = int(trades.get("tx_count") or trades.get("total_swaps") or 0)
            tx_fetch_ts = _iso_to_ts(trades.get("fetched_at"))
            latest_tx_ts = _iso_to_ts(trades.get("latest_tx_at"))
            tx_age = round(max(0.0, now - tx_fetch_ts), 1) if tx_fetch_ts is not None else None
            within_age = tx_age is not None and tx_age <= txs_max_age_seconds
            trades_usable = tx_cnt > 0 and within_age
            f_status = "FRESH" if within_age else ("EXPIRED" if tx_age is not None else "UNKNOWN")
            provenance["pair_trades"] = {
                "category": "pair_trades",
                "provider": "birdeye",
                "mint": mint,
                "pool_address": pair_address,
                "observation_timestamp": trades.get("latest_tx_at"),
                "fetch_timestamp": _ts_to_iso(tx_fetch_ts),
                "observation_window": (
                    f"recent_{tx_cnt}_swaps_over_{trades.get('observation_window_seconds')}s"
                    if trades.get("observation_window_seconds") is not None
                    else f"recent_{tx_cnt}_swaps"
                ),
                "cache_age_seconds": tx_age,
                "freshness_status": f_status,
                "coverage": {
                    "sample_count": tx_cnt,
                    "requested_limit": trades.get("requested_limit"),
                    "is_bounded_sample": bool(trades.get("is_bounded_sample", True)),
                    "observation_window_seconds": trades.get("observation_window_seconds"),
                    "latest_tx_age_seconds": round(max(0.0, now - latest_tx_ts), 1) if latest_tx_ts else None,
                },
                "validation_status": "VALID" if tx_cnt > 0 else "PARTIAL",
                "missing_or_unavailable_reason": None if trades_usable else ("txs_expired" if not within_age else "empty_tx_sample"),
            }
        else:
            err_info = self._enrichment_errors.get((mint, pair_address, "pair_trades"))
            provenance["pair_trades"] = {
                "category": "pair_trades",
                "provider": (err_info or {}).get("provider", "birdeye"),
                "mint": mint,
                "pool_address": pair_address,
                "freshness_status": "UNAVAILABLE",
                "validation_status": "UNAVAILABLE",
                "missing_or_unavailable_reason": (err_info or {}).get("reason", "not_enriched"),
            }

        # 4. Holder distribution provenance (slower-changing structural info)
        holders_usable = False
        if holders is not None:
            h_fetch_ts = _iso_to_ts(holders.get("fetched_at"))
            h_age = round(max(0.0, now - h_fetch_ts), 1) if h_fetch_ts is not None else None
            within_age = h_age is not None and h_age <= holders_max_age_seconds
            holders_usable = within_age and holders.get("top10_holder_pct") is not None
            provenance["token_holders"] = {
                "category": "token_holders",
                "provider": "birdeye",
                "mint": mint,
                "pool_address": pair_address,
                "observation_timestamp": _ts_to_iso(h_fetch_ts),
                "fetch_timestamp": _ts_to_iso(h_fetch_ts),
                "observation_window": "point_in_time",
                "cache_age_seconds": h_age,
                "freshness_status": "FRESH" if within_age else ("EXPIRED" if h_age is not None else "UNKNOWN"),
                "coverage": {
                    "holder_sample_count": holders.get("holder_sample_count"),
                    "top_holders_classified": bool(holders.get("top_holders_classified", False)),
                },
                "validation_status": "VALID" if holders.get("top10_holder_pct") is not None else "PARTIAL",
                "missing_or_unavailable_reason": None if within_age else "holders_expired",
            }

        # Compute current features ONLY from fresh, valid evidence
        active_ohlcv = ohlcv if ohlcv_usable else None
        active_trades = trades if trades_usable else None
        active_holders = holders if holders_usable else None

        series_px = [(float(pt["ts"]), float(pt["price_usd"])) for pt in fresh_buf if float(pt.get("price_usd") or 0) > 0]
        p1 = active_ohlcv.get("price_change_1m_pct") if active_ohlcv else None
        if p1 is None:
            p1 = _horizon_pct(series_px, now_ts=now, horizon_seconds=60.0, tolerance_seconds=45.0, max_latest_age_seconds=snapshot_max_age_seconds)
        p5 = active_ohlcv.get("price_change_5m_pct") if active_ohlcv else None
        if p5 is None:
            p5 = _horizon_pct(series_px, now_ts=now, horizon_seconds=300.0, tolerance_seconds=120.0, max_latest_age_seconds=snapshot_max_age_seconds)
        if p5 is None:
            p5 = fallback_price_change_5m_pct
        p15 = active_ohlcv.get("price_change_15m_pct") if active_ohlcv else None
        if p15 is None:
            p15 = _horizon_pct(series_px, now_ts=now, horizon_seconds=900.0, tolerance_seconds=240.0, max_latest_age_seconds=snapshot_max_age_seconds)

        sampled_vol_1h_change_pct: Optional[float] = None
        observed_liq_change_pct: Optional[float] = None
        excess_liq_change_pct: Optional[float] = None
        liq_assumption_mode = "unavailable"
        if len(fresh_buf) >= 2:
            first, last = fresh_buf[0], fresh_buf[-1]
            v0 = float(first.get("vol_1h_usd") or 0.0)
            v1 = float(last.get("vol_1h_usd") or 0.0)
            if v0 > 0:
                sampled_vol_1h_change_pct = round(((v1 - v0) / v0) * 100.0, 2)
            l0 = float(first.get("liq_usd") or 0.0)
            l1 = float(last.get("liq_usd") or 0.0)
            px0 = float(first.get("price_usd") or 0.0)
            px1 = float(last.get("price_usd") or 0.0)
            if l0 > 0:
                observed_liq_change_pct = round(((l1 - l0) / l0) * 100.0, 2)
                if _is_constant_product_amm(dex_id) and px0 > 0 and px1 > 0:
                    expected_amm_liq = l0 * math.sqrt(px1 / px0)
                    if expected_amm_liq > 0:
                        excess_liq_change_pct = round(((l1 - expected_amm_liq) / expected_amm_liq) * 100.0, 2)
                        liq_assumption_mode = "constant_product_amm_estimate"
                else:
                    liq_assumption_mode = "observed_only"

        vol_accel_x = round((fallback_vol_5m_usd * 12.0) / max(fallback_vol_1h_usd, 1.0), 2) if fallback_vol_1h_usd > 0 else 0.0

        has_candles = bool(active_ohlcv and int(active_ohlcv.get("candle_count") or 0) >= 3)
        has_tx = bool(active_trades and int(active_trades.get("tx_count") or active_trades.get("total_swaps") or 0) > 0)

        supporting_sources: list[str] = []
        missing_supporting: list[str] = []
        if len(fresh_buf) >= 2:
            supporting_sources.append("current_market_snapshots")
        else:
            missing_supporting.append("multi_point_market_snapshots")
        if has_candles:
            supporting_sources.append("validated_closed_candles")
        else:
            missing_supporting.append("validated_closed_candles")
        if has_tx:
            supporting_sources.append("transaction_flow")
        else:
            missing_supporting.append("transaction_flow")

        features: dict[str, Any] = {
            "snapshot_count": len(raw_buf),
            "fresh_snapshot_count": len(fresh_buf),
            "has_genuine_candles": has_candles,
            "has_tx_events": has_tx,
            "price_change_1m_pct": p1,
            "price_change_5m_pct": p5,
            "price_change_15m_pct": p15,
            "sampled_vol_1h_change_pct": sampled_vol_1h_change_pct,
            "observed_liq_change_pct": observed_liq_change_pct,
            "excess_liq_change_pct": excess_liq_change_pct,
            "liq_assumption_mode": liq_assumption_mode,
            "vol_accel_x": vol_accel_x,
            "dist_from_recent_high_pct": active_ohlcv.get("dist_from_recent_high_pct") if active_ohlcv else None,
            "recovery_from_low_pct": active_ohlcv.get("recovery_from_low_pct") if active_ohlcv else None,
            "pullback_count": int(active_ohlcv.get("pullback_count") or 0) if active_ohlcv else 0,
            "candle_count": int(active_ohlcv.get("candle_count") or 0) if active_ohlcv else 0,
            "candle_gap_count": int(active_ohlcv.get("candle_gap_count") or 0) if active_ohlcv else 0,
            "candle_coverage_pct": active_ohlcv.get("coverage_pct") if active_ohlcv else None,
            "tx_count": int(active_trades.get("tx_count") or 0) if active_trades else None,
            "buys_count": active_trades.get("buys_count") if active_trades else None,
            "sells_count": active_trades.get("sells_count") if active_trades else None,
            "buy_volume_usd": active_trades.get("buy_volume_usd") if active_trades else None,
            "sell_volume_usd": active_trades.get("sell_volume_usd") if active_trades else None,
            "net_flow_usd": active_trades.get("net_flow_usd") if active_trades else None,
            "buy_sell_imbalance": active_trades.get("buy_sell_imbalance") if active_trades else None,
            "distinct_buyers": active_trades.get("distinct_buyers") if active_trades else None,
            "distinct_sellers": active_trades.get("distinct_sellers") if active_trades else None,
            "avg_buy_usd": active_trades.get("avg_buy_usd") if active_trades else None,
            "avg_sell_usd": active_trades.get("avg_sell_usd") if active_trades else None,
            "avg_tx_size_usd": active_trades.get("avg_tx_size_usd") if active_trades else None,
            "avg_tx_size_change_pct": active_trades.get("avg_tx_size_change_pct") if active_trades else None,
            "large_sell_count": int(active_trades.get("large_sell_count") or 0) if active_trades else 0,
            "large_sell_usd": active_trades.get("large_sell_usd") if active_trades else None,
            "tx_observation_window_seconds": active_trades.get("observation_window_seconds") if active_trades else None,
            "tx_latest_age_seconds": (
                round(max(0.0, now - float(_iso_to_ts(active_trades.get("latest_tx_at")) or now)), 1)
                if active_trades and active_trades.get("latest_tx_at")
                else None
            ),
            "tx_is_bounded_sample": bool(active_trades.get("is_bounded_sample")) if active_trades else None,
            "top10_holder_pct": active_holders.get("top10_holder_pct") if active_holders else None,
            "top1_holder_pct": active_holders.get("top1_holder_pct") if active_holders else None,
            "top_holders_classified": bool(active_holders.get("top_holders_classified", False)) if active_holders else False,
            "supporting_evidence": supporting_sources,
            "missing_supporting_evidence": missing_supporting,
            "multi_source_compatible": len(supporting_sources) >= 2,
            "evidence_provenance": provenance,
        }
        features["market_state"] = classify_market_state(features)
        return features

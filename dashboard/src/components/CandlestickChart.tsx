"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import type { OhlcvResponse } from "@/lib/discovery-types";

interface CandlestickChartProps {
  mint: string;
  pairAddress: string;
  symbol: string;
}

type Timeframe = "1m" | "5m" | "15m";

function formatUsd(val: number): string {
  if (!Number.isFinite(val) || val <= 0) return "$0";
  if (val < 0.0001) return `$${val.toExponential(2)}`;
  if (val < 1) return `$${val.toFixed(6)}`;
  return `$${val.toFixed(4)}`;
}

export function CandlestickChart({ mint, pairAddress, symbol }: CandlestickChartProps) {
  const [timeframe, setTimeframe] = useState<Timeframe>("5m");
  const [data, setData] = useState<OhlcvResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadCandles = useCallback(async () => {
    if (!pairAddress) {
      setData(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const url = `/api/tokens/${encodeURIComponent(mint)}/ohlcv?timeframe=${timeframe}&pair_address=${encodeURIComponent(pairAddress)}`;
      const res = await fetch(url, { cache: "no-store" });
      const json = await res.json();
      if (!res.ok) {
        setError(json?.detail || `HTTP ${res.status}`);
        setData(null);
      } else {
        setData(json as OhlcvResponse);
      }
    } catch {
      setError("Unable to load candlestick data.");
      setData(null);
    } finally {
      setLoading(false);
    }
  }, [mint, pairAddress, timeframe]);

  useEffect(() => {
    void loadCandles();
  }, [loadCandles]);

  const candles = data?.candles ?? [];

  const metrics = useMemo(() => {
    if (candles.length === 0) return null;
    const rawMin = Math.min(...candles.map((c) => c.low));
    const rawMax = Math.max(...candles.map((c) => c.high));
    const pad = Math.max((rawMax - rawMin) * 0.08, rawMax * 0.005);
    const minP = Math.max(0, rawMin - pad);
    const maxP = rawMax + pad;
    const maxVol = Math.max(...candles.map((c) => c.volume || 0), 1);
    return { minP, maxP, maxVol };
  }, [candles]);

  const W = 720;
  const H = 230;
  const PAD_L = 10;
  const PAD_R = 72;
  const PAD_T = 12;
  const PAD_B = 36;
  const plotW = W - PAD_L - PAD_R;
  const plotH = H - PAD_T - PAD_B;

  const yFor = (price: number): number => {
    if (!metrics || metrics.maxP <= metrics.minP) return PAD_T + plotH / 2;
    return PAD_T + ((metrics.maxP - price) / (metrics.maxP - metrics.minP)) * plotH;
  };

  return (
    <div className="rounded-lg border border-slate-800 bg-[#070c17] p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold text-slate-200">${symbol} OHLCV</span>
          {data && (
            <span
              className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                data.candles.length === 0
                  ? "bg-slate-800 text-slate-400"
                  : data.stale
                    ? "bg-amber-500/15 text-amber-300"
                    : "bg-emerald-500/15 text-emerald-300"
              }`}
            >
              {data.candles.length === 0
                ? `UNAVAILABLE (${data.provider})`
                : data.stale
                  ? `STALE (${data.provider}:${data.source})`
                  : `LIVE (${data.provider}:${data.source})`}
            </span>
          )}
        </div>
        <div className="flex items-center gap-1">
          {(["1m", "5m", "15m"] as Timeframe[]).map((tf) => (
            <button
              key={tf}
              type="button"
              onClick={() => setTimeframe(tf)}
              className={`rounded px-2 py-0.5 text-[11px] font-medium ${
                timeframe === tf
                  ? "border border-sky-500/50 bg-sky-500/20 text-sky-200"
                  : "border border-slate-800 text-slate-400 hover:text-slate-200"
              }`}
            >
              {tf}
            </button>
          ))}
          <button
            type="button"
            onClick={() => void loadCandles()}
            className="ml-1 rounded border border-slate-800 px-2 py-0.5 text-[11px] text-slate-400 hover:text-slate-200"
          >
            {loading ? "..." : "Reload"}
          </button>
        </div>
      </div>

      {!pairAddress ? (
        <div className="flex h-44 items-center justify-center rounded border border-dashed border-slate-800 text-xs text-slate-500">
          No validated pool address available for charting.
        </div>
      ) : error ? (
        <div className="flex h-44 items-center justify-center rounded border border-rose-500/30 bg-rose-950/20 text-xs text-rose-300">
          {error}
        </div>
      ) : candles.length === 0 ? (
        <div className="flex h-44 items-center justify-center rounded border border-dashed border-slate-800 text-xs text-slate-500">
          {loading ? "Loading candlesticks..." : data?.error || "No verified OHLCV candles returned yet."}
        </div>
      ) : (
        <svg viewBox={`0 0 ${W} ${H}`} className="h-52 w-full">
          {[0, 0.25, 0.5, 0.75, 1].map((frac) => {
            const y = PAD_T + frac * plotH;
            const p = metrics ? metrics.maxP - frac * (metrics.maxP - metrics.minP) : 0;
            return (
              <g key={frac}>
                <line x1={PAD_L} y1={y} x2={PAD_L + plotW} y2={y} stroke="#1e293b" strokeWidth="0.6" />
                <text x={PAD_L + plotW + 4} y={y + 3} fill="#94a3b8" fontSize="9">
                  {formatUsd(p)}
                </text>
              </g>
            );
          })}
          {candles.map((c, idx) => {
            const step = plotW / Math.max(candles.length, 1);
            const cx = PAD_L + idx * step + step / 2;
            const bodyW = Math.max(2, Math.min(10, step * 0.65));
            const up = c.close >= c.open;
            const color = up ? "#34d399" : "#fb7185";
            const yHigh = yFor(c.high);
            const yLow = yFor(c.low);
            const yOpen = yFor(c.open);
            const yClose = yFor(c.close);
            const bodyTop = Math.min(yOpen, yClose);
            const bodyH = Math.max(1.5, Math.abs(yClose - yOpen));
            const volH = metrics ? ((c.volume || 0) / metrics.maxVol) * 26 : 0;
            return (
              <g key={`${c.timestamp}-${idx}`}>
                <rect
                  x={cx - bodyW / 2}
                  y={H - 8 - volH}
                  width={bodyW}
                  height={Math.max(1, volH)}
                  fill={color}
                  opacity="0.22"
                />
                <line x1={cx} y1={yHigh} x2={cx} y2={yLow} stroke={color} strokeWidth="1" />
                <rect x={cx - bodyW / 2} y={bodyTop} width={bodyW} height={bodyH} fill={color} />
              </g>
            );
          })}
        </svg>
      )}
    </div>
  );
}

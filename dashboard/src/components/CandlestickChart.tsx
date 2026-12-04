"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import type { OhlcvCandle, OhlcvResponse } from "@/lib/discovery-types";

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

function formatTime(ts: number): string {
  try {
    return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

export function CandlestickChart({ mint, pairAddress, symbol }: CandlestickChartProps) {
  const [timeframe, setTimeframe] = useState<Timeframe>("5m");
  const [data, setData] = useState<OhlcvResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [hovered, setHovered] = useState<OhlcvCandle | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const loadCandles = useCallback(async () => {
    abortRef.current?.abort();
    if (!pairAddress) {
      setData(null);
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    try {
      const url = `/api/tokens/${encodeURIComponent(mint)}/ohlcv?timeframe=${timeframe}&pair_address=${encodeURIComponent(pairAddress)}`;
      const res = await fetch(url, { cache: "no-store", signal: controller.signal });
      const json = await res.json();
      if (controller.signal.aborted) return;
      if (!res.ok) {
        setError(json?.detail || `HTTP ${res.status}`);
        setData(null);
      } else {
        setData(json as OhlcvResponse);
      }
    } catch (err) {
      if (controller.signal.aborted || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
      setError("Unable to load chart candles.");
      setData(null);
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [mint, pairAddress, timeframe]);

  useEffect(() => {
    void loadCandles();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadCandles]);

  const candles = data?.candles ?? [];

  const metrics = useMemo(() => {
    if (candles.length === 0) return null;
    const rawMin = Math.min(...candles.map((c) => c.low));
    const rawMax = Math.max(...candles.map((c) => c.high));
    const pad = Math.max((rawMax - rawMin) * 0.08, rawMax * 0.004);
    const minP = Math.max(0, rawMin - pad);
    const maxP = rawMax + pad;
    const maxVol = Math.max(...candles.map((c) => c.volume || 0), 1);
    return { minP, maxP, maxVol };
  }, [candles]);

  const W = 720;
  const H = 240;
  const PAD_L = 8;
  const PAD_R = 72;
  const PAD_T = 14;
  const PAD_B = 34;
  const plotW = W - PAD_L - PAD_R;
  const plotH = H - PAD_T - PAD_B;

  const yFor = (price: number): number => {
    if (!metrics || metrics.maxP <= metrics.minP) return PAD_T + plotH / 2;
    return PAD_T + ((metrics.maxP - price) / (metrics.maxP - metrics.minP)) * plotH;
  };

  const activeCandle = hovered ?? (candles.length > 0 ? candles[candles.length - 1] : null);

  return (
    <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c] p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-semibold text-slate-200">${symbol}</span>
          {data && (
            <span
              className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                candles.length === 0
                  ? "bg-slate-800 text-slate-400"
                  : data.stale
                    ? "bg-amber-500/15 text-amber-300"
                    : "bg-emerald-500/15 text-emerald-300"
              }`}
            >
              {candles.length === 0 ? "UNAVAILABLE" : data.stale ? "STALE" : "LIVE"} · {data.provider}
            </span>
          )}
          {activeCandle && (
            <span className="hidden sm:inline font-mono text-[10px] text-slate-400 tabular-nums">
              {formatTime(activeCandle.timestamp)} O:{formatUsd(activeCandle.open)} H:{formatUsd(activeCandle.high)} L:{formatUsd(activeCandle.low)} C:{formatUsd(activeCandle.close)}
            </span>
          )}
        </div>
        <div className="flex items-center gap-1">
          {(["1m", "5m", "15m"] as Timeframe[]).map((tf) => (
            <button
              key={tf}
              type="button"
              onClick={() => setTimeframe(tf)}
              className={`rounded-md px-2 py-1 text-[11px] font-medium transition ${
                timeframe === tf
                  ? "bg-sky-500/20 text-sky-200 ring-1 ring-sky-500/40"
                  : "text-slate-400 hover:bg-slate-800/70 hover:text-slate-200"
              }`}
            >
              {tf}
            </button>
          ))}
          <button
            type="button"
            onClick={() => void loadCandles()}
            className="ml-0.5 rounded-md p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
            aria-label="Reload chart"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
        </div>
      </div>

      {!pairAddress ? (
        <div className="flex h-48 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
          No validated pool address available for charting.
        </div>
      ) : error ? (
        <div className="flex h-48 items-center justify-center rounded-lg border border-rose-500/30 bg-rose-950/20 text-xs text-rose-300">
          {error}
        </div>
      ) : candles.length === 0 ? (
        <div className="flex h-48 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
          {loading ? "Loading market candles..." : data?.error || "No verified candles returned for this timeframe."}
        </div>
      ) : (
        <svg
          viewBox={`0 0 ${W} ${H}`}
          className="h-52 w-full select-none"
          onMouseLeave={() => setHovered(null)}
        >
          {[0, 0.25, 0.5, 0.75, 1].map((frac) => {
            const y = PAD_T + frac * plotH;
            const p = metrics ? metrics.maxP - frac * (metrics.maxP - metrics.minP) : 0;
            return (
              <g key={frac}>
                <line x1={PAD_L} y1={y} x2={PAD_L + plotW} y2={y} stroke="#1e293b" strokeWidth="0.6" strokeDasharray="2 3" />
                <text x={PAD_L + plotW + 5} y={y + 3} fill="#64748b" fontSize="9.5" className="tabular-nums">
                  {formatUsd(p)}
                </text>
              </g>
            );
          })}
          {candles.map((c, idx) => {
            const step = plotW / Math.max(candles.length, 1);
            const cx = PAD_L + idx * step + step / 2;
            const bodyW = Math.max(2.5, Math.min(11, step * 0.65));
            const up = c.close >= c.open;
            const color = up ? "#10b981" : "#f43f5e";
            const yHigh = yFor(c.high);
            const yLow = yFor(c.low);
            const yOpen = yFor(c.open);
            const yClose = yFor(c.close);
            const bodyTop = Math.min(yOpen, yClose);
            const bodyH = Math.max(1.5, Math.abs(yClose - yOpen));
            const volH = metrics ? ((c.volume || 0) / metrics.maxVol) * 26 : 0;
            const isActive = hovered?.timestamp === c.timestamp;
            return (
              <g
                key={`${c.timestamp}-${idx}`}
                onMouseEnter={() => setHovered(c)}
                className="cursor-crosshair"
              >
                <rect x={PAD_L + idx * step} y={PAD_T} width={step} height={plotH + 20} fill="transparent" />
                {isActive && (
                  <line x1={cx} y1={PAD_T} x2={cx} y2={H - 8} stroke="#38bdf8" strokeWidth="0.6" strokeDasharray="2 2" />
                )}
                <rect
                  x={cx - bodyW / 2}
                  y={H - 8 - volH}
                  width={bodyW}
                  height={Math.max(1, volH)}
                  fill={color}
                  opacity="0.22"
                />
                <line x1={cx} y1={yHigh} x2={cx} y2={yLow} stroke={color} strokeWidth="1.2" />
                <rect x={cx - bodyW / 2} y={bodyTop} width={bodyW} height={bodyH} fill={color} rx="0.8" />
              </g>
            );
          })}
        </svg>
      )}
    </div>
  );
}

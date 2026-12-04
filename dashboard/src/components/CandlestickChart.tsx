"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import type { OhlcvCandle, OhlcvResponse } from "@/lib/discovery-types";
import { mergeOhlcvCandles } from "@/lib/ohlcv-utils";

interface CandlestickChartProps {
  mint: string;
  pairAddress: string;
  symbol: string;
  currentPriceUsd?: number | null;
  refreshIntervalMs?: number;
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

function formatIsoTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch {
    return "—";
  }
}

export function CandlestickChart({
  mint,
  pairAddress,
  symbol,
  currentPriceUsd,
  refreshIntervalMs = 30000,
}: CandlestickChartProps) {
  const [timeframe, setTimeframe] = useState<Timeframe>("5m");
  const [data, setData] = useState<OhlcvResponse | null>(null);
  const [candles, setCandles] = useState<OhlcvCandle[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [hovered, setHovered] = useState<OhlcvCandle | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const requestSeqRef = useRef(0);
  const inFlightRef = useRef(false);
  const candlesRef = useRef<OhlcvCandle[]>([]);
  candlesRef.current = candles;

  const fetchCandles = useCallback(
    async (opts?: { forceRefresh?: boolean; incremental?: boolean; background?: boolean }) => {
      const forceRefresh = Boolean(opts?.forceRefresh);
      const incremental = Boolean(opts?.incremental);
      const background = Boolean(opts?.background);

      if (!pairAddress) {
        abortRef.current?.abort();
        setData(null);
        setCandles([]);
        setLoading(false);
        return;
      }

      if (background && inFlightRef.current) {
        return;
      }

      if (!background) {
        abortRef.current?.abort();
      }
      const controller = new AbortController();
      abortRef.current = controller;
      const reqSeq = ++requestSeqRef.current;
      inFlightRef.current = true;

      if (!background || candlesRef.current.length === 0) {
        setLoading(true);
      }
      if (!background) {
        setError(null);
      }

      try {
        const params = new URLSearchParams({
          timeframe,
          pair_address: pairAddress,
        });
        if (forceRefresh) params.set("refresh", "true");
        if (incremental && candlesRef.current.length > 0) params.set("incremental", "true");

        const url = `/api/tokens/${encodeURIComponent(mint)}/ohlcv?${params.toString()}`;
        const res = await fetch(url, { cache: "no-store", signal: controller.signal });
        const json = await res.json();
        if (controller.signal.aborted || reqSeq !== requestSeqRef.current) return;

        if (!res.ok) {
          const msg = json?.detail || `HTTP ${res.status}`;
          setError(msg);
          return;
        }

        const resp = json as OhlcvResponse;
        setData(resp);
        if (resp.candles && resp.candles.length > 0) {
          setCandles((prev) => (incremental ? mergeOhlcvCandles(prev, resp.candles) : resp.candles));
          setError(null);
        } else if (candlesRef.current.length === 0) {
          setCandles([]);
        } else if (resp.error) {
          setError(resp.error);
        }
      } catch (err) {
        if (
          controller.signal.aborted ||
          reqSeq !== requestSeqRef.current ||
          (err instanceof DOMException && err.name === "AbortError")
        ) {
          return;
        }
        setError("Unable to refresh chart candles.");
      } finally {
        if (reqSeq === requestSeqRef.current) {
          inFlightRef.current = false;
          setLoading(false);
        }
      }
    },
    [mint, pairAddress, timeframe],
  );

  // Initial load & reset when mint / pairAddress / timeframe changes
  useEffect(() => {
    setCandles([]);
    setData(null);
    setHovered(null);
    void fetchCandles({ forceRefresh: false, incremental: false, background: false });
    return () => {
      abortRef.current?.abort();
    };
  }, [fetchCandles]);

  // Bounded automatic refresh while visible
  useEffect(() => {
    if (!pairAddress || refreshIntervalMs <= 0) return;
    const tick = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      void fetchCandles({ forceRefresh: false, incremental: true, background: true });
    };
    const timer = setInterval(tick, refreshIntervalMs);
    const onVisibility = () => {
      if (typeof document !== "undefined" && !document.hidden) {
        tick();
      }
    };
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibility);
    }
    return () => {
      clearInterval(timer);
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibility);
      }
    };
  }, [pairAddress, refreshIntervalMs, fetchCandles]);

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
  const latestTs = data?.latest_candle_at ?? (candles.length > 0 ? Math.trunc(candles[candles.length - 1].timestamp) : null);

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
          {data?.has_forming_candle && (
            <span className="rounded-full bg-sky-500/15 px-2 py-0.5 text-[10px] font-medium text-sky-300">
              FORMING
            </span>
          )}
          {!data?.has_forming_candle && typeof currentPriceUsd === "number" && currentPriceUsd > 0 && (
            <span className="rounded-full border border-slate-700/70 bg-slate-900/70 px-2 py-0.5 font-mono text-[10px] text-slate-300 tabular-nums">
              Mkt: {formatUsd(currentPriceUsd)}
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
            onClick={() => void fetchCandles({ forceRefresh: true, incremental: true, background: false })}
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
      ) : error && candles.length === 0 ? (
        <div className="flex h-48 items-center justify-center rounded-lg border border-rose-500/30 bg-rose-950/20 text-xs text-rose-300">
          {error}
        </div>
      ) : candles.length === 0 ? (
        <div className="flex h-48 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
          {loading ? "Loading market candles..." : data?.error || "No verified candles returned for this timeframe."}
        </div>
      ) : (
        <>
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
              const isForming = c.state === "FORMING";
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
                    opacity={isForming ? "0.14" : "0.22"}
                  />
                  <line x1={cx} y1={yHigh} x2={cx} y2={yLow} stroke={color} strokeWidth="1.2" />
                  <rect
                    x={cx - bodyW / 2}
                    y={bodyTop}
                    width={bodyW}
                    height={bodyH}
                    fill={color}
                    fillOpacity={isForming ? 0.65 : 1}
                    stroke={isForming ? "#38bdf8" : "none"}
                    strokeWidth={isForming ? 0.8 : 0}
                    rx="0.8"
                  />
                </g>
              );
            })}
          </svg>
          <div className="mt-1 flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-500">
            <span>
              Fetch: {formatIsoTime(data?.fetched_at)} · Latest bar: {latestTs ? formatTime(latestTs) : "—"}
            </span>
            {(error || (data?.stale && data?.error)) && (
              <span className="text-amber-300">
                Refresh warning: {error || data?.error}
              </span>
            )}
          </div>
        </>
      )}
    </div>
  );
}

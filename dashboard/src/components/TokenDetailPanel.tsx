"use client";

import { useEffect, useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Copy,
  HelpCircle,
  Shield,
  Star,
  X,
} from "lucide-react";
import { CandlestickChart } from "@/components/CandlestickChart";
import { PaperTradePanel } from "@/components/PaperTradePanel";
import { PositionRiskGauge } from "@/components/PositionRiskGauge";
import { ProtectionManager } from "@/components/ProtectionManager";
import type { RankedTokenItem, TokenDetailResponse } from "@/lib/discovery-types";
import type { PaperPositionRecord, ProtectionPresetRecord } from "@/lib/trading-types";

interface TokenDetailPanelProps {
  mint: string;
  initialToken?: RankedTokenItem | null;
  authenticated: boolean;
  availableSol: number | null;
  openPosition?: PaperPositionRecord | null;
  presets: ProtectionPresetRecord[];
  amountPresets: number[];
  defaultSlippageBps: number;
  defaultMaxImpactPct: number;
  onRequestUnlock: () => void;
  onTradeSettled: () => Promise<void>;
  onPositionUpdated?: (pos: PaperPositionRecord) => void;
  onClose: () => void;
  onToggleWatchlist: (token: RankedTokenItem) => Promise<void>;
}

function fmtUsd(v: number | null | undefined): string {
  if (typeof v !== "number" || !Number.isFinite(v) || v <= 0) return "—";
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `$${(v / 1_000).toFixed(1)}K`;
  if (v < 0.0001) return `$${v.toExponential(2)}`;
  if (v < 1) return `$${v.toFixed(6)}`;
  return `$${v.toFixed(2)}`;
}

function fmtPct(v: number | null | undefined): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`;
}

function fmtAge(sec: number | null | undefined): string {
  if (typeof sec !== "number" || !Number.isFinite(sec)) return "Unknown";
  if (sec < 60) return `${Math.round(sec)}s`;
  if (sec < 3600) return `${Math.round(sec / 60)}m`;
  if (sec < 86400) return `${(sec / 3600).toFixed(1)}h`;
  return `${(sec / 86400).toFixed(1)}d`;
}

export function TokenDetailPanel({
  mint,
  initialToken,
  authenticated,
  availableSol,
  openPosition,
  presets,
  amountPresets,
  defaultSlippageBps,
  defaultMaxImpactPct,
  onRequestUnlock,
  onTradeSettled,
  onPositionUpdated,
  onClose,
  onToggleWatchlist,
}: TokenDetailPanelProps) {
  const [detail, setDetail] = useState<TokenDetailResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [showEvidence, setShowEvidence] = useState(false);
  const [showRisk, setShowRisk] = useState(false);
  const [showProtectionEdit, setShowProtectionEdit] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setShowProtectionEdit(false);
    fetch(`/api/tokens/${encodeURIComponent(mint)}`, {
      cache: "no-store",
      signal: controller.signal,
    })
      .then(async (res) => {
        const json = await res.json();
        if (!res.ok) throw new Error(json?.detail || `HTTP ${res.status}`);
        if (!controller.signal.aborted) setDetail(json as TokenDetailResponse);
      })
      .catch((err) => {
        if (controller.signal.aborted || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        setError(err instanceof Error ? err.message : "Failed to load token details.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => {
      controller.abort();
    };
  }, [mint]);

  // Live 5s token + shared backend position valuation refresh while viewing an open position
  const [livePosition, setLivePosition] = useState<PaperPositionRecord | null>(openPosition ?? null);
  useEffect(() => {
    setLivePosition(openPosition ?? null);
  }, [openPosition]);

  const activePosition = livePosition ?? openPosition ?? null;
  const hasOpenPosition = activePosition != null && activePosition.status === "OPEN";
  const activePositionId = activePosition?.position_id ?? null;

  useEffect(() => {
    if (!hasOpenPosition || !activePositionId) return;
    let activeController: AbortController | null = null;
    const poll = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;
      void fetch(`/api/tokens/${encodeURIComponent(mint)}`, {
        cache: "no-store",
        signal: controller.signal,
      })
        .then(async (res) => {
          if (!res.ok) return;
          const json = (await res.json()) as TokenDetailResponse;
          if (!controller.signal.aborted) setDetail(json);
        })
        .catch(() => {
          // Ignore transient/aborted background refreshes
        });

      void fetch(`/api/paper/positions/${encodeURIComponent(activePositionId)}`, {
        cache: "no-store",
        signal: controller.signal,
      })
        .then(async (res) => {
          if (!res.ok) return;
          const pos = (await res.json()) as PaperPositionRecord;
          if (!controller.signal.aborted) {
            setLivePosition(pos);
            onPositionUpdated?.(pos);
          }
        })
        .catch(() => {
          // Ignore transient/aborted background refreshes
        });
    };
    const timer = setInterval(poll, 5000);
    return () => {
      clearInterval(timer);
      activeController?.abort();
    };
  }, [mint, hasOpenPosition, activePositionId, onPositionUpdated]);

  const baseToken = detail?.token ?? initialToken;
  const token =
    baseToken && initialToken && baseToken.mint === initialToken.mint
      ? { ...baseToken, in_watchlist: initialToken.in_watchlist }
      : baseToken;

  const copyMint = async () => {
    try {
      await navigator.clipboard.writeText(mint);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard unavailable
    }
  };

  return (
    <aside className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-4 sm:p-5 space-y-4">
      {/* Header */}
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          {token?.image_url ? (
            <img
              src={token.image_url}
              alt={token.symbol}
              className="h-10 w-10 rounded-full border border-slate-700/80 object-cover shrink-0"
            />
          ) : (
            <div className="flex h-10 w-10 items-center justify-center rounded-full border border-slate-700/80 bg-slate-800 text-xs font-bold text-slate-200 shrink-0">
              {(token?.symbol || "?").slice(0, 2)}
            </div>
          )}
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="truncate text-base font-bold text-slate-50">
                {token?.symbol || mint.slice(0, 6)}
              </h2>
              <span className="truncate text-xs text-slate-400">{token?.name}</span>
              {token?.is_stale && (
                <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-300">
                  STALE
                </span>
              )}
            </div>
            <button
              type="button"
              onClick={() => void copyMint()}
              className="mt-0.5 inline-flex items-center gap-1 font-mono text-[11px] text-slate-400 hover:text-sky-300"
              title="Copy contract address"
            >
              <span>
                {mint.slice(0, 6)}...{mint.slice(-6)}
              </span>
              {copied ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
            </button>
          </div>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          {token && (
            <button
              type="button"
              onClick={() => void onToggleWatchlist(token)}
              className={`rounded-lg border p-2 transition ${
                token.in_watchlist
                  ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                  : "border-slate-800 bg-[#070a12] text-slate-400 hover:text-slate-200"
              }`}
              aria-label="Toggle watchlist"
            >
              <Star className={`h-4 w-4 ${token.in_watchlist ? "fill-amber-300" : ""}`} />
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-800 bg-[#070a12] p-2 text-slate-400 hover:text-slate-100"
            aria-label="Close token details"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-3 py-2 text-xs text-rose-200">
          {error}
        </div>
      )}

      {token && (
        <>
          {/* Price + Compact Market Strip */}
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c] p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">Price</div>
              <div className="mt-0.5 text-sm font-semibold text-slate-100 tabular-nums">{fmtUsd(token.price_usd)}</div>
              <div
                className={`text-[11px] font-medium tabular-nums ${
                  token.price_change_5m_pct >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                5m {fmtPct(token.price_change_5m_pct)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c] p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">Market Cap</div>
              <div className="mt-0.5 text-sm font-semibold text-slate-100 tabular-nums">{fmtUsd(token.market_cap_usd)}</div>
              <div className="text-[11px] text-slate-500 tabular-nums">1h {fmtPct(token.price_change_1h_pct)}</div>
            </div>
            <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c] p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">Liquidity</div>
              <div className="mt-0.5 text-sm font-semibold text-slate-100 tabular-nums">{fmtUsd(token.liquidity_usd)}</div>
              <div className="text-[11px] text-slate-500">Age {fmtAge(token.pair_age_seconds)}</div>
            </div>
            <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c] p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">5m Flow</div>
              <div className="mt-0.5 text-sm font-semibold text-slate-100 tabular-nums">{fmtUsd(token.volume_5m_usd)}</div>
              <div className="text-[11px] text-slate-500 tabular-nums">
                {token.buys_5m}B / {token.sells_5m}S
              </div>
            </div>
          </div>

          {/* 0. Independent Intelligence Summary Strip (Opportunity / Evidence Quality / Risk) */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
            <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c] p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">Opportunity Rating</div>
              <div className="mt-0.5 flex items-baseline gap-1.5 tabular-nums">
                <span className="text-sm font-bold text-sky-300">{token.rank_score.toFixed(1)}</span>
                {token.rank_trajectory?.rank_change != null && token.rank_trajectory.rank_change !== 0 && (
                  <span
                    className={`text-[11px] font-semibold ${
                      token.rank_trajectory.rank_change > 0 ? "text-emerald-400" : "text-rose-400"
                    }`}
                  >
                    {token.rank_trajectory.rank_change > 0 ? "+" : ""}
                    {token.rank_trajectory.rank_change.toFixed(1)}
                  </span>
                )}
              </div>
              <div className="text-[10px] text-slate-400 truncate">
                {token.market_state}
                {token.rank_trajectory?.signal_label && token.rank_trajectory.signal_label !== "INSUFFICIENT_HISTORY"
                  ? ` · ${token.rank_trajectory.signal_label.replace(/_/g, " ")}`
                  : ""}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c] p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">Evidence Quality</div>
              <div className="mt-0.5 flex items-baseline gap-1.5 tabular-nums">
                <span className="text-sm font-bold text-slate-100">
                  {token.evidence_quality ? `${token.evidence_quality.score.toFixed(0)}/100` : "—"}
                </span>
                {token.evidence_quality && (
                  <span
                    className={`text-[10px] font-semibold ${
                      token.evidence_quality.band === "HIGH"
                        ? "text-emerald-400"
                        : token.evidence_quality.band === "MEDIUM"
                          ? "text-sky-300"
                          : "text-amber-300"
                    }`}
                  >
                    {token.evidence_quality.band}
                  </span>
                )}
              </div>
              <div className="text-[10px] text-slate-400 truncate">
                {token.evidence_quality
                  ? `${token.evidence_quality.completeness_pct.toFixed(0)}% complete · ${token.evidence_quality.freshness_status}`
                  : "Completeness unmeasured"}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c] p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-500">Risk Assessment</div>
              <div
                className={`mt-0.5 text-xs font-semibold truncate ${
                  token.safety_status === "NO_DETECTED_WARNINGS" || token.safety_status === "VERIFIED_CLEAR"
                    ? "text-emerald-300"
                    : token.safety_status === "WARNINGS"
                      ? "text-rose-300"
                      : "text-amber-300"
                }`}
              >
                {token.risk_summary?.display_label ||
                  (token.safety_status === "NO_DETECTED_WARNINGS" || token.safety_status === "VERIFIED_CLEAR"
                    ? "No detected warnings"
                    : token.safety_status === "WARNINGS"
                      ? "Warnings detected"
                      : "Partial / unknown")}
              </div>
              <div className="text-[10px] text-slate-400 truncate">
                {token.risk_summary
                  ? `${token.risk_summary.warning_count} warn · ${token.risk_summary.unknown_check_count} unknown · ${token.risk_summary.coverage_pct.toFixed(0)}% cov`
                  : `${token.risk_warnings.length} warnings`}
              </div>
            </div>
          </div>

          {/* Prominent warning banner (visible without expanding) */}
          {(token.risk_warnings.length > 0 || (token.conflicting_evidence && token.conflicting_evidence.length > 0)) && (
            <div className="rounded-xl border border-rose-500/35 bg-rose-950/20 px-3 py-2 text-[11px] text-rose-200 space-y-1">
              {token.risk_warnings.slice(0, 3).map((w, i) => (
                <div key={i} className="flex items-start gap-1.5">
                  <AlertTriangle className="h-3.5 w-3.5 text-rose-400 shrink-0 mt-0.5" />
                  <span>{w}</span>
                </div>
              ))}
              {(token.conflicting_evidence || []).slice(0, 2).map((c, i) => (
                <div key={`cf-${i}`} className="flex items-start gap-1.5 text-amber-200">
                  <HelpCircle className="h-3.5 w-3.5 text-amber-400 shrink-0 mt-0.5" />
                  <span>Conflict: {c}</span>
                </div>
              ))}
            </div>
          )}

          {/* Real-Time Position Risk Gauge (only shown when holding an active position for this token) */}
          {hasOpenPosition && activePosition && (
            <PositionRiskGauge token={token} position={activePosition} />
          )}

          {/* 1. Prominent Candlestick Chart */}
          <CandlestickChart
            mint={token.mint}
            pairAddress={token.pair_address}
            symbol={token.symbol}
            currentPriceUsd={token.price_usd}
          />

          {/* 2. Prominent Manual Paper Trade Controls */}
          <PaperTradePanel
            mint={token.mint}
            symbol={token.symbol}
            pairAddress={token.pair_address}
            authenticated={authenticated}
            availableSol={availableSol}
            openPosition={activePosition}
            presets={presets}
            amountPresets={amountPresets}
            defaultSlippageBps={defaultSlippageBps}
            defaultMaxImpactPct={defaultMaxImpactPct}
            onRequestUnlock={onRequestUnlock}
            onTradeSettled={onTradeSettled}
          />

          {/* 3. Existing Open Position Summary + Protection Toggle */}
          {activePosition && (
            <div className="rounded-xl border border-sky-500/30 bg-sky-950/15 p-3.5 space-y-2.5">
              <div className="flex items-center justify-between">
                <div>
                  <div className="text-xs font-semibold text-sky-200">
                    Your Open Paper Position ({activePosition.remaining_token_ui.toLocaleString()} {token.symbol})
                  </div>
                  <div className="text-[11px] text-slate-400 tabular-nums">
                    Cost {activePosition.remaining_cost_sol.toFixed(4)} SOL · Val{" "}
                    {activePosition.current_value_sol != null ? `${activePosition.current_value_sol.toFixed(4)} SOL` : "Unknown"}
                    {activePosition.unrealized_pnl_pct != null && (
                      <span
                        className={`ml-1.5 font-medium ${
                          activePosition.unrealized_pnl_pct >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        ({fmtPct(activePosition.unrealized_pnl_pct)})
                      </span>
                    )}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setShowProtectionEdit((v) => !v)}
                  className="inline-flex items-center gap-1 rounded-lg border border-sky-500/40 bg-sky-500/15 px-2.5 py-1.5 text-[11px] font-medium text-sky-200 hover:bg-sky-500/25"
                >
                  <Shield className="h-3.5 w-3.5" />
                  {activePosition.protection ? `${activePosition.protection.status}` : "Protect"}
                </button>
              </div>
              {showProtectionEdit && (
                <ProtectionManager
                  position={activePosition}
                  presets={presets}
                  onUpdated={async () => {
                    await onTradeSettled();
                    setShowProtectionEdit(false);
                  }}
                  onClose={() => setShowProtectionEdit(false)}
                />
              )}
            </div>
          )}

          {/* 4. Expandable Discovery Evidence */}
          <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c]">
            <button
              type="button"
              onClick={() => setShowEvidence((v) => !v)}
              className="flex w-full items-center justify-between px-3.5 py-2.5 text-xs font-medium text-slate-200"
            >
              <span>
                Discovery Evidence · Rank {token.rank_score.toFixed(1)} · {token.market_state}
              </span>
              {showEvidence ? <ChevronUp className="h-4 w-4 text-slate-400" /> : <ChevronDown className="h-4 w-4 text-slate-400" />}
            </button>
            {showEvidence && (
              <div className="border-t border-slate-800/80 px-3.5 py-3 space-y-3 text-xs">
                <p className="text-[11px] text-slate-500">
                  {token.score_disclaimer} ({token.methodology_version || "rank-v2.0"}) · Observed{" "}
                  {token.observed_at ? new Date(token.observed_at).toLocaleTimeString() : "Unknown"}
                </p>
                <div className="grid grid-cols-3 gap-1.5 text-[11px] text-slate-400 tabular-nums">
                  <span>State: {token.score_breakdown.market_state_pts}</span>
                  <span>Vol: {token.score_breakdown.volume_accel_pts}</span>
                  <span>Mom: {token.score_breakdown.momentum_pts}</span>
                  <span>Flow: {token.score_breakdown.activity_pts}</span>
                  <span>Liq: {token.score_breakdown.liquidity_stability_pts}</span>
                  <span>Risk: {token.score_breakdown.risk_adjustment_pts}</span>
                </div>

                {/* Compact real-data Rank History visualization */}
                {token.rank_trajectory && token.rank_trajectory.history_points.length >= 2 && (
                  <div className="rounded-lg border border-slate-800/80 bg-[#070b14] p-2.5 space-y-1">
                    <div className="flex items-center justify-between text-[10px] text-slate-400">
                      <span>Rank Trajectory ({token.rank_trajectory.history_points.length} real observations)</span>
                      <span className="tabular-nums">
                        Threshold ≥{token.rank_trajectory.threshold} ({token.rank_trajectory.consecutive_qualifying_observations} consec)
                      </span>
                    </div>
                    <svg viewBox="0 0 220 44" className="h-11 w-full overflow-visible">
                      <line x1="0" y1={44 - (token.rank_trajectory.threshold / 100) * 40} x2="220" y2={44 - (token.rank_trajectory.threshold / 100) * 40} stroke="#334155" strokeDasharray="3 3" strokeWidth="1" />
                      <polyline
                        fill="none"
                        stroke="#38bdf8"
                        strokeWidth="1.75"
                        points={token.rank_trajectory.history_points
                          .map((pt, idx, arr) => {
                            const x = arr.length > 1 ? (idx / (arr.length - 1)) * 212 + 4 : 110;
                            const y = 42 - (Math.max(0, Math.min(100, pt.rank_score)) / 100) * 38;
                            return `${x.toFixed(1)},${y.toFixed(1)}`;
                          })
                          .join(" ")}
                      />
                    </svg>
                  </div>
                )}

                {/* Organized Evidence Groups */}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px]">
                  <div className="rounded-lg border border-slate-800/70 bg-[#070b14] p-2 space-y-0.5">
                    <div className="font-semibold text-slate-300">Momentum & Volume</div>
                    <div className="text-slate-400 tabular-nums">
                      1m: {token.evidence.price_change_1m_pct != null ? fmtPct(Number(token.evidence.price_change_1m_pct)) : "—"} ·
                      5m: {fmtPct(token.price_change_5m_pct)} ·
                      15m: {token.evidence.price_change_15m_pct != null ? fmtPct(Number(token.evidence.price_change_15m_pct)) : "—"}
                    </div>
                    <div className="text-slate-400 tabular-nums">
                      Vol Accel: {String(token.evidence.vol_accel_x ?? "—")}x · Candles: {String(token.evidence.candle_count ?? 0)}
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-800/70 bg-[#070b14] p-2 space-y-0.5">
                    <div className="font-semibold text-slate-300">Trading Participation & Flow</div>
                    <div className="text-slate-400 tabular-nums">
                      Buyers/Sellers: {String(token.evidence.distinct_buyers ?? "—")} / {String(token.evidence.distinct_sellers ?? "—")} wallets
                    </div>
                    <div className="text-slate-400 tabular-nums">
                      Imbalance: {token.evidence.buy_sell_imbalance != null ? Number(token.evidence.buy_sell_imbalance).toFixed(2) : "—"} ·
                      Net Flow: {token.evidence.net_flow_usd != null ? fmtUsd(Number(token.evidence.net_flow_usd)) : "—"} ·
                      Lg Sells: {String(token.evidence.large_sell_count ?? 0)}
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-800/70 bg-[#070b14] p-2 space-y-0.5">
                    <div className="font-semibold text-slate-300">Liquidity & Trajectory</div>
                    <div className="text-slate-400 tabular-nums">
                      Obs Δ: {token.evidence.observed_liq_change_pct != null ? fmtPct(Number(token.evidence.observed_liq_change_pct)) : "—"} ·
                      Mode: {String(token.evidence.liq_assumption_mode || "unavailable")}
                    </div>
                    <div className="text-slate-400 tabular-nums">
                      Pullbacks: {String(token.evidence.pullback_count ?? 0)} · Snapshots: {String(token.evidence.fresh_snapshot_count ?? token.evidence.snapshot_count ?? 0)}
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-800/70 bg-[#070b14] p-2 space-y-0.5">
                    <div className="font-semibold text-slate-300">Supplemental & Provenance</div>
                    <div className="text-slate-400 tabular-nums">
                      Jup Organic: {token.evidence.jup_organic_score != null ? Number(token.evidence.jup_organic_score).toFixed(1) : "—"} ·
                      Top-10: {token.evidence.top10_holder_pct != null ? `${Number(token.evidence.top10_holder_pct).toFixed(1)}%` : "—"}
                    </div>
                    <div className="text-slate-400 truncate">
                      Sources: {token.discovery_sources.join(", ")}
                    </div>
                  </div>
                </div>

                <div>
                  <div className="text-[11px] font-semibold text-slate-300 mb-1">Supporting & Conflicting Evidence</div>
                  <ul className="list-disc space-y-1 pl-4 text-slate-300">
                    {token.rationale.map((r, i) => (
                      <li key={i}>{r}</li>
                    ))}
                  </ul>
                </div>
                {token.missing_data.length > 0 && (
                  <div className="text-[11px] text-amber-300/90">
                    Missing / unverified: {token.missing_data.join(", ")}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* 5. Expandable Risk Assessment */}
          <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c]">
            <button
              type="button"
              onClick={() => setShowRisk((v) => !v)}
              className="flex w-full items-center justify-between px-3.5 py-2.5 text-xs font-medium text-slate-200"
            >
              <span className="flex items-center gap-2">
                <span>Risk Assessment</span>
                <span
                  className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                    token.safety_status === "NO_DETECTED_WARNINGS" || token.safety_status === "VERIFIED_CLEAR"
                      ? "bg-emerald-500/15 text-emerald-300"
                      : token.safety_status === "WARNINGS"
                        ? "bg-rose-500/15 text-rose-300"
                        : "bg-amber-500/15 text-amber-300"
                  }`}
                >
                  {token.safety_status === "NO_DETECTED_WARNINGS" || token.safety_status === "VERIFIED_CLEAR" ? (
                    <CheckCircle2 className="h-3 w-3" />
                  ) : token.safety_status === "WARNINGS" ? (
                    <AlertTriangle className="h-3 w-3" />
                  ) : (
                    <HelpCircle className="h-3 w-3" />
                  )}
                  {token.risk_summary?.display_label ||
                    (token.safety_status === "NO_DETECTED_WARNINGS" || token.safety_status === "VERIFIED_CLEAR"
                      ? "No detected warnings"
                      : token.safety_status)}
                </span>
              </span>
              {showRisk ? <ChevronUp className="h-4 w-4 text-slate-400" /> : <ChevronDown className="h-4 w-4 text-slate-400" />}
            </button>
            {showRisk && (
              <div className="border-t border-slate-800/80 px-3.5 py-3 space-y-2.5 text-xs">
                {token.safety && (
                  <div className="flex flex-wrap gap-3 text-[11px] text-slate-400">
                    <span>RugCheck: {token.safety.rugcheck_status}</span>
                    <span>Shield: {token.safety.shield_status}</span>
                    {token.safety.coverage_pct != null && (
                      <span>Coverage: {token.safety.coverage_pct.toFixed(0)}%</span>
                    )}
                    {token.safety.top10_holders_pct != null && (
                      <span>Top-10: {token.safety.top10_holders_pct.toFixed(1)}%</span>
                    )}
                    {token.safety.lp_locked_pct != null && (
                      <span>Pool LP Locked: {token.safety.lp_locked_pct.toFixed(1)}%</span>
                    )}
                    {token.safety.checked_at && (
                      <span>Checked: {new Date(token.safety.checked_at).toLocaleTimeString()}</span>
                    )}
                  </div>
                )}
                {token.safety?.checks && token.safety.checks.length > 0 && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 text-[11px]">
                    {token.safety.checks.map((chk) => (
                      <div
                        key={chk.check_id}
                        className="flex items-center justify-between gap-2 rounded-lg border border-slate-800/70 bg-[#070b14] px-2.5 py-1.5"
                        title={chk.detail}
                      >
                        <span className="truncate text-slate-300">{chk.label}</span>
                        <span
                          className={`shrink-0 rounded px-1.5 py-0.5 text-[9px] font-semibold ${
                            chk.status === "CLEAR"
                              ? "bg-emerald-500/15 text-emerald-300"
                              : chk.status === "WARNING"
                                ? "bg-rose-500/15 text-rose-300"
                                : chk.status === "NOT_APPLICABLE"
                                  ? "bg-slate-800 text-slate-400"
                                  : "bg-amber-500/15 text-amber-300"
                          }`}
                        >
                          {chk.status}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
                {token.risk_warnings.length > 0 ? (
                  <ul className="list-disc space-y-1 pl-4 text-rose-300">
                    {token.risk_warnings.map((w, i) => (
                      <li key={i}>{w}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-slate-400">
                    {loading
                      ? "Checking RugCheck and Jupiter Shield..."
                      : "No active risk warnings reported. Automated checks cannot guarantee a token is safe."}
                  </p>
                )}
                {token.safety?.missing_checks && token.safety.missing_checks.length > 0 && (
                  <div className="text-[11px] text-amber-300/90">
                    Missing/unverified checks: {token.safety.missing_checks.join(", ")}
                  </div>
                )}
              </div>
            )}
          </div>
        </>
      )}
    </aside>
  );
}

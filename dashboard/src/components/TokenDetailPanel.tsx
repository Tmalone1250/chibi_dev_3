"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, HelpCircle, Star, X } from "lucide-react";
import { CandlestickChart } from "@/components/CandlestickChart";
import { PaperTradePanel } from "@/components/PaperTradePanel";
import type { RankedTokenItem, TokenDetailResponse } from "@/lib/discovery-types";
import type { PaperPositionRecord, ProtectionPresetRecord } from "@/lib/trading-types";

interface TokenDetailPanelProps {
  mint: string;
  initialToken?: RankedTokenItem | null;
  authenticated: boolean;
  openPosition?: PaperPositionRecord | null;
  presets: ProtectionPresetRecord[];
  onTradeSettled: () => Promise<void>;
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
  openPosition,
  presets,
  onTradeSettled,
  onClose,
  onToggleWatchlist,
}: TokenDetailPanelProps) {
  const [detail, setDetail] = useState<TokenDetailResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    fetch(`/api/tokens/${encodeURIComponent(mint)}`, { cache: "no-store" })
      .then(async (res) => {
        const json = await res.json();
        if (!res.ok) throw new Error(json?.detail || `HTTP ${res.status}`);
        if (active) setDetail(json as TokenDetailResponse);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Failed to load token details.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [mint]);

  const token = detail?.token ?? initialToken;

  return (
    <aside className="rounded-xl border border-slate-800 bg-[#0b1222] p-5 space-y-5">
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          {token?.image_url ? (
            <img
              src={token.image_url}
              alt={token.symbol}
              className="h-9 w-9 rounded-full border border-slate-700 object-cover"
            />
          ) : (
            <div className="flex h-9 w-9 items-center justify-center rounded-full border border-slate-700 bg-slate-800 text-xs font-bold text-slate-300">
              {(token?.symbol || "?").slice(0, 2)}
            </div>
          )}
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h2 className="truncate text-base font-semibold text-slate-100">
                {token ? `${token.symbol} · ${token.name}` : mint.slice(0, 8)}
              </h2>
              {token?.is_stale && (
                <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">
                  STALE
                </span>
              )}
            </div>
            <p className="truncate font-mono text-[11px] text-slate-400" title={mint}>
              Mint: {mint}
            </p>
            {token?.pair_address && (
              <p className="truncate font-mono text-[11px] text-slate-500" title={token.pair_address}>
                Pool ({token.dex_id || "solana"} · {token.pool_identity_status}): {token.pair_address}
              </p>
            )}
          </div>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {token && (
            <button
              type="button"
              onClick={() => void onToggleWatchlist(token)}
              className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium ${
                token.in_watchlist
                  ? "border-amber-500/40 bg-amber-500/15 text-amber-200"
                  : "border-slate-700 bg-slate-800/80 text-slate-300 hover:bg-slate-700"
              }`}
            >
              <Star className={`h-3.5 w-3.5 ${token.in_watchlist ? "fill-amber-300" : ""}`} />
              {token.in_watchlist ? "Watched" : "Watch"}
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-800 p-1.5 text-slate-400 hover:text-slate-200"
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
          <PaperTradePanel
            mint={token.mint}
            symbol={token.symbol}
            pairAddress={token.pair_address}
            authenticated={authenticated}
            openPosition={openPosition}
            presets={presets}
            onTradeSettled={onTradeSettled}
          />

          <CandlestickChart mint={token.mint} pairAddress={token.pair_address} symbol={token.symbol} />

          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            <div className="rounded-lg border border-slate-800/90 bg-[#070c17] p-3">
              <div className="text-[11px] text-slate-400">Price</div>
              <div className="mt-0.5 text-sm font-semibold text-slate-100">{fmtUsd(token.price_usd)}</div>
              <div className={`text-[11px] ${token.price_change_5m_pct >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                5m: {fmtPct(token.price_change_5m_pct)}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800/90 bg-[#070c17] p-3">
              <div className="text-[11px] text-slate-400">Market Cap</div>
              <div className="mt-0.5 text-sm font-semibold text-slate-100">{fmtUsd(token.market_cap_usd)}</div>
              <div className="text-[11px] text-slate-500">1h: {fmtPct(token.price_change_1h_pct)}</div>
            </div>
            <div className="rounded-lg border border-slate-800/90 bg-[#070c17] p-3">
              <div className="text-[11px] text-slate-400">Liquidity</div>
              <div className="mt-0.5 text-sm font-semibold text-slate-100">{fmtUsd(token.liquidity_usd)}</div>
              <div className="text-[11px] text-slate-500">Age: {fmtAge(token.pair_age_seconds)}</div>
            </div>
            <div className="rounded-lg border border-slate-800/90 bg-[#070c17] p-3">
              <div className="text-[11px] text-slate-400">5m / 1h Vol</div>
              <div className="mt-0.5 text-sm font-semibold text-slate-100">
                {fmtUsd(token.volume_5m_usd)} / {fmtUsd(token.volume_1h_usd)}
              </div>
              <div className="text-[11px] text-slate-500">
                5m Tx: {token.buys_5m}B / {token.sells_5m}S
              </div>
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#070c17] p-4 space-y-2.5">
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                Recommendation Evidence &amp; Rank ({token.rank_score.toFixed(1)} / 100)
              </h3>
              <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-sky-300">
                {token.market_state}
              </span>
            </div>
            <p className="text-[11px] text-slate-500">{token.score_disclaimer}</p>
            <div className="grid grid-cols-3 gap-2 text-[11px] text-slate-300 sm:grid-cols-4">
              <div>State: {token.score_breakdown.market_state_pts}</div>
              <div>Vol Accel: {token.score_breakdown.volume_accel_pts}</div>
              <div>Momentum: {token.score_breakdown.momentum_pts}</div>
              <div>Activity: {token.score_breakdown.activity_pts}</div>
              <div>Liquidity: {token.score_breakdown.liquidity_stability_pts}</div>
              <div>Recency: {token.score_breakdown.recency_pts}</div>
              <div>Risk Adj: {token.score_breakdown.risk_adjustment_pts}</div>
              <div>Freshness: {token.data_age_seconds != null ? `${Math.round(token.data_age_seconds)}s` : "—"}</div>
            </div>
            <ul className="list-disc space-y-1 pl-4 text-xs text-slate-300">
              {token.rationale.map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
            {token.missing_data.length > 0 && (
              <div className="pt-1 text-[11px] text-slate-400">
                Missing / unverified data: {token.missing_data.join(", ")}
              </div>
            )}
          </div>

          <div className="rounded-lg border border-slate-800 bg-[#070c17] p-4 space-y-2">
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                Non-Executing Safety Intelligence
              </h3>
              <span
                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${
                  token.safety_status === "VERIFIED_CLEAR"
                    ? "bg-emerald-500/15 text-emerald-300"
                    : token.safety_status === "WARNINGS"
                      ? "bg-rose-500/15 text-rose-300"
                      : "bg-amber-500/15 text-amber-300"
                }`}
              >
                {token.safety_status === "VERIFIED_CLEAR" ? (
                  <CheckCircle2 className="h-3 w-3" />
                ) : token.safety_status === "WARNINGS" ? (
                  <AlertTriangle className="h-3 w-3" />
                ) : (
                  <HelpCircle className="h-3 w-3" />
                )}
                {token.safety_status}
              </span>
            </div>
            {token.safety && (
              <div className="flex flex-wrap gap-3 text-[11px] text-slate-400">
                <span>RugCheck: {token.safety.rugcheck_status}</span>
                <span>Jupiter Shield: {token.safety.shield_status}</span>
                {token.safety.top10_holders_pct != null && (
                  <span>Top-10 Holders: {token.safety.top10_holders_pct.toFixed(1)}%</span>
                )}
                {token.safety.lp_locked_pct != null && (
                  <span>LP Locked: {token.safety.lp_locked_pct.toFixed(1)}%</span>
                )}
              </div>
            )}
            {token.risk_warnings.length > 0 ? (
              <ul className="list-disc space-y-1 pl-4 text-xs text-rose-300">
                {token.risk_warnings.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-slate-400">
                {loading ? "Evaluating RugCheck & Jupiter Shield..." : "No active risk warnings reported."}
              </p>
            )}
          </div>

          {detail && detail.recent_outcomes.length > 0 && (
            <div className="rounded-lg border border-slate-800 bg-[#070c17] p-4 space-y-2">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                Recorded Forward Market Outcomes (Non-Executable Observations)
              </h3>
              <div className="space-y-1.5 text-xs">
                {detail.recent_outcomes.slice(0, 3).map((o) => (
                  <div
                    key={o.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800/80 px-2.5 py-1.5 text-[11px]"
                  >
                    <span className="text-slate-400">
                      Base {fmtUsd(o.baseline_price_usd)}
                    </span>
                    <span>+1m: {o.status_1m === "OBSERVED" ? fmtPct(o.return_1m_pct) : o.status_1m}</span>
                    <span>+5m: {o.status_5m === "OBSERVED" ? fmtPct(o.return_5m_pct) : o.status_5m}</span>
                    <span>+15m: {o.status_15m === "OBSERVED" ? fmtPct(o.return_15m_pct) : o.status_15m}</span>
                    <span>+30m: {o.status_30m === "OBSERVED" ? fmtPct(o.return_30m_pct) : o.status_30m}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </>
      )}
    </aside>
  );
}

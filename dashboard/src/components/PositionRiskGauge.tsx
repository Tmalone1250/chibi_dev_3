"use client";

import type { RankedTokenItem } from "@/lib/discovery-types";
import type { PaperPositionRecord } from "@/lib/trading-types";

interface PositionRiskGaugeProps {
  token: RankedTokenItem;
  position: PaperPositionRecord;
}

function clamp(val: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, val));
}

function fmtSignedPct(val: number): string {
  return `${val >= 0 ? "+" : ""}${val.toFixed(2)}%`;
}

export function PositionRiskGauge({ token, position }: PositionRiskGaugeProps) {
  const prot = position.protection;
  const protActive = prot != null && (prot.status === "ACTIVE" || prot.status === "PARTIALLY_FILLED");
  const cfg = protActive ? prot.config : null;

  const hardStopPct =
    cfg?.stop_loss?.enabled && typeof cfg.stop_loss.pnl_pct === "number" && cfg.stop_loss.pnl_pct > 0
      ? -Math.abs(cfg.stop_loss.pnl_pct)
      : null;

  const beActivationPct =
    cfg?.breakeven?.enabled && typeof cfg.breakeven.activation_pnl_pct === "number"
      ? cfg.breakeven.activation_pnl_pct
      : null;
  const beProtectedPct =
    cfg?.breakeven?.enabled && typeof cfg.breakeven.protected_net_return_pct === "number"
      ? cfg.breakeven.protected_net_return_pct
      : null;

  const trailingTpActPct =
    cfg?.trailing_take_profit?.enabled && typeof cfg.trailing_take_profit.activation_pnl_pct === "number"
      ? cfg.trailing_take_profit.activation_pnl_pct
      : null;
  const trailingTpPullbackPct =
    cfg?.trailing_take_profit?.enabled && typeof cfg.trailing_take_profit.pullback_from_peak_price_pct === "number"
      ? cfg.trailing_take_profit.pullback_from_peak_price_pct
      : null;

  const tpTargets = (cfg?.take_profit_targets ?? [])
    .filter((t) => t.enabled && t.trigger_mode === "PNL_PCT" && t.trigger_value > 0)
    .sort((a, b) => a.trigger_value - b.trigger_value);
  const primaryTpPct = tpTargets.length > 0 ? tpTargets[0].trigger_value : null;

  // Compute live PnL % from freshest token price when available, falling back to portfolio snapshot
  let livePnlPct: number | null =
    typeof position.unrealized_pnl_pct === "number" && Number.isFinite(position.unrealized_pnl_pct)
      ? position.unrealized_pnl_pct
      : null;

  if (
    typeof token.price_usd === "number" &&
    token.price_usd > 0 &&
    typeof position.entry_price_usd === "number" &&
    position.entry_price_usd > 0
  ) {
    livePnlPct = ((token.price_usd - position.entry_price_usd) / position.entry_price_usd) * 100;
  }

  const peakPct =
    typeof prot?.peak_net_pnl_pct === "number" && Number.isFinite(prot.peak_net_pnl_pct)
      ? Math.max(prot.peak_net_pnl_pct, livePnlPct ?? prot.peak_net_pnl_pct)
      : livePnlPct != null && livePnlPct > 0
        ? livePnlPct
        : null;

  // Dynamic gauge bounds (default -15% to +25%, expanding cleanly if protection rules exceed range)
  const rawMin = Math.min(-15, hardStopPct != null ? hardStopPct - 5 : -15);
  const rawMax = Math.max(
    25,
    trailingTpActPct != null ? trailingTpActPct + 10 : 25,
    primaryTpPct != null ? primaryTpPct + 5 : 25,
    beActivationPct != null ? beActivationPct + 10 : 25,
  );
  const minPct = Math.floor(rawMin / 5) * 5;
  const maxPct = Math.ceil(rawMax / 5) * 5;
  const span = Math.max(1, maxPct - minPct);
  const toPos = (pct: number) => ((clamp(pct, minPct, maxPct) - minPct) / span) * 100;

  const zeroPos = toPos(0);
  const hardStopPos = hardStopPct != null ? toPos(hardStopPct) : null;
  const beProtectedPos = beProtectedPct != null ? toPos(beProtectedPct) : null;
  const beActivationPos = beActivationPct != null ? toPos(beActivationPct) : null;
  const tpThresholdPct = trailingTpActPct ?? primaryTpPct;
  const tpThresholdPos = tpThresholdPct != null ? toPos(tpThresholdPct) : null;
  const livePos = livePnlPct != null ? toPos(livePnlPct) : zeroPos;
  const peakPos = peakPct != null ? toPos(peakPct) : null;

  // 5m Buy / Sell flow ratio
  const buys5m = Math.max(0, token.buys_5m || 0);
  const sells5m = Math.max(0, token.sells_5m || 0);
  const totalTx5m = buys5m + sells5m;
  const buySharePct = totalTx5m > 0 ? Math.round((buys5m / totalTx5m) * 100) : null;
  const sellSharePct = buySharePct != null ? 100 - buySharePct : null;

  const entrySol = position.remaining_cost_sol;
  const liveSol =
    livePnlPct != null
      ? Math.max(0, entrySol * (1 + livePnlPct / 100))
      : position.current_value_sol ?? null;
  const peakSol = peakPct != null ? Math.max(0, entrySol * (1 + peakPct / 100)) : null;

  const indicatorColor =
    livePnlPct == null
      ? "bg-slate-300"
      : livePnlPct < -0.05
        ? "bg-rose-400 shadow-[0_0_10px_rgba(251,113,133,0.65)]"
        : livePnlPct > 0.05
          ? "bg-emerald-400 shadow-[0_0_10px_rgba(52,211,153,0.65)]"
          : "bg-sky-300 shadow-[0_0_8px_rgba(125,211,252,0.55)]";

  return (
    <div className="rounded-xl border border-slate-800/80 bg-[#0a0f1c] px-3 py-2.5 space-y-2">
      {/* Header Row */}
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-[11px] font-mono">
        <div className="flex items-center gap-2 text-slate-400">
          <span className="font-semibold tracking-wider text-slate-300">
            RISK GAUGE ({minPct}% to +{maxPct}%)
          </span>
          {livePnlPct != null && (
            <span
              className={`font-semibold tabular-nums ${
                livePnlPct > 0
                  ? "text-emerald-400"
                  : livePnlPct < 0
                    ? "text-rose-400"
                    : "text-slate-300"
              }`}
            >
              {fmtSignedPct(livePnlPct)}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[10px]">
          {hardStopPct != null && (
            <span className="text-rose-400">Hard Stop: {hardStopPct.toFixed(0)}%</span>
          )}
          {beActivationPct != null && beProtectedPct != null && (
            <span className="text-cyan-300/90">
              BE Shield: +{beActivationPct.toFixed(0)}% / +{beProtectedPct.toFixed(0)}%
            </span>
          )}
          {trailingTpActPct != null && trailingTpPullbackPct != null && (
            <span className="text-amber-300/90">
              Trailing TP: +{trailingTpActPct.toFixed(0)}% / -{trailingTpPullbackPct.toFixed(0)}%
            </span>
          )}
          {trailingTpActPct == null && primaryTpPct != null && (
            <span className="text-emerald-300/90">TP1: +{primaryTpPct.toFixed(0)}%</span>
          )}
          {hardStopPct == null &&
            beActivationPct == null &&
            trailingTpActPct == null &&
            primaryTpPct == null && (
              <span className="text-slate-500">No active protection rules</span>
            )}
        </div>
      </div>

      {/* Horizontal Gauge Track */}
      <div className="relative h-3.5 w-full overflow-hidden rounded-full bg-[#131a2b] border border-slate-800/70">
        {/* Hard-stop danger zone */}
        {hardStopPos != null && (
          <div
            className="absolute inset-y-0 left-0 bg-rose-500/25"
            style={{ width: `${hardStopPos}%` }}
          />
        )}

        {/* Break-even / profit build zone */}
        {beProtectedPos != null && tpThresholdPos != null && tpThresholdPos > beProtectedPos && (
          <div
            className="absolute inset-y-0 bg-cyan-500/20"
            style={{
              left: `${beProtectedPos}%`,
              width: `${tpThresholdPos - beProtectedPos}%`,
            }}
          />
        )}

        {/* Trailing TP / Take-Profit green zone */}
        {tpThresholdPos != null && (
          <div
            className="absolute inset-y-0 right-0 bg-emerald-500/20"
            style={{ left: `${tpThresholdPos}%` }}
          />
        )}

        {/* Default subtle green/red tint when no rules are configured */}
        {hardStopPos == null && tpThresholdPos == null && (
          <>
            <div
              className="absolute inset-y-0 left-0 bg-rose-500/10"
              style={{ width: `${zeroPos}%` }}
            />
            <div
              className="absolute inset-y-0 right-0 bg-emerald-500/10"
              style={{ left: `${zeroPos}%` }}
            />
          </>
        )}

        {/* 0% Entry Baseline Marker */}
        <div
          className="absolute inset-y-0 w-px bg-slate-500/70"
          style={{ left: `${zeroPos}%` }}
          title="Entry (0%)"
        />

        {/* Hard Stop Marker */}
        {hardStopPos != null && (
          <div
            className="absolute inset-y-0 w-0.5 bg-rose-500"
            style={{ left: `${hardStopPos}%` }}
            title={`Hard Stop: ${hardStopPct}%`}
          />
        )}

        {/* BE Protected Floor Marker */}
        {beProtectedPos != null && (
          <div
            className="absolute inset-y-0 w-0.5 bg-cyan-400/90"
            style={{ left: `${beProtectedPos}%` }}
            title={`BE Protected Floor: +${beProtectedPct}%`}
          />
        )}

        {/* BE Activation Marker */}
        {beActivationPos != null && (
          <div
            className="absolute inset-y-0 w-0.5 bg-cyan-400/70"
            style={{ left: `${beActivationPos}%` }}
            title={`BE Activation: +${beActivationPct}%`}
          />
        )}

        {/* Trailing TP / TP1 Marker */}
        {tpThresholdPos != null && (
          <div
            className="absolute inset-y-0 w-0.5 bg-amber-400"
            style={{ left: `${tpThresholdPos}%` }}
            title={
              trailingTpActPct != null
                ? `Trailing TP Activation: +${trailingTpActPct}%`
                : `TP1 Target: +${primaryTpPct}%`
            }
          />
        )}

        {/* Peak PnL Marker */}
        {peakPos != null && (
          <div
            className="absolute top-1/2 h-2.5 w-1 -translate-x-1/2 -translate-y-1/2 rounded-full bg-slate-300/75"
            style={{ left: `${peakPos}%` }}
            title={`Peak PnL: ${fmtSignedPct(peakPct!)}`}
          />
        )}

        {/* Live Current PnL Pill */}
        <div
          className={`absolute top-1/2 h-3.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full transition-all duration-300 ${indicatorColor}`}
          style={{ left: `${clamp(livePos, 1.5, 98.5)}%` }}
          title={livePnlPct != null ? `Live PnL: ${fmtSignedPct(livePnlPct)}` : "Live PnL unavailable"}
        />
      </div>

      {/* Footer Row */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono tabular-nums">
        <div className="text-slate-400">
          {peakSol != null && peakPct != null ? (
            <>
              Peak SOL: <span className="text-slate-200">{peakSol.toFixed(4)} SOL</span>{" "}
              <span className="text-slate-400">({fmtSignedPct(peakPct)})</span>
            </>
          ) : liveSol != null ? (
            <>
              Est. Val: <span className="text-slate-200">{liveSol.toFixed(4)} SOL</span>{" "}
              <span className="text-slate-500">(Entry {entrySol.toFixed(4)})</span>
            </>
          ) : (
            <>Entry: {entrySol.toFixed(4)} SOL</>
          )}
        </div>

        <div className="text-slate-400">
          5m Flow:{" "}
          {buySharePct != null && sellSharePct != null ? (
            <>
              <span className="text-emerald-400 font-medium">{buySharePct}% buys</span>
              <span className="text-slate-600"> / </span>
              <span className="text-rose-400 font-medium">{sellSharePct}% sells</span>
            </>
          ) : (
            <span className="text-slate-500">No 5m trades</span>
          )}
        </div>
      </div>
    </div>
  );
}

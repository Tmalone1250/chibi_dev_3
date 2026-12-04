"use client";

import { useState } from "react";
import { Lock, Shield } from "lucide-react";
import { ProtectionManager } from "@/components/ProtectionManager";
import type {
  PaperPositionRecord,
  PaperTradeRecord,
  PortfolioResponse,
  ProtectionPresetRecord,
} from "@/lib/trading-types";

interface PortfolioPanelProps {
  authenticated: boolean;
  portfolio: PortfolioResponse | null;
  trades: PaperTradeRecord[];
  presets: ProtectionPresetRecord[];
  onRequestUnlock: () => void;
  onRefresh: () => Promise<void>;
  onSelectMint: (mint: string) => void;
}

export function PortfolioPanel({
  authenticated,
  portfolio,
  trades,
  presets,
  onRequestUnlock,
  onRefresh,
  onSelectMint,
}: PortfolioPanelProps) {
  const [editingPos, setEditingPos] = useState<PaperPositionRecord | null>(null);
  const [quickSellBusy, setQuickSellBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const quickSell = async (pos: PaperPositionRecord, pct: number) => {
    setQuickSellBusy(`${pos.position_id}-${pct}`);
    setErr(null);
    try {
      const qRes = await fetch("/api/paper/quotes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          side: "SELL",
          mint: pos.mint,
          position_id: pos.position_id,
          sell_pct: pct,
        }),
      });
      const qJson = await qRes.json();
      if (!qRes.ok) throw new Error(qJson?.detail || "Sell quote failed");

      const cRes = await fetch("/api/paper/trades/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          quote_id: qJson.quote_id,
          mint: pos.mint,
          side: "SELL",
          input_amount_atomic: qJson.input_amount_atomic,
          position_id: pos.position_id,
        }),
      });
      const cJson = await cRes.json();
      if (!cRes.ok) throw new Error(cJson?.detail || "Sell confirmation failed");
      await onRefresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Sell failed.");
    } finally {
      setQuickSellBusy(null);
    }
  };

  if (!authenticated) {
    return (
      <div className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-8 text-center space-y-3">
        <Lock className="mx-auto h-7 w-7 text-amber-300" />
        <div className="text-sm font-semibold text-slate-100">Paper Portfolio Locked</div>
        <p className="mx-auto max-w-md text-xs text-slate-400">
          Unlock your operator session to view your paper SOL balance, open holdings, active protections, and transaction history.
        </p>
        <button
          type="button"
          onClick={onRequestUnlock}
          className="rounded-lg bg-amber-500/20 px-4 py-2 text-xs font-semibold text-amber-200 ring-1 ring-amber-500/40 hover:bg-amber-500/30"
        >
          Unlock Operator Session
        </button>
      </div>
    );
  }

  const acc = portfolio?.account;
  const totalEquity =
    acc && acc.estimated_open_value_sol != null
      ? acc.sol_balance + acc.estimated_open_value_sol
      : null;

  return (
    <div className="space-y-5">
      {err && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-950/30 px-4 py-2.5 text-xs text-rose-200">
          {err}
        </div>
      )}

      {/* Portfolio Summary Strip */}
      {acc && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <div className="rounded-2xl border border-amber-500/25 bg-[#0c1220] p-4">
            <div className="text-[11px] font-medium text-amber-300">Paper SOL Balance</div>
            <div className="mt-1 text-xl font-bold text-slate-50 tabular-nums">
              {acc.sol_balance.toFixed(4)} <span className="text-xs font-normal text-slate-400">SOL</span>
            </div>
            <div className="text-[11px] text-slate-500 tabular-nums">Initial {acc.initial_sol.toFixed(2)} SOL</div>
          </div>
          <div className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-4">
            <div className="text-[11px] text-slate-400">Total Valuation</div>
            <div className="mt-1 text-xl font-bold text-slate-50 tabular-nums">
              {totalEquity != null ? `${totalEquity.toFixed(4)} SOL` : "Partial"}
            </div>
            <div className="text-[11px] text-slate-500 tabular-nums">
              Open Cost {acc.total_open_cost_sol.toFixed(4)} SOL
            </div>
          </div>
          <div className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-4">
            <div className="text-[11px] text-slate-400">Unrealized PnL</div>
            <div
              className={`mt-1 text-xl font-bold tabular-nums ${
                acc.estimated_unrealized_pnl_sol == null
                  ? "text-slate-400"
                  : acc.estimated_unrealized_pnl_sol >= 0
                    ? "text-emerald-400"
                    : "text-rose-400"
              }`}
            >
              {acc.estimated_unrealized_pnl_sol != null
                ? `${acc.estimated_unrealized_pnl_sol >= 0 ? "+" : ""}${acc.estimated_unrealized_pnl_sol.toFixed(4)} SOL`
                : "Unknown"}
            </div>
            <div className="text-[11px] text-slate-500">{acc.open_positions_count} open holdings</div>
          </div>
          <div className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-4">
            <div className="text-[11px] text-slate-400">Realized Net PnL</div>
            <div
              className={`mt-1 text-xl font-bold tabular-nums ${
                acc.realized_pnl_sol >= 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {acc.realized_pnl_sol >= 0 ? "+" : ""}
              {acc.realized_pnl_sol.toFixed(4)} SOL
            </div>
            <div className="text-[11px] text-slate-500">{acc.closed_positions_count} closed positions</div>
          </div>
        </div>
      )}

      {/* Open Holdings */}
      <div className="rounded-2xl border border-slate-800/80 bg-[#0c1220] overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-3">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Open Paper Holdings ({portfolio?.open_positions.length ?? 0})
          </h2>
          <span className="text-[11px] text-amber-300/80">PAPER MODE</span>
        </div>
        {(portfolio?.open_positions.length ?? 0) === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500">
            No open paper positions. Select any token in Discover to preview a paper buy quote.
          </div>
        ) : (
          <div className="divide-y divide-slate-800/70">
            {portfolio!.open_positions.map((pos) => (
              <div key={pos.position_id} className="p-4 flex flex-wrap items-center justify-between gap-3 hover:bg-slate-800/25">
                <div className="min-w-[160px]">
                  <button
                    type="button"
                    onClick={() => onSelectMint(pos.mint)}
                    className="text-sm font-bold text-sky-300 hover:underline"
                  >
                    {pos.symbol}
                  </button>
                  <div className="text-[11px] text-slate-400 tabular-nums">
                    {pos.remaining_token_ui.toLocaleString()} tokens · Cost {pos.remaining_cost_sol.toFixed(4)} SOL
                  </div>
                </div>
                <div className="text-xs tabular-nums">
                  <div className="text-slate-200">
                    Val: {pos.current_value_sol != null ? `${pos.current_value_sol.toFixed(4)} SOL` : "Unknown"}
                  </div>
                  <div
                    className={`text-[11px] font-medium ${
                      pos.unrealized_pnl_pct == null
                        ? "text-slate-500"
                        : pos.unrealized_pnl_pct >= 0
                          ? "text-emerald-400"
                          : "text-rose-400"
                    }`}
                  >
                    uPnL:{" "}
                    {pos.unrealized_pnl_pct != null
                      ? `${pos.unrealized_pnl_pct >= 0 ? "+" : ""}${pos.unrealized_pnl_pct.toFixed(1)}%`
                      : "Unknown"}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setEditingPos(pos)}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-[#070a12] px-2.5 py-1.5 text-[11px] font-medium text-slate-200 hover:border-sky-500/50"
                  >
                    <Shield className="h-3.5 w-3.5 text-sky-400" />
                    {pos.protection ? `${pos.protection.status} v${pos.protection.config_version}` : "Protect"}
                  </button>
                  {[50, 100].map((pct) => (
                    <button
                      key={pct}
                      type="button"
                      disabled={quickSellBusy !== null}
                      onClick={() => void quickSell(pos, pct)}
                      className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-2.5 py-1.5 text-[11px] font-medium text-rose-200 hover:bg-rose-500/20 disabled:opacity-50"
                    >
                      {quickSellBusy === `${pos.position_id}-${pct}` ? "..." : pct === 100 ? "Close" : `Sell ${pct}%`}
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {editingPos && (
        <ProtectionManager
          position={editingPos}
          presets={presets}
          onUpdated={async () => {
            await onRefresh();
            setEditingPos(null);
          }}
          onClose={() => setEditingPos(null)}
        />
      )}

      {/* Transaction History */}
      <div className="rounded-2xl border border-slate-800/80 bg-[#0c1220] overflow-x-auto">
        <div className="border-b border-slate-800/80 px-4 py-3 text-xs font-semibold uppercase tracking-wider text-slate-300">
          Paper Transaction History ({trades.length})
        </div>
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800/80 text-[11px] text-slate-500">
            <tr>
              <th className="px-4 py-2.5">Side</th>
              <th className="px-4 py-2.5">Token</th>
              <th className="px-4 py-2.5">SOL</th>
              <th className="px-4 py-2.5">Authority</th>
              <th className="px-4 py-2.5 text-right">Realized PnL</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60 tabular-nums">
            {trades.length === 0 ? (
              <tr>
                <td colSpan={5} className="px-4 py-8 text-center text-slate-500">
                  No paper transactions settled yet.
                </td>
              </tr>
            ) : (
              trades.slice(0, 30).map((t) => (
                <tr key={t.trade_id} className="hover:bg-slate-800/25">
                  <td className={`px-4 py-2.5 font-semibold ${t.side === "BUY" ? "text-emerald-400" : "text-rose-400"}`}>
                    {t.side}
                  </td>
                  <td className="px-4 py-2.5">
                    <button
                      type="button"
                      onClick={() => onSelectMint(t.mint)}
                      className="font-medium text-slate-100 hover:text-sky-300"
                    >
                      {t.symbol}
                    </button>
                  </td>
                  <td className="px-4 py-2.5 text-slate-300">{t.sol_amount.toFixed(4)}</td>
                  <td className="px-4 py-2.5 text-[11px] text-slate-400">
                    {t.execution_authority === "MANUAL_USER" ? "Manual" : `Protection (${t.protection_rule_key || "rule"})`}
                  </td>
                  <td
                    className={`px-4 py-2.5 text-right font-medium ${
                      t.realized_pnl_sol == null
                        ? "text-slate-500"
                        : t.realized_pnl_sol >= 0
                          ? "text-emerald-400"
                          : "text-rose-400"
                    }`}
                  >
                    {t.realized_pnl_sol != null
                      ? `${t.realized_pnl_sol >= 0 ? "+" : ""}${t.realized_pnl_sol.toFixed(4)} SOL`
                      : "—"}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

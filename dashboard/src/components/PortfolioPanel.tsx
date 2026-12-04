"use client";

import { useState } from "react";
import { Shield, Lock } from "lucide-react";
import { ProtectionManager } from "@/components/ProtectionManager";
import type {
  PaperPositionRecord,
  PaperTradeRecord,
  PortfolioResponse,
  PriceAlertRecord,
  ProtectionPresetRecord,
} from "@/lib/trading-types";

interface PortfolioPanelProps {
  authenticated: boolean;
  portfolio: PortfolioResponse | null;
  trades: PaperTradeRecord[];
  presets: ProtectionPresetRecord[];
  alerts: PriceAlertRecord[];
  onRefresh: () => Promise<void>;
  onSelectMint: (mint: string) => void;
}

export function PortfolioPanel({
  authenticated,
  portfolio,
  trades,
  presets,
  alerts,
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
      <div className="rounded-xl border border-slate-800 bg-[#0b1222] p-8 text-center space-y-2">
        <Lock className="mx-auto h-6 w-6 text-amber-300" />
        <div className="text-sm font-semibold text-slate-100">Paper Portfolio Locked</div>
        <p className="text-xs text-slate-400">
          Unlock your operator session in the top bar to view paper SOL balance, open positions, protections, and trade history.
        </p>
      </div>
    );
  }

  const acc = portfolio?.account;

  return (
    <div className="space-y-5">
      {err && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-4 py-2 text-xs text-rose-200">
          {err}
        </div>
      )}

      {acc && (
        <div className="grid gap-3 sm:grid-cols-4">
          <div className="rounded-xl border border-amber-500/30 bg-[#0b1222] p-4">
            <div className="text-[11px] text-amber-300">PAPER SOL Balance</div>
            <div className="mt-1 text-xl font-semibold text-slate-100">{acc.sol_balance.toFixed(4)} SOL</div>
            <div className="text-[11px] text-slate-500">Initial: {acc.initial_sol.toFixed(2)} SOL</div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-[#0b1222] p-4">
            <div className="text-[11px] text-slate-400">Open Cost Basis</div>
            <div className="mt-1 text-xl font-semibold text-slate-100">{acc.total_open_cost_sol.toFixed(4)} SOL</div>
            <div className="text-[11px] text-slate-500">{acc.open_positions_count} open positions</div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-[#0b1222] p-4">
            <div className="text-[11px] text-slate-400">Est. Unrealized PnL</div>
            <div className="mt-1 text-xl font-semibold text-slate-100">
              {acc.estimated_unrealized_pnl_sol != null
                ? `${acc.estimated_unrealized_pnl_sol >= 0 ? "+" : ""}${acc.estimated_unrealized_pnl_sol.toFixed(4)} SOL`
                : "Unknown"}
            </div>
            <div className="text-[11px] text-slate-500">
              {acc.valuation_complete ? "Live valued" : "Partial valuation"}
            </div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-[#0b1222] p-4">
            <div className="text-[11px] text-slate-400">Realized Paper PnL</div>
            <div
              className={`mt-1 text-xl font-semibold ${
                acc.realized_pnl_sol >= 0 ? "text-emerald-300" : "text-rose-300"
              }`}
            >
              {acc.realized_pnl_sol >= 0 ? "+" : ""}
              {acc.realized_pnl_sol.toFixed(4)} SOL
            </div>
            <div className="text-[11px] text-slate-500">{acc.closed_positions_count} closed positions</div>
          </div>
        </div>
      )}

      {/* Open Positions */}
      <div className="rounded-xl border border-slate-800 bg-[#0b1222] overflow-x-auto">
        <div className="border-b border-slate-800 px-4 py-3 text-xs font-semibold text-slate-200">
          Open Paper Positions ({portfolio?.open_positions.length ?? 0})
        </div>
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 text-[11px] text-slate-400">
            <tr>
              <th className="px-3 py-2">Token</th>
              <th className="px-3 py-2">Remaining</th>
              <th className="px-3 py-2">Cost Basis</th>
              <th className="px-3 py-2">Est. Value / uPnL</th>
              <th className="px-3 py-2">Protection</th>
              <th className="px-3 py-2 text-right">Manual Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70">
            {(portfolio?.open_positions.length ?? 0) === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-slate-500">
                  No open paper positions. Select any token in Discovery to request a paper BUY quote.
                </td>
              </tr>
            ) : (
              portfolio!.open_positions.map((pos) => (
                <tr key={pos.position_id} className="hover:bg-slate-800/30">
                  <td className="px-3 py-2.5">
                    <button
                      type="button"
                      onClick={() => onSelectMint(pos.mint)}
                      className="font-semibold text-sky-300 hover:underline"
                    >
                      {pos.symbol}
                    </button>
                    <div className="text-[10px] text-slate-500">
                      Entry: {pos.entry_price_usd ? `$${pos.entry_price_usd.toFixed(6)}` : "—"}
                    </div>
                  </td>
                  <td className="px-3 py-2.5 text-slate-200">{pos.remaining_token_ui.toLocaleString()}</td>
                  <td className="px-3 py-2.5 text-slate-200">{pos.remaining_cost_sol.toFixed(4)} SOL</td>
                  <td className="px-3 py-2.5">
                    <div>{pos.current_value_sol != null ? `${pos.current_value_sol.toFixed(4)} SOL` : "Unknown"}</div>
                    <div
                      className={`text-[10px] ${
                        (pos.unrealized_pnl_sol ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {pos.unrealized_pnl_pct != null ? `${pos.unrealized_pnl_pct >= 0 ? "+" : ""}${pos.unrealized_pnl_pct.toFixed(1)}%` : "—"}
                    </div>
                  </td>
                  <td className="px-3 py-2.5">
                    <button
                      type="button"
                      onClick={() => setEditingPos(pos)}
                      className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-200 hover:bg-slate-800"
                    >
                      <Shield className="h-3 w-3 text-sky-400" />
                      {pos.protection ? `${pos.protection.status} (v${pos.protection.config_version})` : "Configure"}
                    </button>
                  </td>
                  <td className="px-3 py-2.5 text-right space-x-1">
                    {[50, 100].map((pct) => (
                      <button
                        key={pct}
                        type="button"
                        disabled={quickSellBusy !== null}
                        onClick={() => void quickSell(pos, pct)}
                        className="rounded border border-rose-500/40 bg-rose-500/10 px-2 py-1 text-[11px] text-rose-200 hover:bg-rose-500/20 disabled:opacity-50"
                      >
                        {quickSellBusy === `${pos.position_id}-${pct}` ? "..." : pct === 100 ? "Close 100%" : `Sell ${pct}%`}
                      </button>
                    ))}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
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

      {/* Closed Positions & Trade History */}
      <div className="grid gap-5 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-[#0b1222] overflow-x-auto">
          <div className="border-b border-slate-800 px-4 py-3 text-xs font-semibold text-slate-200">
            Paper Transaction History ({trades.length})
          </div>
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 text-[11px] text-slate-400">
              <tr>
                <th className="px-3 py-2">Side</th>
                <th className="px-3 py-2">Token</th>
                <th className="px-3 py-2">SOL</th>
                <th className="px-3 py-2">Authority</th>
                <th className="px-3 py-2">Realized PnL</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {trades.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-6 text-center text-slate-500">
                    No paper trades recorded yet.
                  </td>
                </tr>
              ) : (
                trades.slice(0, 25).map((t) => (
                  <tr key={t.trade_id}>
                    <td className={`px-3 py-2 font-semibold ${t.side === "BUY" ? "text-emerald-300" : "text-rose-300"}`}>
                      {t.side}
                    </td>
                    <td className="px-3 py-2 text-slate-200">{t.symbol}</td>
                    <td className="px-3 py-2 text-slate-300">{t.sol_amount.toFixed(4)}</td>
                    <td className="px-3 py-2 text-[10px] text-slate-400">
                      {t.execution_authority}
                      {t.protection_rule_key ? ` (${t.protection_rule_key})` : ""}
                    </td>
                    <td className="px-3 py-2 text-slate-300">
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

        <div className="rounded-xl border border-slate-800 bg-[#0b1222] overflow-x-auto">
          <div className="border-b border-slate-800 px-4 py-3 text-xs font-semibold text-slate-200">
            Non-Executing Price Alerts ({alerts.length})
          </div>
          <div className="divide-y divide-slate-800/70 text-xs">
            {alerts.length === 0 ? (
              <div className="px-4 py-6 text-center text-slate-500">
                No price alerts configured. Price alerts never execute trades.
              </div>
            ) : (
              alerts.map((a) => (
                <div key={a.alert_id} className="flex items-center justify-between px-4 py-2.5">
                  <div>
                    <span className="font-semibold text-slate-100">{a.symbol}</span>{" "}
                    <span className="text-slate-400">
                      {a.direction} ${a.target_price_usd}
                    </span>
                    <span className="ml-2 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                      {a.status}
                    </span>
                  </div>
                  {a.status === "ACTIVE" && (
                    <button
                      type="button"
                      onClick={() =>
                        void fetch(`/api/paper/alerts/${encodeURIComponent(a.alert_id)}`, {
                          method: "DELETE",
                        }).then(() => onRefresh())
                      }
                      className="text-[11px] text-slate-400 hover:text-rose-300"
                    >
                      Cancel
                    </button>
                  )}
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

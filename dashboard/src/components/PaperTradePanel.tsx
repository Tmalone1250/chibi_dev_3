"use client";

import { useState } from "react";
import { ArrowDownUp, CheckCircle2, Lock, ShieldAlert } from "lucide-react";
import type {
  PaperPositionRecord,
  PaperQuoteResponse,
  ProtectionConfig,
  ProtectionPresetRecord,
} from "@/lib/trading-types";

interface PaperTradePanelProps {
  mint: string;
  symbol: string;
  pairAddress: string;
  authenticated: boolean;
  openPosition?: PaperPositionRecord | null;
  presets: ProtectionPresetRecord[];
  onTradeSettled: () => Promise<void>;
}

const EMPTY_PROTECTION: ProtectionConfig = {
  stop_loss: { enabled: false, pnl_pct: 12, price_usd: null },
  breakeven: { enabled: false, activation_pnl_pct: 10, protected_net_return_pct: 1 },
  trailing_take_profit: { enabled: false, activation_pnl_pct: 20, pullback_from_peak_price_pct: 10 },
  trailing_stop_loss: { enabled: false, pullback_from_peak_price_pct: 12 },
  take_profit_targets: [],
};

export function PaperTradePanel({
  mint,
  symbol,
  pairAddress,
  authenticated,
  openPosition,
  presets,
  onTradeSettled,
}: PaperTradePanelProps) {
  const [side, setSide] = useState<"BUY" | "SELL">("BUY");
  const [solAmount, setSolAmount] = useState("0.25");
  const [sellPct, setSellPct] = useState("50");
  const [slippageBps, setSlippageBps] = useState("300");
  const [attachProtection, setAttachProtection] = useState(false);
  const [preBuyProtection, setPreBuyProtection] = useState<ProtectionConfig>(EMPTY_PROTECTION);

  const [quote, setQuote] = useState<PaperQuoteResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const requestQuote = async () => {
    setBusy(true);
    setError(null);
    setFeedback(null);
    setQuote(null);
    try {
      const payload =
        side === "BUY"
          ? {
              side: "BUY",
              mint,
              pair_address: pairAddress || undefined,
              sol_amount: Number(solAmount),
              max_slippage_bps: Number(slippageBps) || 300,
            }
          : {
              side: "SELL",
              mint,
              pair_address: pairAddress || undefined,
              position_id: openPosition?.position_id,
              sell_pct: Number(sellPct),
              max_slippage_bps: Number(slippageBps) || 300,
            };
      const res = await fetch("/api/paper/quotes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const json = await res.json();
      if (!res.ok) throw new Error(json?.detail || `Quote failed (HTTP ${res.status})`);
      setQuote(json as PaperQuoteResponse);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to fetch Jupiter quote.");
    } finally {
      setBusy(false);
    }
  };

  const confirmTrade = async () => {
    if (!quote) return;
    setBusy(true);
    setError(null);
    setFeedback(null);
    try {
      const res = await fetch("/api/paper/trades/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          quote_id: quote.quote_id,
          mint: quote.mint,
          side: quote.side,
          input_amount_atomic: quote.input_amount_atomic,
          position_id: quote.position_id || undefined,
          max_slippage_bps: quote.slippage_bps,
          protection_config: side === "BUY" && attachProtection ? preBuyProtection : undefined,
        }),
      });
      const json = await res.json();
      if (!res.ok) throw new Error(json?.detail || `Confirmation failed (HTTP ${res.status})`);
      setQuote(null);
      setFeedback(
        `PAPER ${quote.side} settled: ${json.trade.token_amount_ui} ${symbol} for ${json.trade.sol_amount} SOL.`,
      );
      await onTradeSettled();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Trade confirmation failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-lg border border-amber-500/30 bg-[#070c17] p-4 space-y-3">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <ArrowDownUp className="h-4 w-4 text-amber-300" />
          <h3 className="text-xs font-semibold uppercase tracking-wider text-amber-200">
            Manual Paper Trading · ${symbol}
          </h3>
        </div>
        <span className="rounded border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold text-amber-200">
          PAPER ONLY
        </span>
      </div>

      {!authenticated ? (
        <div className="flex items-center gap-2 rounded border border-slate-800 bg-slate-900/60 p-3 text-xs text-slate-400">
          <Lock className="h-4 w-4 text-slate-400 shrink-0" />
          <span>Unlock your operator session in the header to request paper quotes and confirm trades.</span>
        </div>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-1.5">
            <button
              type="button"
              onClick={() => {
                setSide("BUY");
                setQuote(null);
              }}
              className={`rounded-lg border py-1.5 text-xs font-semibold ${
                side === "BUY"
                  ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-200"
                  : "border-slate-800 text-slate-400"
              }`}
            >
              PAPER BUY
            </button>
            <button
              type="button"
              onClick={() => {
                setSide("SELL");
                setQuote(null);
              }}
              disabled={!openPosition}
              className={`rounded-lg border py-1.5 text-xs font-semibold disabled:opacity-40 ${
                side === "SELL"
                  ? "border-rose-500/50 bg-rose-500/20 text-rose-200"
                  : "border-slate-800 text-slate-400"
              }`}
            >
              PAPER SELL {openPosition ? `(${openPosition.remaining_token_ui.toLocaleString()})` : "(No Pos)"}
            </button>
          </div>

          {side === "BUY" ? (
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <input
                  type="number"
                  step="0.05"
                  min="0.01"
                  value={solAmount}
                  onChange={(e) => {
                    setSolAmount(e.target.value);
                    setQuote(null);
                  }}
                  className="w-28 rounded border border-slate-700 bg-[#0b1222] px-2.5 py-1.5 text-xs text-slate-100"
                />
                <span className="text-xs text-slate-400">SOL</span>
                {["0.1", "0.25", "0.5", "1.0"].map((v) => (
                  <button
                    key={v}
                    type="button"
                    onClick={() => {
                      setSolAmount(v);
                      setQuote(null);
                    }}
                    className="rounded border border-slate-800 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
                  >
                    {v}
                  </button>
                ))}
              </div>

              <label className="flex items-center gap-2 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={attachProtection}
                  onChange={(e) => setAttachProtection(e.target.checked)}
                />
                Attach optional pre-buy position protection
              </label>

              {attachProtection && (
                <div className="rounded border border-slate-800 bg-[#0b1222] p-2.5 space-y-2 text-[11px]">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-slate-400">Load preset (form only):</span>
                    {presets.map((p) => (
                      <button
                        key={p.preset_id}
                        type="button"
                        onClick={() => setPreBuyProtection(p.config)}
                        className="rounded border border-slate-700 px-2 py-0.5 text-sky-300 hover:bg-slate-800"
                      >
                        {p.name}
                      </button>
                    ))}
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <label className="flex items-center gap-1.5 text-slate-300">
                      <input
                        type="checkbox"
                        checked={preBuyProtection.stop_loss.enabled}
                        onChange={(e) =>
                          setPreBuyProtection({
                            ...preBuyProtection,
                            stop_loss: { ...preBuyProtection.stop_loss, enabled: e.target.checked },
                          })
                        }
                      />
                      SL %:
                      <input
                        type="number"
                        value={preBuyProtection.stop_loss.pnl_pct ?? 12}
                        onChange={(e) =>
                          setPreBuyProtection({
                            ...preBuyProtection,
                            stop_loss: { ...preBuyProtection.stop_loss, pnl_pct: Number(e.target.value) },
                          })
                        }
                        className="w-14 rounded border border-slate-700 bg-[#070c17] px-1.5 py-0.5 text-slate-100"
                      />
                    </label>
                    <label className="flex items-center gap-1.5 text-slate-300">
                      <input
                        type="checkbox"
                        checked={preBuyProtection.breakeven.enabled}
                        onChange={(e) =>
                          setPreBuyProtection({
                            ...preBuyProtection,
                            breakeven: { ...preBuyProtection.breakeven, enabled: e.target.checked },
                          })
                        }
                      />
                      BE arm %:
                      <input
                        type="number"
                        value={preBuyProtection.breakeven.activation_pnl_pct}
                        onChange={(e) =>
                          setPreBuyProtection({
                            ...preBuyProtection,
                            breakeven: { ...preBuyProtection.breakeven, activation_pnl_pct: Number(e.target.value) },
                          })
                        }
                        className="w-14 rounded border border-slate-700 bg-[#070c17] px-1.5 py-0.5 text-slate-100"
                      />
                    </label>
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="flex items-center gap-2">
              <input
                type="number"
                min="1"
                max="100"
                value={sellPct}
                onChange={(e) => {
                  setSellPct(e.target.value);
                  setQuote(null);
                }}
                className="w-24 rounded border border-slate-700 bg-[#0b1222] px-2.5 py-1.5 text-xs text-slate-100"
              />
              <span className="text-xs text-slate-400">% of remaining</span>
              {["25", "50", "75", "100"].map((pct) => (
                <button
                  key={pct}
                  type="button"
                  onClick={() => {
                    setSellPct(pct);
                    setQuote(null);
                  }}
                  className="rounded border border-slate-800 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
                >
                  {pct}%
                </button>
              ))}
            </div>
          )}

          <div className="flex items-center justify-between gap-2 text-[11px] text-slate-400">
            <label className="flex items-center gap-1.5">
              Max Slippage (bps):
              <input
                type="number"
                value={slippageBps}
                onChange={(e) => setSlippageBps(e.target.value)}
                className="w-16 rounded border border-slate-700 bg-[#0b1222] px-1.5 py-0.5 text-slate-200"
              />
            </label>
            <button
              type="button"
              onClick={() => void requestQuote()}
              disabled={busy}
              className="rounded-lg border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-xs font-medium text-sky-200 hover:bg-sky-500/25 disabled:opacity-50"
            >
              {busy ? "Quoting..." : "Get Jupiter Quote"}
            </button>
          </div>

          {quote && (
            <div className="rounded-lg border border-sky-500/40 bg-sky-950/20 p-3 space-y-2 text-xs">
              <div className="flex items-center justify-between font-semibold text-sky-200">
                <span>Quote Preview ({quote.side})</span>
                <span className="font-mono text-[10px] text-slate-400">{quote.quote_id}</span>
              </div>
              <div className="grid grid-cols-2 gap-1.5 text-[11px] text-slate-300">
                <div>SOL: {quote.sol_amount} SOL</div>
                <div>Tokens: {quote.token_amount_ui.toLocaleString()} {symbol}</div>
                <div>Est. Fee: {quote.estimated_fee_lamports != null ? `${quote.estimated_fee_lamports} lamports` : "Unknown"}</div>
                <div>Price Impact: {quote.price_impact_pct != null ? `${quote.price_impact_pct.toFixed(2)}%` : "Unknown"}</div>
              </div>
              <button
                type="button"
                onClick={() => void confirmTrade()}
                disabled={busy}
                className="w-full rounded-lg border border-emerald-500/50 bg-emerald-500/20 py-1.5 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/30 disabled:opacity-50"
              >
                {busy ? "Settling Paper Trade..." : `Confirm Explicit PAPER ${quote.side}`}
              </button>
            </div>
          )}

          {error && (
            <div className="flex items-center gap-1.5 rounded border border-rose-500/40 bg-rose-950/30 px-2.5 py-2 text-xs text-rose-200">
              <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
              <span>{error}</span>
            </div>
          )}
          {feedback && (
            <div className="flex items-center gap-1.5 rounded border border-emerald-500/40 bg-emerald-950/30 px-2.5 py-2 text-xs text-emerald-200">
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
              <span>{feedback}</span>
            </div>
          )}
        </>
      )}
    </div>
  );
}

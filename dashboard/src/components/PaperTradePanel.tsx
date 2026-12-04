"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, ChevronDown, ChevronUp, Lock, ShieldAlert } from "lucide-react";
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
  availableSol: number | null;
  openPosition?: PaperPositionRecord | null;
  presets: ProtectionPresetRecord[];
  amountPresets: number[];
  defaultSlippageBps: number;
  defaultMaxImpactPct: number;
  onRequestUnlock: () => void;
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
  availableSol,
  openPosition,
  presets,
  amountPresets,
  defaultSlippageBps,
  defaultMaxImpactPct,
  onRequestUnlock,
  onTradeSettled,
}: PaperTradePanelProps) {
  const [side, setSide] = useState<"BUY" | "SELL">("BUY");
  const [solAmount, setSolAmount] = useState(String(amountPresets[1] ?? 0.25));
  const [sellMode, setSellMode] = useState<"PCT" | "QTY">("PCT");
  const [sellPct, setSellPct] = useState("50");
  const [sellTokenQty, setSellTokenQty] = useState("");
  const [slippageBps, setSlippageBps] = useState(String(defaultSlippageBps));
  const [maxImpactPct, setMaxImpactPct] = useState(String(defaultMaxImpactPct));

  const [showProtection, setShowProtection] = useState(false);
  const [attachProtection, setAttachProtection] = useState(false);
  const [preBuyProtection, setPreBuyProtection] = useState<ProtectionConfig>(EMPTY_PROTECTION);

  const [quote, setQuote] = useState<PaperQuoteResponse | null>(null);
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  // Invalidate any incompatible quote when token, position, or defaults change
  useEffect(() => {
    setQuote(null);
    setError(null);
    setFeedback(null);
  }, [mint, openPosition?.position_id]);

  useEffect(() => {
    setSlippageBps(String(defaultSlippageBps));
    setMaxImpactPct(String(defaultMaxImpactPct));
  }, [defaultSlippageBps, defaultMaxImpactPct]);

  // Quote expiration countdown
  useEffect(() => {
    if (!quote) {
      setSecondsLeft(null);
      return;
    }
    const update = () => {
      const rem = Math.max(0, Math.ceil((new Date(quote.expires_at).getTime() - Date.now()) / 1000));
      setSecondsLeft(rem);
      if (rem <= 0) setQuote(null);
    };
    update();
    const id = setInterval(update, 1000);
    return () => clearInterval(id);
  }, [quote]);

  const invalidateQuote = () => {
    setQuote(null);
    setError(null);
  };

  const requestQuote = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    setFeedback(null);
    setQuote(null);
    try {
      let payload: Record<string, unknown>;
      if (side === "BUY") {
        payload = {
          side: "BUY",
          mint,
          pair_address: pairAddress || undefined,
          sol_amount: Number(solAmount),
          max_slippage_bps: Number(slippageBps) || defaultSlippageBps,
          max_price_impact_pct: Number(maxImpactPct) || defaultMaxImpactPct,
        };
      } else {
        const dec = openPosition?.token_decimals ?? 6;
        payload = {
          side: "SELL",
          mint,
          pair_address: pairAddress || undefined,
          position_id: openPosition?.position_id,
          max_slippage_bps: Number(slippageBps) || defaultSlippageBps,
          max_price_impact_pct: Number(maxImpactPct) || defaultMaxImpactPct,
          ...(sellMode === "QTY"
            ? { token_amount_atomic: Math.max(1, Math.floor(Number(sellTokenQty) * 10 ** dec)) }
            : { sell_pct: Number(sellPct) }),
        };
      }
      const res = await fetch("/api/paper/quotes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const json = await res.json();
      if (!res.ok) throw new Error(json?.detail || `Quote failed (HTTP ${res.status})`);
      setQuote(json as PaperQuoteResponse);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to retrieve Jupiter quote.");
    } finally {
      setBusy(false);
    }
  };

  const confirmTrade = async () => {
    if (!quote || busy) return;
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
          max_price_impact_pct: Number(maxImpactPct) || defaultMaxImpactPct,
          protection_config: side === "BUY" && attachProtection ? preBuyProtection : undefined,
        }),
      });
      const json = await res.json();
      if (!res.ok) throw new Error(json?.detail || `Confirmation failed (HTTP ${res.status})`);
      setQuote(null);
      setFeedback(
        `PAPER ${quote.side} settled: ${json.trade.token_amount_ui.toLocaleString()} ${symbol} for ${json.trade.sol_amount} SOL.`,
      );
      await onTradeSettled();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Trade confirmation failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-xl border border-amber-500/25 bg-[#0a0f1c] p-4 space-y-3">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold tracking-wide text-amber-300 ring-1 ring-amber-500/30">
            PAPER TRADING
          </span>
          {availableSol !== null && authenticated && (
            <span className="text-xs text-slate-400 tabular-nums">
              Bal: <strong className="text-slate-200">{availableSol.toFixed(4)} SOL</strong>
            </span>
          )}
        </div>
        {openPosition && (
          <span className="text-[11px] text-slate-400 tabular-nums">
            Holding: {openPosition.remaining_token_ui.toLocaleString()} {symbol}
          </span>
        )}
      </div>

      {!authenticated ? (
        <button
          type="button"
          onClick={onRequestUnlock}
          className="flex w-full items-center justify-center gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 py-2.5 text-xs font-medium text-amber-200 transition hover:bg-amber-500/20"
        >
          <Lock className="h-3.5 w-3.5" />
          Unlock Operator Session to Paper Trade
        </button>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-1.5 rounded-lg bg-[#070a12] p-1">
            <button
              type="button"
              onClick={() => {
                setSide("BUY");
                invalidateQuote();
              }}
              className={`rounded-md py-2 text-xs font-semibold transition ${
                side === "BUY"
                  ? "bg-emerald-500/20 text-emerald-200 ring-1 ring-emerald-500/40"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Buy ${symbol}
            </button>
            <button
              type="button"
              disabled={!openPosition}
              onClick={() => {
                setSide("SELL");
                invalidateQuote();
              }}
              className={`rounded-md py-2 text-xs font-semibold transition disabled:opacity-35 ${
                side === "SELL"
                  ? "bg-rose-500/20 text-rose-200 ring-1 ring-rose-500/40"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Sell ${symbol}
            </button>
          </div>

          {side === "BUY" ? (
            <div className="space-y-2.5">
              <div className="flex items-center gap-2">
                <div className="relative flex-1">
                  <input
                    type="number"
                    step="0.05"
                    min="0.01"
                    value={solAmount}
                    onChange={(e) => {
                      setSolAmount(e.target.value);
                      invalidateQuote();
                    }}
                    className="w-full rounded-lg border border-slate-700/90 bg-[#070a12] py-2 pl-3 pr-12 text-sm font-medium text-slate-100 tabular-nums focus:border-sky-500 focus:outline-none"
                  />
                  <span className="pointer-events-none absolute right-3 top-2.5 text-xs font-medium text-slate-400">
                    SOL
                  </span>
                </div>
              </div>
              <div className="grid grid-cols-4 gap-1.5">
                {amountPresets.map((v) => (
                  <button
                    key={v}
                    type="button"
                    onClick={() => {
                      setSolAmount(String(v));
                      invalidateQuote();
                    }}
                    className={`rounded-lg border py-1.5 text-xs font-medium tabular-nums transition ${
                      Number(solAmount) === v
                        ? "border-sky-500/50 bg-sky-500/15 text-sky-200"
                        : "border-slate-800 bg-[#070a12] text-slate-300 hover:border-slate-700"
                    }`}
                  >
                    {v} SOL
                  </button>
                ))}
              </div>

              {/* Progressive disclosure for optional pre-buy position protection */}
              <div className="rounded-lg border border-slate-800/80 bg-[#070a12]">
                <button
                  type="button"
                  onClick={() => setShowProtection((v) => !v)}
                  className="flex w-full items-center justify-between px-3 py-2 text-xs text-slate-300"
                >
                  <span>Optional Pre-Buy Protection {attachProtection ? "(Enabled)" : ""}</span>
                  {showProtection ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                </button>
                {showProtection && (
                  <div className="space-y-2.5 border-t border-slate-800/80 p-3 text-[11px]">
                    <label className="flex items-center gap-2 text-slate-200">
                      <input
                        type="checkbox"
                        checked={attachProtection}
                        onChange={(e) => setAttachProtection(e.target.checked)}
                      />
                      Authorize protection plan on purchase confirmation
                    </label>
                    {attachProtection && (
                      <>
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
                          <label className="flex items-center justify-between rounded border border-slate-800 px-2 py-1.5">
                            <span className="flex items-center gap-1">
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
                              SL %
                            </span>
                            <input
                              type="number"
                              value={preBuyProtection.stop_loss.pnl_pct ?? 12}
                              onChange={(e) =>
                                setPreBuyProtection({
                                  ...preBuyProtection,
                                  stop_loss: { ...preBuyProtection.stop_loss, pnl_pct: Number(e.target.value) },
                                })
                              }
                              className="w-12 rounded border border-slate-700 bg-[#0a0f1c] px-1 py-0.5 text-right"
                            />
                          </label>
                          <label className="flex items-center justify-between rounded border border-slate-800 px-2 py-1.5">
                            <span className="flex items-center gap-1">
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
                              BE %
                            </span>
                            <input
                              type="number"
                              value={preBuyProtection.breakeven.activation_pnl_pct}
                              onChange={(e) =>
                                setPreBuyProtection({
                                  ...preBuyProtection,
                                  breakeven: { ...preBuyProtection.breakeven, activation_pnl_pct: Number(e.target.value) },
                                })
                              }
                              className="w-12 rounded border border-slate-700 bg-[#0a0f1c] px-1 py-0.5 text-right"
                            />
                          </label>
                        </div>
                        <p className="text-[10px] text-slate-500">
                          Trigger prices and break-even floors are not guaranteed fill prices.
                        </p>
                      </>
                    )}
                  </div>
                )}
              </div>
            </div>
          ) : (
            <div className="space-y-2.5">
              <div className="flex items-center gap-2 text-[11px]">
                <button
                  type="button"
                  onClick={() => {
                    setSellMode("PCT");
                    invalidateQuote();
                  }}
                  className={`rounded px-2 py-1 ${sellMode === "PCT" ? "bg-slate-800 text-slate-100" : "text-slate-400"}`}
                >
                  By Percentage
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setSellMode("QTY");
                    invalidateQuote();
                  }}
                  className={`rounded px-2 py-1 ${sellMode === "QTY" ? "bg-slate-800 text-slate-100" : "text-slate-400"}`}
                >
                  By Token Quantity
                </button>
              </div>
              {sellMode === "PCT" ? (
                <div className="grid grid-cols-4 gap-1.5">
                  {["25", "50", "75", "100"].map((pct) => (
                    <button
                      key={pct}
                      type="button"
                      onClick={() => {
                        setSellPct(pct);
                        invalidateQuote();
                      }}
                      className={`rounded-lg border py-2 text-xs font-semibold transition ${
                        sellPct === pct
                          ? "border-rose-500/50 bg-rose-500/15 text-rose-200"
                          : "border-slate-800 bg-[#070a12] text-slate-300"
                      }`}
                    >
                      {pct}%
                    </button>
                  ))}
                </div>
              ) : (
                <input
                  type="number"
                  min="0"
                  step="any"
                  value={sellTokenQty}
                  onChange={(e) => {
                    setSellTokenQty(e.target.value);
                    invalidateQuote();
                  }}
                  placeholder={`Max ${openPosition?.remaining_token_ui.toLocaleString() ?? 0} ${symbol}`}
                  className="w-full rounded-lg border border-slate-700 bg-[#070a12] px-3 py-2 text-sm text-slate-100 tabular-nums"
                />
              )}
            </div>
          )}

          <div className="flex items-center justify-between gap-2 text-[11px] text-slate-400">
            <span>
              Slippage {(Number(slippageBps) / 100).toFixed(1)}% · Max Impact {maxImpactPct}%
            </span>
            <button
              type="button"
              onClick={() => void requestQuote()}
              disabled={busy}
              className="rounded-lg bg-sky-500/20 px-3.5 py-2 text-xs font-semibold text-sky-200 ring-1 ring-sky-500/40 transition hover:bg-sky-500/30 disabled:opacity-50"
            >
              {busy ? "Quoting..." : "Preview Quote"}
            </button>
          </div>

          {quote && (
            <div className="rounded-lg border border-sky-500/35 bg-sky-950/20 p-3 space-y-2.5 text-xs">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-sky-200">PAPER {quote.side} Quote</span>
                <span className="font-mono text-[10px] text-amber-300 tabular-nums">
                  Expires in {secondsLeft ?? 0}s
                </span>
              </div>
              <div className="grid grid-cols-2 gap-1.5 text-[11px] text-slate-300 tabular-nums">
                <div>Est. SOL: {quote.sol_amount} SOL</div>
                <div>Est. Tokens: {quote.token_amount_ui.toLocaleString()}</div>
                <div>Est. Sim Fee: {quote.estimated_fee_lamports != null ? `${quote.estimated_fee_lamports} lamports` : "Unknown"}</div>
                <div>Price Impact: {quote.price_impact_pct != null ? `${quote.price_impact_pct.toFixed(2)}%` : "Unknown"}</div>
              </div>
              <button
                type="button"
                onClick={() => void confirmTrade()}
                disabled={busy}
                className={`w-full rounded-lg py-2.5 text-xs font-semibold transition disabled:opacity-50 ${
                  quote.side === "BUY"
                    ? "bg-emerald-500 text-slate-950 hover:bg-emerald-400"
                    : "bg-rose-500 text-white hover:bg-rose-400"
                }`}
              >
                {busy ? "Settling..." : `Confirm Explicit PAPER ${quote.side}`}
              </button>
            </div>
          )}

          {error && (
            <div className="flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-950/30 px-3 py-2 text-xs text-rose-200">
              <ShieldAlert className="h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}
          {feedback && (
            <div className="flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-950/30 px-3 py-2 text-xs text-emerald-200">
              <CheckCircle2 className="h-4 w-4 shrink-0" />
              <span>{feedback}</span>
            </div>
          )}
        </>
      )}
    </div>
  );
}

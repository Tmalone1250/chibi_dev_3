"use client";

import { useState } from "react";
import type {
  PaperPositionRecord,
  ProtectionConfig,
  ProtectionPresetRecord,
} from "@/lib/trading-types";

interface ProtectionManagerProps {
  position: PaperPositionRecord;
  presets: ProtectionPresetRecord[];
  onUpdated: () => Promise<void>;
  onClose: () => void;
}

const DEFAULT_CFG: ProtectionConfig = {
  stop_loss: { enabled: false, pnl_pct: 12, price_usd: null },
  breakeven: { enabled: false, activation_pnl_pct: 10, protected_net_return_pct: 1 },
  trailing_take_profit: { enabled: false, activation_pnl_pct: 20, pullback_from_peak_price_pct: 10 },
  trailing_stop_loss: { enabled: false, pullback_from_peak_price_pct: 12 },
  take_profit_targets: [
    { target_id: "tp-1", enabled: false, trigger_mode: "PNL_PCT", trigger_value: 25, sell_pct: 50, quantity_basis: "REMAINING" },
  ],
};

export function ProtectionManager({
  position,
  presets,
  onUpdated,
  onClose,
}: ProtectionManagerProps) {
  const [cfg, setCfg] = useState<ProtectionConfig>(position.protection?.config ?? DEFAULT_CFG);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const savePlan = async () => {
    setBusy(true);
    setErr(null);
    try {
      const res = await fetch(`/api/paper/positions/${encodeURIComponent(position.position_id)}/protection`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ config: cfg }),
      });
      const json = await res.json();
      if (!res.ok) throw new Error(json?.detail || `Save failed (HTTP ${res.status})`);
      await onUpdated();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to save protection plan.");
    } finally {
      setBusy(false);
    }
  };

  const toggleStatus = async (action: "disable" | "enable" | "cancel") => {
    const pid = position.protection?.protection_id;
    if (!pid) return;
    setBusy(true);
    setErr(null);
    try {
      const url =
        action === "cancel"
          ? `/api/paper/protections/${encodeURIComponent(pid)}`
          : `/api/paper/protections/${encodeURIComponent(pid)}/${action}`;
      const res = await fetch(url, { method: action === "cancel" ? "DELETE" : "POST" });
      if (!res.ok) {
        const json = await res.json().catch(() => ({}));
        throw new Error(json?.detail || `Action failed (HTTP ${res.status})`);
      }
      await onUpdated();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Action failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-lg border border-sky-500/30 bg-[#080e1c] p-4 space-y-3 text-xs">
      <div className="flex items-center justify-between">
        <div>
          <div className="font-semibold text-slate-100">
            Position Protection · ${position.symbol}
          </div>
          <div className="text-[11px] text-slate-400">
            {position.protection
              ? `Status: ${position.protection.status} · v${position.protection.config_version}`
              : "No active protection plan"}
          </div>
        </div>
        <button type="button" onClick={onClose} className="text-slate-400 hover:text-slate-200">
          Close
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <span className="text-slate-400">Presets (form only):</span>
        {presets.map((p) => (
          <button
            key={p.preset_id}
            type="button"
            onClick={() => setCfg(p.config)}
            className="rounded border border-slate-700 px-2 py-0.5 text-sky-300 hover:bg-slate-800"
          >
            {p.name}
          </button>
        ))}
      </div>

      <div className="grid gap-2 sm:grid-cols-2">
        <label className="flex items-center justify-between rounded border border-slate-800 p-2">
          <span className="flex items-center gap-1.5">
            <input
              type="checkbox"
              checked={cfg.stop_loss.enabled}
              onChange={(e) => setCfg({ ...cfg, stop_loss: { ...cfg.stop_loss, enabled: e.target.checked } })}
            />
            Stop Loss (% loss)
          </span>
          <input
            type="number"
            value={cfg.stop_loss.pnl_pct ?? 12}
            onChange={(e) => setCfg({ ...cfg, stop_loss: { ...cfg.stop_loss, pnl_pct: Number(e.target.value) } })}
            className="w-16 rounded border border-slate-700 bg-[#0b1222] px-1.5 py-0.5 text-right"
          />
        </label>

        <label className="flex items-center justify-between rounded border border-slate-800 p-2">
          <span className="flex items-center gap-1.5">
            <input
              type="checkbox"
              checked={cfg.breakeven.enabled}
              onChange={(e) => setCfg({ ...cfg, breakeven: { ...cfg.breakeven, enabled: e.target.checked } })}
            />
            Break-Even (arm% / floor%)
          </span>
          <span className="flex items-center gap-1">
            <input
              type="number"
              value={cfg.breakeven.activation_pnl_pct}
              onChange={(e) =>
                setCfg({ ...cfg, breakeven: { ...cfg.breakeven, activation_pnl_pct: Number(e.target.value) } })
              }
              className="w-12 rounded border border-slate-700 bg-[#0b1222] px-1 py-0.5 text-right"
            />
            <input
              type="number"
              value={cfg.breakeven.protected_net_return_pct}
              onChange={(e) =>
                setCfg({ ...cfg, breakeven: { ...cfg.breakeven, protected_net_return_pct: Number(e.target.value) } })
              }
              className="w-12 rounded border border-slate-700 bg-[#0b1222] px-1 py-0.5 text-right"
            />
          </span>
        </label>

        <label className="flex items-center justify-between rounded border border-slate-800 p-2">
          <span className="flex items-center gap-1.5">
            <input
              type="checkbox"
              checked={cfg.trailing_stop_loss.enabled}
              onChange={(e) =>
                setCfg({ ...cfg, trailing_stop_loss: { ...cfg.trailing_stop_loss, enabled: e.target.checked } })
              }
            />
            Trailing SL (pullback %)
          </span>
          <input
            type="number"
            value={cfg.trailing_stop_loss.pullback_from_peak_price_pct}
            onChange={(e) =>
              setCfg({
                ...cfg,
                trailing_stop_loss: {
                  ...cfg.trailing_stop_loss,
                  pullback_from_peak_price_pct: Number(e.target.value),
                },
              })
            }
            className="w-16 rounded border border-slate-700 bg-[#0b1222] px-1.5 py-0.5 text-right"
          />
        </label>

        <label className="flex items-center justify-between rounded border border-slate-800 p-2">
          <span className="flex items-center gap-1.5">
            <input
              type="checkbox"
              checked={cfg.trailing_take_profit.enabled}
              onChange={(e) =>
                setCfg({ ...cfg, trailing_take_profit: { ...cfg.trailing_take_profit, enabled: e.target.checked } })
              }
            />
            Trailing TP (arm% / pull%)
          </span>
          <span className="flex items-center gap-1">
            <input
              type="number"
              value={cfg.trailing_take_profit.activation_pnl_pct}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  trailing_take_profit: { ...cfg.trailing_take_profit, activation_pnl_pct: Number(e.target.value) },
                })
              }
              className="w-12 rounded border border-slate-700 bg-[#0b1222] px-1 py-0.5 text-right"
            />
            <input
              type="number"
              value={cfg.trailing_take_profit.pullback_from_peak_price_pct}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  trailing_take_profit: {
                    ...cfg.trailing_take_profit,
                    pullback_from_peak_price_pct: Number(e.target.value),
                  },
                })
              }
              className="w-12 rounded border border-slate-700 bg-[#0b1222] px-1 py-0.5 text-right"
            />
          </span>
        </label>
      </div>

      <p className="text-[10px] text-slate-500">
        Trigger prices and break-even floors are not guaranteed execution prices under slippage, gaps, or thin liquidity.
      </p>

      {err && <div className="text-xs text-rose-300">{err}</div>}

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void savePlan()}
          disabled={busy}
          className="rounded-lg border border-sky-500/50 bg-sky-500/20 px-3 py-1.5 font-semibold text-sky-100 hover:bg-sky-500/30 disabled:opacity-50"
        >
          {busy ? "Saving..." : "Authorize & Save Protection"}
        </button>
        {position.protection && position.protection.status === "ACTIVE" && (
          <button
            type="button"
            onClick={() => void toggleStatus("disable")}
            disabled={busy}
            className="rounded-lg border border-amber-500/40 px-2.5 py-1.5 text-amber-200 hover:bg-amber-500/15"
          >
            Disable
          </button>
        )}
        {position.protection && position.protection.status === "DISABLED" && (
          <button
            type="button"
            onClick={() => void toggleStatus("enable")}
            disabled={busy}
            className="rounded-lg border border-emerald-500/40 px-2.5 py-1.5 text-emerald-200 hover:bg-emerald-500/15"
          >
            Enable
          </button>
        )}
        {position.protection && position.protection.status !== "CANCELED" && position.protection.status !== "FILLED" && (
          <button
            type="button"
            onClick={() => void toggleStatus("cancel")}
            disabled={busy}
            className="rounded-lg border border-rose-500/40 px-2.5 py-1.5 text-rose-200 hover:bg-rose-500/15"
          >
            Cancel Plan
          </button>
        )}
      </div>
    </div>
  );
}

"use client";

import { useEffect, useState } from "react";
import { Lock, Unlock } from "lucide-react";
import type {
  OutcomeAnalyticsResponse,
  ProvidersHealthResponse,
  ProviderRuntimeState,
  RecommendationOutcomeItem,
  SystemHealthResponse,
} from "@/lib/discovery-types";
import type { PriceAlertRecord, ProtectionPresetRecord } from "@/lib/trading-types";

interface SettingsPanelProps {
  health: SystemHealthResponse | null;
  providers: ProvidersHealthResponse | null;
  outcomes: RecommendationOutcomeItem[];
  presets: ProtectionPresetRecord[];
  alerts: PriceAlertRecord[];
  authConfigured: boolean;
  authenticated: boolean;
  amountPresets: number[];
  defaultSlippageBps: number;
  defaultMaxImpactPct: number;
  onUpdatePrefs: (prefs: { amountPresets: number[]; defaultSlippageBps: number; defaultMaxImpactPct: number }) => void;
  onUnlock: (token: string) => Promise<void>;
  onLock: () => Promise<void>;
  onRefresh: () => Promise<void>;
}

function statePill(state: ProviderRuntimeState): string {
  switch (state) {
    case "connected":
      return "bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/30";
    case "rate_limited":
      return "bg-amber-500/15 text-amber-300 ring-1 ring-amber-500/30";
    case "degraded":
      return "bg-orange-500/15 text-orange-300 ring-1 ring-orange-500/30";
    case "unavailable":
      return "bg-rose-500/15 text-rose-300 ring-1 ring-rose-500/30";
    case "not_tested":
      return "bg-sky-500/15 text-sky-300 ring-1 ring-sky-500/30";
    default:
      return "bg-slate-800 text-slate-400";
  }
}

function fmtPct(v: number | null | undefined): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`;
}

export function SettingsPanel({
  health,
  providers,
  outcomes,
  presets,
  alerts,
  authConfigured,
  authenticated,
  amountPresets,
  defaultSlippageBps,
  defaultMaxImpactPct,
  onUpdatePrefs,
  onUnlock,
  onLock,
  onRefresh,
}: SettingsPanelProps) {
  const [tokenInput, setTokenInput] = useState("");
  const [presetsCsv, setPresetsCsv] = useState(amountPresets.join(", "));
  const [slippage, setSlippage] = useState(String(defaultSlippageBps));
  const [impact, setImpact] = useState(String(defaultMaxImpactPct));
  const [savedNotice, setSavedNotice] = useState(false);
  const [analytics, setAnalytics] = useState<OutcomeAnalyticsResponse | null>(null);
  const [cohortFilter, setCohortFilter] = useState<string>("");

  useEffect(() => {
    const qs = cohortFilter ? `?methodology_version=${encodeURIComponent(cohortFilter)}` : "";
    fetch(`/api/outcomes/analytics${qs}`, { cache: "no-store" })
      .then((r) => (r.ok ? (r.json() as Promise<OutcomeAnalyticsResponse>) : null))
      .then((d) => {
        if (d) setAnalytics(d);
      })
      .catch(() => {});
  }, [cohortFilter, outcomes.length]);

  const savePrefs = (e: React.FormEvent) => {
    e.preventDefault();
    const parsed = presetsCsv
      .split(",")
      .map((s) => Number(s.trim()))
      .filter((n) => Number.isFinite(n) && n > 0)
      .slice(0, 4);
    onUpdatePrefs({
      amountPresets: parsed.length > 0 ? parsed : [0.1, 0.25, 0.5, 1.0],
      defaultSlippageBps: Math.max(10, Math.min(5000, Number(slippage) || 300)),
      defaultMaxImpactPct: Math.max(0.1, Math.min(50, Number(impact) || 5)),
    });
    setSavedNotice(true);
    setTimeout(() => setSavedNotice(false), 1800);
  };

  const birdeye = providers?.providers.find((p) => p.name === "birdeye");

  return (
    <div className="space-y-5">
      {/* 1. Operator Session Access */}
      <section className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-5 space-y-3">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-slate-100">Operator Session Access</h2>
            <p className="text-xs text-slate-400">
              Required to request paper quotes, confirm trades, and manage position protections.
            </p>
          </div>
          <span
            className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium ${
              authenticated
                ? "bg-emerald-500/15 text-emerald-300"
                : "bg-amber-500/15 text-amber-300"
            }`}
          >
            {authenticated ? <Unlock className="h-3.5 w-3.5" /> : <Lock className="h-3.5 w-3.5" />}
            {authenticated ? "Unlocked" : authConfigured ? "Locked" : "Token Unconfigured"}
          </span>
        </div>

        {authenticated ? (
          <button
            type="button"
            onClick={() => void onLock()}
            className="rounded-lg border border-slate-700 bg-slate-800 px-3.5 py-2 text-xs font-medium text-slate-200 hover:bg-slate-700"
          >
            Lock Operator Session
          </button>
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void onUnlock(tokenInput).then(() => setTokenInput(""));
            }}
            className="flex flex-wrap items-center gap-2"
          >
            <input
              type="password"
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              placeholder="Enter TERMINAL_OPERATOR_TOKEN..."
              className="w-64 rounded-lg border border-slate-700 bg-[#070a12] px-3 py-2 text-xs text-slate-100"
            />
            <button
              type="submit"
              className="rounded-lg bg-emerald-500/20 px-4 py-2 text-xs font-semibold text-emerald-200 ring-1 ring-emerald-500/40 hover:bg-emerald-500/30"
            >
              Unlock Session
            </button>
          </form>
        )}
      </section>

      {/* 2. Paper Trading Preferences */}
      <section className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-5 space-y-3">
        <h2 className="text-sm font-semibold text-slate-100">Paper Trading Preferences</h2>
        <form onSubmit={savePrefs} className="grid gap-3 sm:grid-cols-3 text-xs">
          <label className="space-y-1">
            <span className="text-slate-400">Quick SOL Presets (comma-separated)</span>
            <input
              type="text"
              value={presetsCsv}
              onChange={(e) => setPresetsCsv(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-[#070a12] px-3 py-2 text-slate-100"
            />
          </label>
          <label className="space-y-1">
            <span className="text-slate-400">Default Max Slippage (bps)</span>
            <input
              type="number"
              value={slippage}
              onChange={(e) => setSlippage(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-[#070a12] px-3 py-2 text-slate-100"
            />
          </label>
          <label className="space-y-1">
            <span className="text-slate-400">Default Max Price Impact (%)</span>
            <input
              type="number"
              step="0.5"
              value={impact}
              onChange={(e) => setImpact(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-[#070a12] px-3 py-2 text-slate-100"
            />
          </label>
          <div className="sm:col-span-3 flex items-center gap-3">
            <button
              type="submit"
              className="rounded-lg bg-sky-500/20 px-4 py-2 text-xs font-semibold text-sky-200 ring-1 ring-sky-500/40 hover:bg-sky-500/30"
            >
              Save Preferences
            </button>
            {savedNotice && <span className="text-emerald-400">Saved locally</span>}
          </div>
        </form>
      </section>

      {/* 3. Provider Health & Birdeye Budget */}
      <section className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-100">Market Data Providers &amp; System Health</h2>
            <p className="text-xs text-slate-400">
              {health
                ? `Backend ${health.status.toUpperCase()} · DuckDB v${health.database.schema_version} · RSS ${health.rss_mb} MiB`
                : "Checking backend connectivity..."}
            </p>
          </div>
          {birdeye && (
            <div className="text-right text-[11px] text-slate-400 tabular-nums">
              <div>
                Birdeye CU: {String(birdeye.telemetry.local_estimated_cu_month ?? birdeye.telemetry.cu_used_month ?? 0)} /{" "}
                {String(birdeye.telemetry.cu_monthly_budget ?? 2500000)}
              </div>
              <div className="text-[10px] text-slate-500">
                Source: {String(birdeye.telemetry.usage_source ?? "local_estimate")}
              </div>
            </div>
          )}
        </div>
        <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
          {(providers?.providers ?? []).map((p) => (
            <div key={p.name} className="rounded-xl border border-slate-800/80 bg-[#0a0f1c] p-3 text-xs">
              <div className="flex items-center justify-between">
                <span className="font-semibold capitalize text-slate-100">{p.name}</span>
                <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${statePill(p.state)}`}>
                  {p.state.replace("_", " ")}
                </span>
              </div>
              <div className="mt-1.5 text-[11px] text-slate-500 tabular-nums">
                {p.success_count} ok · {p.error_count} err · {p.rate_limit_count} 429
              </div>
              {p.last_error && (
                <div className="mt-1 truncate text-[10px] text-rose-300" title={p.last_error}>
                  {p.last_error}
                </div>
              )}
            </div>
          ))}
        </div>
      </section>

      {/* 4. Protection Presets & Non-Executing Price Alerts */}
      {authenticated && (
        <div className="grid gap-5 lg:grid-cols-2">
          <section className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-5 space-y-2.5">
            <h2 className="text-sm font-semibold text-slate-100">Protection Presets ({presets.length})</h2>
            <p className="text-[11px] text-slate-500">
              Presets only populate protection forms and never auto-authorize orders.
            </p>
            <div className="space-y-2">
              {presets.map((p) => (
                <div key={p.preset_id} className="rounded-xl border border-slate-800 bg-[#0a0f1c] p-3 text-xs">
                  <div className="font-semibold text-slate-100">{p.name}</div>
                  <div className="mt-0.5 text-[11px] text-slate-400">{p.description}</div>
                </div>
              ))}
            </div>
          </section>

          <section className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-5 space-y-2.5">
            <h2 className="text-sm font-semibold text-slate-100">Non-Executing Price Alerts ({alerts.length})</h2>
            {alerts.length === 0 ? (
              <p className="text-xs text-slate-500">No active or triggered alerts.</p>
            ) : (
              <div className="space-y-2">
                {alerts.map((a) => (
                  <div key={a.alert_id} className="flex items-center justify-between rounded-xl border border-slate-800 bg-[#0a0f1c] px-3 py-2 text-xs">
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
                ))}
              </div>
            )}
          </section>
        </div>
      )}

      {/* 5. Lightweight Recommendation Outcomes */}
      <section className="rounded-2xl border border-slate-800/80 bg-[#0c1220] overflow-x-auto">
        <div className="border-b border-slate-800/80 px-5 py-3">
          <h2 className="text-sm font-semibold text-slate-100">
            Recommendation Forward Market Observations ({outcomes.length})
          </h2>
          <p className="text-[11px] text-slate-500">
            Pool-pinned market returns at +1m, +5m, +15m, and +30m. Observations only — not executable trading profits.
          </p>
        </div>
        <table className="w-full text-left text-xs tabular-nums">
          <thead className="border-b border-slate-800/80 text-[11px] text-slate-500">
            <tr>
              <th className="px-4 py-2">Token</th>
              <th className="px-4 py-2">Rank</th>
              <th className="px-4 py-2">+1m</th>
              <th className="px-4 py-2">+5m</th>
              <th className="px-4 py-2">+15m</th>
              <th className="px-4 py-2">+30m</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60">
            {outcomes.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-6 text-center text-slate-500">
                  No recommendation observations recorded yet.
                </td>
              </tr>
            ) : (
              outcomes.slice(0, 15).map((o) => (
                <tr key={o.id}>
                  <td className="px-4 py-2 font-medium text-slate-100">{o.symbol}</td>
                  <td className="px-4 py-2 text-slate-400">{o.rank_score != null ? o.rank_score.toFixed(1) : "—"}</td>
                  <td className="px-4 py-2">{o.status_1m === "OBSERVED" ? fmtPct(o.return_1m_pct) : <span className="text-slate-500">{o.status_1m}</span>}</td>
                  <td className="px-4 py-2">{o.status_5m === "OBSERVED" ? fmtPct(o.return_5m_pct) : <span className="text-slate-500">{o.status_5m}</span>}</td>
                  <td className="px-4 py-2">{o.status_15m === "OBSERVED" ? fmtPct(o.return_15m_pct) : <span className="text-slate-500">{o.status_15m}</span>}</td>
                  <td className="px-4 py-2">{o.status_30m === "OBSERVED" ? fmtPct(o.return_30m_pct) : <span className="text-slate-500">{o.status_30m}</span>}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </section>

      {/* 6. Signal-Quality Outcome Analytics */}
      <section className="rounded-2xl border border-slate-800/80 bg-[#0c1220] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-100">
              Signal-Quality Analytics ({analytics?.total_outcomes ?? 0} outcomes)
            </h2>
            <p className="text-[11px] text-slate-500">
              Descriptive forward market observations by score band, state, evidence quality, and risk. Not predictive or executable profit.
            </p>
          </div>
          {analytics && Object.keys(analytics.methodology_cohorts).length > 0 && (
            <select
              value={cohortFilter}
              onChange={(e) => setCohortFilter(e.target.value)}
              className="rounded-lg border border-slate-800 bg-[#0a0f1c] px-2.5 py-1 text-xs text-slate-200"
            >
              <option value="">All cohorts</option>
              {Object.entries(analytics.methodology_cohorts).map(([mv, cnt]) => (
                <option key={mv} value={mv}>
                  {mv} ({cnt})
                </option>
              ))}
            </select>
          )}
        </div>
        {analytics && (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs tabular-nums">
                <thead className="border-b border-slate-800/80 text-[11px] text-slate-500">
                  <tr>
                    <th className="px-3 py-1.5">Score Band</th>
                    <th className="px-3 py-1.5">n</th>
                    <th className="px-3 py-1.5">+5m Cov</th>
                    <th className="px-3 py-1.5">+5m Med</th>
                    <th className="px-3 py-1.5">+5m Pos%</th>
                    <th className="px-3 py-1.5">Med MFE</th>
                    <th className="px-3 py-1.5">Med MAE</th>
                    <th className="px-3 py-1.5">Sev DD%</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {Object.entries(analytics.by_score_band).map(([band, g]) => {
                    const h5 = g.horizons["5m"];
                    return (
                      <tr key={band}>
                        <td className="px-3 py-1.5 font-medium text-slate-200">{band}</td>
                        <td className="px-3 py-1.5 text-slate-400">{g.sample_count}</td>
                        <td className="px-3 py-1.5 text-slate-400">{h5 ? `${h5.coverage_pct}%` : "—"}</td>
                        <td className="px-3 py-1.5">{h5?.median_return_pct != null ? fmtPct(h5.median_return_pct) : "—"}</td>
                        <td className="px-3 py-1.5 text-slate-300">{h5?.positive_return_freq_pct != null ? `${h5.positive_return_freq_pct}%` : "—"}</td>
                        <td className="px-3 py-1.5">{g.median_mfe_pct != null ? fmtPct(g.median_mfe_pct) : "—"}</td>
                        <td className="px-3 py-1.5">{g.median_mae_pct != null ? fmtPct(g.median_mae_pct) : "—"}</td>
                        <td className="px-3 py-1.5 text-slate-300">{g.severe_drawdown_freq_pct != null ? `${g.severe_drawdown_freq_pct}%` : "—"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-2 text-[11px]">
              <div className="rounded-xl border border-slate-800/70 bg-[#0a0f1c] p-2.5 space-y-1">
                <div className="font-semibold text-slate-300">By Market State</div>
                {Object.entries(analytics.by_market_state).map(([st, g]) => (
                  <div key={st} className="flex justify-between text-slate-400 tabular-nums">
                    <span className="truncate">{st}</span>
                    <span>n={g.sample_count} · 5m {g.horizons["5m"]?.median_return_pct != null ? fmtPct(g.horizons["5m"].median_return_pct) : "—"}</span>
                  </div>
                ))}
              </div>
              <div className="rounded-xl border border-slate-800/70 bg-[#0a0f1c] p-2.5 space-y-1">
                <div className="font-semibold text-slate-300">By Evidence Quality</div>
                {Object.entries(analytics.by_evidence_quality).map(([eq, g]) => (
                  <div key={eq} className="flex justify-between text-slate-400 tabular-nums">
                    <span>{eq}</span>
                    <span>n={g.sample_count} · 5m {g.horizons["5m"]?.median_return_pct != null ? fmtPct(g.horizons["5m"].median_return_pct) : "—"}</span>
                  </div>
                ))}
              </div>
              <div className="rounded-xl border border-slate-800/70 bg-[#0a0f1c] p-2.5 space-y-1">
                <div className="font-semibold text-slate-300">By Risk & Crossings</div>
                {Object.entries(analytics.by_risk_category).map(([rk, g]) => (
                  <div key={rk} className="flex justify-between text-slate-400 tabular-nums">
                    <span className="truncate">{rk}</span>
                    <span>n={g.sample_count} · 5m {g.horizons["5m"]?.median_return_pct != null ? fmtPct(g.horizons["5m"].median_return_pct) : "—"}</span>
                  </div>
                ))}
                <div className="flex justify-between text-sky-300 tabular-nums pt-1 border-t border-slate-800/60">
                  <span>Upward ≥65 crossings</span>
                  <span>n={analytics.upward_threshold_crossings.sample_count}</span>
                </div>
              </div>
            </div>
            <ul className="list-disc pl-4 text-[11px] text-slate-500 space-y-0.5">
              {analytics.sampling_limitations.map((note, idx) => (
                <li key={idx}>{note}</li>
              ))}
            </ul>
          </>
        )}
      </section>
    </div>
  );
}

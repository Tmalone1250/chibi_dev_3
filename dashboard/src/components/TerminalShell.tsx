"use client";

import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Lock,
  RefreshCw,
  Search,
  Sparkles,
  Star,
  TrendingUp,
  Clock,
  BarChart3,
  Unlock,
  Wallet,
} from "lucide-react";
import { PortfolioPanel } from "@/components/PortfolioPanel";
import { TokenDetailPanel } from "@/components/TokenDetailPanel";
import type {
  DiscoveryListResponse,
  ProvidersHealthResponse,
  ProviderRuntimeState,
  RankedTokenItem,
  RecommendationOutcomeItem,
  SystemHealthResponse,
  WatchlistItem,
} from "@/lib/discovery-types";
import type {
  PaperTradeRecord,
  PortfolioResponse,
  PriceAlertRecord,
  ProtectionPresetRecord,
} from "@/lib/trading-types";

type TabId = "recommended" | "trending" | "new" | "portfolio" | "watchlist" | "outcomes";

function fmtUsd(v: number | null | undefined): string {
  if (typeof v !== "number" || !Number.isFinite(v) || v <= 0) return "—";
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `$${(v / 1_000).toFixed(1)}K`;
  if (v < 0.0001) return `$${v.toExponential(2)}`;
  if (v < 1) return `$${v.toFixed(5)}`;
  return `$${v.toFixed(2)}`;
}

function fmtPct(v: number | null | undefined): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`;
}

function providerStateBadge(state: ProviderRuntimeState): string {
  switch (state) {
    case "connected":
      return "border-emerald-500/30 bg-emerald-500/15 text-emerald-300";
    case "rate_limited":
      return "border-amber-500/40 bg-amber-500/15 text-amber-300";
    case "degraded":
      return "border-orange-500/40 bg-orange-500/15 text-orange-300";
    case "unavailable":
      return "border-rose-500/40 bg-rose-500/15 text-rose-300";
    case "not_tested":
      return "border-sky-500/30 bg-sky-500/10 text-sky-300";
    default:
      return "border-slate-700 bg-slate-800/70 text-slate-400";
  }
}

export function TerminalShell() {
  const [tab, setTab] = useState<TabId>("recommended");
  const [health, setHealth] = useState<SystemHealthResponse | null>(null);
  const [providers, setProviders] = useState<ProvidersHealthResponse | null>(null);
  const [recommended, setRecommended] = useState<RankedTokenItem[]>([]);
  const [trending, setTrending] = useState<RankedTokenItem[]>([]);
  const [newlyDiscovered, setNewlyDiscovered] = useState<RankedTokenItem[]>([]);
  const [watchlist, setWatchlist] = useState<WatchlistItem[]>([]);
  const [outcomes, setOutcomes] = useState<RecommendationOutcomeItem[]>([]);

  // Step 3 Paper Trading & Operator Session State
  const [authConfigured, setAuthConfigured] = useState(false);
  const [authenticated, setAuthenticated] = useState(false);
  const [showUnlock, setShowUnlock] = useState(false);
  const [passphrase, setPassphrase] = useState("");
  const [portfolio, setPortfolio] = useState<PortfolioResponse | null>(null);
  const [trades, setTrades] = useState<PaperTradeRecord[]>([]);
  const [presets, setPresets] = useState<ProtectionPresetRecord[]>([]);
  const [alerts, setAlerts] = useState<PriceAlertRecord[]>([]);

  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<RankedTokenItem[] | null>(null);
  const [searching, setSearching] = useState(false);

  const [selectedToken, setSelectedToken] = useState<RankedTokenItem | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshingCycle, setRefreshingCycle] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadPaperData = useCallback(async () => {
    const sRes = await fetch("/api/auth/session", { cache: "no-store" });
    if (!sRes.ok) return;
    const sJson = (await sRes.json()) as { configured: boolean; authenticated: boolean };
    setAuthConfigured(sJson.configured);
    setAuthenticated(sJson.authenticated);
    if (!sJson.authenticated) {
      setPortfolio(null);
      setTrades([]);
      setPresets([]);
      setAlerts([]);
      return;
    }
    const [pfRes, trRes, prRes, alRes] = await Promise.all([
      fetch("/api/paper/portfolio", { cache: "no-store" }),
      fetch("/api/paper/trades?limit=50", { cache: "no-store" }),
      fetch("/api/paper/presets", { cache: "no-store" }),
      fetch("/api/paper/alerts", { cache: "no-store" }),
    ]);
    if (pfRes.ok) setPortfolio((await pfRes.json()) as PortfolioResponse);
    if (trRes.ok) setTrades((await trRes.json()) as PaperTradeRecord[]);
    if (prRes.ok) setPresets((await prRes.json()) as ProtectionPresetRecord[]);
    if (alRes.ok) setAlerts((await alRes.json()) as PriceAlertRecord[]);
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [hRes, pRes, recRes, trRes, newRes, wlRes, outRes] = await Promise.all([
        fetch("/api/health", { cache: "no-store" }),
        fetch("/api/providers", { cache: "no-store" }),
        fetch("/api/discovery/recommended?limit=30", { cache: "no-store" }),
        fetch("/api/discovery/trending?limit=30", { cache: "no-store" }),
        fetch("/api/discovery/new?limit=30", { cache: "no-store" }),
        fetch("/api/watchlist", { cache: "no-store" }),
        fetch("/api/outcomes?limit=40", { cache: "no-store" }),
      ]);

      if (hRes.ok) setHealth((await hRes.json()) as SystemHealthResponse);
      if (pRes.ok) setProviders((await pRes.json()) as ProvidersHealthResponse);
      if (recRes.ok) setRecommended(((await recRes.json()) as DiscoveryListResponse).items);
      if (trRes.ok) setTrending(((await trRes.json()) as DiscoveryListResponse).items);
      if (newRes.ok) setNewlyDiscovered(((await newRes.json()) as DiscoveryListResponse).items);
      if (wlRes.ok) setWatchlist((await wlRes.json()) as WatchlistItem[]);
      if (outRes.ok) setOutcomes((await outRes.json()) as RecommendationOutcomeItem[]);
      await loadPaperData();

      if (!hRes.ok) {
        const body = await hRes.json().catch(() => ({}));
        setError(body.detail || `Backend health check failed (HTTP ${hRes.status})`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to reach backend API.");
    } finally {
      setLoading(false);
    }
  }, [loadPaperData]);

  const handleUnlock = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    const res = await fetch("/api/auth/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: passphrase }),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      setError(body.detail || "Invalid operator token.");
      return;
    }
    setPassphrase("");
    setShowUnlock(false);
    await loadPaperData();
  };

  const handleLock = async () => {
    await fetch("/api/auth/session", { method: "DELETE" });
    await loadPaperData();
  };

  useEffect(() => {
    void loadAll();
    const id = setInterval(() => void loadAll(), 30000);
    return () => clearInterval(id);
  }, [loadAll]);

  const handleRunCycle = async () => {
    setRefreshingCycle(true);
    setError(null);
    try {
      const res = await fetch("/api/discovery/refresh", { method: "POST" });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `Refresh failed (HTTP ${res.status})`);
      }
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Discovery refresh failed.");
    } finally {
      setRefreshingCycle(false);
    }
  };

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    const q = searchQuery.trim();
    if (!q) {
      setSearchResults(null);
      return;
    }
    setSearching(true);
    setError(null);
    try {
      const res = await fetch(`/api/tokens/search?q=${encodeURIComponent(q)}`, { cache: "no-store" });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `Search failed (HTTP ${res.status})`);
      }
      setSearchResults((await res.json()) as RankedTokenItem[]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Token search failed.");
    } finally {
      setSearching(false);
    }
  };

  const handleToggleWatchlist = async (token: RankedTokenItem) => {
    try {
      if (token.in_watchlist) {
        await fetch(`/api/watchlist/${encodeURIComponent(token.mint)}`, { method: "DELETE" });
      } else {
        await fetch("/api/watchlist", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            mint: token.mint,
            symbol: token.symbol,
            name: token.name,
            pair_address: token.pair_address,
          }),
        });
      }
      await loadAll();
      if (selectedToken?.mint === token.mint) {
        setSelectedToken({ ...token, in_watchlist: !token.in_watchlist });
      }
    } catch {
      setError("Failed to update watchlist.");
    }
  };

  const activeList: RankedTokenItem[] =
    searchResults !== null
      ? searchResults
      : tab === "recommended"
        ? recommended
        : tab === "trending"
          ? trending
          : tab === "new"
            ? newlyDiscovered
            : [];

  return (
    <div className="min-h-screen bg-[#060911] text-slate-100">
      <header className="border-b border-slate-800/80 bg-[#0a101f]/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-5 py-3.5">
          <div className="flex items-center gap-3">
            <img
              src="/chibi_agent.png"
              alt="CHIBI"
              className="h-9 w-9 rounded-lg border border-slate-700/80 object-cover"
            />
            <div>
              <h1 className="text-base font-semibold tracking-tight text-slate-50">
                CHIBI Manual Trading Terminal
              </h1>
              <p className="text-xs text-slate-400">
                Step 3 &middot; Manual Paper Trading &amp; Position Protection
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/40 bg-amber-500/15 px-3 py-1 text-xs font-semibold text-amber-200">
              PAPER TRADING ONLY · NO LIVE AUTHORITY
            </span>
            {authenticated && portfolio && (
              <span className="rounded-lg border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-xs font-medium text-emerald-300">
                {portfolio.account.sol_balance.toFixed(4)} Paper SOL
              </span>
            )}
            {authenticated ? (
              <button
                type="button"
                onClick={() => void handleLock()}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs text-slate-200 hover:bg-slate-700"
              >
                <Unlock className="h-3.5 w-3.5 text-emerald-400" />
                Lock Session
              </button>
            ) : (
              <button
                type="button"
                onClick={() => setShowUnlock((v) => !v)}
                className="inline-flex items-center gap-1 rounded-lg border border-amber-500/40 bg-amber-500/15 px-2.5 py-1.5 text-xs font-medium text-amber-200 hover:bg-amber-500/25"
              >
                <Lock className="h-3.5 w-3.5" />
                {authConfigured ? "Unlock Paper Trading" : "Operator Token Unset"}
              </button>
            )}
            <button
              type="button"
              onClick={() => void handleRunCycle()}
              disabled={refreshingCycle}
              className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-xs font-medium text-sky-200 transition hover:bg-sky-500/25 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${refreshingCycle ? "animate-spin" : ""}`} />
              {refreshingCycle ? "Scanning..." : "Scan Now"}
            </button>
          </div>
        </div>
        {showUnlock && !authenticated && (
          <form
            onSubmit={(e) => void handleUnlock(e)}
            className="mx-auto flex max-w-7xl items-center justify-end gap-2 border-t border-slate-800/80 px-5 py-2.5 text-xs"
          >
            <input
              type="password"
              value={passphrase}
              onChange={(e) => setPassphrase(e.target.value)}
              placeholder="Enter TERMINAL_OPERATOR_TOKEN..."
              className="w-64 rounded border border-slate-700 bg-[#0b1222] px-2.5 py-1 text-slate-100"
            />
            <button
              type="submit"
              className="rounded border border-emerald-500/40 bg-emerald-500/20 px-3 py-1 font-medium text-emerald-200 hover:bg-emerald-500/30"
            >
              Unlock
            </button>
          </form>
        )}
      </header>

      <main className="mx-auto max-w-7xl space-y-5 px-5 py-6">
        {error && (
          <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-4 py-2.5 text-xs text-rose-200">
            {error}
          </div>
        )}

        {/* Provider Runtime Health Bar */}
        <section className="rounded-xl border border-slate-800 bg-[#0b1222] px-4 py-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium text-slate-400">Providers:</span>
              {(providers?.providers ?? []).map((p) => (
                <span
                  key={p.name}
                  title={p.last_error || `${p.name}: ${p.state} (${p.success_count} ok / ${p.error_count} err)`}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${providerStateBadge(p.state)}`}
                >
                  <span className="capitalize">{p.name}</span>
                  <span className="opacity-75">· {p.state.replace("_", " ")}</span>
                </span>
              ))}
            </div>
            {health && (
              <span className="text-[11px] text-slate-500">
                DB {health.database.status.toUpperCase()} (v{health.database.schema_version}) · RSS {health.rss_mb} MiB
              </span>
            )}
          </div>
        </section>

        {/* Search Bar + Tabs */}
        <section className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { id: "recommended", label: `Recommended (${recommended.length})`, icon: Sparkles },
                { id: "trending", label: `Trending (${trending.length})`, icon: TrendingUp },
                { id: "new", label: `Newly Discovered (${newlyDiscovered.length})`, icon: Clock },
                { id: "portfolio", label: `Paper Portfolio (${portfolio?.open_positions.length ?? 0})`, icon: Wallet },
                { id: "watchlist", label: `Watchlist (${watchlist.length})`, icon: Star },
                { id: "outcomes", label: `Outcomes (${outcomes.length})`, icon: BarChart3 },
              ] as const
            ).map((t) => {
              const Icon = t.icon;
              const active = searchResults === null && tab === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => {
                    setSearchResults(null);
                    setTab(t.id);
                  }}
                  className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                    active
                      ? "border-sky-500/50 bg-sky-500/20 text-sky-100"
                      : "border-slate-800 bg-[#0b1222] text-slate-400 hover:text-slate-200"
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  {t.label}
                </button>
              );
            })}
          </div>

          <form onSubmit={(e) => void handleSearch(e)} className="flex items-center gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search symbol, name, or mint..."
                className="w-64 rounded-lg border border-slate-700 bg-[#0b1222] py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
              />
            </div>
            <button
              type="submit"
              disabled={searching}
              className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
            >
              {searching ? "..." : "Search"}
            </button>
            {searchResults !== null && (
              <button
                type="button"
                onClick={() => {
                  setSearchResults(null);
                  setSearchQuery("");
                }}
                className="text-xs text-slate-400 hover:text-slate-200"
              >
                Clear
              </button>
            )}
          </form>
        </section>

        {/* Main Content Grid */}
        <div className={`grid gap-5 ${selectedToken ? "lg:grid-cols-12" : "grid-cols-1"}`}>
          <div className={selectedToken ? "lg:col-span-7" : "col-span-1"}>
            {tab === "portfolio" && searchResults === null ? (
              <PortfolioPanel
                authenticated={authenticated}
                portfolio={portfolio}
                trades={trades}
                presets={presets}
                alerts={alerts}
                onRefresh={loadAll}
                onSelectMint={(mint) => {
                  const found =
                    recommended.find((x) => x.mint === mint) ||
                    trending.find((x) => x.mint === mint) ||
                    newlyDiscovered.find((x) => x.mint === mint);
                  if (found) setSelectedToken(found);
                }}
              />
            ) : tab === "watchlist" && searchResults === null ? (
              <div className="rounded-xl border border-slate-800 bg-[#0b1222] overflow-hidden">
                <div className="border-b border-slate-800 px-4 py-3 text-xs font-semibold text-slate-200">
                  Persistent Watchlist
                </div>
                {watchlist.length === 0 ? (
                  <div className="p-8 text-center text-xs text-slate-500">
                    No tokens in watchlist yet. Click the star icon on any discovered or searched token to pin it here.
                  </div>
                ) : (
                  <div className="divide-y divide-slate-800/80">
                    {watchlist.map((w) => (
                      <div
                        key={w.mint}
                        className="flex items-center justify-between gap-3 px-4 py-3 hover:bg-slate-800/30 cursor-pointer"
                        onClick={() =>
                          setSelectedToken(
                            w.latest ?? {
                              mint: w.mint,
                              symbol: w.symbol || w.mint.slice(0, 6),
                              name: w.name,
                              pair_address: w.pair_address,
                              dex_id: "",
                              pool_identity_status: "UNKNOWN",
                              price_usd: 0,
                              market_cap_usd: 0,
                              liquidity_usd: 0,
                              volume_5m_usd: 0,
                              volume_1h_usd: 0,
                              volume_24h_usd: 0,
                              buys_5m: 0,
                              sells_5m: 0,
                              buys_1h: 0,
                              sells_1h: 0,
                              price_change_5m_pct: 0,
                              price_change_1h_pct: 0,
                              price_change_24h_pct: 0,
                              discovery_source: "WATCHLIST",
                              discovery_sources: ["WATCHLIST"],
                              is_new_discovery: false,
                              observed_at: w.updated_at,
                              is_stale: false,
                              rank_score: 0,
                              score_disclaimer: "Deterministic market-activity rank (0-100); not a probability of profit.",
                              score_breakdown: {
                                market_state_pts: 0,
                                volume_accel_pts: 0,
                                momentum_pts: 0,
                                activity_pts: 0,
                                liquidity_stability_pts: 0,
                                recency_pts: 0,
                                risk_adjustment_pts: 0,
                              },
                              market_state: "INSUFFICIENT_EVIDENCE",
                              rationale: [],
                              evidence: {},
                              risk_warnings: [],
                              missing_data: [],
                              safety_status: "UNKNOWN",
                              in_watchlist: true,
                            },
                          )
                        }
                      >
                        <div>
                          <div className="text-sm font-medium text-slate-100">
                            {w.symbol || w.mint.slice(0, 6)}{" "}
                            <span className="text-xs text-slate-400">{w.name}</span>
                          </div>
                          <div className="font-mono text-[11px] text-slate-500">{w.mint}</div>
                        </div>
                        <div className="flex items-center gap-4 text-xs">
                          {w.latest && (
                            <div className="text-right">
                              <div className="text-slate-100">{fmtUsd(w.latest.price_usd)}</div>
                              <div className="text-[11px] text-slate-400">
                                Rank {w.latest.rank_score.toFixed(1)}
                              </div>
                            </div>
                          )}
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              void fetch(`/api/watchlist/${encodeURIComponent(w.mint)}`, {
                                method: "DELETE",
                              }).then(() => loadAll());
                            }}
                            className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
                          >
                            Remove
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ) : tab === "outcomes" && searchResults === null ? (
              <div className="rounded-xl border border-slate-800 bg-[#0b1222] overflow-x-auto">
                <div className="border-b border-slate-800 px-4 py-3">
                  <div className="text-xs font-semibold text-slate-200">
                    Persisted Recommendation Forward Market Outcomes
                  </div>
                  <p className="text-[11px] text-slate-500">
                    Market price observations at +1m, +5m, +15m, and +30m after recommendation snapshots. Not executable trading profits.
                  </p>
                </div>
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-800 text-[11px] text-slate-400">
                    <tr>
                      <th className="px-3 py-2">Token</th>
                      <th className="px-3 py-2">Rank / State</th>
                      <th className="px-3 py-2">Baseline</th>
                      <th className="px-3 py-2">+1m</th>
                      <th className="px-3 py-2">+5m</th>
                      <th className="px-3 py-2">+15m</th>
                      <th className="px-3 py-2">+30m</th>
                      <th className="px-3 py-2">MFE / MAE</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {outcomes.length === 0 ? (
                      <tr>
                        <td colSpan={8} className="px-4 py-8 text-center text-slate-500">
                          No recommendation snapshots tracked yet. Run a discovery scan to begin recording.
                        </td>
                      </tr>
                    ) : (
                      outcomes.map((o) => (
                        <tr key={o.id} className="hover:bg-slate-800/30">
                          <td className="px-3 py-2 font-medium text-slate-100">{o.symbol}</td>
                          <td className="px-3 py-2 text-slate-300">
                            {o.rank_score != null ? o.rank_score.toFixed(1) : "—"} · {o.market_state || "—"}
                          </td>
                          <td className="px-3 py-2 text-slate-300">{fmtUsd(o.baseline_price_usd)}</td>
                          <td className="px-3 py-2">
                            {o.status_1m === "OBSERVED" ? fmtPct(o.return_1m_pct) : <span className="text-slate-500">{o.status_1m}</span>}
                          </td>
                          <td className="px-3 py-2">
                            {o.status_5m === "OBSERVED" ? fmtPct(o.return_5m_pct) : <span className="text-slate-500">{o.status_5m}</span>}
                          </td>
                          <td className="px-3 py-2">
                            {o.status_15m === "OBSERVED" ? fmtPct(o.return_15m_pct) : <span className="text-slate-500">{o.status_15m}</span>}
                          </td>
                          <td className="px-3 py-2">
                            {o.status_30m === "OBSERVED" ? fmtPct(o.return_30m_pct) : <span className="text-slate-500">{o.status_30m}</span>}
                          </td>
                          <td className="px-3 py-2 text-slate-400">
                            {fmtPct(o.mfe_pct)} / {fmtPct(o.mae_pct)}
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="rounded-xl border border-slate-800 bg-[#0b1222] overflow-x-auto">
                <div className="flex items-center justify-between border-b border-slate-800 px-4 py-2.5">
                  <span className="text-xs font-semibold text-slate-200">
                    {searchResults !== null
                      ? `Search Results (${searchResults.length})`
                      : tab === "recommended"
                        ? "Recommended Opportunities (Rank is not a probability of profit)"
                        : tab === "trending"
                          ? "Trending by Active Volume & Flow"
                          : "Newly Discovered Pools & Listings"}
                  </span>
                  <span className="text-[11px] text-slate-500">
                    Click any row for chart, evidence &amp; safety report
                  </span>
                </div>
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-800 text-[11px] text-slate-400">
                    <tr>
                      <th className="px-3 py-2">Token</th>
                      <th className="px-3 py-2">Rank</th>
                      <th className="px-3 py-2">Price / 5m</th>
                      <th className="px-3 py-2">MC / Liq</th>
                      <th className="px-3 py-2">5m Vol / Tx</th>
                      <th className="px-3 py-2">Safety</th>
                      <th className="px-3 py-2">Source</th>
                      <th className="px-2 py-2 text-right">Watch</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {activeList.length === 0 ? (
                      <tr>
                        <td colSpan={8} className="px-4 py-10 text-center text-slate-500">
                          {loading
                            ? "Loading discovery feed..."
                            : "No tokens in this view yet. Click 'Scan Now' to run a discovery cycle."}
                        </td>
                      </tr>
                    ) : (
                      activeList.map((item) => (
                        <tr
                          key={item.mint}
                          onClick={() => setSelectedToken(item)}
                          className={`cursor-pointer transition hover:bg-slate-800/40 ${
                            selectedToken?.mint === item.mint ? "bg-sky-950/30" : ""
                          }`}
                        >
                          <td className="px-3 py-2.5">
                            <div className="flex items-center gap-2">
                              {item.image_url ? (
                                <img
                                  src={item.image_url}
                                  alt={item.symbol}
                                  className="h-6 w-6 rounded-full object-cover"
                                />
                              ) : (
                                <div className="flex h-6 w-6 items-center justify-center rounded-full bg-slate-800 text-[10px] font-bold text-slate-300">
                                  {item.symbol.slice(0, 2)}
                                </div>
                              )}
                              <div>
                                <div className="font-semibold text-slate-100">{item.symbol}</div>
                                <div className="max-w-[120px] truncate text-[10px] text-slate-400">
                                  {item.name}
                                </div>
                              </div>
                            </div>
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="font-semibold text-sky-300">{item.rank_score.toFixed(1)}</div>
                            <div className="text-[10px] text-slate-500">{item.market_state}</div>
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="text-slate-100">{fmtUsd(item.price_usd)}</div>
                            <div
                              className={`text-[10px] ${
                                item.price_change_5m_pct >= 0 ? "text-emerald-400" : "text-rose-400"
                              }`}
                            >
                              {fmtPct(item.price_change_5m_pct)}
                            </div>
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="text-slate-200">{fmtUsd(item.market_cap_usd)}</div>
                            <div className="text-[10px] text-slate-500">Liq {fmtUsd(item.liquidity_usd)}</div>
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="text-slate-200">{fmtUsd(item.volume_5m_usd)}</div>
                            <div className="text-[10px] text-slate-500">
                              {item.buys_5m}B / {item.sells_5m}S
                            </div>
                          </td>
                          <td className="px-3 py-2.5">
                            <span
                              className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium ${
                                item.safety_status === "VERIFIED_CLEAR"
                                  ? "bg-emerald-500/15 text-emerald-300"
                                  : item.safety_status === "WARNINGS"
                                    ? "bg-rose-500/15 text-rose-300"
                                    : "bg-slate-800 text-slate-400"
                              }`}
                            >
                              {item.safety_status === "WARNINGS" && <AlertTriangle className="h-2.5 w-2.5" />}
                              {item.safety_status}
                            </span>
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="text-[10px] text-slate-300">{item.discovery_source}</div>
                            {item.is_stale && (
                              <span className="text-[10px] text-amber-400">STALE</span>
                            )}
                          </td>
                          <td className="px-2 py-2.5 text-right">
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleToggleWatchlist(item);
                              }}
                              className="rounded p-1 text-slate-400 hover:text-amber-300"
                              aria-label="Toggle watchlist"
                            >
                              <Star
                                className={`h-4 w-4 ${
                                  item.in_watchlist ? "fill-amber-300 text-amber-300" : ""
                                }`}
                              />
                            </button>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {selectedToken && (
            <div className="lg:col-span-5">
              <TokenDetailPanel
                mint={selectedToken.mint}
                initialToken={selectedToken}
                authenticated={authenticated}
                openPosition={portfolio?.open_positions.find((p) => p.mint === selectedToken.mint) ?? null}
                presets={presets}
                onTradeSettled={loadAll}
                onClose={() => setSelectedToken(null)}
                onToggleWatchlist={handleToggleWatchlist}
              />
            </div>
          )}
        </div>
      </main>
    </div>
  );
}

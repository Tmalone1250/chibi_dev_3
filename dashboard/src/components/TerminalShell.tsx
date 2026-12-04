"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Compass,
  Lock,
  RefreshCw,
  Search,
  Settings,
  Star,
  Unlock,
  Wallet,
  X,
} from "lucide-react";
import { PortfolioPanel } from "@/components/PortfolioPanel";
import { SettingsPanel } from "@/components/SettingsPanel";
import { TokenDetailPanel } from "@/components/TokenDetailPanel";
import type {
  DiscoveryListResponse,
  ProvidersHealthResponse,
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

type NavDest = "discover" | "watchlist" | "portfolio" | "settings";
type DiscoverView = "recommended" | "trending" | "new";

const PREFS_STORAGE_KEY = "chibi_terminal_prefs_v1";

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

export function TerminalShell() {
  const [nav, setNav] = useState<NavDest>("discover");
  const [discoverView, setDiscoverView] = useState<DiscoverView>("recommended");

  const [health, setHealth] = useState<SystemHealthResponse | null>(null);
  const [providers, setProviders] = useState<ProvidersHealthResponse | null>(null);
  const [recommended, setRecommended] = useState<RankedTokenItem[]>([]);
  const [trending, setTrending] = useState<RankedTokenItem[]>([]);
  const [newlyDiscovered, setNewlyDiscovered] = useState<RankedTokenItem[]>([]);
  const [watchlist, setWatchlist] = useState<WatchlistItem[]>([]);
  const [outcomes, setOutcomes] = useState<RecommendationOutcomeItem[]>([]);

  const [authConfigured, setAuthConfigured] = useState(false);
  const [authenticated, setAuthenticated] = useState(false);
  const [portfolio, setPortfolio] = useState<PortfolioResponse | null>(null);
  const [trades, setTrades] = useState<PaperTradeRecord[]>([]);
  const [presets, setPresets] = useState<ProtectionPresetRecord[]>([]);
  const [alerts, setAlerts] = useState<PriceAlertRecord[]>([]);

  const [amountPresets, setAmountPresets] = useState<number[]>([0.1, 0.25, 0.5, 1.0]);
  const [defaultSlippageBps, setDefaultSlippageBps] = useState<number>(300);
  const [defaultMaxImpactPct, setDefaultMaxImpactPct] = useState<number>(5.0);

  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<RankedTokenItem[] | null>(null);
  const [searching, setSearching] = useState(false);

  const [selectedMint, setSelectedMint] = useState<string | null>(null);
  const [selectedInitial, setSelectedInitial] = useState<RankedTokenItem | null>(null);
  const [initialLoaded, setInitialLoaded] = useState(false);
  const [refreshingCycle, setRefreshingCycle] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inFlightLoadRef = useRef<Promise<void> | null>(null);

  useEffect(() => {
    try {
      const raw = localStorage.getItem(PREFS_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed.amountPresets) && parsed.amountPresets.length > 0) {
          setAmountPresets(parsed.amountPresets);
        }
        if (typeof parsed.defaultSlippageBps === "number") setDefaultSlippageBps(parsed.defaultSlippageBps);
        if (typeof parsed.defaultMaxImpactPct === "number") setDefaultMaxImpactPct(parsed.defaultMaxImpactPct);
      }
    } catch {
      // Ignore storage errors
    }
  }, []);

  const updatePrefs = (prefs: { amountPresets: number[]; defaultSlippageBps: number; defaultMaxImpactPct: number }) => {
    setAmountPresets(prefs.amountPresets);
    setDefaultSlippageBps(prefs.defaultSlippageBps);
    setDefaultMaxImpactPct(prefs.defaultMaxImpactPct);
    try {
      localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(prefs));
    } catch {
      // Ignore storage errors
    }
  };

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

  // Silent background refresh with single-flight guard to prevent overlapping refresh cycles
  const loadAll = useCallback(async () => {
    if (inFlightLoadRef.current) {
      return inFlightLoadRef.current;
    }
    const run = (async () => {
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

        if (hRes.ok) {
          setHealth((await hRes.json()) as SystemHealthResponse);
          setError(null);
        } else {
          const body = await hRes.json().catch(() => ({}));
          setError(body.detail || `Backend unavailable (HTTP ${hRes.status})`);
        }
        if (pRes.ok) setProviders((await pRes.json()) as ProvidersHealthResponse);
        if (recRes.ok) setRecommended(((await recRes.json()) as DiscoveryListResponse).items);
        if (trRes.ok) setTrending(((await trRes.json()) as DiscoveryListResponse).items);
        if (newRes.ok) setNewlyDiscovered(((await newRes.json()) as DiscoveryListResponse).items);
        if (wlRes.ok) setWatchlist((await wlRes.json()) as WatchlistItem[]);
        if (outRes.ok) setOutcomes((await outRes.json()) as RecommendationOutcomeItem[]);
        await loadPaperData();
      } catch (err) {
        setError(err instanceof Error ? err.message : "Backend connection unavailable.");
      } finally {
        setInitialLoaded(true);
        inFlightLoadRef.current = null;
      }
    })();
    inFlightLoadRef.current = run;
    return run;
  }, [loadPaperData]);

  useEffect(() => {
    void loadAll();
    const id = setInterval(() => void loadAll(), 30000);
    return () => clearInterval(id);
  }, [loadAll]);

  const handleUnlock = async (token: string) => {
    setError(null);
    const res = await fetch("/api/auth/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      setError(body.detail || "Invalid operator token.");
      return;
    }
    await loadPaperData();
  };

  const handleLock = async () => {
    await fetch("/api/auth/session", { method: "DELETE" });
    await loadPaperData();
  };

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
      if (selectedInitial?.mint === token.mint) {
        setSelectedInitial({ ...token, in_watchlist: !token.in_watchlist });
      }
    } catch {
      setError("Failed to update watchlist.");
    }
  };

  const openToken = (mint: string, initial?: RankedTokenItem | null) => {
    setSelectedMint(mint);
    setSelectedInitial(initial ?? null);
  };

  const activeList: RankedTokenItem[] =
    searchResults !== null
      ? searchResults
      : discoverView === "recommended"
        ? recommended
        : discoverView === "trending"
          ? trending
          : newlyDiscovered;

  const navItems: Array<{ id: NavDest; label: string; icon: typeof Compass; badge?: number }> = [
    { id: "discover", label: "Discover", icon: Compass },
    { id: "watchlist", label: "Watchlist", icon: Star, badge: watchlist.length || undefined },
    { id: "portfolio", label: "Portfolio", icon: Wallet, badge: portfolio?.open_positions.length || undefined },
    { id: "settings", label: "Settings", icon: Settings },
  ];

  return (
    <div className="min-h-screen bg-[#070a12] text-slate-100 pb-20 md:pb-8">
      {/* Compact Sticky Top Bar */}
      <header className="sticky top-0 z-30 border-b border-slate-800/80 bg-[#070a12]/90 backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-3 px-4 py-3">
          <div className="flex items-center gap-6">
            <button
              type="button"
              onClick={() => setNav("discover")}
              className="flex items-center gap-2.5 text-left"
            >
              <img
                src="/chibi_agent.png"
                alt="CHIBI"
                className="h-8 w-8 rounded-lg border border-slate-700/80 object-cover"
              />
              <div>
                <div className="flex items-center gap-1.5">
                  <span className="text-sm font-bold tracking-tight text-slate-50">CHIBI</span>
                  <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300 ring-1 ring-amber-500/30">
                    PAPER
                  </span>
                </div>
              </div>
            </button>

            {/* Desktop Primary Nav (4 destinations) */}
            <nav className="hidden md:flex items-center gap-1" aria-label="Primary navigation">
              {navItems.map((item) => {
                const Icon = item.icon;
                const active = nav === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setNav(item.id)}
                    className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                      active
                        ? "bg-slate-800/90 text-slate-50"
                        : "text-slate-400 hover:bg-slate-800/40 hover:text-slate-200"
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5" />
                    <span>{item.label}</span>
                    {item.badge != null && (
                      <span className="rounded-full bg-slate-700/80 px-1.5 py-0.2 text-[10px] text-slate-200 tabular-nums">
                        {item.badge}
                      </span>
                    )}
                  </button>
                );
              })}
            </nav>
          </div>

          <div className="flex items-center gap-2">
            {authenticated && portfolio && (
              <button
                type="button"
                onClick={() => setNav("portfolio")}
                className="rounded-lg border border-slate-800 bg-[#0c1220] px-2.5 py-1.5 text-xs font-semibold text-emerald-300 tabular-nums hover:border-slate-700"
              >
                {portfolio.account.sol_balance.toFixed(3)} SOL
              </button>
            )}
            <button
              type="button"
              onClick={() => setNav("settings")}
              className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
                authenticated
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-amber-500/35 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20"
              }`}
            >
              {authenticated ? <Unlock className="h-3.5 w-3.5" /> : <Lock className="h-3.5 w-3.5" />}
              <span className="hidden sm:inline">{authenticated ? "Unlocked" : "Unlock"}</span>
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-4 py-5 space-y-4">
        {error && (
          <div className="flex items-center justify-between rounded-xl border border-rose-500/40 bg-rose-950/30 px-4 py-2.5 text-xs text-rose-200">
            <span>{error}</span>
            <button type="button" onClick={() => setError(null)} className="text-rose-300 hover:text-white">
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        <div className={`grid gap-5 ${selectedMint ? "lg:grid-cols-12" : "grid-cols-1"}`}>
          <div className={selectedMint ? "lg:col-span-7 space-y-4" : "col-span-1 space-y-4"}>
            {/* DISCOVER VIEW */}
            {nav === "discover" && (
              <>
                <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                  <div className="inline-flex rounded-xl border border-slate-800/80 bg-[#0c1220] p-1 self-start">
                    {(
                      [
                        { id: "recommended", label: "Recommended" },
                        { id: "trending", label: "Trending" },
                        { id: "new", label: "New" },
                      ] as const
                    ).map((v) => (
                      <button
                        key={v.id}
                        type="button"
                        onClick={() => {
                          setSearchResults(null);
                          setDiscoverView(v.id);
                        }}
                        className={`rounded-lg px-3.5 py-1.5 text-xs font-semibold transition ${
                          searchResults === null && discoverView === v.id
                            ? "bg-slate-800 text-slate-50 shadow-sm"
                            : "text-slate-400 hover:text-slate-200"
                        }`}
                      >
                        {v.label}
                      </button>
                    ))}
                  </div>

                  <div className="flex items-center gap-2">
                    <form onSubmit={(e) => void handleSearch(e)} className="relative flex-1 sm:w-64">
                      <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-500" />
                      <input
                        type="text"
                        value={searchQuery}
                        onChange={(e) => {
                          setSearchQuery(e.target.value);
                          if (!e.target.value.trim()) setSearchResults(null);
                        }}
                        placeholder="Search ticker, name, or mint..."
                        className="w-full rounded-xl border border-slate-800 bg-[#0c1220] py-2 pl-8 pr-8 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                      />
                      {searchQuery && (
                        <button
                          type="button"
                          onClick={() => {
                            setSearchQuery("");
                            setSearchResults(null);
                          }}
                          className="absolute right-2.5 top-2.5 text-slate-500 hover:text-slate-200"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </form>
                    <button
                      type="button"
                      onClick={() => void handleRunCycle()}
                      disabled={refreshingCycle}
                      className="rounded-xl border border-slate-800 bg-[#0c1220] p-2 text-slate-300 hover:border-slate-700 hover:text-white disabled:opacity-50"
                      title="Refresh discovery scan"
                      aria-label="Refresh discovery scan"
                    >
                      <RefreshCw className={`h-4 w-4 ${refreshingCycle ? "animate-spin" : ""}`} />
                    </button>
                  </div>
                </div>

                {/* Compact Fomo-inspired Token Rows */}
                <div className="rounded-2xl border border-slate-800/80 bg-[#0c1220] overflow-hidden">
                  {searching ? (
                    <div className="p-10 text-center text-xs text-slate-400">Searching Solana pairs...</div>
                  ) : activeList.length === 0 ? (
                    <div className="p-10 text-center text-xs text-slate-500">
                      {!initialLoaded
                        ? "Loading discovery feed..."
                        : searchResults !== null
                          ? "No Solana tokens matched your search."
                          : "No tokens discovered yet. Tap the refresh icon to run a scan."}
                    </div>
                  ) : (
                    <div className="divide-y divide-slate-800/60">
                      {activeList.map((item) => (
                        <div
                          key={item.mint}
                          onClick={() => openToken(item.mint, item)}
                          className={`flex items-center justify-between gap-3 px-4 py-3 cursor-pointer transition hover:bg-slate-800/35 ${
                            selectedMint === item.mint ? "bg-sky-950/30" : ""
                          }`}
                        >
                          {/* Left: Avatar + Symbol/Name + Concise tags */}
                          <div className="flex items-center gap-3 min-w-0">
                            {item.image_url ? (
                              <img
                                src={item.image_url}
                                alt={item.symbol}
                                className="h-9 w-9 rounded-full border border-slate-800 object-cover shrink-0"
                              />
                            ) : (
                              <div className="flex h-9 w-9 items-center justify-center rounded-full bg-slate-800 text-xs font-bold text-slate-200 shrink-0">
                                {item.symbol.slice(0, 2)}
                              </div>
                            )}
                            <div className="min-w-0">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="truncate text-sm font-bold text-slate-50">{item.symbol}</span>
                                <span
                                  title="Opportunity Rating (0-100; not a probability of profit)"
                                  className="rounded bg-slate-800/90 px-1.5 py-0.5 text-[10px] font-semibold text-sky-300 tabular-nums"
                                >
                                  {item.rank_score.toFixed(0)}
                                  {item.rank_trajectory?.rank_change != null && item.rank_trajectory.rank_change !== 0 && (
                                    <span
                                      className={`ml-1 ${
                                        item.rank_trajectory.rank_change > 0 ? "text-emerald-400" : "text-rose-400"
                                      }`}
                                    >
                                      {item.rank_trajectory.rank_change > 0 ? "▲" : "▼"}
                                      {Math.abs(item.rank_trajectory.rank_change).toFixed(0)}
                                    </span>
                                  )}
                                </span>
                                {item.evidence_quality && (
                                  <span
                                    title={`Evidence Quality: ${item.evidence_quality.score.toFixed(0)}/100 (${item.evidence_quality.band})`}
                                    className={`rounded px-1.5 py-0.5 text-[9px] font-medium ${
                                      item.evidence_quality.band === "HIGH"
                                        ? "bg-emerald-500/15 text-emerald-300"
                                        : item.evidence_quality.band === "MEDIUM"
                                          ? "bg-sky-500/15 text-sky-300"
                                          : "bg-slate-800 text-slate-400"
                                    }`}
                                  >
                                    EQ {item.evidence_quality.band}
                                  </span>
                                )}
                                <span className="hidden sm:inline rounded bg-slate-800/70 px-1.5 py-0.5 text-[9px] font-medium text-slate-300">
                                  {item.market_state}
                                </span>
                                {item.safety_status === "WARNINGS" && (
                                  <span
                                    title={item.risk_warnings[0] || "Security/market warnings present"}
                                    className="inline-flex items-center gap-0.5 rounded bg-rose-500/15 px-1 py-0.5 text-[9px] font-semibold text-rose-300"
                                  >
                                    <AlertTriangle className="h-3 w-3 text-rose-400 shrink-0" />
                                    WARN
                                  </span>
                                )}
                                {item.is_stale && (
                                  <span className="rounded bg-amber-500/15 px-1 text-[9px] font-medium text-amber-300">
                                    STALE
                                  </span>
                                )}
                              </div>
                              <div className="flex items-center gap-2 text-[11px] text-slate-400 truncate">
                                <span className="truncate max-w-[110px]">{item.name}</span>
                                <span className="text-slate-600">·</span>
                                <span className="tabular-nums">MC {fmtUsd(item.market_cap_usd)}</span>
                                <span className="hidden sm:inline text-slate-600">·</span>
                                <span className="hidden sm:inline tabular-nums">Liq {fmtUsd(item.liquidity_usd)}</span>
                              </div>
                            </div>
                          </div>

                          {/* Right: 5m Change + Volume + Watchlist Star */}
                          <div className="flex items-center gap-3 shrink-0">
                            <div className="text-right tabular-nums">
                              <div
                                className={`text-sm font-semibold ${
                                  item.price_change_5m_pct >= 0 ? "text-emerald-400" : "text-rose-400"
                                }`}
                              >
                                {fmtPct(item.price_change_5m_pct)}
                              </div>
                              <div className="text-[11px] text-slate-400">
                                {fmtUsd(item.volume_5m_usd)} · {item.buys_5m}B/{item.sells_5m}S
                              </div>
                            </div>
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleToggleWatchlist(item);
                              }}
                              className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-800 hover:text-amber-300"
                              aria-label="Toggle watchlist"
                            >
                              <Star
                                className={`h-4 w-4 ${
                                  item.in_watchlist ? "fill-amber-300 text-amber-300" : ""
                                }`}
                              />
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </>
            )}

            {/* WATCHLIST VIEW */}
            {nav === "watchlist" && (
              <div className="rounded-2xl border border-slate-800/80 bg-[#0c1220] overflow-hidden">
                <div className="border-b border-slate-800/80 px-4 py-3 text-xs font-semibold uppercase tracking-wider text-slate-300">
                  Watchlist ({watchlist.length})
                </div>
                {watchlist.length === 0 ? (
                  <div className="p-10 text-center text-xs text-slate-500">
                    Your watchlist is empty. Star any token in Discover to keep track of it here.
                  </div>
                ) : (
                  <div className="divide-y divide-slate-800/60">
                    {watchlist.map((w) => (
                      <div
                        key={w.mint}
                        onClick={() => openToken(w.mint, w.latest)}
                        className="flex items-center justify-between gap-3 px-4 py-3 cursor-pointer hover:bg-slate-800/35"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-bold text-slate-100">{w.symbol || w.mint.slice(0, 6)}</span>
                            <span className="truncate text-xs text-slate-400">{w.name}</span>
                            {w.latest?.safety_status === "WARNINGS" && (
                              <AlertTriangle className="h-3.5 w-3.5 text-rose-400" />
                            )}
                          </div>
                          <div className="font-mono text-[11px] text-slate-500">
                            {w.mint.slice(0, 8)}...{w.mint.slice(-6)}
                          </div>
                        </div>
                        <div className="flex items-center gap-3">
                          {w.latest && (
                            <div className="text-right text-xs tabular-nums">
                              <div className="font-semibold text-slate-100">{fmtUsd(w.latest.price_usd)}</div>
                              <div className={w.latest.price_change_5m_pct >= 0 ? "text-emerald-400" : "text-rose-400"}>
                                {fmtPct(w.latest.price_change_5m_pct)}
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
                            className="rounded-lg border border-slate-800 px-2.5 py-1 text-[11px] text-slate-400 hover:border-rose-500/40 hover:text-rose-300"
                          >
                            Remove
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* PORTFOLIO VIEW */}
            {nav === "portfolio" && (
              <PortfolioPanel
                authenticated={authenticated}
                portfolio={portfolio}
                trades={trades}
                presets={presets}
                onRequestUnlock={() => setNav("settings")}
                onRefresh={loadAll}
                onSelectMint={(mint) => {
                  const found =
                    recommended.find((x) => x.mint === mint) ||
                    trending.find((x) => x.mint === mint) ||
                    newlyDiscovered.find((x) => x.mint === mint);
                  openToken(mint, found);
                }}
              />
            )}

            {/* SETTINGS VIEW */}
            {nav === "settings" && (
              <SettingsPanel
                health={health}
                providers={providers}
                outcomes={outcomes}
                presets={presets}
                alerts={alerts}
                authConfigured={authConfigured}
                authenticated={authenticated}
                amountPresets={amountPresets}
                defaultSlippageBps={defaultSlippageBps}
                defaultMaxImpactPct={defaultMaxImpactPct}
                onUpdatePrefs={updatePrefs}
                onUnlock={handleUnlock}
                onLock={handleLock}
                onRefresh={loadAll}
              />
            )}
          </div>

          {/* Focused Token Detail Drawer / Panel */}
          {selectedMint && (
            <div className="lg:col-span-5">
              <TokenDetailPanel
                mint={selectedMint}
                initialToken={selectedInitial}
                authenticated={authenticated}
                availableSol={portfolio?.account.sol_balance ?? null}
                openPosition={portfolio?.open_positions.find((p) => p.mint === selectedMint) ?? null}
                presets={presets}
                amountPresets={amountPresets}
                defaultSlippageBps={defaultSlippageBps}
                defaultMaxImpactPct={defaultMaxImpactPct}
                onRequestUnlock={() => setNav("settings")}
                onTradeSettled={loadAll}
                onPositionUpdated={(updatedPos) => {
                  setPortfolio((prev) => {
                    if (!prev) return prev;
                    const idx = prev.open_positions.findIndex((p) => p.position_id === updatedPos.position_id);
                    if (idx === -1) return prev;
                    const nextOpen = [...prev.open_positions];
                    nextOpen[idx] = updatedPos;
                    return { ...prev, open_positions: nextOpen };
                  });
                }}
                onClose={() => {
                  setSelectedMint(null);
                  setSelectedInitial(null);
                }}
                onToggleWatchlist={handleToggleWatchlist}
              />
            </div>
          )}
        </div>
      </main>

      {/* Mobile Bottom Navigation Bar */}
      <nav
        className="fixed inset-x-0 bottom-0 z-40 grid grid-cols-4 border-t border-slate-800/90 bg-[#070a12]/95 backdrop-blur-md md:hidden"
        aria-label="Mobile navigation"
      >
        {navItems.map((item) => {
          const Icon = item.icon;
          const active = nav === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => setNav(item.id)}
              className={`flex flex-col items-center justify-center gap-0.5 py-2.5 text-[11px] font-medium transition ${
                active ? "text-sky-300" : "text-slate-500"
              }`}
            >
              <Icon className="h-4 w-4" />
              <span>{item.label}</span>
            </button>
          );
        })}
      </nav>
    </div>
  );
}

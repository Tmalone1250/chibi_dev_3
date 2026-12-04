export type ProviderRuntimeState =
  | "unconfigured"
  | "not_tested"
  | "connected"
  | "degraded"
  | "rate_limited"
  | "unavailable";

export type SafetyStatus = "VERIFIED_CLEAR" | "WARNINGS" | "PARTIAL" | "UNKNOWN";

export interface DatabaseHealth {
  status: "ok" | "error";
  path: string;
  schema_version: number;
  memory_limit: string;
  threads: number;
  detail?: string | null;
}

export interface SystemHealthResponse {
  status: "ok" | "degraded";
  service: string;
  version: string;
  phase: string;
  uptime_seconds: number;
  auth_enabled: boolean;
  trading_authority: false;
  autonomous_workers: number;
  discovery_worker_active: boolean;
  rss_mb: number;
  database: DatabaseHealth;
}

export interface ProviderStatus {
  name: string;
  state: ProviderRuntimeState;
  configured: boolean;
  requires_api_key: boolean;
  base_url: string;
  backoff_active: boolean;
  last_success_at?: string | null;
  last_error_at?: string | null;
  last_error?: string | null;
  last_status_code?: number | null;
  success_count: number;
  error_count: number;
  rate_limit_count: number;
  capabilities: string[];
  telemetry: Record<string, unknown>;
}

export interface ProvidersHealthResponse {
  status: "ok" | "degraded";
  service: string;
  version: string;
  trading_authority: false;
  rss_mb: number;
  database: DatabaseHealth;
  providers: ProviderStatus[];
}

export interface SafetyReport {
  mint: string;
  status: SafetyStatus;
  passed: boolean;
  reasons: string[];
  warnings: string[];
  missing_checks: string[];
  rugcheck_status: "OK" | "UNAVAILABLE" | "NOT_CHECKED";
  shield_status: "OK" | "UNAVAILABLE" | "NOT_CHECKED";
  transient_error: boolean;
  checked_at: string;
  rugcheck_score?: number | null;
  top10_holders_pct?: number | null;
  lp_locked_pct?: number | null;
}

export interface ScoreBreakdown {
  market_state_pts: number;
  volume_accel_pts: number;
  momentum_pts: number;
  activity_pts: number;
  liquidity_stability_pts: number;
  recency_pts: number;
  risk_adjustment_pts: number;
}

export interface RankedTokenItem {
  mint: string;
  symbol: string;
  name: string;
  image_url?: string | null;
  pair_address: string;
  dex_id: string;
  pool_identity_status: "PINNED" | "UNKNOWN";
  price_usd: number;
  price_native?: number | null;
  market_cap_usd: number;
  liquidity_usd: number;
  volume_5m_usd: number;
  volume_1h_usd: number;
  volume_24h_usd: number;
  buys_5m: number;
  sells_5m: number;
  buys_1h: number;
  sells_1h: number;
  price_change_5m_pct: number;
  price_change_1h_pct: number;
  price_change_24h_pct: number;
  pair_age_seconds?: number | null;
  pair_created_at?: string | null;
  token_age_seconds?: number | null;
  discovery_source: string;
  discovery_sources: string[];
  is_new_discovery: boolean;
  observed_at: string;
  data_age_seconds?: number | null;
  is_stale: boolean;
  rank_score: number;
  score_disclaimer: string;
  score_breakdown: ScoreBreakdown;
  market_state: string;
  rationale: string[];
  evidence: Record<string, unknown>;
  risk_warnings: string[];
  missing_data: string[];
  safety_status: SafetyStatus;
  safety?: SafetyReport | null;
  in_watchlist: boolean;
}

export interface DiscoveryListResponse {
  view: "recommended" | "trending" | "new";
  generated_at: string;
  cycle_count: number;
  last_cycle_at?: string | null;
  total_candidates: number;
  trading_authority: false;
  items: RankedTokenItem[];
}

export interface OhlcvCandle {
  timestamp: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  state?: "CLOSED" | "FORMING";
}

export interface OhlcvResponse {
  mint: string;
  pair_address: string;
  timeframe: string;
  provider: string;
  source: string;
  stale: boolean;
  data_age_seconds?: number | null;
  fetched_at?: string | null;
  latest_candle_at?: number | null;
  has_forming_candle?: boolean;
  expected_candles?: number | null;
  returned_candles?: number;
  error?: string | null;
  candles: OhlcvCandle[];
}

export interface RecommendationOutcomeItem {
  id: string;
  recommendation_id: string;
  mint: string;
  symbol: string;
  pair_address: string;
  rank_score?: number | null;
  market_state?: string | null;
  baseline_price_usd?: number | null;
  baseline_mc_usd?: number | null;
  baseline_liq_usd?: number | null;
  recommended_at: string;
  return_1m_pct?: number | null;
  status_1m: "PENDING" | "OBSERVED" | "MISSING";
  return_5m_pct?: number | null;
  status_5m: "PENDING" | "OBSERVED" | "MISSING";
  return_15m_pct?: number | null;
  status_15m: "PENDING" | "OBSERVED" | "MISSING";
  return_30m_pct?: number | null;
  status_30m: "PENDING" | "OBSERVED" | "MISSING";
  mfe_pct?: number | null;
  mae_pct?: number | null;
  finalized: boolean;
  last_checked_at?: string | null;
  outcome_note: string;
}

export interface TokenDetailResponse {
  token: RankedTokenItem;
  recent_outcomes: RecommendationOutcomeItem[];
  helius_recent_swaps?: Record<string, unknown> | null;
  trading_authority: false;
}

export interface WatchlistItem {
  mint: string;
  symbol: string;
  name: string;
  pair_address: string;
  notes: string;
  added_at: string;
  updated_at: string;
  latest?: RankedTokenItem | null;
}

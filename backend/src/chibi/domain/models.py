"""Core Pydantic market data, discovery, safety, watchlist, and health models for CHIBI Terminal."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

ProviderRuntimeState = Literal[
    "unconfigured",
    "not_tested",
    "connected",
    "degraded",
    "rate_limited",
    "unavailable",
]

SafetyStatus = Literal["NO_DETECTED_WARNINGS", "VERIFIED_CLEAR", "WARNINGS", "PARTIAL", "UNKNOWN"]
RiskCheckStatus = Literal["CLEAR", "WARNING", "UNKNOWN", "UNAVAILABLE", "STALE", "NOT_APPLICABLE"]
OutcomeHorizonStatus = Literal["PENDING", "OBSERVED", "MISSING"]
RANKING_METHODOLOGY_VERSION = "rank-v2.0"
EVIDENCE_QUALITY_METHODOLOGY_VERSION = "eq-v1.0"


class CandidateToken(BaseModel):
    """Normalized Solana token market snapshot across market data providers."""

    mint: str
    symbol: str
    name: str = ""
    image_url: Optional[str] = None
    pair_address: str = ""
    dex_id: str = ""
    pool_identity_status: Literal["PINNED", "UNKNOWN"] = "UNKNOWN"
    price_usd: float = 0.0
    price_native: Optional[float] = None
    market_cap_usd: float = 0.0
    liquidity_usd: float = 0.0
    volume_5m_usd: float = 0.0
    volume_1h_usd: float = 0.0
    volume_24h_usd: float = 0.0
    buys_5m: int = 0
    sells_5m: int = 0
    buys_1h: int = 0
    sells_1h: int = 0
    buys_24h: int = 0
    sells_24h: int = 0
    price_change_5m_pct: float = 0.0
    price_change_1h_pct: float = 0.0
    price_change_24h_pct: float = 0.0
    pair_age_seconds: Optional[float] = None
    pair_created_at: Optional[str] = None
    token_age_seconds: Optional[float] = None
    boost_amount: float = 0.0
    discovery_source: str = "DEXSCREENER"
    discovery_sources: list[str] = Field(default_factory=list)
    is_new_discovery: bool = False
    jup_organic_score: Optional[float] = None
    jup_is_sus: Optional[bool] = None
    jup_meta: Optional[dict[str, Any]] = None
    token_decimals: Optional[int] = None
    observed_at: str = ""


class EvidenceProvenance(BaseModel):
    """Per-source evidence provenance, freshness, coverage, and validation state."""

    category: str
    provider: str
    mint: str = ""
    pool_address: str = ""
    observation_timestamp: Optional[str] = None
    fetch_timestamp: Optional[str] = None
    observation_window: Optional[str] = None
    cache_age_seconds: Optional[float] = None
    freshness_status: Literal["FRESH", "STALE", "EXPIRED", "UNKNOWN", "UNAVAILABLE"] = "UNAVAILABLE"
    coverage: Optional[dict[str, Any]] = None
    validation_status: Literal["VALID", "PARTIAL", "INVALID", "UNAVAILABLE"] = "UNAVAILABLE"
    missing_or_unavailable_reason: Optional[str] = None


class RiskCheckResult(BaseModel):
    """Explicit individual security/risk check result with provenance and applicability."""

    check_id: str
    label: str
    status: RiskCheckStatus = "UNKNOWN"
    severity: Literal["NONE", "INFO", "WARNING", "CRITICAL"] = "NONE"
    provider: str = ""
    detail: str = ""
    value: Optional[Any] = None
    pool_address: Optional[str] = None
    observed_at: Optional[str] = None


class SafetyReport(BaseModel):
    """Non-executing token safety & structural risk intelligence summary."""

    mint: str
    status: SafetyStatus = "UNKNOWN"
    display_label: str = "Safety unknown"
    passed: bool = False
    reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    missing_checks: list[str] = Field(default_factory=list)
    checks: list[RiskCheckResult] = Field(default_factory=list)
    coverage_pct: float = 0.0
    holder_classification_available: bool = False
    selected_pool_address: Optional[str] = None
    lp_lock_applicability: Literal["APPLICABLE", "NOT_APPLICABLE", "UNKNOWN"] = "UNKNOWN"
    providers_checked: list[str] = Field(default_factory=list)
    rugcheck_status: Literal["OK", "UNAVAILABLE", "NOT_CHECKED"] = "NOT_CHECKED"
    shield_status: Literal["OK", "UNAVAILABLE", "NOT_CHECKED"] = "NOT_CHECKED"
    transient_error: bool = False
    checked_at: str = ""
    rugcheck_score: Optional[float] = None
    top10_holders_pct: Optional[float] = None
    lp_locked_pct: Optional[float] = None
    disclaimer: str = "Automated checks cannot guarantee a token is safe or incapable of rugging."


class ScoreBreakdown(BaseModel):
    """Transparent deterministic ranking component breakdown (not a probability of profit)."""

    market_state_pts: float = 0.0
    volume_accel_pts: float = 0.0
    momentum_pts: float = 0.0
    activity_pts: float = 0.0
    liquidity_stability_pts: float = 0.0
    recency_pts: float = 0.0
    risk_adjustment_pts: float = 0.0


class EvidenceQualitySummary(BaseModel):
    """Independent deterministic measure of evidence completeness, freshness, and consistency."""

    score: float = 0.0
    band: Literal["HIGH", "MEDIUM", "LOW", "INSUFFICIENT"] = "INSUFFICIENT"
    completeness_pct: float = 0.0
    freshness_status: Literal["FRESH", "PARTIAL", "STALE", "UNKNOWN"] = "UNKNOWN"
    consistency_status: Literal["CONSISTENT", "CONFLICTING", "UNVERIFIED"] = "UNVERIFIED"
    present_categories: list[str] = Field(default_factory=list)
    missing_categories: list[str] = Field(default_factory=list)
    stale_categories: list[str] = Field(default_factory=list)
    methodology_version: str = EVIDENCE_QUALITY_METHODOLOGY_VERSION
    inputs_summary: dict[str, Any] = Field(default_factory=dict)
    disclaimer: str = (
        "Deterministic measure of data completeness, freshness, and consistency; "
        "not a probability of profit or safety."
    )


class RiskSummary(BaseModel):
    """Independent summary of detected security/market warnings and unknown checks."""

    status: SafetyStatus = "UNKNOWN"
    display_label: str = "Safety unknown"
    warning_count: int = 0
    critical_warning_count: int = 0
    unknown_check_count: int = 0
    unavailable_check_count: int = 0
    coverage_pct: float = 0.0
    disclaimer: str = "Security checks reflect provider-reported findings only; not a guarantee of safety."


class RankTrajectorySummary(BaseModel):
    """Advisory, non-executing rank trajectory and threshold-crossing intelligence."""

    previous_rank_score: Optional[float] = None
    current_rank_score: Optional[float] = None
    rank_change: Optional[float] = None
    previous_observed_at: Optional[str] = None
    current_observed_at: Optional[str] = None
    history_count: int = 0
    consecutive_qualifying_observations: int = 0
    threshold: float = 65.0
    threshold_operator: Literal[">="] = ">="
    qualifies_threshold: bool = False
    threshold_crossing: Literal["UPWARD", "DOWNWARD", "NONE"] = "NONE"
    market_state_transition: Optional[str] = None
    signal_label: Literal[
        "RISING_ACTIVITY",
        "SUSTAINED_ACTIVITY",
        "COOLING_ACTIVITY",
        "DETERIORATING_EVIDENCE",
        "RISK_WARNING_EMERGING",
        "INSUFFICIENT_HISTORY",
        "NEUTRAL",
    ] = "INSUFFICIENT_HISTORY"
    enrichment_induced_change: bool = False
    methodology_version: str = RANKING_METHODOLOGY_VERSION
    advisory_only: Literal[True] = True
    history_points: list[dict[str, Any]] = Field(default_factory=list)


class RankedTokenItem(BaseModel):
    """Token discovery/recommendation item with full evidence, safety, and freshness."""

    mint: str
    symbol: str
    name: str = ""
    image_url: Optional[str] = None
    pair_address: str = ""
    dex_id: str = ""
    pool_identity_status: Literal["PINNED", "UNKNOWN"] = "UNKNOWN"
    price_usd: float = 0.0
    price_native: Optional[float] = None
    market_cap_usd: float = 0.0
    liquidity_usd: float = 0.0
    volume_5m_usd: float = 0.0
    volume_1h_usd: float = 0.0
    volume_24h_usd: float = 0.0
    buys_5m: int = 0
    sells_5m: int = 0
    buys_1h: int = 0
    sells_1h: int = 0
    price_change_5m_pct: float = 0.0
    price_change_1h_pct: float = 0.0
    price_change_24h_pct: float = 0.0
    pair_age_seconds: Optional[float] = None
    pair_created_at: Optional[str] = None
    token_age_seconds: Optional[float] = None
    discovery_source: str = "DEXSCREENER"
    discovery_sources: list[str] = Field(default_factory=list)
    is_new_discovery: bool = False
    observed_at: str = ""
    data_age_seconds: Optional[float] = None
    freshness_status: Literal["FRESH", "STALE", "UNKNOWN"] = "UNKNOWN"
    is_stale: bool = False

    # Deterministic opportunity ranking (explicitly not a probability of profit)
    methodology_version: str = RANKING_METHODOLOGY_VERSION
    rank_score: float = 0.0
    score_disclaimer: str = "Deterministic market-activity rank (0-100); not a probability of profit."
    score_breakdown: ScoreBreakdown = Field(default_factory=ScoreBreakdown)
    market_state: str = "INSUFFICIENT_EVIDENCE"
    rationale: list[str] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    conflicting_evidence: list[str] = Field(default_factory=list)
    risk_warnings: list[str] = Field(default_factory=list)
    missing_data: list[str] = Field(default_factory=list)

    # Independent evidence-quality, risk, provenance, and rank trajectory summaries
    evidence_quality: EvidenceQualitySummary = Field(default_factory=EvidenceQualitySummary)
    risk_summary: RiskSummary = Field(default_factory=RiskSummary)
    evidence_provenance: dict[str, EvidenceProvenance] = Field(default_factory=dict)
    rank_trajectory: Optional[RankTrajectorySummary] = None

    # Non-executing safety intelligence
    safety_status: SafetyStatus = "UNKNOWN"
    safety: Optional[SafetyReport] = None
    in_watchlist: bool = False


class DiscoveryListResponse(BaseModel):
    """Paginated/bounded discovery view response (recommended, trending, or new)."""

    view: Literal["recommended", "trending", "new"]
    generated_at: str
    cycle_count: int = 0
    last_cycle_at: Optional[str] = None
    total_candidates: int = 0
    trading_authority: Literal[False] = False
    items: list[RankedTokenItem] = Field(default_factory=list)


class DiscoveryStatusResponse(BaseModel):
    """Discovery pipeline runtime & queue telemetry."""

    enabled: bool
    running: bool
    cycle_in_progress: bool
    cycle_count: int
    last_cycle_at: Optional[str] = None
    last_cycle_duration_ms: Optional[float] = None
    last_error: Optional[str] = None
    tracked_candidates: int = 0
    recommended_count: int = 0
    watchlist_count: int = 0
    active_outcome_tracks: int = 0
    birdeye_queue_depth: int = 0
    trading_authority: Literal[False] = False


class OhlcvCandle(BaseModel):
    timestamp: float
    open: float
    high: float
    low: float
    close: float
    volume: float
    state: Literal["CLOSED", "FORMING"] = "CLOSED"


class OhlcvResponse(BaseModel):
    """Validated OHLCV candlestick response with strict provenance."""

    mint: str
    pair_address: str
    timeframe: str
    provider: str
    source: str
    stale: bool = False
    data_age_seconds: Optional[float] = None
    fetched_at: Optional[str] = None
    latest_candle_at: Optional[int] = None
    has_forming_candle: bool = False
    expected_candles: Optional[int] = None
    returned_candles: int = 0
    error: Optional[str] = None
    candles: list[OhlcvCandle] = Field(default_factory=list)


class RecommendationOutcomeItem(BaseModel):
    """Persisted recommendation snapshot and forward market observation (+1m/+5m/+15m/+30m)."""

    id: str
    recommendation_id: str
    mint: str
    symbol: str
    pair_address: str = ""
    rank_score: Optional[float] = None
    market_state: Optional[str] = None
    methodology_version: str = "rank-v1.0"
    enrollment_band: Optional[str] = None
    enrollment_reason: Optional[str] = None
    evidence_quality_score: Optional[float] = None
    evidence_quality_band: Optional[str] = None
    safety_status: Optional[str] = None
    baseline_price_usd: Optional[float] = None
    baseline_price_source: Optional[str] = None
    baseline_mc_usd: Optional[float] = None
    baseline_liq_usd: Optional[float] = None
    recommended_at: str
    return_1m_pct: Optional[float] = None
    status_1m: OutcomeHorizonStatus = "PENDING"
    observed_at_1m: Optional[str] = None
    elapsed_seconds_1m: Optional[float] = None
    timing_deviation_seconds_1m: Optional[float] = None
    observed_price_source_1m: Optional[str] = None
    return_5m_pct: Optional[float] = None
    status_5m: OutcomeHorizonStatus = "PENDING"
    observed_at_5m: Optional[str] = None
    elapsed_seconds_5m: Optional[float] = None
    timing_deviation_seconds_5m: Optional[float] = None
    observed_price_source_5m: Optional[str] = None
    return_15m_pct: Optional[float] = None
    status_15m: OutcomeHorizonStatus = "PENDING"
    observed_at_15m: Optional[str] = None
    elapsed_seconds_15m: Optional[float] = None
    timing_deviation_seconds_15m: Optional[float] = None
    observed_price_source_15m: Optional[str] = None
    return_30m_pct: Optional[float] = None
    status_30m: OutcomeHorizonStatus = "PENDING"
    observed_at_30m: Optional[str] = None
    elapsed_seconds_30m: Optional[float] = None
    timing_deviation_seconds_30m: Optional[float] = None
    observed_price_source_30m: Optional[str] = None
    mfe_pct: Optional[float] = None
    mae_pct: Optional[float] = None
    finalized: bool = False
    last_checked_at: Optional[str] = None
    outcome_note: str = "Forward market price observations only; not executable trading profits."


class TokenDetailResponse(BaseModel):
    """Comprehensive read-only token detail payload."""

    token: RankedTokenItem
    recent_outcomes: list[RecommendationOutcomeItem] = Field(default_factory=list)
    helius_recent_swaps: Optional[dict[str, Any]] = None
    trading_authority: Literal[False] = False


class WatchlistItem(BaseModel):
    mint: str
    symbol: str = ""
    name: str = ""
    pair_address: str = ""
    notes: str = ""
    added_at: str
    updated_at: str
    latest: Optional[RankedTokenItem] = None


class WatchlistCreateRequest(BaseModel):
    mint: str
    symbol: str = ""
    name: str = ""
    pair_address: str = ""
    notes: str = ""


class DatabaseHealth(BaseModel):
    """Isolated terminal DuckDB status snapshot."""

    status: Literal["ok", "error"]
    path: str
    schema_version: int = 2
    memory_limit: str = "256MB"
    threads: int = 2
    detail: Optional[str] = None


class ProviderStatus(BaseModel):
    """Runtime-verified status summary for a market data provider."""

    name: str
    state: ProviderRuntimeState = "not_tested"
    configured: bool
    requires_api_key: bool
    base_url: str
    backoff_active: bool = False
    last_success_at: Optional[str] = None
    last_error_at: Optional[str] = None
    last_error: Optional[str] = None
    last_status_code: Optional[int] = None
    success_count: int = 0
    error_count: int = 0
    rate_limit_count: int = 0
    capabilities: list[str] = Field(default_factory=list)
    telemetry: dict[str, Any] = Field(default_factory=dict)


class SystemHealthResponse(BaseModel):
    """Liveness and readiness payload returned by GET /health."""

    status: Literal["ok", "degraded"]
    service: str = "chibi-terminal"
    version: str
    phase: str = "step-2-discovery"
    uptime_seconds: float
    auth_enabled: bool
    trading_authority: Literal[False] = False
    autonomous_workers: int = 0
    discovery_worker_active: bool = False
    rss_mb: float
    database: DatabaseHealth


class ProvidersHealthResponse(BaseModel):
    """Authenticated provider readiness payload returned by GET /api/v1/health/providers."""

    status: Literal["ok", "degraded"]
    service: str = "chibi-terminal"
    version: str
    trading_authority: Literal[False] = False
    rss_mb: float
    database: DatabaseHealth
    providers: list[ProviderStatus] = Field(default_factory=list)

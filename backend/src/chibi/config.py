"""Pydantic settings configuration for CHIBI Manual Trading Terminal (Step 2).

Includes:
- Server, Bearer API authentication, and CORS.
- Isolated terminal DuckDB path with hard rejection of legacy autonomous DB paths.
- Bounded discovery, safety screening, and forward outcome tracking intervals.
- Market data provider configuration with Birdeye Lite 2,500,000 CU/month budget.
- Zero autonomous trading, AI orchestration, or wallet-signing settings.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

FORBIDDEN_LEGACY_DB_NAMES = frozenset(
    {
        "chibi_agent.duckdb",
        "chibi_agent.duckdb.wal",
        "chibi_research.duckdb",
        "chibi_research.duckdb.wal",
    }
)


def validate_isolated_db_path(raw_path: str) -> str:
    """Reject any path targeting legacy autonomous trading databases."""
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        raise ValueError("TERMINAL_DUCKDB_PATH cannot be empty")
    if cleaned == ":memory:":
        return cleaned

    p = Path(cleaned)
    name_lower = p.name.lower()
    if name_lower in FORBIDDEN_LEGACY_DB_NAMES or "chibi_agent" in name_lower:
        raise ValueError(
            f"Refusing to open legacy autonomous database path: {cleaned!r}. "
            "Use an isolated terminal database path such as data/chibi_terminal.duckdb."
        )
    parts_lower = {part.lower() for part in p.parts}
    if "chibi_dev_2" in parts_lower:
        raise ValueError(
            f"Refusing to open database inside legacy chibi_dev_2 directory: {cleaned!r}."
        )
    return cleaned


class TerminalConfig(BaseSettings):
    """Application settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Server & Security ---
    TERMINAL_HOST: str = "127.0.0.1"
    TERMINAL_PORT: int = Field(default=8002, ge=1, le=65535)
    TERMINAL_API_KEY: str = ""
    TERMINAL_OPERATOR_TOKEN: str = ""
    CORS_ORIGINS: str = "http://localhost:3000,http://127.0.0.1:3000"

    # --- Paper Trading & Protection Policies (Paper-Only; No Live Trading) ---
    PAPER_INITIAL_SOL: float = Field(default=3.0, gt=0.0, le=10_000.0)
    PAPER_QUOTE_TTL_SECONDS: float = Field(default=30.0, ge=5.0, le=120.0)
    PAPER_DEFAULT_MAX_SLIPPAGE_BPS: int = Field(default=300, ge=10, le=5000)
    PAPER_DEFAULT_MAX_PRICE_IMPACT_PCT: float = Field(default=5.0, ge=0.1, le=50.0)
    PAPER_MAX_QUOTE_DRIFT_PCT: float = Field(default=3.0, ge=0.1, le=25.0)
    PAPER_ESTIMATED_NETWORK_FEE_LAMPORTS: int = Field(default=5_000, ge=0, le=5_000_000)
    PROTECTION_MONITOR_ENABLED: bool = True
    PROTECTION_POLL_SECONDS: float = Field(default=10.0, ge=2.0, le=120.0)
    PROTECTION_MAX_MARKET_DATA_AGE_SECONDS: float = Field(default=60.0, ge=5.0, le=300.0)
    PROTECTION_LOW_LIQUIDITY_WARN_USD: float = Field(default=10_000.0, ge=0.0)
    PROTECTION_PRICE_GAP_WARN_PCT: float = Field(default=15.0, ge=1.0)

    # --- Isolated Terminal DuckDB Storage ---
    TERMINAL_DUCKDB_PATH: str = "data/chibi_terminal.duckdb"
    DUCKDB_MEMORY_LIMIT: str = "256MB"
    DUCKDB_THREADS: int = Field(default=2, ge=1, le=16)

    # --- Bounded Discovery & Outcome Workers (Read-Only) ---
    DISCOVERY_ENABLED: bool = True
    DISCOVERY_POLL_SECONDS: float = Field(default=30.0, ge=5.0, le=600.0)
    DISCOVERY_MAX_CANDIDATES: int = Field(default=120, ge=10, le=500)
    DISCOVERY_STALE_SECONDS: float = Field(default=180.0, ge=30.0, le=3600.0)
    OUTCOME_POLL_SECONDS: float = Field(default=30.0, ge=10.0, le=600.0)
    SAFETY_CACHE_TTL_SECONDS: float = Field(default=300.0, ge=10.0, le=3600.0)
    SAFETY_MAX_TOP10_HOLDERS_PCT: float = Field(default=35.0, ge=1.0, le=100.0)
    SAFETY_MIN_LP_LOCKED_PCT: float = Field(default=50.0, ge=0.0, le=100.0)

    # --- Evidence Freshness & Signal Integrity ---
    EVIDENCE_SNAPSHOT_MAX_AGE_SECONDS: float = Field(default=180.0, ge=15.0, le=3600.0)
    EVIDENCE_OHLCV_MAX_AGE_SECONDS: float = Field(default=120.0, ge=15.0, le=3600.0)
    EVIDENCE_TXS_MAX_AGE_SECONDS: float = Field(default=150.0, ge=15.0, le=3600.0)
    EVIDENCE_HOLDERS_MAX_AGE_SECONDS: float = Field(default=600.0, ge=30.0, le=7200.0)
    EVIDENCE_SAFETY_MAX_AGE_SECONDS: float = Field(default=300.0, ge=30.0, le=3600.0)
    EVIDENCE_HELIUS_MAX_AGE_SECONDS: float = Field(default=180.0, ge=15.0, le=3600.0)
    SIGNAL_RANK_THRESHOLD: float = Field(default=65.0, ge=0.0, le=100.0)

    # --- Birdeye (Lite budget: 2,500,000 CU/month) ---
    BIRDEYE_ENABLED: bool = True
    BIRDEYE_API_KEY: str = ""
    BIRDEYE_BASE_URL: str = "https://public-api.birdeye.so"
    BIRDEYE_WS_ENABLED: bool = False
    BIRDEYE_RATE_LIMIT_RPS: float = Field(default=10.0, gt=0.0)
    BIRDEYE_MAX_CONCURRENT_REQUESTS: int = Field(default=3, ge=1, le=16)
    BIRDEYE_MONTHLY_CU_BUDGET: int = Field(default=2_500_000, ge=1)
    BIRDEYE_CU_HARD_STOP_PCT: float = Field(default=0.90, gt=0.0, le=1.0)
    BIRDEYE_MAX_CU_PER_DAY: int = Field(default=75_000, ge=1)
    BIRDEYE_MAX_CU_PER_MINUTE: int = Field(default=1_200, ge=1)
    BIRDEYE_INTERACTIVE_RESERVE_PCT: float = Field(default=0.15, ge=0.0, le=0.5)
    BIRDEYE_OHLCV_CACHE_SECONDS: float = Field(default=25.0, ge=1.0)
    BIRDEYE_TXS_CACHE_SECONDS: float = Field(default=45.0, ge=1.0)
    BIRDEYE_OVERVIEW_CACHE_SECONDS: float = Field(default=60.0, ge=1.0)
    BIRDEYE_HOLDER_CACHE_SECONDS: float = Field(default=180.0, ge=1.0)
    BIRDEYE_DISCOVERY_CACHE_SECONDS: float = Field(default=45.0, ge=1.0)
    BIRDEYE_ENRICH_PER_TICK: int = Field(default=2, ge=1, le=20)
    BIRDEYE_ENRICH_QUEUE_MAX: int = Field(default=32, ge=1, le=256)

    # --- DexScreener ---
    DEXSCREENER_BASE_URL: str = "https://api.dexscreener.com"

    # --- OHLCV Provenance ---
    OHLCV_CACHE_SECONDS: float = Field(default=60.0, ge=1.0)

    # --- Helius (read-only market/pool queries) ---
    HELIUS_API_KEY: str = ""
    HELIUS_API_BASE_URL: str = "https://api-mainnet.helius-rpc.com/v0"
    HELIUS_AUTH_HEADER: str = ""
    HELIUS_WEBHOOK_ID: str = ""
    HELIUS_WEBHOOK_URL: str = ""
    HELIUS_ROSTER_CACHE_SECONDS: float = Field(default=600.0, ge=10.0)

    # --- Jupiter (market data, shield, and quotes only) ---
    JUPITER_API_KEY: str = ""
    JUPITER_TOKENS_V2_BASE_URL: str = "https://api.jup.ag/tokens/v2"
    JUPITER_PRICE_V3_URL: str = "https://api.jup.ag/price/v3"
    JUPITER_SHIELD_URL: str = "https://api.jup.ag/ultra/v1/shield"
    JUPITER_SWAP_V2_BASE_URL: str = "https://api.jup.ag/ultra/v1"
    JUPITER_POLL_CACHE_SECONDS: float = Field(default=30.0, ge=1.0)
    JUPITER_REQUEST_DELAY_SECONDS: float = Field(default=0.5, ge=0.0)
    JUPITER_MIN_ORGANIC_SCORE: float = Field(default=0.0, ge=0.0)
    JUPITER_MAX_MC_USD: float = Field(default=50_000_000.0, gt=0.0)

    # --- RugCheck ---
    RUGCHECK_BASE_URL: str = "https://api.rugcheck.xyz/v1"

    @field_validator("TERMINAL_DUCKDB_PATH")
    @classmethod
    def _validate_db_path(cls, value: str) -> str:
        return validate_isolated_db_path(value)

    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS origins into a deduplicated list."""
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    def resolved_duckdb_path(self) -> Path:
        """Return resolved Path for the isolated terminal DuckDB database."""
        return Path(self.TERMINAL_DUCKDB_PATH)


def load_config(env_file: Optional[str] = None) -> TerminalConfig:
    """Load TerminalConfig from environment and optional env_file."""
    if env_file:
        return TerminalConfig(_env_file=env_file)  # type: ignore[call-arg]
    return TerminalConfig()

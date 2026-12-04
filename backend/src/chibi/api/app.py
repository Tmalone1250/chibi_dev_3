"""FastAPI application factory for CHIBI Manual Trading Terminal (Step 2 Discovery).

Exposes health, provider status, read-only token discovery, search, details, OHLCV,
watchlist, and forward outcome observation endpoints.
Contains zero trading endpoints, zero wallet signing, and zero autonomous execution workers.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from chibi import __version__
from chibi.api.discovery import build_discovery_router
from chibi.api.trading import build_trading_router
from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.geckoterminal import GeckoTerminalClient
from chibi.clients.helius import HeliusClient
from chibi.clients.jupiter import JupiterClient
from chibi.config import TerminalConfig, load_config
from chibi.logging_utils import configure_safe_logging
from chibi.discovery.pipeline import DiscoveryPipeline
from chibi.discovery.provider_health import ProviderHealthTracker
from chibi.domain.models import (
    DatabaseHealth,
    ProvidersHealthResponse,
    SystemHealthResponse,
)
from chibi.storage.database import TerminalDatabase
from chibi.storage.memory_guard import get_process_rss_mb
from chibi.trading.protection import PositionProtectionMonitor
from chibi.trading.repo import TradingRepository
from chibi.trading.service import PaperTradingService

logger = logging.getLogger("chibi.api.app")
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "testclient"})


def create_app(
    *,
    config: Optional[TerminalConfig] = None,
    db: Optional[TerminalDatabase] = None,
    http_client: Optional[httpx.AsyncClient] = None,
    birdeye: Optional[BirdeyeClient] = None,
    gecko: Optional[GeckoTerminalClient] = None,
    helius: Optional[HeliusClient] = None,
    jupiter: Optional[JupiterClient] = None,
    enable_background_workers: Optional[bool] = None,
) -> FastAPI:
    """Construct the FastAPI application."""
    cfg = config or load_config()
    configure_safe_logging(cfg)
    owns_db = db is None
    database = db or TerminalDatabase(
        db_path=cfg.TERMINAL_DUCKDB_PATH,
        memory_limit=cfg.DUCKDB_MEMORY_LIMIT,
        threads=cfg.DUCKDB_THREADS,
    )
    owns_http = http_client is None
    shared_http: dict[str, Optional[httpx.AsyncClient]] = {"client": http_client}

    birdeye_client = birdeye or BirdeyeClient(cfg, budget_store=database)
    gecko_client = gecko or GeckoTerminalClient(cfg)
    helius_client = helius or HeliusClient(cfg)
    jupiter_client = jupiter or JupiterClient(cfg)
    health_tracker = ProviderHealthTracker()

    pipeline = DiscoveryPipeline(
        config=cfg,
        db=database,
        birdeye=birdeye_client,
        gecko=gecko_client,
        helius=helius_client,
        jupiter=jupiter_client,
        health_tracker=health_tracker,
    )
    trading_repo = TradingRepository(database, initial_sol=cfg.PAPER_INITIAL_SOL)
    trading_service = PaperTradingService(
        config=cfg,
        repo=trading_repo,
        jupiter=jupiter_client,
        health_tracker=health_tracker,
    )
    protection_monitor = PositionProtectionMonitor(
        config=cfg,
        trading_service=trading_service,
    )
    started_at = time.monotonic()
    run_workers = cfg.DISCOVERY_ENABLED if enable_background_workers is None else bool(enable_background_workers)

    def get_http_client() -> httpx.AsyncClient:
        if shared_http["client"] is None or shared_http["client"].is_closed:
            shared_http["client"] = httpx.AsyncClient(
                follow_redirects=True,
                timeout=15.0,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
        return shared_http["client"]

    async def _discovery_loop() -> None:
        pipeline.set_worker_running(True)
        try:
            while True:
                try:
                    await pipeline.run_discovery_cycle(get_http_client())
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Discovery worker tick error: %s", exc)
                await asyncio.sleep(cfg.DISCOVERY_POLL_SECONDS)
        finally:
            pipeline.set_worker_running(False)

    async def _outcome_loop() -> None:
        while True:
            try:
                await pipeline.outcomes.poll_once(cfg, get_http_client())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Outcome observer tick error: %s", exc)
            await asyncio.sleep(cfg.OUTCOME_POLL_SECONDS)

    async def _protection_loop() -> None:
        protection_monitor.set_running(True)
        try:
            while True:
                try:
                    await protection_monitor.poll_once(get_http_client())
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Protection monitor tick error: %s", exc)
                await asyncio.sleep(cfg.PROTECTION_POLL_SECONDS)
        finally:
            protection_monitor.set_running(False)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        get_http_client()
        bg_tasks: list[asyncio.Task[None]] = []
        if run_workers:
            bg_tasks.append(asyncio.create_task(_discovery_loop(), name="chibi-discovery-worker"))
            bg_tasks.append(asyncio.create_task(_outcome_loop(), name="chibi-outcome-observer"))
            if cfg.PROTECTION_MONITOR_ENABLED:
                bg_tasks.append(asyncio.create_task(_protection_loop(), name="chibi-protection-monitor"))
        try:
            yield
        finally:
            for t in bg_tasks:
                t.cancel()
            if bg_tasks:
                await asyncio.gather(*bg_tasks, return_exceptions=True)
            if owns_http and shared_http["client"] is not None and not shared_http["client"].is_closed:
                await shared_http["client"].aclose()
            if owns_db:
                database.close()

    def verify_api_auth(
        request: Request,
        authorization: Optional[str] = Header(default=None),
    ) -> None:
        expected = cfg.TERMINAL_API_KEY.strip()
        if not expected:
            # Unauthenticated dev access strictly restricted to trusted local hosts
            client_host = (request.client.host if request.client else "").strip().lower()
            if cfg.TERMINAL_HOST.strip().lower() in _LOCAL_HOSTS and client_host in _LOCAL_HOSTS:
                return
            raise HTTPException(
                status_code=401,
                detail="TERMINAL_API_KEY is required for non-local access",
            )
        provided = (authorization or "").strip()
        if provided.lower().startswith("bearer "):
            token = provided[7:].strip()
        else:
            token = provided
        if not hmac.compare_digest(token, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing terminal API key")

    def verify_operator_user(
        x_terminal_user_token: Optional[str] = Header(default=None, alias="X-Terminal-User-Token"),
    ) -> str:
        """Require explicit authenticated user authorization for paper trading & protection management."""
        expected = cfg.TERMINAL_OPERATOR_TOKEN.strip()
        if not expected:
            raise HTTPException(
                status_code=503,
                detail="TERMINAL_OPERATOR_TOKEN is not configured; paper trading routes are locked.",
            )
        provided = (x_terminal_user_token or "").strip()
        if not provided or not hmac.compare_digest(provided, expected):
            raise HTTPException(
                status_code=401,
                detail="Authenticated operator user session required for trading and protection actions.",
            )
        return "operator"

    app = FastAPI(
        title="CHIBI Manual Trading Terminal API",
        version=__version__,
        description="Step 3 Paper Trading, Portfolio Accounting & User-Configured Position Protection (paper-only; zero live authority).",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins_list(),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "X-Terminal-User-Token", "Content-Type", "Accept"],
    )

    # Expose initialized dependencies on app.state for inspection & tests
    app.state.config = cfg
    app.state.db = database
    app.state.birdeye = birdeye_client
    app.state.gecko = gecko_client
    app.state.helius = helius_client
    app.state.jupiter = jupiter_client
    app.state.health_tracker = health_tracker
    app.state.pipeline = pipeline
    app.state.trading_repo = trading_repo
    app.state.trading_service = trading_service
    app.state.protection_monitor = protection_monitor

    @app.get("/health", response_model=SystemHealthResponse)
    def health() -> SystemHealthResponse:
        db_health = DatabaseHealth(**database.health_check())
        return SystemHealthResponse(
            status="ok" if db_health.status == "ok" else "degraded",
            version=__version__,
            phase="step-3-paper-trading",
            uptime_seconds=round(time.monotonic() - started_at, 1),
            auth_enabled=bool(cfg.TERMINAL_API_KEY.strip()),
            trading_authority=False,
            autonomous_workers=0,
            discovery_worker_active=pipeline.is_worker_running,
            rss_mb=get_process_rss_mb(),
            database=db_health,
        )

    @app.get(
        "/api/v1/health/providers",
        response_model=ProvidersHealthResponse,
        dependencies=[Depends(verify_api_auth)],
    )
    def providers_health() -> ProvidersHealthResponse:
        db_health = DatabaseHealth(**database.health_check())
        birdeye_snap = birdeye_client.get_telemetry_snapshot()
        gecko_snap = gecko_client.get_telemetry_snapshot()
        jupiter_snap = jupiter_client.get_telemetry_snapshot()

        birdeye_budget_exhausted = bool(birdeye_snap.get("budget_hard_stopped", False))

        providers = [
            health_tracker.build_status(
                name="birdeye",
                configured=birdeye_client.is_configured,
                requires_api_key=True,
                base_url=cfg.BIRDEYE_BASE_URL,
                backoff_active=birdeye_client.is_backoff_active(),
                budget_exhausted=birdeye_budget_exhausted,
                capabilities=["ohlcv_v3", "pair_trades", "token_overview", "token_holders", "new_listings"],
                telemetry=birdeye_snap,
            ),
            health_tracker.build_status(
                name="dexscreener",
                configured=bool(cfg.DEXSCREENER_BASE_URL.strip()),
                requires_api_key=False,
                base_url=cfg.DEXSCREENER_BASE_URL,
                backoff_active=False,
                capabilities=["token_pairs", "pair_lookup", "boosts_profiles", "search"],
                telemetry={},
            ),
            health_tracker.build_status(
                name="geckoterminal",
                configured=bool(cfg.GECKOTERMINAL_BASE_URL.strip()),
                requires_api_key=False,
                base_url=cfg.GECKOTERMINAL_BASE_URL,
                backoff_active=gecko_client.is_backoff_active(),
                capabilities=["ohlcv", "trending_pools", "new_pools"],
                telemetry=gecko_snap,
            ),
            health_tracker.build_status(
                name="helius",
                configured=bool(cfg.HELIUS_API_KEY.strip()),
                requires_api_key=True,
                base_url=cfg.HELIUS_API_BASE_URL,
                backoff_active=False,
                capabilities=["pool_swaps_read", "swap_parser"],
                telemetry={"cached_roster_size": len(helius_client.get_cached_roster_fast())},
            ),
            health_tracker.build_status(
                name="jupiter",
                configured=bool(cfg.JUPITER_API_KEY.strip()),
                requires_api_key=True,
                base_url=cfg.JUPITER_SWAP_V2_BASE_URL,
                backoff_active=bool(
                    jupiter_snap.get("price_backoff_active") or jupiter_snap.get("discovery_backoff_active")
                ),
                capabilities=["token_v2_metadata", "price_v3", "shield", "read_only_quotes"],
                telemetry=jupiter_snap,
            ),
            health_tracker.build_status(
                name="rugcheck",
                configured=bool(cfg.RUGCHECK_BASE_URL.strip()),
                requires_api_key=False,
                base_url=cfg.RUGCHECK_BASE_URL,
                backoff_active=False,
                capabilities=["token_safety_summary"],
                telemetry={},
            ),
        ]

        return ProvidersHealthResponse(
            status="ok" if db_health.status == "ok" else "degraded",
            version=__version__,
            trading_authority=False,
            rss_mb=get_process_rss_mb(),
            database=db_health,
            providers=providers,
        )

    app.include_router(
        build_discovery_router(
            db=database,
            pipeline=pipeline,
            get_http_client=get_http_client,
        ),
        dependencies=[Depends(verify_api_auth)],
    )
    app.include_router(
        build_trading_router(
            trading_service=trading_service,
            get_http_client=get_http_client,
            verify_operator_user=verify_operator_user,
        ),
        dependencies=[Depends(verify_api_auth)],
    )

    return app

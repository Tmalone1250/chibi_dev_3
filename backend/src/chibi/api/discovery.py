"""Step 2 read-only discovery, search, OHLCV, watchlist, and outcome API router.

Zero trading endpoints, zero order submission, zero wallet signing.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Optional

import httpx
from fastapi import APIRouter, HTTPException, Query

from chibi.discovery.outcomes import compute_outcome_analytics
from chibi.discovery.pipeline import DiscoveryPipeline
from chibi.domain.models import (
    DiscoveryListResponse,
    DiscoveryStatusResponse,
    OhlcvResponse,
    RankedTokenItem,
    RecommendationOutcomeItem,
    TokenDetailResponse,
    WatchlistCreateRequest,
    WatchlistItem,
)
from chibi.domain.pool_identity import is_valid_pubkey
from chibi.storage.database import TerminalDatabase


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_discovery_router(
    *,
    db: TerminalDatabase,
    pipeline: DiscoveryPipeline,
    get_http_client: Callable[[], httpx.AsyncClient],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["discovery"])

    @router.get("/discovery/status", response_model=DiscoveryStatusResponse)
    def discovery_status() -> DiscoveryStatusResponse:
        return pipeline.get_status()

    @router.post("/discovery/refresh")
    async def discovery_refresh() -> dict[str, Any]:
        """Manually trigger one bounded read-only discovery cycle."""
        result = await pipeline.run_discovery_cycle(get_http_client())
        return {"status": "ok", "trading_authority": False, "result": result}

    @router.get("/discovery/recommended", response_model=DiscoveryListResponse)
    def discovery_recommended(limit: int = Query(default=25, ge=1, le=100)) -> DiscoveryListResponse:
        cycle_count, last_cycle_at, tracked = pipeline.get_cycle_meta()
        items = pipeline.get_recommended(limit=limit)
        return DiscoveryListResponse(
            view="recommended",
            generated_at=_utc_now_iso(),
            cycle_count=cycle_count,
            last_cycle_at=last_cycle_at,
            total_candidates=max(tracked, len(items)),
            items=items,
        )

    @router.get("/discovery/trending", response_model=DiscoveryListResponse)
    def discovery_trending(limit: int = Query(default=25, ge=1, le=100)) -> DiscoveryListResponse:
        cycle_count, last_cycle_at, tracked = pipeline.get_cycle_meta()
        items = pipeline.get_trending(limit=limit)
        return DiscoveryListResponse(
            view="trending",
            generated_at=_utc_now_iso(),
            cycle_count=cycle_count,
            last_cycle_at=last_cycle_at,
            total_candidates=max(tracked, len(items)),
            items=items,
        )

    @router.get("/discovery/new", response_model=DiscoveryListResponse)
    def discovery_new(limit: int = Query(default=25, ge=1, le=100)) -> DiscoveryListResponse:
        cycle_count, last_cycle_at, tracked = pipeline.get_cycle_meta()
        items = pipeline.get_newly_discovered(limit=limit)
        return DiscoveryListResponse(
            view="new",
            generated_at=_utc_now_iso(),
            cycle_count=cycle_count,
            last_cycle_at=last_cycle_at,
            total_candidates=max(tracked, len(items)),
            items=items,
        )

    @router.get("/tokens/search", response_model=list[RankedTokenItem])
    async def search_tokens(
        q: str = Query(..., min_length=1, max_length=100),
        limit: int = Query(default=20, ge=1, le=50),
    ) -> list[RankedTokenItem]:
        return await pipeline.search_tokens(get_http_client(), q, limit=limit)

    @router.get("/tokens/{mint}", response_model=TokenDetailResponse)
    async def token_detail(mint: str) -> TokenDetailResponse:
        if not is_valid_pubkey(mint):
            raise HTTPException(status_code=400, detail="Invalid Solana token mint address")
        detail = await pipeline.get_token_detail(get_http_client(), mint)
        if detail is None:
            raise HTTPException(status_code=404, detail="Token not found")
        return detail

    @router.get("/tokens/{mint}/ohlcv", response_model=OhlcvResponse)
    async def token_ohlcv(
        mint: str,
        timeframe: str = Query(default="5m"),
        pair_address: Optional[str] = Query(default=None),
        refresh: bool = Query(default=False),
        incremental: bool = Query(default=False),
    ) -> OhlcvResponse:
        if not is_valid_pubkey(mint):
            raise HTTPException(status_code=400, detail="Invalid Solana token mint address")
        return await pipeline.get_ohlcv(
            get_http_client(),
            mint=mint,
            timeframe=timeframe,
            pair_address=pair_address,
            force_refresh=refresh,
            incremental=incremental,
        )

    @router.get("/watchlist", response_model=list[WatchlistItem])
    def list_watchlist() -> list[WatchlistItem]:
        rows = db.list_watchlist()
        wl_mints = {str(r["mint"]) for r in rows}
        now_ts = datetime.now(timezone.utc).timestamp()
        out: list[WatchlistItem] = []
        for r in rows:
            obs = db.get_token_observation(str(r["mint"]))
            latest = pipeline._hydrate_item(obs, wl_mints, now_ts) if obs else None
            out.append(WatchlistItem(**r, latest=latest))
        return out

    @router.post("/watchlist", response_model=WatchlistItem)
    def add_watchlist(req: WatchlistCreateRequest) -> WatchlistItem:
        mint = req.mint.strip()
        if not is_valid_pubkey(mint):
            raise HTTPException(status_code=400, detail="Invalid Solana token mint address")
        obs = db.get_token_observation(mint)
        symbol = req.symbol.strip() or (str(obs.get("symbol") or "") if obs else "")
        name = req.name.strip() or (str(obs.get("name") or "") if obs else "")
        pair_address = req.pair_address.strip() or (str(obs.get("pair_address") or "") if obs else "")
        saved = db.upsert_watchlist_item(
            mint=mint,
            symbol=symbol,
            name=name,
            pair_address=pair_address,
            notes=req.notes.strip()[:500],
        )
        wl_mints = db.get_watchlist_mints()
        latest = pipeline._hydrate_item(obs, wl_mints, datetime.now(timezone.utc).timestamp()) if obs else None
        return WatchlistItem(**saved, latest=latest)

    @router.delete("/watchlist/{mint}")
    def delete_watchlist(mint: str) -> dict[str, Any]:
        cleaned = mint.strip()
        if not is_valid_pubkey(cleaned):
            raise HTTPException(status_code=400, detail="Invalid Solana token mint address")
        removed = db.remove_watchlist_item(cleaned)
        if not removed:
            raise HTTPException(status_code=404, detail="Mint not found in watchlist")
        return {"status": "removed", "mint": cleaned}

    @router.get("/recommendations/outcomes", response_model=list[RecommendationOutcomeItem])
    def list_recommendation_outcomes(
        mint: Optional[str] = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> list[RecommendationOutcomeItem]:
        rows = db.list_outcomes(mint=mint, limit=limit)
        return [RecommendationOutcomeItem.model_validate(r) for r in rows]

    @router.get("/recommendations/analytics")
    def recommendation_outcome_analytics(
        methodology_version: Optional[str] = Query(default=None),
        limit: int = Query(default=2000, ge=1, le=5000),
    ) -> dict[str, Any]:
        rows = db.list_outcomes_for_analytics(limit=limit)
        return compute_outcome_analytics(rows, methodology_version=methodology_version)

    return router

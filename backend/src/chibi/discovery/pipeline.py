"""Asynchronous Step 2 Discovery & Market Intelligence Pipeline (Read-Only, Zero Trading Authority).

Discovers, deduplicates, enriches, ranks, and monitors Solana token candidates using
the retained DexScreener, Jupiter, Birdeye, RugCheck, and Helius clients.
Does NOT generate PendingOrders, run LangGraph workflows, or execute transactions.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from chibi.clients.birdeye import BirdeyeClient
from chibi.clients.dexscreener import (
    fetch_dexscreener_discovery_mints,
    fetch_dexscreener_pairs_batched,
    pair_to_candidate,
    search_dexscreener_pairs,
    select_best_solana_pair,
)
from chibi.clients.ohlcv import (
    evaluate_ohlcv_provenance,
    normalize_and_filter_candles,
    prepare_visual_candles,
)
from chibi.clients.helius import HeliusClient, parse_helius_swap_event
from chibi.clients.jupiter import IGNORED_MAJOR_MINTS, JupiterClient
from chibi.config import TerminalConfig
from chibi.discovery.market_snapshots import MarketSnapshotStore
from chibi.discovery.outcomes import (
    RecommendationOutcomeTracker,
    select_representative_outcome_candidates,
)
from chibi.discovery.provider_health import ProviderHealthTracker
from chibi.discovery.ranking import rank_candidate
from chibi.discovery.safety import SafetyIntelligence
from chibi.discovery.trajectory import RankTrajectoryTracker
from chibi.domain.models import (
    CandidateToken,
    DiscoveryStatusResponse,
    OhlcvCandle,
    OhlcvResponse,
    RankedTokenItem,
    RecommendationOutcomeItem,
    SafetyReport,
    TokenDetailResponse,
)
from chibi.domain.pool_identity import is_valid_pool_address, is_valid_pubkey

logger = logging.getLogger("chibi.discovery.pipeline")

MAX_SAFETY_CHECKS_PER_CYCLE = 10
MAX_RECOMMENDATIONS_PERSISTED_PER_CYCLE = 12


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_age(iso_str: str, now_ts: float) -> Optional[float]:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return round(max(0.0, now_ts - dt.timestamp()), 1)
    except Exception:
        return None


class DiscoveryPipeline:
    """Single-flight bounded discovery, enrichment, ranking, search, and OHLCV service."""

    def __init__(
        self,
        *,
        config: TerminalConfig,
        db: Any,
        birdeye: BirdeyeClient,
        helius: HeliusClient,
        jupiter: JupiterClient,
        health_tracker: ProviderHealthTracker,
        safety: Optional[SafetyIntelligence] = None,
        snapshots: Optional[MarketSnapshotStore] = None,
        outcomes: Optional[RecommendationOutcomeTracker] = None,
    ) -> None:
        self._config = config
        self._db = db
        self._birdeye = birdeye
        self._helius = helius
        self._jupiter = jupiter
        self._health = health_tracker
        self._safety = safety or SafetyIntelligence(config, jupiter, health_tracker)
        self._snapshots = snapshots or MarketSnapshotStore()
        self._outcomes = outcomes or RecommendationOutcomeTracker(db, health_tracker)
        self._trajectory = RankTrajectoryTracker(threshold=config.SIGNAL_RANK_THRESHOLD)
        self._prev_prelim_rank: dict[str, float] = {}
        self._cycles_since_enriched: dict[str, int] = {}

        self._cycle_lock = asyncio.Lock()
        self._cycle_count: int = 0
        self._last_cycle_at: Optional[str] = None
        self._last_cycle_duration_ms: Optional[float] = None
        self._last_error: Optional[str] = None
        self._worker_running: bool = False
        self._seen_mints: set[str] = {str(r["mint"]) for r in db.list_token_observations(limit=500)}
        self._tracked_candidates_count: int = len(self._seen_mints)

        # Single-flight deduplication and short-lived TTL cache for token detail & OHLCV
        self._detail_inflight: dict[str, asyncio.Task[Optional[TokenDetailResponse]]] = {}
        self._detail_cache: dict[str, tuple[float, TokenDetailResponse]] = {}
        self._ohlcv_inflight: dict[str, asyncio.Task[OhlcvResponse]] = {}

    def get_cycle_meta(self) -> tuple[int, Optional[str], int]:
        """Lightweight metadata for feed responses without redundant 500-row DB scans."""
        return self._cycle_count, self._last_cycle_at, self._tracked_candidates_count

    @property
    def outcomes(self) -> RecommendationOutcomeTracker:
        return self._outcomes

    @property
    def safety(self) -> SafetyIntelligence:
        return self._safety

    @property
    def snapshots(self) -> MarketSnapshotStore:
        return self._snapshots

    def set_worker_running(self, running: bool) -> None:
        self._worker_running = running

    @property
    def is_worker_running(self) -> bool:
        return self._worker_running

    def get_status(self) -> DiscoveryStatusResponse:
        obs = self._db.list_token_observations(limit=500)
        wl = self._db.get_watchlist_mints()
        rec_count = sum(1 for o in obs if float(o.get("rank_score") or 0.0) >= 25.0)
        return DiscoveryStatusResponse(
            enabled=self._config.DISCOVERY_ENABLED,
            running=self._worker_running,
            cycle_in_progress=self._cycle_lock.locked(),
            cycle_count=self._cycle_count,
            last_cycle_at=self._last_cycle_at,
            last_cycle_duration_ms=self._last_cycle_duration_ms,
            last_error=self._last_error,
            tracked_candidates=len(obs),
            recommended_count=rec_count,
            watchlist_count=len(wl),
            active_outcome_tracks=self._outcomes.active_count,
            birdeye_queue_depth=len(getattr(self._birdeye, "_enrichment_queue", [])),
            trading_authority=False,
        )

    async def run_discovery_cycle(self, http_client: httpx.AsyncClient) -> dict[str, Any]:
        """Run one bounded, non-overlapping discovery + enrichment + ranking cycle."""
        if self._cycle_lock.locked():
            return {"skipped": True, "reason": "cycle_already_in_progress"}

        async with self._cycle_lock:
            started = time.monotonic()
            now_ts = time.time()
            now_iso = _utc_now_iso()
            source_counts: dict[str, int] = {}
            mint_sources: dict[str, list[str]] = {}
            boost_by_mint: dict[str, float] = {}
            jup_meta_by_mint: dict[str, dict[str, Any]] = {}
            new_source_mints: set[str] = set()

            def _register(mint: str, source: str, *, is_new_src: bool = False) -> None:
                cleaned = (mint or "").strip()
                if not cleaned or cleaned in IGNORED_MAJOR_MINTS or not is_valid_pubkey(cleaned):
                    return
                srcs = mint_sources.setdefault(cleaned, [])
                if source not in srcs:
                    srcs.append(source)
                if is_new_src:
                    new_source_mints.add(cleaned)

            # 1. Gather discovery mints concurrently from retained market data clients
            async def _fetch_dex() -> None:
                try:
                    mints, boosts = await fetch_dexscreener_discovery_mints(http_client, self._config)
                    source_counts["dexscreener"] = len(mints)
                    if mints:
                        self._health.record_success("dexscreener")
                    for m in mints:
                        _register(m, "DEXSCREENER")
                    boost_by_mint.update(boosts)
                except Exception as exc:
                    self._health.record_error("dexscreener", detail=str(exc))

            async def _fetch_jup() -> None:
                if not self._config.JUPITER_API_KEY.strip():
                    source_counts["jupiter"] = 0
                    return
                try:
                    items = await self._jupiter.fetch_discovery_mints(http_client)
                    source_counts["jupiter"] = len(items)
                    if items:
                        self._health.record_success("jupiter")
                    elif self._jupiter.get_telemetry_snapshot().get("discovery_backoff_active"):
                        self._health.record_rate_limit("jupiter", detail="Jupiter discovery HTTP 429")
                    for item in items:
                        m = str(item.get("mint") or "").strip()
                        if m:
                            jup_meta_by_mint[m] = item
                            _register(m, "JUPITER")
                except Exception as exc:
                    self._health.record_error("jupiter", detail=str(exc))

            async def _fetch_birdeye() -> None:
                if not self._birdeye.is_configured:
                    source_counts["birdeye_new_listings"] = 0
                    return
                try:
                    items = await self._birdeye.fetch_new_listings(http_client, limit=20)
                    source_counts["birdeye_new_listings"] = len(items)
                    if items:
                        self._health.record_success("birdeye")
                    elif self._birdeye.is_backoff_active():
                        self._health.record_rate_limit("birdeye", detail="Birdeye HTTP 429 or CU cap")
                    for item in items:
                        m = (
                            item.strip()
                            if isinstance(item, str)
                            else str((item or {}).get("address") or (item or {}).get("mint") or "").strip()
                        )
                        if m:
                            _register(m, "BIRDEYE_NEW_LISTINGS", is_new_src=True)
                except Exception as exc:
                    self._health.record_error("birdeye", detail=str(exc))

            try:
                await asyncio.gather(_fetch_dex(), _fetch_jup(), _fetch_birdeye())

                # Include watchlist and open-position mints so active tokens stay synchronized
                watchlist_mints, open_position_mints = await asyncio.to_thread(
                    lambda: (self._db.get_watchlist_mints(), self._db.get_open_position_mints())
                )
                priority_mints: list[str] = []
                for pm in open_position_mints:
                    if is_valid_pubkey(pm):
                        if pm not in mint_sources:
                            mint_sources[pm] = ["POSITION"]
                        priority_mints.append(pm)
                for wm in watchlist_mints:
                    if is_valid_pubkey(wm):
                        if wm not in mint_sources:
                            mint_sources[wm] = ["WATCHLIST"]
                        if wm not in priority_mints:
                            priority_mints.append(wm)

                max_cands = self._config.DISCOVERY_MAX_CANDIDATES
                remaining_mints = [m for m in mint_sources.keys() if m not in set(priority_mints)]
                all_mints = (priority_mints + remaining_mints)[:max_cands]
                if not all_mints:
                    self._cycle_count += 1
                    self._last_cycle_at = now_iso
                    self._last_cycle_duration_ms = round((time.monotonic() - started) * 1000.0, 1)
                    return {
                        "cycle": self._cycle_count,
                        "discovered_mints": 0,
                        "enriched_candidates": 0,
                        "source_counts": source_counts,
                    }

                # 2. Batched DexScreener pair enrichment & Jupiter Token v2 enrichment
                pairs = await fetch_dexscreener_pairs_batched(http_client, self._config, all_mints)
                if pairs:
                    self._health.record_success("dexscreener")

                missing_jup = [m for m in all_mints if m not in jup_meta_by_mint]
                if missing_jup and self._config.JUPITER_API_KEY.strip():
                    extra_jup = await self._jupiter.enrich_mints(http_client, missing_jup[:60])
                    if extra_jup:
                        self._health.record_success("jupiter")
                    jup_meta_by_mint.update(extra_jup)

                candidates: list[CandidateToken] = []
                for mint in all_mints:
                    pair = select_best_solana_pair(pairs, mint)
                    if not pair:
                        continue
                    srcs = mint_sources.get(mint) or ["DEXSCREENER"]
                    cand = pair_to_candidate(
                        pair,
                        discovery_source=srcs[0],
                        boost_amount=boost_by_mint.get(mint, 0.0),
                        now_ts=now_ts,
                    )
                    cand.discovery_sources = srcs
                    cand.is_new_discovery = (mint not in self._seen_mints) or (mint in new_source_mints)
                    jmeta = jup_meta_by_mint.get(mint)
                    if jmeta:
                        cand.jup_organic_score = jmeta.get("organic_score")
                        cand.jup_is_sus = jmeta.get("is_sus")
                        cand.jup_meta = jmeta
                        if not cand.name and jmeta.get("name"):
                            cand.name = str(jmeta["name"])
                    if is_valid_pool_address(cand.pair_address, cand.mint):
                        self._snapshots.record(
                            cand.mint,
                            pair_address=cand.pair_address,
                            price_usd=cand.price_usd,
                            market_cap_usd=cand.market_cap_usd,
                            liquidity_usd=cand.liquidity_usd,
                            volume_1h_usd=cand.volume_1h_usd,
                            volume_5m_usd=cand.volume_5m_usd,
                            buys_5m=cand.buys_5m,
                            sells_5m=cand.sells_5m,
                            ts=now_ts,
                        )
                    candidates.append(cand)
                    self._seen_mints.add(mint)

                # 3. Bounded two-stage enrichment prioritization
                # Stage A: inexpensive preliminary intelligence using existing observations
                watchlist_set = set(watchlist_mints)
                open_pos_set = set(open_position_mints)
                stage_a: list[tuple[float, int, CandidateToken]] = []
                for c in candidates:
                    ms_pre = self._snapshots.summarize(
                        c.mint,
                        pair_address=c.pair_address,
                        dex_id=c.dex_id,
                        fallback_vol_5m_usd=c.volume_5m_usd,
                        fallback_vol_1h_usd=c.volume_1h_usd,
                        fallback_price_change_5m_pct=c.price_change_5m_pct,
                        snapshot_max_age_seconds=self._config.EVIDENCE_SNAPSHOT_MAX_AGE_SECONDS,
                        ohlcv_max_age_seconds=self._config.EVIDENCE_OHLCV_MAX_AGE_SECONDS,
                        txs_max_age_seconds=self._config.EVIDENCE_TXS_MAX_AGE_SECONDS,
                        holders_max_age_seconds=self._config.EVIDENCE_HOLDERS_MAX_AGE_SECONDS,
                        now_ts=now_ts,
                    )
                    pre_ranked = rank_candidate(
                        c,
                        market_state_summary=ms_pre,
                        safety=self._safety.get_cached(
                            c.mint,
                            jup_is_sus=c.jup_is_sus,
                            pair_address=c.pair_address or None,
                        ),
                        in_watchlist=(c.mint in watchlist_set),
                        stale_threshold_seconds=self._config.DISCOVERY_STALE_SECONDS,
                        now_ts=now_ts,
                    )
                    prev_r = self._prev_prelim_rank.get(c.mint)
                    rank_delta = (pre_ranked.rank_score - prev_r) if prev_r is not None else 0.0
                    self._prev_prelim_rank[c.mint] = pre_ranked.rank_score

                    is_open_pos = c.mint in open_pos_set
                    is_wl = c.mint in watchlist_set
                    has_fresh_be = (
                        is_valid_pool_address(c.pair_address, c.mint)
                        and self._snapshots.has_fresh_enrichment(
                            c.mint,
                            c.pair_address,
                            ohlcv_max_age_seconds=self._config.EVIDENCE_OHLCV_MAX_AGE_SECONDS,
                            txs_max_age_seconds=self._config.EVIDENCE_TXS_MAX_AGE_SECONDS,
                            now_ts=now_ts,
                        )
                    )
                    cycles_waiting = self._cycles_since_enriched.get(c.mint, 0) + 1
                    self._cycles_since_enriched[c.mint] = cycles_waiting

                    # Stage B priority score (higher = more valuable to enrich now)
                    p_score = pre_ranked.rank_score
                    if is_open_pos:
                        p_score += 50.0
                    if is_wl:
                        p_score += 35.0
                    if c.is_new_discovery:
                        p_score += 12.0
                    if rank_delta >= 3.0:
                        p_score += min(15.0, rank_delta * 1.5)
                    if pre_ranked.market_state in ("EARLY_EXPANSION", "CONTINUATION", "EMERGING"):
                        p_score += 8.0
                    if pre_ranked.evidence.get("vol_accel_x", 0.0) >= 1.5:
                        p_score += 8.0
                    if pre_ranked.safety is None:
                        p_score += 6.0
                    # Starvation prevention for unenriched candidates
                    p_score += min(18.0, cycles_waiting * 2.0)
                    # Avoid repeatedly enriching established tokens whose enrichment is still fresh
                    if has_fresh_be and not is_open_pos:
                        p_score -= 45.0

                    queue_prio = 0 if is_open_pos else (1 if (is_wl or pre_ranked.rank_score >= 55.0) else 2)
                    stage_a.append((p_score, queue_prio, c))

                stage_a.sort(key=lambda x: x[0], reverse=True)
                top_for_enrich = [item[2] for item in stage_a[:12]]
                for _p_score, q_prio, c in stage_a[:12]:
                    if is_valid_pool_address(c.pair_address, c.mint):
                        self._cycles_since_enriched[c.mint] = 0
                        if self._birdeye.is_configured and not self._snapshots.has_fresh_enrichment(
                            c.mint,
                            c.pair_address,
                            ohlcv_max_age_seconds=self._config.EVIDENCE_OHLCV_MAX_AGE_SECONDS,
                            txs_max_age_seconds=self._config.EVIDENCE_TXS_MAX_AGE_SECONDS,
                            now_ts=now_ts,
                        ):
                            self._birdeye.enqueue_enrichment(c.mint, c.pair_address, priority=q_prio, now_ts=now_ts)

                # Process bounded ticks of enrichment queues without blocking
                if self._birdeye.is_configured:
                    be_done = await self._birdeye.process_enrichment_queue(http_client, snapshots=self._snapshots)
                    if be_done > 0:
                        self._health.record_success("birdeye")

                # 4. Non-executing safety intelligence for top candidates (TTL cached)
                safety_targets = [c for c in top_for_enrich[:MAX_SAFETY_CHECKS_PER_CYCLE]]
                prefetched_shield: Optional[dict[str, Any]] = None
                if safety_targets and self._config.JUPITER_API_KEY.strip():
                    prefetched_shield = await self._jupiter.fetch_shield_batch(
                        http_client, [c.mint for c in safety_targets]
                    )

                safety_by_mint: dict[str, SafetyReport] = {}
                for c in candidates:
                    cached_safety = self._safety.get_cached(
                        c.mint,
                        jup_is_sus=c.jup_is_sus,
                        pair_address=c.pair_address or None,
                    )
                    if cached_safety is not None:
                        safety_by_mint[c.mint] = cached_safety

                for c in safety_targets:
                    if c.mint not in safety_by_mint:
                        safety_by_mint[c.mint] = await self._safety.evaluate(
                            http_client,
                            c.mint,
                            pair_address=c.pair_address,
                            dex_id=c.dex_id,
                            jup_is_sus=c.jup_is_sus,
                            prefetched_shield=prefetched_shield,
                        )

                # 5. Rank candidates and batch-persist observations & top recommendations off the event loop
                def _rank_and_persist() -> tuple[int, int]:
                    ranked_items: list[RankedTokenItem] = []
                    obs_payloads: list[dict[str, Any]] = []
                    for c in candidates:
                        ms_summary = self._snapshots.summarize(
                            c.mint,
                            pair_address=c.pair_address,
                            dex_id=c.dex_id,
                            fallback_vol_5m_usd=c.volume_5m_usd,
                            fallback_vol_1h_usd=c.volume_1h_usd,
                            fallback_price_change_5m_pct=c.price_change_5m_pct,
                            snapshot_max_age_seconds=self._config.EVIDENCE_SNAPSHOT_MAX_AGE_SECONDS,
                            ohlcv_max_age_seconds=self._config.EVIDENCE_OHLCV_MAX_AGE_SECONDS,
                            txs_max_age_seconds=self._config.EVIDENCE_TXS_MAX_AGE_SECONDS,
                            holders_max_age_seconds=self._config.EVIDENCE_HOLDERS_MAX_AGE_SECONDS,
                            now_ts=now_ts,
                        )
                        ranked = rank_candidate(
                            c,
                            market_state_summary=ms_summary,
                            safety=safety_by_mint.get(c.mint),
                            in_watchlist=(c.mint in watchlist_mints),
                            stale_threshold_seconds=self._config.DISCOVERY_STALE_SECONDS,
                            now_ts=now_ts,
                        )
                        ranked.rank_trajectory = self._trajectory.record_and_summarize(
                            ranked,
                            threshold=self._config.SIGNAL_RANK_THRESHOLD,
                            now_ts=now_ts,
                        )
                        ranked_items.append(ranked)
                        obs_payloads.append(ranked.model_dump())

                    ranked_items.sort(key=lambda r: (r.rank_score, r.volume_5m_usd), reverse=True)

                    rec_payloads: list[dict[str, Any]] = []
                    outcome_payloads: list[dict[str, Any]] = []
                    rep_selected = select_representative_outcome_candidates(
                        ranked_items,
                        max_per_cycle=MAX_RECOMMENDATIONS_PERSISTED_PER_CYCLE,
                    )
                    for item, enroll_reason in rep_selected:
                        rec_id = f"rec-{uuid.uuid4().hex[:12]}"
                        published_iso = _utc_now_iso()
                        traj = item.rank_trajectory
                        outcome_id, enroll_status, outcome_rec = self._outcomes.prepare_recommendation(
                            recommendation_id=rec_id,
                            mint=item.mint,
                            symbol=item.symbol,
                            pair_address=item.pair_address,
                            rank_score=item.rank_score,
                            market_state=item.market_state,
                            methodology_version=item.methodology_version,
                            enrollment_reason=enroll_reason,
                            evidence_quality_score=item.evidence_quality.score,
                            evidence_quality_band=item.evidence_quality.band,
                            safety_status=item.safety_status,
                            baseline_price_source="dexscreener_pinned_pair",
                            threshold_crossing=traj.threshold_crossing if traj else None,
                            baseline_price_usd=item.price_usd,
                            baseline_mc_usd=item.market_cap_usd,
                            baseline_liq_usd=item.liquidity_usd,
                            recommended_at=published_iso,
                            now_ts=time.time(),
                        )
                        if outcome_rec is not None:
                            outcome_payloads.append(dict(outcome_rec))
                        rec_payloads.append(
                            {
                                "id": rec_id,
                                "mint": item.mint,
                                "symbol": item.symbol,
                                "name": item.name,
                                "pair_address": item.pair_address,
                                "discovery_source": item.discovery_source,
                                "rank_score": item.rank_score,
                                "market_state": item.market_state,
                                "price_usd": item.price_usd,
                                "market_cap_usd": item.market_cap_usd,
                                "liquidity_usd": item.liquidity_usd,
                                "volume_1h_usd": item.volume_1h_usd,
                                "rationale": item.rationale,
                                "evidence": item.evidence,
                                "risk_warnings": item.risk_warnings,
                                "missing_data": item.missing_data,
                                "safety_status": item.safety_status,
                                "cycle_at": now_iso,
                                "published_at": published_iso,
                                "recommended_at": published_iso,
                                "outcome_enrollment_status": enroll_status,
                                "outcome_id": outcome_id,
                            }
                        )

                    should_prune = (self._cycle_count > 0 and self._cycle_count % 10 == 0)
                    self._db.persist_discovery_cycle_batch(
                        observations=obs_payloads,
                        recommendations=rec_payloads,
                        outcomes=outcome_payloads,
                        prune=should_prune,
                    )
                    return len(ranked_items), len(rec_payloads)

                enriched_count, persisted_recs = await asyncio.to_thread(_rank_and_persist)
                self._tracked_candidates_count = max(self._tracked_candidates_count, len(self._seen_mints))
                self._cycle_count += 1
                self._last_cycle_at = now_iso
                self._last_cycle_duration_ms = round((time.monotonic() - started) * 1000.0, 1)
                self._last_error = None

                return {
                    "cycle": self._cycle_count,
                    "discovered_mints": len(all_mints),
                    "enriched_candidates": enriched_count,
                    "persisted_recommendations": persisted_recs,
                    "source_counts": source_counts,
                    "duration_ms": self._last_cycle_duration_ms,
                }
            except Exception as exc:
                self._last_error = str(exc)
                logger.exception("Discovery cycle failed: %s", exc)
                return {"error": str(exc), "source_counts": source_counts}

    def _hydrate_item(self, row: dict[str, Any], watchlist_mints: set[str], now_ts: float) -> RankedTokenItem:
        age = _parse_iso_age(str(row.get("observed_at") or ""), now_ts)
        missing = list(row.get("missing_data") or [])
        warnings = list(row.get("risk_warnings") or [])
        if age is None:
            freshness_status = "UNKNOWN"
            is_stale = False
            if "observation_freshness_unknown" not in missing:
                missing.append("observation_freshness_unknown")
        elif age > self._config.DISCOVERY_STALE_SECONDS:
            freshness_status = "STALE"
            is_stale = True
            if "observation_stale" not in missing:
                missing.append("observation_stale")
            if not any("stale" in w.lower() for w in warnings):
                warnings.append(f"Observation is stale ({int(age)}s old).")
        else:
            freshness_status = "FRESH"
            is_stale = False

        payload = dict(row)
        payload["data_age_seconds"] = age
        payload["freshness_status"] = freshness_status
        payload["is_stale"] = is_stale
        payload["missing_data"] = missing
        payload["risk_warnings"] = warnings
        payload["in_watchlist"] = str(row.get("mint") or "") in watchlist_mints
        return RankedTokenItem.model_validate(payload)

    def get_recommended(self, *, limit: int = 25) -> list[RankedTokenItem]:
        now_ts = time.time()
        wl = self._db.get_watchlist_mints()
        rows = self._db.list_token_observations(limit=250)
        items = [self._hydrate_item(r, wl, now_ts) for r in rows]
        items.sort(
            key=lambda x: (x.freshness_status == "FRESH", not x.is_stale, x.rank_score, x.volume_5m_usd),
            reverse=True,
        )
        return items[:limit]

    def get_trending(self, *, limit: int = 25) -> list[RankedTokenItem]:
        now_ts = time.time()
        wl = self._db.get_watchlist_mints()
        rows = self._db.list_token_observations(limit=250)
        items = [self._hydrate_item(r, wl, now_ts) for r in rows]
        items.sort(
            key=lambda x: (
                (x.volume_5m_usd * 6.0) + x.volume_1h_usd + ((x.buys_5m + x.sells_5m) * 150.0),
                x.rank_score,
            ),
            reverse=True,
        )
        return items[:limit]

    def get_newly_discovered(self, *, limit: int = 25) -> list[RankedTokenItem]:
        now_ts = time.time()
        wl = self._db.get_watchlist_mints()
        rows = self._db.list_token_observations(limit=250)
        items = [self._hydrate_item(r, wl, now_ts) for r in rows]
        new_items = [
            x
            for x in items
            if x.is_new_discovery
            or x.discovery_source == "BIRDEYE_NEW_LISTINGS"
            or (x.pair_age_seconds is not None and x.pair_age_seconds <= 21600.0)
        ]
        target = new_items if new_items else items
        target.sort(
            key=lambda x: (
                x.pair_age_seconds if x.pair_age_seconds is not None else 1e12,
                -x.rank_score,
            )
        )
        return target[:limit]

    async def search_tokens(
        self,
        http_client: httpx.AsyncClient,
        query: str,
        *,
        limit: int = 20,
    ) -> list[RankedTokenItem]:
        """Search by name, symbol, or Solana contract address across local DB + live DexScreener."""
        cleaned = query.strip()
        if not cleaned:
            return []

        now_ts = time.time()
        wl, local_rows = await asyncio.to_thread(
            lambda: (
                self._db.get_watchlist_mints(),
                self._db.search_token_observations(cleaned, limit=limit),
            )
        )
        results_by_mint: dict[str, RankedTokenItem] = {}

        # 1. Local observations first
        for row in local_rows:
            item = self._hydrate_item(row, wl, now_ts)
            results_by_mint[item.mint] = item

        # 2. Direct mint lookup or live DexScreener search
        live_pairs: list[dict[str, Any]] = []
        if is_valid_pubkey(cleaned):
            live_pairs = await fetch_dexscreener_pairs_batched(http_client, self._config, [cleaned])
        else:
            live_pairs = await search_dexscreener_pairs(http_client, self._config, cleaned)
        if live_pairs:
            self._health.record_success("dexscreener")

        best_by_mint: dict[str, dict[str, Any]] = {}
        for p in live_pairs:
            m = str((p.get("baseToken") or {}).get("address") or "").strip()
            if not m or not is_valid_pubkey(m):
                continue
            prev = best_by_mint.get(m)
            if prev is None or float((p.get("liquidity") or {}).get("usd") or 0.0) > float(
                (prev.get("liquidity") or {}).get("usd") or 0.0
            ):
                best_by_mint[m] = p

        to_persist: list[dict[str, Any]] = []
        for mint, pair in list(best_by_mint.items())[:limit]:
            cand = pair_to_candidate(pair, discovery_source="SEARCH", now_ts=now_ts)
            ms_summary = self._snapshots.summarize(
                cand.mint,
                pair_address=cand.pair_address,
                dex_id=cand.dex_id,
                fallback_vol_5m_usd=cand.volume_5m_usd,
                fallback_vol_1h_usd=cand.volume_1h_usd,
                fallback_price_change_5m_pct=cand.price_change_5m_pct,
                snapshot_max_age_seconds=self._config.EVIDENCE_SNAPSHOT_MAX_AGE_SECONDS,
                ohlcv_max_age_seconds=self._config.EVIDENCE_OHLCV_MAX_AGE_SECONDS,
                txs_max_age_seconds=self._config.EVIDENCE_TXS_MAX_AGE_SECONDS,
                holders_max_age_seconds=self._config.EVIDENCE_HOLDERS_MAX_AGE_SECONDS,
                now_ts=now_ts,
            )
            ranked = rank_candidate(
                cand,
                market_state_summary=ms_summary,
                safety=self._safety.get_cached(mint, pair_address=cand.pair_address or None),
                in_watchlist=(mint in wl),
                stale_threshold_seconds=self._config.DISCOVERY_STALE_SECONDS,
                now_ts=now_ts,
            )
            results_by_mint[mint] = ranked
            to_persist.append(ranked.model_dump())

        if to_persist:
            await asyncio.to_thread(self._db.upsert_token_observations_batch, to_persist)

        out = list(results_by_mint.values())
        out.sort(
            key=lambda x: (
                x.mint.lower() == cleaned.lower(),
                x.symbol.lower() == cleaned.lower(),
                x.liquidity_usd,
                x.rank_score,
            ),
            reverse=True,
        )
        return out[:limit]

    async def get_token_detail(
        self,
        http_client: httpx.AsyncClient,
        mint: str,
    ) -> Optional[TokenDetailResponse]:
        """Return full token details with single-flight deduplication and 5s response cache."""
        cleaned = mint.strip()
        if not is_valid_pubkey(cleaned):
            return None

        now_mono = time.monotonic()
        cached = self._detail_cache.get(cleaned)
        if cached is not None and (now_mono - cached[0]) < 5.0:
            return cached[1]

        existing_task = self._detail_inflight.get(cleaned)
        if existing_task is not None and not existing_task.done():
            return await asyncio.shield(existing_task)

        async def _compute() -> Optional[TokenDetailResponse]:
            result = await self._fetch_token_detail_uncached(http_client, cleaned)
            if result is not None:
                if len(self._detail_cache) >= 64:
                    oldest_key = min(self._detail_cache, key=lambda k: self._detail_cache[k][0])
                    self._detail_cache.pop(oldest_key, None)
                self._detail_cache[cleaned] = (time.monotonic(), result)
            return result

        task = asyncio.create_task(_compute())
        self._detail_inflight[cleaned] = task
        try:
            return await asyncio.shield(task)
        finally:
            if self._detail_inflight.get(cleaned) is task:
                self._detail_inflight.pop(cleaned, None)

    async def _fetch_token_detail_uncached(
        self,
        http_client: httpx.AsyncClient,
        cleaned: str,
    ) -> Optional[TokenDetailResponse]:
        """Fetch live token details, safety report, outcomes, and optional Helius swap summary."""
        now_ts = time.time()
        wl, existing = await asyncio.to_thread(
            lambda: (self._db.get_watchlist_mints(), self._db.get_token_observation(cleaned))
        )

        # Refresh live pair snapshot from DexScreener
        pairs = await fetch_dexscreener_pairs_batched(http_client, self._config, [cleaned])
        pair = select_best_solana_pair(pairs, cleaned)
        if pair:
            self._health.record_success("dexscreener")
            prev_sources = list(existing.get("discovery_sources") or []) if existing else []
            primary_src = prev_sources[0] if prev_sources else "DIRECT_LOOKUP"
            cand = pair_to_candidate(pair, discovery_source=primary_src, now_ts=now_ts)
            cand.discovery_sources = prev_sources or [primary_src]
            if is_valid_pool_address(cand.pair_address, cand.mint):
                self._snapshots.record(
                    cand.mint,
                    pair_address=cand.pair_address,
                    price_usd=cand.price_usd,
                    market_cap_usd=cand.market_cap_usd,
                    liquidity_usd=cand.liquidity_usd,
                    volume_1h_usd=cand.volume_1h_usd,
                    volume_5m_usd=cand.volume_5m_usd,
                    buys_5m=cand.buys_5m,
                    sells_5m=cand.sells_5m,
                    ts=now_ts,
                )
            safety_report = await self._safety.evaluate(
                http_client,
                cleaned,
                pair_address=cand.pair_address,
                dex_id=cand.dex_id,
                jup_is_sus=cand.jup_is_sus,
            )
            ms_summary = self._snapshots.summarize(
                cand.mint,
                pair_address=cand.pair_address,
                dex_id=cand.dex_id,
                fallback_vol_5m_usd=cand.volume_5m_usd,
                fallback_vol_1h_usd=cand.volume_1h_usd,
                fallback_price_change_5m_pct=cand.price_change_5m_pct,
                snapshot_max_age_seconds=self._config.EVIDENCE_SNAPSHOT_MAX_AGE_SECONDS,
                ohlcv_max_age_seconds=self._config.EVIDENCE_OHLCV_MAX_AGE_SECONDS,
                txs_max_age_seconds=self._config.EVIDENCE_TXS_MAX_AGE_SECONDS,
                holders_max_age_seconds=self._config.EVIDENCE_HOLDERS_MAX_AGE_SECONDS,
                now_ts=now_ts,
            )
            token_item = rank_candidate(
                cand,
                market_state_summary=ms_summary,
                safety=safety_report,
                in_watchlist=(cleaned in wl),
                stale_threshold_seconds=self._config.DISCOVERY_STALE_SECONDS,
                now_ts=now_ts,
            )
            token_item.rank_trajectory = self._trajectory.record_and_summarize(
                token_item,
                threshold=self._config.SIGNAL_RANK_THRESHOLD,
                now_ts=now_ts,
            )
            await asyncio.to_thread(self._db.upsert_token_observation, token_item.model_dump())
        elif existing:
            token_item = self._hydrate_item(existing, wl, now_ts)
        else:
            return None

        # Optional read-only Helius recent pool swap summary (bounded to 1 page)
        helius_summary: Optional[dict[str, Any]] = None
        if self._config.HELIUS_API_KEY.strip() and is_valid_pool_address(token_item.pair_address, cleaned):
            try:
                lte = int(now_ts)
                gte = lte - 900
                txs, pages = await self._helius.fetch_pool_swaps(
                    http_client,
                    pool_address=token_item.pair_address,
                    gte_time=gte,
                    lte_time=lte,
                    max_pages=1,
                )
                self._health.record_success("helius")
                parsed_swaps = [
                    ev
                    for tx in txs
                    if (ev := parse_helius_swap_event(tx, tracked_wallets=set(), strict_roster=False)) is not None
                ]
                helius_summary = {
                    "provider": "helius",
                    "pool_address": token_item.pair_address,
                    "fetched_at": _utc_now_iso(),
                    "freshness_status": "FRESH",
                    "window_seconds": 900,
                    "pages_scanned": pages,
                    "raw_tx_count": len(txs),
                    "parsed_swaps": len(parsed_swaps),
                    "buys": sum(1 for e in parsed_swaps if e["side"] == "BUY"),
                    "sells": sum(1 for e in parsed_swaps if e["side"] == "SELL"),
                }
            except Exception as exc:
                self._health.record_error("helius", detail=str(exc))
                helius_summary = {"error": "Helius on-chain swap lookup unavailable"}

        outcome_rows = await asyncio.to_thread(self._db.list_outcomes, mint=cleaned, limit=10)
        outcomes = [RecommendationOutcomeItem.model_validate(r) for r in outcome_rows]
        return TokenDetailResponse(
            token=token_item,
            recent_outcomes=outcomes,
            helius_recent_swaps=helius_summary,
            trading_authority=False,
        )

    async def get_ohlcv(
        self,
        http_client: httpx.AsyncClient,
        *,
        mint: str,
        timeframe: str = "5m",
        pair_address: Optional[str] = None,
        force_refresh: bool = False,
        incremental: bool = False,
    ) -> OhlcvResponse:
        """Fetch validated OHLCV candles with single-flight deduplication and non-blocking rate-limit fallback."""
        tf = timeframe.strip()
        if tf not in ("1m", "5m", "15m"):
            return OhlcvResponse(
                mint=mint,
                pair_address=(pair_address or "").strip(),
                timeframe=tf or "unknown",
                provider="birdeye",
                source="unavailable",
                stale=True,
                error="unsupported_timeframe",
                candles=[],
            )
        resolved_pair = (pair_address or "").strip()
        if not resolved_pair:
            obs = await asyncio.to_thread(self._db.get_token_observation, mint)
            if obs:
                resolved_pair = str(obs.get("pair_address") or "").strip()

        if not is_valid_pool_address(resolved_pair, mint):
            return OhlcvResponse(
                mint=mint,
                pair_address=resolved_pair,
                timeframe=tf,
                provider="none",
                source="unavailable",
                stale=True,
                error="Valid Solana pool address is required for OHLCV.",
                candles=[],
            )

        inflight_key = f"{mint}:{resolved_pair}:{tf}:inc={int(incremental)}:f={int(force_refresh)}"
        existing_task = self._ohlcv_inflight.get(inflight_key)
        if existing_task is not None and not existing_task.done():
            return await asyncio.shield(existing_task)

        task = asyncio.create_task(
            self._fetch_ohlcv_uncached(
                http_client,
                mint=mint,
                resolved_pair=resolved_pair,
                tf=tf,
                force_refresh=force_refresh,
                incremental=incremental,
            )
        )
        self._ohlcv_inflight[inflight_key] = task
        try:
            return await asyncio.shield(task)
        finally:
            if self._ohlcv_inflight.get(inflight_key) is task:
                self._ohlcv_inflight.pop(inflight_key, None)

    async def _fetch_ohlcv_uncached(
        self,
        http_client: httpx.AsyncClient,
        *,
        mint: str,
        resolved_pair: str,
        tf: str,
        force_refresh: bool = False,
        incremental: bool = False,
    ) -> OhlcvResponse:
        now_ts = time.time()
        agg = {"1m": 1, "5m": 5, "15m": 15}[tf]
        bar_seconds = agg * 60
        expected_candles = 60

        # Birdeye OHLCV v3 (primary & sole OHLCV provider)
        if not self._birdeye.is_configured:
            return OhlcvResponse(
                mint=mint,
                pair_address=resolved_pair,
                timeframe=tf,
                provider="birdeye",
                source="unavailable",
                stale=True,
                expected_candles=expected_candles,
                returned_candles=0,
                error="provider_unavailable",
                candles=[],
            )

        be_res = await self._birdeye.fetch_ohlcv_v3(
            http_client,
            resolved_pair,
            is_pair=True,
            interval=tf,
            limit=expected_candles,
            force_refresh=force_refresh,
            incremental=incremental,
            priority="interactive",
        )
        if be_res.candles:
            if be_res.source == "birdeye_200":
                self._health.record_success("birdeye")
            elif be_res.error == "rate_limited" or self._birdeye.is_backoff_active():
                self._health.record_rate_limit("birdeye", detail="Birdeye OHLCV rate limited")

            visual = prepare_visual_candles(
                be_res.candles, bar_seconds=bar_seconds, now_ts=now_ts
            )
            eligible, prov_reason = evaluate_ohlcv_provenance(
                be_res,
                max_cache_age_seconds=self._config.OHLCV_CACHE_SECONDS,
                now_ts=now_ts,
            )
            age = round(max(0.0, now_ts - be_res.last_ok_at), 1) if be_res.last_ok_at else None
            fetched_iso = (
                datetime.fromtimestamp(be_res.last_ok_at, tz=timezone.utc).isoformat()
                if be_res.last_ok_at is not None
                else None
            )
            latest_ts = int(visual[-1].timestamp) if visual else None
            has_forming = any(c.state == "FORMING" for c in visual)
            err_msg = be_res.error or (None if eligible else prov_reason)
            if not visual and not err_msg:
                err_msg = "insufficient_candle_coverage"
            return OhlcvResponse(
                mint=mint,
                pair_address=resolved_pair,
                timeframe=tf,
                provider="birdeye",
                source=be_res.source,
                stale=(not eligible) or (len(visual) == 0),
                data_age_seconds=age,
                fetched_at=fetched_iso,
                latest_candle_at=latest_ts,
                has_forming_candle=has_forming,
                expected_candles=expected_candles,
                returned_candles=len(visual),
                error=err_msg,
                candles=[
                    OhlcvCandle(
                        timestamp=c.timestamp,
                        open=c.open,
                        high=c.high,
                        low=c.low,
                        close=c.close,
                        volume=c.volume,
                        state=c.state,
                    )
                    for c in visual
                ],
            )

        if be_res.error == "rate_limited" or self._birdeye.is_backoff_active():
            self._health.record_rate_limit("birdeye", detail="Birdeye OHLCV rate limited")
        elif be_res.error and be_res.error not in ("insufficient_candle_coverage", "cu_budget_exhausted", "unsupported_timeframe"):
            self._health.record_error("birdeye", detail=be_res.error, status_code=be_res.last_status or None)

        age = round(max(0.0, now_ts - be_res.last_ok_at), 1) if be_res.last_ok_at else None
        return OhlcvResponse(
            mint=mint,
            pair_address=resolved_pair,
            timeframe=tf,
            provider="birdeye",
            source=be_res.source,
            stale=True,
            data_age_seconds=age,
            expected_candles=expected_candles,
            returned_candles=0,
            error=be_res.error or "provider_unavailable",
            candles=[],
        )

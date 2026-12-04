"""Isolated DuckDB connection and Step 2 discovery/watchlist/outcome schema manager.

Uses a dedicated database path (default: data/chibi_terminal.duckdb) and strictly
rejects legacy autonomous trading database paths (e.g. chibi_agent.duckdb).
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import duckdb

from chibi.config import validate_isolated_db_path
from chibi.storage.memory_guard import configure_duckdb_connection

logger = logging.getLogger("chibi.storage.database")

SCHEMA_VERSION = 2
MAX_OBSERVATION_ROWS = 500
MAX_RECOMMENDATION_ROWS = 1000
MAX_OUTCOME_ROWS = 1000


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _loads_json(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


class TerminalDatabase:
    """Thread-safe DuckDB wrapper with bounded memory/thread configuration and retention."""

    def __init__(
        self,
        db_path: str | Path = "data/chibi_terminal.duckdb",
        *,
        memory_limit: str = "256MB",
        threads: int = 2,
    ) -> None:
        self._raw_path = validate_isolated_db_path(str(db_path))
        self._memory_limit = memory_limit
        self._threads = int(threads)
        self._lock = threading.RLock()
        self._closed = False

        if self._raw_path != ":memory:":
            path = Path(self._raw_path)
            path.parent.mkdir(parents=True, exist_ok=True)

        self._conn = duckdb.connect(self._raw_path)
        configure_duckdb_connection(
            self._conn,
            memory_limit=self._memory_limit,
            threads=self._threads,
        )
        self._init_schema()

    @property
    def db_path(self) -> str:
        return self._raw_path

    @property
    def memory_limit(self) -> str:
        return self._memory_limit

    @property
    def threads(self) -> int:
        return self._threads

    def _init_schema(self) -> None:
        """Create foundation + Step 2 discovery/recommendation/watchlist/outcome tables."""
        now_iso = _utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    description VARCHAR NOT NULL,
                    applied_at VARCHAR NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS terminal_metadata (
                    key VARCHAR PRIMARY KEY,
                    value VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS token_observations (
                    mint VARCHAR PRIMARY KEY,
                    symbol VARCHAR NOT NULL,
                    name VARCHAR NOT NULL DEFAULT '',
                    image_url VARCHAR,
                    pair_address VARCHAR NOT NULL DEFAULT '',
                    dex_id VARCHAR NOT NULL DEFAULT '',
                    pool_identity_status VARCHAR NOT NULL DEFAULT 'UNKNOWN',
                    price_usd DOUBLE NOT NULL DEFAULT 0.0,
                    price_native DOUBLE,
                    market_cap_usd DOUBLE NOT NULL DEFAULT 0.0,
                    liquidity_usd DOUBLE NOT NULL DEFAULT 0.0,
                    volume_5m_usd DOUBLE NOT NULL DEFAULT 0.0,
                    volume_1h_usd DOUBLE NOT NULL DEFAULT 0.0,
                    volume_24h_usd DOUBLE NOT NULL DEFAULT 0.0,
                    buys_5m INTEGER NOT NULL DEFAULT 0,
                    sells_5m INTEGER NOT NULL DEFAULT 0,
                    buys_1h INTEGER NOT NULL DEFAULT 0,
                    sells_1h INTEGER NOT NULL DEFAULT 0,
                    price_change_5m_pct DOUBLE NOT NULL DEFAULT 0.0,
                    price_change_1h_pct DOUBLE NOT NULL DEFAULT 0.0,
                    price_change_24h_pct DOUBLE NOT NULL DEFAULT 0.0,
                    pair_age_seconds DOUBLE,
                    pair_created_at VARCHAR,
                    token_age_seconds DOUBLE,
                    boost_amount DOUBLE NOT NULL DEFAULT 0.0,
                    discovery_source VARCHAR NOT NULL DEFAULT 'DEXSCREENER',
                    discovery_sources_json VARCHAR NOT NULL DEFAULT '[]',
                    is_new_discovery BOOLEAN NOT NULL DEFAULT FALSE,
                    market_state VARCHAR NOT NULL DEFAULT 'INSUFFICIENT_EVIDENCE',
                    rank_score DOUBLE NOT NULL DEFAULT 0.0,
                    score_breakdown_json VARCHAR NOT NULL DEFAULT '{}',
                    rationale_json VARCHAR NOT NULL DEFAULT '[]',
                    evidence_json VARCHAR NOT NULL DEFAULT '{}',
                    risk_warnings_json VARCHAR NOT NULL DEFAULT '[]',
                    missing_data_json VARCHAR NOT NULL DEFAULT '[]',
                    safety_status VARCHAR NOT NULL DEFAULT 'UNKNOWN',
                    safety_json VARCHAR,
                    observed_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS recommendations (
                    id VARCHAR PRIMARY KEY,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR NOT NULL,
                    name VARCHAR NOT NULL DEFAULT '',
                    pair_address VARCHAR NOT NULL DEFAULT '',
                    discovery_source VARCHAR NOT NULL DEFAULT 'DEXSCREENER',
                    rank_score DOUBLE NOT NULL DEFAULT 0.0,
                    market_state VARCHAR NOT NULL DEFAULT 'INSUFFICIENT_EVIDENCE',
                    price_usd DOUBLE NOT NULL DEFAULT 0.0,
                    market_cap_usd DOUBLE NOT NULL DEFAULT 0.0,
                    liquidity_usd DOUBLE NOT NULL DEFAULT 0.0,
                    volume_1h_usd DOUBLE NOT NULL DEFAULT 0.0,
                    rationale_json VARCHAR NOT NULL DEFAULT '[]',
                    evidence_json VARCHAR NOT NULL DEFAULT '{}',
                    risk_warnings_json VARCHAR NOT NULL DEFAULT '[]',
                    missing_data_json VARCHAR NOT NULL DEFAULT '[]',
                    safety_status VARCHAR NOT NULL DEFAULT 'UNKNOWN',
                    recommended_at VARCHAR NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS watchlist (
                    mint VARCHAR PRIMARY KEY,
                    symbol VARCHAR NOT NULL DEFAULT '',
                    name VARCHAR NOT NULL DEFAULT '',
                    pair_address VARCHAR NOT NULL DEFAULT '',
                    notes VARCHAR NOT NULL DEFAULT '',
                    added_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS recommendation_outcomes (
                    id VARCHAR PRIMARY KEY,
                    recommendation_id VARCHAR NOT NULL,
                    mint VARCHAR NOT NULL,
                    symbol VARCHAR NOT NULL DEFAULT '',
                    pair_address VARCHAR NOT NULL DEFAULT '',
                    rank_score DOUBLE,
                    market_state VARCHAR,
                    baseline_price_usd DOUBLE,
                    baseline_mc_usd DOUBLE,
                    baseline_liq_usd DOUBLE,
                    recommended_at VARCHAR NOT NULL,
                    price_1m_usd DOUBLE,
                    return_1m_pct DOUBLE,
                    status_1m VARCHAR NOT NULL DEFAULT 'PENDING',
                    price_5m_usd DOUBLE,
                    return_5m_pct DOUBLE,
                    status_5m VARCHAR NOT NULL DEFAULT 'PENDING',
                    price_15m_usd DOUBLE,
                    return_15m_pct DOUBLE,
                    status_15m VARCHAR NOT NULL DEFAULT 'PENDING',
                    price_30m_usd DOUBLE,
                    return_30m_pct DOUBLE,
                    status_30m VARCHAR NOT NULL DEFAULT 'PENDING',
                    mfe_pct DOUBLE,
                    mae_pct DOUBLE,
                    finalized BOOLEAN NOT NULL DEFAULT FALSE,
                    last_checked_at VARCHAR
                )
                """
            )

            for ver, desc in (
                (1, "Step 1 clean terminal foundation"),
                (2, "Step 2 discovery observations, recommendations, watchlist, and outcome tracking"),
            ):
                existing = self._conn.execute(
                    "SELECT version FROM schema_migrations WHERE version = ?",
                    [ver],
                ).fetchone()
                if not existing:
                    self._conn.execute(
                        "INSERT INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                        [ver, desc, now_iso],
                    )

            self._conn.execute(
                """
                INSERT INTO terminal_metadata (key, value, updated_at)
                VALUES ('foundation_phase', 'step-2-discovery', ?)
                ON CONFLICT (key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                [now_iso],
            )

    def get_schema_version(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
            return int(row[0]) if row else 0

    def get_metadata(self, key: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM terminal_metadata WHERE key = ?",
                [key],
            ).fetchone()
            return str(row[0]) if row else None

    def set_metadata(self, key: str, value: str) -> None:
        now_iso = _utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO terminal_metadata (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT (key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                [key, value, now_iso],
            )

    # --- Token Observations ---

    def upsert_token_observation(self, obs: dict[str, Any]) -> None:
        now_iso = _utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO token_observations (
                    mint, symbol, name, image_url, pair_address, dex_id, pool_identity_status,
                    price_usd, price_native, market_cap_usd, liquidity_usd,
                    volume_5m_usd, volume_1h_usd, volume_24h_usd,
                    buys_5m, sells_5m, buys_1h, sells_1h,
                    price_change_5m_pct, price_change_1h_pct, price_change_24h_pct,
                    pair_age_seconds, pair_created_at, token_age_seconds, boost_amount,
                    discovery_source, discovery_sources_json, is_new_discovery,
                    market_state, rank_score, score_breakdown_json, rationale_json,
                    evidence_json, risk_warnings_json, missing_data_json,
                    safety_status, safety_json, observed_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?
                )
                ON CONFLICT (mint) DO UPDATE SET
                    symbol = excluded.symbol,
                    name = excluded.name,
                    image_url = COALESCE(excluded.image_url, token_observations.image_url),
                    pair_address = excluded.pair_address,
                    dex_id = excluded.dex_id,
                    pool_identity_status = excluded.pool_identity_status,
                    price_usd = excluded.price_usd,
                    price_native = excluded.price_native,
                    market_cap_usd = excluded.market_cap_usd,
                    liquidity_usd = excluded.liquidity_usd,
                    volume_5m_usd = excluded.volume_5m_usd,
                    volume_1h_usd = excluded.volume_1h_usd,
                    volume_24h_usd = excluded.volume_24h_usd,
                    buys_5m = excluded.buys_5m,
                    sells_5m = excluded.sells_5m,
                    buys_1h = excluded.buys_1h,
                    sells_1h = excluded.sells_1h,
                    price_change_5m_pct = excluded.price_change_5m_pct,
                    price_change_1h_pct = excluded.price_change_1h_pct,
                    price_change_24h_pct = excluded.price_change_24h_pct,
                    pair_age_seconds = COALESCE(excluded.pair_age_seconds, token_observations.pair_age_seconds),
                    pair_created_at = COALESCE(excluded.pair_created_at, token_observations.pair_created_at),
                    token_age_seconds = COALESCE(excluded.token_age_seconds, token_observations.token_age_seconds),
                    boost_amount = excluded.boost_amount,
                    discovery_source = excluded.discovery_source,
                    discovery_sources_json = excluded.discovery_sources_json,
                    is_new_discovery = excluded.is_new_discovery,
                    market_state = excluded.market_state,
                    rank_score = excluded.rank_score,
                    score_breakdown_json = excluded.score_breakdown_json,
                    rationale_json = excluded.rationale_json,
                    evidence_json = excluded.evidence_json,
                    risk_warnings_json = excluded.risk_warnings_json,
                    missing_data_json = excluded.missing_data_json,
                    safety_status = excluded.safety_status,
                    safety_json = COALESCE(excluded.safety_json, token_observations.safety_json),
                    observed_at = excluded.observed_at,
                    updated_at = excluded.updated_at
                """,
                [
                    obs["mint"],
                    obs.get("symbol", "UNKNOWN"),
                    obs.get("name", ""),
                    obs.get("image_url"),
                    obs.get("pair_address", ""),
                    obs.get("dex_id", ""),
                    obs.get("pool_identity_status", "UNKNOWN"),
                    float(obs.get("price_usd") or 0.0),
                    obs.get("price_native"),
                    float(obs.get("market_cap_usd") or 0.0),
                    float(obs.get("liquidity_usd") or 0.0),
                    float(obs.get("volume_5m_usd") or 0.0),
                    float(obs.get("volume_1h_usd") or 0.0),
                    float(obs.get("volume_24h_usd") or 0.0),
                    int(obs.get("buys_5m") or 0),
                    int(obs.get("sells_5m") or 0),
                    int(obs.get("buys_1h") or 0),
                    int(obs.get("sells_1h") or 0),
                    float(obs.get("price_change_5m_pct") or 0.0),
                    float(obs.get("price_change_1h_pct") or 0.0),
                    float(obs.get("price_change_24h_pct") or 0.0),
                    obs.get("pair_age_seconds"),
                    obs.get("pair_created_at"),
                    obs.get("token_age_seconds"),
                    float(obs.get("boost_amount") or 0.0),
                    obs.get("discovery_source", "DEXSCREENER"),
                    json.dumps(obs.get("discovery_sources") or []),
                    bool(obs.get("is_new_discovery", False)),
                    obs.get("market_state", "INSUFFICIENT_EVIDENCE"),
                    float(obs.get("rank_score") or 0.0),
                    json.dumps(obs.get("score_breakdown") or {}),
                    json.dumps(obs.get("rationale") or []),
                    json.dumps(obs.get("evidence") or {}),
                    json.dumps(obs.get("risk_warnings") or []),
                    json.dumps(obs.get("missing_data") or []),
                    obs.get("safety_status", "UNKNOWN"),
                    json.dumps(obs["safety"]) if obs.get("safety") is not None else None,
                    obs.get("observed_at") or now_iso,
                    now_iso,
                ],
            )

    def _row_to_observation(self, cols: list[str], row: tuple[Any, ...]) -> dict[str, Any]:
        raw = dict(zip(cols, row))
        raw["discovery_sources"] = _loads_json(raw.pop("discovery_sources_json", None), [])
        raw["score_breakdown"] = _loads_json(raw.pop("score_breakdown_json", None), {})
        raw["rationale"] = _loads_json(raw.pop("rationale_json", None), [])
        raw["evidence"] = _loads_json(raw.pop("evidence_json", None), {})
        raw["risk_warnings"] = _loads_json(raw.pop("risk_warnings_json", None), [])
        raw["missing_data"] = _loads_json(raw.pop("missing_data_json", None), [])
        raw["safety"] = _loads_json(raw.pop("safety_json", None), None)
        return raw

    def list_token_observations(self, *, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM token_observations ORDER BY rank_score DESC, updated_at DESC LIMIT ?",
                [int(limit)],
            )
            cols = [d[0] for d in cur.description]
            return [self._row_to_observation(cols, r) for r in cur.fetchall()]

    def get_token_observation(self, mint: str) -> Optional[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute("SELECT * FROM token_observations WHERE mint = ?", [mint])
            row = cur.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cur.description]
            return self._row_to_observation(cols, row)

    def search_token_observations(self, query: str, *, limit: int = 25) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            return []
        like = f"%{q.lower()}%"
        with self._lock:
            cur = self._conn.execute(
                """
                SELECT * FROM token_observations
                WHERE LOWER(mint) = LOWER(?)
                   OR LOWER(symbol) LIKE ?
                   OR LOWER(name) LIKE ?
                ORDER BY
                    CASE WHEN LOWER(mint) = LOWER(?) THEN 0
                         WHEN LOWER(symbol) = LOWER(?) THEN 1
                         ELSE 2 END,
                    rank_score DESC
                LIMIT ?
                """,
                [q, like, like, q, q, int(limit)],
            )
            cols = [d[0] for d in cur.description]
            return [self._row_to_observation(cols, r) for r in cur.fetchall()]

    # --- Persisted Recommendations ---

    def insert_recommendation(self, rec: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO recommendations (
                    id, mint, symbol, name, pair_address, discovery_source,
                    rank_score, market_state, price_usd, market_cap_usd, liquidity_usd, volume_1h_usd,
                    rationale_json, evidence_json, risk_warnings_json, missing_data_json,
                    safety_status, recommended_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (id) DO NOTHING
                """,
                [
                    rec["id"],
                    rec["mint"],
                    rec.get("symbol", "UNKNOWN"),
                    rec.get("name", ""),
                    rec.get("pair_address", ""),
                    rec.get("discovery_source", "DEXSCREENER"),
                    float(rec.get("rank_score") or 0.0),
                    rec.get("market_state", "INSUFFICIENT_EVIDENCE"),
                    float(rec.get("price_usd") or 0.0),
                    float(rec.get("market_cap_usd") or 0.0),
                    float(rec.get("liquidity_usd") or 0.0),
                    float(rec.get("volume_1h_usd") or 0.0),
                    json.dumps(rec.get("rationale") or []),
                    json.dumps(rec.get("evidence") or {}),
                    json.dumps(rec.get("risk_warnings") or []),
                    json.dumps(rec.get("missing_data") or []),
                    rec.get("safety_status", "UNKNOWN"),
                    rec.get("recommended_at") or _utc_now_iso(),
                ],
            )

    def list_recommendations(self, *, mint: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if mint:
                cur = self._conn.execute(
                    "SELECT * FROM recommendations WHERE mint = ? ORDER BY recommended_at DESC LIMIT ?",
                    [mint, int(limit)],
                )
            else:
                cur = self._conn.execute(
                    "SELECT * FROM recommendations ORDER BY recommended_at DESC LIMIT ?",
                    [int(limit)],
                )
            cols = [d[0] for d in cur.description]
            out: list[dict[str, Any]] = []
            for r in cur.fetchall():
                d = dict(zip(cols, r))
                d["rationale"] = _loads_json(d.pop("rationale_json", None), [])
                d["evidence"] = _loads_json(d.pop("evidence_json", None), {})
                d["risk_warnings"] = _loads_json(d.pop("risk_warnings_json", None), [])
                d["missing_data"] = _loads_json(d.pop("missing_data_json", None), [])
                out.append(d)
            return out

    # --- Persistent Watchlist ---

    def upsert_watchlist_item(
        self,
        *,
        mint: str,
        symbol: str = "",
        name: str = "",
        pair_address: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        now_iso = _utc_now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT added_at FROM watchlist WHERE mint = ?",
                [mint],
            ).fetchone()
            added_at = str(existing[0]) if existing else now_iso
            self._conn.execute(
                """
                INSERT INTO watchlist (mint, symbol, name, pair_address, notes, added_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (mint) DO UPDATE SET
                    symbol = CASE WHEN excluded.symbol <> '' THEN excluded.symbol ELSE watchlist.symbol END,
                    name = CASE WHEN excluded.name <> '' THEN excluded.name ELSE watchlist.name END,
                    pair_address = CASE WHEN excluded.pair_address <> '' THEN excluded.pair_address ELSE watchlist.pair_address END,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                [mint, symbol, name, pair_address, notes, added_at, now_iso],
            )
            cur = self._conn.execute("SELECT * FROM watchlist WHERE mint = ?", [mint])
            cols = [d[0] for d in cur.description]
            return dict(zip(cols, cur.fetchone()))

    def remove_watchlist_item(self, mint: str) -> bool:
        with self._lock:
            existing = self._conn.execute("SELECT 1 FROM watchlist WHERE mint = ?", [mint]).fetchone()
            if not existing:
                return False
            self._conn.execute("DELETE FROM watchlist WHERE mint = ?", [mint])
            return True

    def list_watchlist(self) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute("SELECT * FROM watchlist ORDER BY added_at DESC")
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def get_watchlist_mints(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT mint FROM watchlist").fetchall()
            return {str(r[0]) for r in rows}

    # --- Recommendation Forward Outcomes (+1m, +5m, +15m, +30m) ---

    def upsert_outcome(self, rec: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO recommendation_outcomes (
                    id, recommendation_id, mint, symbol, pair_address,
                    rank_score, market_state,
                    baseline_price_usd, baseline_mc_usd, baseline_liq_usd, recommended_at,
                    price_1m_usd, return_1m_pct, status_1m,
                    price_5m_usd, return_5m_pct, status_5m,
                    price_15m_usd, return_15m_pct, status_15m,
                    price_30m_usd, return_30m_pct, status_30m,
                    mfe_pct, mae_pct, finalized, last_checked_at
                ) VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?
                )
                ON CONFLICT (id) DO UPDATE SET
                    price_1m_usd = excluded.price_1m_usd,
                    return_1m_pct = excluded.return_1m_pct,
                    status_1m = excluded.status_1m,
                    price_5m_usd = excluded.price_5m_usd,
                    return_5m_pct = excluded.return_5m_pct,
                    status_5m = excluded.status_5m,
                    price_15m_usd = excluded.price_15m_usd,
                    return_15m_pct = excluded.return_15m_pct,
                    status_15m = excluded.status_15m,
                    price_30m_usd = excluded.price_30m_usd,
                    return_30m_pct = excluded.return_30m_pct,
                    status_30m = excluded.status_30m,
                    mfe_pct = excluded.mfe_pct,
                    mae_pct = excluded.mae_pct,
                    finalized = excluded.finalized,
                    last_checked_at = excluded.last_checked_at
                """,
                [
                    rec["id"],
                    rec["recommendation_id"],
                    rec["mint"],
                    rec.get("symbol", ""),
                    rec.get("pair_address", ""),
                    rec.get("rank_score"),
                    rec.get("market_state"),
                    rec.get("baseline_price_usd"),
                    rec.get("baseline_mc_usd"),
                    rec.get("baseline_liq_usd"),
                    rec["recommended_at"],
                    rec.get("price_1m_usd"),
                    rec.get("return_1m_pct"),
                    rec.get("status_1m", "PENDING"),
                    rec.get("price_5m_usd"),
                    rec.get("return_5m_pct"),
                    rec.get("status_5m", "PENDING"),
                    rec.get("price_15m_usd"),
                    rec.get("return_15m_pct"),
                    rec.get("status_15m", "PENDING"),
                    rec.get("price_30m_usd"),
                    rec.get("return_30m_pct"),
                    rec.get("status_30m", "PENDING"),
                    rec.get("mfe_pct"),
                    rec.get("mae_pct"),
                    bool(rec.get("finalized", False)),
                    rec.get("last_checked_at"),
                ],
            )

    def list_outcomes(self, *, mint: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if mint:
                cur = self._conn.execute(
                    "SELECT * FROM recommendation_outcomes WHERE mint = ? ORDER BY recommended_at DESC LIMIT ?",
                    [mint, int(limit)],
                )
            else:
                cur = self._conn.execute(
                    "SELECT * FROM recommendation_outcomes ORDER BY recommended_at DESC LIMIT ?",
                    [int(limit)],
                )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def list_pending_outcomes(self, *, limit: int = 120) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM recommendation_outcomes WHERE finalized = FALSE ORDER BY recommended_at DESC LIMIT ?",
                [int(limit)],
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def prune_bounded_tables(self) -> dict[str, int]:
        """Keep DuckDB footprint bounded by retaining newest rows within configured caps."""
        with self._lock:
            self._conn.execute(
                f"""
                DELETE FROM token_observations
                WHERE mint NOT IN (SELECT mint FROM watchlist)
                  AND mint NOT IN (
                      SELECT mint FROM token_observations
                      ORDER BY updated_at DESC
                      LIMIT {MAX_OBSERVATION_ROWS}
                  )
                """
            )
            self._conn.execute(
                f"""
                DELETE FROM recommendations
                WHERE id NOT IN (
                    SELECT id FROM recommendations
                    ORDER BY recommended_at DESC
                    LIMIT {MAX_RECOMMENDATION_ROWS}
                )
                """
            )
            self._conn.execute(
                f"""
                DELETE FROM recommendation_outcomes
                WHERE finalized = TRUE
                  AND id NOT IN (
                    SELECT id FROM recommendation_outcomes
                    ORDER BY recommended_at DESC
                    LIMIT {MAX_OUTCOME_ROWS}
                )
                """
            )
            obs_cnt = int(self._conn.execute("SELECT COUNT(*) FROM token_observations").fetchone()[0])
            rec_cnt = int(self._conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0])
            out_cnt = int(self._conn.execute("SELECT COUNT(*) FROM recommendation_outcomes").fetchone()[0])
        return {"observations": obs_cnt, "recommendations": rec_cnt, "outcomes": out_cnt}

    def health_check(self) -> dict[str, Any]:
        """Verify DuckDB connectivity and schema readiness."""
        if self._closed:
            return {
                "status": "error",
                "path": self._raw_path,
                "schema_version": 0,
                "memory_limit": self._memory_limit,
                "threads": self._threads,
                "detail": "Database connection is closed",
            }
        try:
            with self._lock:
                probe = self._conn.execute("SELECT 1").fetchone()
                version = self.get_schema_version()
            if not probe or int(probe[0]) != 1:
                raise RuntimeError("Unexpected probe result")
            return {
                "status": "ok",
                "path": self._raw_path,
                "schema_version": version,
                "memory_limit": self._memory_limit,
                "threads": self._threads,
                "detail": None,
            }
        except Exception as exc:
            logger.warning("DuckDB health check failed: %s", exc)
            return {
                "status": "error",
                "path": self._raw_path,
                "schema_version": 0,
                "memory_limit": self._memory_limit,
                "threads": self._threads,
                "detail": str(exc),
            }

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True

# CHIBI — Manual Solana Paper-Trading Terminal

A mobile-first Solana token discovery and manual paper-trading terminal with transparent market intelligence, real-time quote-backed paper execution, and user-configured position protection.

> **Mode:** Paper Trading Only (`PAPER`).
> CHIBI does not store wallet private keys, sign transactions, submit live on-chain swaps, or run autonomous entry strategies. Every buy and sell requires explicit user review and confirmation (or an active, user-configured position protection rule on an existing open paper position).

## Key Features

- **Discover**: Automated multi-source Solana token discovery (Jupiter, Birdeye, DexScreener, GeckoTerminal, Helius, RugCheck) with deterministic opportunity ranking across `Recommended`, `Trending`, and `New` feeds plus instant search by symbol, name, or mint address.
- **Token Detail & Charts**: Copyable contract address, compact market metrics (price, market cap, liquidity, 24h volume, age), interactive candlestick chart (`1m`, `5m`, `15m`) with hover OHLC crosshair and honest provenance (`LIVE` / `STALE` / `UNAVAILABLE`), expandable Discovery Evidence, and Risk Assessment.
- **Manual Paper Trading**: Live Jupiter quote preview with expiration countdown, automatic quote invalidation on input changes, configurable SOL presets, partial (`25%` / `50%` / `75%` / `100%`) or exact-quantity sells, atomic DuckDB settlement, and explicit estimated simulated fee labeling.
- **User-Configured Position Protection**: Optional per-position Stop Loss, Take Profit ladder, Break-Even stop, Trailing Stop Loss, and Trailing Take Profit with explicit exit slippage/price-impact limits, versioned configs, and verified freshness/provenance checks.
- **Portfolio & Ledger**: Paper SOL balance, total valuation (distinguishing partial/unknown pricing from zero), unrealized and realized net PnL (reconciling 1:1 with balance changes on closed portfolios), open holdings with quick sell/protection controls, and complete trade history.
- **Watchlist & Settings**: Persistent token watchlist, Operator Session unlock/lock (`HttpOnly; SameSite=Strict` cookie), customizable paper trading preferences, reusable protection presets, non-executing price alerts, provider health & Birdeye Lite 2.5M CU budget tracking, and recommendation outcome telemetry.

## Architecture Overview

- **Backend (`backend/`)**: FastAPI service (`chibi-terminal`) with isolated DuckDB persistence (`backend/data/chibi_terminal.duckdb`), transactional trade settlement, service API key + operator session authentication, bounded memory/thread guards, and read-only / quote-only Solana provider clients.
- **Frontend (`dashboard/`)**: Next.js 15 App Router mobile-first web terminal with a server-side proxy (`dashboard/src/lib/backend-proxy.ts`) that keeps backend API keys off the browser and forwards authenticated operator sessions via `HttpOnly` cookies.

## Local Setup & Startup (Ubuntu)

### 1. Backend Setup

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Edit `backend/.env` to configure your provider keys (e.g., `BIRDEYE_API_KEY`, `JUPITER_API_KEY`, `HELIUS_API_KEY`) and set a strong `TERMINAL_OPERATOR_TOKEN` (and optional `TERMINAL_API_KEY`).

### 2. Frontend Setup

```bash
cd dashboard
npm install
cp .env.example .env.local
```

In `dashboard/.env.local`, set `BACKEND_API_URL=http://127.0.0.1:8002`, and match `BACKEND_API_KEY` and `TERMINAL_OPERATOR_TOKEN` to `backend/.env`.

### 3. Run Locally

Start both backend (`http://127.0.0.1:8002`) and frontend (`http://localhost:3000`):

```bash
./scripts/dev.sh
```

Or run each service in its own terminal:

```bash
# Terminal 1 — Backend
cd backend
.venv/bin/python -m chibi.main

# Terminal 2 — Frontend (development)
cd dashboard
npm run dev

# Or Frontend (production build)
cd dashboard
npm run build && npm run start
```

Open `http://localhost:3000` in your browser, navigate to **Settings** (or click the **Unlock** badge in the top bar), and enter your `TERMINAL_OPERATOR_TOKEN` to unlock paper trading and protection controls.

## Verification Commands

```bash
# Backend unit, regression, and transaction rollback tests
cd backend && .venv/bin/pytest -q

# Frontend typecheck, unit tests, and production build
cd dashboard && npm run typecheck && npm test && npm run build
```

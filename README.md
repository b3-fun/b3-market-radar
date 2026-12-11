# b3-market-radar

<a href="https://b3iq.org/deploy?repo=https://github.com/b3-fun/b3-market-radar">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/deploy-on-b3iq-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./assets/deploy-on-b3iq-light.svg" />
    <img alt="Deploy on B3IQ" src="./assets/deploy-on-b3iq-dark.svg" height="36" />
  </picture>
</a>

![market-radar B3IQ Architecture](./assets/architecture.svg)

A keyless quantitative market terminal for B3IQ. It scans cross-venue prediction market spreads across Polymarket and Kalshi, compares Hyperliquid perpetual funding against Binance, Bybit, and Morpho USDC lending vaults, tracks DEX Screener pools and ECB FX rates, and verifies math in an isolated `code-interpreter` sandbox before writing a market brief.

Zero third-party API keys. Zero vault connections. Every data source runs through B3IQ's built-in keyless Action Packs while the web service stays locked down to `egress: deny`.

## Deploy in one command

```bash
npx b3iq deploy https://github.com/b3-fun/b3-market-radar
```

Or click **Deploy on B3IQ** above. B3IQ provisions the `radar` web service, mounts a persistent 1 GiB SQLite volume at `/data`, registers the hourly `market-pulse` routine, and attaches the `quant` `code-interpreter` sandbox shape with a `$25` spend cap on the public port.

## What runs on B3IQ

| Capability | B3IQ primitive | External keys |
| --- | --- | --- |
| Prediction market feeds & search | `io.b3os/polymarket`, `io.b3os/kalshi` | None |
| Perps funding & mid prices | `io.b3os/hyperliquid` | None |
| DeFi lending benchmark yields | `io.b3os/morpho` (Ethereum USDC vaults) | None |
| On-chain DEX pairs & boosted tokens | `io.b3os/dexscreener` | None |
| ECB foreign exchange reference rates | `io.b3os/frankfurter` | None |
| Isolated Python math & SVG charts | `sandbox/quant` (`code-interpreter`, `egress: deny`) | None |
| Institutional brief synthesis | `model/b3os/default` (`/v1/infer/chat/completions`) | None (in-sandbox grant) |
| Scheduled snapshot pulse | `routines/market-pulse.yaml` (hourly UTC) | None |
| Historical drift storage | Volume `marketdata` mounted at `/data/market.db` (SQLite WAL) | None |

## Head and hands isolation

The FastAPI service (`radar`) is the head. It holds the B3IQ grant, calls the six keyless Action Packs over `http://127.0.0.1:7700`, and persists snapshots and briefs to `/data/market.db`.

When you run a Quant Copilot brief with sandbox verification enabled, `radar` spawns a fresh ephemeral `code-interpreter` sandbox (`egress: deny`, without vault secrets or a B3IQ API grant), writes `/workspace/market_data.json`, runs Python calculations (`run_code`) to compute annualized funding APRs, cross-venue fee-adjusted edges, half-Kelly sizing, and an inline SVG chart, then deletes the sandbox in a `finally` block. All SVG output passes an XML tag and attribute allowlist sanitizer on both server and client before rendering.

## Local development

Inside a B3IQ sandbox, `http://127.0.0.1:7700` authenticates automatically through the sandbox grant. To run locally against a remote B3IQ endpoint:

```bash
cp .env.example .env
# Edit B3IQ_API_URL and B3IQ_API_KEY in .env
uv run --with fastapi --with "uvicorn[standard]" --with httpx --with pydantic \
  uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

For an offline UI preview without a live B3IQ node, set `DEMO_MODE=1` explicitly:

```bash
DEMO_MODE=1 uv run --with fastapi --with "uvicorn[standard]" --with httpx --with pydantic \
  uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Production mode never falls back to fake data. When `DEMO_MODE` is unset or `0`, upstream failures return a structured `502` or `504` JSON payload naming the failing pack or endpoint.

## API reference

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/healthz` | Liveness check (`ok`, SQLite status, runtime mode, model ID) |
| `POST` | `/api/scan` | Fetches all 6 keyless packs in parallel, aligns Polymarket vs Kalshi titles, computes carry vs Morpho USDC, persists snapshot to SQLite |
| `POST` | `/api/search` | Live cross-venue search across Polymarket, Kalshi, and DEX Screener |
| `POST` | `/api/routine/pulse` | Triggers `routines/market-pulse.yaml` via `/v1/routines/market-pulse/runs` |
| `GET` | `/api/snapshots` | Lists stored snapshots with delta drift vs the prior scan and a time-series array |
| `GET` | `/api/snapshots/latest` | Returns the newest persisted snapshot and drift series |
| `GET` | `/api/snapshots/{id}` | Returns a specific historical snapshot |
| `POST` | `/api/briefs` | Starts a Head & Hands Quant Copilot run and returns its SSE stream URL |
| `GET` | `/api/briefs/{id}/stream` | Server-Sent Events stream (`status`, `pack_call`, `sandbox`, `chart`, `delta`, `brief`, `done`) |
| `GET` | `/api/briefs` | Lists saved briefs from SQLite |
| `GET` | `/api/briefs/{id}` | Returns a saved brief, event trace, Python script, stdout, and SVG chart |
| `POST` | `/api/eval` | Deterministic evaluation endpoint backing `evals/cases.jsonl` |

## Tests and evals

Run the unit and HTTP integration suite (uses an in-process mocked B3IQ HTTP transport):

```bash
uv run --with fastapi --with uvicorn --with httpx --with pytest pytest -v
```

`b3iq.yaml` declares the `quant-math` eval suite against `evals/cases.jsonl`, testing annualized funding math, cross-venue fee-adjusted divergence, fractional Kelly sizing, Hyperliquid-vs-Morpho carry spreads, and Polymarket/Kalshi title matching through `POST /api/eval`.

## License

Apache-2.0. See [LICENSE](LICENSE).

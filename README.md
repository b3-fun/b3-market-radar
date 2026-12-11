# Prediction & DeFi Market Radar

**Keyless cross-market intelligence desk on B3IQ.** Scans Polymarket, Kalshi, Hyperliquid, Morpho vaults, DexScreener liquidity, and ECB FX via 6 built-in Action Packs, runs Python quant calculations inside an isolated warm `code-interpreter` microVM (`egress: deny`), and persists snapshots to SQLite.

<p>
  <a href="https://b3iq.org/deploy?repo=https://github.com/b3-fun/b3-market-radar">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="./assets/deploy-on-b3iq-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="./assets/deploy-on-b3iq-light.svg">
      <img alt="Deploy on B3IQ" src="./assets/deploy-on-b3iq-dark.svg" height="38">
    </picture>
  </a>&nbsp;
  <a href="https://market-radar.b3iq.app">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="./assets/try-live-demo-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="./assets/try-live-demo-light.svg">
      <img alt="Try Live Demo" src="./assets/try-live-demo-dark.svg" height="38">
    </picture>
  </a>
</p>

> **Try it live:** [market-radar.b3iq.app](https://market-radar.b3iq.app) · **Browse all templates:** [b3iq.org/platform/templates](https://b3iq.org/platform/templates)

![Prediction & DeFi Market Radar live on B3IQ](./assets/preview.png)

### Live Walkthrough (Captured with B3IQ Render)

![Market Radar animated demo on market-radar.b3iq.app](./assets/demo.gif)

---

### Architecture

![Market Radar B3IQ Architecture](./assets/architecture.svg)

| B3IQ Primitive | Role in Market Radar | Keys Needed |
| :--- | :--- | :--- |
| **`polymarket` + `kalshi`** | Fetches live prediction markets and scores cross-venue probability spreads | None |
| **`hyperliquid` + `morpho` + `dexscreener`** | Pulls perp mids/funding, top Morpho USDC vault APYs, and boosted DEX liquidity | None |
| **`io.b3os/frankfurter`** | Live ECB reference FX rates for multi-currency display | None |
| **Warm `code-interpreter`** | Isolated Python microVM (`1024 MiB`, `egress: deny`) verifies Kelly sizing, carry & SVG charts | None |
| **Routine + SQLite Volume** | `market-pulse` routine + `1 GiB` `/data` SQLite history + `b3os/default` Quant Copilot | None |

---

## B3IQ vs. DIY Stack

![B3IQ vs. DIY Stack — Prediction & DeFi Market Radar](./assets/stack-comparison.svg)

| Stack | Vendors | External Keys | Solo (100/mo) | Team (1,000/mo · 4 devs) | Scale (10,000/mo · 5 devs) |
| :--- | :---: | :---: | ---: | ---: | ---: |
| **B3IQ Platform** (`512 MiB` service · `b3iq.yaml`) | **1** | **0** | `$6.18` | **`$11.69`** | **`$66.81`** |
| **Vercel** + Turso + Browserless + OpenRouter | 4 | 3 | `$0.14` | `$135.40` | `$168.00` |
| **Railway** + E2B + Browserless + OpenRouter | 4 | 3 | `$5.14` | `$196.59` | `$210.85` |

<sub>Right-sized 512 MiB B3IQ service; Qwen 3.5 9B FP8 token parity across stacks; Dec 2026 list prices. Solo reflects hobby free tiers. Full methodology, raw latency JSON, and reproducible harnesses in [b3-fun/b3-platform-benchmarks](https://github.com/b3-fun/b3-platform-benchmarks).</sub>

---

### Quickstart

```bash
# Deploy directly from GitHub on B3IQ (zero secrets required)
npx b3iq deploy https://github.com/b3-fun/b3-market-radar

# Or run locally with tests
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/pytest -q
DEMO_MODE=1 .venv/bin/uvicorn app.main:app --port 8000
```

<details>
<summary><strong>API, Packs & Evals</strong></summary>

- **6 keyless Action Packs:** `io.b3os/polymarket`, `io.b3os/kalshi`, `io.b3os/hyperliquid`, `io.b3os/morpho`, `io.b3os/dexscreener`, `io.b3os/frankfurter`.
- **Endpoints:** `GET /healthz`, `POST /api/scan`, `POST /api/search`, `POST /api/briefs`, `GET /api/briefs/:id/stream` (SSE), `POST /api/eval`.
- **CI Evals:** `b3iq.yaml` runs `evals/cases.jsonl` verifying divergence math, funding annualization, and Kelly sizing.

</details>

Apache-2.0 · Built with [B3IQ](https://b3iq.org)

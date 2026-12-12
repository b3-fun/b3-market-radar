<p align="center">
  <img src="./assets/hero-banner.png" alt="Market Radar on B3IQ" width="880" />
</p>

<p align="center">
  <a href="https://b3iq.org/deploy?repo=https://github.com/b3-fun/b3-market-radar">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="./assets/deploy-on-b3iq-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="./assets/deploy-on-b3iq-light.svg">
      <img alt="Deploy on B3IQ" src="./assets/deploy-on-b3iq-dark.svg" height="38">
    </picture>
  </a>&nbsp;&nbsp;
  <a href="https://market-radar.b3iq.app">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="./assets/try-live-demo-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="./assets/try-live-demo-light.svg">
      <img alt="Try Live Demo" src="./assets/try-live-demo-dark.svg" height="38">
    </picture>
  </a>
</p>

<p align="center">
  <a href="https://market-radar.b3iq.app"><b>Live App</b></a> &middot;
  <a href="#live-walkthrough">Demo</a> &middot;
  <a href="#architecture">Architecture</a> &middot;
  <a href="#b3iq-vs-diy-stack">B3IQ vs. DIY</a> &middot;
  <a href="#quickstart">Quickstart</a> &middot;
  <a href="https://b3iq.org/platform/templates">All Templates</a>
</p>

Scans Polymarket, Kalshi, Hyperliquid, Morpho vaults, DexScreener liquidity, and ECB FX through six keyless B3IQ Action Packs. An isolated Python microVM (`egress: deny`) checks Kelly sizing, carry, and probability spreads before writing snapshots to SQLite.

<p align="center">
  <img src="./assets/preview.png" alt="Market Radar live on B3IQ" width="880" />
</p>

## Live Walkthrough

<p align="center">
  <img src="./assets/demo.gif" alt="Market Radar animated walkthrough on market-radar.b3iq.app" width="880" />
</p>

<p align="center"><em>Scanning six live prediction and DeFi venues with sandboxed quant math on market-radar.b3iq.app.</em></p>

## Architecture

<p align="center">
  <img src="./assets/architecture.png" alt="Market Radar B3IQ architecture" width="880" />
</p>

<p align="center"><em>Six keyless market Action Packs feed an isolated Firecracker quant VM and 1 GiB SQLite snapshot log.</em></p>

## B3IQ vs. DIY Stack

<p align="center">
  <img src="./assets/stack-comparison.png" alt="B3IQ vs. DIY Stack — Market Radar" width="880" />
</p>

<p align="center"><em>Right-sized 512 MiB B3IQ service with Qwen 3.5 9B FP8 token parity (Dec 2026 list prices; solo hobby free tiers differ). Methodology and raw JSON in <a href="https://github.com/b3-fun/b3-platform-benchmarks">b3-fun/b3-platform-benchmarks</a>.</em></p>

<details>
<summary><strong>View full 3-tier cost breakdown (Solo / Team / Scale)</strong></summary>

<br/>

| Stack | Vendors | External Keys | Solo (100/mo) | Team (1,000/mo · 4 devs) | Scale (10,000/mo · 5 devs) |
| :--- | :---: | :---: | ---: | ---: | ---: |
| **B3IQ Platform** (`512 MiB` · `b3iq.yaml`) | **1** | **0** | `$6.18` | **`$11.69`** | `$66.81` |
| **Vercel + Turso + Browserless + OpenRouter** | 4 | 3 | `$0.14` | `$135.40` | `$168.00` |
| **Railway + E2B + Browserless + OpenRouter** | 4 | 3 | `$5.14` | `$196.59` | `$210.85` |

</details>

## Quickstart

```bash
# Deploy directly from GitHub on B3IQ (zero secrets required)
npx b3iq deploy https://github.com/b3-fun/b3-market-radar

# Local tests & offline demo
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/pytest -q
DEMO_MODE=1 .venv/bin/uvicorn app.main:app --port 8000
```

<details>
<summary><strong>Action Packs, API & CI evals</strong></summary>

<br/>

- **6 keyless Action Packs:** `io.b3os/polymarket`, `io.b3os/kalshi`, `io.b3os/hyperliquid`, `io.b3os/morpho`, `io.b3os/dexscreener`, `io.b3os/frankfurter`.
- **Endpoints:** `GET /healthz`, `POST /api/scan`, `POST /api/search`, `POST /api/briefs`, `GET /api/briefs/:id/stream` (SSE), `POST /api/eval`.
- **Scheduled snapshots:** `market-pulse` routine persists historical spreads to `/data` (`1 GiB` SQLite volume).
- **CI evals:** `b3iq.yaml` runs `evals/cases.jsonl` verifying divergence math, funding annualization, and Kelly sizing.

</details>

---

Apache-2.0 · Built on [B3IQ](https://b3iq.org) · [Browse all templates](https://b3iq.org/platform/templates)

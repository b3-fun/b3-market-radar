# Market Radar Quant Brief Rubric

Score generated market briefs on a 0.0–1.0 scale against four institutional checks:

1. **Data Grounding (0.35)**: Every probability, funding APR, Morpho vault APY, DEX volume, and FX rate cited in the brief matches the live Action Pack payload returned during the run. Zero fabricated numbers or stale placeholders.
2. **Quantitative Verification (0.30)**: Annualized funding rates (`rate * 8760 / interval_hours`), cross-venue probability spreads (percentage points and basis points), net carry spreads, and Kelly sizing are verified in the isolated Python `code-interpreter` sandbox with reproducible stdout.
3. **Actionable Risk Framing (0.20)**: Clearly distinguishes gross spread vs. fee- and liquidity-adjusted edge, calls out resolution-rule mismatch risk between Polymarket and Kalshi, and flags paid promotion risk on DEX Screener boosted tokens.
4. **Clarity & Brevity (0.15)**: Structured executive summary, compact tabular comparisons, explicit trade/monitoring thesis, and zero filler prose.

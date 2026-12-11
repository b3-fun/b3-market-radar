from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.b3iq_client import B3IQClient, normalize_action_ref
from app.config import Settings
from app.db import MarketStore
from app.main import create_app
from app.quant import (
    annualized_funding_pct,
    build_demo_pack_responses,
    compute_prediction_divergence,
    contract_structure,
    evaluate_quant_case,
    has_contract_type_conflict,
    has_temporal_horizon_conflict,
    kelly_fraction,
    match_cross_venue_markets,
    net_carry_spread,
    normalize_kalshi_markets,
    normalize_polymarket_markets,
    sanitize_svg,
    title_similarity,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class MockB3IQRouter:
    """In-process mock B3IQ server implementing /v1/actions/call, /v1/infer, /v1/sandboxes, and /v1/routines."""

    def __init__(self, *, fail_all_actions: bool = False, legacy_invoke_only: bool = False) -> None:
        self.fail_all_actions = fail_all_actions
        self.legacy_invoke_only = legacy_invoke_only
        self.demo = build_demo_pack_responses()
        self.recorded_requests: list[tuple[str, str, Any]] = []
        self.created_sandboxes: list[str] = []
        self.deleted_sandboxes: list[str] = []
        self.sandbox_files: dict[str, dict[str, bytes]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        raw_body = request.content
        body: Any = None
        if raw_body:
            try:
                body = json.loads(raw_body.decode("utf-8"))
            except ValueError:
                body = raw_body
        self.recorded_requests.append((method, path, body))

        if path == "/v1/actions/call" and method == "POST":
            if self.legacy_invoke_only:
                return httpx.Response(404, json={"detail": "route not found"})
            return self._handle_action(body)

        if path == "/v1/actions/invoke" and method == "POST":
            return self._handle_action(body)

        if path == "/v1/sandboxes" and method == "POST":
            sb_id = f"sbx_test_{len(self.created_sandboxes) + 1}"
            self.created_sandboxes.append(sb_id)
            self.sandbox_files[sb_id] = {}
            return httpx.Response(201, json={"id": sb_id, "status": "running", "metadata": body.get("metadata", {})})

        if path.startswith("/v1/sandboxes/") and path.endswith("/files") and method == "PUT":
            sb_id = path.split("/")[3]
            file_path = request.url.params.get("path", "")
            self.sandbox_files.setdefault(sb_id, {})[file_path] = raw_body
            return httpx.Response(200, json={"ok": True})

        if path.startswith("/v1/sandboxes/") and path.endswith("/run_code") and method == "POST":
            stdout = (
                "QUANT_SUMMARY_JSON_START\n"
                + json.dumps(
                    {
                        "matched_prediction_pairs": 4,
                        "actionable_divergences": 2,
                        "best_morpho_net_apy_pct": 7.94,
                        "mean_top10_abs_funding_apr_pct": 21.17,
                    }
                )
                + "\nQUANT_SUMMARY_JSON_END\n"
                + "<<SVG_START>>\n"
                + '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 80">'
                + '<script>alert("xss")</script>'
                + '<rect x="0" y="0" width="320" height="80" fill="#0b0f1e" onclick="bad()"/>'
                + '<text x="12" y="42" fill="#d9d9d9">HYPE +42.0%</text>'
                + "</svg>\n"
                + "<<SVG_END>>\n"
            )
            return httpx.Response(
                200,
                json={"stdout": stdout, "stderr": "", "results": [], "error": None},
            )

        if path.startswith("/v1/sandboxes/") and method == "DELETE":
            sb_id = path.split("/")[3]
            self.deleted_sandboxes.append(sb_id)
            return httpx.Response(200, json={"deleted": True})

        if path == "/v1/infer/chat/completions" and method == "POST":
            stream = bool((body or {}).get("stream"))
            answer = (
                "## Executive Takeaway\n"
                "- **Fed June FOMC**: Polymarket prices **54.0%** vs Kalshi **62.0%** (**+8.0 pp** gross, **6.5 pp** net of 150 bps).\n"
                "- **Hyperliquid Carry**: `HYPE` prints **+42.05% APR**, outperforming Morpho `Steakhouse USDC` (**7.94% net APY**) by **+34.11%**.\n"
            )
            if stream:
                sse_body = (
                    f'data: {json.dumps({"choices": [{"delta": {"content": answer[:65]}}]})}\n\n'
                    f'data: {json.dumps({"choices": [{"delta": {"content": answer[65:]}}]})}\n\n'
                    "data: [DONE]\n\n"
                )
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_body.encode())
            return httpx.Response(
                200,
                json={
                    "model": (body or {}).get("model", "b3os/default"),
                    "choices": [{"message": {"role": "assistant", "content": answer}}],
                },
            )

        if path == "/v1/routines/market-pulse/runs" and method == "POST":
            return httpx.Response(
                200,
                json={
                    "id": "rrun_test_01",
                    "status": "succeeded",
                    "output": {"fx": self.demo["frankfurter_fx"]},
                },
            )

        return httpx.Response(404, json={"code": "not_found", "detail": f"Unhandled mock path {method} {path}"})

    def _handle_action(self, body: Any) -> httpx.Response:
        if self.fail_all_actions:
            return httpx.Response(503, json={"code": "action_unavailable", "detail": "Simulated outage"})
        ref = str((body or {}).get("ref") or "")
        base_ref = ref.split("@", 1)[0]
        mapping = {
            "io.b3os/polymarket/list-markets": self.demo["polymarket_list"],
            "io.b3os/polymarket/search": {
                "events": [
                    {
                        "id": "ev-1",
                        "slug": "fed-decision-june",
                        "title": "Fed Decision June",
                        "url": "https://polymarket.com/event/fed-decision-june",
                        "markets": self.demo["polymarket_list"]["markets"][:2],
                    }
                ],
                "has_more": False,
                "total": 1,
            },
            "io.b3os/kalshi/list-markets": self.demo["kalshi_list"],
            "io.b3os/kalshi/search": {
                "results": [
                    {
                        "series_ticker": "KXFED",
                        "event_title": "Fed June Decision",
                        "markets": self.demo["kalshi_list"]["markets"][:2],
                    }
                ],
                "total": 1,
                "next_cursor": None,
            },
            "io.b3os/hyperliquid/get-funding-rates": self.demo["hyperliquid_funding"],
            "io.b3os/hyperliquid/get-mids": self.demo["hyperliquid_mids"],
            "io.b3os/morpho/get-best-apy": self.demo["morpho_best_apy"],
            "io.b3os/dexscreener/get-boosted-tokens": self.demo["dexscreener_boosted"],
            "io.b3os/dexscreener/search-pairs": self.demo["dexscreener_pairs"],
            "io.b3os/frankfurter/latest-rates": self.demo["frankfurter_fx"],
        }
        if base_ref not in mapping:
            return httpx.Response(404, json={"code": "action_not_found", "detail": f"Unknown ref {ref}"})
        return httpx.Response(
            200,
            json={
                "object": "action_result",
                "ref": normalize_action_ref(ref),
                "output": mapping[base_ref],
                "upstream_status": 200,
                "timing": {"total_ms": 18.4},
            },
        )


def _make_test_client(
    tmp_path: Path,
    *,
    router: MockB3IQRouter | None = None,
    demo_mode: bool = False,
) -> tuple[TestClient, MockB3IQRouter]:
    mock = router or MockB3IQRouter()
    settings = Settings(
        b3iq_api_url="http://127.0.0.1:7700",
        b3iq_api_key="",
        b3iq_model="b3os/default",
        data_dir=tmp_path / "data",
        sandbox_id=None,
        demo_mode=demo_mode,
    )
    async_http = httpx.AsyncClient(
        base_url="http://127.0.0.1:7700",
        transport=httpx.MockTransport(mock.handler),
    )
    b3_client = B3IQClient(settings, client=async_http)
    app = create_app(settings=settings, client=b3_client)
    return TestClient(app), mock


# ---------- Unit Tests: Quantitative Math, Cross-Venue Matcher, SVG Sanitizer ----------


def test_annualized_funding_math() -> None:
    apr_pos, lbl_pos = annualized_funding_pct(0.000125, 1.0)
    assert apr_pos == 109.5
    assert lbl_pos == "positive_carry"

    apr_neg, lbl_neg = annualized_funding_pct(-0.00005, 1.0)
    assert apr_neg == -43.8
    assert lbl_neg == "negative_carry"

    apr_8h, lbl_8h = annualized_funding_pct(0.0003, 8.0)
    assert apr_8h == 32.85
    assert lbl_8h == "positive_carry"


def test_prediction_divergence_and_kelly() -> None:
    div = compute_prediction_divergence(
        polymarket_prob=0.54,
        kalshi_prob=0.62,
        polymarket_liquidity=120_000,
        kalshi_volume=85_000,
        fee_bps=150,
    )
    assert div["spread_pp"] == 8.0
    assert div["net_edge_pp"] == 6.5
    assert div["signal"] == "buy_polymarket_sell_kalshi"
    assert div["liquidity_weighted_edge_pp"] > 0

    no_edge = compute_prediction_divergence(0.51, 0.52, fee_bps=150)
    assert no_edge["net_edge_pp"] == 0.0
    assert no_edge["signal"] == "no_edge"

    frac, lbl = kelly_fraction(0.65, 0.5, kelly_scale=0.5, max_fraction=0.25)
    assert frac == 0.15
    assert lbl == "long_yes"

    zero_frac, pass_lbl = kelly_fraction(0.45, 0.5)
    assert zero_frac == 0.0
    assert pass_lbl == "pass"

    spread, carry_lbl = net_carry_spread(28.4, 6.2)
    assert spread == 22.2
    assert carry_lbl == "perp_carry_dominant"


def test_cross_venue_fuzzy_title_matching_and_contradiction_penalty() -> None:
    sim_match = title_similarity(
        "Will the Federal Reserve cut interest rates at the June FOMC meeting?",
        "Fed interest rate cut at June FOMC meeting",
    )
    assert sim_match >= 0.65

    sim_contradict_strike = title_similarity(
        "Will Bitcoin reach $100,000 in 2026?",
        "Bitcoin above $250,000 in 2026",
    )
    sim_same_strike = title_similarity(
        "Will Bitcoin reach $150,000 before December 2026?",
        "Bitcoin above $150,000 before December 2026",
    )
    assert sim_same_strike > sim_contradict_strike * 1.8

    demo = build_demo_pack_responses()
    poly = normalize_polymarket_markets(demo["polymarket_list"])
    kalshi = normalize_kalshi_markets(demo["kalshi_list"])
    matches = match_cross_venue_markets(poly, kalshi, fee_bps=150.0)
    assert len(matches) == 4
    assert matches[0]["kalshi_ticker"] == "KXFED-26JUN-CUT"
    assert matches[0]["spread_pp"] == 8.0
    assert matches[0]["net_edge_pp"] == 6.5


def test_temporal_horizon_guard_rejects_conflicting_horizons() -> None:
    # Same year Y with "in Y" vs "before Y" must be rejected
    assert has_temporal_horizon_conflict(
        "Will no Fed rate cuts happen in 2027?",
        "Will the Federal Reserve cut rates before 2027? (Cuts)",
    )
    assert (
        title_similarity(
            "Will no Fed rate cuts happen in 2027?",
            "Will the Federal Reserve cut rates before 2027? (Cuts)",
        )
        == 0.0
    )
    assert (
        title_similarity(
            "Will the Fed cut rates during 2027?",
            "Will the Fed cut rates before 2027?",
        )
        == 0.0
    )

    # Differing target years (2026 vs 2027) must be rejected
    assert has_temporal_horizon_conflict(
        "Will the Fed cut rates by Dec 2026?",
        "Will no Fed rate cuts happen in 2027?",
    )
    assert (
        title_similarity(
            "Will the Fed cut rates by Dec 2026?",
            "Will the Fed cut rates in 2027?",
        )
        == 0.0
    )

    # Conflicting specific dates must be rejected
    assert (
        title_similarity(
            "Will the price of Bitcoin be above $46,000 on December 11?",
            "Bitcoin price on Dec 18, 2026? ($46,000 or above)",
        )
        == 0.0
    )

    # Matching horizon pairs still match cleanly
    assert not has_temporal_horizon_conflict(
        "Will the Fed cut rates before 2027?",
        "Federal Reserve rate cuts before 2027",
    )
    assert (
        title_similarity(
            "Will the Fed cut rates before 2027?",
            "Federal Reserve rate cuts before 2027",
        )
        >= 0.70
    )

    poly = [
        {"id": "p1", "title": "Will no Fed rate cuts happen in 2027?", "yes_prob": 0.605, "liquidity": 200000, "volume_24h": 50000},
    ]
    kalshi = [
        {"ticker": "KXFED-PRE27", "title": "Will the Federal Reserve cut rates before 2027? (Cuts)", "yes_prob": 0.007, "volume": 100000, "open_interest": 50000},
    ]
    assert match_cross_venue_markets(poly, kalshi) == []


def test_contract_type_guard_rejects_touch_vs_expiry_settlement() -> None:
    assert contract_structure("Will Bitcoin dip to $45,000 on December 11?") == "touch"
    assert contract_structure("Will Bitcoin reach $48,000 on December 11?") == "touch"
    assert contract_structure("Bitcoin price on Dec 11, 2026? ($45,000 or above)") == "expiry"
    assert contract_structure("Will the price of Bitcoin be above $46,000 on December 11?") == "expiry"
    assert contract_structure("Will Bitcoin close above $60,000 on Friday?") == "expiry"

    # Touch vs expiry settlement must ALWAYS be rejected
    assert has_contract_type_conflict(
        "Will Bitcoin dip to $45,000 on December 11?",
        "Bitcoin price on Dec 11, 2026? ($45,000 or above)",
    )
    assert (
        title_similarity(
            "Will Bitcoin dip to $45,000 on December 11?",
            "Bitcoin price on Dec 11, 2026? ($45,000 or above)",
        )
        == 0.0
    )
    assert (
        title_similarity(
            "Will Bitcoin reach $48,000 on December 11?",
            "Bitcoin price on Dec 11, 2026? ($48,000 or above)",
        )
        == 0.0
    )
    assert (
        title_similarity(
            "Will Bitcoin drop to $60,000 before Friday?",
            "Will Bitcoin close above $60,000 on Friday?",
        )
        == 0.0
    )
    assert (
        title_similarity(
            "Will Bitcoin hit $100,000 in December?",
            "Bitcoin price on Dec 31, 2026? ($100,000 or above)",
        )
        == 0.0
    )

    # Same-structure expiry settlement pairs with matching strike and date MUST match
    poly = [
        {"id": "p-above-46", "title": "Will the price of Bitcoin be above $46,000 on December 11?", "yes_prob": 0.985, "liquidity": 300000, "volume_24h": 120000},
        {"id": "p-dip-45", "title": "Will Bitcoin dip to $45,000 on December 11?", "yes_prob": 0.18, "liquidity": 180000, "volume_24h": 90000},
        {"id": "p-reach-48", "title": "Will Bitcoin reach $48,000 on December 11?", "yes_prob": 0.115, "liquidity": 160000, "volume_24h": 85000},
    ]
    kalshi = [
        {"ticker": "KXBTCD-46K", "title": "Bitcoin price on Dec 11, 2026? ($46,000 or above)", "yes_prob": 0.755, "volume": 210000, "open_interest": 95000},
        {"ticker": "KXBTCD-45K", "title": "Bitcoin price on Dec 11, 2026? ($45,000 or above)", "yes_prob": 0.945, "volume": 150000, "open_interest": 80000},
        {"ticker": "KXBTCD-48K", "title": "Bitcoin price on Dec 11, 2026? ($48,000 or above)", "yes_prob": 0.025, "volume": 120000, "open_interest": 60000},
    ]
    matched = match_cross_venue_markets(poly, kalshi)
    assert len(matched) == 1
    assert matched[0]["polymarket_id"] == "p-above-46"
    assert matched[0]["kalshi_ticker"] == "KXBTCD-46K"


def test_kalshi_duplicate_labels_deduplicated_and_strikes_distinguished() -> None:
    raw = {
        "markets": [
            {
                "ticker": "KXBTCD-26DEC1112-T48000",
                "title": "Bitcoin price on Dec 11, 2026?",
                "yes_sub_title": "$48,000 or above",
                "yes_bid_dollars": "0.00",
                "yes_ask_dollars": "0.01",
                "volume_fp": "400",
                "open_interest_fp": "150",
            },
            {
                "ticker": "KXBTCD-26DEC1117-T48000",
                "title": "Bitcoin price on Dec 11, 2026?",
                "yes_sub_title": "$48,000 or above",
                "yes_bid_dollars": "0.02",
                "yes_ask_dollars": "0.03",
                "volume_fp": "85000",
                "open_interest_fp": "42000",
            },
            {
                "ticker": "KXBTCD-26DEC1117-T46000",
                "title": "Bitcoin price on Dec 11, 2026?",
                "floor_strike": 46000,
                "strike_type": "greater",
                "yes_bid_dollars": "0.75",
                "yes_ask_dollars": "0.76",
                "volume_fp": "92000",
                "open_interest_fp": "51000",
            },
        ]
    }
    cleaned = normalize_kalshi_markets(raw)
    assert len(cleaned) == 2
    by_ticker = {m["ticker"]: m for m in cleaned}
    # Higher volume/OI contract wins for identical "$48,000 or above" label
    assert "KXBTCD-26DEC1117-T48000" in by_ticker
    assert "KXBTCD-26DEC1112-T48000" not in by_ticker
    assert by_ticker["KXBTCD-26DEC1117-T48000"]["yes_prob"] == 0.025
    # floor_strike populates distinguishing detail when yes_sub_title is omitted
    assert "$46,000 or above" in by_ticker["KXBTCD-26DEC1117-T46000"]["title"]

    # Even if raw duplicate-title Kalshi dicts are passed directly to matcher, no duplicate Kalshi labels appear
    poly = [
        {"id": "p1", "title": "Will the price of Bitcoin be above $48,000 on December 11?", "yes_prob": 0.01, "liquidity": 50000, "volume_24h": 10000},
        {"id": "p2", "title": "Will Bitcoin price be above $48,000 on Dec 11?", "yes_prob": 0.03, "liquidity": 40000, "volume_24h": 9000},
    ]
    dup_kalshi = [
        {"ticker": "K-LOW", "title": "Bitcoin price on Dec 11, 2026? ($48,000 or above)", "yes_prob": 0.005, "volume": 100, "open_interest": 20},
        {"ticker": "K-HIGH", "title": "Bitcoin price on Dec 11, 2026? ($48,000 or above)", "yes_prob": 0.025, "volume": 90000, "open_interest": 40000},
    ]
    matched = match_cross_venue_markets(poly, dup_kalshi)
    assert len(matched) == 1
    assert matched[0]["kalshi_ticker"] == "K-HIGH"
    assert matched[0]["kalshi_prob"] == 0.025


def test_svg_sanitizer_strips_xss_vectors() -> None:
    malicious = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50" onload="evil()">'
        "<script>alert(1)</script>"
        "<foreignObject><body>bad</body></foreignObject>"
        '<rect x="0" y="0" width="100" height="50" fill="#0b0f1e" onclick="hack()"/>'
        '<text x="10" y="25" fill="#d9d9d9">SAFE</text>'
        "</svg>"
    )
    clean = sanitize_svg(malicious)
    assert "<svg" in clean
    assert "SAFE" in clean
    assert "script" not in clean.lower()
    assert "foreignobject" not in clean.lower()
    assert "onclick" not in clean.lower()
    assert "onload" not in clean.lower()
    assert sanitize_svg("<!DOCTYPE svg [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]><svg/>") == ""


def test_evals_jsonl_cases_pass_100_percent() -> None:
    cases_file = REPO_ROOT / "evals" / "cases.jsonl"
    lines = [line.strip() for line in cases_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) >= 10
    for line in lines:
        case = json.loads(line)
        result = evaluate_quant_case(case["input"])
        assert abs(result["value"] - case["expected"]["value"]) <= 0.01, f"Failed value on {case['id']}"
        assert result["label"] == case["expected"]["label"], f"Failed label on {case['id']}"


# ---------- Integration Tests: HTTP API, Mocked B3IQ Packs, SQLite, SSE, Static Assets ----------


def test_healthz_and_static_relative_assets_with_no_cache(tmp_path: Path) -> None:
    client, _ = _make_test_client(tmp_path)
    with client:
        h = client.get("/healthz")
        assert h.status_code == 200
        assert h.headers["cache-control"] == "private, no-cache"
        payload = h.json()
        assert payload["ok"] is True
        assert payload["app"] == "b3-market-radar"
        assert payload["db"] == "ok"
        assert payload["mode"] == "live"

        html = client.get("/")
        assert html.status_code == 200
        assert html.headers["cache-control"] == "private, no-cache"
        assert 'href="./b3iq-ui.css"' in html.text
        assert 'href="./styles.css"' in html.text
        assert 'src="./app.js"' in html.text
        assert '<caption id="caption-spreads" class="sr-only">' in html.text

        kit_css = client.get("/b3iq-ui.css")
        assert kit_css.status_code == 200
        assert "text/css" in kit_css.headers["content-type"]

        manrope = client.get("/manrope.woff2")
        assert manrope.status_code == 200
        assert "font/woff2" in manrope.headers["content-type"]
        assert len(manrope.content) > 1000

        geist_mono = client.get("/geist-mono.woff2")
        assert geist_mono.status_code == 200
        assert "font/woff2" in geist_mono.headers["content-type"]
        assert len(geist_mono.content) > 1000

        css = client.get("/styles.css")
        assert css.status_code == 200
        assert "--b3-blue" in css.text

        js = client.get("/app.js")
        assert js.status_code == 200
        assert "./api/scan" in js.text
        assert "./api/briefs" in js.text
        assert "fmtDurationMs" in js.text
        assert "maxAbs: 30" in js.text


def test_live_scan_persists_snapshots_and_computes_drift(tmp_path: Path) -> None:
    client, mock = _make_test_client(tmp_path)
    with client:
        r1 = client.post("/api/scan", json={"fee_bps": 150})
        assert r1.status_code == 200
        snap1 = r1.json()
        assert snap1["source_mode"] == "live"
        assert snap1["summary"]["packs_ok"] == 8
        assert snap1["summary"]["packs_failed"] == 0
        assert snap1["summary"]["divergence_count"] == 4
        assert snap1["summary"]["top_funding_coin"] == "HYPE"
        assert snap1["summary"]["best_morpho_vault"] == "Steakhouse USDC"
        assert snap1["fx"]["rates"]["EUR"] == 0.9184
        assert "<svg" in snap1["chart_svg"]

        # Verify real /v1/actions/call endpoint was invoked with @1 versioned refs.
        action_calls = [body for m, p, body in mock.recorded_requests if m == "POST" and p == "/v1/actions/call"]
        assert len(action_calls) == 8
        refs = {c["ref"] for c in action_calls}
        assert "io.b3os/polymarket/list-markets@1" in refs
        assert "io.b3os/kalshi/list-markets@1" in refs
        assert "io.b3os/hyperliquid/get-funding-rates@1" in refs
        assert "io.b3os/morpho/get-best-apy@1" in refs
        assert "io.b3os/dexscreener/get-boosted-tokens@1" in refs
        assert "io.b3os/frankfurter/latest-rates@1" in refs

        # Second scan persists another snapshot & exposes drift series.
        r2 = client.post("/api/scan", json={"fee_bps": 150})
        assert r2.status_code == 200
        snap2 = r2.json()
        assert snap2["id"] != snap1["id"]

        listed = client.get("/api/snapshots").json()
        assert len(listed["snapshots"]) == 2
        assert len(listed["drift"]) == 2
        assert listed["snapshots"][0]["delta_spread_pp"] == 0.0

        latest = client.get("/api/snapshots/latest").json()
        assert latest["snapshot"]["id"] == snap2["id"]

        by_id = client.get(f"/api/snapshots/{snap1['id']}")
        assert by_id.status_code == 200
        assert by_id.json()["id"] == snap1["id"]


def test_action_call_falls_back_to_legacy_invoke_on_route_404(tmp_path: Path) -> None:
    router = MockB3IQRouter(legacy_invoke_only=True)
    client, _ = _make_test_client(tmp_path, router=router)
    with client:
        res = client.post("/api/scan", json={})
        assert res.status_code == 200
        assert res.json()["summary"]["packs_ok"] == 8
        invoke_hits = [p for _, p, _ in router.recorded_requests if p == "/v1/actions/invoke"]
        assert len(invoke_hits) == 8


def test_live_scan_returns_honest_502_when_upstream_unavailable(tmp_path: Path) -> None:
    router = MockB3IQRouter(fail_all_actions=True)
    client, _ = _make_test_client(tmp_path, router=router, demo_mode=False)
    with client:
        res = client.post("/api/scan", json={})
        assert res.status_code == 502
        body = res.json()
        assert body["error"] == "upstream_unavailable"
        assert len(body["pack_calls"]) == 8
        assert all(c["status"] == "error" for c in body["pack_calls"])


def test_cross_venue_search_and_routine_and_eval_endpoints(tmp_path: Path) -> None:
    client, _ = _make_test_client(tmp_path)
    with client:
        search = client.post("/api/search", json={"query": "fed", "limit": 5})
        assert search.status_code == 200
        sbody = search.json()
        assert len(sbody["divergences"]) >= 1
        assert len(sbody["dex_pairs"]) >= 1

        routine = client.post("/api/routine/pulse", json={"fx_base": "USD", "market_limit": 10})
        assert routine.status_code == 200
        assert routine.json()["status"] == "succeeded"

        ev = client.post(
            "/api/eval",
            json={"task": "annualized_funding", "funding_rate": 0.000125, "interval_hours": 1},
        )
        assert ev.status_code == 200
        assert ev.json()["value"] == 109.5
        assert ev.json()["label"] == "positive_carry"

        bad_ev = client.post("/api/eval", json={"task": "unknown_task"})
        assert bad_ev.status_code == 422


def test_quant_brief_sse_streaming_and_sandbox_isolation_lifecycle(tmp_path: Path) -> None:
    client, mock = _make_test_client(tmp_path)
    with client:
        created = client.post(
            "/api/briefs",
            json={
                "question": "Compare Polymarket vs Kalshi odds on Fed rate cuts and compute annualized Hyperliquid carry",
                "include_quant_sandbox": True,
                "fee_bps": 150,
                "kelly_scale": 0.5,
            },
        )
        assert created.status_code == 201
        brief_id = created.json()["id"]
        assert created.json()["stream_url"] == f"./api/briefs/{brief_id}/stream"

        events: list[tuple[str, dict[str, Any]]] = []
        with client.stream("GET", f"/api/briefs/{brief_id}/stream") as stream:
            assert stream.status_code == 200
            assert "text/event-stream" in stream.headers["content-type"]
            current_event = "message"
            for line in stream.iter_lines():
                if line.startswith("event:"):
                    current_event = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    events.append((current_event, json.loads(line.split(":", 1)[1].strip())))
                    if current_event == "done":
                        break

        event_types = [t for t, _ in events]
        assert "status" in event_types
        assert "pack_call" in event_types
        assert "sandbox" in event_types
        assert "chart" in event_types
        assert "done" in event_types

        # Verify Head & Hands sandbox lifecycle: created with egress: deny, data uploaded, run_code called, and deleted!
        assert len(mock.created_sandboxes) == 1
        sb_id = mock.created_sandboxes[0]
        assert sb_id in mock.deleted_sandboxes
        assert "/workspace/market_data.json" in mock.sandbox_files[sb_id]

        create_req = next(body for m, p, body in mock.recorded_requests if m == "POST" and p == "/v1/sandboxes")
        assert create_req["template"] == "code-interpreter"
        assert create_req["vcpu"] == 1
        assert create_req["memory_mib"] == 1024
        assert create_req["egress"] == {"mode": "deny"}
        assert "api" not in create_req
        assert "secrets" not in create_req

        # Verify persisted brief has sanitized SVG (script/onclick stripped) and full answer.
        for _ in range(20):
            detail = client.get(f"/api/briefs/{brief_id}").json()
            if detail["status"] == "completed":
                break
            time.sleep(0.05)

        assert detail["status"] == "completed"
        assert "Executive Takeaway" in detail["answer_markdown"]
        assert "HYPE +42.0%" in detail["chart_svg"]
        assert "<script>" not in detail["chart_svg"].lower()
        assert "onclick" not in detail["chart_svg"].lower()
        assert detail["quant_code"]
        assert "QUANT_SUMMARY_JSON_START" in detail["quant_stdout"]

        listed = client.get("/api/briefs").json()
        assert any(b["id"] == brief_id for b in listed["briefs"])


def test_explicit_demo_mode_runs_full_pipeline_offline(tmp_path: Path) -> None:
    client, _ = _make_test_client(tmp_path, demo_mode=True)
    with client:
        assert client.get("/healthz").json()["mode"] == "demo"
        scan = client.post("/api/scan", json={})
        assert scan.status_code == 200
        assert scan.json()["source_mode"] == "demo"

        created = client.post(
            "/api/briefs",
            json={"question": "Check Fed rate cut divergence and Hyperliquid carry", "include_quant_sandbox": True},
        )
        assert created.status_code == 201
        brief_id = created.json()["id"]

        for _ in range(40):
            detail = client.get(f"/api/briefs/{brief_id}").json()
            if detail["status"] == "completed":
                break
            time.sleep(0.05)
        assert detail["status"] == "completed"
        assert "DEMO_MODE=1" in detail["answer_markdown"]
        assert "<svg" in detail["chart_svg"]
        assert "QUANT_SUMMARY_JSON_START" in detail["quant_stdout"]


def test_kalshi_parlay_and_zero_volume_spam_filtered_and_fallback_enriches(tmp_path: Path) -> None:
    polluted = {
        "markets": [
            {
                "ticker": "KXMVECROSSCATEGORY-S20262MDT5ZDYPFT6GFJ7-NKMUULT2Q",
                "event_ticker": "KXMVECROSSCATEGORY-S20262MDT5ZD",
                "title": "yes San Antonio,yes Drake,yes Tennessee St.,yes NC St.",
                "yes_bid_dollars": "0.0000",
                "yes_ask_dollars": "0.0000",
                "volume_fp": "0",
                "open_interest_fp": "0",
            },
            {
                "ticker": "KXMVE-PARLAY-001",
                "title": "Multi-leg sports parlay",
                "yes_bid_dollars": "0.15",
                "yes_ask_dollars": "0.17",
                "volume_fp": "1200",
                "open_interest_fp": "500",
            },
            {
                "ticker": "KXZERO-DEAD-01",
                "title": "Zero price dead contract",
                "yes_bid_dollars": "0.0",
                "yes_ask_dollars": "0.0",
                "volume_fp": "0",
                "open_interest_fp": "0",
            },
            {
                "ticker": "KXFED-26JUN-CUT",
                "event_ticker": "KXFED-26JUN",
                "title": "Fed interest rate cut at June FOMC meeting",
                "yes_bid_dollars": "0.61",
                "yes_ask_dollars": "0.63",
                "volume_fp": "482500",
                "open_interest_fp": "298000",
            },
        ]
    }
    cleaned = normalize_kalshi_markets(polluted)
    assert len(cleaned) == 1
    assert cleaned[0]["ticker"] == "KXFED-26JUN-CUT"

    # When live kalshi/list-markets returns ONLY parlays, /api/scan automatically enriches via kalshi/search.
    clean_demo_kalshi = build_demo_pack_responses()["kalshi_list"]["markets"]
    router = MockB3IQRouter()
    orig_handle = router._handle_action

    def _parlay_list_handler(body: Any) -> httpx.Response:
        ref = str((body or {}).get("ref") or "")
        if ref.startswith("io.b3os/kalshi/list-markets"):
            return httpx.Response(
                200,
                json={
                    "object": "action_result",
                    "ref": normalize_action_ref(ref),
                    "output": {"markets": polluted["markets"][:3]},
                    "upstream_status": 200,
                },
            )
        if ref.startswith("io.b3os/kalshi/search"):
            return httpx.Response(
                200,
                json={
                    "object": "action_result",
                    "ref": normalize_action_ref(ref),
                    "output": {"results": [{"series_ticker": "KXFED", "event_title": "Fed June Decision", "markets": clean_demo_kalshi[:2]}]},
                    "upstream_status": 200,
                },
            )
        return orig_handle(body)

    router._handle_action = _parlay_list_handler  # type: ignore[method-assign]
    client, _ = _make_test_client(tmp_path, router=router)
    with client:
        res = client.post("/api/scan", json={"fee_bps": 150})
        assert res.status_code == 200
        snap = res.json()
        assert len(snap["kalshi_markets"]) >= 1
        assert all(not m["ticker"].startswith("KXMVE") for m in snap["kalshi_markets"])
        assert len(snap["divergences"]) >= 1


def test_sqlite_store_wal_mode(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "market.db")
    store.init()
    try:
        assert store.health_check() is True
        mode = store._require_conn().execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"
    finally:
        store.close()

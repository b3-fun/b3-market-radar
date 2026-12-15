from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from b3iq import ERROR_CATALOG, AsyncB3IQ
from fastapi.testclient import TestClient

from app.b3iq_client import DEFAULT_MAX_RETRIES, B3IQClient, B3IQError, MAJOR_HYPERLIQUID_COINS, normalize_action_ref
from app.brief_agent import BriefCoordinator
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
    normalize_hyperliquid_funding,
    normalize_kalshi_markets,
    normalize_polymarket_markets,
    sanitize_svg,
    title_similarity,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _problem(code: str, detail: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
    """An error as the API sends it: an RFC 9457 problem, with the status and title its catalog gives the code."""
    status, _, title = ERROR_CATALOG[code]
    return httpx.Response(
        status,
        headers={"content-type": "application/problem+json", **(headers or {})},
        json={"type": f"https://docs.b3iq.org/errors#{code}", "title": title, "status": status, "code": code, "detail": detail},
    )


class MockB3IQRouter:
    """In-process mock B3IQ server implementing /v1/actions/call, /v1/infer, /v1/sandboxes, and /v1/routines."""

    def __init__(self, *, fail_all_actions: bool = False, no_actions_route: bool = False) -> None:
        self.fail_all_actions = fail_all_actions
        self.no_actions_route = no_actions_route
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

        if path == "/v1/actions/call" and method == "POST" and not self.no_actions_route:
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

        return _problem("route_not_found", f"Unhandled mock path {method} {path}")

    def _handle_action(self, body: Any) -> httpx.Response:
        if self.fail_all_actions:
            return _problem("pack_unavailable", "Simulated outage", headers={"Retry-After": "0"})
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
            return _problem("action_not_found", f"Unknown ref {ref}")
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


def _make_settings(tmp_path: Path, *, demo_mode: bool = False) -> Settings:
    return Settings(
        b3iq_model="b3os/default",
        data_dir=tmp_path / "data",
        sandbox_id=None,
        demo_mode=demo_mode,
    )


def _b3iq_client(settings: Settings, handler: Any) -> B3IQClient:
    """The app's client on a mock API: the SDK sends every call to `handler`, as it would from inside the service."""
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    sdk = AsyncB3IQ(node_url="http://b3iq.test", api_key=None, http_client=http, max_retries=DEFAULT_MAX_RETRIES)
    return B3IQClient(settings, sdk=sdk)


def _make_test_client(
    tmp_path: Path,
    *,
    router: MockB3IQRouter | None = None,
    demo_mode: bool = False,
) -> tuple[TestClient, MockB3IQRouter]:
    mock = router or MockB3IQRouter()
    settings = _make_settings(tmp_path, demo_mode=demo_mode)
    app = create_app(settings=settings, client=_b3iq_client(settings, mock.handler))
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


def test_action_route_404_is_reported_and_no_other_route_is_tried(tmp_path: Path) -> None:
    router = MockB3IQRouter(no_actions_route=True)
    client, _ = _make_test_client(tmp_path, router=router)
    with client:
        res = client.post("/api/scan", json={})
        assert res.status_code == 502
        pack_calls = res.json()["pack_calls"]
        assert len(pack_calls) == 8
        assert all(c["http_status"] == 404 and c["error"].startswith("route_not_found:") for c in pack_calls)
        assert [p for _, p, _ in router.recorded_requests] == ["/v1/actions/call"] * 8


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


# ---------- Regression Tests: QA Fixes & Resilience ----------


def test_hyperliquid_unfiltered_502_falls_back_to_per_coin_in_scan_and_brief(tmp_path: Path) -> None:
    router = MockB3IQRouter()
    orig_handle = router._handle_action
    coin_rows = {row["coin"]: row for row in router.demo["hyperliquid_funding"]["fundingRates"]}
    coin_rows["XRP"] = {
        "coin": "XRP",
        "fundingRate": 0.000015,
        "intervalHours": 1,
        "annualizedRate": 0.1314,
        "binanceRate": 0.00008,
        "bybitRate": 0.00009,
    }
    requested_coins: list[str] = []

    def _cel_bug_handler(body: Any) -> httpx.Response:
        ref = str((body or {}).get("ref") or "")
        inp = (body or {}).get("input") or {}
        if ref.startswith("io.b3os/hyperliquid/get-funding-rates"):
            coin = inp.get("coin")
            if not coin:
                return _problem("action_output_invalid", "CEL evaluation failed on null venue for unfiltered coin list")
            requested_coins.append(coin)
            if coin in coin_rows:
                return httpx.Response(
                    200,
                    json={
                        "object": "action_result",
                        "ref": normalize_action_ref(ref),
                        "output": {"fundingRates": [coin_rows[coin]]},
                        "upstream_status": 200,
                    },
                )
            return _problem("action_output_invalid", f"null venue on {coin}")
        return orig_handle(body)

    router._handle_action = _cel_bug_handler  # type: ignore[method-assign]
    client, _ = _make_test_client(tmp_path, router=router)
    with client:
        # 1) /api/scan recovers to 8/8 feeds and populates Perps + Peak Perp Funding KPI
        scan = client.post("/api/scan", json={"fee_bps": 150})
        assert scan.status_code == 200
        snap = scan.json()
        assert snap["summary"]["packs_ok"] == 8
        assert snap["summary"]["packs_failed"] == 0
        coins_returned = {r["coin"] for r in snap["funding"]}
        assert {"BTC", "ETH", "SOL", "DOGE", "ARB", "XRP"}.issubset(coins_returned)
        assert snap["summary"]["top_funding_coin"] == "SOL"
        assert snap["summary"]["top_funding_apr"] is not None
        assert "<svg" in snap["chart_svg"]
        assert set(MAJOR_HYPERLIQUID_COINS).issubset(set(requested_coins))

        # 2) BriefCoordinator also recovers Hyperliquid funding via the shared helper
        created = client.post(
            "/api/briefs",
            json={"question": "Check SOL and BTC Hyperliquid funding carry", "include_quant_sandbox": False},
        )
        assert created.status_code == 201
        brief_id = created.json()["id"]
        for _ in range(40):
            detail = client.get(f"/api/briefs/{brief_id}").json()
            if detail["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        assert detail["status"] == "completed"
        hl_call = next(c for c in detail["pack_calls"] if c["key"] == "hyperliquid_funding")
        assert hl_call["status"] == "ok"


def test_kalshi_fp_parsing_null_open_interest_no_series_volume_inflation_and_event_ticker() -> None:
    # 1) list-markets *_fp string parsing (including explicit "0" -> 0.0)
    list_payload = {
        "markets": [
            {
                "ticker": "KXFED-26JUN-CUT",
                "event_ticker": "KXFED-26JUN",
                "title": "Fed interest rate cut at June FOMC meeting",
                "yes_bid_dollars": "0.6100",
                "yes_ask_dollars": "0.6300",
                "volume_fp": "482500.50",
                "volume_24h_fp": "71200.25",
                "open_interest_fp": "298000.00",
            },
            {
                "ticker": "KXBTC-26DEC-100K",
                "event_ticker": "KXBTC-26DEC",
                "title": "Bitcoin above $100,000 in December 2026",
                "yes_bid_dollars": "0.45",
                "yes_ask_dollars": "0.47",
                "volume_fp": "1200",
                "volume_24h_fp": "0",
                "open_interest_fp": "0",
            },
        ]
    }
    listed = normalize_kalshi_markets(list_payload)
    by_t = {m["ticker"]: m for m in listed}
    assert by_t["KXFED-26JUN-CUT"]["volume"] == 482500.5
    assert by_t["KXFED-26JUN-CUT"]["volume_24h"] == 71200.25
    assert by_t["KXFED-26JUN-CUT"]["open_interest"] == 298000.0
    assert by_t["KXBTC-26DEC-100K"]["open_interest"] == 0.0
    assert by_t["KXBTC-26DEC-100K"]["volume_24h"] == 0.0

    # 2) search payload: omits open_interest & per-contract volume, carries series total_volume & event_ticker
    search_payload = {
        "results": [
            {
                "series_ticker": "KXFED",
                "event_ticker": "KXFED-26JUN",
                "event_title": "Fed June FOMC decision",
                "total_volume": 9500000,
                "markets": [
                    {
                        "ticker": "KXFED-26JUN-CUT25",
                        "yes_subtitle": "Cut 25 bps",
                        "yes_bid_dollars": "0.59",
                        "yes_ask_dollars": "0.61",
                    },
                    {
                        "ticker": "KXFED-26JUN-HOLD",
                        "yes_subtitle": "Hold rates",
                        "yes_bid_dollars": "0.38",
                        "yes_ask_dollars": "0.40",
                    },
                ],
            }
        ]
    }
    searched = normalize_kalshi_markets(search_payload)
    assert len(searched) == 2
    for m in searched:
        assert m["event_ticker"] == "KXFED-26JUN"
        assert m["open_interest"] is None
        assert m["volume"] is None
        assert m["volume_24h"] is None
        assert m["series_volume"] == 9500000.0

    # Ensure series total_volume is NOT injected as per-contract liquidity in divergence scoring
    poly = [
        {
            "id": "p-fed",
            "title": "Fed June FOMC decision Cut 25 bps",
            "yes_prob": 0.50,
            "liquidity": 1000.0,
            "volume_24h": 500.0,
        }
    ]
    matches = match_cross_venue_markets(poly, [searched[0]], fee_bps=150.0)
    assert len(matches) == 1
    assert matches[0]["kalshi_open_interest"] is None
    assert matches[0]["kalshi_volume"] is None
    assert "liquidity_weight" in matches[0]
    expected_div = compute_prediction_divergence(0.50, 0.60, polymarket_liquidity=1000.0, kalshi_volume=0.0, fee_bps=150.0)
    assert matches[0]["liquidity_weight"] == expected_div["liquidity_weight"]
    assert matches[0]["liquidity_weighted_edge_pp"] == expected_div["liquidity_weighted_edge_pp"]


def test_binance_and_bybit_apr_respects_4h_vs_8h_funding_intervals() -> None:
    payload = {
        "fundingRates": [
            {
                "coin": "BTC",
                "fundingRate": 0.00001,
                "intervalHours": 1,
                "binanceRate": 0.0001,
                "bybitRate": 0.0002,
            },
            {
                "coin": "SUI",
                "fundingRate": 0.00002,
                "intervalHours": 1,
                "binanceRate": 0.0001,
                "binanceIntervalHours": 4,
                "bybitRate": 0.0001,
                "bybitIntervalHours": 8,
            },
            {
                "coin": "ARB",
                "fundingRate": 0.000015,
                "intervalHours": 1,
                "binanceRate": 0.0001,
                "bybitRate": 0.0001,
                "funding_interval_hours": 4,
            },
            {
                "coin": "OP",
                "fundingRate": 0.000012,
                "intervalHours": 1,
                "binance": {"fundingRate": 0.0001, "fundingIntervalHours": 4},
                "bybit": {"funding_rate": 0.0001, "interval_hours": 2},
            },
        ]
    }
    rows = {r["coin"]: r for r in normalize_hyperliquid_funding(payload, {"mids": {"BTC": "95000"}})}

    # Default 8h: 0.0001 * (24/8) * 365 * 100 = 10.95% (NOT polluted by HL's 1h intervalHours)
    assert rows["BTC"]["binance_apr_pct"] == 10.95
    assert rows["BTC"]["bybit_apr_pct"] == 21.9
    assert rows["BTC"]["binance_interval_hours"] == 8.0

    # Mixed 4h Binance vs 8h Bybit: 4h is exact 2x of 8h
    assert rows["SUI"]["binance_apr_pct"] == 21.9
    assert rows["SUI"]["bybit_apr_pct"] == 10.95
    assert rows["SUI"]["binance_interval_hours"] == 4.0
    assert rows["SUI"]["bybit_interval_hours"] == 8.0

    # Shared funding_interval_hours: 4 -> both 21.9%
    assert rows["ARB"]["binance_apr_pct"] == 21.9
    assert rows["ARB"]["bybit_apr_pct"] == 21.9

    # Nested venue interval_hours: 4h (21.9%) and 2h (43.8%)
    assert rows["OP"]["binance_apr_pct"] == 21.9
    assert rows["OP"]["bybit_apr_pct"] == 43.8


def test_brief_quant_sandbox_429_falls_back_to_local_python_and_completes(tmp_path: Path) -> None:
    router = MockB3IQRouter()
    orig_handler = router.handler
    sandbox_attempts = 0

    def _sandbox_429_handler(request: httpx.Request) -> httpx.Response:
        nonlocal sandbox_attempts
        if request.url.path == "/v1/sandboxes" and request.method == "POST":
            sandbox_attempts += 1
            return _problem("concurrency_limited", "Sandbox concurrency cap reached", headers={"Retry-After": "0"})
        return orig_handler(request)

    router.handler = _sandbox_429_handler  # type: ignore[method-assign]
    client, _ = _make_test_client(tmp_path, router=router)
    with client:
        created = client.post(
            "/api/briefs",
            json={
                "question": "Compare Fed rate cut odds and Hyperliquid carry net of Morpho",
                "include_quant_sandbox": True,
            },
        )
        assert created.status_code == 201
        brief_id = created.json()["id"]

        events: list[tuple[str, dict[str, Any]]] = []
        with client.stream("GET", f"/api/briefs/{brief_id}/stream") as stream:
            assert stream.status_code == 200
            current_event = "message"
            for line in stream.iter_lines():
                if line.startswith("event:"):
                    current_event = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    events.append((current_event, json.loads(line.split(":", 1)[1].strip())))
                    if current_event == "done":
                        break

        # 1 initial + 3 retries = 4 attempts before falling back to local Python
        assert sandbox_attempts == 4
        fallback_events = [p for t, p in events if t == "sandbox" and p.get("phase") == "fallback"]
        assert len(fallback_events) == 1
        assert fallback_events[0]["verification_mode"] == "local_python_fallback"
        assert "concurrency_limited" in fallback_events[0]["message"]

        detail = client.get(f"/api/briefs/{brief_id}").json()
        assert detail["status"] == "completed"
        assert detail["metrics"]["sandbox"]["fallback"] is True
        assert detail["metrics"]["sandbox"]["verification_mode"] == "local_python_fallback"
        assert "QUANT_SUMMARY_JSON_START" in detail["quant_stdout"]
        assert "<svg" in detail["chart_svg"]
        assert "Executive Takeaway" in detail["answer_markdown"]


def test_b3iq_client_retries_a_busy_api_and_reports_the_api_error(tmp_path: Path) -> None:
    async def _run() -> None:
        settings = _make_settings(tmp_path)
        ref = "io.b3os/frankfurter/latest-rates"
        sent_keys: list[str | None] = []

        # A 429 with Retry-After and a 503 from a node that is not ready are retried until the call succeeds.
        attempts = 0

        def busy_then_ok(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            sent_keys.append(request.headers.get("authorization"))
            if attempts < 3:
                return _problem("concurrency_limited", "busy", headers={"Retry-After": "0"})
            if attempts == 3:
                return _problem("node_unavailable", "warming", headers={"Retry-After": "0"})
            return httpx.Response(200, json={"object": "action_result", "ref": f"{ref}@1", "output": {"rates": {"EUR": 0.92}}})

        client = _b3iq_client(settings, busy_then_ok)
        try:
            res = await client.call_action(ref, {"base": "USD"})
            assert res.output["rates"]["EUR"] == 0.92
            assert res.resolved_ref == f"{ref}@1"
            assert attempts == 4
        finally:
            await client.close()

        # An error the API returns reaches the app with its status, code and detail, without a retry on 4xx.
        for code in ("invalid_request", "unauthorized", "forbidden", "action_not_found"):
            attempts = 0

            def refuse(request: httpx.Request, code: str = code) -> httpx.Response:
                nonlocal attempts
                attempts += 1
                return _problem(code, "no retry")

            client = _b3iq_client(settings, refuse)
            try:
                with pytest.raises(B3IQError) as exc_info:
                    await client.call_action(ref, {})
                err = exc_info.value
                assert (err.status, err.code, err.detail) == (ERROR_CATALOG[code][0], code, "no retry")
                assert err.endpoint == "/v1/actions/call"
                assert attempts == 1
            finally:
                await client.close()

        # A streamed completion is retried on 429 before it yields its first piece.
        attempts = 0

        def busy_then_stream(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            sent_keys.append(request.headers.get("authorization"))
            if attempts == 1:
                return _problem("concurrency_limited", "busy", headers={"Retry-After": "0"})
            sse = 'data: {"choices":[{"delta":{"content":"Verified"}}]}\n\ndata: [DONE]\n\n'
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode())

        client = _b3iq_client(settings, busy_then_stream)
        try:
            chunks = [chunk async for chunk in client.chat_completion_stream([{"role": "user", "content": "hi"}])]
            assert chunks == ["Verified"]
            assert attempts == 2
        finally:
            await client.close()

        # The OpenAI-compatible routes report an error as OpenAI does, also for a stream.
        def unknown_model(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"error": {"code": "model_not_available", "message": "Unknown model"}})

        client = _b3iq_client(settings, unknown_model)
        try:
            with pytest.raises(B3IQError) as exc_info:
                [chunk async for chunk in client.chat_completion_stream([{"role": "user", "content": "hi"}])]
            err = exc_info.value
            assert (err.status, err.code, err.detail) == (404, "model_not_available", "Unknown model")
            assert err.endpoint == "/v1/infer/chat/completions"
        finally:
            await client.close()

        # Inside the service the SDK sends no key, on the actions route and on the infer route alike.
        assert sent_keys and set(sent_keys) == {None}

    asyncio.run(_run())


def test_routine_run_waits_for_the_run_and_returns_a_failed_run_as_the_api_reports_it(tmp_path: Path) -> None:
    async def _run() -> None:
        requests: list[httpx.Request] = []

        def failed_run(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                200,
                json={
                    "id": "run_01jz0000000000000000000000",
                    "object": "routine_run",
                    "status": "failed",
                    "error": {"code": "upstream_error", "detail": "Frankfurter answered 500"},
                },
            )

        client = _b3iq_client(_make_settings(tmp_path), failed_run)
        try:
            run = await client.run_routine("market-pulse", {"fx_base": "USD"}, wait_s=30)
        finally:
            await client.close()
        assert (run["status"], run["error"]["code"]) == ("failed", "upstream_error")
        assert len(requests) == 1
        sent = requests[0]
        assert (sent.method, sent.url.path, sent.url.params["wait"]) == ("POST", "/v1/routines/market-pulse/runs", "30")
        assert json.loads(sent.content) == {"input": {"fx_base": "USD"}}

    asyncio.run(_run())


def test_the_app_reaches_b3iq_only_through_the_sdk() -> None:
    for module in sorted((REPO_ROOT / "app").glob("*.py")):
        code = module.read_text(encoding="utf-8")
        for library in ("httpx", "requests", "aiohttp", "urllib.request"):
            assert not re.search(rf"^\s*(import|from) {re.escape(library)}\b", code, re.M), (
                f"app/{module.name} imports {library}: call B3IQ through the b3iq SDK"
            )


def test_db_startup_recovery_marks_leftover_running_and_queued_briefs_failed(tmp_path: Path) -> None:
    db_path = tmp_path / "market.db"
    store1 = MarketStore(db_path)
    store1.init()
    running_brief = store1.create_brief(question="Stale running brief", include_quant_sandbox=True, model="b3os/default")
    queued_brief = store1.create_brief(question="Stale queued brief", include_quant_sandbox=False, model="b3os/default")
    store1.update_brief(queued_brief["id"], status="queued")
    done_brief = store1.create_brief(question="Completed brief", include_quant_sandbox=False, model="b3os/default")
    store1.update_brief(done_brief["id"], status="completed", completed=True, answer_markdown="All good")
    store1.close()

    # Simulate server restart opening the existing SQLite database
    store2 = MarketStore(db_path)
    store2.init()
    try:
        rec_run = store2.get_brief(running_brief["id"])
        rec_q = store2.get_brief(queued_brief["id"])
        rec_done = store2.get_brief(done_brief["id"])
        assert rec_run is not None and rec_run["status"] == "failed"
        assert rec_run["error"] == "Interrupted by server restart"
        assert rec_run["completed_at"] is not None
        assert any(ev["event_type"] == "error" and "server restart" in ev["payload"]["message"].lower() for ev in rec_run["events"])

        assert rec_q is not None and rec_q["status"] == "failed"
        assert rec_q["error"] == "Interrupted by server restart"

        assert rec_done is not None and rec_done["status"] == "completed"
        assert rec_done["error"] is None
    finally:
        store2.close()


def test_healthz_returns_503_on_db_failure_and_favicon_never_404s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _make_test_client(tmp_path)
    with client:
        fav = client.get("/favicon.ico")
        assert fav.status_code in {200, 204}

        html = client.get("/").text
        assert '<link rel="icon"' in html
        assert "Peak perp funding" in html

        # Simulate DB returning False
        monkeypatch.setattr(client.app.state.store, "health_check", lambda: False)
        r_false = client.get("/healthz")
        assert r_false.status_code == 503
        assert r_false.json()["ok"] is False
        assert r_false.json()["db"] == "error"

        # Simulate DB raising sqlite3.OperationalError
        def _boom() -> bool:
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(client.app.state.store, "health_check", _boom)
        r_err = client.get("/healthz")
        assert r_err.status_code == 503
        assert r_err.json()["ok"] is False
        assert r_err.json()["db"] == "error"


def test_brief_coordinator_sandbox_semaphore_defaults_to_two(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    store = MarketStore(settings.db_path)
    store.init()
    try:
        coord = BriefCoordinator(settings, B3IQClient(settings), store)
        assert coord._sandbox_semaphore._value == 2
    finally:
        store.close()


def test_readme_demo_badges_and_b3iq_yaml_clean() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "https://market-radar.b3iq.app" in readme
    assert "./assets/try-live-demo-dark.svg" in readme
    assert "./assets/try-live-demo-light.svg" in readme
    assert (REPO_ROOT / "assets" / "try-live-demo-dark.svg").is_file()
    assert (REPO_ROOT / "assets" / "try-live-demo-light.svg").is_file()

    manifest = (REPO_ROOT / "b3iq.yaml").read_text(encoding="utf-8")
    assert "- vision" not in manifest

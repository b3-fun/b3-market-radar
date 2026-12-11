from __future__ import annotations

import asyncio
import logging
import signal
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app import __version__
from app.b3iq_client import B3IQClient, B3IQError
from app.brief_agent import BriefCoordinator
from app.config import Settings, load_settings
from app.db import MarketStore, utc_now_iso
from app.quant import (
    USDC_ETH_ADDRESS,
    build_demo_pack_responses,
    build_funding_vs_yield_svg,
    evaluate_quant_case,
    match_cross_venue_markets,
    normalize_dexscreener,
    normalize_fx,
    normalize_hyperliquid_funding,
    normalize_kalshi_markets,
    normalize_morpho_vaults,
    normalize_polymarket_markets,
)

logger = logging.getLogger("b3_market_radar")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class ScanRequest(BaseModel):
    polymarket_limit: int = Field(default=30, ge=1, le=50)
    kalshi_limit: int = Field(default=50, ge=1, le=100)
    morpho_token: str = Field(default=USDC_ETH_ADDRESS)
    morpho_chain_id: int = Field(default=1)
    dex_query: str = Field(default="SOL/USDC", min_length=1, max_length=80)
    fx_base: str = Field(default="USD", min_length=3, max_length=3)
    fee_bps: float = Field(default=150.0, ge=0.0, le=2000.0)


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=160)
    limit: int = Field(default=10, ge=1, le=30)
    fee_bps: float = Field(default=150.0, ge=0.0, le=2000.0)


class BriefCreateRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=1000)
    include_quant_sandbox: bool = Field(default=True)
    fee_bps: float = Field(default=150.0, ge=0.0, le=2000.0)
    kelly_scale: float = Field(default=0.5, ge=0.05, le=1.0)


class RoutinePulseRequest(BaseModel):
    fx_base: str = Field(default="USD", min_length=3, max_length=3)
    market_limit: int = Field(default=20, ge=1, le=50)


def create_app(
    settings: Settings | None = None,
    client: B3IQClient | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    store = MarketStore(cfg.db_path)
    b3_client = client or B3IQClient(cfg)
    coordinator = BriefCoordinator(cfg, b3_client, store)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store.init()
        app.state.settings = cfg
        app.state.store = store
        app.state.b3iq = b3_client
        app.state.coordinator = coordinator

        loop = asyncio.get_running_loop()

        def _handle_sigterm() -> None:
            logger.info("SIGTERM received; draining b3-market-radar cleanly")

        try:
            loop.add_signal_handler(signal.SIGTERM, _handle_sigterm)
        except (NotImplementedError, RuntimeError):
            pass

        try:
            yield
        finally:
            await coordinator.shutdown()
            await b3_client.close()
            store.close()

    app = FastAPI(
        title="B3 Market Radar",
        version=__version__,
        description="Keyless prediction market divergence, Hyperliquid perps funding, Morpho yield, DEX Screener, ECB FX, and sandboxed Python quant terminal on B3IQ.",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def no_edge_cache_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "private, no-cache"
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        try:
            db_ok = bool(store.health_check())
        except Exception:
            db_ok = False
        return JSONResponse(
            status_code=200 if db_ok else 503,
            content={
                "ok": db_ok,
                "app": "b3-market-radar",
                "version": __version__,
                "db": "ok" if db_ok else "error",
                "mode": "demo" if cfg.demo_mode else "live",
                "model": cfg.b3iq_model,
            },
        )

    @app.post("/api/scan")
    async def run_live_scan(body: ScanRequest | None = None) -> JSONResponse:
        req = body or ScanRequest()
        started = time.perf_counter()

        if cfg.demo_mode:
            raw = build_demo_pack_responses()
            pack_calls = [
                {"pack": "io.b3os/polymarket", "action": "list-markets", "status": "ok", "duration_ms": 14.2, "mode": "demo"},
                {"pack": "io.b3os/kalshi", "action": "list-markets", "status": "ok", "duration_ms": 16.5, "mode": "demo"},
                {"pack": "io.b3os/hyperliquid", "action": "get-funding-rates", "status": "ok", "duration_ms": 11.4, "mode": "demo"},
                {"pack": "io.b3os/hyperliquid", "action": "get-mids", "status": "ok", "duration_ms": 9.1, "mode": "demo"},
                {"pack": "io.b3os/morpho", "action": "get-best-apy", "status": "ok", "duration_ms": 15.0, "mode": "demo"},
                {"pack": "io.b3os/dexscreener", "action": "get-boosted-tokens", "status": "ok", "duration_ms": 13.7, "mode": "demo"},
                {"pack": "io.b3os/dexscreener", "action": "search-pairs", "status": "ok", "duration_ms": 12.8, "mode": "demo"},
                {"pack": "io.b3os/frankfurter", "action": "latest-rates", "status": "ok", "duration_ms": 8.4, "mode": "demo"},
            ]
        else:
            calls: list[tuple[str, str, str, dict[str, Any]]] = [
                (
                    "polymarket_list",
                    "io.b3os/polymarket",
                    "list-markets",
                    {"limit": req.polymarket_limit, "closed": False},
                ),
                (
                    "kalshi_list",
                    "io.b3os/kalshi",
                    "list-markets",
                    {"limit": req.kalshi_limit, "status": "open"},
                ),
                ("hyperliquid_funding", "io.b3os/hyperliquid", "get-funding-rates", {}),
                ("hyperliquid_mids", "io.b3os/hyperliquid", "get-mids", {}),
                (
                    "morpho_best_apy",
                    "io.b3os/morpho",
                    "get-best-apy",
                    {
                        "tokenAddress": req.morpho_token,
                        "chainId": req.morpho_chain_id,
                        "limit": 10,
                    },
                ),
                ("dexscreener_boosted", "io.b3os/dexscreener", "get-boosted-tokens", {}),
                ("dexscreener_pairs", "io.b3os/dexscreener", "search-pairs", {"query": req.dex_query}),
                (
                    "frankfurter_fx",
                    "io.b3os/frankfurter",
                    "latest-rates",
                    {"base": req.fx_base.upper(), "symbols": ["EUR", "GBP", "JPY", "CHF"]},
                ),
            ]
            raw = {}
            pack_calls = []

            async def _call_one(key: str, pack: str, action: str, inp: dict[str, Any]) -> None:
                ref = f"{pack}/{action}"
                try:
                    if key == "hyperliquid_funding":
                        res = await b3_client.fetch_hyperliquid_funding_rates()
                    else:
                        res = await b3_client.call_action(ref, inp)
                    raw[key] = res.output
                    pack_calls.append(
                        {
                            "pack": pack,
                            "action": action,
                            "ref": res.resolved_ref,
                            "status": "ok",
                            "duration_ms": res.duration_ms,
                            "endpoint": res.endpoint,
                        }
                    )
                except B3IQError as exc:
                    pack_calls.append(
                        {
                            "pack": pack,
                            "action": action,
                            "ref": ref,
                            "status": "error",
                            "http_status": exc.status,
                            "error": f"{exc.code}: {exc.detail}",
                        }
                    )

            await asyncio.gather(*(_call_one(k, p, a, i) for k, p, a, i in calls))

            if not any(c["status"] == "ok" for c in pack_calls):
                return JSONResponse(
                    status_code=502,
                    content={
                        "error": "upstream_unavailable",
                        "message": "Unable to reach B3IQ Action Packs. Verify B3IQ_API_URL (default http://127.0.0.1:7700 inside a B3IQ sandbox) or run with DEMO_MODE=1 for offline preview.",
                        "pack_calls": pack_calls,
                    },
                )

        poly_markets = normalize_polymarket_markets(raw.get("polymarket_list"))
        kalshi_markets = normalize_kalshi_markets(raw.get("kalshi_list"))

        # Live Kalshi list-markets can be flooded by zero-volume KXMVE sports parlays.
        # When filtering leaves < 3 active Kalshi contracts, enrich with targeted macro/crypto searches.
        if not cfg.demo_mode and raw.get("kalshi_list") is not None and len(kalshi_markets) < 3:
            extra_kalshi_raw: list[Any] = []
            extra_poly_raw: list[Any] = []

            async def _enrich_kalshi(topic: str) -> None:
                try:
                    res = await b3_client.call_action("io.b3os/kalshi/search", {"query": topic, "page_size": 10})
                    extra_kalshi_raw.append(res.output)
                except B3IQError:
                    pass

            async def _enrich_poly(topic: str) -> None:
                try:
                    res = await b3_client.call_action("io.b3os/polymarket/search", {"query": topic, "limit": 10})
                    extra_poly_raw.append(res.output)
                except B3IQError:
                    pass

            await asyncio.gather(
                _enrich_kalshi("Fed"),
                _enrich_kalshi("Bitcoin"),
                _enrich_kalshi("Recession"),
                _enrich_poly("Fed"),
                _enrich_poly("Bitcoin"),
            )

            seen_k = {m["ticker"] for m in kalshi_markets}
            for payload in extra_kalshi_raw:
                for m in normalize_kalshi_markets(payload):
                    if m["ticker"] not in seen_k:
                        seen_k.add(m["ticker"])
                        kalshi_markets.append(m)
            kalshi_markets.sort(
                key=lambda m: (
                    m["volume_24h"] if m.get("volume_24h") is not None else -1.0,
                    m["volume"] if m.get("volume") is not None else -1.0,
                    m["open_interest"] if m.get("open_interest") is not None else -1.0,
                    m["series_volume"] if m.get("series_volume") is not None else -1.0,
                    m["yes_prob"],
                ),
                reverse=True,
            )
            deduped_k: list[dict[str, Any]] = []
            seen_k_titles: set[str] = set()
            for m in kalshi_markets:
                tkey = " ".join(str(m.get("title") or "").strip().lower().split())
                if tkey in seen_k_titles:
                    continue
                seen_k_titles.add(tkey)
                deduped_k.append(m)
            kalshi_markets = deduped_k

            seen_p = {m["id"] for m in poly_markets}
            for payload in extra_poly_raw:
                for m in normalize_polymarket_markets(payload):
                    if m["id"] not in seen_p:
                        seen_p.add(m["id"])
                        poly_markets.append(m)
            poly_markets.sort(
                key=lambda m: (m["volume_24h"], m["liquidity"], m["volume"]),
                reverse=True,
            )

        vaults = normalize_morpho_vaults(raw.get("morpho_best_apy"))
        best_morpho_apy = vaults[0]["net_apy_pct"] if vaults else None
        funding_rows = normalize_hyperliquid_funding(
            raw.get("hyperliquid_funding"),
            raw.get("hyperliquid_mids"),
            morpho_benchmark_apy_pct=best_morpho_apy,
        )
        dex = normalize_dexscreener(raw.get("dexscreener_boosted"), raw.get("dexscreener_pairs"))
        fx = normalize_fx(raw.get("frankfurter_fx"))
        divergences = match_cross_venue_markets(
            poly_markets,
            kalshi_markets,
            fee_bps=req.fee_bps,
        )
        chart_svg = build_funding_vs_yield_svg(funding_rows, best_morpho_apy)

        packs_ok = sum(1 for c in pack_calls if c["status"] == "ok")
        packs_failed = sum(1 for c in pack_calls if c["status"] != "ok")
        top_div = divergences[0] if divergences else None
        top_funding = funding_rows[0] if funding_rows else None
        top_vault = vaults[0] if vaults else None
        top_poly = poly_markets[0] if poly_markets else None

        snapshot = {
            "created_at": utc_now_iso(),
            "source_mode": "demo" if cfg.demo_mode else "live",
            "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
            "summary": {
                "packs_ok": packs_ok,
                "packs_failed": packs_failed,
                "polymarket_count": len(poly_markets),
                "kalshi_count": len(kalshi_markets),
                "active_markets_count": len(poly_markets) + len(kalshi_markets),
                "top_polymarket_vol_24h": top_poly["volume_24h"] if top_poly else None,
                "top_polymarket_title": top_poly["title"] if top_poly else None,
                "divergence_count": len(divergences),
                "actionable_divergences": sum(1 for d in divergences if d["net_edge_pp"] > 0),
                "top_spread_pp": top_div["abs_spread_pp"] if top_div else None,
                "top_funding_coin": top_funding["coin"] if top_funding else None,
                "top_funding_apr": top_funding["annualized_apr_pct"] if top_funding else None,
                "best_morpho_vault": top_vault["name"] if top_vault else None,
                "best_morpho_apy": top_vault["net_apy_pct"] if top_vault else None,
                "dex_boosted_count": len(dex["boosted"]),
                "dex_pairs_count": len(dex["pairs"]),
            },
            "fx": fx,
            "divergences": divergences,
            "polymarket_markets": poly_markets,
            "kalshi_markets": kalshi_markets,
            "funding": funding_rows,
            "morpho_vaults": vaults,
            "dex": dex,
            "chart_svg": chart_svg,
            "pack_calls": pack_calls,
        }
        saved = store.save_snapshot(snapshot)
        return JSONResponse(status_code=200, content=saved)

    @app.post("/api/search")
    async def search_cross_venue(body: SearchRequest) -> JSONResponse:
        if cfg.demo_mode:
            demo = build_demo_pack_responses()
            q = body.query.lower()
            poly = [m for m in normalize_polymarket_markets(demo["polymarket_list"]) if q in m["title"].lower()]
            kalshi = [m for m in normalize_kalshi_markets(demo["kalshi_list"]) if q in m["title"].lower()]
            dex = normalize_dexscreener(demo["dexscreener_boosted"], demo["dexscreener_pairs"])
            return JSONResponse(
                content={
                    "query": body.query,
                    "source_mode": "demo",
                    "divergences": match_cross_venue_markets(poly, kalshi, fee_bps=body.fee_bps),
                    "polymarket_markets": poly,
                    "kalshi_markets": kalshi,
                    "dex_pairs": dex["pairs"],
                    "errors": [],
                }
            )

        results: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []

        async def _call(key: str, ref: str, inp: dict[str, Any]) -> None:
            try:
                res = await b3_client.call_action(ref, inp)
                results[key] = res.output
            except B3IQError as exc:
                errors.append({"ref": ref, "code": exc.code, "detail": exc.detail, "status": exc.status})

        await asyncio.gather(
            _call("polymarket", "io.b3os/polymarket/search", {"query": body.query, "limit": body.limit}),
            _call("kalshi", "io.b3os/kalshi/search", {"query": body.query, "page_size": body.limit}),
            _call("dex", "io.b3os/dexscreener/search-pairs", {"query": body.query}),
        )
        if not results and errors:
            return JSONResponse(
                status_code=502,
                content={"error": "upstream_unavailable", "query": body.query, "errors": errors},
            )

        poly = normalize_polymarket_markets(results.get("polymarket"))
        kalshi = normalize_kalshi_markets(results.get("kalshi"))
        dex = normalize_dexscreener(None, results.get("dex"))
        return JSONResponse(
            content={
                "query": body.query,
                "source_mode": "live",
                "divergences": match_cross_venue_markets(poly, kalshi, fee_bps=body.fee_bps),
                "polymarket_markets": poly,
                "kalshi_markets": kalshi,
                "dex_pairs": dex["pairs"],
                "errors": errors,
            }
        )

    @app.post("/api/routine/pulse")
    async def trigger_market_pulse_routine(body: RoutinePulseRequest | None = None) -> JSONResponse:
        req = body or RoutinePulseRequest()
        if cfg.demo_mode:
            return JSONResponse(
                content={
                    "routine": "market-pulse",
                    "status": "succeeded",
                    "source_mode": "demo",
                    "output": {"note": "Demo mode routine simulation"},
                }
            )
        try:
            run = await b3_client.run_routine(
                "market-pulse",
                {"fx_base": req.fx_base.upper(), "market_limit": req.market_limit},
                wait_s=30,
            )
            return JSONResponse(content=run)
        except B3IQError as exc:
            return JSONResponse(status_code=exc.status if 400 <= exc.status < 600 else 502, content=exc.to_dict())

    @app.get("/api/snapshots")
    async def list_snapshots(limit: int = Query(default=25, ge=1, le=100)) -> dict[str, Any]:
        return {
            "snapshots": store.list_snapshots(limit=limit),
            "drift": store.get_drift_series(limit=limit),
        }

    @app.get("/api/snapshots/latest")
    async def get_latest_snapshot() -> dict[str, Any]:
        snap = store.get_latest_snapshot()
        return {"snapshot": snap, "drift": store.get_drift_series(limit=24)}

    @app.get("/api/snapshots/{snapshot_id}")
    async def get_snapshot(snapshot_id: str) -> dict[str, Any]:
        snap = store.get_snapshot(snapshot_id)
        if not snap:
            raise HTTPException(status_code=404, detail=f"Snapshot {snapshot_id} not found")
        return snap

    @app.post("/api/briefs", status_code=201)
    async def create_brief(body: BriefCreateRequest) -> dict[str, Any]:
        brief = coordinator.start_brief(
            question=body.question,
            include_quant_sandbox=body.include_quant_sandbox,
            fee_bps=body.fee_bps,
            kelly_scale=body.kelly_scale,
        )
        return {
            "id": brief["id"],
            "status": brief["status"],
            "created_at": brief["created_at"],
            "stream_url": f"./api/briefs/{brief['id']}/stream",
            "brief": brief,
        }

    @app.get("/api/briefs/{brief_id}/stream")
    async def stream_brief(brief_id: str) -> StreamingResponse:
        if not store.get_brief(brief_id):
            raise HTTPException(status_code=404, detail=f"Brief {brief_id} not found")
        return StreamingResponse(
            coordinator.stream_events(brief_id),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "private, no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/briefs")
    async def list_briefs(limit: int = Query(default=25, ge=1, le=100)) -> dict[str, Any]:
        return {"briefs": store.list_briefs(limit=limit)}

    @app.get("/api/briefs/{brief_id}")
    async def get_brief(brief_id: str) -> dict[str, Any]:
        brief = store.get_brief(brief_id)
        if not brief:
            raise HTTPException(status_code=404, detail=f"Brief {brief_id} not found")
        return brief

    @app.post("/api/eval")
    async def run_eval_case(payload: dict[str, Any]) -> JSONResponse:
        try:
            result = evaluate_quant_case(payload)
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return JSONResponse(content=result)

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/b3iq-ui.css")
    async def b3iq_ui_css() -> FileResponse:
        return FileResponse(STATIC_DIR / "b3iq-ui.css", media_type="text/css; charset=utf-8")

    @app.get("/manrope.woff2")
    async def manrope_woff2() -> FileResponse:
        return FileResponse(STATIC_DIR / "manrope.woff2", media_type="font/woff2")

    @app.get("/geist-mono.woff2")
    async def geist_mono_woff2() -> FileResponse:
        return FileResponse(STATIC_DIR / "geist-mono.woff2", media_type="font/woff2")

    @app.get("/styles.css")
    async def styles_css() -> FileResponse:
        return FileResponse(STATIC_DIR / "styles.css", media_type="text/css; charset=utf-8")

    @app.get("/app.js")
    async def app_js() -> FileResponse:
        return FileResponse(STATIC_DIR / "app.js", media_type="application/javascript; charset=utf-8")

    return app


app = create_app()

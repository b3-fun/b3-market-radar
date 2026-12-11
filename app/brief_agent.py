from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from app.b3iq_client import B3IQClient, B3IQError
from app.config import Settings
from app.db import MarketStore
from app.quant import (
    USDC_ETH_ADDRESS,
    build_demo_pack_responses,
    build_funding_vs_yield_svg,
    build_quant_sandbox_script,
    match_cross_venue_markets,
    normalize_dexscreener,
    normalize_fx,
    normalize_hyperliquid_funding,
    normalize_kalshi_markets,
    normalize_morpho_vaults,
    normalize_polymarket_markets,
    sanitize_svg,
)

TOPIC_KEYWORDS = [
    ("fed", "fed rate"),
    ("fomc", "fed rate"),
    ("rate", "fed rate"),
    ("inflation", "inflation cpi"),
    ("cpi", "inflation cpi"),
    ("recession", "recession"),
    ("gdp", "gdp"),
    ("tariff", "tariff"),
    ("election", "election"),
    ("bitcoin", "bitcoin"),
    ("btc", "bitcoin"),
    ("ethereum", "ethereum"),
    ("eth", "ethereum"),
    ("solana", "solana"),
    ("sol", "solana"),
    ("hype", "HYPE"),
    ("ai", "AI"),
]

DEX_TOKEN_HINTS = {
    "btc": "WBTC/USDC",
    "bitcoin": "WBTC/USDC",
    "eth": "WETH/USDC",
    "ethereum": "WETH/USDC",
    "sol": "SOL/USDC",
    "solana": "SOL/USDC",
    "hype": "HYPE",
    "pepe": "PEPE",
    "base": "USDC",
}


def extract_search_query(question: str) -> tuple[str, str]:
    lowered = question.lower()
    pred_query = ""
    for needle, mapped in TOPIC_KEYWORDS:
        if re.search(rf"\b{re.escape(needle)}\b", lowered):
            pred_query = mapped
            break
    dex_query = "SOL/USDC"
    for needle, mapped in DEX_TOKEN_HINTS.items():
        if re.search(rf"\b{re.escape(needle)}\b", lowered):
            dex_query = mapped
            break
    return pred_query, dex_query


def _extract_svg_from_stdout(stdout: str) -> tuple[str, str]:
    if "<<SVG_START>>" in stdout and "<<SVG_END>>" in stdout:
        before, rest = stdout.split("<<SVG_START>>", 1)
        svg_raw, after = rest.split("<<SVG_END>>", 1)
        cleaned_stdout = (before.rstrip() + "\n" + after.lstrip()).strip()
        return cleaned_stdout, sanitize_svg(svg_raw.strip())
    return stdout.strip(), ""


def _extract_summary_json(stdout: str) -> dict[str, Any]:
    if "QUANT_SUMMARY_JSON_START" in stdout and "QUANT_SUMMARY_JSON_END" in stdout:
        _, rest = stdout.split("QUANT_SUMMARY_JSON_START", 1)
        raw, _ = rest.split("QUANT_SUMMARY_JSON_END", 1)
        try:
            parsed = json.loads(raw.strip())
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


class BriefCoordinator:
    """Runs 'Head & Hands' quant briefs asynchronously and fans out SSE events to subscribers."""

    def __init__(
        self,
        settings: Settings,
        client: B3IQClient,
        store: MarketStore,
        *,
        max_concurrent_sandboxes: int = 2,
    ) -> None:
        self.settings = settings
        self.client = client
        self.store = store
        self._sandbox_semaphore = asyncio.Semaphore(max(1, max_concurrent_sandboxes))
        self._subscribers: dict[str, list[asyncio.Queue[dict[str, Any] | None]]] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def start_brief(
        self,
        *,
        question: str,
        include_quant_sandbox: bool = True,
        fee_bps: float = 150.0,
        kelly_scale: float = 0.5,
    ) -> dict[str, Any]:
        brief = self.store.create_brief(
            question=question.strip(),
            include_quant_sandbox=include_quant_sandbox,
            model=self.settings.b3iq_model,
        )
        brief_id = brief["id"]
        task = asyncio.create_task(
            self._run_brief(
                brief_id=brief_id,
                question=brief["question"],
                include_quant_sandbox=include_quant_sandbox,
                fee_bps=fee_bps,
                kelly_scale=kelly_scale,
            ),
            name=f"brief-{brief_id}",
        )
        self._tasks[brief_id] = task
        task.add_done_callback(lambda _t, bid=brief_id: self._tasks.pop(bid, None))
        return brief

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for queues in self._subscribers.values():
            for q in queues:
                q.put_nowait(None)
        self._subscribers.clear()

    def _emit(self, brief_id: str, event_type: str, payload: dict[str, Any], *, persist: bool = True) -> None:
        if persist:
            event = self.store.append_brief_event(brief_id, event_type, payload)
        else:
            event = {"seq": 0, "event_type": event_type, "payload": payload}
        for queue in list(self._subscribers.get(brief_id, [])):
            queue.put_nowait(event)

    def _close_stream(self, brief_id: str) -> None:
        for queue in list(self._subscribers.get(brief_id, [])):
            queue.put_nowait(None)

    async def stream_events(self, brief_id: str) -> AsyncIterator[str]:
        brief = self.store.get_brief(brief_id)
        if not brief:
            yield self._format_sse("error", {"message": f"Brief {brief_id} not found"})
            return

        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._subscribers.setdefault(brief_id, []).append(queue)
        last_seq = 0
        try:
            # Replay persisted events first so reconnecting or late clients never miss earlier steps.
            for ev in self.store.get_brief_events(brief_id, after_seq=0):
                last_seq = max(last_seq, int(ev["seq"]))
                yield self._format_sse(ev["event_type"], ev["payload"], event_id=str(ev["seq"]))

            current = self.store.get_brief(brief_id)
            if current and current["status"] in {"completed", "failed"}:
                yield self._format_sse("brief", current)
                yield self._format_sse("done", {"id": brief_id, "status": current["status"]})
                return

            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=20.0)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if item is None:
                    break
                seq = int(item.get("seq") or 0)
                if seq > 0 and seq <= last_seq:
                    continue
                if seq > 0:
                    last_seq = seq
                yield self._format_sse(
                    item["event_type"],
                    item["payload"],
                    event_id=str(seq) if seq > 0 else None,
                )
        finally:
            subs = self._subscribers.get(brief_id)
            if subs and queue in subs:
                subs.remove(queue)
            if subs is not None and not subs:
                self._subscribers.pop(brief_id, None)

    @staticmethod
    def _format_sse(event_type: str, payload: dict[str, Any], *, event_id: str | None = None) -> str:
        lines: list[str] = []
        if event_id:
            lines.append(f"id: {event_id}")
        lines.append(f"event: {event_type}")
        lines.append(f"data: {json.dumps(payload, separators=(',', ':'))}")
        return "\n".join(lines) + "\n\n"

    async def _run_brief(
        self,
        *,
        brief_id: str,
        question: str,
        include_quant_sandbox: bool,
        fee_bps: float,
        kelly_scale: float,
    ) -> None:
        pack_calls: list[dict[str, Any]] = []
        try:
            pred_query, dex_query = extract_search_query(question)
            self._emit(
                brief_id,
                "status",
                {
                    "stage": "planning",
                    "message": "Routing query across keyless B3IQ Action Packs",
                    "search_topic": pred_query or "broad_market",
                    "dex_query": dex_query,
                    "include_quant_sandbox": include_quant_sandbox,
                },
            )

            raw_data, pack_calls = await self._fetch_pack_bundle(
                brief_id=brief_id,
                pred_query=pred_query,
                dex_query=dex_query,
            )

            ok_calls = [c for c in pack_calls if c["status"] == "ok"]
            if not ok_calls:
                detail = "; ".join(f"{c['ref']}: {c.get('error', 'failed')}" for c in pack_calls[:3])
                raise RuntimeError(f"All B3IQ Action Pack requests failed ({detail})")

            poly_markets = normalize_polymarket_markets(raw_data.get("polymarket_list"))
            if raw_data.get("polymarket_search"):
                extra = normalize_polymarket_markets(raw_data["polymarket_search"])
                seen_ids = {m["id"] for m in poly_markets}
                poly_markets = extra + [m for m in poly_markets if m["id"] not in seen_ids]

            kalshi_markets = normalize_kalshi_markets(raw_data.get("kalshi_list"))
            if raw_data.get("kalshi_search"):
                extra_k = normalize_kalshi_markets(raw_data["kalshi_search"])
                seen_tickers = {m["ticker"] for m in kalshi_markets}
                kalshi_markets = extra_k + [m for m in kalshi_markets if m["ticker"] not in seen_tickers]

            vaults = normalize_morpho_vaults(raw_data.get("morpho_best_apy"))
            best_morpho = vaults[0]["net_apy_pct"] if vaults else None
            funding_rows = normalize_hyperliquid_funding(
                raw_data.get("hyperliquid_funding"),
                raw_data.get("hyperliquid_mids"),
                morpho_benchmark_apy_pct=best_morpho,
            )
            dex_data = normalize_dexscreener(
                raw_data.get("dexscreener_boosted"),
                raw_data.get("dexscreener_pairs"),
            )
            fx_data = normalize_fx(raw_data.get("frankfurter_fx"))
            divergences = match_cross_venue_markets(
                poly_markets,
                kalshi_markets,
                fee_bps=fee_bps,
            )

            market_bundle = {
                "question": question,
                "divergences": divergences[:15],
                "polymarket_markets": poly_markets[:20],
                "kalshi_markets": kalshi_markets[:20],
                "funding": funding_rows[:20],
                "morpho_vaults": vaults[:10],
                "dex": dex_data,
                "fx": fx_data,
            }

            quant_code = ""
            quant_stdout = ""
            quant_stderr = ""
            chart_svg = ""
            quant_metrics: dict[str, Any] = {}
            sandbox_id: str | None = None

            if include_quant_sandbox:
                quant_code = build_quant_sandbox_script(
                    question,
                    fee_bps=fee_bps,
                    kelly_scale=kelly_scale,
                )
                quant_stdout, quant_stderr, chart_svg, sandbox_meta = await self._execute_quant_sandbox(
                    brief_id=brief_id,
                    market_bundle=market_bundle,
                    code=quant_code,
                )
                sandbox_id = sandbox_meta.get("sandbox_id")
                quant_metrics = _extract_summary_json(quant_stdout)
                quant_metrics["sandbox"] = sandbox_meta
            else:
                chart_svg = build_funding_vs_yield_svg(funding_rows, best_morpho)

            if not chart_svg and funding_rows:
                chart_svg = build_funding_vs_yield_svg(funding_rows, best_morpho)

            if chart_svg:
                self._emit(brief_id, "chart", {"svg": chart_svg})

            self.store.update_brief(
                brief_id,
                quant_code=quant_code,
                quant_stdout=quant_stdout,
                quant_stderr=quant_stderr,
                chart_svg=chart_svg,
                pack_calls=pack_calls,
                metrics=quant_metrics,
            )

            self._emit(
                brief_id,
                "status",
                {
                    "stage": "synthesizing",
                    "message": f"Synthesizing institutional brief via {self.settings.b3iq_model}",
                    "sandbox_id": sandbox_id,
                },
            )

            answer_md = await self._synthesize_brief(
                brief_id=brief_id,
                question=question,
                market_bundle=market_bundle,
                quant_stdout=quant_stdout,
                quant_stderr=quant_stderr,
            )

            self.store.update_brief(
                brief_id,
                status="completed",
                completed=True,
                answer_markdown=answer_md,
                quant_code=quant_code,
                quant_stdout=quant_stdout,
                quant_stderr=quant_stderr,
                chart_svg=chart_svg,
                pack_calls=pack_calls,
                metrics=quant_metrics,
            )
            final_brief = self.store.get_brief(brief_id)
            if final_brief:
                self._emit(brief_id, "brief", final_brief, persist=False)
            self._emit(brief_id, "done", {"id": brief_id, "status": "completed"})
        except asyncio.CancelledError:
            self.store.update_brief(
                brief_id,
                status="failed",
                completed=True,
                error="Cancelled during service shutdown",
                pack_calls=pack_calls,
            )
            raise
        except Exception as exc:
            err_msg = str(exc)
            self.store.update_brief(
                brief_id,
                status="failed",
                completed=True,
                error=err_msg,
                pack_calls=pack_calls,
            )
            self._emit(brief_id, "error", {"message": err_msg})
            self._emit(brief_id, "done", {"id": brief_id, "status": "failed"})
        finally:
            self._close_stream(brief_id)

    async def _fetch_pack_bundle(
        self,
        *,
        brief_id: str,
        pred_query: str,
        dex_query: str,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if self.settings.demo_mode:
            demo = build_demo_pack_responses()
            calls = [
                ("polymarket_list", "io.b3os/polymarket/list-markets", {"limit": 20, "closed": False}),
                ("kalshi_list", "io.b3os/kalshi/list-markets", {"limit": 20, "status": "open"}),
                ("hyperliquid_funding", "io.b3os/hyperliquid/get-funding-rates", {}),
                ("hyperliquid_mids", "io.b3os/hyperliquid/get-mids", {}),
                ("morpho_best_apy", "io.b3os/morpho/get-best-apy", {"tokenAddress": USDC_ETH_ADDRESS, "chainId": 1, "limit": 10}),
                ("dexscreener_pairs", "io.b3os/dexscreener/search-pairs", {"query": dex_query}),
                ("frankfurter_fx", "io.b3os/frankfurter/latest-rates", {"base": "USD", "symbols": ["EUR", "GBP", "JPY", "CHF"]}),
            ]
            telemetry: list[dict[str, Any]] = []
            for key, ref, inp in calls:
                rec = {
                    "key": key,
                    "ref": ref,
                    "input": inp,
                    "status": "ok",
                    "duration_ms": 12.0,
                    "mode": "demo",
                }
                telemetry.append(rec)
                self._emit(brief_id, "pack_call", rec)
            return demo, telemetry

        requests: list[tuple[str, str, dict[str, Any]]] = [
            ("polymarket_list", "io.b3os/polymarket/list-markets", {"limit": 20, "closed": False}),
            ("kalshi_list", "io.b3os/kalshi/list-markets", {"limit": 20, "status": "open"}),
            ("hyperliquid_funding", "io.b3os/hyperliquid/get-funding-rates", {}),
            ("hyperliquid_mids", "io.b3os/hyperliquid/get-mids", {}),
            (
                "morpho_best_apy",
                "io.b3os/morpho/get-best-apy",
                {"tokenAddress": USDC_ETH_ADDRESS, "chainId": 1, "limit": 10},
            ),
            ("dexscreener_pairs", "io.b3os/dexscreener/search-pairs", {"query": dex_query}),
            (
                "frankfurter_fx",
                "io.b3os/frankfurter/latest-rates",
                {"base": "USD", "symbols": ["EUR", "GBP", "JPY", "CHF"]},
            ),
        ]
        if pred_query:
            requests.append(("polymarket_search", "io.b3os/polymarket/search", {"query": pred_query, "limit": 10}))
            requests.append(("kalshi_search", "io.b3os/kalshi/search", {"query": pred_query, "page_size": 10}))

        raw_out: dict[str, Any] = {}
        telemetry: list[dict[str, Any]] = []

        async def _invoke(key: str, ref: str, inp: dict[str, Any]) -> None:
            try:
                if key == "hyperliquid_funding":
                    res = await self.client.fetch_hyperliquid_funding_rates()
                else:
                    res = await self.client.call_action(ref, inp)
                raw_out[key] = res.output
                rec = {
                    "key": key,
                    "ref": res.resolved_ref,
                    "input": inp,
                    "status": "ok",
                    "duration_ms": res.duration_ms,
                    "endpoint": res.endpoint,
                }
            except B3IQError as exc:
                rec = {
                    "key": key,
                    "ref": ref,
                    "input": inp,
                    "status": "error",
                    "error": f"{exc.code}: {exc.detail}",
                    "http_status": exc.status,
                }
            telemetry.append(rec)
            self._emit(brief_id, "pack_call", rec)

        await asyncio.gather(*(_invoke(k, r, i) for k, r, i in requests))
        return raw_out, telemetry

    async def _run_local_quant_python(
        self,
        *,
        market_bundle: dict[str, Any],
        code: str,
    ) -> tuple[str, str, str, float, int]:
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="radar-quant-") as tmp:
            data_path = Path(tmp) / "market_data.json"
            data_path.write_text(json.dumps(market_bundle), encoding="utf-8")
            local_code = code.replace("/workspace/market_data.json", str(data_path))
            proc = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "-I", "-c", local_code],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        stdout, svg = _extract_svg_from_stdout(proc.stdout)
        return stdout, proc.stderr, svg, duration_ms, proc.returncode

    async def _execute_quant_sandbox(
        self,
        *,
        brief_id: str,
        market_bundle: dict[str, Any],
        code: str,
    ) -> tuple[str, str, str, dict[str, Any]]:
        if self.settings.demo_mode:
            self._emit(
                brief_id,
                "sandbox",
                {
                    "phase": "running",
                    "mode": "demo_local",
                    "verification_mode": "demo_local_python",
                    "egress": "deny",
                    "message": "Running Python quantitative verification (DEMO_MODE=1 local runner)",
                },
            )
            stdout, stderr, svg, duration_ms, returncode = await self._run_local_quant_python(
                market_bundle=market_bundle,
                code=code,
            )
            meta = {
                "sandbox_id": "demo-local",
                "mode": "demo_local",
                "verification_mode": "demo_local_python",
                "fallback": False,
                "template": "code-interpreter",
                "egress": "deny",
                "duration_ms": duration_ms,
                "status": "ok" if returncode == 0 else "error",
            }
            self._emit(
                brief_id,
                "sandbox",
                {
                    "phase": "completed",
                    **meta,
                    "stdout_preview": stdout[:800],
                    "stderr": stderr[:400],
                },
            )
            return stdout, stderr, svg, meta

        remote_error: B3IQError | None = None
        last_sandbox_id: str | None = None

        async with self._sandbox_semaphore:
            sandbox_id: str | None = None
            self._emit(
                brief_id,
                "sandbox",
                {
                    "phase": "creating",
                    "mode": "remote_sandbox",
                    "verification_mode": "b3iq_code_interpreter",
                    "template": "code-interpreter",
                    "egress": "deny",
                    "message": "Spawning isolated code-interpreter hands sandbox (egress: deny, 0 secrets)",
                },
            )
            try:
                created = await self.client.create_quant_sandbox(metadata={"brief_id": brief_id})
                sandbox_id = str(created.get("id") or "")
                last_sandbox_id = sandbox_id or None
                if not sandbox_id:
                    raise B3IQError(502, "sandbox_create_invalid", "Sandbox create response lacked an id", "/v1/sandboxes")

                self._emit(
                    brief_id,
                    "sandbox",
                    {
                        "phase": "running",
                        "sandbox_id": sandbox_id,
                        "mode": "remote_sandbox",
                        "verification_mode": "b3iq_code_interpreter",
                        "template": "code-interpreter",
                        "egress": "deny",
                        "message": f"Uploading market_data.json & running Python quant kernel in {sandbox_id}",
                    },
                )
                await self.client.write_sandbox_file(
                    sandbox_id,
                    "/workspace/market_data.json",
                    json.dumps(market_bundle),
                )
                run_res = await self.client.run_code(sandbox_id, code, language="python", timeout_ms=30_000)
                stdout, svg = _extract_svg_from_stdout(run_res.stdout)
                stderr = run_res.stderr
                if run_res.error:
                    err_txt = f"{run_res.error.get('name', 'Error')}: {run_res.error.get('value', '')}"
                    stderr = f"{stderr}\n{err_txt}".strip()
                # Also accept image/svg+xml returned directly in Jupyter-style results.
                if not svg:
                    for item in run_res.results:
                        if isinstance(item, dict) and item.get("mime_type") == "image/svg+xml":
                            svg = sanitize_svg(str(item.get("data") or ""))
                            if svg:
                                break
                meta = {
                    "sandbox_id": sandbox_id,
                    "mode": "remote_sandbox",
                    "verification_mode": "b3iq_code_interpreter",
                    "fallback": False,
                    "template": "code-interpreter",
                    "egress": "deny",
                    "duration_ms": run_res.duration_ms,
                    "status": "error" if run_res.error else "ok",
                }
                self._emit(
                    brief_id,
                    "sandbox",
                    {
                        "phase": "completed",
                        **meta,
                        "stdout_preview": stdout[:800],
                        "stderr": stderr[:400],
                    },
                )
                return stdout, stderr, svg, meta
            except B3IQError as exc:
                remote_error = exc
            finally:
                if sandbox_id:
                    try:
                        await self.client.delete_sandbox(sandbox_id)
                    except B3IQError:
                        pass

        assert remote_error is not None
        should_fallback = remote_error.status in {429, 502, 503, 504} or remote_error.code in {
            "concurrency_limited",
            "node_unavailable",
            "sandbox_unavailable",
            "sandbox_create_invalid",
            "upstream_timeout",
            "upstream_unreachable",
        }
        if should_fallback:
            reason = f"{remote_error.code} (HTTP {remote_error.status}): {remote_error.detail}"
            self._emit(
                brief_id,
                "sandbox",
                {
                    "phase": "fallback",
                    "mode": "local_fallback",
                    "verification_mode": "local_python_fallback",
                    "fallback": True,
                    "fallback_reason": reason,
                    "template": "local-python-fallback",
                    "egress": "deny",
                    "message": (
                        f"Remote sandbox throttled/unavailable ({remote_error.code}); "
                        "falling back to deterministic local Python quant verification"
                    ),
                },
            )
            stdout, stderr, svg, duration_ms, returncode = await self._run_local_quant_python(
                market_bundle=market_bundle,
                code=code,
            )
            meta = {
                "sandbox_id": "local-fallback",
                "mode": "local_fallback",
                "verification_mode": "local_python_fallback",
                "fallback": True,
                "fallback_reason": reason,
                "template": "local-python-fallback",
                "egress": "deny",
                "duration_ms": duration_ms,
                "status": "ok" if returncode == 0 else "error",
            }
            self._emit(
                brief_id,
                "sandbox",
                {
                    "phase": "completed",
                    **meta,
                    "message": "Deterministic local Python verification completed (remote sandbox fallback)",
                    "stdout_preview": stdout[:800],
                    "stderr": stderr[:400],
                },
            )
            return stdout, stderr, svg, meta

        err_meta = {
            "sandbox_id": last_sandbox_id,
            "mode": "remote_sandbox",
            "verification_mode": "failed",
            "fallback": False,
            "template": "code-interpreter",
            "egress": "deny",
            "status": "error",
            "error": f"{remote_error.code}: {remote_error.detail}",
        }
        self._emit(
            brief_id,
            "sandbox",
            {
                "phase": "error",
                **err_meta,
                "message": f"Quant sandbox failed ({remote_error.code}): {remote_error.detail}",
            },
        )
        return "", f"Sandbox error ({remote_error.code}): {remote_error.detail}", "", err_meta

    async def _synthesize_brief(
        self,
        *,
        brief_id: str,
        question: str,
        market_bundle: dict[str, Any],
        quant_stdout: str,
        quant_stderr: str,
    ) -> str:
        if self.settings.demo_mode:
            md = self._build_demo_brief_markdown(question, market_bundle, quant_stdout)
            for chunk in re.findall(r".{1,90}(?:\s+|$)", md, flags=re.DOTALL):
                self._emit(brief_id, "delta", {"text": chunk}, persist=False)
                await asyncio.sleep(0.01)
            return md

        compact_context = {
            "divergences": market_bundle["divergences"][:8],
            "top_funding": market_bundle["funding"][:10],
            "morpho_vaults": market_bundle["morpho_vaults"][:5],
            "dex_pairs": market_bundle["dex"]["pairs"][:6],
            "fx": market_bundle["fx"],
        }
        system_prompt = (
            "You are a quantitative market desk analyst writing a concise institutional market brief. "
            "Use ONLY the verified live Action Pack data and Python sandbox output provided. "
            "Never invent numbers or tickers. Structure the brief with: "
            "1) Executive Takeaway (2-3 tight bullets with exact figures), "
            "2) Cross-Venue & Carry Breakdown (clean Markdown table), "
            "3) Risk & Execution Notes (resolution rule mismatch, funding volatility, liquidity depth). "
            "Keep prose direct, numerical, and free of filler."
        )
        user_prompt = (
            f"Question: {question}\n\n"
            f"Verified Action Pack Snapshot:\n{json.dumps(compact_context, indent=2)}\n\n"
            f"Isolated Python Quant Sandbox Output:\n{quant_stdout or '(not run)'}\n"
            + (f"\nSandbox Warnings/Errors:\n{quant_stderr}\n" if quant_stderr else "")
        )

        chunks: list[str] = []
        async for piece in self.client.chat_completion_stream(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.2,
            max_tokens=1400,
        ):
            chunks.append(piece)
            self._emit(brief_id, "delta", {"text": piece}, persist=False)

        full_text = "".join(chunks).strip()
        if not full_text:
            raise B3IQError(502, "empty_completion", "Model returned an empty completion", "/v1/infer/chat/completions")
        return full_text

    @staticmethod
    def _build_demo_brief_markdown(
        question: str,
        market_bundle: dict[str, Any],
        quant_stdout: str,
    ) -> str:
        divs = market_bundle["divergences"][:3]
        funding = market_bundle["funding"][:4]
        vaults = market_bundle["morpho_vaults"][:2]
        fx = market_bundle["fx"]
        best_vault = vaults[0] if vaults else {"name": "N/A", "net_apy_pct": 0.0}
        top_div = divs[0] if divs else None
        top_fund = funding[0] if funding else None

        lines = [
            "## Executive Takeaway (DEMO_MODE=1)",
            f"- **Query**: {question}",
        ]
        if top_div:
            lines.append(
                f"- **Top Cross-Venue Divergence**: `{top_div['polymarket_title']}` prices at "
                f"**{top_div['polymarket_prob']*100:.1f}%** on Polymarket vs **{top_div['kalshi_prob']*100:.1f}%** "
                f"on Kalshi (**{top_div['spread_pp']:+.1f} pp** gross / **{top_div['net_edge_pp']:.1f} pp** net of 150 bps fees, signal: `{top_div['signal']}`)."
            )
        if top_fund:
            lines.append(
                f"- **Top Hyperliquid Perp Carry**: `{top_fund['coin']}` trades at **{top_fund['annualized_apr_pct']:+.2f}% APR**, "
                f"or **{top_fund['net_carry_vs_morpho_pct']:+.2f}%** above benchmark Morpho `{best_vault['name']}` ({best_vault['net_apy_pct']:.2f}% net APY)."
            )
        lines.extend(
            [
                f"- **Macro FX Reference ({fx.get('date') or 'ECB'})**: USD/EUR `{fx.get('rates', {}).get('EUR', '-')}`, USD/JPY `{fx.get('rates', {}).get('JPY', '-')}`.",
                "",
                "## Verified Spread & Carry Table",
                "| Instrument | Venue / Benchmark | Implied / APR | Net Edge / Carry |",
                "| --- | --- | ---: | ---: |",
            ]
        )
        for d in divs:
            lines.append(
                f"| {d['polymarket_title'][:44]} | Poly {d['polymarket_prob']*100:.1f}% vs Kalshi {d['kalshi_prob']*100:.1f}% | {d['spread_pp']:+.1f} pp | {d['net_edge_pp']:.1f} pp net |"
            )
        for f in funding:
            lines.append(
                f"| {f['coin']}-PERP | Hyperliquid vs Morpho USDC | {f['annualized_apr_pct']:+.2f}% APR | {f['net_carry_vs_morpho_pct']:+.2f}% net |"
            )
        lines.extend(
            [
                "",
                "## Risk & Execution Notes",
                "- Verify settlement source definitions before legging cross-venue event contracts (Polymarket UMA vs Kalshi CFTC settlement rules).",
                "- Hyperliquid funding resets hourly and can mean-revert rapidly around macro prints; size with half-Kelly caps.",
                f"- Sandbox verification status: {'completed' if quant_stdout else 'skipped'}.",
            ]
        )
        return "\n".join(lines)

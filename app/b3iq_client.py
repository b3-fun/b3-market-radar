from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from app.config import Settings

DEFAULT_ACTION_MAJOR = "1"
RETRYABLE_STATUS_CODES = {429, 503}
MAX_RETRY_AFTER_S = 5.0
MAJOR_HYPERLIQUID_COINS: tuple[str, ...] = (
    "BTC",
    "ETH",
    "SOL",
    "DOGE",
    "XRP",
    "ARB",
    "SUI",
    "AVAX",
    "LINK",
    "AAVE",
    "OP",
    "LTC",
)
NON_ROUTE_404_CODES = {
    "action_not_found",
    "pack_not_found",
    "resource_not_found",
    "not_found",
}


class B3IQError(Exception):
    """Structured error raised when a B3IQ API call fails."""

    def __init__(
        self,
        status: int,
        code: str,
        detail: str,
        endpoint: str,
    ) -> None:
        super().__init__(f"{code} ({status}) on {endpoint}: {detail}")
        self.status = status
        self.code = code
        self.detail = detail
        self.endpoint = endpoint

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "code": self.code,
            "detail": self.detail,
            "endpoint": self.endpoint,
        }


@dataclass
class ActionCallResult:
    ref: str
    resolved_ref: str
    output: Any
    duration_ms: float
    upstream_status: int | None = None
    endpoint: str = "/v1/actions/call"


@dataclass
class ChatResult:
    content: str
    model: str
    duration_ms: float
    usage: dict[str, Any] = field(default_factory=dict)


@dataclass
class CodeRunResult:
    stdout: str
    stderr: str
    results: list[dict[str, Any]]
    error: dict[str, Any] | None
    duration_ms: float


def normalize_action_ref(ref: str) -> str:
    """Ensure `<namespace>/<pack>/<action>` carries a `@version` suffix per B3IQ ActionRef."""
    cleaned = ref.strip()
    if "@" in cleaned:
        return cleaned
    return f"{cleaned}@{DEFAULT_ACTION_MAJOR}"


def _extract_error(response: httpx.Response) -> tuple[str, str]:
    try:
        payload = response.json()
    except ValueError:
        text = response.text.strip()
        return f"http_{response.status_code}", (text[:300] or response.reason_phrase)

    if isinstance(payload, dict):
        if isinstance(payload.get("error"), dict):
            err = payload["error"]
            code = str(err.get("code") or err.get("type") or f"http_{response.status_code}")
            detail = str(err.get("message") or err.get("detail") or response.reason_phrase)
            return code, detail
        code = str(payload.get("code") or f"http_{response.status_code}")
        detail = str(
            payload.get("detail")
            or payload.get("message")
            or payload.get("error")
            or response.reason_phrase
        )
        return code, detail
    return f"http_{response.status_code}", str(payload)[:300]


class B3IQClient:
    """Async HTTP client for the in-sandbox (http://127.0.0.1:7700) and remote B3IQ API."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient | None = None,
        *,
        max_retries: int | None = None,
        retry_base_delay_s: float | None = None,
        retry_max_delay_s: float | None = None,
    ) -> None:
        self.settings = settings
        self.base_url = settings.b3iq_api_url.rstrip("/")
        self.max_retries = max(0, settings.retry_max_attempts if max_retries is None else max_retries)
        self.retry_base_delay_s = max(
            0.0,
            settings.retry_base_delay_s if retry_base_delay_s is None else retry_base_delay_s,
        )
        self.retry_max_delay_s = min(
            MAX_RETRY_AFTER_S,
            max(0.0, settings.retry_max_delay_s if retry_max_delay_s is None else retry_max_delay_s),
        )
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(settings.request_timeout_s, connect=10.0),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )

    def _compute_retry_delay(self, attempt: int, retry_after_header: str | None) -> float:
        cap = self.retry_max_delay_s
        if retry_after_header:
            raw = retry_after_header.strip()
            try:
                seconds = float(raw)
                if seconds >= 0:
                    return min(seconds, cap)
            except ValueError:
                try:
                    dt = parsedate_to_datetime(raw)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    delta = (dt - datetime.now(timezone.utc)).total_seconds()
                    return min(max(0.0, delta), cap)
                except (TypeError, ValueError):
                    pass
        return min(self.retry_base_delay_s * (2**attempt), cap)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _headers(
        self,
        *,
        content_type: str | None = "application/json",
        require_bearer_placeholder: bool = False,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        if self.settings.has_explicit_api_key:
            headers["Authorization"] = f"Bearer {self.settings.b3iq_api_key.strip()}"
        elif require_bearer_placeholder:
            headers["Authorization"] = "Bearer in-sandbox"
        if extra:
            headers.update(extra)
        return headers

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        raw_body: bytes | None = None,
        content_type: str | None = "application/json",
        timeout_s: float | None = None,
        require_bearer_placeholder: bool = False,
    ) -> Any:
        headers = self._headers(
            content_type=content_type,
            require_bearer_placeholder=require_bearer_placeholder,
        )
        attempt = 0
        while True:
            try:
                response = await self._client.request(
                    method,
                    path,
                    json=json_body if raw_body is None else None,
                    content=raw_body,
                    headers=headers,
                    timeout=timeout_s or self.settings.request_timeout_s,
                )
            except httpx.TimeoutException as exc:
                raise B3IQError(504, "upstream_timeout", f"B3IQ request timed out: {exc}", path) from exc
            except httpx.HTTPError as exc:
                raise B3IQError(502, "upstream_unreachable", f"Failed to reach B3IQ API at {self.base_url}: {exc}", path) from exc

            if response.status_code in RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                delay = self._compute_retry_delay(attempt, response.headers.get("Retry-After"))
                attempt += 1
                if delay > 0:
                    await asyncio.sleep(delay)
                continue

            if response.status_code >= 400:
                code, detail = _extract_error(response)
                raise B3IQError(response.status_code, code, detail, path)

            if not response.content:
                return {}
            try:
                return response.json()
            except ValueError:
                return {"raw": response.text}

    async def call_action(
        self,
        ref: str,
        input_payload: dict[str, Any] | None = None,
        *,
        timeout_s: float = 35.0,
    ) -> ActionCallResult:
        """Invoke a B3IQ Action Pack via POST /v1/actions/call (falling back to /v1/actions/invoke on route-404)."""
        started = time.perf_counter()
        versioned_ref = normalize_action_ref(ref)
        payload = {"ref": versioned_ref, "input": input_payload or {}}
        endpoint = "/v1/actions/call"
        try:
            data = await self._request_json(
                "POST",
                endpoint,
                json_body=payload,
                timeout_s=timeout_s,
            )
        except B3IQError as exc:
            if exc.status == 404 and exc.code not in NON_ROUTE_404_CODES:
                endpoint = "/v1/actions/invoke"
                data = await self._request_json(
                    "POST",
                    endpoint,
                    json_body={"ref": ref, "input": input_payload or {}},
                    timeout_s=timeout_s,
                )
            else:
                raise

        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if isinstance(data, dict) and "output" in data:
            output = data["output"]
            resolved_ref = str(data.get("ref") or versioned_ref)
            upstream_status = data.get("upstream_status")
        else:
            output = data
            resolved_ref = versioned_ref
            upstream_status = None

        return ActionCallResult(
            ref=ref,
            resolved_ref=resolved_ref,
            output=output,
            duration_ms=duration_ms,
            upstream_status=upstream_status if isinstance(upstream_status, int) else None,
            endpoint=endpoint,
        )

    async def fetch_hyperliquid_funding_rates(
        self,
        *,
        coins: Sequence[str] = MAJOR_HYPERLIQUID_COINS,
        timeout_s: float = 35.0,
    ) -> ActionCallResult:
        """Fetch Hyperliquid funding rates, falling back to parallel per-coin calls on upstream 502/action_output_invalid."""
        ref = "io.b3os/hyperliquid/get-funding-rates"
        started = time.perf_counter()
        try:
            return await self.call_action(ref, {}, timeout_s=timeout_s)
        except B3IQError as exc:
            is_cel_bug = (
                exc.code == "action_output_invalid"
                or exc.status == 502
                or "action_output_invalid" in exc.detail.lower()
            )
            if not is_cel_bug or not coins:
                raise

            async def _fetch_coin(coin: str) -> ActionCallResult | None:
                try:
                    return await self.call_action(
                        ref,
                        {"coin": coin},
                        timeout_s=min(timeout_s, 20.0),
                    )
                except B3IQError:
                    return None

            per_coin_results = await asyncio.gather(*(_fetch_coin(c) for c in coins))
            merged_rates: list[dict[str, Any]] = []
            seen_coins: set[str] = set()
            resolved_ref = normalize_action_ref(ref)
            endpoint = "/v1/actions/call"
            for res in per_coin_results:
                if res is None:
                    continue
                resolved_ref = res.resolved_ref or resolved_ref
                endpoint = res.endpoint or endpoint
                out = res.output
                rows = (
                    out.get("fundingRates")
                    if isinstance(out, dict)
                    else (out if isinstance(out, list) else [])
                )
                if not isinstance(rows, list):
                    continue
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    coin_sym = str(row.get("coin") or "").strip()
                    if not coin_sym or coin_sym in seen_coins:
                        continue
                    seen_coins.add(coin_sym)
                    merged_rates.append(row)

            if not merged_rates:
                raise

            return ActionCallResult(
                ref=ref,
                resolved_ref=resolved_ref,
                output={"fundingRates": merged_rates},
                duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
                upstream_status=200,
                endpoint=endpoint,
            )

    async def chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 1600,
        timeout_s: float = 75.0,
    ) -> ChatResult:
        started = time.perf_counter()
        chosen_model = model or self.settings.b3iq_model
        data = await self._request_json(
            "POST",
            "/v1/infer/chat/completions",
            json_body={
                "model": chosen_model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": False,
            },
            timeout_s=timeout_s,
            require_bearer_placeholder=True,
        )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        content = ""
        if isinstance(data, dict):
            choices = data.get("choices") or []
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                content = str(msg.get("content") or choices[0].get("text") or "")
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            returned_model = str(data.get("model") or chosen_model)
        else:
            usage = {}
            returned_model = chosen_model
        return ChatResult(
            content=content.strip(),
            model=returned_model,
            duration_ms=duration_ms,
            usage=usage,
        )

    async def chat_completion_stream(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 1600,
        timeout_s: float = 90.0,
    ) -> AsyncIterator[str]:
        """Stream OpenAI-compatible delta chunks from /v1/infer/chat/completions, handling non-SSE JSON too."""
        chosen_model = model or self.settings.b3iq_model
        path = "/v1/infer/chat/completions"
        headers = self._headers(
            content_type="application/json",
            require_bearer_placeholder=True,
            extra={"Accept": "text/event-stream, application/json"},
        )
        body = {
            "model": chosen_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        attempt = 0
        while True:
            retry_delay: float | None = None
            try:
                async with self._client.stream(
                    "POST",
                    path,
                    json=body,
                    headers=headers,
                    timeout=timeout_s,
                ) as response:
                    if response.status_code in RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                        await response.aread()
                        retry_delay = self._compute_retry_delay(attempt, response.headers.get("Retry-After"))
                    elif response.status_code >= 400:
                        await response.aread()
                        code, detail = _extract_error(response)
                        raise B3IQError(response.status_code, code, detail, path)
                    else:
                        content_type = response.headers.get("content-type", "").lower()
                        if "text/event-stream" not in content_type:
                            raw = await response.aread()
                            try:
                                data = json.loads(raw.decode("utf-8", errors="replace"))
                            except ValueError:
                                text = raw.decode("utf-8", errors="replace").strip()
                                if text:
                                    yield text
                                return
                            choices = data.get("choices") or [] if isinstance(data, dict) else []
                            if choices and isinstance(choices[0], dict):
                                msg = choices[0].get("message") or {}
                                full = str(msg.get("content") or choices[0].get("text") or "")
                                if full:
                                    yield full
                            return

                        async for line in response.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            data_str = line[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data_str)
                            except ValueError:
                                continue
                            choices = chunk.get("choices") or [] if isinstance(chunk, dict) else []
                            if not choices or not isinstance(choices[0], dict):
                                continue
                            delta = choices[0].get("delta") or {}
                            piece = delta.get("content")
                            if isinstance(piece, str) and piece:
                                yield piece
                        return
            except B3IQError:
                raise
            except httpx.TimeoutException as exc:
                raise B3IQError(504, "upstream_timeout", f"Inference stream timed out: {exc}", path) from exc
            except httpx.HTTPError as exc:
                raise B3IQError(502, "upstream_unreachable", f"Failed to reach B3IQ infer endpoint: {exc}", path) from exc

            if retry_delay is not None:
                attempt += 1
                if retry_delay > 0:
                    await asyncio.sleep(retry_delay)
                continue
            return

    async def get_sandbox(self, sandbox_id: str) -> dict[str, Any]:
        return await self._request_json(
            "GET",
            f"/v1/sandboxes/{quote(sandbox_id, safe='')}",
            timeout_s=10.0,
        )

    async def hands_tags(self) -> dict[str, str]:
        tags: dict[str, str] = {"b3os.item": "sandbox/quant", "b3os.app": "market-radar"}
        if not self.settings.sandbox_id:
            return tags
        tags["head"] = self.settings.sandbox_id
        try:
            info = await self.get_sandbox(self.settings.sandbox_id)
            meta = info.get("metadata") if isinstance(info, dict) else None
            if isinstance(meta, dict) and isinstance(meta.get("b3os.app"), str):
                tags["b3os.app"] = meta["b3os.app"]
        except B3IQError:
            pass
        return tags

    async def create_quant_sandbox(self, *, metadata: dict[str, str] | None = None) -> dict[str, Any]:
        """Spawn an isolated code-interpreter hands sandbox with egress: deny, no secrets, and no grant."""
        tags = await self.hands_tags()
        if metadata:
            tags.update(metadata)
        body = {
            "template": "code-interpreter",
            "vcpu": 1,
            "memory_mib": 1024,
            "timeout_s": self.settings.sandbox_timeout_s,
            "on_idle": "stop",
            "egress": {"mode": "deny"},
            "metadata": tags,
        }
        return await self._request_json("POST", "/v1/sandboxes", json_body=body, timeout_s=60.0)

    async def write_sandbox_file(self, sandbox_id: str, path: str, content: str | bytes) -> None:
        query = urlencode({"path": path, "mkdir": "1"})
        raw = content.encode("utf-8") if isinstance(content, str) else content
        await self._request_json(
            "PUT",
            f"/v1/sandboxes/{quote(sandbox_id, safe='')}/files?{query}",
            raw_body=raw,
            content_type="application/octet-stream",
            timeout_s=30.0,
        )

    async def run_code(
        self,
        sandbox_id: str,
        code: str,
        *,
        language: str = "python",
        timeout_ms: int = 30_000,
    ) -> CodeRunResult:
        started = time.perf_counter()
        data = await self._request_json(
            "POST",
            f"/v1/sandboxes/{quote(sandbox_id, safe='')}/run_code",
            json_body={
                "code": code,
                "language": language,
                "timeout_ms": timeout_ms,
            },
            timeout_s=(timeout_ms / 1000.0) + 15.0,
        )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if not isinstance(data, dict):
            data = {}
        return CodeRunResult(
            stdout=str(data.get("stdout") or ""),
            stderr=str(data.get("stderr") or ""),
            results=data.get("results") if isinstance(data.get("results"), list) else [],
            error=data.get("error") if isinstance(data.get("error"), dict) else None,
            duration_ms=duration_ms,
        )

    async def delete_sandbox(self, sandbox_id: str) -> None:
        await self._request_json(
            "DELETE",
            f"/v1/sandboxes/{quote(sandbox_id, safe='')}",
            timeout_s=15.0,
        )

    async def run_routine(
        self,
        name: str,
        input_payload: dict[str, Any] | None = None,
        *,
        wait_s: int = 30,
    ) -> dict[str, Any]:
        return await self._request_json(
            "POST",
            f"/v1/routines/{quote(name, safe='')}/runs?wait={wait_s}",
            json_body={"input": input_payload or {}},
            timeout_s=float(wait_s + 15),
        )

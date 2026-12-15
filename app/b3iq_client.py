from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Awaitable, TypeVar

import b3iq
from b3iq import AsyncB3IQ

from app.config import Settings

DEFAULT_ACTION_MAJOR = "1"
DEFAULT_MAX_RETRIES = 3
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

T = TypeVar("T")


class B3IQError(Exception):
    """A failed B3IQ call, or a result the radar cannot use, in the shape the API and the UI report."""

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


def _app_error(exc: b3iq.B3IQError, endpoint: str) -> B3IQError:
    """The SDK's error as the app's own `B3IQError`. A call or a stream that got no answer in time, or lost its
    connection, keeps the status and code the radar reports for it."""
    if exc.code == "timeout":
        return B3IQError(504, "upstream_timeout", exc.detail, endpoint)
    if exc.code in ("connection_error", "stream_interrupted"):
        return B3IQError(502, "upstream_unreachable", exc.detail, endpoint)
    return B3IQError(exc.status or 502, exc.code, exc.detail, endpoint)


class B3IQClient:
    """What the radar needs from B3IQ, called through the `b3iq` SDK."""

    def __init__(self, settings: Settings, *, sdk: AsyncB3IQ | None = None) -> None:
        self.settings = settings
        # With no options the SDK finds its own way: inside the deployed service it calls the API with no key
        # (the service's `uses:` grant in b3iq.yaml decides what it may call), and on a developer's machine it
        # uses B3IQ_API_KEY.
        self._b3iq = sdk or AsyncB3IQ(timeout=settings.request_timeout_s, max_retries=DEFAULT_MAX_RETRIES)

    async def close(self) -> None:
        await self._b3iq.aclose()

    async def _call(self, endpoint: str, request: Awaitable[T]) -> T:
        """Await one SDK call, reporting a failure as the app's own `B3IQError`."""
        try:
            return await request
        except b3iq.B3IQError as exc:
            raise _app_error(exc, endpoint) from exc

    async def call_action(
        self,
        ref: str,
        input_payload: dict[str, Any] | None = None,
        *,
        timeout_s: float = 35.0,
    ) -> ActionCallResult:
        """Call an action of a B3IQ pack, such as `io.b3os/polymarket/list-markets`."""
        started = time.perf_counter()
        versioned_ref = normalize_action_ref(ref)
        data = await self._call(
            "/v1/actions/call",
            self._b3iq.actions.call({"ref": versioned_ref, "input": input_payload or {}}, timeout=timeout_s),
        )
        upstream_status = data.get("upstream_status")
        return ActionCallResult(
            ref=ref,
            resolved_ref=str(data.get("ref") or versioned_ref),
            output=data.get("output"),
            duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
            upstream_status=upstream_status if isinstance(upstream_status, int) else None,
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
            for res in per_coin_results:
                if res is None:
                    continue
                resolved_ref = res.resolved_ref or resolved_ref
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
        data = await self._call(
            "/v1/infer/chat/completions",
            self._b3iq.infer.create_chat_completion(
                {
                    "model": chosen_model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                },
                timeout=timeout_s,
            ),
        )
        choices = data.get("choices") or []
        content = (choices[0].get("message") or {}).get("content") if choices else ""
        return ChatResult(
            content=str(content or "").strip(),
            model=str(data.get("model") or chosen_model),
            duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
            usage=dict(data.get("usage") or {}),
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
        """Yield the answer's text piece by piece, as the model writes it."""
        try:
            stream = await self._b3iq.infer.create_chat_completion(
                {
                    "model": model or self.settings.b3iq_model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                },
                stream=True,
                timeout=timeout_s,
            )
            async with stream:
                async for chunk in stream:
                    choices = (chunk.get("choices") or []) if isinstance(chunk, dict) else []
                    if not choices or not isinstance(choices[0], dict):
                        continue
                    piece = (choices[0].get("delta") or {}).get("content")
                    if isinstance(piece, str) and piece:
                        yield piece
        except b3iq.B3IQError as exc:
            raise _app_error(exc, "/v1/infer/chat/completions") from exc

    async def get_sandbox(self, sandbox_id: str) -> dict[str, Any]:
        sandbox = await self._call(
            f"/v1/sandboxes/{sandbox_id}",
            self._b3iq.sandboxes.get_sandbox(sandbox_id, timeout=10.0),
        )
        return dict(sandbox)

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
        sandbox = await self._call(
            "/v1/sandboxes",
            self._b3iq.sandboxes.create_sandbox(
                {
                    "template": "code-interpreter",
                    "vcpu": 1,
                    "memory_mib": 1024,
                    "timeout_s": self.settings.sandbox_timeout_s,
                    "on_idle": "stop",
                    "egress": {"mode": "deny"},
                    "metadata": tags,
                },
                timeout=60.0,
            ),
        )
        return dict(sandbox)

    async def write_sandbox_file(self, sandbox_id: str, path: str, content: str | bytes) -> None:
        await self._call(
            f"/v1/sandboxes/{sandbox_id}/files",
            self._b3iq.sandboxes.write_file(sandbox_id, content, path=path, mkdir=True, timeout=30.0),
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
        data = await self._call(
            f"/v1/sandboxes/{sandbox_id}/run_code",
            self._b3iq.sandboxes.run_code(
                sandbox_id,
                {"code": code, "language": language, "timeout_ms": timeout_ms},
                timeout=(timeout_ms / 1000.0) + 15.0,
            ),
        )
        error = data.get("error")
        return CodeRunResult(
            stdout=str(data.get("stdout") or ""),
            stderr=str(data.get("stderr") or ""),
            results=list(data.get("results") or []),
            error=dict(error) if isinstance(error, dict) else None,
            duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
        )

    async def delete_sandbox(self, sandbox_id: str) -> None:
        await self._call(
            f"/v1/sandboxes/{sandbox_id}",
            self._b3iq.sandboxes.delete_sandbox(sandbox_id, timeout=15.0),
        )

    async def run_routine(
        self,
        name: str,
        input_payload: dict[str, Any] | None = None,
        *,
        wait_s: int = 30,
    ) -> dict[str, Any]:
        """Start a run of a routine and wait up to `wait_s` seconds for it to end, whether it succeeds or fails."""
        run = await self._call(
            f"/v1/routines/{name}/runs",
            self._b3iq.routines.create_run(
                name,
                {"input": input_payload or {}},
                wait=wait_s,
                raise_on_failure=False,
                timeout=float(wait_s + 15),
            ),
        )
        return dict(run)

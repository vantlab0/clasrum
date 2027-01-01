"""Provider abstractions and the Qwen 3.7 Flash text-model adapter.

Qwen 3.7 Flash is the only text model in the new architecture.  Its single
responsibility is authoring educational SVG illustrations for the DRAW board
tool; it never controls board coordinates or conversation state.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

import httpx

from app.config import Settings, get_settings
from app.providers.errors import (
    ProviderBadOutput,
    ProviderNotConfigured,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
)

logger = logging.getLogger(__name__)

ModelPurpose = Literal["drawing", "notes", "context"]

_RETRY_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
_FENCE_RE = re.compile(r"^\s*```(?:json|xml|svg)?\s*|\s*```\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class ModelRequest:
    """One structured model call (no secrets, bounded context)."""

    purpose: ModelPurpose
    system_prompt: str
    user_prompt: str
    schema_name: str
    json_schema: dict[str, Any] | None = None
    temperature: float = 0.2
    max_tokens: int = 4096
    timeout_seconds: float | None = None
    #: ``json`` expects one JSON object; ``text`` returns the reply verbatim
    #: (used by DRAW, whose output is an SVG document, not JSON).
    response_mode: Literal["json", "text"] = "json"

    def messages(self) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self.user_prompt},
        ]


@dataclass
class ModelUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    requests: int = 1
    failures: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "requests": self.requests,
            "failures": self.failures,
        }


@dataclass
class ModelResponse:
    content: dict[str, Any]
    raw_text: str
    provider: str
    model: str
    usage: ModelUsage = field(default_factory=ModelUsage)
    latency_ms: float = 0.0


@runtime_checkable
class ModelProvider(Protocol):
    name: str
    model: str

    async def complete(self, request: ModelRequest) -> ModelResponse:
        ...


# Backward-compatible alias used by the drawing service.
TeachingModelProvider = ModelProvider


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract exactly one JSON object from a model reply.

    Tolerates markdown fences and leading prose; rejects anything that is not
    a JSON object (model output is never executed).
    """
    cleaned = _FENCE_RE.sub("", (text or "").strip()).strip()
    if not cleaned:
        raise ProviderBadOutput("model returned an empty response")
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ProviderBadOutput("model response did not contain a JSON object")
    candidate = cleaned[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise ProviderBadOutput(f"model returned invalid JSON: {exc.msg}") from None
    if not isinstance(parsed, dict):
        raise ProviderBadOutput("model response must be a JSON object")
    return parsed


class QwenFlashProvider:
    """Qwen 3.7 Flash via the OpenAI-compatible chat-completions endpoint."""

    name = "qwen"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        purpose: ModelPurpose = "drawing",
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        max_concurrency: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.purpose = purpose
        self.model = model or self.settings.qwen_flash_model
        self._base_url = (base_url or self.settings.qwen_flash_base_url).rstrip("/")
        self._api_key = (
            api_key if api_key is not None else self.settings.effective_qwen_flash_api_key
        )
        limit = max_concurrency or (
            self.settings.drawing_max_concurrency
            if purpose == "drawing"
            else self.settings.qwen_flash_max_concurrency
        )
        self._semaphore = asyncio.Semaphore(max(1, int(limit)))
        self._transport = transport
        self.usage = ModelUsage(requests=0)

    # -- helpers ----------------------------------------------------------
    @property
    def configured(self) -> bool:
        return bool(self._api_key.strip())

    def _endpoint(self) -> str:
        return self._base_url + "/chat/completions"

    def _payload(self, request: ModelRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "messages": request.messages(),
        }
        # Qwen 3.7 Flash thinking mode off: SVG authoring must start
        # immediately with no reasoning preamble.
        if "flash" in str(self.model).lower():
            payload["enable_thinking"] = False
        if request.json_schema is not None and request.response_mode == "json":
            payload["response_format"] = {"type": "json_object"}
        return payload

    async def _post(self, request: ModelRequest, timeout: float) -> httpx.Response:
        kwargs: dict[str, Any] = {}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        async with httpx.AsyncClient(timeout=timeout, **kwargs) as client:
            return await client.post(
                self._endpoint(),
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json=self._payload(request),
            )

    async def stream_text(self, request: ModelRequest):
        """Yield text deltas from a streaming chat-completions request.

        Best-effort: falls back to a single full completion when streaming is
        unavailable. Yields ``str`` chunks.
        """
        if not self.configured:
            raise ProviderNotConfigured(
                "Qwen 3.7 Flash is not configured (QWEN_API_KEY / QWEN_FLASH_API_KEY)"
            )
        timeout = float(request.timeout_seconds or self.settings.qwen_flash_timeout_seconds)
        payload = self._payload(request)
        payload["stream"] = True
        kwargs: dict[str, Any] = {}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        async with self._semaphore:
            started = time.monotonic()
            self.usage.requests += 1
            try:
                async with httpx.AsyncClient(timeout=timeout, **kwargs) as client:
                    async with client.stream(
                        "POST",
                        self._endpoint(),
                        headers={
                            "Authorization": f"Bearer {self._api_key}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    ) as response:
                        if response.status_code >= 400:
                            body = await response.aread()
                            self.usage.failures += 1
                            raise ProviderUnavailable(
                                f"Qwen Flash returned HTTP {response.status_code}: {body[:300]!r}"
                            )
                        async for line in response.aiter_lines():
                            if not line:
                                continue
                            if line.startswith("data:"):
                                line = line[5:].strip()
                            if not line or line == "[DONE]":
                                if line == "[DONE]":
                                    break
                                continue
                            try:
                                data = json.loads(line)
                            except ValueError:
                                continue
                            choices = data.get("choices") or []
                            if not choices:
                                usage_data = data.get("usage")
                                if isinstance(usage_data, dict):
                                    self.usage.input_tokens += int(usage_data.get("prompt_tokens") or 0)
                                    self.usage.output_tokens += int(usage_data.get("completion_tokens") or 0)
                                continue
                            delta = (choices[0] or {}).get("delta") or {}
                            chunk = delta.get("content")
                            if isinstance(chunk, str) and chunk:
                                yield chunk
                            usage_data = data.get("usage")
                            if isinstance(usage_data, dict):
                                self.usage.input_tokens += int(usage_data.get("prompt_tokens") or 0)
                                self.usage.output_tokens += int(usage_data.get("completion_tokens") or 0)
            except (httpx.TimeoutException, httpx.HTTPError) as exc:
                self.usage.failures += 1
                if isinstance(exc, httpx.TimeoutException):
                    raise ProviderTimeout("Qwen Flash stream timed out") from exc
                raise ProviderUnavailable(f"Qwen Flash stream transport error: {exc}") from exc
            logger.info("qwen.stream.done purpose=%s ms=%s", request.purpose, int((time.monotonic()-started)*1000))

    # -- protocol ---------------------------------------------------------
    async def complete(self, request: ModelRequest) -> ModelResponse:
        if not self.configured:
            raise ProviderNotConfigured(
                "Qwen 3.7 Flash is not configured (QWEN_API_KEY / QWEN_FLASH_API_KEY)"
            )
        timeout = float(request.timeout_seconds or self.settings.qwen_flash_timeout_seconds)
        retries = max(0, int(self.settings.qwen_flash_max_retries))
        async with self._semaphore:
            started = time.monotonic()
            last_error: Exception | None = None
            for attempt in range(retries + 1):
                try:
                    response = await self._post(request, timeout)
                except httpx.TimeoutException as exc:
                    last_error = ProviderTimeout("Qwen Flash request timed out")
                    logger.warning("qwen flash timeout purpose=%s attempt=%s", request.purpose, attempt)
                    if attempt < retries:
                        await asyncio.sleep(min(2.0, 0.25 * (2**attempt)))
                        continue
                    raise last_error from exc
                except httpx.HTTPError as exc:
                    last_error = ProviderUnavailable(f"Qwen Flash transport error: {exc}")
                    if attempt < retries:
                        await asyncio.sleep(min(2.0, 0.25 * (2**attempt)))
                        continue
                    raise last_error from exc

                self.usage.requests += 1
                if response.status_code in _RETRY_STATUS:
                    if response.status_code == 429:
                        last_error = ProviderRateLimited("Qwen Flash rate limited")
                    else:
                        last_error = ProviderUnavailable(
                            f"Qwen Flash returned HTTP {response.status_code}"
                        )
                    self.usage.failures += 1
                    if attempt < retries:
                        await asyncio.sleep(min(2.0, 0.25 * (2**attempt)))
                        continue
                    raise last_error
                if response.status_code >= 400:
                    self.usage.failures += 1
                    raise ProviderUnavailable(
                        f"Qwen Flash returned HTTP {response.status_code}: "
                        f"{response.text[:300]}"
                    )
                try:
                    data = response.json()
                    raw_text = data["choices"][0]["message"]["content"]
                    if not isinstance(raw_text, str):
                        raise TypeError("content is not text")
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    self.usage.failures += 1
                    raise ProviderBadOutput(
                        f"unexpected Qwen Flash response shape: {exc}"
                    ) from None

                usage_data = data.get("usage") if isinstance(data, dict) else None
                usage = ModelUsage(
                    input_tokens=int((usage_data or {}).get("prompt_tokens") or 0),
                    output_tokens=int((usage_data or {}).get("completion_tokens") or 0),
                    requests=1,
                )
                self.usage.input_tokens += usage.input_tokens
                self.usage.output_tokens += usage.output_tokens
                content = (
                    {}
                    if request.response_mode == "text"
                    else extract_json_object(raw_text)
                )
                return ModelResponse(
                    content=content,
                    raw_text=raw_text,
                    provider=self.name,
                    model=self.model,
                    usage=usage,
                    latency_ms=(time.monotonic() - started) * 1000.0,
                )
            raise last_error or ProviderUnavailable("Qwen Flash request failed")


class MockModelProvider:
    """Deterministic provider for tests: replays queued responses."""

    name = "mock"
    model = "mock-qwen-flash"

    def __init__(self, responses: list[Any] | None = None) -> None:
        self._responses: list[Any] = list(responses or [])
        self.requests: list[ModelRequest] = []
        self.usage = ModelUsage(requests=0)

    def queue(self, *responses: Any) -> "MockModelProvider":
        self._responses.extend(responses)
        return self

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        self.usage.requests += 1
        if not self._responses:
            raise ProviderBadOutput("mock provider has no queued response")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, ModelResponse):
            return item
        text = item if isinstance(item, str) else json.dumps(item)
        content = {} if request.response_mode == "text" else extract_json_object(text)
        return ModelResponse(
            content=content,
            raw_text=text,
            provider=self.name,
            model=self.model,
        )


def build_model_provider(
    settings: Settings | None = None,
    *,
    purpose: ModelPurpose = "drawing",
    transport: httpx.AsyncBaseTransport | None = None,
) -> ModelProvider:
    """Construct the Qwen provider for a purpose."""
    settings = settings or get_settings()
    model = settings.drawing_model if purpose == "drawing" else settings.qwen_flash_model
    return QwenFlashProvider(
        settings,
        purpose=purpose,
        model=model,
        transport=transport,
    )


__all__ = [
    "MockModelProvider",
    "ModelProvider",
    "ModelRequest",
    "ModelResponse",
    "ModelUsage",
    "QwenFlashProvider",
    "TeachingModelProvider",
    "build_model_provider",
    "extract_json_object",
]

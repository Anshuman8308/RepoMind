"""OpenAI-compatible chat completions adapter.

Works against api.openai.com and against anything that speaks the same wire
format -- Ollama, vLLM, LM Studio, llama.cpp server, Together, Groq, an internal
gateway. That is the point: the same benchmark can compare a hosted frontier
model against a model running on the machine under the desk.

Token usage is taken from the provider response when present. When a local
server omits it, the usage is estimated and flagged so cost numbers are never
silently invented.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
from patchpilot_core.errors import ModelAdapterError
from patchpilot_core.models import ChatMessage, LLMResponse, TokenUsage
from patchpilot_core.textutil import estimate_tokens

from .http import is_daily_quota, post_with_retries


class OpenAICompatAdapter:
    """Implements ``LLMAdapter`` against a ``/chat/completions`` endpoint."""

    def __init__(
        self,
        model: str,
        *,
        base_url: str,
        api_key: str | None = None,
        timeout: float = 120.0,
        name: str = "openai",
        extra_headers: dict[str, str] | None = None,
        max_retries: int = 0,
        default_max_tokens: int | None = None,
        extra_payload: dict[str, Any] | None = None,
    ) -> None:
        self.name = name
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.extra_headers = extra_headers or {}
        self.max_retries = max_retries
        # Some providers (Groq) cap output at a small default when no limit is
        # sent, which a reasoning model can spend entirely on thinking.
        self.default_max_tokens = default_max_tokens
        self.extra_payload = extra_payload or {}

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        stop: list[str] | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": message.role, "content": message.content} for message in messages
            ],
            "temperature": temperature,
            **self.extra_payload,
        }
        limit = max_tokens or self.default_max_tokens
        if limit:
            payload["max_tokens"] = limit
        if stop:
            payload["stop"] = stop

        headers = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        started = time.perf_counter()
        try:
            response = post_with_retries(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=headers,
                timeout=self.timeout,
                max_retries=self.max_retries,
                provider=self.name,
            )
        except httpx.HTTPError as exc:
            timed_out = isinstance(exc, httpx.TimeoutException)
            if timed_out and self.name == "router":
                remediation = (
                    f"The model router did not answer within {self.timeout:.0f}s; it was most "
                    "likely waiting on a slow free-tier model. Turn that model off or move it "
                    "down in the router's chain (its request log names it), or use "
                    "router:auto:fast."
                )
            elif timed_out:
                remediation = (
                    f"The model did not answer within {self.timeout:.0f}s. Retry, pick a faster "
                    "model, or raise PATCHPILOT_LLM_TIMEOUT_SECONDS."
                )
            else:
                remediation = (
                    "Check the base URL and that the server is reachable. For a fully "
                    "offline run use model 'mock:deterministic'."
                )
            raise ModelAdapterError(
                f"request to {self.base_url} failed: {type(exc).__name__} {exc}".strip(),
                remediation=remediation,
                context={"model": self.model},
            ) from exc

        latency_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code >= 400:
            raise ModelAdapterError(
                f"{self.name} returned HTTP {response.status_code}: {response.text[:400]}",
                remediation=(
                    "This request is larger than the model's per-minute limit on this "
                    "plan allows. Pick another model (on Groq's free tier, "
                    "openai/gpt-oss-120b or openai/gpt-oss-20b)."
                    if "request too large" in response.text.lower()
                    else "This model's daily token quota is used up. Pick another model "
                    "(each Groq model has its own quota) or wait for it to reset."
                    if is_daily_quota(response)
                    else remediation_for_status(response.status_code)
                ),
                context={"model": self.model, "status": response.status_code},
            )

        try:
            body = response.json()
            choice = body["choices"][0]
            text = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ModelAdapterError(
                f"{self.name} returned an unparseable response: {response.text[:400]}",
                context={"model": self.model},
            ) from exc

        if not text.strip() and choice.get("finish_reason") == "length":
            # Retrying the same prompt hits the same limit; say so once, clearly.
            reasoning = (choice.get("message") or {}).get("reasoning") or ""
            raise ModelAdapterError(
                f"{self.name} model {self.model} used its whole output limit "
                f"({limit or 'provider default'} tokens) "
                + ("on reasoning " if reasoning else "")
                + "before writing an answer",
                remediation=(
                    "Raise the output limit (PATCHPILOT_GROQ_MAX_TOKENS for Groq), lower "
                    "the reasoning effort (PATCHPILOT_GROQ_REASONING_EFFORT=low), or pick "
                    "a larger model."
                ),
                context={"model": self.model, "finish_reason": "length"},
            )

        usage_payload = body.get("usage") or {}
        if usage_payload.get("prompt_tokens") is not None:
            usage = TokenUsage(
                input_tokens=int(usage_payload.get("prompt_tokens", 0)),
                output_tokens=int(usage_payload.get("completion_tokens", 0)),
            )
            estimated = False
        else:
            usage = TokenUsage(
                input_tokens=sum(estimate_tokens(m.content) for m in messages),
                output_tokens=estimate_tokens(text),
            )
            estimated = True

        return LLMResponse(
            text=text,
            model=self.model,
            usage=usage,
            latency_ms=latency_ms,
            finish_reason=choice.get("finish_reason"),
            raw={
                "usage_estimated": estimated,
                "provider": self.name,
                "answered_by": answered_by(body, self.model),
            },
        )


def answered_by(body: dict[str, Any], requested: str) -> str:
    """The model that actually produced the reply.

    A router (``model: "auto"``) picks a model per request; FreeLLMAPI reports
    it in ``_routed_via``, and most gateways at least echo the real ``model``.
    """
    routed = body.get("_routed_via")
    if isinstance(routed, dict) and routed.get("model"):
        platform = routed.get("platform")
        return f"{platform}:{routed['model']}" if platform else str(routed["model"])
    model = body.get("model")
    return str(model) if model else requested


def remediation_for_status(status: int) -> str:
    if status in (401, 403):
        return "The API key is missing or rejected. Check the provider key env var."
    if status == 404:
        return "The model name or base URL is wrong for this provider."
    if status == 429:
        return "Rate limited. Retry later or reduce benchmark concurrency."
    if status >= 500:
        return "The provider is failing. Retry, or benchmark a different model."
    return "Check the request parameters for this provider."

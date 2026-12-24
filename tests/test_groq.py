"""GroqCloud integration: configuration, the wire request, the model list, safety."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from patchpilot_agent.adapters.factory import build_adapter, describe_models
from patchpilot_agent.adapters.openai_compat import OpenAICompatAdapter
from patchpilot_core.config import Settings
from patchpilot_core.costs import estimate_cost, lookup_pricing
from patchpilot_core.errors import ConfigurationError, ModelAdapterError
from patchpilot_core.models import ChatMessage, TokenUsage
from patchpilot_core.textutil import sanitize_output
from patchpilot_sandbox.base import build_env

FAKE_KEY = "gsk_" + "A1b2C3d4E5f6G7h8J9k0LmNoPqRs"


def groq_settings(**overrides: Any) -> Settings:
    return Settings(groq_api_key=FAKE_KEY, **overrides)


class TestAdapterSelection:
    def test_needs_a_key(self) -> None:
        with pytest.raises(ConfigurationError, match="Groq API key"):
            build_adapter("groq:openai/gpt-oss-120b", Settings())

    def test_needs_a_model_name(self) -> None:
        with pytest.raises(ConfigurationError, match="no Groq model"):
            build_adapter("groq:", groq_settings())

    def test_builds_an_openai_compatible_adapter_against_groq(self) -> None:
        adapter = build_adapter("groq:openai/gpt-oss-120b", groq_settings())
        assert isinstance(adapter, OpenAICompatAdapter)
        assert adapter.name == "groq"
        assert adapter.model == "openai/gpt-oss-120b"
        assert adapter.base_url == "https://api.groq.com/openai/v1"
        assert adapter.api_key == FAKE_KEY

    def test_any_groq_model_id_works_even_if_not_listed(self) -> None:
        adapter = build_adapter("groq:qwen/qwen3-32b", groq_settings())
        assert adapter.model == "qwen/qwen3-32b"

    def test_the_base_url_can_be_overridden(self) -> None:
        adapter = build_adapter(
            "groq:openai/gpt-oss-20b", groq_settings(groq_base_url="https://gw.test/groq/v1/")
        )
        assert isinstance(adapter, OpenAICompatAdapter)
        assert adapter.base_url == "https://gw.test/groq/v1"


class TestWireRequest:
    def test_sends_a_bearer_authenticated_chat_completion(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}

        def fake_post(url: str, **kwargs: Any) -> httpx.Response:
            seen["url"] = url
            seen.update(kwargs)
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "--- a/x.py"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 30},
                },
                request=httpx.Request("POST", url),
            )

        monkeypatch.setattr(httpx, "post", fake_post)
        adapter = build_adapter("groq:openai/gpt-oss-20b", groq_settings())
        response = adapter.complete([ChatMessage(role="user", content="fix it")])

        assert seen["url"] == "https://api.groq.com/openai/v1/chat/completions"
        assert seen["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"
        assert seen["json"]["model"] == "openai/gpt-oss-20b"
        assert response.text == "--- a/x.py"
        assert response.usage.input_tokens == 120
        assert response.raw["provider"] == "groq"
        assert response.raw["usage_estimated"] is False

    def test_a_rejected_key_explains_itself(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            httpx,
            "post",
            lambda url, **_: httpx.Response(
                401, json={"error": "invalid"}, request=httpx.Request("POST", url)
            ),
        )
        adapter = build_adapter("groq:openai/gpt-oss-20b", groq_settings())
        with pytest.raises(ModelAdapterError, match="groq returned HTTP 401"):
            adapter.complete([ChatMessage(role="user", content="fix it")])


class TestModelDropdown:
    LIVE = {
        "data": [
            {"id": "openai/gpt-oss-120b", "context_window": 131072, "active": True},
            {"id": "openai/gpt-oss-20b", "context_window": 131072, "active": True},
            {"id": "qwen/qwen3.8-27b", "context_window": 131072, "active": True},
            {"id": "whisper-large-v3", "context_window": 448, "active": True},
            {"id": "meta-llama/llama-prompt-guard-2-86m", "context_window": 512, "active": True},
            {"id": "brand/new-coder", "context_window": 65536, "active": True},
        ]
    }

    @pytest.fixture(autouse=True)
    def _live_list(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        from patchpilot_agent.adapters import factory

        factory._GROQ_CACHE.clear()
        calls: list[str] = []

        def fake_get(url: str, **_: Any) -> httpx.Response:
            calls.append(url)
            return httpx.Response(200, json=self.LIVE, request=httpx.Request("GET", url))

        monkeypatch.setattr(httpx, "get", fake_get)
        return calls

    def test_groq_models_are_listed_but_disabled_without_a_key(self, _live_list) -> None:
        groq = [m for m in describe_models(Settings()) if m.provider == "groq"]
        assert [m.id for m in groq] == [
            "groq:openai/gpt-oss-120b",
            "groq:openai/gpt-oss-20b",
            "groq:qwen/qwen3.8-27b",
        ]
        assert not any(m.available for m in groq)
        assert all("PATCHPILOT_GROQ_API_KEY" in m.reason for m in groq)
        assert _live_list == []  # no key, no request

    def test_with_a_key_the_live_list_decides(self, _live_list) -> None:
        settings = groq_settings(groq_models="openai/gpt-oss-20b,retired/model")
        groq = [m for m in describe_models(settings) if m.provider == "groq"]
        assert [m.id for m in groq] == [
            "groq:openai/gpt-oss-20b",
            "groq:brand/new-coder",
            "groq:openai/gpt-oss-120b",
            "groq:qwen/qwen3.8-27b",
        ]
        assert all(m.available and not m.is_test_double for m in groq)
        describe_models(settings)
        assert len(_live_list) == 1  # cached

    def test_an_unreachable_groq_falls_back_to_the_configured_list(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def down(url: str, **_: Any) -> httpx.Response:
            raise httpx.ConnectError("offline")

        monkeypatch.setattr(httpx, "get", down)
        settings = groq_settings(groq_models=" qwen/qwen3-32b , ,qwen/qwen3-32b,openai/gpt-oss-20b")
        groq = [m.id for m in describe_models(settings) if m.provider == "groq"]
        assert groq == ["groq:qwen/qwen3-32b", "groq:openai/gpt-oss-20b"]


class TestPricing:
    def test_published_rates_are_known(self) -> None:
        pricing = lookup_pricing("groq:openai/gpt-oss-120b")
        assert pricing is not None and pricing.input_per_mtok == 0.15

    def test_quote_priced_models_are_unknown_not_free(self) -> None:
        assert lookup_pricing("groq:qwen/qwen3.8-27b") is None
        estimate = estimate_cost(
            "groq:qwen/qwen3.8-27b", TokenUsage(input_tokens=1000, output_tokens=1000)
        )
        assert estimate.pricing_known is False


class TestSecretHandling:
    def test_a_groq_key_is_redacted_from_output(self) -> None:
        cleaned, _ = sanitize_output(f"auth failed for {FAKE_KEY}")
        assert FAKE_KEY not in cleaned
        assert "[redacted:groq-key]" in cleaned

    def test_groq_variables_never_reach_the_sandbox(self) -> None:
        env = build_env({"GROQ_BASE": "x", "groq_region": "y", "SAFE": "1"})
        assert "GROQ_BASE" not in env and "groq_region" not in env
        assert env["SAFE"] == "1"


def _capture(monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def fake_post(url: str, **kwargs: Any) -> httpx.Response:
        seen.update(kwargs)
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    return seen


OK_BODY = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}


class TestReasoningModels:
    """gpt-oss models think first; Groq's default 2048-token cap can starve the answer."""

    def test_an_output_limit_is_always_sent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen = _capture(monkeypatch, OK_BODY)
        build_adapter("groq:openai/gpt-oss-20b", groq_settings()).complete(
            [ChatMessage(role="user", content="plan")]
        )
        assert seen["json"]["max_tokens"] == 8192
        assert "reasoning_effort" not in seen["json"]

    def test_reasoning_effort_goes_to_gpt_oss_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        settings = groq_settings(groq_reasoning_effort="low", groq_max_tokens=4096)
        seen = _capture(monkeypatch, OK_BODY)
        build_adapter("groq:openai/gpt-oss-120b", settings).complete(
            [ChatMessage(role="user", content="plan")]
        )
        assert seen["json"]["reasoning_effort"] == "low"
        assert seen["json"]["max_tokens"] == 4096
        seen = _capture(monkeypatch, OK_BODY)
        build_adapter("groq:qwen/qwen3.8-27b", settings).complete(
            [ChatMessage(role="user", content="plan")]
        )
        assert "reasoning_effort" not in seen["json"]
        assert seen["json"]["reasoning_format"] == "hidden"

    def test_running_out_of_tokens_while_thinking_is_a_clear_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _capture(
            monkeypatch,
            {
                "choices": [
                    {
                        "message": {"content": "", "reasoning": "hmm " * 500},
                        "finish_reason": "length",
                    }
                ]
            },
        )
        adapter = build_adapter("groq:openai/gpt-oss-20b", groq_settings())
        with pytest.raises(ModelAdapterError, match="whole output limit") as caught:
            adapter.complete([ChatMessage(role="user", content="plan")])
        assert "PATCHPILOT_GROQ_MAX_TOKENS" in (caught.value.remediation or "")


class TestDailyQuota:
    BODY = {
        "error": {
            "message": "Rate limit reached for model on tokens per day (TPD): Limit 200000",
            "code": "rate_limit_exceeded",
        }
    }

    def test_a_used_up_daily_quota_is_not_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = []

        def fake_post(url: str, **_: Any) -> httpx.Response:
            calls.append(url)
            return httpx.Response(429, json=self.BODY, request=httpx.Request("POST", url))

        monkeypatch.setattr(httpx, "post", fake_post)
        adapter = build_adapter("groq:openai/gpt-oss-120b", groq_settings(llm_max_retries=3))
        with pytest.raises(ModelAdapterError) as caught:
            adapter.complete([ChatMessage(role="user", content="plan")])
        assert len(calls) == 1
        assert "another model" in (caught.value.remediation or "")

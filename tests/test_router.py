"""A model router: one endpoint in front of many models, used as ``router:auto``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from patchpilot_agent import run_agent
from patchpilot_agent.adapters import factory
from patchpilot_agent.adapters.factory import build_adapter, describe_models
from patchpilot_agent.adapters.openai_compat import OpenAICompatAdapter, answered_by
from patchpilot_core.config import Settings
from patchpilot_core.costs import lookup_pricing
from patchpilot_core.errors import ConfigurationError
from patchpilot_core.models import (
    ChatMessage,
    IssueSpec,
    RepositorySpec,
    RunConfig,
    SandboxLimits,
)

KEY = "router-test-key"


def router_settings(**overrides: Any) -> Settings:
    return Settings(router_api_key=KEY, **overrides)


def reply(content: str, routed: str = "qwen/qwen3.8-27b", platform: str = "groq") -> dict:
    return {
        "model": routed,
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        "_routed_via": {"platform": platform, "model": routed},
    }


class TestAdapter:
    def test_needs_a_key(self) -> None:
        with pytest.raises(ConfigurationError, match="router API key") as caught:
            build_adapter("router:auto", Settings())
        assert "PATCHPILOT_ROUTER_API_KEY" in (caught.value.remediation or "")

    def test_talks_to_the_router_with_the_requested_mode(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}

        def fake_post(url: str, **kwargs: Any) -> httpx.Response:
            seen["url"] = url
            seen.update(kwargs)
            return httpx.Response(200, json=reply("PONG"), request=httpx.Request("POST", url))

        monkeypatch.setattr(httpx, "post", fake_post)
        adapter = build_adapter("router:auto:fast", router_settings())
        assert isinstance(adapter, OpenAICompatAdapter)
        response = adapter.complete([ChatMessage(role="user", content="ping")])
        assert seen["url"] == "http://127.0.0.1:31415/v1/chat/completions"
        assert seen["headers"]["Authorization"] == f"Bearer {KEY}"
        assert seen["json"]["model"] == "auto:fast"
        assert seen["json"]["max_tokens"] == 8192
        assert response.text == "PONG"
        assert response.raw is not None
        assert response.raw["answered_by"] == "groq:qwen/qwen3.8-27b"

    def test_the_answering_model_falls_back_to_the_echoed_model(self) -> None:
        assert answered_by({"model": "gemini-3.8-flash"}, "auto") == "gemini-3.8-flash"
        assert answered_by({}, "auto") == "auto"

    def test_router_models_are_free(self) -> None:
        pricing = lookup_pricing("router:auto")
        assert pricing is not None and pricing.input_per_mtok == 0.0


class TestDropdown:
    @pytest.fixture(autouse=True)
    def _clear(self) -> None:
        factory._ROUTER_CACHE.clear()

    def test_switching_modes_are_listed_and_disabled_without_a_key(self) -> None:
        router = [m for m in describe_models(Settings()) if m.provider == "router"]
        assert [m.id for m in router] == ["router:auto", "router:auto:fast"]
        assert not any(m.available for m in router)

    def test_with_a_key_the_routers_own_models_follow(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        live = {
            "data": [
                {"id": "auto", "available": True},
                {"id": "gemini-3.8-flash", "available": True},
                {"id": "retired-model", "available": False},
            ]
        }
        monkeypatch.setattr(
            httpx,
            "get",
            lambda url, **_: httpx.Response(200, json=live, request=httpx.Request("GET", url)),
        )
        router = [m for m in describe_models(router_settings()) if m.provider == "router"]
        assert [m.id for m in router] == [
            "router:auto",
            "router:auto:fast",
            "router:gemini-3.8-flash",
        ]
        assert all(m.available for m in router)
        assert "switches" in router[0].reason
        assert "no switching" in router[2].reason

    def test_an_unreachable_router_still_offers_the_switching_modes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def down(url: str, **_: Any) -> httpx.Response:
            raise httpx.ConnectError("router not running")

        monkeypatch.setattr(httpx, "get", down)
        router = [m.id for m in describe_models(router_settings()) if m.provider == "router"]
        assert router == ["router:auto", "router:auto:fast"]


def test_a_switch_between_steps_is_visible_in_the_timeline(
    tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The router answers PLAN with one model and the patch with another (as when
    a quota runs out mid-run); the run continues, and the timeline says so."""
    import shutil

    from conftest import FIXTURE_REPOS

    repo = tmp_path / "calc_service"
    shutil.copytree(FIXTURE_REPOS / "calc_service", repo)
    plan = (
        '{"root_cause": "percentage divides by zero for an empty bucket", '
        '"files_to_change": ["calc_service/operations.py"], "tests_to_run": [], '
        '"patch_strategy": "return 0.0 when whole is zero", "confidence": 0.9}'
    )
    diff = (
        "--- a/calc_service/operations.py\n+++ b/calc_service/operations.py\n"
        "@@\n"
        '     """\n'
        "+    if whole == 0:\n+        return 0.0\n"
        "     return part / whole * 100.0\n"
    )
    replies = iter([reply(plan, "openai/gpt-oss-120b"), reply(diff, "gemini-3.8-flash", "google")])

    def fake_post(url: str, **_: Any) -> httpx.Response:
        return httpx.Response(200, json=next(replies), request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    configured = settings.model_copy(update={"router_api_key": KEY})
    outcome = run_agent(
        repository=RepositorySpec(url=str(repo)),
        issue=IssueSpec(
            source="manual", title="percentage(0, 0) crashes", body="ZeroDivisionError"
        ),
        config=RunConfig(
            model="router:auto",
            max_repair_attempts=1,
            sandbox_backend="local",
            limits=SandboxLimits(timeout_seconds=120, memory_mb=512),
        ),
        settings=configured,
        index_cache={},
    )
    reasons = [t.reason for t in outcome.state["transitions"]]
    assert any("[answered by groq:openai/gpt-oss-120b]" in r for r in reasons)
    assert any("[answered by google:gemini-3.8-flash]" in r for r in reasons)
    assert str(outcome.summary.status) == "fixed"


def test_pytest_outcomes_are_only_trusted_when_complete() -> None:
    from patchpilot_agent.testresults import belongs_to, parse_pytest

    full = "FAILED tests/a.py::t1 - x\nFAILED tests/b.py::t2\n2 failed, 3 passed in 0.1s\n"
    outcome = parse_pytest(full)
    assert outcome is not None and outcome.failed == {"tests/a.py::t1", "tests/b.py::t2"}
    assert parse_pytest("FAILED tests/a.py::t1\n2 failed in 0.1s\n") is None  # truncated
    assert parse_pytest("no summary at all") is None
    assert belongs_to("tests/test_x.py::t", ["benchmark/toy/tests/test_x.py"])
    assert not belongs_to("tests/test_y.py::t", ["benchmark/toy/tests/test_x.py"])


def test_a_router_timeout_is_retried_once_and_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    from patchpilot_agent.adapters import http as transport
    from patchpilot_core.errors import ModelAdapterError

    calls: list[str] = []

    def hang(url: str, **_: Any) -> httpx.Response:
        calls.append(url)
        raise httpx.ReadTimeout("no reply")

    monkeypatch.setattr(httpx, "post", hang)
    monkeypatch.setattr(transport, "_sleep", lambda _: None)
    adapter = build_adapter("router:auto", router_settings(llm_max_retries=3))
    with pytest.raises(ModelAdapterError) as caught:
        adapter.complete([ChatMessage(role="user", content="plan")])
    assert len(calls) == 2  # one try plus one retry, not four
    assert "router's chain" in (caught.value.remediation or "")

"""Model selection.

A model is named ``provider:model``. The provider decides which adapter is
built and which credentials are required; the rest of the system only ever sees
the ``LLMAdapter`` protocol.

Supported providers:

``mock``           deterministic test doubles, always available, no network
``openai``         api.openai.com (or any OpenAI-compatible gateway)
``anthropic``      the Anthropic Messages API
``groq``           GroqCloud (OpenAI-compatible), e.g. ``groq:openai/gpt-oss-120b``
``router``         one endpoint in front of many models, e.g. ``router:auto``
``openai-compat``  an explicit OpenAI-compatible base URL
``ollama``/``local``/``vllm``/``lmstudio``  local servers speaking the same format
"""

from __future__ import annotations

from dataclasses import dataclass

from patchpilot_core.config import Settings, get_settings
from patchpilot_core.costs import lookup_pricing
from patchpilot_core.errors import ConfigurationError
from patchpilot_core.interfaces import LLMAdapter

from .anthropic import AnthropicAdapter
from .mock import MOCK_VARIANTS, MockAdapter
from .openai_compat import OpenAICompatAdapter

LOCAL_PROVIDERS = {"ollama": "http://localhost:11434/v1", "lmstudio": "http://localhost:1234/v1"}


@dataclass(slots=True)
class ModelInfo:
    """What the API exposes about a selectable model."""

    id: str
    provider: str
    model: str
    available: bool
    reason: str
    is_test_double: bool
    pricing_known: bool
    input_per_mtok: float | None = None
    output_per_mtok: float | None = None


def split_model(identifier: str) -> tuple[str, str]:
    if ":" not in identifier:
        raise ConfigurationError(
            f"model {identifier!r} must be written as 'provider:model'",
            remediation="For example: mock:deterministic, openai:gpt-4o-mini.",
        )
    provider, model = identifier.split(":", 1)
    return provider.strip().lower(), model.strip()


def build_adapter(identifier: str, settings: Settings | None = None) -> LLMAdapter:
    settings = settings or get_settings()
    provider, model = split_model(identifier)

    if provider == "mock":
        if model not in MOCK_VARIANTS:
            raise ConfigurationError(
                f"unknown mock variant {model!r}",
                remediation=f"Use one of: {', '.join(MOCK_VARIANTS)}.",
            )
        return MockAdapter(model)

    if provider == "openai":
        if not settings.openai_api_key:
            raise ConfigurationError(
                "no OpenAI API key configured",
                remediation=(
                    "Set PATCHPILOT_OPENAI_API_KEY, or use mock:deterministic / a local "
                    "provider for an offline run."
                ),
                context={"model": identifier},
            )
        return OpenAICompatAdapter(
            model,
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
            name="openai",
        )

    if provider == "anthropic":
        if not settings.anthropic_api_key:
            raise ConfigurationError(
                "no Anthropic API key configured",
                remediation=(
                    "Set PATCHPILOT_ANTHROPIC_API_KEY, or use mock:deterministic for an "
                    "offline run."
                ),
                context={"model": identifier},
            )
        return AnthropicAdapter(
            model,
            api_key=settings.anthropic_api_key,
            base_url=settings.anthropic_base_url,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )

    if provider == "groq":
        if not settings.groq_api_key:
            raise ConfigurationError(
                "no Groq API key configured",
                remediation=(
                    "Set PATCHPILOT_GROQ_API_KEY (create one at console.groq.com/keys), or "
                    "use mock:deterministic for an offline run."
                ),
                context={"model": identifier},
            )
        if not model:
            raise ConfigurationError(
                "no Groq model named",
                remediation="Write it as groq:<model>, for example groq:openai/gpt-oss-120b.",
            )
        return OpenAICompatAdapter(
            model,
            base_url=settings.groq_base_url,
            api_key=settings.groq_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
            name="groq",
            default_max_tokens=settings.groq_max_tokens,
            extra_payload=_groq_extras(model, settings),
        )

    if provider == "router":
        if not settings.router_api_key:
            raise ConfigurationError(
                "no model-router API key configured",
                remediation=(
                    "Set PATCHPILOT_ROUTER_API_KEY (and PATCHPILOT_ROUTER_BASE_URL if the "
                    "router is not at http://127.0.0.1:31415/v1)."
                ),
                context={"model": identifier},
            )
        return OpenAICompatAdapter(
            model or "auto",
            base_url=settings.router_base_url,
            api_key=settings.router_api_key,
            timeout=settings.llm_timeout_seconds,
            # The router already falls back across models; re-sending a request
            # it could not answer mostly re-picks the same slow model.
            max_retries=min(settings.llm_max_retries, 1),
            name="router",
            default_max_tokens=settings.router_max_tokens,
        )

    if provider in ("openai-compat", "local", "vllm", *LOCAL_PROVIDERS):
        base_url = settings.openai_base_url
        if provider in LOCAL_PROVIDERS and base_url == "https://api.openai.com/v1":
            base_url = LOCAL_PROVIDERS[provider]
        return OpenAICompatAdapter(
            model,
            base_url=base_url,
            api_key=settings.openai_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
            name=provider,
        )

    raise ConfigurationError(
        f"unknown model provider {provider!r}",
        remediation=(
            "Supported providers: mock, openai, anthropic, groq, router, openai-compat, ollama, "
            "lmstudio, vllm, local."
        ),
    )


def _groq_extras(model: str, settings: Settings) -> dict[str, str] | None:
    if model.startswith("openai/gpt-oss") and settings.groq_reasoning_effort:
        return {"reasoning_effort": settings.groq_reasoning_effort}
    if model.startswith("qwen/"):
        # Qwen models otherwise wrap their reasoning in <think> tags in the answer.
        return {"reasoning_format": "hidden"}
    return None


_GROQ_NOT_FOR_CODE = ("whisper", "guard", "orpheus", "tts", "playai", "safeguard")
_GROQ_CACHE: dict[str, tuple[float, list[str]]] = {}
_GROQ_CACHE_SECONDS = 600.0


def groq_models(settings: Settings) -> list[str]:
    """Groq models to offer: the configured ones Groq still serves, then the rest.

    Groq retires models often, so with a key the live ``/models`` list decides
    (cached for ten minutes). Speech and safety-classifier models are left out.
    Without a key, or when Groq is unreachable, the configured list is used.
    """
    configured = settings.groq_model_list
    if not settings.groq_api_key:
        return configured
    import time

    import httpx

    key = settings.groq_base_url
    cached = _GROQ_CACHE.get(key)
    if cached is not None and time.monotonic() - cached[0] < _GROQ_CACHE_SECONDS:
        live = cached[1]
    else:
        try:
            response = httpx.get(
                f"{settings.groq_base_url.rstrip('/')}/models",
                headers={"Authorization": f"Bearer {settings.groq_api_key}"},
                timeout=5.0,
            )
            response.raise_for_status()
            live = [
                str(item["id"])
                for item in response.json().get("data", [])
                if item.get("active", True)
                and int(item.get("context_window") or 0) >= 32_000
                and not any(marker in str(item["id"]) for marker in _GROQ_NOT_FOR_CODE)
            ]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return configured
        _GROQ_CACHE[key] = (time.monotonic(), live)
    ordered = [name for name in configured if name in live]
    return ordered + sorted(name for name in live if name not in ordered)


_ROUTER_CACHE: dict[str, tuple[float, list[str]]] = {}


def router_models(settings: Settings) -> list[str]:
    """The router's switching modes first, then every model it currently offers."""
    configured = settings.router_model_list
    if not settings.router_api_key:
        return configured
    import time

    import httpx

    key = settings.router_base_url
    cached = _ROUTER_CACHE.get(key)
    if cached is not None and time.monotonic() - cached[0] < _GROQ_CACHE_SECONDS:
        live = cached[1]
    else:
        try:
            response = httpx.get(
                f"{settings.router_base_url.rstrip('/')}/models",
                headers={"Authorization": f"Bearer {settings.router_api_key}"},
                timeout=5.0,
            )
            response.raise_for_status()
            live = [
                str(item["id"])
                for item in response.json().get("data", [])
                if item.get("available", True)
            ]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return configured
        _ROUTER_CACHE[key] = (time.monotonic(), live)
    return configured + [name for name in live if name not in configured]


def describe_models(settings: Settings | None = None) -> list[ModelInfo]:
    """Everything selectable in the UI, with an honest availability reason."""
    settings = settings or get_settings()
    infos: list[ModelInfo] = []

    for variant in MOCK_VARIANTS:
        identifier = f"mock:{variant}"
        infos.append(
            ModelInfo(
                id=identifier,
                provider="mock",
                model=variant,
                available=True,
                reason=(
                    "Rule-based repair baseline (no answer key, no model); runs offline."
                    if variant == "heuristic"
                    else "Deterministic test double; runs offline."
                ),
                is_test_double=True,
                pricing_known=True,
                input_per_mtok=0.0,
                output_per_mtok=0.0,
            )
        )

    hosted = [
        ("openai", "gpt-4o-mini", bool(settings.openai_api_key), "PATCHPILOT_OPENAI_API_KEY"),
        ("openai", "gpt-4o", bool(settings.openai_api_key), "PATCHPILOT_OPENAI_API_KEY"),
        (
            "anthropic",
            "claude-opus-5",
            bool(settings.anthropic_api_key),
            "PATCHPILOT_ANTHROPIC_API_KEY",
        ),
        (
            "anthropic",
            "claude-sonnet-5",
            bool(settings.anthropic_api_key),
            "PATCHPILOT_ANTHROPIC_API_KEY",
        ),
        (
            "anthropic",
            "claude-haiku-4-5",
            bool(settings.anthropic_api_key),
            "PATCHPILOT_ANTHROPIC_API_KEY",
        ),
    ]
    hosted += [
        ("groq", name, bool(settings.groq_api_key), "PATCHPILOT_GROQ_API_KEY")
        for name in groq_models(settings)
    ]
    for name in router_models(settings):
        switching = name.startswith("auto")
        infos.append(
            ModelInfo(
                id=f"router:{name}",
                provider="router",
                model=name,
                available=bool(settings.router_api_key),
                reason=(
                    (
                        "Router: picks a model per request and switches when one runs out."
                        if switching
                        else "Router: always this model (no switching)."
                    )
                    if settings.router_api_key
                    else "Not configured: set PATCHPILOT_ROUTER_API_KEY to enable."
                ),
                is_test_double=False,
                pricing_known=True,
                input_per_mtok=0.0,
                output_per_mtok=0.0,
            )
        )

    for provider, model, configured, env_var in hosted:
        identifier = f"{provider}:{model}"
        pricing = lookup_pricing(identifier)
        infos.append(
            ModelInfo(
                id=identifier,
                provider=provider,
                model=model,
                available=configured,
                reason=("Ready." if configured else f"Not configured: set {env_var} to enable."),
                is_test_double=False,
                pricing_known=pricing is not None,
                input_per_mtok=pricing.input_per_mtok if pricing else None,
                output_per_mtok=pricing.output_per_mtok if pricing else None,
            )
        )

    return infos

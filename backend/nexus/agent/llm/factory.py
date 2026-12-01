"""``get_llm(settings)`` — the one place that turns configuration into an :class:`LLMClient`.

* ``llm_provider``: ``openai`` (Responses API, primary) | ``openai_compatible`` (Chat Completions
  against ``llm_base_url``) | ``anthropic`` | ``gemini`` | ``none``.
* Keys only from the environment (``core.config.provider_api_key``). No key -> ``None`` = offline
  mode (an ``openai_compatible`` endpoint with a base URL works without a key, e.g. a local server).
* Role -> model: ``llm_model_fast`` / ``llm_model`` / ``llm_model_strong``.

Re-exports :class:`MockLLM` and :class:`UsageMeter` for convenience.
"""
from __future__ import annotations

import logging
from typing import Any

from .base import LLMClient, log_llm_event
from .mock import MockLLM
from .usage import MeteredLLM, UsageMeter

__all__ = ["get_llm", "llm_status", "list_available_models", "MockLLM", "UsageMeter", "MeteredLLM", "PROVIDERS"]

logger = logging.getLogger("nexus.llm")

PROVIDERS = ("openai", "openai_compatible", "anthropic", "gemini", "none")


def _provider(settings: Any) -> str:
    return str(getattr(settings, "llm_provider", "none") or "none").strip().lower()


def get_llm(settings: Any = None, *, client: Any = None, **adapter_kw: Any) -> LLMClient | None:
    """Configured LLM client, or ``None`` when no provider/key is available (offline mode).

    ``client`` injects a pre-built SDK client (tests); ``adapter_kw`` is passed to the adapter.
    """
    if settings is None:
        from nexus.core.config import get_settings

        settings = get_settings()
    provider = _provider(settings)
    if provider in ("none", "", "offline"):
        return None
    from nexus.core.config import provider_api_key

    key = provider_api_key(provider)
    base_url = getattr(settings, "llm_base_url", None)
    if provider == "openai":
        if not key and client is None:
            return None
        from .openai_responses import OpenAIResponsesAdapter

        return OpenAIResponsesAdapter(settings, client=client, api_key=key, **adapter_kw)
    if provider == "openai_compatible":
        if not base_url and not key and client is None:
            return None
        from .chat_completions import ChatCompletionsAdapter

        return ChatCompletionsAdapter(settings, client=client, api_key=key, base_url=base_url, **adapter_kw)
    if provider == "anthropic":
        if not key and client is None:
            return None
        from .anthropic_client import AnthropicAdapter

        _warn_model_family(settings, provider, ("claude",))
        return AnthropicAdapter(settings, client=client, api_key=key, **adapter_kw)
    if provider == "gemini":
        if not key and client is None:
            return None
        from .gemini_client import GeminiAdapter

        _warn_model_family(settings, provider, ("gemini", "gemma"))
        return GeminiAdapter(settings, client=client, api_key=key, **adapter_kw)
    logger.warning("unknown llm_provider %r; running offline", provider)
    return None


def _warn_model_family(settings: Any, provider: str, prefixes: tuple[str, ...]) -> None:
    for attr in ("llm_model_fast", "llm_model", "llm_model_strong"):
        m = str(getattr(settings, attr, "") or "")
        if m and not m.lower().startswith(prefixes):
            log_llm_event("config_warning", provider=provider, setting=attr, model=m,
                          note="model id does not look like a model of this provider; set NEXUS_LLM_MODEL*")


def llm_status(settings: Any = None) -> dict[str, Any]:
    """Secret-free description of the LLM configuration (for /api/health and the UI)."""
    if settings is None:
        from nexus.core.config import get_settings

        settings = get_settings()
    from nexus.core.config import provider_api_key

    provider = _provider(settings)
    has_key = bool(provider_api_key(provider)) if provider in PROVIDERS[:4] else False
    available = provider != "none" and (has_key or (provider == "openai_compatible"
                                                    and bool(getattr(settings, "llm_base_url", None))))
    return {
        "provider": provider,
        "available": available,
        "mode": "llm" if available else "offline",
        "has_key": has_key,
        "models": {"fast": getattr(settings, "llm_model_fast", None), "default": getattr(settings, "llm_model", None),
                   "strong": getattr(settings, "llm_model_strong", None)},
        "base_url": getattr(settings, "llm_base_url", None) if provider == "openai_compatible" else None,
    }


def list_available_models(client: Any) -> list[str] | None:
    """Model ids the provider reports for this key (``None`` if the client cannot list models)."""
    inner = getattr(client, "inner", client)  # MeteredLLM
    fn = getattr(inner, "list_models", None)
    if not callable(fn):
        return None
    return list(fn())

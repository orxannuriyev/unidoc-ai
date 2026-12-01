"""Provider-independent LLM layer (contract: :mod:`nexus.agent.llm.base`).

Typical use::

    from nexus.agent.llm import get_llm, Message
    llm = get_llm(settings)            # None => offline mode
    if llm:
        r = llm.complete([Message.system("..."), Message.user("...")], role="fast")
"""
from __future__ import annotations

from .base import (
    LLMAuthError,
    LLMBadResponse,
    LLMClient,
    LLMError,
    LLMInvalidRequest,
    LLMRateLimited,
    LLMResponse,
    LLMTimeout,
    LLMUnavailable,
    Message,
    ToolCall,
    Usage,
)
from .factory import get_llm, list_available_models, llm_status
from .mock import MockLLM, json_response, text_response, tool_call_response
from .usage import MeteredLLM, UsageMeter, estimate_cost

__all__ = [
    "LLMAuthError", "LLMBadResponse", "LLMClient", "LLMError", "LLMInvalidRequest", "LLMRateLimited",
    "LLMResponse", "LLMTimeout", "LLMUnavailable", "Message", "ToolCall", "Usage",
    "get_llm", "list_available_models", "llm_status",
    "MockLLM", "json_response", "text_response", "tool_call_response",
    "MeteredLLM", "UsageMeter", "estimate_cost",
]

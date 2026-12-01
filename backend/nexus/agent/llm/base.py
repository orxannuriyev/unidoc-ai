"""Provider-independent LLM contract (ARCHITECTURE.md §5, WF2 shared contract (1)).

Every adapter (OpenAI Responses, Chat Completions, Anthropic, Gemini, MockLLM) maps these
internal types to and from its wire format, so agent code never imports a provider SDK.

* :class:`Message` / :class:`ToolCall` — conversation items (``role='tool'`` answers a call by
  ``tool_call_id``).
* :class:`LLMResponse` — text, tool calls, strictly parsed JSON (``parsed``) for
  ``response_schema`` calls, normalised :class:`Usage`, latency, estimated cost (``None`` when
  the model's price is unknown — never invented) and an opaque ``provider_state`` (e.g. the
  OpenAI encrypted reasoning items, Anthropic thinking blocks, Gemini thought signatures) that
  must be replayed with the assistant turn in a tool loop. Use :meth:`LLMResponse.to_message`
  to append the assistant turn: it carries ``provider_state`` along.
* :class:`LLMClient` — the protocol: ``complete(messages, *, tools, response_schema, role,
  reasoning_effort, max_output_tokens, temperature)``.
* :class:`LLMError` and subclasses — the only exceptions callers need to handle.

Shared helpers used by the adapters live here too: strict JSON-schema conversion, retry with
bounded exponential backoff, exception classification and secret-free structured logging.
"""
from __future__ import annotations

import copy
import json
import logging
import random
import re
import time
from typing import Any, Callable, Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, Field

__all__ = [
    "Role",
    "ModelRole",
    "Message",
    "ToolCall",
    "Usage",
    "LLMResponse",
    "LLMClient",
    "LLMError",
    "LLMUnavailable",
    "LLMAuthError",
    "LLMTimeout",
    "LLMRateLimited",
    "LLMBadResponse",
    "LLMInvalidRequest",
    "RetryPolicy",
    "call_with_retries",
    "classify_exception",
    "to_strict_schema",
    "drop_optional_nulls",
    "normalize_response_schema",
    "parse_json_text",
    "model_for_role",
    "log_llm_event",
]

logger = logging.getLogger("nexus.llm")

Role = Literal["system", "user", "assistant", "tool"]
ModelRole = Literal["fast", "default", "strong"]


# --------------------------------------------------------------------------- data types


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class Message(BaseModel):
    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    #: opaque provider state of an assistant turn (reasoning items, thinking blocks, thought
    #: signatures) replayed by the adapter that produced it; never serialised.
    provider_state: Any = Field(default=None, exclude=True, repr=False)

    @classmethod
    def system(cls, content: str) -> "Message":
        return cls(role="system", content=content)

    @classmethod
    def user(cls, content: str) -> "Message":
        return cls(role="user", content=content)

    @classmethod
    def assistant(cls, content: str = "", tool_calls: list[ToolCall] | None = None) -> "Message":
        return cls(role="assistant", content=content, tool_calls=list(tool_calls or []))

    @classmethod
    def tool(cls, tool_call_id: str, content: str, name: str | None = None) -> "Message":
        return cls(role="tool", content=content, tool_call_id=tool_call_id, name=name)


class Usage(BaseModel):
    """Token usage normalised to OpenAI semantics.

    ``input_tokens`` includes cached input; ``output_tokens`` includes reasoning tokens.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cached_input_tokens=self.cached_input_tokens + other.cached_input_tokens,
            reasoning_tokens=self.reasoning_tokens + other.reasoning_tokens,
        )


class LLMResponse(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    parsed: dict[str, Any] | None = None
    usage: Usage = Field(default_factory=Usage)
    model: str = ""
    latency_ms: float = 0.0
    cost_usd: float | None = None
    provider_state: Any = Field(default=None, repr=False)
    #: provider + stop reason etc. (diagnostics; not part of the answer)
    finish_reason: str | None = None
    attempts: int = 1

    def to_message(self) -> Message:
        """The assistant turn to append to the conversation (keeps ``provider_state``)."""
        return Message(role="assistant", content=self.text, tool_calls=list(self.tool_calls),
                       provider_state=self.provider_state)


@runtime_checkable
class LLMClient(Protocol):
    provider: str

    def complete(
        self,
        messages: list[Message],
        *,
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
        role: ModelRole = "default",
        reasoning_effort: str | None = None,
        max_output_tokens: int | None = None,
        temperature: float | None = None,
    ) -> LLMResponse: ...


# --------------------------------------------------------------------------- errors


class LLMError(RuntimeError):
    """Base class. ``retriable`` errors are retried by the adapters (bounded)."""

    retriable: bool = False

    def __init__(self, message: str, *, provider: str | None = None, model: str | None = None,
                 status: int | None = None, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.provider = provider
        self.model = model
        self.status = status
        self.retry_after = retry_after

    def to_dict(self) -> dict[str, Any]:
        return {"type": type(self).__name__, "message": str(self), "provider": self.provider,
                "model": self.model, "status": self.status}


class LLMUnavailable(LLMError):
    """Provider unreachable / 5xx / overloaded / not configured."""

    retriable = True


class LLMAuthError(LLMUnavailable):
    """Missing / invalid key or no permission for the model (never retried)."""

    retriable = False


class LLMTimeout(LLMError):
    retriable = True


class LLMRateLimited(LLMError):
    retriable = True


class LLMBadResponse(LLMError):
    """The provider answered, but the answer is unusable (invalid JSON, refusal, truncated)."""

    retriable = False


class LLMInvalidRequest(LLMBadResponse):
    """4xx: the request was rejected (unsupported parameter, schema problem, unknown model)."""

    retriable = False


_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|AIza[0-9A-Za-z_\-]{20,}|(?i:bearer)\s+[A-Za-z0-9._\-]{12,})")


def redact(text: str) -> str:
    """Remove anything that looks like an API key from a message before logging / raising."""
    return _SECRET_RE.sub("[REDACTED]", text or "")


def _header(e: Any, name: str) -> str | None:
    resp = getattr(e, "response", None)
    headers = getattr(resp, "headers", None)
    if headers is None:
        return None
    try:
        return headers.get(name)
    except Exception:  # noqa: BLE001
        return None


def classify_exception(e: BaseException, *, provider: str, model: str | None = None) -> LLMError:
    """Map an SDK / transport exception to an :class:`LLMError` (duck-typed, SDK independent)."""
    if isinstance(e, LLMError):
        return e
    name = type(e).__name__
    status = getattr(e, "status_code", None)
    if status is None:
        code = getattr(e, "code", None)
        status = code if isinstance(code, int) else None
    retry_after: float | None = None
    ra = _header(e, "retry-after")
    if ra:
        try:
            retry_after = float(ra)
        except ValueError:
            retry_after = None
    msg = redact(f"{name}: {str(e)[:500]}")
    kw: dict[str, Any] = dict(provider=provider, model=model, status=status, retry_after=retry_after)
    if "Timeout" in name or isinstance(e, TimeoutError) or status in (408, 504):
        return LLMTimeout(msg, **kw)
    if status == 429 or "RateLimit" in name:
        return LLMRateLimited(msg, **kw)
    if status in (401, 403) or "Authentication" in name or "PermissionDenied" in name:
        return LLMAuthError(msg, **kw)
    if status is not None and status >= 500:
        return LLMUnavailable(msg, **kw)
    if status is not None and 400 <= status < 500:
        return LLMInvalidRequest(msg, **kw)
    if "Connection" in name or isinstance(e, ConnectionError) or "Overloaded" in name:
        return LLMUnavailable(msg, **kw)
    return LLMUnavailable(msg, **kw) if "APIError" in name else LLMBadResponse(msg, **kw)


# --------------------------------------------------------------------------- retries

T = TypeVar("T")


class RetryPolicy(BaseModel):
    max_retries: int = 2          # retries AFTER the first attempt
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0
    jitter: float = 0.25          # +- fraction of the delay
    max_retry_after_s: float = 30.0

    def delay(self, attempt: int, err: LLMError | None = None) -> float:
        if err is not None and err.retry_after is not None:
            return max(0.0, min(err.retry_after, self.max_retry_after_s))
        d = min(self.max_delay_s, self.base_delay_s * (2 ** attempt))
        return max(0.0, d * (1 + random.uniform(-self.jitter, self.jitter)))


def call_with_retries(
    fn: Callable[[], T],
    *,
    provider: str,
    model: str | None,
    policy: RetryPolicy,
    sleep: Callable[[float], None] = time.sleep,
    on_retry: Callable[[int, LLMError, float], None] | None = None,
) -> tuple[T, int]:
    """Run ``fn`` with bounded retries on retriable errors. Returns ``(result, attempts)``."""
    attempt = 0
    while True:
        try:
            return fn(), attempt + 1
        except Exception as e:  # noqa: BLE001
            err = classify_exception(e, provider=provider, model=model)
            if not err.retriable or attempt >= policy.max_retries:
                if err is not e:
                    raise err from e
                raise
            d = policy.delay(attempt, err)
            if on_retry:
                on_retry(attempt + 1, err, d)
            log_llm_event("retry", provider=provider, model=model, attempt=attempt + 1, error=type(err).__name__,
                          status=err.status, delay_s=round(d, 3))
            sleep(d)
            attempt += 1


# --------------------------------------------------------------------------- JSON schema helpers

_STRICT_DROP = {"title", "default", "examples", "readOnly", "writeOnly", "deprecated", "$schema", "$id",
                "$comment", "discriminator"}
_STRICT_STRING_FORMATS = {"date-time", "time", "date", "duration", "email", "hostname", "ipv4", "ipv6", "uuid"}
_STRICT_TO_DESCRIPTION = {"minLength", "maxLength", "uniqueItems", "minProperties", "maxProperties", "contentEncoding",
                          "contentMediaType"}
_STRICT_UNSUPPORTED = {"not", "if", "then", "else", "patternProperties", "dependentRequired", "dependentSchemas",
                       "propertyNames", "unevaluatedProperties", "prefixItems", "contains"}


class _NotStrict(Exception):
    pass


def _strict_node(node: Any, path: str) -> Any:
    if isinstance(node, list):
        return [_strict_node(n, path) for n in node]
    if not isinstance(node, dict):
        return node
    if any(k in node for k in _STRICT_UNSUPPORTED):
        raise _NotStrict(f"{path}: unsupported keyword")
    out: dict[str, Any] = {}
    notes: list[str] = []
    if "default" in node and node["default"] is not None:
        notes.append(f"default: {json.dumps(node['default'], ensure_ascii=False, default=str)}")
    for k, v in node.items():
        if k in _STRICT_DROP:
            continue
        if k in _STRICT_TO_DESCRIPTION:
            notes.append(f"{k}: {v}")
            continue
        if k == "format" and v not in _STRICT_STRING_FORMATS:
            notes.append(f"format: {v}")
            continue
        if k == "oneOf":
            out["anyOf"] = _strict_node(v, path + "/oneOf")
            continue
        if k == "allOf":
            if isinstance(v, list) and len(v) == 1:
                merged = _strict_node(v[0], path + "/allOf")
                for mk, mv in merged.items():
                    out.setdefault(mk, mv)
                continue
            raise _NotStrict(f"{path}: allOf with several schemas")
        if k == "properties":
            out[k] = {pk: _strict_node(pv, f"{path}/{pk}") for pk, pv in v.items()}
            continue
        if k in ("$defs", "definitions"):
            out["$defs"] = {dk: _strict_node(dv, f"#/$defs/{dk}") for dk, dv in v.items()}
            continue
        if k in ("items", "anyOf", "additionalProperties"):
            out[k] = _strict_node(v, f"{path}/{k}") if isinstance(v, (dict, list)) else v
            continue
        if k == "$ref" and isinstance(v, str):
            out[k] = v.replace("#/definitions/", "#/$defs/")
            continue
        out[k] = v
    is_object = out.get("type") == "object" or (isinstance(out.get("type"), list) and "object" in out["type"]) \
        or "properties" in out
    if is_object:
        ap = out.get("additionalProperties")
        if ap not in (None, False):
            raise _NotStrict(f"{path}: free-form object (additionalProperties)")
        if "properties" not in out:
            raise _NotStrict(f"{path}: object without declared properties")
        props: dict[str, Any] = out.get("properties") or {}
        required = set(node.get("required") or [])
        for pk, pv in list(props.items()):
            if pk not in required:
                props[pk] = _nullable(pv)
        out["properties"] = props
        out["required"] = list(props)
        out["additionalProperties"] = False
    if "$ref" in out and len(out) > 1:
        # keep only the description next to a $ref
        out = {"$ref": out["$ref"], **({"description": out["description"]} if "description" in out else {})}
    if notes:
        desc = out.get("description")
        extra = "(" + "; ".join(notes) + ")"
        if "$ref" not in out or desc is not None:
            out["description"] = f"{desc} {extra}".strip() if desc else extra
    return out


def _is_nullable(s: dict[str, Any]) -> bool:
    t = s.get("type")
    if t == "null" or (isinstance(t, list) and "null" in t):
        return True
    return any(isinstance(a, dict) and _is_nullable(a) for a in s.get("anyOf") or [])


def _nullable(s: Any) -> Any:
    if not isinstance(s, dict) or _is_nullable(s):
        return s
    t = s.get("type")
    if isinstance(t, str) and set(s) <= {"type", "description", "enum", "format", "pattern", "minimum", "maximum",
                                         "exclusiveMinimum", "exclusiveMaximum", "multipleOf"} and "enum" not in s:
        return {**s, "type": [t, "null"]}
    desc = s.get("description")
    inner = {k: v for k, v in s.items() if k != "description"}
    out: dict[str, Any] = {"anyOf": [inner, {"type": "null"}]}
    if desc:
        out["description"] = desc
    return out


def to_strict_schema(schema: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Convert a (pydantic-generated) JSON schema to OpenAI strict-mode form.

    Strict mode needs ``additionalProperties: false`` and every property listed in
    ``required``; optional properties become nullable (``None`` is dropped again by
    :func:`drop_optional_nulls` before validation). Returns ``(schema, strict_ok)``. When the
    schema cannot be expressed strictly (free-form dicts, ``not``/``if``, ...) the cleaned
    original is returned with ``strict_ok=False`` and should be sent with ``strict: false``.
    """
    src = copy.deepcopy(schema or {"type": "object", "properties": {}})
    try:
        out = _strict_node(src, "#")
        if out.get("type") != "object":
            raise _NotStrict("root must be an object")
        return out, True
    except _NotStrict:
        cleaned = _clean_loose(src)
        return cleaned, False


def _clean_loose(node: Any) -> Any:
    if isinstance(node, list):
        return [_clean_loose(n) for n in node]
    if not isinstance(node, dict):
        return node
    return {k: _clean_loose(v) for k, v in node.items() if k not in ("title", "$schema")}


def _resolve_ref(schema_root: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    seen = 0
    while isinstance(node, dict) and "$ref" in node and seen < 20:
        ref = node["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            return node
        cur: Any = schema_root
        for part in ref[2:].split("/"):
            if part == "definitions" and "definitions" not in cur and "$defs" in cur:
                part = "$defs"
            cur = cur.get(part, {}) if isinstance(cur, dict) else {}
        node = cur
        seen += 1
    return node


def drop_optional_nulls(value: Any, schema: dict[str, Any], _root: dict[str, Any] | None = None) -> Any:
    """Remove ``null`` values that strict mode forced into *optional* properties.

    Walks ``value`` alongside the ORIGINAL (non-strict) ``schema``: a key that was not
    ``required`` and whose value is ``None`` is dropped, so pydantic defaults apply.
    """
    root = _root if _root is not None else (schema or {})
    node = _resolve_ref(root, schema or {})
    if isinstance(value, dict) and isinstance(node, dict):
        props = node.get("properties")
        if not isinstance(props, dict):
            for alt in node.get("anyOf") or node.get("oneOf") or []:
                alt_r = _resolve_ref(root, alt)
                if isinstance(alt_r, dict) and isinstance(alt_r.get("properties"), dict):
                    return drop_optional_nulls(value, alt_r, root)
            return value
        required = set(node.get("required") or [])
        out = {}
        for k, v in value.items():
            if v is None and k not in required:
                continue
            out[k] = drop_optional_nulls(v, props.get(k, {}), root) if k in props else v
        return out
    if isinstance(value, list) and isinstance(node, dict):
        items = node.get("items")
        if isinstance(items, dict):
            return [drop_optional_nulls(v, items, root) for v in value]
        for alt in node.get("anyOf") or []:
            alt_r = _resolve_ref(root, alt)
            if isinstance(alt_r, dict) and isinstance(alt_r.get("items"), dict):
                return [drop_optional_nulls(v, alt_r["items"], root) for v in value]
    return value


def normalize_response_schema(response_schema: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Accept a raw JSON schema or ``{"name": ..., "schema": {...}}``; returns ``(name, schema)``."""
    if "schema" in response_schema and isinstance(response_schema["schema"], dict) and "type" not in response_schema:
        name = str(response_schema.get("name") or response_schema["schema"].get("title") or "output")
        schema = response_schema["schema"]
    else:
        name = str(response_schema.get("title") or "output")
        schema = response_schema
    name = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:64] or "output"
    return name, schema


_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def parse_json_text(text: str, *, provider: str, model: str | None) -> dict[str, Any]:
    """Parse a structured-output answer; raise :class:`LLMBadResponse` when it is not a JSON object."""
    t = (text or "").strip()
    m = _FENCE_RE.match(t)
    if m:
        t = m.group(1)
    try:
        val = json.loads(t)
    except json.JSONDecodeError as e:
        raise LLMBadResponse(f"structured output is not valid JSON: {e.msg} at {e.pos}",
                             provider=provider, model=model) from None
    if not isinstance(val, dict):
        raise LLMBadResponse("structured output is not a JSON object", provider=provider, model=model)
    return val


def parse_arguments(raw: Any, *, provider: str, model: str | None, tool: str) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if raw in (None, ""):
        return {}
    try:
        val = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as e:
        raise LLMBadResponse(f"tool call '{tool}' has invalid JSON arguments: {e}", provider=provider,
                             model=model) from None
    if not isinstance(val, dict):
        raise LLMBadResponse(f"tool call '{tool}' arguments are not an object", provider=provider, model=model)
    return val


# --------------------------------------------------------------------------- settings helpers


def model_for_role(settings: Any, role: str) -> str:
    """Role -> model id from settings (``llm_model_fast`` / ``llm_model`` / ``llm_model_strong``)."""
    if role == "fast":
        return getattr(settings, "llm_model_fast", None) or settings.llm_model
    if role == "strong":
        return getattr(settings, "llm_model_strong", None) or settings.llm_model
    return settings.llm_model


def log_llm_event(event: str, **fields: Any) -> None:
    """One structured log line per event. Never pass message contents or keys here."""
    if not logger.isEnabledFor(logging.INFO):
        return
    rec = {"event": event, **{k: v for k, v in fields.items() if v is not None}}
    try:
        line = json.dumps(rec, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        line = str(rec)
    logger.info("llm %s", redact(line))


def get_field(obj: Any, name: str, default: Any = None) -> Any:
    """Attribute or key access (SDK objects and plain dicts alike)."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def dump(obj: Any) -> Any:
    """SDK object -> plain JSON-able dict (for opaque provider state replay)."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {k: dump(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, (list, tuple)):
        return [dump(v) for v in obj]
    md = getattr(obj, "model_dump", None)
    if callable(md):
        try:
            return md(exclude_none=True, mode="json")
        except TypeError:
            return md(exclude_none=True)
    if hasattr(obj, "__dict__"):
        return {k: dump(v) for k, v in vars(obj).items() if not k.startswith("_") and v is not None}
    return obj


def ms_since(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)

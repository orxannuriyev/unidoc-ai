"""Cost estimation (``pricing.yaml``) and usage accounting.

* :func:`estimate_cost` — USD estimate for one call, ``None`` for models without a listed price.
* :class:`UsageMeter` — thread-safe accumulator of calls/tokens/cost/latency, per model and role.
* :class:`MeteredLLM` — wraps any :class:`~nexus.agent.llm.base.LLMClient` and records every call.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from .base import LLMClient, LLMResponse, Message, ModelRole, Usage

__all__ = ["PRICING_PATH", "ModelPrice", "load_pricing", "price_for", "estimate_cost", "UsageMeter", "MeteredLLM"]

PRICING_PATH = Path(__file__).resolve().parent / "pricing.yaml"


@dataclass(frozen=True)
class ModelPrice:
    model: str
    input: float
    cached_input: float | None
    output: float
    reasoning: bool = True
    min_effort: str | None = None
    status: str = "to verify"
    source: str | None = None
    retrieved: str | None = None


@lru_cache(maxsize=4)
def load_pricing(path: str | None = None) -> dict[str, ModelPrice]:
    p = Path(path) if path else PRICING_PATH
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    out: dict[str, ModelPrice] = {}
    for name, spec in (doc.get("models") or {}).items():
        spec = spec or {}
        try:
            out[str(name)] = ModelPrice(
                model=str(name), input=float(spec["input"]), output=float(spec["output"]),
                cached_input=float(spec["cached_input"]) if spec.get("cached_input") is not None else None,
                reasoning=bool(spec.get("reasoning", True)), min_effort=spec.get("min_effort"),
                status=str(spec.get("status", "to verify")), source=spec.get("source"),
                retrieved=str(spec.get("retrieved")) if spec.get("retrieved") else None,
            )
        except (KeyError, TypeError, ValueError):
            continue  # an incomplete entry is treated as "price unknown"
    return out


def price_for(model: str | None, pricing: dict[str, ModelPrice] | None = None) -> ModelPrice | None:
    """Exact model id, else the longest listed prefix followed by '-' (dated snapshots)."""
    if not model:
        return None
    table = pricing if pricing is not None else load_pricing()
    m = model.strip()
    if "/" in m:  # "models/gemini-..." or "openai/gpt-..." routing prefixes
        m = m.rsplit("/", 1)[-1]
    if m in table:
        return table[m]
    best: ModelPrice | None = None
    for name, p in table.items():
        if m.startswith(name + "-") and (best is None or len(name) > len(best.model)):
            best = p
    return best


def estimate_cost(model: str | None, usage: Usage, pricing: dict[str, ModelPrice] | None = None) -> float | None:
    p = price_for(model, pricing)
    if p is None:
        return None
    cached = min(max(usage.cached_input_tokens, 0), max(usage.input_tokens, 0))
    uncached = max(usage.input_tokens - cached, 0)
    cached_price = p.cached_input if p.cached_input is not None else p.input
    cost = (uncached * p.input + cached * cached_price + max(usage.output_tokens, 0) * p.output) / 1_000_000
    return round(cost, 8)


@dataclass
class _Bucket:
    calls: int = 0
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    unpriced_calls: int = 0
    latency_ms: float = 0.0
    errors: int = 0

    def add(self, resp: LLMResponse) -> None:
        self.calls += 1
        self.usage = self.usage + resp.usage
        self.latency_ms += float(resp.latency_ms or 0.0)
        if resp.cost_usd is None:
            self.unpriced_calls += 1
        else:
            self.cost_usd += resp.cost_usd

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "errors": self.errors,
            **self.usage.model_dump(),
            # cost of the priced calls only; unpriced_calls > 0 means the total is a lower bound
            "cost_usd": round(self.cost_usd, 6) if self.calls - self.unpriced_calls > 0 else None,
            "unpriced_calls": self.unpriced_calls,
            "latency_ms": round(self.latency_ms, 1),
        }


class UsageMeter:
    """Accumulates usage of many LLM calls (one investigation, one eval run, ...)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.total = _Bucket()
        self.by_model: dict[str, _Bucket] = {}
        self.by_role: dict[str, _Bucket] = {}
        self.by_purpose: dict[str, _Bucket] = {}

    def record(self, resp: LLMResponse, *, role: str | None = None, purpose: str | None = None) -> None:
        with self._lock:
            self.total.add(resp)
            self.by_model.setdefault(resp.model or "?", _Bucket()).add(resp)
            if role:
                self.by_role.setdefault(role, _Bucket()).add(resp)
            if purpose:
                self.by_purpose.setdefault(purpose, _Bucket()).add(resp)

    def record_error(self, *, role: str | None = None, purpose: str | None = None) -> None:
        with self._lock:
            self.total.errors += 1
            if role:
                self.by_role.setdefault(role, _Bucket()).errors += 1
            if purpose:
                self.by_purpose.setdefault(purpose, _Bucket()).errors += 1

    @property
    def calls(self) -> int:
        return self.total.calls

    @property
    def usage(self) -> Usage:
        return self.total.usage

    @property
    def cost_usd(self) -> float | None:
        return self.total.to_dict()["cost_usd"]

    def merge(self, other: "UsageMeter") -> None:
        with self._lock:
            for src, dst in ((other.by_model, self.by_model), (other.by_role, self.by_role),
                             (other.by_purpose, self.by_purpose)):
                for k, b in src.items():
                    d = dst.setdefault(k, _Bucket())
                    _merge_bucket(d, b)
            _merge_bucket(self.total, other.total)

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            out = self.total.to_dict()
            out["by_model"] = {k: b.to_dict() for k, b in self.by_model.items()}
            if self.by_role:
                out["by_role"] = {k: b.to_dict() for k, b in self.by_role.items()}
            if self.by_purpose:
                out["by_purpose"] = {k: b.to_dict() for k, b in self.by_purpose.items()}
            out["cost_note"] = "estimate from pricing.yaml (prices marked 'to verify'); None = unknown price"
            return out


def _merge_bucket(d: _Bucket, b: _Bucket) -> None:
    d.calls += b.calls
    d.usage = d.usage + b.usage
    d.cost_usd += b.cost_usd
    d.unpriced_calls += b.unpriced_calls
    d.latency_ms += b.latency_ms
    d.errors += b.errors


class MeteredLLM:
    """An :class:`LLMClient` that records every call of the wrapped client into a meter."""

    def __init__(self, inner: LLMClient, meter: UsageMeter | None = None, purpose: str | None = None) -> None:
        self.inner = inner
        self.meter = meter or UsageMeter()
        self.purpose = purpose
        self.provider = getattr(inner, "provider", "unknown")

    def complete(self, messages: list[Message], *, tools: list[dict[str, Any]] | None = None,
                 response_schema: dict[str, Any] | None = None, role: ModelRole = "default",
                 reasoning_effort: str | None = None, max_output_tokens: int | None = None,
                 temperature: float | None = None) -> LLMResponse:
        try:
            resp = self.inner.complete(messages, tools=tools, response_schema=response_schema, role=role,
                                       reasoning_effort=reasoning_effort, max_output_tokens=max_output_tokens,
                                       temperature=temperature)
        except Exception:
            self.meter.record_error(role=role, purpose=self.purpose)
            raise
        self.meter.record(resp, role=role, purpose=self.purpose)
        return resp

    def __getattr__(self, name: str) -> Any:  # list_models(), settings, ... of the wrapped client
        return getattr(self.inner, name)

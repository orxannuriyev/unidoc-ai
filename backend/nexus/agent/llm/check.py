"""Model verification CLI — run once a key exists::

    cd backend && ../.venv/bin/python -m nexus.agent.llm.check            # list + verify + 2 round trips
    ../.venv/bin/python -m nexus.agent.llm.check --no-roundtrip            # list + verify only
    ../.venv/bin/python -m nexus.agent.llm.check --role strong --json

1. lists the models the key can see (``list_available_models``);
2. verifies the configured role models (fast / default / strong) exist;
3. one tiny tool-call round trip (tool call -> tool result -> final text), exercising the
   reasoning-item replay;
4. one strict structured-output round trip;
and prints latency, tokens and estimated cost of each call. Exit code 0 = all checks passed,
1 = a check failed, 2 = no provider / key configured (offline mode).
Never prints the key. Costs a few hundred tokens on the configured models.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .base import LLMError, Message
from .factory import get_llm, list_available_models, llm_status
from .usage import UsageMeter

_ADD_TOOL = {
    "name": "add_numbers",
    "description": "Add two integers and return the sum.",
    "parameters": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                   "required": ["a", "b"]},
}
_SCHEMA = {
    "name": "check_answer",
    "schema": {"type": "object",
               "properties": {"answer": {"type": "integer"}, "unit": {"type": "string"},
                              "note": {"type": ["string", "null"]}},
               "required": ["answer", "unit", "note"], "additionalProperties": False},
}


def _row(label: str, resp: Any) -> dict[str, Any]:
    return {"check": label, "model": resp.model, "latency_ms": resp.latency_ms, "attempts": resp.attempts,
            **resp.usage.model_dump(), "cost_usd": resp.cost_usd}


def run_checks(llm: Any, settings: Any, *, roles: list[str], roundtrip: bool = True) -> dict[str, Any]:
    report: dict[str, Any] = {"status": llm_status(settings), "checks": [], "ok": True}
    meter = UsageMeter()
    try:
        models = list_available_models(llm)
    except LLMError as e:
        models = None
        report["ok"] = False
        report["list_models_error"] = e.to_dict()
    except Exception as e:  # noqa: BLE001
        models = None
        report["ok"] = False
        report["list_models_error"] = {"type": type(e).__name__, "message": str(e)[:300]}
    report["available_models"] = models
    configured = {r: llm.model_for(r) if hasattr(llm, "model_for") else None for r in ("fast", "default", "strong")}
    report["configured"] = {}
    for r, m in configured.items():
        found = None if models is None else (m in models or any(x.startswith(f"{m}-") for x in models))
        report["configured"][r] = {"model": m, "available": found}
        if found is False:
            report["ok"] = False
    if not roundtrip:
        return report
    for role in roles:
        # tool-call round trip
        try:
            msgs = [Message.system("You are a connectivity check. Use the tool when asked."),
                    Message.user("Use add_numbers to add 2 and 3, then answer with just the sum.")]
            r1 = llm.complete(msgs, tools=[_ADD_TOOL], role=role, reasoning_effort="low", max_output_tokens=800)
            meter.record(r1, role=role)
            report["checks"].append(_row(f"{role}:tool_call", r1))
            ok_call = bool(r1.tool_calls) and r1.tool_calls[0].name == "add_numbers"
            if ok_call:
                tc = r1.tool_calls[0]
                total = int(tc.arguments.get("a", 0)) + int(tc.arguments.get("b", 0))
                msgs += [r1.to_message(), Message.tool(tc.id, json.dumps({"sum": total}), name=tc.name)]
                r2 = llm.complete(msgs, tools=[_ADD_TOOL], role=role, reasoning_effort="low", max_output_tokens=800)
                meter.record(r2, role=role)
                row = _row(f"{role}:tool_result_turn", r2)
                row["text"] = r2.text[:80]
                row["passed"] = "5" in r2.text
                report["checks"].append(row)
                report["ok"] &= row["passed"]
            else:
                report["checks"][-1]["passed"] = False
                report["ok"] = False
        except LLMError as e:
            report["checks"].append({"check": f"{role}:tool_call", "error": e.to_dict()})
            report["ok"] = False
        # structured output
        try:
            r3 = llm.complete([Message.system("Answer in the requested JSON format."),
                               Message.user("How many minutes are in 2 hours? unit = 'min', note = null.")],
                              response_schema=_SCHEMA, role=role, reasoning_effort="low", max_output_tokens=800)
            meter.record(r3, role=role)
            row = _row(f"{role}:structured_output", r3)
            row["parsed"] = r3.parsed
            row["passed"] = isinstance(r3.parsed, dict) and r3.parsed.get("answer") == 120
            report["checks"].append(row)
            report["ok"] &= row["passed"]
        except LLMError as e:
            report["checks"].append({"check": f"{role}:structured_output", "error": e.to_dict()})
            report["ok"] = False
    report["usage"] = meter.to_dict()
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m nexus.agent.llm.check", description=__doc__.split("\n\n")[0])
    ap.add_argument("--role", action="append", choices=["fast", "default", "strong"],
                    help="role(s) for the round trips (default: fast and default)")
    ap.add_argument("--no-roundtrip", action="store_true", help="only list and verify models")
    ap.add_argument("--json", action="store_true", help="print the full JSON report")
    args = ap.parse_args(argv)
    from nexus.core.config import get_settings

    settings = get_settings()
    llm = get_llm(settings)
    if llm is None:
        st = llm_status(settings)
        print(f"LLM unavailable (provider={st['provider']}, key present={st['has_key']}): offline mode. "
              "Set OPENAI_API_KEY (or the provider's key) in the environment or .env.")
        return 2
    report = run_checks(llm, settings, roles=args.role or ["fast", "default"], roundtrip=not args.no_roundtrip)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    else:
        st = report["status"]
        print(f"provider: {st['provider']}  mode: {st['mode']}")
        models = report.get("available_models")
        print(f"models visible to this key: {len(models) if models is not None else 'unknown'}")
        if report.get("list_models_error"):
            print(f"  list error: {report['list_models_error']}")
        for role, info in report["configured"].items():
            mark = {True: "OK", False: "MISSING", None: "?"}[info["available"]]
            print(f"  {role:8s} {info['model']:28s} {mark}")
        for c in report["checks"]:
            if "error" in c:
                print(f"  {c['check']:28s} ERROR {c['error']['type']}: {c['error']['message'][:120]}")
                continue
            print(f"  {c['check']:28s} {'PASS' if c.get('passed', True) else 'FAIL'}  {c['latency_ms']:>8.0f} ms  "
                  f"in {c['input_tokens']} (cached {c['cached_input_tokens']})  out {c['output_tokens']} "
                  f"(reasoning {c['reasoning_tokens']})  cost {c['cost_usd'] if c['cost_usd'] is not None else 'n/a'}")
        if "usage" in report:
            u = report["usage"]
            print(f"total: {u['calls']} calls, cost estimate {u['cost_usd']} USD (prices 'to verify')")
    print("RESULT:", "OK" if report["ok"] else "FAILED")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

"""Agentic orchestrator: one bounded, stateful investigation loop (contract WF2 §3).

    understand -> (clarify) -> plan -> execute (parallel groups, timeouts, caps) -> absorb evidence
    -> verify -> corrective round -> synthesize -> final verification -> Answer

Modes
* ``offline`` — deterministic router + planner + interpreters + narrative templates (EN/AZ).
* ``llm``     — native tool calling through :class:`nexus.agent.llm.base.LLMClient`, then a
  structured synthesis (``prompts.ANSWER_SCHEMA``) whose claims cite ledger evidence ids.
* ``auto``    — ``llm`` when a client is available, else ``offline``. Any LLM failure falls back to
  offline with a visible warning; nothing is fabricated.

Events (``on_event`` dicts with ``type``): status, understanding, plan, tool_call, tool_result,
evidence, finding, answer_delta, answer, error.
"""
from __future__ import annotations

import concurrent.futures as cf
import contextvars
import json
import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Literal

from nexus.semantic.timeparse import display_label
from nexus.agent.integrity import tool_label
from nexus.agent.integrity import collect_conflicts, collect_gaps
from nexus.agent.visuals import select_visuals
from nexus.core.evidence import (
    Answer,
    CauseBasis,
    ChartSpec,
    EvidenceKind,
    Finding,
    FindingStatus,
    TimelineEvent,
    ToolResult,
    TraceStep,
)
from nexus.core.tooling import EvidenceLedger, run_tool

from . import narrate, prompts
from .memory import ConversationStore
from .narrate import Collector, Outcome
from .planner import (
    Plan,
    PlanStep,
    events_sql,
    exceedance_sql,
    linked_records_sql,
    make_plan,
    widen_window,
)
from .router import Understanding, route
from .tools import CURRENT_LEDGER, CURRENT_LLM, all_tool_specs, available_tools, bind_params, data_as_of
from .verifier import verify_answer

log = logging.getLogger(__name__)

__all__ = ["Orchestrator"]

EventFn = Callable[[dict[str, Any]], None]
_PLACEHOLDER = re.compile(r"^\$([a-z_]+)$")
_MAX_TOOL_MSG_CHARS = 12000


def _now_ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


def _dt(v: Any) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _iso(v: Any) -> str | None:
    d = _dt(v)
    return d.isoformat() if d else None


class _Run:
    """Mutable state of one investigation."""

    def __init__(self, question: str, on_event: EventFn | None, settings: Any):
        self.question = question
        self.on_event = on_event
        self.settings = settings
        self.t0 = time.perf_counter()
        self.ledger = EvidenceLedger()
        self.trace: list[TraceStep] = []
        self.tool_calls = 0
        self.warnings: list[str] = []
        self.outcomes: list[Outcome] = []
        self.meter: Any = None

    def emit(self, ev: dict[str, Any]) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(ev)
        except Exception as e:  # noqa: BLE001 - a broken listener never breaks the investigation
            log.debug("event listener failed: %s", e)

    def step(self, kind: str, name: str, *, input: Any = None, output_summary: str | None = None,
             status: str | None = None, elapsed_ms: float | None = None, evidence_ids: list[str] | None = None) -> None:
        self.trace.append(TraceStep(step=len(self.trace) + 1, kind=kind, name=name, input=input,  # type: ignore[arg-type]
                                    output_summary=output_summary, status=status, elapsed_ms=elapsed_ms,
                                    at_ms=round((time.perf_counter() - self.t0) * 1000, 1), evidence_ids=evidence_ids or []))


_DIRECT_INTENTS = ("kpi_query", "comparison", "lookup", "data_quality")


class Orchestrator:
    def __init__(self, ctx: Any, llm: Any = None, *, store: ConversationStore | None = None,
                 max_workers: int = 6) -> None:
        self.ctx = ctx
        self.llm = llm
        self.settings = getattr(ctx, "settings", None)
        self._store = store
        self.max_workers = max_workers

    # ------------------------------------------------------------------ public
    @property
    def store(self) -> ConversationStore:
        if self._store is None:
            self._store = ConversationStore(self.settings)
        return self._store

    def ask(self, question: str, *, conversation_id: str | None = None,
            mode: Literal["auto", "llm", "offline"] = "auto", on_event: EventFn | None = None,
            overrides: dict[str, Any] | None = None) -> Answer:
        run = _Run(question, on_event, self.settings)
        run.emit({"type": "status", "message": "understanding the question"})
        history = self._history(conversation_id)
        llm = self._resolve_llm(mode, run)
        try:
            u = self._understand(question, history, run)
            if overrides:
                from .router import apply_overrides

                apply_overrides(self.ctx, u, overrides)
                object.__setattr__(u, "_overrides", overrides)
        except Exception as e:  # noqa: BLE001
            run.emit({"type": "error", "message": f"understanding failed: {e}"})
            return self._finish(run, self._abstain(run, None, f"could not analyse the question ({type(e).__name__})"),
                                None, conversation_id)
        run.emit({"type": "understanding", "understanding": u.model_dump(mode="json")})
        if u.intent == "data_gap" and u.missing_concept:
            from nexus.agent.integrity import concept_gap

            run.step("abstain", "knowledge_gap", output_summary=f"no loaded source carries '{u.missing_concept}' data")
            gap = concept_gap(u.missing_concept, u.language)
            ans = Answer(question=question, answer_markdown=narrate.gap_text(u.language, gap.title), abstained=True,
                         intent="data_gap", gaps=[gap], uncertainty=[gap.title], trace=run.trace)
            return self._finish(run, ans, u, conversation_id)
        if u.intent == "unsupported":
            run.step("abstain", "unsupported", output_summary="forecasting / simulation is outside the product scope")
            ans = Answer(question=question, answer_markdown=narrate.unsupported_text(u.language), abstained=True,
                         intent="unsupported", uncertainty=["forecasting and what-if simulation are not part of this platform"])
            return self._finish(run, ans, u, conversation_id)
        if u.intent == "out_of_scope":
            run.step("abstain", "out_of_scope", output_summary="question outside the industrial data scope")
            ans = Answer(question=question, answer_markdown=narrate.out_of_scope_text(u.language), abstained=True,
                         intent="out_of_scope", uncertainty=["no industrial entity, metric or domain term recognised"])
            return self._finish(run, ans, u, conversation_id)
        if u.needs_clarification and u.clarification:
            run.step("abstain", "clarify", output_summary=u.clarification.get("question"))
            ans = Answer(question=question, answer_markdown=narrate.clarify_markdown(u.language, u.clarification),
                         abstained=False, intent="clarify", recommendations=[],
                         uncertainty=[u.clarification.get("question") or "clarification needed"])
            ans.verification = {"clarification": u.clarification}
            return self._finish(run, ans, u, conversation_id)
        ans: Answer | None = None
        if llm is not None:
            try:
                ans = self._run_llm(u, history, llm, run)
            except Exception as e:  # noqa: BLE001 - LLM failure => visible offline fallback
                msg = f"LLM unavailable ({type(e).__name__}: {str(e)[:160]}); answered in offline deterministic mode"
                run.warnings.append(msg)
                run.emit({"type": "error", "message": msg, "recoverable": True})
                run.step("error", "llm", output_summary=msg, status="fallback")
                run.ledger = EvidenceLedger()
                run.outcomes = []
                run.tool_calls = 0
                ans = None
        if ans is None:
            try:
                ans = self._run_offline(u, run)
            except Exception as e:  # noqa: BLE001 - never crash the caller; abstain with the reason
                log.exception("offline investigation failed")
                run.emit({"type": "error", "message": f"investigation failed: {type(e).__name__}: {e}"})
                run.step("error", "offline", output_summary=f"{type(e).__name__}: {str(e)[:200]}", status="error")
                ans = self._abstain(run, u, f"internal error during the investigation ({type(e).__name__})")
        return self._finish(run, ans, u, conversation_id)

    # ------------------------------------------------------------------ helpers
    def _history(self, conversation_id: str | None) -> list[dict[str, Any]]:
        if not conversation_id:
            return []
        try:
            return self.store.context(conversation_id, n=3)
        except Exception:  # noqa: BLE001
            return []

    def _resolve_llm(self, mode: str, run: _Run) -> Any:
        if mode == "offline":
            return None
        llm = self.llm
        if llm is None and mode in ("auto", "llm"):
            try:
                from nexus.agent.llm.factory import get_llm

                llm = get_llm(self.settings)
            except Exception as e:  # noqa: BLE001
                llm = None
                run.warnings.append(f"LLM layer unavailable: {e}")
        if llm is None and mode == "llm":
            run.warnings.append("LLM mode requested but no LLM is configured; answered in offline deterministic mode")
        if llm is not None:
            try:
                from nexus.agent.llm.usage import MeteredLLM, UsageMeter

                run.meter = UsageMeter()
                llm = MeteredLLM(llm, run.meter, purpose="investigation")
            except Exception:  # noqa: BLE001
                run.meter = None
        return llm

    def _understand(self, question: str, history: list[dict[str, Any]], run: _Run) -> Understanding:
        t0 = time.perf_counter()
        q = question
        forced: list[str] | None = None
        prev = history[-1] if history else None
        if prev and prev.get("clarification"):
            choice = _pick_option(question, prev["clarification"].get("options") or [])
            if choice:
                q, forced = prev.get("question") or question, [choice]
        u = route(self.ctx, q, history=history if not forced else history[:-1])
        if forced:
            amb_text = (prev or {}).get("clarification", {}).get("text")
            u.ambiguous = [m for m in u.ambiguous if m.text != amb_text]
            u.resolved = forced + [n for n in u.resolved if n not in forced]
            u.needs_clarification = bool([m for m in u.ambiguous if m.status == "ambiguous" and m.candidates])
            if not u.needs_clarification:
                u.clarification = None
            u.notes.append(f"clarified by the user: {forced[0]}")
            u.question = question if question == q else f"{q} [{forced[0]}]"
            from .router import _localize_window

            if u.time_window and u.time_window.get("local_start"):
                u.time_window["start"], u.time_window["end"] = u.time_window["local_start"], u.time_window["local_end"]
                _localize_window(self.ctx, u)
        run.step("plan", "understand", input={"question": question}, output_summary=(
            f"intent={u.intent} lang={u.language} entities={u.resolved} time={(u.time_window or {}).get('label')}"
            + (f" ambiguous={[m.text for m in u.ambiguous]}" if u.ambiguous else "")), elapsed_ms=_now_ms(t0))
        return u

    # ------------------------------------------------------------------ tool execution
    def _execute(self, calls: list[tuple[str, str, dict[str, Any]]], run: _Run) -> list[ToolResult]:
        """Run ``[(call_id, tool, params)]`` in parallel with a per-tool timeout; results in input order."""
        timeout = float(getattr(self.settings, "tool_timeout_s", 30.0) or 30.0)
        cap = int(getattr(self.settings, "max_tool_calls", 24) or 24)
        out: list[ToolResult | None] = [None] * len(calls)
        jobs: list[tuple[int, cf.Future]] = []
        pool = cf.ThreadPoolExecutor(max_workers=max(1, min(self.max_workers, len(calls) or 1)))
        try:
            for i, (cid, name, params) in enumerate(calls):
                if run.tool_calls >= cap:
                    out[i] = ToolResult(tool=name, status="rejected", summary=f"tool-call budget exhausted ({cap})")
                    continue
                run.tool_calls += 1
                run.emit({"type": "tool_call", "id": cid, "tool": name, "params": _jsonable(params)})
                cvars = contextvars.copy_context()
                jobs.append((i, pool.submit(cvars.run, run_tool, self.ctx, name, params)))
            deadline = time.perf_counter() + timeout
            for i, fut in jobs:
                remaining = max(0.05, deadline - time.perf_counter())
                cid, name, params = calls[i]
                try:
                    out[i] = fut.result(timeout=remaining)
                except cf.TimeoutError:
                    out[i] = ToolResult(tool=name, status="error", summary=f"timed out after {timeout:.0f} s")
                except Exception as e:  # noqa: BLE001
                    out[i] = ToolResult(tool=name, status="error", summary=f"{type(e).__name__}: {e}")
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        results = [r if r is not None else ToolResult(tool=calls[i][1], status="error", summary="no result")
                   for i, r in enumerate(out)]
        self._audit(calls, results)
        return results

    def _absorb(self, cid: str, name: str, params: dict[str, Any], res: ToolResult, run: _Run) -> None:
        before = len(run.ledger.items)
        run.ledger.absorb(res)
        new_ids = list(run.ledger.items)[before:]
        run.step("tool_call", name, input=_jsonable(params), output_summary=res.summary[:300], status=res.status,
                 elapsed_ms=res.elapsed_ms, evidence_ids=new_ids)
        run.emit({"type": "tool_result", "id": cid, "tool": name, "status": res.status, "summary": res.summary[:500],
                  "evidence_ids": new_ids, "elapsed_ms": res.elapsed_ms, "warnings": res.warnings[:5]})
        for eid in new_ids:
            run.emit({"type": "evidence", "evidence": _ev_event(run.ledger.items[eid])})

    def _audit(self, calls: list[tuple[str, str, dict[str, Any]]], results: list[ToolResult]) -> None:
        try:
            from nexus.core.audit import audit_event

            for (cid, name, params), r in zip(calls, results):
                audit_event("agent.tool_call", actor="agent", target=name,
                            details={"params": _jsonable(params), "status": r.status, "elapsed_ms": r.elapsed_ms,
                                     "warehouse_version": getattr(self.ctx, "version", None)},
                            settings=self.settings)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ offline mode
    def _run_offline(self, u: Understanding, run: _Run) -> Answer:
        sem = self.ctx.semantic
        if sem is None:
            from nexus.semantic.layer import load_semantic_layer

            sem = load_semantic_layer()
        avail = set(available_tools())
        plan = make_plan(u, sem, avail)
        run.step("plan", "offline_plan", input={"intent": u.intent}, output_summary=json.dumps(plan.summary())[:800])
        run.emit({"type": "plan", "mode": "offline", "plan": plan.model_dump(mode="json")})
        col = Collector(ledger=run.ledger, lang=u.language, version=getattr(self.ctx, "version", None))
        if u.intent in ("lookup",) or (u.intent == "timeline" and not u.resolved):
            col.focus["list_mode"] = u.intent == "lookup"
        bag = self._bag(u, col)
        token = CURRENT_LEDGER.set(run.ledger)
        try:
            self._exec_plan(plan, u, sem, bag, col, run)
            # corrective round: nothing found in the window -> widen, then graph / documents
            if self._needs_correction(plan, col, run):
                self._corrective(plan, u, sem, bag, col, run)
        finally:
            CURRENT_LEDGER.reset(token)
        assumptions = self._assumptions(u, col)
        md = narrate.render_markdown(col, assumptions=assumptions)
        return self._assemble(u, run, col, md, mode="offline", plan=plan)

    def _bag(self, u: Understanding, col: Collector) -> dict[str, Any]:
        dims = u.dims()
        win = u.time_window or {}
        return {
            "question": u.question, "entity": u.resolved[0] if u.resolved else None,
            "equipment": dims.get("equipment"), "line": dims.get("line"), "site": dims.get("site"),
            "product": dims.get("product"), "start": win.get("start"), "end": win.get("end"),
            "time_expression": win.get("text") if u.time_explicit else None,
            "window": {"start": win.get("start"), "end": win.get("end")} if win else None,
            "metric": u.metrics[0] if u.metrics else None, "as_of": u.as_of,
            "language": u.language if u.language in ("en", "az") else "en",
            "timezone": "UTC" if win.get("start") else None,
        }

    def _exec_plan(self, plan: Plan, u: Understanding, sem: Any, bag: dict[str, Any], col: Collector, run: _Run,
                   groups: list[list[PlanStep]] | None = None) -> None:
        max_steps = int(getattr(self.settings, "max_agent_steps", 12) or 12)
        for gi, group in enumerate(groups if groups is not None else plan.groups()):
            if gi >= max_steps:
                run.warnings.append(f"step budget exhausted ({max_steps} groups)")
                break
            self._update_focus(u, sem, bag, col)
            calls: list[tuple[str, str, dict[str, Any]]] = []
            steps: list[PlanStep] = []
            specs = available_tools()
            for st in group:
                params = self._resolve_params(st, bag)
                if params is None:
                    run.step("plan", st.tool, input={"step": st.id}, output_summary="skipped: inputs not available",
                             status="skipped")
                    continue
                if st.bind:
                    spec = specs.get(st.tool)
                    if spec is None:
                        continue
                    bound, missing = bind_params(spec, bag, overrides=params or None)
                    if bound is None:
                        run.step("plan", st.tool, input={"step": st.id}, output_summary=f"skipped: cannot bind {missing}",
                                 status="skipped")
                        continue
                    params = bound
                calls.append((st.id, st.tool, params))
                steps.append(st)
            if not calls:
                continue
            run.emit({"type": "status", "message": f"running {len(calls)} tool(s): {', '.join(c[1] for c in calls)}"})
            results = self._execute(calls, run)
            for st, (cid, name, params), res in zip(steps, calls, results):
                self._absorb(cid, name, params, res, run)
                oc = Outcome(step=st, params=params, result=res)
                run.outcomes.append(oc)
                fn = narrate.INTERPRETERS.get(st.interpret or "generic")
                n_before = len(col.findings)
                try:
                    if fn:
                        fn(oc, col)
                except Exception as e:  # noqa: BLE001 - an interpreter bug must not kill the answer
                    run.warnings.append(f"could not interpret {name}: {type(e).__name__}: {e}")
                for f in col.findings[n_before:]:
                    run.emit({"type": "finding", "finding": f.model_dump(mode="json"), "section": col.sections.get(f.id or "")})

    def _resolve_params(self, st: PlanStep, bag: dict[str, Any]) -> dict[str, Any] | None:
        out: dict[str, Any] = {}
        for k, v in st.params.items():
            if isinstance(v, str):
                m = _PLACEHOLDER.match(v)
                if m:
                    val = bag.get(m.group(1))
                    if val in (None, "", []):
                        return None
                    out[k] = val
                    continue
            if v is None:
                continue
            out[k] = v
        if st.tool == "sql_query" and not out.get("sql"):
            return None
        return out

    def _update_focus(self, u: Understanding, sem: Any, bag: dict[str, Any], col: Collector) -> None:
        """Binding variables derived from what earlier steps found (the focus event / entity)."""
        fe = col.focus.get("focus_event") or {}
        g = getattr(self.ctx, "graph", None)
        ent = u.resolved[0] if u.resolved else None
        if ent and fe and ent.split(":", 1)[0] in ("ProductionLine", "Site") and fe.get("equipment_id"):
            # the user named a container (line / site): investigate the asset the event is recorded against
            nid = f"Equipment:{fe['equipment_id']}"
            if g is None or nid in g:
                ent = nid
        if not ent and fe:
            for cls, key in (("Equipment", "equipment_id"), ("ProductionLine", "line_id")):
                if fe.get(key):
                    nid = f"{cls}:{fe[key]}"
                    if g is None or nid in g:
                        ent = nid
                        break
        bag["focus_entity"] = ent
        if ent:
            bag["entity"] = ent
        tmp = sem.temporal.get(col.focus.get("focus_table") or "")
        f_start = fe.get(tmp.start) if (fe and tmp) else None
        f_end = (fe.get(tmp.end) if (fe and tmp and tmp.end) else None) or f_start
        win = u.time_window or {}
        start = _dt(f_start) or _dt(win.get("start"))
        end = _dt(f_end) or _dt(win.get("end"))
        if start and end and end <= start:
            end = start + timedelta(minutes=1)
        bag["focus_start"], bag["focus_end"] = _iso(start), _iso(end)
        bag["lookback_start"] = _iso(start - timedelta(days=7)) if start else None
        bag["focus_end_plus"] = _iso(end + timedelta(days=1)) if end else None
        if fe:
            bag["event"] = fe.get("downtime_id") or fe.get("failure_id") or fe.get("wo_id") or fe.get("_record_id")
            tbl = col.focus.get("focus_table")
            bag["failure"] = fe.get("failure_id") if tbl != "maintenance_work_order" else fe.get("failure_id")
            bag["downtime"] = fe.get("downtime_id") if tbl == "downtime_event" else None
            bag["work_order"] = fe.get("wo_id")
            bag["event_table"] = tbl
            bag["timezone"] = "UTC"
            bag["time_expression"] = None
            bag["start"], bag["end"] = bag["focus_start"], bag["focus_end"]
            bag["window"] = {"start": bag["focus_start"], "end": bag["focus_end"]}
        lines = []
        if fe.get("line_id"):
            lines = [fe["line_id"]]
        elif ent and ent.startswith("ProductionLine:"):
            lines = [ent.split(":", 1)[1]]
        elif u.dims().get("line"):
            lines = u.dims()["line"]
        bag["focus_lines"] = lines or None
        eq = fe.get("equipment_id") or (ent.split(":", 1)[1] if ent and ent.startswith("Equipment:") else None)
        if eq:
            bag["equipment"] = [eq]
        if lines:
            bag["line"] = lines
        # linked records of the focus event (recorded references only)
        bag["linked_failure_sql"] = None
        bag["linked_wo_sql"] = None
        if fe and col.focus.get("focus_table") != "failure" and fe.get("failure_id"):
            bag["linked_failure_sql"] = linked_records_sql(sem, "failure", "failure_id", [fe["failure_id"]])
        elif fe and col.focus.get("focus_table") != "failure" and fe.get("wo_id"):
            bag["linked_failure_sql"] = linked_records_sql(sem, "failure", "failure_id", [fe["wo_id"]])
        if fe and fe.get("wo_id") and col.focus.get("focus_table") != "maintenance_work_order":
            bag["linked_wo_sql"] = linked_records_sql(sem, "maintenance_work_order", "wo_id", [fe["wo_id"]])
        elif fe and fe.get("failure_id"):
            bag["linked_wo_sql"] = linked_records_sql(sem, "maintenance_work_order", "failure_id", [fe["failure_id"]])
        bag["exceedance_sql"] = exceedance_sql(sem, [eq], start - timedelta(days=7), start) if (eq and start) else None
        if eq and win.get("start") and win.get("end"):
            bag["exceedance_window_sql"] = exceedance_sql(sem, [eq], win["start"], win["end"])
        label = None
        if ent and g is not None and ent in g:
            label = g.node(ent).get("label")
        bag["doc_query"] = " ".join(x for x in [u.question, label or "", (ent or "").split(":", 1)[-1]] if x).strip()

    def _needs_correction(self, plan: Plan, col: Collector, run: _Run) -> bool:
        if plan.intent not in ("root_cause", "timeline", "impact", "lookup"):
            return False
        if col.focus.get("focus_event"):
            return False
        return any(o.step.interpret == "events" for o in run.outcomes)

    def _corrective(self, plan: Plan, u: Understanding, sem: Any, bag: dict[str, Any], col: Collector, run: _Run) -> None:
        ev_step = next((o.step for o in run.outcomes if o.step.interpret == "events"), None)
        if ev_step is None:
            return
        table = re.search(r"FROM main\.(\w+)", ev_step.params.get("sql") or "")
        table_name = table.group(1) if table else "downtime_event"
        wider = widen_window(u.time_window, days_before=7 if u.time_window else 30, as_of=u.as_of)
        sql = events_sql(sem, table_name, wider, u.dims())
        run.step("correct", "widen_window", input={"from": u.time_window, "to": wider},
                 output_summary="no events in the requested window; widening the search window")
        run.emit({"type": "status", "message": "no events in the window — widening the search"})
        col.uncertainty.append(("Pəncərədə hadisə tapılmadı; axtarış genişləndirildi: " if u.language == "az"
                                else "No events in the requested window; the search was widened to ")
                               + f"{wider['start'][:16]} – {wider['end'][:16]} UTC")
        retry = ev_step.model_copy(update={"id": ev_step.id + "r", "params": {"sql": sql, "purpose": "widened window"}})
        rest = [s for s in plan.steps if s.group > ev_step.group]
        groups = [[retry]] + [[s for s in rest if s.group == g] for g in sorted({s.group for s in rest})]
        self._exec_plan(plan, u, sem, bag, col, run, groups=groups)
        if not col.focus.get("focus_event") and u.resolved and "event_timeline" in available_tools():
            st = PlanStep(id="c1", tool="event_timeline", params={"entity": u.resolved[0], **{k: wider[k] for k in ("start", "end")}},
                          interpret="timeline", purpose="corrective: graph timeline")
            run.step("correct", "graph_timeline", output_summary="trying the knowledge-graph timeline")
            self._exec_plan(plan, u, sem, bag, col, run, groups=[[st]])
        if not col.focus.get("focus_event") and "document_search" in available_tools() \
                and not any(o.result.tool == "document_search" for o in run.outcomes):
            p: dict[str, Any] = {"query": u.question, "k": 4}
            if u.resolved:
                p["entity"] = u.resolved[0]
            st = PlanStep(id="c2", tool="document_search", params=p, interpret="documents", section="why",
                          purpose="corrective: documents")
            run.step("correct", "documents", output_summary="no structured events: searching the documents")
            self._exec_plan(plan, u, sem, bag, col, run, groups=[[st]])

    def _assumptions(self, u: Understanding, col: Collector) -> list[str]:
        out: list[str] = []
        w = u.time_window
        if w:
            tz = w.get("timezone")
            out.append(narrate.t(u.language, "assumption_window", label=display_label(w.get("label"), u.language), start=str(w.get("start"))[:16],
                                 end=str(w.get("end"))[:16], as_of=str(u.as_of)[:16])
                       + ((f" ({tz} təqvimi)" if u.language == "az" else f" ({tz} calendar)") if tz and tz != "UTC" else ""))
        elif u.intent in ("root_cause", "timeline", "impact"):
            out.append("Zaman pəncərəsi verilmədi: bütün qeydə alınmış hadisələrə baxıldı (ən böyükləri əvvəldə)."
                       if u.language == "az" else
                       "No time window was given: all recorded events were considered (largest first).")
        out += u.notes
        if u.carried_over:
            out.append(("Əvvəlki sualdan götürüldü: " if u.language == "az" else "Carried over from the previous question: ")
                       + ", ".join(u.carried_over))
        return out

    # ------------------------------------------------------------------ LLM mode
    def _run_llm(self, u: Understanding, history: list[dict[str, Any]], llm: Any, run: _Run) -> Answer:
        from nexus.agent.llm.base import Message
        from nexus.agent.safety import sanitize_for_prompt

        max_steps = int(getattr(self.settings, "max_agent_steps", 12) or 12)
        effort = (getattr(self.settings, "llm_reasoning_effort", {}) or {})
        sem = self.ctx.semantic
        brief = None
        try:
            brief = sem.compact_context(u.question, max_tokens=900, as_of=u.as_of) if sem is not None else None
        except Exception:  # noqa: BLE001
            brief = None
        messages: list[Any] = [Message(role="system", content=prompts.system_prompt(
            language=u.language, as_of=u.as_of, warehouse_version=getattr(self.ctx, "version", None), schema_brief=brief))]
        for turn in history[-3:]:
            if turn.get("question"):
                messages.append(Message(role="user", content=str(turn["question"])[:1000]))
            if turn.get("answer_markdown"):
                messages.append(Message(role="assistant", content=str(turn["answer_markdown"])[:1500]))
        messages.append(Message(role="user", content=prompts.user_message(u.question, u.model_dump(mode="json"))))
        tools = all_tool_specs()
        run.emit({"type": "plan", "mode": "llm", "tools": [t["name"] for t in tools]})
        tok_llm = CURRENT_LLM.set(llm)
        tok_led = CURRENT_LEDGER.set(run.ledger)
        seed_col: Collector | None = None
        try:
            # Plan-seeded LLM mode: run the deterministic plan first (no tokens), hand the model a compact digest
            # of its results, and let it call further tools only for gaps. Cheaper and deeper than a cold tool loop,
            # especially with small models.
            if getattr(self.settings, "llm_seed_with_plan", True):
                seed_col = self._seed_with_plan(u, run, messages)
            # direct questions (a number, a comparison, a list) are fully answered by the deterministic plan:
            # skip the tool-planning round trip and go straight to the write-up (saves one model call, ~3 s)
            direct = (bool(getattr(self.settings, "llm_direct_synthesis", True))
                      and u.intent in _DIRECT_INTENTS and seed_col is not None and run.outcomes
                      and all(o.result.status in ("ok", "insufficient") for o in run.outcomes)
                      and any(f.status.value == "verified" for f in seed_col.findings))
            for it in range(0 if direct else max_steps):
                t0 = time.perf_counter()
                resp = llm.complete(messages, tools=tools, role="default", reasoning_effort=effort.get("planner"))
                run.step("plan", "llm_turn", input={"iteration": it + 1},
                         output_summary=(f"{len(resp.tool_calls)} tool call(s)" if resp.tool_calls else "final text")
                         + (f": {', '.join(c.name for c in resp.tool_calls)}" if resp.tool_calls else ""),
                         elapsed_ms=_now_ms(t0))
                messages.append(resp.to_message())
                if not resp.tool_calls:
                    break
                calls = [(c.id, c.name, dict(c.arguments or {})) for c in resp.tool_calls]
                results = self._execute(calls, run)
                for (cid, name, params), res in zip(calls, results):
                    self._absorb(cid, name, params, res, run)
                    run.outcomes.append(Outcome(step=PlanStep(id=cid, tool=name, interpret=None), params=params, result=res))
                    content = sanitize_for_prompt(_tool_message(res), source=name, label="tool result",
                                                  max_chars=_MAX_TOOL_MSG_CHARS)
                    messages.append(Message(role="tool", tool_call_id=cid, name=name, content=content))
                if run.tool_calls >= int(getattr(self.settings, "max_tool_calls", 24) or 24):
                    run.warnings.append("tool-call budget reached; synthesising from the evidence gathered so far")
                    break
            # clarification requested by an entity tool?
            if not run.ledger.items:
                raise RuntimeError("the LLM gathered no evidence")
            messages.append(Message(role="user", content=prompts.SYNTHESIS_INSTRUCTION
                                    + ("\nThis is a direct question: answer in a short headline and at most 4 bullets; leave "
                                       "sections empty when the evidence says nothing for them." if direct else "")
                                    + "\nValid evidence ids: " + ", ".join(list(run.ledger.items)[:200])))
            t0 = time.perf_counter()
            resp = llm.complete(messages, response_schema=prompts.ANSWER_SCHEMA, role="fast" if direct else "strong",
                                reasoning_effort=effort.get("synthesis"))
            run.step("synthesize", "llm_synthesis", output_summary=f"{len(resp.text or '')} chars", elapsed_ms=_now_ms(t0))
        finally:
            CURRENT_LLM.reset(tok_llm)
            CURRENT_LEDGER.reset(tok_led)
        parsed = resp.parsed
        if parsed is None:
            try:
                parsed = json.loads(resp.text or "")
            except json.JSONDecodeError as e:
                raise RuntimeError(f"synthesis is not valid JSON: {e}") from e
        col = Collector(ledger=run.ledger, lang=u.language, version=getattr(self.ctx, "version", None))
        # typed extras (timeline / impact chain / charts) come from the deterministic tool outputs
        side = Collector(ledger=run.ledger, lang=u.language, version=col.version)
        for oc in run.outcomes:
            kind = {"event_timeline": "timeline", "failure_propagation": "propagation"}.get(oc.result.tool)
            try:
                if kind:
                    narrate.INTERPRETERS[kind](oc, side)
                side.charts.extend(c for c in oc.result.charts if c not in side.charts)
            except Exception:  # noqa: BLE001
                pass
        if seed_col is not None:  # typed extras from the deterministic plan first, then anything the LLM added
            side.timeline = seed_col.timeline + [t for t in side.timeline if t not in seed_col.timeline]
            side.impact = seed_col.impact or side.impact
            side.charts = seed_col.charts + [c for c in side.charts if c not in seed_col.charts]
        col.timeline, col.impact, col.charts = side.timeline, side.impact, side.charts
        md = self._llm_markdown(parsed, col)
        for f in col.findings:
            run.emit({"type": "finding", "finding": f.model_dump(mode="json"), "section": col.sections.get(f.id or "")})
        ans = self._assemble(u, run, col, md, mode="llm", plan=None,
                             llm_abstain=(bool(parsed.get("abstain")), parsed.get("abstain_reason")))
        return ans

    def _seed_with_plan(self, u: Understanding, run: _Run, messages: list[Any]) -> Collector | None:
        from nexus.agent.llm.base import Message
        from nexus.agent.safety import sanitize_for_prompt

        try:
            sem = self.ctx.semantic
            if sem is None:
                from nexus.semantic.layer import load_semantic_layer

                sem = load_semantic_layer()
            plan = make_plan(u, sem, set(available_tools()))
            run.step("plan", "seed_plan", input={"intent": u.intent}, output_summary=json.dumps(plan.summary())[:800])
            col = Collector(ledger=run.ledger, lang=u.language, version=getattr(self.ctx, "version", None))
            n0 = len(run.outcomes)
            self._exec_plan(plan, u, sem, self._bag(u, col), col, run)
        except Exception as e:  # noqa: BLE001 - seeding is an optimisation, never a failure
            run.warnings.append(f"deterministic pre-plan skipped: {type(e).__name__}: {e}")
            return None
        lines: list[str] = []
        for oc in run.outcomes[n0:]:
            r = oc.result
            ids = ", ".join(ev.id for ev in r.evidence[:12])
            lines.append(f"- {r.tool} [{r.status}]: {(r.summary or '')[:500]} (evidence: {ids or 'none'})")
            for ev in r.evidence[:3]:  # the rows themselves, so the model can list / describe them
                if ev.preview:
                    rows = [{k: v for k, v in row.items() if not str(k).startswith("_")} for row in ev.preview[:10]]
                    lines.append(f"    rows of {ev.id}: " + json.dumps(rows, ensure_ascii=False, default=str)[:2500])
        for f in col.findings[:40]:
            basis = f" basis={f.basis.value}" if f.basis else ""
            lines.append(f"  * finding ({f.status.value}{basis}): {f.claim[:300]} {' '.join('[' + i + ']' for i in f.evidence_ids[:6])}")
        if not lines:
            return col
        digest = "\n".join(lines)
        messages.append(Message(role="user", content=(
            "A deterministic investigation plan has ALREADY been executed for this question. Its tool results and "
            "findings are below (evidence ids are valid for citation). Call additional tools ONLY for information "
            "that is missing; otherwise answer directly.\n"
            + sanitize_for_prompt(digest, source="deterministic_plan", label="pre-computed tool results",
                                  max_chars=_MAX_TOOL_MSG_CHARS * 2))))
        return col

    def _llm_markdown(self, parsed: dict[str, Any], col: Collector) -> str:
        from .verifier import parse_numbers

        lines: list[str] = []
        if parsed.get("headline"):
            head = str(parsed["headline"]).strip()
            # ids the model wrote inside the headline are moved to the citation list (rendered once)
            inline_head = re.findall(r"E\d+", " ".join(re.findall(r"\[((?:E\d+\s*[,;]?\s*)+)\]", head)))
            head = re.sub(r"\s*\[(?:E\d+\s*[,;]?\s*)+\]", "", head).strip()
            # the headline summarises claims: cite the claims that state the same numbers
            hn = {round(v, 6) for n in parse_numbers(head) for v in n.values}
            cites: list[str] = list(inline_head)
            for sec in parsed.get("sections") or []:
                for cl in sec.get("claims") or []:
                    cn = {round(v, 6) for n in parse_numbers(str(cl.get("text") or "")) for v in n.values}
                    if hn & cn:
                        cites += [e for e in cl.get("evidence_ids") or [] if isinstance(e, str)]
            lines += [f"**{head}** " + "".join(f"[{e}]" for e in dict.fromkeys(cites)), ""]
        for sec in parsed.get("sections") or []:
            name = sec.get("section") or "what_happened"
            claims = sec.get("claims") or []
            if not claims:
                continue
            lines.append(f"### {narrate.t(col.lang, name)}")
            for cl in claims:
                text = str(cl.get("text") or "").strip()
                if not text:
                    continue
                ev = [e for e in (cl.get("evidence_ids") or []) if isinstance(e, str)]
                # models often inline "[E4, E5]" in the text as well: move inline ids into the list, render once
                inline = re.findall(r"E\d+", " ".join(re.findall(r"\[((?:E\d+\s*[,;]?\s*)+)\]", text)))
                text = re.sub(r"\s*\[(?:E\d+\s*[,;]?\s*)+\]", "", text).strip()
                ev = list(dict.fromkeys(ev + inline))
                try:
                    status = FindingStatus(cl.get("status") or "inferred")
                except ValueError:
                    status = FindingStatus.inferred
                basis = None
                if cl.get("basis"):
                    try:
                        basis = CauseBasis(cl["basis"])
                    except ValueError:
                        basis = None
                if name == "actions":
                    col.recommendations.append({"text": text, "evidence_ids": [e for e in ev if col.ledger.has(e)],
                                                "advisory": True, "status": status.value})
                else:
                    # keep the LLM's ids verbatim here; the verifier removes / flags unknown ones
                    f = Finding(id=f"F{len(col.findings) + 1}", claim=text, status=status, evidence_ids=ev, basis=basis)
                    col.findings.append(f)
                    col.sections[f.id or ""] = name
                cites = "".join(f"[{e}]" for e in ev)
                lines.append(f"- {text} {cites}".rstrip())
            lines.append("")
        unc = [str(x) for x in parsed.get("uncertainty") or [] if x]
        col.uncertainty += unc
        if unc:
            lines.append(f"### {narrate.t(col.lang, 'uncertainty')}")
            lines += [f"- {x}" for x in unc]
        return "\n".join(lines).strip()

    # ------------------------------------------------------------------ assembly
    def _assemble(self, u: Understanding, run: _Run, col: Collector, md: str, *, mode: str, plan: Plan | None,
                  llm_abstain: tuple[bool, Any] | None = None) -> Answer:
        t0 = time.perf_counter()
        items = run.ledger.items
        clean_md, findings, report, unsupported = verify_answer(md, col.findings, items)
        run.step("verify", "verify_answer", output_summary=(
            f"{report.get('supported')}/{report.get('claims_total')} claims supported, "
            f"{report.get('numbers_matched')}/{report.get('numbers_checked')} numbers matched, "
            f"{len(report.get('contradictions') or [])} contradiction(s)"), elapsed_ms=_now_ms(t0))
        verified = [f for f in findings if f.status == FindingStatus.verified]
        uncertainty = list(dict.fromkeys([*col.uncertainty, *run.warnings]))
        for un in unsupported[:5]:
            uncertainty.append(f"removed unsupported statement: {un['claim'][:140]} ({'; '.join(un['reasons'])[:160]})")
        for c in report.get("contradictions") or []:
            vals = ", ".join(f"{v.get('value')} ({v.get('source', 'evidence')} {v.get('evidence_id')})" for v in c.get("values", []))
            uncertainty.append(f"contradiction — {c.get('quantity')}" + (f" for {c['entity']}" if c.get("entity") else "") + f": {vals}")
        if plan is not None and plan.unavailable:
            uncertainty.append("tools not available in this deployment: " + ", ".join(plan.unavailable))
        abstained = not verified
        reason = None
        documented = any(f.basis == CauseBasis.documented and f.status == FindingStatus.verified for f in findings)
        if (mode == "offline" and u.intent == "root_cause" and not col.focus.get("focus_event") and not documented
                and not any(o.result.tool == "root_cause_analysis" and o.result.status == "ok" for o in run.outcomes)):
            abstained = True
            reason = ("Pəncərədə izah ediləcək dayanma və ya nasazlıq hadisəsi tapılmadı" if u.language == "az"
                      else "no stop or failure event was found in the investigated window")
        if llm_abstain and llm_abstain[0] and not verified:
            # the model's own abstention only counts when nothing was verified; verified facts are always shown
            abstained = True
            reason = llm_abstain[1]
        if abstained:
            # a stated data limit (e.g. the period lies after the data ends) is the real reason — say it plainly
            limit = next((f.claim for f in findings if f.status == FindingStatus.insufficient and f.claim), None)
            az = u.language == "az"
            reason = reason or limit or (
                ("heç bir nəticə sübutla təsdiqlənmədi" if az else "no finding could be verified against the evidence")
                if run.ledger.items else
                ("heç bir alət bu sual üçün sübut qaytarmadı" if az else "no tool returned evidence for this question"))
            if limit and reason == limit:
                uncertainty = [x for x in uncertainty if x != limit]
            run.step("abstain", "abstain", output_summary=reason)
            body = narrate.abstain_text(u.language, reason)
            tried = [o.step.purpose or o.result.tool for o in run.outcomes][:8]
            if tried:
                body += "\n\n" + ("Yoxlanıldı: " if u.language == "az" else "Checked: ") + "; ".join(
                    tool_label(o.result.tool, getattr(o.result.status, "value", o.result.status), u.language == "az")
                    for o in run.outcomes[:8])
            if uncertainty:
                body += "\n\n" + "\n".join(f"- {x}" for x in uncertainty[:8])
            clean_md = body
        charts: list[ChartSpec] = []
        for c in col.charts:
            try:
                spec = c if isinstance(c, ChartSpec) else ChartSpec.model_validate({k: v for k, v in c.items() if k in ChartSpec.model_fields})
                spec.evidence_ids = [e for e in spec.evidence_ids if run.ledger.has(e)]
                charts.append(spec)
            except Exception:  # noqa: BLE001
                continue
        timeline = sorted({(e.ts, e.label): e for e in col.timeline}.values(), key=lambda e: e.ts)
        for e in timeline:
            e.evidence_ids = [x for x in e.evidence_ids if run.ledger.has(x)]
        investigative = u.intent in ("root_cause", "impact", "timeline")
        focus = _focus_node(col) if (investigative and col.focus.get("focus_event")) else None
        entities = list(dict.fromkeys([*u.resolved, *([focus] if focus else [])]))
        entities = [e for e in entities if e]
        tw = None
        if u.time_window and u.time_window.get("start"):
            tw = {"start": str(u.time_window["start"]), "end": str(u.time_window.get("end"))}
        recs = []
        for r in col.recommendations:
            r = dict(r)
            r["evidence_ids"] = [e for e in r.get("evidence_ids") or [] if run.ledger.has(e)]
            r["advisory"] = True
            recs.append(r)
        ans = Answer(
            question=run.question, answer_markdown=clean_md, findings=findings, evidence=list(items.values()),
            charts=charts, timeline=timeline, impact_chain=col.impact, entities=entities, time_window=tw,
            recommendations=recs if not abstained else [], uncertainty=uncertainty, abstained=abstained,
            mode="llm" if mode == "llm" else "offline", intent=u.intent, trace=run.trace,
            verification={**report, "unsupported_claims": unsupported[:20]},
            warehouse_version=getattr(self.ctx, "version", None),
        )
        try:
            from nexus.agent.methodology import build as build_methodology

            ans.methodology = build_methodology(u, col.methodology, run.outcomes)
            from nexus.agent.methodology import build_filters

            ans.filters = build_filters(u, ans.methodology, self.ctx)
            ans.overrides = getattr(u, "_overrides", None)
        except Exception as e:  # noqa: BLE001
            run.warnings.append(f"methodology skipped: {e}")
        try:
            ans.visuals = select_visuals(u, ans, self.ctx)
        except Exception as e:  # noqa: BLE001 — presentation must never break an answer
            run.warnings.append(f"visual selection skipped: {e}")
        try:
            ans.conflicts = collect_conflicts(ans, run.outcomes, u.language)
            ans.gaps = collect_gaps(u, ans, run.outcomes, self.ctx, getattr(self.ctx, "semantic", None), u.language)
            if ans.conflicts or ans.gaps:
                run.step("verify", "integrity", output_summary=f"{len(ans.conflicts)} cross-source conflict(s), {len(ans.gaps)} knowledge gap(s)")
        except Exception as e:  # noqa: BLE001
            run.warnings.append(f"integrity check skipped: {e}")
        return ans

    def _abstain(self, run: _Run, u: Understanding | None, reason: str) -> Answer:
        lang = u.language if u else "en"
        return Answer(question=run.question, answer_markdown=narrate.abstain_text(lang, reason), abstained=True,
                      intent=u.intent if u else None, uncertainty=[reason], trace=run.trace)

    def _finish(self, run: _Run, ans: Answer, u: Understanding | None, conversation_id: str | None) -> Answer:
        ans.trace = run.trace
        ans.warehouse_version = ans.warehouse_version or getattr(self.ctx, "version", None)
        if u is not None:
            ans.intent = ans.intent or u.intent
            if not ans.entities:
                ans.entities = list(u.resolved)
            if ans.time_window is None and u.time_window and u.time_window.get("start"):
                ans.time_window = {"start": str(u.time_window["start"]), "end": str(u.time_window.get("end"))}
        for w in run.warnings:
            if w not in ans.uncertainty:
                ans.uncertainty.append(w)
        usage: dict[str, Any] = {"elapsed_ms": _now_ms(run.t0), "tool_calls": run.tool_calls}
        if run.meter is not None:
            try:
                usage.update(run.meter.to_dict())
            except Exception:  # noqa: BLE001
                pass
        ans.usage = usage
        # stream the final text, then the full answer
        for chunk in _chunks(ans.answer_markdown):
            run.emit({"type": "answer_delta", "text": chunk})
        if conversation_id:
            try:
                self.store.append_turn(conversation_id, {
                    "question": run.question, "answer_markdown": ans.answer_markdown[:4000], "intent": ans.intent,
                    "entities": ans.entities, "time_window": (u.time_window if u else None),
                    "metrics": (u.metrics if u else []), "tables": (u.tables if u else []),
                    "group_by": (u.group_by if u else []), "time_grain": (u.time_grain if u else None),
                    "language": (u.language if u else None), "mode": ans.mode, "abstained": ans.abstained,
                    "clarification": (u.clarification if (u and u.needs_clarification) else None),
                    "evidence_count": len(ans.evidence), "warehouse_version": ans.warehouse_version,
                })
            except Exception as e:  # noqa: BLE001
                ans.uncertainty.append(f"conversation memory not saved: {e}")
        run.emit({"type": "answer", "answer": ans.model_dump(mode="json")})
        return ans


# ----------------------------------------------------------------------------- module helpers


def _focus_node(col: Collector) -> str | None:
    fe = col.focus.get("focus_event") or {}
    if fe.get("equipment_id"):
        return f"Equipment:{fe['equipment_id']}"
    if fe.get("line_id"):
        return f"ProductionLine:{fe['line_id']}"
    return None


def _pick_option(reply: str, options: list[dict[str, Any]]) -> str | None:
    """A clarification reply: an option number, a node id / id, or words unique to one option."""
    r = reply.strip()
    m = re.fullmatch(r"\D{0,12}(\d{1,2})\D{0,12}", r)
    if m and options:
        i = int(m.group(1))
        if 1 <= i <= len(options):
            return options[i - 1].get("node_id")
    from nexus.documents.textnorm import fold

    fr = fold(r).lower()
    hits = []
    for o in options:
        keys = [o.get("node_id"), o.get("id"), o.get("label"), o.get("context")]
        if any(k and fold(str(k)).lower() in fr for k in keys[:2]):
            return o.get("node_id")
        words = set(re.findall(r"\w{3,}", " ".join(fold(str(k)).lower() for k in keys if k)))
        if words & set(re.findall(r"\w{3,}", fr)):
            hits.append(o)
    if len(hits) == 1:
        return hits[0].get("node_id")
    return None


def _chunks(text: str, size: int = 400) -> list[str]:
    out, buf = [], ""
    for line in text.splitlines(keepends=True):
        if len(buf) + len(line) > size and buf:
            out.append(buf)
            buf = ""
        buf += line
    if buf:
        out.append(buf)
    return out


def _jsonable(v: Any) -> Any:
    try:
        return json.loads(json.dumps(v, default=str))
    except (TypeError, ValueError):
        return str(v)


def _ev_event(ev: Any) -> dict[str, Any]:
    d = ev.model_dump(mode="json", exclude={"graph_edges"})
    d["graph_edge_count"] = len(ev.graph_edges)
    if len(d.get("preview") or []) > 10:
        d["preview"] = d["preview"][:10]
    if len(d.get("record_ids") or []) > 50:
        d["record_ids"] = d["record_ids"][:50]
    if len(d.get("locators") or []) > 20:
        d["locators"] = d["locators"][:20]
    return d


def _tool_message(res: ToolResult) -> str:
    """Compact JSON of a tool result for the LLM (ledger evidence ids, bounded previews)."""
    evs = []
    for e in res.evidence[:12]:
        item: dict[str, Any] = {"id": e.id, "kind": e.kind.value, "title": e.title}
        if e.row_count is not None:
            item["row_count"] = e.row_count
        if e.formula:
            item["formula"] = e.formula
        if e.output is not None:
            item["output"] = e.output
        if e.preview:
            item["preview"] = e.preview[:5]
        if e.excerpt:
            item["excerpt"] = e.excerpt[:800]
        if e.flags:
            item["flags"] = e.flags
        if e.locators:
            item["source"] = [l.model_dump(exclude_none=True) for l in e.locators[:3]]
        evs.append(item)
    data = res.data
    if isinstance(data, dict):
        data = {k: v for k, v in data.items() if k not in ("records",)}
    payload = {"tool": res.tool, "status": res.status, "summary": res.summary, "evidence": evs,
               "findings": [f.model_dump(mode="json") for f in res.findings[:10]], "warnings": res.warnings[:5],
               "data": data}
    s = json.dumps(payload, ensure_ascii=False, default=str)
    if len(s) > _MAX_TOOL_MSG_CHARS:
        payload["data"] = "(truncated — use the evidence previews)"
        s = json.dumps(payload, ensure_ascii=False, default=str)[:_MAX_TOOL_MSG_CHARS]
    return s

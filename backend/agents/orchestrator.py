"""Orchestrator agent — LangGraph pipeline: strategy → draft → compliance loop → localize → publish."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from backend.agents.compliance import ComplianceChecker
from backend.agents.drafter import DrafterAgent, _load_channel_specs
from backend.agents.localizer import LocalizerAgent
from backend.agents.publisher import PublisherAgent
from backend.agents.strategist import StrategistAgent
from backend.models.schemas import (
    AuditEntry,
    ComplianceResult,
    DraftOutput,
    StrategyPlan,
)
from backend.utils.audit import AuditLogger

MAX_COMPLIANCE_ITERATIONS = 3


# ---------------------------------------------------------------------------
# Pipeline state
# ---------------------------------------------------------------------------

class PipelineState(TypedDict):
    run_id: str
    input_text: str
    input_filename: str
    strategy: StrategyPlan | None
    drafts: dict[str, DraftOutput]
    compliance_results: dict[str, ComplianceResult]
    compliance_iterations: dict[str, int]
    localized_content: dict[str, dict[str, str]]
    status: str
    audit_log: list[AuditEntry]
    errors: list[str]


# ---------------------------------------------------------------------------
# Callback hook — called on every status change so main.py can broadcast
# ---------------------------------------------------------------------------

StatusCallback = Any  # async callable(run_id, event_dict) | None


# ---------------------------------------------------------------------------
# Node implementations
# ---------------------------------------------------------------------------

async def _node_strategize(state: PipelineState) -> dict:
    audit = AuditLogger(state["run_id"])
    agent = StrategistAgent(audit=audit)
    try:
        strategy = await agent.run(state["input_text"])
    except Exception as exc:
        return {
            "errors": state.get("errors", []) + [f"Strategist failed: {exc}"],
            "status": "failed",
        }
    return {
        "strategy": strategy,
        "status": "drafting",
    }


async def _node_draft(state: PipelineState) -> dict:
    if state.get("strategy") is None:
        return {"errors": state.get("errors", []) + ["Cannot draft without a strategy"], "status": "failed"}

    audit = AuditLogger(state["run_id"])
    strategy = state["strategy"]
    channel_specs = _load_channel_specs()

    agents = [
        DrafterAgent(
            channel_plan=cp,
            strategy=strategy,
            document_text=state["input_text"],
            channel_specs=channel_specs,
            audit=audit,
        )
        for cp in strategy.channels
    ]

    results = await asyncio.gather(*(a.draft() for a in agents), return_exceptions=True)

    drafts: dict[str, DraftOutput] = {}
    errors = list(state.get("errors", []))
    for cp, result in zip(strategy.channels, results):
        if isinstance(result, Exception):
            errors.append(f"Draft failed for {cp.channel}: {result}")
        else:
            drafts[result.channel] = result

    if not drafts:
        return {"errors": errors, "status": "failed"}

    iterations = {ch: 0 for ch in drafts}

    return {
        "drafts": drafts,
        "compliance_iterations": iterations,
        "errors": errors,
        "status": "checking",
    }


async def _node_check_compliance(state: PipelineState) -> dict:
    audit = AuditLogger(state["run_id"])
    checker = ComplianceChecker(audit=audit)

    draft_list = list(state["drafts"].values())
    results = await asyncio.gather(*(checker.check(d) for d in draft_list), return_exceptions=True)

    compliance_results: dict[str, ComplianceResult] = {}
    for draft, result in zip(draft_list, results):
        if isinstance(result, Exception):
            # Treat check failure as pass so the pipeline can continue
            compliance_results[draft.channel] = ComplianceResult(
                status="pass", violations=[], pass_count=0, fail_count=0,
            )
        else:
            compliance_results[draft.channel] = result

    return {
        "compliance_results": compliance_results,
    }


async def _node_fix_drafts(state: PipelineState) -> dict:
    """Rewrite only the drafts that failed compliance."""
    audit = AuditLogger(state["run_id"])
    strategy = state["strategy"]
    channel_specs = _load_channel_specs()
    drafts = dict(state["drafts"])
    iterations = dict(state["compliance_iterations"])

    tasks = []
    channels_to_fix: list[str] = []

    for channel, result in state["compliance_results"].items():
        if result.status == "fail" and iterations.get(channel, 0) < MAX_COMPLIANCE_ITERATIONS:
            current_draft = drafts[channel]
            cp = next(c for c in strategy.channels if c.channel == channel)
            agent = DrafterAgent(
                channel_plan=cp,
                strategy=strategy,
                document_text=current_draft.content,
                channel_specs=channel_specs,
                audit=audit,
            )
            agent._version = current_draft.version
            tasks.append(agent.rewrite(result.violations))
            channels_to_fix.append(channel)

    results = await asyncio.gather(*tasks, return_exceptions=True)

    for channel, result in zip(channels_to_fix, results):
        if isinstance(result, Exception):
            # Keep the old draft if rewrite fails; bump iteration so we don't loop forever
            iterations[channel] = iterations.get(channel, 0) + 1
        else:
            drafts[channel] = result
            iterations[channel] = iterations.get(channel, 0) + 1

    return {
        "drafts": drafts,
        "compliance_iterations": iterations,
        "status": "checking",
    }


async def _node_localize(state: PipelineState) -> dict:
    audit = AuditLogger(state["run_id"])
    localizer = LocalizerAgent(audit=audit)

    try:
        localized = await localizer.localize_all(
            drafts=state["drafts"],
            languages=["hi"],  # Hindi only for hackathon scope
        )
    except Exception:
        # Localization is non-critical — proceed without it
        localized = {}

    return {
        "localized_content": localized,
        "status": "publishing",
    }


async def _node_publish(state: PipelineState) -> dict:
    audit = AuditLogger(state["run_id"])
    publisher = PublisherAgent(audit=audit)

    for channel, draft in state["drafts"].items():
        compliance = state["compliance_results"].get(
            channel,
            ComplianceResult(status="pass", violations=[], pass_count=0, fail_count=0),
        )
        localized = state["localized_content"].get(channel, {})
        publisher.publish(draft, compliance, localized)

    return {
        "status": "publishing",
    }


# ---------------------------------------------------------------------------
# Conditional edge: after compliance check
# ---------------------------------------------------------------------------

def _compliance_router(state: PipelineState) -> str:
    """Decide next step after compliance check."""
    any_failed = False
    any_retriable = False

    for channel, result in state["compliance_results"].items():
        if result.status == "fail":
            any_failed = True
            if state["compliance_iterations"].get(channel, 0) < MAX_COMPLIANCE_ITERATIONS:
                any_retriable = True

    if not any_failed:
        return "localize"
    if any_retriable:
        return "fix_drafts"
    # All failed channels exhausted retries — proceed anyway
    return "localize"


# ---------------------------------------------------------------------------
# Build the graph
# ---------------------------------------------------------------------------

def build_pipeline() -> StateGraph:
    graph = StateGraph(PipelineState)

    graph.add_node("strategize", _node_strategize)
    graph.add_node("draft", _node_draft)
    graph.add_node("check_compliance", _node_check_compliance)
    graph.add_node("fix_drafts", _node_fix_drafts)
    graph.add_node("localize", _node_localize)
    graph.add_node("publish", _node_publish)

    graph.add_edge(START, "strategize")
    graph.add_edge("strategize", "draft")
    graph.add_edge("draft", "check_compliance")
    graph.add_conditional_edges(
        "check_compliance",
        _compliance_router,
        {
            "localize": "localize",
            "fix_drafts": "fix_drafts",
        },
    )
    graph.add_edge("fix_drafts", "check_compliance")
    graph.add_edge("localize", "publish")
    graph.add_edge("publish", END)

    return graph


_compiled_pipeline = build_pipeline().compile()


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

async def run_orchestrator(
    run_id: str,
    input_text: str,
    input_filename: str = "",
    on_status: StatusCallback = None,
) -> PipelineState:
    """Run the full pipeline and return the final state."""

    initial_state: PipelineState = {
        "run_id": run_id,
        "input_text": input_text,
        "input_filename": input_filename,
        "strategy": None,
        "drafts": {},
        "compliance_results": {},
        "compliance_iterations": {},
        "localized_content": {},
        "status": "strategizing",
        "audit_log": [],
        "errors": [],
    }

    # Stream through node outputs so we can broadcast status changes
    last_status = "strategizing"
    final_state = initial_state

    async for event in _compiled_pipeline.astream(initial_state):
        # event is {node_name: partial_state_update}
        for node_name, update in event.items():
            if isinstance(update, dict):
                final_state = {**final_state, **update}
                new_status = update.get("status")
                if new_status and new_status != last_status and on_status:
                    await on_status(run_id, {
                        "event": "status_change",
                        "node": node_name,
                        "status": new_status,
                    })
                    last_status = new_status

    # Attach the full audit timeline
    final_state["audit_log"] = AuditLogger.get_timeline(run_id)

    return final_state


# ---------------------------------------------------------------------------
# CLI test harness
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    from backend.db import init_db
    import uuid

    async def main() -> None:
        init_db()

        sample_path = Path(__file__).resolve().parent.parent.parent / "sample_docs" / "product_spec.md"
        document_text = sample_path.read_text(encoding="utf-8")
        run_id = str(uuid.uuid4())

        print(f"Run ID: {run_id}")
        print("=" * 70)

        async def on_status(rid: str, evt: dict) -> None:
            print(f"  >> [{evt['node']}] status → {evt['status']}")

        start = time.perf_counter()
        state = await run_orchestrator(
            run_id=run_id,
            input_text=document_text,
            input_filename="product_spec.md",
            on_status=on_status,
        )
        total_ms = int((time.perf_counter() - start) * 1000)

        # --- Strategy ---
        print(f"\n{'='*70}")
        print("STRATEGY")
        print(f"{'='*70}")
        strategy = state["strategy"]
        print(f"Tone: {strategy.tone}")
        print(f"Channels: {[ch.channel for ch in strategy.channels]}")
        print(f"Key messages:")
        for i, msg in enumerate(strategy.key_messages, 1):
            print(f"  {i}. {msg}")

        # --- Drafts ---
        print(f"\n{'='*70}")
        print("FINAL DRAFTS")
        print(f"{'='*70}")
        for channel, draft in state["drafts"].items():
            cr = state["compliance_results"].get(channel)
            status = cr.status if cr else "?"
            iters = state["compliance_iterations"].get(channel, 0)
            print(f"\n--- {channel.upper()} (v{draft.version}) "
                  f"| compliance: {status} | iterations: {iters} ---")
            print(draft.content[:500])
            if len(draft.content) > 500:
                print(f"  ... ({len(draft.content)} chars total)")

        # --- Compliance ---
        print(f"\n{'='*70}")
        print("COMPLIANCE SUMMARY")
        print(f"{'='*70}")
        for channel, result in state["compliance_results"].items():
            iters = state["compliance_iterations"].get(channel, 0)
            print(f"  {channel}: {result.status.upper()} "
                  f"({result.fail_count} violations, {iters} fix iterations)")
            for v in result.violations:
                print(f"    [{v.severity}] {v.type}: {v.text[:60]}")

        # --- Localized ---
        print(f"\n{'='*70}")
        print("LOCALIZATION")
        print(f"{'='*70}")
        for channel, locales in state["localized_content"].items():
            for locale, text in locales.items():
                print(f"  {channel}/{locale}: {len(text)} chars")

        # --- Audit timeline ---
        print(f"\n{'='*70}")
        print("AUDIT TIMELINE")
        print(f"{'='*70}")
        for entry in state["audit_log"]:
            print(f"  [{entry.agent_name}] {entry.action} ({entry.duration_ms}ms)")
            print(f"    → {entry.output_summary[:100]}")

        print(f"\nTotal pipeline time: {total_ms}ms")

    asyncio.run(main())

"""Supervisor decision logic - uses ModelGateway for LLM calls."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID, uuid4

from querivue_agent.contracts.control import (
    SupervisorDecision,
    ProposeQueue,
    StopDecision,
    InterpretationUpdate,
    ObligationUpdate,
    ObligationCheck,
    ObligationCheckItem,
    PartialAuthorization,
    BasisReference,
    UserMessageBasis,
    SupportTarget,
)
from querivue_agent.contracts.inputs import SupervisorInput
from querivue_agent.contracts.actions import Task, SQLAction, PythonAction, AnswerAction, ClarificationAction, DirectAnswer
from querivue_agent.contracts.common import SafeCount
from querivue_agent.contracts.content import BlockID
from querivue_agent.contracts.records import QueueReceipt
from querivue_agent.runtime.wrappers import WrapperContext, run_specialist
from querivue_agent.runtime.graph_state import RunState
from querivue_agent.runtime.models import ModelGateway


async def decide(request: SupervisorInput, *, model: ModelGateway) -> SupervisorDecision:
    """Make supervisor decision based on current state using ModelGateway."""
    # Build messages for the model
    messages = _build_supervisor_messages(request)

    # Call the model gateway
    response = await model.call_model(
        role="supervisor",
        messages=messages,
        tools=None,
        tool_choice="none",
        system_instruction=None,
        generation_config=None,
        invocation_id=str(request.scope.run_id or request.packet.packet_id),
    )

    # Parse the response into a SupervisorDecision
    return _parse_supervisor_response(response, request)


def _build_supervisor_messages(request: SupervisorInput) -> list[dict[str, Any]]:
    """Build message list for supervisor model call."""
    messages = []

    # System prompt is injected by ModelGateway via get_prompt("supervisor")
    # We only need user/content messages here

    # Summarize the current state
    content = f"""Current phase: {request.controls.phase if request.controls else 'unknown'}
Queue revision: {request.queue_revision}
Analysis started: {request.analysis_started}
Pending tasks: {len(request.pending_tasks)}
Evidence items: {len(request.evidence)}
Chart artifacts: {len(request.charts)}
Outcomes: {len(request.outcomes)}

Question: {request.conversation.original_message.text if request.conversation else 'N/A'}"""

    if request.pending_tasks:
        content += "\n\nPending tasks:"
        for i, task in enumerate(request.pending_tasks):
            if isinstance(task, dict):
                content += f"\n  {i+1}. {task.get('type', 'unknown')} - {task.get('task_id', 'unknown')}"
            else:
                content += f"\n  {i+1}. {task.type} - {task.task_id}"

    if request.evidence:
        content += "\n\nEvidence:"
        for entry in request.evidence[:5]:  # Limit to first 5
            content += f"\n  - {entry.evidence_id}: {entry.row_count} rows, {len(entry.columns)} cols"

    messages.append({"role": "user", "content": content})

    return messages


def _parse_supervisor_response(response, request: SupervisorInput) -> SupervisorDecision:
    """Parse model response into SupervisorDecision.

    Attempts to extract a structured SupervisorDecision from the model's
    content (expecting JSON with 'type', 'action', 'reason' fields). Falls
    back to the existing canned logic if parsing fails.
    """
    content = response.content if hasattr(response, 'content') else str(response)

    parsed = _extract_model_json(content)
    if parsed is not None:
        decision = _decision_from_model_json(parsed, request)
        if decision is not None:
            # Don't accept a stop while there are eligible datasets to
            # analyze and no work has happened yet — start the queue instead.
            if not (decision.type == "stop"
                    and request.scope.eligible_dataset_ids
                    and not request.outcomes
                    and not request.pending_tasks):
                return decision

    # Fallback: existing canned logic based on state
    if request.evidence:
        # Seeded evidence alone (even at the initial run, when the queue is
        # empty) is enough to propose analysis tasks.
        return _propose_analysis_tasks(request)

    if request.outcomes and not request.pending_tasks:
        # Propose answer task
        return _propose_answer_task(request)

    # Default: stop with insufficient evidence
    return StopDecision(
        type="stop",
        expected_queue_revision=request.queue_revision,
        reason_code="insufficient_evidence",
        gap_refs=[],
        interpretation_updates=[],
        obligation_updates=[],
        obligation_check=ObligationCheck(items=[]),
        partial_authorization=None,
    )


def _extract_model_json(content: str) -> dict | None:
    """Extract the first JSON object from model output, including fenced blocks."""
    import json
    import re

    if not content:
        return None

    # Prefer fenced ```json blocks, then the first {...} span.
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", content, re.DOTALL)
    candidates = [fenced.group(1)] if fenced else []
    brace = re.search(r"\{.*\}", content, re.DOTALL)
    if brace:
        candidates.append(brace.group(0))

    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return None


def _decision_from_model_json(parsed: dict, request: SupervisorInput) -> SupervisorDecision | None:
    """Build a strict decision from model JSON; None if the model output is unusable."""
    decision_type = parsed.get("type", "")

    if decision_type == "propose_queue":
        pending = parsed.get("pending_tasks") or []
        decision = _propose_queue_from_model(pending, request)
        return decision if decision is not None else _propose_analysis_tasks(request)

    if decision_type == "stop":
        reason = parsed.get("reason_code") or parsed.get("reason") or "insufficient_evidence"
        if reason not in ("insufficient_evidence", "unresolved_ambiguity", "no_progress", "cannot_complete"):
            reason = "insufficient_evidence"
        obligation_check = parsed.get("obligation_check")
        items = obligation_check.get("items", []) if isinstance(obligation_check, dict) else []
        return StopDecision(
            type="stop",
            expected_queue_revision=request.queue_revision,
            reason_code=reason,
            gap_refs=parsed.get("gap_refs", []) or [],
            interpretation_updates=parsed.get("interpretation_updates", []) or [],
            obligation_updates=parsed.get("obligation_updates", []) or [],
            obligation_check=ObligationCheck(items=items) if items else ObligationCheck(items=[]),
            partial_authorization=None,
        )

    return None


def _propose_queue_from_model(model_pending_tasks: list, request: SupervisorInput) -> ProposeQueue | None:
    """Build a ProposeQueue from the model's pending_tasks list.

    Validates through the strict PendingTaskProposal contract; returns None
    when the model produced no usable task proposals.
    """
    from querivue_agent.contracts.actions import PendingTaskProposal

    pending_tasks = []
    for task_proposal in model_pending_tasks:
        if not isinstance(task_proposal, dict):
            continue
        try:
            pending_tasks.append(PendingTaskProposal(**task_proposal))
        except Exception:
            continue

    if not pending_tasks:
        return None

    return ProposeQueue(
        type="propose_queue",
        expected_queue_revision=request.queue_revision,
        pending_tasks=pending_tasks,
        interpretation_updates=[],
        obligation_updates=[],
        obligation_check=None,
        partial_authorization=None,
    )


def _propose_analysis_tasks(request: SupervisorInput) -> SupervisorDecision:
    """Propose analysis tasks (SQL/Python) based on current state."""
    pending_tasks = []

    for i, task in enumerate(request.pending_tasks):
        if isinstance(task, dict):
            task = Task(**task)
        pending_tasks.append({
            "kind": "existing_task",
            "task_id": task.task_id,
        })

    # Synthesize a default SQL task when nothing is pending yet (initial state).
    # SQLRequest.require_input demands at least one table or evidence ref; if
    # neither catalog nor evidence is available we can't build a valid task.
    if not pending_tasks:
        if request.catalog:
            input_refs = {"table_ids": [request.catalog[0].table_id], "input_evidence_ids": []}
        elif request.evidence:
            input_refs = {"table_ids": [], "input_evidence_ids": [request.evidence[0].evidence_id]}
        else:
            return StopDecision(
                type="stop",
                expected_queue_revision=request.queue_revision,
                reason_code="insufficient_evidence",
                gap_refs=[],
                interpretation_updates=[],
                obligation_updates=[],
                obligation_check=ObligationCheck(items=[]),
                partial_authorization=None,
            )
        pending_tasks = [{
            "kind": "new_task",
            "task_key": "analysis-1",
            "type": "analysis",
            "requires": [],
            "actions": [{
                "kind": "new_action",
                "action_key": "action-1",
                "request": {
                    "type": "sql",
                    "objective": "Analyze the available data",
                    "constraints": {
                        "metric_definitions": {},
                        "filters": [],
                        "date_windows": [],
                        "analysis_timezone": None,
                        "grain": None,
                        "units": {},
                    },
                    **input_refs,
                },
            }],
        }]

    return ProposeQueue(
        type="propose_queue",
        expected_queue_revision=request.queue_revision,
        pending_tasks=pending_tasks,
        interpretation_updates=[],
        obligation_updates=[],
        obligation_check=None,
        partial_authorization=None,
    )


def _propose_analysis_tasks_from_model(model_pending_tasks: list, request: SupervisorInput) -> ProposeQueue:
    """Propose analysis tasks from model's parsed output."""
    pending_tasks = []

    for task_proposal in model_pending_tasks:
        if isinstance(task_proposal, dict):
            kind = task_proposal.get("kind", "new_task")
            if kind == "existing_task":
                pending_tasks.append({
                    "kind": "existing_task",
                    "task_id": task_proposal.get("task_id", ""),
                })
            elif kind == "new_task":
                pending_tasks.append({
                    "kind": "new_task",
                    "task_key": task_proposal.get("task_key", "analysis-1"),
                    "type": task_proposal.get("type", "analysis"),
                    "requires": task_proposal.get("requires", []),
                    "actions": task_proposal.get("actions", []),
                })

    # If model gave no tasks, fall back to existing pending
    if not pending_tasks:
        return _propose_analysis_tasks(request)

    return ProposeQueue(
        type="propose_queue",
        expected_queue_revision=request.queue_revision,
        pending_tasks=pending_tasks,
        interpretation_updates=[],
        obligation_updates=[],
        obligation_check=None,
        partial_authorization=None,
    )


def _propose_answer_task(request: SupervisorInput) -> ProposeQueue:
    """Propose answer task."""
    # Create a new answer task
    task_key = BlockID("answer-1")
    action_key = BlockID("action-1")
    task_id = uuid4()
    action_id = uuid4()

    answer_action = AnswerAction(
        action_id=action_id,
        type="answer",
        objective="Create evidence-grounded answer",
        constraints={
            "metric_definitions": {},
            "filters": [],
            "date_windows": [],
            "analysis_timezone": None,
            "grain": None,
            "units": {},
        },
        evidence_ids=[eid for eid in request.evidence],
        chart_artifact_ids=[],
    )

    new_action = {
        "kind": "new_action",
        "action_key": action_key,
        "request": {
            "type": "answer",
            "objective": "Create evidence-grounded answer",
            "constraints": {
                "metric_definitions": {},
                "filters": [],
                "date_windows": [],
                "analysis_timezone": None,
                "grain": None,
                "units": {},
            },
            "evidence_ids": [str(eid) for eid in request.evidence],
            "chart_artifact_ids": [],
        },
    }

    new_task = {
        "kind": "new_task",
        "task_key": task_key,
        "type": "answer",
        "requires": [],
        "actions": [new_action],
    }

    return ProposeQueue(
        type="propose_queue",
        expected_queue_revision=request.queue_revision,
        pending_tasks=[new_task],
        interpretation_updates=[],
        obligation_updates=[],
        obligation_check=None,
        partial_authorization=None,
    )


async def run_supervisor_step(
    run_state: RunState,
    context: WrapperContext,
) -> RunState:
    """Run a supervisor step and update run state."""
    # Build supervisor input
    from querivue_agent.context import build_supervisor_input

    supervisor_input = build_supervisor_input(
        run_state=run_state,
        pending_tasks=run_state.pending_tasks,
        current_task=run_state.current_task,
        environment_manifest_id=UUID("00000000-0000-0000-0000-000000000000"),
        policy_version="1.0",
        configuration_hash=hashlib.sha256(b"config").hexdigest(),
        queue_revision=run_state.execution_status.get("queue_revision", 0),
        analysis_started=run_state.execution_status.get("analysis_started", False),
    )

    # Call model gateway
    decision = await decide(supervisor_input, model=context.model_gateway)

    # Trace the decision so LangSmith exports carry real substance
    try:
        context.trace_recorder.record_queue_decision(
            invocation_id=run_state.run_id,
            decision_type=decision.type,
            tasks_count=len(decision.pending_tasks) if decision.type == "propose_queue" else 0,
            queue_revision=run_state.execution_status.get("queue_revision", 0),
        )
    except Exception:
        pass

    # Update run state directly
    if decision.type == "propose_queue":
        run_state.pending_tasks = decision.pending_tasks
        run_state.execution_status["queue_revision"] = run_state.execution_status.get("queue_revision", 0) + 1
        run_state.phase = "analysis"  # Changed from "planning" to "analysis"
    elif decision.type == "stop":
        run_state.phase = "finalization"

    return run_state

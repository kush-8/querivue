"""Task dispatch and action execution."""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any
from uuid import UUID, uuid4

from querivue_agent.contracts.records import QueueReceipt, Task
from querivue_agent.contracts.control import SupervisorDecision, ProposeQueue
from querivue_agent.runtime.graph_state import RunState, Task as GraphTask
from querivue_agent.runtime.context import WrapperContext
from querivue_agent.runtime.wrappers import (
    run_specialist,
    get_specialist_wrapper,
    get_input_builder,
)
from querivue_agent.context import (
    build_supervisor_input,
    build_sql_input,
    build_python_input,
    build_clarification_input,
)
async def dispatch_queue(
    run_state: RunState,
    decision: SupervisorDecision,
    context: WrapperContext,
) -> RunState:
    """Dispatch tasks from a supervisor decision."""
    if decision.type == "propose_queue":
        # Convert pending task proposals to committed tasks
        for task_proposal in decision.pending_tasks:
            if task_proposal.get("kind") == "existing_task":
                # Existing task reference
                task_id = UUID(task_proposal["task_id"])
                # Find in pending_tasks
                for t in run_state.pending_tasks:
                    if isinstance(t, dict) and t.get("task_id") == task_id:
                        run_state.current_task = t
                        break
            elif task_proposal.get("kind") == "new_task":
                # New task proposal - create task
                new_task = _create_task_from_proposal(task_proposal, run_state)
                run_state.pending_tasks.append(new_task)
                if run_state.current_task is None:
                    run_state.current_task = new_task

    run_state.phase = "analysis"
    return run_state


def _create_task_from_proposal(proposal: dict, run_state: RunState) -> dict:
    """Create a committed Task from a TaskProposal."""
    task_key = proposal["task_key"]
    task_type = proposal["type"]
    requires = proposal.get("requires", [])
    actions = []

    for action_proposal in proposal.get("actions", []):
        if action_proposal.get("kind") == "new_action":
            action_key = action_proposal.get("action_key", "")
            request = action_proposal.get("request", {})
            action_id = uuid4()

            if task_type == "analysis":
                if request["type"] == "sql":
                    action = {
                        "action_id": str(action_id),
                        "type": "sql",
                        "objective": request.get("objective", ""),
                        "constraints": request.get("constraints", {}),
                        "table_ids": request.get("table_ids", []),
                        "input_evidence_ids": request.get("input_evidence_ids", []),
                    }
                elif request["type"] == "python":
                    action = {
                        "action_id": str(action_id),
                        "type": "python",
                        "objective": request.get("objective", ""),
                        "constraints": request.get("constraints", {}),
                        "input_evidence_ids": request.get("input_evidence_ids", []),
                        "required_outputs": request.get("required_outputs", []),
                    }
                else:
                    action = None
                if action is not None:
                    actions.append(action)
            else:
                # Control tasks (answer/clarify/direct_answer) carry their
                # single matching action so run_answer can dispatch it.
                actions.append({
                    "action_id": str(action_id),
                    "type": task_type,
                    "objective": request.get("objective", ""),
                    "constraints": request.get("constraints", {}),
                    "evidence_ids": request.get("evidence_ids", []),
                })
        elif action_proposal.get("kind") == "retry_action":
            # Retry existing action
            actions.append({
                "action_id": action_proposal.get("action_id", str(uuid4())),
                "type": "retry",
                "failed_attempt": action_proposal.get("failed_attempt", 1),
                "result_ref": action_proposal.get("result_ref"),
            })

    return {
        "task_id": str(uuid4()),
        "type": task_type,
        "requires": requires,
        "actions": actions,
    }


async def execute_current_task(
    run_state: RunState,
    context: WrapperContext,
) -> RunState:
    """Execute the current task's actions."""
    if run_state.current_task is None:
        run_state.phase = "answer"
        return run_state

    task = run_state.current_task
    if isinstance(task, dict):
        task_type = task.get("type")
        actions = task.get("actions", [])
    else:
        task_type = task.type
        actions = task.actions

    for action in actions:
        if isinstance(action, dict):
            action_type = action.get("type")
            action_id = UUID(action["action_id"])
        else:
            action_type = action.type
            action_id = action.action_id

        if action_type in ("sql", "python"):
            # Execute specialist action — forward the action's own type (sql/python),
            # not the task type, so _execute_action's sql/python gate passes and the
            # specialist wrapper (the counted planning call) actually runs.
            run_state = await _execute_action(run_state, action, action_type, context)
        elif action_type == "retry":
            # Handle retry
            run_state = await _execute_action(run_state, action, action.get("original_type", "sql"), context)

    # After all actions complete, move to answer phase; keep current_task
    # so run_answer can find (or synthesize) the answer action.
    run_state.phase = "answer"

    return run_state


async def _execute_action(
    run_state: RunState,
    action: dict,
    action_type: str,
    context: WrapperContext,
) -> RunState:
    """Execute a single action via specialist wrapper.

    The wrapper rebuilds its own specialist input internally, so we do not
    pre-build a contract input here (that path crashed on dict actions/tasks).
    A failing specialist records a failed outcome and the run continues to the
    answer phase instead of aborting the graph.
    """
    from querivue_agent.runtime.wrappers import run_specialist
    from querivue_agent.runtime.graph_state import ActionOutcome

    attempt = run_state.execution_status.get("expected_attempt", 1)
    if action_type not in ("sql", "python"):
        return run_state
    role = f"{action_type}_specialist"

    try:
        output = await run_specialist(
            run_state=run_state,
            role=role,
            task=run_state.current_task,
            action=action,
            context=context,
            attempt=attempt,
        )
        status = output.status
        result = output.result or {}
        error = output.error
    except Exception as e:
        status = "failed"
        result = {}
        error = f"{role} action failed: {e}"

    outcome = ActionOutcome(
        task_id=run_state.current_task["task_id"] if isinstance(run_state.current_task, dict) else run_state.current_task.task_id,
        action_id=action["action_id"] if isinstance(action, dict) else action.action_id,
        attempt=attempt,
        result_ref=str(uuid4()),
        result=result,
        evidence_ids=(result.get("evidence_ids", []) if isinstance(result, dict) else []),
        chart_artifact_ids=(result.get("chart_artifact_ids", []) if isinstance(result, dict) else []),
        status=status,
        error=error,
    )
    run_state.commit_outcome(outcome)

    return run_state


async def run_review(
    run_state: RunState,
    draft_id: UUID,
    context: WrapperContext,
) -> RunState:
    """Run review on a draft — real model call via reviewer specialist."""
    from querivue_agent.runtime.wrappers import run_specialist
    from querivue_agent.runtime.graph_state import ActionOutcome

    # Find the draft in outcomes
    draft = None
    for outcome in run_state.outcomes.values():
        if outcome.result and str(outcome.result.get("draft_id", "")) == str(draft_id):
            draft = outcome.result
            break

    if draft is None:
        # No draft found; move to finalization
        run_state.phase = "finalization"
        return run_state

    # Find a review task/associate action from current task
    task = run_state.current_task
    if task is None:
        run_state.phase = "finalization"
        return run_state

    if isinstance(task, dict):
        actions = task.get("actions", [])
    else:
        actions = getattr(task, "actions", [])

    review_action = None
    for action in actions:
        if isinstance(action, dict):
            if action.get("type") == "review":
                review_action = action
                break
        else:
            if getattr(action, "type", None) == "review":
                review_action = action
                break

    try:
        output = await run_specialist(
            run_state=run_state,
            role="reviewer",
            task=task,
            action=review_action if review_action else None,
            context=context,
            attempt=run_state.execution_status.get("expected_attempt", 1),
        )

        # Record outcome
        outcome = ActionOutcome(
            task_id=run_state.current_task["task_id"] if isinstance(run_state.current_task, dict) else run_state.current_task.task_id,
            action_id=uuid4(),
            attempt=run_state.execution_status.get("expected_attempt", 1),
            result_ref=str(uuid4()),
            result=output.result or {},
            evidence_ids=output.evidence_ids,
            chart_artifact_ids=output.chart_artifact_ids,
            status=output.status,
            error=output.error,
        )
        run_state.commit_outcome(outcome)
    except Exception:
        # Review specialist failed; still advance
        pass

    run_state.phase = "finalization"
    return run_state


async def run_answer(
    run_state: RunState,
    context: WrapperContext,
) -> RunState:
    """Run answer specialist — real model call to draft evidence-grounded answer."""
    from querivue_agent.runtime.wrappers import run_specialist
    from querivue_agent.runtime.graph_state import ActionOutcome

    # Find an answer action in the current task
    task = run_state.current_task
    if task is None:
        run_state.phase = "finalization"
        return run_state

    if isinstance(task, dict):
        actions = task.get("actions", [])
    else:
        actions = getattr(task, "actions", [])

    answer_action = None
    for action in actions:
        if isinstance(action, dict):
            if action.get("type") == "answer":
                answer_action = action
                break
        else:
            if getattr(action, "type", None) == "answer":
                answer_action = action
                break

    if answer_action is None:
        # Task was analysis-only; synthesize an answer action from run outcomes
        from uuid import uuid4 as _uuid4
        evidence_ids = []
        for outcome in run_state.outcomes.values():
            evidence_ids.extend(outcome.evidence_ids)
            evidence_ids.extend(outcome.chart_artifact_ids)
        answer_action = {
            "action_id": str(_uuid4()),
            "type": "answer",
            "objective": run_state.question if hasattr(run_state, "question") else "Create evidence-grounded answer",
            "evidence_ids": list(dict.fromkeys(evidence_ids)),
        }

    action_id = answer_action["action_id"] if isinstance(answer_action, dict) else answer_action.action_id

    draft_id = None
    try:
        output = await run_specialist(
            run_state=run_state,
            role="answer_specialist",
            task=task,
            action=answer_action,
            context=context,
            attempt=run_state.execution_status.get("expected_attempt", 1),
        )

        if output.status == "succeeded" and output.result and output.result.get("draft_id"):
            draft_id = output.result["draft_id"]

        # Record outcome
        outcome = ActionOutcome(
            task_id=run_state.current_task["task_id"] if isinstance(run_state.current_task, dict) else run_state.current_task.task_id,
            action_id=str(action_id),
            attempt=run_state.execution_status.get("expected_attempt", 1),
            result_ref=str(uuid4()),
            result=output.result or {},
            evidence_ids=output.evidence_ids,
            chart_artifact_ids=output.chart_artifact_ids,
            status=output.status,
            error=output.error,
        )
        run_state.commit_outcome(outcome)
    except Exception:
        # Specialist failed — move to finalization anyway so the run completes
        pass

    if draft_id:
        # A concrete draft exists — hand off to the independent reviewer so the
        # run exercises the full answer->review path, not just answer->finalize.
        run_state.active_draft_id = UUID(str(draft_id))
        run_state.active_review_id = uuid4()
        run_state.active_review_pass = 1
        run_state.phase = "review"
    else:
        run_state.phase = "finalization"
    return run_state

"""Checkpoint restoration and run recovery logic."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver

from querivue_agent.runtime.graph_state import create_initial_run_state
from querivue_agent.contracts.state import RunState as ContractRunState
from querivue_agent.runtime.authority import Authority
from querivue_agent.runtime.redis_projection import RedisProjection
from querivue_agent.graph import RunConfig
from querivue_agent.contracts.state import GraphProjection, RunState as ContractRunState
from querivue_agent.contracts.common import Scope


@dataclass(frozen=True)
class RecoveryResult:
    """Result of a run recovery attempt."""
    run_state: ContractRunState
    is_fresh: bool
    checkpoint_id: str | None
    recovery_warnings: list[str]


async def restore_run(
    run_id: UUID,
    *,
    authority: Authority,
    checkpointer: BaseCheckpointSaver,
    redis_projection: RedisProjection,
    config: RunConfig,
) -> GraphProjection:
    """
    Restore a run from checkpoints.

    This function uses the Authority's read_projection for full reconstruction
    from the ledger, ensuring complete state recovery including budget, tasks,
    evidence, and outcomes.
    """
    # Use Authority's read_projection for full reconstruction from ledger
    run_id_str = str(run_id)
    scope = Scope(
        project_id=config.project_id,
        chat_id=config.chat_id,
        run_id=run_id_str,
        eligible_dataset_ids=config.eligible_dataset_ids,
    )

    projection = authority.read_projection(run_id, scope)

    # Validate the restored state
    warnings = _validate_restored_state(projection.state, authority, config)

    return GraphProjection(
        schema_version=projection.schema_version,
        graph_version=projection.graph_version,
        run_id=projection.run_id,
        thread_id=projection.thread_id,
        run_revision=projection.run_revision,
        state=projection.state,
        serialized_at=projection.serialized_at,
        configuration_hash=projection.configuration_hash,
        namespace=projection.namespace,
    )


async def _load_latest_checkpoint(
    run_id: UUID,
    redis_projection: RedisProjection,
    checkpointer: BaseCheckpointSaver,
) -> RunState | None:
    """Load the latest checkpoint for a run."""
    # First try using the checkpointer (LangGraph interface)
    try:
        from langchain_core.runnables.config import RunnableConfig
        config = {"configurable": {"thread_id": str(run_id)}}
        checkpoint_tuple = await checkpointer.aget_tuple(config)
        if checkpoint_tuple:
            run_state = checkpoint_tuple.checkpoint.get("channel_values", {}).get("run_state")
            if isinstance(run_state, RunState):
                return run_state
    except Exception:
        pass

    # Fallback to direct Redis projection
    return await redis_projection.load_latest_checkpoint(run_id)


def _validate_restored_state(
    run_state: ContractRunState,
    authority: Authority,
    config: RunConfig,
) -> list[str]:
    """Validate that a restored run state is compatible with current config."""
    warnings = []

    # Check if run is already terminal (contract terminal phases)
    terminal_phases = {"completed", "partial", "failed", "blocked", "invalidated", "cancelled", "expired"}
    if run_state.execution_status.phase in terminal_phases:
        warnings.append("Run is already in terminal phase")

    # Check deadline
    from datetime import datetime, UTC
    try:
        deadline = datetime.fromisoformat(run_state.execution_status.deadline.replace("Z", "+00:00"))
        if deadline < datetime.now(UTC):
            warnings.append("Run deadline has passed")
    except Exception:
        warnings.append("Could not parse deadline")

    # Check budget compatibility against the live authority snapshot.
    try:
        run_id = run_state.execution_status.fence.scope.run_id
        current_budget = authority.get_run_budget(run_id)
        state_revision = int(run_state.execution_status.budget.revision)
        current_revision = int(current_budget.revision)
        if state_revision != current_revision:
            warnings.append(
                f"Budget revision mismatch: state has {state_revision}, authority has {current_revision}"
            )
    except Exception:
        pass

    # Check that all dataset IDs are still eligible
    # This would require checking the authority, which we skip for now

    return warnings


async def resume_run(
    run_id: UUID,
    *,
    authority: Authority,
    checkpointer: BaseCheckpointSaver,
    redis_projection: RedisProjection,
    config: RunConfig,
) -> RecoveryResult:
    """
    Resume a run from its latest checkpoint.

    This is the main entry point for CLI resume functionality.
    Uses Authority's read_projection for full reconstruction.
    """
    projection = await restore_run(
        run_id=run_id,
        authority=authority,
        checkpointer=checkpointer,
        redis_projection=redis_projection,
        config=config,
    )

    warnings = _validate_restored_state(projection.state, authority, config)

    return RecoveryResult(
        run_state=projection.state,
        is_fresh=False,
        checkpoint_id="latest",
        recovery_warnings=warnings,
    )


def create_fresh_run_state(
    run_id: UUID,
    project_id: UUID,
    chat_id: UUID,
    question: str,
    eligible_dataset_ids: list[UUID],
    admission_receipt: Any,
    fence: Any,
    budget: Any,
    deadline: str,
) -> RunState:
    """Create a fresh run state (for new runs, not recovery)."""
    return create_initial_run_state(
        run_id=run_id,
        project_id=project_id,
        chat_id=chat_id,
        question=question,
        eligible_dataset_ids=eligible_dataset_ids,
        admission_receipt=admission_receipt,
        fence=fence,
        budget=budget,
        deadline=deadline,
    )
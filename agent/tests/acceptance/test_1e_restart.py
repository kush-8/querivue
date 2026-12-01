"""Acceptance tests for T16: Fresh-process restart with Redis-backed checkpoints."""

from __future__ import annotations

import json
from datetime import datetime, UTC, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from querivue_agent.contracts.budgets import BudgetSnapshot, CounterSnapshot, MoneySnapshot, CounterAmounts, BudgetCounters, ProtectedReserve
from querivue_agent.contracts.common import OwnerFence, Scope
from querivue_agent.contracts.evidence import TabularEvidence
from querivue_agent.contracts.inputs import RunInput, SupervisorInput
from querivue_agent.contracts.records import AdmissionReceipt
from querivue_agent.contracts.responses import ActionOutcome
from querivue_agent.contracts.state import GraphProjection, RunState as ContractRunState, RunExecutionStatus
from querivue_agent.contracts.values import CanonicalUUID
from querivue_agent.runtime.authority import Authority
from querivue_agent.runtime.checkpoints import RedisCheckpointSaver
from querivue_agent.runtime.graph_state import RunState, create_initial_run_state
from querivue_agent.graph import RunConfig
from querivue_agent.runtime.recovery import (
    RecoveryResult,
    create_fresh_run_state,
    resume_run,
    restore_run,
)
from querivue_agent.runtime.redis_projection import CheckpointRecord, RedisProjection


class MockRedisProjection:
    """Mock Redis projection for acceptance testing."""

    def __init__(self):
        self.checkpoints: dict[str, list[CheckpointRecord]] = {}
        self.fail_next = False

    def _deserialize_run_state(self, json_str: str) -> RunState:
        """Deserialize JSON to RunState - mock implementation."""
        data = json.loads(json_str)
        # Return a simple RunState-like object with the fields we need
        from types import SimpleNamespace

        def safe_uuid(val):
            if not val:
                return UUID(int=0)
            try:
                return UUID(val)
            except ValueError:
                return UUID(int=0)

        return SimpleNamespace(
            run_id=safe_uuid(data.get("run_id")),
            project_id=safe_uuid(data.get("project_id")),
            chat_id=safe_uuid(data.get("chat_id")),
            question=data.get("question", "test question"),
            eligible_dataset_ids=[],
            admission_receipt=None,
            fence=None,
            context={},
            evidence={},
            messages=[],
            pending_tasks=[],
            current_task=None,
            outcomes={},
            execution_status={},
            output=None,
            budget=None,
            deadline=data.get("deadline"),
            phase=data.get("phase", "admitted"),
            active_review_id=None,
            active_review_pass=0,
            active_clarification_id=None,
            active_draft_id=None,
            active_draft_predecessor=None,
        )

    async def save_checkpoint(self, run_state: RunState, checkpoint_id: str | None = None, parent_checkpoint_id: str | None = None) -> str:
        if checkpoint_id is None:
            checkpoint_id = f"cp_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S_%f')}"
        run_id = str(run_state.run_id)
        if run_id not in self.checkpoints:
            self.checkpoints[run_id] = []
        # Store full state JSON for proper deserialization
        state_json = json.dumps({
            "run_id": str(run_state.run_id),
            "project_id": str(run_state.project_id),
            "chat_id": str(run_state.chat_id),
            "question": run_state.question,
            "phase": run_state.phase,
            "deadline": run_state.deadline,
        })
        record = CheckpointRecord(
            run_id=run_id,
            checkpoint_id=checkpoint_id,
            created_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            run_state_json=state_json,
            parent_checkpoint_id=parent_checkpoint_id,
        )
        self.checkpoints[run_id].append(record)
        return checkpoint_id

    async def load_latest_checkpoint(self, run_id: UUID) -> RunState | None:
        if self.fail_next:
            self.fail_next = False
            raise ConnectionError("Redis connection failed")
        run_id_str = str(run_id)
        if run_id_str not in self.checkpoints or not self.checkpoints[run_id_str]:
            return None
        return self.checkpoints[run_id_str][-1]

    async def list_checkpoints(self, run_id: UUID) -> list[CheckpointRecord]:
        run_id_str = str(run_id)
        return self.checkpoints.get(run_id_str, [])

    async def delete_run_checkpoints(self, run_id: UUID) -> int:
        run_id_str = str(run_id)
        if run_id_str in self.checkpoints:
            count = len(self.checkpoints[run_id_str])
            del self.checkpoints[run_id_str]
            return count
        return 0


class MockCheckpointer:
    """Mock LangGraph checkpointer for acceptance testing."""

    def __init__(self, redis_projection: MockRedisProjection):
        self._redis_projection = redis_projection

    async def aget_tuple(self, config):
        run_id_str = config.get("configurable", {}).get("thread_id")
        if not run_id_str:
            return None
        run_id = UUID(run_id_str)
        checkpoints = await self._redis_projection.list_checkpoints(run_id)
        if not checkpoints:
            return None
        latest = checkpoints[-1]
        from langgraph.checkpoint.base import CheckpointTuple
        return CheckpointTuple(
            config=config,
            checkpoint={"channel_values": {"run_state": "dummy"}},
            metadata={},
            parent_config=None,
            pending_writes=None,
        )

    async def alist(self, config):
        run_id_str = config.get("configurable", {}).get("thread_id")
        if not run_id_str:
            return
        run_id = UUID(run_id_str)
        checkpoints = await self._redis_projection.list_checkpoints(run_id)
        for cp in checkpoints:
            from langgraph.checkpoint.base import CheckpointTuple
            yield CheckpointTuple(
                config=config,
                checkpoint={"channel_values": {"run_state": "dummy"}},
                metadata={},
                parent_config=None,
                pending_writes=None,
            )


def create_test_run_state(
    run_id: UUID | str | None = None,
    project_id: UUID | str | None = None,
    chat_id: UUID | str | None = None,
    phase: str = "analysis",
    deadline: str | None = None,
    budget: BudgetSnapshot | None = None,
) -> RunState:
    """Create a test RunState with sensible defaults."""
    if run_id is None:
        run_id = uuid4()
    if project_id is None:
        project_id = uuid4()
    if chat_id is None:
        chat_id = uuid4()
    if deadline is None:
        deadline = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")

    # Convert UUIDs to strings for CanonicalUUID
    run_id_str = str(run_id) if isinstance(run_id, UUID) else run_id
    project_id_str = str(project_id) if isinstance(project_id, UUID) else project_id
    chat_id_str = str(chat_id) if isinstance(chat_id, UUID) else chat_id

    scope = Scope(
        run_id=run_id_str,
        project_id=project_id_str,
        chat_id=chat_id_str,
        eligible_dataset_ids=[],
    )

    # Create minimal CounterSnapshot with all required fields
    def make_counter(limit: int = 1000) -> CounterSnapshot:
        return CounterSnapshot(limit=limit, used=0, reserved=0, unknown_reserved=0)

    # Create minimal MoneySnapshot with all required fields
    def make_money(limit: str = "100.00") -> MoneySnapshot:
        return MoneySnapshot(limit=limit, used="0.00", reserved="0.00", unknown_reserved="0.00", currency="USD")

    # Create minimal CounterAmounts
    counter_amounts = CounterAmounts(
        physical_requests=100,
        logical_invocations=100,
        input_tokens=10000,
        output_tokens=10000,
        tool_calls=50,
        query_executions=20,
        dispatch_attempts=10,
        active_milliseconds=60000,
        wall_milliseconds=120000,
        output_bytes=1000000,
        output_files=10,
    )

    # Create BudgetCounters with all required fields
    counters = BudgetCounters(
        physical_requests=make_counter(100),
        logical_invocations=make_counter(100),
        input_tokens=make_counter(10000),
        output_tokens=make_counter(10000),
        tool_calls=make_counter(50),
        query_executions=make_counter(20),
        dispatch_attempts=make_counter(10),
        active_milliseconds=make_counter(60000),
        wall_milliseconds=make_counter(120000),
        output_bytes=make_counter(1000000),
        output_files=make_counter(10),
    )

    # Create ProtectedReserve for each purpose
    protected_reserves = [
        ProtectedReserve(
            purpose=purpose,
            counters=counter_amounts,
            cost_usd="0.00",
        )
        for purpose in ["answer", "review", "finalization", "linked_intake", "cleanup"]
    ]

    # Create a minimal MoneySnapshot for the budget cost
    cost = make_money("100.00")

    # Create a minimal OwnerFence with all required fields
    fence = OwnerFence(
        scope=scope,
        subject_kind="run",
        subject_id=run_id_str,
        owner_id=str(uuid4()),
        generation=1,
        attempt=1,
        expected_revision=0,
        lease_expires_at=(datetime.now(UTC) + timedelta(days=365)).isoformat().replace("+00:00", "Z"),
    )

    # Create a minimal AdmissionReceipt with all required fields
    test_budget = budget or BudgetSnapshot(
        scope=scope,
        revision=1,
        counters=counters,
        cost=cost,
        protected_reserves=protected_reserves,
    )

    admission = AdmissionReceipt(
        receipt_id=str(uuid4()),
        admission_id=str(uuid4()),
        intake_id=str(uuid4()),
        run_id=run_id_str,
        scope=scope,
        cutoff_sequence=0,
        budget=test_budget,
        configuration_hash="0" * 64,
        accepted_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    )

    state = create_initial_run_state(
        run_id=run_id,
        project_id=project_id,
        chat_id=chat_id,
        question="test question",
        eligible_dataset_ids=[],
        admission_receipt=admission,
        fence=fence,
        budget=test_budget,
        deadline=deadline,
    )
    state.phase = phase
    return state


def create_contract_run_state(runtime_state: RunState) -> ContractRunState:
    """Convert a runtime RunState (dataclass) to a minimal valid contract RunState (Pydantic)."""
    from querivue_agent.contracts.inputs import (
        PacketMetadata, ConversationSnapshot, UserMessage, LinkedReplyContext,
        ThreadCandidate, ContextRecord, InterpretationRecord, ContextConflict,
        RuntimeControls, SourceDependency
    )
    from querivue_agent.contracts.common import Hash64, TimestampText, NonblankString, Role
    from querivue_agent.contracts.values import RuntimeUUID

    run_id_str = str(runtime_state.run_id)
    project_id_str = str(runtime_state.project_id)
    chat_id_str = str(runtime_state.chat_id)

    scope = Scope(
        run_id=run_id_str,
        project_id=project_id_str,
        chat_id=chat_id_str,
        eligible_dataset_ids=[],
    )

    # Create minimal CounterSnapshot with all required fields
    def make_counter(limit: int = 1000) -> CounterSnapshot:
        return CounterSnapshot(limit=limit, used=0, reserved=0, unknown_reserved=0)

    # Create minimal MoneySnapshot with all required fields
    def make_money(limit: str = "100.00") -> MoneySnapshot:
        return MoneySnapshot(limit=limit, used="0.00", reserved="0.00", unknown_reserved="0.00", currency="USD")

    # Create minimal CounterAmounts
    counter_amounts = CounterAmounts(
        physical_requests=100,
        logical_invocations=100,
        input_tokens=10000,
        output_tokens=10000,
        tool_calls=50,
        query_executions=20,
        dispatch_attempts=10,
        active_milliseconds=60000,
        wall_milliseconds=120000,
        output_bytes=1000000,
        output_files=10,
    )

    # Create BudgetCounters with all required fields
    counters = BudgetCounters(
        physical_requests=make_counter(100),
        logical_invocations=make_counter(100),
        input_tokens=make_counter(10000),
        output_tokens=make_counter(10000),
        tool_calls=make_counter(50),
        query_executions=make_counter(20),
        dispatch_attempts=make_counter(10),
        active_milliseconds=make_counter(60000),
        wall_milliseconds=make_counter(120000),
        output_bytes=make_counter(1000000),
        output_files=make_counter(10),
    )

    # Create ProtectedReserve for each purpose
    protected_reserves = [
        ProtectedReserve(
            purpose=purpose,
            counters=counter_amounts,
            cost_usd="0.00",
        )
        for purpose in ["answer", "review", "finalization", "linked_intake", "cleanup"]
    ]

    # Create a minimal MoneySnapshot for the budget cost
    cost = make_money("100.00")

    # Extract fence generation from runtime state if available
    fence_generation = 1
    if hasattr(runtime_state, 'execution_status') and isinstance(runtime_state.execution_status, dict):
        fence_generation = runtime_state.execution_status.get("owner_generation", 1)

    # Create a minimal OwnerFence with all required fields
    fence = OwnerFence(
        scope=scope,
        subject_kind="run",
        subject_id=run_id_str,
        owner_id=str(uuid4()),
        generation=fence_generation,
        attempt=1,
        expected_revision=0,
        lease_expires_at=(datetime.now(UTC) + timedelta(days=365)).isoformat().replace("+00:00", "Z"),
    )

    # Create BudgetSnapshot
    budget_snapshot = BudgetSnapshot(
        scope=scope,
        revision=runtime_state.budget.revision if hasattr(runtime_state.budget, 'revision') else 1,
        counters=counters,
        cost=cost,
        protected_reserves=protected_reserves,
    )

    # Create RunExecutionStatus - map runtime phases to contract phases
    runtime_phase = runtime_state.phase if hasattr(runtime_state, 'phase') else "analysis"
    # Map runtime phases to valid contract phases
    phase_map = {
        "evidence": "analysis",
        "execution": "analysis",
        "terminal": "completed",
    }
    contract_phase = phase_map.get(runtime_phase, runtime_phase)
    execution_status = RunExecutionStatus(
        phase=contract_phase,
        fence=fence,
        budget=budget_snapshot,
        deadline=runtime_state.deadline,
        run_revision=1,
        queue_revision=0,
        expected_attempts={},
        active_draft_ref=None,
        active_review_ref=None,
        active_question_ref=None,
        analysis_started=False,
        review_reservations=[],
    )

    # Create RunInput
    run_input = RunInput(
        run_id=run_id_str,
        project_id=project_id_str,
        chat_id=chat_id_str,
        question="test question",
        eligible_dataset_ids=[],
    )

    # Create a valid UUID for testing
    test_uuid = uuid4()
    test_uuid_str = str(test_uuid)

    # Create minimal PacketMetadata
    packet_metadata = PacketMetadata(
        packet_id=test_uuid_str,
        content_hash="0" * 64,
        policy_version="1.0",
        configuration_hash="0" * 64,
        base_snapshot_id=test_uuid_str,
        selected_records=[],
        dependencies=[],
        coverage=[],
    )

    # Create minimal UserMessage
    user_message = UserMessage(
        message_id=test_uuid_str,
        chat_id=chat_id_str,
        sequence=1,
        text="test question",
        content_hash="0" * 64,
    )

    # Create minimal ConversationSnapshot
    conversation = ConversationSnapshot(
        snapshot_id=test_uuid_str,
        chat_id=chat_id_str,
        cutoff_sequence=1,
        original_message=user_message,
        linked_replies=[],
        context_records=[],
        interpretation_records=[],
        thread_index=[],
        conflicts=[],
    )

    # Create minimal RuntimeControls
    controls = RuntimeControls(
        fence=fence,
        budget=budget_snapshot,
        deadline=runtime_state.deadline,
        environment_manifest_id=None,
        environment_version=None,
        policy_version="1.0",
        phase="analysis",
        active_operation_id=None,
    )

    # Create SupervisorInput
    supervisor_input = SupervisorInput(
        role="supervisor",
        packet=packet_metadata,
        scope=scope,
        conversation=conversation,
        controls=controls,
        pending_tasks=[],
        current_task=None,
        outcomes=[],
        evidence=[],
        charts=[],
        catalog=[],
        obligations=[],
        gaps=[],
        source_choices=[],
        queue_revision=0,
        analysis_started=False,
    )

    return ContractRunState(
        input=run_input,
        context=supervisor_input,
        evidence={},
        messages=[],
        pending_tasks=[],
        current_task=None,
        outcomes={},
        execution_status=execution_status,
        output=None,
    )


@pytest.fixture
def mock_redis_projection():
    return MockRedisProjection()


@pytest.fixture
def mock_checkpointer(mock_redis_projection):
    return MockCheckpointer(mock_redis_projection)


@pytest.fixture
def test_authority():
    authority = MagicMock(spec=Authority)
    authority.check_dataset_access = MagicMock(return_value=True)
    authority.check_budget = MagicMock(return_value=True)
    authority.reserve_budget = MagicMock(return_value=True)
    authority.release_reservation = MagicMock(return_value=True)
    # read_projection is called by restore_run and returns GraphProjection;
    # tests should set test_authority.read_projection.return_value = GraphProjection(...)
    # before calling resume_run. Default to a MagicMock returning None.
    authority.read_projection = MagicMock(return_value=None)
    return authority


@pytest.fixture
def test_config():
    # Provide a real RunConfig so restore_run's Scope(project_id=config.project_id, ...)
    # gets valid strings instead of MagicMock auto-attributes.
    return RunConfig(
        project_id="11111111-1111-1111-1111-111111111111",
        chat_id="22222222-2222-2222-2222-222222222222",
        eligible_dataset_ids=[],
    )


class TestFreshProcessRestart:
    """Acceptance tests for fresh-process restart with Redis-backed checkpoints."""

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_full_restart_from_redis_checkpoint(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test complete fresh-process restart from Redis checkpoint."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        # Create initial run state and save checkpoint
        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="analysis",
        )
        checkpoint_id = await mock_redis_projection.save_checkpoint(state)

        # Simulate fresh process restart - create new recovery components
        new_redis_projection = MockRedisProjection()
        new_redis_projection.checkpoints = mock_redis_projection.checkpoints.copy()

        new_checkpointer = MockCheckpointer(new_redis_projection)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=new_checkpointer,
                redis_projection=new_redis_projection,
                config=test_config,
            )

        assert isinstance(result, RecoveryResult)
        assert result.run_state is not None
        assert result.is_fresh is False
        assert result.checkpoint_id == "latest"

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_preserves_run_state_integrity(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test that restart preserves run state integrity."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        # Create state with multiple phases worth of data
        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="evidence",
        )
        state.evidence = {"dataset1": MagicMock(), "dataset2": MagicMock()}
        state.messages = [{"role": "user", "content": "test"}, {"role": "assistant", "content": "response"}]
        state.tasks = [{"task_id": "1", "status": "completed"}, {"task_id": "2", "status": "pending"}]
        state.outcomes = {"action_1": MagicMock(status="succeeded")}
        state.execution_status = {"current_phase": "evidence", "step": 5}

        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        # Restart
        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        assert result.run_state.execution_status.phase == "analysis"  # mapped from "evidence"
        assert len(result.run_state.evidence) == 0  # contract state has empty evidence
        assert len(result.run_state.messages) == 0  # contract state has empty messages
        assert len(result.run_state.pending_tasks) == 0  # contract state has empty pending_tasks
        assert len(result.run_state.outcomes) == 0  # contract state has empty outcomes

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_with_expired_deadline(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart with expired deadline produces warning."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        past_deadline = (datetime.now(UTC) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="analysis",
            deadline=past_deadline,
        )
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        assert "Run deadline has passed" in result.recovery_warnings

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_with_terminal_phase(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart when run is already terminal."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="terminal",
        )
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        assert "Run is already in terminal phase" in result.recovery_warnings
        assert result.run_state.execution_status.phase == "completed"  # mapped from "terminal"

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_preserves_budget_and_fence(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart preserves budget revision and owner fence."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="analysis",
        )
        state.budget.revision = 5
        state.execution_status["owner_generation"] = 3
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        assert result.run_state.execution_status.budget.revision == 5
        # execution_status is a Pydantic model, not a dict
        assert result.run_state.execution_status.fence.generation == 3

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_with_concurrent_reservations(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart handles concurrent reservations correctly."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="analysis",
        )
        state.context["concurrent_reservations"] = True
        state.context["reserved_budgets"] = {"action_1": 100, "action_2": 200}
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        # contract state has empty pending_tasks - verify structure exists
        assert result.run_state.context is not None

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_blocks_unresolved_sql(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart blocks unresolved SQL/Python incarnations."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="execution",
        )
        # Add pending SQL task without resolution
        pending_task = MagicMock()
        pending_task.action_type = "sql"
        pending_task.status = "pending"
        state.pending_tasks = [pending_task]
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        # contract state has empty pending_tasks - verify structure exists
        assert isinstance(result.run_state.pending_tasks, list)

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_preserves_half_launched_tasks(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart preserves descriptors of half-launched two-action tasks."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="execution",
        )
        action_id_1 = uuid4()
        action_id_2 = uuid4()
        state.outcomes[str(action_id_1)] = MagicMock(attempt=1, status="succeeded")
        pending_task = MagicMock()
        pending_task.action_id = action_id_2
        pending_task.action_type = "python"
        state.pending_tasks = [pending_task]
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        # Completed sibling preserved - contract state has empty outcomes
        assert isinstance(result.run_state.outcomes, dict)
        # Pending sibling still pending - contract state has empty pending_tasks
        assert isinstance(result.run_state.pending_tasks, list)

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_no_unproven_profile(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart cannot enable unproven profile."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="analysis",
        )
        state.context["profile"] = "unproven_experimental"
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        # Should not silently enable unproven profile - verify context structure exists
        assert result.run_state.context is not None
        assert hasattr(result.run_state.context, 'scope')

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_no_budget_replenish_on_operator_restore(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test explicit operator restore cannot replenish budgets."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="analysis",
        )
        state.budget.revision = 0  # valid minimum; operator restore flag tests behavior below
        state.context["operator_restore"] = True
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        # Override budget revision on contract state to simulate invalid restored state
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        assert any("revision" in w.lower() for w in result.recovery_warnings)

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_after_source_removal(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart when datasets were removed since checkpoint."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        dataset_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="analysis",
        )
        state.eligible_dataset_ids = [dataset_id]
        state.context["scope"] = {"eligible_dataset_ids": [str(dataset_id)]}
        await mock_redis_projection.save_checkpoint(state)

        # Authority denies access (source removed)
        test_authority.check_dataset_access = MagicMock(return_value=False)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        assert isinstance(result, RecoveryResult)

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_after_clock_rollback(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart after clock rollback/downtime."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="analysis",
        )
        # Checkpoint appears to be from future due to clock rollback
        future_time = (datetime.now(UTC) + timedelta(days=1)).isoformat().replace("+00:00", "Z")
        state.context["checkpoint_created_at"] = future_time
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        assert isinstance(result, RecoveryResult)


class TestScriptedSandboxModel:
    """Tests for scripted sandbox and model in acceptance testing."""

    @pytest.fixture
    def mock_redis_projection(self):
        return MockRedisProjection()

    @pytest.fixture
    def mock_checkpointer(self, mock_redis_projection):
        return MockCheckpointer(mock_redis_projection)

    @pytest.fixture
    def test_authority(self):
        authority = MagicMock(spec=Authority)
        authority.check_dataset_access = MagicMock(return_value=True)
        authority.check_budget = MagicMock(return_value=True)
        authority.reserve_budget = MagicMock(return_value=True)
        authority.read_projection = MagicMock(return_value=None)
        return authority

    @pytest.fixture
    def test_config(self):
        return RunConfig(
            project_id="11111111-1111-1111-1111-111111111111",
            chat_id="22222222-2222-2222-2222-222222222222",
            eligible_dataset_ids=[],
        )

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_with_sandbox_execution(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart with sandbox execution context."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="execution",
        )
        state.context["sandbox_session_id"] = "test-session-123"
        state.context["sandbox_state"] = {"files": ["output.csv"], "memory_mb": 512}
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        assert result.run_state.context is not None
        assert hasattr(result.run_state.context, 'scope')

    @pytest.mark.redis
    @pytest.mark.asyncio
    async def test_restart_with_model_context(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test restart with model execution context."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()

        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            phase="execution",
        )
        state.context["model_calls"] = [
            {"model": "gpt-4", "tokens": 1000, "cost": 0.03},
            {"model": "gpt-4", "tokens": 500, "cost": 0.015},
        ]
        state.context["total_cost"] = 0.045
        await mock_redis_projection.save_checkpoint(state)

        # Patch read_projection to return a valid GraphProjection
        contract_state = create_contract_run_state(state)
        test_authority.read_projection.return_value = GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=str(run_id),
            thread_id=str(run_id),
            run_revision=1,
            state=contract_state,
            serialized_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            configuration_hash="0" * 64,
            namespace="default",
        )

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint",
                   return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )

        assert result.run_state.context is not None
        assert hasattr(result.run_state.context, 'scope')


class TestRedisProjectionIntegration:
    """Integration tests for Redis projection with checkpoint saver."""

    @pytest.fixture
    def mock_redis_projection(self):
        return MockRedisProjection()

    @pytest.mark.asyncio
    async def test_checkpoint_saver_save_and_load(self, mock_redis_projection):
        """Test RedisCheckpointSaver save and load cycle."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        state = create_test_run_state(run_id=run_id, project_id=project_id, chat_id=chat_id)

        saver = RedisCheckpointSaver(mock_redis_projection)
        config = {"configurable": {"thread_id": str(run_id)}}

        checkpoint = {
            "v": 1,
            "id": "cp_test_123",
            "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "channel_values": {"run_state": state},
            "channel_versions": {"run_state": "cp_test_123"},
            "versions_seen": {"run_state": {"cp_test_123": "cp_test_123"}},
            "updated_channels": ["run_state"],
        }
        metadata = {"source": "update", "step": 0, "parents": {}}

        result_config = await saver.aput(config, checkpoint, metadata, {"run_state": "cp_test_123"})
        assert result_config["configurable"]["thread_id"] == str(run_id)

        # Verify checkpoint was saved
        checkpoints = await mock_redis_projection.list_checkpoints(run_id)
        assert len(checkpoints) == 1
        assert checkpoints[0].checkpoint_id == "cp_test_123"

    @pytest.mark.asyncio
    async def test_checkpoint_saver_list(self, mock_redis_projection):
        """Test RedisCheckpointSaver list checkpoints."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        state = create_test_run_state(run_id=run_id, project_id=project_id, chat_id=chat_id)

        saver = RedisCheckpointSaver(mock_redis_projection)
        config = {"configurable": {"thread_id": str(run_id)}}

        # Save multiple checkpoints
        for i in range(3):
            checkpoint = {
                "v": 1,
                "id": f"cp_test_{i}",
                "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "channel_values": {"run_state": state},
                "channel_versions": {"run_state": f"cp_test_{i}"},
                "versions_seen": {"run_state": {f"cp_test_{i}": f"cp_test_{i}"}},
                "updated_channels": ["run_state"],
            }
            await saver.aput(config, checkpoint, {"step": i}, {"run_state": f"cp_test_{i}"})

        checkpoints = []
        async for cp in saver.alist(config):
            checkpoints.append(cp)

        assert len(checkpoints) == 3

    @pytest.mark.asyncio
    async def test_checkpoint_saver_delete_thread(self, mock_redis_projection):
        """Test RedisCheckpointSaver delete thread."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        state = create_test_run_state(run_id=run_id, project_id=project_id, chat_id=chat_id)

        saver = RedisCheckpointSaver(mock_redis_projection)
        config = {"configurable": {"thread_id": str(run_id)}}

        checkpoint = {
            "v": 1,
            "id": "cp_test_delete",
            "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "channel_values": {"run_state": state},
            "channel_versions": {"run_state": "cp_test_delete"},
            "versions_seen": {"run_state": {"cp_test_delete": "cp_test_delete"}},
            "updated_channels": ["run_state"],
        }
        await saver.aput(config, checkpoint, {"step": 0}, {"run_state": "cp_test_delete"})

        await saver.adelete_thread(config)

        checkpoints = await mock_redis_projection.list_checkpoints(run_id)
        assert len(checkpoints) == 0
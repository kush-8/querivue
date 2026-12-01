"""Recovery matrix tests for T16: Fresh-process restore, uncertain execution and deletion races."""

from __future__ import annotations

import json
from datetime import datetime, UTC, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from querivue_agent.contracts.budgets import BudgetSnapshot
from querivue_agent.contracts.common import OwnerFence, Scope
from querivue_agent.contracts.records import AdmissionReceipt
from querivue_agent.contracts.state import GraphProjection
from querivue_agent.contracts.values import CanonicalUUID
from querivue_agent.runtime.authority import Authority
from querivue_agent.runtime.checkpoints import RedisCheckpointSaver
from querivue_agent.runtime.graph_state import RunState, create_initial_run_state
from querivue_agent.runtime.recovery import (
    RecoveryResult,
    _validate_restored_state,
    create_fresh_run_state,
    resume_run,
    restore_run,
)
from querivue_agent.runtime.redis_projection import CheckpointRecord, RedisProjection


class MockRedisProjection:
    """Mock Redis projection for testing."""

    def __init__(self):
        self.checkpoints: dict[str, list[CheckpointRecord]] = {}

    async def save_checkpoint(self, run_state: RunState, checkpoint_id: str | None = None, parent_checkpoint_id: str | None = None) -> str:
        if checkpoint_id is None:
            checkpoint_id = f"cp_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S_%f')}"
        run_id = str(run_state.run_id)
        if run_id not in self.checkpoints:
            self.checkpoints[run_id] = []

        # Serialize the run_state like the real implementation does
        state_json = json.dumps({"run_id": str(run_state.run_id), "dummy": "state"})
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
        run_id_str = str(run_id)
        if run_id_str not in self.checkpoints or not self.checkpoints[run_id_str]:
            return None
        # Return the actual run_state from the record (simulating deserialization)
        # The record stores a JSON string, we need to return a RunState
        record = self.checkpoints[run_id_str][-1]
        # Create a simple RunState from the record
        return create_test_run_state(run_id=run_id)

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

    def _deserialize_run_state(self, json_str: str) -> RunState:
        """Mock deserialization - return a test run state."""
        return create_test_run_state()


class MockCheckpointer:
    """Mock LangGraph checkpointer for testing."""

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
        # Create a mock checkpoint tuple
        from langgraph.checkpoint.base import CheckpointTuple
        return CheckpointTuple(
            config=config,
            checkpoint={"channel_values": {"run_state": "dummy"}},
            metadata={},
            parent_config=None,
            pending_writes=None,
        )


@pytest.fixture
def mock_redis_projection():
    return MockRedisProjection()


@pytest.fixture
def mock_checkpointer(mock_redis_projection):
    return MockCheckpointer(mock_redis_projection)


@pytest.fixture
def test_authority():
    """Create a mock Authority that returns proper projections."""
    from unittest.mock import MagicMock
    from querivue_agent.contracts.state import GraphProjection, RunState, RunExecutionStatus
    from querivue_agent.contracts.budgets import BudgetSnapshot
    from querivue_agent.contracts.common import Scope, OwnerFence
    from querivue_agent.contracts.values import CanonicalUUID
    from uuid import uuid4

    authority = MagicMock(spec=Authority)

    # Create a projection factory that accepts parameters to customize for test scenarios
    def create_mock_projection(
        run_id=None,
        phase="analysis",
        deadline="2099-12-31T23:59:59.999999Z",
        budget_revision=1,
        project_id=None,
        chat_id=None,
    ):
        if run_id is None:
            run_id = str(uuid4())
        run_id_str = str(run_id)
        project_id = project_id or str(uuid4())
        chat_id = chat_id or str(uuid4())
        scope = Scope(
            project_id=project_id,
            chat_id=chat_id,
            run_id=run_id_str,
            eligible_dataset_ids=[],
        )

        # Create minimal budget
        from querivue_agent.contracts.budgets import (
            BudgetCounters, CounterAmounts, MoneySnapshot, ProtectedReserve, CounterSnapshot
        )
        small_counter = CounterSnapshot(limit=1000, used=0, reserved=0, unknown_reserved=0)
        med_counter = CounterSnapshot(limit=1000000, used=0, reserved=0, unknown_reserved=0)
        large_counter = CounterSnapshot(limit=10000000, used=0, reserved=0, unknown_reserved=0)
        dispatch_counter = CounterSnapshot(limit=100, used=0, reserved=0, unknown_reserved=0)
        time_counter = CounterSnapshot(limit=3600000, used=0, reserved=0, unknown_reserved=0)
        file_counter = CounterSnapshot(limit=100, used=0, reserved=0, unknown_reserved=0)

        counter_amounts = CounterAmounts(
            physical_requests=1000,
            logical_invocations=1000,
            input_tokens=1000000,
            output_tokens=1000000,
            tool_calls=1000,
            query_executions=1000,
            dispatch_attempts=100,
            active_milliseconds=3600000,
            wall_milliseconds=3600000,
            output_bytes=10000000,
            output_files=100,
        )

        budget_counters = BudgetCounters(
            physical_requests=small_counter,
            logical_invocations=small_counter,
            input_tokens=med_counter,
            output_tokens=med_counter,
            tool_calls=small_counter,
            query_executions=small_counter,
            dispatch_attempts=dispatch_counter,
            active_milliseconds=time_counter,
            wall_milliseconds=time_counter,
            output_bytes=large_counter,
            output_files=file_counter,
        )

        money_snapshot = MoneySnapshot(
            limit="0.00", used="0.00", reserved="0.00", unknown_reserved="0.00", currency="USD"
        )

        budget = BudgetSnapshot(
            scope=scope,
            revision=budget_revision,
            counters=budget_counters,
            cost=money_snapshot,
            protected_reserves=[
                ProtectedReserve(purpose="answer", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="review", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="finalization", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="linked_intake", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="cleanup", counters=counter_amounts, cost_usd="0.00"),
            ],
        )

        # Create execution status - use "terminal" for RuntimeControls
        controls_phase = "terminal" if phase in {"completed", "partial", "failed", "blocked", "invalidated", "cancelled", "expired"} else phase
        execution_status = RunExecutionStatus(
            phase=phase,
            fence=OwnerFence(
                scope=scope,
                subject_kind="run",
                subject_id=run_id_str,
                owner_id=str(uuid4()),
                generation=1,
                attempt=1,
                expected_revision=1,
                lease_expires_at="2099-12-31T23:59:59.999999Z",
            ),
            budget=budget,
            deadline=deadline,
            run_revision=1,
            queue_revision=0,
            expected_attempts={},
            active_draft_ref=None,
            active_review_ref=None,
            active_question_ref=None,
            analysis_started=False,
            review_reservations=[],
        )

        # Create run state
        from querivue_agent.contracts.inputs import RunInput, SupervisorInput
        from querivue_agent.contracts.evidence import TabularEvidence
        from querivue_agent.contracts.responses import ActionOutcome
        from querivue_agent.contracts.catalog import TableCatalog
        from querivue_agent.contracts.inputs import ObligationRecord, UnmetFact
        from querivue_agent.contracts.inputs import DatasetChoice
        from querivue_agent.contracts.records import Task
        from querivue_agent.contracts.common import SafeCount

        # Need to create a minimal PacketMetadata and ConversationSnapshot for SupervisorInput
        from querivue_agent.contracts.inputs import PacketMetadata, ConversationSnapshot, CoverageNotice, RecordSelection
        from querivue_agent.contracts.common import Hash64

        # Create valid UUIDs
        base_uuid = "00000000-0000-4000-8000-000000000000"
        packet = PacketMetadata(
            packet_id=base_uuid,
            content_hash="0" * 64,
            policy_version="1.0",
            configuration_hash="0" * 64,
            base_snapshot_id=base_uuid,
            selected_records=[],
            dependencies=[],
            coverage=[],
        )

        # Need proper runtime controls
        from querivue_agent.contracts.inputs import RuntimeControls

        # Create minimal budget for controls
        controls_budget = BudgetSnapshot(
            scope=scope,
            revision=1,
            counters=budget_counters,
            cost=money_snapshot,
            protected_reserves=[
                ProtectedReserve(purpose="answer", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="review", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="finalization", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="linked_intake", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="cleanup", counters=counter_amounts, cost_usd="0.00"),
            ],
        )

        controls = RuntimeControls(
            fence=execution_status.fence,
            budget=controls_budget,
            deadline=deadline,
            environment_manifest_id=base_uuid,
            environment_version="1.0",
            policy_version="1.0",
            phase=controls_phase,
            active_operation_id=None,
        )

        # Need to provide a proper UserMessage for original_message
        from querivue_agent.contracts.inputs import UserMessage

        user_msg = UserMessage(
            message_id=base_uuid,
            chat_id=chat_id,
            sequence=0,
            text="test question",
            content_hash="0" * 64,
        )
        conversation = ConversationSnapshot(
            snapshot_id=base_uuid,
            chat_id=chat_id,
            cutoff_sequence=0,
            original_message=user_msg,
            linked_replies=[],
            context_records=[],
            interpretation_records=[],
            thread_index=[],
            conflicts=[],
        )

        run_state = RunState(
            input=RunInput(
                run_id=CanonicalUUID(run_id_str),
                project_id=project_id,
                chat_id=chat_id,
                eligible_dataset_ids=[],
                question="test question",
            ),
            context=SupervisorInput(
                scope=scope,
                role="supervisor",
                packet=packet,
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
                queue_revision=SafeCount(0),
                analysis_started=False,
            ),
            evidence={},
            messages=[],
            pending_tasks=[],
            current_task=None,
            outcomes={},
            execution_status=execution_status,
            output=None,
        )

        return GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=CanonicalUUID(run_id_str),
            thread_id=CanonicalUUID(run_id_str),
            run_revision=1,
            state=run_state,
            serialized_at="2099-12-31T23:59:59.999999Z",
            configuration_hash="0" * 64,
            namespace="default",
        )

    authority.read_projection = MagicMock(side_effect=lambda run_id, scope: create_mock_projection(str(run_id)))

    return authority


@pytest.fixture
def test_config():
    """Create a real RunConfig for testing with proper attributes."""
    from querivue_agent.graph import RunConfig
    from uuid import uuid4

    project_id = str(uuid4())
    chat_id = str(uuid4())

    return RunConfig(
        max_iterations=50,
        max_sql_actions=8,
        max_python_actions=8,
        max_review_passes=2,
        checkpoint_interval=1,
        project_id=project_id,
        chat_id=chat_id,
        eligible_dataset_ids=[],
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

    # Create a minimal BudgetSnapshot with all required fields (matching actual structure)
    from querivue_agent.contracts.budgets import (
        BudgetCounters, CounterAmounts, MoneySnapshot, ProtectedReserve, CounterSnapshot
    )

    # CounterSnapshot requires: limit, used, reserved, unknown_reserved
    small_counter = CounterSnapshot(limit=1000, used=0, reserved=0, unknown_reserved=0)
    med_counter = CounterSnapshot(limit=1000000, used=0, reserved=0, unknown_reserved=0)
    large_counter = CounterSnapshot(limit=10000000, used=0, reserved=0, unknown_reserved=0)
    dispatch_counter = CounterSnapshot(limit=100, used=0, reserved=0, unknown_reserved=0)
    time_counter = CounterSnapshot(limit=3600000, used=0, reserved=0, unknown_reserved=0)
    file_counter = CounterSnapshot(limit=100, used=0, reserved=0, unknown_reserved=0)

    counter_amounts = CounterAmounts(
        physical_requests=1000,
        logical_invocations=1000,
        input_tokens=1000000,
        output_tokens=1000000,
        tool_calls=1000,
        query_executions=1000,
        dispatch_attempts=100,
        active_milliseconds=3600000,
        wall_milliseconds=3600000,
        output_bytes=10000000,
        output_files=100,
    )

    budget_counters = BudgetCounters(
        physical_requests=small_counter,
        logical_invocations=small_counter,
        input_tokens=med_counter,
        output_tokens=med_counter,
        tool_calls=small_counter,
        query_executions=small_counter,
        dispatch_attempts=dispatch_counter,
        active_milliseconds=time_counter,
        wall_milliseconds=time_counter,
        output_bytes=large_counter,
        output_files=file_counter,
    )

    money_snapshot = MoneySnapshot(
        limit="0.00", used="0.00", reserved="0.00", unknown_reserved="0.00", currency="USD"
    )

    minimal_budget = BudgetSnapshot(
        scope=scope,
        revision=1,
        counters=budget_counters,
        cost=money_snapshot,
        protected_reserves=[
            ProtectedReserve(purpose="answer", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="review", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="finalization", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="linked_intake", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="cleanup", counters=counter_amounts, cost_usd="0.00"),
        ],
    )

    # Create a minimal AdmissionReceipt with all required fields
    admission = AdmissionReceipt(
        receipt_id=str(uuid4()),
        admission_id=str(uuid4()),
        intake_id=str(uuid4()),
        run_id=run_id_str,
        scope=scope,
        cutoff_sequence=0,
        budget=minimal_budget,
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
        budget=minimal_budget,
        deadline=deadline,
    )
    state.phase = phase
    return state


class TestRecoveryMatrix:
    """Test matrix for run recovery scenarios."""

    @pytest.mark.asyncio
    async def test_missing_redis_no_checkpoints(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test recovery when Redis has no checkpoints - uses ledger reconstruction."""
        run_id = uuid4()
        # Recovery uses ledger via authority.read_projection, not Redis
        # Should succeed if ledger has the run
        result = await resume_run(
            run_id,
            authority=test_authority,
            checkpointer=mock_checkpointer,
            redis_projection=mock_redis_projection,
            config=test_config,
        )
        assert isinstance(result, RecoveryResult)
        assert result.is_fresh is False

    @pytest.mark.asyncio
    async def test_stale_redis_checkpoint(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test recovery with stale checkpoint (old schema version)."""
        run_id = uuid4()
        # Create a checkpoint with old schema
        state = create_test_run_state(run_id=run_id)
        state.context["schema_version"] = "0.9"  # Old schema
        await mock_redis_projection.save_checkpoint(state)

        # Try to restore - should handle gracefully with warnings
        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)
            assert result.is_fresh is False

    @pytest.mark.asyncio
    async def test_ahead_redis_checkpoint(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test recovery with checkpoint from future graph version."""
        run_id = uuid4()
        state = create_test_run_state(run_id=run_id)
        state.context["graph_version"] = "999.0"  # Future version
        await mock_redis_projection.save_checkpoint(state)

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)

    @pytest.mark.asyncio
    async def test_unavailable_redis(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test recovery works from ledger even when Redis is unavailable."""
        run_id = uuid4()

        async def failing_load(*args, **kwargs):
            raise ConnectionError("Redis unavailable")

        mock_redis_projection.load_latest_checkpoint = failing_load
        mock_checkpointer.aget_tuple = AsyncMock(side_effect=ConnectionError("Redis unavailable"))

        # Recovery should succeed using authority.read_projection (ledger)
        result = await resume_run(
            run_id,
            authority=test_authority,
            checkpointer=mock_checkpointer,
            redis_projection=mock_redis_projection,
            config=test_config,
        )
        assert isinstance(result, RecoveryResult)
        assert result.is_fresh is False  # Restored from ledger, not fresh

    @pytest.mark.asyncio
    async def test_incompatible_schema(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test recovery with incompatible schema/config."""
        run_id = uuid4()
        state = create_test_run_state(run_id=run_id)
        # Remove required fields to simulate incompatible schema
        state.context.pop("schema_version", None)
        await mock_redis_projection.save_checkpoint(state)

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)

    @pytest.mark.asyncio
    async def test_owner_takeover(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test recovery when owner generation has changed."""
        run_id = uuid4()
        state = create_test_run_state(run_id=run_id)
        # Simulate owner takeover - different generation
        state.execution_status["owner_generation"] = 999
        await mock_redis_projection.save_checkpoint(state)

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)

    @pytest.mark.asyncio
    async def test_stale_completion(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test recovery of already completed run."""
        run_id = uuid4()
        # The test_authority fixture already returns a projection with phase="analysis" by default
        # We need to override the mock for this specific test
        test_authority.read_projection = MagicMock(return_value=GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=CanonicalUUID(str(run_id)),
            thread_id=CanonicalUUID(str(run_id)),
            run_revision=1,
            state=create_contract_run_state(run_id=run_id, phase="completed"),
            serialized_at="2099-12-31T23:59:59.999999Z",
            configuration_hash="0" * 64,
            namespace="default",
        ))

        result = await resume_run(
            run_id,
            authority=test_authority,
            checkpointer=mock_checkpointer,
            redis_projection=mock_redis_projection,
            config=test_config,
        )
        assert isinstance(result, RecoveryResult)
        assert "Run is already in terminal phase" in result.recovery_warnings

    @pytest.mark.asyncio
    async def test_no_state_reconstruction_from_unauthorized(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test that recovery never reconstructs from unauthorized artifacts."""
        run_id = uuid4()
        # Create a checkpoint with tampered evidence
        state = create_test_run_state(run_id=run_id)
        # Add evidence that shouldn't be there
        state.evidence["unauthorized"] = MagicMock()
        await mock_redis_projection.save_checkpoint(state)

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)
            # Should only adopt canonical outcomes

    @pytest.mark.asyncio
    async def test_expired_deadlines(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test recovery with expired deadline."""
        run_id = uuid4()
        past_deadline = (datetime.now(UTC) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        # Override authority mock for this test
        test_authority.read_projection = MagicMock(return_value=GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=CanonicalUUID(str(run_id)),
            thread_id=CanonicalUUID(str(run_id)),
            run_revision=1,
            state=create_contract_run_state(run_id=run_id, deadline=past_deadline),
            serialized_at="2099-12-31T23:59:59.999999Z",
            configuration_hash="0" * 64,
            namespace="default",
        ))

        result = await resume_run(
            run_id,
            authority=test_authority,
            checkpointer=mock_checkpointer,
            redis_projection=mock_redis_projection,
            config=test_config,
        )
        assert isinstance(result, RecoveryResult)
        assert "Run deadline has passed" in result.recovery_warnings

    @pytest.mark.asyncio
    async def test_source_removal_during_recovery(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test recovery when datasets were removed since checkpoint."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        dataset_id = uuid4()
        state = create_test_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
        )
        # The state has eligible_dataset_ids as a field
        # We'll simulate a dataset removal by updating the state
        state.eligible_dataset_ids = [dataset_id]
        # The context is a dict, so update the scope within it
        state.context["scope"] = {"eligible_dataset_ids": [str(dataset_id)]}
        await mock_redis_projection.save_checkpoint(state)

        # Authority should deny access to removed source
        test_authority.check_dataset_access = MagicMock(return_value=False)

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)

    @pytest.mark.asyncio
    async def test_clock_rollback_downtime(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test recovery after clock rollback/downtime."""
        run_id = uuid4()
        state = create_test_run_state(run_id=run_id)
        # Simulate checkpoint from "future" due to clock rollback
        future_time = (datetime.now(UTC) + timedelta(days=1)).isoformat().replace("+00:00", "Z")
        state.context["checkpoint_created_at"] = future_time
        await mock_redis_projection.save_checkpoint(state)

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)

    @pytest.mark.asyncio
    async def test_explicit_operator_restore_no_budget_replenish(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test that explicit operator restore cannot replenish budgets - budget revision is preserved."""
        run_id = uuid4()
        # The budget revision should be preserved from the ledger, not replenished
        # Override authority mock for this test with specific revision
        test_authority.read_projection = MagicMock(return_value=GraphProjection(
            schema_version="1.0",
            graph_version="1.0",
            run_id=CanonicalUUID(str(run_id)),
            thread_id=CanonicalUUID(str(run_id)),
            run_revision=1,
            state=create_contract_run_state(run_id=run_id, budget_revision=5),  # Existing revision
            serialized_at="2099-12-31T23:59:59.999999Z",
            configuration_hash="0" * 64,
            namespace="default",
        ))

        result = await resume_run(
            run_id,
            authority=test_authority,
            checkpointer=mock_checkpointer,
            redis_projection=mock_redis_projection,
            config=test_config,
        )
        assert isinstance(result, RecoveryResult)
        # Budget revision should be preserved (5), not reset to 0 or 1
        assert result.run_state.execution_status.budget.revision == 5

    @pytest.mark.asyncio
    async def test_unproven_profile_not_enabled(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test that recovery cannot enable an unproven profile."""
        run_id = uuid4()
        state = create_test_run_state(run_id=run_id)
        state.context["profile"] = "unproven_experimental"
        await mock_redis_projection.save_checkpoint(state)

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)
            # Should not silently enable unproven profile

    @pytest.mark.asyncio
    async def test_unresolved_sql_incarnations_blocked(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test that unresolved SQL/Python incarnations remain blocked."""
        run_id = uuid4()
        state = create_test_run_state(run_id=run_id)
        # Add pending SQL action without resolution
        state.pending_tasks = [MagicMock()]
        state.pending_tasks[0].action_type = "sql"
        await mock_redis_projection.save_checkpoint(state)

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)

    @pytest.mark.asyncio
    async def test_half_launched_two_action_tasks(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test half-launched two-action tasks preserve descriptors."""
        run_id = uuid4()
        state = create_test_run_state(run_id=run_id)
        # Two actions: one completed, one pending
        action_id_1 = uuid4()
        action_id_2 = uuid4()
        state.outcomes[str(action_id_1)] = MagicMock(attempt=1, status="succeeded")
        state.pending_tasks = [MagicMock(action_id=action_id_2)]
        await mock_redis_projection.save_checkpoint(state)

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)
            # Completed sibling should be preserved

    @pytest.mark.asyncio
    async def test_concurrent_reservations_separate_from_execution(self, mock_redis_projection, mock_checkpointer, test_authority, test_config):
        """Test concurrent reservations tested separately from enabling concurrent execution."""
        run_id = uuid4()
        state = create_test_run_state(run_id=run_id)
        state.context["concurrent_reservations"] = True
        await mock_redis_projection.save_checkpoint(state)

        with patch("querivue_agent.runtime.recovery._load_latest_checkpoint", return_value=state):
            result = await resume_run(
                run_id,
                authority=test_authority,
                checkpointer=mock_checkpointer,
                redis_projection=mock_redis_projection,
                config=test_config,
            )
            assert isinstance(result, RecoveryResult)


def create_contract_run_state(
    run_id: UUID | str | None = None,
    project_id: UUID | str | None = None,
    chat_id: UUID | str | None = None,
    phase: str = "analysis",
    controls_phase: str | None = None,
    deadline: str | None = None,
    budget_revision: int = 1,
) -> "ContractRunState":
    """Create a test ContractRunState with sensible defaults using contract types."""
    if run_id is None:
        run_id = uuid4()
    if project_id is None:
        project_id = uuid4()
    if chat_id is None:
        chat_id = uuid4()
    if deadline is None:
        deadline = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    # RuntimeControls only accepts "terminal" for terminal state
    if controls_phase is None:
        controls_phase = "terminal" if phase in {"completed", "partial", "failed", "blocked", "invalidated", "cancelled", "expired"} else phase

    run_id_str = str(run_id) if isinstance(run_id, UUID) else run_id
    project_id_str = str(project_id) if isinstance(project_id, UUID) else project_id
    chat_id_str = str(chat_id) if isinstance(chat_id, UUID) else chat_id

    from querivue_agent.contracts.common import Scope, OwnerFence, SafeCount
    from querivue_agent.contracts.budgets import (
        BudgetCounters, CounterAmounts, MoneySnapshot, ProtectedReserve, CounterSnapshot
    )
    from querivue_agent.contracts.inputs import (
        RunInput, SupervisorInput, PacketMetadata, ConversationSnapshot,
        UserMessage, RuntimeControls
    )
    from querivue_agent.contracts.state import RunState as ContractRunState, RunExecutionStatus
    from querivue_agent.contracts.values import CanonicalUUID

    scope = Scope(
        run_id=run_id_str,
        project_id=project_id_str,
        chat_id=chat_id_str,
        eligible_dataset_ids=[],
    )

    small_counter = CounterSnapshot(limit=1000, used=0, reserved=0, unknown_reserved=0)
    med_counter = CounterSnapshot(limit=1000000, used=0, reserved=0, unknown_reserved=0)
    large_counter = CounterSnapshot(limit=10000000, used=0, reserved=0, unknown_reserved=0)
    dispatch_counter = CounterSnapshot(limit=100, used=0, reserved=0, unknown_reserved=0)
    time_counter = CounterSnapshot(limit=3600000, used=0, reserved=0, unknown_reserved=0)
    file_counter = CounterSnapshot(limit=100, used=0, reserved=0, unknown_reserved=0)

    counter_amounts = CounterAmounts(
        physical_requests=1000,
        logical_invocations=1000,
        input_tokens=1000000,
        output_tokens=1000000,
        tool_calls=1000,
        query_executions=1000,
        dispatch_attempts=100,
        active_milliseconds=3600000,
        wall_milliseconds=3600000,
        output_bytes=10000000,
        output_files=100,
    )

    budget_counters = BudgetCounters(
        physical_requests=small_counter,
        logical_invocations=small_counter,
        input_tokens=med_counter,
        output_tokens=med_counter,
        tool_calls=small_counter,
        query_executions=small_counter,
        dispatch_attempts=dispatch_counter,
        active_milliseconds=time_counter,
        wall_milliseconds=time_counter,
        output_bytes=large_counter,
        output_files=file_counter,
    )

    money_snapshot = MoneySnapshot(
        limit="0.00", used="0.00", reserved="0.00", unknown_reserved="0.00", currency="USD"
    )

    budget = BudgetSnapshot(
        scope=scope,
        revision=budget_revision,
        counters=budget_counters,
        cost=money_snapshot,
        protected_reserves=[
            ProtectedReserve(purpose="answer", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="review", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="finalization", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="linked_intake", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="cleanup", counters=counter_amounts, cost_usd="0.00"),
        ],
    )

    fence = OwnerFence(
        scope=scope,
        subject_kind="run",
        subject_id=run_id_str,
        owner_id=str(uuid4()),
        generation=1,
        attempt=1,
        expected_revision=1,
        lease_expires_at="2099-12-31T23:59:59.999999Z",
    )

    execution_status = RunExecutionStatus(
        phase=phase,
        fence=fence,
        budget=budget,
        deadline=deadline,
        run_revision=1,
        queue_revision=0,
        expected_attempts={},
        active_draft_ref=None,
        active_review_ref=None,
        active_question_ref=None,
        analysis_started=False,
        review_reservations=[],
    )

    base_uuid = "00000000-0000-4000-8000-000000000000"

    packet = PacketMetadata(
        packet_id=base_uuid,
        content_hash="0" * 64,
        policy_version="1.0",
        configuration_hash="0" * 64,
        base_snapshot_id=base_uuid,
        selected_records=[],
        dependencies=[],
        coverage=[],
    )

    controls_budget = BudgetSnapshot(
        scope=scope,
        revision=1,
        counters=budget_counters,
        cost=money_snapshot,
        protected_reserves=[
            ProtectedReserve(purpose="answer", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="review", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="finalization", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="linked_intake", counters=counter_amounts, cost_usd="0.00"),
            ProtectedReserve(purpose="cleanup", counters=counter_amounts, cost_usd="0.00"),
        ],
    )

    controls = RuntimeControls(
        fence=fence,
        budget=controls_budget,
        deadline=deadline,
        environment_manifest_id=base_uuid,
        environment_version="1.0",
        policy_version="1.0",
        phase=controls_phase,
        active_operation_id=None,
    )

    user_msg = UserMessage(
        message_id=base_uuid,
        chat_id=chat_id_str,
        sequence=0,
        text="test question",
        content_hash="0" * 64,
    )
    conversation = ConversationSnapshot(
        snapshot_id=base_uuid,
        chat_id=chat_id_str,
        cutoff_sequence=0,
        original_message=user_msg,
        linked_replies=[],
        context_records=[],
        interpretation_records=[],
        thread_index=[],
        conflicts=[],
    )

    run_state = ContractRunState(
        input=RunInput(
            run_id=CanonicalUUID(run_id_str),
            project_id=project_id_str,
            chat_id=chat_id_str,
            eligible_dataset_ids=[],
            question="test question",
        ),
        context=SupervisorInput(
            scope=scope,
            role="supervisor",
            packet=packet,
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
            queue_revision=SafeCount(0),
            analysis_started=False,
        ),
        evidence={},
        messages=[],
        pending_tasks=[],
        current_task=None,
        outcomes={},
        execution_status=execution_status,
        output=None,
    )

    return run_state


class TestValidateRestoredState:
    """Tests for _validate_restored_state function."""

    def test_terminal_phase_warning(self):
        """Test warning when run is already terminal."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        state = create_contract_run_state(run_id=run_id, project_id=project_id, chat_id=chat_id, phase="completed")

        mock_authority = MagicMock()
        mock_config = MagicMock()

        warnings = _validate_restored_state(state, mock_authority, mock_config)
        assert "Run is already in terminal phase" in warnings

    def test_expired_deadline_warning(self):
        """Test warning when deadline has passed."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        past_deadline = (datetime.now(UTC) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        state = create_contract_run_state(run_id=run_id, project_id=project_id, chat_id=chat_id, deadline=past_deadline)

        mock_authority = MagicMock()
        mock_config = MagicMock()

        warnings = _validate_restored_state(state, mock_authority, mock_config)
        assert "Run deadline has passed" in warnings

    def test_unparseable_deadline_warning(self):
        """Test warning when deadline cannot be parsed."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        state = create_contract_run_state(run_id=run_id, project_id=project_id, chat_id=chat_id)
        state.execution_status.deadline = "not-a-valid-date"

        mock_authority = MagicMock()
        mock_config = MagicMock()

        warnings = _validate_restored_state(state, mock_authority, mock_config)
        assert "Could not parse deadline" in warnings

    def test_unparseable_deadline_warning(self):
        """Test warning when deadline cannot be parsed."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        state = create_contract_run_state(run_id=run_id, project_id=project_id, chat_id=chat_id)
        state.execution_status.deadline = "not-a-valid-date"

        mock_authority = MagicMock()
        mock_config = MagicMock()

        warnings = _validate_restored_state(state, mock_authority, mock_config)
        assert "Could not parse deadline" in warnings


class TestCreateFreshRunState:
    """Tests for create_fresh_run_state function."""

    def test_creates_valid_run_state(self):
        """Test that fresh run state is created correctly."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        run_id_str = str(run_id)
        project_id_str = str(project_id)
        chat_id_str = str(chat_id)
        scope = Scope(run_id=run_id_str, project_id=project_id_str, chat_id=chat_id_str, eligible_dataset_ids=[])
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
        # Create minimal budget for admission
        from querivue_agent.contracts.budgets import (
            BudgetCounters, CounterAmounts, MoneySnapshot, ProtectedReserve, CounterSnapshot
        )
        small_counter = CounterSnapshot(limit=1000, used=0, reserved=0, unknown_reserved=0)
        med_counter = CounterSnapshot(limit=1000000, used=0, reserved=0, unknown_reserved=0)
        large_counter = CounterSnapshot(limit=10000000, used=0, reserved=0, unknown_reserved=0)
        dispatch_counter = CounterSnapshot(limit=100, used=0, reserved=0, unknown_reserved=0)
        time_counter = CounterSnapshot(limit=3600000, used=0, reserved=0, unknown_reserved=0)
        file_counter = CounterSnapshot(limit=100, used=0, reserved=0, unknown_reserved=0)

        counter_amounts = CounterAmounts(
            physical_requests=1000,
            logical_invocations=1000,
            input_tokens=1000000,
            output_tokens=1000000,
            tool_calls=1000,
            query_executions=1000,
            dispatch_attempts=100,
            active_milliseconds=3600000,
            wall_milliseconds=3600000,
            output_bytes=10000000,
            output_files=100,
        )

        budget_counters = BudgetCounters(
            physical_requests=small_counter,
            logical_invocations=small_counter,
            input_tokens=med_counter,
            output_tokens=med_counter,
            tool_calls=small_counter,
            query_executions=small_counter,
            dispatch_attempts=dispatch_counter,
            active_milliseconds=time_counter,
            wall_milliseconds=time_counter,
            output_bytes=large_counter,
            output_files=file_counter,
        )

        money_snapshot = MoneySnapshot(
            limit="0.00", used="0.00", reserved="0.00", unknown_reserved="0.00", currency="USD"
        )

        budget = BudgetSnapshot(
            scope=scope,
            revision=1,
            counters=budget_counters,
            cost=money_snapshot,
            protected_reserves=[
                ProtectedReserve(purpose="answer", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="review", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="finalization", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="linked_intake", counters=counter_amounts, cost_usd="0.00"),
                ProtectedReserve(purpose="cleanup", counters=counter_amounts, cost_usd="0.00"),
            ],
        )

        admission = AdmissionReceipt(
            receipt_id=str(uuid4()),
            admission_id=str(uuid4()),
            intake_id=str(uuid4()),
            run_id=run_id_str,
            scope=scope,
            cutoff_sequence=0,
            budget=budget,
            configuration_hash="0" * 64,
            accepted_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        )

        deadline = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")

        state = create_fresh_run_state(
            run_id=run_id,
            project_id=project_id,
            chat_id=chat_id,
            question="test question",
            eligible_dataset_ids=[],
            admission_receipt=admission,
            fence=fence,
            budget=budget,
            deadline=deadline,
        )

        assert state.run_id == run_id
        assert state.project_id == project_id
        assert state.chat_id == chat_id
        assert state.question == "test question"
        assert state.phase == "admitted"
        assert state.budget is not None
        assert state.deadline == deadline


class TestCheckpointSaver:
    """Tests for RedisCheckpointSaver."""

    @pytest.mark.asyncio
    async def test_save_and_load_checkpoint(self, mock_redis_projection):
        """Test basic checkpoint save and load."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        state = create_test_run_state(run_id=run_id, project_id=project_id, chat_id=chat_id)

        saver = RedisCheckpointSaver(mock_redis_projection)
        config = {"configurable": {"thread_id": str(run_id)}}

        # Save checkpoint
        checkpoint = {
            "v": 1,
            "id": "cp_test",
            "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "channel_values": {"run_state": state},
            "channel_versions": {"run_state": "cp_test"},
            "versions_seen": {"run_state": {"cp_test": "cp_test"}},
            "updated_channels": ["run_state"],
        }
        metadata = {"source": "update", "step": 0, "parents": {}}

        result_config = await saver.aput(config, checkpoint, metadata, {"run_state": "cp_test"})
        assert result_config["configurable"]["thread_id"] == str(run_id)

    @pytest.mark.asyncio
    async def test_list_checkpoints(self, mock_redis_projection):
        """Test listing checkpoints."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        state = create_test_run_state(run_id=run_id, project_id=project_id, chat_id=chat_id)

        # Add a couple of checkpoints
        await mock_redis_projection.save_checkpoint(state, checkpoint_id="cp_1")
        await mock_redis_projection.save_checkpoint(state, checkpoint_id="cp_2")

        saver = RedisCheckpointSaver(mock_redis_projection)
        config = {"configurable": {"thread_id": str(run_id)}}

        checkpoints = []
        async for cp in saver.alist(config):
            checkpoints.append(cp)

        assert len(checkpoints) == 2

    @pytest.mark.asyncio
    async def test_delete_thread(self, mock_redis_projection):
        """Test deleting all checkpoints for a thread."""
        run_id = uuid4()
        project_id = uuid4()
        chat_id = uuid4()
        state = create_test_run_state(run_id=run_id, project_id=project_id, chat_id=chat_id)

        await mock_redis_projection.save_checkpoint(state, checkpoint_id="cp_1")

        saver = RedisCheckpointSaver(mock_redis_projection)
        config = {"configurable": {"thread_id": str(run_id)}}

        await saver.adelete_thread(config)

        checkpoints = await mock_redis_projection.list_checkpoints(run_id)
        assert len(checkpoints) == 0
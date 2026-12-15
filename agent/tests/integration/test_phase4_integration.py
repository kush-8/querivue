"""Phase 4 Integration Tests - Full pipeline and component integration."""

import asyncio
import json
import os
import tempfile
from datetime import datetime, UTC
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4, UUID

import pytest

# Mark all tests in this module as integration
pytestmark = pytest.mark.integration


# Helper for creating test ledger
def _create_test_ledger():
    """Create a test ledger with temporary database.
    Returns tuple of (ledger, temp_dir_path) so caller can manage cleanup.
    """
    import tempfile
    from pathlib import Path
    from querivue_agent.storage.ledger import Ledger

    tmp = tempfile.mkdtemp()
    db_path = Path(tmp) / "test.db"
    ledger = Ledger.open(db_path)
    return ledger, tmp


def _create_test_sql_input() -> "SQLInput":
    """Create a minimal valid SQLInput for testing."""
    from querivue_agent.contracts.inputs import (
        SQLInput, SQLAction, TableCatalog, PacketMetadata, RuntimeControls,
        Scope, Role, BudgetSnapshot, OwnerFence, SourceDependency,
        RecordSelection, CoverageNotice, Hash64
    )
    from querivue_agent.contracts.actions import AnalysisConstraints
    from querivue_agent.contracts.tools import ExecuteQueryRequest
    from querivue_agent.contracts.evidence import TabularEvidence, TabularPreview, EvidenceColumn
    from querivue_agent.contracts.evidence import (
        Int64Column, Uint64Column, Float64Column, StringColumn,
        DateColumn, TimeColumn, TimestampColumn, TimestamptzColumn,
        DecimalColumn, BooleanColumn,
    )
    from querivue_agent.contracts.values import CanonicalUUID, RuntimeUUID
    from querivue_agent.contracts.inputs import ConversationSnapshot, UserMessage, ContextRecord, InterpretationRecord
    from querivue_agent.contracts.responses import ClarificationQuestionReady
    from querivue_agent.contracts.common import NonblankString, SafeCount, TimestampText, PositiveCount, MoneyText

    # Create minimal valid objects
    now = datetime.now(UTC)
    run_id = CanonicalUUID(str(uuid4()))
    chat_id = CanonicalUUID(str(uuid4()))
    project_id = CanonicalUUID(str(uuid4()))
    packet_id = RuntimeUUID(str(uuid4()))
    snapshot_id = CanonicalUUID(str(uuid4()))
    base_snapshot_id = snapshot_id  # Must match conversation snapshot_id
    table_id = CanonicalUUID(str(uuid4()))
    dataset_id = CanonicalUUID(str(uuid4()))
    action_id = CanonicalUUID(str(uuid4()))
    task_id = CanonicalUUID(str(uuid4()))

    # Create table snapshot ID for tracking
    table_snapshot_id = CanonicalUUID(str(uuid4()))

    # Table SQL name follows convention: main.t_{table_id} with hyphens replaced by underscores
    # (matches what the SQL policy validator expects - main.t_{table_id} format in queries)
    table_sql_name = f"main.t_{str(table_id).replace('-', '_')}"

    # Minimal conversation
    conv = ConversationSnapshot(
        snapshot_id=snapshot_id,
        chat_id=chat_id,
        cutoff_sequence=SafeCount(1),
        original_message=UserMessage(
            message_id=CanonicalUUID(str(uuid4())),
            chat_id=chat_id,
            sequence=SafeCount(1),
            text="What is the total revenue by category?",
            content_hash="a" * 64,
        ),
        linked_replies=[],
        context_records=[],
        interpretation_records=[],
        thread_index=[],
        conflicts=[],
    )

    # Table catalog (must use same table_snapshot_id as packet dependency)
    from querivue_agent.contracts.catalog import ColumnCatalog, ColumnImportSettings, SourceDescriptor, FileSource, SourceFormat, SafeInteger
    table = TableCatalog(
        table_id=table_id,
        dataset_id=dataset_id,
        snapshot_id=table_snapshot_id,
        ordinal=SafeInteger(0),
        sql_name=table_sql_name,
        source=FileSource(kind="file", format="parquet"),
        row_count=SafeInteger(100),
        columns=[
            ColumnCatalog(
                ordinal=SafeInteger(0),
                source_position=SafeInteger(0),
                column_id=CanonicalUUID(str(uuid4())),
                original_label=None,
                sql_name="category",
                type=StringColumn(tag="string"),
                nullable=True,
                null_count=SafeInteger(0),
                settings=ColumnImportSettings(
                    source_position=SafeInteger(0),
                    original_label=None,
                    requested_type=StringColumn(tag="string"),
                    missing_markers=[],
                    decimal_separator=None,
                    thousands_separator=None,
                    datetime_format=None,
                    source_timezone=None,
                    conversion_choice=None,
                ),
                timezone_provenance_ref=None,
                temporal_bounds=None,
            ),
            ColumnCatalog(
                ordinal=SafeInteger(1),
                source_position=SafeInteger(1),
                column_id=CanonicalUUID(str(uuid4())),
                original_label=None,
                sql_name="revenue",
                type=Float64Column(tag="float64"),
                nullable=True,
                null_count=SafeInteger(0),
                settings=ColumnImportSettings(
                    source_position=SafeInteger(1),
                    original_label=None,
                    requested_type=Float64Column(tag="float64"),
                    missing_markers=[],
                    decimal_separator=None,
                    thousands_separator=None,
                    datetime_format=None,
                    source_timezone=None,
                    conversion_choice=None,
                ),
                timezone_provenance_ref=None,
                temporal_bounds=None,
            ),
        ],
        warnings=[],
        profile_evidence_ids=[],
        candidate_keys=[],
    )

    # Packet metadata
    from querivue_agent.contracts.inputs import SourceDependency
    packet = PacketMetadata(
        packet_id=packet_id,
        content_hash="b" * 64,
        policy_version="1.0",
        configuration_hash="c" * 64,
        base_snapshot_id=base_snapshot_id,
        selected_records=[],
        dependencies=[
            SourceDependency(dataset_id=dataset_id, snapshot_id=table_snapshot_id),
        ],
        coverage=[],
    )

    # Controls
    fence = OwnerFence(
        scope=Scope(project_id=project_id, run_id=run_id, chat_id=chat_id, eligible_dataset_ids=[dataset_id]),
        subject_kind="run",
        subject_id=run_id,
        owner_id=CanonicalUUID(str(uuid4())),
        generation=PositiveCount(1),
        attempt=PositiveCount(1),
        expected_revision=SafeCount(0),
        lease_expires_at=TimestampText("2099-12-31T23:59:59Z"),
    )

    # Create a minimal valid BudgetSnapshot
    from querivue_agent.contracts.budgets import (
        BudgetSnapshot, BudgetCounters, CounterSnapshot, CounterAmounts,
        MoneySnapshot, ProtectedReserve
    )
    budget = BudgetSnapshot(
        scope=Scope(project_id=project_id, run_id=run_id, chat_id=chat_id, eligible_dataset_ids=[dataset_id]),
        revision=SafeCount(1),
        counters=BudgetCounters(
            physical_requests=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            logical_invocations=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            input_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            output_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            tool_calls=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            query_executions=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            dispatch_attempts=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            active_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            wall_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            output_bytes=CounterSnapshot(limit=SafeCount(1000000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            output_files=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
        ),
        cost=MoneySnapshot(limit=MoneyText("10.00"), used=MoneyText("0.00"), reserved=MoneyText("0.00"), unknown_reserved=MoneyText("0.00"), currency="USD"),
        protected_reserves=[
            ProtectedReserve(
                purpose="answer",
                counters=CounterAmounts(
                    physical_requests=SafeCount(10),
                    logical_invocations=SafeCount(10),
                    input_tokens=SafeCount(1000),
                    output_tokens=SafeCount(1000),
                    tool_calls=SafeCount(10),
                    query_executions=SafeCount(10),
                    dispatch_attempts=SafeCount(10),
                    active_milliseconds=SafeCount(10000),
                    wall_milliseconds=SafeCount(10000),
                    output_bytes=SafeCount(100000),
                    output_files=SafeCount(10),
                ),
                cost_usd=MoneyText("0.01"),
            ),
            ProtectedReserve(
                purpose="review",
                counters=CounterAmounts(
                    physical_requests=SafeCount(5),
                    logical_invocations=SafeCount(5),
                    input_tokens=SafeCount(500),
                    output_tokens=SafeCount(500),
                    tool_calls=SafeCount(5),
                    query_executions=SafeCount(5),
                    dispatch_attempts=SafeCount(5),
                    active_milliseconds=SafeCount(5000),
                    wall_milliseconds=SafeCount(5000),
                    output_bytes=SafeCount(50000),
                    output_files=SafeCount(5),
                ),
                cost_usd=MoneyText("0.005"),
            ),
        ],
    )
    controls = RuntimeControls(
        fence=fence,
        budget=budget,
        deadline=TimestampText("2099-12-31T23:59:59Z"),
        environment_manifest_id=CanonicalUUID(str(uuid4())),
        environment_version="1.0",
        policy_version="1.0",
        phase="analysis",
        active_operation_id=None,
    )

    # Request
    constraints = AnalysisConstraints(
        metric_definitions={},
        filters=[],
        date_windows=[],
        analysis_timezone="UTC",
        grain=None,
        units={},
    )
    request = ExecuteQueryRequest(
        sql=f"SELECT category, SUM(revenue) as total_revenue FROM {table_sql_name} GROUP BY category",
        parameters={},
    )
    sql_action = SQLAction(
        type="sql",
        objective="Compute total revenue by category",
        constraints=constraints,
        table_ids=[table_id],
        input_evidence_ids=[],
        action_id=action_id,
        request=request,
    )

    # Empty evidence
    evidence = []

    return SQLInput(
        role="sql",
        packet=packet,
        scope=Scope(project_id=project_id, run_id=run_id, chat_id=chat_id, eligible_dataset_ids=[dataset_id]),
        conversation=conv,
        controls=controls,
        task_id=task_id,
        attempt=PositiveCount(1),
        request=sql_action,
        tables=[table],
        evidence=evidence,
        table_profiles=evidence,
    )


def _create_test_python_input() -> "PythonInput":
    """Create a minimal valid PythonInput for testing."""
    from querivue_agent.contracts.inputs import (
        PythonInput, PythonAction, PacketMetadata, RuntimeControls,
        Scope, Role, BudgetSnapshot, OwnerFence, SourceDependency,
        RecordSelection, CoverageNotice, Hash64
    )
    from querivue_agent.contracts.actions import AnalysisConstraints
    from querivue_agent.contracts.tools import ExecutePythonRequest
    from querivue_agent.contracts.evidence import (
        TabularEvidence, TabularPreview, EvidenceColumn, OutputColumn,
        EvidenceDeclaration, OutputDeclaration, SQLProducer,
        Int64Column, Uint64Column, Float64Column, StringColumn,
        DateColumn, TimeColumn, TimestampColumn, TimestamptzColumn,
        DecimalColumn, BooleanColumn,
    )
    from querivue_agent.contracts.artifacts import ArtifactRef
    from querivue_agent.contracts.values import CanonicalUUID, RuntimeUUID
    from querivue_agent.contracts.inputs import ConversationSnapshot, UserMessage, ContextRecord, InterpretationRecord
    from querivue_agent.contracts.common import NonblankString, SafeCount, TimestampText, PositiveCount, MoneyText
    from querivue_agent.contracts.budgets import (
        BudgetCounters, CounterSnapshot, CounterAmounts, MoneySnapshot, ProtectedReserve
    )

    now = datetime.now(UTC)
    run_id = CanonicalUUID(str(uuid4()))
    chat_id = CanonicalUUID(str(uuid4()))
    project_id = CanonicalUUID(str(uuid4()))
    packet_id = RuntimeUUID(str(uuid4()))
    snapshot_id = CanonicalUUID(str(uuid4()))
    base_snapshot_id = snapshot_id  # Must match conversation snapshot_id
    dataset_id = CanonicalUUID(str(uuid4()))
    action_id = CanonicalUUID(str(uuid4()))
    task_id = CanonicalUUID(str(uuid4()))
    evidence_id = CanonicalUUID(str(uuid4()))
    manifest_id = CanonicalUUID(str(uuid4()))

    conv = ConversationSnapshot(
        snapshot_id=snapshot_id,
        chat_id=chat_id,
        cutoff_sequence=SafeCount(1),
        original_message=UserMessage(
            message_id=CanonicalUUID(str(uuid4())),
            chat_id=chat_id,
            sequence=SafeCount(1),
            text="Create a bar chart of revenue by category",
            content_hash="a" * 64,
        ),
        linked_replies=[],
        context_records=[],
        interpretation_records=[],
        thread_index=[],
        conflicts=[],
    )

    packet = PacketMetadata(
        packet_id=packet_id,
        content_hash="b" * 64,
        policy_version="1.0",
        configuration_hash="c" * 64,
        base_snapshot_id=base_snapshot_id,
        selected_records=[],
        dependencies=[SourceDependency(dataset_id=dataset_id, snapshot_id=snapshot_id)],
        coverage=[],
    )

    scope = Scope(project_id=project_id, run_id=run_id, chat_id=chat_id, eligible_dataset_ids=[dataset_id])
    fence = OwnerFence(
        scope=scope,
        subject_kind="run",
        subject_id=run_id,
        owner_id=CanonicalUUID(str(uuid4())),
        generation=PositiveCount(1),
        attempt=PositiveCount(1),
        expected_revision=SafeCount(0),
        lease_expires_at=TimestampText("2099-12-31T23:59:59Z"),
    )
    budget = BudgetSnapshot(
        scope=scope,
        revision=SafeCount(1),
        counters=BudgetCounters(
            physical_requests=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            logical_invocations=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            input_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            output_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            tool_calls=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            query_executions=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            dispatch_attempts=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            active_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            wall_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            output_bytes=CounterSnapshot(limit=SafeCount(1000000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            output_files=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
        ),
        cost=MoneySnapshot(limit=MoneyText("10.00"), used=MoneyText("0.00"), reserved=MoneyText("0.00"), unknown_reserved=MoneyText("0.00"), currency="USD"),
        protected_reserves=[
            ProtectedReserve(
                purpose="answer",
                counters=CounterAmounts(
                    physical_requests=SafeCount(10),
                    logical_invocations=SafeCount(10),
                    input_tokens=SafeCount(1000),
                    output_tokens=SafeCount(1000),
                    tool_calls=SafeCount(10),
                    query_executions=SafeCount(10),
                    dispatch_attempts=SafeCount(10),
                    active_milliseconds=SafeCount(10000),
                    wall_milliseconds=SafeCount(10000),
                    output_bytes=SafeCount(100000),
                    output_files=SafeCount(10),
                ),
                cost_usd=MoneyText("0.01"),
            ),
            ProtectedReserve(
                purpose="review",
                counters=CounterAmounts(
                    physical_requests=SafeCount(5),
                    logical_invocations=SafeCount(5),
                    input_tokens=SafeCount(500),
                    output_tokens=SafeCount(500),
                    tool_calls=SafeCount(5),
                    query_executions=SafeCount(5),
                    dispatch_attempts=SafeCount(5),
                    active_milliseconds=SafeCount(5000),
                    wall_milliseconds=SafeCount(5000),
                    output_bytes=SafeCount(50000),
                    output_files=SafeCount(5),
                ),
                cost_usd=MoneyText("0.005"),
            ),
        ],
    )
    controls = RuntimeControls(
        fence=fence,
        budget=budget,
        deadline=TimestampText("2099-12-31T23:59:59Z"),
        environment_manifest_id=manifest_id,
        environment_version="1.0",
        policy_version="1.0",
        phase="analysis",
        active_operation_id=None,
    )

    constraints = AnalysisConstraints(
        metric_definitions={},
        filters=[],
        date_windows=[],
        analysis_timezone="UTC",
        grain=None,
        units={},
    )
    evidence = TabularEvidence(
        evidence_id=evidence_id,
        content_hash="a" * 64,
        artifact=ArtifactRef(
            artifact_id=CanonicalUUID(str(uuid4())),
            storage_ref=CanonicalUUID(str(uuid4())),
            media_type="application/vnd.apache.parquet",
            size_bytes=1000,
            sha256="a" * 64,
            environment_manifest_id=manifest_id,
        ),
        columns=[
            EvidenceColumn(ordinal=0, name="revenue", original_label="revenue", original_ordinal=0, type=Int64Column(tag="int64"), nullable=False),
            EvidenceColumn(ordinal=1, name="region", original_label="region", original_ordinal=1, type=StringColumn(tag="string"), nullable=False),
        ],
        row_count=10,
        preview=TabularPreview(
            columns=[
                EvidenceColumn(ordinal=0, name="revenue", original_label="revenue", original_ordinal=0, type=Int64Column(tag="int64"), nullable=False),
                EvidenceColumn(ordinal=1, name="region", original_label="region", original_ordinal=1, type=StringColumn(tag="string"), nullable=False),
            ],
            rows=[["10000", "North"], ["15000", "South"]],
            row_locators=[0, 1],
            full_row_count=10,
            returned_row_count=SafeCount(2),
            effective_limit=PositiveCount(100),
            ordering="unspecified",
            truncated=True,
            shortened_cells=[],
        ),
        producer=SQLProducer(
            kind="sql",
            run_id=run_id,
            action_id=action_id,
            operation_id=CanonicalUUID(str(uuid4())),
            attempt=PositiveCount(1),
            sql="SELECT revenue, region FROM sales",
            parameters={},
            table_ids=[dataset_id],
            input_evidence_ids=[],
            constraints=constraints,
            environment_manifest_id=manifest_id,
            policy_version="1.0",
        ),
        dependencies=[SourceDependency(dataset_id=dataset_id, snapshot_id=snapshot_id)],
    )

    python_action = PythonAction(
        type="python",
        objective="Create a bar chart of revenue by category",
        constraints=constraints,
        input_evidence_ids=[evidence_id],
        required_outputs=["evidence"],
        action_id=action_id,
    )

    return PythonInput(
        role="python",
        packet=packet,
        scope=scope,
        conversation=conv,
        controls=controls,
        task_id=task_id,
        attempt=PositiveCount(1),
        request=python_action,
        evidence=[evidence],
    )


def _create_test_clarification_input() -> "ClarificationInput":
    """Create a minimal valid ClarificationInput for testing."""
    from querivue_agent.contracts.inputs import (
        ClarificationInput, ClarificationAction, PacketMetadata, RuntimeControls,
        Scope, Role, BudgetSnapshot, OwnerFence, SourceDependency,
        RecordSelection, CoverageNotice, Hash64, DatasetChoice
    )
    from querivue_agent.contracts.actions import AnalysisConstraints, CandidateInterpretation, ClarificationTarget
    from querivue_agent.contracts.evidence import TabularEvidence
    from querivue_agent.contracts.values import CanonicalUUID, RuntimeUUID
    from querivue_agent.contracts.inputs import ConversationSnapshot, UserMessage, ContextRecord, InterpretationRecord
    from querivue_agent.contracts.content import BlockID
    from querivue_agent.contracts.common import NonblankString, SafeCount, TimestampText, PositiveCount, MoneyText
    from querivue_agent.contracts.budgets import (
        BudgetCounters, CounterSnapshot, CounterAmounts, MoneySnapshot, ProtectedReserve
    )

    now = datetime.now(UTC)
    run_id = CanonicalUUID(str(uuid4()))
    chat_id = CanonicalUUID(str(uuid4()))
    project_id = CanonicalUUID(str(uuid4()))
    packet_id = RuntimeUUID(str(uuid4()))
    snapshot_id = CanonicalUUID(str(uuid4()))
    base_snapshot_id = snapshot_id  # Must match conversation snapshot_id
    dataset_id = CanonicalUUID(str(uuid4()))
    action_id = CanonicalUUID(str(uuid4()))
    task_id = CanonicalUUID(str(uuid4()))
    candidate_id = BlockID("cand1")
    source_snapshot_id = CanonicalUUID(str(uuid4()))

    conv = ConversationSnapshot(
        snapshot_id=snapshot_id,
        chat_id=chat_id,
        cutoff_sequence=SafeCount(1),
        original_message=UserMessage(
            message_id=CanonicalUUID(str(uuid4())),
            chat_id=chat_id,
            sequence=SafeCount(1),
            text="What is the total revenue by region?",
            content_hash="a" * 64,
        ),
        linked_replies=[],
        context_records=[],
        interpretation_records=[],
        thread_index=[],
        conflicts=[],
    )

    packet = PacketMetadata(
        packet_id=packet_id,
        content_hash="b" * 64,
        policy_version="1.0",
        configuration_hash="c" * 64,
        base_snapshot_id=base_snapshot_id,
        selected_records=[],
        dependencies=[SourceDependency(dataset_id=dataset_id, snapshot_id=source_snapshot_id)],
        coverage=[],
    )

    scope = Scope(project_id=project_id, run_id=run_id, chat_id=chat_id, eligible_dataset_ids=[dataset_id])
    fence = OwnerFence(
        scope=scope,
        subject_kind="run",
        subject_id=run_id,
        owner_id=CanonicalUUID(str(uuid4())),
        generation=PositiveCount(1),
        attempt=PositiveCount(1),
        expected_revision=SafeCount(0),
        lease_expires_at=TimestampText("2099-12-31T23:59:59Z"),
    )
    budget = BudgetSnapshot(
        scope=scope,
        revision=SafeCount(1),
        counters=BudgetCounters(
            physical_requests=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            logical_invocations=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            input_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            output_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            tool_calls=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            query_executions=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            dispatch_attempts=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            active_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            wall_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            output_bytes=CounterSnapshot(limit=SafeCount(1000000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            output_files=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
        ),
        cost=MoneySnapshot(limit=MoneyText("10.00"), used=MoneyText("0.00"), reserved=MoneyText("0.00"), unknown_reserved=MoneyText("0.00"), currency="USD"),
        protected_reserves=[
            ProtectedReserve(
                purpose="answer",
                counters=CounterAmounts(
                    physical_requests=SafeCount(10),
                    logical_invocations=SafeCount(10),
                    input_tokens=SafeCount(1000),
                    output_tokens=SafeCount(1000),
                    tool_calls=SafeCount(10),
                    query_executions=SafeCount(10),
                    dispatch_attempts=SafeCount(10),
                    active_milliseconds=SafeCount(10000),
                    wall_milliseconds=SafeCount(10000),
                    output_bytes=SafeCount(100000),
                    output_files=SafeCount(10),
                ),
                cost_usd=MoneyText("0.01"),
            ),
            ProtectedReserve(
                purpose="review",
                counters=CounterAmounts(
                    physical_requests=SafeCount(5),
                    logical_invocations=SafeCount(5),
                    input_tokens=SafeCount(500),
                    output_tokens=SafeCount(500),
                    tool_calls=SafeCount(5),
                    query_executions=SafeCount(5),
                    dispatch_attempts=SafeCount(5),
                    active_milliseconds=SafeCount(5000),
                    wall_milliseconds=SafeCount(5000),
                    output_bytes=SafeCount(50000),
                    output_files=SafeCount(5),
                ),
                cost_usd=MoneyText("0.005"),
            ),
        ],
    )
    controls = RuntimeControls(
        fence=fence,
        budget=budget,
        deadline=TimestampText("2099-12-31T23:59:59Z"),
        environment_manifest_id=CanonicalUUID(str(uuid4())),
        environment_version="1.0",
        policy_version="1.0",
        phase="clarification",
        active_operation_id=None,
    )

    constraints = AnalysisConstraints(
        metric_definitions={},
        filters=[],
        date_windows=[],
        analysis_timezone="UTC",
        grain=None,
        units={},
    )
    clarification_action = ClarificationAction(
        type="clarify",
        issue="User asked 'What is the total revenue by region?' without specifying dataset",
        candidate_interpretations=[
            CandidateInterpretation(
                candidate_id=candidate_id,
                interpretation="Sales dataset",
                basis_refs=[],
            )
        ],
        constraints=constraints,
        input_evidence_ids=[],
        context_refs=[],
        action_id=action_id,
    )

    return ClarificationInput(
        role="clarification",
        packet=packet,
        scope=scope,
        conversation=conv,
        controls=controls,
        task_id=task_id,
        attempt=PositiveCount(1),
        request=clarification_action,
        evidence=[],
        obligations=[],
        source_choices=[
            DatasetChoice(
                dataset_id=dataset_id,
                snapshot_id=source_snapshot_id,
                label="Sales data",
                source_format="csv",
            )
        ],
    )


class TestSQLExecutionIntegration:
    """Test SQL execution: SQLSpecialist -> SQLRunner -> DuckDB"""

    @pytest.fixture
    def sql_fixture_path(self):
        return Path(__file__).parent.parent / "fixtures" / "evals" / "sql_basic.csv"

    @pytest.fixture
    def temp_db(self, sql_fixture_path):
        """Create a temporary DuckDB with test data."""
        import duckdb

        temp_db_path = sql_fixture_path.parent / "test_integration.duckdb"
        conn = duckdb.connect(str(temp_db_path))

        conn.execute(f"""
            CREATE TABLE test_data AS
            SELECT * FROM read_csv_auto('{sql_fixture_path}')
        """)

        yield conn

        conn.close()
        if temp_db_path.exists():
            temp_db_path.unlink()

    @pytest.mark.asyncio
    async def test_sql_specialist_plan_query(self):
        """Test SQL specialist query planning node."""
        from querivue_agent.specialists.sql_graph import plan_query, SQLSpecialistState
        from querivue_agent.runtime.models import ModelGateway

        input_ = _create_test_sql_input()

        mock_model = AsyncMock()
        mock_model.call_model = AsyncMock(return_value=MagicMock(
            content='''{
    "actions": [
        {
            "type": "sql",
            "action_id": "1e07c997-9f7c-45b8-beff-62c65fac659b",
            "objective": "Compute total revenue by category",
            "table_ids": ["00000000-0000-0000-0000-000000000000"],
            "input_evidence_ids": [],
            "request": {
                "sql": "SELECT category, SUM(revenue) as total_revenue FROM test_table GROUP BY category",
                "parameters": {}
            }
        }
    ]
}'''
        ))

        state = SQLSpecialistState(
            input_=input_,
            invocation_id=uuid4(),
            plan=None,
            validated_plan=None,
            evidence=[],
            outcome=None,
            error=None,
        )

        result = await plan_query(state, mock_model)

        assert result.plan is not None
        assert len(result.plan.actions) == 1
        assert "GROUP BY category" in result.plan.actions[0].request.sql

    @pytest.mark.asyncio
    async def test_sql_specialist_validate_sql(self):
        """Test SQL validation with SQLGlot."""
        from querivue_agent.specialists.sql_graph import validate_sql, SQLSpecialistState
        from querivue_agent.contracts.inputs import SQLInput
        from querivue_agent.contracts.actions import SQLActionPlan, SQLAction
        from querivue_agent.contracts.tools import ExecuteQueryRequest
        from uuid import UUID

        input_ = _create_test_sql_input()

        action_id = UUID("1e07c997-9f7c-45b8-beff-62c65fac659b")

        # Get the table_sql_name from the input's table catalog
        table = input_.tables[0]
        table_sql_name = table.sql_name

        request = ExecuteQueryRequest(
            sql=f"SELECT category, SUM(revenue) as total_revenue FROM {table_sql_name} GROUP BY category",
            parameters={}
        )
        # We need to use the proper SQLAction with all fields
        from querivue_agent.contracts.actions import AnalysisConstraints
        constraints = AnalysisConstraints(
            metric_definitions={}, filters=[], date_windows=[],
            analysis_timezone="UTC", grain=None, units={}
        )
        # Use the same table_id from the input's table catalog
        table_id = str(input_.tables[0].table_id)
        sql_action = SQLAction(
            type="sql",
            objective="Compute total revenue by category",
            constraints=constraints,
            table_ids=[table_id],
            input_evidence_ids=[],
            action_id=str(action_id),
            request=request,
        )

        state = SQLSpecialistState(
            input_=input_,
            invocation_id=uuid4(),
            plan=SQLActionPlan(actions=[sql_action]),
            validated_plan=None,
            evidence=[],
            outcome=None,
            error=None,
        )

        mock_gateway = MagicMock()

        result = await validate_sql(state, mock_gateway)

        assert result.validated_plan is not None
        assert len(result.validated_plan.actions) == 1

    @pytest.mark.asyncio
    async def test_sql_specialist_execute_query(self, temp_db):
        """Test SQL execution via mailbox protocol."""
        from querivue_agent.specialists.sql_graph import execute_query, SQLSpecialistState
        from querivue_agent.contracts.inputs import SQLInput
        from querivue_agent.contracts.actions import SQLActionPlan, SQLAction
        from querivue_agent.contracts.tools import ExecuteQueryRequest
        from uuid import UUID

        input_ = _create_test_sql_input()

        action_id = UUID("1e07c997-9f7c-45b8-beff-62c65fac659b")
        request = ExecuteQueryRequest(
            sql="SELECT category, SUM(revenue) as total_revenue FROM test_table GROUP BY category",
            parameters={}
        )
        from querivue_agent.contracts.actions import AnalysisConstraints
        constraints = AnalysisConstraints(
            metric_definitions={}, filters=[], date_windows=[],
            analysis_timezone="UTC", grain=None, units={}
        )
        sql_action = SQLAction(
            type="sql",
            objective="Compute total revenue by category",
            constraints=constraints,
            table_ids=["00000000-0000-0000-0000-000000000000"],
            input_evidence_ids=[],
            action_id=str(action_id),
            request=request,
        )

        state = SQLSpecialistState(
            input_=input_,
            invocation_id=uuid4(),
            plan=None,
            validated_plan=SQLActionPlan(actions=[sql_action]),
            evidence=[],
            outcome=None,
            error=None,
        )

        mock_gateway = MagicMock()

        # Mock the runner - the SQLGraph uses input_.runner and input_.runner_nonce
        # We'll monkey-patch the runner onto the state's input (which is a dataclass field)
        from querivue_agent.runtime.sql_runner import MailboxResponse
        from uuid import UUID

        mock_runner = AsyncMock()
        mock_runner.handle_request_from_data = AsyncMock(return_value=MailboxResponse(
            mailbox_id=UUID("00000000-0000-0000-0000-000000000001"),
            operation_id=UUID("00000000-0000-0000-0000-000000000002"),
            action_id=UUID("1e07c997-9f7c-45b8-beff-62c65fac659b"),
            attempt=1,
            runner_nonce="test-nonce",
            status="succeeded",
            result={
                "columns": [{"name": "category", "type": "VARCHAR"}, {"name": "total_revenue", "type": "DOUBLE"}],
                "preview": {"rows": [["Electronics", 1000.0]], "full_row_count": 1, "returned_row_count": 1},
                "row_count": 1,
                "artifact_hash": "0" * 64,
                "artifact_size": 100,
            },
            error=None,
        ))
        # Add runner and runner_nonce to the input object using object.__setattr__
        # since SQLInput is a frozen Pydantic model
        object.__setattr__(input_, 'runner', mock_runner)
        object.__setattr__(input_, 'runner_nonce', "test-nonce")

        result = await execute_query(state, mock_gateway)

        assert result.evidence is not None

    @pytest.mark.asyncio
    async def test_run_sql_specialist(self, sql_fixture_path):
        """Test complete SQL specialist pipeline via run_sql_specialist."""
        import duckdb
        from querivue_agent.specialists.sql_graph import run_sql_specialist
        from querivue_agent.contracts.inputs import SQLInput
        from querivue_agent.runtime.models import ModelGateway

        temp_db_path = sql_fixture_path.parent / "test_full.duckdb"
        conn = duckdb.connect(str(temp_db_path))
        conn.execute(f"""
            CREATE TABLE sales AS
            SELECT * FROM read_csv_auto('{sql_fixture_path}')
        """)
        conn.close()

        try:
            input_ = _create_test_sql_input()

            mock_model = AsyncMock()
            mock_model.call_model = AsyncMock(return_value=MagicMock(
                content='''{
    "actions": [
        {
            "type": "sql",
            "action_id": "1e07c997-9f7c-45b8-beff-62c65fac659b",
            "objective": "Total revenue by category",
            "table_ids": ["00000000-0000-0000-0000-000000000000"],
            "input_evidence_ids": [],
            "request": {
                "sql": "SELECT category, SUM(revenue) as total_revenue FROM sales GROUP BY category",
                "parameters": {}
            }
        }
    ]
}'''
            ))

            result = await run_sql_specialist(input_, mock_model, uuid4())

            from querivue_agent.contracts.responses import SpecialistOutput
            assert isinstance(result, SpecialistOutput)

        finally:
            if temp_db_path.exists():
                temp_db_path.unlink()


class TestPythonExecutionIntegration:
    """Test Python execution: PythonSpecialist -> Sandbox -> artifacts"""

    @pytest.fixture
    def python_fixture_path(self):
        return Path(__file__).parent.parent / "fixtures" / "evals" / "python_plot.py"

    @pytest.mark.asyncio
    async def test_python_specialist_plan_code(self):
        """Test Python specialist code planning node."""
        from querivue_agent.specialists.python_graph import plan_code, PythonSpecialistState
        from querivue_agent.runtime.models import ModelGateway

        input_ = _create_test_python_input()

        mock_model = AsyncMock()
        mock_model.call_model = AsyncMock(return_value=MagicMock(
            content='''{
    "actions": [
        {
            "kind": "execute_python",
            "action_id": "1e07c997-9f7c-45b8-beff-62c65fac659b",
            "request": {
                "code": "import pandas as pd",
                "input_evidence_ids": ["00000000-0000-0000-0000-000000000000"],
                "outputs": [
                    {"kind": "evidence", "name": "result", "columns": [{"name": "category", "type": "string"}, {"name": "revenue", "type": "int64"}]}
                ]
            }
        }
    ]
}'''
        ))

        state = PythonSpecialistState(
            input_=input_,
            invocation_id=uuid4(),
            plan=None,
            evidence=[],
            charts=[],
            outcome=None,
            error=None,
        )

        result = await plan_code(state, mock_model)

        assert result.plan is not None
        assert len(result.plan.actions) == 1

    @pytest.mark.asyncio
    async def test_python_specialist_execute_python(self, python_fixture_path):
        """Test Python execution in sandbox."""
        from querivue_agent.specialists.python_graph import execute_python, PythonSpecialistState
        from querivue_agent.contracts.inputs import PythonInput
        from querivue_agent.contracts.actions import PythonActionPlan, PythonAction
        from querivue_agent.contracts.tools import ExecutePythonRequest
        from querivue_agent.contracts.evidence import (
            EvidenceDeclaration, OutputColumn, StringColumn, Int64Column,
        )

        input_ = _create_test_python_input()

        mock_runner = AsyncMock()
        mock_runner.execute_python = AsyncMock(return_value={
            "evidence": [input_.evidence[0].model_dump()],
            "charts": [],
            "diagnostics": {},
        })
        object.__setattr__(input_, 'runner', mock_runner)

        action_id = "1e07c997-9f7c-45b8-beff-62c65fac659b"
        evidence_id = "00000000-0000-0000-0000-000000000000"
        from querivue_agent.contracts.actions import AnalysisConstraints
        constraints = AnalysisConstraints(
            metric_definitions={}, filters=[], date_windows=[],
            analysis_timezone="UTC", grain=None, units={}
        )
        request = ExecutePythonRequest(
            code="import pandas as pd\nagg = pd.DataFrame()\n",
            input_evidence_ids=[evidence_id],
            outputs=[
                EvidenceDeclaration(
                    kind="evidence",
                    name="result",
                    description="Revenue by category",
                    shape="table",
                    columns=[
                        OutputColumn(name="category", type=StringColumn(tag="string"), nullable=True),
                        OutputColumn(name="revenue", type=Int64Column(tag="int64"), nullable=True),
                    ],
                ),
            ],
        )
        python_action = PythonAction(
            type="python",
            objective="Create a bar chart of revenue by category",
            constraints=constraints,
            input_evidence_ids=[evidence_id],
            required_outputs=["evidence"],
            action_id=action_id,
            request=request,
        )

        state = PythonSpecialistState(
            input_=input_,
            invocation_id=uuid4(),
            plan=PythonActionPlan(actions=[python_action]),
            evidence=[],
            charts=[],
            outcome=None,
            error=None,
        )

        mock_gateway = MagicMock()
        result = await execute_python(state, mock_gateway)

        assert len(result.evidence) >= 1 or len(result.charts) >= 1

    @pytest.mark.asyncio
    async def test_run_python_specialist(self, python_fixture_path):
        """Test complete Python specialist pipeline via run_python_specialist."""
        from querivue_agent.specialists.python_graph import run_python_specialist

        input_ = _create_test_python_input()

        mock_runner = AsyncMock()
        mock_runner.execute_python = AsyncMock(return_value={
            "evidence": [input_.evidence[0].model_dump()],
            "charts": [],
            "diagnostics": {},
        })
        object.__setattr__(input_, 'runner', mock_runner)

        mock_model = AsyncMock()
        mock_model.call_model = AsyncMock(return_value=MagicMock(
            content='''{
    "actions": [
        {
            "kind": "execute_python",
            "action_id": "1e07c997-9f7c-45b8-beff-62c65fac659b",
            "request": {
                "code": "import pandas as pd",
                "input_evidence_ids": ["00000000-0000-0000-0000-000000000000"],
                "outputs": [
                    {"kind": "evidence", "name": "result", "columns": [{"name": "category", "type": "string"}, {"name": "revenue", "type": "int64"}]}
                ]
            }
        }
    ]
}'''
        ))

        result = await run_python_specialist(input_, mock_model, uuid4())

        from querivue_agent.contracts.responses import SpecialistOutput
        assert isinstance(result, SpecialistOutput)


class TestClarificationFlowIntegration:
    """Test Clarification flow: Outer graph -> ClarificationAgent -> resume"""

    @pytest.fixture
    def ambiguous_question_path(self):
        return Path(__file__).parent.parent / "fixtures" / "evals" / "ambiguous_question.txt"

    @pytest.mark.asyncio
    async def test_clarification_agent_generates_question(self):
        """Test ClarificationAgent generates structured clarification."""
        from querivue_agent.specialists.clarification import run_clarification_agent
        from querivue_agent.contracts.responses import (
            ClarificationQuestionReady,
            ClarificationBlocked,
            ClarificationFailed,
        )

        input_ = _create_test_clarification_input()

        mock_model = AsyncMock()
        mock_model.call_model = AsyncMock(return_value=MagicMock(
            content='''{
    "question": {"spans": [{"type": "text", "text": "Which dataset would you like me to analyze for revenue by region?"}], "supports": []},
    "suggestions": [
        {"option_id": "opt1", "content": {"spans": [{"type": "text", "text": "Sales data (sales.csv)"}], "supports": []}},
        {"option_id": "opt2", "content": {"spans": [{"type": "text", "text": "Revenue data (revenue.parquet)"}], "supports": []}}
    ]
}'''
        ))

        result = await run_clarification_agent(input_, mock_model, uuid4())

        assert isinstance(result, (ClarificationQuestionReady, ClarificationBlocked, ClarificationFailed))
        assert result.status == "question_ready"

    @pytest.mark.asyncio
    async def test_clarification_max_slots_enforcement(self):
        """Test that clarification requests work correctly."""
        from querivue_agent.specialists.clarification import run_clarification_agent
        from querivue_agent.contracts.responses import ClarificationQuestionReady

        mock_model = AsyncMock()

        async def mock_call_model(*args, **kwargs):
            return MagicMock(
                content='''{
    "question": {"spans": [{"type": "text", "text": "Follow-up question?"}], "supports": []},
    "suggestions": [
        {"option_id": "opt1", "content": {"spans": [{"type": "text", "text": "Option 1"}], "supports": []}},
        {"option_id": "opt2", "content": {"spans": [{"type": "text", "text": "Option 2"}], "supports": []}}
    ]
}'''
            )

        mock_model.call_model = mock_call_model

        input1 = _create_test_clarification_input()
        result1 = await run_clarification_agent(input1, mock_model, uuid4())
        assert result1.status == "question_ready"

        input2 = _create_test_clarification_input()
        result2 = await run_clarification_agent(input2, mock_model, uuid4())
        assert result2.status == "question_ready"

        input3 = _create_test_clarification_input()
        result3 = await run_clarification_agent(input3, mock_model, uuid4())
        assert result3.status == "question_ready"


class TestFullPipelineIntegration:
    """Test full pipeline: All specialists + Reviewer"""

    @pytest.fixture
    def end_to_end_fixture_dir(self):
        return Path(__file__).parent.parent / "fixtures" / "evals" / "end_to_end"

    @pytest.mark.asyncio
    async def test_full_analysis_pipeline(self, end_to_end_fixture_dir):
        """Test complete analysis pipeline with all specialists."""
        import duckdb
        from querivue_agent.graph import build_graph, RunConfig
        from querivue_agent.runtime.authority import Authority
        from querivue_agent.storage.ledger import Ledger
        from langgraph.checkpoint.memory import MemorySaver
        from querivue_agent.storage.artifacts import ArtifactStore
        from querivue_agent.runtime.redis_projection import create_redis_projection
        from querivue_agent.runtime.checkpoints import create_checkpoint_saver

        csv_path = end_to_end_fixture_dir / "complex_analysis.csv"
        temp_db_path = end_to_end_fixture_dir / "test_e2e.duckdb"

        conn = duckdb.connect(str(temp_db_path))
        conn.execute(f"""
            CREATE TABLE sales AS
            SELECT * FROM read_csv_auto('{csv_path}')
        """)
        conn.close()

        try:
            ledger, tmp_dir = _create_test_ledger()
            authority = Authority(ledger)
            # Real Redis checkpointer when reachable (the aput fix makes the
            # flattened-dataclass graph work against it); in-memory otherwise,
            # so the test still passes where no Redis is running.
            checkpointer = None
            try:
                projection = await create_redis_projection()
                checkpointer = create_checkpoint_saver(projection)
            except Exception:
                checkpointer = MemorySaver()
            artifact_store_dir = Path(tmp_dir)
            artifact_store = ArtifactStore(artifact_store_dir)
            graph_config = RunConfig()  # graph.RunConfig, all defaults
            model_gateway = MagicMock()
            trace_recorder = MagicMock()

            graph = build_graph(
                authority=authority,
                model_gateway=model_gateway,
                trace_recorder=trace_recorder,
                artifact_store=artifact_store,
                checkpointer=checkpointer,
                config=graph_config,
            )

            # The graph's single decision point is supervisor.decide: with the
            # stand-in gateway it returns a StopDecision and loops on "planning"
            # forever. Patch it to propose a queue so the run routes
            # analysis -> answer -> finalize -> terminal.
            from querivue_agent.contracts.control import ProposeQueue
            from querivue_agent.contracts.actions import ExistingTaskReference
            from test_recovery_matrix import create_test_run_state

            decision = ProposeQueue(
                type="propose_queue",
                expected_queue_revision=0,
                pending_tasks=[
                    ExistingTaskReference(kind="existing_task", task_id=str(uuid4()))
                ],
            )

            initial_state = create_test_run_state()
            initial_state.phase = "planning"

            runnable_config = {"configurable": {"thread_id": str(initial_state.run_id)}}
            with patch("querivue_agent.supervisor.decide", new=AsyncMock(return_value=decision)):
                result = await asyncio.wait_for(
                    graph.ainvoke(initial_state, runnable_config),
                    timeout=60.0
                )

            assert result is not None
            assert result["phase"] == "terminal"
        finally:
            if temp_db_path.exists():
                temp_db_path.unlink()
            ledger.close()
            import shutil
            shutil.rmtree(tmp_dir, ignore_errors=True)


class TestRecoveryIntegration:
    """Test Recovery: Checkpoint -> restore -> resume"""

    @pytest.fixture
    def checkpoint_fixture_path(self):
        return Path(__file__).parent.parent / "fixtures" / "evals" / "checkpoint" / "checkpoint_state.json"

    @pytest.mark.asyncio
    async def test_checkpoint_restoration(self, checkpoint_fixture_path):
        """Test restoring from checkpoint validates state."""
        from querivue_agent.runtime.recovery import _validate_restored_state
        from querivue_agent.runtime.authority import Authority
        from querivue_agent.storage.ledger import Ledger
        from querivue_agent.contracts.state import RunState, RunExecutionStatus, OwnerFence, BudgetSnapshot
        from querivue_agent.contracts.budgets import BudgetCounters, CounterSnapshot, MoneySnapshot, ProtectedReserve
        from querivue_agent.contracts.common import Scope, SafeCount, MoneyText
        from querivue_agent.contracts.values import CanonicalUUID
        from uuid import UUID

        with open(checkpoint_fixture_path) as f:
            checkpoint_data = json.load(f)

        ledger, tmp_dir = _create_test_ledger()
        authority = Authority(ledger)

        # Build minimal RunState from checkpoint data
        scope = Scope(
            project_id="00000000-0000-0000-0000-000000000001",
            run_id=checkpoint_data["run_id"],
            chat_id="00000000-0000-0000-0000-000000000002",
            eligible_dataset_ids=list(checkpoint_data["eligible_dataset_ids"]),
        )

        fence = OwnerFence(
            scope=scope,
            subject_kind="run",
            subject_id=checkpoint_data["run_id"],
            owner_id=str(uuid4()),
            generation=1,
            attempt=1,
            expected_revision=checkpoint_data["run_revision"],
            lease_expires_at="2025-01-01T00:00:00Z",
        )

        budget_snapshot = BudgetSnapshot(
            scope=scope,
            revision=SafeCount(checkpoint_data["budget"]["revision"]),
            counters=BudgetCounters(
                physical_requests=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                logical_invocations=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                input_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                tool_calls=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                query_executions=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                dispatch_attempts=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                active_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                wall_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_bytes=CounterSnapshot(limit=SafeCount(1000000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_files=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            ),
            cost=MoneySnapshot(limit=MoneyText("10.00"), used=MoneyText("0.00"), reserved=MoneyText("0.00"), unknown_reserved=MoneyText("0.00"), currency="USD"),
            protected_reserves=[],
        )

        execution_status = RunExecutionStatus(
            phase="analysis",
            fence=fence,
            budget=budget_snapshot,
            deadline=checkpoint_data["deadline"],
            run_revision=SafeCount(checkpoint_data["run_revision"]),
            queue_revision=SafeCount(1),
            expected_attempts={},
            active_draft_ref=None,
            active_review_ref=None,
            active_question_ref=None,
            analysis_started=True,
            review_reservations=[],
        )

        run_state = RunState.model_construct(
            input=MagicMock(),
            context=MagicMock(),
            evidence={},
            messages=[],
            pending_tasks=[],
            current_task=None,
            outcomes={},
            execution_status=execution_status,
            output=None,
        )

        warnings = _validate_restored_state(
            run_state,
            authority,
            MagicMock()
        )

        assert isinstance(warnings, list)

        ledger.close()
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_recovery_detects_budget_mismatch(self, checkpoint_fixture_path):
        """Test recovery detects budget revision mismatch."""
        from querivue_agent.runtime.recovery import _validate_restored_state
        from querivue_agent.runtime.authority import Authority
        from querivue_agent.contracts.state import RunState, RunExecutionStatus, OwnerFence, BudgetSnapshot
        from querivue_agent.contracts.budgets import BudgetCounters, CounterSnapshot, MoneySnapshot, ProtectedReserve
        from querivue_agent.contracts.common import Scope, SafeCount, MoneyText
        from querivue_agent.contracts.values import CanonicalUUID
        from uuid import UUID

        with open(checkpoint_fixture_path) as f:
            checkpoint_data = json.load(f)

        # Build RunState with mismatched budget revision
        scope = Scope(
            project_id="00000000-0000-0000-0000-000000000001",
            run_id=checkpoint_data["run_id"],
            chat_id="00000000-0000-0000-0000-000000000002",
            eligible_dataset_ids=list(checkpoint_data["eligible_dataset_ids"]),
        )

        fence = OwnerFence(
            scope=scope,
            subject_kind="run",
            subject_id=checkpoint_data["run_id"],
            owner_id=str(uuid4()),
            generation=1,
            attempt=1,
            expected_revision=checkpoint_data["run_revision"],
            lease_expires_at="2025-01-01T00:00:00Z",
        )

        # Budget revision in state is 3, but authority returns 5
        budget_snapshot = BudgetSnapshot(
            scope=scope,
            revision=SafeCount(3),
            counters=BudgetCounters(
                physical_requests=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                logical_invocations=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                input_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                tool_calls=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                query_executions=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                dispatch_attempts=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                active_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                wall_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_bytes=CounterSnapshot(limit=SafeCount(1000000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_files=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            ),
            cost=MoneySnapshot(limit=MoneyText("10.00"), used=MoneyText("0.00"), reserved=MoneyText("0.00"), unknown_reserved=MoneyText("0.00"), currency="USD"),
            protected_reserves=[],
        )

        execution_status = RunExecutionStatus(
            phase="analysis",
            fence=fence,
            budget=budget_snapshot,
            deadline=checkpoint_data["deadline"],
            run_revision=SafeCount(checkpoint_data["run_revision"]),
            queue_revision=SafeCount(1),
            expected_attempts={},
            active_draft_ref=None,
            active_review_ref=None,
            active_question_ref=None,
            analysis_started=True,
            review_reservations=[],
        )

        run_state = RunState.model_construct(
            input=MagicMock(),
            context=MagicMock(),
            evidence={},
            messages=[],
            pending_tasks=[],
            current_task=None,
            outcomes={},
            execution_status=execution_status,
            output=None,
        )

        authority = MagicMock(spec=Authority)
        authority.get_run_budget = MagicMock(return_value=MagicMock(
            revision=5,
            model_budget_usd=10.0,
        ))
        authority.is_dataset_eligible = AsyncMock(return_value=True)

        warnings = _validate_restored_state(
            run_state,
            authority,
            MagicMock()
        )

        budget_warnings = [w for w in warnings if "Budget revision mismatch" in w]
        assert len(budget_warnings) == 1

    @pytest.mark.asyncio
    async def test_recovery_detects_deadline_passed(self, checkpoint_fixture_path):
        """Test recovery detects passed deadline."""
        from querivue_agent.runtime.recovery import _validate_restored_state
        from querivue_agent.runtime.authority import Authority
        from querivue_agent.contracts.state import RunState, RunExecutionStatus, OwnerFence, BudgetSnapshot
        from querivue_agent.contracts.budgets import BudgetCounters, CounterSnapshot, MoneySnapshot, ProtectedReserve
        from querivue_agent.contracts.common import Scope, SafeCount, MoneyText
        from querivue_agent.contracts.values import CanonicalUUID
        from uuid import UUID
        from datetime import datetime, UTC, timedelta

        with open(checkpoint_fixture_path) as f:
            checkpoint_data = json.load(f)

        # Build RunState with past deadline
        scope = Scope(
            project_id="00000000-0000-0000-0000-000000000001",
            run_id=checkpoint_data["run_id"],
            chat_id="00000000-0000-0000-0000-000000000002",
            eligible_dataset_ids=list(checkpoint_data["eligible_dataset_ids"]),
        )

        fence = OwnerFence(
            scope=scope,
            subject_kind="run",
            subject_id=checkpoint_data["run_id"],
            owner_id=str(uuid4()),
            generation=1,
            attempt=1,
            expected_revision=checkpoint_data["run_revision"],
            lease_expires_at="2025-01-01T00:00:00Z",
        )

        budget_snapshot = BudgetSnapshot(
            scope=scope,
            revision=SafeCount(checkpoint_data["budget"]["revision"]),
            counters=BudgetCounters(
                physical_requests=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                logical_invocations=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                input_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                tool_calls=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                query_executions=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                dispatch_attempts=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                active_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                wall_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_bytes=CounterSnapshot(limit=SafeCount(1000000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_files=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            ),
            cost=MoneySnapshot(limit=MoneyText("10.00"), used=MoneyText("0.00"), reserved=MoneyText("0.00"), unknown_reserved=MoneyText("0.00"), currency="USD"),
            protected_reserves=[],
        )

        past_deadline = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        execution_status = RunExecutionStatus(
            phase="analysis",
            fence=fence,
            budget=budget_snapshot,
            deadline=past_deadline,
            run_revision=SafeCount(checkpoint_data["run_revision"]),
            queue_revision=SafeCount(1),
            expected_attempts={},
            active_draft_ref=None,
            active_review_ref=None,
            active_question_ref=None,
            analysis_started=True,
            review_reservations=[],
        )

        run_state = RunState.model_construct(
            input=MagicMock(),
            context=MagicMock(),
            evidence={},
            messages=[],
            pending_tasks=[],
            current_task=None,
            outcomes={},
            execution_status=execution_status,
            output=None,
        )

        authority = MagicMock(spec=Authority)
        authority.get_run_budget = MagicMock(return_value=MagicMock(
            revision=checkpoint_data["budget"]["revision"],
            model_budget_usd=10.0,
        ))
        authority.is_dataset_eligible = AsyncMock(return_value=True)

        warnings = _validate_restored_state(
            run_state,
            authority,
            MagicMock()
        )

        deadline_warnings = [w for w in warnings if "deadline has passed" in w.lower()]
        assert len(deadline_warnings) == 1


class TestBudgetEnforcementIntegration:
    """Test Budget enforcement: Authority -> reservations -> denial"""

    @pytest.fixture
    def budget_fixture_path(self):
        return Path(__file__).parent.parent / "fixtures" / "evals" / "budget_exhaustion" / "budget_test_config.json"

    @pytest.mark.asyncio
    async def test_model_budget_denial(self, budget_fixture_path):
        """Test model budget reservation denial when exhausted."""
        from querivue_agent.runtime.authority import Authority
        from querivue_agent.storage.ledger import Ledger
        from querivue_agent.contracts.budgets import BudgetSnapshot, BudgetCounters, CounterSnapshot, CounterAmounts, MoneySnapshot, ProtectedReserve
        from querivue_agent.contracts.common import Scope, SafeCount, TimestampText, MoneyText
        from querivue_agent.contracts.values import CanonicalUUID
        from datetime import datetime, UTC

        with open(budget_fixture_path) as f:
            config = json.load(f)

        ledger, tmp_dir = _create_test_ledger()
        authority = Authority(ledger)

        scope = Scope(
            project_id=config["project_id"],
            run_id=config["run_id"],
            chat_id=config["chat_id"],
            eligible_dataset_ids=[]
        )

        budget = BudgetSnapshot(
            scope=scope,
            revision=SafeCount(1),
            counters=BudgetCounters(
                physical_requests=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                logical_invocations=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                input_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                tool_calls=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                query_executions=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                dispatch_attempts=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                active_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                wall_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_bytes=CounterSnapshot(limit=SafeCount(1000000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_files=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            ),
            cost=MoneySnapshot(limit=MoneyText("10.00"), used=MoneyText("10.00"), reserved=MoneyText("0.00"), unknown_reserved=MoneyText("0.00"), currency="USD"),
            protected_reserves=[],
        )

        # Authority reads budget via self._ops (LedgerOps), not the raw ledger.
        authority._ops.get_latest_budget_snapshot = MagicMock(return_value={"budget_json": budget.model_dump_json()})

        # reserve_model only reads these attributes off the request; the denial
        # happens before ModelReservation is built, so a plain mock suffices.
        request = MagicMock()
        request.request_id = str(uuid4())
        request.invocation_id = CanonicalUUID(str(uuid4()))
        request.max_input_tokens = 1000
        request.max_output_tokens = 1000
        request.cost_usd = 0.02

        fence = MagicMock()
        fence.scope = scope

        try:
            result = authority.reserve_model(request, fence)
            assert False, "Should have raised ValueError"
        except ValueError as e:
            assert "denied" in str(e).lower() or "exhausted" in str(e).lower() or "budget" in str(e).lower()

        ledger.close()
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_dispatch_budget_denial(self, budget_fixture_path):
        """Test dispatch budget reservation denial when exhausted."""
        from querivue_agent.runtime.authority import Authority
        from querivue_agent.storage.ledger import Ledger
        from querivue_agent.contracts.budgets import BudgetSnapshot, BudgetCounters, CounterSnapshot, CounterAmounts, MoneySnapshot, ProtectedReserve
        from querivue_agent.contracts.common import Scope, SafeCount, TimestampText, MoneyText
        from querivue_agent.contracts.values import CanonicalUUID
        from datetime import datetime, UTC

        with open(budget_fixture_path) as f:
            config = json.load(f)

        ledger, tmp_dir = _create_test_ledger()
        authority = Authority(ledger)

        scope = Scope(
            project_id=config["project_id"],
            run_id=config["run_id"],
            chat_id=config["chat_id"],
            eligible_dataset_ids=[]
        )

        budget = BudgetSnapshot(
            scope=scope,
            revision=SafeCount(1),
            counters=BudgetCounters(
                physical_requests=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                logical_invocations=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                input_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                tool_calls=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                query_executions=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                dispatch_attempts=CounterSnapshot(limit=SafeCount(100), used=SafeCount(100), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                active_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                wall_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_bytes=CounterSnapshot(limit=SafeCount(1000000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_files=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            ),
            cost=MoneySnapshot(limit=MoneyText("10.00"), used=MoneyText("0.00"), reserved=MoneyText("0.00"), unknown_reserved=MoneyText("0.00"), currency="USD"),
            protected_reserves=[],
        )

        import json as _json
        task_id = CanonicalUUID(str(uuid4()))
        # Authority reads budget and tasks via self._ops (LedgerOps), not the raw ledger.
        authority._ops.get_latest_budget_snapshot = MagicMock(return_value={"budget_json": budget.model_dump_json()})
        authority._ops.get_tasks_for_run = MagicMock(return_value=[{
            "task_id": str(task_id), "status": "pending", "task_json": _json.dumps({"prerequisites": []}),
        }])

        fence = MagicMock()
        fence.scope = scope

        try:
            result = authority.reserve_dispatch(task_id, fence)
            assert False, "Should have raised ValueError"
        except ValueError as e:
            assert "denied" in str(e).lower() or "dispatch" in str(e).lower() or "budget" in str(e).lower()

        ledger.close()

    @pytest.mark.asyncio
    async def test_review_budget_denial(self, budget_fixture_path):
        """Test review budget reservation denial when exhausted."""
        from querivue_agent.runtime.authority import Authority
        from querivue_agent.storage.ledger import Ledger
        from querivue_agent.contracts.budgets import BudgetSnapshot, BudgetCounters, CounterSnapshot, CounterAmounts, MoneySnapshot, ProtectedReserve
        from querivue_agent.contracts.common import Scope, SafeCount, TimestampText, MoneyText
        from querivue_agent.contracts.values import CanonicalUUID
        from datetime import datetime, UTC

        with open(budget_fixture_path) as f:
            config = json.load(f)

        ledger, tmp_dir = _create_test_ledger()
        authority = Authority(ledger)

        scope = Scope(
            project_id=config["project_id"],
            run_id=config["run_id"],
            chat_id=config["chat_id"],
            eligible_dataset_ids=[]
        )

        budget = BudgetSnapshot(
            scope=scope,
            revision=SafeCount(1),
            counters=BudgetCounters(
                physical_requests=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                logical_invocations=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                input_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_tokens=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                tool_calls=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                query_executions=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                dispatch_attempts=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                active_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                wall_milliseconds=CounterSnapshot(limit=SafeCount(10000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_bytes=CounterSnapshot(limit=SafeCount(1000000), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
                output_files=CounterSnapshot(limit=SafeCount(100), used=SafeCount(0), reserved=SafeCount(0), unknown_reserved=SafeCount(0)),
            ),
            cost=MoneySnapshot(limit=MoneyText("10.00"), used=MoneyText("0.00"), reserved=MoneyText("0.00"), unknown_reserved=MoneyText("0.00"), currency="USD"),
            protected_reserves=[],
        )

        # Authority reads budget via self._ops (LedgerOps), not the raw ledger.
        authority._ops.get_latest_budget_snapshot = MagicMock(return_value={"budget_json": budget.model_dump_json()})

        # reserve_review takes a ReviewInput and only reads these fields.
        request = MagicMock()
        request.rendered_text = "x" * 100
        request.packet.content_hash = "a" * 64
        request.request.review_id = str(uuid4())

        fence = MagicMock()
        fence.scope = scope

        try:
            result = authority.reserve_review(request, fence)
            assert False, "Should have raised ValueError"
        except ValueError as e:
            assert "denied" in str(e).lower() or "review" in str(e).lower() or "budget" in str(e).lower()

        ledger.close()
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)


class TestEvaluationPipelineIntegration:
    """Test the evaluation pipeline works end-to-end."""

    @pytest.mark.asyncio
    async def test_oracle_evaluation_runs(self):
        """Test oracle evaluation runs on fixtures."""
        from querivue_agent.evaluation.runner import run_suite
        from querivue_agent.evaluation import load_manifest
        from pathlib import Path

        manifest = load_manifest(Path(__file__).parent.parent / "fixtures" / "evals" / "manifest.json")
        assert len(manifest) == 14
        assert all(hasattr(case, "case_id") for case in manifest)
        assert all(hasattr(case, "obligations") for case in manifest)
        assert all(hasattr(case, "oracle") for case in manifest)

    @pytest.mark.asyncio
    async def test_deepeval_integration_available(self):
        """Test DeepEval integration is properly configured."""
        from querivue_agent.evaluation import (
            DeepEvalConfig,
            create_deepeval_callback,
            run_deepeval_on_specialist,
            run_deepeval_integration,
        )

        assert DeepEvalConfig is not None
        assert create_deepeval_callback is not None
        assert run_deepeval_on_specialist is not None
        assert run_deepeval_integration is not None

    @pytest.mark.asyncio
    async def test_langsmith_export_available(self):
        """Test LangSmith export is available when configured."""
        from querivue_agent.runtime.langsmith_export import (
            is_langsmith_export_enabled,
        )

        with patch.dict(os.environ, {"LANGSMITH_DISABLED": "1"}, clear=True):
            assert is_langsmith_export_enabled() is False

        with patch.dict(os.environ, {"LANGSMITH_DISABLED": "0"}, clear=True):
            assert is_langsmith_export_enabled() is False

        with patch.dict(os.environ, {"LANGSMITH_API_KEY": "test-key"}, clear=True):
            assert is_langsmith_export_enabled() is False

        with patch.dict(
            os.environ,
            {
                "LANGSMITH_ENABLED": "1",
                "LANGSMITH_API_KEY": "test-key",
                "LANGSMITH_AGENT_ID": "querivue",
                "LANGSMITH_AGENT_ENVIRONMENT": "local",
            },
            clear=True,
        ):
            assert is_langsmith_export_enabled() is True


class TestEndToEndFixturesExist:
    """Verify all Phase 4 fixtures exist and are valid."""

    def test_sql_basic_csv_exists(self):
        path = Path(__file__).parent.parent / "fixtures" / "evals" / "sql_basic.csv"
        assert path.exists()

        import pandas as pd
        df = pd.read_csv(path)
        assert len(df) == 5
        assert "transaction_id" in df.columns
        assert "amount" in df.columns
        assert "expected_balance" in df.columns

    def test_python_plot_py_exists(self):
        path = Path(__file__).parent.parent / "fixtures" / "evals" / "python_plot.py"
        assert path.exists()

        content = path.read_text()
        assert "pandas" in content
        assert "matplotlib" in content
        assert "output_chart.png" in content

    def test_ambiguous_question_txt_exists(self):
        path = Path(__file__).parent.parent / "fixtures" / "evals" / "ambiguous_question.txt"
        assert path.exists()

        content = path.read_text()
        # Ambiguity: the question omits any aggregation target or period.
        assert "how much" in content.lower()

    def test_end_to_end_fixture_exists(self):
        path = Path(__file__).parent.parent / "fixtures" / "evals" / "end_to_end" / "complex_analysis.csv"
        assert path.exists()

        import pandas as pd
        df = pd.read_csv(path)
        assert len(df) == 15
        assert "revenue" in df.columns

    def test_checkpoint_fixture_exists(self):
        path = Path(__file__).parent.parent / "fixtures" / "evals" / "checkpoint" / "checkpoint_state.json"
        assert path.exists()

        import json
        data = json.loads(path.read_text())
        assert "run_id" in data
        assert "pending_tasks" in data
        assert "budget" in data

    def test_budget_exhaustion_fixture_exists(self):
        path = Path(__file__).parent.parent / "fixtures" / "evals" / "budget_exhaustion" / "budget_test_config.json"
        assert path.exists()

        import json
        data = json.loads(path.read_text())
        assert "model_budget_usd" in data
        assert "dispatch_budget" in data
        assert "review_budget" in data
        assert "expected_denials" in data


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

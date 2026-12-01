"""SQL Specialist private subgraph with LangGraph."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langgraph.graph import StateGraph, START, END

from querivue_agent.contracts.inputs import SQLInput

# Type alias for backward compatibility with tests
SQLSpecialistInput = SQLInput
from querivue_agent.contracts.actions import SQLActionPlan, SQLAction
from querivue_agent.contracts.responses import SpecialistOutput, SpecialistSucceeded, SpecialistFailed, SpecialistBlocked
from querivue_agent.contracts.evidence import TabularEvidence
from querivue_agent.runtime.models import ModelGateway
from querivue_agent.runtime.sql_runner import SQLRunner
from querivue_agent.runtime.sql_policy import SQLPolicyValidator


@dataclass
class SQLSpecialistState:
    """State for the SQL specialist subgraph."""
    input_: SQLInput
    invocation_id: UUID
    plan: SQLActionPlan | None = None
    validated_plan: SQLActionPlan | None = None
    evidence: list[TabularEvidence] = None
    outcome: SpecialistOutput | None = None
    error: str | None = None

    def __post_init__(self):
        if self.evidence is None:
            self.evidence = []


async def plan_query(state: SQLSpecialistState, model_gateway: ModelGateway) -> SQLSpecialistState:
    """Plan the SQL query using the model gateway."""
    try:
        prompt = _build_sql_planning_prompt(state.input_)

        response = await model_gateway.call_model(
            role="sql_specialist",
            messages=[{"role": "user", "content": prompt}],
            tools=None,
            tool_choice="none",
            system_instruction=None,
            generation_config=None,
            invocation_id=state.invocation_id,
        )

        plan = _parse_sql_plan(response.content, state.invocation_id, state.input_)
        state.plan = plan

    except Exception as e:
        state.error = str(e)
        state.outcome = SpecialistFailed(
            status="failed",
            error_ref=str(state.invocation_id),
            error_message=str(e),
        )

    return state


async def validate_sql(state: SQLSpecialistState, model_gateway: ModelGateway) -> SQLSpecialistState:
    """Validate the planned SQL against policy."""
    try:
        if not state.plan or not state.plan.actions:
            raise ValueError("No actions in plan")

        validator = SQLPolicyValidator()
        validated_actions = []

        # Get authorized table IDs and evidence IDs from input
        authorized_tables = {item.table_id for item in state.input_.tables}
        authorized_evidence = {item.evidence_id for item in state.input_.evidence}

        for action in state.plan.actions:
            if action.type == "sql":
                # Validate the execute query action
                validator.validate(
                    action.request,
                    authorized_tables,
                    authorized_evidence
                )
            validated_actions.append(action)

        state.validated_plan = SQLActionPlan(actions=validated_actions)

    except Exception as e:
        state.error = str(e)
        state.outcome = SpecialistBlocked(
            status="blocked",
            explanation=f"SQL validation failed: {e}",
            required_input="Valid SQL action plan",
        )

    return state


async def execute_query(state: SQLSpecialistState, model_gateway: ModelGateway) -> SQLSpecialistState:
    """Execute validated SQL queries via SQLRunner."""
    try:
        if not state.validated_plan or not state.validated_plan.actions:
            raise ValueError("No validated actions to execute")

        # Get SQLRunner from context - will be injected
        runner = state.input_.runner
        if not runner:
            raise RuntimeError("SQLRunner not provided in input")

        evidence_list = []

        for action in state.validated_plan.actions:
            if action.type == "sql":
                # Execute via SQLRunner mailbox
                from querivue_agent.runtime.sql_runner import MailboxRequest
                import uuid as uuid_module

                operation_id = UUID(bytes=uuid_module.uuid4().bytes[:14] + (0).to_bytes(2, "big"))

                request = MailboxRequest(
                    mailbox_id=uuid_module.uuid4(),
                    operation_id=operation_id,
                    action_id=action.action_id,
                    attempt=1,
                    runner_nonce=state.input_.runner_nonce,
                    request_type="execute_query",
                    payload=action.request.model_dump(),
                    request_digest=_compute_digest(action.request.model_dump()),
                    deadline=state.input_.deadline,
                )

                response = await runner.handle_request_from_data(request)

                if response.status == "succeeded" and response.result:
                    # Build TabularEvidence from result
                    evidence = _build_evidence_from_result(response.result, operation_id, state.input_, action)
                    evidence_list.append(evidence)
                else:
                    raise RuntimeError(f"Query execution failed: {response.error}")

        state.evidence = evidence_list

    except Exception as e:
        state.error = str(e)
        state.outcome = SpecialistFailed(
            status="failed",
            error_ref=str(state.invocation_id),
            error_message=str(e),
        )

    return state


async def inspect_evidence(state: SQLSpecialistState, model_gateway: ModelGateway) -> SQLSpecialistState:
    """Optional: inspect generated evidence for quality check."""
    # This is a no-op in the basic implementation
    # Could be expanded to run inspect_evidence tool on generated evidence
    return state


def _build_sql_planning_prompt(input_: SQLInput) -> str:
    """Build the SQL planning prompt."""
    parts = [
        "Objective:", input_.request.objective,
        "",
        "Authorized tables:", *[f"  - {t.table_id}" for t in input_.tables],
        "",
        "Authorized evidence:", *[f"  - {e.evidence_id}" for e in input_.evidence],
        "",
        "Policy version:", input_.packet.policy_version,
        "",
        "Analysis timezone:", input_.controls.phase or "UTC",
        "",
        "Resource limits:", str(input_.controls.budget.cost.limit),
        "",
        "INSTRUCTIONS:",
        "1. Plan SQL queries to answer the objective",
        "2. Only use authorized tables and evidence relations",
        "3. Follow positive SQL policy (SELECT only, allowed functions/operators)",
        "4. Use parameterized queries with :param syntax",
        "5. Return JSON with action plan",
        "",
        "OUTPUT FORMAT:",
        """{
  "actions": [
    {
      "type": "sql",
      "action_id": "uuid",
      "objective": "string",
      "table_ids": ["canonical_uuid"],
      "input_evidence_ids": ["canonical_uuid"],
      "request": {
        "sql": "SELECT ...",
        "parameters": {}
      }
    }
  ]
}""",
    ]
    return "\n".join(parts)


def _parse_sql_plan(content: str, invocation_id: UUID, input_: SQLInput) -> SQLActionPlan:
    """Parse model response into SQLActionPlan."""
    import json

    try:
        parsed = json.loads(content)
        actions = []

        for action_data in parsed.get("actions", []):
            if action_data.get("type") == "sql":
                from querivue_agent.contracts.tools import ExecuteQueryRequest
                from querivue_agent.contracts.actions import SQLAction, AnalysisConstraints
                from querivue_agent.contracts.values import CanonicalUUID

                request = ExecuteQueryRequest(**action_data["request"])
                actions.append(SQLAction(
                    type="sql",
                    objective=action_data.get("objective", input_.request.objective),
                    constraints=AnalysisConstraints(
                        metric_definitions={},
                        filters=[],
                        date_windows=[],
                        analysis_timezone=input_.controls.phase or "UTC",
                        grain=None,
                        units={},
                    ),
                    table_ids=[CanonicalUUID(tid) for tid in action_data.get("table_ids", [])],
                    input_evidence_ids=[CanonicalUUID(eid) for eid in action_data.get("input_evidence_ids", [])],
                    action_id=str(action_data.get("action_id", str(invocation_id))),
                    request=request,
                ))

        return SQLActionPlan(actions=actions)

    except (json.JSONDecodeError, KeyError, ValueError) as e:
        raise ValueError(f"Failed to parse SQL plan: {e}")


def _build_evidence_from_result(
    result: dict[str, Any],
    operation_id: UUID,
    input_: SQLSpecialistInput,
    action: Any,
) -> TabularEvidence:
    """Build TabularEvidence from SQLRunner result."""
    from querivue_agent.contracts.evidence import (
        TabularEvidence,
        TabularPreview,
        EvidenceColumn,
        ColumnType,
        PythonProducer,
        SourceDependency,
    )
    from querivue_agent.contracts.artifacts import ArtifactRef, Sha256
    from querivue_agent.contracts.values import CanonicalUUID, TypedScalar
    from querivue_agent.contracts.actions import AnalysisConstraints
    import hashlib

    columns = []
    for col in result.get("columns", []):
        col_type_tag = col.get("type", {}).get("tag", "string")
        columns.append(EvidenceColumn(
            ordinal=col.get("ordinal", 0),
            name=col.get("name", f"col_{col.get('ordinal', 0)}"),
            original_label=col.get("original_label", col.get("name", "")),
            original_ordinal=col.get("original_ordinal", col.get("ordinal", 0)),
            type=_tag_to_column_type(col_type_tag),
            nullable=col.get("nullable", True),
        ))

    preview = result.get("preview", {})
    rows = []
    row_locators = []
    for i, row in enumerate(preview.get("rows", [])):
        rows.append([str(v) if v is not None else None for v in row])
        row_locators.append(i)

    tabular_preview = TabularPreview(
        columns=columns,
        rows=rows,
        row_locators=row_locators,
        full_row_count=preview.get("full_row_count", 0),
        returned_row_count=preview.get("returned_row_count", 0),
        effective_limit=preview.get("effective_limit", 100),
        ordering=preview.get("ordering", "query_defined"),
        truncated=preview.get("truncated", False),
        shortened_cells=preview.get("shortened_cells", []),
    )

    artifact_hash = Sha256(result.get("artifact_hash", "0" * 64))
    artifact_size = result.get("artifact_size", 0)

    artifact = ArtifactRef(
        artifact_id=CanonicalUUID(str(operation_id)),
        storage_ref=CanonicalUUID("00000000-0000-0000-0000-000000000000"),
        environment_manifest_id=CanonicalUUID("00000000-0000-0000-0000-000000000000"),
        media_type="application/vnd.apache.parquet",
        size_bytes=artifact_size,
        sha256=artifact_hash,
    )

    # Build producer provenance
    script_sha256 = hashlib.sha256()
    script_sha256.update(action.request.sql.encode('utf-8'))
    script_hash = Sha256(script_sha256.hexdigest())

    constraints = AnalysisConstraints(
        metric_definitions={},
        filters=[],
        date_windows=[],
        analysis_timezone=None,
        grain=None,
        units={},
    )

    producer = PythonProducer(
        kind="python",
        run_id=CanonicalUUID(str(input_.run_id)),
        action_id=CanonicalUUID(str(action.action_id)),
        operation_id=CanonicalUUID(str(operation_id)),
        attempt=1,
        script_ref=CanonicalUUID(str(operation_id)),
        script_hash=script_hash,
        input_evidence_ids=[CanonicalUUID(str(e)) for e in input_.authorized_evidence.keys()],
        action_input_evidence_ids=[CanonicalUUID(str(e)) for e in input_.authorized_evidence.keys()],
        constraints=constraints,
        random_seed=None,
        method_parameters={},
        environment_manifest_id=CanonicalUUID("00000000-0000-0000-0000-000000000000"),
        policy_version="1.0",
    )

    dependencies = [
        SourceDependency(dataset_id=CanonicalUUID(str(uuid.uuid4())), snapshot_id=CanonicalUUID(str(uuid.uuid4())))
        for _ in input_.authorized_evidence.keys()
    ]

    return TabularEvidence(
        evidence_id=CanonicalUUID(str(operation_id)),
        content_hash=artifact_hash,
        artifact=artifact,
        columns=columns,
        row_count=result.get("row_count", 0),
        preview=tabular_preview,
        producer=producer,
        dependencies=dependencies,
    )


def _tag_to_column_type(tag: str) -> ColumnType:
    """Convert type tag to ColumnType."""
    from querivue_agent.contracts.evidence import (
        Int64Column, Uint64Column, Float64Column, StringColumn,
        DateColumn, TimeColumn, TimestampColumn, TimestamptzColumn,
        DecimalColumn, BooleanColumn,
    )

    type_map = {
        "int64": Int64Column(tag="int64"),
        "uint64": Uint64Column(tag="uint64"),
        "float64": Float64Column(tag="float64"),
        "string": StringColumn(tag="string"),
        "date": DateColumn(tag="date"),
        "time": TimeColumn(tag="time"),
        "timestamp": TimestampColumn(tag="timestamp"),
        "timestamptz": TimestamptzColumn(tag="timestamptz"),
        "decimal": DecimalColumn(tag="decimal", precision=38, scale=10),
        "boolean": BooleanColumn(tag="boolean"),
    }
    return type_map.get(tag, StringColumn(tag="string"))


def _compute_digest(data: dict[str, Any]) -> str:
    """Compute SHA-256 digest of canonical JSON."""
    import json
    import hashlib
    canonical = json.dumps(data, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def create_sql_specialist_subgraph(model_gateway: ModelGateway) -> StateGraph:
    """Create the SQL specialist subgraph."""
    graph = StateGraph(SQLSpecialistState)

    async def _plan_query(state: SQLSpecialistState) -> SQLSpecialistState:
        return await plan_query(state, model_gateway)

    async def _validate_sql(state: SQLSpecialistState) -> SQLSpecialistState:
        return await validate_sql(state, model_gateway)

    async def _execute_query(state: SQLSpecialistState) -> SQLSpecialistState:
        return await execute_query(state, model_gateway)

    graph.add_node("plan_query", _plan_query)
    graph.add_node("validate_sql", _validate_sql)
    graph.add_node("execute_query", _execute_query)
    async def _inspect_evidence(state: SQLSpecialistState) -> SQLSpecialistState:
        return await inspect_evidence(state, model_gateway)

    graph.add_node("inspect_evidence", _inspect_evidence)

    graph.add_edge(START, "plan_query")
    graph.add_edge("plan_query", "validate_sql")
    graph.add_edge("validate_sql", "execute_query")
    graph.add_edge("execute_query", "inspect_evidence")
    graph.add_edge("inspect_evidence", END)

    return graph


async def run_sql_specialist(
    input_: SQLSpecialistInput,
    model_gateway: ModelGateway,
    invocation_id: UUID,
) -> SpecialistOutput:
    """Run the SQL specialist subgraph."""
    subgraph = create_sql_specialist_subgraph(model_gateway)
    compiled = subgraph.compile()

    initial_state = SQLSpecialistState(
        input_=input_,
        invocation_id=invocation_id,
    )

    result = await compiled.ainvoke(initial_state)

    if isinstance(result, dict):
        state = SQLSpecialistState(**result)
    else:
        state = result

    if state.outcome:
        return state.outcome

    if state.evidence:
        return SpecialistSucceeded(
            status="succeeded",
            evidence_ids=[e.evidence_id for e in state.evidence],
            chart_artifact_ids=[],
            limitations=[],
        )

    return SpecialistFailed(
        status="failed",
        error_ref=invocation_id,
        error_message=state.error or "Unknown error",
    )
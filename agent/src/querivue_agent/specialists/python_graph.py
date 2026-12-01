"""Python Specialist private subgraph with LangGraph."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langgraph.graph import StateGraph, START, END

from querivue_agent.contracts.inputs import PythonInput

# Type alias for backward compatibility with tests
PythonSpecialistInput = PythonInput
from querivue_agent.contracts.actions import PythonActionPlan, PythonAction
from querivue_agent.contracts.responses import SpecialistOutput, SpecialistSucceeded, SpecialistFailed, SpecialistBlocked, PythonSucceeded, PythonBlocked, PythonFailed
from querivue_agent.contracts.evidence import TabularEvidence, ChartArtifact
from querivue_agent.runtime.models import ModelGateway
from querivue_agent.execution.python_runner import PythonRunner


@dataclass
class PythonSpecialistState:
    """State for the Python specialist subgraph."""
    input_: PythonInput
    invocation_id: UUID
    plan: PythonActionPlan | None = None
    evidence: list[TabularEvidence] = None
    charts: list[ChartArtifact] = None
    outcome: SpecialistOutput | None = None
    error: str | None = None

    def __post_init__(self):
        if self.evidence is None:
            self.evidence = []
        if self.charts is None:
            self.charts = []


async def plan_code(state: PythonSpecialistState, model_gateway: ModelGateway) -> PythonSpecialistState:
    """Plan the Python code using the model gateway."""
    try:
        prompt = _build_python_planning_prompt(state.input_)

        response = await model_gateway.call_model(
            role="python_specialist",
            messages=[{"role": "user", "content": prompt}],
            tools=None,
            tool_choice="none",
            system_instruction=None,
            generation_config=None,
            invocation_id=state.invocation_id,
        )

        plan = _parse_python_plan(response.content, state.invocation_id, state.input_)
        state.plan = plan

    except Exception as e:
        state.error = str(e)
        state.outcome = SpecialistFailed(
            status="failed",
            error_ref=UUID(str(state.invocation_id)),
            error_message=str(e),
        )

    return state


async def execute_python(state: PythonSpecialistState, model_gateway: ModelGateway) -> PythonSpecialistState:
    """Execute planned Python code via PythonRunner."""
    try:
        if not state.plan or not state.plan.actions:
            raise ValueError("No actions in plan")

        runner = state.input_.runner
        if not runner:
            raise RuntimeError("PythonRunner not provided in input")

        for action in state.plan.actions:
            if action.request is None:
                continue

            request = action.request
            operation_id = action.action_id

            result = await runner.execute_python(request, operation_id)

            for ev_data in result.get("evidence", []):
                state.evidence.append(TabularEvidence(**ev_data))

            for ch_data in result.get("charts", []):
                state.charts.append(ChartArtifact(**ch_data))

    except Exception as e:
        state.error = str(e)
        state.outcome = SpecialistFailed(
            status="failed",
            error_ref=UUID(str(state.invocation_id)),
            error_message=str(e),
        )

    return state


async def validate_output(state: PythonSpecialistState, model_gateway: ModelGateway) -> PythonSpecialistState:
    """Validate generated outputs (parquet/png)."""
    # Validation is done in PythonRunner._load_evidence and _load_chart
    # This node is a placeholder for future additional validation
    return state


def _build_python_planning_prompt(input_: PythonInput) -> str:
    """Build the Python planning prompt."""
    parts = [
        "Objective:", input_.request.objective,
        "",
        "Authorized evidence:", *[f"  - {ev.evidence_id}" for ev in input_.evidence],
        "",
        "Resource limits:", str(input_.controls.budget.cost.limit),
        "",
        "Analysis timezone:", input_.controls.phase or "UTC",
        "",
        "INSTRUCTIONS:",
        "1. Plan Python code to achieve the objective",
        "2. Only read from authorized evidence parquet files",
        "3. Write outputs as declared in output declarations",
        "4. No network access, no filesystem access outside artifact dir",
        "5. Return JSON with action plan",
        "",
        "OUTPUT FORMAT:",
        """{
  "actions": [
    {
      "kind": "execute_python",
      "action_id": "uuid",
      "request": {
        "code": "import pandas as pd\\n...",
        "input_evidence_ids": ["eid1", "eid2"],
        "outputs": [
          {"kind": "evidence", "name": "result", "columns": [{"name": "col", "type": "int64"}]},
          {"kind": "chart", "name": "plot", "format": "png"}
        ]
      }
    }
  ]
}""",
    ]
    return "\n".join(parts)


def _type_tag_to_column_type(tag: str):
    """Map a column type tag to its strict ColumnType model."""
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


def _build_output_declarations(output_specs: list, input_ids: list) -> list:
    """Build OutputDeclaration models from the model's output spec dicts."""
    from querivue_agent.contracts.evidence import (
        EvidenceDeclaration, ChartDeclaration, ChartSeries, ColumnOrdering, OutputColumn,
    )

    declarations = []
    for out in output_specs:
        if out.get("kind") == "evidence":
            columns = [
                OutputColumn(
                    name=col["name"],
                    type=_type_tag_to_column_type(col.get("type", "string")),
                    nullable=col.get("nullable", True),
                )
                for col in out.get("columns", [])
            ]
            declarations.append(EvidenceDeclaration(
                name=out["name"],
                kind="evidence",
                description=out.get("description", out["name"]),
                shape=out.get("shape", "table"),
                columns=columns,
            ))
        else:
            col_names = list(out.get("columns", [])) or ["value"]
            col = col_names[0]
            declarations.append(ChartDeclaration(
                name=out["name"],
                kind="chart",
                title=out.get("title", out["name"]),
                description=out.get("description", out["name"]),
                series=[ChartSeries(
                    label=out.get("label", out["name"]),
                    evidence_id=input_ids[0],
                    ordering=[ColumnOrdering(column=col, direction="asc")],
                    scales={},
                    columns={col: out.get("unit", "value")},
                )],
                units=out.get("units", {}),
                analysis_timezone=out.get("analysis_timezone"),
                limitations=out.get("limitations", []),
            ))
    return declarations


def _parse_python_plan(content: str, invocation_id: UUID, input_: PythonSpecialistInput) -> PythonActionPlan:
    """Parse model response into PythonActionPlan."""
    import json

    from querivue_agent.contracts.actions import PythonAction
    from querivue_agent.contracts.tools import ExecutePythonRequest
    from querivue_agent.contracts.values import CanonicalUUID

    try:
        parsed = json.loads(content)
        base = input_.request
        actions = []

        for action_data in parsed.get("actions", []):
            if action_data.get("kind") != "execute_python":
                continue
            req = action_data.get("request", {})
            input_ids = [CanonicalUUID(e) for e in req.get("input_evidence_ids", base.input_evidence_ids)]
            outputs = _build_output_declarations(req.get("outputs", []), input_ids)
            request = ExecutePythonRequest(code=req["code"], input_evidence_ids=input_ids, outputs=outputs)

            actions.append(PythonAction(
                type="python",
                objective=action_data.get("objective", base.objective),
                constraints=base.constraints,
                input_evidence_ids=input_ids,
                required_outputs=sorted({output.kind for output in outputs}) or ["evidence"],
                action_id=str(action_data.get("action_id", str(invocation_id))),
                request=request,
            ))

        return PythonActionPlan(actions=actions)

    except (json.JSONDecodeError, KeyError, ValueError) as e:
        raise ValueError(f"Failed to parse Python plan: {e}")


def create_python_specialist_subgraph(model_gateway: ModelGateway) -> StateGraph:
    """Create the Python specialist subgraph."""
    graph = StateGraph(PythonSpecialistState)

    async def _plan_code(state: PythonSpecialistState) -> PythonSpecialistState:
        return await plan_code(state, model_gateway)

    async def _execute_python(state: PythonSpecialistState) -> PythonSpecialistState:
        return await execute_python(state, model_gateway)

    async def _validate_output(state: PythonSpecialistState) -> PythonSpecialistState:
        return await validate_output(state, model_gateway)

    graph.add_node("plan_code", _plan_code)
    graph.add_node("execute_python", _execute_python)
    graph.add_node("validate_output", _validate_output)

    graph.add_edge(START, "plan_code")
    graph.add_edge("plan_code", "execute_python")
    graph.add_edge("execute_python", "validate_output")
    graph.add_edge("validate_output", END)

    return graph


async def run_python_specialist(
    input_: PythonSpecialistInput,
    model_gateway: ModelGateway,
    invocation_id: UUID,
) -> SpecialistOutput:
    """Run the Python specialist subgraph."""
    subgraph = create_python_specialist_subgraph(model_gateway)
    compiled = subgraph.compile()

    initial_state = PythonSpecialistState(
        input_=input_,
        invocation_id=invocation_id,
    )

    result = await compiled.ainvoke(initial_state)

    if isinstance(result, dict):
        state = PythonSpecialistState(**result)
    else:
        state = result

    if state.outcome:
        return state.outcome

    if state.evidence or state.charts:
        return SpecialistSucceeded(
            status="succeeded",
            evidence_ids=[e.evidence_id for e in state.evidence],
            chart_artifact_ids=[c.chart_artifact_id for c in state.charts],
            limitations=[],
        )

    return SpecialistFailed(
        status="failed",
        error_ref=invocation_id,
        error_message=state.error or "Unknown error",
    )
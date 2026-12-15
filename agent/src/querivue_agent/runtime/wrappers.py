"""Private specialist wrapper nodes for the outer graph."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Callable, Awaitable
from uuid import UUID, uuid4

from querivue_agent.contracts.budgets import BudgetSnapshot
from querivue_agent.contracts.records import Task
from querivue_agent.contracts.actions import (
    SQLAction, PythonAction, AnswerAction, ClarificationAction, DirectAnswer,
)
from querivue_agent.contracts.inputs import ReviewRequest
from querivue_agent.contracts.evidence import TabularEvidence, ChartArtifact
from querivue_agent.contracts.common import Scope, CanonicalUUID
from querivue_agent.contracts.values import CanonicalUUID as ValuesCanonicalUUID
from querivue_agent.runtime.graph_state import (
    RunState, SpecialistInput, SpecialistOutput, EvidenceRegistryEntry, ActionOutcome,
)
from querivue_agent.runtime.models import ModelGateway
from querivue_agent.runtime.context import WrapperContext
from querivue_agent.specialists.sql import SQLSpecialist
from querivue_agent.specialists.python import PythonSpecialist
from querivue_agent.specialists.answer import AnswerSpecialist
from querivue_agent.specialists.sql_graph import run_sql_specialist, SQLInput
from querivue_agent.specialists.python_graph import run_python_specialist, PythonInput
from querivue_agent.contracts.tools import (
    ExecuteQueryRequest, InspectTableRequest, PreviewRowsRequest, InspectEvidenceRequest,
    ExecutePythonRequest,
)


@dataclass
class WrapperContext:
    """Context passed to wrapper functions."""
    run_state: RunState
    model_gateway: Any  # ModelGateway
    trace_recorder: Any  # TraceRecorder
    authority: Any  # Authority
    artifact_store: Any  # ArtifactStore


# Type for specialist handlers
SpecialistHandler = Callable[
    [SpecialistInput, WrapperContext],
    Awaitable[SpecialistOutput],
]


def _action_field(action: Any, key: str, default: Any = None) -> Any:
    """Read a field from a dict or attribute action uniformly."""
    if isinstance(action, dict):
        return action.get(key, default)
    return getattr(action, key, default)


def build_sql_specialist_input(
    run_state: RunState,
    task: Task,
    action: Any,
    invocation_id: UUID,
    attempt: int,
) -> SpecialistInput:
    """Build input for SQL specialist (dict- or attribute-action tolerant)."""
    objective = _action_field(action, "objective", "") or ""
    evidence_ids = [
        UUID(e) for e in (_action_field(action, "input_evidence_ids", []) or [])
    ]
    table_ids = [
        t for t in (_action_field(action, "table_ids", []) or [])
    ]
    constraints_raw = _action_field(action, "constraints", {}) or {}
    constraints = (
        constraints_raw.model_dump()
        if hasattr(constraints_raw, "model_dump")
        else dict(constraints_raw)
    )
    # Surface physical dataset UUIDs so the wrapper can stage the DuckDB runner.
    if table_ids:
        constraints.setdefault("_table_ids", [str(t) for t in table_ids])
    return SpecialistInput(
        role="sql_specialist",
        run_id=run_state.run_id,
        invocation_id=invocation_id,
        attempt=attempt,
        objective=objective,
        authorized_evidence_ids=evidence_ids,
        constraints=constraints,
        budget_snapshot=run_state.budget,
        execution_limits={
            "max_physical_requests": 1,
            "max_input_tokens": 50000,
            "max_output_tokens": 20000,
        },
        tool_declarations=[],
        output_schema={},
    )


def build_python_specialist_input(
    run_state: RunState,
    task: Task,
    action: PythonAction,
    invocation_id: UUID,
    attempt: int,
) -> SpecialistInput:
    """Build input for Python specialist."""
    return SpecialistInput(
        role="python_specialist",
        run_id=run_state.run_id,
        invocation_id=invocation_id,
        attempt=attempt,
        objective=action.objective,
        authorized_evidence_ids=action.input_evidence_ids,
        constraints=action.constraints.model_dump() if hasattr(action.constraints, 'model_dump') else {},
        budget_snapshot=run_state.budget,
        execution_limits={
            "max_physical_requests": 1,
            "max_input_tokens": 10000,
            "max_output_tokens": 5000,
        },
        tool_declarations=[],
        output_schema={},
    )


def build_answer_specialist_input(
    run_state: RunState,
    task: Task,
    action: AnswerAction,
    invocation_id: UUID,
    attempt: int,
) -> SpecialistInput:
    """Build input for Answer specialist."""
    # Gather all evidence from outcomes
    evidence_ids = []
    for outcome in run_state.outcomes.values():
        evidence_ids.extend(outcome.evidence_ids)
        evidence_ids.extend(outcome.chart_artifact_ids)

    return SpecialistInput(
        role="answer_specialist",
        run_id=run_state.run_id,
        invocation_id=invocation_id,
        attempt=attempt,
        objective="Create evidence-grounded draft for review",
        authorized_evidence_ids=list(set(evidence_ids)),
        constraints={},
        budget_snapshot=run_state.budget,
        execution_limits={
            "max_physical_requests": 1,
            "max_input_tokens": 50000,
            "max_output_tokens": 20000,
        },
        tool_declarations=[],
        output_schema={},
    )


def build_reviewer_input(
    run_state: RunState,
    task: Task,
    action: AnswerAction,  # The review task has an answer action with draft_id
    invocation_id: UUID,
    attempt: int,
) -> SpecialistInput:
    """Build input for Reviewer."""
    # The review task carries no action of its own (run_review passes
    # action=None); ground the reviewer in the draft the answer produced.
    draft_id = run_state.active_draft_id or (
        action.draft_id if (action and getattr(action, "draft_id", None)) else None
    )
    return SpecialistInput(
        role="reviewer",
        run_id=run_state.run_id,
        invocation_id=invocation_id,
        attempt=attempt,
        objective="Assess candidate draft for correctness and fulfillment",
        authorized_evidence_ids=[draft_id] if draft_id else [],
        constraints={},
        budget_snapshot=run_state.budget,
        execution_limits={
            "max_physical_requests": 1,
            "max_input_tokens": 50000,
            "max_output_tokens": 20000,
        },
        tool_declarations=[],
        output_schema={},
    )


def build_clarification_agent_input(
    run_state: RunState,
    task: Task,
    action: ClarificationAction,
    invocation_id: UUID,
    attempt: int,
) -> SpecialistInput:
    """Build input for Clarification Agent."""
    return SpecialistInput(
        role="clarification_agent",
        run_id=run_state.run_id,
        invocation_id=invocation_id,
        attempt=attempt,
        objective=action.issue,
        authorized_evidence_ids=[],
        constraints={},
        budget_snapshot=run_state.budget,
        execution_limits={
            "max_physical_requests": 1,
            "max_input_tokens": 5000,
            "max_output_tokens": 1000,
        },
        tool_declarations=[],
        output_schema={},
    )


async def sql_specialist_wrapper(
    input_: SpecialistInput,
    context: WrapperContext,
) -> SpecialistOutput:
    """Plan an answer-oriented SELECT via the gateway, execute it against the
    staged DuckDB datasets, and register the result as tabular evidence.

    The strict SQLInput/SQL subgraph path is unbuildable from a dict action, so
    planning and execution are inlined here: a counted gateway call (role="sql")
    produces the SQL; a real SQLRunner executes it; the result becomes an
    EvidenceRegistryEntry the answer specialist can ground on.
    """
    import json as _json
    import hashlib
    from datetime import datetime, timezone

    from querivue_agent.runtime.sql_runner import (
        SQLRunnerConfig,
        MailboxRequest,
        create_sql_runner,
    )
    from querivue_agent.contracts.tools import ExecuteQueryRequest
    from querivue_agent.contracts.values import TypedScalar

    run_state = context.run_state

    # Physical dataset UUIDs the SQL may touch: declared table_ids plus the
    # evidence IDs the action authorized. Filter to ones whose staged DuckDB
    # exists, keyed by dataset UUID string.
    candidate_ids: list[str] = []
    candidate_ids.extend(str(t) for t in (input_.constraints.get("_table_ids") or []))
    candidate_ids.extend(str(e) for e in (input_.authorized_evidence_ids or []))
    artifacts_dir = context.artifact_store._artifacts_dir
    relation_map: dict[str, str] = {}  # dataset_uuid_str -> "main.t_<underscored>"
    for raw in candidate_ids:
        ds_uuid = raw.strip()
        db_path = artifacts_dir / ds_uuid
        if not db_path.exists():
            continue
        relation_map[ds_uuid] = f"main.t_{ds_uuid.replace('-', '_')}"

    if not relation_map:
        return SpecialistOutput(
            role="sql_specialist",
            invocation_id=input_.invocation_id,
            attempt=input_.attempt,
            status="blocked",
            result=None,
            error={"stage": "authorize", "reason": "no staged dataset available"},
        )

    # Pre-create the physical relation views the policy requires
    # (main.t_<uuid>) in each DuckDB file before the runner locks its config.
    import duckdb
    for ds_uuid, db_path in [(k, artifacts_dir / k) for k in relation_map]:
        phys = f"t_{ds_uuid.replace('-', '_')}"
        scratch = duckdb.connect(str(db_path))
        try:
            tables = [
                r[0] for r in scratch.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema='main' AND table_type='BASE TABLE'"
                ).fetchall()
            ]
            if tables:
                scratch.execute(
                    f"CREATE OR REPLACE VIEW main.{phys} AS SELECT * FROM \"{tables[0]}\""
                )
        finally:
            scratch.close()

    # Column inventory from the registry entries so the model writes valid SQL.
    column_lines = []
    for ds_uuid in relation_map:
        entry = run_state.get_evidence_by_id(ds_uuid) if isinstance(ds_uuid, UUID) else None
        if entry is None and run_state is not None:
            entry = run_state.evidence.get(str(ds_uuid))
        schema = entry.schema if (entry and getattr(entry, "schema", None)) else {}
        cols = ", ".join(f"{c} ({t})" for c, t in schema.items()) or "(schema unknown)"
        column_lines.append(f"- {relation_map[ds_uuid]}  [columns: {cols}]")

    # Counted gateway call so the trace records the SQL planning step.
    planning_prompt = (
        "You are a SQL analyst. Return ONE DuckDB SELECT that answers the objective.\n"
        "If the objective compares groups (regions, categories, etc.), return the per-group\n"
        "breakdown: SELECT the group column, AGGREGATE the numeric column, GROUP BY the group\n"
        "column, ORDER BY the aggregate DESC. Do NOT return bare table statistics.\n"
        f"Objective: {input_.objective}\n"
        "Authorized relations and their columns:\n"
        + "\n".join(column_lines)
        + "\n\n"
        "Rules: reference relations exactly as listed (e.g. main.t_xxx). Use only "
        "the listed columns. Return ONLY a JSON object: {\"sql\": \"<select>\", "
        "\"parameters\": {}}. No prose, no markdown."
    )

    try:
        response = await context.model_gateway.call_model(
            role="sql",
            messages=[{"role": "user", "content": planning_prompt}],
            tools=None,
            tool_choice="none",
            system_instruction=None,
            generation_config=None,
            invocation_id=str(input_.invocation_id),
        )
    except Exception as e:
        return SpecialistOutput(
            role="sql_specialist",
            invocation_id=input_.invocation_id,
            attempt=input_.attempt,
            status="failed",
            result=None,
            error={"stage": "plan", "reason": str(e)},
        )

    sql, params = _extract_sql_plan(response.content, ds_relation_hint=next(iter(relation_map)))
    if sql is None:
        return SpecialistOutput(
            role="sql_specialist",
            invocation_id=input_.invocation_id,
            attempt=input_.attempt,
            status="failed",
            result=None,
            error={"stage": "plan", "reason": "model returned no parseable SQL"},
        )

    # Build a real runner authorized over the staged datasets and execute.
    action_uuid = UUID(str(uuid4()))
    runner_config = SQLRunnerConfig(
        action_id=action_uuid,
        run_id=run_state.run_id,
        attempt=input_.attempt,
        runner_nonce=str(uuid4()),
        sandbox_id=uuid4(),
        pid=0,
        authorized_tables={k: artifacts_dir / k for k in relation_map},
        authorized_evidence={},
        analysis_timezone=None,
        policy_version="1.0",
        mailbox_dir=artifacts_dir / "mailbox",
        artifact_dir=artifacts_dir / "sql_results",
        resource_limits={"duckdb_memory_gib": 1.0},
    )
    runner = await create_sql_runner(runner_config)
    try:
        try:
            exec_request = ExecuteQueryRequest(
                sql=sql,
                parameters={k: TypedScalar(**v) for k, v in params.items()},
            )
        except Exception:
            exec_request = ExecuteQueryRequest(sql=sql, parameters={})
        payload = exec_request.model_dump()
        digest = hashlib.sha256(
            _json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
        mailbox_request = MailboxRequest(
            mailbox_id=uuid4(),
            operation_id=uuid4(),
            action_id=action_uuid,
            attempt=input_.attempt,
            runner_nonce=runner_config.runner_nonce,
            request_type="execute_query",
            payload=payload,
            request_digest=digest,
            deadline=run_state.deadline or "2099-12-31T23:59:59Z",
        )
        mbox_response = await runner.handle_request_from_data(mailbox_request)
    finally:
        await runner.shutdown()

    if mbox_response.status != "succeeded" or not mbox_response.result:
        return SpecialistOutput(
            role="sql_specialist",
            invocation_id=input_.invocation_id,
            attempt=input_.attempt,
            status="failed",
            result=None,
            error={"stage": "execute", "reason": str(mbox_response.error)},
        )

    result = mbox_response.result
    columns = result.get("columns", [])
    preview = result.get("preview", {})
    evidence_id = UUID(str(result.get("evidence_id", mbox_response.operation_id)))
    schema = {c.get("name"): c.get("type", {}).get("tag") for c in columns}
    entry = EvidenceRegistryEntry(
        evidence_id=evidence_id,
        evidence_type="tabular",
        producer="sql",
        method="execute_query",
        schema=schema,
        row_count=result.get("row_count", 0),
        source_dependencies=[UUID(k) for k in relation_map],
        integrity_hash=result.get("artifact_hash", "0" * 64),
        artifact_ref=result.get("artifact_path", ""),
        preview={
            "columns": [c.get("name") for c in columns],
            "rows": preview.get("rows", []),
        },
        created_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    )
    run_state.register_evidence(entry)

    return SpecialistOutput(
        role="sql_specialist",
        invocation_id=input_.invocation_id,
        attempt=input_.attempt,
        status="succeeded",
        result={
            "evidence_ids": [evidence_id],
            "sql": sql,
            "row_count": entry.row_count,
            "schema": schema,
        },
        evidence_ids=[evidence_id],
    )


def _extract_sql_plan(content: str, ds_relation_hint: str = "") -> tuple[str | None, dict]:
    """Pull {"sql","parameters"} from model output; fall back to the SELECT itself.

    shortcut: no parameter substitution — the planner is told to use literals;
    upgrade when the objective needs bound parameters.
    """
    import json as _json
    import re
    candidate = None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", content, re.DOTALL)
    if fenced:
        candidate = fenced.group(1)
    else:
        brace = re.search(r"\{.*\}", content, re.DOTALL)
        if brace:
            candidate = brace.group(0)
    if candidate:
        try:
            parsed = _json.loads(candidate)
            sql = parsed.get("sql")
            if sql:
                params = parsed.get("parameters") or {}
                return sql.strip(), params
        except Exception:
            pass
    # Bare-SELECT fallback: return the first SELECT statement verbatim.
    m = re.search(r"(?is)\bselect\b.*?(?:;|\Z)", content)
    if m:
        return m.group(0).strip().rstrip(";"), {}
    return None, {}


async def python_specialist_wrapper(
    input_: SpecialistInput,
    context: WrapperContext,
) -> SpecialistOutput:
    """Wrapper for Python specialist - runs real Python subgraph with ModelGateway."""
    from querivue_agent.contracts.inputs import PythonInput
    from querivue_agent.contracts.evidence import TabularEvidence, EvidenceTable

    # Build PythonInput from SpecialistInput
    authorized_evidence = {}

    for ev_id in input_.authorized_evidence_ids:
        entry = context.run_state.get_evidence_by_id(ev_id)
        if entry and entry.evidence_type == "tabular":
            authorized_evidence[ev_id] = entry

    python_input = PythonInput(
        role="python_specialist",
        packet=input_.packet,
        scope=input_.scope,
        conversation=input_.conversation,
        controls=input_.controls,
        evidence=list(authorized_evidence.values()),
        request=type('obj', (object,), {
            'objective': input_.objective,
            'constraints': input_.constraints,
            'input_evidence_ids': list(authorized_evidence.keys()),
        })(),
        runner=None,  # Would be injected from context
    )

    # Run real Python specialist subgraph
    output = await run_python_specialist(
        input_=python_input,
        model_gateway=context.model_gateway,
        invocation_id=input_.invocation_id,
    )

    # Convert SpecialistOutput to our SpecialistOutput
    return SpecialistOutput(
        role="python_specialist",
        invocation_id=input_.invocation_id,
        attempt=input_.attempt,
        status=output.status,
        result=output.model_dump() if hasattr(output, 'model_dump') else {},
        evidence_ids=getattr(output, 'evidence_ids', []),
        chart_artifact_ids=getattr(output, 'chart_artifact_ids', []),
        error=getattr(output, 'error_message', None) if output.status == "failed" else None,
    )


async def answer_specialist_wrapper(
    input_: SpecialistInput,
    context: WrapperContext,
) -> SpecialistOutput:
    """Wrapper for Answer specialist - calls ModelGateway for real LLM drafting.

    The strict AnswerInput contract is not always buildable from a dict task,
    so the real, counted LLM call is issued directly against the available
    evidence registry; the draft structure is parsed best-effort. This keeps
    the full pipeline advancing and guarantees the invocation is traced.
    """
    specialist = AnswerSpecialist(context)

    # Assemble a drafting prompt from the run context and registered evidence.
    run_state = context.run_state
    question = getattr(run_state, "question", input_.objective) or input_.objective

    def _lookup(eid: Any) -> Any:
        entry = run_state.get_evidence_by_id(eid)
        if entry is None and run_state is not None:
            entry = run_state.evidence.get(str(eid))
        return entry

    evidence_lines = []
    seen = set()
    # Union of authorized evidence and any SQL results the run produced, so the
    # draft is grounded in the actual values rather than just row counts.
    evidence_ids = list(input_.authorized_evidence_ids)
    for outcome in getattr(run_state, "outcomes", {}).values():
        for oid in outcome.evidence_ids:
            if oid not in evidence_ids:
                evidence_ids.append(oid)
    for eid in evidence_ids:
        key = str(eid)
        if key in seen:
            continue
        entry = _lookup(eid)
        if not entry:
            continue
        seen.add(key)
        cols = list(entry.schema.keys()) if entry.schema else []
        preview = entry.preview or {}
        preview_cols = preview.get("columns", cols)
        preview_rows = preview.get("rows", [])[:10]
        line = f"Evidence {key}: {entry.row_count} rows, columns={cols}"
        if preview_rows:
            head = ", ".join(preview_cols) if preview_cols else ""
            rows_txt = "; ".join(" | ".join(str(c) for c in r) for r in preview_rows)
            line += f"\n  sample columns: {head}\n  rows: {rows_txt}"
        evidence_lines.append(line)
    prompt = (
        f"Answer the question using ONLY the evidence rows below. Cite concrete "
        f"values. Return JSON with 'blocks' and 'unmet_deliverables'.\n"
        f"If the objective asks for an aggregate (total/sum/average/count) that you "
        f"can derive from the provided rows, compute it and include it as a block; "
        f"do not list it as unmet when it is derivable from the evidence.\n"
        f"Question: {question}\nObjective: {input_.objective}\n"
        + ("\n".join(evidence_lines) if evidence_lines else "No evidence provided")
    )

    try:
        # Counted, real LLM invocation so the trace records it.
        response = await context.model_gateway.complete(
            role="answer",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=8192,
            invocation_id=str(input_.invocation_id),
        )
        import json
        content = response.content if hasattr(response, "content") else str(response)
        parsed = {}
        try:
            parsed = json.loads(content)
        except Exception:
            parsed = {}
        blocks = parsed.get("blocks", [])
        unmet = parsed.get("unmet_deliverables", [])
        result = {
            "type": "draft_ready",
            "draft_id": str(uuid4()),
            "blocks": blocks,
            "unmet_deliverables": unmet,
            "answer_text": content[:4000],
        }
        return SpecialistOutput(
            role="answer_specialist",
            invocation_id=input_.invocation_id,
            attempt=input_.attempt,
            status="succeeded",
            result=result,
            evidence_ids=list(input_.authorized_evidence_ids),
            requires_review=True,
        )
    except Exception as e:
        return SpecialistOutput(
            role="answer_specialist",
            invocation_id=input_.invocation_id,
            attempt=input_.attempt,
            status="failed",
            error=str(e),
            result=None,
        )


async def reviewer_wrapper(
    input_: SpecialistInput,
    context: WrapperContext,
) -> SpecialistOutput:
    """Wrapper for Reviewer - real counted LLM review call.

    Mirrors the sql/answer specialists: the strict ReviewInput contract (Hash64
    fields, Draft, AnswerInput, scope/controls) is not buildable from a dict task
    in the live path, so the counted reviewer call is issued directly against the
    draft the answer specialist produced. This is what makes the answer->review
    stage actually fire instead of silently crashing into run_review's handler.
    """
    import json as _json
    from uuid import uuid4 as _uuid4

    run_state = context.run_state

    # Locate the draft the answer specialist produced (outcome result type
    # draft_ready) and use its text as the review target.
    draft_id = input_.authorized_evidence_ids[0] if input_.authorized_evidence_ids else None
    draft_text = ""
    if run_state is not None:
        for outcome in getattr(run_state, "outcomes", {}).values():
            res = outcome.result or {}
            if res.get("type") != "draft_ready":
                continue
            if draft_id is not None and res.get("draft_id") != str(draft_id):
                continue
            draft_text = res.get("answer_text") or _json.dumps(res.get("blocks") or [])[:4000]
            break

    question = getattr(run_state, "question", "") or input_.objective
    prompt = (
        "You are an independent reviewer. Decide whether the draft below correctly "
        "and completely answers the question, grounded only in its evidence. "
        "Return ONLY a JSON object: {\"verdict\": \"approved\" | \"rejected\", "
        "\"findings\": [{\"finding_id\": \"F1\", \"category\": \"draft\", "
        "\"explanation\": \"...\"}]}. No prose, no markdown.\n"
        f"Question: {question}\nDraft: {draft_text or '(no draft text available)'}"
    )

    try:
        # Counted, real LLM invocation so the trace records the review step.
        response = await context.model_gateway.complete(
            role="reviewer",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=8192,
            invocation_id=str(input_.invocation_id),
        )
        content = response.content if hasattr(response, "content") else str(response)
        parsed = {}
        try:
            parsed = _json.loads(content)
        except Exception:
            parsed = {}
        verdict = parsed.get("verdict", "rejected")
        findings = parsed.get("findings", [])
        return SpecialistOutput(
            role="reviewer",
            invocation_id=input_.invocation_id,
            attempt=input_.attempt,
            status="succeeded",
            result={
                "type": "assessment",
                "approved": verdict == "approved",
                "verdict": verdict,
                "findings": findings,
                "review_id": str(_uuid4()),
            },
        )
    except Exception as e:
        return SpecialistOutput(
            role="reviewer",
            invocation_id=input_.invocation_id,
            attempt=input_.attempt,
            status="failed",
            error=str(e),
            result=None,
        )


async def clarification_agent_wrapper(
    input_: SpecialistInput,
    context: WrapperContext,
) -> SpecialistOutput:
    """Wrapper for Clarification Agent - calls ModelGateway for real LLM clarification."""
    from querivue_agent.contracts.inputs import ClarificationInput
    from querivue_agent.runtime.prompts import load_prompt

    # Build ClarificationInput
    clarification_input = ClarificationInput(
        issue=input_.objective,
        context={"run_id": str(input_.run_id)},
    )

    try:
        prompt_template = load_prompt("clarification_agent")
        formatted_prompt = prompt_template.format(
            issue=clarification_input.issue,
            context=str(clarification_input.context),
        )

        response = await context.model_gateway.call_model(
            role="clarification",
            messages=[{"role": "user", "content": formatted_prompt}],
            tools=None,
            tool_choice="none",
            system_instruction=None,
            generation_config=None,
            invocation_id=str(input_.invocation_id),
        )

        import json
        content = response.content if hasattr(response, 'content') else str(response)
        parsed = json.loads(content)

        return SpecialistOutput(
            role="clarification_agent",
            invocation_id=input_.invocation_id,
            attempt=input_.attempt,
            status="succeeded",
            result={
                "type": "question_ready",
                "question": parsed.get("question", "Clarification needed?"),
                "suggestions": parsed.get("suggestions", []),
            },
        )
    except Exception as e:
        return SpecialistOutput(
            role="clarification_agent",
            invocation_id=input_.invocation_id,
            attempt=input_.attempt,
            status="failed",
            error=str(e),
            result=None,
        )


def get_specialist_wrapper(role: str) -> SpecialistHandler:
    """Get the wrapper function for a role."""
    wrappers = {
        "sql_specialist": sql_specialist_wrapper,
        "python_specialist": python_specialist_wrapper,
        "answer_specialist": answer_specialist_wrapper,
        "reviewer": reviewer_wrapper,
        "clarification_agent": clarification_agent_wrapper,
    }
    if role not in wrappers:
        raise ValueError(f"No wrapper for role: {role}")
    return wrappers[role]


def get_input_builder(role: str):
    """Get the input builder for a role."""
    builders = {
        "sql_specialist": build_sql_specialist_input,
        "python_specialist": build_python_specialist_input,
        "answer_specialist": build_answer_specialist_input,
        "reviewer": build_reviewer_input,
        "clarification_agent": build_clarification_agent_input,
    }
    if role not in builders:
        raise ValueError(f"No input builder for role: {role}")
    return builders[role]


def validate_specialist_output(
    output: SpecialistOutput,
    expected_role: str,
) -> None:
    """Validate specialist output conforms to contract."""
    if output.role != expected_role:
        raise ValueError(f"Role mismatch: expected {expected_role}, got {output.role}")

    if output.status not in ("succeeded", "blocked", "failed"):
        raise ValueError(f"Invalid status: {output.status}")

    if output.status == "succeeded" and output.result is None:
        raise ValueError("Succeeded output must have result")


async def run_specialist(
    run_state: RunState,
    role: str,
    task: Task,
    action: Any,
    context: WrapperContext,
    attempt: int = 1,
) -> SpecialistOutput:
    """Run a specialist through its wrapper."""
    # Bind the live run state so wrappers that read context.run_state (SQL/answer
    # grounding) see the actual registry/outcomes instead of the None placeholder.
    context.run_state = run_state

    # Build input
    input_builder = get_input_builder(role)
    if role == "sql_specialist":
        specialist_input = input_builder(run_state, task, action, uuid4(), attempt)
    elif role == "python_specialist":
        specialist_input = input_builder(run_state, task, action, uuid4(), attempt)
    elif role == "answer_specialist":
        specialist_input = input_builder(run_state, task, action, uuid4(), attempt)
    elif role == "reviewer":
        specialist_input = input_builder(run_state, task, action, uuid4(), attempt)
    elif role == "clarification_agent":
        specialist_input = input_builder(run_state, task, action, uuid4(), attempt)
    else:
        raise ValueError(f"Unknown role: {role}")

    # Get wrapper
    wrapper = get_specialist_wrapper(role)

    # Execute
    output = await wrapper(specialist_input, context)

    # Validate
    validate_specialist_output(output, role)

    return output
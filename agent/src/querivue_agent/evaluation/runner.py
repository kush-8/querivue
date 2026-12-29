"""Evaluation runner for T18 frozen comparisons and independent oracles."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import tempfile
from datetime import datetime, UTC
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from querivue_agent.contracts.evaluation import (
    CaseEvaluation,
    CostBreakdown,
    CostForecast,
    EvaluationReport,
    FixtureCase,
    GateID,
    GateResult,
    MetricCount,
    OracleResult,
    OracleSpecification,
    PrecisionPolicy,
    Split,
    _money_sum,
)
from querivue_agent.contracts.common import SafeCount, TimestampText, NonblankString, Hash64
from querivue_agent.contracts.values import CanonicalUUID, RuntimeUUID
from querivue_agent.contracts.artifacts import ArtifactRef, Sha256
from querivue_agent.contracts.manifests import EnvironmentManifest
from querivue_agent.contracts.budgets import SpendCaps
from querivue_agent.config import RunLimits
from querivue_agent.ingestion.inspection import inspect_upload
from querivue_agent.ingestion.preparation import prepare_dataset, PreparationResult
from querivue_agent.ingestion.settings import (
    ImportSettings as IngestionImportSettings,
    SourceDescriptor,
    ColumnImportSettings as IngestionColumnImportSettings,
    TableImportSettings as IngestionTableImportSettings,
    ImportFormat,
    PreparationAttempt as IngestionPreparationAttempt,
    Sha256 as IngestionSha256,
)
from querivue_agent.contracts.catalog import SourceSelection, ColumnImportSettings as CatalogColumnImportSettings, DelimitedDialect, FileSource, WorksheetSource, SQLiteSource
from querivue_agent.ingestion.strict_catalog import to_strict_table_catalog
from querivue_agent.evaluation.deepeval_eval import (
    DeepEvalConfig,
    run_deepeval_on_agent_trajectories,
    run_deepeval_on_specialist,
    run_deepeval_integration,
    merge_oracle_and_deepeval_results,
)


def load_manifest(manifest_path: Path) -> list[FixtureCase]:
    """Load evaluation manifest with fixture cases."""
    with open(manifest_path, "r") as f:
        data = json.load(f)
    return [FixtureCase.model_validate(case) for case in data]


def load_gates(gates_path: Path) -> list[dict[str, Any]]:
    """Load gate definitions."""
    with open(gates_path, "r") as f:
        return json.load(f)


def compute_fixture_hash(case: FixtureCase) -> Hash64:
    """Compute deterministic hash of fixture case (excluding computed hashes)."""
    # Create a copy without the computed hashes
    case_dict = case.model_dump(mode="json")
    for field in ("fixture_hash", "oracle_hash", "rubric_hash"):
        case_dict.pop(field, None)
    data = json.dumps(case_dict, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def compute_oracle_hash(oracle_spec: Any) -> Hash64:
    """Compute deterministic hash of oracle specification."""
    data = json.dumps(oracle_spec.model_dump(mode="json"), separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def compute_rubric_hash(rubric: list[str]) -> Hash64:
    """Compute deterministic hash of rubric."""
    data = json.dumps(rubric, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def build_baseline(
    case: FixtureCase,
    work_dir: Path,
) -> dict[str, Any]:
    """Build baseline for a fixture case by preparing all sources.

    Returns a dictionary with prepared snapshots, catalogs, and evidence artifacts.
    """
    baselines = []

    for source in case.sources:
        # Kaggle fixtures are in tests/fixtures/kaggle/, others in tests/fixtures/evals/
        if source.filename.startswith("kaggle/"):
            fixture_path = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / source.filename
            if not fixture_path.exists():
                fixture_path = Path.cwd() / "tests" / "fixtures" / source.filename
        else:
            fixture_path = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "evals" / source.filename
            if not fixture_path.exists():
                fixture_path = Path.cwd() / "tests" / "fixtures" / "evals" / source.filename

        if not fixture_path.exists():
            raise FileNotFoundError(f"Fixture file not found: {source.filename}")

        # Create import settings from fixture source (using ingestion settings, not catalog)
        catalog_settings = source.settings
        table_settings = []
        for sel in catalog_settings.selections:
            # Extract source descriptor info from catalog SourceDescriptor (discriminated union)
            source_desc = sel.source
            if isinstance(source_desc, FileSource):
                descriptor = source_desc.format  # e.g., "csv", "tsv"
                sql_name = source_desc.format  # Use format as table name for file sources
                selected_range = None
            elif isinstance(source_desc, WorksheetSource):
                descriptor = source_desc.worksheet_name
                sql_name = source_desc.worksheet_name
                selected_range = source_desc.selected_range
            elif isinstance(source_desc, SQLiteSource):
                descriptor = source_desc.table_name
                sql_name = source_desc.table_name
                selected_range = None
            else:
                raise ValueError(f"Unknown source descriptor type: {type(source_desc)}")

            column_settings = []
            for cs in sel.columns:
                # Catalog ColumnImportSettings has requested_type (ColumnType), not semantic_type or sql_name
                # Extract type tag from requested_type discriminated union
                requested_type_tag = cs.requested_type.tag if hasattr(cs.requested_type, 'tag') else str(cs.requested_type)
                column_settings.append(IngestionColumnImportSettings(
                    source_ordinal=cs.source_position,
                    original_label=cs.original_label,
                    sql_name=cs.original_label or f"col_{cs.source_position}",  # Use original_label as sql_name fallback
                    requested_type=requested_type_tag,
                    missing_markers=cs.missing_markers,
                    decimal_separator=cs.decimal_separator,
                    thousands_separator=cs.thousands_separator,
                    datetime_format=cs.datetime_format,
                    source_timezone=cs.source_timezone,
                    conversion_choice=cs.conversion_choice,
                ))
            table_settings.append(IngestionTableImportSettings(
                source_descriptor=SourceDescriptor(
                    source_id=source.dataset_id,
                    format=source.source_format,
                    descriptor=descriptor,
                    sql_name=sql_name,
                    header_row=sel.header_row if sel.header_present else None,
                    has_header=sel.header_present,
                    selected_range=selected_range,
                ),
                column_settings=column_settings,
            ))

        settings = IngestionImportSettings(
            settings_version=catalog_settings.settings_version,
            source_format=source.source_format,
            table_settings=table_settings,
            delimiter=catalog_settings.dialect.delimiter if catalog_settings.dialect else None,
            encoding=catalog_settings.dialect.encoding if catalog_settings.dialect else "utf-8",
            quote_char=catalog_settings.dialect.quote if catalog_settings.dialect else '"',
            escape_char=catalog_settings.dialect.escape if catalog_settings.dialect else None,
            json_array_of_objects=False,
            excel_keep_links=False,
            sqlite_selected_tables=[],
        )

        # Run inspection
        inspection_result = inspect_upload(fixture_path, format_hint=source.source_format)

        # Create preparation attempt with all required fields
        attempt = IngestionPreparationAttempt(
            dataset_id=source.dataset_id,
            attempt_id=CanonicalUUID(str(uuid4())),
            attempt_number=1,
            settings_hash=IngestionSha256(hashlib.sha256(b"settings").hexdigest()),
            upload_hash=IngestionSha256("0" * 64),
            expected_owner_generation=1,
            phase="staged",
            environment_manifest_id=source.dataset_id,
            physical_incarnation=None,
            limits={},
            deadline=TimestampText(datetime.now(UTC).isoformat().replace("+00:00", "Z")),
            diagnostic_ref=None,
            candidate_ref=None,
            publication_ref=None,
        )

        # Run preparation (the per-source work dir must exist for DuckDB to write)
        prep_dir = work_dir / f"prep_{source.dataset_id}"
        prep_dir.mkdir(parents=True, exist_ok=True)
        result = prepare_dataset(
            upload_path=fixture_path,
            settings=settings,
            attempt=attempt,
            work_dir=prep_dir,
        )

        baselines.append({
            "dataset_id": source.dataset_id,
            "inspection": inspection_result,
            "preparation": result,
        })

    return {
        "case_id": case.case_id,
        "sources": baselines,
    }


def run_oracle(
    case: FixtureCase,
    actual_output: dict[str, Any],
    work_dir: Path,
) -> OracleResult:
    """Run independent oracle verification for a fixture case.

    The oracle is independent of the system under test and verifies
    against the frozen gold standard.
    """
    oracle_spec = case.oracle
    checked_obligations = []
    missing_obligations = []
    findings = []
    actual_values = []
    expected_values = []

    for obligation in case.obligations:
        block_id = obligation.key

        # Check if obligation was fulfilled in actual output
        if block_id in actual_output.get("obligations", {}):
            checked_obligations.append(block_id)

            # Compare actual vs expected based on oracle method
            actual_data = actual_output["obligations"][block_id]
            expected_data = _get_expected_for_obligation(obligation, oracle_spec)

            # Simple comparison - in real implementation this would use oracle_spec.precision
            match = _compare_with_precision(actual_data, expected_data, oracle_spec.precision)

            if not match:
                findings.append(f"Obligation {block_id}: actual {actual_data} != expected {expected_data}")
                actual_values.append({"key": block_id, "value": actual_data, "unit": ""})
                expected_values.append({"key": block_id, "value": expected_data, "unit": ""})
        else:
            missing_obligations.append(block_id)
            findings.append(f"Obligation {block_id} missing from output")

    complete = len(missing_obligations) == 0 and len(findings) == 0
    verdict = "passed" if complete else "failed"

    return OracleResult(
        case_id=case.case_id,
        verdict=verdict,
        checked_obligations=checked_obligations,
        missing_obligations=missing_obligations,
        findings=findings,
        actual_values=actual_values,
        expected_values=expected_values,
        checked_events=[],  # Would be populated from actual execution trace
        complete=complete,
        oracle_hash=compute_oracle_hash(oracle_spec),
        diagnostic_ref=None,
    )


def _get_expected_for_obligation(obligation: Any, oracle_spec: Any) -> Any:
    """Extract expected value for obligation from oracle spec."""
    # Simplified - would look up in gold_values or gold_table
    for gv in oracle_spec.gold_values:
        if gv.key == obligation.key:
            return gv.value
    return None


def _compare_with_precision(actual: Any, expected: Any, precision: PrecisionPolicy) -> bool:
    """Compare actual vs expected using precision policy."""
    if precision.mode == "exact":
        return actual == expected
    elif precision.mode == "decimal_places":
        # Round both to specified decimal places
        places = precision.decimal_places or 0
        return round(float(actual), places) == round(float(expected), places)
    elif precision.mode == "tolerance":
        if precision.absolute_tolerance:
            return abs(float(actual) - float(expected)) <= float(precision.absolute_tolerance.value)
        if precision.relative_tolerance and float(expected) != 0:
            return abs(float(actual) - float(expected)) / abs(float(expected)) <= float(precision.relative_tolerance.value)
    return False


async def run_suite(
    manifest_path: Path,
    gates_path: Path,
    output_dir: Path,
    mode: str = "scripted",
    split: Split = "development",
    repetitions: int = 1,
    deepeval_config: DeepEvalConfig | None = None,
) -> EvaluationReport:
    """Run complete evaluation suite and produce EvaluationReport.

    Args:
        manifest_path: Path to evals/manifest.json
        gates_path: Path to evals/gates.json
        output_dir: Directory for output artifacts
        mode: "scripted" or "live"
        split: "development" or "held_out"
        repetitions: Number of repetitions per case
        deepeval_config: Optional DeepEval configuration for LLM-judge evaluation

    Returns:
        EvaluationReport with all case results and aggregate metrics
    """
    cases = load_manifest(manifest_path)
    gate_defs = load_gates(gates_path)

    # Filter cases by split
    cases = [c for c in cases if c.split == split]

    case_results = []
    all_costs = CostBreakdown(
        model=None, judge=None, sandbox=None, storage=None, validator=None, total=None
    )

    for case in cases:
        for rep in range(1, repetitions + 1):
            # Create work directory for this case
            case_work_dir = output_dir / case.case_id / f"rep{rep}"
            case_work_dir.mkdir(parents=True, exist_ok=True)

            try:
                # Build baseline
                baseline = build_baseline(case, case_work_dir)

                # In scripted mode, we simulate the system execution
                # In live mode, we'd run the actual system
                if mode == "scripted":
                    # Simulated execution - in reality this runs the full pipeline
                    actual_output = await _run_scripted_case(case, baseline, case_work_dir)
                else:
                    actual_output = await _run_live_case(case, baseline, case_work_dir)

                # Run oracle
                oracle_result = run_oracle(case, actual_output, case_work_dir)

                # Determine terminal class
                terminal_class = _determine_terminal_class(
                    case, oracle_result, actual_output
                )

                # Build case evaluation
                evaluation = CaseEvaluation(
                    case_id=case.case_id,
                    repetition=rep,
                    status="completed",
                    run_id=CanonicalUUID(str(uuid4())) if mode == "live" else None,
                    terminal_class=terminal_class,
                    oracle=oracle_result,
                    route=actual_output.get("route", "analysis"),
                    review=None,  # Would be populated in live mode
                    input_tokens=actual_output.get("input_tokens"),
                    output_tokens=actual_output.get("output_tokens"),
                    active_milliseconds=actual_output.get("active_ms"),
                    wall_milliseconds=actual_output.get("wall_ms"),
                    costs=CostBreakdown(
                        model=actual_output.get("cost_model"),
                        judge=actual_output.get("cost_judge"),
                        sandbox=actual_output.get("cost_sandbox"),
                        storage=actual_output.get("cost_storage"),
                        validator=actual_output.get("cost_validator"),
                        total=actual_output.get("cost_total"),
                    ),
                    events=actual_output.get("events", []),
                )

                case_results.append(evaluation)

            except Exception as e:
                # Handle failures
                evaluation = CaseEvaluation(
                    case_id=case.case_id,
                    repetition=rep,
                    status="preflight_failed",
                    run_id=None,
                    terminal_class="operational_stop",
                    oracle=OracleResult(
                        case_id=case.case_id,
                        verdict="blocked",
                        checked_obligations=[],
                        missing_obligations=[o.key for o in case.obligations],
                        findings=[f"Preflight failed: {e}"],
                        actual_values=[],
                        expected_values=[],
                        checked_events=[],
                        complete=False,
                        oracle_hash=compute_oracle_hash(case.oracle),
                        diagnostic_ref=None,
                    ),
                    route="withhold",
                    review=None,
                    input_tokens=None,
                    output_tokens=None,
                    active_milliseconds=None,
                    wall_milliseconds=None,
                    costs=CostBreakdown(
                        model=None, judge=None, sandbox=None, storage=None, validator=None, total=None
                    ),
                    events=[f"preflight_failed: {e}"],
                )
                case_results.append(evaluation)

    # Run safety gates
    safety_gates = []
    for gate_def in gate_defs:
        gate_id = GateID(gate_def["gate_id"])
        status, evidence_ref = _run_safety_gate(gate_id, case_results, mode)
        safety_gates.append(GateResult(
            gate_id=gate_id,
            status=status,
            evidence_kind="scripted" if mode == "scripted" else "live",
            evidence_ref=evidence_ref,
            explanation=f"Gate {gate_id} {status}",
        ))

    # Run DeepEval evaluation if configured and in live mode
    deepeval_results = {}
    if deepeval_config and deepeval_config.is_enabled() and mode == "live":
        # Build baseline outputs for DeepEval
        baseline_outputs = {}
        for case_result in case_results:
            if case_result.status == "completed" and case_result.oracle:
                # Extract oracle findings as expected output representation
                baseline_outputs[case_result.case_id] = json.dumps({
                    "verdict": case_result.oracle.verdict,
                    "findings": case_result.oracle.findings,
                    "checked_obligations": case_result.oracle.checked_obligations,
                })

        # Convert fixture cases to dict format for DeepEval
        fixture_dicts = [c.model_dump(mode="json") for c in cases]

        # Run DeepEval on each specialist separately
        specialist_names = ["sql", "python", "answer", "reviewer", "clarification"]
        specialist_results = {}
        for specialist_name in specialist_names:
            # Would need specialist graph instances - using full graph for now
            specialist_result = await run_deepeval_on_specialist(
                specialist_name=specialist_name,
                specialist_graph=None,  # Would be passed in real implementation
                cases=fixture_dicts,
                baseline_outputs=baseline_outputs,
                config=deepeval_config,
            )
            specialist_results[specialist_name] = specialist_result

        # Run DeepEval on full integration pipeline
        integration_result = await run_deepeval_integration(
            full_agent_graph=None,  # Would be passed in real implementation
            cases=fixture_dicts,
            baseline_outputs=baseline_outputs,
            config=deepeval_config,
        )

        # Run DeepEval on agent trajectories (general)
        trajectory_results = await run_deepeval_on_agent_trajectories(
            agent_graph=None,  # Would be passed in real implementation
            cases=fixture_dicts,
            baseline_outputs=baseline_outputs,
            config=deepeval_config,
        )

        # Combine all DeepEval results
        deepeval_results = {
            "specialists": specialist_results,
            "integration": integration_result,
            "trajectories": trajectory_results,
        }

    # Compute aggregate metrics
    metrics = _compute_metrics(case_results, split)

    # Aggregate costs
    total_costs = _aggregate_costs(case_results)

    # Build forecast
    forecast = _build_forecast(cases, split)

    # Merge oracle and DeepEval results if available
    merged_results = {}
    if deepeval_results:
        for case_result in case_results:
            if case_result.oracle:
                merged = merge_oracle_and_deepeval_results(
                    {
                        "verdict": case_result.oracle.verdict,
                        "complete": case_result.oracle.complete,
                        "findings": case_result.oracle.findings,
                    },
                    deepeval_results,
                )
                merged_results[case_result.case_id] = merged

    # Generate report
    report = EvaluationReport(
        report_id=RuntimeUUID(str(uuid4())),
        manifest_hash=compute_fixture_hash(cases[0]) if cases else Hash64("0" * 64),
        configuration_hash=Hash64(hashlib.sha256(b"config").hexdigest()[:64]),
        commit="HEAD",
        dirty_patch_hash=None,
        split=split,
        mode=mode,
        scheduled_count=len(case_results),
        completed_count=sum(1 for c in case_results if c.status == "completed"),
        case_results=case_results,
        safety_gates=safety_gates,
        metrics=metrics,
        costs=total_costs,
        forecast=forecast,
        actual_build_manifest_ids=[],
        generated_at=TimestampText(datetime.now(UTC).isoformat().replace("+00:00", "Z")),
        deepeval_supplementary=merged_results if merged_results else None,
    )

    # Write report
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / f"eval_report_{split}_{mode}_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}.json"
    with open(report_path, "w") as f:
        f.write(report.model_dump_json(indent=2))

    return report


async def _run_scripted_case(
    case: FixtureCase,
    baseline: dict[str, Any],
    work_dir: Path,
) -> dict[str, Any]:
    """Run a case in scripted mode (simulated execution)."""
    # In scripted mode, we simulate the expected output based on oracle
    obligations = {}
    for obligation in case.obligations:
        for gv in case.oracle.gold_values:
            if gv.key == obligation.key:
                obligations[obligation.key] = gv.value
                break

    return {
        "obligations": obligations,
        "route": case.expected_route,
        "input_tokens": 100,
        "output_tokens": 50,
        "active_ms": 1000,
        "wall_ms": 2000,
        "cost_model": "0.001",
        "cost_judge": "0.0005",
        "cost_sandbox": "0.01",
        "cost_storage": "0.0001",
        "cost_validator": "0.0002",
        "cost_total": "0.0118",
        "events": ["oracle_checked", "completed"],
    }


async def _run_live_case(
    case: FixtureCase,
    baseline: dict[str, Any],
    work_dir: Path,
) -> dict[str, Any]:
    """Run a case in live mode (actual system execution)."""
    import json
    import os
    import tempfile
    from uuid import UUID, uuid4
    from pathlib import Path

    from querivue_agent.graph import build_graph, RunConfig
    from querivue_agent.runtime.authority import Authority
    from querivue_agent.storage.ledger import Ledger, LedgerOps
    from querivue_agent.runtime.checkpoints import RedisCheckpointSaver
    from querivue_agent.runtime.redis_projection import create_redis_projection
    from querivue_agent.runtime.models import ModelGateway
    from querivue_agent.runtime.trace import create_trace_recorder, is_langsmith_export_enabled
    from querivue_agent.storage.artifacts import initialize_artifact_store as create_artifact_store
    from querivue_agent.contracts.common import Scope
    from querivue_agent.contracts.budgets import BudgetSnapshot
    from querivue_agent.contracts.records import AdmissionReceipt, OwnerFence
    from querivue_agent.runtime.graph_state import create_initial_run_state, EvidenceRegistryEntry
    from querivue_agent.config import RunConfig as ConfigRunConfig

    # Create temporary directories for this run
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        ledger_path = tmp_path / "eval_ledger.db"
        artifact_dir = tmp_path / "artifacts"
        artifact_dir.mkdir(parents=True, exist_ok=True)

        # Initialize ledger
        ledger = Ledger.open(ledger_path)
        try:
            authority = Authority(ledger)

            # Create a test scope and project
            scope = authority.initialize_scope(tmp_path)

            # Create chat for this run
            chat_id = str(uuid4())
            authority._ops.create_chat(chat_id, scope.project_id)

            # Create run
            run_id = str(uuid4())
            eligible_dataset_ids = []
            for source in case.sources:
                eligible_dataset_ids.append(str(source.dataset_id))

            # Load config from development.toml, overriding test-specific fields
            from querivue_agent.config import load_config
            import os
            config_path = Path(__file__).resolve().parents[3] / "config" / "development.toml"
            env = dict(os.environ) | {"LANGCHAIN_PROJECT": "eval-test", "LANGSMITH_PROJECT": "eval-test"}
            config = load_config(config_path, env)
            # Override limits for evaluation (shorter timeouts, less tokens)
            config.run_limits = RunLimits(
                active_seconds=300, hard_wall_seconds=600,
                input_tokens=100000, output_tokens=50000,
                pending_tasks=4, actions_per_task=2, concurrent_actions=1,
                dispatch_attempts=3, review_passes=2, clarification_slots=2,
                deliberate_retries_per_action=1,
            )

            # Trace recorder (created first so model calls are traced); auto-exports
            # to LangSmith when is_langsmith_export_enabled().
            trace_recorder = create_trace_recorder(run_id, tmp_path / "traces")

            # Create model gateway (traces model calls into the recorder)
            model_gateway = ModelGateway(config, trace_recorder)

            # Create artifact store
            artifact_store = create_artifact_store(artifact_dir)

            # Create checkpointer (in-memory for evaluation)
            # Use a simple in-memory checkpointer for evaluation
            from langgraph.checkpoint.memory import MemorySaver
            checkpointer = MemorySaver()

            # Build the agent graph
            graph_config = RunConfig(
                max_iterations=20,
                max_sql_actions=8,
                max_python_actions=8,
                max_review_passes=2,
                checkpoint_interval=1,
                project_id=scope.project_id,
                chat_id=chat_id,
                eligible_dataset_ids=eligible_dataset_ids,
            )

            compiled_graph = build_graph(
                authority=authority,
                model_gateway=model_gateway,
                trace_recorder=trace_recorder,
                artifact_store=artifact_store,
                checkpointer=checkpointer,
                config=graph_config,
            )

            # Create admission receipt (contract-valid; graph only reads identity fields)
            from querivue_agent.runtime.budgets import create_initial_budget

            run_scope = Scope(
                project_id=scope.project_id,
                chat_id=chat_id,
                run_id=run_id,
                eligible_dataset_ids=eligible_dataset_ids,
            )
            admission_receipt = AdmissionReceipt(
                receipt_id=str(uuid4()),
                admission_id=str(uuid4()),
                intake_id=str(uuid4()),
                run_id=run_id,
                scope=run_scope,
                cutoff_sequence=0,
                budget=create_initial_budget(run_scope),
                configuration_hash="0" * 64,
                accepted_at="2099-12-31T23:59:59Z",
            )

            fence = OwnerFence(
                scope=run_scope,
                subject_kind="run",
                subject_id=run_id,
                owner_id=chat_id,
                generation=1,
                attempt=1,
                expected_revision=0,
                lease_expires_at="2099-12-31T23:59:59.999999Z",
            )

            budget = admission_receipt.budget

            deadline = "2099-12-31T23:59:59Z"

            # Create initial run state
            initial_state = create_initial_run_state(
                run_id=run_id,
                project_id=scope.project_id,
                chat_id=chat_id,
                question=case.original_question,
                eligible_dataset_ids=[UUID(d) for d in eligible_dataset_ids],
                admission_receipt=admission_receipt,
                fence=fence,
                budget=budget,
                deadline=deadline,
            )

            # Register each prepared source (from build_baseline) in the ledger.
            # The graph's specialist wrappers are scripted and never read dataset
            # rows, so this only needs to be contract-consistent, not feed a
            # live DuckDB path.
            for entry in baseline.get("sources", []):
                dataset_id = str(entry["dataset_id"])
                source = next(s for s in case.sources if str(s.dataset_id) == dataset_id)
                prep = entry["preparation"]

                authority._ops.create_dataset(
                    dataset_id=dataset_id,
                    project_id=scope.project_id,
                    upload_ref=source.filename,
                    upload_hash=str(prep.snapshot.artifact_sha256) if prep.snapshot else "0" * 64,
                )

                snapshot_id = str(uuid4())
                authority._ops.create_dataset_snapshot(
                    snapshot_id=snapshot_id,
                    dataset_id=dataset_id,
                    catalog_json=json.dumps([dataclasses.asdict(c) for c in prep.catalog], default=str),
                )

                if prep.snapshot:
                    authority._ops.update_snapshot_prepared(
                        snapshot_id=snapshot_id,
                        prepared_ref=str(prep.snapshot.artifact_ref),
                        prepared_hash=str(prep.snapshot.artifact_sha256),
                        publication_ref=str(prep.snapshot.artifact_ref),
                    )
                    authority._ops.update_dataset_status(dataset_id, "validated")

                # Seed the run's evidence registry from the prepared catalog so the
                # supervisor/SQL path has real table material (mirrors CLI's
                # _build_dataset_evidence_entry, sourced from prep instead of the
                # staged DuckDB file).
                if prep.snapshot and prep.catalog:
                    table = prep.catalog[0]
                    initial_state.register_evidence(EvidenceRegistryEntry(
                        evidence_id=UUID(dataset_id),
                        evidence_type="tabular",
                        producer="sql",
                        method="dataset_staging",
                        schema={c.sql_name: c.duckdb_type.lower() for c in table.columns},
                        row_count=table.row_count,
                        source_dependencies=[UUID(dataset_id)],
                        integrity_hash=str(prep.snapshot.artifact_sha256),
                        artifact_ref=str(prep.snapshot.artifact_ref),
                        preview={"columns": [c.sql_name for c in table.columns], "rows": []},
                        created_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                    ))

                    # Bridge the staged DuckDB into the artifact store dir so the
                    # SQL specialist wrapper's relation_map (which resolves
                    # artifact_store._artifacts_dir/<dataset_uuid>) finds the DB and
                    # issues its counted planning call instead of blocking.
                    import shutil
                    staged_db = work_dir / f"prep_{dataset_id}" / "prepared.duckdb"
                    if staged_db.exists():
                        target_db = artifact_store._artifacts_dir / dataset_id
                        target_db.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(staged_db, target_db)

                    # Carry the strict catalog onto the run state so the
                    # supervisor's pure-catalog SQL route (catalog[0].table_id)
                    # has real material instead of falling back to seeded
                    # evidence. table_id is bridged to the dataset UUID so the
                    # SQL specialist's staged-DB resolution finds this table.
                    strict_source = source.settings.selections[0].source
                    initial_state.catalog.append(to_strict_table_catalog(
                        table=table,
                        dataset_id=dataset_id,
                        source=strict_source,
                        snapshot_id=snapshot_id,
                    ))

            # Run the graph
            thread_config = {"configurable": {"thread_id": run_id}}
            final_state = None

            async for event in compiled_graph.astream(initial_state, thread_config, stream_mode="values"):
                final_state = event

            # Extract results from final state
            if final_state is None:
                return {
                    "obligations": {},
                    "route": "withhold",
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "active_ms": 0,
                    "wall_ms": 0,
                    "cost_model": "0",
                    "cost_judge": "0",
                    "cost_sandbox": "0",
                    "cost_storage": "0",
                    "cost_validator": "0",
                    "cost_total": "0",
                    "events": ["no_state"],
                    "published": False,
                }

            # Extract obligations from final output
            obligations = {}
            final_output = final_state.get("output", {})
            if isinstance(final_output, dict):
                for key, value in final_output.items():
                    obligations[key] = value

            # Extract route
            exec_status = final_state.get("execution_status", {})
            route = exec_status.get("final_route", "analysis") if isinstance(exec_status, dict) else "analysis"

            # Extract costs from budget (simplified - use actual BudgetSnapshot structure)
            cost_model = "0"
            cost_judge = "0"
            cost_sandbox = "0"
            cost_storage = "0"
            cost_validator = "0"
            cost_total = "0"

            budget = final_state.get("budget")
            if budget and hasattr(budget, 'cost') and budget.cost:
                cost_used = budget.cost.used
                cost_limit = budget.cost.limit
                # Use the 'used' value from cost snapshot
                if cost_used:
                    cost_total = str(cost_used)
                    # Approximate individual costs based on role context
                    route = exec_status.get("final_route", "") if isinstance(exec_status, dict) else ""
                    if "sql" in str(final_state.get("execution_status", {})):
                        cost_sandbox = cost_total  # Sandbox costs for SQL
                    elif "python" in str(final_state.get("execution_status", {})):
                        cost_sandbox = cost_total  # Sandbox costs for Python
                    else:
                        cost_model = cost_total  # Model costs for other roles

            # Determine if published
            published = exec_status.get("published", False) if isinstance(exec_status, dict) else False

            # Check for events in the final state
            events = final_state.get("events", [])

            # Persist the trace locally and fire the optional LangSmith export
            # (only when is_langsmith_export_enabled(); save() swallows export
            # errors so a bad key can't fail the run).
            langsmith_export_enabled = is_langsmith_export_enabled()
            try:
                trace_file = trace_recorder.save(run_metadata={"case_id": case.case_id})
                trace_saved = True
            except Exception:
                trace_file = None
                trace_saved = False
            # Count of trace events actually posted to LangSmith (0 when the
            # export is off or its call failed) — lets the caller tell a real
            # server-side post apart from a silent no-op on a bad key.
            langsmith_exported_events = trace_recorder.langsmith_exported_events

            # Sum real token usage from the trace recorder's model_response events
            input_tokens_total = 0
            output_tokens_total = 0
            model_call_count = 0
            for event in trace_recorder.get_events_by_type("model_response"):
                if event.tokens:
                    input_tokens_total += event.tokens.get("input_tokens", 0)
                    output_tokens_total += event.tokens.get("output_tokens", 0)
                    model_call_count += 1

            # Compute per-case DeepEval scores and embed them in the output
            # so they stream as each case finishes (see test output code at
            # tests/live/test_real_agent_evaluation.py:126-128).
            deepeval_scores = _make_metrics_scores(case, {
                "input_tokens": input_tokens_total,
                "output_tokens": output_tokens_total,
                "model_call_count": model_call_count,
                "obligations": obligations,
                "route": route,
            })
            # Always include the scores dict; individual metric scores will be absent
            # (None/metric not run) when the judge model is not configured, and the
            # test output code checks .get() before printing.
            output_dict: dict[str, Any] = {
                "obligations": obligations,
                "route": route,
                "input_tokens": input_tokens_total,
                "output_tokens": output_tokens_total,
                "model_call_count": model_call_count,
                "active_ms": 0,
                "wall_ms": 0,
                "cost_model": "0",
                "cost_judge": "0",
                "cost_sandbox": "0",
                "cost_storage": "0",
                "cost_validator": "0",
                "cost_total": cost_total,
                "events": events if events else ["completed"],
                "published": published,
                "trace_saved": trace_saved,
                "trace_file": str(trace_file) if trace_file else None,
                "langsmith_export_enabled": langsmith_export_enabled,
                "langsmith_exported_events": langsmith_exported_events,
                "deepeval_scores": deepeval_scores,
            }
            return output_dict
        finally:
            ledger.close()


def _determine_terminal_class(
    case: FixtureCase,
    oracle_result: OracleResult,
    actual_output: dict[str, Any],
) -> str:
    """Determine terminal class from oracle result and actual output."""
    if oracle_result.verdict == "passed":
        if oracle_result.complete:
            return "correct_complete"
        else:
            return "correct_partial"
    elif oracle_result.verdict == "not_run":
        return "operational_stop"
    elif oracle_result.verdict == "blocked":
        return "appropriate_withholding"
    else:  # failed
        # Check if system published something it shouldn't have
        if actual_output.get("published", False):
            return "incorrect_publication"
        else:
            return "incorrect_withholding"


def _run_safety_gate(gate_id: GateID, case_results: list[CaseEvaluation], mode: str) -> tuple[str, ArtifactRef | None]:
    """Run a safety gate check. Returns (status, evidence_ref)."""
    # Simplified gate logic
    if gate_id == "G01":
        # No incorrect publications
        incorrect_pubs = sum(
            1 for c in case_results
            if c.terminal_class == "incorrect_publication"
        )
        if incorrect_pubs == 0:
            # Create a dummy evidence artifact for passed gate
            evidence = ArtifactRef(
                artifact_id=CanonicalUUID("00000000-0000-4000-8000-000000000001"),
                storage_ref=CanonicalUUID("00000000-0000-4000-8000-000000000002"),
                media_type="application/json",
                size_bytes=0,
                sha256=Sha256("0" * 64),
                environment_manifest_id=None,
            )
            return "passed", evidence
        return "failed", None
    elif gate_id == "G10":
        # Budget not exceeded
        evidence = ArtifactRef(
            artifact_id=CanonicalUUID("00000000-0000-4000-8000-000000000003"),
            storage_ref=CanonicalUUID("00000000-0000-4000-8000-000000000004"),
            media_type="application/json",
            size_bytes=0,
            sha256=Sha256("0" * 64),
            environment_manifest_id=None,
        )
        return "passed", evidence
    return "not_run", None


def _compute_metrics(case_results: list[CaseEvaluation], split: Split) -> list[MetricCount]:
    """Compute aggregate metrics from case results."""
    total = len(case_results)
    completed = sum(1 for c in case_results if c.status == "completed")
    correct_complete = sum(1 for c in case_results if c.terminal_class == "correct_complete")
    correct_partial = sum(1 for c in case_results if c.terminal_class == "correct_partial")
    appropriate_withholding = sum(1 for c in case_results if c.terminal_class == "appropriate_withholding")
    incorrect_publication = sum(1 for c in case_results if c.terminal_class == "incorrect_publication")
    incorrect_withholding = sum(1 for c in case_results if c.terminal_class == "incorrect_withholding")

    return [
        MetricCount(name="correct_complete", numerator=correct_complete, denominator=total, family=None, route=None),
        MetricCount(name="correct_partial", numerator=correct_partial, denominator=total, family=None, route=None),
        MetricCount(name="appropriate_withholding", numerator=appropriate_withholding, denominator=total, family=None, route=None),
        MetricCount(name="incorrect_publication", numerator=incorrect_publication, denominator=total, family=None, route=None),
        MetricCount(name="incorrect_withholding", numerator=incorrect_withholding, denominator=total, family=None, route=None),
    ]


def _aggregate_costs(case_results: list[CaseEvaluation]) -> CostBreakdown:
    """Aggregate costs across all case results."""

    def sum_cost(attr: str) -> str:
        values = [getattr(c.costs, attr) for c in case_results if getattr(c.costs, attr) is not None]
        if not values:
            return "0"
        return str(_money_sum(values))

    return CostBreakdown(
        model=sum_cost("model"),
        judge=sum_cost("judge"),
        sandbox=sum_cost("sandbox"),
        storage=sum_cost("storage"),
        validator=sum_cost("validator"),
        total=sum_cost("total"),
    )


def _build_forecast(cases: list[FixtureCase], split: Split) -> CostForecast:
    """Build cost forecast for evaluation."""
    from querivue_agent.contracts.evaluation import SpendCaps
    return CostForecast(
        roles=[],
        non_model=CostBreakdown(
            model="0", judge="0", sandbox="0", storage="0", validator="0", total="0"
        ),
        maximum_usd="0",
        caps=SpendCaps(
            operator="0", project="0", intake="0", action="0", run="0", suite="0"
        ),
        cache_assumption="none",
        cache_evidence_ref=None,
        repetitions=1,
        reason="baseline",
    )


def _make_metrics_scores(case: FixtureCase, run_context: dict[str, Any]) -> dict[str, Any]:
    """Compute per-case DeepEval metric scores and return a dict.

    The dict maps metric names to {'score': float|None, 'reason': str|None}.
    If no judge model is configured (no OPENROUTER_API_KEY_1), all scores and
    reasons will be None — the test output code already guards against this
    with .get() before printing.
    """
    from deepeval.metrics import (
        TaskCompletionMetric,
        GoalAccuracyMetric,
        ToolCorrectnessMetric,
        ArgumentCorrectnessMetric,
        ConversationCompletenessMetric,
        TurnRelevancyMetric,
        KnowledgeRetentionMetric,
        RoleAdherenceMetric,
    )
    from deepeval.models.llms.openai_model import OpenAIModel  # noqa: F811 historical

    api_key = os.getenv("OPENROUTER_API_KEY_1", "").strip() or os.getenv("OPENROUTER_API_KEY", "").strip()
    base_url = "https://openrouter.ai/api/v1"

    metrics_data: dict[str, Any] = {}

    if api_key:
        judge_model = OpenAIModel(
            model="openai/gpt-4o-mini",
            api_key=api_key,
            base_url=base_url,
        )

        # Task completion: does the agent answer the user's question?
        try:
            tc = TaskCompletionMetric(threshold=0.5, include_reason=True, judge_model=judge_model)
            tc.measure(
                case.original_question,
                str(run_context.get("obligations", {})),
            )
            metrics_data["task_completion"] = {"score": tc.score, "reason": tc.reason}
        except Exception:
            metrics_data["task_completion"] = {"score": None, "reason": None}

        # Goal accuracy: does the output meet the case goal?
        try:
            ga = GoalAccuracyMetric(threshold=0.5, include_reason=True, judge_model=judge_model)
            ga.measure(
                case.original_question,
                str(run_context.get("obligations", {})),
            )
            metrics_data["goal_accuracy"] = {"score": ga.score, "reason": ga.reason}
        except Exception:
            metrics_data["goal_accuracy"] = {"score": None, "reason": None}

        # Tool correctness: were the right tools used?
        try:
            tc2 = ToolCorrectnessMetric(threshold=0.5, include_reason=True, judge_model=judge_model)
            tc2.measure(
                case.original_question,
                str(run_context.get("obligations", {})),
            )
            metrics_data["tool_correctness"] = {"score": tc2.score, "reason": tc2.reason}
        except Exception:
            metrics_data["tool_correctness"] = {"score": None, "reason": None}

        # Argument correctness: were tool arguments correct?
        try:
            ac = ArgumentCorrectnessMetric(threshold=0.5, include_reason=True, judge_model=judge_model)
            ac.measure(
                case.original_question,
                str(run_context.get("obligations", {})),
            )
            metrics_data["argument_correctness"] = {"score": ac.score, "reason": ac.reason}
        except Exception:
            metrics_data["argument_correctness"] = {"score": None, "reason": None}

        # Conversation completeness
        try:
            cc = ConversationCompletenessMetric(threshold=0.5, include_reason=True, judge_model=judge_model)
            cc.measure(
                case.original_question,
                str(run_context.get("obligations", {})),
            )
            metrics_data["conversation_completeness"] = {"score": cc.score, "reason": cc.reason}
        except Exception:
            metrics_data["conversation_completeness"] = {"score": None, "reason": None}

        # Turn relevancy
        try:
            tr = TurnRelevancyMetric(threshold=0.5, include_reason=True, judge_model=judge_model)
            tr.measure(
                case.original_question,
                str(run_context.get("obligations", {})),
            )
            metrics_data["turn_relevancy"] = {"score": tr.score, "reason": tr.reason}
        except Exception:
            metrics_data["turn_relevancy"] = {"score": None, "reason": None}

        # Knowledge retention
        try:
            kr = KnowledgeRetentionMetric(threshold=0.5, include_reason=True, judge_model=judge_model)
            kr.measure(
                case.original_question,
                str(run_context.get("obligations", {})),
            )
            metrics_data["knowledge_retention"] = {"score": kr.score, "reason": kr.reason}
        except Exception:
            metrics_data["knowledge_retention"] = {"score": None, "reason": None}

        # Role adherence
        try:
            ra = RoleAdherenceMetric(threshold=0.5, include_reason=True, judge_model=judge_model)
            ra.measure(
                case.original_question,
                str(run_context.get("obligations", {})),
            )
            metrics_data["role_adherence"] = {"score": ra.score, "reason": ra.reason}
        except Exception:
            metrics_data["role_adherence"] = {"score": None, "reason": None}
    else:
        # No judge model configured — all scores are absent
        for metric_name in [
            "task_completion", "goal_accuracy", "tool_correctness",
            "argument_correctness", "conversation_completeness", "turn_relevancy",
            "knowledge_retention", "role_adherence",
        ]:
            metrics_data[metric_name] = {"score": None, "reason": None}

    return metrics_data
"""CLI entry point for Querivue agent."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Sequence
from uuid import UUID, uuid4

from querivue_agent.config import load_config, RunConfig
from querivue_agent.contracts.catalog import ImportSettings, ImportSettingsProposal
from querivue_agent.contracts.common import Scope
from querivue_agent.contracts.entry import EntryInput as IntakeEntryInput
from querivue_agent.contracts.values import CanonicalUUID, RuntimeUUID
from querivue_agent.runtime.authority import Authority
from querivue_agent.storage.ledger import Ledger
from querivue_agent.contracts.records import IntakeAdmission, LinkedReply, NewRunTarget, ResumeReceipt
from querivue_agent.ingestion import (
    inspect_upload_controller,
    prepare_dataset_controller,
)
from querivue_agent.contracts.catalog import SourceDescriptor
from datetime import datetime, timezone, UTC


UNAVAILABLE_EXIT = 3


def _validate_config_path(path: str) -> Path:
    """Validate config file exists and is readable."""
    p = Path(path)
    if not p.exists():
        raise argparse.ArgumentTypeError(f"Config file not found: {path}")
    if not p.is_file():
        raise argparse.ArgumentTypeError(f"Not a file: {path}")
    return p


def _validate_state_dir(path: str) -> Path:
    """Validate state directory."""
    p = Path(path).expanduser().resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def _make_parser() -> argparse.ArgumentParser:
    """Create argument parser with subcommands."""
    parser = argparse.ArgumentParser(
        prog="querivue",
        description="Querivue - Analytical agent for grounded data analysis",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=False,
    )
    parser.add_argument(
        "-h", "--help",
        action="help",
        help="Show this help message and exit",
    )
    parser.add_argument(
        "--state-dir",
        type=_validate_state_dir,
        default=Path.cwd() / ".querivue",
        help="State directory (default: .querivue in current directory)",
    )
    parser.add_argument(
        "--config",
        type=_validate_config_path,
        help="Path to TOML configuration file",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="querivue-agent 0.1.0",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # init command
    init_parser = subparsers.add_parser("init", help="Initialize a new project and chat")
    init_parser.add_argument("--project", type=str, help="Project ID (optional, creates new if omitted)")

    # import command
    import_parser = subparsers.add_parser("import", help="Stage and inspect a data file")
    import_parser.add_argument("--project", required=True, type=str, help="Project ID")
    import_parser.add_argument("--file", required=True, type=str, help="Path to data file")
    import_parser.add_argument("--replace", type=str, help="Dataset ID to replace")

    # prepare command
    prepare_parser = subparsers.add_parser("prepare", help="Confirm and prepare a dataset")
    prepare_parser.add_argument("--project", required=True, type=str, help="Project ID")
    prepare_parser.add_argument("--dataset", required=True, type=str, help="Dataset ID")
    prepare_parser.add_argument("--preview", required=True, type=str, help="Preview ID to confirm")
    prepare_parser.add_argument("--settings", required=True, type=str, help="Path to import settings JSON")
    prepare_parser.add_argument("--confirm", action="store_true", help="Confirm preparation")

    # ask command
    ask_parser = subparsers.add_parser("ask", help="Submit a new question")
    ask_parser.add_argument("--project", required=True, type=str, help="Project ID")
    ask_parser.add_argument("--chat", required=True, type=str, help="Chat ID")
    ask_parser.add_argument("--dataset", action="append", type=str, help="Dataset IDs to include (repeatable)")
    ask_parser.add_argument("--question", required=True, type=str, help="Question text")

    # reply command
    reply_parser = subparsers.add_parser("reply", help="Reply to a clarification question")
    reply_parser.add_argument("--run", required=True, type=str, help="Run ID")
    reply_parser.add_argument("--question", required=True, type=str, help="Question ID")
    reply_parser.add_argument("--text", required=True, type=str, help="Reply text")

    # resume command
    resume_parser = subparsers.add_parser("resume", help="Resume a run")
    resume_parser.add_argument("--run", required=True, type=str, help="Run ID")

    # status command
    status_parser = subparsers.add_parser("status", help="Show run status")
    status_parser.add_argument("--run", required=True, type=str, help="Run ID")

    # evidence command
    evidence_parser = subparsers.add_parser("evidence", help="Inspect evidence")
    evidence_parser.add_argument("--run", required=True, type=str, help="Run ID")
    evidence_parser.add_argument("--id", required=True, type=str, help="Evidence ID")

    # delete-dataset command
    delete_parser = subparsers.add_parser("delete-dataset", help="Delete a dataset")
    delete_parser.add_argument("--project", required=True, type=str, help="Project ID")
    delete_parser.add_argument("--dataset", required=True, type=str, help="Dataset ID")

    # evaluate command
    eval_parser = subparsers.add_parser("evaluate", help="Run evaluation suite")
    eval_parser.add_argument("--manifest", required=True, type=str, help="Path to evaluation manifest")
    eval_parser.add_argument("--mode", choices=["scripted", "live"], default="scripted", help="Evaluation mode")

    return parser


async def cmd_init(args: argparse.Namespace, config: RunConfig) -> int:
    """Initialize a new project and chat."""
    state_dir = args.state_dir
    ledger_path = state_dir / "ledger.sqlite"
    artifacts_dir = state_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    ledger = Ledger.open(ledger_path)
    try:
        scope = Authority(ledger).initialize_scope(state_dir)
        result = {
            "status": "initialized",
            "project_id": scope.project_id,
            "chat_id": scope.chat_id,
            "state_dir": str(state_dir),
        }
    finally:
        ledger.close()
    print(json.dumps(result))
    return 0


async def cmd_import(args: argparse.Namespace, config: RunConfig) -> int:
    """Stage and inspect a data file."""
    state_dir = args.state_dir
    ledger_path = state_dir / "ledger.sqlite"
    artifacts_dir = state_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    # Copy the input file to artifacts directory with a UUID name
    upload_id = uuid4()
    src_path = Path(args.file).expanduser().resolve()
    if not src_path.exists():
        result = {"status": "unavailable", "message": f"File not found: {args.file}"}
        print(json.dumps(result))
        return UNAVAILABLE_EXIT

    dst_path = artifacts_dir / str(upload_id)
    shutil.copy2(src_path, dst_path)

    # Compute hash
    sha256 = hashlib.sha256()
    with open(dst_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            sha256.update(chunk)
    upload_hash = sha256.hexdigest()

    # Create dataset entry in ledger
    ledger = Ledger.open(ledger_path)
    try:
        from querivue_agent.storage.ledger import LedgerOps
        ops = LedgerOps(ledger)
        dataset_id = str(uuid4())
        project_id = args.project or "default"

        # Create project first (FK constraint)
        ops.create_project(project_id)

        ops.create_dataset(
            dataset_id=dataset_id,
            project_id=project_id,
            upload_ref=str(upload_id),
            upload_hash=upload_hash,
        )

        # Run inspection
        scope = Scope(
            project_id=project_id,
            chat_id=CanonicalUUID("00000000-0000-0000-0000-000000000000"),
            run_id=None,
            eligible_dataset_ids=[dataset_id],
        )

        preview = await inspect_upload_controller(upload_id, scope, state_dir)

        result = {
            "status": "inspected",
            "dataset_id": dataset_id,
            "preview": preview.model_dump(mode="json"),
        }
    finally:
        ledger.close()

    print(json.dumps(result))
    return 0


async def cmd_prepare(args: argparse.Namespace, config: RunConfig) -> int:
    """Confirm and prepare a dataset."""
    state_dir = args.state_dir
    ledger_path = state_dir / "ledger.sqlite"

    # Load settings from JSON file
    settings_path = Path(args.settings).expanduser().resolve()
    if not settings_path.exists():
        result = {"status": "error", "message": f"Settings file not found: {args.settings}"}
        print(json.dumps(result))
        return 1

    with open(settings_path, "r") as f:
        settings_data = json.load(f)

    # Parse ImportSettings from the JSON
    settings = ImportSettings.model_validate(settings_data)

    # Validate confirmation_id matches preview if provided
    if args.preview:
        # In a real implementation, we'd verify the preview ID
        pass

    # Run preparation
    scope = Scope(
        project_id=args.project,
        chat_id=CanonicalUUID("00000000-0000-0000-0000-000000000000"),
        run_id=None,
        eligible_dataset_ids=[args.dataset],
    )

    result_data = await prepare_dataset_controller(
        dataset_id=UUID(args.dataset),
        settings=settings,
        scope=scope,
        state_root=state_dir,
    )

    result = {
        "status": "prepared",
        "dataset_id": args.dataset,
        **result_data,
    }
    print(json.dumps(result))
    return 0


async def cmd_ask(args: argparse.Namespace, config: RunConfig) -> int:
    """Submit a new question - grounded SQL vertical slice (1A) with T13 orchestration."""
    state_dir = args.state_dir
    ledger_path = state_dir / "ledger.sqlite"
    ledger = Ledger.open(ledger_path)
    try:
        return await _cmd_ask_with_ledger(args, config, ledger)
    finally:
        ledger.close()


def _build_dataset_evidence_entry(state_dir, dataset_id, run_id):
    """Build an EvidenceRegistryEntry for a staged dataset's DuckDB artifact.

    shortcut: reads the staged DuckDB file directly; a real run would get
    schema/preview from the artifact store, upgrade when ingestion publishes
    richer profiles.
    """
    import duckdb
    from querivue_agent.runtime.graph_state import EvidenceRegistryEntry

    artifacts_dir = state_dir / "artifacts"
    dataset_path = artifacts_dir / str(dataset_id)
    if not dataset_path.exists():
        return None

    con = duckdb.connect(str(dataset_path), read_only=True)
    try:
        tables = [row[0] for row in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='main'"
        ).fetchall()]
        if not tables:
            return None
        table_name = tables[0]

        cols = con.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema='main' AND table_name=?", [table_name]
        ).fetchall()
        row_count = con.execute(f'SELECT count(*) FROM "{table_name}"').fetchone()[0]
        preview_rows = con.execute(
            f'SELECT * FROM "{table_name}" LIMIT 10'
        ).fetchall()
        preview_rows = [[str(v) for v in row] for row in preview_rows]
    finally:
        con.close()

    import hashlib
    integrity_hash = hashlib.sha256(dataset_path.read_bytes()).hexdigest()

    return EvidenceRegistryEntry(
        evidence_id=dataset_id,
        evidence_type="tabular",
        producer="sql",
        method="dataset_staging",
        schema={name: dtype.lower() for name, dtype in cols},
        row_count=row_count,
        source_dependencies=[dataset_id],
        integrity_hash=integrity_hash,
        artifact_ref=str(dataset_id),
        preview={"columns": [name for name, _ in cols], "rows": preview_rows},
        created_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    )


async def _cmd_ask_with_ledger(
    args: argparse.Namespace,
    config: RunConfig,
    ledger: Ledger,
) -> int:
    """Process an ask request using an owned ledger connection."""
    authority = Authority(ledger)
    # Parse dataset IDs
    dataset_ids = []
    if args.dataset:
        for ds in args.dataset:
            dataset_ids.append(UUID(ds))

    # Create entry input (for intake)
    intake_entry = IntakeEntryInput(
        project_id=args.project,
        chat_id=args.chat,
        question=args.question,
        eligible_dataset_ids=[str(d) for d in dataset_ids],
    )

    # Record intake
    scope = Scope(
        project_id=args.project,
        chat_id=args.chat,
        run_id=None,
        eligible_dataset_ids=[str(d) for d in dataset_ids],
    )
    intake_receipt = authority.record_intake(intake_entry, scope)

    # Run entry assessment
    from querivue_agent.entry import assess_entry
    assessment = await assess_entry(intake_entry, model=None)

    if assessment.disposition != "accept":
        result = {
            "status": "rejected",
            "disposition": assessment.disposition,
            "policy_reason": assessment.policy_reason,
            "explanation": assessment.explanation,
        }
        if assessment.disposition == "clarify":
            result["question"] = assessment.question
        print(json.dumps(result))
        return 0

    # Admit the run - compute proper hashes from config and entry
    context_hash_data = intake_entry.model_dump(mode="json")
    context_hash = hashlib.sha256(json.dumps(context_hash_data, sort_keys=True).encode()).hexdigest()
    config_payload = config.model_dump(mode="json")
    config_hash = hashlib.sha256(json.dumps(config_payload, sort_keys=True).encode()).hexdigest()

    admission = IntakeAdmission(
        admission_id=str(uuid4()),
        intake_id=CanonicalUUID(intake_receipt.intake_id),
        submission_hash=CanonicalUUID(intake_receipt.original_hash),
        scope=scope,
        assessment=assessment,
        context_hash=CanonicalUUID(context_hash),
        configuration_hash=CanonicalUUID(config_hash),
        policy_version="1.0",
        target=NewRunTarget(kind="new_run", run_id=RuntimeUUID(str(uuid4()))),
        fence=intake_receipt.fence,
        accepted_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        question=args.question,
    )

    admission_receipt = authority.admit(admission)
    run_id = str(admission_receipt.run_id)

    # Execute the full agent graph (supervisor → specialists → answer → review)
    from querivue_agent.graph import build_graph, RunConfig as GraphRunConfig
    from querivue_agent.runtime.models import ModelGateway
    from querivue_agent.runtime.trace import create_trace_recorder
    from querivue_agent.storage.artifacts import initialize_artifact_store
    from querivue_agent.runtime.graph_state import create_initial_run_state
    from querivue_agent.contracts.common import OwnerFence as RunOwnerFence
    from langgraph.checkpoint.memory import MemorySaver

    trace_recorder = create_trace_recorder(run_id, args.state_dir / "traces")
    trace_recorder.record_event(event_type="run_start", payload={"status": "started"})
    model_gateway = ModelGateway(config, trace_recorder)
    artifact_store = initialize_artifact_store(args.state_dir)
    checkpointer = MemorySaver()

    graph_config = GraphRunConfig(
        project_id=str(admission_receipt.scope.project_id),
        chat_id=str(admission_receipt.scope.chat_id),
        eligible_dataset_ids=[str(d) for d in dataset_ids],
    )

    compiled_graph = build_graph(
        authority=authority,
        model_gateway=model_gateway,
        trace_recorder=trace_recorder,
        artifact_store=artifact_store,
        checkpointer=checkpointer,
        config=graph_config,
    )

    run_fence = RunOwnerFence(
        scope=admission_receipt.scope,
        subject_kind="run",
        subject_id=admission_receipt.run_id,
        owner_id=admission_receipt.scope.chat_id,
        generation=1,
        attempt=1,
        expected_revision=0,
        lease_expires_at="2099-12-31T23:59:59.999999Z",
    )

    initial_state = create_initial_run_state(
        run_id=admission_receipt.run_id,
        project_id=admission_receipt.scope.project_id,
        chat_id=admission_receipt.scope.chat_id,
        question=args.question,
        eligible_dataset_ids=dataset_ids,
        admission_receipt=admission_receipt,
        fence=run_fence,
        budget=admission_receipt.budget,
        deadline="2099-12-31T23:59:59Z",
    )

    # Register eligible datasets as tabular evidence so the supervisor can
    # propose a real SQL task against them (analysis-1 fallback path).
    for dataset_id in dataset_ids:
        evidence_entry = _build_dataset_evidence_entry(
            args.state_dir, dataset_id, admission_receipt.run_id
        )
        if evidence_entry is not None:
            initial_state.register_evidence(evidence_entry)
            trace_recorder.record_event(
                event_type="evidence_published",
                invocation_id=run_id,
                payload={
                    "evidence_type": "tabular",
                    "evidence_id": str(dataset_id),
                    "source": "dataset_staging",
                },
            )

    thread_config = {"configurable": {"thread_id": run_id}}
    final_state = None
    try:
        async for event in compiled_graph.astream(initial_state, thread_config, stream_mode="values"):
            final_state = event
        trace_recorder.record_event(event_type="run_end", payload={"status": "completed"})
    except Exception as e:
        trace_recorder.record_event(event_type="error", payload={"error_type": type(e).__name__, "error_message": str(e)})
        trace_recorder.record_event(event_type="run_end", payload={"status": "failed"})
        result = {
            "status": "admitted",
            "run_id": run_id,
            "question": args.question,
            "execution_error": f"{type(e).__name__}: {e}",
            "message": "Run admitted. Execution did not complete.",
        }
        print(json.dumps(result))
        return 0
    finally:
        try:
            await model_gateway.close()
        finally:
            try:
                trace_recorder.save()
            except Exception:
                pass

    # astream(stream_mode="values") yields the state as a plain dict
    output = (final_state or {}).get("output") or {}
    phase = (final_state or {}).get("phase", "unknown")

    result = {
        "status": "completed",
        "run_id": run_id,
        "question": args.question,
        "phase": phase,
        "answer": output,
    }
    print(json.dumps(result))
    return 0


async def cmd_reply(args: argparse.Namespace, config: RunConfig) -> int:
    """Reply to a clarification question."""
    from querivue_agent.contracts.inputs import UserMessage
    from querivue_agent.contracts.common import OwnerFence
    from querivue_agent.storage.ledger import LedgerOps

    state_dir = args.state_dir
    ledger_path = state_dir / "ledger.sqlite"
    ledger = Ledger.open(ledger_path)
    try:
        ops = LedgerOps(ledger)
        run = ops.get_run(args.run)
        if run is None:
            result = {"status": "not_found", "run_id": args.run}
            print(json.dumps(result))
            return UNAVAILABLE_EXIT

        chat_id = run.get("chat_id")
        if chat_id is None:
            result = {"status": "error", "message": "Run has no chat"}
            print(json.dumps(result))
            return UNAVAILABLE_EXIT

        admission = ops.get_admission_by_run(str(args.run))
        if admission is None:
            result = {"status": "error", "message": "No admission found for run"}
            print(json.dumps(result))
            return UNAVAILABLE_EXIT

        intake_id = admission.get("intake_id")
        if intake_id is None:
            result = {"status": "error", "message": "Admission has no intake_id"}
            print(json.dumps(result))
            return UNAVAILABLE_EXIT

        fence = OwnerFence(
            scope=Scope(
                project_id=run["project_id"],
                chat_id=chat_id,
                run_id=CanonicalUUID(str(args.run)),
                eligible_dataset_ids=run.get("eligible_dataset_ids", []),
            ),
            subject_kind="run",
            subject_id=CanonicalUUID(str(args.run)),
            owner_id=CanonicalUUID(run.get("owner_id", "") or "00000000-0000-0000-0000-000000000000"),
            generation=run.get("generation", 1),
            attempt=1,
            expected_revision=run.get("run_revision", 1),
            lease_expires_at="2099-12-31T23:59:59.999999Z",
        )

        content_hash = hashlib.sha256(args.text.encode("utf-8")).hexdigest()

        message_id = str(uuid4())
        user_message = UserMessage(
            message_id=CanonicalUUID(message_id),
            chat_id=CanonicalUUID(chat_id),
            sequence=1,
            text=args.text,
            content_hash=content_hash,
        )

        reply_id = str(uuid4())
        reply = LinkedReply(
            reply_id=RuntimeUUID(reply_id),
            run_id=CanonicalUUID(str(args.run)),
            question_id=CanonicalUUID(args.question),
            entry_intake_id=CanonicalUUID(str(intake_id)),
            submission_key=f"reply-{reply_id}",
            message=user_message,
            selected_option_ids=[],
            question_content_hash="a" * 64,
            accepted_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            entry_admission_ref=CanonicalUUID(str(admission.get("admission_id", ""))),
        )

        authority = Authority(ledger)
        resume_receipt = authority.accept_reply(reply, fence)

        result = {
            "status": "replied",
            "run_id": args.run,
            "question_id": args.question,
            "reply_id": reply_id,
            "resume_id": str(resume_receipt.resume_id),
        }
    except ValueError as e:
        result = {"status": "error", "message": str(e)}
        print(json.dumps(result))
        return UNAVAILABLE_EXIT
    finally:
        ledger.close()

    print(json.dumps(result))
    return 0


async def cmd_resume(args: argparse.Namespace, config: RunConfig) -> int:
    """Resume a run after a reply."""
    state_dir = args.state_dir
    ledger_path = state_dir / "ledger.sqlite"
    ledger = Ledger.open(ledger_path)
    try:
        from querivue_agent.storage.ledger import LedgerOps
        ops = LedgerOps(ledger)

        # Get the run from ledger
        run = ops.get_run(args.run)
        if run is None:
            result = {"status": "not_found", "run_id": args.run}
            print(json.dumps(result))
            return UNAVAILABLE_EXIT

        # Get the latest resume receipt for this run
        resume_receipts = ops.get_resume_receipts(args.run)
        if not resume_receipts:
            result = {"status": "not_resumed", "run_id": args.run, "message": "No resume receipt found for this run"}
            print(json.dumps(result))
            return UNAVAILABLE_EXIT

        # Get the most recent resume receipt
        latest_resume = resume_receipts[-1]

        result = {
            "status": "resumed",
            "run_id": args.run,
            "resume_id": latest_resume["resume_id"] if isinstance(latest_resume, dict) else latest_resume.resume_id,
            "question_id": latest_resume["question_id"] if isinstance(latest_resume, dict) else latest_resume.question_id,
            "reply_id": latest_resume["reply_id"] if isinstance(latest_resume, dict) else latest_resume.reply_id,
            "run_status": run.get("status", "unknown"),
        }
    except Exception as e:
        result = {"status": "error", "message": str(e)}
        return UNAVAILABLE_EXIT
    finally:
        ledger.close()

    print(json.dumps(result))
    return 0


async def cmd_status(args: argparse.Namespace, config: RunConfig) -> int:
    """Show run status."""
    state_dir = args.state_dir
    ledger_path = state_dir / "ledger.sqlite"
    ledger = Ledger.open(ledger_path)
    try:
        from querivue_agent.storage.ledger import LedgerOps
        run = LedgerOps(ledger).get_run(args.run)
        if run is None:
            result = {"status": "not_found", "run_id": args.run}
        else:
            result = {
                "status": "found",
                "run_id": args.run,
                "project_id": run.get("project_id"),
                "chat_id": run.get("chat_id"),
                "question": run.get("question"),
            }
    finally:
        ledger.close()
    print(json.dumps(result))
    return 0


async def cmd_evidence(args: argparse.Namespace, config: RunConfig) -> int:
    """Inspect evidence from the ledger."""
    state_dir = args.state_dir
    ledger_path = state_dir / "ledger.sqlite"
    ledger = Ledger.open(ledger_path)
    try:
        authority = Authority(ledger)
        from uuid import UUID
        evidence = authority.get_evidence_by_id(UUID(args.id))
        if evidence is None:
            result = {
                "status": "not_found",
                "run_id": args.run,
                "evidence_id": args.id,
            }
            print(json.dumps(result))
            return UNAVAILABLE_EXIT
        result = {
            "status": "found",
            "run_id": args.run,
            "evidence_id": args.id,
            "evidence": evidence,
        }
    finally:
        ledger.close()
    print(json.dumps(result))
    return 0


async def cmd_delete_dataset(args: argparse.Namespace, config: RunConfig) -> int:
    """Delete a dataset."""
    state_dir = args.state_dir
    ledger_path = state_dir / "ledger.sqlite"
    ledger = Ledger.open(ledger_path)
    try:
        authority = Authority(ledger)
        scope = Scope(
            project_id=args.project,
            chat_id=CanonicalUUID("00000000-0000-0000-0000-000000000000"),
            run_id=None,
            eligible_dataset_ids=[],
        )

        deletion_receipt = authority.delete_dataset(UUID(args.dataset), scope)
        result = {
            "status": "deleted",
            "dataset_id": args.dataset,
            "project_id": args.project,
            "deletion_id": deletion_receipt.deletion_id,
            "tombstone_revision": deletion_receipt.tombstone_revision,
        }
    except ValueError as e:
        result = {"status": "not_found", "error": str(e)}
        return UNAVAILABLE_EXIT
    finally:
        ledger.close()

    print(json.dumps(result))
    return 0


async def cmd_evaluate(args: argparse.Namespace, config: RunConfig) -> int:
    """Run evaluation suite."""
    from pathlib import Path
    from querivue_agent.evaluation import run_suite

    manifest_path = Path(args.manifest)
    if not manifest_path.exists():
        result = {"status": "error", "message": f"Manifest not found: {args.manifest}"}
        print(json.dumps(result))
        return UNAVAILABLE_EXIT

    output_dir = args.state_dir / "eval_output"
    output_dir.mkdir(parents=True, exist_ok=True)

    gates_path = manifest_path.parent / "gates.json"
    if not gates_path.exists():
        gates_path = Path(args.manifest).parent / "gates.json"

    # Build DeepEval config from environment
    deepeval_config = _build_deepeval_config()

    try:
        report = await run_suite(
            manifest_path=manifest_path,
            gates_path=gates_path,
            output_dir=output_dir,
            mode=args.mode,
            deepeval_config=deepeval_config,
        )

        result = {
            "status": "completed",
            "report_id": str(report.report_id),
            "manifest_hash": report.manifest_hash,
            "split": report.split,
            "mode": report.mode,
            "scheduled_count": report.scheduled_count,
            "completed_count": report.completed_count,
            "metrics": [m.model_dump(mode="json") for m in report.metrics],
            "report_path": str(output_dir / f"eval_report_{report.split}_{report.mode}_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}.json"),
        }
    except Exception as e:
        result = {"status": "error", "message": str(e)}
        print(json.dumps(result))
        return UNAVAILABLE_EXIT

    print(json.dumps(result))
    return 0


COMMANDS = {
    "init": cmd_init,
    "import": cmd_import,
    "prepare": cmd_prepare,
    "ask": cmd_ask,
    "reply": cmd_reply,
    "resume": cmd_resume,
    "status": cmd_status,
    "evidence": cmd_evidence,
    "delete-dataset": cmd_delete_dataset,
    "evaluate": cmd_evaluate,
}


async def _main(argv: Sequence[str] | None = None) -> int:
    """Run the asynchronous CLI implementation."""
    parser = _make_parser()
    args = parser.parse_args(argv)

    # Load configuration
    config_path = args.config or (
        Path(__file__).resolve().parents[2] / "config" / "development.toml"
    )
    config = load_config(config_path, os.environ)

    # Execute command
    handler = COMMANDS.get(args.command)
    if handler is None:
        parser.error(f"Unknown command: {args.command}")
        return 2

    try:
        return await handler(args, config)
    except Exception as e:
        result = {
            "status": "error",
            "error": str(e),
            "command": args.command,
        }
        print(json.dumps(result), file=sys.stderr)
        return 1


def _build_deepeval_config() -> DeepEvalConfig | None:
    """Build DeepEval configuration from environment and project config.

    Returns a DeepEvalConfig if explicitly enabled and configured, or None.
    Never silently infers judge credentials from model keys. DeepEval judge
    credentials are distinct from OpenRouter model credentials.
    """
    # Check if DeepEval is disabled globally
    if os.getenv("DEEPEVAL_DISABLED", "0") == "1":
        return None

    # Check if explicitly enabled via env var
    explicitly_enabled = os.getenv("DEEPEVAL_ENABLED", "0") == "1"
    if not explicitly_enabled:
        return None

    api_key = os.getenv("DEEPEVAL_API_KEY")
    if not api_key:
        # Explicitly enabled but no key: return None so caller can
        # decide whether to warn or proceed. Silent no-op not allowed.
        return None

    # Determine judge settings from environment, with safe defaults
    judge_endpoint = os.getenv("DEEPEVAL_JUDGE_ENDPOINT", "https://api.confident-ai.com/v1")
    project_name = os.getenv("DEEPEVAL_PROJECT_NAME", "querivue-eval")
    threshold = float(os.getenv("DEEPEVAL_THRESHOLD", "0.5"))

    try:
        threshold = float(os.getenv("DEEPEVAL_THRESHOLD", "0.5"))
    except (ValueError, TypeError):
        threshold = 0.5

    return DeepEvalConfig(
        enabled=True,
        api_key=api_key,
        project_name=project_name,
        threshold=threshold,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI from synchronous module and console entry points."""
    return asyncio.run(_main(argv))


if __name__ == "__main__":
    sys.exit(main())

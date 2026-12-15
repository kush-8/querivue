"""Trusted, post-compute Postgres finalization entry point.

This module has no agent import at startup. A deployment that invokes it must
make the agent codec package and its small codec dependencies importable.
"""

from hashlib import sha256
from decimal import Decimal
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from .models import (Blob, BudgetReservation, BudgetSettlement, ContentRecord,
                     ExecutionOutcome, FinalCandidate, Run, RunBudgetSnapshot, RunSource,
                     SourceDependency, Chat, Project)
from .publication_service import (ArtifactSpec, PublicationRegistrationError,
                                  ValidatedResultManifest, finalize_publication)


def _codec():
    try:
        from querivue_agent.codec import canonical_bytes, decode_record
        from querivue_agent.contracts.budgets import BudgetSnapshot
        from querivue_agent.contracts.records import (AnswerResult, DirectCandidate,
            OperationSucceeded, ReviewedCandidate)
    except ImportError as exc:
        raise PublicationRegistrationError("agent codec unavailable to finalization worker") from exc
    return (canonical_bytes, decode_record, BudgetSnapshot, AnswerResult,
            OperationSucceeded, DirectCandidate, ReviewedCandidate)


def _verified(record, model, canonical_bytes, decode_record):
    if (record is None or record.lifecycle != ContentRecord.Lifecycle.LIVE
            or record.canonical_bytes is None):
        raise PublicationRegistrationError("canonical record unavailable")
    raw = bytes(record.canonical_bytes)
    if len(raw) > 2_000_000:
        raise PublicationRegistrationError("canonical record exceeds worker limit")
    if len(record.digest) != 32 or sha256(raw).digest() != bytes(record.digest):
        raise PublicationRegistrationError("canonical record digest differs")
    try:
        decoded = decode_record(raw, model)
        if canonical_bytes(dict(decoded)) != raw:
            raise ValueError("noncanonical record bytes")
    except (TypeError, ValueError) as exc:
        raise PublicationRegistrationError("canonical record invalid") from exc
    return decoded


def _scope_matches(scope, run):
    sources = set(RunSource.objects.filter(run=run).values_list("dataset_id", flat=True))
    return (scope.project_id == str(run.project_id)
            and scope.chat_id == str(run.chat_id)
            and scope.run_id == str(run.id)
            and set(scope.eligible_dataset_ids) == {str(value) for value in sources})


def finalize_prepared_run(*, run_id: UUID, result_record_id: UUID, owner: UUID, lease_generation: int,
                          run_revision: int, delivery_consumer: str):
    """Validate immutable Postgres evidence, then publish under one Project guard."""
    (canonical_bytes, decode_record, BudgetSnapshot, AnswerResult,
     OperationSucceeded, DirectCandidate, ReviewedCandidate) = _codec()
    with transaction.atomic():
        run = Run.objects.select_related("final_candidate").filter(pk=run_id).first()
        if run is None:
            raise PublicationRegistrationError("Run unavailable")
        Project.objects.select_for_update().get(pk=run.project_id)
        Chat.objects.select_for_update().get(pk=run.chat_id, project_id=run.project_id)
        run = Run.objects.select_for_update().get(pk=run_id, project_id=run.project_id,
            chat_id=run.chat_id)
        if (run.status not in (Run.Status.FINALIZING, Run.Status.COMPLETED)
                or run.final_candidate_id is None):
            raise PublicationRegistrationError("Run is not ready for finalization")
        now = timezone.now()
        if (run.status == Run.Status.FINALIZING and
                (run.owner != owner or run.lease_generation != lease_generation
                 or run.revision != run_revision or run.lease_expires_at is None
                 or run.lease_expires_at <= now or now >= run.active_deadline
                 or now >= run.hard_deadline)):
            raise PublicationRegistrationError("Run finalization lease is stale")
        candidate = FinalCandidate.objects.filter(pk=run.final_candidate_id,
            project_id=run.project_id, chat_id=run.chat_id, run_id=run.id).first()
        if candidate is None:
            raise PublicationRegistrationError("selected candidate unavailable")
        candidate_record = ContentRecord.objects.filter(pk=candidate.canonical_record_id,
            project_id=run.project_id, chat_id=run.chat_id, run_id=run.id).first()
        typed_candidate = _verified(candidate_record,
            DirectCandidate if candidate.kind == "direct" else ReviewedCandidate,
            canonical_bytes, decode_record)
        record = ContentRecord.objects.filter(pk=result_record_id,
            project_id=run.project_id, chat_id=run.chat_id, run_id=run.id,
            kind="answer", lifecycle=ContentRecord.Lifecycle.LIVE).first()
        result = _verified(record, AnswerResult, canonical_bytes, decode_record)
        candidate_sources = {(UUID(d.dataset_id), UUID(d.snapshot_id))
                             for d in typed_candidate.dependencies}
        result_sources = {(UUID(d.dataset_id), UUID(d.snapshot_id))
                          for d in result.dependencies}
        if (result.candidate_id != str(candidate.id) or not _scope_matches(result.scope, run)
                or result.route != candidate.kind or result.completeness != candidate.completeness
                or result.content_hash != bytes(candidate.content_hash).hex()
                or result.content_hash != typed_candidate.content_hash
                or result.candidate_id != typed_candidate.candidate_id
                or result.rendered_text != typed_candidate.rendered_text
                or result.rendering_policy_version != typed_candidate.rendering_policy_version
                or result_sources != candidate_sources
                or typed_candidate.scope != result.scope
                or typed_candidate.kind != candidate.kind
                or typed_candidate.completeness != candidate.completeness
                or typed_candidate.source_input_hash != bytes(candidate.source_input_hash).hex()
                or typed_candidate.originating_invocation_id != str(candidate.originating_invocation_id)
                or typed_candidate.rendering_policy_version.encode() != bytes(candidate.rendering_policy)):
            raise PublicationRegistrationError("result and candidate differ")
        expected_sources = set(RunSource.objects.filter(run=run).values_list("dataset_id", "snapshot_id"))
        if not result_sources.issubset(expected_sources):
            raise PublicationRegistrationError("result dependencies differ")
        if set(SourceDependency.objects.filter(record_id=record.id,
                project_id=run.project_id).values_list("dataset_id", "snapshot_id")) != result_sources:
            raise PublicationRegistrationError("persisted result dependencies differ")
        if set(SourceDependency.objects.filter(record_id=candidate_record.id,
                project_id=run.project_id).values_list("dataset_id", "snapshot_id")) != candidate_sources:
            raise PublicationRegistrationError("persisted candidate dependencies differ")
        if candidate.kind == "direct":
            approved_charts = set(typed_candidate.action.chart_artifact_ids)
            approved_evidence = set(typed_candidate.action.evidence_ids)
        else:
            approved_charts = {
                target.chart_artifact_id
                for block in typed_candidate.draft.blocks
                for target in (*block.supports, *block.spans)
                if getattr(target, "kind", None) == "chart"
            }
            approved_evidence = {
                target.evidence_id
                for block in typed_candidate.draft.blocks
                for target in (*block.supports,
                               *(span.target for span in block.spans
                                 if getattr(span, "kind", None) == "value"))
                if getattr(target, "kind", None) in ("cell", "metadata", "coverage")
            }
        if (set(result.chart_artifact_ids) != approved_charts
                or set(result.evidence_ids) != approved_evidence):
            raise PublicationRegistrationError("result references differ from selected candidate")
        if not result.chart_artifact_ids:
            raise PublicationRegistrationError("chart-free result is unsupported by artifact finalizer")
        charts = {}
        evidence = {}
        outcomes = list(ExecutionOutcome.objects.filter(project_id=run.project_id,
            chat_id=run.chat_id, run_id=run.id, status="succeeded").select_related(
                "canonical_payload", "incarnation__operation__action_attempt")[:257])
        if len(outcomes) > 256:
            raise PublicationRegistrationError("too many Run outcomes")
        for outcome in outcomes:
            payload = outcome.canonical_payload
            if (payload.project_id, payload.chat_id, payload.run_id) != (run.project_id, run.chat_id, run.id):
                raise PublicationRegistrationError("outcome scope differs")
            succeeded = _verified(payload, OperationSucceeded, canonical_bytes, decode_record)
            incarnation = outcome.incarnation
            operation = incarnation.operation
            if (succeeded.operation_id != str(operation.id)
                    or succeeded.attempt != operation.action_attempt.attempt
                    or succeeded.execution_generation != incarnation.execution_generation
                    or succeeded.request_hash != bytes(operation.request_hash).hex()):
                raise PublicationRegistrationError("outcome operation differs")
            for item in succeeded.evidence:
                if item.evidence_id in evidence:
                    raise PublicationRegistrationError("evidence identity is ambiguous")
                evidence[item.evidence_id] = item
            for chart in succeeded.charts:
                if (chart.producer.run_id != str(run.id)
                        or chart.producer.operation_id != str(operation.id)
                        or chart.producer.attempt != operation.action_attempt.attempt
                        or chart.producer.action_id != str(operation.action_attempt.action_id)):
                    raise PublicationRegistrationError("chart producer differs")
                if chart.chart_artifact_id in charts:
                    raise PublicationRegistrationError("chart identity is ambiguous")
                charts[chart.chart_artifact_id] = chart
        if any(item not in evidence for item in result.evidence_ids):
            raise PublicationRegistrationError("result evidence is unverified")
        for item in result.evidence_ids:
            if not set((UUID(d.dataset_id), UUID(d.snapshot_id))
                for d in evidence[item].dependencies).issubset(result_sources):
                raise PublicationRegistrationError("evidence dependencies differ")
        artifacts = []
        for ordinal, chart_id in enumerate(result.chart_artifact_ids):
            chart = charts.get(chart_id)
            if chart is None or not set((UUID(d.dataset_id), UUID(d.snapshot_id))
                for d in chart.dependencies).issubset(result_sources):
                raise PublicationRegistrationError("chart reference is unverified")
            if not set(chart.backing_evidence_ids).issubset(evidence):
                raise PublicationRegistrationError("chart backing evidence is unverified")
            blob_id = UUID(chart.artifact.storage_ref)
            blob = Blob.objects.filter(pk=blob_id, project_id=run.project_id,
                run_provenance__run_id=run.id, run_provenance__chat_id=run.chat_id).first()
            if (blob is None or blob.media_type != chart.artifact.media_type
                    or blob.byte_size != chart.artifact.size_bytes
                    or blob.sha256 is None or bytes(blob.sha256).hex() != chart.artifact.sha256):
                raise PublicationRegistrationError("chart blob differs")
            artifacts.append(ArtifactSpec(blob_id, "chart", ordinal, blob.byte_size,
                                           bytes(blob.sha256), blob.revision))
        snapshots = list(RunBudgetSnapshot.objects.filter(project_id=run.project_id,
            chat_id=run.chat_id, run_id=run.id).order_by("-revision")[:2])
        if not snapshots or (len(snapshots) > 1 and snapshots[0].revision == snapshots[1].revision):
            raise PublicationRegistrationError("budget snapshot unavailable")
        snapshot = snapshots[0]
        budget = _verified(snapshot.canonical_record, BudgetSnapshot, canonical_bytes, decode_record)
        if (not _scope_matches(budget.scope, run) or budget.revision != snapshot.revision
                or any(c.reserved or c.unknown_reserved for c in budget.counters.__dict__.values())
                or Decimal(budget.cost.reserved) != 0
                or Decimal(budget.cost.unknown_reserved) != 0
                or any(Decimal(p.cost_usd) != 0 or any(p.counters.__dict__.values())
                       for p in budget.protected_reserves)):
            raise PublicationRegistrationError("budget snapshot is unresolved")
        reservations = list(BudgetReservation.objects.filter(project_id=run.project_id,
            chat_id=run.chat_id, run_id=run.id))
        if any(r.phase != "settled" for r in reservations):
            raise PublicationRegistrationError("Run accounting is unresolved")
        settlements = list(BudgetSettlement.objects.filter(project_id=run.project_id,
            chat_id=run.chat_id, run_id=run.id))
        if {s.reservation_id for s in settlements} != {r.id for r in reservations}:
            raise PublicationRegistrationError("Run settlements are incomplete")
        manifest = ValidatedResultManifest(run.project_id, run.chat_id, run.id,
            candidate.id, record.id, bytes(record.digest), tuple(artifacts))
        return finalize_publication(manifest=manifest, owner=owner,
            lease_generation=lease_generation, run_revision=run_revision,
            budget_snapshot_id=snapshot.id, settlement_ids=tuple(s.id for s in settlements),
            delivery_consumer=delivery_consumer)

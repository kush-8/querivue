"""Reconcile an admitted physical model request against durable usage evidence."""

from decimal import Decimal
from datetime import datetime
from hashlib import sha256
import json
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from .intake_admission import lock_operator_guard
from .finalization_worker import _scope_matches, _verified
from .models import (BudgetReservation, BudgetSettlement, Chat, ContentRecord,
                     ModelCompletion, PhysicalRequest, Project, Run,
                     RunBudgetSnapshot)
from .publication_service import PublicationRegistrationError


def _codec():
    from querivue_agent.codec import canonical_bytes, decode_record
    from querivue_agent.contracts.budgets import BudgetSnapshot
    from querivue_agent.contracts.budgets import ReservationRequest
    from querivue_agent.contracts.records import ModelCompletion as CompletionRecord
    from querivue_agent.contracts.records import ModelReservation
    return canonical_bytes, decode_record, BudgetSnapshot, CompletionRecord, ModelReservation, ReservationRequest


def _record(run, kind, raw):
    return ContentRecord.objects.create(project_id=run.project_id, chat_id=run.chat_id,
        run=run, kind=kind, schema_version=1, canonical_bytes=raw,
        digest=sha256(raw).digest())


def reconcile_model_completion(*, run_id: UUID, reservation_id: UUID, owner: UUID,
                               lease_generation: int, run_revision: int) -> BudgetSettlement | None:
    """Settle complete known usage once; return None while usage remains unknown."""
    (canonical_bytes, decode_record, BudgetSnapshot, CompletionRecord,
     ModelReservation, ReservationRequest) = _codec()
    with transaction.atomic():
        run = Run.objects.filter(pk=run_id).first()
        if run is None:
            raise PublicationRegistrationError("Run unavailable")
        lock_operator_guard()
        Project.objects.select_for_update().get(pk=run.project_id)
        Chat.objects.select_for_update().get(pk=run.chat_id, project_id=run.project_id)
        run = Run.objects.select_for_update().get(pk=run_id)
        now = timezone.now()
        if (run.owner != owner or run.lease_generation != lease_generation
                or run.revision != run_revision or run.lease_expires_at is None
                or run.lease_expires_at <= now or now >= run.active_deadline
                or now >= run.hard_deadline or run.generated_content_revoked
                or run.status not in (Run.Status.RUNNING, Run.Status.REVIEW,
                                      Run.Status.FINALIZING)
                or run.project.lifecycle != Project.Lifecycle.LIVE
                or run.chat.lifecycle != Chat.Lifecycle.LIVE):
            raise PublicationRegistrationError("Run ownership or lease is stale")
        reservations = list(BudgetReservation.objects.select_for_update().filter(
            project_id=run.project_id, chat_id=run.chat_id, run=run).order_by("id"))
        target = next((row for row in reservations if row.id == reservation_id), None)
        if target is None:
            raise PublicationRegistrationError("Reservation scope differs")
        existing = list(BudgetSettlement.objects.select_for_update().filter(
            reservation=target, project_id=run.project_id, chat_id=run.chat_id,
            run=run))
        if target.phase not in ("reserved", "unknown", "settled") or (
                target.phase != "settled" and existing):
            raise PublicationRegistrationError("Reservation phase conflicts")
        typed = {}
        other_holds = []
        for row in reservations:
            if row.canonical_record.kind == "budget_reservation_request":
                value = _verified(row.canonical_record, ReservationRequest,
                                  canonical_bytes, decode_record)
                if (value.purpose not in ("tool", "dispatch")
                        or not _scope_matches(value.scope, run)
                        or row.phase != "reserved"
                        or BudgetSettlement.objects.filter(reservation=row).exists()):
                    raise PublicationRegistrationError("Other reservation provenance differs")
                other_holds.append(value)
                continue
            if row.canonical_record.kind != "model_reservation":
                raise PublicationRegistrationError("Reservation type unavailable")
            value = _verified(row.canonical_record, ModelReservation,
                              canonical_bytes, decode_record)
            if (row.canonical_record.run_id != run.id or row.id != UUID(value.reservation_id)
                    or not _scope_matches(value.scope, run)
                    or row.created_at != datetime.fromisoformat(value.admitted_at)
                    or row.expires_at != datetime.fromisoformat(value.expires_at)):
                raise PublicationRegistrationError("Model reservation provenance differs")
            typed[row.id] = value
        model = typed[target.id]
        if sum(value.request_id == model.request_id for value in typed.values()) != 1:
            raise PublicationRegistrationError("Physical reservation identity conflicts")
        physical = PhysicalRequest.objects.select_for_update().filter(
            pk=model.request_id, project_id=run.project_id, chat_id=run.chat_id,
            run=run, invocation_id=model.invocation_id,
            invocation__role=model.role).first()
        if physical is None or physical.invocation.run_id != run.id:
            raise PublicationRegistrationError("Physical request binding differs")
        if (BudgetSettlement.objects.filter(project_id=run.project_id,
                chat_id=run.chat_id, run=run, settlement_key=physical.id.bytes)
                .exclude(reservation=target).exists()):
            raise PublicationRegistrationError("Physical request already settled")
        completion = ModelCompletion.objects.select_for_update().filter(
            physical_request=physical).first()
        if completion is not None and (completion.project_id != run.project_id
                or completion.chat_id != run.chat_id or completion.run_id != run.id
                or completion.invocation_id != physical.invocation_id):
            raise PublicationRegistrationError("Completion scope differs")
        if completion is None or completion.content_record_id is None:
            if target.phase == "settled":
                raise PublicationRegistrationError("Settlement completion unavailable")
            return None
        observed = _verified(completion.content_record, CompletionRecord,
                             canonical_bytes, decode_record)
        if (completion.content_record.run_id != run.id
                or observed.completion_id != str(completion.id)
                or observed.request_id != str(physical.id)
                or observed.invocation_id != str(physical.invocation_id)
                or observed.request_hash != bytes(physical.request_hash).hex()
                or observed.status != completion.status
                or physical.status != completion.status):
            raise PublicationRegistrationError("Completion binding differs")
        usage = observed.usage
        if (observed.status != "completed" or usage.input_tokens is None
                or usage.output_tokens is None or usage.cost_usd is None):
            if target.phase == "settled":
                raise PublicationRegistrationError("Settlement usage unavailable")
            return None
        if (usage.input_tokens > model.max_input_tokens
                or usage.output_tokens > model.max_output_tokens
                or Decimal(usage.cost_usd) > Decimal(model.cost_usd)):
            raise PublicationRegistrationError("Usage exceeds admitted maximum")
        if target.phase == "settled":
            if len(existing) != 1 or existing[0].ordinal != 1 or bytes(
                    existing[0].settlement_key) != physical.id.bytes:
                raise PublicationRegistrationError("Settlement replay conflicts")
            record = existing[0].canonical_record
            if (record.run_id != run.id or record.lifecycle != ContentRecord.Lifecycle.LIVE
                    or record.canonical_bytes is None
                    or sha256(bytes(record.canonical_bytes)).digest() != bytes(record.digest)):
                raise PublicationRegistrationError("Settlement record differs")
            try:
                body = json.loads(bytes(record.canonical_bytes))
                expected = dict(reservation_id=str(target.id),
                    physical_request_id=str(physical.id), completion_id=str(completion.id),
                    input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                    cost_usd=usage.cost_usd,
                    snapshot_revision=body["snapshot_revision"])
                if (not isinstance(body["snapshot_revision"], int)
                        or body["snapshot_revision"] < 1
                        or canonical_bytes(expected) != bytes(record.canonical_bytes)):
                    raise ValueError("settlement mismatch")
            except (ValueError, TypeError, KeyError) as exc:
                raise PublicationRegistrationError("Settlement replay conflicts") from exc
            replay_snapshot = RunBudgetSnapshot.objects.filter(project_id=run.project_id,
                chat_id=run.chat_id, run=run, revision=body["snapshot_revision"]).first()
            if replay_snapshot is None or replay_snapshot.canonical_record.run_id != run.id:
                raise PublicationRegistrationError("Settlement snapshot unavailable")
            replay_budget = _verified(replay_snapshot.canonical_record, BudgetSnapshot,
                canonical_bytes, decode_record)
            if (replay_budget.revision != body["snapshot_revision"]
                    or not _scope_matches(replay_budget.scope, run)):
                raise PublicationRegistrationError("Settlement snapshot differs")
            return existing[0]
        snapshots = list(RunBudgetSnapshot.objects.select_for_update().filter(
            project_id=run.project_id, chat_id=run.chat_id, run=run
        ).order_by("-revision")[:1])
        if not snapshots:
            raise PublicationRegistrationError("Budget snapshot unavailable")
        snapshot = snapshots[0]
        budget = _verified(snapshot.canonical_record, BudgetSnapshot,
                           canonical_bytes, decode_record)
        if (snapshot.canonical_record.run_id != run.id
                or budget.revision != snapshot.revision
                or not _scope_matches(budget.scope, run)
                or target.revision > snapshot.revision):
            raise PublicationRegistrationError("Budget snapshot binding differs")
        # Equality proves that settlement releases only this physical hold.
        pending = [typed[row.id] for row in reservations if row.id in typed and row.phase != "settled"]
        unknown = [typed[row.id] for row in reservations if row.id in typed
                   and row.phase == "unknown"]
        for name in budget.counters.model_fields:
            expected = sum(getattr(v.counters, name) for v in other_holds)
            if name == "input_tokens":
                expected += sum(v.max_input_tokens for v in pending)
            elif name == "output_tokens":
                expected += sum(v.max_output_tokens for v in pending)
            actual = getattr(budget.counters, name)
            if actual.reserved != expected or actual.unknown_reserved != (
                    sum(v.max_input_tokens for v in unknown) if name == "input_tokens" else
                    sum(v.max_output_tokens for v in unknown) if name == "output_tokens" else 0):
                raise PublicationRegistrationError("Admitted maximum exposure is unproven")
        if Decimal(budget.cost.reserved) != (
                sum((Decimal(v.cost_usd) for v in pending), Decimal(0))
                + sum((Decimal(v.cost_usd) for v in other_holds), Decimal(0))):
            raise PublicationRegistrationError("Admitted maximum exposure is unproven")
        if Decimal(budget.cost.unknown_reserved) != sum(
                Decimal(v.cost_usd) for v in unknown):
            raise PublicationRegistrationError("Unknown cost exposure differs")
        data = budget.model_dump(mode="json")
        for name, maximum, actual in (("input_tokens", model.max_input_tokens, usage.input_tokens),
                                      ("output_tokens", model.max_output_tokens, usage.output_tokens)):
            counter = data["counters"][name]
            counter["reserved"] -= maximum
            counter["used"] += actual
            if target.phase == "unknown":
                counter["unknown_reserved"] -= maximum
        data["cost"]["reserved"] = format(
            Decimal(data["cost"]["reserved"]) - Decimal(model.cost_usd), "f")
        data["cost"]["used"] = format(
            Decimal(data["cost"]["used"]) + Decimal(usage.cost_usd), "f")
        if target.phase == "unknown":
            data["cost"]["unknown_reserved"] = format(
                Decimal(data["cost"]["unknown_reserved"]) - Decimal(model.cost_usd), "f")
        data["revision"] += 1
        updated = BudgetSnapshot.model_validate(data)
        settlement_raw = canonical_bytes(dict(reservation_id=str(target.id),
            physical_request_id=str(physical.id), completion_id=str(completion.id),
            input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
            cost_usd=usage.cost_usd, snapshot_revision=updated.revision))
        settlement_record = _record(run, "budget_settlement", settlement_raw)
        result = BudgetSettlement.objects.create(project_id=run.project_id,
            chat_id=run.chat_id, run=run, reservation=target,
            settlement_key=physical.id.bytes, ordinal=1,
            canonical_record=settlement_record, recorded_at=now)
        new_record = _record(run, "budget_snapshot", canonical_bytes(dict(updated)))
        RunBudgetSnapshot.objects.create(project_id=run.project_id,
            chat_id=run.chat_id, run=run, revision=updated.revision,
            canonical_record=new_record)
        target.phase = "settled"
        target.revision += 1
        target.save(update_fields=("phase", "revision"))
        return result

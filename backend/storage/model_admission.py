"""Atomic admission of one prepared physical model request."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from .admission_accounting import assert_spend_headroom
from .blob_service import _source_snapshot_live
from .finalization_worker import _scope_matches, _verified
from .intake_admission import lock_operator_guard
from .models import (Action, ActionAttempt, BudgetReservation, Chat, ContentRecord, Dataset,
                     LogicalInvocation, PhysicalRequest, Project, Run, RunBudgetSnapshot,
                     RunSource)
from .publication_service import PublicationRegistrationError


@dataclass(frozen=True)
class ValidatedModelAdmission:
    request: object
    reservation: object
    snapshot: object
    configuration: object
    request_bytes: bytes
    reservation_bytes: bytes
    snapshot_bytes: bytes


@dataclass(frozen=True)
class PreparedModelEvidence:
    """Evidence emitted by the trusted request preparation/token counting path."""

    application_request_sha256: str
    tokenizer_build_hash: str
    rate_manifest_hash: str
    input_tokens_upper_bound: int


def _decode_canonical(raw, model, canonical_bytes, decode_record):
    if type(raw) is not bytes or len(raw) > 2_000_000:
        raise PublicationRegistrationError("model admission bytes unavailable")
    try:
        value = decode_record(raw, model)
        if canonical_bytes(dict(value)) != raw:
            raise ValueError("noncanonical bytes")
        return value
    except (TypeError, ValueError) as exc:
        raise PublicationRegistrationError("model admission record invalid") from exc


def validate_model_admission(*, run: Run, request_bytes: bytes,
                             reservation_bytes: bytes, snapshot_bytes: bytes,
                             expected_snapshot_revision: int) -> ValidatedModelAdmission:
    """Check canonical request and reservation against one immutable Run config.

    This is a validation primitive. It does not prove current ownership, scope
    aggregate headroom, tokenizer output, or provider rate provenance.
    """
    from querivue_agent.codec import canonical_bytes, decode_record, record_digest
    from querivue_agent.config import RunConfig
    from querivue_agent.contracts.budgets import BudgetSnapshot
    from querivue_agent.contracts.records import ModelRequest, ModelReservation

    config_record = run.configuration_record
    if (config_record.run_id not in (None, run.id)
            or config_record.project_id != run.project_id
            or config_record.chat_id not in (None, run.chat_id)):
        raise PublicationRegistrationError("Run configuration scope differs")
    config = _verified(config_record, RunConfig, canonical_bytes, decode_record)
    request = _decode_canonical(request_bytes, ModelRequest, canonical_bytes, decode_record)
    reservation = _decode_canonical(reservation_bytes, ModelReservation,
                                    canonical_bytes, decode_record)
    snapshot = _decode_canonical(snapshot_bytes, BudgetSnapshot,
                                 canonical_bytes, decode_record)
    if (not _scope_matches(request.scope, run)
            or request.scope != reservation.scope or request.scope != snapshot.scope
            or request.configuration_hash != record_digest(
                "configuration", 1, config.model_dump(mode="json"))):
        raise PublicationRegistrationError("Model configuration or scope differs")
    if (request.role == "entry" or request.intake_id is not None
            or reservation.role != request.role
            or reservation.request_id != request.request_id
            or reservation.invocation_id != request.invocation_id
            or reservation.max_input_tokens != request.max_input_tokens
            or reservation.max_output_tokens != request.inference.max_generated_tokens
            or snapshot.revision != expected_snapshot_revision):
        raise PublicationRegistrationError("Model reservation binding differs")
    role_config = config.models.get(request.role)
    limits = config.role_limits[request.role]
    if (role_config is None or role_config.identity is None
            or role_config.inference is None or role_config.identity != request.provider
            or role_config.inference != request.inference
            or request.max_input_tokens > limits.request_input_tokens
            or reservation.max_output_tokens > limits.request_output_tokens):
        raise PublicationRegistrationError("Model request exceeds pinned role configuration")
    if (config.spend_caps is None
            or Decimal(reservation.cost_usd) > Decimal(config.spend_caps.run)):
        raise PublicationRegistrationError("Model spend cap is unavailable or exceeded")
    return ValidatedModelAdmission(request, reservation, snapshot, config,
                                   request_bytes, reservation_bytes, snapshot_bytes)


def _record(run, kind, raw):
    return ContentRecord.objects.create(project_id=run.project_id, chat_id=run.chat_id,
        run=run, kind=kind, schema_version=1, canonical_bytes=raw,
        digest=sha256(raw).digest())


def _assert_snapshot_delta(before, after, request, reservation, *, new_invocation):
    if before.scope != after.scope or after.revision != before.revision + 1:
        raise PublicationRegistrationError("Budget snapshot revision differs")
    if before.protected_reserves != after.protected_reserves:
        raise PublicationRegistrationError("Protected reserve changed during admission")
    deltas = {"physical_requests": (1, 0),
              "logical_invocations": (int(new_invocation), 0),
              "input_tokens": (0, request.max_input_tokens),
              "output_tokens": (0, reservation.max_output_tokens)}
    for name in before.counters.model_fields:
        previous = getattr(before.counters, name)
        current = getattr(after.counters, name)
        used_delta, held_delta = deltas.get(name, (0, 0))
        if (current.limit != previous.limit or current.used != previous.used + used_delta
                or current.reserved != previous.reserved + held_delta
                or current.unknown_reserved != previous.unknown_reserved):
            raise PublicationRegistrationError(f"Budget {name} admission delta differs")
    if (after.cost.currency != "USD" or before.cost.currency != "USD"
            or Decimal(after.cost.limit) != Decimal(before.cost.limit)
            or Decimal(after.cost.used) != Decimal(before.cost.used)
            or Decimal(after.cost.reserved) != Decimal(before.cost.reserved) + Decimal(reservation.cost_usd)
            or Decimal(after.cost.unknown_reserved) != Decimal(before.cost.unknown_reserved)):
        raise PublicationRegistrationError("Budget cost admission delta differs")
    protected = [reserve for reserve in after.protected_reserves
                 if reserve.purpose not in ({"answer"} if request.role == "answer" else
                                             {"review"} if request.role == "reviewer" else set())]
    for name in after.counters.model_fields:
        counter = getattr(after.counters, name)
        remaining = sum(getattr(item.counters, name) for item in protected)
        if counter.used + counter.reserved + remaining > counter.limit:
            raise PublicationRegistrationError("Protected model capacity would be spent")
    with localcontext(prec=10000):
        if (Decimal(after.cost.used) + Decimal(after.cost.reserved)
                + sum((Decimal(item.cost_usd) for item in protected), Decimal(0))
                > Decimal(after.cost.limit)):
            raise PublicationRegistrationError("Protected model spending would be spent")


def _assert_pricing(request, reservation, evidence):
    provider = request.provider
    if (not provider.accounting_verified or not provider.privacy_verified
            or provider.tokenizer_build_hash != evidence.tokenizer_build_hash
            or provider.rate_manifest_hash != evidence.rate_manifest_hash
            or request.application_request.sha256 != evidence.application_request_sha256
            or type(evidence.input_tokens_upper_bound) is not int
            or evidence.input_tokens_upper_bound < 1
            or evidence.input_tokens_upper_bound > request.max_input_tokens):
        raise PublicationRegistrationError("Trusted model preparation evidence differs")
    rates = {rate.meter: rate for rate in provider.rates}
    if set(rates) != {"input_token", "output_token"}:
        raise PublicationRegistrationError("Provider price meters are unsupported")
    with localcontext(prec=10000):
        maximum = (Decimal(request.max_input_tokens) * Decimal(rates["input_token"].usd_per_unit)
                   / rates["input_token"].unit_size
                   + Decimal(reservation.max_output_tokens) * Decimal(rates["output_token"].usd_per_unit)
                   / rates["output_token"].unit_size)
    if Decimal(reservation.cost_usd) < maximum:
        raise PublicationRegistrationError("Worst-case model cost is underreserved")


def admit_model_request(*, run_id: UUID, owner: UUID, lease_generation: int,
                        run_revision: int, request_bytes: bytes,
                        reservation_bytes: bytes, snapshot_bytes: bytes,
                        expected_snapshot_revision: int,
                        prepared: PreparedModelEvidence) -> PhysicalRequest:
    """Commit exact request, hold and snapshot before a provider may be contacted.

    The caller is the trusted request preparer. `prepared` is an assertion about
    its exact serialized application request and tokenizer, not model output.
    """
    from querivue_agent.codec import canonical_bytes, decode_record
    from querivue_agent.contracts.budgets import BudgetSnapshot, ReservationRequest
    from querivue_agent.contracts.records import ModelRequest, ModelReservation

    with transaction.atomic():
        run = Run.objects.filter(pk=run_id).first()
        if run is None:
            raise PublicationRegistrationError("Run unavailable")
        lock_operator_guard()
        project = Project.objects.select_for_update().get(pk=run.project_id)
        sources = list(RunSource.objects.filter(run_id=run_id).order_by("dataset_id"))
        datasets = list(Dataset.objects.select_for_update().filter(
            pk__in=[source.dataset_id for source in sources]).order_by("id"))
        chat = Chat.objects.select_for_update().get(pk=run.chat_id, project=project)
        run = Run.objects.select_for_update().get(pk=run_id, project=project, chat=chat)
        now = timezone.now()
        if (project.lifecycle != Project.Lifecycle.LIVE
                or chat.lifecycle != Chat.Lifecycle.LIVE
                or run.status not in (Run.Status.RUNNING, Run.Status.REVIEW, Run.Status.FINALIZING)
                or run.owner != owner or run.lease_generation != lease_generation
                or run.revision != run_revision or run.lease_expires_at is None
                or run.lease_expires_at <= now or now >= run.active_deadline
                or now >= run.hard_deadline or run.generated_content_revoked):
            raise PublicationRegistrationError("Model Run authority is stale")
        if len(datasets) != len(sources) or any(
                dataset.project_id != project.id or dataset.lifecycle != Dataset.Lifecycle.LIVE
                or dataset.status != Dataset.Status.READY
                or dataset.ready_snapshot_id != source.snapshot_id
                for dataset, source in zip(datasets, sources)) or any(
                    not _source_snapshot_live(project.id, source.dataset_id, source.snapshot_id)
                    for source in sources):
            raise PublicationRegistrationError("Model source has changed")
        valid = validate_model_admission(run=run, request_bytes=request_bytes,
            reservation_bytes=reservation_bytes, snapshot_bytes=snapshot_bytes,
            expected_snapshot_revision=expected_snapshot_revision + 1)
        request, reservation, proposed, config = (valid.request, valid.reservation,
                                                   valid.snapshot, valid.configuration)
        _assert_pricing(request, reservation, prepared)
        admitted_at = datetime.fromisoformat(reservation.admitted_at)
        expires_at = datetime.fromisoformat(reservation.expires_at)
        timeout_seconds = (config.role_limits[request.role].request_timeout_seconds
                           or config.role_limits[request.role].active_seconds)
        if (admitted_at > now or expires_at <= now
                or datetime.fromisoformat(request.created_at) > now
                or expires_at > admitted_at + timedelta(seconds=timeout_seconds)
                or expires_at > min(run.active_deadline, run.hard_deadline,
                                    run.lease_expires_at)):
            raise PublicationRegistrationError("Model reservation deadline differs")
        existing = PhysicalRequest.objects.select_for_update().filter(pk=request.request_id).first()
        if existing is not None:
            held = BudgetReservation.objects.filter(pk=reservation.reservation_id).first()
            if (existing.run_id != run.id or existing.invocation_id != UUID(request.invocation_id)
                    or existing.request_hash != sha256(request_bytes).digest()
                    or bytes(existing.request_record.canonical_bytes) != request_bytes
                    or held is None or held.run_id != run.id
                    or bytes(held.canonical_record.canonical_bytes) != reservation_bytes
                    or not RunBudgetSnapshot.objects.filter(run=run,
                        revision=proposed.revision,
                        canonical_record__canonical_bytes=snapshot_bytes).exists()):
                raise PublicationRegistrationError("Model admission replay conflicts")
            return existing
        current_row = RunBudgetSnapshot.objects.select_for_update().filter(
            run=run, project=project, chat=chat).order_by("-revision").first()
        if current_row is None or current_row.revision != expected_snapshot_revision:
            raise PublicationRegistrationError("Model budget revision is stale")
        current = _verified(current_row.canonical_record, BudgetSnapshot,
                            canonical_bytes, decode_record)
        if (current.revision != current_row.revision or not _scope_matches(current.scope, run)):
            raise PublicationRegistrationError("Current model budget is unproven")
        # Pre-Run entry charges need an explicit, once-only transfer into this
        # Run snapshot before further model exposure can be admitted.
        if BudgetReservation.objects.filter(intake__admitted_run=run).exists():
            raise PublicationRegistrationError("Associated intake charge handoff unproven")
        invocation = LogicalInvocation.objects.select_for_update().filter(
            pk=request.invocation_id).first()
        new_invocation = invocation is None
        key = request.invocation_key.encode("utf-8")
        request_hash = sha256(request_bytes).digest()
        if invocation is not None:
            if (invocation.run_id != run.id or invocation.role != request.role
                    or bytes(invocation.invocation_key) != key
                    or sha256(bytes(invocation.canonical_request.canonical_bytes)).digest()
                        != bytes(invocation.request_digest)):
                raise PublicationRegistrationError("Logical invocation conflicts")
            prior = _verified(invocation.canonical_request, ModelRequest,
                              canonical_bytes, decode_record)
            if (prior.invocation_id != request.invocation_id or prior.scope != request.scope
                    or prior.role != request.role or prior.action_id != request.action_id
                    or prior.packet_hash != request.packet_hash
                    or prior.configuration_hash != request.configuration_hash
                    or prior.provider != request.provider):
                raise PublicationRegistrationError("Logical invocation evidence differs")
        if LogicalInvocation.objects.filter(run=run, invocation_key=key).exclude(
                pk=request.invocation_id).exists():
            raise PublicationRegistrationError("Logical invocation key conflicts")
        _assert_snapshot_delta(current, proposed, request, reservation,
                               new_invocation=new_invocation)
        limit = config.role_limits[request.role]
        role_requests = list(PhysicalRequest.objects.filter(run=run,
            invocation__role=request.role).select_related("request_record"))
        role_invocations = list(LogicalInvocation.objects.filter(run=run,
            role=request.role).select_related("canonical_request"))
        if limit.limit_scope == "action":
            action = Action.objects.filter(pk=request.action_id, run=run, project=project,
                                           chat=chat, type=request.role).first()
            if (action is None or action.status in ("completed", "failed", "blocked", "cancelled")
                    or not ActionAttempt.objects.filter(action=action, run=run,
                        attempt=action.current_attempt,
                        execution_generation=action.execution_generation).exists()):
                raise PublicationRegistrationError("Model action scope unavailable")
            action_requests = []
            for row in role_requests:
                old = _verified(row.request_record, ModelRequest, canonical_bytes, decode_record)
                if old.action_id == request.action_id:
                    action_requests.append(row)
            role_requests = action_requests
            role_invocations = [row for row in role_invocations if
                _verified(row.canonical_request, ModelRequest, canonical_bytes,
                          decode_record).action_id == request.action_id]
        if (len(role_requests) + 1 > limit.physical_requests
                or len(role_invocations) + int(new_invocation) > limit.logical_invocations):
            raise PublicationRegistrationError("Model role request limit exhausted")
        prior_input = prior_output = 0
        action_cost = Decimal(0)
        for held in BudgetReservation.objects.filter(run=run).select_related("canonical_record"):
            if held.canonical_record.kind == "budget_reservation_request":
                other = _verified(held.canonical_record, ReservationRequest,
                                  canonical_bytes, decode_record)
                if (other.purpose not in ("tool", "dispatch")
                        or other.scope != request.scope or held.phase != "reserved"):
                    raise PublicationRegistrationError("Other reservation scope differs")
                continue
            if held.canonical_record.kind != "model_reservation":
                raise PublicationRegistrationError("Run reservation type unavailable")
            value = _verified(held.canonical_record, ModelReservation,
                              canonical_bytes, decode_record)
            physical_prior = PhysicalRequest.objects.filter(pk=value.request_id,
                run=run).select_related("request_record").first()
            if physical_prior is None:
                raise PublicationRegistrationError("Prior model reservation lacks request")
            old_request = _verified(physical_prior.request_record, ModelRequest,
                                    canonical_bytes, decode_record)
            same_role_scope = value.role == request.role and (
                limit.limit_scope != "action" or old_request.action_id == request.action_id)
            if same_role_scope:
                prior_input += value.max_input_tokens
                prior_output += value.max_output_tokens
            if request.action_id is not None and old_request.action_id == request.action_id:
                action_cost += Decimal(value.cost_usd)
        with localcontext(prec=10000):
            if (prior_input + request.max_input_tokens > limit.cumulative_input_tokens
                    or prior_output + reservation.max_output_tokens > limit.cumulative_output_tokens
                    or Decimal(proposed.cost.used) + Decimal(proposed.cost.reserved)
                        > Decimal(config.spend_caps.run)
                    or (request.action_id is not None and action_cost
                        + Decimal(reservation.cost_usd) > Decimal(config.spend_caps.action))):
                raise PublicationRegistrationError("Model role or Run cap exhausted")
        assert_spend_headroom(project_id=project.id,
            operator_cap=Decimal(config.spend_caps.operator),
            project_cap=Decimal(config.spend_caps.project),
            additional_cost=Decimal(reservation.cost_usd))
        if BudgetReservation.objects.filter(pk=reservation.reservation_id).exists():
            raise PublicationRegistrationError("Model reservation identity conflicts")
        if invocation is None:
            record = _record(run, "model_request", request_bytes)
            invocation = LogicalInvocation.objects.create(id=UUID(request.invocation_id),
                project=project, chat=chat, run=run, role=request.role,
                invocation_key=key, canonical_request=record, request_digest=request_hash)
        request_record = _record(run, "model_request", request_bytes)
        physical = PhysicalRequest.objects.create(id=UUID(request.request_id),
            project=project, chat=chat, run=run, invocation=invocation,
            physical_ordinal=PhysicalRequest.objects.filter(invocation=invocation).count() + 1,
            request_key=UUID(request.request_id).bytes, request_hash=request_hash,
            request_record=request_record, attempt=request.attempt)
        BudgetReservation.objects.create(id=UUID(reservation.reservation_id),
            project=project, chat=chat, run=run,
            reservation_key=UUID(request.request_id).bytes,
            canonical_record=_record(run, "model_reservation", reservation_bytes),
            phase="reserved", revision=1, created_at=admitted_at, expires_at=expires_at)
        RunBudgetSnapshot.objects.create(project=project, chat=chat, run=run,
            revision=proposed.revision,
            canonical_record=_record(run, "budget_snapshot", snapshot_bytes))
        return physical


def claim_model_request(*, run_id: UUID, request_id: UUID, owner: UUID,
                        lease_generation: int, run_revision: int) -> PhysicalRequest:
    """Grant one provider send after rechecking the durable hold and live fence."""
    from querivue_agent.codec import canonical_bytes, decode_record, record_digest
    from querivue_agent.config import RunConfig
    from querivue_agent.contracts.budgets import BudgetSnapshot
    from querivue_agent.contracts.records import ModelRequest, ModelReservation

    with transaction.atomic():
        run = Run.objects.filter(pk=run_id).first()
        if run is None:
            raise PublicationRegistrationError("Run unavailable")
        lock_operator_guard()
        project = Project.objects.select_for_update().get(pk=run.project_id)
        sources = list(RunSource.objects.filter(run_id=run_id).order_by("dataset_id"))
        datasets = list(Dataset.objects.select_for_update().filter(
            pk__in=[source.dataset_id for source in sources]).order_by("id"))
        chat = Chat.objects.select_for_update().get(pk=run.chat_id, project=project)
        run = Run.objects.select_for_update().get(pk=run_id, project=project, chat=chat)
        now = timezone.now()
        if (project.lifecycle != Project.Lifecycle.LIVE
                or chat.lifecycle != Chat.Lifecycle.LIVE
                or run.status not in (Run.Status.RUNNING, Run.Status.REVIEW, Run.Status.FINALIZING)
                or run.owner != owner or run.lease_generation != lease_generation
                or run.revision != run_revision or run.lease_expires_at is None
                or run.lease_expires_at <= now or now >= run.active_deadline
                or now >= run.hard_deadline or run.generated_content_revoked):
            raise PublicationRegistrationError("Model dispatch fence is stale")
        if len(datasets) != len(sources) or any(
                dataset.project_id != project.id or dataset.lifecycle != Dataset.Lifecycle.LIVE
                or dataset.status != Dataset.Status.READY
                or dataset.ready_snapshot_id != source.snapshot_id
                or not _source_snapshot_live(project.id, source.dataset_id, source.snapshot_id)
                for dataset, source in zip(datasets, sources)):
            raise PublicationRegistrationError("Model dispatch source changed")
        if BudgetReservation.objects.filter(intake__admitted_run=run).exists():
            raise PublicationRegistrationError("Associated intake charge handoff unproven")
        physical = PhysicalRequest.objects.select_for_update().filter(pk=request_id,
            project=project, chat=chat, run=run).select_related("request_record", "invocation").first()
        if physical is None or physical.status != "reserved":
            raise PublicationRegistrationError("Model request already claimed or unavailable")
        request = _verified(physical.request_record, ModelRequest,
                            canonical_bytes, decode_record)
        if (request.request_id != str(physical.id) or request.invocation_id != str(physical.invocation_id)
                or request.role != physical.invocation.role
                or physical.request_record.run_id != run.id
                or sha256(bytes(physical.request_record.canonical_bytes)).digest()
                    != bytes(physical.request_hash)
                or not _scope_matches(request.scope, run)):
            raise PublicationRegistrationError("Model dispatch request differs")
        config_record = run.configuration_record
        if (config_record.project_id != project.id or config_record.chat_id not in (None, chat.id)
                or config_record.run_id not in (None, run.id)):
            raise PublicationRegistrationError("Model dispatch configuration scope differs")
        config = _verified(config_record, RunConfig, canonical_bytes, decode_record)
        if (request.configuration_hash != record_digest("configuration", 1,
                config.model_dump(mode="json"))
                or config.models.get(request.role) is None
                or config.models[request.role].identity != request.provider
                or config.models[request.role].inference != request.inference):
            raise PublicationRegistrationError("Model dispatch configuration changed")
        if config.role_limits[request.role].limit_scope == "action":
            action = Action.objects.filter(pk=request.action_id, project=project,
                chat=chat, run=run, type=request.role).first()
            if (action is None or action.status in ("completed", "failed", "blocked", "cancelled")
                    or not ActionAttempt.objects.filter(action=action, run=run,
                        attempt=action.current_attempt,
                        execution_generation=action.execution_generation).exists()):
                raise PublicationRegistrationError("Model dispatch action is stale")
        reservation = BudgetReservation.objects.select_for_update().filter(
            run=run, project=project, chat=chat,
            reservation_key=physical.id.bytes).select_related("canonical_record").first()
        if reservation is None or reservation.phase != "reserved":
            raise PublicationRegistrationError("Model dispatch hold unavailable")
        held = _verified(reservation.canonical_record, ModelReservation,
                         canonical_bytes, decode_record)
        if (held.reservation_id != str(reservation.id) or held.request_id != str(physical.id)
                or held.invocation_id != str(physical.invocation_id)
                or held.role != request.role or held.scope != request.scope
                or reservation.expires_at <= now
                or reservation.expires_at != datetime.fromisoformat(held.expires_at)):
            raise PublicationRegistrationError("Model dispatch hold differs")
        latest = RunBudgetSnapshot.objects.filter(run=run, project=project,
            chat=chat).order_by("-revision").select_related("canonical_record").first()
        if latest is None:
            raise PublicationRegistrationError("Model dispatch budget unavailable")
        budget = _verified(latest.canonical_record, BudgetSnapshot,
                           canonical_bytes, decode_record)
        if (budget.revision != latest.revision or not _scope_matches(budget.scope, run)
                or budget.counters.input_tokens.reserved < held.max_input_tokens
                or budget.counters.output_tokens.reserved < held.max_output_tokens
                or Decimal(budget.cost.reserved) < Decimal(held.cost_usd)):
            raise PublicationRegistrationError("Model dispatch budget hold differs")
        physical.status = "dispatched"
        physical.save(update_fields=("status",))
        return physical

"""Atomically reserve one admitted tool dispatch and prepare its exact request."""

from decimal import Decimal, InvalidOperation, localcontext
from datetime import datetime
from hashlib import sha256
import json
import re
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from .execution_dispatch import prepare_execution
from .finalization_worker import _scope_matches, _verified
from .intake_admission import lock_operator_guard
from .admission_accounting import assert_spend_headroom
from .models import (ActionAttempt, BudgetReservation, BudgetSettlement, Chat,
                     ContentRecord, Dataset, ExecutionOperation, PhysicalRequest,
                     Project, Run, RunBudgetSnapshot, RunSource)
from .publication_service import PublicationRegistrationError


def _action_cost(run, action_id, canonical_bytes, decode_record):
    from querivue_agent.contracts.budgets import ReservationRequest
    from querivue_agent.contracts.records import ModelRequest, ModelReservation

    total = Decimal(0)
    for row in BudgetReservation.objects.filter(run=run).select_related("canonical_record"):
        if row.canonical_record.kind == "budget_reservation_request":
            held = _verified(row.canonical_record, ReservationRequest,
                             canonical_bytes, decode_record)
            if held.purpose != "tool":
                continue
            operation = ExecutionOperation.objects.filter(pk=held.request_id,
                run=run).select_related("action_attempt").first()
            if operation is None:
                raise PublicationRegistrationError("tool cost owner unavailable")
            same_action = operation.action_attempt.action_id == action_id
            bound = Decimal(held.cost_usd)
        elif row.canonical_record.kind == "model_reservation":
            held = _verified(row.canonical_record, ModelReservation,
                             canonical_bytes, decode_record)
            physical = PhysicalRequest.objects.filter(pk=held.request_id,
                run=run).select_related("request_record").first()
            if physical is None:
                raise PublicationRegistrationError("model cost owner unavailable")
            request = _verified(physical.request_record, ModelRequest,
                                canonical_bytes, decode_record)
            same_action = request.action_id == str(action_id)
            bound = Decimal(held.cost_usd)
        else:
            raise PublicationRegistrationError("Action reservation type unavailable")
        if not same_action:
            continue
        if row.phase == "settled":
            settlements = list(BudgetSettlement.objects.filter(reservation=row)
                               .select_related("canonical_record"))
            if len(settlements) != 1:
                raise PublicationRegistrationError("Action settlement unavailable")
            record = settlements[0].canonical_record
            raw = bytes(record.canonical_bytes or b"")
            try:
                body = json.loads(raw)
                if (record.run_id != run.id or sha256(raw).digest() != bytes(record.digest)
                        or canonical_bytes(body) != raw
                        or body["reservation_id"] != str(row.id)):
                    raise ValueError("settlement differs")
                bound = Decimal(body["cost_usd"])
            except (TypeError, ValueError, KeyError) as exc:
                raise PublicationRegistrationError("Action settlement invalid") from exc
            if bound < 0 or not bound.is_finite():
                raise PublicationRegistrationError("Action settlement cost invalid")
        elif row.phase not in ("reserved", "unknown"):
            raise PublicationRegistrationError("Action reservation phase invalid")
        total += bound
    return total


def admit_execution(*, run_id: UUID, action_attempt_id: UUID, request_bytes: bytes,
                    max_cost_usd: str, owner: UUID, lease_generation: int,
                    run_revision: int):
    """Reserve exact tool/dispatch capacity from the current Run budget.

    max_cost_usd is a trusted upper bound for the tool effect. Dispatch
    bookkeeping itself has zero external cost. No effect occurs in this call.
    """
    from querivue_agent.codec import canonical_bytes, decode_record
    from querivue_agent.contracts.budgets import BudgetSnapshot, ReservationRequest
    from querivue_agent.contracts.records import OperationRequest

    if type(request_bytes) is not bytes or len(request_bytes) > 2_000_000:
        raise PublicationRegistrationError("operation request bytes invalid")
    try:
        request = decode_record(request_bytes, OperationRequest)
        if canonical_bytes(dict(request)) != request_bytes:
            raise ValueError("noncanonical request")
        operation_id = UUID(request.operation_id)
        if (not isinstance(max_cost_usd, str) or len(max_cost_usd) > 128
                or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", max_cost_usd)):
            raise ValueError("canonical tool cost bound required")
        cost = Decimal(max_cost_usd)
        deadline = datetime.fromisoformat(request.deadline)
    except (TypeError, ValueError, InvalidOperation) as exc:
        raise PublicationRegistrationError("operation admission input invalid") from exc

    with transaction.atomic():
        initial = Run.objects.filter(pk=run_id).first()
        if initial is None:
            raise PublicationRegistrationError("Run unavailable")
        lock_operator_guard()
        project = Project.objects.select_for_update().get(pk=initial.project_id)
        dataset_ids = RunSource.objects.filter(run_id=run_id).values_list("dataset_id", flat=True)
        for dataset_id in sorted(dataset_ids):
            Dataset.objects.select_for_update().get(pk=dataset_id, project=project)
        chat = Chat.objects.select_for_update().get(pk=initial.chat_id, project=project)
        run = Run.objects.select_for_update().get(pk=run_id, project=project, chat=chat)
        now = timezone.now()
        existing = ExecutionOperation.objects.filter(run=run,
            invocation_key=request.invocation_key.encode()).first()
        replay_after_latch = (existing is not None and run.analysis_started
            and run.revision == run_revision + 1)
        if (project.lifecycle != Project.Lifecycle.LIVE or chat.lifecycle != Chat.Lifecycle.LIVE
                or run.status != Run.Status.RUNNING or run.generated_content_revoked
                or run.owner != owner or run.lease_generation != lease_generation
                or (run.revision != run_revision and not replay_after_latch)
                or run.lease_expires_at is None or run.lease_expires_at <= now
                or now >= run.active_deadline or now >= run.hard_deadline
                or deadline <= now
                or not _scope_matches(request.scope, run)):
            raise PublicationRegistrationError("Run authority is stale")
        from querivue_agent.config import RunConfig
        config_record = run.configuration_record
        if (config_record.project_id != project.id
                or config_record.chat_id not in (None, chat.id)
                or config_record.run_id not in (None, run.id)):
            raise PublicationRegistrationError("Run configuration scope differs")
        config = _verified(config_record, RunConfig, canonical_bytes, decode_record)
        if (config.spend_caps is None or (cost == 0 and config.profile != "offline")
                or cost > Decimal(config.spend_caps.action)
                or cost > Decimal(config.spend_caps.run)):
            raise PublicationRegistrationError("tool cost bound unavailable")
        attempt = ActionAttempt.objects.select_related("action", "task").filter(
            pk=action_attempt_id, project=project, chat=chat, run=run).first()
        if (attempt is None or attempt.action.run_id != run.id
                or attempt.task.run_id != run.id
                or attempt.action.task_id != attempt.task_id
                or attempt.action.type not in ("sql", "python")
                or request.kind != ("sql_query" if attempt.action.type == "sql" else "python_code")
                or attempt.attempt != attempt.action.current_attempt
                or attempt.execution_generation != attempt.action.execution_generation
                or request.task_id != str(attempt.task_id)
                or request.action_id != str(attempt.action_id)
                or request.attempt != attempt.attempt
                or request.execution_generation != attempt.execution_generation):
            raise PublicationRegistrationError("operation attempt differs")
        latest = RunBudgetSnapshot.objects.select_related("canonical_record").filter(
            project=project, chat=chat, run=run).order_by("-revision").first()
        if latest is None or latest.canonical_record.run_id != run.id:
            raise PublicationRegistrationError("budget snapshot unavailable")
        snapshot = _verified(latest.canonical_record, BudgetSnapshot,
                             canonical_bytes, decode_record)
        if snapshot.revision != latest.revision or not _scope_matches(snapshot.scope, run):
            raise PublicationRegistrationError("budget snapshot differs")
        keys = [f"{purpose}:{operation_id}".encode() for purpose in ("tool", "dispatch")]
        old = list(BudgetReservation.objects.filter(run=run, reservation_key__in=keys))
        if old:
            if len(old) != 2 or existing is None or existing.id != operation_id:
                raise PublicationRegistrationError("execution reservation identity conflicts")
            by_key = {bytes(row.reservation_key): row for row in old}
            held = _verified(by_key[keys[0]].canonical_record, ReservationRequest,
                             canonical_bytes, decode_record)
            if Decimal(held.cost_usd) != cost:
                raise PublicationRegistrationError("tool cost replay conflicts")
            return prepare_execution(run_id=run_id, action_attempt_id=action_attempt_id,
                request_bytes=request_bytes, tool_reservation_id=by_key[keys[0]].id,
                dispatch_reservation_id=by_key[keys[1]].id, owner=owner,
                lease_generation=lease_generation, run_revision=run_revision)
        if existing is not None or run.revision != run_revision:
            raise PublicationRegistrationError("operation identity conflicts")

        with localcontext() as context:
            context.prec = 512
            assert_spend_headroom(project_id=project.id,
                operator_cap=Decimal(config.spend_caps.operator),
                project_cap=Decimal(config.spend_caps.project), additional_cost=cost)
            if (_action_cost(run, attempt.action_id, canonical_bytes, decode_record)
                    + cost > Decimal(config.spend_caps.action)):
                raise PublicationRegistrationError("Action cost capacity unavailable")
            if (Decimal(snapshot.cost.used) + Decimal(snapshot.cost.reserved) + cost
                    > Decimal(config.spend_caps.run)):
                raise PublicationRegistrationError("Run cost capacity unavailable")

        data = snapshot.model_dump(mode="json")
        counter_names = ["tool_calls", "dispatch_attempts"]
        if request.kind == "sql_query":
            counter_names.append("query_executions")
        for name in counter_names:
            counter = data["counters"][name]
            protected = sum(item.counters.model_dump()[name]
                            for item in snapshot.protected_reserves)
            if counter["limit"] - counter["used"] - counter["reserved"] - protected < 1:
                raise PublicationRegistrationError(f"{name} capacity unavailable")
            counter["reserved"] += 1
        money = data["cost"]
        with localcontext() as context:
            context.prec = 512
            protected_cost = sum((Decimal(item.cost_usd) for item in snapshot.protected_reserves),
                                 Decimal(0))
            if (Decimal(money["limit"]) - Decimal(money["used"])
                    - Decimal(money["reserved"]) - protected_cost < cost):
                raise PublicationRegistrationError("tool cost capacity unavailable")
            money["reserved"] = format(Decimal(money["reserved"]) + cost, "f")
        data["revision"] += 1
        updated = BudgetSnapshot.model_validate(data)
        raw = canonical_bytes(dict(updated))
        budget_record = ContentRecord.objects.create(project=project, chat=chat,
            run=run, kind="budget_snapshot", schema_version=1, canonical_bytes=raw,
            digest=sha256(raw).digest())
        RunBudgetSnapshot.objects.create(project=project, chat=chat, run=run,
            revision=updated.revision, canonical_record=budget_record)

        expires_at = min(run.lease_expires_at, run.active_deadline,
                         run.hard_deadline, deadline)
        amounts = {name: 0 for name in data["counters"]}
        ids = []
        for purpose, name, reserved_cost, key in (
                ("tool", "tool_calls", max_cost_usd, keys[0]),
                ("dispatch", "dispatch_attempts", "0", keys[1])):
            amounts[name] = 1
            if purpose == "tool" and request.kind == "sql_query":
                amounts["query_executions"] = 1
            typed = ReservationRequest.model_validate(dict(request_id=str(operation_id),
                scope=request.scope, purpose=purpose, counters=amounts,
                cost_usd=reserved_cost, expected_revision=snapshot.revision,
                idempotency_key=key.decode()))
            record_bytes = canonical_bytes(dict(typed))
            record = ContentRecord.objects.create(project=project, chat=chat, run=run,
                kind="budget_reservation_request", schema_version=1, canonical_bytes=record_bytes,
                digest=sha256(record_bytes).digest())
            ids.append(BudgetReservation.objects.create(project=project, chat=chat,
                run=run, reservation_key=key, canonical_record=record,
                created_at=now, expires_at=expires_at).id)
            amounts[name] = 0
            amounts["query_executions"] = 0
        return prepare_execution(run_id=run_id, action_attempt_id=action_attempt_id,
            request_bytes=request_bytes, tool_reservation_id=ids[0],
            dispatch_reservation_id=ids[1], owner=owner,
            lease_generation=lease_generation, run_revision=run_revision)

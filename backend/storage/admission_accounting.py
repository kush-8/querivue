"""Cumulative spend exposure, read under the operator and Project locks."""

from decimal import Decimal, localcontext
from uuid import UUID

from django.db import connection

from .finalization_worker import _verified
from .models import BudgetReservation, BudgetSettlement
from .publication_service import PublicationRegistrationError


def assert_spend_headroom(*, project_id: UUID, operator_cap: Decimal,
                          project_cap: Decimal, additional_cost: Decimal) -> None:
    """Count settled actuals once and all outstanding worst-case holds forever."""
    if not connection.in_atomic_block:
        raise ValueError("spend admission requires a transaction and operator lock")
    from querivue_agent.codec import canonical_bytes, decode_record
    from querivue_agent.contracts.budgets import ReservationRequest
    from querivue_agent.contracts.records import ModelReservation

    total = Decimal(0)
    project_total = Decimal(0)
    for row in BudgetReservation.objects.select_related("canonical_record").order_by("id"):
        if row.canonical_record.kind == "budget_reservation_request":
            other = _verified(row.canonical_record, ReservationRequest,
                              canonical_bytes, decode_record)
            if (other.purpose not in ("tool", "dispatch")
                    or row.project_id != UUID(other.scope.project_id)
                    or row.chat_id != UUID(other.scope.chat_id)
                    or row.run_id != UUID(other.scope.run_id)
                    or row.phase != "reserved"
                    or BudgetSettlement.objects.filter(reservation=row).exists()):
                raise PublicationRegistrationError("Other spend reservation provenance differs")
            cost = Decimal(other.cost_usd)
            with localcontext(prec=10000):
                total += cost
                if row.project_id == project_id:
                    project_total += cost
            continue
        if row.canonical_record.kind != "model_reservation":
            raise PublicationRegistrationError("Spend reservation type unavailable")
        value = _verified(row.canonical_record, ModelReservation, canonical_bytes, decode_record)
        if (row.id != UUID(value.reservation_id) or row.project_id != UUID(value.scope.project_id)
                or row.chat_id != UUID(value.scope.chat_id)
                or row.run_id != (UUID(value.scope.run_id) if value.scope.run_id else None)
                or row.canonical_record.project_id != row.project_id
                or row.canonical_record.chat_id != row.chat_id
                or row.canonical_record.run_id != row.run_id):
            raise PublicationRegistrationError("Spend reservation provenance differs")
        settlements = list(BudgetSettlement.objects.filter(reservation=row).select_related("canonical_record"))
        if row.phase == "settled":
            if len(settlements) != 1:
                raise PublicationRegistrationError("Spend settlement evidence unavailable")
            record = settlements[0].canonical_record
            if (record.lifecycle != record.Lifecycle.LIVE or record.canonical_bytes is None
                    or record.run_id != row.run_id or record.project_id != row.project_id
                    or record.chat_id != row.chat_id):
                raise PublicationRegistrationError("Spend settlement provenance differs")
            from hashlib import sha256
            import json
            raw = bytes(record.canonical_bytes)
            if sha256(raw).digest() != bytes(record.digest):
                raise PublicationRegistrationError("Spend settlement digest differs")
            try:
                body = json.loads(raw)
                if (canonical_bytes(body) != raw or body["reservation_id"] != str(row.id)
                        or body["physical_request_id"] != value.request_id):
                    raise ValueError("settlement identity differs")
                cost = Decimal(body["cost_usd"])
            except (ValueError, TypeError, KeyError) as exc:
                raise PublicationRegistrationError("Spend settlement record invalid") from exc
            if not cost.is_finite() or cost < 0 or cost > Decimal(value.cost_usd):
                raise PublicationRegistrationError("Spend settlement cost invalid")
        elif row.phase in ("reserved", "unknown") and not settlements:
            cost = Decimal(value.cost_usd)
        else:
            raise PublicationRegistrationError("Spend reservation phase conflicts")
        with localcontext(prec=10000):
            total += cost
            if row.project_id == project_id:
                project_total += cost
    with localcontext(prec=10000):
        if (additional_cost < 0 or not additional_cost.is_finite()
                or total + additional_cost > operator_cap
                or project_total + additional_cost > project_cap):
            raise PublicationRegistrationError("Cumulative spend cap exhausted")

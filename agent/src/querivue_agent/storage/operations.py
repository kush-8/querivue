"""Shared storage operation boundary.

This module defines the :class:`StorageOperations` protocol — the framework-free
contract describing every method that :class:`Authority` invokes on its
``self._ops`` (a :class:`LedgerOps` instance). Keeping this protocol free of
Django, sqlite3, or any other storage framework lets callers depend on the
operation surface rather than on a concrete ledger implementation.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class StorageOperations(Protocol):
    """Framework-free protocol for storage operations used by Authority."""

    def transaction(self) -> AbstractContextManager[Any]:
        """Return a context manager for an atomic transaction block."""
        ...

    def create_project(self, project_id: str) -> None:
        ...

    def create_chat(self, chat_id: str, project_id: str) -> None:
        ...

    def create_intake(
        self,
        intake_id: Any,
        submission_key: Any,
        project_id: Any,
        input_json: Any,
        original_hash: Any,
        fence_json: Any,
        expires_at: Any,
    ) -> None:
        ...

    def create_intake_admission(
        self,
        admission_id: Any,
        intake_id: Any,
        submission_hash: Any,
        scope_json: Any,
        assessment_json: Any,
        context_hash: Any,
        configuration_hash: Any,
        policy_version: Any,
        target_json: Any,
        fence_json: Any,
    ) -> None:
        ...

    def create_admission_receipt(
        self,
        receipt_id: Any,
        admission_id: Any,
        intake_id: Any,
        run_id: Any,
        scope_json: Any,
        cutoff_sequence: Any,
        budget_json: Any,
        configuration_hash: Any,
    ) -> None:
        ...

    def create_run(
        self,
        run_id: Any,
        project_id: Any,
        chat_id: Any,
        question: Any,
        scope_hash: Any,
        eligible_dataset_ids: Any,
        budget_json: Any,
        configuration_hash: Any,
        deadline: Any,
    ) -> None:
        ...

    def get_run(self, run_id: str) -> dict | None:
        ...

    def update_run_status(self, run_id: Any, status: Any, **extra: Any) -> None:
        ...

    def claim_run_ownership(
        self, run_id: Any, owner_id: Any, generation: Any, lease_expires_at: Any
    ) -> bool:
        ...

    def renew_lease(
        self, run_id: Any, owner_id: Any, generation: Any, lease_expires_at: Any
    ) -> bool:
        ...

    def store_payload(
        self, payload_id: Any, family: Any, version: Any, canonical_bytes: Any, digest: Any
    ) -> None:
        ...

    def get_payload_by_digest(self, digest: str) -> dict | None:
        ...

    def add_dependency(self, payload_id: Any, dataset_id: Any, snapshot_id: Any) -> None:
        ...

    def create_task(self, task_id: Any, run_id: Any, task_json: Any) -> None:
        ...

    def update_task_status(self, task_id: Any, status: Any) -> None:
        ...

    def create_action(
        self,
        action_id: Any,
        task_id: Any,
        run_id: Any,
        action_json: Any,
        attempt: int = 1,
        execution_generation: int = 1,
    ) -> None:
        ...

    def update_action_status(
        self,
        action_id: Any,
        status: Any,
        attempt: Any = None,
        execution_generation: Any = None,
    ) -> None:
        ...

    def create_invocation(
        self,
        invocation_id: Any,
        run_id: Any,
        intake_id: Any,
        role: Any,
        attempt: Any,
        invocation_key: Any,
        packet_hash: Any,
        request_json: Any,
    ) -> None:
        ...

    def complete_invocation(
        self, invocation_id: Any, status: Any, completion_json: Any = None
    ) -> None:
        ...

    def create_model_reservation(
        self,
        reservation_id: Any,
        invocation_id: Any,
        max_input_tokens: Any,
        max_output_tokens: Any,
        cost_usd: Any,
        expires_at: Any,
    ) -> None:
        ...

    def create_operation(
        self,
        operation_id: Any,
        run_id: Any,
        task_id: Any,
        action_id: Any,
        attempt: Any,
        execution_generation: Any,
        invocation_key: Any,
        request_hash: Any,
        kind: Any,
        request_json: Any,
        input_artifacts_json: Any,
        deadline: Any,
        environment_manifest_id: Any,
    ) -> None:
        ...

    def record_retirement_proof(
        self,
        retirement_id: Any,
        sandbox_id: Any,
        incarnation_id: Any,
        method: Any,
        proof_ref: Any,
        environment_manifest_id: Any,
    ) -> None:
        ...

    def record_operation_outcome(
        self,
        outcome_id: Any,
        operation_id: Any,
        attempt: Any,
        execution_generation: Any,
        request_hash: Any,
        status: Any,
        evidence_json: Any,
        charts_json: Any,
        diagnostics_json: Any,
    ) -> None:
        ...

    def record_outcome(
        self,
        outcome_id: Any,
        action_id: Any,
        run_id: Any,
        attempt: Any,
        execution_generation: Any,
        outcome_json: Any,
    ) -> None:
        ...

    def record_final_result(
        self,
        result_id: Any,
        run_id: Any,
        route: Any,
        candidate_id: Any,
        content_hash: Any,
        completeness: Any,
        rendered_text: Any,
        rendering_policy_version: Any,
        evidence_ids: Any,
        chart_artifact_ids: Any,
        dependencies_json: Any,
        review_status: Any,
    ) -> None:
        ...

    def record_deletion_receipt(
        self,
        deletion_id: Any,
        project_id: Any,
        dataset_id: Any,
        tombstone_revision: Any,
        invalidated_run_ids: Any,
        removed_result_ids: Any,
        deferred_artifact_ids: Any,
        retirement_pending_incarnation_ids: Any,
    ) -> None:
        ...

    def create_review(
        self,
        review_id: Any,
        run_id: Any,
        draft_id: Any,
        review_pass: Any,
        assessment_json: Any,
        verdict: Any,
        draft_content_hash: Any,
        draft_input_packet_hash: Any,
        rendering_policy_version: Any,
        deadline: Any,
    ) -> None:
        ...

    def create_review_reservation(
        self,
        reservation_id: Any,
        review_id: Any,
        max_physical_requests: Any,
        max_input_tokens: Any,
        max_output_tokens: Any,
        cost_usd: Any,
        deadline: Any,
    ) -> None:
        ...

    def record_resume_receipt(
        self,
        resume_id: Any,
        run_id: Any,
        question_id: Any,
        reply_id: Any,
        entry_intake_id: Any,
        run_revision: Any,
        owner_generation: Any,
        original_deadline: Any,
        scope_json: Any,
    ) -> None:
        ...

    def record_model_completion(
        self,
        completion_id: Any,
        reservation_id: Any,
        request_hash: Any,
        status: Any,
        response_ref: Any,
        provider_request_id: Any,
        observed_model_revision: Any,
        stop_reason: Any,
        usage_json: Any,
        error_ref: Any,
    ) -> None:
        ...

    def get_latest_budget_snapshot(self, run_id: str) -> dict | None:
        ...

    def get_dataset(self, dataset_id: str) -> dict | None:
        ...

    def update_dataset_status(self, dataset_id: str, status: str, **extra: Any) -> None:
        ...

    def update_snapshot_prepared(
        self, snapshot_id: str, prepared_ref: str, prepared_hash: str, publication_ref: str
    ) -> None:
        ...

    def record_queue_receipt(
        self,
        receipt_id: Any,
        run_id: Any,
        invocation_id: Any,
        proposal_hash: Any,
        decision_type: Any,
        previous_queue_revision: Any,
        queue_revision: Any,
        run_revision: Any,
        task_mapping: Any,
        action_mapping: Any,
        tasks: Any,
        withdrawn_task_ids: Any,
    ) -> None:
        ...

    def get_tasks_for_run(self, run_id: str) -> list[dict]:
        ...

    def get_evidence_by_id(self, evidence_id: str) -> dict | None:
        ...

    def get_evidence_payloads(self) -> list[dict]:
        ...

    def get_operation_outcomes_for_run(self, run_id: str) -> list[dict]:
        ...

    def get_reviews_for_run(self, run_id: str) -> list[dict]:
        ...

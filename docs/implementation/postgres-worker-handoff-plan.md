# Postgres worker handoff

The user authorized a worker phase that prepares a Postgres result and automatically dispatches its finalization after accounting is reconciled. The [background worker contract](../architecture/background-workers.md#durable-work-records-and-interfaces) owns delivery and the [storage contract](../architecture/database-storage.md#ownership-and-adapter-boundary) owns publication.

Use a bounded finalization work intent as the first implementation slice. Prepare the validated canonical result and durable intent under the same Project and Run guards. Exact replay keeps the existing intent. The selected Celery/Redis transport carries opaque IDs, and Postgres decides whether a worker can claim and complete the intent. Handle delivery loss without creating a second publication. Reuse the existing strict codec and Postgres finalizer. Unsettled accounting leaves the result ineligible.

Verify readiness, cross-Run denial, duplicate dispatch and crash reconciliation with Postgres and scoped synthetic transport tests. Record separately what the upstream adapter can persist from a prepared execution and what still requires the integrated computation or accounting producer. Live providers and R2 mutations are outside this slice.

## Verification on 22 December 2026

The trusted producer operation `prepare_finalization_intent` persists an exact validated answer and its source dependencies alongside durable work. The dispatcher waits for the latest canonical budget and settled reservations, then claims delivery. The Celery task accepts only the version, kind and opaque work/delivery IDs, and invokes the finalizer under the persisted Run fence. Existing typed protected reserves can remain configured while outstanding reservations must be reconciled.

Migrations `0014_finalization_work` and `0015_work_integrity` are applied to local Postgres. The full storage suite passed 97 tests. An isolated Compose project verified real Linux worker and dispatcher images, Redis and Postgres: no delivery while a synthetic snapshot showed reserved capacity, then one publication and artifact binding after a reconciled snapshot was committed. The test containers and synthetic volumes were removed. Retry and stale delivery behavior also passed focused tests. The current candidate caps are five publish attempts, two-minute publisher leases, ten-minute claim leases and a 30-second accounting recheck. Run deadlines and owner leases always remain authoritative.

The producer boundary expects the existing candidate, execution outcomes, blob provenance and actual budget accounting from the application runtime. Those broader compute and accounting writers still need integration. This verification covers the prepared-result handoff and transport, with no live provider or R2 effects.

## Execution and accounting producers

Two private Postgres operations now fill the execution outcome and model settlement parts of the upstream contract. `persist_execution_success` validates strict operation and retirement records and verifies the exact same-Run output blobs before storing the canonical outcome and dependencies. `reconcile_model_completion` applies complete known usage once per physical request and advances the canonical budget snapshot. It supports the case where exact model reservation maxima cover the reserved token and cost exposure. Unknown usage and mixed or unproven holds remain ineligible.

Integration still requires the application admission and dispatch path to persist the typed model reservation, its matching snapshot and all enclosing-scope accounting. The execution worker must also generate authoritative request and retirement evidence and invoke the adoption service. These new operations support prepared durable facts and do not run the agent graph or provider. No schema change is required.

## Admission and execution dispatch

The user authorized the application admission and dispatch implementation. The [storage authority](../architecture/database-storage.md#ownership-and-adapter-boundary) remains the single source of Run and budget state. Implement exact new-run admission, the durable physical model request reservation boundary, and the execution mapping/attempt/incarnation boundary before external effects. Preserve the runtime's original cutoff and deadlines, scoped reservations and source eligibility. The application still needs the framework-free authority adapter across the agent graph before real application runs can use these operations end to end.

The user approved a rolling previous 60-minute intake window and cumulative operator/Project spending caps across runs, with no daily reset. Count settled usage and outstanding worst-case reservations without double charging settlement. Admission must serialize enclosing-scope checks before creating new exposure. Exact retries preserve original identities, cutoff, deadlines and charges. The user also approved `gpt-6-sol` at medium effort for this continuation because `gpt-5.6-sol` is unavailable.

Complete receipt/new-Run admission, atomic physical model reservation and one-use execution dispatch claims, then integrate their callers. Verify duplicate delivery, competing admissions, stale ownership, revoked sources, aggregate exhaustion and failure rollback. Explicitly distinguish a prepared execution mapping and a proof of dispatch admission from actual provider or sandbox execution. Existing standalone SQLite remains independent; no dual-writing or authority cutover is authorized by this work.

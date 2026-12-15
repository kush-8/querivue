# Postgres worker handoff

The user authorized a worker phase that prepares a Postgres result and automatically dispatches its finalization after accounting is reconciled. The [background worker contract](../architecture/background-workers.md#durable-work-records-and-interfaces) owns delivery and the [storage contract](../architecture/database-storage.md#ownership-and-adapter-boundary) owns publication.

Use a bounded finalization work intent as the first implementation slice. Prepare the validated canonical result and durable intent under the same Project and Run guards. Exact replay keeps the existing intent. The selected Celery/Redis transport carries opaque IDs, and Postgres decides whether a worker can claim and complete the intent. Handle delivery loss without creating a second publication. Reuse the existing strict codec and Postgres finalizer. Unsettled accounting leaves the result ineligible.

Verify readiness, cross-Run denial, duplicate dispatch and crash reconciliation with Postgres and scoped synthetic transport tests. Record separately what the upstream adapter can persist from a prepared execution and what still requires the integrated computation or accounting producer. Live providers and R2 mutations are outside this slice.

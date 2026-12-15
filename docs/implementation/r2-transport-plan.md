# Private R2 transport

**Live verification passed.** With the user's configured private test bucket and local Postgres, the smoke command wrote one synthetic object, verified its length and SHA-256 by reading it back, deleted it and confirmed its absence. The resulting local audit record identifies object `967214b3-f337-4a5f-85c3-7acc29905f56`. The remaining gates concern production authorization and cleanup.

R2 now takes priority within the database phase. The [storage contract](../architecture/database-storage.md#ownership-and-adapter-boundary) governs object ownership, immutable writes, revocation and verified scratch files.

Implement and verify the independently usable transport first. Review the limits and abandonment policy before enabling uploads. A live verification requires a designated private bucket, locally configured credentials and authorization for the bounded remote effects. The Postgres authority remains the source of access and cleanup decisions.

On 8 December the user approved a 24-hour minimum for abandoned unadmitted uploads, conditional on positive proof that the staging owner is inactive and that no live references remain. Accepted uploads retain their existing deletion policy.

The transport, staging commit and [opt-in synthetic check](../../README.md#cloudflare-r2-test-configuration) are implemented. The full local storage suite passed 54 tests using Docker Postgres and a simulated object store. The shared authority still owns dependency-aware read eligibility, proof of inactive transfers for real cleanup, and producer-side validation of closed DuckDB files. The production sweep and upload endpoint remain pending.

## Downloads and abandoned transfers

On 13 December the user authorized implementing both checks. Keep the existing private R2 transport and use the [deletion and retention contract](../architecture/database-storage.md#deletion-retention-and-file-layout) for authorization decisions.

- Downloads must resolve the exact artifact within the caller's authorized Project and Chat scope, check its committed blob and live owners, and verify its source and record dependencies. Deny before fetching on a scope mismatch, revocation or an incomplete dependency check. Recheck bounded transfers before exposing bytes and during delivery. Acceptance covers a valid download, cross-owner denial and revocation during transfer.
- The 24-hour sweep applies only to abandoned unadmitted transfers. Before claiming deletion, prove the exact staging generation is retired, no in-flight write can still complete, and no live references remain. Age or lease expiry alone leaves the object ineligible. Claim under the existing Project guard, perform R2 deletion outside the database transaction, verify absence and acknowledge idempotently. Acceptance covers an eligible retired transfer, a recent transfer, an expired lease with an unresolved write, retained uploads, and recovery when deletion succeeded before acknowledgment.

The user approved `gpt-6-sol` at medium reasoning for this batch. The backend now has a governed stream for retained uploads and prepared snapshots, and can retire one abandoned staging blob at a time. A durable transfer acknowledgment and at least 24 hours since both blob creation and that acknowledgment are required. Markerless, conflicting and ambiguous writes remain blocked pending a recovery operation that can prove retirement. General analysis-artifact bindings, the HTTP endpoint and scheduled cleanup remain outside this batch.

All 62 storage tests passed against local Postgres and simulated R2. Coverage includes scope denial, midstream revocation, frozen snapshot dependencies, recent and unresolved transfers, retained uploads and retry after deletion. Migration `0011_blobtransfer` was applied locally. Live R2 evidence still covers the earlier synthetic smoke only.

## HTTP and maintenance integration

The user authorized wiring the approved [artifact download route](../architecture/backend-api.md#management-and-data-endpoints) and scheduled cleanup. The artifact route uses the existing loopback operator boundary, validates the requesting Chat context and resolves an explicit binding to an already visible publication. The maintenance command uses Postgres claims and the existing cleanup operation to schedule bounded batches in a separate opt-in process. Its 24-hour eligibility rules stay in the storage authority. Verify the HTTP stream and cleanup separately with synthetic fixtures before starting periodic cleanup against application records.

Migration `0012_artifactbinding` is applied to local Postgres. All 75 storage tests passed, including WSGI and ASGI streaming and watch-loop coverage. A disposable database and two synthetic objects in the private R2 test bucket verified the routed HTTP response, wrong-Chat and revoked access denial, and a real cleanup sweep. Both objects were confirmed absent. The one-hour watch process is ready to run under [local maintenance setup](../../README.md#cloudflare-r2-test-configuration). Production publication must create the explicit binding, and deferred transfers still need positive retirement evidence.

## Publication registration

The Postgres producer records durable Project, Chat and Run provenance on a fresh staging blob before its first write. Staging adoption rechecks the writer fence and Run eligibility. Registration and download require that proof for the exact blob and Run. Earlier rows are preserved and remain ineligible for download without proof.

The backend finalizer calls registration in the transaction that commits publication, visibility, delivery and the completion state. It also stores a fingerprint receipt for exact replay. The local finalization worker validates the selected candidate and chart-bearing result with the shared codec, resolves the exact same-Run artifacts, and submits reconciled accounting to the finalizer. Follow the [worker contract](../architecture/background-workers.md#responsibilities-and-process-layout). The standalone runtime keeps its SQLite authority. Broker dispatch and upstream preparation of the Postgres records remain pending.

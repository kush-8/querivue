# Database implementation

Started 27 November 2026 at the user's request: implement the database using local Docker Postgres now, with Supabase migration later. The approved [storage architecture](../architecture/database-storage.md) remains authoritative. Existing unrelated changes must be preserved; work stays on main.

User steering during S1a: use Cloudflare for blob storage, interpreted as private Cloudflare R2 object storage. Durable blobs move from the earlier shared-volume deployment choice to R2; local Postgres and the planned Supabase database move remain unchanged. Schema object keys stay provider-neutral. This batch adds no cloud credentials, bucket, SDK or remote object effects. The storage transport slice owns bounded S3 requests, conditional immutable writes, multipart retirement, private access, verified local DuckDB scratch materialization and object cleanup proof.

## Delivery order

1. Local infrastructure foundation: Docker Compose Postgres with a named persistent volume and loopback-only port; explicit Django Postgres environment configuration, bounded connection/lock/statement settings, driver lock and setup instructions. Run fresh schema migrations, Django checks and a persistence probe if Docker is available. Do not silently fall back to SQLite.
2. S1: extract the framework-free atomic authority operation boundary, add Django-owned domain/ledger migrations and shared SQLite/Postgres conformance fixtures. Inspect ownership constraints and canonical binary round trips against real Postgres.
3. S2–S5: upload/preparation, Chat/intake/run operations, access/revocation/cleanup, then quiesced maintenance handoff, in the approved architecture order and acceptance scenarios.

The first coding batch is infrastructure only; completing it does not establish S1 adapter conformance or enable the integrated agent against Postgres. No existing SQLite authority is copied or switched implicitly. Local service startup is authorized by the implementation request; external services, providers and Supabase provisioning are outside this batch.

## Foundation choices

Use the existing Django 5.2 line and psycopg 3, pinned in uv.lock. The selected local image is `postgres:17.12-bookworm`. The Postgres 17 family is supported by Django 5.2 and used by Supabase; the actual future hosted project's version/extensions must still be checked before migration. Credentials remain in ignored environment files; committed examples contain local development placeholders only. Hosted connectivity later supplies host/user/password/database/port and TLS configuration through the same settings. Ordinary startup never resets volumes or automatically migrates application content.

### Foundation task

- [x] Inspect approved ownership, migration and standalone authority boundaries.
- [x] Delegate one bounded infrastructure batch under the project's coding supervision rules.
- [x] Review `compose.yaml`, root `.env.example`, backend settings/driver lock and README setup instructions.
- [x] Start the service, apply existing Django migrations and inspect database/timeouts.
- [x] Verify all 18 committed Django migration records survive container recreation; no temporary test table is needed.
- [x] Record measured versions/results in the storage guide and current resume.

Batch closure refreshes the existing local QMD and code graph indexes after documentation edits; failures must be reported explicitly. Floorplan waits until completion of the database implementation phase.

Local port 5432 was unavailable and responded as a different Postgres service during the first connection probe. Switched this project's defaults and ignored local configuration to 55432; did not alter the existing service. Fresh successful checks used 55432. A combined verification command's automatic approval review timed out; smaller independent checks subsequently succeeded, leaving no foundation verification blocker.

## Verification and open gates

Docker's Linux daemon was unavailable during initial inspection. Sandbox launch failed with WSL access denied; an authorized host launch succeeded, and Docker engine 29.9.2 responded. S1a domain schema constraints now have focused Postgres evidence below. Full S1 shared-adapter conformance, race/operation semantics, authority handoff and S2–S5 gates remain pending. Exact foundation versions/settings are recorded in the storage guide.

## S1a: domain schema prerequisites

The user's continuation authorizes the next implementation batch from the approved storage architecture. Create one Django `storage` app owning Project, Chat, Blob, Upload, Dataset, PreparationAttempt, Snapshot, TableCatalog, ColumnCatalog, ContentRecord, SourceDependency and RecordDependency. Keep runtime Run/action/invocation/publication/accounting tables and adapter extraction in the following S1 batch; do not invent unconstrained run UUID fields or claim shared-adapter conformance.

Model files belong under `backend/storage/models/`; migrations belong under `backend/storage/migrations/`; focused real-Postgres acceptance tests belong under `backend/storage/tests/`. Register the app in backend settings. No API/admin registration, filesystem effects or existing SQLite authority switch occurs.

Use UUID identities, restrictive foreign keys, lifecycle checks, nonnegative revisions/counters and the exact 52,428,800-byte Project raw quota check. Store content/name/title/filename metadata as exact binary payloads where necessary; canonical content digests are indexed rather than globally unique. Add explicit named reversible composite foreign keys for Project/Chat, Project/Blob/Upload, Project/Dataset/attempt/snapshot and catalog/content/dependency ownership. Optional scoped references need implication checks so nulls cannot skip ownership enforcement.

Implementation choice: a Snapshot row represents a committed published immutable snapshot; unpublished preparation candidates stay on attempts. A Dataset has at most one published Snapshot. Its ready pointer must reference its own current attempt's Snapshot. Current attempt and replacement pointers must stay within their Dataset/Project ownership. Lifecycle/service publication rules and content dependency cycle admission remain later service gates; this schema must not claim to enforce them all.

- [x] Implement models and generated initial migration, then explicit reversible ownership constraints.
- [x] Verify fresh migration and reversal/reapplication in an isolated test database.
- [x] Check invalid direct inserts, quota, duplicate scoped identities, cross-owner/null-escape cases and lossless binary round trips with actual Postgres.
- [x] Run Django system/migration drift checks, review generated SQL and catalog constraints.
- [x] Record the completed batch in the storage guide and decision log; index maintenance follows these edits.

Completed 28 November 2026: 12 models, two applied migrations, 25 additional composite FKs and 9 additional hash/lifecycle checks verified by catalog inspection; 10/10 isolated Postgres tests pass after final revision-counter changes. Missing Docker engine caused the first resumed check to time out; service restart restored verification. No code/model substitution was made after the mandated coding worker hit its usage limit; its saved changes passed fresh supervisor checks. The remaining S1 runtime schema and atomic adapter boundary are next. R2 transport/provisioning and S2–S5 behavior remain later slices.

## S1b: Chat/intake/run ledger schema

The next continuation implements Message, Intake, ChatVisibility, Run and RunSource inside the existing storage app, and adds scoped run ownership to ContentRecord. Reuse immutable content record references for original input, target/configuration/basis/budget/timer payloads instead of adding JSON or duplicated source text. All new rows carry explicit owning Project/Chat where applicable, restrictive relations, UUID identity and named same-owner composite foreign keys. Add a nullable admitted-run pointer only with one admission per intake, never a fabricated preadmission Run. A Run references its actual original Intake/Message and Chat; RunSource freezes exact Dataset/snapshot identities with unique Dataset and ordinal per Run. Source-free Runs have zero RunSource rows.

Run operational fields include immutable received cutoff, active owner/positive generation/lease, original deadlines, status/revision, irreversible analysis-started and separate generated-content revocation flags. Releasing the owner preserves the generation; owner/lease expiry must both be present or absent. The Run's original Intake must admit that same Run, while subsequent reply Intakes may resume it without changing its origin. Active task/candidate/wait pointers are deferred until their typed tables exist; raw unconstrained UUID substitutes are excluded. Configuration/basis/budget/timer content references must be explicit, without invented hashes/defaults. Runtime accounting, action/invocation/publication/delivery families and admission/claim/publication services remain the following S1 work.

Add generated migration `0003` and explicit reversible ownership constraints in `0004`, preserving already-applied S1a migrations. Verify fresh migrate and reversal/reapplication in isolated Postgres, null-reference guards, same-Project/different-Chat references, mismatched Dataset/snapshot RunSource, unique intake admission, stable visibility keys/cutoffs, exact content reuse and independent revocation marker. Review actual generated SQL/catalog constraints, run existing and new schema tests, then apply additive migrations to local development Postgres.

Inspection confirmed existing standalone `Authority.admit` composes several independently committed LedgerOps calls and includes placeholder values. Do not copy those placeholders into the new schema or present that implementation as an atomic conforming Postgres operation. The later shared operation extraction must establish one guarded read/check/write transaction and test SQLite/Postgres conformance before authority selection changes.

Completed 28 November 2026: five new runtime models and ContentRecord Run ownership; migrations 0003/0004 applied to local Postgres. All 21 new deferred ownership FKs plus one new digest-length check were verified in the development catalog. Parent full storage verification passed 18/18; after isolating two potentially masking negative test inputs, focused runtime verification passed 8/8. Fresh test database migration, 0004 reversal/reapplication, the old 0002 test's restoration to the current leaf, migration drift/system/whitespace checks pass. No development fixtures, API route, provider call, R2 effect or SQLite authority change occurred. Remaining S1 work is the extended ledger families and shared atomic operation contract/adapters; this batch does not establish adapter conformance.

## S1c: execution, review, publication and accounting records

User authorized starting the remaining ledger work, reaffirmed the coding rules and requested relevant plugins. Continue on main with fresh gpt-5.6-sol medium coding workers, supervisor-owned planning/review/documentation, no TDD and preserved unrelated changes. Use existing Superpowers, QMD, Code Review Graph, Context7 and focused Karpathy/Ponytail guidance. Context7's connected plugin resolved Django and supplied Django 5.2 migration/nullable-uniqueness documentation successfully.

Implement typed relational indexes for tasks/actions/attempts/outcomes; logical invocations and physical requests/completions; execution mappings/incarnations/outcomes/retirement; drafts/reviews and analytical waits/accepted replies; final candidates/publications; reservations/settlements, budget snapshots and per-cycle progress. Reuse strict canonical ContentRecord payloads, preserving exact bytes and hashes; no generic replacement JSON documents. Each family needs named scoped identity/attempt/sequence uniqueness and same-Project/Chat/Run constraints. Entry requests retain intake ownership without fabricated run IDs. Publication has one terminal identity per Run, including notices; reviewed publication binds the exact approving review/draft, while Direct and notices carry no reviewer-approval label. Unknown physical outcomes remain distinct from successful completion; accounting history cannot be silently overwritten or refunded by retries.

Add only new migrations after 0004. No adapter may be selected until the shared atomic boundary, validators and conformance fixtures pass. The existing standalone Authority's multi-commit placeholder behavior is a recorded prerequisite, not a specification to copy. No source/live provider, sandbox, R2 or hosted service effects are part of schema verification. Use real isolated Postgres fixtures for cross-owner and optional-reference null escapes, duplicate physical identity, stale-attempt links, exact review/publication binding, single reply/publication and non-overwriting accounting identities. Migration tests must restore the latest leaf in finally. Review and apply additive local migrations only after focused checks pass; update stable guides and indexes once at batch closure.

S1c completed 7 December 2026: required coding worker delivered the ledger families and migrations 0005/0006; supervisor review corrected nullable ownership and approval binding risks before acceptance. Eight focused tests and the full 26-test storage suite passed; both additive migrations are applied locally. Catalog verification confirmed 66 deferred restrictive composite FKs, 10 digest checks and 39 storage models. Durable evidence and remaining service/adapter gates are in the [storage guide](../architecture/database-storage.md#status-and-boundaries). Remaining S1 work starts with missing operator/evidence/delivery/cleanup records and the shared atomic authority boundary, then conformance and race/recovery checks. The overall database phase continues; retain this plan and defer Floorplan refresh until phase completion.

The S1b pointer deferral is closed. Migrations 0007/0008 are applied locally and all 29 storage tests passed. The remaining S1 work above continues. See [Run pointer ownership](../architecture/database-storage.md#ownership-and-adapter-boundary).

Delivery and cleanup schemas are complete through 0010. Continue with evidence and artifact bindings. Before implementing OperatorGuard, settle which admissions and budget units to count and whether intake rate uses a rolling hour or a fixed clock hour. Service-level replay and recovery checks belong to the atomic adapter work. [Current verification](../memory.md#current-resume--read-this-before-history)

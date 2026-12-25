# Querivue

Querivue is an AI engineering portfolio project for asking questions about uploaded datasets. The planned agent routes questions to SQL or Python, reuses verified results for follow-ups, and asks for clarification when an assumption could change the answer. Results will link to inspectable evidence.

The repository currently contains the React and Django starter apps and an importable Python agent package. See the [PRD](docs/PRD.md) for the agreed scope, the [decision log](docs/memory.md) for design decisions, the [overall architecture](docs/architecture/overall.md) for system boundaries and focused component documents, and the [working rules](docs/rules.md) for our collaboration process and [coding rules](docs/coding-rules.md) for coding tasks.

## Repository layout

| Directory | Purpose |
| --- | --- |
| [`agent/`](agent/) | Standalone Python package for the agent, future CLI, and evaluations. |
| [`backend/`](backend/) | Django application and future background workers. |
| [`frontend/`](frontend/) | React and TypeScript app built with Vite. |
| [`docs/`](docs/) | PRD, decision log, and future design documents. |

## Local setup

Install Node.js with npm, Python 3.12, [uv](https://docs.astral.sh/uv/), and Docker Desktop. The scaffold was verified with Node.js 22.18 and Python 3.12.

Copy the shared environment template from the repository root, then replace the example password with a local-only value. Do not commit `.env`.

```sh
cp .env.example .env
docker compose up -d postgres
```

Run the frontend from the repository root in one terminal.

```sh
cd frontend
npm ci
npm run dev
```

Run the Django backend from the repository root in another terminal. Django owns the Postgres schema through its migrations.

```sh
cd backend
uv sync --locked
uv run --locked --env-file ../.env python manage.py migrate
uv run --locked --env-file ../.env python manage.py check
uv run --locked --env-file ../.env python manage.py runserver
```

The Compose service binds Postgres only to loopback on port 55432 and stores its data in the persistent `postgres_data` volume. `docker compose down` preserves that volume; do not add `--volumes` unless you intend to delete the local database.

Database connections fail after 5 seconds, wait at most 5 seconds for locks, limit statements to 30 seconds, and close transactions left idle for 30 seconds. The application does not automatically retry failed database work.

For a later hosted Postgres migration, keep the same database variables and change `POSTGRES_HOST`, `POSTGRES_PORT`, and `POSTGRES_SSLMODE` as required by the provider. Set `POSTGRES_SSLROOTCERT` when the provider supplies or requires a CA certificate. Django migrations move the application schema, not database contents, provider roles, extensions, or storage objects; those need a separate migration plan.

### Cloudflare R2 test configuration

Use a dedicated private bucket for the synthetic transfer check. In the ignored root `.env`, set `R2_ACCOUNT_ID`, `R2_BUCKET_NAME`, `R2_ACCESS_KEY_ID`, and `R2_SECRET_ACCESS_KEY`. Use S3 credentials with Object Read & Write permission scoped to that bucket. Leave public access disabled. Ordinary Django startup and offline tests work with the R2 settings empty. [Cloudflare R2 credentials](https://developers.cloudflare.com/r2/api/tokens/)

With local Postgres running and migrated, run the following from `backend/` to write a small synthetic object, verify its bytes, delete it and confirm its absence. Replace `YOUR_PRIVATE_TEST_BUCKET` with the exact configured test bucket name.

```sh
uv run --locked --env-file ../.env python manage.py r2_smoke --test-bucket YOUR_PRIVATE_TEST_BUCKET --allow-effects
```

The local download endpoint is `GET /api/v1/projects/{project_id}/artifacts/{artifact_id}/content/`. Send `X-Querivue-Client: web` and `X-Querivue-Chat: {chat_id}`. It serves explicit bindings to visible publications. Set `QUERIVUE_DOWNLOAD_ORIGIN` to the exact loopback origin if you use an address or port other than `http://127.0.0.1:8000`.

Run the R2 maintenance process from `backend/` when you want automatic cleanup. It checks once per hour by default and attempts up to 20 eligible blobs per pass. Omit `--watch` for a single pass.

```sh
uv run --locked --env-file ../.env python manage.py r2_cleanup --allow-effects --watch
```

### Postgres finalization worker

For a Run already prepared in Postgres, invoke the worker from `backend/` using PowerShell. Replace the five placeholders with the persisted Run and result record IDs and the current owner, lease generation and Run revision.

```powershell
$env:PYTHONPATH = (Resolve-Path ../agent/src).Path
uv run --locked --extra worker --env-file ../.env python manage.py finalize_prepared_run RUN_ID RESULT_RECORD_ID OWNER_ID LEASE_GENERATION RUN_REVISION
```

The worker requires a chart-bearing result and reconciled Postgres accounting. It validates records with the shared agent codec and prints the committed publication UUID. Replaying the same prepared input returns the same UUID.

For automatic delivery, start the opt-in Linux worker and dispatcher from the repository root after applying the backend migrations.

```powershell
docker compose --profile finalization up -d --build finalization_redis finalization_worker finalization_dispatcher
```

The dispatcher waits for reconciled accounting before submitting a prepared finalization intent. The worker uses the separate private Redis broker for delivery and reads durable state from Postgres. Stop those three services individually when the local worker is no longer needed.

Set up and check the standalone agent package from the repository root.

```sh
cd agent
uv sync --locked
uv run --locked python -c "import querivue_agent"
```

The frontend and backend currently run as separate starter apps. Hosted Postgres through Supabase and the CI workflow are planned. The standalone agent package keeps its own SQLite state and does not use the Django database.

## Checks

- In `frontend/`, run `npm run lint` and `npm run build`.
- In `backend/`, run `uv run --locked --env-file ../.env python manage.py check`.
- In `backend/`, run `uv run --locked --env-file ../.env python manage.py test storage --noinput` for the domain schema acceptance checks against a disposable Postgres test database. The local database role must be able to create test databases.

# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

### Build and Development

**Frontend:**
- `frontend dev` - Start Vite dev server (`npm run dev` in `frontend/`)
- `frontend build` - Build the frontend (`npm run build` in `frontend/`)
- `frontend lint` - Run Oxlint type-aware linting (`npm run lint` in `frontend/`)

**Backend:**
- `backend runserver` - Start Django development server (`python manage.py runserver` in `backend/`)
- `backend makemigrations` - Create Django migrations (`python manage.py makemigrations` in `backend/`)
- `backend migrate` - Apply Django migrations (`python manage.py migrate` in `backend/`)
- `backend test` - Run Django tests (`python -m pytest` or `python manage.py test` in `backend/`)

**Full Project:**
- `agent test` - Run the agent package tests (see `agent/` directory)
- Install dependencies: use virtual environments in `backend/.venv/` and `agent/.venv/`

### Testing

**Backend Django Tests:**
- Run all storage tests: `cd backend && python -m pytest storage/tests/ -v`
- Run specific test file: `cd backend && python -m pytest storage/tests/test_schema.py -v`
- Tests use Django's `TransactionTestCase` with PostgreSQL

**Frontend Tests:**
- No dedicated test framework configured; use `npm test` or add Vitest/Jest configuration

### Architecture Overview

This project consists of three main components:

1. **Backend (Django)** - `backend/` directory
   - Django 5.2.19 project with PostgreSQL
   - Core storage models: Projects, Datasets, Blobs, Uploads, ContentRecords, CatalogTables
   - Managed via Django admin and REST API endpoints
   - Migrations in `backend/storage/migrations/` (16 migrations, scoped integrity features)
   - Key apps: `storage` (models, services), `config` (Django settings, URLs)
   - API endpoint: `GET /api/v1/projects/{project_id}/artifacts/{artifact_id}/content/`

2. **Frontend (React + Vite)** - `frontend/` directory
   - React 19 with TypeScript
   - Vite dev server with HMR
   - Component: `src/App.tsx` (dashboard with counter, icons, links)
   - Build output: `frontend/dist/`

3. **Agent (Python)** - `agent/` directory
   - Querivue agent SDK with model providers (Ollama, OpenRouter, OpenAI-compatible)
   - Contracts layer defining data models (StrictRecord, DateWindow, SourceDependency, etc.)
   - Runtime: model execution, checkpoint saving, SQL tools, tracing
   - Evaluation: baseline building, oracle verification, DeepEval integration
   - Providers: OllamaCloudProvider, OpenRouterProvider, Google/Nvidia/Cloudflare providers

### Code Structure Highlights

- **Storage models** (`backend/storage/models/`): Django models with cross-project ownership guarantees, scoped integrity constraints, and blob storage handling
- **Agent contracts** (`agent/src/querivue_agent/contracts/`): Data models including `UserMessage`, `PackageBuild`, `ToolCallRecord`, `GoldenToolCall`, `BooleanColumn`, and evaluation-related types
- **Agent runtime** (`agent/src/querivue_agent/runtime/`): Model execution, checkpointing, SQL runner, policy validation, tracing
- **Agent evaluation** (`agent/src/querivue_agent/evaluation/`): Baseline computation, oracle coverage, DeepEval metric integration
- **Frontend components** (`frontend/src/`): Single page app with Vite HMR, React Query integration

### Important Notes

- The backend uses environment variables from `.env` or Docker for database connection (`POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`)
- Django's `SECRET_KEY` is set to a development value - never use in production
- The project has 16 database migrations with scoped integrity features (see `backend/storage/migrations/`)
- Frontend uses React Compiler not enabled due to performance impact
- The agent SDK contracts are in `agent/src/querivue_agent/contracts/` with strict type validation

## Querivue only

### Project docs

- Use `docs/memory.md` for the current resume section and decision history
- Use `docs/PRD.md` for product scope
- Use `docs/architecture/overall.md` for cross-component architecture
- Use the relevant focused architecture guide and specification for component contracts
- Use `docs/rules.md` for collaboration and maintenance
- Use `docs/coding-rules.md` for coding workflow

### Agent integration

- Continue the current phase using its approved plan and agenda
- At phase completion, reorganize `docs/architecture/agent-integration.md` by stable topic
- Preserve approved contracts, ownership, interfaces, recovery behavior, constraints, rationale, and verification gates
- Retain review history in `docs/memory.md`, remove superseded planning and status text, and repair affected links and anchors
- Start later phases with their own phase planning documents

### LangChain reuse policy

- Before adding or retaining agent plumbing, apply the LangChain reuse policy in `docs/architecture/overall.md#langchain-reuse-policy`
- Use compatible maintained components when they meet the requirements
- Document concrete unsupported behavior before building a custom alternative
- Include the policy in applicable worker briefs

### Indexes

- Use QMD collection `querivue-docs` for `docs/**/*.md`
- Follow discovery and local maintenance in `docs/rules.md#discovery-and-local-maintenance`
- After a completed batch or review round, refresh and verify QMD once if indexed docs changed and code-review-graph once if source changed
- Before global `qmd update`, confirm scope and absence of update hooks
- Standing authorization covers existing local Querivue indexes
- Creating indexes, installing QMD or its skill, running hooks, generating embeddings, and downloading models require separate authorization
- Report refresh or validation failures

### Floorplan

- Refresh the existing map at agreed phase completion or on an explicit earlier request
- Accumulate changes during the phase
- Update affected descriptions, connections, guided flows, open questions, and recent-work notes
- Use blueprint mode for planned pieces and label implementation and approval status accurately
- Verify the build and show the refreshed map
- Report refresh or validation failures
- Keep the generated map out of Git and complete its refresh before the final code-review-graph update
- Standing authorization covers local map maintenance
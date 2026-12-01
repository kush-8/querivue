# Querivue Agent Implementation Plan

## Overview
Comprehensive plan to close all gaps identified in the codebase audit against the approved architecture (database-implementation-plan.md S1a-S1c, agent-integration.md, PRD.md, T18 evaluation infrastructure).

---

## Gap Analysis Summary

| # | Component | Status | Severity |
|---|-----------|--------|----------|
| 1 | ClarificationAgent | Missing file | **Critical** - crashes on clarification |
| 2 | SQL Specialist subgraph | Stub returns empty | **Critical** - no SQL execution |
| 3 | Python Specialist subgraph | Stub returns empty | **Critical** - no Python execution |
| 4 | Recovery validation | Placeholder skips authority | **High** - unsafe resume |
| 5 | Authority dummy values | Hardcoded UUIDs, fake budgets | **High** - incorrect accounting |
| 6 | Live evaluation path | Delegates to scripted | **Medium** - no real e2e tests |
| 7 | LangSmith observability | Not implemented | **Medium** - per T06 policy |
| 8 | Ragas evaluation | Not present | **Low** - custom oracle exists |

---

## Phase 1: Critical Execution Path (Weeks 1-2)

### 1.1 ClarificationAgent Implementation

**Files to create:**
- `agent/src/querivue_agent/specialists/clarification.py`

**Requirements from architecture:**
- Private subgraph with single node (model call → structured output)
- Input: `ClarificationInput` (issue, context)
- Output: `ClarificationOutput` (question, suggestions, slot ≤ 2)
- Uses ModelGateway with `clarification_agent` role
- Prompt: `prompts/clarification_agent.md`
- Max 2 clarification slots per run (enforced by `ClarificationWait` model)

**Integration points:**
- `wrappers.py:409-462` already has `clarification_agent_wrapper` - just needs real specialist
- `authority.py:463-489` has `accept_reply` for resume receipt
- Outer graph node: `clarification` in `graph.py`

### 1.2 SQL Specialist Subgraph

**Files to modify:**
- `agent/src/querivue_agent/specialists/sql.py` - replace `run_sql()` stub
- Create `agent/src/querivue_agent/specialists/sql_graph.py` - LangGraph StateGraph

**Subgraph design (per agent-integration.md):**
```
State: SQLSpecialistState
  - objective, authorized_tables, authorized_evidence, policy_version
  - analysis_timezone, resource_limits, artifact_dir
Nodes:
  1. plan_query (model) → SQLActionPlan
  2. validate_sql (SQLPolicyValidator) → valid/invalid
  3. execute_query (SQLRunner mailbox) → TabularEvidence
  4. inspect_evidence (optional) → evidence profile
Edges: plan → validate → execute → (inspect?) → END
```

**Key contracts:**
- Uses `SQLRunner` with file mailbox protocol (DuckDB persistence)
- `SQLPolicyValidator` with SQLGlot (100+ allowed functions)
- Output: `TabularEvidence` with content_hash, artifact_ref
- Budget reservation via `authority.reserve_model`/`reserve_dispatch`

### 1.3 Python Specialist Subgraph

**Files to modify:**
- `agent/src/querivue_agent/specialists/python.py` - replace `run_python()` stub
- Create `agent/src/querivue_agent/specialists/python_graph.py` - LangGraph StateGraph

**Subgraph design:**
```
State: PythonSpecialistState
  - objective, authorized_evidence (evidence_id → Path), resource_limits
  - sandbox_id, artifact_dir, analysis_timezone
Nodes:
  1. plan_code (model) → PythonActionPlan
  2. execute_python (PythonRunner via SandboxController) → artifacts
  3. validate_output (artifact validation: PNG/Parquet) → EvidenceCandidate
Edges: plan → execute → validate → END
```

**Key contracts:**
- Fresh process per action via `SandboxController` (E2B/local)
- `PythonRunner` executes in sandbox, returns artifact refs
- Output: `TabularEvidence` + `ChartArtifact` list
- Network blocked, read-only inputs, cgroup v2, bubblewrap

---

## Phase 2: Authority & Recovery Hardening (Week 3)

### 2.1 Authority Real Implementation

**File: `agent/src/querivue_agent/runtime/authority.py`**

**Fixes needed:**
| Method | Current | Required |
|--------|---------|----------|
| `reserve_model` | Creates fake budget via `create_initial_budget` | Read `RunBudgetSnapshot` from ledger (latest revision) |
| `reserve_review` | Hardcoded counters | Calculate from actual review input size |
| `reserve_dispatch` | Creates dummy task | Read task from ledger, check prerequisites |
| `read_projection` | Builds minimal RunState | Full reconstruction from ledger: tasks, actions, outcomes, evidence, budget |
| `commit_decision` | Hardcoded invocation_id | Use actual invocation from supervisor decision |
| `publish_evidence` | Stores payload | Verify evidence hash, check dependencies exist |
| `commit_preparation` | Updates snapshot | Validate `PreparedCandidate` against catalog |

**New methods needed:**
- `get_run_budget(run_id)` → `BudgetSnapshot` from latest `RunBudgetSnapshot`
- `get_tasks_for_run(run_id)` → list of `Task` with status
- `get_evidence_by_id(evidence_id)` → `TabularEvidence` from artifact store

### 2.2 Recovery Validation

**File: `agent/src/querivue_agent/runtime/recovery.py`**

**Implement `_validate_restored_state`:**
```python
def _validate_restored_state(run_state, authority, config) -> list[str]:
    warnings = []
    # 1. Verify all dataset_ids still eligible via authority
    for ds_id in run_state.eligible_dataset_ids:
        if not authority.is_dataset_eligible(ds_id, run_state.scope):
            warnings.append(f"Dataset {ds_id} no longer eligible")
    
    # 2. Verify budget revision matches ledger
    ledger_budget = authority.get_run_budget(run_state.run_id)
    if ledger_budget.revision != run_state.budget.revision:
        warnings.append(f"Budget revision mismatch: state={run_state.budget.revision}, ledger={ledger_budget.revision}")
    
    # 3. Verify no terminal actions pending
    for task in run_state.pending_tasks:
        if task.status in ("completed", "failed"):
            warnings.append(f"Task {task.task_id} already terminal")
    
    # 4. Check deadline
    if run_state.deadline < now_utc():
        warnings.append("Run deadline passed")
    
    return warnings
```

**Enhance `_load_latest_checkpoint`:**
- Reconstruct full `RunState` from checkpoint channels
- Validate checkpoint `run_revision` matches ledger
- Load evidence registry, outcomes, budget from ledger if checkpoint stale

---

## Phase 3: Evaluation & Observability (Week 4)

### 3.1 Live Evaluation Path

**File: `agent/src/querivue_agent/evaluation/runner.py`**

**Modify `_run_live_case`:**
```python
async def _run_live_case(case, baseline, work_dir):
    """Run actual agent pipeline for a fixture case."""
    from querivue_agent.graph import build_graph, RunConfig
    from querivue_agent.runtime.authority import Authority
    from querivue_agent.storage.ledger import Ledger
    from querivue_agent.runtime.checkpoints import create_checkpoint_saver
    
    # Setup test ledger (SQLite in-memory or temp)
    ledger = Ledger.connect_test()
    authority = Authority(ledger)
    checkpointer = create_checkpoint_saver()
    graph = build_graph(authority=authority, checkpointer=checkpointer)
    
    # Submit intake for each source
    for source in case.sources:
        # ... prepare dataset from baseline ...
        intake_id = await submit_intake(ledger, source)
        admission = await assess_entry(intake_id)
        receipt = authority.admit(admission)
    
    # Run graph to completion
    config = RunConfig(run_id=receipt.run_id, ...)
    result = await graph.ainvoke(initial_state, config)
    
    # Extract obligations from final result
    return extract_obligations(result)
```

### 3.2 LangSmith Observability (T06 Policy)

**Per T06: "Automatic raw tracing stays off. Optional hosted export has separate explicit activation/cost gate."**

**Implementation:**
1. **New file:** `agent/src/querivue_agent/runtime/langsmith_export.py`
2. **Activation:** Environment variable `LANGSMITH_ENABLED=1` + `LANGSMITH_API_KEY`
3. **Export scope:** Only sanitized metadata (no raw prompts/responses)
4. **Integration point:** `TraceRecorder.save()` → if enabled, also push to LangSmith

**Sanitized export schema:**
```python
@dataclass
class LangSmithEvent:
    run_id: str
    event_type: str  # model_call, tool_call, review_verdict, etc.
    metadata: dict   # provider, model, tokens, cost, duration_ms
    # NO: prompts, responses, tool arguments, evidence content
```

**Files to modify:**
- `runtime/trace.py` - add optional LangSmith client initialization
- `runtime/models.py` - ModelGateway records usage to trace recorder
- Add `langsmith` to `pyproject.toml` (already in lockfile transitively)

### 3.3 Dual-Track Evaluation Pipeline

**Track A: Custom Independent Oracle (Primary Gate)**
- File: `evaluation/oracle.py` — already implemented
- Frozen gold standards with precision policies (exact/decimal_places/tolerance)
- Obligation coverage verification + terminal class taxonomy (G01-G10)
- Completely independent of system under test
- Zero external dependency, runs offline, deterministic

**Track B: LangSmith Evaluations (Supplementary Layer, Opt-in)**
- Activation: `LANGSMITH_EVAL_ENABLED=1` + `LANGSMITH_API_KEY` (separate from trace export)
- Dataset management: eval cases as LangSmith datasets with versioning
- LLM-as-judge evaluators for semantic metrics oracle can't capture:
  - Answer helpfulness / completeness / relevance
  - Reasoning quality
  - Tool usage appropriateness
- Run comparison UI, regression dashboards, trend alerts
- Integrates with LangSmith traces (if trace export also enabled)

**Integration in `runner.py`:**
```python
async def run_suite(
    case_ids: list[str] | None = None,
    mode: Literal["scripted", "live"] = "scripted",
    langsmith_eval: bool = False,  # NEW: opt-in
) -> SuiteResult:
    # ... existing oracle verification ...
    
    if langsmith_eval and is_langsmith_eval_enabled():
        from querivue_agent.evaluation.langsmith_eval import run_langsmith_evaluation
        ls_results = await run_langsmith_evaluation(case_ids, mode)
        # Merge results: oracle verdict = gate, LS scores = supplementary
```

**New file:** `agent/src/querivue_agent/evaluation/langsmith_eval.py`
- `create_eval_dataset()` — push fixture cases to LangSmith dataset
- `define_evaluators()` — LLM judges with rubric prompts
- `run_langsmith_evaluation()` — execute eval run, return scores
- `merge_results()` — combine oracle verdict + LS metrics

---

## Phase 4: Integration Testing (Week 5)

### 4.1 Test Matrix

| Test | Components | Fixture |
|------|------------|---------|
| SQL execution | SQLSpecialist → SQLRunner → DuckDB | `evals/fixtures/sql_basic.csv` |
| Python execution | PythonSpecialist → Sandbox → artifacts | `evals/fixtures/python_plot.py` |
| Clarification flow | Outer graph → ClarificationAgent → resume | `evals/fixtures/ambiguous_question.txt` |
| Full pipeline | All specialists + Reviewer | `evals/fixtures/end_to_end/` |
| Recovery | Checkpoint → restore → resume | `evals/fixtures/checkpoint_*` |
| Budget enforcement | Authority → reservations → denial | `evals/fixtures/budget_exhaustion/` |

### 4.2 CI Integration

**Add to `agent/pyproject.toml`:**
```toml
[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
markers = [
    "unit: fast unit tests",
    "integration: requires ledger/sandbox",
    "e2e: full pipeline with fixtures",
    "eval: evaluation suite (slow)",
]
```

---

## Dependencies & Prerequisites

### Already Available (uv.lock)
- `langgraph` 1.2.24
- `langchain-core` 1.8.4
- `langsmith` 0.15.1 (transitive)
- `sqlglot` (for SQLPolicyValidator)
- `duckdb` (for SQLRunner)
- `e2b` (for SandboxController)

### Need to Add
- None for core implementation
- `ragas` only if semantic evaluation added later

---

## Risk Assessment

| Risk | Impact | Mitigation |
|------|--------|------------|
| SQLGlot dialect gaps | SQL validation fails on valid queries | Test against 100+ allowed functions list; maintain allowlist |
| Sandbox startup latency | Python specialist slow | Pool sandbox sessions; reuse for same run |
| Checkpoint size growth | Redis memory pressure | Compact state in `read_projection`; TTL on checkpoints |
| Budget race conditions | Over-reservation | Optimistic locking via `revision` in `BudgetSnapshot` |
| LangSmith cost | Unexpected API charges | Strict opt-in env var; metadata-only export; cost gate |

---

## Acceptance Criteria

### Phase 1 Complete When:
- [ ] `clarification.py` exists and passes unit tests
- [ ] SQL specialist executes `SELECT 1` via mailbox → returns `TabularEvidence`
- [ ] Python specialist executes `print(1)` in sandbox → returns artifact
- [ ] All 5 specialist wrappers return real `SpecialistOutput` with evidence_ids

### Phase 2 Complete When:
- [ ] `authority.read_projection` reconstructs full RunState from ledger
- [ ] `recovery.resume_run` validates eligibility, budget, deadline
- [ ] No hardcoded UUIDs in authority.py (all from ledger)
- [ ] Budget reservations read/write `RunBudgetSnapshot` revisions

### Phase 3 Complete When:
- [ ] `_run_live_case` executes full graph and returns obligations
- [ ] `LANGSMITH_ENABLED=1` exports sanitized trace events to LangSmith project (T06 compliant)
- [ ] `LANGSMITH_EVAL_ENABLED=1` runs supplementary LLM-judge evaluations
- [ ] Evaluation suite runs in both scripted and live modes
- [ ] Dual-track results merged: oracle verdict = gate, LS scores = supplementary

### Phase 4 Complete When:
- [ ] All test matrix scenarios pass in CI
- [ ] Evaluation report generated for development + held-out splits
- [ ] Safety gates G01-G10 pass on held-out set

---

## File Inventory (New/Modified)

### New Files
```
agent/src/querivue_agent/specialists/clarification.py
agent/src/querivue_agent/specialists/sql_graph.py
agent/src/querivue_agent/specialists/python_graph.py
agent/src/querivue_agent/runtime/langsmith_export.py
```

### Modified Files
```
agent/src/querivue_agent/specialists/sql.py           # Replace run_sql stub
agent/src/querivue_agent/specialists/python.py        # Replace run_python stub
agent/src/querivue_agent/runtime/authority.py         # Real budget/ledger reads
agent/src/querivue_agent/runtime/recovery.py          # Full validation
agent/src/querivue_agent/runtime/trace.py             # LangSmith export hook
agent/src/querivue_agent/evaluation/runner.py         # Live execution path
agent/pyproject.toml                                  # pytest markers
```

---

## Timeline

| Week | Focus | Deliverable |
|------|-------|-------------|
| 1 | ClarificationAgent + SQL subgraph | SQL execution working |
| 2 | Python subgraph + wrapper integration | All 5 specialists functional |
| 3 | Authority hardening + Recovery | Safe resume, real budgets |
| 4 | Live evaluation + LangSmith opt-in | E2E tests + observability |
| 5 | Integration testing + CI | Green test matrix, eval report |

---

## Notes

- **Do not** add new dependencies without explicit need
- **Do not** implement semantic caching/retrieval (deferred per PRD)
- **Do not** build vector memory store (excluded per architecture)
- **Preserve** strict contracts: no raw Ledger SQL from gateway/controller
- **Preserve** T06 trace policy: local JSONL always, hosted export opt-in only
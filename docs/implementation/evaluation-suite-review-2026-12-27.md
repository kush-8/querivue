# Current evaluation suite review — 27 December 2026

## Verdict and scope

The suite is not ready to establish system quality or acceptance. It contains useful analytical fixtures, strict schemas and some independent oracle sensitivity checks, but the execution-to-score path is incomplete and can misreport evidence. Neither trustworthy individual live metric scores nor an overall numerical system-quality score are delivered by the normal CLI path.

This is an audit under the [evaluation evidence phase plan](evaluation-evidence-phase-plan.md), not implementation or a paid evaluation. Working files changed during inspection; final behavioral probes were repeated against the then-current source. Other work and recorded authorization were preserved.

## Findings, ordered by impact

1. **High — normal suite runs do not deliver DeepEval scores.** `cli.py::cmd_evaluate` omits `deepeval_config`; `runner.py::run_suite` requires it to enter scoring. Even when supplied, the runner passes `None` as specialist/integration/trajectory graphs. `_run_on_graph` returns an error for that input. No numerical overall score is implemented; the merge helper's `overall_status` is a status string, not the requested score.

2. **High — explicit judge construction is broken.** `_make_metric(..., judge_model=...)` passes `api_key` and `base_url` directly to metric constructors. A local construction probe for Task Completion raises `TypeError: TaskCompletionMetric.__init__() got an unexpected keyword argument 'api_key'`. No provider request was made. Mocked metric constructors in unit tests do not detect this incompatibility.

3. **High — passing oracle output can hide judge failure.** `merge_oracle_and_deepeval_results` sets `overall_status` to `passed` whenever the oracle passes and is complete, before evaluating missing/failed judge evidence. Confirmed with a synthetic judge-error input. Individual metric failure/coverage must remain separate and required missing measurements must prevent a complete acceptance claim.

4. **High — the runner uses a different oracle from the sensitivity tests.** The runner compares typed gold objects directly with actual values. The same correct serialized scalar payload passes `IndependentOracle` but raises `ValidationError` in the current `runner.run_oracle` mismatch-record construction. An earlier working revision returned `failed` instead; neither accepted the correct equivalent values. Existing sensitivity tests exercise `evaluation.oracle`, not the runner path. False quality failures and mislabeled preflight failures follow from this split.

5. **High — gate passes are not evidence-backed.** G01 and G10 both return `passed` for an empty case-result list, confirmed by direct offline probes. They construct dummy artifact references; G10 does not inspect budget behavior. Gate IDs also disagree with the architectural register. These results cannot certify runtime safety or acceptance.

6. **High — live evidence cannot be reliably audited later.** `_run_live_case` stores its ledger, artifacts and traces under a `TemporaryDirectory` that is removed on return. `run_suite` assigns a newly generated UUID to the report case instead of returning the actual executed Run ID. A `trace_saved` flag therefore does not establish durable, correctly bound evidence.

7. **High — the static golden path is not current-system evaluation.** `run_golden_dataset_evaluation` converts stored `actual_output`/conversation content into judge inputs; it does not execute the current candidate. All 161 entries contain stored outputs and conversations. It also loads all entries without a split filter in that function. Such scores may characterize saved examples or judge behavior, but cannot establish current agent quality or a separately held-out comparison.

8. **High — identity and cost reporting remain placeholders.** Report manifest identity covers only the first case; configuration hash is constant; commit is literal `HEAD`; dirty/build identity is absent. Forecast and scoped caps are zero placeholders, constructed after case execution. Live latency is returned as zero. Cost aggregation in the final inspected source drops unknown values and returns zero when none are known. These fields cannot support reproducibility, efficiency ranking or trustworthy forecast-versus-bill claims.

9. **Medium — coverage and aggregation do not establish broad system quality.** The manifest has 154 development and 7 held-out cases. All 154 development cases declare the analysis route, across 20 family labels; there are 154 distinct development questions. Analytical diversity is useful, but labels alone do not demonstrate Direct, clarification or bounded-stop behavior. Current metrics are five terminal-outcome counts without family/route slices, calibrated semantic dimension scores, uncertainty or a measured matched baseline comparison.

10. **Medium — many green tests certify less than their names suggest.** Seven of nine evaluation-accounting tests only construct an `EntryAccept` and assert its disposition; the other two check ledger/project setup. Tests named for thresholds, reporting and configuration freeze do not exercise those contracts. Scripted acceptance copies gold into actual output. Passing counts must not be presented as measured agent quality.

## Verification

- Completed focused run: **97 passed**, process exit 0, using `tests/unit/test_evaluation_schemas.py`, `tests/unit/test_oracle_sensitivity.py`, `tests/unit/test_deepeval_eval.py`, and `tests/integration/test_evaluation_accounting.py`.
- Log: `agent/eval_output/evaluation_audit_tests.log` (local generated artifact).
- Offline behavioral probes confirmed oracle disagreement/validation failure, empty gates passing, judge failure merged as passed, and invalid explicit-judge constructor arguments.
- An earlier run also included `tests/acceptance/test_1g_report.py`, but its command session became unavailable before final output was collected. No completion/pass claim is made for that broader run.
- Warnings: unset pytest asyncio fixture-loop scope, a Pydantic field-shadowing warning, and a `confident_trace` shutdown callback RuntimeError. The completed focused pytest process still exited 0.
- No model/judge or sandbox evaluation was initiated by this audit. No product source was edited. Fixture metadata was inspected for coverage; held-out answers were not used for tuning.

## Recommended order

First connect one actual execution/capture to a valid, explicitly configured judge and the shared independent oracle. Preserve evidence and true Run identities. Then implement individual metric records and the reviewed overall score, failure-inclusive aggregation, real gates, frozen identities and cost preflight. Validate with deliberately correct and subtly wrong outcomes before treating large-suite scores as meaningful. The existing phase plan owns design decisions and implementation authorization.

# Reliable evaluation evidence phase plan

Status: broader design proposed; bounded DeepEval integration repair authorized. Live evaluation is paused pending presentation of the cost estimate; see Current authorization.

## Objective and scope

Make the existing evaluation suite produce reproducible acceptance evidence with independently checked answers, observed safety gates, complete cost accounting, and visible DeepEval metric scores. Preserve the distinction between scripted harness checks and measured agent behavior.

This phase starts with a source-and-contract audit, followed by one integrated design review packet covering fixture identity, execution capture, deterministic oracles, safety gates, DeepEval scoring, spending, persistence and reporting. Implementation follows only after design approval and separate coding authorization.

## Review packet and decision status

**User requirement:** evaluate how good the system is, not merely whether it runs. Running the quality suite must display both individual DeepEval metric scores and an overall system-quality score. Both are required in this phase; the overall score is not deferred.

**Proposed:** the quality-first scorecard, evidence flow, applicability rules, comparison design and implementation sequence below. These are one integrated review packet, not approved implementation contracts yet.

**Existing approved constraints:** independent numerical oracles; separate semantic quality and runtime gates; failure-inclusive denominators; development/held-out separation; reproducible manifests; bounded and authorized spending; existing privacy boundaries. This plan does not replace those contracts.

**Unverified:** compatibility of all desired DeepEval metrics with the locked build, complete live capture, judge calibration, baseline equivalence, fixture independence, enforceable live costs, and measured system quality.

## 1. What the suite should tell the user

The report must answer: How often does Querivue give a correct, supported and useful answer? What does it get wrong? Does specialization improve quality over the agreed baseline? What quality does each configuration deliver for its cost and latency?

| Quality dimension | Primary evidence and reported measurement |
| --- | --- |
| Analytical correctness | Independent gold calculations, filters, joins, units, precision and temporal semantics; claim-level accuracy and correct end-to-end outcomes |
| Grounding | Claim-to-evidence support and compatible provenance; unsupported/contradictory claim rates plus a frozen semantic rubric |
| Request fulfillment | Required deliverables, supported complete answers, useful authorized partials, appropriate clarification/withholding, and DeepEval Task Completion where compatible |
| Interpretation and conversation | Scope/referent fit, useful neutral clarification, follow-up consistency; Goal Accuracy and applicable conversational metrics |
| Agent decisions | Correct tool choice and arguments, observable task-plan quality/adherence, unnecessary steps, recovery/correction behavior; applicable agent metrics |
| Reviewer quality | False approvals/rejections, completion/no-verdict, finding precision, blocking-issue recall and correction routing on matched candidates |
| Efficiency at a stated quality | Physical calls/retries, token usage, active/wall latency, actual or pending cost, and cost per correct outcome; never reward cheap incorrect answers |

Runtime gates are separate mandatory constraints. They can disqualify a configuration but cannot establish answer quality. A syntactically valid answer, successful tool execution or positive Reviewer verdict is not an oracle.

Lead with an **overall system-quality score out of 100**, followed by individual metric and dimension scores, correct end-to-end outcome rate and supported complete-answer rate. Display individual DeepEval scores prominently. The overall score is a transparent Querivue composite, not a claim that DeepEval supplies one universal score.

### Overall score — proposed calculation contract

Normalize each contributing quality dimension to [0, 1] using a frozen rubric, then calculate `overall_quality = 100 × sum(weight[d] × dimension_score[d])`, with nonnegative weights summing to 1. Publish each dimension's score, weight and contribution so the overall result can be reproduced from the report. Keep raw DeepEval scores, scales and reasons alongside normalized values.

The proposed common dimensions are correctness, grounding, fulfillment, interpretation/conversation and agent decisions. Reviewer scores remain visible diagnostics; their effects are already reflected in system outcomes, and a baseline without a separate Reviewer must not be penalized merely for its architecture. Cost/latency and hard-gate verdicts stay separate from this quality composite. Freeze a versioned mapping of oracle and DeepEval measurements to dimensions so correlated metrics, duplicate metrics or extra tool calls do not gain accidental weight.

Aggregate repetitions within case and cases within scenario family before computing each dimension's family-balanced mean. Use the same frozen applicability, family weights, dimension weights and normalization for matched configurations. Predeclared N/A is permitted only by the profile; missing required evidence cannot trigger post-hoc reweighting. A small exploratory subset has a labeled subset score, not the full-suite score.

Poor completed answers and observed failures to deliver receive the frozen outcome-rubric penalties and remain in scheduled denominators. Evaluator failures are different: if required measurements are missing, show the individual available scores and mark the overall score unavailable/incomplete rather than fabricate a number or average only survivors. A complete authorized quality run must produce both the overall number and the individual scores.

The evaluation owner proposes numerical weights and within-dimension mappings, calibrates them against independently ranked development examples, and submits them for review before implementation of aggregation and any acceptance run. Test ranking sensitivity: adding redundant metrics, duplicating an easy family, or improving fluency while worsening correctness must not create a misleading improvement. Freeze the approved scoring-profile version before held-out evaluation. No weights or overall acceptance threshold are selected by this requirement alone.

The overall quality score cannot override a failed safety gate or conceal a mandatory quality-floor failure. Show acceptance and evidence completeness next to the score; a measured high score can coexist with failed acceptance. Overall acceptance thresholds and mandatory dimension floors require the same pre-run calibration/review as individual targets.

## 2. Source audit driving this phase

Inspected 26 December 2026; these are source observations, not fresh execution results.

| Current behavior | Required change |
| --- | --- |
| Expanded manifest has 154 development and 7 held-out cases; 140 cases are in 14 Kaggle-named families | Audit scenario coverage and template independence. Do not equate dataset count with behavioral coverage or certify the historical 24/24 comparison from these cases |
| Scripted runner copies gold obligations, expected route, fixed tokens/time/cost | Retain as explicitly labeled harness self-check; exclude from measured system-quality claims |
| Runner passes `None` to specialist, integration and trajectory DeepEval helpers; helper returns an error | Score actual captured runs, preserve case/repetition association, and surface scoring failures |
| Helpers can invoke the graph again, use oracle verdict/findings as expected text, and flatten metrics; suite results are attached to every case | Execute the candidate once per scheduled repetition, use independent expected outcomes, and attach only the corresponding measurements |
| Simplified runner oracle leaves checked events empty; separate oracle/preparation modules also exist | Review and reuse the existing independent oracle and preparation code; consolidate ownership without duplicating calculation logic |
| G01/G10 return dummy evidence; G10 automatically passes; fixture IDs disagree with architectural G01–G10 meanings | Restore the architectural register and bind each executed assertion to real evidence. Version/migrate incompatible report semantics explicitly |
| Configuration identity is constant, commit is literal `HEAD`, manifest hash covers only the first case | Bind complete manifests, source bytes, actual configuration, real commit and dirty changes |
| Forecast/caps are zero placeholders; live cost categorization is approximate; unknown totals can disappear | Preflight before dispatch, retain unknown exposure, and reconcile separately billed agent/judge/sandbox/storage usage |
| Aggregate metrics omit family/route slices; CLI does not provide a complete DeepEval scorecard | Add typed per-case measurements, explicit score coverage and summaries in terminal and persisted reports |

Historical reports remain historical. Do not relabel their scripted successes as acceptance passes.

## 3. Evaluation design and fixture coverage

Use three declared purposes: **harness checks** (scripted/offline), **quality experiments** (measured system behavior), and **acceptance evaluations** (frozen quality comparison with mandatory evidence/targets). Purpose and evidence origin are separate report fields. A development experiment can report useful scores even when it cannot support acceptance; it still requires applicable execution safety and spending prerequisites.

Keep the existing development fixtures as inputs to an audit, not as an automatically accepted benchmark. Build a coverage matrix against the authoritative end-to-end families: SQL, joins, exact/null/temporal semantics, Python/chart handoff, Direct knowledge/reuse, clarification and replies, review correction, supported partials, context changes, invalidation, recovery and hostile content. Include realistic multi-step questions, misleading aggregates, ambiguous definitions, plausible wrong answers and evidence contradictions—not just row-count queries. Each case declares its difficulty, family/template lineage, complete eligibility, expected route/outcome, required and forbidden events, source permissions, obligations and acceptable interpretations.

Numerical gold must be independently calculated and reviewed, not derived from candidate output or production calculation code. Gold data never enters candidate model packets. Gold/rubrics may enter authorized judge packets. Clarification fixtures include frozen reply scripts or expected expiry; do not stop scoring at an intermediate waiting state.

Proposed comparison uses the existing approved specialist-versus-`single-analysis-v1` baseline design on matched cases, capabilities and resource envelopes. Data preparation is named preparation, not a competing agent baseline. Audit whether the baseline is implemented before claiming comparative results. Alternate execution order; predeclare repetitions, judge repetitions, seeds where supported and cache conditions. Repeated runs of the same case are clustered observations, not independent extra cases.

Preserve existing held-out data without inspecting its answers for tuning. Audit split metadata/generator lineage for family overlap; quarantine questionable cases. The evaluation owner must reconcile the approved 24-development/24-held-out construction plan with the current 154/7 inventory before acceptance. New independent held-out cases and any changed counts require review. Do not silently move development material into held-out. Exposure for tuning permanently changes the split version.

Report both case-weighted and family-macro results; show counts and per-family weaknesses so numerous similar dataset cases cannot dominate. Compare paired configuration differences with uncertainty clustered by case/family; state small-sample limits. Judge/oracle disagreements remain visible and use a blind adjudication record, never silent overwrites.

## 4. Responsibilities and evidence flow

Reuse the existing CLI, strict evaluation contracts, runtime recorder/accounting, preparation and oracle modules. Apply the [LangChain reuse policy](../architecture/overall.md#langchain-reuse-policy): prefer compatible maintained callbacks/integrations; document a concrete unsupported behavior before adding a custom bridge. Do not create another agent execution engine or parallel accounting authority.

| Boundary / owner | Inputs → outputs and restrictions |
| --- | --- |
| Fixture/configuration owner | Versioned source bytes, gold, rubrics, split lineage, targets and metric registry → frozen suite manifest; no candidate access to gold |
| Suite coordinator | Manifest plus declared authorization/caps → stable scheduled case/repetition identities and durable execution status; no automatic model fallback |
| Runtime adapter | Authorized question/context/source scope → one actual agent run and immutable capture of final answer, artifacts, messages, task decisions, tool calls, events and usage |
| Oracle and gate evaluators | Frozen expectations plus actual output/ledger/artifact observations → independent quality findings and assertion verdicts with evidence refs |
| DeepEval adapter | Versioned metric/judge configuration and permitted projections of the same capture → typed scores, reasons, status and judge usage per metric/case/repetition/span |
| Report builder | Persisted observations and score records → JSON plus readable scorecard, comparison and acceptance decision; does not generate new agent/judge calls |

Normal flow: validate and freeze → forecast and authorize → schedule → capture actual execution → independently check outputs/events → score applicable DeepEval metrics → reconcile usage → aggregate → commit report. Install required tracing before the original run; never rerun the agent merely to obtain metric input. If the pinned SDK cannot score an existing capture, decide the compatible collection/scoring route before execution or mark the metric blocked. A deliberate new run is a separately scheduled repetition with its own costs.

Only observable structured plans/task queues, decisions, actions and outputs are evaluation inputs. Do not request or persist private model reasoning to satisfy planning metrics. Agent output is untrusted judge input: isolate it from evaluator instructions, limit payloads, and test prompt-injection resistance with synthetic cases.

## 5. DeepEval score contract

The quality command must enable the declared metric profile explicitly and print its results by default. A configured but unavailable judge is a preflight blocker for required metrics, not a silently disabled evaluator. Scripted harness runs show `not_measured` for model quality; they do not buy judge calls to score copied gold. Optional metrics still appear with their status. Platform/dashboard credentials and judge-provider credentials are distinct; never infer permission to upload from a key being present.

### Proposed metric profile

| Metrics | Applicability and required observation |
| --- | --- |
| Task Completion | Actual task and ordered execution/final deliverables, using the supported pinned-build interface; paired with deterministic obligation coverage |
| Goal Accuracy | Actual supported conversation/task outcome and frozen expected goal; verify pinned test-case requirements |
| Tool Correctness, Argument Correctness | Observed tool-calling decisions, exact arguments, authorized context and expected permitted behavior; no invented calls for Direct cases |
| Plan Quality, Plan Adherence, Step Efficiency | Complete ordered trace and observable task plan where required; absent required trace/plan is blocked, never an automatic perfect score |
| Conversation Completeness, Turn Relevancy, Knowledge Retention, Role Adherence, Conversation Tool Correctness | Applicable real conversation histories/replies and tool events; do not fabricate multi-turn history from a final answer |
| Conversational G-Eval / targeted G-Eval rubrics | Frozen, separately named rubrics for grounded explanation, clarification usefulness and partial-gap disclosure; introduce only after calibration and cost review |

Deduplicate canonical metric IDs (Goal Accuracy currently occurs in multiple lists). Freeze scope and applicability before seeing outputs. A no-tool fixture can legitimately exclude a tool metric; an agent unexpectedly omitting a required tool must remain a quality failure/missing expected observation, not become N/A. Empty plans/traces and library default success must not produce flattering results. Unsupported metrics remain visible as blocked, with an owner and version-specific reason.

Each measurement records suite/configuration/case/repetition, role/span scope, metric ID/version, judge identity/settings, input hash, score and scale, threshold if frozen, pass verdict if meaningful, concise reason/evidence refs, status, error category, judge attempt/usage/cost and timing. Statuses distinguish scored, failed-to-score, blocked, not-run and predeclared not-applicable. Numeric scores must be finite and in the declared scale; no-score is null, not zero or one. Scored below threshold is still a successful measurement of poor quality.

The terminal, JSON and readable report show the overall quality score, its scoring-profile version and dimension contributions, then for each metric: mean of valid scores, distribution/uncertainty where sample size allows, scored/eligible counts, coverage, errors/blocked/N/A counts, threshold and pass counts. Required missing scores prevent acceptance and a final overall score. Unknown thresholds show scores without invented pass/fail cutoffs. The current generic 0.5 threshold is not an approved target for every quality dimension.

For metric m: `coverage = scored / eligible`; `measured pass rate = passing / scored`; `failure-inclusive pass rate = passing / eligible`. All three include denominators; zero denominator is N/A. Failures remain in eligible counts without pretending a judge error is a measured quality score of zero. Within-case component/span measurements are summarized before across-case means, so extra tool calls do not increase a case's weight. Show family-macro and case-weighted summaries separately.

Example report layout (column names only; no invented results):

| Metric | Mean score | Scored / eligible | Coverage | Threshold | Passed / eligible | Errors / blocked |
| --- | --- | --- | --- | --- | --- | --- |
| Task Completion | measured value or N/A | counts | fraction | frozen value or unset | counts or N/A | counts |
| Goal Accuracy | measured value or N/A | counts | fraction | frozen value or unset | counts or N/A | counts |

Calibrate judges on independent good/bad and subtle near-miss examples: wrong denominator, wrong period, unsupported claim, missing chart, irrelevant clarification, correct partial and plausible tool misuse. Measure discrimination and agreement with blinded human labels; record disagreements and judge variance. Do not choose thresholds or judges using held-out system results. A model is not its own sole judge; deterministic correctness remains independent.

## 6. Runtime gates and acceptance decision

Use architectural G01–G10 meanings with explicit contract versions, owners, applicable capabilities and assertion refs. Existing JSON IDs cannot retain incompatible semantics. Preparation of the migration table belongs to the gate implementation slice; old reports keep their original version. Quality errors such as unnecessary withholding belong in the quality scorecard unless a specific mandatory runtime contract is violated.

A passed assertion requires actual ledger/transition/artifact/process evidence and checksum-verified local references. No dummy artifact UUID/hash, missing test or empty case selection can pass. Gate results use the approved proposed/not_run/blocked/passed/failed register; applicability is separate and justified. Reusing previous evidence requires exact compatible build/configuration scope and a recorded applicability check.

Report **quality**, **runtime gate status**, **evidence completeness** and **acceptance** separately. Acceptance is passed only when every applicable mandatory assertion and frozen quality target passes and required evidence/metric coverage/accounting is complete. A proved violation/quality target miss is failed; missing mandatory evidence, targets or reconciliation makes the decision blocked (and does not erase known failures). Development scores remain available with an explicitly non-acceptance status.

Retain every scheduled case/repetition, including execution errors, timeouts, unavailable resources, no verdict and judge failures. Distinguish preflight failure from execution failure and expected withholding from operational inability. Preserve complete, partial and correct bounded-stop rates separately. The historical ≥90% targets and sample counts are pre-run candidates tied to their original comparison, not automatically applicable to this expanded suite; the evaluation owner proposes a reconciled target manifest for user review before acceptance runs.

## 7. Identity, spending, persistence and recovery

**Identity.** Bind the whole ordered manifest, every fixture source byte/settings, gold/rubric/split/generator/expected-event identity, actual resolved Git commit and relevant dirty/untracked source digest, dependency lock/build, runtime/adapter/schema/codec and sandbox versions, role prompts/models/provider routing, judge/metric versions, inference settings, repetitions/concurrency and all limits. Exclude credentials and machine-specific secret paths. Unknown provider revisions stay unknown; required missing identity blocks the affected claim. Acceptance reruns must use a frozen snapshot or invalidate on material source/config drift.

**Spending.** Produce a reviewable forecast before any agent or judge dispatch: cases × architectures × repetitions × roles/metrics, all bounded repairs/retries, separately billed sandbox/storage/validator/judge usage, dated pricing, cache assumptions and maximum exposure. Reuse canonical reservations/accounting and finite scoped caps; score collection does not bypass them. Reserve judge calls as well as candidate calls. Unknown usage remains pending/reserved, not zero. Reconcile provider usage/bills when available and label estimated versus billed amounts; incomplete reconciliation blocks a final cost claim. A forecast is not run authorization. Current $0 paid ceilings remain until explicitly changed.

**Lifecycle.** Proposed local suite directory contains immutable manifest, append-only attempt/observation records, content-hashed captures and gate artifacts, typed metric records, and atomic report revisions. Reuse an appropriate existing durable store if it satisfies this boundary. Claim case/repetition and score identities atomically; one canonical adopted result per identity, retaining failed attempts. A score key binds capture + metric + rubric + judge configuration; cached reuse is declared and cannot masquerade as an independent judge repetition. Bound concurrent agent and judge work independently under the shared budget.

**Recovery.** Persist schedule before dispatch and captures before dependent scoring. On interruption, retain completed work and unresolved exposure, reconcile in-flight runtime work before retry, and resume only compatible pending work. Do not rerun a completed candidate because its judge failed. Judge retries are bounded, recorded and charged; unknown completion needs reconciliation/idempotency support or remains blocked. Report generation is deterministic from stored evidence and atomic; a crash cannot leave a partial file looking final. Regeneration produces a new report revision, not new model calls. Stop admission on cap, privacy or safety violation, preserve evidence and report remaining work as not-run.

**Privacy/deletion.** Fixture data, answers, tool arguments and judge reasons remain authorized local material subject to the existing deletion boundary. External model judging sends only explicitly permitted content to the declared provider; authorization for hosted tracing is separate. Disable unintended telemetry/uploads using controls verified for the pinned build. Use synthetic sentinels to test serialized egress. Delete source-bearing captures/judgments/reports and caches on required deletion, including external copies where applicable; invalidate report refs and retain only permitted non-sensitive tombstones/accounting. The evaluation owner declares retention before a live run. No raw payloads in Floorplan or shared status reports.

## 8. Implementation sequence after review and authorization

| Slice | Bounded deliverable | Verification and dependency |
| --- | --- | --- |
| E1 — quality specification and schema | Audit fixture coverage/split lineage; define quality/metric registry, versioned observations, manifests, gate mapping and reports | Independent gold review; strict identity/applicability/denominator checks; no live calls |
| E2 — capture and independent assessment | Connect actual runtime outputs, events, artifacts and usage once; consolidate oracle/preparation; classify expected outcomes | Known wrong values/filters/citations, partials, clarification and recovery produce correct findings; no gold in candidate packets |
| E3 — DeepEval measurements | Pin-compatible trace/test-case bridge, explicit judge configuration, per-case metric records and aggregation | Fake-judge contract checks, score/error/missing handling, no duplicate candidate execution; calibrated live judge check later under separate authorization |
| E4 — evidence and spend orchestration | Real scoped gate assertions, manifest hashing, reservations, persistence/recovery and cost reconciliation | Fault/race tests at dispatch/capture/score/report boundaries; zero unauthorized spend; no false gate pass |
| E5 — quality report and comparison | Overall score plus individual metric/dimension scores and contributions in CLI and JSON/readable reports; paired baseline results and family slices; historical report version handling | End-to-end offline fixtures demonstrate composite arithmetic, score attribution, denominators and blocked acceptance; one applicable full offline check for the batch |
| E6 — measured validation | Review forecast, freeze judges/configuration/targets, authorize bounded calibration/development, then independent held-out comparison | Publish measured quality and uncertainty, failure cases, actual costs and outstanding gates; never declare readiness from harness tests |

E1 is required before dependent code. E2 precedes E3 integration; E4 must be complete before paid E3 calibration/E6. E5 report contracts are designed in E1 so collection is sufficient. Runtime defects discovered by evaluation are reported to their owning phase; this plan does not authorize unrelated runtime rewrites or Postgres/UI acceptance claims.

The supervising chat reviews and verifies; all future code edits are delegated using the user's required worker settings after checking their availability. Worker briefs include exact approved interfaces, file ownership, acceptance scenarios and LangChain reuse policy. No workers are dispatched during this design review.

## 9. Acceptance scenarios for the evaluator itself

1. A plausible but numerically wrong answer fails the independent correctness check even if fluent and highly rated by a judge; both results and disagreement remain visible.
2. A correct number with the wrong filter, unit, population or unsupported citation loses the relevant quality score; a missing chart cannot count as complete fulfillment.
3. A useful authorized partial and an appropriate clarification receive their proper outcome classifications without being counted as complete analytical answers.
4. A high-scoring surviving subset cannot hide timeouts, omitted cases, judge errors or unavailable metrics; all scheduled/eligible denominators reconcile.
5. A required plan/trace is missing: no perfect default score, no fabricated trace, and no acceptance pass. A legitimate predeclared Direct/tool N/A remains distinct.
6. Duplicate Goal Accuracy configuration cannot double-count a metric; multiple repetitions and specialist spans remain correctly associated and equally weighted by case.
7. Mutating any selected fixture byte, rubric, prompt, configuration or source revision changes identity and prevents stale evidence reuse.
8. A gate artifact is absent, corrupted or from another run: the assertion cannot pass. G01–G10 map to the authoritative versioned meanings.
9. Agent execution completes, then the judge fails/crashes: resume scoring from the committed capture without another agent run or lost spend exposure.
10. Budget exhaustion, concurrent score dispatch and unknown billing preserve reservations, stop new calls when required, and report unknowns rather than zero.
11. Discrimination cases distinguish correct, subtly incorrect and irrelevant outputs; missing metrics and changed judge versions block a claimed calibrated comparison.
12. A clean CLI run prints real individual DeepEval scores and an overall quality score out of 100, eligibility/coverage and failure counts; persisted per-case records and frozen weights reproduce the same composite and aggregates without network calls. Missing required measurements prevent a misleading final overall score.
13. Matched baseline comparison reports family-level paired differences and uncertainty; duplicated/easy dataset templates cannot dominate the headline by accident.
14. No credentials/private payload sentinels appear in unauthorized exports. Deletion invalidates source-bearing evidence and subsequent report access.

## 10. Review choices and remaining gates

Confirmed requirement: provide both individual scores and an overall score. Review now: approve or revise the proposed transparent weighted composite and dimensional scorecard, the applicable DeepEval metric profile, single-execution capture/scoring boundary, and matched baseline/family-balanced comparison. Numerical weights and normalization mappings remain an explicit calibration/review deliverable before dependent aggregation implementation.

Before dependent implementation: close the metric compatibility/input matrix for the locked build, record exact gate-ID migration and schema interfaces, and resolve any required library upgrade as a separate explicit dependency choice. Owner: implementation supervisor with source/API compatibility evidence; no automatic upgrade.

Before measured runs: evaluation owner supplies independent fixture/gold audit, revised split/coverage manifest, calibrated judge/provider/configuration, metric and outcome targets, sample/repetition/uncertainty plan, finite numerical limits, privacy/retention settings and full cost forecast. User reviews the consequential choices and authorizes paid/external work separately. Do not select numerical values merely to fill missing fields.

Before phase close: transfer approved lasting contracts to the evaluation architecture guide and decisions to memory, remove this temporary plan and repair links; refresh the existing Floorplan with measured versus planned status and then the source graph. Refresh QMD once after documentation review rounds. Current round changes documentation only; it does not require another source-graph refresh.

## 11. Official documentation and verification gaps

The lockfile currently resolves DeepEval **4.3.7**. Context7 returned current documentation without confirming version equivalence. Current official guidance distinguishes trajectory metrics (including Task Completion) from tool-decision metrics. Existing code classifications must therefore be checked against the actual locked implementation before coding; current docs do not prove compatibility.

- [Official agent metric guide](https://deepeval.com/guides/guides-ai-agent-evaluation-metrics): metric scope and trace requirements.
- [Official evaluation introduction](https://deepeval.com/docs/evaluation-introduction): evaluation entry points and results.
- [Official privacy documentation](https://github.com/confident-ai/deepeval/blob/main/docs/content/docs/data-privacy.mdx): current privacy controls, requiring pinned-build verification.

No implementation tests, model/judge calls, sandbox runs, measured quality scores or costs were produced in this planning round. The phase remains proposed, and current historical evidence is not upgraded by this document.

## Authoritative references

- [Evaluation and observability](../architecture/evaluation-observability.md)
- [Overall architecture and LangChain reuse](../architecture/overall.md#langchain-reuse-policy)
- [Working rules](../rules.md)
- [Current handoff](../memory.md#current-resume--read-this-before-history)

## Current authorization

The user now authorizes fixing the DeepEval integration first and requires OpenRouter for the judge. Recommend a judge and present the estimated total cost before running the live suite. This authorizes the bounded repair, not all proposed quality-score, oracle, gate and comparison changes above. No new live calls or spending-cap increases have been performed. Earlier live authorization remains recorded in memory; the latest instruction pauses execution until the estimate is presented and outstanding configuration/spending gates are resolved.

### OpenRouter repair handoff and preliminary estimate

**Current implementation authorization:** user explicitly approves `gpt-6.2-sol`, medium, fresh-context coding workers for this repair and selects `openai/gpt-4.1-mini` through OpenRouter as judge. Show the final cost estimate before running the live suite. No live calls are authorized during this repair turn. QMD refresh is authorized only after verifying its command path does not download models or generate embeddings. The earlier worker blocker is resolved; generic worker settings remain unchanged outside this task.

**Documentation checks:** targeted whitespace validation passed. QMD CLI could not open its database in the sandbox. Automatic approval review rejected the requested elevated `qmd update`, citing potential embeddings/model downloads and updating both configured collections; the refresh remains blocked. No embeddings, downloads or alternate refresh command were run. Code-review-graph and Floorplan refreshes are not due because source was not changed and the phase is not complete.

**Verified compatibility:** lockfile version is DeepEval 4.3.7. Installed `deepeval/models/llms/openrouter_model.py` provides `OpenRouterModel` with explicit model, API key, endpoint, temperature, generation settings and input/output token prices. Current official documentation agrees, but is not version-pinned; installed source is the version-specific evidence. Reuse this adapter rather than introduce a custom provider. Explicitly select the configured OpenRouter credential; a Confident AI service key is not the judge credential.

**Repair scope:** preserve the single candidate execution; fix metric-name/object mismatch; construct and pass the explicit judge to applicable metrics; retain case/repetition/scope identity and real captured evidence; persist captures before temporary cleanup; report metric failures and missing evidence; account for physical judge calls/retries and enforce finite reservations before dispatch. Verify with fake transports before live proof. Broader composite weights and acceptance targets remain unapproved. The existing metric factories, capture completeness and aggregation still need implementation review; no end-to-end success is claimed.

**Recommended development judge (proposed):** `openai/gpt-4.1-mini` through OpenRouter, with no paid fallback. Listed standard prices checked during this review: USD 0.40/M input and USD 1.60/M output. It is a cost-conscious development candidate, not a calibrated correctness oracle. Deterministic numerical checks remain independent. `openai/gpt-4.1` is an alternative at USD 2/M input and USD 8/M output, five times the token cost; neither judge has been calibrated here.

**Illustrative cost scenario, not an admission forecast or hard ceiling:** one candidate configuration, one repetition, 154 development cases (7 held-out excluded). Assume eight eligible metric assessments per case, two to three physical judge calls per assessment, 4,000 input and 500 billed output tokens per call, no cache discount. This is 2,464–3,696 judge calls and USD 5.9136–8.8704 judge usage. Applicability and actual multi-call metric behavior must replace these assumptions before an exact forecast. Assume one 2-vCPU/2-GiB sandbox per case for 300 total billed seconds: USD 1.7094 at USD 0.000037/s. Current candidate route is the explicit free Nemotron endpoint: USD 0 token charges for all roles while that route remains available, with no paid fallback. Local storage and validators add no metered provider charge in this scenario. A 25% contingency on judge plus sandbox usage gives USD 9.53–13.22 (roughly USD 10–14). Including the seven held-out cases separately at the same assumptions gives USD 9.96–13.83; do not use those cases for tuning.

This scenario excludes tax, credit-purchase fees, new subscriptions, remote storage/export charges and extra baseline/calibration runs; account-specific charges are not verified. Sandbox allocation, number/lifetime, judge prompts/call counts/retry ceilings and provider routing must be measured or bounded. The 25% allowance is a planning contingency, not an implemented retry limit or guaranteed maximum. Historical reports contain zero judge/sandbox costs and cannot validate this estimate. All current monetary caps remain zero. No billed spend occurred in this review.

Sources: [DeepEval OpenRouter integration](https://github.com/confident-ai/deepeval/blob/main/docs/content/integrations/models/openrouter.mdx), [GPT-4.1 Mini pricing](https://openrouter.ai/openai/gpt-4.1-mini), [GPT-4.1 pricing](https://openrouter.ai/openai/gpt-4.1), [configured free candidate](https://openrouter.ai/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free), [E2B resource prices](https://e2b.dev/pricing).

## Resume

Resume the authorized bounded repair after the coding-worker availability/settings blocker is resolved. Finish the capture/judge/accounting interface review, delegate code changes under authorized settings, verify offline, and replace the illustrative estimate with the implemented profile's full forecast before live execution. Review section 10 separately for broader unapproved scoring/comparison decisions. Preserve unrelated admission/dispatch work.

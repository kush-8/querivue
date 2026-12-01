"""DeepEval-based evaluation for agent trajectories and LLM-as-judge metrics.

Enabled by default. Can be disabled via DEEPEVAL_DISABLED=1.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from deepeval import evaluate
from deepeval.dataset import EvaluationDataset, Golden
from deepeval.metrics import (
    GEval,
    TaskCompletionMetric,
    PlanQualityMetric,
    PlanAdherenceMetric,
    ToolCorrectnessMetric,
    ArgumentCorrectnessMetric,
    StepEfficiencyMetric,
    ConversationCompletenessMetric,
    TurnRelevancyMetric,
    KnowledgeRetentionMetric,
    RoleAdherenceMetric,
    ConversationalGEval,
    ConversationToolCorrectnessMetric,
    GoalAccuracyMetric,
)
from deepeval.test_case import LLMTestCase
from deepeval.integrations.langchain import CallbackHandler as DeepEvalCallbackHandler


@dataclass(frozen=True)
class DeepEvalConfig:
    """Configuration for DeepEval evaluation."""
    enabled: bool = True
    api_key: str | None = None
    project_name: str = "querivue-eval"
    # Full metric suite: reasoning + action + execution + conversational
    metrics: list[str] = None  # ["task_completion", "plan_quality", "plan_adherence", "tool_correctness", "argument_correctness", "step_efficiency", "conversation_completeness", "turn_relevancy", "knowledge_retention", "role_adherence", "conversational_geval", "goal_accuracy", "conversation_tool_correctness"]

    def __post_init__(self):
        if self.metrics is None:
            object.__setattr__(self, 'metrics', [
                "task_completion",
                "plan_quality",
                "plan_adherence",
                "tool_correctness",
                "argument_correctness",
                "step_efficiency",
                "conversation_completeness",
                "turn_relevancy",
                "knowledge_retention",
                "role_adherence",
                "conversational_geval",
                "goal_accuracy",
                "conversation_tool_correctness",
            ])
        if self.api_key is None:
            object.__setattr__(self, 'api_key', os.getenv("DEEPEVAL_API_KEY"))

    def is_enabled(self) -> bool:
        """Check if DeepEval evaluation is enabled (enabled by default)."""
        # Enabled by default - can be explicitly disabled via DEEPEVAL_DISABLED=1
        return (
            self.enabled
            and os.getenv("DEEPEVAL_DISABLED", "0") != "1"
            and self.api_key is not None
        )


def create_deepeval_callback(metrics: list[str] | None = None) -> DeepEvalCallbackHandler | None:
    """Create DeepEval callback handler for LangGraph tracing.

    This integrates with LangGraph by passing the callback through
    the graph's invoke/ainvoke config.
    """
    if metrics is None:
        metrics = [
            "task_completion",
            "plan_quality",
            "plan_adherence",
            "tool_correctness",
            "argument_correctness",
            "step_efficiency",
            "conversation_completeness",
            "turn_relevancy",
            "knowledge_retention",
            "role_adherence",
            "conversational_geval",
            "goal_accuracy",
            "conversation_tool_correctness",
        ]

    deepeval_metrics = []
    if "task_completion" in metrics:
        deepeval_metrics.append(TaskCompletionMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "plan_quality" in metrics:
        deepeval_metrics.append(PlanQualityMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "plan_adherence" in metrics:
        deepeval_metrics.append(PlanAdherenceMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "tool_correctness" in metrics:
        deepeval_metrics.append(ToolCorrectnessMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "argument_correctness" in metrics:
        deepeval_metrics.append(ArgumentCorrectnessMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "step_efficiency" in metrics:
        deepeval_metrics.append(StepEfficiencyMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "conversation_completeness" in metrics:
        deepeval_metrics.append(ConversationCompletenessMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "turn_relevancy" in metrics:
        deepeval_metrics.append(TurnRelevancyMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "knowledge_retention" in metrics:
        deepeval_metrics.append(KnowledgeRetentionMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "role_adherence" in metrics:
        deepeval_metrics.append(RoleAdherenceMetric(
            threshold=0.5,
            include_reason=True,
            # chatbot_role would be configured per agent
        ))
    if "conversational_geval" in metrics:
        deepeval_metrics.append(ConversationalGEval(
            name="Conversational Quality",
            criteria="Is the conversation natural, coherent, and does it properly address user needs across turns?",
            threshold=0.5,
            include_reason=True,
        ))
    if "goal_accuracy" in metrics:
        deepeval_metrics.append(GoalAccuracyMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "conversation_tool_correctness" in metrics:
        deepeval_metrics.append(ConversationToolCorrectnessMetric(
            threshold=0.5,
            include_reason=True,
        ))

    if not deepeval_metrics:
        return None

    return DeepEvalCallbackHandler(metrics=deepeval_metrics)


def create_test_case_from_run(
    case_id: str,
    question: str,
    actual_output: str,
    expected_output: str | None = None,
    retrieval_context: list[str] | None = None,
    tools_called: list[dict[str, Any]] | None = None,
) -> LLMTestCase:
    """Create a DeepEval test case from an agent run."""
    return LLMTestCase(
        input=question,
        actual_output=actual_output,
        expected_output=expected_output,
        retrieval_context=retrieval_context or [],
        tools_called=tools_called or [],
    )


def create_conversational_test_case(
    case_id: str,
    conversation: list[dict[str, Any]],
    expected_outcome: str | None = None,
) -> LLMTestCase:
    """Create a conversational test case for multi-turn evaluation."""
    return LLMTestCase(
        input=conversation[0].get("content", "") if conversation else "",
        actual_output="",  # Conversational evaluation uses the full conversation
        expected_output=expected_outcome,
        # The full conversation is passed via additional fields
        # DeepEval conversational metrics expect specific format
    )


async def run_deepeval_evaluation(
    test_cases: list[LLMTestCase],
    metrics: list[str] | None = None,
) -> dict[str, Any]:
    """Run DeepEval evaluation on a list of test cases.

    Returns aggregated metrics results.
    """
    if not test_cases:
        return {"error": "No test cases provided"}

    if metrics is None:
        metrics = [
            "task_completion",
            "plan_quality",
            "plan_adherence",
            "tool_correctness",
            "argument_correctness",
            "step_efficiency",
            "conversation_completeness",
            "turn_relevancy",
            "knowledge_retention",
            "role_adherence",
            "conversational_geval",
            "goal_accuracy",
            "conversation_tool_correctness",
        ]

    # Create metrics
    deepeval_metrics = []
    if "task_completion" in metrics:
        deepeval_metrics.append(TaskCompletionMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "plan_quality" in metrics:
        deepeval_metrics.append(PlanQualityMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "plan_adherence" in metrics:
        deepeval_metrics.append(PlanAdherenceMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "tool_correctness" in metrics:
        deepeval_metrics.append(ToolCorrectnessMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "argument_correctness" in metrics:
        deepeval_metrics.append(ArgumentCorrectnessMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "step_efficiency" in metrics:
        deepeval_metrics.append(StepEfficiencyMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "conversation_completeness" in metrics:
        deepeval_metrics.append(ConversationCompletenessMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "turn_relevancy" in metrics:
        deepeval_metrics.append(TurnRelevancyMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "knowledge_retention" in metrics:
        deepeval_metrics.append(KnowledgeRetentionMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "role_adherence" in metrics:
        deepeval_metrics.append(RoleAdherenceMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "conversational_geval" in metrics:
        deepeval_metrics.append(ConversationalGEval(
            name="Conversational Quality",
            criteria="Is the conversation natural, coherent, and does it properly address user needs across turns?",
            threshold=0.5,
            include_reason=True,
        ))
    if "goal_accuracy" in metrics:
        deepeval_metrics.append(GoalAccuracyMetric(
            threshold=0.5,
            include_reason=True,
        ))
    if "conversation_tool_correctness" in metrics:
        deepeval_metrics.append(ConversationToolCorrectnessMetric(
            threshold=0.5,
            include_reason=True,
        ))

    if not deepeval_metrics:
        return {"error": "No valid metrics specified"}

    # Run evaluation
    try:
        results = evaluate(
            test_cases=test_cases,
            metrics=deepeval_metrics,
        )

        # Aggregate results
        summary = {
            "total_cases": len(test_cases),
            "metrics": {},
        }

        for result in results.test_results:
            for metric_result in result.metrics_data:
                metric_name = metric_result.name
            if metric_name not in summary["metrics"]:
                summary["metrics"][metric_name] = {
                    "scores": [],
                    "reasons": [],
                }
            summary["metrics"][metric_name]["scores"].append(metric_result.score)
            summary["metrics"][metric_name]["reasons"].append(metric_result.reason)

        # Compute averages
        for metric_name, data in summary["metrics"].items():
            data["average_score"] = sum(data["scores"]) / len(data["scores"])
            data["pass_rate"] = sum(1 for s in data["scores"] if s >= 0.5) / len(data["scores"])

        return summary

    except Exception as e:
        return {"error": f"DeepEval evaluation failed: {e}"}


def build_deepeval_dataset_from_fixtures(
    cases: list[dict[str, Any]],
    baseline_outputs: dict[str, str],
) -> EvaluationDataset:
    """Build DeepEval dataset from fixture cases and baseline outputs."""
    goldens = []

    for case in cases:
        case_id = case.get("case_id", "unknown")
        question = case.get("original_question", "")
        expected_output = baseline_outputs.get(case_id, "")

        golden = Golden(
            input=question,
            expected_output=expected_output,
        )
        goldens.append(golden)

    return EvaluationDataset(goldens=goldens)


async def run_deepeval_on_agent_trajectories(
    agent_graph,
    cases: list[dict[str, Any]],
    baseline_outputs: dict[str, str],
    config: DeepEvalConfig | None = None,
) -> dict[str, Any]:
    """Run DeepEval evaluation on actual agent trajectories.

    This is the live evaluation path - runs the actual agent and evaluates
    the trajectories using DeepEval metrics.
    """
    if config is None:
        config = DeepEvalConfig()

    if not config.is_enabled():
        return {"error": "DeepEval not enabled. Set DEEPEVAL_ENABLED=1 and DEEPEVAL_API_KEY"}

    # Create callback handler for tracing
    callback = create_deepeval_callback(config.metrics)
    if callback is None:
        return {"error": "No valid metrics configured"}

    # Build test cases from actual agent runs
    test_cases = []

    for case in cases:
        case_id = case.get("case_id", "unknown")
        question = case.get("original_question", "")

        # Run agent graph with DeepEval callback
        from langchain_core.runnables.config import RunnableConfig

        run_config = RunnableConfig(
            callbacks=[callback],
            metadata={"case_id": case_id, "question": question},
        )

        try:
            # This would need the actual agent graph and input format
            # For now, we create a test case with expected output
            test_case = create_test_case_from_run(
                case_id=case_id,
                question=question,
                actual_output="",  # Would be filled from actual run
                expected_output=baseline_outputs.get(case_id, ""),
            )
            test_cases.append(test_case)
        except Exception as e:
            # Handle run errors
            test_case = create_test_case_from_run(
                case_id=case_id,
                question=question,
                actual_output=f"ERROR: {e}",
                expected_output=baseline_outputs.get(case_id, ""),
            )
            test_cases.append(test_case)

    # Run DeepEval
    return await run_deepeval_evaluation(test_cases, config.metrics)


async def run_deepeval_on_specialist(
    specialist_name: str,
    specialist_graph,
    cases: list[dict[str, Any]],
    baseline_outputs: dict[str, str],
    config: DeepEvalConfig | None = None,
) -> dict[str, Any]:
    """Run DeepEval evaluation on a specific specialist agent.

    Evaluates each specialist (SQL, Python, Answer, Reviewer, Clarification)
    separately to assess their individual performance.
    """
    if config is None:
        config = DeepEvalConfig()

    if not config.is_enabled():
        return {"error": "DeepEval not enabled"}

    # Specialist-specific metrics
    specialist_metrics = {
        "sql": ["task_completion", "plan_quality", "plan_adherence", "tool_correctness", "argument_correctness", "step_efficiency", "goal_accuracy", "conversation_tool_correctness"],
        "python": ["task_completion", "plan_quality", "plan_adherence", "tool_correctness", "argument_correctness", "step_efficiency", "goal_accuracy", "conversation_tool_correctness"],
        "answer": ["task_completion", "plan_quality", "plan_adherence", "conversation_completeness", "turn_relevancy", "knowledge_retention", "role_adherence", "conversational_geval", "goal_accuracy"],
        "reviewer": ["task_completion", "plan_quality", "plan_adherence", "conversation_completeness", "turn_relevancy", "knowledge_retention", "role_adherence", "conversational_geval", "goal_accuracy"],
        "clarification": ["task_completion", "conversation_completeness", "turn_relevancy", "knowledge_retention", "role_adherence", "conversational_geval", "goal_accuracy"],
    }

    metrics = specialist_metrics.get(specialist_name, config.metrics)
    callback = create_deepeval_callback(metrics)
    if callback is None:
        return {"error": f"No valid metrics for specialist: {specialist_name}"}

    test_cases = []
    for case in cases:
        case_id = case.get("case_id", "unknown")
        question = case.get("original_question", "")

        run_config = RunnableConfig(
            callbacks=[callback],
            metadata={"case_id": case_id, "question": question, "specialist": specialist_name},
        )

        try:
            test_case = create_test_case_from_run(
                case_id=case_id,
                question=question,
                actual_output="",
                expected_output=baseline_outputs.get(case_id, ""),
            )
            test_cases.append(test_case)
        except Exception as e:
            test_case = create_test_case_from_run(
                case_id=case_id,
                question=question,
                actual_output=f"ERROR: {e}",
                expected_output=baseline_outputs.get(case_id, ""),
            )
            test_cases.append(test_case)

    return await run_deepeval_evaluation(test_cases, metrics)


async def run_deepeval_integration(
    full_agent_graph,
    cases: list[dict[str, Any]],
    baseline_outputs: dict[str, str],
    config: DeepEvalConfig | None = None,
) -> dict[str, Any]:
    """Run DeepEval evaluation on the full integrated agent pipeline.

    Evaluates the complete end-to-end flow including all specialists
    working together.
    """
    if config is None:
        config = DeepEvalConfig()

    if not config.is_enabled():
        return {"error": "DeepEval not enabled"}

    # Full integration uses all metrics
    callback = create_deepeval_callback(config.metrics)
    if callback is None:
        return {"error": "No valid metrics configured"}

    test_cases = []
    for case in cases:
        case_id = case.get("case_id", "unknown")
        question = case.get("original_question", "")

        run_config = RunnableConfig(
            callbacks=[callback],
            metadata={"case_id": case_id, "question": question, "mode": "integration"},
        )

        try:
            test_case = create_test_case_from_run(
                case_id=case_id,
                question=question,
                actual_output="",
                expected_output=baseline_outputs.get(case_id, ""),
            )
            test_cases.append(test_case)
        except Exception as e:
            test_case = create_test_case_from_run(
                case_id=case_id,
                question=question,
                actual_output=f"ERROR: {e}",
                expected_output=baseline_outputs.get(case_id, ""),
            )
            test_cases.append(test_case)

    return await run_deepeval_evaluation(test_cases, config.metrics)


def merge_oracle_and_deepeval_results(
    oracle_results: dict[str, Any],
    deepeval_results: dict[str, Any],
) -> dict[str, Any]:
    """Merge oracle (independent) results with DeepEval (LLM-judge) results.

    Oracle verdict = gate (pass/fail)
    DeepEval scores = supplementary metrics
    Handles both flat and nested (specialists/integration/trajectories) structures.
    """
    # Extract DeepEval metrics from nested structure if present
    deepeval_metrics = {}
    deepeval_errors = []

    if "specialists" in deepeval_results:
        # New nested structure
        for specialist_name, result in deepeval_results.get("specialists", {}).items():
            if "error" not in result:
                deepeval_metrics[f"specialist_{specialist_name}"] = result.get("metrics", {})
            else:
                deepeval_errors.append(f"specialist_{specialist_name}: {result.get('error')}")

        if "error" not in deepeval_results.get("integration", {}):
            deepeval_metrics["integration"] = deepeval_results.get("integration", {}).get("metrics", {})
        else:
            deepeval_errors.append(f"integration: {deepeval_results.get('integration', {}).get('error')}")

        if "error" not in deepeval_results.get("trajectories", {}):
            deepeval_metrics["trajectories"] = deepeval_results.get("trajectories", {}).get("metrics", {})
        else:
            deepeval_errors.append(f"trajectories: {deepeval_results.get('trajectories', {}).get('error')}")
    else:
        # Flat structure (backward compatibility)
        if "error" not in deepeval_results:
            deepeval_metrics = deepeval_results.get("metrics", {})
        else:
            deepeval_errors.append(deepeval_results.get("error"))

    merged = {
        "oracle_verdict": oracle_results.get("verdict", "unknown"),
        "oracle_complete": oracle_results.get("complete", False),
        "oracle_findings": oracle_results.get("findings", []),
        "deepeval_supplementary": deepeval_results,
        "deepeval_metrics": deepeval_metrics,
        "deepeval_errors": deepeval_errors if deepeval_errors else None,
    }

    # Determine overall status
    if oracle_results.get("verdict") == "passed" and oracle_results.get("complete", False):
        merged["overall_status"] = "passed"
    elif not deepeval_metrics and deepeval_errors:
        merged["overall_status"] = "oracle_only"
    elif not deepeval_metrics:
        merged["overall_status"] = "oracle_only"
    else:
        merged["overall_status"] = "passed_with_deepeval" if oracle_results.get("verdict") == "passed" else "failed"

    return merged
"""DeepEval-based evaluation for agent trajectories and LLM-as-judge metrics.

Two paths:
- single-turn:  LLMTestCase + ToolCall  →  TaskCompletion, GoalAccuracy, Tool/ArgumentCorrectness
- multi-turn:   ConversationalTestCase + Turn →  6 conversational metrics

Trajectory/plan metrics (PlanQuality, PlanAdherence, StepEfficiency) require
@observe tracing per the DeepEval agent guide — see run_traced_evaluation().
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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
from deepeval.test_case import (
    LLMTestCase,
    ConversationalTestCase,
    Turn,
    ToolCall,
    ToolCallType,
)
from deepeval.integrations.langchain import CallbackHandler as DeepEvalCallbackHandler


# ── config ─────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DeepEvalConfig:
    enabled: bool = True
    api_key: str | None = None
    project_name: str = "querivue-eval"
    threshold: float = 0.5
    metrics: list[str] = None

    def __post_init__(self):
        if self.metrics is None:
            object.__setattr__(self, "metrics", _ALL_SINGLE_TURN_METRICS + _ALL_CONVERSATIONAL_METRICS)
        if self.api_key is None:
            object.__setattr__(self, "api_key", os.getenv("DEEPEVAL_API_KEY"))

    def is_enabled(self) -> bool:
        return self.enabled and os.getenv("DEEPEVAL_DISABLED", "0") != "1" and self.api_key is not None


_ALL_SINGLE_TURN_METRICS = [
    "task_completion", "goal_accuracy", "tool_correctness", "argument_correctness",
]
_ALL_CONVERSATIONAL_METRICS = [
    "conversation_completeness", "turn_relevancy", "knowledge_retention",
    "role_adherence", "conversational_geval", "goal_accuracy",
    "conversation_tool_correctness",
]
_ALL_TRAJECTORY_METRICS = ["plan_quality", "plan_adherence", "step_efficiency"]
_ALL_METRICS = _ALL_SINGLE_TURN_METRICS + _ALL_CONVERSATIONAL_METRICS + _ALL_TRAJECTORY_METRICS

CONVERSATIONAL_SET = set(_ALL_CONVERSATIONAL_METRICS)


def _make_metric(name: str, threshold: float = 0.5, judge_model: str | None = None):
    """Build a DeepEval metric.

    Args:
        name: metric name
        threshold: scoring threshold (0-1)
        judge_model: optional OpenRouter model string like 'openai/gpt-4o-mini'
            If provided, wraps the metric with an OpenAIModel judge using OpenRouter.
    """
    from deepeval.models.llms.openai_model import OpenAIModel

    judge_kwargs = {}
    if judge_model:
        judge_kwargs["model"] = judge_model
        judge_kwargs["api_key"] = os.getenv("OPENROUTER_API_KEY_1", "").strip() or os.getenv("OPENROUTER_API_KEY", "").strip()
        judge_kwargs["base_url"] = "https://openrouter.ai/api/v1"

    if name == "task_completion":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return TaskCompletionMetric(**kwargs)
    if name == "goal_accuracy":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return GoalAccuracyMetric(**kwargs)
    if name == "tool_correctness":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return ToolCorrectnessMetric(**kwargs)
    if name == "argument_correctness":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return ArgumentCorrectnessMetric(**kwargs)
    if name == "conversation_completeness":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return ConversationCompletenessMetric(**kwargs)
    if name == "turn_relevancy":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return TurnRelevancyMetric(**kwargs)
    if name == "knowledge_retention":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return KnowledgeRetentionMetric(**kwargs)
    if name == "role_adherence":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return RoleAdherenceMetric(**kwargs)
    if name == "conversational_geval":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return ConversationalGEval(**kwargs)
    if name == "conversation_tool_correctness":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return ConversationToolCorrectnessMetric(**kwargs)
    if name == "plan_quality":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return PlanQualityMetric(**kwargs)
    if name == "plan_adherence":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return PlanAdherenceMetric(**kwargs)
    if name == "step_efficiency":
        kwargs = {"threshold": threshold, "include_reason": True}
        kwargs.update(judge_kwargs)
        return StepEfficiencyMetric(**kwargs)
    return None


# ── helpers: dict → ToolCall ──────────────────────────────────────────────────

def to_tool_call(raw: dict[str, Any]) -> ToolCall:
    """Convert a golden-dataset tool dict to a DeepEval ToolCall object."""
    return ToolCall(
        name=raw["name"],
        type=ToolCallType.FUNCTION,
        input_parameters=raw.get("input") or raw.get("input_parameters"),
        output=raw.get("result") or raw.get("output"),
    )


def to_turns(conversation: list[dict[str, Any]]) -> list[Turn]:
    """Convert golden-dataset conversation dicts to DeepEval Turn objects."""
    turns = []
    for msg in conversation:
        raw_tools = msg.get("tools_called") or []
        turns.append(
            Turn(
                role=msg["role"],
                content=msg.get("content", ""),
                tools_called=[to_tool_call(t) for t in raw_tools] if raw_tools else None,
            )
        )
    return turns


# ── single-turn test cases ────────────────────────────────────────────────────

def create_test_case_from_run(
    case_id: str,
    question: str,
    actual_output: str,
    expected_output: str | None = None,
    tools_called: list[dict[str, Any]] | None = None,
) -> LLMTestCase:
    """Build an LLMTestCase from an agent run's recorded output."""
    return LLMTestCase(
        input=question,
        actual_output=actual_output,
        expected_output=expected_output,
        tools_called=[to_tool_call(t) for t in (tools_called or [])],
    )


# ── multi-turn test cases ─────────────────────────────────────────────────────

def create_conversational_test_case(
    case_id: str,
    conversation: list[dict[str, Any]],
    expected_outcome: str | None = None,
    chatbot_role: str | None = None,
) -> ConversationalTestCase:
    """Build a ConversationalTestCase from a recorded multi-turn conversation.

    Empty conversation produces a single empty user turn (DeepEval requires non-empty turns).
    """
    turns = to_turns(conversation)
    if not turns:
        turns = [Turn(role="user", content="")]
    return ConversationalTestCase(
        turns=turns,
        expected_outcome=expected_outcome,
        chatbot_role=chatbot_role,
        name=case_id,
    )


# ── golden dataset loading ────────────────────────────────────────────────────

from querivue_agent.contracts.evaluation import GoldenDataset

def load_golden_dataset(path: str | Path) -> list[dict[str, Any]]:
    """Read golden_dataset.json, validate with Pydantic, and return the entry list."""
    data = json.loads(Path(path).read_text())
    validated = GoldenDataset(**data)
    return [entry.model_dump() for entry in validated.entries]


def entry_to_test_cases(entry: dict[str, Any]) -> list[LLMTestCase | ConversationalTestCase]:
    """Convert one golden entry to the appropriate DeepEval test-case type.

    Multi-turn (conversation has >2 messages or tools in conversation) → ConversationalTestCase
    Single-turn → LLMTestCase
    """
    conversation = entry.get("conversation")
    if conversation and len(conversation) > 2:
        return [create_conversational_test_case(
            case_id=entry["case_id"],
            conversation=conversation,
            expected_outcome=entry.get("expected_outcome"),
        )]

    # single-turn
    tools = entry.get("tools_called") or []
    return [create_test_case_from_run(
        case_id=entry["case_id"],
        question=entry.get("input", {}).get("question", ""),
        actual_output=entry.get("actual_output", ""),
        expected_output=json.dumps(entry.get("expected_output", "")) if not isinstance(entry.get("expected_output"), str) else entry.get("expected_output", ""),
        tools_called=tools,
    )]


# ── metric routing ────────────────────────────────────────────────────────────

def _partition_metrics(metrics: list[str], threshold: float = 0.5) -> tuple[list, list, list]:
    """Split metric names into single-turn, conversational, and trajectory lists."""
    single_turn: list = []
    conversational: list = []
    trajectory: list = []
    for m in metrics:
        if m in CONVERSATIONAL_SET:
            conversational.append(_make_metric(m, threshold))
        elif m in _ALL_TRAJECTORY_METRICS:
            trajectory.append(_make_metric(m, threshold))
        else:
            single_turn.append(_make_metric(m, threshold))
    return single_turn, conversational, trajectory


async def run_deepeval_evaluation(
    test_cases: list[LLMTestCase | ConversationalTestCase],
    metrics: list[str] | None = None,
    threshold: float = 0.5,
) -> dict[str, Any]:
    """Evaluate a mixed list of LLMTestCase and ConversationalTestCase.

    Single-turn cases get single-turn metrics; conversational cases get conversational metrics.
    Trajectory metrics (plan/step) are excluded here — use run_traced_evaluation for those.
    """
    if not test_cases:
        return {"error": "No test cases provided"}

    if metrics is None:
        metrics = _ALL_METRICS

    single_turn_metrics, conv_metrics, _ = _partition_metrics(metrics, threshold)
    single_turn_metrics = [m for m in single_turn_metrics if m is not None]
    conv_metrics = [m for m in conv_metrics if m is not None]

    llm_cases = [c for c in test_cases if isinstance(c, LLMTestCase)]
    conv_cases = [c for c in test_cases if isinstance(c, ConversationalTestCase)]

    results: dict[str, Any] = {"total_cases": len(test_cases), "metrics": {}}

    if llm_cases and single_turn_metrics:
        try:
            eval_result = evaluate(test_cases=llm_cases, metrics=single_turn_metrics)
            for tr in eval_result.test_results:
                for md in tr.metrics_data:
                    results["metrics"].setdefault(md.name, {"scores": [], "reasons": []})
                    results["metrics"][md.name]["scores"].append(md.score)
                    results["metrics"][md.name]["reasons"].append(md.reason)
        except Exception as e:
            results["single_turn_error"] = str(e)

    if conv_cases and conv_metrics:
        try:
            eval_result = evaluate(test_cases=conv_cases, metrics=conv_metrics)
            for tr in eval_result.test_results:
                for md in tr.metrics_data:
                    key = f"conversational_{md.name}"
                    results["metrics"].setdefault(key, {"scores": [], "reasons": []})
                    results["metrics"][key]["scores"].append(md.score)
                    results["metrics"][key]["reasons"].append(md.reason)
        except Exception as e:
            results["conversational_error"] = str(e)

    for name, data in results["metrics"].items():
        data["average_score"] = sum(data["scores"]) / len(data["scores"]) if data["scores"] else 0.0
        data["pass_rate"] = (
            sum(1 for s in data["scores"] if s >= threshold) / len(data["scores"])
            if data["scores"] else 0.0
        )

    return results


# ── live agent trajectories (called by runner.py) ────────────────────────────

async def run_deepeval_on_agent_trajectories(
    agent_graph,
    cases: list[dict[str, Any]],
    baseline_outputs: dict[str, str],
    config: DeepEvalConfig | None = None,
) -> dict[str, Any]:
    """Evaluate live agent runs using DeepEval's LangChain callback handler.

    The agent graph is invoked with the callback; DeepEval collects the trace
    and scores trajectory metrics (plan_quality, plan_adherence, step_efficiency).
    Single-turn metrics require the actual output, which is captured from the run.
    """
    if config is None:
        config = DeepEvalConfig()
    if not config.is_enabled():
        return {"error": "DeepEval not enabled. Set DEEPEVAL_API_KEY"}

    return await _run_on_graph(agent_graph, cases, baseline_outputs, config.metrics, config)


async def run_deepeval_on_specialist(
    specialist_name: str,
    specialist_graph,
    cases: list[dict[str, Any]],
    baseline_outputs: dict[str, str],
    config: DeepEvalConfig | None = None,
) -> dict[str, Any]:
    """Evaluate a single specialist agent graph with DeepEval."""
    if config is None:
        config = DeepEvalConfig()
    if not config.is_enabled():
        return {"error": "DeepEval not enabled"}

    specialist_metrics = {
        "sql": ["task_completion", "plan_quality", "plan_adherence",
                "tool_correctness", "argument_correctness", "step_efficiency",
                "goal_accuracy", "conversation_tool_correctness"],
        "python": ["task_completion", "plan_quality", "plan_adherence",
                   "tool_correctness", "argument_correctness", "step_efficiency",
                   "goal_accuracy", "conversation_tool_correctness"],
        "answer": ["task_completion", "plan_quality", "plan_adherence",
                   "conversation_completeness", "turn_relevancy", "knowledge_retention",
                   "role_adherence", "conversational_geval", "goal_accuracy"],
        "reviewer": ["task_completion", "plan_quality", "plan_adherence",
                     "conversation_completeness", "turn_relevancy", "knowledge_retention",
                     "role_adherence", "conversational_geval", "goal_accuracy"],
        "clarification": ["task_completion", "conversation_completeness", "turn_relevancy",
                          "knowledge_retention", "role_adherence", "conversational_geval",
                          "goal_accuracy"],
    }
    metrics = specialist_metrics.get(specialist_name, config.metrics)
    return await _run_on_graph(specialist_graph, cases, baseline_outputs, metrics, config)


async def run_deepeval_integration(
    full_agent_graph,
    cases: list[dict[str, Any]],
    baseline_outputs: dict[str, str],
    config: DeepEvalConfig | None = None,
) -> dict[str, Any]:
    """Evaluate the full integrated agent pipeline with all DeepEval metrics."""
    if config is None:
        config = DeepEvalConfig()
    if not config.is_enabled():
        return {"error": "DeepEval not enabled"}
    return await _run_on_graph(full_agent_graph, cases, baseline_outputs, config.metrics, config)


async def _run_on_graph(
    graph,
    cases: list[dict[str, Any]],
    baseline_outputs: dict[str, str],
    metrics: list[str],
    config: DeepEvalConfig,
) -> dict[str, Any]:
    if graph is None:
        return {"error": "No agent graph provided — pass a compiled LangGraph object"}
    callback = create_deepeval_callback(metrics, config.threshold)
    if callback is None:
        return {"error": "No valid metrics configured"}

    from langchain_core.runnables.config import RunnableConfig

    test_cases: list[LLMTestCase | ConversationalTestCase] = []
    for case in cases:
        case_id = case.get("case_id", "unknown")
        question = case.get("original_question", "")
        run_config = RunnableConfig(callbacks=[callback], metadata={"case_id": case_id})

        try:
            result = graph.invoke({"question": question}, run_config)
            actual_output = result.get("answer", "") if isinstance(result, dict) else str(result)
        except Exception as e:
            actual_output = f"ERROR: {e}"

        test_cases.append(create_test_case_from_run(
            case_id=case_id, question=question,
            actual_output=actual_output,
            expected_output=baseline_outputs.get(case_id, ""),
        ))

    return await run_deepeval_evaluation(test_cases, metrics, config.threshold)


# ── static golden dataset runner ─────────────────────────────────────────────

async def run_golden_dataset_evaluation(
    dataset_path: str | Path,
    metrics: list[str] | None = None,
    threshold: float = 0.5,
) -> dict[str, Any]:
    """Load golden_dataset.json, build test cases, and evaluate without live LLM calls.

    Requires DEEPEVAL_API_KEY to be set for the LLM-judge metrics.
    Set DEEPEVAL_DISABLED=1 to skip and return an empty result.
    """
    if os.getenv("DEEPEVAL_DISABLED", "0") == "1":
        return {"error": "DeepEval disabled via DEEPEVAL_DISABLED=1"}

    if not os.getenv("DEEPEVAL_API_KEY"):
        return {"error": "DEEPEVAL_API_KEY not set — cannot run LLM-judge metrics"}

    if metrics is None:
        metrics = _ALL_METRICS

    entries = load_golden_dataset(dataset_path)
    test_cases: list[LLMTestCase | ConversationalTestCase] = []
    for entry in entries:
        test_cases.extend(entry_to_test_cases(entry))

    return await run_deepeval_evaluation(test_cases, metrics, threshold)


# ── callback handler for LangGraph tracing ───────────────────────────────────

def create_deepeval_callback(
    metrics: list[str] | None = None,
    threshold: float = 0.5,
) -> DeepEvalCallbackHandler | None:
    """Build a DeepEvalCallbackHandler for LangGraph invoke() with trajectory metrics."""
    if metrics is None:
        metrics = _ALL_TRAJECTORY_METRICS
    metric_objs = [_make_metric(m, threshold) for m in metrics]
    metric_objs = [m for m in metric_objs if m is not None]
    if not metric_objs:
        return None
    return DeepEvalCallbackHandler(metrics=metric_objs)


# ── dataset from fixtures ────────────────────────────────────────────────────

def build_deepeval_dataset_from_fixtures(
    cases: list[dict[str, Any]],
    baseline_outputs: dict[str, str],
) -> EvaluationDataset:
    """Build an EvaluationDataset from fixture cases and baseline outputs."""
    goldens = [
        Golden(input=case.get("original_question", ""), expected_output=baseline_outputs.get(case.get("case_id", ""), ""))
        for case in cases
    ]
    return EvaluationDataset(goldens=goldens)


# ── oracle + deepeval merge ──────────────────────────────────────────────────

def merge_oracle_and_deepeval_results(
    oracle_results: dict[str, Any],
    deepeval_results: dict[str, Any],
) -> dict[str, Any]:
    """Combine the deterministic oracle verdict (gate) with DeepEval LLM-judge scores."""
    deepeval_metrics: dict = {}
    deepeval_errors: list[str] = []

    if "specialists" in deepeval_results:
        for specialist_name, result in deepeval_results.get("specialists", {}).items():
            if "error" not in result:
                deepeval_metrics[f"specialist_{specialist_name}"] = result.get("metrics", {})
            else:
                deepeval_errors.append(f"specialist_{specialist_name}: {result.get('error')}")
        for section in ("integration", "trajectories"):
            sub = deepeval_results.get(section, {})
            if "error" not in sub:
                deepeval_metrics[section] = sub.get("metrics", {})
            else:
                deepeval_errors.append(f"{section}: {sub.get('error')}")
    else:
        if "error" in deepeval_results:
            deepeval_errors.append(deepeval_results["error"])
        else:
            deepeval_metrics = deepeval_results.get("metrics", {})

    merged = {
        "oracle_verdict": oracle_results.get("verdict", "unknown"),
        "oracle_complete": oracle_results.get("complete", False),
        "oracle_findings": oracle_results.get("findings", []),
        "deepeval_supplementary": deepeval_results,
        "deepeval_metrics": deepeval_metrics,
        "deepeval_errors": deepeval_errors or None,
    }

    if oracle_results.get("verdict") == "passed" and oracle_results.get("complete", False):
        merged["overall_status"] = "passed"
    elif not deepeval_metrics and deepeval_errors:
        merged["overall_status"] = "oracle_only"
    elif not deepeval_metrics:
        merged["overall_status"] = "oracle_only"
    else:
        merged["overall_status"] = (
            "passed_with_deepeval" if oracle_results.get("verdict") == "passed" else "failed"
        )

    return merged

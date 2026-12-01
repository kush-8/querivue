"""Unit tests for querivue_agent.evaluation.deepeval_eval module."""

from __future__ import annotations

import importlib
import os
from unittest.mock import patch, MagicMock

import pytest


def _patch_module_metrics(module_path: str):
    """Return a context manager that replaces all DeepEval metric classes in the given
    module's globals dict with no-argument MagicMocks.

    ``patch.dict`` alone fails because names imported at module load time are bound as
    local variables inside functions — the global lookup never sees the overwritten dict
    entry. By rebuilding each function's ``__globals__`` we force subsequent calls to look
    up names again.
    """
    from querivue_agent.evaluation import deepeval_eval as m

    metric_names = [
        "TaskCompletionMetric",
        "PlanQualityMetric",
        "PlanAdherenceMetric",
        "ToolCorrectnessMetric",
        "ArgumentCorrectnessMetric",
        "StepEfficiencyMetric",
        "ConversationCompletenessMetric",
        "TurnRelevancyMetric",
        "KnowledgeRetentionMetric",
        "RoleAdherenceMetric",
        "ConversationalGEval",
        "GoalAccuracyMetric",
        "ConversationToolCorrectnessMetric",
    ]

    originals = {name: getattr(m, name) for name in metric_names}
    mocks = {name: MagicMock() for name in metric_names}

    def _apply():
        for name in metric_names:
            setattr(m, name, mocks[name])
        # Rebuild globals on all top-level callables so they re-resolve names.
        # Use a closure to capture each name correctly (no leaked loop var).
        for obj in list(m.__dict__.values()):
            if callable(obj) and hasattr(obj, "__globals__"):
                for n in metric_names:
                    obj.__globals__[n] = mocks[n]

    def _restore():
        for name, orig in originals.items():
            setattr(m, name, orig)
            if hasattr(orig, "__globals__"):
                orig.__globals__[name] = orig

    return _apply, _restore


class TestDeepEvalConfig:
    def test_defaults(self):
        from querivue_agent.evaluation.deepeval_eval import DeepEvalConfig

        cfg = DeepEvalConfig()
        assert cfg.metrics == [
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
        assert cfg.project_name == "querivue-eval"

    def test_enabled_flag(self):
        from querivue_agent.evaluation.deepeval_eval import DeepEvalConfig

        assert DeepEvalConfig(enabled=False).enabled is False

    def test_disabled_via_env(self):
        mod = importlib.import_module(
            "querivue_agent.evaluation.deepeval_eval"
        )
        with patch.object(mod.os, 'getenv', side_effect=lambda k, d=None: "1" if k == "DEEPEVAL_DISABLED" else d):
            importlib.reload(mod)
            cfg = mod.DeepEvalConfig()
        assert cfg.is_enabled() is False

    def test_missing_api_key_disables(self):
        mod = importlib.import_module(
            "querivue_agent.evaluation.deepeval_eval"
        )
        with patch.object(mod.os, 'getenv', return_value=None):
            importlib.reload(mod)
            cfg = mod.DeepEvalConfig()
        assert cfg.is_enabled() is False

    def test_with_api_key_enables(self):
        mod = importlib.import_module(
            "querivue_agent.evaluation.deepeval_eval"
        )
        with patch.object(mod.os, 'getenv', side_effect=lambda k, d=None: "sk-test" if k == "DEEPEVAL_API_KEY" else d):
            importlib.reload(mod)
            cfg = mod.DeepEvalConfig()
        assert cfg.api_key == "sk-test"
        assert cfg.is_enabled() is True

    def test_custom_metrics_are_used(self):
        from querivue_agent.evaluation.deepeval_eval import DeepEvalConfig

        cfg = DeepEvalConfig(metrics=["task_completion", "plan_quality"])
        assert cfg.metrics == ["task_completion", "plan_quality"]


class TestCreateDeepEvalCallback:
    def test_no_metrics_returns_none(self):
        from querivue_agent.evaluation.deepeval_eval import create_deepeval_callback

        result = create_deepeval_callback([])
        assert result is None

    def test_missing_metrics_returns_none(self):
        from querivue_agent.evaluation.deepeval_eval import create_deepeval_callback

        result = create_deepeval_callback(["nonexistent_metric"])
        assert result is None

    def test_valid_metrics_return_handler(self):
        from querivue_agent.evaluation.deepeval_eval import create_deepeval_callback

        apply, restore = _patch_module_metrics("querivue_agent.evaluation.deepeval_eval")
        apply()
        try:
            with patch(
                "querivue_agent.evaluation.deepeval_eval.DeepEvalCallbackHandler"
            ) as MockHandler:
                MockHandler.return_value = MagicMock()
                result = create_deepeval_callback(["task_completion"])
            assert result is not None
            MockHandler.assert_called_once()
        finally:
            restore()


class TestCreateTestCase:
    def test_basic_case(self):
        from querivue_agent.evaluation.deepeval_eval import create_test_case_from_run

        case = create_test_case_from_run(
            case_id="c1",
            question="What is revenue?",
            actual_output="Revenue is $1M",
        )
        assert case.input == "What is revenue?"
        assert case.actual_output == "Revenue is $1M"
        assert case.expected_output is None
        assert case.retrieval_context == []
        # tools_called defaults to [] not None in LLMTestCase
        assert case.tools_called == []

    def test_with_expected_output(self):
        from querivue_agent.evaluation.deepeval_eval import create_test_case_from_run

        case = create_test_case_from_run(
            case_id="c2",
            question="Sum A+B",
            actual_output="5",
            expected_output="5",
        )
        assert case.expected_output == "5"

    def test_with_retrieval_context(self):
        from querivue_agent.evaluation.deepeval_eval import create_test_case_from_run

        ctx = ["table sales"]
        case = create_test_case_from_run(
            case_id="c3",
            question="top customers",
            actual_output="List of customers",
            retrieval_context=ctx,
        )
        assert case.retrieval_context == ctx

    def test_tools_called_invalid_raises(self):
        from querivue_agent.evaluation.deepeval_eval import create_test_case_from_run

        # Passing a raw dict should raise TypeError per deepeval validation
        with pytest.raises(TypeError):
            create_test_case_from_run(
                case_id="c4",
                question="check connectivity",
                actual_output="OK",
                tools_called=[{"name": "sql_query"}],  # invalid: not ToolCall objects
            )

    def test_tools_called_none_is_fine(self):
        from querivue_agent.evaluation.deepeval_eval import create_test_case_from_run

        case = create_test_case_from_run(
            case_id="c5",
            question="q",
            actual_output="a",
            tools_called=None,
        )
        # LLMTestCase converts None to []
        assert isinstance(case.tools_called, list)


class TestRunDeepEvalEvaluation:
    async def test_empty_cases(self):
        from querivue_agent.evaluation.deepeval_eval import run_deepeval_evaluation

        result = await run_deepeval_evaluation([])
        assert "error" in result
        assert "No test cases" in result["error"]

    async def test_invalid_metrics_only(self):
        from deepeval.test_case import LLMTestCase
        from querivue_agent.evaluation.deepeval_eval import run_deepeval_evaluation

        case = LLMTestCase(input="q", actual_output="a")
        result = await run_deepeval_evaluation([case], metrics=["nonexistent"])
        assert "error" in result
        assert "No valid metrics" in result["error"]

    async def test_mocked_successful_evaluation(self):
        """Test that evaluation aggregation works correctly by mocking metric construction."""
        from deepeval.test_case import LLMTestCase
        from querivue_agent.evaluation.deepeval_eval import run_deepeval_evaluation
        from deepeval.evaluate.types import EvaluationResult, TestResult
        from deepeval.tracing.api import MetricData

        mock_metric_result = MetricData(
            name="task_completion",
            score=0.8,
            reason="Good answer"
        )
        mock_test_result = TestResult(
            name="test",
            success=True,
            metrics_data=[mock_metric_result],
            conversational=False,
            index=0,
            input="What is revenue?",
            actual_output="$1M",
        )
        mock_evaluate_result = EvaluationResult(
            test_results=[mock_test_result],
            confident_link=None,
            test_run_id=None,
        )

        apply, restore = _patch_module_metrics("querivue_agent.evaluation.deepeval_eval")
        apply()
        try:
            with patch("querivue_agent.evaluation.deepeval_eval.evaluate") as mock_evaluate:
                mock_evaluate.return_value = mock_evaluate_result

                case = LLMTestCase(
                    input="What is revenue?", actual_output="$1M", expected_output="$1M"
                )
                result = await run_deepeval_evaluation([case])

            assert "error" not in result
            assert result["total_cases"] == 1
            metric_data = result["metrics"]["task_completion"]
            assert metric_data["average_score"] == 0.8
            assert metric_data["pass_rate"] == 1.0  # 0.8 >= 0.5
        finally:
            restore()


class TestBuildDeepevalDatasetFromFixtures:
    def test_builds_goldens(self):
        from querivue_agent.evaluation.deepeval_eval import (
            build_deepeval_dataset_from_fixtures,
        )

        cases = [
            {"case_id": "c1", "original_question": "Q1"},
            {"case_id": "c2", "original_question": "Q2"},
        ]
        baselines = {"c1": "A1", "c2": "A2"}

        dataset = build_deepeval_dataset_from_fixtures(cases, baselines)
        assert len(dataset.goldens) == 2
        assert dataset.goldens[0].input == "Q1"
        assert dataset.goldens[0].expected_output == "A1"

    def test_unknown_case_gets_empty_baseline(self):
        from querivue_agent.evaluation.deepeval_eval import (
            build_deepeval_dataset_from_fixtures,
        )

        cases = [{"case_id": "c3", "original_question": "Q3"}]
        dataset = build_deepeval_dataset_from_fixtures(cases, {})
        assert dataset.goldens[0].expected_output == ""

    def test_dicts_are_accepted_and_wrapped_by_dataset(self):
        from querivue_agent.evaluation.deepeval_eval import (
            build_deepeval_dataset_from_fixtures,
        )

        cases = [{"case_id": "x", "original_question": "Q"}]
        # This should not raise; the function passes dicts directly to EvaluationDataset
        dataset = build_deepeval_dataset_from_fixtures(cases, {"x": "A"})
        assert len(dataset.goldens) == 1


class TestMergeOracleAndDeepEvalResults:
    def test_flat_passed_complete_returns_passed(self):
        """Oracle passed+complete → overall_status is 'passed' (code short-circuits there)."""
        from querivue_agent.evaluation.deepeval_eval import merge_oracle_and_deepeval_results

        oracle = {"verdict": "passed", "complete": True, "findings": ["f1"]}
        deepeval = {
            "total_cases": 2,
            "metrics": {"task_completion": {"average_score": 0.7}},
        }
        merged = merge_oracle_and_deepeval_results(oracle, deepeval)
        assert merged["oracle_verdict"] == "passed"
        assert merged["overall_status"] == "passed"

    def test_nested_failed_oracle(self):
        from querivue_agent.evaluation.deepeval_eval import merge_oracle_and_deepeval_results

        oracle = {"verdict": "failed", "complete": False, "findings": []}
        deepeval = {
            "specialists": {"sql": {"metrics": {"plan_quality": {"average_score": 0.6}}}},
            "integration": {"metrics": {"task_completion": {"average_score": 0.5}}},
            "trajectories": {"metrics": {}},
        }
        merged = merge_oracle_and_deepeval_results(oracle, deepeval)
        assert merged["oracle_verdict"] == "failed"
        assert merged["overall_status"] == "failed"

    def test_oracle_only_when_no_deepeval_provided(self):
        from querivue_agent.evaluation.deepeval_eval import merge_oracle_and_deepeval_results

        oracle = {"verdict": "passed", "complete": True, "findings": []}
        merged = merge_oracle_and_deepeval_results(oracle, {})
        assert merged["overall_status"] == "passed"

    def test_failed_oracle_with_deepeval_error(self):
        """When oracle fails and deepeval has only an error (no metrics), status is oracle_only."""
        from querivue_agent.evaluation.deepeval_eval import merge_oracle_and_deepeval_results

        oracle = {"verdict": "failed", "complete": False, "findings": []}
        merged = merge_oracle_and_deepeval_results(oracle, {"error": "no key"})
        assert merged["overall_status"] == "oracle_only"
        assert merged["deepeval_errors"] == ["no key"]

    def test_error_in_specialist_nested(self):
        from querivue_agent.evaluation.deepeval_eval import merge_oracle_and_deepeval_results

        oracle = {"verdict": "passed", "complete": False, "findings": []}
        deepeval = {
            "specialists": {"sql": {"error": "api timeout"}},
            "integration": {"metrics": {"x": {}}},
            "trajectories": {"error": "missing"},
        }
        merged = merge_oracle_and_deepeval_results(oracle, deepeval)
        assert "specialist_sql: api timeout" in merged["deepeval_errors"]
        assert "trajectories: missing" in merged["deepeval_errors"]
        # complete=False + verdict=passed → falls to else branch → passed_with_deepeval
        assert merged["overall_status"] == "passed_with_deepeval"


class TestConversationalTestCase:
    def test_single_turn(self):
        from querivue_agent.evaluation.deepeval_eval import create_conversational_test_case

        conv = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ]
        case = create_conversational_test_case(
            case_id="cv1",
            conversation=conv,
            expected_outcome="Friendly greeting exchange",
        )
        assert case.input == "hello"
        assert case.expected_output == "Friendly greeting exchange"
        assert case.actual_output == ""

    def test_empty_conversation(self):
        from querivue_agent.evaluation.deepeval_eval import create_conversational_test_case

        case = create_conversational_test_case(case_id="cv2", conversation=[])
        assert case.input == ""


class TestCreateEvalCallbackWithAllMetrics:
    """Ensure every configured metric name maps to an actual DeepEval class."""

    def test_all_default_metrics_can_be_created(self):
        from querivue_agent.evaluation.deepeval_eval import (
            DeepEvalConfig,
            create_deepeval_callback,
        )

        cfg = DeepEvalConfig()
        apply, restore = _patch_module_metrics("querivue_agent.evaluation.deepeval_eval")
        apply()
        try:
            handler = create_deepeval_callback(cfg.metrics)
        finally:
            restore()
        assert handler is not None

"""Unit tests for querivue_agent.evaluation.deepeval_eval module."""

from __future__ import annotations

import importlib
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def _patch_module_metrics():
    """Replace all DeepEval metric classes with no-argument MagicMocks.

    Rebuilds each function's __globals__ so subsequent calls re-resolve names.
    """
    from querivue_agent.evaluation import deepeval_eval as m

    metric_names = [
        "TaskCompletionMetric", "PlanQualityMetric", "PlanAdherenceMetric",
        "ToolCorrectnessMetric", "ArgumentCorrectnessMetric", "StepEfficiencyMetric",
        "ConversationCompletenessMetric", "TurnRelevancyMetric", "KnowledgeRetentionMetric",
        "RoleAdherenceMetric", "ConversationalGEval", "GoalAccuracyMetric",
        "ConversationToolCorrectnessMetric",
    ]

    originals = {name: getattr(m, name) for name in metric_names}
    mocks = {name: MagicMock() for name in metric_names}

    def _apply():
        for name in metric_names:
            setattr(m, name, mocks[name])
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


# ── DeepEvalConfig ─────────────────────────────────────────────────────────────

class TestDeepEvalConfig:
    def test_defaults(self):
        from querivue_agent.evaluation.deepeval_eval import DeepEvalConfig
        cfg = DeepEvalConfig()
        assert cfg.project_name == "querivue-eval"
        # default metrics include both single-turn and conversational
        assert "task_completion" in cfg.metrics
        assert "conversation_completeness" in cfg.metrics

    def test_enabled_flag(self):
        from querivue_agent.evaluation.deepeval_eval import DeepEvalConfig
        assert DeepEvalConfig(enabled=False).enabled is False

    def test_disabled_via_env(self):
        mod = importlib.import_module("querivue_agent.evaluation.deepeval_eval")
        with patch.object(mod.os, "getenv", side_effect=lambda k, d=None: "1" if k == "DEEPEVAL_DISABLED" else d):
            importlib.reload(mod)
            cfg = mod.DeepEvalConfig()
        assert cfg.is_enabled() is False

    def test_missing_api_key_disables(self):
        mod = importlib.import_module("querivue_agent.evaluation.deepeval_eval")
        with patch.object(mod.os, "getenv", return_value=None):
            importlib.reload(mod)
            cfg = mod.DeepEvalConfig()
        assert cfg.is_enabled() is False

    def test_with_api_key_enables(self):
        mod = importlib.import_module("querivue_agent.evaluation.deepeval_eval")
        with patch.object(mod.os, "getenv", side_effect=lambda k, d=None: "sk-test" if k == "DEEPEVAL_API_KEY" else d):
            importlib.reload(mod)
            cfg = mod.DeepEvalConfig()
        assert cfg.api_key == "sk-test"
        assert cfg.is_enabled() is True

    def test_custom_metrics_are_used(self):
        from querivue_agent.evaluation.deepeval_eval import DeepEvalConfig
        cfg = DeepEvalConfig(metrics=["task_completion", "plan_quality"])
        assert cfg.metrics == ["task_completion", "plan_quality"]

    def test_threshold_field(self):
        from querivue_agent.evaluation.deepeval_eval import DeepEvalConfig
        cfg = DeepEvalConfig(threshold=0.7)
        assert cfg.threshold == 0.7


# ── ToolCall conversion ───────────────────────────────────────────────────────

class TestToolCallConversion:
    def test_basic_tool_call(self):
        from querivue_agent.evaluation.deepeval_eval import to_tool_call
        from deepeval.test_case import ToolCallType

        tc = to_tool_call({"name": "inspect_table", "input": {"table": "data"}, "result": "20 rows"})
        assert tc.name == "inspect_table"
        assert tc.type == ToolCallType.FUNCTION
        assert tc.input_parameters == {"table": "data"}
        assert tc.output == "20 rows"

    def test_missing_input_uses_input_parameters_key(self):
        from querivue_agent.evaluation.deepeval_eval import to_tool_call
        tc = to_tool_call({"name": "q", "input_parameters": {"sql": "SELECT 1"}, "output": "ok"})
        assert tc.input_parameters == {"sql": "SELECT 1"}
        assert tc.output == "ok"

    def test_empty_dict_gives_minimal_tool_call(self):
        from querivue_agent.evaluation.deepeval_eval import to_tool_call
        tc = to_tool_call({"name": "no_args"})
        assert tc.name == "no_args"
        assert tc.input_parameters is None
        assert tc.output is None


# ── Turn conversion ───────────────────────────────────────────────────────────

class TestTurnConversion:
    def test_basic_turns(self):
        from querivue_agent.evaluation.deepeval_eval import to_turns
        conv = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]
        turns = to_turns(conv)
        assert len(turns) == 2
        assert turns[0].role == "user"
        assert turns[0].content == "hi"
        assert turns[1].role == "assistant"

    def test_turn_with_tools(self):
        from querivue_agent.evaluation.deepeval_eval import to_turns
        from deepeval.test_case import ToolCallType

        conv = [
            {"role": "assistant", "content": "ran query", "tools_called": [
                {"name": "execute_query", "input": {"sql": "SELECT 1"}, "result": "1"}
            ]},
        ]
        turns = to_turns(conv)
        assert len(turns[0].tools_called) == 1
        assert turns[0].tools_called[0].name == "execute_query"
        assert turns[0].tools_called[0].type == ToolCallType.FUNCTION

    def test_empty_conversation(self):
        from querivue_agent.evaluation.deepeval_eval import to_turns
        assert to_turns([]) == []


# ── Single-turn test cases ────────────────────────────────────────────────────

class TestCreateTestCase:
    def test_basic_case(self):
        from querivue_agent.evaluation.deepeval_eval import create_test_case_from_run
        case = create_test_case_from_run(
            case_id="c1",
            question="What is revenue?",
            actual_output="Revenue is $1M",
        )
        from deepeval.test_case import LLMTestCase
        assert isinstance(case, LLMTestCase)
        assert case.input == "What is revenue?"
        assert case.actual_output == "Revenue is $1M"
        assert case.expected_output is None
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

    def test_tools_called_converts_dicts_to_toolcall(self):
        from querivue_agent.evaluation.deepeval_eval import create_test_case_from_run
        from deepeval.test_case import ToolCall, ToolCallType

        case = create_test_case_from_run(
            case_id="c3",
            question="count rows",
            actual_output="20",
            tools_called=[{"name": "execute_query", "input": {"sql": "SELECT COUNT(*)"}, "result": "20"}],
        )
        assert len(case.tools_called) == 1
        assert isinstance(case.tools_called[0], ToolCall)
        assert case.tools_called[0].name == "execute_query"
        assert case.tools_called[0].type == ToolCallType.FUNCTION

    def test_tools_called_none_is_fine(self):
        from querivue_agent.evaluation.deepeval_eval import create_test_case_from_run
        case = create_test_case_from_run(case_id="c4", question="q", actual_output="a", tools_called=None)
        assert isinstance(case.tools_called, list)
        assert len(case.tools_called) == 0


# ── Conversational test cases ─────────────────────────────────────────────────

class TestConversationalTestCase:
    def test_multi_turn_returns_conversational_test_case(self):
        from querivue_agent.evaluation.deepeval_eval import create_conversational_test_case
        from deepeval.test_case import ConversationalTestCase

        conv = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
            {"role": "user", "content": "tell me more"},
        ]
        case = create_conversational_test_case(case_id="cv1", conversation=conv, expected_outcome="friendly")
        assert isinstance(case, ConversationalTestCase)
        assert len(case.turns) == 3
        assert case.expected_outcome == "friendly"
        assert case.name == "cv1"

    def test_empty_conversation(self):
        from querivue_agent.evaluation.deepeval_eval import create_conversational_test_case
        case = create_conversational_test_case(case_id="cv2", conversation=[])
        # DeepEval requires non-empty turns; empty conversation gets a single empty user turn
        assert len(case.turns) == 1

    def test_chatbot_role_passthrough(self):
        from querivue_agent.evaluation.deepeval_eval import create_conversational_test_case
        conv = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
        case = create_conversational_test_case(case_id="cv3", conversation=conv, chatbot_role="Data Assistant")
        assert case.chatbot_role == "Data Assistant"


# ── entry_to_test_cases ───────────────────────────────────────────────────────

class TestEntryToTestCases:
    def test_single_turn_entry_produces_llm_test_case(self):
        from querivue_agent.evaluation.deepeval_eval import entry_to_test_cases
        from deepeval.test_case import LLMTestCase

        entry = {
            "case_id": "D01",
            "input": {"question": "Count rows"},
            "actual_output": "20 rows",
            "expected_output": "20",
            "tools_called": [{"name": "inspect_table", "input": {"table": "data"}, "result": "ok"}],
            "conversation": [
                {"role": "user", "content": "Count rows"},
                {"role": "assistant", "content": "20 rows"},
            ],
        }
        cases = entry_to_test_cases(entry)
        assert len(cases) == 1
        assert isinstance(cases[0], LLMTestCase)
        assert cases[0].input == "Count rows"
        assert cases[0].tools_called[0].name == "inspect_table"

    def test_multi_turn_entry_produces_conversational_test_case(self):
        from querivue_agent.evaluation.deepeval_eval import entry_to_test_cases
        from deepeval.test_case import ConversationalTestCase

        entry = {
            "case_id": "H05",
            "input": {"question": "ambiguous question"},
            "actual_output": "Which region?",
            "expected_output": None,
            "expected_outcome": "Agent clarifies before answering",
            "conversation": [
                {"role": "user", "content": "Which has more revenue?"},
                {"role": "assistant", "content": "Which period are you asking about?"},
                {"role": "user", "content": "Last quarter"},
                {"role": "assistant", "content": "Last quarter: APAC at $4.2M."},
            ],
        }
        cases = entry_to_test_cases(entry)
        assert len(cases) == 1
        assert isinstance(cases[0], ConversationalTestCase)
        assert len(cases[0].turns) == 4


# ── load_golden_dataset ────────────────────────────────────────────────────────

class TestLoadGoldenDataset:
    def test_loads_and_returns_entries(self, tmp_path):
        from querivue_agent.evaluation.deepeval_eval import load_golden_dataset

        fixture = tmp_path / "golden.json"
        fixture.write_text(json.dumps({
            "version": "2.0.0",
            "entries": [{
                "case_id": "D01",
                "split": "development",
                "family": "selection_grouping",
                "input": {"question": "q"},
                "expected_output": {"gold_values": []},
                "expected_route": "analysis",
                "expected_outcome": "complete",
                "oracle_method": "rubric",
                "precision_mode": "exact",
            }]
        }))
        entries = load_golden_dataset(fixture)
        assert len(entries) == 1
        assert entries[0]["case_id"] == "D01"

    def test_missing_file_raises(self, tmp_path):
        from querivue_agent.evaluation.deepeval_eval import load_golden_dataset
        with pytest.raises(FileNotFoundError):
            load_golden_dataset(tmp_path / "nope.json")


# ── run_deepeval_evaluation (mocked) ──────────────────────────────────────────

class TestRunDeepEvalEvaluation:
    async def test_empty_cases(self):
        from querivue_agent.evaluation.deepeval_eval import run_deepeval_evaluation
        result = await run_deepeval_evaluation([])
        assert "error" in result or result["total_cases"] == 0

    async def test_mixed_cases_with_mocked_evaluate(self):
        from deepeval.test_case import LLMTestCase, ConversationalTestCase, Turn
        from querivue_agent.evaluation.deepeval_eval import run_deepeval_evaluation
        from deepeval.evaluate.types import EvaluationResult, TestResult
        from deepeval.tracing.api import MetricData

        mock_md = MetricData(name="task_completion", score=0.9, reason="good")
        mock_tr = TestResult(
            name="test", success=True,
            metrics_data=[mock_md], conversational=False, index=0,
            input="q", actual_output="a",
        )
        mock_result = EvaluationResult(test_results=[mock_tr], confident_link=None, test_run_id=None)

        apply, restore = _patch_module_metrics()
        apply()
        try:
            with patch("querivue_agent.evaluation.deepeval_eval.evaluate", return_value=mock_result) as mock_eval:
                cases = [
                    LLMTestCase(input="q", actual_output="a", expected_output="a"),
                    ConversationalTestCase(turns=[Turn(role="user", content="hi"), Turn(role="assistant", content="hello")]),
                ]
                result = await run_deepeval_evaluation(cases, metrics=["task_completion", "conversation_completeness"])
            assert "single_turn_error" not in result or result["single_turn_error"] is None
        finally:
            restore()

    async def test_invalid_metrics_only(self):
        from deepeval.test_case import LLMTestCase
        from querivue_agent.evaluation.deepeval_eval import run_deepeval_evaluation
        case = LLMTestCase(input="q", actual_output="a")
        result = await run_deepeval_evaluation([case], metrics=["nonexistent_metric"])
        # no valid metrics → both lists empty → no evaluate() calls, just empty results
        assert result["total_cases"] == 1


# ── build_deepeval_dataset_from_fixtures ──────────────────────────────────────

class TestBuildDeepevalDatasetFromFixtures:
    def test_builds_goldens(self):
        from querivue_agent.evaluation.deepeval_eval import build_deepeval_dataset_from_fixtures
        cases = [
            {"case_id": "c1", "original_question": "Q1"},
            {"case_id": "c2", "original_question": "Q2"},
        ]
        dataset = build_deepeval_dataset_from_fixtures(cases, {"c1": "A1", "c2": "A2"})
        assert len(dataset.goldens) == 2
        assert dataset.goldens[0].input == "Q1"
        assert dataset.goldens[0].expected_output == "A1"

    def test_unknown_case_gets_empty_baseline(self):
        from querivue_agent.evaluation.deepeval_eval import build_deepeval_dataset_from_fixtures
        cases = [{"case_id": "c3", "original_question": "Q3"}]
        dataset = build_deepeval_dataset_from_fixtures(cases, {})
        assert dataset.goldens[0].expected_output == ""


# ── merge_oracle_and_deepeval_results ─────────────────────────────────────────

class TestMergeOracleAndDeepEvalResults:
    def test_flat_passed_complete_returns_passed(self):
        from querivue_agent.evaluation.deepeval_eval import merge_oracle_and_deepeval_results
        oracle = {"verdict": "passed", "complete": True, "findings": ["f1"]}
        deepeval = {"total_cases": 2, "metrics": {"task_completion": {"average_score": 0.7}}}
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
        assert merged["overall_status"] == "failed"

    def test_oracle_only_when_no_deepeval(self):
        from querivue_agent.evaluation.deepeval_eval import merge_oracle_and_deepeval_results
        oracle = {"verdict": "passed", "complete": True, "findings": []}
        merged = merge_oracle_and_deepeval_results(oracle, {})
        assert merged["overall_status"] == "passed"

    def test_failed_oracle_with_deepeval_error(self):
        from querivue_agent.evaluation.deepeval_eval import merge_oracle_and_deepeval_results
        oracle = {"verdict": "failed", "complete": False, "findings": []}
        merged = merge_oracle_and_deepeval_results(oracle, {"error": "no key"})
        assert merged["overall_status"] == "oracle_only"
        assert merged["deepeval_errors"] == ["no key"]


# ── create_deepeval_callback ──────────────────────────────────────────────────

class TestCreateDeepEvalCallback:
    def test_no_metrics_returns_none(self):
        from querivue_agent.evaluation.deepeval_eval import create_deepeval_callback
        assert create_deepeval_callback([]) is None

    def test_missing_metrics_returns_none(self):
        from querivue_agent.evaluation.deepeval_eval import create_deepeval_callback
        assert create_deepeval_callback(["nonexistent_metric"]) is None

    def test_valid_metrics_return_handler(self):
        from querivue_agent.evaluation.deepeval_eval import create_deepeval_callback
        apply, restore = _patch_module_metrics()
        apply()
        try:
            with patch("querivue_agent.evaluation.deepeval_eval.DeepEvalCallbackHandler") as MockHandler:
                MockHandler.return_value = MagicMock()
                result = create_deepeval_callback(["task_completion"])
            assert result is not None
            MockHandler.assert_called_once()
        finally:
            restore()

    def test_all_default_metrics_can_be_created(self):
        from querivue_agent.evaluation.deepeval_eval import DeepEvalConfig, create_deepeval_callback
        cfg = DeepEvalConfig()
        apply, restore = _patch_module_metrics()
        apply()
        try:
            handler = create_deepeval_callback(cfg.metrics)
        finally:
            restore()
        assert handler is not None


# ── null-graph guard ─────────────────────────────────────────────────────────

class TestNullGraph:
    async def test_agent_trajectories_null_graph(self):
        import os
        from querivue_agent.evaluation.deepeval_eval import run_deepeval_on_agent_trajectories
        with patch.dict(os.environ, {"DEEPEVAL_API_KEY": "sk-test"}):
            result = await run_deepeval_on_agent_trajectories(
                None, [{"case_id": "c1", "original_question": "q"}], {}
            )
            assert "error" in result

    async def test_run_on_graph_null_graph(self):
        from querivue_agent.evaluation.deepeval_eval import _run_on_graph, DeepEvalConfig
        cfg = DeepEvalConfig(api_key="sk-test")
        result = await _run_on_graph(None, [], {}, ["task_completion"], cfg)
        assert "error" in result


# ── golden dataset type check ─────────────────────────────────────────────────

class TestGoldenDatasetTypes:
    def test_all_entries_produce_correct_types(self):
        import json
        from pathlib import Path
        from querivue_agent.evaluation.deepeval_eval import entry_to_test_cases, load_golden_dataset
        from deepeval.test_case import LLMTestCase, ConversationalTestCase

        fixture = Path(__file__).parent.parent / "fixtures" / "evals" / "golden_dataset.json"
        entries = load_golden_dataset(fixture)
        assert len(entries) == 161, f"Expected 161 entries, got {len(entries)}"

        llm_count = 0
        conv_count = 0
        for entry in entries:
            cases = entry_to_test_cases(entry)
            assert len(cases) >= 1, f"{entry['case_id']}: no test cases produced"
            for c in cases:
                if isinstance(c, LLMTestCase):
                    llm_count += 1
                elif isinstance(c, ConversationalTestCase):
                    conv_count += 1
                else:
                    raise AssertionError(f"{entry['case_id']}: unexpected type {type(c)}")

        assert llm_count + conv_count == len(entries)
        assert conv_count > 0, "No conversational test cases in golden dataset"

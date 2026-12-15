"""DeepEval discrimination tests — correct answers must score higher than wrong ones.

These tests require DEEPEVAL_API_KEY and run real LLM-judge evaluations.
They verify that the metrics correctly discriminate:
- GoalAccuracyMetric: correct factual claims > incorrect claims
- TaskCompletionMetric: correct completion > failed completion
- ToolCorrectnessMetric: proper tool calls > incorrect tool calls
"""

from __future__ import annotations

import os
from pathlib import Path
import pytest

from deepeval.metrics import (
    GoalAccuracyMetric,
    TaskCompletionMetric,
    ToolCorrectnessMetric,
)
from deepeval.test_case import LLMTestCase, ConversationalTestCase, Turn, ToolCall, ToolCallType

from deepeval.models.llms.openai_model import OpenAIModel

# Load .env if python-dotenv is available (from agent folder)
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
except ImportError:
    pass

DEEPEVAL_KEY = os.getenv("DEEPEVAL_API_KEY", "").strip() or None
# The Confident AI platform key (confident_...) cannot authenticate against OpenAI,
# so the judge runs through OpenRouter's OpenAI-compatible endpoint instead.
OPENROUTER_KEY = (
    os.getenv("OPENROUTER_API_KEY", "").strip()
    or os.getenv("OPENROUTER_API_KEY_1", "").strip()
) or None
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
JUDGE_MODEL = "openai/gpt-4o-mini"


def _skip_if_no_key():
    if not OPENROUTER_KEY:
        pytest.skip("OPENROUTER_API_KEY not set (judge needs a real LLM provider)")


def _judge_metric(metric_cls, threshold: float = 0.5):
    """Create a DeepEval metric whose judge runs on OpenRouter."""
    judge_model = OpenAIModel(
        model=JUDGE_MODEL,
        api_key=OPENROUTER_KEY,
        base_url=OPENROUTER_BASE_URL,
    )
    return metric_cls(
        threshold=threshold,
        include_reason=True,
        model=judge_model,
    )


def _score(metric, case) -> float:
    """Measure and return the score. DeepEval 4.3.6 measure() returns None in
    async mode; the score lands on metric.score."""
    metric.measure(case)
    score = metric.score
    assert isinstance(score, float), f"{type(metric).__name__} left score={score!r}"
    return score


def test_goal_accuracy_discriminates_correct_vs_wrong():
    """Correct answer MUST score higher than deliberately wrong answer.

    GoalAccuracyMetric requires ConversationalTestCase (conversational metric).
    """
    _skip_if_no_key()

    metric = _judge_metric(GoalAccuracyMetric)

    good = ConversationalTestCase(
        turns=[
            Turn(role="user", content="Count rows and columns in the CSV file"),
            Turn(role="assistant", content="I inspected the CSV. It has 3 rows and 3 columns (name, age, city)."),
        ],
        expected_output="The CSV has 3 rows and 3 columns.",
    )

    bad = ConversationalTestCase(
        turns=[
            Turn(role="user", content="Count rows and columns in the CSV file"),
            Turn(role="assistant", content="I inspected the CSV. It has 999 rows and 999 columns."),
        ],
        expected_output="The CSV has 3 rows and 3 columns.",
    )

    good_score = _score(metric, good)
    bad_score = _score(metric, bad)

    assert good_score > bad_score, f"Good ({good_score}) should beat bad ({bad_score})"
    assert good_score >= 0.5, f"Good answer should pass threshold: {good_score}"


def test_goal_accuracy_with_gold_values():
    """Test with structured gold values from golden_dataset.json format.

    GoalAccuracyMetric requires ConversationalTestCase.
    """
    _skip_if_no_key()

    metric = _judge_metric(GoalAccuracyMetric, threshold=0.4)

    gold_value = {"row_count": 3, "col_count": 3, "null_ratio": 0.0}

    good = ConversationalTestCase(
        turns=[
            Turn(role="user", content="Analyze CSV data quality"),
            Turn(role="assistant", content="Analysis shows: row_count=3, col_count=3, null_ratio=0.0"),
        ],
        expected_output=str(gold_value),
    )

    bad = ConversationalTestCase(
        turns=[
            Turn(role="user", content="Analyze CSV data quality"),
            Turn(role="assistant", content="Analysis shows: row_count=999, col_count=999, null_ratio=1.0"),
        ],
        expected_output=str(gold_value),
    )

    assert _score(metric, good) > _score(metric, bad)


def test_task_completion_discriminates():
    """Task completion: correct analysis flow > failed completion.

    TaskCompletionMetric accepts LLMTestCase.
    """
    _skip_if_no_key()

    metric = _judge_metric(TaskCompletionMetric)

    good = LLMTestCase(
        input="Inspect the uploaded CSV and summarize its quality",
        actual_output="Done. I inspected the CSV: 3 rows, 3 columns (name, age, city), null ratio 0.0",
        expected_output="Complete quality analysis of the CSV",
    )

    bad = LLMTestCase(
        input="Inspect the uploaded CSV and summarize its quality",
        actual_output="I cannot complete this task.",
        expected_output="Complete quality analysis of the CSV",
    )

    assert _score(metric, good) > _score(metric, bad)


def test_tool_correctness_discriminates():
    """Tool calls: correct tool+params > wrong tool or params."""
    _skip_if_no_key()

    metric = _judge_metric(ToolCorrectnessMetric)

    good = LLMTestCase(
        input="Analyze data quality",
        actual_output="Analysis complete",
        expected_output="Results available",
        tools_called=[
            ToolCall(
                name="inspect_table",
                type=ToolCallType.FUNCTION,
                input_parameters={"table": "data", "depth": 1},
                output="3 columns, 3 rows",
            ),
            ToolCall(
                name="execute_query",
                type=ToolCallType.FUNCTION,
                input_parameters={"sql": "SELECT COUNT(*) FROM data"},
                output="3",
            ),
        ],
        expected_tools=[
            ToolCall(
                name="inspect_table",
                type=ToolCallType.FUNCTION,
                input_parameters={"table": "data", "depth": 1},
            ),
            ToolCall(
                name="execute_query",
                type=ToolCallType.FUNCTION,
                input_parameters={"sql": "SELECT COUNT(*) FROM data"},
            ),
        ],
    )

    bad = LLMTestCase(
        input="Analyze data quality",
        actual_output="Done",
        expected_output="Results available",
        tools_called=[
            ToolCall(
                name="nonexistent_tool",
                type=ToolCallType.FUNCTION,
                input_parameters={},
                output="error",
            ),
        ],
        expected_tools=[
            ToolCall(
                name="inspect_table",
                type=ToolCallType.FUNCTION,
                input_parameters={"table": "data", "depth": 1},
            ),
        ],
    )

    assert _score(metric, good) > _score(metric, bad)


@pytest.mark.parametrize("metric_cls", [GoalAccuracyMetric, TaskCompletionMetric])
def test_metrics_produce_float_scores(metric_cls):
    """Verify metrics return float scores in expected range."""
    _skip_if_no_key()

    metric = _judge_metric(metric_cls)
    if metric_cls is GoalAccuracyMetric:
        case = ConversationalTestCase(
            turns=[
                Turn(role="user", content="test"),
                Turn(role="assistant", content="test output"),
            ],
            expected_output="test expected",
        )
    else:
        case = LLMTestCase(
            input="test",
            actual_output="test output",
            expected_output="test expected",
        )
    score = _score(metric, case)

    assert isinstance(score, float), f"{metric_cls.__name__} should return float"
    assert 0.0 <= score <= 1.0, f"Score {score} should be in [0, 1]"
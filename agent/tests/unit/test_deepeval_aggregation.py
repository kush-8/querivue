"""Tests for per-case and suite-level DeepEval score aggregation."""

from __future__ import annotations

import json
from pathlib import Path

from querivue_agent.contracts.evaluation import (
    CaseEvaluation,
    CostBreakdown,
    OracleResult,
)
from querivue_agent.evaluation.runner import (
    _aggregate_suite_deepeval_scores,
    _emit_progress_event,
    _pretty_print_score,
    _make_metrics_scores,
)


def _oracle(case_id: str) -> OracleResult:
    return OracleResult(
        case_id=case_id,
        verdict="passed",
        checked_obligations=["o1"],
        missing_obligations=[],
        findings=[],
        actual_values=[],
        expected_values=[],
        checked_events=[],
        complete=True,
        oracle_hash="0" * 64,
        diagnostic_ref=None,
    )


def _case(case_id: str, scores: dict | None) -> CaseEvaluation:
    return CaseEvaluation(
        case_id=case_id,
        repetition=1,
        status="completed",
        run_id=None,
        terminal_class="correct_complete",
        oracle=_oracle(case_id),
        route="analysis",
        review=None,
        input_tokens=100,
        output_tokens=50,
        active_milliseconds=1000,
        wall_milliseconds=2000,
        costs=CostBreakdown(
            model="0", judge="0", sandbox="0", storage="0", validator="0", total="0"
        ),
        events=["completed"],
        deepeval_scores=scores,
    )


def test_aggregate_none_when_no_scores():
    assert _aggregate_suite_deepeval_scores([_case("D01", None)]) is None


def test_aggregate_skips_null_scores():
    results = [
        _case("D01", {"task_completion": {"score": 0.8, "reason": "ok"}}),
        _case("D02", {"task_completion": {"score": None, "reason": None}}),
    ]
    suite = _aggregate_suite_deepeval_scores(results)
    assert suite is not None
    metric = suite["metrics"]["task_completion"]
    assert metric["scored"] == 1
    assert metric["mean_score"] == 0.8


def test_aggregate_means_across_cases():
    results = [
        _case("D01", {"task_completion": {"score": 0.6, "reason": "ok"}}),
        _case("D02", {"task_completion": {"score": 0.8, "reason": "ok"}}),
    ]
    suite = _aggregate_suite_deepeval_scores(results)
    metric = suite["metrics"]["task_completion"]
    assert metric["scored"] == 2
    assert metric["mean_score"] == 0.7


def test_aggregate_keeps_metrics_independent():
    results = [
        _case(
            "D01",
            {
                "task_completion": {"score": 0.9, "reason": "ok"},
                "goal_accuracy": {"score": 0.4, "reason": "weak"},
            },
        ),
    ]
    suite = _aggregate_suite_deepeval_scores(results)
    assert suite["metrics"]["task_completion"]["mean_score"] == 0.9
    assert suite["metrics"]["goal_accuracy"]["mean_score"] == 0.4


def test_aggregate_empty_list():
    assert _aggregate_suite_deepeval_scores([]) is None


# ── Progress event emission tests ────────────────────────────────────────────────

class TestEmitProgressEvent:
    def test_emits_json_to_stderr(self, tmp_path, capsys):
        """Progress events should be emitted as JSON to stderr."""
        event_path = tmp_path / "events.jsonl"

        _emit_progress_event(
            "test-suite", "D01", 1, "metric_start",
            {"metric_name": "task_completion", "question": "test question"},
            event_path,
        )

        captured = capsys.readouterr()
        event = json.loads(captured.err.strip())

        assert event["schema_version"] == "1.0"
        assert event["suite_id"] == "test-suite"
        assert event["case_id"] == "D01"
        assert event["repetition"] == 1
        assert event["event_type"] == "metric_start"
        assert event["payload"]["metric_name"] == "task_completion"

    def test_appends_to_events_file(self, tmp_path):
        """Events should be appended to events.jsonl file."""
        event_path = tmp_path / "events.jsonl"

        _emit_progress_event(
            "suite-1", "D01", 1, "metric_start",
            {"metric_name": "task_completion"},
            event_path,
        )

        assert event_path.exists()
        content = event_path.read_text().strip().split("\n")
        assert len(content) == 1
        event = json.loads(content[0])
        assert event["suite_id"] == "suite-1"

    def test_multiple_events_append(self, tmp_path):
        """Multiple events should append to the same file."""
        event_path = tmp_path / "events.jsonl"

        _emit_progress_event("s1", "c1", 1, "event1", {"data": "a"}, event_path)
        _emit_progress_event("s1", "c1", 1, "event2", {"data": "b"}, event_path)
        _emit_progress_event("s1", "c1", 1, "event3", {"data": "c"}, event_path)

        lines = event_path.read_text().strip().split("\n")
        assert len(lines) == 3
        events = [json.loads(line) for line in lines]
        assert events[0]["payload"]["data"] == "a"
        assert events[1]["payload"]["data"] == "b"
        assert events[2]["payload"]["data"] == "c"

    def test_without_event_path_no_file_created(self, tmp_path):
        """When event_path is None, no file should be created."""
        _emit_progress_event(
            "suite-1", "D01", 1, "metric_result",
            {"metric_name": "task_completion", "score": 0.85},
            None,  # No event_path
        )

        assert not (tmp_path / "events.jsonl").exists()


class TestPrettyPrintScore:
    def test_prints_score_with_reason(self, capsys):
        """Pretty print should show metric name, score, reason, elapsed."""
        _pretty_print_score("task_completion", 0.875, "Good completion", 1.5)

        captured = capsys.readouterr()
        assert "task_completion:" in captured.out
        assert "0.875" in captured.out
        assert "Good completion" in captured.out
        assert "1.50s" in captured.out

    def test_prints_n_a_for_none_score(self, capsys):
        """None score should print as N/A."""
        _pretty_print_score("task_completion", None, None, 0.5)

        captured = capsys.readouterr()
        assert "task_completion: N/A" in captured.out

    def test_prints_without_reason(self, capsys):
        """Should work without a reason."""
        _pretty_print_score("goal_accuracy", 0.75, None, 2.0)

        captured = capsys.readouterr()
        assert "goal_accuracy: 0.750" in captured.out
        assert "2.00s" in captured.out


class TestMakeMetricsScores:
    def test_returns_scores_dict_without_api_key(self, tmp_path, capsys, monkeypatch):
        """Without API key, should return dict with None scores for all metrics."""
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        monkeypatch.delenv("OPENROUTER_API_KEY_1", raising=False)

        class SimpleCase:
            case_id = "D01"
            original_question = "Test question"

        case = SimpleCase()

        scores = _make_metrics_scores(
            case,
            {"obligations": {}, "route": "analysis"},
            suite_id="test-suite",
            event_path=None,
            emit_progress=False,
        )

        # All metrics should have None scores without API key
        expected_metrics = [
            "task_completion", "goal_accuracy", "tool_correctness",
            "argument_correctness", "conversation_completeness", "turn_relevancy",
            "knowledge_retention", "role_adherence",
        ]
        for metric in expected_metrics:
            assert metric in scores
            assert scores[metric]["score"] is None

    def test_returns_none_scores_without_api_key_but_still_emits_progress_header(self, tmp_path, capsys, monkeypatch):
        """Without API key, returns None scores but emits progress header to stdout."""
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        monkeypatch.delenv("OPENROUTER_API_KEY_1", raising=False)

        class SimpleCase:
            case_id = "D01"
            original_question = "Test question"

        case = SimpleCase()
        event_path = tmp_path / "events.jsonl"

        scores = _make_metrics_scores(
            case,
            {"obligations": {}, "route": "analysis"},
            suite_id="test-suite",
            event_path=event_path,
            emit_progress=True,
        )

        # Should print progress header to stdout
        captured = capsys.readouterr()
        assert "Scoring D01" in captured.out

        # Should return all None scores when no API key
        for metric in scores.values():
            assert metric["score"] is None
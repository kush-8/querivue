"""Real agent graph evaluation test — full live execution through the runner.

Requires ALL keys + Docker:
- OPENROUTER_API_KEY_1 (judge + model provider)
- E2B_API_KEY (sandbox)
- Docker daemon

The test runs golden case D01 through `_run_live_case` (full agent graph:
real LLM, real SQL, real tools) and checks the run produces a state to score.

Run with:  python -m pytest tests/live/test_real_agent_evaluation.py -m "live and eval"
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

# Load agent/.env into the pytest process
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
except ImportError:
    pass

LIVE_DEPS = ["OPENROUTER_API_KEY_1", "E2B_API_KEY"]

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "evals"


def _docker_running() -> bool:
    try:
        import docker

        docker.from_env().containers.list()
        return True
    except Exception:
        return False


def _live_ready() -> bool:
    if not all(os.getenv(k) for k in LIVE_DEPS):
        return False
    return _docker_running()


def _load_case(case_id: str):
    from querivue_agent.contracts.evaluation import FixtureCase

    manifest_path = FIXTURES / "expanded_manifest.json"
    if not manifest_path.exists():
        manifest_path = FIXTURES / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    entry = next(m for m in manifest if m["case_id"] == case_id)
    return FixtureCase(**entry)


# The standing task verifies the full pipeline end-to-end across all cases in the expanded manifest.
# Load all case IDs from expanded_manifest.json
def _load_all_case_ids():
    expanded_path = FIXTURES / "expanded_manifest.json"
    if not expanded_path.exists():
        return ["D01", "D03", "D05"]  # fallback
    manifest = json.loads(expanded_path.read_text())
    return [m["case_id"] for m in manifest if m.get("split") == "development"]

LIVE_CASE_IDS = _load_all_case_ids()


@pytest.mark.live
@pytest.mark.eval
@pytest.mark.skipif(not _live_ready(), reason="Live evaluation needs OPENROUTER_API_KEY_1, E2B_API_KEY and Docker")
@pytest.mark.asyncio
@pytest.mark.parametrize("case_id", LIVE_CASE_IDS)
async def test_live_case_runs_through_runner(tmp_path, case_id):
    """Full agent graph on a live case via the runner's live path."""
    from querivue_agent.evaluation.runner import _run_live_case, build_baseline

    case = _load_case(case_id)
    baseline = build_baseline(case, tmp_path)
    actual_output = await _run_live_case(case, baseline, tmp_path)

    assert actual_output, f"{case_id} returned nothing"
    assert "obligations" in actual_output
    assert "route" in actual_output
    # The run must produce something scorable — either obligations filled or an event trail
    has_output = bool(actual_output.get("obligations"))
    has_events = bool(actual_output.get("events"))
    assert has_output or has_events, f"{case_id}: no obligations or events: {actual_output}"
    # Non-zero token counts prove at least one real model call was made
    assert actual_output.get("input_tokens", 0) > 0, f"{case_id}: no input tokens: {actual_output}"
    assert actual_output.get("output_tokens", 0) > 0, f"{case_id}: no output tokens: {actual_output}"
    # The runner seeds a real strict catalog into the run state, so the supervisor
    # takes the pure-catalog SQL route (catalog[0].table_id -> sql specialist) and
    # the full chain fires counted calls: supervisor, sql specialist, answer,
    # reviewer. Multiple non-zero-token invocations prove the whole pipeline ran.
    assert actual_output.get("model_call_count", 0) >= 4, (
        f"{case_id}: expected full pipeline (>=4 counted model calls, reviewer included), "
        f"got {actual_output.get('model_call_count')}: {actual_output}"
    )
    # The live path now persists the trace locally and fires the optional
    # LangSmith export (save() swallows export errors, so a bad key can't fail
    # the run). trace_saved proves save() ran in the live path; the flag shows
    # whether the redacted exporter is actually enabled.
    assert actual_output.get("trace_saved") is True, (
        f"{case_id}: trace was not persisted in the live path: "
        f"trace_saved={actual_output.get('trace_saved')}"
    )
    assert "langsmith_export_enabled" in actual_output, (
        f"{case_id}: langsmith export status not surfaced: {actual_output}"
    )
    # When the redacted exporter is enabled, this run must have actually posted
    # trace events to LangSmith — a silent no-op (bad/rotated key) must fail.
    if actual_output.get("langsmith_export_enabled"):
        assert actual_output.get("langsmith_exported_events", 0) >= 1, (
            f"{case_id}: LangSmith export is enabled but 0 events were posted "
            f"(silent no-op, e.g. bad key): langsmith_exported_events="
            f"{actual_output.get('langsmith_exported_events')}"
        )

    # Always print per-case DeepEval scores (embedded by runner.py) for live monitoring
    deepeval_scores = actual_output.get("deepeval_scores")
    if deepeval_scores:
        print(f"  deepeval_scores: {deepeval_scores}")

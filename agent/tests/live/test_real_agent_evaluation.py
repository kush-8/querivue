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


def _load_case_d01():
    from querivue_agent.contracts.evaluation import FixtureCase

    manifest = json.loads((FIXTURES / "manifest.json").read_text())
    d01 = next(m for m in manifest if m["case_id"] == "D01")
    return FixtureCase(**d01)


@pytest.mark.live
@pytest.mark.eval
@pytest.mark.skipif(not _live_ready(), reason="Live evaluation needs OPENROUTER_API_KEY_1, E2B_API_KEY and Docker")
@pytest.mark.asyncio
async def test_live_case_d01_runs_through_runner(tmp_path):
    """Full agent graph on D01 via the runner's live path."""
    from querivue_agent.evaluation.runner import _run_live_case, build_baseline

    case = _load_case_d01()
    baseline = build_baseline(case, tmp_path)
    actual_output = await _run_live_case(case, baseline, tmp_path)

    assert actual_output, "live case returned nothing"
    assert "obligations" in actual_output
    assert "route" in actual_output
    # The run must produce something scorable — either obligations filled or an event trail
    has_output = bool(actual_output.get("obligations"))
    has_events = bool(actual_output.get("events"))
    assert has_output or has_events, f"no obligations or events: {actual_output}"
    # Non-zero token counts prove at least one real model call was made
    assert actual_output.get("input_tokens", 0) > 0, f"no input tokens recorded: {actual_output}"
    assert actual_output.get("output_tokens", 0) > 0, f"no output tokens recorded: {actual_output}"

"""Evaluation module for T18 frozen comparisons and independent oracles."""

from .runner import run_suite, load_manifest, load_gates
from .baseline import build_baseline, save_baseline, load_baseline, verify_baseline
from .oracle import oracle, IndependentOracle, verify_obligation_coverage, compute_oracle_hash, compute_rubric_hash
from .deepeval_eval import (
    DeepEvalConfig,
    create_deepeval_callback,
    create_test_case_from_run,
    run_deepeval_evaluation,
    build_deepeval_dataset_from_fixtures,
    run_deepeval_on_agent_trajectories,
    run_deepeval_on_specialist,
    run_deepeval_integration,
    merge_oracle_and_deepeval_results,
)

__all__ = [
    "run_suite",
    "build_baseline",
    "load_manifest",
    "load_gates",
    "save_baseline",
    "load_baseline",
    "verify_baseline",
    "oracle",
    "IndependentOracle",
    "verify_obligation_coverage",
    "compute_oracle_hash",
    "compute_rubric_hash",
    "DeepEvalConfig",
    "create_deepeval_callback",
    "create_test_case_from_run",
    "run_deepeval_evaluation",
    "build_deepeval_dataset_from_fixtures",
    "run_deepeval_on_agent_trajectories",
    "run_deepeval_on_specialist",
    "run_deepeval_integration",
    "merge_oracle_and_deepeval_results",
]
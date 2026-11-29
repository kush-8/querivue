"""Evaluation module for T18 frozen comparisons and independent oracles."""

from .runner import run_suite, load_manifest, load_gates
from .baseline import build_baseline, save_baseline, load_baseline, verify_baseline
from .oracle import oracle, IndependentOracle, verify_obligation_coverage, compute_oracle_hash, compute_rubric_hash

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
]
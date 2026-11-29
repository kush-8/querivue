"""Independent oracle for T18 frozen comparisons."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from querivue_agent.contracts.evaluation import (
    FixtureCase,
    OracleResult,
    OracleSpecification,
    GoldValue,
    PrecisionPolicy,
    FixtureObligation,
    NonblankString,
    Hash64,
    CanonicalUUID,
)
from querivue_agent.contracts.common import TimestampText
from querivue_agent.contracts.values import CanonicalUUID as ValuesCanonicalUUID


class IndependentOracle:
    """Independent oracle that verifies system output against frozen gold standard.

    The oracle is completely independent of the system under test.
    It only knows the fixture case and the gold standard (oracle_spec).
    """

    def __init__(self, case: FixtureCase):
        self.case = case
        self.oracle_spec = case.oracle
        self.obligations = {o.key: o for o in case.obligations}

    def verify(self, actual_output: dict[str, Any]) -> OracleResult:
        """Run oracle verification against actual system output.

        Args:
            actual_output: The output produced by the system under test.
                         Should contain 'obligations' mapping key -> value.

        Returns:
            OracleResult with verdict, findings, and comparison details.
        """
        checked_obligations = []
        missing_obligations = []
        findings = []
        actual_values = []
        expected_values = []

        actual_obligations = actual_output.get("obligations", {})

        for obligation_key, obligation in self.obligations.items():
            if obligation_key in actual_obligations:
                checked_obligations.append(obligation_key)
                actual_data = actual_obligations[obligation_key]
                expected_data = self._get_expected_value(obligation_key)

                match = self._compare_values(actual_data, expected_data, self.oracle_spec.precision)

                if not match:
                    findings.append(
                        f"Obligation '{obligation_key}': "
                        f"actual={actual_data!r} != expected={expected_data!r}"
                    )
                    unit = self._get_unit(obligation_key)
                    actual_values.append({
                        "key": obligation_key,
                        "value": actual_data,
                        "unit": unit,
                    })
                    expected_values.append({
                        "key": obligation_key,
                        "value": expected_data,
                        "unit": unit,
                    })
            else:
                missing_obligations.append(obligation_key)
                findings.append(f"Obligation '{obligation_key}' missing from output")
                expected_data = self._get_expected_value(obligation_key)
                if expected_data is not None:
                    unit = self._get_unit(obligation_key)
                    expected_values.append({
                        "key": obligation_key,
                        "value": expected_data,
                        "unit": unit,
                    })

        complete = len(missing_obligations) == 0 and len(findings) == 0
        verdict = "passed" if complete else "failed"

        return OracleResult(
            case_id=self.case.case_id,
            verdict=verdict,
            checked_obligations=checked_obligations,
            missing_obligations=missing_obligations,
            findings=findings,
            actual_values=actual_values,
            expected_values=expected_values,
            checked_events=actual_output.get("checked_events", []),
            complete=complete,
            oracle_hash=self._compute_oracle_hash(),
            diagnostic_ref=None,
        )

    def _get_unit(self, key: str) -> str:
        """Extract unit for a key from oracle gold standard."""
        for gv in self.oracle_spec.gold_values:
            if gv.key == key:
                return gv.unit or ""
        if self.oracle_spec.gold_table:
            for col in self.oracle_spec.gold_table.columns:
                if col.name == key:
                    return col.unit or ""
        return ""

    def _get_expected_value(self, key: str) -> Any:
        """Extract expected value for a key from oracle gold standard."""
        # First check gold_values
        for gv in self.oracle_spec.gold_values:
            if gv.key == key:
                return gv.value

        # Then check gold_table rows
        if self.oracle_spec.gold_table:
            for row in self.oracle_spec.gold_table.rows:
                if row.get(key) is not None:
                    return row[key]

        return None

    def _extract_numeric_value(self, val: Any) -> float | None:
        """Extract numeric value from a TypedScalar dict or model."""
        if isinstance(val, dict) and "value" in val:
            return float(val["value"])
        if isinstance(val, (int, float)):
            return float(val)
        try:
            return float(val)
        except (ValueError, TypeError):
            return None

    def _compare_values(self, actual: Any, expected: Any, precision: PrecisionPolicy) -> bool:
        """Compare actual vs expected using precision policy."""
        if expected is None:
            return actual is None

        # Normalize expected if it's a TypedScalar model (has model_dump)
        if hasattr(expected, "model_dump"):
            expected = expected.model_dump(mode="json")

        # Normalize actual if it's a TypedScalar model (has model_dump)
        if hasattr(actual, "model_dump"):
            actual = actual.model_dump(mode="json")

        if precision.mode == "exact":
            return actual == expected

        elif precision.mode == "decimal_places":
            places = precision.decimal_places or 0
            try:
                actual_f = self._extract_numeric_value(actual)
                expected_f = self._extract_numeric_value(expected)
                if actual_f is None or expected_f is None:
                    return actual == expected
                return round(actual_f, places) == round(expected_f, places)
            except (ValueError, TypeError):
                return actual == expected

        elif precision.mode == "tolerance":
            try:
                actual_f = self._extract_numeric_value(actual)
                expected_f = self._extract_numeric_value(expected)
                if actual_f is None or expected_f is None:
                    return actual == expected

                if precision.absolute_tolerance:
                    tol = float(precision.absolute_tolerance.value)
                    return abs(actual_f - expected_f) <= tol

                if precision.relative_tolerance and expected_f != 0:
                    tol = float(precision.relative_tolerance.value)
                    return abs(actual_f - expected_f) / abs(expected_f) <= tol

                return actual_f == expected_f
            except (ValueError, TypeError):
                return actual == expected

        return False

    def _compute_oracle_hash(self) -> Hash64:
        """Compute deterministic hash of oracle specification."""
        spec_dict = self.oracle_spec.model_dump(mode="json")
        # Remove any non-deterministic fields
        for field in ["oracle_hash", "rubric_hash"]:
            spec_dict.pop(field, None)
        data = json.dumps(spec_dict, separators=(",", ":"), sort_keys=True)
        return Hash64(hashlib.sha256(data.encode("utf-8")).hexdigest()[:64])


def oracle(case: FixtureCase, actual_output: dict[str, Any]) -> OracleResult:
    """Convenience function to run oracle verification.

    This is the main entry point for independent oracle verification.
    """
    independent_oracle = IndependentOracle(case)
    return independent_oracle.verify(actual_output)


def verify_obligation_coverage(case: FixtureCase, actual_output: dict[str, Any]) -> dict[str, Any]:
    """Verify that all obligations are covered in actual output."""
    actual_obligations = set(actual_output.get("obligations", {}).keys())
    expected_obligations = {o.key for o in case.obligations}

    covered = actual_obligations & expected_obligations
    missing = expected_obligations - actual_obligations
    extra = actual_obligations - expected_obligations

    return {
        "coverage": len(covered) / len(expected_obligations) if expected_obligations else 1.0,
        "covered": list(covered),
        "missing": list(missing),
        "extra": list(extra),
    }


def compute_oracle_hash(oracle_spec: OracleSpecification) -> Hash64:
    """Compute deterministic hash of oracle specification."""
    spec_dict = oracle_spec.model_dump(mode="json")
    for field in ["oracle_hash", "rubric_hash"]:
        spec_dict.pop(field, None)
    data = json.dumps(spec_dict, separators=(",", ":"), sort_keys=True)
    return Hash64(hashlib.sha256(data.encode("utf-8")).hexdigest()[:64])


def compute_rubric_hash(rubric: list[str]) -> Hash64:
    """Compute deterministic hash of rubric."""
    data = json.dumps(rubric, separators=(",", ":"), sort_keys=True)
    return Hash64(hashlib.sha256(data.encode("utf-8")).hexdigest()[:64])


def load_oracle_spec(oracle_path: Path) -> OracleSpecification:
    """Load oracle specification from file."""
    with open(oracle_path, "r") as f:
        data = json.load(f)
    return OracleSpecification.model_validate(data)


def save_oracle_spec(spec: OracleSpecification, output_path: Path) -> None:
    """Save oracle specification to file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        f.write(spec.model_dump_json(indent=2))


# Oracle spec builder helpers for creating gold standards

def build_oracle_spec(
    precision: PrecisionPolicy,
    gold_values: list[GoldValue],
    gold_table: dict[str, Any] | None = None,
    rubric: list[str] | None = None,
) -> OracleSpecification:
    """Build oracle specification from components."""
    rubric_hash = compute_rubric_hash(rubric) if rubric else Hash64("0" * 64)

    return OracleSpecification(
        precision=precision,
        gold_values=gold_values,
        gold_table=gold_table,
        rubric=rubric or [],
        rubric_hash=rubric_hash,
        oracle_hash=Hash64("0" * 64),  # Will be computed after
    )
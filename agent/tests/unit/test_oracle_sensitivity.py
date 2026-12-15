"""Deterministic Oracle gate sensitivity tests — no keys, no LLM.

The Oracle gate is the only always-on, fully deterministic layer: it must
discriminate correct from wrong obligations with certainty. These tests prove
that sensitivity holds for each precision mode.

The oracle (IndependentOracle) reads only ``case.case_id``,
``case.obligations`` (by key) and ``case.oracle`` — so a lightweight stub case
plus a real ``OracleSpecification`` is all that's needed; no full strict
``FixtureCase`` with sources/hashes.
"""

from __future__ import annotations

from querivue_agent.contracts.evaluation import GoldValue, OracleSpecification, PrecisionPolicy
from querivue_agent.contracts.values import Float64Scalar, Int64Scalar
from querivue_agent.evaluation.oracle import IndependentOracle, oracle


class _StubObligation:
    def __init__(self, key: str) -> None:
        self.key = key


class _StubCase:
    """Minimal stand-in exposing the fields the oracle actually reads."""

    def __init__(self, case_id: str, obligations: list[str], spec: OracleSpecification) -> None:
        self.case_id = case_id
        self.obligations = [_StubObligation(key) for key in obligations]
        self.oracle = spec


def _spec(
    precision: PrecisionPolicy,
    gold: list[tuple[str, "Int64Scalar | Float64Scalar", str | None]],
) -> OracleSpecification:
    return OracleSpecification(
        method="rubric",
        implementation_ref=None,
        gold_values=[GoldValue(key=k, value=v, unit=u) for k, v, u in gold],
        gold_table=None,
        precision=precision,
        coverage="unit-sensitivity",
        rubric=["obligations reconcile to frozen gold values"],
    )


_EXACT = PrecisionPolicy(
    mode="exact",
    decimal_places=None,
    absolute_tolerance=None,
    relative_tolerance=None,
    rounding_mode="half_even",
)


def _norm(int_value: int) -> dict:
    """Exact-mode actual value: JSON form the oracle normalizes expected to."""
    return {"kind": "int64", "value": str(int_value)}


def test_correct_obligations_pass():
    spec = _spec(_EXACT, [("row_count", Int64Scalar(kind="int64", value="3"), None)])
    case = _StubCase("D01", ["row_count"], spec)
    result = oracle(case, {"obligations": {"row_count": _norm(3)}, "checked_events": []})
    assert result.verdict == "passed"
    assert result.complete is True
    assert result.findings == []
    assert result.checked_obligations == ["row_count"]


def test_wrong_value_fails_with_named_finding():
    spec = _spec(_EXACT, [("row_count", Int64Scalar(kind="int64", value="3"), None)])
    case = _StubCase("D01", ["row_count"], spec)
    result = oracle(case, {"obligations": {"row_count": _norm(999)}, "checked_events": []})
    assert result.verdict == "failed"
    assert result.complete is False
    assert any("row_count" in finding for finding in result.findings)
    # The mismatch is captured on both sides of the comparison.
    assert result.actual_values[0].value.value == "999"
    assert result.expected_values[0].value.value == "3"


def test_missing_obligation_fails():
    spec = _spec(
        _EXACT,
        [("row_count", Int64Scalar(kind="int64", value="3"), None),
         ("col_count", Int64Scalar(kind="int64", value="3"), None)],
    )
    case = _StubCase("D01", ["row_count", "col_count"], spec)
    result = oracle(case, {"obligations": {"row_count": _norm(3)}, "checked_events": []})
    assert result.verdict == "failed"
    assert "col_count" in result.missing_obligations
    assert any("col_count" in finding for finding in result.findings)


def test_decimal_places_mode_discriminates():
    policy = PrecisionPolicy(
        mode="decimal_places",
        decimal_places=1,
        absolute_tolerance=None,
        relative_tolerance=None,
        rounding_mode="half_even",
    )
    spec = _spec(policy, [("ratio", Float64Scalar(kind="float64", value=3.0), None)])
    case = _StubCase("D02", ["ratio"], spec)

    within = lambda v: {"kind": "float64", "value": v}

    assert IndependentOracle(case).verify({"obligations": {"ratio": within(3.04)}}).verdict == "passed"
    assert IndependentOracle(case).verify({"obligations": {"ratio": within(3.56)}}).verdict == "failed"


def test_tolerance_mode_discriminates():
    policy = PrecisionPolicy(
        mode="tolerance",
        decimal_places=None,
        absolute_tolerance=Float64Scalar(kind="float64", value=0.5),
        relative_tolerance=None,
        rounding_mode="half_even",
    )
    spec = _spec(policy, [("ratio", Float64Scalar(kind="float64", value=3.0), None)])
    case = _StubCase("D03", ["ratio"], spec)

    within = lambda v: {"kind": "float64", "value": v}

    # |3.3 - 3.0| = 0.3 <= 0.5 passes; |3.9 - 3.0| = 0.9 > 0.5 fails.
    assert IndependentOracle(case).verify({"obligations": {"ratio": within(3.3)}}).verdict == "passed"
    assert IndependentOracle(case).verify({"obligations": {"ratio": within(3.9)}}).verdict == "failed"

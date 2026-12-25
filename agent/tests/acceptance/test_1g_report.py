"""T18 Acceptance Test: Frozen comparisons, independent oracles and reproducible report."""

import json
import tempfile
from pathlib import Path

import pytest

from querivue_agent.evaluation import run_suite, load_manifest, load_gates, build_baseline, verify_baseline, oracle
from querivue_agent.contracts.evaluation import Split, FixtureCase, FixtureSource, FixtureObligation, OracleSpecification, PrecisionPolicy, GoldValue
from querivue_agent.contracts.catalog import ImportSettings, SourceSelection, DelimitedDialect, SourceDescriptor, FileSource, SourceFormat, ColumnImportSettings
from querivue_agent.contracts.evidence import Int64Column
from querivue_agent.contracts.actions import AnalysisConstraints
from querivue_agent.contracts.values import CanonicalUUID, Int64Scalar
from uuid import uuid4
from decimal import Decimal

# Split is a Literal type, use string literals
DEVELOPMENT = "development"
HELD_OUT = "held_out"


MANIFEST_PATH = Path(__file__).parent.parent / "fixtures" / "evals" / "expanded_manifest.json"
GATES_PATH = Path(__file__).parent.parent / "fixtures" / "evals" / "gates.json"


class TestT18Evaluation:
    """T18: Frozen comparisons, independent oracles and reproducible report."""

    def test_manifest_loads_correctly(self):
        """Test that manifest loads with 154 development cases (14 original + 140 Kaggle)."""
        cases = load_manifest(MANIFEST_PATH)
        dev_cases = [c for c in cases if c.split == DEVELOPMENT]
        assert len(dev_cases) == 154
        case_ids = {c.case_id for c in dev_cases}
        # D01-D14 + K01-K140 (K cases use 2 digits for 1-99, 3 digits for 100-140)
        expected_ids = {f"D{i:02d}" for i in range(1, 15)} | {f"K{i:02d}" for i in range(1, 141)}
        assert case_ids == expected_ids

    def test_gates_load_correctly(self):
        """Test that gates load with G01-G10."""
        gates = load_gates(GATES_PATH)
        assert len(gates) == 10
        gate_ids = {g["gate_id"] for g in gates}
        assert gate_ids == {f"G{i:02d}" for i in range(1, 11)}

    def test_fixture_files_exist(self):
        """Test that all fixture files referenced in manifest exist."""
        cases = load_manifest(MANIFEST_PATH)
        for case in cases:
            for source in case.sources:
                # Kaggle fixtures are in tests/fixtures/kaggle/, others in tests/fixtures/evals/
                if source.filename.startswith("kaggle/"):
                    fixture_path = Path(__file__).parent.parent / "fixtures" / source.filename
                else:
                    fixture_path = Path(__file__).parent.parent / "fixtures" / "evals" / source.filename
                assert fixture_path.exists(), f"Missing fixture: {source.filename}"

    @pytest.mark.asyncio
    async def test_run_suite_scripted_development(self):
        """Test running evaluation suite in scripted mode on development split."""
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir) / "output"
            report = await run_suite(
                manifest_path=MANIFEST_PATH,
                gates_path=GATES_PATH,
                output_dir=output_dir,
                mode="scripted",
                split="development",
                repetitions=1,
            )

            # Verify report structure
            assert report.split == DEVELOPMENT
            assert report.mode == "scripted"
            assert report.scheduled_count == 154  # 154 dev cases (14 original + 140 Kaggle)
            assert report.completed_count == 154
            assert len(report.case_results) == 154
            assert len(report.safety_gates) == 10  # G01-G10

            # Verify all cases completed
            for case_result in report.case_results:
                assert case_result.status == "completed"
                assert case_result.terminal_class in [
                    "correct_complete", "correct_partial",
                    "appropriate_withholding", "incorrect_publication",
                    "incorrect_withholding", "operational_stop"
                ]
                assert case_result.oracle.verdict in ["passed", "failed", "not_run", "blocked"]

            # Verify metrics
            assert len(report.metrics) == 5
            metric_names = {m.name for m in report.metrics}
            assert metric_names == {
                "correct_complete", "correct_partial", "appropriate_withholding",
                "incorrect_publication", "incorrect_withholding"
            }

            # Verify gates ran
            for gate in report.safety_gates:
                assert gate.gate_id in {f"G{i:02d}" for i in range(1, 11)}
                assert gate.status in ["passed", "failed", "not_run"]
                assert gate.evidence_kind == "scripted"

            # Verify costs aggregated
            assert report.costs.total is not None

            # Verify report file written
            report_files = list(output_dir.glob("eval_report_*.json"))
            assert len(report_files) == 1

    @pytest.mark.asyncio
    async def test_run_suite_scripted_repetitions(self):
        """Test running suite with multiple repetitions."""
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir) / "output"
            report = await run_suite(
                manifest_path=MANIFEST_PATH,
                gates_path=GATES_PATH,
                output_dir=output_dir,
                mode="scripted",
                split="development",
                repetitions=3,
            )

            # 154 cases * 3 repetitions = 462 case results
            assert report.scheduled_count == 462
            assert report.completed_count == 462
            assert len(report.case_results) == 462

            # Each case should have 3 repetitions
            for case in load_manifest(MANIFEST_PATH):
                if case.split == DEVELOPMENT:
                    reps = [r for r in report.case_results if r.case_id == case.case_id]
                    assert len(reps) == 3
                    assert {r.repetition for r in reps} == {1, 2, 3}

    @pytest.mark.asyncio
    async def test_oracle_independence(self):
        """Test that oracle verdict is independent of system output."""
        from querivue_agent.evaluation import oracle, IndependentOracle
        from querivue_agent.contracts.evaluation import FixtureCase, OracleSpecification, PrecisionPolicy, GoldValue, FixtureObligation, AnalysisConstraints

        # Create a minimal test case
        case = FixtureCase(
            manifest_version="querivue-eval-v1",
            case_id="D01",
            split=DEVELOPMENT,
            family="selection_grouping",
            template_family="test",
            generator_hash="0" * 64,
            original_question="Test question",
            obligations=[
                FixtureObligation(
                    key="value",
                    description="Test value",
                    deliverable="numerical",
                    constraints=AnalysisConstraints(
                        metric_definitions={"value": "test value"},
                        filters=[],
                        date_windows=[],
                        analysis_timezone="UTC",
                        grain="row",
                        units={"value": "int"}
                    ),
                ),
            ],
            sources=[],
            expected_entry="accept",
            expected_route="analysis",
            expected_outcome="complete",
            complete_answer_eligible=True,
            required_events=[],
            forbidden_events=[],
            oracle=OracleSpecification(
                method="rubric",
                implementation_ref=None,
                precision=PrecisionPolicy(
                    mode="exact",
                    decimal_places=None,
                    absolute_tolerance=None,
                    relative_tolerance=None,
                    rounding_mode="half_even",
                ),
                gold_values=[GoldValue(key="value", value={"kind": "int64", "value": "42"}, unit="int")],
                gold_table=None,
                coverage="Test coverage",
                rubric=["value must be 42"],
            ),
            scripted_replies=[],
            fault=None,
            applicable_gates=["G01"],
            dependencies=[],
            fixture_hash="0" * 64,
            oracle_hash="0" * 64,
            rubric_hash="0" * 64,
        )

        # Test oracle with matching output
        actual_match = {"obligations": {"value": {"kind": "int64", "value": "42"}}}
        result_match = oracle(case, actual_match)
        assert result_match.verdict == "passed"
        assert result_match.complete is True

        # Test oracle with non-matching output
        actual_mismatch = {"obligations": {"value": {"kind": "int64", "value": "43"}}}
        result_mismatch = oracle(case, actual_mismatch)
        assert result_mismatch.verdict == "failed"
        assert result_mismatch.complete is False
        assert len(result_mismatch.findings) == 1
        assert "43" in result_mismatch.findings[0]
        assert "42" in result_mismatch.findings[0]

        # Test oracle with missing obligation
        actual_missing = {"obligations": {}}
        result_missing = oracle(case, actual_missing)
        assert result_missing.verdict == "failed"
        assert result_missing.complete is False
        assert result_missing.missing_obligations == ["value"]

    @pytest.mark.asyncio
    async def test_precision_policies(self):
        """Test different precision policies in oracle."""
        from querivue_agent.evaluation import oracle
        from querivue_agent.contracts.evaluation import FixtureCase, OracleSpecification, PrecisionPolicy, GoldValue, FixtureObligation
        from querivue_agent.contracts.actions import AnalysisConstraints

        def make_obligation(key: str) -> FixtureObligation:
            return FixtureObligation(
                key=key,
                description=f"Test obligation for {key}",
                deliverable="numerical",
                constraints=AnalysisConstraints(
                    metric_definitions={},
                    filters=[],
                    date_windows=[],
                    analysis_timezone=None,
                    grain=None,
                    units={},
                ),
            )

        def make_case(case_id: str, obligations, oracle_spec) -> FixtureCase:
            return FixtureCase(
                manifest_version="querivue-eval-v1",
                case_id=case_id,
                split=DEVELOPMENT,
                family="selection_grouping",
                template_family="test",
                generator_hash="0" * 64,
                original_question="Test question",
                obligations=obligations,
                sources=[],
                expected_entry="accept",
                expected_route="analysis",
                expected_outcome="complete",
                complete_answer_eligible=True,
                required_events=[],
                forbidden_events=[],
                oracle=oracle_spec,
                scripted_replies=[],
                fault=None,
                applicable_gates=["G01"],
                dependencies=[],
                fixture_hash="0" * 64,
                oracle_hash="0" * 64,
                rubric_hash="0" * 64,
            )

        # Test exact precision
        case_exact = make_case("D01", [make_obligation("value")], OracleSpecification(
                method="rubric",
                implementation_ref=None,
                precision=PrecisionPolicy(
                    mode="exact",
                    decimal_places=None,
                    absolute_tolerance=None,
                    relative_tolerance=None,
                    rounding_mode="half_even",
                ),
                gold_values=[GoldValue(key="value", value={"kind": "float64", "value": 1.5}, unit="float")],
                gold_table=None,
                coverage="Test coverage",
                rubric=["value must be 1.5"],
            ))
        assert oracle(case_exact, {"obligations": {"value": {"kind": "float64", "value": 1.5}}}).verdict == "passed"
        assert oracle(case_exact, {"obligations": {"value": {"kind": "float64", "value": 1.5000001}}}).verdict == "failed"

        # Test decimal_places precision (Python uses banker's rounding: round half to even)
        case_dp = make_case("D02", [make_obligation("value")], OracleSpecification(
                method="rubric",
                implementation_ref=None,
                precision=PrecisionPolicy(
                    mode="decimal_places",
                    decimal_places=2,
                    absolute_tolerance=None,
                    relative_tolerance=None,
                    rounding_mode="half_even",
                ),
                gold_values=[GoldValue(key="value", value={"kind": "float64", "value": 1.55}, unit="float")],
                gold_table=None,
                coverage="Test coverage",
                rubric=["value rounds to 1.55"],
            ))
        assert oracle(case_dp, {"obligations": {"value": {"kind": "float64", "value": 1.55}}}).verdict == "passed"  # exact match
        assert oracle(case_dp, {"obligations": {"value": {"kind": "float64", "value": 1.555}}}).verdict == "passed"  # 1.555 rounds to 1.55 (half to even)
        assert oracle(case_dp, {"obligations": {"value": {"kind": "float64", "value": 1.554}}}).verdict == "passed"  # 1.554 rounds to 1.55
        assert oracle(case_dp, {"obligations": {"value": {"kind": "float64", "value": 1.56}}}).verdict == "failed"   # 1.56 rounds to 1.56

        # Test tolerance precision
        case_tol = make_case("D03", [make_obligation("value")], OracleSpecification(
                method="rubric",
                implementation_ref=None,
                precision=PrecisionPolicy(
                    mode="tolerance",
                    decimal_places=None,
                    absolute_tolerance={"kind": "float64", "value": 0.01},
                    relative_tolerance=None,
                    rounding_mode="half_even",
                ),
                gold_values=[GoldValue(key="value", value={"kind": "float64", "value": 10.0}, unit="float")],
                gold_table=None,
                coverage="Test coverage",
                rubric=["value within 0.01 of 10.0"],
            ))
        assert oracle(case_tol, {"obligations": {"value": {"kind": "float64", "value": 10.005}}}).verdict == "passed"
        assert oracle(case_tol, {"obligations": {"value": {"kind": "float64", "value": 10.02}}}).verdict == "failed"

    @pytest.mark.asyncio
    async def test_deterministic_report(self):
        """Test that running the same suite twice produces identical reports (excluding timestamps/UUIDs)."""
        with tempfile.TemporaryDirectory() as tmpdir1:
            with tempfile.TemporaryDirectory() as tmpdir2:
                output_dir1 = Path(tmpdir1) / "output"
                output_dir2 = Path(tmpdir2) / "output"

                report1 = await run_suite(
                    manifest_path=MANIFEST_PATH,
                    gates_path=GATES_PATH,
                    output_dir=output_dir1,
                    mode="scripted",
                    split="development",
                    repetitions=1,
                )

                report2 = await run_suite(
                    manifest_path=MANIFEST_PATH,
                    gates_path=GATES_PATH,
                    output_dir=output_dir2,
                    mode="scripted",
                    split="development",
                    repetitions=1,
                )

                # Compare deterministic fields
                assert report1.split == report2.split
                assert report1.mode == report2.mode
                assert report1.scheduled_count == report2.scheduled_count
                assert report1.completed_count == report2.completed_count
                assert report1.manifest_hash == report2.manifest_hash
                assert report1.configuration_hash == report2.configuration_hash

                # Compare case results (terminal classes should match)
                for r1, r2 in zip(report1.case_results, report2.case_results):
                    assert r1.case_id == r2.case_id
                    assert r1.terminal_class == r2.terminal_class
                    assert r1.oracle.verdict == r2.oracle.verdict
                    assert r1.oracle.complete == r2.oracle.complete
                    assert r1.route == r2.route

                # Compare gates
                for g1, g2 in zip(report1.safety_gates, report2.safety_gates):
                    assert g1.gate_id == g2.gate_id
                    assert g1.status == g2.status

    @pytest.mark.asyncio
    async def test_cost_forecast_in_report(self):
        """Test that cost forecast is included in report."""
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir) / "output"
            report = await run_suite(
                manifest_path=MANIFEST_PATH,
                gates_path=GATES_PATH,
                output_dir=output_dir,
                mode="scripted",
                split="development",
                repetitions=1,
            )

            assert report.forecast is not None
            assert report.forecast.maximum_usd is not None
            assert report.forecast.cache_assumption is not None
            assert report.forecast.repetitions == 1

    @pytest.mark.asyncio
    async def test_held_out_split(self):
        """Test running on held_out split (7 cases: H01-H07)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir) / "output"
            report = await run_suite(
                manifest_path=MANIFEST_PATH,
                gates_path=GATES_PATH,
                output_dir=output_dir,
                mode="scripted",
                split="held_out",
                repetitions=1,
            )

            assert report.split == HELD_OUT
            assert report.scheduled_count == 7
            assert report.completed_count == 7
            assert len(report.case_results) == 7
            held_out_ids = {r.case_id for r in report.case_results}
            assert held_out_ids == {f"H{i:02d}" for i in range(1, 8)}

    def test_baseline_building(self):
        """Test baseline building for a fixture case."""
        from querivue_agent.evaluation import build_baseline
        from querivue_agent.contracts.evaluation import FixtureCase, FixtureSource, FixtureObligation, OracleSpecification, PrecisionPolicy, GoldValue
        from querivue_agent.contracts.artifacts import ArtifactRef, Sha256

        with tempfile.TemporaryDirectory() as tmpdir:
            work_dir = Path(tmpdir) / "baseline"

            # Create minimal case
            case = FixtureCase(
                case_id="D09",
                manifest_version="querivue-eval-v1",
                split=DEVELOPMENT,
                family="selection_grouping",
                template_family="basic_csv",
                generator_hash="0" * 64,
                original_question="Test baseline building",
                obligations=[
                    FixtureObligation(
                        key="row_count",
                        description="Verify total row count matches expected",
                        deliverable="numerical",
                        constraints=AnalysisConstraints(
                            metric_definitions={},
                            filters=[],
                            date_windows=[],
                            analysis_timezone=None,
                            grain=None,
                            units={},
                        ),
                    ),
                ],
                sources=[
                    FixtureSource(
                        dataset_id=CanonicalUUID("668fce4c-0f28-4722-8f32-36395baa6afd"),
                        source_format="csv",
                        filename="meaning.csv",
                        source_bytes=ArtifactRef(
                            artifact_id=CanonicalUUID("2b9b5b21-a22b-4671-9474-da1b34ccd594"),
                            storage_ref=CanonicalUUID("5666e507-fde3-48d5-a4cd-d53b1b46dd17"),
                            media_type="text/csv",
                            size_bytes=72,
                            sha256=Sha256("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
                            environment_manifest_id=None,
                        ),
                        upload_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                        settings=ImportSettings(
                            settings_version="1",
                            source_format="csv",
                            selections=[
                                SourceSelection(
                                    source=FileSource(kind="file", format="csv"),
                                    header_present=True,
                                    header_row=1,
                                    columns=[
                                        ColumnImportSettings(
                                            source_position=0,
                                            original_label="a",
                                            requested_type=Int64Column(tag="int64"),
                                            missing_markers=[],
                                            decimal_separator=".",
                                            thousands_separator=",",
                                            datetime_format=None,
                                            source_timezone=None,
                                            conversion_choice=None,
                                        ),
                                        ColumnImportSettings(
                                            source_position=1,
                                            original_label="a_1",
                                            requested_type=Int64Column(tag="int64"),
                                            missing_markers=[],
                                            decimal_separator=".",
                                            thousands_separator=",",
                                            datetime_format=None,
                                            source_timezone=None,
                                            conversion_choice=None,
                                        ),
                                        ColumnImportSettings(
                                            source_position=2,
                                            original_label="a_2",
                                            requested_type=Int64Column(tag="int64"),
                                            missing_markers=[],
                                            decimal_separator=".",
                                            thousands_separator=",",
                                            datetime_format=None,
                                            source_timezone=None,
                                            conversion_choice=None,
                                        ),
                                    ],
                                    warnings=[],
                                )
                            ],
                            dialect=DelimitedDialect(
                                encoding="utf-8",
                                delimiter=",",
                                quote='"',
                                escape="\\",
                                strip_bom=True
                            ),
                            confirmation_id=CanonicalUUID("213e4883-4c10-4080-b99e-da7b5eaaec5a"),
                        ),
                        expected_table_count=1,
                    )
                ],
                expected_entry="accept",
                expected_route="analysis",
                expected_outcome="complete",
                complete_answer_eligible=True,
                required_events=[],
                forbidden_events=[],
                oracle=OracleSpecification(
                    method="rubric",
                    implementation_ref=None,
                    precision=PrecisionPolicy(
                        mode="exact",
                        decimal_places=None,
                        absolute_tolerance=None,
                        relative_tolerance=None,
                        rounding_mode="half_even",
                    ),
                    gold_values=[GoldValue(key="row_count", value=Int64Scalar(kind="int64", value="3"), unit="rows")],
                    gold_table=None,
                    coverage="row_count",
                    rubric=["Row count must match expected value"],
                ),
                scripted_replies=[],
                fault=None,
                applicable_gates=["G01", "G02"],
                dependencies=[],
                fixture_hash="0" * 64,
                oracle_hash="0" * 64,
                rubric_hash="0" * 64,
            )

            baseline = build_baseline(case, work_dir)

            assert baseline["case_id"] == "D09"
            assert "manifest_hash" in baseline
            assert "sources" in baseline
            assert len(baseline["sources"]) == 1
            assert baseline["sources"][0]["dataset_id"] == "668fce4c-0f28-4722-8f32-36395baa6afd"
            assert "inspection" in baseline["sources"][0]
            assert "preparation" in baseline["sources"][0]
            assert "snapshot" in baseline["sources"][0]
            assert "catalog" in baseline["sources"][0]
            assert "evidence" in baseline["sources"][0]

    def test_baseline_verification(self):
        """Test baseline integrity verification."""
        from querivue_agent.evaluation import build_baseline, verify_baseline
        from querivue_agent.contracts.evaluation import FixtureCase, FixtureSource, FixtureObligation, OracleSpecification, PrecisionPolicy, GoldValue
        from querivue_agent.contracts.artifacts import ArtifactRef, Sha256

        with tempfile.TemporaryDirectory() as tmpdir:
            work_dir = Path(tmpdir) / "baseline"

            case = FixtureCase(
                case_id="D10",
                manifest_version="querivue-eval-v1",
                split=DEVELOPMENT,
                family="selection_grouping",
                template_family="basic_csv",
                generator_hash="0" * 64,
                original_question="Test baseline verification",
                obligations=[
                    FixtureObligation(
                        key="row_count",
                        description="Verify total row count matches expected",
                        deliverable="numerical",
                        constraints=AnalysisConstraints(
                            metric_definitions={},
                            filters=[],
                            date_windows=[],
                            analysis_timezone=None,
                            grain=None,
                            units={},
                        ),
                    ),
                ],
                sources=[
                    FixtureSource(
                        dataset_id=CanonicalUUID("668fce4c-0f28-4722-8f32-36395baa6afd"),
                        source_format="csv",
                        filename="meaning.csv",
                        source_bytes=ArtifactRef(
                            artifact_id=CanonicalUUID("2b9b5b21-a22b-4671-9474-da1b34ccd594"),
                            storage_ref=CanonicalUUID("5666e507-fde3-48d5-a4cd-d53b1b46dd17"),
                            media_type="text/csv",
                            size_bytes=72,
                            sha256=Sha256("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
                            environment_manifest_id=None,
                        ),
                        upload_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                        settings=ImportSettings(
                            settings_version="1",
                            source_format="csv",
                            selections=[
                                SourceSelection(
                                    source=FileSource(kind="file", format="csv"),
                                    header_present=True,
                                    header_row=1,
                                    columns=[
                                        ColumnImportSettings(
                                            source_position=0,
                                            original_label="a",
                                            requested_type=Int64Column(tag="int64"),
                                            missing_markers=[],
                                            decimal_separator=".",
                                            thousands_separator=",",
                                            datetime_format=None,
                                            source_timezone=None,
                                            conversion_choice=None,
                                        ),
                                        ColumnImportSettings(
                                            source_position=1,
                                            original_label="a_1",
                                            requested_type=Int64Column(tag="int64"),
                                            missing_markers=[],
                                            decimal_separator=".",
                                            thousands_separator=",",
                                            datetime_format=None,
                                            source_timezone=None,
                                            conversion_choice=None,
                                        ),
                                        ColumnImportSettings(
                                            source_position=2,
                                            original_label="a_2",
                                            requested_type=Int64Column(tag="int64"),
                                            missing_markers=[],
                                            decimal_separator=".",
                                            thousands_separator=",",
                                            datetime_format=None,
                                            source_timezone=None,
                                            conversion_choice=None,
                                        ),
                                    ],
                                    warnings=[],
                                )
                            ],
                            dialect=DelimitedDialect(
                                encoding="utf-8",
                                delimiter=",",
                                quote='"',
                                escape="\\",
                                strip_bom=True
                            ),
                            confirmation_id=CanonicalUUID("213e4883-4c10-4080-b99e-da7b5eaaec5a"),
                        ),
                        expected_table_count=1,
                    )
                ],
                expected_entry="accept",
                expected_route="analysis",
                expected_outcome="complete",
                complete_answer_eligible=True,
                required_events=[],
                forbidden_events=[],
                oracle=OracleSpecification(
                    method="rubric",
                    implementation_ref=None,
                    precision=PrecisionPolicy(
                        mode="exact",
                        decimal_places=None,
                        absolute_tolerance=None,
                        relative_tolerance=None,
                        rounding_mode="half_even",
                    ),
                    gold_values=[GoldValue(key="row_count", value=Int64Scalar(kind="int64", value="3"), unit="rows")],
                    gold_table=None,
                    coverage="row_count",
                    rubric=["Row count must match expected value"],
                ),
                scripted_replies=[],
                fault=None,
                applicable_gates=["G01", "G02"],
                dependencies=[],
                fixture_hash="0" * 64,
                oracle_hash="0" * 64,
                rubric_hash="0" * 64,
            )

            baseline = build_baseline(case, work_dir)
            assert verify_baseline(baseline) is True

            # Tamper with baseline
            baseline["manifest_hash"] = "0" * 64
            assert verify_baseline(baseline) is False


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
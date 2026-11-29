"""Baseline building for T18 evaluation infrastructure."""

from __future__ import annotations

import json
import hashlib
from datetime import datetime, UTC
from pathlib import Path
from typing import Any
from uuid import uuid4

from querivue_agent.contracts.evaluation import (
    FixtureCase,
    FixtureSource,
    ArtifactRef,
    Hash64,
    NonblankString,
)
from querivue_agent.contracts.common import TimestampText
from querivue_agent.contracts.artifacts import Sha256
from querivue_agent.contracts.values import CanonicalUUID as ValuesCanonicalUUID
from querivue_agent.contracts.catalog import FileSource, WorksheetSource, SQLiteSource
from querivue_agent.ingestion.inspection import inspect_upload
from querivue_agent.ingestion.preparation import prepare_dataset, PreparationResult
from querivue_agent.ingestion.settings import ImportSettings, ImportFormat, SourceDescriptor, ColumnImportSettings, TableImportSettings, PreparationAttempt


def build_baseline(
    case: FixtureCase,
    work_dir: Path,
) -> dict[str, Any]:
    """Build complete baseline for a fixture case.

    Produces:
    - Prepared snapshots (DuckDB evidence)
    - Catalog references
    - Evidence artifacts
    - Deterministic hashes for verification
    """
    work_dir.mkdir(parents=True, exist_ok=True)

    sources_baseline = []

    for source in case.sources:
        fixture_path = _resolve_fixture_path(source.filename)

        # Inspect
        inspection = inspect_upload(fixture_path, format_hint=source.source_format)

        # Prepare import settings
        settings = _create_import_settings(source)

        # Prepare dataset
        attempt = PreparationAttempt(
            dataset_id=source.dataset_id,
            attempt_id=ValuesCanonicalUUID(str(uuid4())),
            attempt_number=1,
            settings_hash=Sha256("0" * 64),
            upload_hash=Sha256(source.upload_hash),
            expected_owner_generation=1,
            phase="preparing",
            environment_manifest_id=source.dataset_id,
        )

        # Create the preparation work directory
        prep_work_dir = work_dir / f"prep_{source.dataset_id}"
        prep_work_dir.mkdir(parents=True, exist_ok=True)

        prep_result = prepare_dataset(
            upload_path=fixture_path,
            settings=settings,
            attempt=attempt,
            work_dir=prep_work_dir,
        )

        # Create artifact references
        snapshot_ref = _create_snapshot_ref(prep_result, work_dir, source.dataset_id)
        catalog_ref = _create_catalog_ref(prep_result, work_dir, source.dataset_id)
        evidence_refs = _create_evidence_refs(prep_result, work_dir, source.dataset_id)

        sources_baseline.append({
            "dataset_id": source.dataset_id,
            "source_format": source.source_format,
            "inspection": inspection,
            "preparation": prep_result,
            "snapshot": snapshot_ref,
            "catalog": catalog_ref,
            "evidence": evidence_refs,
        })

    # Compute baseline manifest hash
    manifest_data = {
        "case_id": case.case_id,
        "sources": [
            {
                "dataset_id": s["dataset_id"],
                "snapshot_sha256": s["snapshot"]["sha256"],
                "catalog_sha256": s["catalog"]["sha256"],
            }
            for s in sources_baseline
        ],
    }
    manifest_hash = hashlib.sha256(
        json.dumps(manifest_data, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()[:64]

    return {
        "case_id": case.case_id,
        "manifest_hash": Hash64(manifest_hash),
        "sources": sources_baseline,
        "built_at": TimestampText(datetime.now(UTC).isoformat().replace("+00:00", "Z")),
    }


def _resolve_fixture_path(filename: str) -> Path:
    """Resolve fixture file path from multiple possible locations."""
    # Find the agent project root by looking for pyproject.toml
    def find_agent_root(start: Path) -> Path:
        current = start
        while current != current.parent:
            if (current / "pyproject.toml").exists() and (current / "src" / "querivue_agent").exists():
                return current
            current = current.parent
        return start  # fallback

    # Try to find agent root from this file's location
    base_dir = find_agent_root(Path(__file__).resolve().parent)

    candidates = [
        base_dir / "tests" / "fixtures" / "evals" / filename,
        Path.cwd() / "tests" / "fixtures" / "evals" / filename,
        Path.cwd() / "agent" / "tests" / "fixtures" / "evals" / filename,
    ]
    for path in candidates:
        if path.exists():
            return path
    raise FileNotFoundError(f"Fixture not found: {filename}")


def _create_import_settings(source: FixtureSource) -> ImportSettings:
    """Create ImportSettings from fixture source configuration."""
    table_settings = []
    for sel in source.settings.selections:
        # Extract source descriptor info from catalog SourceDescriptor (discriminated union)
        source_desc = sel.source
        if isinstance(source_desc, FileSource):
            descriptor = source_desc.format  # e.g., "csv", "tsv"
            sql_name = source_desc.format  # Use format as table name for file sources
            selected_range = None
        elif isinstance(source_desc, WorksheetSource):
            descriptor = source_desc.worksheet_name
            sql_name = source_desc.worksheet_name
            selected_range = source_desc.selected_range
        elif isinstance(source_desc, SQLiteSource):
            descriptor = source_desc.table_name
            sql_name = source_desc.table_name
            selected_range = None
        else:
            raise ValueError(f"Unknown source descriptor type: {type(source_desc)}")

        column_settings = []
        for cs in sel.columns:
            # Catalog ColumnImportSettings has requested_type (ColumnType), not semantic_type or sql_name
            # Extract type tag from requested_type discriminated union
            requested_type_tag = cs.requested_type.tag if hasattr(cs.requested_type, 'tag') else str(cs.requested_type)
            column_settings.append(ColumnImportSettings(
                source_ordinal=cs.source_position,
                original_label=cs.original_label,
                sql_name=cs.original_label or f"col_{cs.source_position}",  # Use original_label as sql_name fallback
                requested_type=requested_type_tag,
                missing_markers=cs.missing_markers,
                decimal_separator=cs.decimal_separator,
                thousands_separator=cs.thousands_separator,
                datetime_format=cs.datetime_format,
                source_timezone=cs.source_timezone,
                conversion_choice=cs.conversion_choice,
            ))
        table_settings.append(TableImportSettings(
            source_descriptor=SourceDescriptor(
                source_id=source.dataset_id,
                format=source.source_format,
                descriptor=descriptor,
                sql_name=sql_name,
                header_row=sel.header_row if sel.header_present else None,
                has_header=sel.header_present,
                selected_range=selected_range,
            ),
            column_settings=column_settings,
        ))

    return ImportSettings(
        settings_version=source.settings.settings_version,
        source_format=source.source_format,
        table_settings=table_settings,
        delimiter=source.settings.dialect.delimiter if source.settings.dialect else None,
        encoding=source.settings.dialect.encoding if source.settings.dialect else "utf-8",
        quote_char=source.settings.dialect.quote if source.settings.dialect else '"',
        escape_char=source.settings.dialect.escape if source.settings.dialect else None,
        json_array_of_objects=False,
        excel_keep_links=False,
        sqlite_selected_tables=[],
    )


def _create_snapshot_ref(result: PreparationResult, work_dir: Path, dataset_id: str) -> dict[str, Any]:
    """Create snapshot artifact reference."""
    snapshot_path = work_dir / f"prep_{dataset_id}" / "snapshot.parquet"
    if snapshot_path.exists():
        sha256 = _compute_file_sha256(snapshot_path)
        return {
            "artifact_id": f"snapshot_{dataset_id}",
            "sha256": Sha256(sha256),
            "bytes": 0,
            "created_at": TimestampText(datetime.now(UTC).isoformat().replace("+00:00", "Z")),
        }
    return {
        "artifact_id": f"snapshot_{dataset_id}",
        "sha256": Sha256("0" * 64),
        "bytes": 0,
        "created_at": TimestampText(datetime.now(UTC).isoformat().replace("+00:00", "Z")),
    }


def _create_catalog_ref(result: PreparationResult, work_dir: Path, dataset_id: str) -> dict[str, Any]:
    """Create catalog artifact reference."""
    catalog_path = work_dir / f"prep_{dataset_id}" / "catalog.json"
    if catalog_path.exists():
        sha256 = _compute_file_sha256(catalog_path)
        return {
            "artifact_id": f"catalog_{dataset_id}",
            "sha256": Sha256(sha256),
            "bytes": 0,
            "created_at": TimestampText(datetime.now(UTC).isoformat().replace("+00:00", "Z")),
        }
    return {
        "artifact_id": f"catalog_{dataset_id}",
        "sha256": Sha256("0" * 64),
        "bytes": 0,
        "created_at": TimestampText(datetime.now(UTC).isoformat().replace("+00:00", "Z")),
    }


def _create_evidence_refs(result: PreparationResult, work_dir: Path, dataset_id: str) -> list[dict[str, Any]]:
    """Create evidence artifact references."""
    refs = []
    evidence_dir = work_dir / f"prep_{dataset_id}" / "evidence"
    if evidence_dir.exists():
        for ev_file in evidence_dir.glob("*.parquet"):
            sha256 = _compute_file_sha256(ev_file)
            refs.append({
                "artifact_id": f"evidence_{dataset_id}_{ev_file.stem}",
                "sha256": Sha256(sha256),
                "kind": "profile",
                "column": ev_file.stem,
                "created_at": TimestampText(datetime.now(UTC).isoformat().replace("+00:00", "Z")),
            })
    return refs


def _compute_file_sha256(path: Path) -> str:
    """Compute SHA256 of file."""
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def save_baseline(baseline: dict[str, Any], output_path: Path) -> None:
    """Save baseline to JSON file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        json.dump(baseline, f, indent=2, default=str)


def load_baseline(baseline_path: Path) -> dict[str, Any]:
    """Load baseline from JSON file."""
    with open(baseline_path, "r") as f:
        return json.load(f)


def verify_baseline(baseline: dict[str, Any]) -> bool:
    """Verify baseline integrity by checking hashes."""
    # Recompute manifest hash
    manifest_data = {
        "case_id": baseline["case_id"],
        "sources": [
            {
                "dataset_id": s["dataset_id"],
                "snapshot_sha256": s["snapshot"]["sha256"],
                "catalog_sha256": s["catalog"]["sha256"],
            }
            for s in baseline["sources"]
        ],
    }
    expected_hash = hashlib.sha256(
        json.dumps(manifest_data, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()[:64]

    return baseline["manifest_hash"] == expected_hash
"""Convert ingestion table catalogs into strict contracts.catalog shapes.

The live evaluation path prepares each source via `prepare_dataset` (ingestion
dataclass catalogs) and seeds the run's evidence registry from them. To also
exercise the pure-catalog SQL route — where the supervisor reads
`catalog[0].table_id` instead of falling back to the first seeded evidence —
the run state must carry strict `contracts.catalog.TableCatalog` objects.

This module performs that conversion without fabricating values. `table_id` is
bridged to the dataset UUID so the SQL specialist's staged-DB resolution, which
is keyed by dataset UUID, locates the same physical table the catalog describes
(the ingestion catalog's own random `table_id` would not resolve to a staged DB).
"""
from __future__ import annotations

import re

from querivue_agent.contracts.catalog import (
    ColumnCatalog,
    ColumnImportSettings,
    SourceDescriptor,
    TableCatalog,
)
from querivue_agent.contracts.evidence import (
    BooleanColumn,
    DateColumn,
    DecimalColumn,
    Float64Column,
    Int64Column,
    StringColumn,
    TimeColumn,
    TimestamptzColumn,
    TimestampColumn,
    Uint64Column,
)
from querivue_agent.ingestion.catalog import TableCatalog as IngestionTableCatalog


def _column_type_from_duckdb(duckdb_type: str):
    """Map an exact DuckDB type to a strict ColumnType."""
    normalized = duckdb_type.upper()
    if normalized.startswith("DECIMAL"):
        match = re.fullmatch(r"DECIMAL\((\d{1,2}),(\d{1,2})\)", normalized)
        if match:
            return DecimalColumn(tag="decimal", precision=int(match.group(1)), scale=int(match.group(2)))
        return DecimalColumn(tag="decimal", precision=38, scale=10)
    if normalized in {"DOUBLE", "DOUBLE PRECISION", "REAL", "FLOAT"}:
        return Float64Column(tag="float64")
    if normalized == "BIGINT":
        return Int64Column(tag="int64")
    if normalized == "UBIGINT":
        return Uint64Column(tag="uint64")
    temporal_boolean = {
        "DATE": DateColumn,
        "TIME": TimeColumn,
        "TIMESTAMP": TimestampColumn,
        "TIMESTAMPTZ": TimestamptzColumn,
        "BOOLEAN": BooleanColumn,
    }
    if normalized in temporal_boolean:
        return temporal_boolean[normalized](tag=normalized.lower())
    return StringColumn(tag="string")


def to_strict_table_catalog(
    table: IngestionTableCatalog,
    dataset_id: str,
    source: SourceDescriptor,
    snapshot_id: str,
) -> TableCatalog:
    """Build a strict TableCatalog from an ingestion catalog.

    `table_id` is bridged to `dataset_id` (see module docstring) so the SQL
    route's staged-DB resolution finds the matching physical table.
    """
    columns = []
    for column in table.columns:
        column_type = _column_type_from_duckdb(str(column.duckdb_type))
        settings = ColumnImportSettings(
            source_position=int(column.source_position),
            original_label=column.original_label,
            requested_type=column_type,
            missing_markers=list(column.missing_markers),
            decimal_separator=column.decimal_separator,
            thousands_separator=column.thousands_separator,
            datetime_format=column.datetime_format,
            source_timezone=column.source_timezone,
            conversion_choice=column.conversion_choice,
        )
        columns.append(ColumnCatalog(
            ordinal=int(column.ordinal),
            source_position=int(column.source_position),
            column_id=str(column.column_id),
            original_label=column.original_label,
            sql_name=str(column.sql_name),
            type=column_type,
            nullable=bool(column.nullable),
            null_count=int(column.null_count),
            settings=settings,
            timezone_provenance_ref=None,
            temporal_bounds=None,
        ))
    return TableCatalog(
        table_id=str(dataset_id),
        dataset_id=str(dataset_id),
        snapshot_id=str(snapshot_id),
        ordinal=int(table.ordinal),
        sql_name=str(table.sql_name),
        source=source,
        row_count=int(table.row_count),
        columns=columns,
        warnings=[str(warning) for warning in table.warnings],
        profile_evidence_ids=[],
        candidate_keys=[],
    )

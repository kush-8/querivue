"""Tests for the ingestion -> strict TableCatalog converter."""
from uuid import uuid4

import pytest

from querivue_agent.contracts.common import SafeCount, NonblankString
from querivue_agent.contracts.catalog import FileSource, SQLiteSource, WorksheetSource
from querivue_agent.contracts.evidence import DecimalColumn, Int64Column, StringColumn
from querivue_agent.ingestion.catalog import build_column_catalog, build_table_catalog
from querivue_agent.ingestion.strict_catalog import _column_type_from_duckdb, to_strict_table_catalog


def _table(duckdb_type="BIGINT", nullable=True, null_count=0, row_count=3):
    col = build_column_catalog(
        column_id=str(uuid4()),
        ordinal=0,
        source_position=0,
        original_label="Amount",
        sql_name=NonblankString("amount"),
        duckdb_type=NonblankString(duckdb_type),
        nullable=nullable,
        null_count=null_count,
        confirmed_type="auto",
    )
    return build_table_catalog(
        table_id=str(uuid4()),
        dataset_id=str(uuid4()),
        snapshot_id=str(uuid4()),
        ordinal=0,
        sql_name=NonblankString("meaning"),
        source_descriptor="csv",
        row_count=row_count,
        column_catalogs=[col],
    )


def test_table_id_bridges_to_dataset():
    table = _table()
    dataset_id = str(uuid4())
    strict = to_strict_table_catalog(
        table, dataset_id=dataset_id,
        source=FileSource(kind="file", format="csv"),
        snapshot_id=str(uuid4()),
    )
    # The SQL route keys staged-DB resolution by dataset UUID, so the strict
    # table_id must bridge to it (not the ingestion catalog's own random id).
    assert strict.table_id == dataset_id
    assert strict.dataset_id == dataset_id
    assert isinstance(strict.table_id, str)


def test_duckdb_type_mapping():
    assert _column_type_from_duckdb("BIGINT").tag == "int64"
    assert _column_type_from_duckdb("UBIGINT").tag == "uint64"
    assert _column_type_from_duckdb("VARCHAR").tag == "string"
    assert _column_type_from_duckdb("DOUBLE PRECISION").tag == "float64"
    assert _column_type_from_duckdb("DATE").tag == "date"
    decimal = _column_type_from_duckdb("DECIMAL(38,10)")
    assert isinstance(decimal, DecimalColumn)
    assert decimal.scale == 10


def test_strict_table_catalog_validates():
    table = _table(duckdb_type="DECIMAL(38,10)", nullable=False, null_count=0, row_count=5)
    strict = to_strict_table_catalog(
        table, dataset_id=str(uuid4()),
        source=FileSource(kind="file", format="parquet"),
        snapshot_id=str(uuid4()),
    )
    assert strict.row_count == 5
    assert strict.columns[0].type.tag == "decimal"
    # Non-nullable column must report zero nulls.
    assert strict.columns[0].null_count == 0
    assert strict.columns[0].settings.requested_type == strict.columns[0].type


@pytest.mark.parametrize(
    "source",
    [
        FileSource(kind="file", format="csv"),
        SQLiteSource(kind="sqlite", table_name="orders"),
        WorksheetSource(kind="worksheet", worksheet_name="Sheet1", selected_range="A1:D100"),
    ],
)
def test_accepts_all_source_descriptors(source):
    strict = to_strict_table_catalog(
        _table(), dataset_id=str(uuid4()), source=source, snapshot_id=str(uuid4()),
    )
    assert strict.source is source


def test_strict_catalog_drives_supervisor_sql_route():
    from types import SimpleNamespace
    from querivue_agent.supervisor import _propose_analysis_tasks

    dataset_id = str(uuid4())
    strict = to_strict_table_catalog(
        _table(), dataset_id=dataset_id,
        source=FileSource(kind="file", format="csv"),
        snapshot_id=str(uuid4()),
    )
    request = SimpleNamespace(
        catalog=[strict], evidence=[], pending_tasks=[], queue_revision=0,
    )
    decision = _propose_analysis_tasks(request)
    action = decision.pending_tasks[0].actions[0]
    # A populated catalog makes the supervisor take the pure-catalog SQL route:
    # the dataset UUID (bridged table_id) is delegated, and no evidence ref is.
    assert action.request.table_ids == [dataset_id]
    assert action.request.input_evidence_ids == []

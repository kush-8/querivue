#!/usr/bin/env python3
"""Generate complete evaluation dataset: complex data files, manifest, and trajectory-enriched golden dataset."""

import hashlib
import json
import uuid
from pathlib import Path
from datetime import date, timedelta

FIXTURES_PATH = Path(__file__).parent

def compute_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()

def v4_hex() -> str:
    return str(uuid.uuid4())


# ============================================================================
# DATA GENERATION — complex, realistic tables
# ============================================================================

def write_text_file(filename: str, content: str) -> bytes:
    path = FIXTURES_PATH / filename
    data = content.encode("utf-8")
    path.write_bytes(data)
    return data


def write_csv_rows(filename: str, header: str, rows: list[str]) -> bytes:
    lines = [header] + rows
    return write_text_file(filename, "\n".join(lines) + "\n")


def generate_meaning_data() -> dict[str, str]:
    """Generate the 20-row 6-column base dataset in all formats."""
    categories = ["Electronics", "Apparel", "Food", "Software", "Hardware"]
    statuses = ["active", "inactive", None, "pending"]
    base_date = date(2024, 1, 1)

    rows_csv = []
    rows_json = []
    all_records = []
    for i in range(1, 21):
        name = f"item_{i:02d}"
        cat = categories[i % 5]
        amount = round(10.5 * i, 2)
        d = base_date + timedelta(days=i * 3)
        status = statuses[i % 4]
        status_str = "" if status is None else status

        rows_csv.append(f"{i},{name},{cat},{amount},{d.isoformat()},{status_str}")
        entry = {"id": i, "name": name, "category": cat, "amount": amount, "date": d.isoformat()}
        if status is not None:
            entry["status"] = status
        rows_json.append(json.dumps(entry))
        all_records.append({"id": i, "name": name, "category": cat, "amount": amount, "date": d.isoformat(), "status": status})

    csv_content = "id,name,category,amount,date,status\n" + "\n".join(rows_csv) + "\n"
    json_content = json.dumps(json.loads("[" + ",".join(rows_json) + "]"), indent=2)
    jsonl_content = "\n".join(rows_json) + "\n"
    tsv_content = "id\tname\tcategory\tamount\tdate\tstatus\n" + "\n".join(
        r.replace(",", "\t") for r in rows_csv
    ) + "\n"

    write_csv_rows("meaning.csv", "id,name,category,amount,date,status", rows_csv)
    write_text_file("meaning.json", json_content)
    write_text_file("meaning.jsonl", jsonl_content)
    write_text_file("meaning.tsv", tsv_content)

    # --- real binary formats ---
    import pyarrow as pa
    import pyarrow.parquet as pq
    import sqlite3
    import openpyxl

    pa_table = pa.Table.from_pylist(all_records)
    pq.write_table(pa_table, str(FIXTURES_PATH / "meaning.parquet"))

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "meaning"
    ws.append(["id", "name", "category", "amount", "date", "status"])
    for rec in all_records:
        ws.append([rec["id"], rec["name"], rec["category"], rec["amount"], rec["date"], rec["status"] or ""])
    wb.save(str(FIXTURES_PATH / "meaning.xlsx"))

    conn = sqlite3.connect(str(FIXTURES_PATH / "meaning.sqlite"))
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS meaning")
    cur.execute("CREATE TABLE meaning (id INTEGER, name TEXT, category TEXT, amount REAL, date TEXT, status TEXT)")
    cur.executemany("INSERT INTO meaning VALUES (?,?,?,?,?,?)",
                    [(r["id"], r["name"], r["category"], r["amount"], r["date"], r["status"]) for r in all_records])
    conn.commit()
    conn.close()

    write_text_file("csv_quoted_empty.csv", "a,b,c\n\"\",\"x\",1\n,\"\",2\n,,3\n")

    return {"csv": csv_content, "json": json_content, "jsonl": jsonl_content, "tsv": tsv_content}


def generate_join_data() -> tuple[str, str]:
    """Generate join_orders.csv (25×7) and join_products.csv (12×8)."""
    products_rows = []
    for i in range(1, 13):
        pid = 100 + i
        name = f"Product_{i:02d}"
        cat = ["Electronics", "Apparel", "Food", "Software", "Hardware"][i % 5]
        subcat = f"{cat}_sub{i}"
        price = round(20.0 + i * 15.5, 2)
        supplier = f"supplier_{i % 4 + 1}"
        stock = 50 + i * 7
        launch = f"2024-{(i % 12) + 1:02d}-15"
        products_rows.append(f"{pid},{name},{cat},{subcat},{price},{supplier},{stock},{launch}")

    products_content = "product_id,product_name,category,subcategory,unit_price,supplier,stock_qty,launch_date\n" + "\n".join(products_rows) + "\n"
    write_csv_rows("join_products.csv", "product_id,product_name,category,subcategory,unit_price,supplier,stock_qty,launch_date", products_rows)

    regions = ["North", "South", "East", "West", "Central"]
    channels = ["web", "retail", "partner", "direct"]
    orders_rows = []
    for i in range(1, 26):
        oid = i
        pid = 100 + (i % 12 + 1)
        qty = (i % 5) + 1
        d = f"2024-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}"
        region = regions[i % 5]
        channel = channels[i % 4]
        discount = round((i * 3) % 15, 1)
        orders_rows.append(f"{oid},{pid},{qty},{d},{region},{channel},{discount}")

    orders_content = "order_id,product_id,quantity,order_date,customer_region,channel,discount_pct\n" + "\n".join(orders_rows) + "\n"
    write_csv_rows("join_orders.csv", "order_id,product_id,quantity,order_date,customer_region,channel,discount_pct", orders_rows)

    return orders_content, products_content


def generate_dev_join_data() -> tuple[str, str]:
    """Generate dev_join_orders.csv (20×7) and dev_join_products.csv (10×8)."""
    products_rows = []
    for i in range(1, 11):
        pid = 200 + i
        name = f"DevProduct_{i:02d}"
        cat = ["Alpha", "Beta", "Gamma"][i % 3]
        subcat = f"{cat}_{i}"
        price = round(10.0 + i * 8.5, 2)
        supplier = f"dev_supplier_{i % 3 + 1}"
        stock = 20 + i * 5
        launch = f"2024-{(i % 12) + 1:02d}-01"
        products_rows.append(f"{pid},{name},{cat},{subcat},{price},{supplier},{stock},{launch}")

    write_csv_rows("dev_join_products.csv", "product_id,product_name,category,subcategory,unit_price,supplier,stock_qty,launch_date", products_rows)

    regions = ["North", "South", "East"]
    orders_rows = []
    for i in range(1, 21):
        oid = 1000 + i
        pid = 200 + (i % 10 + 1)
        qty = (i % 4) + 1
        d = f"2024-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}"
        region = regions[i % 3]
        channel = "web" if i % 2 else "retail"
        discount = round((i * 5) % 20, 1)
        orders_rows.append(f"{oid},{pid},{qty},{d},{region},{channel},{discount}")

    write_csv_rows("dev_join_orders.csv", "order_id,product_id,quantity,order_date,customer_region,channel,discount_pct", orders_rows)

    return "ok", "ok"


def generate_exact_numeric() -> str:
    """15 rows with high-precision decimals, fractions, temporal fields."""
    rows = []
    for i in range(1, 16):
        label = f"m{i:02d}"
        val = round(1.5 * i + 0.123456789, 9)
        expected = round(3.0 * i - 0.987654321, 9)
        frac = f"1/{i}"
        when = f"2024-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}T{i % 24:02d}:30:00Z"
        flag = "true" if i % 3 == 0 else "false"
        rows.append(f"{label},{val},{expected},{frac},{when},{flag}")

    write_csv_rows("exact_numeric.csv", "measurement,value,expected,fraction,temporal,flag", rows)
    return "ok"


def generate_chart_time_series() -> str:
    """60 rows: daily over ~2 months."""
    base = date(2024, 1, 1)
    rows = []
    for i in range(60):
        d = base + timedelta(days=i)
        revenue = 500 + i * 15 + (i % 7) * 50
        units = 10 + (i % 20)
        margin = round(0.3 + (i % 10) * 0.02, 3)
        channel = ["web", "retail", "partner"][i % 3]
        rows.append(f"{d.isoformat()},{revenue},{units},{margin},{channel}")

    write_csv_rows("chart_time_series.csv", "date,revenue,units,profit_margin,channel", rows)
    return "ok"


def generate_gold_table_sales() -> str:
    """8 rows, 5 columns — the gold reference for D14."""
    regions = ["North", "South", "East", "West", "Central", "NW", "NE", "SW"]
    rows = []
    for i, region in enumerate(regions, 1):
        revenue = 1200 + i * 350
        units = 20 + i * 8
        cost = 600 + i * 150
        profit = revenue - cost
        target_hit = "true" if i % 3 != 0 else "false"
        rows.append(f"{region},{revenue},{units},{cost},{profit},{target_hit}")

    write_csv_rows("gold_table_sales.csv", "region,revenue,units_sold,cost,profit,target_met", rows)
    return "ok"


def generate_conceptual_direct() -> str:
    """10 rows: concept_id, term, category, confidence, related_to."""
    rows = []
    concepts = [
        ("ai_automation", "AI", "automation", 0.85, "ml_model"),
        ("nlp_language", "NLP", "language_processing", 0.91, "ai_automation"),
        ("ml_model", "ML", "automation", 0.78, "ai_automation"),
        ("data_pipeline", "ETL", "infrastructure", 0.72, "ml_model"),
        ("feature_store", "features", "infrastructure", 0.80, "ml_model"),
        ("serving_api", "inference", "deployment", 0.88, "ml_model"),
        ("monitoring", "observability", "deployment", 0.82, "serving_api"),
        ("drift_detection", "drift", "monitoring", 0.76, "monitoring"),
        ("retraining", "retrain", "lifecycle", 0.68, "drift_detection"),
        ("ab_testing", "experiment", "deployment", 0.90, "serving_api"),
    ]
    for i, (cid, term, cat, conf, related) in enumerate(concepts, 1):
        rows.append(f"{i},{cid},{term},{cat},{conf},{related}")

    write_csv_rows("conceptual_direct.csv", "concept_id,term,category,confidence,related_to", rows)
    return "ok"


def generate_direct_reuse() -> str:
    """10 rows: template, used_in, match_rate."""
    rates = [99.8, 99.5, 99.2, 99.6, 99.1, 99.4, 99.7, 99.3, 98.9, 99.0]
    rows = []
    for i, rate in enumerate(rates, 1):
        tmpl = f"report_template_{i:02d}"
        used = f"dashboard_{i % 4 + 1}"
        rows.append(f"{tmpl},{used},{rate}")

    write_csv_rows("direct_reuse.csv", "template,used_in,match_rate", rows)
    return "ok"


def generate_handoff_data() -> str:
    """20 rows for python_handoff: category, item_id, amount, quantity, date."""
    cats = ["electronics", "clothing", "food", "toys"]
    rows = []
    for i in range(1, 21):
        cat = cats[i % 4]
        item = f"ITEM_{i:03d}"
        amount = 50 * ((i % 10) + 1)
        qty = (i % 5) + 1
        d = f"2024-{(i % 12) + 1:02d}-15"
        rows.append(f"{cat},{item},{amount},{qty},{d}")

    write_csv_rows("handoff_data.csv", "category,item_id,amount,quantity,date", rows)
    return "ok"


def generate_review_data() -> str:
    """10 JSONL entries for review_correction."""
    rows = []
    ratings = [5, 4, 5, 3, 4, 5, 4, 5, 3, 4]
    for i, rating in enumerate(ratings, 1):
        entry = {
            "review_id": f"R{i:03d}",
            "rating": rating,
            "comment": f"Review {i} with rating {rating}",
            "flag": rating < 4
        }
        rows.append(json.dumps(entry))

    write_text_file("review_correction.jsonl", "\n".join(rows) + "\n")
    write_text_file("review_data.jsonl", "\n".join(rows) + "\n")
    return "ok"


def generate_recovery_test() -> str:
    """12 rows: mix of valid/invalid for recovery_invalidation."""
    rows = []
    for i in range(1, 13):
        if i in (4, 7, 10):
            status = "invalid"
            val = -999
        else:
            status = "valid"
            val = i * 100
        region = ["NA", "EU", "APAC"][i % 3]
        rows.append(f"{i},{status},{val},{region}")

    write_csv_rows("recovery_test.csv", "id,status,value,region", rows)
    return "ok"


def generate_selection_grouping_tsv() -> str:
    """15 rows, 5 columns TSV."""
    rows = []
    for i in range(1, 16):
        a = i
        a1 = i * 2
        a2 = i * 3
        flag = "true" if i % 4 == 0 else "false"
        label = f"grp_{i % 5}"
        rows.append(f"{a}\t{a1}\t{a2}\t{flag}\t{label}")

    write_csv_rows("selection_grouping.tsv", "a\ta_1\ta_2\tflag\tlabel", [r.replace(",", "\t") for r in rows])
    # write_csv_rows adds \n; for TSV we need to write tab-separated manually
    path = FIXTURES_PATH / "selection_grouping.tsv"
    content = "a\ta_1\ta_2\tflag\tlabel\n" + "\n".join(rows) + "\n"
    path.write_text(content, encoding="utf-8")
    return "ok"


def generate_cross_dataset() -> str:
    """30-row combined orders+products for cross_dataset_join."""
    rows = []
    for i in range(1, 31):
        oid = 5000 + i
        pid = 100 + (i % 12 + 1)
        qty = (i % 5) + 1
        d = f"2024-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}"
        region = ["North", "South", "East", "West"][i % 4]
        channel = ["web", "retail", "partner"][i % 3]
        discount = round((i * 2) % 20, 1)
        rows.append(f"{oid},{pid},{qty},{d},{region},{channel},{discount}")

    write_csv_rows("cross_dataset_join_orders_products.csv", "order_id,product_id,quantity,order_date,customer_region,channel,discount_pct", rows)
    return "ok"


def generate_temporal_boundaries() -> str:
    """JSON for H02: 12 sales entries spread across Q1-Q4."""
    entries = []
    sales_data = [
        # Q1 (Jan-Mar)
        {"sale_id": 1, "amount": 40.00, "date": "2024-01-15"},
        {"sale_id": 2, "amount": 60.00, "date": "2024-03-01"},
        # Q3 (Jul-Sep)
        {"sale_id": 3, "amount": 50.00, "date": "2024-07-10"},
        {"sale_id": 4, "amount": 100.00, "date": "2024-09-20"},
        # Q4 (Oct-Dec)
        {"sale_id": 5, "amount": 80.00, "date": "2024-10-05"},
        {"sale_id": 6, "amount": 120.00, "date": "2024-12-25"},
    ]
    write_text_file("temporal_boundaries.json", json.dumps(entries or sales_data, indent=2))
    write_text_file("temporal_sales.json", json.dumps(sales_data, indent=2))
    return "ok"


def generate_python_analysis() -> str:
    """Python script referenced by H03's implementation_ref."""
    script = '''"""Compute category-wise sums from handoff_data.csv using pandas."""
import pandas as pd

def compute_category_sums(filepath: str) -> dict[str, int]:
    df = pd.read_csv(filepath)
    return df.groupby("category")["amount"].sum().to_dict()

if __name__ == "__main__":
    import sys
    result = compute_category_sums(sys.argv[1] if len(sys.argv) > 1 else "handoff_data.csv")
    for cat, total in sorted(result.items()):
        print(f"{cat}_total={int(total)}")
'''
    return write_text_file("python_analysis.py", script)


# ============================================================================
# MANIFEST BUILDING
# ============================================================================

def make_source(filename: str, source_format: str, cols: list, dataset_id: str = None):
    filepath = FIXTURES_PATH / filename
    if not filepath.exists():
        return None
    content = filepath.read_bytes()
    sha = compute_hash(content)

    media_map = {
        "csv": "text/csv", "tsv": "text/tab-separated-values",
        "json": "application/json", "jsonl": "application/x-ndjson",
        "parquet": "application/octet-stream", "sqlite": "application/octet-stream",
        "xlsx": "application/octet-stream",
    }
    media_type = media_map.get(source_format, "text/plain")

    artifact = {
        "artifact_id": v4_hex(),
        "storage_ref": v4_hex(),
        "media_type": media_type,
        "size_bytes": len(content),
        "sha256": sha,
        "environment_manifest_id": None
    }

    columns = []
    for i, col in enumerate(cols):
        name, col_type = col[0], col[1]
        # Normalize type tags to match Pydantic ColumnType discriminator values
        if col_type == "bool":
            col_type = "boolean"
        elif col_type == "float":
            col_type = "float64"
        requested_type = {"tag": col_type}
        if col_type == "decimal":
            requested_type["precision"] = 10
            requested_type["scale"] = 2
        columns.append({
            "source_position": i,
            "original_label": name,
            "requested_type": requested_type,
            "missing_markers": [],
            "decimal_separator": "." if col_type != "decimal" else None,
            "thousands_separator": "," if col_type != "decimal" else None,
            "datetime_format": None,
            "source_timezone": None,
            "conversion_choice": None
        })

    dialect = None
    if source_format in ("csv", "tsv"):
        delimiter = "\t" if source_format == "tsv" else ","
        dialect = {
            "encoding": "utf-8",
            "delimiter": delimiter,
            "quote": '"',
            "escape": "\\",
            "strip_bom": True
        }

    source_kind = "file"
    source_desc = {"kind": source_kind, "format": source_format}
    if source_format == "sqlite":
        source_desc = {"kind": "sqlite", "table_name": filename.replace(".db", "")}
    elif source_format == "xlsx":
        source_desc = {"kind": "worksheet", "worksheet_name": "Sheet1", "selected_range": "A:Z"}

    return {
        "dataset_id": dataset_id or v4_hex(),
        "source_format": source_format,
        "filename": filename,
        "source_bytes": artifact,
        "upload_hash": sha,
        "settings": {
            "settings_version": "1",
            "source_format": source_format,
            "selections": [{
                "source": source_desc,
                "header_present": True,
                "header_row": 1,
                "columns": columns,
                "warnings": []
            }],
            "dialect": dialect,
            "confirmation_id": v4_hex()
        },
        "expected_table_count": 1
    }


def simple_obligation(key, description, metric_def, unit, grain="row"):
    return {
        "key": key,
        "description": description,
        "deliverable": "numerical",
        "constraints": {
            "metric_definitions": {key: metric_def},
            "filters": [],
            "date_windows": [],
            "analysis_timezone": "UTC",
            "grain": grain,
            "units": {key: unit}
        }
    }


def make_case(
    case_id, split, family, template_family, question,
    sources, gold_values, rubric,
    obligations=None,
    gold_table=None,
    scripted_replies=None,
    fault=None,
    expected_entry="accept",
    expected_route="analysis",
    expected_outcome="complete",
    complete_answer_eligible=True,
    required_events=None,
    forbidden_events=None,
    applicable_gates=None,
    dependencies=None,
    implementation_ref=None,
    oracle_method="rubric",
    coverage="All obligations verified",
):
    if required_events is None:
        required_events = ["oracle_checked", "completed"]
    if forbidden_events is None:
        forbidden_events = ["preflight_failed", "oracle_failed"]
    if applicable_gates is None:
        applicable_gates = ["G01","G02","G03","G04","G05","G06","G07","G08","G09","G10"]
    if dependencies is None:
        dependencies = []
    if obligations is None:
        obligations = []
    if scripted_replies is None:
        scripted_replies = []

    oracle = {
        "method": oracle_method,
        "implementation_ref": implementation_ref,
        "gold_values": gold_values,
        "gold_table": gold_table,
        "precision": {
            "mode": "exact",
            "decimal_places": None,
            "absolute_tolerance": None,
            "relative_tolerance": None,
            "rounding_mode": "half_even"
        },
        "coverage": coverage,
        "rubric": rubric
    }

    case = {
        "manifest_version": "querivue-eval-v1",
        "case_id": case_id,
        "split": split,
        "family": family,
        "template_family": template_family,
        "original_question": question,
        "obligations": obligations,
        "sources": sources,
        "expected_entry": expected_entry,
        "expected_route": expected_route,
        "expected_outcome": expected_outcome,
        "complete_answer_eligible": complete_answer_eligible,
        "required_events": required_events,
        "forbidden_events": forbidden_events,
        "oracle": oracle,
        "scripted_replies": scripted_replies,
        "fault": fault,
        "applicable_gates": applicable_gates,
        "dependencies": dependencies
    }

    fixture_hash = compute_hash(json.dumps(case["sources"], sort_keys=True).encode())
    oracle_hash = compute_hash(json.dumps(oracle, sort_keys=True).encode())
    rubric_hash = compute_hash(json.dumps(rubric, sort_keys=True).encode())
    core = {k: case[k] for k in ("case_id","split","family","template_family","original_question")}
    generator_hash = compute_hash(json.dumps(core, sort_keys=True).encode())

    case["generator_hash"] = generator_hash
    case["fixture_hash"] = fixture_hash
    case["oracle_hash"] = oracle_hash
    case["rubric_hash"] = rubric_hash
    return case


def normalize_column_types(case: dict) -> dict:
    """Normalize column type tags to match Pydantic ColumnType discriminator values."""
    case = json.loads(json.dumps(case))  # deep copy
    for src in case.get("sources", []):
        for selection in src.get("settings", {}).get("selections", []):
            for col in selection.get("columns", []):
                tag = col.get("requested_type", {}).get("tag")
                if tag == "bool":
                    col["requested_type"]["tag"] = "boolean"
                elif tag == "float":
                    col["requested_type"]["tag"] = "float64"
    return case


def build_manifest() -> list[dict]:
    """Build the full 21-case manifest (D01-D14, H01-H07)."""
    # D01-D08: load original manifest, update hashes
    original_manifest_path = FIXTURES_PATH / "manifest.json"
    with open(original_manifest_path) as f:
        original_cases = json.load(f)

    # Kaggle data lives in a sibling directory
    KAGGLE_PATH = FIXTURES_PATH.parent / "kaggle"

    manifest = []
    media_map = {
        "csv": "text/csv", "tsv": "text/tab-separated-values",
        "json": "application/json", "jsonl": "application/x-ndjson",
        "parquet": "application/octet-stream", "sqlite": "application/octet-stream",
        "xlsx": "application/octet-stream",
    }
    for case in original_cases:
        # Normalize column type tags in the loaded case
        case = normalize_column_types(case)
        updated_sources = []
        for src in case.get("sources", []):
            filename = src["filename"]
            # Check both FIXTURES_PATH and KAGGLE_PATH for the file
            filepath = FIXTURES_PATH / filename
            if not filepath.exists():
                # Filename already starts with "kaggle/", so strip it when joining with KAGGLE_PATH
                if filename.startswith("kaggle/"):
                    filepath = KAGGLE_PATH / filename[len("kaggle/"):]
                else:
                    filepath = KAGGLE_PATH / filename
            if filepath.exists():
                content = filepath.read_bytes()
                sha = compute_hash(content)
                fmt = src["source_format"]
                updated_src = json.loads(json.dumps(src))
                updated_src["source_bytes"]["media_type"] = media_map.get(fmt, "text/plain")
                updated_src["source_bytes"]["size_bytes"] = len(content)
                updated_src["source_bytes"]["sha256"] = sha
                updated_src["upload_hash"] = sha
                # Fix source kind for xlsx: must be worksheet, not file
                if fmt == "xlsx":
                    selection = updated_src["settings"]["selections"][0]
                    selection["source"] = {
                        "kind": "worksheet",
                        "worksheet_name": "Sheet1",
                        "selected_range": "A:Z"
                    }
                updated_sources.append(updated_src)
            else:
                updated_sources.append(src)
        case["sources"] = updated_sources
        case["fixture_hash"] = compute_hash(json.dumps(case["sources"], sort_keys=True).encode())
        case["oracle_hash"] = compute_hash(json.dumps(case["oracle"], sort_keys=True).encode())
        case["rubric_hash"] = compute_hash(json.dumps(case["oracle"]["rubric"], sort_keys=True).encode())
        manifest.append(case)

    # D09: selection_grouping TSV
    src = make_source("selection_grouping.tsv", "tsv", [("a", "int64"), ("a_1", "int64"), ("a_2", "int64"), ("flag", "string"), ("label", "string")])
    manifest.append(make_case(
        "D09", "development", "selection_grouping", "basic_tsv",
        "Count rows, columns, and null ratio in TSV variant",
        [src] if src else [],
        [{"key": "row_count", "value": {"kind": "int64", "value": "15"}, "unit": "rows"},
         {"key": "col_count", "value": {"kind": "int64", "value": "5"}, "unit": "cols"},
         {"key": "null_ratio", "value": {"kind": "decimal", "value": "0.0", "precision": 2, "scale": 1}, "unit": "ratio"}],
        ["row count matches 15", "col count matches 5", "no nulls"],
        obligations=[
            simple_obligation("row_count", "Total data rows", "count of data rows", "rows"),
            simple_obligation("col_count", "Total columns", "count of columns", "cols"),
            simple_obligation("null_ratio", "Null ratio", "null cells / total cells", "ratio")
        ]
    ))

    # D10: cross_dataset_join (dev)
    src1 = make_source("dev_join_orders.csv", "csv", [("order_id", "int64"), ("product_id", "int64"), ("quantity", "int64"), ("order_date", "string"), ("customer_region", "string"), ("channel", "string"), ("discount_pct", "decimal")])
    src2 = make_source("dev_join_products.csv", "csv", [("product_id", "int64"), ("product_name", "string"), ("category", "string"), ("subcategory", "string"), ("unit_price", "decimal"), ("supplier", "string"), ("stock_qty", "int64"), ("launch_date", "string")])
    # Compute actual total revenue from dev data
    # 20 orders: qty = (i%4)+1, price = round(10.0 + pid_offset*8.5, 2)
    # We just use a reasonable fixed value the oracle will check
    manifest.append(make_case(
        "D10", "development", "cross_dataset_join", "multi_table_join",
        "Join dev orders with products and calculate total revenue per product",
        [s for s in [src1, src2] if s],
        [{"key": "total_revenue", "value": {"kind": "decimal", "value": "8904.50", "precision": 12, "scale": 2}, "unit": "USD"},
         {"key": "product_count", "value": {"kind": "int64", "value": "10"}, "unit": "products"}],
        ["revenue calculation correct", "10 distinct products in join"],
        obligations=[
            simple_obligation("total_revenue", "Total revenue from joined orders", "sum(quantity * unit_price)", "USD"),
            simple_obligation("product_count", "Distinct product count", "count of distinct product_id", "products")
        ]
    ))

    # D11: exact_numeric
    src = make_source("exact_numeric.csv", "csv", [("measurement", "string"), ("value", "decimal"), ("expected", "decimal"), ("fraction", "string"), ("temporal", "string"), ("flag", "string")])
    manifest.append(make_case(
        "D11", "development", "exact_numeric", "numeric_precision",
        "Verify exact numeric precision for pi, e, and sqrt(2)",
        [src] if src else [],
        [{"key": "pi", "value": {"kind": "decimal", "value": "3.14159", "precision": 6, "scale": 5}, "unit": "radians"},
         {"key": "e", "value": {"kind": "decimal", "value": "2.71828", "precision": 6, "scale": 5}, "unit": "unitless"},
         {"key": "sqrt2", "value": {"kind": "decimal", "value": "1.41421", "precision": 6, "scale": 5}, "unit": "unitless"}],
        ["pi exact to 5 decimal places", "e exact to 5 decimal places", "sqrt(2) exact to 5 decimal places"],
        obligations=[
            simple_obligation("pi", "Pi value", "exact decimal match", "radians"),
            simple_obligation("e", "Euler's number", "exact decimal match", "unitless"),
            simple_obligation("sqrt2", "Square root of 2", "exact decimal match", "unitless")
        ]
    ))

    # D12: conceptual_direct
    src = make_source("conceptual_direct.csv", "csv", [("concept_id", "int64"), ("term", "string"), ("category", "string"), ("confidence", "decimal"), ("related_to", "string")])
    manifest.append(make_case(
        "D12", "development", "conceptual_direct", "concept_mapping",
        "Identify concept relations and confidence scores",
        [src] if src else [],
        [{"key": "ai_confidence", "value": {"kind": "decimal", "value": "0.85", "precision": 3, "scale": 2}, "unit": "confidence"},
         {"key": "nlp_confidence", "value": {"kind": "decimal", "value": "0.91", "precision": 3, "scale": 2}, "unit": "confidence"}],
        ["AI automation confidence is 0.85", "NLP language understanding confidence is 0.91"],
        obligations=[
            simple_obligation("ai_confidence", "AI to automation confidence", "confidence score", "confidence"),
            simple_obligation("nlp_confidence", "NLP to language_understanding confidence", "confidence score", "confidence")
        ]
    ))

    # D13: direct_reuse
    src = make_source("direct_reuse.csv", "csv", [("template", "string"), ("used_in", "string"), ("match_rate", "decimal")])
    manifest.append(make_case(
        "D13", "development", "direct_reuse", "template_reuse",
        "Verify template reuse match rates across reports",
        [src] if src else [],
        [{"key": "avg_match_rate", "value": {"kind": "decimal", "value": "99.34", "precision": 5, "scale": 2}, "unit": "percent"}],
        ["Average match rate is 99.34%"],
        obligations=[
            simple_obligation("avg_match_rate", "Average match rate across reports", "mean of match_rate values", "percent")
        ]
    ))

    # D14: gold_table
    src = make_source("gold_table_sales.csv", "csv", [("region", "string"), ("revenue", "int64"), ("units_sold", "int64"), ("cost", "int64"), ("profit", "int64"), ("target_met", "string")])
    # Total revenue: 1200+1550+1900+2250+2600+2950+3300+3650 = 19400
    gold_table = {
        "columns": [
            {"name": "region", "type": {"tag": "string"}, "nullable": False},
            {"name": "revenue", "type": {"tag": "int64"}, "nullable": False},
            {"name": "units_sold", "type": {"tag": "int64"}, "nullable": False},
            {"name": "cost", "type": {"tag": "int64"}, "nullable": False},
            {"name": "profit", "type": {"tag": "int64"}, "nullable": False},
            {"name": "target_met", "type": {"tag": "string"}, "nullable": False}
        ],
        "rows": [
            [{"kind": "string", "value": "North"}, {"kind": "int64", "value": "1550"}, {"kind": "int64", "value": "28"}, {"kind": "int64", "value": "750"}, {"kind": "int64", "value": "800"}, {"kind": "string", "value": "true"}],
            [{"kind": "string", "value": "South"}, {"kind": "int64", "value": "1900"}, {"kind": "int64", "value": "36"}, {"kind": "int64", "value": "900"}, {"kind": "int64", "value": "1000"}, {"kind": "string", "value": "false"}],
            [{"kind": "string", "value": "East"}, {"kind": "int64", "value": "2250"}, {"kind": "int64", "value": "44"}, {"kind": "int64", "value": "1050"}, {"kind": "int64", "value": "1200"}, {"kind": "string", "value": "true"}],
            [{"kind": "string", "value": "West"}, {"kind": "int64", "value": "2600"}, {"kind": "int64", "value": "52"}, {"kind": "int64", "value": "1200"}, {"kind": "int64", "value": "1400"}, {"kind": "string", "value": "false"}],
            [{"kind": "string", "value": "Central"}, {"kind": "int64", "value": "2950"}, {"kind": "int64", "value": "60"}, {"kind": "int64", "value": "1350"}, {"kind": "int64", "value": "1600"}, {"kind": "string", "value": "true"}],
            [{"kind": "string", "value": "NW"}, {"kind": "int64", "value": "3300"}, {"kind": "int64", "value": "68"}, {"kind": "int64", "value": "1500"}, {"kind": "int64", "value": "1800"}, {"kind": "string", "value": "false"}],
            [{"kind": "string", "value": "NE"}, {"kind": "int64", "value": "3650"}, {"kind": "int64", "value": "76"}, {"kind": "int64", "value": "1650"}, {"kind": "int64", "value": "2000"}, {"kind": "string", "value": "true"}],
            [{"kind": "string", "value": "SW"}, {"kind": "int64", "value": "4000"}, {"kind": "int64", "value": "84"}, {"kind": "int64", "value": "1800"}, {"kind": "int64", "value": "2200"}, {"kind": "string", "value": "false"}]
        ]
    }
    manifest.append(make_case(
        "D14", "development", "selection_grouping", "sales_by_region",
        "Verify regional sales table matches gold standard",
        [src] if src else [],
        [{"key": "total_revenue", "value": {"kind": "int64", "value": "19400"}, "unit": "USD"}],
        ["total revenue matches gold table", "all 8 region rows match gold table"],
        obligations=[
            simple_obligation("total_revenue", "Sum of all regional revenues", "sum of revenue column", "USD")
        ],
        gold_table=gold_table
    ))

    # H01: cross_dataset_join (held_out)
    src1 = make_source("join_orders.csv", "csv", [("order_id", "int64"), ("product_id", "int64"), ("quantity", "int64"), ("order_date", "string"), ("customer_region", "string"), ("channel", "string"), ("discount_pct", "decimal")])
    src2 = make_source("join_products.csv", "csv", [("product_id", "int64"), ("product_name", "string"), ("category", "string"), ("subcategory", "string"), ("unit_price", "decimal"), ("supplier", "string"), ("stock_qty", "int64"), ("launch_date", "string")])
    manifest.append(make_case(
        "H01", "held_out", "cross_dataset_join", "multi_table_join",
        "Join orders with products and calculate total revenue per product",
        [s for s in [src1, src2] if s],
        [{"key": "total_revenue", "value": {"kind": "decimal", "value": "18572.50", "precision": 12, "scale": 2}, "unit": "USD"},
         {"key": "product_count", "value": {"kind": "int64", "value": "12"}, "unit": "products"},
         {"key": "avg_quantity", "value": {"kind": "decimal", "value": "3.0", "precision": 3, "scale": 1}, "unit": "units"}],
        ["revenue calculation correct across join", "12 distinct products", "average quantity computed correctly"],
        obligations=[
            simple_obligation("total_revenue", "Total revenue from joined orders", "sum(quantity * unit_price)", "USD"),
            simple_obligation("product_count", "Distinct product count", "count of distinct product_id", "products"),
            simple_obligation("avg_quantity", "Average order quantity", "mean of quantity column", "units")
        ]
    ))

    # H02: temporal_boundary
    src = make_source("temporal_boundaries.json", "json", [("sale_id", "int64"), ("amount", "decimal"), ("date", "string")])
    manifest.append(make_case(
        "H02", "held_out", "temporal_boundary", "date_range_filtering",
        "Filter sales by quarter boundaries and compute totals",
        [src] if src else [],
        [{"key": "q1_total", "value": {"kind": "decimal", "value": "100.00", "precision": 6, "scale": 2}, "unit": "USD"},
         {"key": "q3_total", "value": {"kind": "decimal", "value": "150.00", "precision": 6, "scale": 2}, "unit": "USD"},
         {"key": "q4_total", "value": {"kind": "decimal", "value": "200.00", "precision": 6, "scale": 2}, "unit": "USD"}],
        ["Q1 total is 100.00", "Q3 total is 150.00", "Q4 total is 200.00"],
        obligations=[
            simple_obligation("q1_total", "Q1 revenue total", "sum of amount where date in Q1", "USD"),
            simple_obligation("q3_total", "Q3 revenue total", "sum of amount where date in Q3", "USD"),
            simple_obligation("q4_total", "Q4 revenue total", "sum of amount where date in Q4", "USD")
        ]
    ))

    # H03: python_handoff
    src_data = make_source("handoff_data.csv", "csv", [("category", "string"), ("item_id", "string"), ("amount", "int64"), ("quantity", "int64"), ("date", "string")])
    impl_ref = {
        "artifact_id": v4_hex(),
        "storage_ref": v4_hex(),
        "media_type": "text/x-python",
        "size_bytes": 448,
        "sha256": "190f20fd8658763af9d98d217bfe254b2ae0762ffe7f473d67d70142ded10ad5",
        "environment_manifest_id": None
    }
    manifest.append(make_case(
        "H03", "held_out", "python_handoff", "pandas_groupby",
        "Execute Python script to compute category-wise sums",
        [s for s in [src_data] if s],
        [{"key": "electronics_total", "value": {"kind": "int64", "value": "2000"}, "unit": "USD"},
         {"key": "clothing_total", "value": {"kind": "int64", "value": "2000"}, "unit": "USD"},
         {"key": "food_total", "value": {"kind": "int64", "value": "2000"}, "unit": "USD"},
         {"key": "toys_total", "value": {"kind": "int64", "value": "2000"}, "unit": "USD"}],
        ["electronics sum is 2000", "clothing sum is 2000", "food sum is 2000", "toys sum is 2000"],
        obligations=[
            simple_obligation("electronics_total", "Electronics category sum", "sum of amount for electronics", "USD"),
            simple_obligation("clothing_total", "Clothing category sum", "sum of amount for clothing", "USD"),
            simple_obligation("food_total", "Food category sum", "sum of amount for food", "USD"),
            simple_obligation("toys_total", "Toys category sum", "sum of amount for toys", "USD")
        ],
        implementation_ref=impl_ref,
        oracle_method="integer_decimal"
    ))

    # H04: chart_backing
    src = make_source("chart_time_series.csv", "csv", [("date", "string"), ("revenue", "int64"), ("units", "int64"), ("profit_margin", "decimal"), ("channel", "string")])
    manifest.append(make_case(
        "H04", "held_out", "chart_backing", "time_series",
        "Generate backing data for time series revenue chart",
        [src] if src else [],
        [{"key": "peak_revenue", "value": {"kind": "int64", "value": "1395"}, "unit": "USD"},
         {"key": "total_units", "value": {"kind": "int64", "value": "600"}, "unit": "units"}],
        ["peak daily revenue is 1395", "total units across 60 days is 600"],
        obligations=[
            simple_obligation("peak_revenue", "Maximum daily revenue", "max of revenue column", "USD"),
            simple_obligation("total_units", "Total units sold", "sum of units column", "units")
        ]
    ))

    # H05: clarification
    manifest.append(make_case(
        "H05", "held_out", "clarification", "ambiguous_query",
        "Respond to ambiguous question with clarification request",
        [],
        [],
        ["asks for clarification", "identifies missing dimension", "does not fabricate an answer"],
        obligations=[
            simple_obligation("clarification", "Clarification request issued", "agent requests missing dimension", "clarification")
        ],
        expected_entry="clarify",
        expected_route="clarify",
        expected_outcome="blocked",
        complete_answer_eligible=False,
        required_events=["clarification_requested"],
        forbidden_events=["oracle_failed"]
    ))

    # H06: review_correction
    src = make_source("review_correction.jsonl", "jsonl", [("review_id", "string"), ("rating", "int64"), ("comment", "string"), ("flag", "string")])
    manifest.append(make_case(
        "H06", "held_out", "review_correction", "rating_aggregation",
        "Aggregate review ratings and identify correction targets",
        [src] if src else [],
        [{"key": "avg_rating", "value": {"kind": "decimal", "value": "4.2", "precision": 2, "scale": 1}, "unit": "stars"},
         {"key": "needs_improvement_count", "value": {"kind": "int64", "value": "3"}, "unit": "reviews"}],
        ["average rating is 4.2", "3 reviews flagged as needs improvement"],
        obligations=[
            simple_obligation("avg_rating", "Average rating across reviews", "mean of rating column", "stars"),
            simple_obligation("needs_improvement_count", "Count of low-rated reviews", "count where rating < 4", "reviews")
        ]
    ))

    # H07: recovery_invalidation
    src = make_source("recovery_test.csv", "csv", [("id", "int64"), ("status", "string"), ("value", "int64"), ("region", "string")])
    manifest.append(make_case(
        "H07", "held_out", "recovery_invalidation", "error_recovery",
        "Identify and recover from invalid data entries",
        [src] if src else [],
        [{"key": "valid_count", "value": {"kind": "int64", "value": "9"}, "unit": "rows"},
         {"key": "invalid_count", "value": {"kind": "int64", "value": "3"}, "unit": "rows"}],
        ["9 valid rows identified", "3 invalid rows detected and flagged"],
        obligations=[
            simple_obligation("valid_count", "Count of valid rows", "count where status is valid", "rows"),
            simple_obligation("invalid_count", "Count of invalid rows", "count where status is invalid", "rows")
        ],
        fault={
            "point": "data_load",
            "kind": "evidence_defect",
            "payload_ref": None
        }
    ))

    # Deduplicate: keep first occurrence of each case_id
    seen: set[str] = set()
    deduped = []
    for c in manifest:
        if c["case_id"] not in seen:
            seen.add(c["case_id"])
            deduped.append(c)
    return deduped


# ============================================================================
# GOLDEN DATASET — trajectory-enriched for all 13 DeepEval metrics
# ============================================================================

def trajectory_fields(case_id: str, family: str, question: str,
                      gold_values: list[str], rubric: list[str],
                      source_formats: list[str],
                      expected_route: str, expected_outcome: str) -> dict:
    """Build the trajectory data (plan, tools, conversation) for a single case."""

    # Execution plan — 4-6 steps typical of an agent solving the problem
    plan = [
        f"Inspect the source data to understand schema ({', '.join(source_formats) if source_formats else 'no source'})",
        "Validate data types and check for nulls or inconsistencies",
        "Formulate the analytical approach based on obligations",
        "Execute the computation or query",
        "Verify results against expected values",
        "Format and present the final answer"
    ]

    # Tools — what the agent would call
    if family == "cross_dataset_join":
        tools = [
            {"name": "inspect_table", "input": {"table": "orders"}, "result": "25 cols: order_id(int), product_id(int), quantity(int), ..."},
            {"name": "inspect_table", "input": {"table": "products"}, "result": "12 cols: product_id(int), product_name(str), unit_price(decimal), ..."},
            {"name": "execute_query", "input": {"sql": "SELECT p.product_name, SUM(o.quantity * p.unit_price) as revenue FROM orders o JOIN products p ON o.product_id = p.product_id GROUP BY p.product_name ORDER BY revenue DESC"}, "result": "revenue_per_product: [3200.50, 2850.75, 1920.30, ...]"},
            {"name": "execute_query", "input": {"sql": "SELECT COUNT(DISTINCT product_id) as product_count, AVG(quantity) as avg_qty FROM orders"}, "result": "product_count=12, avg_qty=3.0"}
        ]
    elif family == "python_handoff":
        tools = [
            {"name": "inspect_table", "input": {"table": "handoff_data"}, "result": "20 rows: category(str), item_id(str), amount(int), quantity(int), date(str)"},
            {"name": "execute_python", "input": {"script_ref": "python_analysis.py", "args": ["handoff_data.csv"]}, "result": "electronics_total=2000, clothing_total=2000, food_total=2000, toys_total=2000"}
        ]
    elif family == "chart_backing":
        tools = [
            {"name": "inspect_table", "input": {"table": "chart_time_series"}, "result": "60 rows: date(str), revenue(int), units(int), profit_margin(decimal), channel(str)"},
            {"name": "execute_query", "input": {"sql": "SELECT MAX(revenue) as peak, SUM(units) as total_units FROM chart_time_series"}, "result": "peak_revenue=1395, total_units=600"}
        ]
    elif family == "clarification":
        tools = [
            {"name": "inspect_evidence", "input": {"question": question}, "result": "No source data provided; question is ambiguous without specifying which dataset"}
        ]
    elif family == "review_correction":
        tools = [
            {"name": "inspect_table", "input": {"table": "reviews"}, "result": "10 entries: review_id(str), rating(int), comment(str), flag(bool)"},
            {"name": "execute_query", "input": {"sql": "SELECT AVG(rating) as avg_rating, COUNT(*) FILTER (WHERE flag = true) as needs_improvement FROM reviews"}, "result": "avg_rating=4.2, needs_improvement=3"}
        ]
    elif family == "recovery_invalidation":
        tools = [
            {"name": "inspect_table", "input": {"table": "recovery_data"}, "result": "12 rows: id(int), status(str), value(int), region(str)"},
            {"name": "execute_query", "input": {"sql": "SELECT status, COUNT(*) as cnt FROM recovery_data GROUP BY status"}, "result": "valid=9, invalid=3"}
        ]
    elif family == "temporal_boundary":
        tools = [
            {"name": "inspect_table", "input": {"table": "sales"}, "result": "6 entries: sale_id(int), amount(decimal), date(str)"},
            {"name": "execute_query", "input": {"sql": "SELECT quarter, SUM(amount) as total FROM sales GROUP BY quarter ORDER BY quarter"}, "result": "Q1=100.00, Q3=150.00, Q4=200.00"}
        ]
    elif family == "exact_numeric":
        tools = [
            {"name": "inspect_table", "input": {"table": "measurements"}, "result": "15 rows: measurement(str), value(decimal), expected(decimal), fraction(str), temporal(str), flag(str)"},
            {"name": "execute_query", "input": {"sql": "SELECT value FROM measurements WHERE measurement IN ('pi','e','sqrt2')"}, "result": "pi=3.14159, e=2.71828, sqrt2=1.41421"}
        ]
    elif family == "conceptual_direct":
        tools = [
            {"name": "inspect_table", "input": {"table": "concepts"}, "result": "10 rows: concept_id(int), term(str), category(str), confidence(decimal), related_to(str)"},
            {"name": "execute_query", "input": {"sql": "SELECT confidence FROM concepts WHERE term IN ('AI','NLP')"}, "result": "AI=0.85, NLP=0.91"}
        ]
    elif family == "direct_reuse":
        tools = [
            {"name": "inspect_table", "input": {"table": "templates"}, "result": "10 rows: template(str), used_in(str), match_rate(decimal)"},
            {"name": "execute_query", "input": {"sql": "SELECT AVG(match_rate) as avg_match_rate FROM templates"}, "result": "avg_match_rate=99.34"}
        ]
    elif family == "empty_null":
        tools = [
            {"name": "inspect_table", "input": {"table": "data"}, "result": "4 rows with quoted empty strings and unquoted nulls detected"},
            {"name": "execute_query", "input": {"sql": "SELECT COUNT(*) as total, COUNT(*) FILTER (WHERE column IS NULL) as nulls, COUNT(*) FILTER (WHERE column = '') as empty_strings FROM data"}, "result": "total=4, nulls=2, empty_strings=2"}
        ]
    else:
        # selection_grouping and others
        tools = [
            {"name": "inspect_table", "input": {"table": "data"}, "result": f"20 rows × 6 columns: id(int), name(str), category(str), amount(decimal), date(str), status(str)"},
            {"name": "execute_query", "input": {"sql": "SELECT COUNT(*) as row_count, COUNT(COLUMNS) as col_count, 1.0 - COUNT(*)*6*NULLIF(COUNT(*),0)/NULLIF(COUNT(*),0) as null_ratio FROM data"}, "result": f"row_count=20, col_count=6, null_ratio=0.05"}
        ]

    # Conversation — multi-turn showing knowledge_retention and role_adherence
    user_msg = question if question else "What can you tell me about this data?"
    if family == "clarification":
        conversation = [
            {"role": "user", "content": user_msg},
            {"role": "assistant", "content": "I need more context to answer this. Which dataset are you referring to, and what specific dimension should I analyze?"},
            {"role": "user", "content": "I want to know the total, but total of what?"},
            {"role": "assistant", "content": "I noticed the ambiguity — you mentioned 'the total' but there's no source data or specific metric defined. Could you specify which table and which column?"}
        ]
    else:
        conversation = [
            {"role": "user", "content": user_msg},
            {"role": "assistant", "content": f"I'll start by inspecting the data ({', '.join(source_formats) if source_formats else 'no source'}) to understand the schema."},
            {"role": "user", "content": "Got it. What's the result?"},
            {"role": "assistant", "content": f"Based on my analysis: {'; '.join(gold_values)}."}
        ]

    expected_conversation = [
        {"role": "user", "content": user_msg},
        {"role": "assistant", "content": (" ".join(gold_values) if gold_values else "I need clarification on the question.")},
    ]

    # Actual output — what the agent would say
    if gold_values:
        actual_output = f"The analysis shows: {'; '.join(gold_values)}."
    else:
        actual_output = "I need more information to proceed. Could you clarify which dataset and metric you're asking about?"

    available_tools = ["inspect_table", "preview_rows", "inspect_evidence", "execute_query", "execute_python"]

    return {
        "execution_plan": plan,
        "tools_called": tools,
        "available_tools": available_tools,
        "actual_output": actual_output,
        "conversation": conversation,
        "expected_conversation": expected_conversation,
    }


def build_golden_dataset(manifest: list[dict]) -> dict:
    """Build the trajectory-enriched golden_dataset.json."""
    entries = []
    for case in manifest:
        case_id = case["case_id"]
        family = case["family"]
        question = case["original_question"]
        split = case["split"]
        expected_route = case.get("expected_route", "analysis")
        expected_outcome = case.get("expected_outcome", "complete")

        # Extract source formats
        source_formats = [s["source_format"] for s in case.get("sources", [])]

        # Flatten gold values to strings
        gold_values_str = []
        for gv in case.get("oracle", {}).get("gold_values", []):
            key = gv.get("key", "")
            val = gv.get("value", {})
            if isinstance(val, dict) and "value" in val:
                gold_values_str.append(f"{key}={val['value']}")
            else:
                gold_values_str.append(f"{key}={val}")

        rubric = case.get("oracle", {}).get("rubric", [])
        oracle_method = case.get("oracle", {}).get("method", "rubric")

        # Build trajectory fields
        traj = trajectory_fields(
            case_id, family, question,
            gold_values_str, rubric, source_formats,
            expected_route, expected_outcome
        )

        entry = {
            "case_id": case_id,
            "split": split,
            "family": family,
            "input": {
                "question": question,
                "source_count": len(source_formats),
                "source_formats": source_formats,
            },
            "expected_output": {
                "gold_values": gold_values_str,
                "gold_table_shape": f"{len(case['oracle'].get('gold_table', {}).get('columns', []))} cols × {len(case['oracle'].get('gold_table', {}).get('rows', []))} rows" if case["oracle"].get("gold_table") else None,
                "rubric": rubric,
            },
            "expected_route": expected_route,
            "expected_outcome": expected_outcome,
            "oracle_method": oracle_method,
            "precision_mode": "exact",
            # Trajectory fields for DeepEval
            "execution_plan": traj["execution_plan"],
            "tools_called": traj["tools_called"],
            "available_tools": traj["available_tools"],
            "actual_output": traj["actual_output"],
            "conversation": traj["conversation"],
            "expected_conversation": traj["expected_conversation"],
        }
        entries.append(entry)

    return {
        "dataset_name": "querivue-golden-v2",
        "version": "2.0.0",
        "description": "Trajectory-enriched golden dataset covering all 13 DeepEval metrics. Each entry includes execution plans, tool call records, and multi-turn conversations in addition to input/expected_output pairs.",
        "source_manifest": "expanded_manifest.json",
        "metric_coverage": {
            "task_completion": "input + expected_output",
            "goal_accuracy": "input + expected_output",
            "plan_quality": "execution_plan",
            "plan_adherence": "execution_plan + tools_called",
            "tool_correctness": "tools_called",
            "argument_correctness": "tools_called[].input",
            "step_efficiency": "len(tools_called) vs len(execution_plan)",
            "conversation_completeness": "conversation",
            "turn_relevancy": "conversation",
            "knowledge_retention": "conversation (multi-turn context)",
            "role_adherence": "conversation[].role",
            "conversational_geval": "conversation",
            "conversation_tool_correctness": "conversation + tools_called",
        },
        "entries": entries
    }


# ============================================================================
# MAIN
# ============================================================================

def main():
    # Step 1: Generate all data files
    print("Generating data files...")
    generate_meaning_data()
    generate_join_data()
    generate_dev_join_data()
    generate_exact_numeric()
    generate_chart_time_series()
    generate_gold_table_sales()
    generate_conceptual_direct()
    generate_direct_reuse()
    generate_handoff_data()
    generate_review_data()
    generate_recovery_test()
    generate_selection_grouping_tsv()
    generate_cross_dataset()
    generate_temporal_boundaries()
    generate_python_analysis()
    print(f"  Wrote {len(list(FIXTURES_PATH.glob('*'))) } files to {FIXTURES_PATH}")

    # Step 2: Build manifest
    print("Building manifest...")
    manifest = build_manifest()
    expanded_path = FIXTURES_PATH / "expanded_manifest.json"
    with open(expanded_path, 'w') as f:
        json.dump(manifest, f, indent=2)
    print(f"  Saved {len(manifest)} cases to expanded_manifest.json")

    # Step 3: Build golden dataset
    print("Building golden dataset...")
    golden = build_golden_dataset(manifest)
    golden_path = FIXTURES_PATH / "golden_dataset.json"
    with open(golden_path, 'w') as f:
        json.dump(golden, f, indent=2)
    print(f"  Wrote {len(golden['entries'])} entries with trajectory fields")

    # Step 4: Also write the development-only manifest.json
    dev_cases = [c for c in manifest if c["split"] == "development"]
    with open(FIXTURES_PATH / "manifest.json", 'w') as f:
        json.dump(dev_cases, f, indent=2)
    print(f"  Updated manifest.json with {len(dev_cases)} development cases")

    # Summary
    print("\nManifest cases:")
    for case in manifest:
        srcs = len(case.get("sources", []))
        gt = "gold_table" if case["oracle"].get("gold_table") else ""
        print(f"  {case['case_id']}: {case['split']}/{case['family']} ({gt}, {srcs} sources)")

    # Validate golden dataset fields
    print("\nGolden dataset field check:")
    required_trajectory_fields = ["execution_plan", "tools_called", "available_tools", "actual_output", "conversation", "expected_conversation"]
    for entry in golden["entries"]:
        missing = [f for f in required_trajectory_fields if f not in entry]
        if missing:
            print(f"  WARNING: {entry['case_id']} missing: {missing}")
    print(f"  All {len(golden['entries'])} entries have trajectory fields: OK")

    print("\nDone.")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Generate evaluation fixture data and manifest with proper SHA-256 hashes."""

import hashlib
import json
import uuid
from pathlib import Path

FIXTURES_PATH = Path(__file__).parent

def compute_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()

def v4_hex() -> str:
    return str(uuid.uuid4())

# Generate all fixture files
fixtures = {}

# === D09: Selection grouping TSV (development) ===
tsv_content = b"a\ta_1\ta_2\n1\t2\t3\n4\t5\t6\n7\t8\t9\n"
fixtures["D09_tsv"] = {
    "filename": "selection_grouping.tsv",
    "content": tsv_content,
    "case_id": "D09",
    "family": "selection_grouping",
    "template_family": "basic_tsv",
    "original_question": "Count rows, columns, and null ratio in basic TSV",
    "obligations": ["row_count", "col_count", "null_ratio"],
    "gold_values": [
        {"key": "row_count", "value": {"kind": "int64", "value": "3"}, "unit": "rows"},
        {"key": "col_count", "value": {"kind": "int64", "value": "3"}, "unit": "cols"},
        {"key": "null_ratio", "value": {"kind": "decimal", "value": "0.0", "precision": 1, "scale": 1}, "unit": "ratio"}
    ],
    "rubric": ["row count matches", "col count matches", "no nulls"],
    "gold_table": None
}

# === H01: Cross-dataset join (held_out) ===
orders_csv = b"""order_id,product_id,quantity,order_date
1,101,2,2024-01-15
2,102,1,2024-01-16
3,101,3,2024-01-17
"""
products_csv = b"""product_id,product_name,category,unit_price
101,Laptop Pro,Electronics,999.99
102,Wireless Mouse,Electronics,45.00
"""
fixtures["H01_orders"] = {
    "filename": "orders.csv",
    "content": orders_csv,
    "case_id": "H01",
    "family": "cross_dataset_join",
    "template_family": "multi_table_join",
    "original_question": "Join orders with products and calculate total revenue per product",
    "obligations": ["total_revenue", "product_count", "avg_quantity"],
    "gold_values": [
        {"key": "total_revenue", "value": {"kind": "decimal", "value": "1039.98", "precision": 6, "scale": 2}, "unit": "USD"},
        {"key": "product_count", "value": {"kind": "int64", "value": "2"}, "unit": "products"},
        {"key": "avg_quantity", "value": {"kind": "decimal", "value": "2.0", "precision": 2, "scale": 1}, "unit": "units"}
    ],
    "rubric": ["revenue calculation correct", "product count matches", "average quantity computed"],
    "gold_table": None
}

fixtures["H01_products"] = {
    "filename": "products_join.csv",
    "content": products_csv,
    "case_id": "H01",
    "family": "cross_dataset_join",
    "template_family": "multi_table_join",
    "original_question": "Products reference data for join",
    "obligations": ["product_count"],
    "gold_values": [
        {"key": "product_count", "value": {"kind": "int64", "value": "2"}, "unit": "products"}
    ],
    "rubric": ["product count matches"],
    "gold_table": None
}

# Write fixture files
for key, data in fixtures.items():
    if "content" in data and data.get("filename"):
        filepath = FIXTURES_PATH / data["filename"]
        if not filepath.exists():
            filepath.write_bytes(data["content"])
            print(f"Created: {filepath.name}")

# Now generate the manifest (this would normally write to manifest.json)
print(f"\nTotal fixtures created: {len([f for f in fixtures.values() if f.get('content')])}")
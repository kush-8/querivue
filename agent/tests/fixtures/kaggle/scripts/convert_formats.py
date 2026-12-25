#!/usr/bin/env python3
"""Convert each Kaggle raw CSV to a single mixed format (not all formats).

This follows the user's instruction: "multiple formats in all the fixtures, just mix it up"
— we assign one format per dataset across the 14 datasets.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
    import openpyxl
except ImportError:
    print("Missing pyarrow or openpyxl; install them first", file=sys.stderr)
    sys.exit(1)

ROOT = Path(__file__).resolve().parents[1]

# slug -> target format (mix it up)
FORMAT_ASSIGNMENT = {
    "iris": "json",
    "titanic": "tsv",
    "wine-quality": "parquet",
    "penguins": "jsonl",
    "world-happiness": "xlsx",
    "diabetes": "sqlite",
    "california-housing": "csv",  # keep as CSV (already)
    "netflix-titles": "json",
    "student-performance": "tsv",
    "boston-housing": "parquet",
    "mall-customers": "jsonl",
    "pokemon": "xlsx",
    "heart-disease": "sqlite",
    "countries": "csv",  # keep as CSV (already)
}


def read_csv_rows(csv_path: Path) -> list[dict]:
    import csv
    with csv_path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader)


def write_json(records: list[dict], out_path: Path) -> None:
    out_path.write_text(json.dumps(records, indent=2), encoding="utf-8")


def write_jsonl(records: list[dict], out_path: Path) -> None:
    out_path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")


def write_tsv(records: list[dict], out_path: Path) -> None:
    if not records:
        return
    headers = list(records[0].keys())
    lines = ["\t".join(headers)]
    for r in records:
        lines.append("\t".join(str(r.get(h, "")) for h in headers))
    out_path.write_text("\n".join(lines), encoding="utf-8")


def write_parquet(records: list[dict], out_path: Path) -> None:
    table = pa.Table.from_pylist(records)
    pq.write_table(table, str(out_path))


def write_xlsx(records: list[dict], out_path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    if not records:
        return
    headers = list(records[0].keys())
    ws.append(headers)
    for r in records:
        ws.append([str(r.get(h, "")) for h in headers])
    wb.save(str(out_path))


def write_sqlite(records: list[dict], out_path: Path, table_name: str = "data") -> None:
    if not records:
        return
    # SQLite table names must not contain hyphens
    safe_table = table_name.replace("-", "_")
    conn = sqlite3.connect(str(out_path))
    cur = conn.cursor()
    headers = list(records[0].keys())
    cols = ", ".join(f'"{h}" TEXT' for h in headers)
    cur.execute(f'DROP TABLE IF EXISTS "{safe_table}"')
    cur.execute(f'CREATE TABLE "{safe_table}" ({cols})')
    placeholders = ", ".join("?" for _ in headers)
    for r in records:
        cur.execute(f'INSERT INTO "{safe_table}" VALUES ({placeholders})',
                    [str(r.get(h, "")) for h in headers])
    conn.commit()
    conn.close()


def main() -> int:
    for slug, fmt in FORMAT_ASSIGNMENT.items():
        raw_dir = ROOT / slug / "raw"
        csv_files = list(raw_dir.rglob("*.csv"))
        if not csv_files:
            print(f"no csv for {slug}", file=sys.stderr)
            continue
        # Use the first CSV (or largest if multiple)
        csv_path = max(csv_files, key=lambda p: p.stat().st_size)
        records = read_csv_rows(csv_path)
        if not records:
            print(f"no records in {csv_path}")
            continue

        if fmt == "csv":
            # already have CSV
            continue
        elif fmt == "json":
            out = raw_dir / f"{slug}.json"
            write_json(records, out)
        elif fmt == "jsonl":
            out = raw_dir / f"{slug}.jsonl"
            write_jsonl(records, out)
        elif fmt == "tsv":
            out = raw_dir / f"{slug}.tsv"
            write_tsv(records, out)
        elif fmt == "parquet":
            out = raw_dir / f"{slug}.parquet"
            write_parquet(records, out)
        elif fmt == "xlsx":
            out = raw_dir / f"{slug}.xlsx"
            write_xlsx(records, out)
        elif fmt == "sqlite":
            out = raw_dir / f"{slug}.sqlite"
            write_sqlite(records, out, table_name=slug)
        else:
            continue
        print(f"converted {slug} -> {fmt} ({len(records)} rows)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Download small, simple, varied Kaggle datasets into tests/fixtures/kaggle/<slug>/raw/.

Each dataset gets its own directory; raw archives are treated as untrusted data.
Scripts live outside those directories (see repo security rule).
"""
from __future__ import annotations

import sys
from pathlib import Path

# slug -> (kaggle dataset ref, short name, one-line description)
DATASETS = {
    "iris": ("uciml/iris", "Flower measurements, classification"),
    "titanic": ("rahulsah06/titanic", "Passenger records with missing values"),
    "wine-quality": ("uciml/red-wine-quality-cortez-et-al-2009", "Physicochemical wine tests, numeric-heavy"),
    "penguins": ("larsen0966/penguins", "Penguin biology, multi-species"),
    "world-happiness": ("unsdsn/world-happiness", "Country scores and ranks 2019"),
    "diabetes": ("vikasukani/diabetes-data-set", "Health indicators, binary outcome"),
    "california-housing": ("camnugent/california-housing-prices", "District housing stats, geodata"),
    "netflix-titles": ("shivamb/netflix-shows", "Titles with dates and free text"),
    "student-performance": ("spscientist/students-performance-in-exams", "Exam scores by group"),
    "boston-housing": ("altavish/boston-housing-dataset", "Classic regression table"),
    "mall-customers": ("vjchoudhary7/customer-segmentation-tutorial-in-python", "Tiny customer segmentation set"),
    "pokemon": ("abcsds/pokemon", "Pokemon stats, mixed types"),
    "heart-disease": ("johnsmith88/heart-disease-dataset", "Clinical features, binary target"),
    "countries": ("fernandol/countries-of-the-world", "Country metrics, dense columns"),
}

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    failures: list[str] = []
    for slug, (ref, _desc) in DATASETS.items():
        target = ROOT / slug / "raw"
        if target.exists() and any(target.glob("*.csv")):
            print(f"skip {slug} (already downloaded)", flush=True)
            continue
        target.mkdir(parents=True, exist_ok=True)
        print(f"downloading {slug} <- {ref}", flush=True)
        import kaggle

        try:
            kaggle.api.dataset_download_cli(ref, path=str(target), unzip=True)
            rc = 0
        except Exception as exc:
            rc = 1
            print(f"  error: {exc}", flush=True)
        if rc != 0 or not any(target.rglob("*.csv")):
            failures.append(f"{slug} ({ref}) rc={rc}")
            print(f"FAILED {slug}", flush=True)
    if failures:
        print("failures:", "; ".join(failures), flush=True)
        return 1
    print("all datasets downloaded", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

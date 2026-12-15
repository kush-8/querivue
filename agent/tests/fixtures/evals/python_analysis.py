"""Compute category-wise sums from handoff_data.csv using pandas."""
import pandas as pd

def compute_category_sums(filepath: str) -> dict[str, int]:
    df = pd.read_csv(filepath)
    return df.groupby("category")["amount"].sum().to_dict()

if __name__ == "__main__":
    import sys
    result = compute_category_sums(sys.argv[1] if len(sys.argv) > 1 else "handoff_data.csv")
    for cat, total in sorted(result.items()):
        print(f"{cat}_total={int(total)}")

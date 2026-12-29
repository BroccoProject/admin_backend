"""Builds src/data/foods.csv.gz from the free US food database (USDA SR Legacy, public domain).

Only needed when the list itself should change:
    1. Download "SR Legacy, CSV" from https://fdc.nal.usda.gov/download-datasets
    2. uv run scripts/build_foods.py path/to/the.zip
"""
import csv
import gzip
import io
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

TARGET = Path(__file__).parent.parent / "src" / "data" / "foods.csv.gz"
NUTRIENTS = {"1008": "kcal", "1003": "protein", "1005": "carbs", "1004": "fat"}
# Baby food, breakfast cereals, soups, baked goods, snacks, native foods, meals and restaurant food.
SKIPPED_CATEGORIES = {"3", "21", "22", "24", "25", "36"}
# Millilitres in the US measures of the database.
MEASURES = [("cup", 236.6), ("tbsp", 14.79), ("tsp", 4.93), ("fl oz", 29.57), ("cup, chopped", 236.6), ("cup, sliced", 236.6),
            ("cup chopped", 236.6), ("cup slices", 236.6), ("cup, shredded", 236.6), ("cup, diced", 236.6), ("cup, crumbled", 236.6),
            ("cup, whole", 236.6), ("cup, packed", 236.6), ("tbsp chopped", 14.79), ("tsp, ground", 4.93), ("tbsp, ground", 14.79)]


def main(path: str) -> None:
    with zipfile.ZipFile(path) as archive:
        def rows(name: str):
            file = next(n for n in archive.namelist() if n.endswith("/" + name))
            return csv.DictReader(io.TextIOWrapper(archive.open(file), encoding="utf-8"))

        foods = {r["fdc_id"]: r["description"].split(" (Includes foods for USDA")[0] for r in rows("food.csv") if r["food_category_id"] not in SKIPPED_CATEGORIES}
        values: dict = defaultdict(dict)
        for r in rows("food_nutrient.csv"):
            if r["nutrient_id"] in NUTRIENTS and r["fdc_id"] in foods:
                values[r["fdc_id"]][NUTRIENTS[r["nutrient_id"]]] = round(float(r["amount"]), 2)
        portions: dict = defaultdict(dict)
        for r in rows("food_portion.csv"):
            portions[r["fdc_id"]].setdefault(r["modifier"].strip(), float(r["gram_weight"]) / (float(r["amount"] or 0) or 1))

    with gzip.GzipFile(TARGET, "wb", mtime=0) as raw, io.TextIOWrapper(raw, encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["fdc_id", "name", "kcal", "protein", "carbs", "fat", "grams_per_ml"])
        count = 0
        for key, name in sorted(foods.items(), key=lambda f: f[1]):
            if len(values[key]) < 4:
                continue
            density = next((round(portions[key][m] / ml, 3) for m, ml in MEASURES if m in portions[key]), "")
            writer.writerow([key, name, *(values[key][n] for n in NUTRIENTS.values()), density])
            count += 1
    print(f"Saved {count} foods to {TARGET} ({TARGET.stat().st_size // 1024} KB)")


main(sys.argv[1])

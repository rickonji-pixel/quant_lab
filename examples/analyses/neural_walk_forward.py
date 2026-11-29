"""Monthly out-of-sample forecasts and serializable model artifacts."""
import csv
import json
from pathlib import Path

from core.neural_walk import walk_forward


def analyze(data, params, output_dir):
    result = walk_forward({"target": data}, "target", params)
    root = Path(output_dir)
    (root / "models.json").write_text(json.dumps(result["folds"], allow_nan=False), encoding="utf-8")
    if result["upcoming"]:
        (root / "next_month.json").write_text(json.dumps(result["upcoming"], allow_nan=False), encoding="utf-8")
    with (root / "predictions.csv").open("w", newline="", encoding="utf-8") as output:
        rows = result["predictions"]
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return result["summary"]

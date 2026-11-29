"""Create an isolated CCB research workspace and verify monthly retraining plus accounting."""
import argparse
import csv
import json
from pathlib import Path
import shutil
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from core.common import immutable_text, dumps, require
from core.neural_experiment import run, score
from core.research import Platform


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="新建验收目录")
    args = parser.parse_args()
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    config = json.loads((REPO / "config/research.example.json").read_text())
    # This is a new temporary goal. PyTorch and its optimizer exceed the 256 MiB base example.
    config["limits"]["memory_mb"] = 512
    bundle = Path("data") / (config["data_version"] + ".json")
    (dest / "data").mkdir()
    shutil.copyfile(REPO / bundle, dest / bundle)
    task = "A-0001"
    Platform(dest).create_task(task, config)
    result = run(dest, task, "E-001", {})
    with (Path(result["artifacts"]) / "predictions.csv").open(encoding="utf-8") as source:
        predictions = list(csv.DictReader(source))
    for kind in ("network", "linear"):
        for row in (predictions[0], predictions[len(predictions)//2], predictions[-1]):
            restored = score(dest, task, result["analysis_run_id"], row["date"], kind)
            require(abs(restored["return_forecast"] - float(row[kind])) < 1e-14,
                    "从冻结权重恢复的预测与当日运行不符")
    result["verified_reloaded_scores"] = 6
    immutable_text(dest / "report.json", dumps(result) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

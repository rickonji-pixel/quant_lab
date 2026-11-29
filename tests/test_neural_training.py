"""Chronology, initialization, preprocessing and production inference contracts."""
import copy
from datetime import date, timedelta
import json
import math
import unittest

from core.common import LabError
from core.neural_model import FEATURES, features, fit, load_model, predict, score_record
from core.neural_walk import causal_decision, month_model, observations, settings, walk_forward


def history(start=date(2023, 1, 2), length=180):
    result = []
    day = start
    while len(result) < length:
        if day.weekday() < 5:
            i = len(result)
            open_ = 20 + math.sin(i / 6)
            close = open_ + math.cos(i / 4) / 5
            result.append(dict(date=day.isoformat(), open=str(open_), close=str(close), factor="1",
                               raw_open=str(open_), high=str(max(close, open_) + .1),
                               low=str(min(close, open_) - .1), amount=str(100000 + i % 21)))
        day += timedelta(days=1)
    return result


class NeuralTrainingTests(unittest.TestCase):
    def test_learns_a_nonlinear_interaction_and_roundtrips_weights(self):
        xs = [[a, b, 0, 0, 0, 0, 0, 0] for a in (-1, 1) for b in (-1, 1)] * 16
        ys = [.01 * x[0] * x[1] for x in xs]
        mlp = fit(xs, ys, kind="mlp", epochs=100, seed=19)
        linear = load_model(fit(xs, ys, kind="linear", epochs=100, seed=19))
        model = load_model(json.loads(json.dumps(mlp)))
        error = lambda m: sum((predict(m, x)-y)**2 for x, y in zip(xs, ys))
        self.assertLess(error(model), error(linear) * .1)
        self.assertEqual(mlp, fit(xs, ys, kind="mlp", epochs=100, seed=19))
        mlp["model"]["center"][0] += 1
        with self.assertRaises(LabError):
            load_model(mlp)

    def test_date_boundary_and_training_only_preprocessing(self):
        bars = history()
        cfg = settings({"train_months": 2, "epochs": 2})
        rows = observations(bars)
        starts = {"bank": bars[0]["date"]}
        fold = month_model({"bank": rows}, starts, "2023-05-01", cfg, "mlp")
        selected = [r for r in rows if "2023-03-01" <= r["date"] < "2023-05-01"
                    and r["label_date"] and r["label_date"] < "2023-05-01"]
        self.assertEqual(fold["samples"], len(selected))
        self.assertEqual(fold["last_label"], "2023-04-28")
        self.assertAlmostEqual(fold["artifact"]["model"]["center"][0],
                               sum(r["x"][0] for r in selected)/len(selected))
        # Distort dates on both sides that are NOT eligible for this fit.
        changed = copy.deepcopy(rows)
        for r in changed:
            if r["date"] < "2023-03-01" or (r["label_date"] or "9999") >= "2023-05-01":
                r["x"] = [123456.] * len(FEATURES)
                r["y"] = -12.
        self.assertEqual(fold, month_model({"bank": changed}, starts, "2023-05-01", cfg, "mlp"))

    def test_causal_decision_matches_offline_walk_including_month_boundary(self):
        bars = history()
        cfg = {"train_months": 2, "epochs": 2}
        result = walk_forward({"bank": bars}, "bank", cfg)
        dates = [b["date"] for b in bars]
        for fold in result["folds"][:3]:
            row = next(r for r in result["predictions"] if r["date"] >= fold["effective"])
            i = dates.index(row["date"])
            for name, kind in (("network", "mlp"), ("linear", "linear")):
                actual = causal_decision(bars[:i+1], {"has_position": False}, cfg, kind)
                self.assertEqual(actual["reason"], f"预测开盘到开盘收益 {row[name]:.10f}")
                self.assertEqual(actual["target"], int(row[name] > settings(cfg)["entry"]))
        self.assertEqual(result["predictions"][-1]["realized"], None)

    def test_features_and_labels_use_distinct_dates_and_skip_corporate_action(self):
        bars = history(length=30)
        self.assertIsNone(features(bars, 19))
        self.assertEqual(len(features(bars, 20)), len(FEATURES))
        expected = float(bars[22]["raw_open"]) / float(bars[21]["raw_open"]) - 1
        self.assertAlmostEqual(observations(bars)[0]["y"], expected)
        bars[22]["factor"] = "1.1"
        self.assertEqual(observations(bars)[0]["exclusion"], "corporate_action_in_holding_period")
        self.assertIsNone(observations(bars)[0]["y"])
        self.assertEqual(features(bars[:21], 20), features(bars, 20))

    def test_panel_keeps_one_cutoff_for_all_banks(self):
        bars = history()
        peers = history(start=date(2023, 2, 1), length=110)
        run = walk_forward({"B": peers, "A": bars}, "A", {"train_months": 2, "epochs": 1})
        may = next(f for f in run["folds"] if f["effective"] == "2023-05-01")["network"]
        self.assertEqual(may["symbols"], ["A", "B"])
        self.assertLess(may["last_label"], may["effective"])
        require_count = sum(1 for h in (bars, peers) for r in observations(h)
                            if "2023-03-01" <= r["date"] and r["label_date"] and r["label_date"] < "2023-05-01")
        self.assertEqual(may["samples"], require_count)


    def test_frozen_inference_checks_expiry_and_uses_the_last_observed_close(self):
        bars = history()
        run = walk_forward({"bank": bars}, "bank", {"train_months": 2, "epochs": 1})
        record = run["folds"][0]["network"]
        entry = run["predictions"][0]
        visible = [b for b in bars if b["date"] <= entry["date"]]
        self.assertAlmostEqual(score_record(record, visible[-21:]), entry["network"])
        with self.assertRaises(LabError):
            score_record(record, visible[:-1])
        with self.assertRaises(LabError):
            score_record(record, bars)
        future = run["upcoming"]["network"]
        self.assertLessEqual(future["last_label"], bars[-1]["date"])
        self.assertGreater(future["effective"], bars[-1]["date"])

    def test_buy_hold_starts_on_the_first_eligible_prediction(self):
        bars = history()
        cfg = {"train_months": 2, "epochs": 1}
        first = walk_forward({"bank": bars}, "bank", cfg)["predictions"][0]["date"]
        index = next(i for i, r in enumerate(bars) if r["date"] == first)
        holding = {"has_position": False}
        early = causal_decision(bars[:index], holding, cfg, "buy_hold")
        self.assertEqual(early.get("target", 0), 0)
        ready = causal_decision(bars[:index+1], holding, cfg, "buy_hold")
        self.assertEqual(ready["target"], 1)

    def test_later_raw_market_changes_cannot_change_earlier_scores_or_weights(self):
        original = history()
        changed = copy.deepcopy(original)
        for r in changed:
            if r["date"] >= "2023-06-01":
                for key in ("open", "high", "low", "close", "raw_open"):
                    r[key] = str(float(r[key]) * 1.8)
        cfg = {"train_months": 2, "epochs": 2}
        before = walk_forward({"bank": original}, "bank", cfg)
        after = walk_forward({"bank": changed}, "bank", cfg)
        old = [(f["effective"], f["network"]["artifact"]["sha256"]) for f in before["folds"]
               if f["effective"] <= "2023-06-01"]
        new = [(f["effective"], f["network"]["artifact"]["sha256"]) for f in after["folds"]
               if f["effective"] <= "2023-06-01"]
        self.assertEqual(old, new)
        for left, right in zip(before["predictions"], after["predictions"], strict=True):
            if left["date"] < "2023-06-01":
                self.assertEqual(left["network"], right["network"])
                self.assertEqual(left["linear"], right["linear"])

    def test_same_forecast_has_different_actions_for_cash_and_existing_position(self):
        from core.neural_walk import prediction_decision
        from core.strategy import get_order_side
        cfg = settings({})
        for forecast, empty_side, long_side in (
            (.0035, "buy", "hold"), (.0023, "hold", "hold"), (.001, "hold", "hold"),
            (0., "hold", "sell"), (-.001, "hold", "sell"), (None, "hold", "hold"),
        ):
            for quantity, expected in ((0, empty_side), (100, long_side)):
                decision = prediction_decision(forecast, {"has_position": bool(quantity)}, cfg)
                self.assertEqual(get_order_side(decision, quantity, quantity), expected)

    def test_monthly_hook_receives_only_previous_month_and_keeps_daily_state_isolated(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from core.daily_policy import DailyStrategy
        from core.sandbox import Worker
        code = """
def prepare_month(history, params, effective):
    assert all(row["date"] < effective for row in history)
    return {"through": history[-1]["date"], "calls": []}

def decide(history, holding, params, model):
    assert not model["calls"]
    model["calls"].append(history[-1]["date"])
    return dict(target=1, reason=model["through"])
"""
        limits = dict(seconds=15, memory_mb=128, output_bytes=65536)
        bars = [dict(date=day) for day in ("2024-07-31", "2024-08-01", "2024-08-30", "2024-09-02")]
        with TemporaryDirectory() as directory:
            daily = DailyStrategy(code, limits, Path(directory), 42, "process")
            with Worker(code, "strategy", limits, Path(directory)) as persistent:
                for i, cutoff in ((1, "2024-07-31"), (2, "2024-07-31"), (3, "2024-08-30")):
                    for worker in (daily, persistent):
                        self.assertEqual(worker.decide(bars[:i+1], {}, {})["reason"], cutoff)
            self.assertEqual([p["effective"] for p in daily.preparations], ["2024-08-01", "2024-09-01"])

    def test_exported_weights_match_pytorch_forward_and_allow_a_custom_network(self):
        from core.neural_model import standardize
        from core.torch_training import fit_regressor, pytorch
        torch = pytorch()
        xs = [[float(i)] * len(FEATURES) for i in range(5)]
        ys = [-.02, -.01, 0., .01, .02]
        model = load_model(fit(xs, ys, kind="mlp", epochs=2, seed=19))
        self.assertEqual(model["training"]["version"], str(torch.__version__))
        w = model["weights"]
        tensor = lambda value: torch.tensor(value, dtype=torch.float64)
        row = tensor(standardize(xs[-1], model))
        hidden = torch.tanh(torch.nn.functional.linear(row, tensor(w["w1"]), tensor(w["b1"])))
        score = torch.dot(hidden, tensor(w["w2"])).item() + w["b2"]
        self.assertAlmostEqual(predict(model, xs[-1]), model["y_mean"] + model["y_scale"] * score)
        custom = fit_regressor(lambda n: torch.nn.Sequential(torch.nn.Linear(n, 3), torch.nn.ReLU(),
                                                              torch.nn.Linear(3, 1)), xs, ys, epochs=2,
                               seed=3, loss_fn=torch.nn.MSELoss())
        self.assertFalse(custom.training)
        self.assertEqual(custom(tensor(xs)).shape, (5, 1))

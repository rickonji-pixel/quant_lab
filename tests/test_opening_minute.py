import copy
import unittest
from core import fixtures, backtest
from core.common import LabError
from core.data import view, validate
from core.opening_minute import validate_minutes


class OpeningMinuteTests(unittest.TestCase):
    def setUp(self):
        self.bundle = fixtures.bundle()
        for b in self.bundle["bars"]:
            b.update(open="20", close="20.08", high="20.10", low="19.90")
        self.bundle["execution_minutes"] = dict(
            source="handwritten test",
            price_type="raw",
            volume_unit="share",
            auction_excluded=True,
            bars=[
                dict(
                    date=b["date"],
                    start="09:30:00",
                    end="09:31:00",
                    open="20.02",
                    high="20.10",
                    low="20.01",
                    close="20.08",
                    volume=20000,
                )
                for b in self.bundle["bars"]
            ],
        )
        self.rules = fixtures.rules()
        self.rules.update(
            model="opening_book_v3",
            invest_fraction="1",
            max_chase="0.005",
            minute_participation="0.01",
            retry_seconds=5,
            execution_seconds=60,
            slippage="0.001",
        )

    def run_backtest(self):
        r = backtest.run(
            self.bundle,
            fixtures.scope(self.bundle),
            self.rules,
            lambda *a: dict(target=1, reason="buy"),
            {},
        )
        backtest.validate_result(
            r, self.bundle, fixtures.scope(self.bundle), self.rules
        )
        return r

    def test_partial_cost_and_first_minute_not_auction(self):
        result = self.run_backtest()
        self.assertEqual(result["fills"][0]["quantity"], 200)
        self.assertEqual(result["fills"][0]["price"], "20.05")
        self.assertEqual(result["orders"][0]["status"], "partially_filled_expired")

    def test_explicit_buy_uses_cash_after_partial_fill(self):
        from decimal import Decimal

        seen = []

        def decide(history, holding, params):
            seen.append(holding)
            action = "buy" if len(seen) == 1 or Decimal(holding["available_cash"]) > 5000 else "hold"
            return {"action": action, "reason": "buy when cash supports another batch"}

        scope = fixtures.scope(self.bundle)
        result = backtest.run(self.bundle, scope, self.rules, decide, {})
        backtest.validate_result(result, self.bundle, scope, self.rules)
        self.assertEqual(seen[1], {
            "quantity": 200, "has_position": True,
            "available_cash": "5985.9900", "available_quantity": 200,
        })
        self.assertEqual([f["quantity"] for f in result["fills"]], [200, 200])
        self.assertEqual(result["daily"][-1]["quantity"], 400)

    def test_missing_data_hard_failure(self):
        del self.bundle["execution_minutes"]
        with self.assertRaises(LabError):
            self.run_backtest()

    def test_zero_capacity_and_cap_miss(self):
        self.rules["minute_participation"] = "0.001"
        self.assertFalse(self.run_backtest()["fills"])
        self.rules["minute_participation"] = "1"
        self.rules["slippage"] = "0.006"
        self.assertFalse(self.run_backtest()["fills"])

    def test_auction_label_and_bad_units_rejected(self):
        self.bundle["execution_minutes"]["bars"][0]["start"] = "09:25:00"
        with self.assertRaises(LabError):
            validate(self.bundle)

    def test_future_execution_minute_not_in_strategy_view(self):
        public = view(
            self.bundle, self.bundle["calendar"][0], self.bundle["calendar"][-1]
        )
        self.bundle["execution_minutes"]["bars"][-1]["open"] = "20.09"
        self.assertEqual(
            view(self.bundle, self.bundle["calendar"][0], self.bundle["calendar"][-1]),
            public,
        )


if __name__ == "__main__":
    unittest.main()

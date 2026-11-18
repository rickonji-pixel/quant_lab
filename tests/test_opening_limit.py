"""用独立手算检查开盘限价，不把Python/C++相等当成唯一正确性证据。"""
import copy
from decimal import Decimal
import unittest
from core import backtest, fixtures
from core.account import Account, validate_rules
from core.common import LabError
from core.opening_limit import get_opening_limit


class OpeningLimitTests(unittest.TestCase):
    def rules(self, **changes):
        return {**fixtures.rules(), "model": "opening_limit_v2", "opening_offset_ticks": 3, **changes}

    def test_price_is_separate_from_slippage_and_tick_is_configurable(self):
        r = self.rules(slippage="0.004")
        self.assertEqual(get_opening_limit("buy", "10", r), Decimal("10.03"))
        self.assertEqual(get_opening_limit("sell", "10", r), Decimal("9.97"))
        self.assertIsNone(backtest.execution_price("buy", "10", r, "10.03"))
        self.assertIsNone(backtest.execution_price("sell", "10", r, "9.97"))
        r["slippage"] = "0.001"
        self.assertEqual(backtest.execution_price("buy", "10", r, "10.03"), Decimal("10.01"))
        self.assertEqual(get_opening_limit("buy", "10", self.rules(price_tick="0.05")), Decimal("10.15"))

    def test_boundaries(self):
        r = self.rules()
        self.assertEqual(get_opening_limit("buy", "10", r, upper_limit="10.02"), Decimal("10.02"))
        self.assertEqual(get_opening_limit("sell", "10", r, lower_limit="9.98"), Decimal("9.98"))
        self.assertEqual(get_opening_limit("buy", "10", r, limit="10.01"), Decimal("10.01"))
        self.assertEqual(get_opening_limit("buy", "10", self.rules(opening_offset_ticks=0)), Decimal("10"))
        for offset in (-1, True, 0.5, 1 << 63):
            with self.subTest(offset=offset), self.assertRaises(LabError):
                validate_rules(self.rules(opening_offset_ticks=offset))

    def test_cash_reserved_at_limit_and_report_has_limit(self):
        bundle = fixtures.bundle(); rules = self.rules(commission="0", slippage="0.001")
        result = backtest.run(bundle, fixtures.scope(bundle), rules, lambda *_: {"target": 1, "reason": "buy"}, {})
        self.assertEqual(Decimal(result["orders"][0]["submitted_limit"]), Decimal("10.03"))
        self.assertEqual(Decimal(result["fills"][0]["price"]), Decimal("10.01"))
        backtest.validate_result(result, bundle, fixtures.scope(bundle), rules)
        broken = copy.deepcopy(result); broken["orders"][0]["submitted_limit"] = "9.99"
        with self.assertRaises(LabError):
            backtest.validate_result(broken, bundle, fixtures.scope(bundle), rules)
        self.assertEqual(Account(self.rules(initial_cash="1000", commission="0", invest_fraction="1")).order_quantity("10"), 0)

    def test_gap_rejects_using_limit_budget_not_cheaper_assumed_fill(self):
        bundle = fixtures.bundle(); rules = self.rules(initial_cash="1003", commission="0", invest_fraction="1")
        bundle["bars"][1]["open"] = "10.01"
        result = backtest.run(bundle, fixtures.scope(bundle), rules,
                              lambda h,*_: {"target": int(len(h)==1), "reason": "one intent"}, {})
        self.assertEqual(result["orders"][0]["status"], "rejected")
        self.assertIn("预留资金不足", result["orders"][0]["reason"])


if __name__ == "__main__":
    unittest.main()

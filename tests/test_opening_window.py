"""固定委托价、逐分钟容量、精确金额和无未来数据泄漏。"""
import copy
import unittest
from decimal import Decimal
from core import fixtures, backtest
from core.common import LabError
from core.data import validate, view
from core.opening_window import minute_time, validate_windows, match, aggregate, fixed_limit


def fixture():
    bundle = fixtures.bundle()
    rows = []
    for b in bundle["bars"]:
        b.update(open="20", close="20.08", high="20.30", low="19.80", volume="1000000", up_limit="22", down_limit="18")
        for i in range(30):
            rows.append(dict(date=b["date"], index=i, start=minute_time(i), end=minute_time(i+1),
                             open="20.20", high="20.30", low="20.15", close="20.22", volume=20000))
    bundle["execution_window_minutes"] = dict(source="synthetic",price_type="raw",volume_unit="share",auction_excluded=True,
        official_open_known_by_0930={d: True for d in bundle["calendar"]},bars=rows)
    rules = fixtures.rules()
    rules.update(model="opening_window_v4", invest_fraction="1", minimum_fee="5", commission="0",
                 max_chase="0.005",minute_participation="0.01",execution_seconds=1800,
                 crossing_volume_fraction="0", submission_delay_minutes=1)
    return bundle, rules


class OpeningWindowTests(unittest.TestCase):
    def setUp(self):
        self.bundle, self.rules = fixture()

    def minute(self, day=1, index=4, **values):
        row=self.bundle["execution_window_minutes"]["bars"][day*30+index]
        row.update(values)
        return row

    def run_backtest(self):
        scope = fixtures.scope(self.bundle)
        result=backtest.run(self.bundle,scope,self.rules,lambda *a:dict(target=1,reason="buy"),{})
        backtest.validate_result(result,self.bundle,scope,self.rules)
        return result

    def test_wait_for_reentry_then_partial_fill_and_exact_amount(self):
        self.minute(open="20.02",high="20.08",low="20.01",close="20.04")
        self.minute(index=12,open="20.03",high="20.09",low="20.02",close="20.06",volume=10000)
        r=self.run_backtest()
        f=r["fills"][0]
        self.assertEqual((f["quantity"], Decimal(f["notional"]),Decimal(f["fee"])),(300,Decimal("6007"),Decimal("5")))
        self.assertEqual(Decimal(f["price"]),Decimal("20.0233"))
        self.assertEqual(Decimal(r["daily"][1]["cash"]),Decimal("3988"))
        self.assertEqual(r["orders"][0]["status"],"partially_filled_expired")
        self.assertEqual(r["orders"][0]["submitted_limit"],"20.10")
        self.assertEqual(len(r["fills"]),1)

    def test_crossing_volume_not_all_eligible_and_touch_does_not_fill(self):
        self.minute(low="20.09")
        self.assertFalse(self.run_backtest()["fills"])
        self.rules["crossing_volume_fraction"]="0.5"
        r=self.run_backtest()
        self.assertEqual(r["fills"][0]["quantity"],100)
        self.assertEqual(Decimal(r["fills"][0]["price"]),Decimal("20.10"))

    def test_skip_submission_minute_and_uncertain_official_open(self):
        self.minute(index=0,open="20",high="20.05",low="19.99",close="20.04")
        self.assertFalse(self.run_backtest()["fills"])
        self.minute(open="20",high="20.05",low="19.99",close="20.04")
        self.bundle["execution_window_minutes"]["official_open_known_by_0930"][self.bundle["calendar"][1]]=False
        self.assertFalse(self.run_backtest()["fills"])

    def test_missing_duplicate_and_future_projection(self):
        old=view(self.bundle,self.bundle["calendar"][0],self.bundle["calendar"][-1])
        self.minute(open="20",high="20.05",low="19.99",close="20.04")
        self.assertEqual(old,view(self.bundle,self.bundle["calendar"][0],self.bundle["calendar"][-1]))
        self.bundle["execution_window_minutes"]["bars"].pop()
        with self.assertRaises(LabError):validate(self.bundle)

    def test_sizing_reserves_cap_and_fee(self):
        self.rules["initial_cash"]="6030"
        self.minute(open="20",high="20.05",low="19.99",close="20.04",volume=50000)
        r=self.run_backtest()
        self.assertEqual(r["orders"][0]["quantity"],200)

    def test_aggregate_tamper_detected(self):
        self.minute(open="20",high="20.05",low="19.99",close="20.04")
        r=self.run_backtest()
        changed=copy.deepcopy(r);del changed["orders"][0]["minute_fills"]
        with self.assertRaises(LabError):backtest.validate_result(changed,self.bundle,fixtures.scope(self.bundle),self.rules)
        changed=copy.deepcopy(r);changed["orders"][0]["status"]="filled"
        with self.assertRaises(LabError):backtest.validate_result(changed,self.bundle,fixtures.scope(self.bundle),self.rules)
        r["fills"][0]["notional"]="1"
        with self.assertRaises(LabError):backtest.validate_result(r,self.bundle,fixtures.scope(self.bundle),self.rules)


if __name__ == "__main__":unittest.main()

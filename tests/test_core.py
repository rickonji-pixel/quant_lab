import copy
import unittest
from decimal import Decimal
from core.common import LabError
from core.account import Account
from core.backtest import execution_price
from core import backtest
from core import data
from core import fixtures


class AccountTests(unittest.TestCase):
    def test_hand_calculation_and_idempotent_fills(self):
        a=Account(fixtures.rules())
        self.assertTrue(a.fill("b","2024-01-02","buy",500,"10"))
        self.assertFalse(a.fill("b","2024-01-02","buy",500,"10"))
        self.assertEqual(a.cash,Decimal("4995.00"))
        self.assertEqual(a.mark("2024-01-02","10.50")["equity"],"10245.00")
        with self.assertRaises(LabError): a.fill("b","2024-01-02","buy",600,"10")
        a.fill("s","2024-01-03","sell",500,"11")
        self.assertEqual(a.cash,Decimal("10489.50"))
        self.assertEqual(len(a.ledger),2)

    def test_cash_shortage_atomic_rejection_and_lot(self):
        a=Account(fixtures.rules())
        for q in (1001,1000):
            with self.assertRaises(LabError): a.fill("bad","2024-01-02","buy",q,"10")
        self.assertEqual((a.cash,a.quantity,len(a.ledger)),(Decimal("10000.00"),0,0))
        with self.assertRaises(LabError): a.fill("s","2024-01-02","sell",100,"10")

    def test_limit_prices_and_adverse_tick_rounding(self):
        r=fixtures.rules();r["slippage"]="0.001"
        self.assertEqual(execution_price("buy","10",r),Decimal("10.01"))
        self.assertEqual(execution_price("sell","10",r),Decimal("9.99"))
        self.assertIsNone(execution_price("buy","10",r,"10"))
        self.assertIsNone(execution_price("sell","10",r,"10"))
        self.assertLessEqual(execution_price("buy","10",r,"10.02"),Decimal("10.02"))
        self.assertGreaterEqual(execution_price("sell","10",r,"9.98"),Decimal("9.98"))

    def test_receivable_is_asset_but_not_cash(self):
        a=Account(fixtures.rules());a.fill("buy","2024-01-02","buy",500,"10")
        e={"id":"d","type":"cash_dividend","cash_per_share":"1"}
        a.record_eligibility(e)
        a.ex_event(e,"2024-01-03")
        self.assertEqual(a.cash,Decimal("4995"))
        self.assertEqual(a.mark("2024-01-03","9")["equity"],"9995.00")
        self.assertEqual(a.mark("2024-01-03","9")["receivable"],"500.00")
        a.fill("sell","2024-01-03","sell",500,"9")
        a.pay(e,"2024-01-04")
        self.assertEqual(a.cash,Decimal("9990.50"))
        with self.assertRaises(LabError): a.pay(e,"2024-01-04")


class DataAndTimelineTests(unittest.TestCase):
    def test_missing_duplicate_unsorted_and_factor_checks(self):
        for part in ("bars","factors"):
            for mode in ("missing","duplicate","unsorted"):
                b=fixtures.bundle()
                if mode=="missing": b[part].pop(2)
                elif mode=="duplicate": b[part].insert(2,b[part][2])
                else: b[part].reverse()
                with self.subTest(part=part,mode=mode),self.assertRaises(LabError): data.validate(b)

    def test_future_input_unknown_labels_and_unsupported_events(self):
        variants=[]
        b=fixtures.bundle();b["bars"][0]["available_date"]="2024-01-03";variants.append(b)
        b=fixtures.bundle();b["factors"][0]["effective_date"]="2024-01-03";variants.append(b)
        b=fixtures.bundle();b["factors"][0]["available_date"]="2024-01-03";variants.append(b)
        b=fixtures.bundle();b["bars"][0]["future_return"]="1";variants.append(b)
        b=fixtures.bundle();b["metadata"]["volume_unit"]="unknown";variants.append(b)
        b=fixtures.bundle();b["events"]=[{"id":"x","type":"rights_issue"}];variants.append(b)
        b=fixtures.bundle();b["suspensions"]=["2024-01-03"];variants.append(b)
        b=fixtures.bundle();b["metadata"]["event_coverage"]="unknown";variants.append(b)
        for i,b in enumerate(variants):
            with self.subTest(case=i),self.assertRaises(LabError): data.validate(b)

    def test_invalid_prices_and_factors(self):
        for value in ("0","-1","NaN","Infinity"):
            b=fixtures.bundle();b["factors"][0]["factor"]=value
            with self.subTest(value=value),self.assertRaises(LabError): data.validate(b)
        b=fixtures.bundle();b["bars"][0]["low"]="11"
        with self.assertRaises(LabError):data.validate(b)

    def test_future_price_changes_do_not_change_past_decisions(self):
        source=fixtures.bundle(); changed=copy.deepcopy(source)
        for r in changed["bars"][4:]:
            for key in ("open","high","low","close"):r[key]=str(Decimal(r[key])*2)
        def decide(h,holding,p):
            self.assertTrue(all(x["date"]<=h[-1]["date"] for x in h))
            return {"target":int(Decimal(h[-1]["close"])>Decimal("10")),"reason":str(h[-1]["close"])}
        a=backtest.run(source,fixtures.scope(),fixtures.rules(),decide,{})
        b=backtest.run(changed,fixtures.scope(),fixtures.rules(),decide,{})
        self.assertEqual(a["decisions"][:4],b["decisions"][:4])
        self.assertEqual(a["daily"][:4],b["daily"][:4])

    def split_bundle(self):
        b=fixtures.bundle()
        for i,r in enumerate(b["bars"]):
            for key in ("open","close"):r[key]="100" if i<3 else "50"
            r["high"]="101" if i<3 else "51";r["low"]="99" if i<3 else "49"
            b["factors"][i]["factor"]="1" if i<3 else "2"
        b["events"]=[{"id":"split","type":"split","announced_date":"2024-01-02","record_date":"2024-01-04","ex_date":"2024-01-05","ratio":2,"list_date":"2024-01-05"}]
        return b

    def test_split_adjustment_account_and_raw_volume(self):
        b=self.split_bundle();data.validate(b)
        prices=data.view(b,b["calendar"][0],b["calendar"][-1])
        self.assertEqual({x["close"] for x in prices},{"100"})
        self.assertEqual({x["volume"] for x in prices},{"100000"})
        r=fixtures.rules();r.update(initial_cash="10000",commission="0",invest_fraction="1")
        out=backtest.run(b,fixtures.scope(b),r,lambda *_:{"target":1,"reason":"hold"},{})
        self.assertEqual(out["daily"][2]["quantity"],100)
        self.assertEqual(out["daily"][3]["quantity"],200)
        self.assertEqual({x["equity"] for x in out["daily"]},{"10000.00"})
        self.assertEqual(out["fills"][0]["price"],"100")
        new=self.split_bundle();old=copy.deepcopy(new);old["events"]=[]
        for i in range(3,len(old["bars"])):
            old["factors"][i]["factor"]="1"
            for k in ("open","high","low","close"):old["bars"][i][k]=str(Decimal(old["bars"][i][k])*2)
        data.validate(old)
        before=backtest.run(old,fixtures.scope(old),r,lambda *_:{"target":1,"reason":"hold"},{})
        self.assertEqual(before["decisions"][:3],out["decisions"][:3])
        self.assertEqual(before["daily"][:3],out["daily"][:3])
        broken=copy.deepcopy(new);broken["events"]=[]
        with self.assertRaises(LabError):data.validate(broken)

    def test_dividend_event_delayed_payment_and_cancel_old_order(self):
        b=fixtures.bundle()
        for i,row in enumerate(b["bars"]):
            row.update(open="10" if i<3 else "9",close="10" if i<3 else "9",high="11",low="8")
            b["factors"][i]["factor"]="1" if i<3 else "1.111111111111111"
        b["events"]=[{"id":"cash","type":"cash_dividend","announced_date":"2024-01-02","record_date":"2024-01-04",
                      "ex_date":"2024-01-05","pay_date":"2024-01-09","cash_per_share":"1"}]
        out=backtest.run(b,fixtures.scope(b),fixtures.rules(),lambda h,*_:{"target":int(len(h)<3),"reason":"test"},{})
        self.assertEqual(out["orders"][1]["status"],"rejected")
        self.assertIn("公司事件",out["orders"][1]["reason"])
        self.assertEqual(out["daily"][3]["cash"],"4995.00")
        self.assertEqual(out["daily"][3]["receivable"],"500.00")
        self.assertEqual(out["daily"][4]["cash"],"9490.50")
        self.assertEqual(out["daily"][-1]["cash"],"9990.50")
        self.assertEqual(out["daily"][-1]["receivable"],"0")

    def test_adjusted_prices_never_used_to_fill_or_value(self):
        b=fixtures.bundle()
        for f in b["factors"]:f["factor"]="10"
        out=backtest.run(b,fixtures.scope(),fixtures.rules(),lambda h,*_:{"target":int(len(h)==1),"reason":"one day"},{})
        self.assertEqual(out["fills"][0]["price"],"10")
        self.assertEqual(out["daily"][1]["equity"],"10245.00")
        self.assertEqual(out["metrics"]["final_equity"],"10489.50")
        self.assertGreater(out["fills"][0]["date"],out["orders"][0]["decision_date"])

    def test_gap_rejects_fixed_quantity_and_last_day_not_liquidated(self):
        b=fixtures.bundle();b["bars"][1].update(open="30",high="31",low="29",close="30")
        out=backtest.run(b,fixtures.scope(),fixtures.rules(),lambda *_:{"target":1,"reason":"hold"},{})
        self.assertEqual(out["orders"][0]["quantity"],500)
        self.assertEqual(out["orders"][0]["status"],"rejected")
        self.assertIn("现金不足",out["orders"][0]["reason"])
        self.assertEqual(out["daily"][1]["quantity"],0)
        self.assertGreater(out["metrics"]["ending_quantity"],0)
        self.assertEqual(Decimal(out["daily"][-1]["market_value"]),Decimal(out["daily"][-1]["raw_close"])*out["daily"][-1]["quantity"])

    def test_bad_decision_cannot_report_own_performance(self):
        for value in ({"target":2,"reason":"x"},{"target":True,"reason":"x"},{"target":1,"reason":"x","profit":100},{"target":-1,"reason":"x"}):
            with self.subTest(value=value),self.assertRaises(LabError): backtest.validate_decision(value)

    def test_price_limit_no_fill(self):
        b=fixtures.bundle()
        for r in b["bars"]:r.update(up_limit="30",down_limit="1")
        b["bars"][1]["up_limit"]="10"
        out=backtest.run(b,fixtures.scope(),fixtures.rules(),lambda *_:{"target":1,"reason":"hold"},{})
        self.assertEqual(out["orders"][0]["status"],"rejected")
        self.assertIn("涨停",out["orders"][0]["reason"])


if __name__=="__main__":unittest.main()

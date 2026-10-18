import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.common import LabError, read_json
from core.data import load_version
from core.prepare_data import (CAPS, build_bundle, fetch_documents, load_documents,
                               prepare_data, request_plan, tushare_http)
from core.research import Platform

ROOT = Path(__file__).resolve().parents[1]


def fixture_documents(symbol="000001.SZ", start="2024-01-06", end="2024-01-09"):
    # Hand-built response fixture, never saved as evidence of real market data.
    plan = request_plan(symbol, start, end)
    rows = {
        "trade_cal": [{"exchange": "SZSE", "cal_date": "202401"+str(i), "is_open": int(i >= 8)} for i in range(6, 10)],
        "daily": [{"ts_code": symbol, "trade_date": d, "open": 10, "high": 11, "low": 9, "close": 10, "vol": 100, "amount": 100} for d in ("20240108", "20240109")],
        "adj_factor": [{"ts_code": symbol, "trade_date": d, "adj_factor": 1} for d in ("20240108", "20240109")],
        "stk_limit": [{"ts_code": symbol, "trade_date": d, "up_limit": 11, "down_limit": 9} for d in ("20240108", "20240109")],
        "dividend": [], "suspend_d": [],
    }
    for r in rows["trade_cal"]:
        r["cal_date"] = r["cal_date"][:6]+r["cal_date"][6:].zfill(2)
    return {p["api_name"]: {"provider": "Tushare via connected MCP", "retrieved_at_utc": "test-fixture", "request": p["params"], "rows": rows[p["api_name"]]} for p in plan}


class PrepareDataTests(unittest.TestCase):
    def test_parameterized_plan_and_import_preserve_raw_receipts_and_version(self):
        docs = fixture_documents()
        with tempfile.TemporaryDirectory() as root:
            result = prepare_data(root, "000001.SZ", "2024-01-06", "2024-01-09", docs)
            self.assertEqual(result["rows"], 2)
            self.assertEqual(load_documents(result["receipts"]), docs)
            again = prepare_data(root, "000001.SZ", "2024-01-06", "2024-01-09", docs)
            self.assertEqual(result, again)
            bundle = load_version(root, result["data_version"])
            Platform.validate_scope({"symbol": "000001.SZ", "frequency": "1d", "price_type": "hfq", "history_start": "2024-01-06", "start": "2024-01-06", "end": "2024-01-09"}, bundle)
            self.assertEqual(bundle["metadata"]["volume_unit"], "hand_100_shares")
            (Path(result["receipts"]) / "daily.json").write_text("{}")
            with self.assertRaisesRegex(LabError, "原始响应发生变化"):
                prepare_data(root, "000001.SZ", "2024-01-06", "2024-01-09", docs)

    def test_existing_real_receipts_keep_prices_factors_and_dividend(self):
        docs = load_documents(ROOT / "tests/fixtures/tushare-600036/source")
        b = build_bundle("600036.SH", "2023-12-01", "2024-12-31", docs)
        old = read_json(ROOT / "tests/fixtures/tushare-600036/expected-bundle.json")
        for key in ("calendar", "bars", "factors", "events", "suspensions"):
            self.assertEqual(b[key], old[key], key)
        self.assertEqual(b["events"][0]["cash_per_share"], "1.972")

    def test_missing_duplicate_wrong_symbol_range_limit_and_suspension_refused(self):
        cases = [
            ("calendar", lambda d: d["trade_cal"]["rows"].pop()),
            ("bar", lambda d: d["daily"]["rows"].pop()),
            ("factor", lambda d: d["adj_factor"]["rows"].pop()),
            ("limit", lambda d: d["stk_limit"]["rows"].pop()),
            ("duplicate", lambda d: d["daily"]["rows"].append(d["daily"]["rows"][0])),
            ("wrong_symbol", lambda d: d["daily"]["rows"][0].update(ts_code="600036.SH")),
            ("range", lambda d: d["daily"]["request"].update(start_date="20240101")),
            ("future", lambda d: d["daily"]["rows"][0].update(trade_date="20250101")),
            ("factor_change", lambda d: d["adj_factor"]["rows"][1].update(adj_factor=2)),
            ("suspension", lambda d: d["suspend_d"]["rows"].append({"ts_code": "000001.SZ", "trade_date": "20240108", "suspend_timing": None, "suspend_type": "S"})),
            ("truncated", lambda d: d["daily"].update(rows=d["daily"]["rows"] * (CAPS["daily"]//2))),
            ("no_total_stock_dividend", lambda d: d["dividend"]["rows"].append(self.event(stk_div=None))),
            ("stock_dividend", lambda d: d["dividend"]["rows"].append(self.event(stk_div=1))),
            ("cross_boundary", lambda d: d["dividend"]["rows"].append(self.event(pay_date="20240110"))),
            ("missing_pay", lambda d: d["dividend"]["rows"].append(self.event(pay_date=None))),
        ]
        for name, mutate in cases:
            docs = fixture_documents()
            mutate(docs)
            with self.subTest(name=name), tempfile.TemporaryDirectory() as root:
                with self.assertRaises(LabError):
                    prepare_data(root, "000001.SZ", "2024-01-06", "2024-01-09", docs)
                self.assertFalse(list(Path(root).glob("data/*.json")))

    @staticmethod
    def event(**changes):
        return {"ts_code": "000001.SZ", "end_date": "20231231", "div_proc": "实施", "stk_div": 0, "stk_bo_rate": None, "stk_co_rate": None,
                "cash_div_tax": 1, "record_date": "20240108", "ex_date": "20240109", "pay_date": "20240109", "imp_ann_date": "20240105", **changes}

    def test_request_scope_and_exchange_are_explicit(self):
        for symbol, start, end in (("AAPL.US", "2024-01-01", "2024-02-01"), ("000001.SZ", "2024-02-01", "2024-01-01"), ("000001.SZ", "2000-01-01", "2024-01-01")):
            with self.assertRaises((LabError, ValueError)):
                request_plan(symbol, start, end)
        self.assertEqual(request_plan("600036.SH", "2024-01-01", "2024-02-01")[2]["params"]["exchange"], "SSE")
        self.assertEqual(request_plan("000001.SZ", "2024-01-01", "2024-02-01")[2]["params"]["exchange"], "SZSE")

    def test_fetcher_receives_exact_six_requests(self):
        docs = fixture_documents()
        calls = []

        def fetcher(name, params, fields):
            calls.append({"api_name": name, "params": params, "fields": fields})
            return docs[name]["rows"]

        result = fetch_documents("000001.SZ", "2024-01-06", "2024-01-09", fetcher)
        self.assertEqual(calls, request_plan("000001.SZ", "2024-01-06", "2024-01-09"))
        self.assertEqual(len(build_bundle("000001.SZ", "2024-01-06", "2024-01-09", result)["bars"]), 2)
        self.assertEqual(result["dividend"]["request"], {"ts_code": "000001.SZ"})

    def test_http_protocol_and_token_is_never_exposed_in_provider_errors(self):
        payload = {"code": 0, "data": {"fields": ["ts_code"], "items": [["000001.SZ"]]}}
        with patch("core.prepare_data.get_tushare_token", return_value="test-secret"), patch("core.prepare_data.urlopen", return_value=io.BytesIO(json.dumps(payload).encode())) as http:
            self.assertEqual(tushare_http("daily", {"ts_code": "000001.SZ"}, ["ts_code"]), [{"ts_code": "000001.SZ"}])
            request = http.call_args.args[0]
            self.assertTrue(request.full_url.startswith("https://"))
            self.assertEqual(json.loads(request.data)["fields"], "ts_code")
        bad = {"code": 2002, "msg": "denied test-secret"}
        with patch("core.prepare_data.get_tushare_token", return_value="test-secret"), patch("core.prepare_data.urlopen", return_value=io.BytesIO(json.dumps(bad).encode())):
            with self.assertRaises(LabError) as caught:
                tushare_http("daily", {}, [])
            self.assertNotIn("test-secret", str(caught.exception))
        with patch("core.prepare_data.get_tushare_token", side_effect=LabError("TUSHARE_TOKEN 未配置")):
            with self.assertRaisesRegex(LabError, "TUSHARE_TOKEN"):
                tushare_http("daily", {}, [])


if __name__ == "__main__":
    unittest.main()

"""离线跨仓验收。在独立临时目录模拟行情提供方、富途账户和交易时钟。"""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest

from core import data, fixtures, native, paper
from core.common import LabError
from core.parameters import NO_PARAMETERS
from core.research import Platform, OPERATIONS
from test_opening_window import fixture


STRATEGY = """import random
calls = 0
def decide(history, account, params):
    global calls
    calls += 1
    action = 'sell' if account['available_quantity'] else 'hold' if account['quantity'] else 'buy'
    return {'action': action, 'reason': str((calls, random.getrandbits(32), hash('sample')))}
"""

def write(path, value):
    path.write_text(json.dumps(value))
    return path


BROKER = """import sys, json
from pathlib import Path
from quant_bridge import runner
from quant_bridge.opening_execution import window, WINDOW_MODEL
sys.argv = [sys.argv[0], *sys.argv[4:]]
settings = json.loads(Path(sys.argv[sys.argv.index('--config')+1]).read_text())
class SimulatedBroker(runner.DemoAdapter):
    def __init__(self, *, account_id, environment, **rest):
        super().__init__()
        self.account_id, self.environment = account_id, environment
    def get_account(self):
        return settings["test_account"]
runner.time.time_ns = lambda: window(settings["test_day"], WINDOW_MODEL)[0] + 100000000
runner.FutuAdapter = SimulatedBroker
runner.main()
"""

OPENING = """from quant_bridge import opening_service as service
from quant_bridge.opening_execution import window, WINDOW_MODEL
import json, sys
from pathlib import Path
day = json.loads(Path(sys.argv[sys.argv.index('--broker-config')+1]).read_text())["test_day"]
now = window(day, WINDOW_MODEL)[0] + 100000000
service.time.time_ns = lambda: now
class RecordedBook:
    def __init__(self, symbol, **kwargs):
        self.symbol = symbol
    def get_book(self, side):
        return dict(symbol=self.symbol, price_type='raw', official_open=200000,
                    open_date=day, open_observed_at_ns=now, observed_at_ns=now,
                    ask=200000, bid=199900, ask_size=1000, bid_size=1000)
    def close(self):
        pass
service.FutuBook = RecordedBook
service.main()
"""


class PaperPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ql-', dir='/tmp')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.platform = Platform(self.root)
        self.bundle, rules = fixture()
        # 模拟外部行情提供方的“真实行情”接口，以便覆盖生产入口的来源检查。
        # 数据仅存在本测试的临时仓库，所有时点和价格均为测试输入。
        self.bundle["metadata"].update(kind="real", symbol="600036.SH", source="offline provider contract fixture")
        for row in self.bundle["execution_window_minutes"]["bars"]:
            row.update(open="20.00", high="20.05", low="19.95", close="20.01")
        self.cfg = dict(scope=fixtures.scope(self.bundle), rules=rules, purpose="离线接口验收",
                        limits=dict(seconds=20, memory_mb=256, output_bytes=1048576),
                        allowed_operations=sorted(OPERATIONS), data_version=data.save_version(self.root, self.bundle),
                        review_policy=dict(freeze_authorized=True, conditions=[
                            dict(metric="development_excess", op=">=", value=-1)],
                            cost_stress=dict(commission_multiplier=2, slippage_add=.001)))

    def test_missing_day_rejected_before_task_creation(self):
        day = self.bundle["calendar"][2]
        section = self.bundle["execution_window_minutes"]
        del section["official_open_known_by_0930"][day]
        section["bars"] = [r for r in section["bars"] if r["date"] != day]
        self.cfg["data_version"] = data.save_version(self.root, self.bundle)
        with self.assertRaisesRegex(LabError, day):
            self.platform.create_task("A-0001", self.cfg)
        self.assertFalse(self.platform.path("A-0001").exists())
        self.cfg["scope"]["start"] = self.bundle["calendar"][3]
        self.platform.create_task("A-0001", self.cfg)

    def test_calendar_rejects_skipped_session_and_missing_date(self):
        receipt = dict(provider="Tushare HTTPS API", retrieved_at_utc="fixture",
                       request=dict(exchange="SSE", start_date="20240105", end_date="20240109"))
        path = self.root / "calendar.json"
        rows = [dict(exchange="SSE", cal_date=f"2024010{i}", is_open=int(i in (5, 8, 9))) for i in range(5, 10)]
        write(path, dict(receipt, rows=rows))
        paper.confirm_next_session("600036.SH", "2024-01-05", "2024-01-08", path)
        with self.assertRaises(LabError):
            paper.confirm_next_session("600036.SH", "2024-01-05", "2024-01-09", path)
        write(path, dict(receipt, rows=rows[0:1]+rows[2:]))
        with self.assertRaises(LabError):
            paper.confirm_next_session("600036.SH", "2024-01-05", "2024-01-08", path)

    def start(self, name, cmd):
        log = open(self.root / (name + ".log"), "w+")
        self.addCleanup(log.close)
        proc = subprocess.Popen(cmd, stdout=log, stderr=log, env={
            **os.environ, "PYTHONPATH": str(native.trade_root() / "adapters/python")})
        def stop():
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=8)
        self.addCleanup(stop)
        return proc, log

    def wait(self, processes, condition):
        end = time.monotonic() + 15
        while time.monotonic() < end:
            for proc, log in processes:
                if proc.poll() is not None:
                    log.seek(0)
                    self.fail(log.read())
            if condition():
                return
            time.sleep(.03)
        self.fail("模拟交易超时")

    def test_new_goal_through_paper_fill_and_next_sell(self):
        trade = native.trade_root()
        binary = os.environ.get("QUANT_CPP_SERVICE_BINARY", trade / "build/debug/cpp_trader")
        self.assertTrue(Path(binary).is_file(), "先在相邻 quant_trade 构建 cpp_trader，或设置 QUANT_CPP_SERVICE_BINARY")
        task = "A-0001"
        self.platform.create_task(task, self.cfg)
        run = self.platform.dispatch(task, "run_backtest", request_id="test", experiment_id="E-001",
                                     source=STRATEGY, params={}, parameter_spec=NO_PARAMETERS)
        self.assertEqual(run["record"]["status"], "completed", run["outcome"].get("error"))
        decisions = run["outcome"]["result"]["decisions"]
        review = self.platform.dispatch(task, "submit_review", request_id="submit",
                candidates=[dict(run_id=run["record"]["run_id"], reason="离线验收")],
                history=dict(complete=True, analysis=[], external=[]))
        auto = review["automatic_review"]
        self.assertEqual(auto["status"], "frozen", str(auto)[-7000:])
        release = auto["freeze"]["result"]["release_id"]
        days = self.bundle["calendar"]
        directory = self.root / "intents"
        directory.mkdir()
        broker = write(self.root / "broker.json", dict(execution_id=42, environment="SIMULATE",
                       broker_account_id=123, symbol="600036.SH", plans=[], test_day=days[1],
                       test_account=[100000000, 0, 0, 0, 0]))
        calendar = next((Path(__file__).resolve().parents[1] / "data/receipts").glob("*/trade_cal.json"))
        sock, db = self.root / "t.sock", self.root / "cpp.db"
        wrapper = self.root / "broker-python"
        wrapper.write_text("#!" + sys.executable + "\n" + BROKER)
        wrapper.chmod(0o700)
        trader = self.start("trader", [str(binary), "--mode", "futu", "--account-id", "123", "--python",
                str(wrapper), "--socket", str(sock), "--database", str(db), "--journal",
                str(self.root / "broker.db"), "--config", str(broker)])
        self.wait([trader], Path(str(sock)+".account").exists)
        opening = self.start("opening", [sys.executable, "-B", "-c", OPENING, "--socket", str(sock),
                "--database", str(db), "--broker-config", str(broker), "--spool", str(directory),
                "--journal", str(self.root / "opening.db"), "--engine-directory", str(self.root / "artifacts/engines")])
        self.wait([trader, opening], (self.root / "opening.db").exists)

        def generate(index):
            day, execution = days[index:index+2]
            request = write(self.root / "input.json", dict(execution_id=42, symbol="600036.SH",
                       decision_date=day, trading_day=execution, order_id=index+1, buy_quantity=100,
                       daily_limits=dict(trading_day=execution, upper=220000, lower=180000),
                       limits=dict(max_order_quantity=1000, max_position=2000, buy_quantity_step=100,
                                   price_tick=100, fee_reserve=50000)))
            output = directory / (day + ".json")
            args = SimpleNamespace(task=task, release=release, input=request, data_version=self.cfg["data_version"],
                                   socket=sock, broker_config=broker, output=output, calendar_receipt=calendar)
            self.assertTrue(paper.plan(self.root, args)["published"])
            intent = json.loads(output.read_text())
            expected = next(r for r in decisions if r["date"] == day)
            self.assertEqual(intent["source"]["decision"], {k: expected[k] for k in ("action", "reason")})
            return intent

        self.assertEqual(generate(0)["side"], 0)
        with sqlite3.connect(db) as ledger:
            self.wait([trader, opening], lambda: ledger.execute(
                "SELECT filled_quantity, done FROM orders WHERE order_id=1").fetchone() == (100, 1))
            self.assertEqual(ledger.execute("SELECT cash,position,available_position,reserved_cash FROM account_current"
                                            ).fetchone(), (79900000, 100, 0, 0))
        sell = generate(1)
        self.assertEqual((sell["side"], sell["quantity"]), (1, 100))
        # 次日重连券商，只确认 60 股可卖。恢复同一个账本和执行日志。
        for proc, _ in (opening, trader):
            proc.terminate()
            self.assertEqual(proc.wait(timeout=8), 0)
        settings = json.loads(broker.read_text())
        settings.update(test_day=days[2], test_account=[79900000, 0, 100, 60, 0])
        write(broker, settings)
        trader = self.start("trader-next", trader[0].args)
        self.wait([trader], Path(str(sock)+".account").exists)
        opening = self.start("opening-next", opening[0].args)
        with sqlite3.connect(db) as ledger:
            self.wait([trader, opening], lambda: ledger.execute(
                "SELECT side,filled_quantity,done FROM orders WHERE order_id=2").fetchone() == (1, 60, 1))
            self.assertEqual(ledger.execute("SELECT cash,position,available_position,reserved_position FROM account_current"
                                            ).fetchone(), (91840000, 40, 0, 0))

"""Explicit synthetic data used for account and interface regression only."""
from copy import deepcopy


def rules():
    return {"initial_cash": "10000", "lot_size": 100, "commission": "0.001", "minimum_fee": "0", "sell_tax": "0", "transfer_fee": "0",
            "slippage": "0", "invest_fraction": "0.51", "dividend_tax": "0", "price_tick": "0.01", "model": "next_open_v1"}


def bundle():
    days = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08", "2024-01-09"]
    prices = [(10, 10), (10, 10.5), (11, 11), (10.8, 10), (9.8, 10.3), (10.4, 10.5)]
    bars = [{"date": d, "open": str(o), "high": str(max(o,c)+1), "low": str(min(o,c)-1), "close": str(c),
             "volume": "100000", "amount": "1000000", "available_date": d} for d, (o,c) in zip(days, prices)]
    return {"metadata": {"symbol": "HAND", "frequency": "1d", "price_type": "raw", "volume_unit": "share", "amount_unit": "CNY",
                         "kind": "synthetic", "source": "hand-entered regression fixture, not real quotes", "event_coverage": "reviewed",
                         "event_evidence": "fixture explicitly has no corporate events", "history_availability": "verified"},
            "calendar": days, "bars": bars,
            "factors": [{"date": d, "factor": "1", "effective_date": d, "available_date": d} for d in days], "events": [], "suspensions": []}


def scope(b=None):
    b = b or bundle()
    return {"symbol": b["metadata"]["symbol"], "frequency": "1d", "history_start": b["calendar"][0], "start": b["calendar"][0], "end": b["calendar"][-1], "price_type": "hfq"}

"""Point-in-time monthly model fitting for dated, projected market histories."""
from datetime import date
from decimal import Decimal
from itertools import groupby

from core.common import digest, require
from core.neural_model import features, fit, load_model, predict


DEFAULTS = dict(train_months=6, epochs=12, seed=19, entry=0.0023, exit=0.0)


def settings(params):
    require(isinstance(params, dict) and set(params) <= set(DEFAULTS), "未知训练参数")
    cfg = {**DEFAULTS, **params}
    require(type(cfg["train_months"]) is int and 1 <= cfg["train_months"] <= 120,
            "训练窗口须在 1 至 120 个月之间")
    require(type(cfg["epochs"]) is int and 1 <= cfg["epochs"] <= 500
            and type(cfg["seed"]) is int and 0 <= cfg["seed"] < 2**32, "训练轮次或种子无效")
    require(all(type(cfg[k]) in (float, int) and -1 <= cfg[k] <= 1 for k in ("entry", "exit"))
            and cfg["exit"] <= cfg["entry"], "进出场门槛无效，收益率以小数表示")
    return cfg


def first_of_month(day, offset=0):
    d = date.fromisoformat(day)
    year, month = divmod(d.year * 12 + d.month - 1 + offset, 12)
    return date(year, month + 1, 1).isoformat()


def observations(history):
    """Label lives on [next open, following open]. Keep missing labels for inference."""
    result = []
    for i, bar in enumerate(history):
        x = features(history, i)
        if x is None:
            continue
        mature = y = None
        reason = "awaiting_next_two_opens"
        if i + 2 < len(history):
            entry, exit_bar = history[i+1:i+3]
            mature = exit_bar["date"]
            if Decimal(entry["factor"]) == Decimal(exit_bar["factor"]):
                y = float(Decimal(exit_bar["raw_open"]) / Decimal(entry["raw_open"]) - 1)
                reason = None
            else:
                # Public strategy history has adjustment factors but no cash entitlement detail.
                # Exclude the crossing instead of treating raw ex-dividend moves as investment losses.
                reason = "corporate_action_in_holding_period"
        result.append(dict(date=bar["date"], x=x, label_date=mature, y=y, exclusion=reason))
    return result


def training_records(panel, starts, effective, cfg):
    """panel maps symbol to observations; all symbols share the same as-of cutoff."""
    start = first_of_month(effective, -cfg["train_months"])
    if min(starts.values())[:7] > start[:7]:
        return []
    records = [(r["date"], symbol, r) for symbol, rows in panel.items() for r in rows
               if start <= r["date"] < effective and r["label_date"] is not None
               and r["label_date"] < effective and r["y"] is not None]
    records.sort(key=lambda item: (item[0], item[1]))
    if len({day for day, _, _ in records}) < 20:
        return []
    return records


def month_model(panel, starts, effective, cfg, kind):
    records = training_records(panel, starts, effective, cfg)
    if not records:
        return None
    model = fit([r["x"] for _, _, r in records], [r["y"] for _, _, r in records],
                kind=kind, epochs=cfg["epochs"], seed=cfg["seed"])
    return dict(effective=effective, expires=first_of_month(effective, 1),
                train_start=first_of_month(effective, -cfg["train_months"]), last_label=max(r["label_date"] for _, _, r in records),
                samples=len(records), symbols=sorted({s for _, s, _ in records}),
                training_sha256=digest([[s, r["date"], r["label_date"], r["x"], r["y"]]
                                        for _, s, r in records]), artifact=model)


def prediction_decision(score, holding, cfg):
    if score is None:
        return dict(action="hold", reason="等待训练窗口和可用特征")
    target = int(score > (cfg["exit"] if holding["has_position"] else cfg["entry"]))
    return dict(target=target, reason=f"预测开盘到开盘收益 {score:.10f}")


def walk_forward(histories, target, params):
    cfg = settings(params)
    require(target in histories and all(histories.values()), "缺少目标股票或行情")
    for history in histories.values():
        dates = [r["date"] for r in history]
        require(dates == sorted(set(dates)), "逐日行情须按日期升序且无重复")
    data = {name: observations(rows) for name, rows in histories.items()}
    starts = {name: rows[0]["date"] for name, rows in histories.items()}
    predictions, folds = [], []
    for month, group in groupby(data[target], key=lambda r: first_of_month(r["date"])):
        network = month_model(data, starts, month, cfg, "mlp")
        if network is None:
            continue
        linear = month_model(data, starts, month, cfg, "linear")
        folds.append(dict(effective=month, network=network, linear=linear))
        models = [load_model(m["artifact"]) for m in (network, linear)]
        for row in group:
            predictions.append(dict(date=row["date"], label_date=row["label_date"],
                                    realized=row["y"], exclusion=row["exclusion"],
                                    network=predict(models[0], row["x"]), linear=predict(models[1], row["x"])))
    require(folds, "可见历史不足一个训练窗口及后续测试月")
    scored = [r for r in predictions if r["realized"] is not None]
    errors = {name: sum((r[name]-r["realized"])**2 for r in scored) / len(scored)
              for name in ("network", "linear")} if scored else {}
    absolute_errors = {name: sum(abs(r[name] - r["realized"]) for r in scored) / len(scored)
                       for name in ("network", "linear")} if scored else {}
    next_month = first_of_month(histories[target][-1]["date"], 1)
    # A peer's longer history must not advance the as-of date of a target's export.
    as_of = histories[target][-1]["date"]
    known = {s: [r for r in rows if r["label_date"] and r["label_date"] <= as_of] for s, rows in data.items()}
    upcoming = dict(effective=next_month)
    for key, kind in (("network", "mlp"), ("linear", "linear")):
        upcoming[key] = month_model(known, starts, next_month, cfg, kind)
    return dict(config=cfg, target=target, folds=folds, predictions=predictions,
                upcoming=upcoming if upcoming["network"] else None,
                summary=dict(folds=len(folds), predictions=len(predictions), scored=len(scored),
                             excluded_corporate_actions=sum(r["exclusion"] == "corporate_action_in_holding_period"
                                                            for r in predictions), mean_squared_error=errors,
                             mean_absolute_error=absolute_errors))


def prepare_return_model(history, params, effective, kind):
    """Build one model using bars strictly before its first effective date."""
    cfg = settings(params)
    start = first_of_month(effective, -cfg["train_months"])
    if not history or history[0]["date"][:7] > start[:7]:
        return None
    require(history[-1]["date"] < effective, "月度训练收到了生效日之后的行情")
    first = next((i for i, row in enumerate(history) if row["date"] >= start), len(history))
    panel = {"target": observations(history[max(0, first-20):])}
    starts = {"target": history[0]["date"]}
    if kind == "buy_hold":
        return bool(training_records(panel, starts, effective, cfg))
    return month_model(panel, starts, effective, cfg, kind)


def monthly_decision(history, holding, params, record):
    cfg = settings(params)
    score = None
    if record is not None:
        day = history[-1]["date"]
        require(record["last_label"] < record["effective"] <= day < record["expires"], "模型与当前决策日不匹配")
        x = features(history, len(history) - 1)
        if x is not None:
            score = predict(load_model(record["artifact"]), x)
    return prediction_decision(score, holding, cfg)


def causal_decision(history, holding, params, kind):
    """Single-decision interface retained for earlier examples."""
    effective = first_of_month(history[-1]["date"])
    prefix = [r for r in history if r["date"] < effective]
    record = prepare_return_model(prefix, params, effective, kind)
    if kind == "buy_hold":
        ready = holding["has_position"] or (record and features(history, len(history)-1) is not None)
        return dict(target=int(bool(ready)), reason="从模型首次可用日起买入持有")
    return monthly_decision(history, holding, params, record)

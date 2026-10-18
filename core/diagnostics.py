"""Account-return diagnostics; Bailey et al. CSCV / Bailey & Lopez de Prado DSR.

Sources and conventions are documented in docs/第三阶段使用说明.md. No scoring
threshold is embedded here. Unavailable estimates remain explicit states.
"""
import itertools
import math
from statistics import NormalDist, mean, variance, stdev

from core.common import number, require

VERSION = "cscv-dsr-v1"


def unavailable(reason, status="insufficient"):
    return {"status": status, "reason": reason, "algorithm": VERSION}


def settings(value=None):
    value = dict(value or {})
    require(set(value) <= {"annual_periods", "risk_free_annual", "pbo_partitions", "pbo_metric"}, "统计口径字段错误")
    cfg = {"annual_periods": 252, "risk_free_annual": 0.0, "pbo_partitions": 8, "pbo_metric": "sharpe", **value}
    require(type(cfg["annual_periods"]) is int and 1 <= cfg["annual_periods"] <= 366, "年化频率错误")
    require(-1 < float(number(cfg["risk_free_annual"])) < 1, "无风险年收益假设错误")
    require(type(cfg["pbo_partitions"]) is int and cfg["pbo_partitions"] in (2, 4, 6, 8, 10, 12), "PBO 分片须为 2 至 12 的偶数")
    require(cfg["pbo_metric"] in ("sharpe", "return"), "PBO 排名指标只支持 sharpe 或 return")
    return cfg


def returns(result):
    previous = float(number(result["metrics"]["initial_equity"]))
    rows = []
    for row in result["daily"]:
        equity = float(number(row["equity"]))
        require(previous > 0 and equity > 0, "收益序列需要正的账户权益")
        rows.append({"date": row["date"], "return": equity / previous - 1})
        previous = equity
    return rows


def sharpe(values, config=None):
    cfg = settings(config)
    xs = [float(number(v)) for v in values]
    if len(xs) < 3:
        return unavailable("至少需要三个日收益观测")
    rf = (1 + float(cfg["risk_free_annual"])) ** (1 / cfg["annual_periods"]) - 1
    excess = [x - rf for x in xs]
    sd = stdev(excess)
    if sd <= 1e-15:
        return unavailable("收益无波动，夏普无定义")
    avg = mean(excess)
    sr = avg / sd
    centered = [x - avg for x in excess]
    m2 = mean([x*x for x in centered])
    return {"status": "computed", "daily": sr, "annualized": sr * math.sqrt(cfg["annual_periods"]),
            "n": len(xs), "skewness": mean([x**3 for x in centered]) / m2**1.5,
            "kurtosis": mean([x**4 for x in centered]) / m2**2, "settings": cfg,
            "algorithm": VERSION, "assumption": "日净收益，样本标准差；年化假设无序列相关；峰度非超额峰度"}


def score(values, metric, config):
    if metric == "return":
        return math.prod(1 + x for x in values) - 1
    result = sharpe(values, config)
    return result.get("daily")


def pbo(series, config=None):
    cfg = settings(config)
    if len(series) < 2:
        return unavailable("完整记录确认仅一个不同方案，无多方案择优", "not_applicable")
    n = len(series[0])
    require(all(len(s) == n for s in series), "PBO 收益日期必须逐项对齐")
    blocks = cfg["pbo_partitions"]
    if n < blocks * 3:
        return unavailable("观测不足：每个连续分片至少三个日收益")
    # All observations are used; at most one row difference between blocks.
    chunks = [list(range(i*n//blocks, (i+1)*n//blocks)) for i in range(blocks)]
    aggregates = []
    for s in series:
        blocks_summary = []
        for chunk in chunks:
            avg = mean(s[i] for i in chunk)
            blocks_summary.append((len(chunk), avg, math.fsum((s[i]-avg)**2 for i in chunk), math.prod(1+s[i] for i in chunk)))
        aggregates.append(blocks_summary)
    rf = (1 + float(cfg["risk_free_annual"])) ** (1/cfg["annual_periods"]) - 1
    def grouped_score(candidate, indices):
        blocks = [aggregates[candidate][i] for i in indices]
        if cfg["pbo_metric"] == "return":
            return math.prod(b[3] for b in blocks)-1
        count = sum(b[0] for b in blocks)
        avg = math.fsum(b[0]*b[1] for b in blocks)/count
        # Centered sums avoid catastrophic cancellation for constant returns.
        var = math.fsum(b[2]+b[0]*(b[1]-avg)**2 for b in blocks)/(count-1)
        if var <= 1e-30:
            return None
        return (avg-rf)/math.sqrt(var)
    rows = []
    for selected in itertools.combinations(range(blocks), blocks//2):
        other = [b for b in range(blocks) if b not in selected]
        ins = [grouped_score(i, selected) for i in range(len(series))]
        outs = [grouped_score(i, other) for i in range(len(series))]
        if any(x is None for x in ins + outs):
            return unavailable("某片段夏普无定义；不能删除该方案或该分片后冒充完整统计")
        winners = [i for i, x in enumerate(ins) if math.isclose(x, max(ins), rel_tol=1e-12, abs_tol=1e-15)]
        # Average over tied IS winners; OOS tied ranks use mid-rank.
        ranks = []
        for winner in winners:
            v = outs[winner]
            equal = sum(math.isclose(x, v, rel_tol=1e-12, abs_tol=1e-15) for x in outs)
            lower = sum(x < v and not math.isclose(x, v, rel_tol=1e-12, abs_tol=1e-15) for x in outs)
            omega = (lower + (equal + 1)/2) / (len(series) + 1)
            ranks.append(omega)
        rows.append({"train_blocks": list(selected), "winners": winners, "oos_relative_ranks": ranks,
                     "underperform_fraction": mean([float(x <= .5) for x in ranks])})
    return {"status": "computed", "value": mean([r["underperform_fraction"] for r in rows]),
            "algorithm": VERSION, "settings": cfg, "splits": rows, "observations": n,
            "tie_policy": "训练并列者均分权重，验证并列取平均秩；相对秩不大于 0.5 计入原论文 λ≤0",
            "meaning": "此批开发方案的选择风险估计，不是最终策略未来亏损概率"}


def dsr(series, selected_index, config=None):
    cfg = settings(config)
    summaries = [sharpe(s, cfg) for s in series]
    if any(x["status"] != "computed" for x in summaries):
        return unavailable("某方案收益过短或无波动，无法完整估计多次尝试的夏普分布")
    m = len(series)
    if m < 2:
        return unavailable("仅一个不同方案，无法从搜索样本估计夏普分布方差", "not_applicable")
    correlations = []
    for a, b in itertools.combinations(series, 2):
        require(len(a) == len(b), "DSR 收益日期必须对齐")
        avg_a, avg_b = mean(a), mean(b)
        covariance = sum((x-avg_a)*(y-avg_b) for x, y in zip(a, b)) / (len(a)-1)
        correlations.append(covariance / (stdev(a)*stdev(b)))
    rho_raw = mean(correlations)
    rho = min(1.0, max(0.0, rho_raw))
    effective = rho + (1-rho)*m
    sr_variance = variance([s["daily"] for s in summaries])
    # Appendix 3's mean-correlation approximation. N=1 has E[max Z]=0.
    threshold = 0.0
    if effective > 1 + 1e-12:
        normal = NormalDist()
        threshold = math.sqrt(sr_variance) * ((1-.5772156649015329)*normal.inv_cdf(1-1/effective)
                    + .5772156649015329*normal.inv_cdf(1-1/(effective*math.e)))
        # The extreme-value approximation is unsuitable near N=1; expectation
        # cannot be negative. Report the clipping and small-N limitation.
        threshold = max(0.0, threshold)
    chosen = summaries[selected_index]
    sr = chosen["daily"]
    denominator = 1-chosen["skewness"]*sr+(chosen["kurtosis"]-1)/4*sr*sr
    if denominator <= 0:
        return unavailable("修正夏普的方差近似非正，不能计算")
    z = (sr-threshold)*math.sqrt(chosen["n"]-1)/math.sqrt(denominator)
    return {"status": "computed", "value": NormalDist().cdf(z), "algorithm": VERSION,
            "raw_trials": m, "effective_trials": effective, "mean_correlation": rho_raw,
            "method": "附录3平均相关近似 N=ρ+(1-ρ)M，ρ限制在[0,1]；单期夏普方差及原始峰度",
            "trial_sharpe_variance": sr_variance, "benchmark_daily_sharpe": threshold,
            "selected_sharpe": chosen, "settings": cfg,
            "limitations": "独立有效次数是近似；小N极值近似偏差、时间相关和未记录尝试不被消除；不是盈利概率"}


def periods(result, config=None):
    rows = returns(result)
    groups = {}
    for row in rows:
        groups.setdefault(row["date"][:4], []).append(row)
    return [{"year": y, "start": rs[0]["date"], "end": rs[-1]["date"],
             "return": math.prod(1+r["return"] for r in rs)-1,
             "sharpe": sharpe([r["return"] for r in rs], config),
             "account": "同一连续账户的分段表现，段首承接前一日资产；不是空仓重新回测"}
            for y, rs in sorted(groups.items())]

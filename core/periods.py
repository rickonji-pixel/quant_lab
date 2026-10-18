"""Fixed calendar-month research/holdout boundaries; no moving clock."""
from copy import deepcopy
from datetime import date as Day, timedelta
import calendar

from core.common import date, require


def months(day, offset):
    d = Day.fromisoformat(date(day))
    m = d.year * 12 + d.month - 1 + offset
    y, m = divmod(m, 12)
    return Day(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1])).isoformat()


def partition(scope, bundle, prior_use="unknown"):
    require(prior_use in ("unseen", "seen", "unknown"), "预留期既往用途须为 unseen、seen 或 unknown")
    full = deepcopy(scope)
    # Inclusive dates: 2022-01-01..2024-12-31 is exactly three calendar years.
    exclusive_end = (Day.fromisoformat(full["end"]) + timedelta(days=1)).isoformat()
    reserve = exclusive_end >= months(full["history_start"], 36)
    development, holdout, boundary = deepcopy(full), None, None
    if reserve:
        boundary = months(exclusive_end, -9)
        before = [d for d in bundle["calendar"] if full["history_start"] <= d < boundary]
        after = [d for d in bundle["calendar"] if boundary <= d <= full["end"]]
        require(before and after, "研究期或预留期没有实际交易日")
        require(full["start"] <= before[-1], "执行起点进入预留期；不能通过缩短回测范围免除完整历史的预留规则")
        development["end"] = before[-1]
        holdout = {**full, "start": after[0], "end": after[-1]}
    return {"algorithm": "calendar_3y_9m_inclusive_v1", "full_scope": full,
            "full_history": {"start": full["history_start"], "end": full["end"]},
            "research_scope": development, "holdout_scope": holdout,
            "calendar_boundary": boundary, "cutoff": full["end"], "prior_use": prior_use,
            "reason": "最后九个自然月供审查" if reserve else "完整历史不足三年，不预留"}


def research_scope(config):
    return config.get("partition", {}).get("research_scope", config["scope"])


def sub_scope(config, start, end):
    base = research_scope(config)
    require(base["start"] <= date(start) <= date(end) <= base["end"], "计算日期超出研究范围，不能进入预留期")
    return {**base, "start": start, "end": end}


def assert_research(config, snapshot):
    base = research_scope(config)
    scope = snapshot["scope"]
    require(base["history_start"] <= scope["history_start"] <= scope["start"]
            and base["start"] <= scope["start"] <= scope["end"] <= base["end"],
            "此运行超出研究范围；审查材料请通过 read_review 查询，不能用于候选比较")

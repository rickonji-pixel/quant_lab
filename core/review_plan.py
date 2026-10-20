"""Deterministic platform-owned review plan. Research requests cannot configure it."""
from copy import deepcopy
from core import parameters

VERSION = "platform_review_v2"
CHECKS = ("search_history", "pbo", "dsr", "sharpe", "periods", "reproduce", "baseline",
          "account_data", "historical_availability", "future_data", "parameters", "cost", "holdout")


def parameter_plan(params, parameter_spec=None):
    return parameters.plan(params, parameter_spec)


def build(candidate_input, config, statistics):
    return {"version": VERSION, "owner": "platform", "checks": list(CHECKS),
            "parameters": parameter_plan(candidate_input["params"], candidate_input.get("parameter_spec")),
            "cost_stress": deepcopy(config["review_policy"]["cost_stress"]),
            "statistics": deepcopy(statistics), "research_scope": deepcopy(candidate_input["scope"]),
            "holdout_scope": deepcopy(config.get("partition", {}).get("holdout_scope")),
            "adoption_conditions": deepcopy(config["review_policy"]["conditions"])}

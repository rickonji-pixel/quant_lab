from core.neural_walk import causal_decision


def decide(history, holding, params):
    return causal_decision(history, holding, params, "buy_hold")

from core.neural_walk import monthly_decision, prepare_return_model


def prepare_month(history, params, effective):
    return prepare_return_model(history, params, effective, "linear")


def decide(history, holding, params, model):
    return monthly_decision(history, holding, params, model)

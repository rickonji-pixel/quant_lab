"""Deterministic CPU training and inference. Returns are fractions (0.01 = 1%)."""
import math

from core.common import digest, require


FEATURES = ("return_1", "return_5", "return_20", "volatility_20",
            "amount_ratio_20", "close_location", "overnight_gap", "intraday_return")
FORMAT = "bank_daily_regression_v1"
WIDTH = 8


def features(history, end):
    """Eight same-symbol inputs as of the close; only the trailing 21 rows are read."""
    if end < 20:
        return None
    bars = history[end-20:end+1]
    close = [float(b["close"]) for b in bars]
    changes = [cur / prev - 1 for prev, cur in zip(close, close[1:])]
    mean = sum(changes) / 20
    volatility = math.sqrt(sum((v - mean) ** 2 for v in changes) / 20)
    current = bars[-1]
    # Relative turnover uses prior sessions; daily amounts may use yuan or thousands of yuan.
    average_amount = sum(float(b["amount"]) for b in bars[:-1]) / 20
    if average_amount <= 0:
        return None
    high, low, opening = (float(current[key]) for key in ("high", "low", "open"))
    result = [changes[-1], close[-1] / close[-6] - 1, close[-1] / close[0] - 1,
              volatility, float(current["amount"]) / average_amount - 1,
              (close[-1] - low) / (high - low) if high > low else 0.5,
              opening / close[-2] - 1, close[-1] / opening - 1]
    require(all(math.isfinite(x) for x in result), "模型输入出现非有限数")
    return result


def center_scale(values):
    center = sum(values) / len(values)
    scale = math.sqrt(sum((v - center) ** 2 for v in values) / len(values))
    return center, scale if scale > 1e-12 else 1.0


def standardize(row, model):
    return [(x - m) / s for x, m, s in zip(row, model["center"], model["scale"], strict=True)]


def forward(x, weights):
    hidden = [math.tanh(sum(a * b for a, b in zip(x, row)) + bias)
              for row, bias in zip(weights["w1"], weights["b1"])]
    inputs = hidden if hidden else x
    return sum(v * w for v, w in zip(inputs, weights["w2"])) + weights["b2"], inputs


def fit(xs, ys, *, kind, epochs, seed):
    """Fit all preprocessing on these rows. Every invocation starts with fresh weights."""
    require(kind in ("mlp", "linear") and xs and len(xs) == len(ys), "训练样本或模型类型无效")
    require(type(epochs) is int and 1 <= epochs <= 500 and type(seed) is int
            and 0 <= seed < 2**32, "轮次或随机种子无效")
    require(all(len(row) == len(FEATURES) and all(math.isfinite(v) for v in row) for row in xs)
            and all(math.isfinite(y) for y in ys), "训练样本维度或数值无效")
    stats = [center_scale(column) for column in zip(*xs)]
    y_mean, y_scale = center_scale(ys)
    model = dict(format=FORMAT, kind=kind, features=list(FEATURES), center=[m for m, _ in stats],
                 scale=[s for _, s in stats], y_mean=y_mean, y_scale=y_scale)
    x = [standardize(row, model) for row in xs]
    y = [(value - y_mean) / y_scale for value in ys]
    from core.torch_training import fit_regressor, pytorch
    torch = pytorch()

    def build(width):
        if kind == "linear":
            return torch.nn.Sequential(torch.nn.Linear(width, 1))
        return torch.nn.Sequential(torch.nn.Linear(width, WIDTH), torch.nn.Tanh(), torch.nn.Linear(WIDTH, 1))

    network = fit_regressor(build, x, y, epochs=epochs, seed=seed)
    head = network[-1]
    hidden = network[0] if kind == "mlp" else None
    model["weights"] = dict(w1=hidden.weight.detach().tolist() if hidden is not None else [],
                            b1=hidden.bias.detach().tolist() if hidden is not None else [],
                            w2=head.weight.detach()[0].tolist(), b2=head.bias.item())
    model["training"] = dict(framework="PyTorch", version=str(torch.__version__), device="cpu",
                             dtype="float64", optimizer="Adam", learning_rate=0.01, batch_size=32,
                             loss="Huber", delta=5.0, epochs=epochs, seed=seed)
    # digest uses strict JSON and also rejects NaN/Inf.
    return {"model": model, "sha256": digest(model)}


def load_model(artifact):
    model = artifact["model"]
    require(digest(model) == artifact["sha256"] and model.get("format") == FORMAT
            and model.get("features") == list(FEATURES), "权重文件指纹、格式或特征顺序不符")
    kind, weights = model["kind"], model["weights"]
    hidden = WIDTH if kind == "mlp" else 0
    require(kind in ("mlp", "linear") and len(weights["w1"]) == len(weights["b1"]) == hidden
            and all(len(row) == len(FEATURES) for row in weights["w1"])
            and len(weights["w2"]) == (hidden or len(FEATURES))
            and len(model["scale"]) == len(model["center"]) == len(FEATURES)
            and all(s > 0 for s in model["scale"]) and model["y_scale"] > 0, "权重形状或标准化比例无效")
    return model


def predict(model, row):
    score, _ = forward(standardize(row, model), model["weights"])
    value = model["y_mean"] + model["y_scale"] * score
    require(math.isfinite(value), "模型预测出现非有限数")
    return value



def score_record(record, history):
    """Read-only inference from a window's weights. Never refit to the scoring batch."""
    require(history, "缺少推理行情")
    day = history[-1]["date"]
    require(record["last_label"] < record["effective"] <= day < record["expires"],
            "权重尚未生效、已经过期或包含未成熟标签")
    x = features(history, len(history)-1)
    require(x is not None, "当日缺少模型需要的历史")
    return predict(load_model(record["artifact"]), x)

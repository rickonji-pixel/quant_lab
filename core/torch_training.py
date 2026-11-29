"""CPU training for scalar-return regressors. Inference can use plain numerical weights."""
import os
import sys
import sysconfig

from core.common import LabError, require


TORCH_VERSION = "2.13.0"


def pytorch():
    # Isolated workers start with -S. Use the interpreter's package directory,
    # without running site initialization, .pth hooks or user-site packages.
    if sys.flags.no_site:
        directory = os.environ.get("QUANT_LAB_TORCH_PACKAGES") or sysconfig.get_path("purelib")
        if directory not in sys.path:
            sys.path.append(directory)
    try:
        import torch
    except ImportError as exc:
        raise LabError(f"训练需要在运行平台的 Python 环境安装 torch=={TORCH_VERSION}") from exc
    require(torch.__version__.split("+")[0] == TORCH_VERSION, f"本实验平台需要 torch=={TORCH_VERSION}")
    return torch


def fit_regressor(build_model, xs, ys, *, epochs, seed, loss_fn=None):
    """Build a fresh nn.Module and minimize a scalar loss on caller-supplied training rows."""
    torch = pytorch()
    x = torch.as_tensor(xs, dtype=torch.float64, device="cpu")
    y = torch.as_tensor(ys, dtype=torch.float64, device="cpu")
    require(y.ndim == 1 or (y.ndim == 2 and y.shape[1] == 1), "每条训练样本需要一个收益标签")
    y = y.reshape(-1, 1)
    require(x.ndim == 2 and len(x) == len(y) > 0 and torch.isfinite(x).all() and torch.isfinite(y).all(),
            "训练需要有限的二维特征和对应的收益标签")
    require(type(epochs) is int and epochs > 0 and type(seed) is int and 0 <= seed < 2**32, "轮数或种子无效")
    with torch.random.fork_rng(devices=[]):
        torch.default_generator.manual_seed(seed)
        model = build_model(x.shape[1]).to(device="cpu", dtype=torch.float64)
        model.train()
        optimizer = torch.optim.Adam(model.parameters(), lr=0.01)
        loss_fn = loss_fn if loss_fn is not None else torch.nn.HuberLoss(delta=5.0)
        for _ in range(epochs):
            for batch in torch.randperm(len(x)).split(32):
                optimizer.zero_grad()
                forecast = model(x[batch])
                require(forecast.shape == y[batch].shape, "回归网络须为每条样本输出一个数，形状为 [批大小, 1]")
                loss = loss_fn(forecast, y[batch])
                require(loss.ndim == 0 and torch.isfinite(loss), "训练损失不是有限标量")
                loss.backward()
                optimizer.step()
        return model.eval()

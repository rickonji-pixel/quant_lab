"""Project-local provider credentials; never search a parent repository."""
import os
import ssl
import sys
from pathlib import Path

from core.common import LabError, read_json, require

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def get_tushare_token(root=None):
    path = Path(root if root is not None else PROJECT_ROOT) / "config/tushare.local.json"
    if path.exists():
        try:
            config = read_json(path)
        except (OSError, ValueError, LabError):
            raise LabError("本项目 config/tushare.local.json 无法读取或不是有效 JSON；不回显配置内容") from None
        require(isinstance(config, dict) and set(config) == {"token"}, "Tushare 本地配置必须且只能包含 token 字段")
        token = config["token"]
        require(isinstance(token, str) and bool(token.strip()), "本项目 Tushare token 未填写；不回退使用其他配置")
        return token.strip()
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    require(token, "请填写本项目 config/tushare.local.json，或显式设置 TUSHARE_TOKEN 环境变量；不读取父目录配置")
    return token


def https_context():
    """Keep TLS verification enabled; use macOS roots if Python has none."""
    context = ssl.create_default_context()
    system_roots = Path("/etc/ssl/cert.pem")
    explicit_ca = os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR")
    if (sys.platform == "darwin" and not explicit_ca
            and context.cert_store_stats()["x509_ca"] == 0 and system_roots.is_file()):
        context.load_verify_locations(cafile=str(system_roots))
    return context

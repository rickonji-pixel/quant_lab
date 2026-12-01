"""Provider credentials come from the developer process environment."""
import os
import ssl
import sys
from pathlib import Path

from core.common import require


def get_tushare_token():
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    require(token, "未设置 TUSHARE_TOKEN；请在本机环境变量中配置后再取数")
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

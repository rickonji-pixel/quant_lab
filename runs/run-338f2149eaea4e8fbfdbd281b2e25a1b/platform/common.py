"""Small shared primitives; no third-party dependency."""
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path


class LabError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise LabError(message)


def number(value):
    require(not isinstance(value, bool), "布尔值不能作为金额")
    try:
        n = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise LabError("无效数值") from None
    require(n.is_finite(), "数值必须有限")
    return n


def money(value):
    return number(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    if not isinstance(value, bytes):
        value = dumps(value).encode()
    return hashlib.sha256(value).hexdigest()


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f, parse_constant=lambda x: (_ for _ in ()).throw(LabError("非法 JSON 数值")))


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(dumps(value) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def immutable_text(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        f.write(value)
        f.flush()
        os.fsync(f.fileno())
    sync_dir(path.parent)


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", value), "编号只允许字母、数字、短横线、下划线")
    return value


def today_utc():
    return datetime.now(timezone.utc).isoformat()


def date(value):
    require(isinstance(value, str), "日期必须是 YYYY-MM-DD")
    try:
        result = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise LabError("日期必须是 YYYY-MM-DD") from None
    require(result.isoformat() == value, "日期格式不规范")
    return value

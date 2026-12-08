"""Settings the developer makes in the first-run wizard that are not secrets and not per project (M8):
<data dir>/settings.json. Today only the local model endpoint. API keys never come here (credentials.py)."""

from __future__ import annotations

import json
import os
from urllib.parse import urlparse

from .i18n import tr
from .config import data_dir

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _path():
    return data_dir() / "settings.json"


def load() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def local_endpoint_error(base_url: str) -> str | None:
    """Why base_url cannot be the local model's endpoint, or None. Local means this machine: a remote address
    would send project content over the network without the egress policy ever seeing it."""
    u = urlparse(base_url)
    if u.scheme not in ("http", "https") or not u.hostname:
        return tr("需要 http(s)://主机:端口/v1 这样的地址")
    if u.hostname not in LOOPBACK:
        return tr("本地模型只能在本机（127.0.0.1 / localhost），收到的是 {0}；云端服务请用对应的云端模型", u.hostname)
    return None


def save_local(base_url: str, model: str) -> None:
    data = load()
    data["local"] = {"base_url": base_url, "model": model}
    p = _path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def local_endpoint() -> tuple[str, str]:
    """(base_url, model): environment variables first (tests, scripts), then the saved setting, then defaults."""
    saved = load().get("local") or {}
    base = os.environ.get("GODOTFORGE_LOCAL_BASE_URL") or saved.get("base_url") or "http://127.0.0.1:8080/v1"
    model = os.environ.get("GODOTFORGE_LOCAL_MODEL") or saved.get("model") or "local"
    return str(base), str(model)

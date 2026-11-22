"""The MCP endpoint file (MCP.md 3): <data>/mcp/<project key>.json = {port, token, project_root, pid, protocol_version}.

Written by the Runtime that serves the project while MCP access is on; removed when access goes off or the Runtime
exits. The token only opens the agent channel (never the editor's). Lives under the user's local profile, like the
editor's discovery files."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .. import PROTOCOL_VERSION
from ..config import data_dir, project_key


def path_for(project_root: str) -> Path:
    d = data_dir() / "mcp"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{project_key(project_root)}.json"


def write(project_root: str, port: int, token: str) -> Path:
    p = path_for(project_root)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({
        "port": port, "token": token, "project_root": project_root, "pid": os.getpid(),
        "protocol_version": PROTOCOL_VERSION, "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }), encoding="utf-8")
    os.replace(tmp, p)
    return p


def read(project_root: str) -> dict | None:
    try:
        data = json.loads(path_for(project_root).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) and {"port", "token"} <= data.keys() else None


def remove_if_ours(project_root: str) -> None:
    p = path_for(project_root)
    try:
        if json.loads(p.read_text(encoding="utf-8")).get("pid") == os.getpid():
            p.unlink()
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass

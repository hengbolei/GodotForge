"""Discovery files: one per editor instance, so several editors can each run their own Runtime.

<data_dir>/runtime/<instance>.json = {port, token, pid, protocol_version, started_at}.
Lives under the user's local profile (per-user ACL on Windows)."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .. import PROTOCOL_VERSION
from ..config import runtime_dir

_INSTANCE_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def path_for(instance: str) -> Path:
    if not _INSTANCE_RE.match(instance):
        raise ValueError(f"invalid instance id: {instance!r}")
    return runtime_dir() / f"{instance}.json"


def write(instance: str, port: int, token: str) -> Path:
    p = path_for(instance)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({
        "port": port, "token": token, "pid": os.getpid(), "protocol_version": PROTOCOL_VERSION,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }), encoding="utf-8")
    os.replace(tmp, p)
    return p


def remove_if_ours(instance: str) -> None:
    p = path_for(instance)
    try:
        if json.loads(p.read_text(encoding="utf-8")).get("pid") == os.getpid():
            p.unlink()
    except (FileNotFoundError, json.JSONDecodeError):
        pass

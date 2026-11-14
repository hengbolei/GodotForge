"""Network monitoring for acceptance runs (M4 A-10): every socket.connect / socket.getaddrinfo the Runtime
process makes is appended to a file, through a Python audit hook - short-lived attempts included, and
whichever library makes them. Enabled only by the environment variable GODOTFORGE_NET_AUDIT=<file>
(scripts/m4_a10.ps1); never in normal use. Loopback traffic (the editor link, a local model server) is
recorded too, marked loopback, so the report can tell the two apart."""

from __future__ import annotations

import ipaddress
import json
import sys
import threading
import time

_lock = threading.Lock()


def is_loopback(host) -> bool:
    if host in ("localhost", "", None):
        return True
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False


def _target(event: str, args) -> tuple[str, object] | None:
    if event == "socket.connect":
        addr = args[1]
        if isinstance(addr, tuple) and addr:
            return str(addr[0]), addr[1] if len(addr) > 1 else None
        return str(addr), None
    if event == "socket.getaddrinfo":
        return str(args[0]), args[1]
    return None


def install(path: str) -> None:
    def hook(event, args):
        if event not in ("socket.connect", "socket.getaddrinfo"):
            return
        target = _target(event, args)
        if target is None:
            return
        host, port = target
        line = json.dumps({"t": round(time.time(), 3), "event": event, "host": host, "port": port,
                           "loopback": is_loopback(host)})
        with _lock, open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    sys.addaudithook(hook)

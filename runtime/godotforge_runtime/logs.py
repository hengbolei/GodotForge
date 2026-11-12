"""Logging with secret redaction.

Every record is redacted before it is written anywhere: registered secrets
(the session token), the values of *_API_KEY environment variables, and
common key / bearer patterns. M1 exit criterion: no token or API key in logs."""

from __future__ import annotations

import logging
import logging.handlers
import os
import re
import sys

from .config import logs_dir

_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)(x-api-key[\"':\s]+)[A-Za-z0-9._\-]{8,}"),
]
_secrets: set[str] = set()


def register_secret(value: str | None) -> None:
    if value and len(value) >= 8:
        _secrets.add(value)


def _env_secrets() -> list[str]:
    return [v for k, v in os.environ.items() if k.upper().endswith("_API_KEY") and v and len(v) >= 8]


def redact(text: str) -> str:
    for s in list(_secrets) + _env_secrets():
        text = text.replace(s, "<redacted>")
    for p in _PATTERNS:
        text = p.sub(lambda m: (m.group(1) if m.groups() else "") + "<redacted>", text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def setup(instance: str, level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger("godotforge")
    if logger.handlers:
        return logger
    logger.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(
        logs_dir() / f"runtime-{instance}.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    stderr_handler = logging.StreamHandler(sys.stderr)
    for h in (file_handler, stderr_handler):
        h.setFormatter(fmt)
        h.addFilter(RedactingFilter())
        logger.addHandler(h)
    return logger


def get() -> logging.Logger:
    return logging.getLogger("godotforge")

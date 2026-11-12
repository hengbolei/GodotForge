"""Unit tests for the Runtime foundation (M1 A1-1): log redaction, session store, discovery, liveness."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "runtime"))

from godotforge_runtime import logs  # noqa: E402
from godotforge_runtime.config import project_key  # noqa: E402
from godotforge_runtime.procutil import is_process_alive  # noqa: E402
from godotforge_runtime.storage import Store  # noqa: E402


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_DATA_DIR", str(tmp_path))
    return tmp_path


# ---- redaction (M1 exit criterion: no token / API key in logs) --------------------
def test_redacts_registered_secret():
    logs.register_secret("tok_ABCDEFGH12345678")
    assert "tok_ABCDEFGH12345678" not in logs.redact("hello token=tok_ABCDEFGH12345678 end")


def test_redacts_api_key_env_values(monkeypatch):
    monkeypatch.setenv("SOMEPROVIDER_API_KEY", "zz-very-secret-value-123")
    assert "zz-very-secret-value-123" not in logs.redact("calling with zz-very-secret-value-123")


@pytest.mark.parametrize("text", [
    "Authorization: Bearer abcdefghijklmnop",
    "key sk-0123456789abcdefghij",
    '{"x-api-key": "abcdefgh12345678"}',
])
def test_redacts_common_patterns(text):
    out = logs.redact(text)
    assert "abcdefghijklmnop" not in out and "0123456789abcdefghij" not in out and "abcdefgh12345678" not in out
    assert "<redacted>" in out


def test_logger_output_is_redacted(tmp_path):
    logs.register_secret("SECRET_TOKEN_9876543210")
    logger = logging.getLogger("godotforge.test")
    handler = logging.FileHandler(tmp_path / "t.log", encoding="utf-8")
    handler.addFilter(logs.RedactingFilter())
    logger.addHandler(handler)
    logger.warning("token is %s", "SECRET_TOKEN_9876543210")
    handler.close()
    assert "SECRET_TOKEN_9876543210" not in (tmp_path / "t.log").read_text(encoding="utf-8")


# ---- store ------------------------------------------------------------------------
def test_store_events_are_sequenced_per_session_and_resumable(tmp_path):
    s = Store(tmp_path / "state.sqlite")
    s.create_session("a", "ask", None, "q1")
    s.create_session("b", "ask", None, "q2")
    assert [s.append_event("a", "text_delta", {"text": str(i)}) for i in range(3)] == [1, 2, 3]
    assert s.append_event("b", "text_done", {}) == 1
    assert [seq for seq, _, _ in s.events_after("a", 1)] == [2, 3]
    s.close()
    reopened = Store(tmp_path / "state.sqlite")  # survives a Runtime restart
    assert [p["text"] for _, _, p in reopened.events_after("a", 0)] == ["0", "1", "2"]
    reopened.close()


def test_store_messages_roundtrip(tmp_path):
    s = Store(tmp_path / "state.sqlite")
    s.create_session("a", "ask", "deepseek", "q")
    s.append_message("a", {"role": "user", "content": "你好"})
    s.append_message("a", {"role": "assistant", "content": "在"})
    assert [m["role"] for m in s.messages("a")] == ["user", "assistant"]
    s.close()


# ---- discovery & paths ----------------------------------------------------------------
def test_discovery_write_and_remove(data_dir):
    from godotforge_runtime.ipc import discovery
    p = discovery.write("ed-test", 12345, "token-value-1234567890")
    assert p.exists() and p.parent == data_dir / "runtime"
    discovery.remove_if_ours("ed-test")
    assert not p.exists()


@pytest.mark.parametrize("bad", ["../evil", "a/b", "", "x" * 65, "ed 1"])
def test_discovery_rejects_bad_instance_ids(data_dir, bad):
    from godotforge_runtime.ipc import discovery
    with pytest.raises(ValueError):
        discovery.path_for(bad)


def test_project_key_normalises_path_variants():
    assert project_key("D:/Games/My/") == project_key("D:\\Games\\My")


def test_process_liveness():
    assert is_process_alive(os.getpid())
    assert not is_process_alive(0)
    assert not is_process_alive(2_000_000_000)

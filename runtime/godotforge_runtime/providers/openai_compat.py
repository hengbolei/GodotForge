"""OpenAI-compatible Chat Completions adapter: DeepSeek, DashScope, local llama.cpp / Ollama.

API keys are read from environment variables (system credential store: see credentials.py)
and are never logged or written anywhere. Tool names are mapped dot <-> double underscore
because OpenAI-style function names do not allow dots."""

from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from .. import credentials
from . import profiles
from .base import Reply, ToolCall

# Keys the Chat Completions API understands; anything else (e.g. another adapter's private
# "anthropic_content") is stripped before a request leaves the machine.
_MSG_KEYS = ("role", "content", "tool_calls", "tool_call_id", "name")


def sanitize(messages: list[dict]) -> list[dict]:
    return [{k: v for k, v in m.items() if k in _MSG_KEYS} for m in messages]


def to_fn_name(tool: str) -> str:
    return tool.replace(".", "__")


def from_fn_name(fn: str) -> str:
    return fn.replace("__", ".")


@dataclass
class ProviderConfig:
    id: str
    label: str
    base_url: str          # up to but excluding /chat/completions
    model: str
    key_env: str | None    # None = no key (local server)
    kind: str = "cloud"    # cloud | local

    @property
    def name(self) -> str:  # backwards compatibility with M0 reports
        return self.id


DEEPSEEK = ProviderConfig(
    id="deepseek", label="DeepSeek",
    base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
    model=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
    key_env="DEEPSEEK_API_KEY",
)

LOCAL_LLAMA = ProviderConfig(
    id="local", label="本地模型（llama.cpp / OpenAI 兼容）",
    base_url=os.environ.get("GODOTFORGE_LOCAL_BASE_URL", "http://127.0.0.1:8080/v1"),
    model=os.environ.get("GODOTFORGE_LOCAL_MODEL", "local"),
    key_env=None, kind="local",
)


class OpenAICompatProvider:
    def __init__(self, cfg: ProviderConfig, *, transport=None):
        self.cfg = cfg
        self.id, self.label, self.model, self.kind = cfg.id, cfg.label, cfg.model, cfg.kind
        self.egress = cfg.kind == "cloud"
        self._transport = transport   # tests inject httpx.MockTransport

    def profile(self) -> profiles.ModelProfile:
        return profiles.load(self.id, self.model)

    def credential_source(self) -> str | None:
        return credentials.source(self.cfg.key_env) if self.cfg.key_env else None

    def available(self) -> tuple[bool, str]:
        if self.cfg.key_env:
            return (True, "") if credentials.has(self.cfg.key_env) else (False, f"未设置 {self.cfg.key_env}（环境变量或系统凭据库）")
        u = urlparse(self.cfg.base_url)
        try:
            with socket.create_connection((u.hostname, u.port or 80), timeout=0.3):
                return True, ""
        except OSError:
            return False, f"无法连接 {u.hostname}:{u.port}"

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.cfg.key_env:
            key = credentials.get(self.cfg.key_env)
            if not key:
                raise RuntimeError(f"未设置 {self.cfg.key_env}")
            h["Authorization"] = f"Bearer {key}"
        return h

    async def generate(self, messages: list[dict], tools: list[dict] | None = None, *, timeout: float = 120.0) -> Reply:
        body: dict = {"model": self.cfg.model, "messages": sanitize(messages), "temperature": 0,
                      "max_tokens": self.profile().max_output}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
            r = await client.post(f"{self.cfg.base_url}/chat/completions", headers=self._headers(), json=body)
            r.raise_for_status()
            data = r.json()
        msg = data["choices"][0]["message"]
        calls = []
        for tc in msg.get("tool_calls") or []:
            raw = tc["function"].get("arguments") or "{}"
            try:
                args, err = json.loads(raw), None
            except json.JSONDecodeError as e:
                args, err = {}, str(e)
            calls.append(ToolCall(tc["id"], from_fn_name(tc["function"]["name"]), args, raw, err))
        raw_msg = {k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")}
        return Reply(msg.get("content") or "", calls, raw_msg, data.get("usage", {}),
                     data["choices"][0].get("finish_reason") or "")

    async def stream_text(self, messages: list[dict], *, max_chunks: int | None = None, timeout: float = 120.0):
        """Yield text deltas. Stops early after max_chunks (used to test cancellation)."""
        body = {"model": self.cfg.model, "messages": sanitize(messages), "temperature": 0, "stream": True}
        n = 0
        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
            async with client.stream("POST", f"{self.cfg.base_url}/chat/completions",
                                     headers=self._headers(), json=body) as r:
                r.raise_for_status()
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        return
                    delta = json.loads(payload)["choices"][0].get("delta", {}).get("content")
                    if delta:
                        n += 1
                        yield delta
                        if max_chunks is not None and n >= max_chunks:
                            return  # leaving the context manager closes the connection

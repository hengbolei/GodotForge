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


def _part(p: dict) -> dict:
    if p.get("type") == "image":     # M6 screenshots: an image part becomes a data URL
        return {"type": "image_url", "image_url": {"url": f"data:{p['mime']};base64,{p['data']}"}}
    return {"type": "text", "text": str(p.get("text", ""))}


def sanitize(messages: list[dict]) -> list[dict]:
    out = []
    for m in messages:
        m = {k: v for k, v in m.items() if k in _MSG_KEYS}
        if isinstance(m.get("content"), list):
            m["content"] = [_part(p) for p in m["content"]]
        out.append(m)
    return out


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


def local_config() -> ProviderConfig:
    """The local server as configured now: environment, else what the developer saved in the first-run wizard."""
    from ..user_settings import local_endpoint
    base, model = local_endpoint()
    return ProviderConfig(id="local", label=LOCAL_LLAMA.label, base_url=base, model=model, key_env=None, kind="local")


def _reply(text: str, tool_calls: list[dict], usage: dict, finish: str) -> Reply:
    calls = []
    for tc in tool_calls:
        raw = tc["function"].get("arguments") or "{}"
        try:
            args, err = json.loads(raw), None
        except json.JSONDecodeError as e:
            args, err = {}, str(e)
        calls.append(ToolCall(tc["id"], from_fn_name(tc["function"]["name"]), args, raw, err))
    raw_msg: dict = {"role": "assistant", "content": text}
    if tool_calls:
        raw_msg["tool_calls"] = tool_calls
    usage = dict(usage or {})
    # prompt-cache hits: DeepSeek reports prompt_cache_hit_tokens, OpenAI prompt_tokens_details.cached_tokens
    cached = usage.get("prompt_cache_hit_tokens", (usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
    if cached is not None and "cache_read_tokens" not in usage:
        usage["cache_read_tokens"] = int(cached or 0)
    return Reply(text, calls, raw_msg, usage, finish)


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

    async def generate(self, messages: list[dict], tools: list[dict] | None = None, *, timeout: float = 120.0,
                       on_text=None) -> Reply:
        body: dict = {"model": self.cfg.model, "messages": sanitize(messages), "temperature": 0,
                      "max_tokens": self.profile().max_output}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if on_text is not None:
            return await self._generate_streaming(body, on_text, timeout)
        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
            r = await client.post(f"{self.cfg.base_url}/chat/completions", headers=self._headers(), json=body)
            r.raise_for_status()
            data = r.json()
        msg = data["choices"][0]["message"]
        return _reply(msg.get("content") or "", msg.get("tool_calls") or [], data.get("usage", {}),
                      data["choices"][0].get("finish_reason") or "")

    async def _generate_streaming(self, body: dict, on_text, timeout: float) -> Reply:
        """SSE Chat Completions: text deltas go to on_text; tool-call fragments are joined by index."""
        body = {**body, "stream": True, "stream_options": {"include_usage": True}}
        text: list[str] = []
        calls: dict[int, dict] = {}
        usage: dict = {}
        finish = ""
        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
            async with client.stream("POST", f"{self.cfg.base_url}/chat/completions",
                                     headers=self._headers(), json=body) as r:
                if r.status_code >= 400:
                    await r.aread()
                    r.raise_for_status()
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    chunk = json.loads(payload)
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            text.append(delta["content"])
                            await on_text(delta["content"])
                        for tc in delta.get("tool_calls") or []:
                            slot = calls.setdefault(int(tc.get("index", 0)), {"id": "", "name": "", "arguments": ""})
                            slot["id"] = tc.get("id") or slot["id"]
                            fn = tc.get("function") or {}
                            slot["name"] += fn.get("name") or ""
                            slot["arguments"] += fn.get("arguments") or ""
                        finish = choice.get("finish_reason") or finish
        tool_calls = [{"id": c["id"] or f"call_{i}", "type": "function",
                       "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                      for i, c in sorted(calls.items())]
        return _reply("".join(text), tool_calls, usage, finish)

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

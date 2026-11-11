"""M0 Provider: OpenAI-compatible Chat Completions (DeepSeek and others).

The API key is read from an environment variable and is never logged or
written anywhere. Tool names are mapped dot <-> underscore because
OpenAI-style function names do not allow dots."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

import httpx


def to_fn_name(tool: str) -> str:
    return tool.replace(".", "__")


def from_fn_name(fn: str) -> str:
    return fn.replace("__", ".")


@dataclass
class ProviderConfig:
    name: str
    base_url: str
    model: str
    key_env: str


DEEPSEEK = ProviderConfig(
    name="deepseek",
    base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
    model=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
    key_env="DEEPSEEK_API_KEY",
)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    raw_arguments: str = ""
    parse_error: str | None = None


@dataclass
class Reply:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_message: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)


class OpenAICompatProvider:
    def __init__(self, cfg: ProviderConfig):
        self.cfg = cfg

    def available(self) -> bool:
        return bool(os.environ.get(self.cfg.key_env))

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {os.environ[self.cfg.key_env]}", "Content-Type": "application/json"}

    async def generate(self, messages: list[dict], tools: list[dict] | None = None, *, timeout: float = 120.0) -> Reply:
        body: dict = {"model": self.cfg.model, "messages": messages, "temperature": 0}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        async with httpx.AsyncClient(timeout=timeout) as client:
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
        return Reply(msg.get("content") or "", calls, msg, data.get("usage", {}))

    async def stream_text(self, messages: list[dict], *, max_chunks: int | None = None, timeout: float = 120.0):
        """Yield text deltas. Stops early after max_chunks (used to test cancellation)."""
        body = {"model": self.cfg.model, "messages": messages, "temperature": 0, "stream": True}
        n = 0
        async with httpx.AsyncClient(timeout=timeout) as client:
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

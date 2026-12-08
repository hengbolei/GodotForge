"""OpenAI-compatible Chat Completions adapter: DeepSeek, DashScope, local llama.cpp / Ollama.

API keys are read from environment variables (system credential store: see credentials.py)
and are never logged or written anywhere. Tool names are mapped dot <-> double underscore
because OpenAI-style function names do not allow dots."""

from __future__ import annotations

import asyncio
import json
import os
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from ..i18n import tr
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


# R-15 (DESIGN 14.2): rate limits, overload and connection failures are retried with backoff - only before the model
# has started answering, so nothing is sent twice and no output is paid for twice. A read timeout is not retried
# (the model may already be working, and charging, on it). What is still failing stops the task with a plain
# message; there is no switching to another provider (that is the developer's choice, never automatic).
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}
RETRIES = 2                 # attempts = RETRIES + 1, as the Anthropic SDK does by default
BACKOFF = (1.0, 3.0)        # seconds before each retry when the server names no time
MAX_RETRY_AFTER = 20.0      # a server asking for a longer wait: report instead of hanging the task
_sleep = asyncio.sleep      # tests replace it


class ProviderUnavailable(RuntimeError):
    """The model service could not be reached or kept refusing; the message is for the developer."""


def _retry_after(r: httpx.Response) -> float | None:
    ms = r.headers.get("retry-after-ms")
    if ms:
        try:
            return float(ms) / 1000.0
        except ValueError:
            pass
    s = r.headers.get("retry-after")
    if s:
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _status_message(label: str, status: int, tries: int) -> str:
    what = {429: tr("限流（请求太频繁或额度用完）"), 529: tr("过载"), 503: tr("暂时不可用"), 502: tr("网关错误"), 504: tr("网关超时"),
            500: tr("服务器内部错误"), 408: tr("请求超时"), 409: tr("请求冲突"), 401: tr("拒绝了 API Key（无效或已过期）"),
            403: tr("拒绝访问（权限或地区限制）"), 402: tr("余额不足")}.get(status, tr("返回错误"))
    again = tr("，重试 {0} 次后仍然失败", tries - 1) if tries > 1 else ""
    hint = tr("；请稍后再试，或在 ⚙ 中换一个模型服务") if status in RETRY_STATUS else ""
    return tr("模型服务 {0} {1}（HTTP {2}）{3}{4}", label, what, status, again, hint)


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
        self.id, self.model, self.kind = cfg.id, cfg.model, cfg.kind
        self.egress = cfg.kind == "cloud"
        self._transport = transport   # tests inject httpx.MockTransport

    @property
    def label(self) -> str:   # in the developer's language when it is shown (M10)
        return tr(self.cfg.label)

    def profile(self) -> profiles.ModelProfile:
        return profiles.load(self.id, self.model)

    def credential_source(self) -> str | None:
        return credentials.source(self.cfg.key_env) if self.cfg.key_env else None

    def available(self) -> tuple[bool, str]:
        if self.cfg.key_env:
            return (True, "") if credentials.has(self.cfg.key_env) else (False, tr("未设置 {0}（环境变量或系统凭据库）", self.cfg.key_env))
        u = urlparse(self.cfg.base_url)
        try:
            with socket.create_connection((u.hostname, u.port or 80), timeout=0.3):
                return True, ""
        except OSError:
            return False, tr("无法连接 {0}:{1}", u.hostname, u.port)

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.cfg.key_env:
            key = credentials.get(self.cfg.key_env)
            if not key:
                raise RuntimeError(tr("未设置 {0}", self.cfg.key_env))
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
            async def send():
                return await client.post(f"{self.cfg.base_url}/chat/completions", headers=self._headers(), json=body)
            r = await self._with_retries(send, timeout)
            data = r.json()
        msg = data["choices"][0]["message"]
        return _reply(msg.get("content") or "", msg.get("tool_calls") or [], data.get("usage", {}),
                      data["choices"][0].get("finish_reason") or "")

    async def _with_retries(self, send, timeout: float, close=None) -> httpx.Response:
        """send() until it answers below 400; retryable failures (RETRY_STATUS, no connection) are tried again
        after a backoff, the others and the last one become ProviderUnavailable. close(response) releases a
        streamed response that is not used."""
        tries = 0
        while True:
            tries += 1
            try:
                r = await send()
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.RemoteProtocolError) as e:
                if tries > RETRIES:
                    raise ProviderUnavailable(tr("无法连接模型服务 {0}（{1}），重试 {2} 次后仍然失败；请检查网络，或本地模型服务是否在运行", self.label, type(e).__name__, tries - 1)) from None
                await _sleep(BACKOFF[min(tries - 1, len(BACKOFF) - 1)])
                continue
            except httpx.TimeoutException:
                raise ProviderUnavailable(tr("模型服务 {0} 在 {1:.0f} 秒内没有回应；请稍后再试，或把任务拆小", self.label, timeout)) from None
            if r.status_code < 400:
                return r
            wait = _retry_after(r)
            if close is not None:
                await close(r)
            if r.status_code in RETRY_STATUS and tries <= RETRIES and (wait is None or wait <= MAX_RETRY_AFTER):
                await _sleep(wait if wait is not None else BACKOFF[min(tries - 1, len(BACKOFF) - 1)])
                continue
            raise ProviderUnavailable(_status_message(self.label, r.status_code, tries))

    async def _generate_streaming(self, body: dict, on_text, timeout: float) -> Reply:
        """SSE Chat Completions: text deltas go to on_text; tool-call fragments are joined by index. Retries
        (R-15) happen only before the first byte of the answer: a failure mid-stream is reported, not repeated."""
        body = {**body, "stream": True, "stream_options": {"include_usage": True}}
        text: list[str] = []
        calls: dict[int, dict] = {}
        usage: dict = {}
        finish = ""
        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
            async def send():
                req = client.build_request("POST", f"{self.cfg.base_url}/chat/completions", headers=self._headers(), json=body)
                return await client.send(req, stream=True)

            async def close(resp):
                await resp.aread()
                await resp.aclose()

            r = await self._with_retries(send, timeout, close)
            try:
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
            except httpx.TimeoutException:
                raise ProviderUnavailable(tr("模型服务 {0} 的回答在中途停了 {1:.0f} 秒；已显示的部分保留，请再试一次", self.label, timeout)) from None
            except httpx.TransportError as e:
                raise ProviderUnavailable(tr("与模型服务 {0} 的连接在回答中途断开（{1}）；已显示的部分保留，请再试一次", self.label, type(e).__name__)) from None
            finally:
                await r.aclose()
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

"""Anthropic Messages API adapter (official `anthropic` SDK).

The agent loop speaks the OpenAI chat format; this adapter translates both ways:
  system messages      -> top-level `system`
  assistant tool_calls -> `tool_use` blocks
  role "tool" messages -> `tool_result` blocks, consecutive results merged into one user turn
  tools                -> {name, description, input_schema}
Tool names keep the double-underscore wire form (Anthropic names also forbid dots).

The assistant message returned to the loop carries the response's content blocks verbatim under
"anthropic_content". When the history is sent back, those blocks are used as-is: thinking blocks
must be passed back unchanged, and the API drops (unbilled) blocks a model cannot read. Other
adapters strip the key (openai_compat.sanitize), so a session can switch providers mid-way.

M1 status: offline-tested only (no key yet). Requests use adaptive thinking (the model default),
`output_config.effort` from the profile, automatic prompt caching, and the server-side refusal
fallback ("fallbacks": "default") on models that support it - disable with the profile option
{"refusal_fallback": false}. The SDK retries 408/409/429/5xx and connection errors."""

from __future__ import annotations

import json
import os

from .. import credentials
from . import profiles
from .base import Reply, ToolCall
from .openai_compat import ProviderConfig, from_fn_name

ANTHROPIC = ProviderConfig(
    id="anthropic", label="Anthropic Claude",
    base_url=os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
    model=os.environ.get("ANTHROPIC_MODEL", "claude-opus-5-5"),
    key_env="ANTHROPIC_API_KEY",
)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept the scalar `fallbacks: "default"` form.
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
NON_STREAMING_MAX_TOKENS = 16000   # keeps a non-streaming request well inside HTTP timeouts
STREAMING_MAX_TOKENS = 64000


# ---- format translation (pure functions, unit-tested) ----------------------------------
def to_anthropic_tools(tools: list[dict] | None) -> list[dict]:
    out = []
    for t in tools or []:
        fn = t["function"]
        out.append({"name": fn["name"], "description": fn.get("description", ""),
                    "input_schema": fn.get("parameters") or {"type": "object", "properties": {}}})
    return out


def _tool_result_block(msg: dict) -> dict:
    content = msg.get("content") or ""
    is_error = False
    try:
        parsed = json.loads(content)
        is_error = isinstance(parsed, dict) and "error" in parsed
    except (TypeError, ValueError):
        pass
    block = {"type": "tool_result", "tool_use_id": msg["tool_call_id"], "content": content}
    if is_error:
        block["is_error"] = True
    return block


def _assistant_blocks(msg: dict) -> list[dict]:
    if isinstance(msg.get("anthropic_content"), list):
        return msg["anthropic_content"]
    blocks: list[dict] = []
    if msg.get("content"):
        blocks.append({"type": "text", "text": msg["content"]})
    for tc in msg.get("tool_calls") or []:
        raw = tc["function"].get("arguments") or "{}"
        try:
            args = json.loads(raw)
        except ValueError:
            args = {}
        blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["function"]["name"],
                       "input": args if isinstance(args, dict) else {}})
    return blocks


def to_anthropic_messages(messages: list[dict]) -> tuple[str, list[dict]]:
    """OpenAI-format conversation -> (system, Anthropic messages)."""
    system_parts: list[str] = []
    out: list[dict] = []

    def append_user_blocks(blocks: list[dict]) -> None:
        if out and out[-1]["role"] == "user":
            prev = out[-1]["content"]
            if isinstance(prev, str):
                prev = [{"type": "text", "text": prev}]
            out[-1]["content"] = prev + blocks
        else:
            out.append({"role": "user", "content": blocks})

    for m in messages:
        role = m.get("role")
        if role == "system":
            if not out:
                system_parts.append(m.get("content") or "")
            else:   # a late system note: keep it, as user-visible text (no operator authority implied)
                append_user_blocks([{"type": "text", "text": f"[系统提示] {m.get('content') or ''}"}])
        elif role == "user":
            content = m.get("content") or ""
            if isinstance(content, list):     # M6 screenshots: image parts become base64 image blocks
                content = [{"type": "image", "source": {"type": "base64", "media_type": p["mime"], "data": p["data"]}}
                           if p.get("type") == "image" else {"type": "text", "text": str(p.get("text", ""))} for p in content]
            if out and out[-1]["role"] == "user":
                append_user_blocks([{"type": "text", "text": content}] if isinstance(content, str) else content)
            else:
                out.append({"role": "user", "content": content})
        elif role == "assistant":
            blocks = _assistant_blocks(m)
            if blocks:
                out.append({"role": "assistant", "content": blocks})
        elif role == "tool":
            append_user_blocks([_tool_result_block(m)])
    return "\n\n".join(p for p in system_parts if p), out


def from_anthropic_response(data: dict) -> Reply:
    """Anthropic response (as a dict) -> Reply in the loop's OpenAI-shaped vocabulary."""
    content = data.get("content") or []
    texts = [b.get("text", "") for b in content if b.get("type") == "text"]
    calls: list[ToolCall] = []
    openai_calls: list[dict] = []
    for b in content:
        if b.get("type") != "tool_use":
            continue
        args = b.get("input") if isinstance(b.get("input"), dict) else {}
        raw = json.dumps(args, ensure_ascii=False)
        calls.append(ToolCall(b["id"], from_fn_name(b["name"]), args, raw))
        openai_calls.append({"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": raw}})
    text = "".join(texts)
    stop = data.get("stop_reason") or ""
    if stop == "refusal":
        details = data.get("stop_details") or {}
        category = details.get("category") or "未说明"
        text = text or f"（模型拒绝了这个请求，类别：{category}）"
    elif stop == "max_tokens" and not calls:
        text = text + "\n（输出达到长度上限，已截断）"
    raw_msg: dict = {"role": "assistant", "content": text, "anthropic_content": content}
    if openai_calls:
        raw_msg["tool_calls"] = openai_calls
    u = data.get("usage") or {}
    cache_read = int(u.get("cache_read_input_tokens") or 0)
    cache_write = int(u.get("cache_creation_input_tokens") or 0)
    usage = {"prompt_tokens": int(u.get("input_tokens") or 0) + cache_read + cache_write,
             "completion_tokens": int(u.get("output_tokens") or 0),
             "cache_read_tokens": cache_read, "cache_write_tokens": cache_write}
    return Reply(text, calls, raw_msg, usage, stop)


# ---- provider -----------------------------------------------------------------------
class AnthropicProvider:
    kind = "cloud"
    egress = True

    def __init__(self, cfg: ProviderConfig = ANTHROPIC, *, http_client=None, max_retries: int = 2):
        self.cfg = cfg
        self.id, self.label, self.model = cfg.id, cfg.label, cfg.model
        self._http_client = http_client     # tests inject an anthropic.DefaultAsyncHttpxClient(transport=MockTransport)
        self._max_retries = max_retries

    def profile(self) -> profiles.ModelProfile:
        return profiles.load(self.id, self.model)

    def credential_source(self) -> str | None:
        return credentials.source(self.cfg.key_env)

    def available(self) -> tuple[bool, str]:
        return (True, "") if credentials.has(self.cfg.key_env) else (False, f"未设置 {self.cfg.key_env}（环境变量或系统凭据库）")

    def build_request(self, messages: list[dict], tools: list[dict] | None, *, streaming: bool = False) -> tuple[dict, bool]:
        """Request kwargs for messages.create / messages.stream, and whether the beta endpoint is needed."""
        prof = self.profile()
        system, msgs = to_anthropic_messages(messages)
        cap = STREAMING_MAX_TOKENS if streaming else NON_STREAMING_MAX_TOKENS
        req: dict = {"model": self.model, "max_tokens": min(prof.max_output, cap), "messages": msgs}
        if system:
            req["system"] = system
        if tools:
            req["tools"] = to_anthropic_tools(tools)
            if streaming:
                # Tool inputs stream as generated; the loop validates every input against its
                # schema and never runs tool calls from a turn cut off by max_tokens.
                for t in req["tools"]:
                    t["eager_input_streaming"] = True
            req["tool_choice"] = {"type": "auto"}
        if prof.prompt_caching:
            req["cache_control"] = {"type": "ephemeral"}
        effort = prof.options.get("effort")
        if effort:
            req["output_config"] = {"effort": effort}
        beta = bool(prof.options.get("refusal_fallback", True)) and self.model in FALLBACK_MODELS
        if beta:
            req["betas"] = [FALLBACK_BETA]
            req["fallbacks"] = "default"
        return req, beta

    async def generate(self, messages: list[dict], tools: list[dict] | None = None, *, timeout: float = 120.0,
                       on_text=None) -> Reply:
        import anthropic  # imported lazily: the Runtime must start even if the SDK is missing

        key = credentials.get(self.cfg.key_env)
        if not key:
            raise RuntimeError(f"未设置 {self.cfg.key_env}")
        req, beta = self.build_request(messages, tools, streaming=on_text is not None)
        client = anthropic.AsyncAnthropic(api_key=key, base_url=self.cfg.base_url, timeout=timeout,
                                          max_retries=self._max_retries, http_client=self._http_client)
        try:
            api = client.beta.messages if beta else client.messages
            if on_text is None:
                resp = await api.create(**req)
            else:
                async with api.stream(**req) as stream:
                    async for delta in stream.text_stream:
                        await on_text(delta)
                    resp = await stream.get_final_message()
        finally:
            if self._http_client is None:   # an injected client belongs to the caller
                await client.close()
        return from_anthropic_response(resp.to_dict())

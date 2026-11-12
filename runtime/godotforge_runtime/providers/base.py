"""Provider interface shared by all model adapters (AGENT.md section 6)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ToolCall:
    id: str
    name: str            # GodotForge tool name, e.g. "node.add" (already mapped back from the wire name)
    arguments: dict
    raw_arguments: str = ""
    parse_error: str | None = None


@dataclass
class Reply:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_message: dict = field(default_factory=dict)   # assistant message to append to the conversation
    usage: dict = field(default_factory=dict)          # prompt_tokens / completion_tokens when known


class Provider(Protocol):
    id: str
    label: str
    model: str
    kind: str        # "cloud" | "local" | "test"
    egress: bool     # True if requests leave this machine

    def available(self) -> tuple[bool, str]:
        """(ok, reason). Must not reveal credentials."""

    async def generate(self, messages: list[dict], tools: list[dict] | None = None, *,
                       timeout: float = 120.0) -> Reply:
        """One model turn. Messages and tools use the OpenAI chat format; adapters translate."""

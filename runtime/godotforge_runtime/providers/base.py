"""Provider interface shared by all model adapters (AGENT.md section 6)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Awaitable, Callable, Protocol

if TYPE_CHECKING:
    from .profiles import ModelProfile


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
    stop_reason: str = ""                              # "", "end_turn", "tool_use", "max_tokens", "refusal", ...


TextSink = Callable[[str], Awaitable[None]]


class Provider(Protocol):
    id: str
    label: str
    model: str
    kind: str        # "cloud" | "local" | "test"
    egress: bool     # True if requests leave this machine

    def available(self) -> tuple[bool, str]:
        """(ok, reason). Must not reveal credentials."""

    def profile(self) -> "ModelProfile":
        """Capability profile (declared -> measured -> developer override)."""

    async def generate(self, messages: list[dict], tools: list[dict] | None = None, *,
                       timeout: float = 120.0, on_text: "TextSink | None" = None) -> Reply:
        """One model turn. Messages and tools use the OpenAI chat format; adapters translate.

        on_text: when given, the adapter streams and awaits on_text(delta) for each text fragment as it
        arrives; the returned Reply still carries the complete text. Cancelling the calling task must
        close the connection.

        Adapters may add one private key to the assistant message they return (e.g. "anthropic_content",
        the provider's verbatim blocks) and must strip keys they do not understand before sending."""

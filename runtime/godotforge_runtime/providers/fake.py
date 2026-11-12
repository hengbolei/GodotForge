"""Fake Provider (ROADMAP P1-2): replays a script of model turns, for deterministic tests.

Script format (list of turns, consumed in order; "chunk" / "chunk_delay" control streaming):
    [{"tool_calls": [{"name": "scene.inspect", "arguments": {}}]},
     {"text": "场景里只有 Player。", "delay": 0.0}]
Every request is recorded in .calls so tests can assert what the model was shown."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from .base import Reply, ToolCall


class FakeProvider:
    id = "fake"
    label = "Fake（测试用）"
    model = "scripted"
    kind = "test"
    egress = False

    def __init__(self, script: list[dict] | None = None):
        self.script = list(script or [])
        self.calls: list[dict] = []

    @classmethod
    def from_env(cls) -> "FakeProvider | None":
        path = os.environ.get("GODOTFORGE_FAKE_SCRIPT")
        if not path:
            return None
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def available(self) -> tuple[bool, str]:
        return True, ""

    def profile(self):
        from . import profiles
        return profiles.load(self.id, self.model)

    def credential_source(self):
        return None

    async def generate(self, messages, tools=None, *, timeout: float = 120.0, on_text=None) -> Reply:
        self.calls.append({"messages": json.loads(json.dumps(messages)), "tools": [t["function"]["name"] for t in tools or []]})
        turn = self.script.pop(0) if self.script else {"text": ""}
        if turn.get("delay"):
            await asyncio.sleep(float(turn["delay"]))
        if turn.get("raise"):
            raise RuntimeError(turn["raise"])
        text = turn.get("text", "")
        if on_text is not None and text:
            # Stream in small pieces; "chunk_delay" lets tests cancel mid-stream.
            size = int(turn.get("chunk", 4))
            for i in range(0, len(text), size):
                await on_text(text[i:i + size])
                if turn.get("chunk_delay"):
                    await asyncio.sleep(float(turn["chunk_delay"]))
        calls = [ToolCall(f"call_{len(self.calls)}_{i}", c["name"], c.get("arguments", {}), json.dumps(c.get("arguments", {})))
                 for i, c in enumerate(turn.get("tool_calls", []))]
        raw = {"role": "assistant", "content": turn.get("text", "")}
        if calls:
            raw["tool_calls"] = [{"id": c.id, "type": "function",
                                  "function": {"name": c.name.replace(".", "__"), "arguments": c.raw_arguments}} for c in calls]
        return Reply(turn.get("text", ""), calls, raw, {"prompt_tokens": 0, "completion_tokens": 0}, turn.get("stop_reason", ""))

"""Repeated identical reads (M8, seen with Qwen3.5-4B in live S-03 on the local model: script.read and
scene.inspect of the same two files, alternately, until the 30-call limit - no question, no plan, 129 s).

A read-only call (registry risk_class read_project) with the same arguments as an earlier one, whose result is the
same and still in full in the conversation (not stubbed by context compaction), is not shown to the model again: it
gets a short "unchanged, see above" with what to do next in this mode. Any call repeated with the same arguments
that gets the same error again (Qwen3.5-4B, execute eval E02: the same plan.propose without a test title, about 20
times) keeps its error and is told not to retry it unchanged. After STOP_AFTER such repeats the task stops
with a reason the developer can act on, instead of spending the rest of the call budget. A changed result (the
developer edited the file, the game moved on) is always passed through."""

from __future__ import annotations

import json
import os

from .. import schemas

STOP_AFTER = 6

NEXT = {
    "ask": "根据已经读到的内容直接回答；信息不够就说明还缺什么。",
    "suggest": "根据已经读到的内容提出修改，或者说明为什么不需要修改。",
    "execute": "根据已经读到的内容继续：有不确定的设计点用 ask_developer 问开发者，否则用 plan.propose 提出计划；"
               "已有确认的计划时执行下一步。",
}


def read_tools() -> set[str]:
    return {n for n, s in schemas.registry()["tools"].items() if s.get("risk_class") == "read_project"}


class RepeatGuard:
    def __init__(self, mode: str):
        self.mode = mode
        self.count = 0
        self._reads = read_tools()
        self._seen: dict[str, tuple[int, str]] = {}   # call key -> (message index, content as sent)
        # GODOTFORGE_REPEAT_GUARD=off: for evaluation runs that compare with and without it
        self.enabled = os.environ.get("GODOTFORGE_REPEAT_GUARD", "on") != "off"

    @staticmethod
    def _key(name: str, args) -> str:
        return name + "\0" + json.dumps(args if isinstance(args, dict) else {}, sort_keys=True, ensure_ascii=False)

    def content_for(self, name: str, args, content: str, messages: list[dict]) -> str:
        """What the model gets for this call's result (content: the JSON text of the real result). Call
        remember() with the index the returned text is stored at."""
        if not self.enabled:
            return content
        error = _error(content)
        if name not in self._reads and error is None:
            return content
        prev = self._seen.get(self._key(name, args))
        if prev is None:
            return content
        index, text = prev
        still_there = index < len(messages) and messages[index].get("content") == text
        if not (still_there and text == content):
            return content
        self.count += 1
        if error is not None:
            body = json.loads(content)
            body["note_from_runtime"] = (f"这次调用与之前的一次参数完全相同，得到了同样的错误（第 {self.count} 次重复）。"
                                         "不要原样重试：按错误说明（details）修改参数，或者换一种做法。")
            return json.dumps(body, ensure_ascii=False)
        return json.dumps({"unchanged": True, "note_from_runtime":
                           f"这次调用与之前的一次完全相同，结果也没有变化（第 {self.count} 次重复）。结果就在前面，不要再重复读取。"
                           + NEXT.get(self.mode, NEXT["ask"])}, ensure_ascii=False)

    def remember(self, name: str, args, sent: str, index: int, original: str) -> None:
        """A fresh result is remembered where it now is; a repeat keeps pointing at the original."""
        if (name in self._reads or _error(original) is not None) and sent == original:
            self._seen[self._key(name, args)] = (index, original)

    def should_stop(self) -> bool:
        return self.count >= STOP_AFTER


def _error(content: str) -> str | None:
    try:
        body = json.loads(content)
    except ValueError:
        return None
    return body.get("error") if isinstance(body, dict) else None

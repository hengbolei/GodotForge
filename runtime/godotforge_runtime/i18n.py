"""The developer's language for what the Runtime shows (M10; protocol 2.18 feature locale, session.set_locale).

Chinese text is the key (gettext style); i18n_en.py holds the English. tr("没有这个会话：{0}", sid) gives the text in
the developer's language, filled with str.format. Without arguments the text is returned as it is (no format), so
braces in it stay.

Which language: a ContextVar holds the editor link (ipc/server.py sets it once per connection, before anything else
runs for that editor); the link's `locale` is read when tr() is called, so a session that started before
session.set_locale arrived follows it from then on. Without a link (tests, the MCP bridge, the CLI) it is Chinese,
as before. Chinese output is byte-identical to the text before tr() existed.

Text only the model reads (prompts, most tool results) stays Chinese; the system prompt tells the model which
language to answer in (agent/loop.py).
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from .i18n_en import EN

LOCALES = ("zh", "en")
_source: ContextVar[Any] = ContextVar("godotforge_locale_source", default=None)


def use(source: Any) -> None:
    """For this context and the tasks started from it: a locale ("zh" / "en") or an object with a `locale`."""
    _source.set(source)


def locale() -> str:
    s = _source.get()
    value = s if isinstance(s, str) else getattr(s, "locale", None)
    return value if value in LOCALES else "zh"


def tr(text: str, *args: Any, **kw: Any) -> str:
    out = EN.get(text, text) if locale() == "en" else text
    return out.format(*args, **kw) if args or kw else out

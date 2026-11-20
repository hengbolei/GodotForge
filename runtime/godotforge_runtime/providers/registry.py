"""Which providers exist, which one a connection uses, and the provider.list payload."""

from __future__ import annotations

import os

from .anthropic import ANTHROPIC, AnthropicProvider
from .fake import FakeProvider
from .openai_compat import DEEPSEEK, OpenAICompatProvider, local_config

_override: dict[str, object] = {}
_env_fake: dict[str, FakeProvider] = {}   # GODOTFORGE_FAKE_SCRIPT path -> one instance (its script is consumed)


def install(provider) -> None:
    """Register an extra provider instance (tests install a FakeProvider this way)."""
    _override[provider.id] = provider


def reset() -> None:
    _override.clear()
    _env_fake.clear()


def all_providers() -> dict[str, object]:
    providers: dict[str, object] = {
        "deepseek": OpenAICompatProvider(DEEPSEEK),
        "anthropic": AnthropicProvider(ANTHROPIC),
        "local": OpenAICompatProvider(local_config()),   # the saved endpoint is read each time (M8)
    }
    path = os.environ.get("GODOTFORGE_FAKE_SCRIPT")
    if path:
        if path not in _env_fake:
            _env_fake[path] = FakeProvider.from_env()
        providers["fake"] = _env_fake[path]
    providers.update(_override)
    return providers


def get(provider_id: str):
    return all_providers().get(provider_id)


def default_id() -> str:
    """GODOTFORGE_DEFAULT_PROVIDER, else the first available provider, else deepseek."""
    env = os.environ.get("GODOTFORGE_DEFAULT_PROVIDER")
    providers = all_providers()
    if env and env in providers:
        return env
    for pid, p in providers.items():
        if p.available()[0]:
            return pid
    return "deepseek"


def describe(selected: str | None) -> dict:
    out = []
    for pid, p in all_providers().items():
        ok, reason = p.available()
        entry = {"id": pid, "label": p.label, "model": p.model, "kind": p.kind, "available": ok, "egress": p.egress,
                 "credential_source": p.credential_source() if hasattr(p, "credential_source") else None}
        if hasattr(p, "profile"):
            entry["capabilities"] = p.profile().summary()
        if not ok:
            entry["unavailable_reason"] = reason
        out.append(entry)
    return {"providers": out, "selected": selected}

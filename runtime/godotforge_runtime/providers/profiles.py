"""Model capability profiles (DESIGN 7.4, AGENT.md 6.3).

A profile is built in three layers, later layers winning field by field:
  1. declared  - vendor-declared defaults, in BUILTIN below;
  2. measured  - a local model's manifest (models/manifests/<model>.json, "profile") and/or the
                 capability probe's output: <data>/profiles/measured/<provider>.json;
  3. override  - set by the developer: <data>/profiles/overrides.json  {"<provider>": {field: value}}.
Unknown or wrongly-typed fields in files are ignored (and logged), never fatal.

strategy_hints are derived from the profile; the agent loop sizes its context and tool
use from them so weak models get smaller steps and fewer tools."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields

from pathlib import Path

from .. import logs
from ..config import data_dir, resource_path

TOOL_CALLING = ("native", "json_constrained", "none")
MANIFESTS = resource_path("models", "manifests")   # in a release, next to the Runtime package (M8)
_SAFE_NAME = re.compile(r"[a-z0-9][a-z0-9._\-]{0,63}")


@dataclass
class ModelProfile:
    provider: str
    model: str
    tool_calling: str = "native"
    parallel_tool_calls: bool = True
    context_limit: int = 32768
    max_output: int = 4096
    streaming: bool = True
    cancellation: bool = True
    vision: bool = False
    prompt_caching: bool = False
    concurrency: int = 1
    price: dict | None = None          # {"input_per_mtok": float, "output_per_mtok": float, "currency": "USD"}
    measured_at: str | None = None
    source: str = "declared"           # declared | measured | override (the highest layer that contributed)
    options: dict = field(default_factory=dict)   # adapter-specific knobs, e.g. {"effort": "medium"}

    def strategy_hints(self) -> dict:
        native = self.tool_calling == "native"
        # A quarter of the context left DeepSeek (64K) 16K: with ~10K of tools and instructions, about 6K for what the
        # task reads, so a multi-file task compacted its reads away and read them again until the turn limit (M10:
        # 2 of 4 live S-03 runs). From 64K on, half the context (still at most 32K) - below that a quarter, as before.
        share = 2 if self.context_limit >= 64_000 else 4
        budget = max(2000, min(self.context_limit // share, 32000))
        if not native:
            tools, granularity = 1, "fine"
        elif self.context_limit >= 128_000:
            tools, granularity = 8, "coarse"
        elif self.context_limit >= 32_000:
            tools, granularity = 6 if self.parallel_tool_calls else 4, "normal"
        else:
            tools, granularity = 4, "fine"
        return {"context_budget": budget, "max_tools_per_step": tools, "plan_granularity": granularity}

    def to_dict(self) -> dict:
        d = asdict(self)
        d["strategy_hints"] = self.strategy_hints()
        return d

    def summary(self) -> dict:
        """What provider.list exposes to the editor."""
        return {"tool_calling": self.tool_calling, "context_limit": self.context_limit, "max_output": self.max_output,
                "streaming": self.streaming, "vision": self.vision, "prompt_caching": self.prompt_caching,
                "source": self.source}


BUILTIN: dict[str, dict] = {
    # Values a vendor documents. Not measured yet - the probe (P0-1 / P1-3) replaces them.
    # price: DeepSeek's published per-million-token prices (cache hit / miss, output) at "as_of"; a developer can
    # correct them in <data>/profiles/overrides.json - the budget (M4) is only as right as these numbers
    "deepseek": {"tool_calling": "native", "parallel_tool_calls": True, "context_limit": 65536, "max_output": 8192,
                 "prompt_caching": True,
                 "price": {"input_per_mtok": 0.28, "cached_input_per_mtok": 0.028, "output_per_mtok": 0.42,
                           "currency": "USD", "as_of": "2025-12"}},
    "anthropic": {"tool_calling": "native", "parallel_tool_calls": True, "context_limit": 1_000_000,
                  "max_output": 128_000, "vision": True, "prompt_caching": True, "concurrency": 4,
                  "price": {"input_per_mtok": 4.0, "output_per_mtok": 20.0, "currency": "USD"},
                  "options": {"effort": "medium", "refusal_fallback": True}},
    "local": {"tool_calling": "native", "parallel_tool_calls": False, "context_limit": 32768, "max_output": 4096,
              "concurrency": 1},
    "fake": {"tool_calling": "native", "context_limit": 32768, "max_output": 4096},
}

_TYPES = {f.name: f.type for f in fields(ModelProfile)}


def _valid(key: str, value) -> bool:
    if key in ("provider", "model", "source"):
        return False  # identity fields are not overridable from files
    if key == "measured_at":
        return value is None or isinstance(value, str)
    if key == "tool_calling":
        return value in TOOL_CALLING
    if key in ("parallel_tool_calls", "streaming", "cancellation", "vision", "prompt_caching"):
        return isinstance(value, bool)
    if key in ("context_limit", "max_output", "concurrency"):
        return isinstance(value, int) and not isinstance(value, bool) and value > 0
    if key == "price":
        return value is None or (isinstance(value, dict) and all(isinstance(v, (int, float, str)) for v in value.values()))
    if key == "options":
        return isinstance(value, dict)
    return False


def _apply(profile: ModelProfile, layer: dict, origin: str, what: str) -> None:
    applied = False
    for key, value in layer.items():
        if key not in _TYPES or not _valid(key, value):
            logs.get().warning("profile %s: ignoring field %r from %s", profile.provider, key, what)
            continue
        if key == "options":
            profile.options = {**profile.options, **value}
        else:
            setattr(profile, key, value)
        applied = True
    if applied:
        profile.source = origin


def _read_json(path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logs.get().warning("profile file %s unreadable: %s", path.name, e)
        return {}


def profiles_dir():
    d = data_dir() / "profiles"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load(provider_id: str, model: str) -> ModelProfile:
    profile = ModelProfile(provider=provider_id, model=model)
    _apply(profile, BUILTIN.get(provider_id, {}), "declared", "builtin")
    profile.source = "declared"
    # measured: a local model manifest in the repository (models/manifests/<model>.json, P0-1) ...
    manifest = _read_json(MANIFESTS / f"{model}.json") if _SAFE_NAME.fullmatch(model) else {}
    if isinstance(manifest.get("profile"), dict):
        _apply(profile, manifest["profile"], "measured", f"manifest {model}")
    # ... or the capability probe's output on this machine
    measured = _read_json(profiles_dir() / "measured" / f"{provider_id}.json")
    if measured and measured.get("model", model) == model:
        _apply(profile, {k: v for k, v in measured.items() if k != "model"}, "measured", "measured profile")
    override = _read_json(profiles_dir() / "overrides.json").get(provider_id)
    if isinstance(override, dict):
        _apply(profile, override, "override", "overrides.json")
    return profile

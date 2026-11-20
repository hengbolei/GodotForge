"""Protocol schemas (schemas/v2): validators and the model-visible tool manifest.

schemas/v2/registry.json is the single source of truth. Nothing about tools
is hard-coded in the Runtime any more."""

from __future__ import annotations

import copy
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urldefrag, urljoin

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

BASE_URI = "https://godotforge.invalid/schemas/v2/"


def schemas_dir() -> Path:
    env = os.environ.get("GODOTFORGE_SCHEMAS")
    from .config import resource_path
    return Path(env) if env else resource_path("schemas", "v2")


@lru_cache(maxsize=1)
def _load() -> tuple[dict, dict[str, dict], Registry]:
    root = schemas_dir()
    docs: dict[str, dict] = {}
    for p in sorted(root.rglob("*.json")):
        if p.name == "registry.json":
            continue
        doc = json.loads(p.read_text(encoding="utf-8"))
        docs[doc["$id"]] = doc
    registry = Registry().with_resources(
        (uri, Resource.from_contents(doc, default_specification=DRAFT202012)) for uri, doc in docs.items())
    reg = json.loads((root / "registry.json").read_text(encoding="utf-8"))
    return reg, docs, registry


def registry() -> dict:
    return _load()[0]


@lru_cache(maxsize=None)
def validator(rel_path: str) -> Draft202012Validator:
    """rel_path: a schema file (methods/x.params.json), or one definition in it (common.json#/$defs/TestPlan)."""
    _, docs, reg = _load()
    if "#" in rel_path:
        return Draft202012Validator({"$ref": BASE_URI + rel_path}, registry=reg)
    return Draft202012Validator(docs[BASE_URI + rel_path], registry=reg)


def errors(rel_path: str, instance) -> list[str]:
    """Human-readable validation errors (empty list = valid)."""
    out = []
    for e in sorted(validator(rel_path).iter_errors(instance), key=lambda e: list(e.path)):
        for where, message in _explain(e):
            out.append(f"{where}: {message}")
    return list(dict.fromkeys(out))


def _where(e) -> str:
    return "/".join(str(p) for p in e.absolute_path) or "(root)"


def _discriminator_miss(c) -> bool:
    """A branch rejected only because its tag field (a const / enum such as "do": "press") does not match."""
    return c.validator in ("const", "enum") and len(c.relative_path) == 1


def _explain(e) -> list[tuple[str, str]]:
    """A oneOf / anyOf failure says only "not valid under any of the given schemas" - no hint at what is wrong.
    Report the errors of the branch the value was meant for (its tag matches, e.g. the "assert" step), or the
    tag values that are allowed. Found in the M6 models CI: a model proposed a plan 23 times with the same
    mistake in a test step and could not tell what it was."""
    if e.validator not in ("oneOf", "anyOf") or not e.context:
        return [(_where(e), e.message)]
    branches: dict = {}
    for c in e.context:
        branches.setdefault(c.relative_schema_path[0], []).append(c)
    # the tag is the field most branches reject ("do"); a wrong value elsewhere ("op") is an ordinary error
    misses: dict[str, int] = {}
    for errs in branches.values():
        for k in {str(c.relative_path[0]) for c in errs if _discriminator_miss(c)}:
            misses[k] = misses.get(k, 0) + 1
    if not misses:
        # no tag: if every alternative only lacks fields, say which combinations would do
        # (e.g. an Inspector touchpoint needs scene + node, or resource)
        if all(c.validator == "required" for errs in branches.values() for c in errs):
            combos = [" + ".join(dict.fromkeys(v for c in errs for v in c.validator_value))
                      for _, errs in sorted(branches.items())]
            return [(_where(e), f"需要以下字段组合之一：{' / '.join(combos)}")]
        return [(_where(e), e.message)]
    tag = max(misses, key=misses.get)
    rejects = lambda c: _discriminator_miss(c) and str(c.relative_path[0]) == tag
    meant = [errs for _, errs in sorted(branches.items()) if not any(rejects(c) for c in errs)]
    if len(meant) == 1:
        return [x for c in meant[0] for x in _explain(c)]
    if meant:
        return [(_where(e), e.message)]
    allowed = [v for errs in branches.values() for c in errs if rejects(c)
               for v in ([c.validator_value] if c.validator == "const" else c.validator_value)]
    actual = e.instance.get(tag) if isinstance(e.instance, dict) else None
    return [(_where(e), f"{tag} 只能是 {' / '.join(dict.fromkeys(json.dumps(v, ensure_ascii=False) for v in allowed))} 之一"
             f"（实际 {json.dumps(actual, ensure_ascii=False)}）")]


def tool_args_errors(tool: str, args) -> list[str]:
    spec = registry()["tools"].get(tool)
    if spec is None:
        return [f"unknown tool: {tool}"]
    return errors(spec["args"], args)


def tool_result_errors(tool: str, result) -> list[str]:
    spec = registry()["tools"].get(tool)
    if spec is None:
        return [f"unknown tool: {tool}"]
    return errors(spec["result"], result)


def model_tools(mode: str | None = None, features: set[str] | None = None) -> dict[str, dict]:
    """Model-visible tools, optionally only those available in a mode (ask / suggest / execute) and - with
    features - only those the connected editor supports (M8, protocol negotiation)."""
    return {n: s for n, s in registry()["tools"].items()
            if s.get("model_visible") and s.get("available", True) and (mode is None or mode in s.get("modes", []))
            and (features is None or s.get("feature") is None or s["feature"] in features)}


# ---- protocol versions and features (M8, I8-1; PROTOCOL 9) ------------------------------------------
def version_tuple(version: str) -> tuple[int, int]:
    """(major, minor) of "2.11.0-m7"; (-1, -1) when it cannot be read."""
    m = re.match(r"^(\d+)\.(\d+)", str(version or ""))
    return (int(m.group(1)), int(m.group(2))) if m else (-1, -1)


def features() -> dict[str, dict]:
    """Protocol features: name -> {"since": "2.N", "description"} (registry.json)."""
    return registry().get("features", {})


def common_features(editor_version: str, runtime_version: str | None = None) -> set[str]:
    """What both sides of a connection support: every feature introduced at or below the lower of the two minor
    versions (same major - a different major is refused at the handshake). Works with editors from before the
    negotiation existed: their version alone says what they support."""
    from . import PROTOCOL_VERSION
    em, en = version_tuple(editor_version)
    rm, rn = version_tuple(runtime_version or PROTOCOL_VERSION)
    if em != rm or em < 0:
        return set()
    low = min(en, rn)
    return {name for name, spec in features().items() if version_tuple(spec["since"])[1] <= low}


# ---- inlining for model-facing function schemas --------------------------------
_DROP = {"$schema", "$id", "$comment", "title"}


def _resolve(ref: str, base: str):
    _, docs, _ = _load()
    uri, frag = urldefrag(urljoin(base, ref))
    node = docs[uri]
    for part in [p for p in frag.split("/") if p]:
        node = node[part]
    return node, uri


def inline(schema, base: str):
    """Replace $ref with the referenced schema (recursively) and oneOf with anyOf,
    so providers that do not resolve references still get the full schema."""
    if isinstance(schema, list):
        return [inline(s, base) for s in schema]
    if not isinstance(schema, dict):
        return schema
    if "$ref" in schema:
        target, uri = _resolve(schema["$ref"], base)
        merged = {**copy.deepcopy(target), **{k: v for k, v in schema.items() if k != "$ref"}}
        return inline(merged, uri)
    out = {}
    for k, v in schema.items():
        if k in _DROP or k == "$defs":
            continue
        out["anyOf" if k == "oneOf" else k] = inline(v, base)
    return out


# Constraints that only matter for validation. The Runtime still validates the full schema;
# the model-facing copy drops them to keep prompts short (M0 finding / DESIGN O-15).
_VALIDATION_ONLY = {"pattern", "minLength", "maxLength", "minItems", "maxItems", "additionalProperties",
                    "unevaluatedProperties"}


def compact(schema):
    if isinstance(schema, list):
        return [compact(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    return {k: compact(v) for k, v in schema.items() if k not in _VALIDATION_ONLY}


def tool_manifest(fn_name, mode: str = "execute", compact_schemas: bool = True, features: set[str] | None = None) -> list[dict]:
    """OpenAI-style function list for the model-visible tools of a mode."""
    _, docs, _ = _load()
    manifest = []
    for name, spec in model_tools(mode, features).items():
        uri = BASE_URI + spec["args"]
        params = inline(docs[uri], uri)
        if compact_schemas:
            params = compact(params)
        manifest.append({"type": "function", "function": {
            "name": fn_name(name), "description": spec["description"], "parameters": params}})
    return manifest

"""Protocol schemas (schemas/v2): validators and the model-visible tool manifest.

schemas/v2/registry.json is the single source of truth. Nothing about tools
is hard-coded in the Runtime any more."""

from __future__ import annotations

import copy
import json
import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import urldefrag, urljoin

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

BASE_URI = "https://godotforge.invalid/schemas/v2/"


def schemas_dir() -> Path:
    env = os.environ.get("GODOTFORGE_SCHEMAS")
    return Path(env) if env else Path(__file__).resolve().parents[2] / "schemas" / "v2"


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
        where = "/".join(str(p) for p in e.path) or "(root)"
        out.append(f"{where}: {e.message}")
    return out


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


def model_tools(mode: str | None = None) -> dict[str, dict]:
    """Model-visible tools, optionally only those available in a mode (ask / suggest / execute)."""
    return {n: s for n, s in registry()["tools"].items()
            if s.get("model_visible") and s.get("available", True) and (mode is None or mode in s.get("modes", []))}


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


def tool_manifest(fn_name, mode: str = "execute", compact_schemas: bool = True) -> list[dict]:
    """OpenAI-style function list for the model-visible tools of a mode."""
    _, docs, _ = _load()
    manifest = []
    for name, spec in model_tools(mode).items():
        uri = BASE_URI + spec["args"]
        params = inline(docs[uri], uri)
        if compact_schemas:
            params = compact(params)
        manifest.append({"type": "function", "function": {
            "name": fn_name(name), "description": spec["description"], "parameters": params}})
    return manifest

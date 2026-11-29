"""Protocol compatibility check against a frozen baseline (M10, I10-1; PROTOCOL.md section 9).

schemas/frozen/<version>/ is a copy of schemas/v2 as released. Within one major version a later protocol may only
add: new schema files, new methods / tools / features, new optional properties, new enum values and new oneOf /
anyOf branches (each gated by a feature, so an older peer never receives them). Everything else that changes what is
accepted on the wire is a breaking change:
  - a file, method, tool, feature, property or $defs entry removed;
  - type, const, $ref, format, pattern or a numeric / length / count bound changed;
  - the set of required properties changed (an added one breaks older senders, a dropped one older receivers);
  - additionalProperties / unevaluatedProperties changed; an enum value or a oneOf / anyOf branch removed;
  - a registry entry's direction, kind, control plane flag, schema files, feature, executor or risk class changed,
    a tool losing a mode, or a feature's "since" changed.
Descriptions, titles, comments, examples and defaults may change freely.

The protocol version must keep the baseline's major version, and must have a higher minor version as soon as the
schemas differ from the baseline in anything but text.

Usage: python scripts/schema_compat.py [--baseline schemas/frozen/<version>] [--current schemas/v2]
       (default baseline: the highest version under schemas/frozen)"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT = {"description", "title", "$comment", "examples", "default", "$id", "$schema", "deprecated"}
EQUAL = {"type", "const", "$ref", "format", "pattern", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
         "multipleOf", "minLength", "maxLength", "minItems", "maxItems", "uniqueItems", "minProperties",
         "maxProperties", "contentEncoding", "contentMediaType", "propertyNames", "dependentRequired"}
MAPS = {"properties", "$defs", "definitions", "patternProperties"}
BRANCHES = {"oneOf", "anyOf"}
SUBSCHEMA = {"items", "additionalProperties", "unevaluatedProperties", "not", "if", "then", "else", "contains",
             "additionalItems", "unevaluatedItems"}
REG_EQUAL = {"methods": ("direction", "kind", "control_plane", "params", "result", "feature"),
             "tools": ("executor", "risk_class", "args", "result", "feature"),
             "agent_methods": ("params", "result"),
             "agent_tools": ("risk_class", "args", "result", "feature", "access")}


def version_tuple(v: str) -> tuple[int, int, int]:
    core = v.split("-", 1)[0].split("+", 1)[0]
    parts = [int(p) for p in core.split(".")]
    return tuple((parts + [0, 0, 0])[:3])  # type: ignore[return-value]


def compare(old, new, path: str, out: list[str]) -> None:
    """Breaking changes from schema `old` to schema `new` (both JSON Schema nodes)."""
    if isinstance(old, bool) or isinstance(new, bool) or not isinstance(old, dict) or not isinstance(new, dict):
        if old != new:
            out.append(f"{path}: changed from {json.dumps(old)[:60]} to {json.dumps(new)[:60]}")
        return
    for key in sorted(set(old) | set(new)):
        if key in TEXT:
            continue
        here = f"{path}/{key}"
        if key not in old:
            # a keyword that was not there constrains what used to be accepted (enum, oneOf, required, a bound...)
            out.append(f"{here}: added {json.dumps(new[key], ensure_ascii=False)[:60]}")
            continue
        if key not in new:
            out.append(f"{here}: removed")
            continue
        o, n = old[key], new[key]
        if key in MAPS:
            for name in o:
                if name not in n:
                    out.append(f"{here}/{name}: removed")
                else:
                    compare(o[name], n[name], f"{here}/{name}", out)
            # new names are fine: a new property is optional unless "required" changed (checked below)
        elif key == "required":
            if set(o) != set(n):
                gone, extra = sorted(set(o) - set(n)), sorted(set(n) - set(o))
                out.append(f"{here}: " + "; ".join(x for x in (f"no longer required {gone}" if gone else "",
                                                             f"newly required {extra}" if extra else "") if x))
        elif key == "enum":
            gone = [v for v in o if v not in n]
            if gone:
                out.append(f"{here}: values removed {gone}")
        elif key in BRANCHES:
            if len(n) < len(o):
                out.append(f"{here}: branches removed ({len(o)} -> {len(n)})")
            for i, (a, b) in enumerate(zip(o, n)):
                compare(a, b, f"{here}/{i}", out)
        elif key == "allOf" or key == "prefixItems":
            if len(o) != len(n):
                out.append(f"{here}: {len(o)} -> {len(n)} entries")
            for i, (a, b) in enumerate(zip(o, n)):
                compare(a, b, f"{here}/{i}", out)
        elif key in SUBSCHEMA:
            compare(o, n, here, out)
        elif key == "dependentSchemas":
            for name in set(o) | set(n):
                if name not in o or name not in n:
                    out.append(f"{here}/{name}: added or removed")
                else:
                    compare(o[name], n[name], f"{here}/{name}", out)
        elif o != n:
            out.append(f"{here}: {json.dumps(o, ensure_ascii=False)[:60]} -> {json.dumps(n, ensure_ascii=False)[:60]}")


def strip_text(node):
    if isinstance(node, dict):
        return {k: strip_text(v) for k, v in node.items() if k not in TEXT}
    if isinstance(node, list):
        return [strip_text(v) for v in node]
    return node


def compare_registry(old: dict, new: dict, out: list[str]) -> None:
    for name, f in old.get("features", {}).items():
        nf = new.get("features", {}).get(name)
        if nf is None:
            out.append(f"registry features/{name}: removed")
        elif nf.get("since") != f.get("since"):
            out.append(f"registry features/{name}: since {f.get('since')} -> {nf.get('since')}")
    for section, fields in REG_EQUAL.items():
        for name, e in old.get(section, {}).items():
            if name.startswith("$") or not isinstance(e, dict):
                continue
            ne = new.get(section, {}).get(name)
            if ne is None:
                out.append(f"registry {section}/{name}: removed")
                continue
            for fld in fields:
                if e.get(fld) != ne.get(fld):
                    out.append(f"registry {section}/{name}.{fld}: {e.get(fld)!r} -> {ne.get(fld)!r}")
            gone = sorted(set(e.get("modes", [])) - set(ne.get("modes", e.get("modes", []))))
            if gone:
                out.append(f"registry {section}/{name}.modes: {gone} removed")


def files(d: Path) -> dict[str, Path]:
    return {p.relative_to(d).as_posix(): p for p in sorted(d.rglob("*.json"))}


def check(baseline: Path, current: Path) -> tuple[list[str], list[str]]:
    """(breaking changes, other problems such as the version rule)."""
    out: list[str] = []
    problems: list[str] = []
    old_files, new_files = files(baseline), files(current)
    load = lambda p: json.loads(p.read_text(encoding="utf-8"))   # noqa: E731
    changed = False
    for rel, p in old_files.items():
        if rel not in new_files:
            out.append(f"{rel}: removed")
            changed = True
            continue
        o, n = load(p), load(new_files[rel])
        if rel == "registry.json":
            compare_registry(o, n, out)
            o = {k: v for k, v in o.items() if k != "protocol_version"}
            n = {k: v for k, v in n.items() if k != "protocol_version"}
        else:
            compare(o, n, rel, out)
        changed = changed or strip_text(o) != strip_text(n)
    changed = changed or bool(set(new_files) - set(old_files))
    old_v = load(old_files["registry.json"])["protocol_version"]
    new_v = load(new_files["registry.json"])["protocol_version"]
    ov, nv = version_tuple(old_v), version_tuple(new_v)
    if nv[0] != ov[0]:
        problems.append(f"protocol {new_v}: the major version of the frozen {old_v} must stay "
                        f"(a new major version needs its own schemas/v{nv[0]} and a new baseline)")
    elif nv < ov:
        problems.append(f"protocol {new_v} is older than the frozen {old_v}")
    elif changed and nv[1] <= ov[1]:
        problems.append(f"the schemas changed since the frozen {old_v}: protocol {new_v} needs a higher minor version "
                        "(and the new parts registered as a feature)")
    return out, problems


def latest_baseline() -> Path:
    frozen = [d for d in (ROOT / "schemas" / "frozen").iterdir() if d.is_dir()]
    if not frozen:
        raise SystemExit("no baseline under schemas/frozen")
    return max(frozen, key=lambda d: version_tuple(d.name))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--baseline", type=Path)
    ap.add_argument("--current", type=Path, default=ROOT / "schemas" / "v2")
    a = ap.parse_args()
    base = a.baseline or latest_baseline()
    breaking, problems = check(base, a.current)
    for b in breaking:
        print(f"BREAKING {b}")
    for p in problems:
        print(f"VERSION  {p}")
    print(f"schema_compat: {base.name} -> current: {len(breaking)} breaking change(s), {len(problems)} version problem(s)")
    return 1 if breaking or problems else 0


if __name__ == "__main__":
    sys.exit(main())

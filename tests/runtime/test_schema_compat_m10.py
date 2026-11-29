"""M10 I10-1: the protocol is frozen at 2.17.0 (schemas/frozen/2.17.0). scripts/schema_compat.py must find every
breaking change against it and let additive ones through; the real schemas/v2 must pass."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "schemas" / "frozen" / "2.17.0"
# the baseline as released: never edited (a new release gets a new folder and a new line here)
FROZEN = {"2.17.0": "68bef611a24389e0a9fa6e185633deef88b993f09d30118978a0492d3e4f7aac"}

spec = importlib.util.spec_from_file_location("schema_compat", ROOT / "scripts" / "schema_compat.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)


def tree_hash(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(d.rglob("*.json")):
        h.update(p.relative_to(d).as_posix().encode() + b"\n" + p.read_bytes().replace(b"\r\n", b"\n") + b"\n")
    return h.hexdigest()


def test_the_frozen_baselines_are_unchanged():
    dirs = sorted(d.name for d in (ROOT / "schemas" / "frozen").iterdir() if d.is_dir())
    assert dirs == sorted(FROZEN), "every baseline is registered here, with its hash"
    for v, h in FROZEN.items():
        assert tree_hash(ROOT / "schemas" / "frozen" / v) == h, f"schemas/frozen/{v} was edited"


def test_the_current_schemas_are_compatible_with_the_frozen_protocol():
    breaking, problems = sc.check(sc.latest_baseline(), ROOT / "schemas" / "v2")
    assert breaking == [] and problems == [], breaking + problems


def test_released_versions_carry_no_development_suffix():
    from godotforge_runtime import PROTOCOL_VERSION
    reg = json.loads((ROOT / "schemas/v2/registry.json").read_text(encoding="utf-8"))
    assert reg["protocol_version"] == PROTOCOL_VERSION and "-" not in PROTOCOL_VERSION
    gd = (ROOT / "editor/addons/godotforge/ipc_client.gd").read_text(encoding="utf-8")
    assert f'const PROTOCOL_VERSION := "{PROTOCOL_VERSION}"' in gd


# ---- the checker, on small schemas -------------------------------------------------------------------------------
OBJ = {"type": "object", "additionalProperties": False, "required": ["a"],
       "properties": {"a": {"type": "string", "maxLength": 10}, "b": {"enum": ["x", "y"]},
                      "c": {"oneOf": [{"type": "integer"}, {"type": "null"}]}, "d": {"type": "array", "items": {"type": "integer"}}},
       "$defs": {"T": {"type": "integer", "minimum": 0}}}


def changes(mutate) -> list[str]:
    new = copy.deepcopy(OBJ)
    mutate(new)
    out: list[str] = []
    sc.compare(OBJ, new, "s.json", out)
    return out


@pytest.mark.parametrize("name,mutate", [
    ("description", lambda s: s["properties"]["a"].update(description="now documented")),
    ("new optional property", lambda s: s["properties"].update(e={"type": "boolean"})),
    ("new enum value", lambda s: s["properties"]["b"]["enum"].append("z")),
    ("new oneOf branch", lambda s: s["properties"]["c"]["oneOf"].append({"type": "string"})),
    ("new $defs entry", lambda s: s["$defs"].update(U={"type": "string"})),
])
def test_additive_changes_are_allowed(name, mutate):
    assert changes(mutate) == [], name


@pytest.mark.parametrize("name,mutate", [
    ("property removed", lambda s: s["properties"].pop("b")),
    ("type changed", lambda s: s["properties"]["a"].update(type="integer")),
    ("bound changed", lambda s: s["properties"]["a"].update(maxLength=20)),
    ("bound added", lambda s: s["$defs"]["T"].update(maximum=9)),
    ("newly required", lambda s: s["required"].append("b")),
    ("no longer required", lambda s: s["required"].clear()),
    ("required new property", lambda s: (s["properties"].update(e={"type": "boolean"}), s["required"].append("e"))),
    ("enum value removed", lambda s: s["properties"]["b"]["enum"].remove("y")),
    ("oneOf branch removed", lambda s: s["properties"]["c"]["oneOf"].pop()),
    ("additionalProperties opened", lambda s: s.update(additionalProperties=True)),
    ("items changed", lambda s: s["properties"]["d"]["items"].update(type="string")),
    ("$defs entry removed", lambda s: s["$defs"].pop("T")),
    ("enum added where there was none", lambda s: s["properties"]["a"].update(enum=["q"])),
])
def test_breaking_changes_are_found(name, mutate):
    assert changes(mutate), name


# ---- whole trees: files, the registry, the version rule ----------------------------------------------------------
@pytest.fixture
def trees(tmp_path):
    base, cur = tmp_path / "base", tmp_path / "cur"
    shutil.copytree(BASE, base)
    shutil.copytree(BASE, cur)
    return base, cur


def edit_json(p: Path, fn) -> None:
    d = json.loads(p.read_text(encoding="utf-8"))
    fn(d)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def set_version(cur: Path, v: str) -> None:
    edit_json(cur / "registry.json", lambda r: r.update(protocol_version=v))


def test_an_unchanged_tree_passes_and_text_edits_need_no_new_version(trees):
    base, cur = trees
    assert sc.check(base, cur) == ([], [])
    edit_json(cur / "methods/session.hello.params.json", lambda s: s.update(description="reworded"))
    assert sc.check(base, cur) == ([], [])


def test_an_addition_needs_a_higher_minor_version(trees):
    base, cur = trees
    edit_json(cur / "registry.json", lambda r: r["features"].update(newthing={"since": "2.18", "description": "x"}))
    (cur / "methods/new.thing.params.json").write_text('{"type": "object"}', encoding="utf-8")
    breaking, problems = sc.check(base, cur)
    assert breaking == [] and len(problems) == 1 and "higher minor" in problems[0]
    set_version(cur, "2.18.0")
    assert sc.check(base, cur) == ([], [])


def test_removed_files_registry_changes_and_a_new_major_are_caught(trees):
    base, cur = trees
    (cur / "tools/scene.inspect.args.json").unlink()
    edit_json(cur / "registry.json", lambda r: (r["methods"].pop("task.cancel", None) or r["methods"].pop(next(iter(r["methods"]))),
                                                r["tools"]["editor.context"].update(risk_class="modify_project"),
                                                r["tools"]["editor.context"].update(modes=["ask"]),
                                                r["features"]["suggest"].update(since="2.5")))
    set_version(cur, "3.0.0")
    breaking, problems = sc.check(base, cur)
    text = "\n".join(breaking)
    assert "tools/scene.inspect.args.json: removed" in text
    assert "registry methods/" in text and "risk_class" in text and "modes" in text and "features/suggest" in text
    assert problems and "major" in problems[0]

"""Contract tests for the GodotForge editor <-> Runtime protocol (schemas/v2).

Run:  runtime\\.venv\\Scripts\\python.exe -m pytest tests/contract -q

1. The schemas themselves are valid and the registry is consistent.
2. Fixture cases (tests/contract/fixtures/cases.json) validate as expected.
3. Both implementations agree with the registry (Runtime manifest, GDScript tool names).
4. Recorded real traffic (tests/contract/recordings/*.jsonl) obeys the protocol, message by message.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "runtime"))

from godotforge_runtime import schemas  # noqa: E402
from godotforge_runtime.agent import tool_manifest  # noqa: E402
from godotforge_runtime.providers import from_fn_name  # noqa: E402

SCHEMAS = REPO / "schemas" / "v2"
CASES = json.loads((REPO / "tests/contract/fixtures/cases.json").read_text(encoding="utf-8"))
RECORDINGS = sorted((REPO / "tests/contract/recordings").glob("*.jsonl"))


# ---- 1. schemas and registry ----------------------------------------------------
@pytest.mark.parametrize("path", sorted(p for p in SCHEMAS.rglob("*.json") if p.name != "registry.json"),
                         ids=lambda p: p.relative_to(SCHEMAS).as_posix())
def test_schema_is_valid(path):
    Draft202012Validator.check_schema(json.loads(path.read_text(encoding="utf-8")))


def test_registry_references_exist_and_no_orphans():
    reg = schemas.registry()
    referenced = set()
    for spec in list(reg["methods"].values()) + list(reg["tools"].values()):
        for key in ("params", "result", "args"):
            if key in spec:
                assert (SCHEMAS / spec[key]).is_file(), spec[key]
                referenced.add(spec[key])
    on_disk = {p.relative_to(SCHEMAS).as_posix() for p in (SCHEMAS / "methods").glob("*.json")} | \
              {p.relative_to(SCHEMAS).as_posix() for p in (SCHEMAS / "tools").glob("*.json")}
    assert on_disk - referenced == set(), "schema files not referenced by registry.json"


def test_debug_tools_are_hidden_from_model():
    for name, spec in schemas.registry()["tools"].items():
        if name.startswith("debug."):
            assert spec["model_visible"] is False and spec.get("m0_only") is True


# ---- 2. fixtures -------------------------------------------------------------------
@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_fixture_case(case):
    if "schema" in case:
        errs = schemas.errors(case["schema"], case["instance"])
    elif "tool_args" in case:
        errs = schemas.tool_args_errors(case["tool_args"], case["instance"])
    else:
        errs = schemas.tool_result_errors(case["tool_result"], case["instance"])
    assert (not errs) == case["valid"], errs


# ---- 3. implementations agree with the registry ------------------------------------
def test_runtime_manifest_matches_registry():
    manifest = tool_manifest()
    names = {from_fn_name(f["function"]["name"]) for f in manifest}
    assert names == set(schemas.model_tools())
    blob = json.dumps(manifest)
    assert "$ref" not in blob and "$defs" not in blob, "provider-facing schemas must be fully inlined"


def test_gdscript_executor_handles_exactly_the_registry_tools():
    src = (REPO / "editor/addons/godotforge/tool_executor.gd").read_text(encoding="utf-8")
    body = src[src.index("match tool:"):src.index("\t\t_:")]
    handled = set(re.findall(r'^\t\t"([a-z_.]+)":', body, flags=re.M))
    assert handled == set(schemas.registry()["tools"])


# ---- 4. recorded traffic -----------------------------------------------------------
DIRECTION = {"in": "editor_to_runtime", "out": "runtime_to_editor"}


def check_recording(lines: list[dict]) -> list[str]:
    reg = schemas.registry()
    problems, pending = [], {}
    for i, rec in enumerate(lines, 1):
        msg, d = rec["msg"], rec["dir"]
        where = f"#{i} ({d})"
        if errs := schemas.errors("envelope.json", msg):
            problems.append(f"{where} envelope: {errs}")
            continue
        if "method" in msg:
            spec = reg["methods"].get(msg["method"])
            if spec is None:
                problems.append(f"{where} unknown method {msg['method']}")
                continue
            if spec["direction"] != DIRECTION[d]:
                problems.append(f"{where} {msg['method']} sent in the wrong direction")
            kind = "request" if "id" in msg else "notification"
            if kind != spec["kind"]:
                problems.append(f"{where} {msg['method']} should be a {spec['kind']}")
            params = msg.get("params", {})
            problems += [f"{where} {msg['method']} params: {e}" for e in schemas.errors(spec["params"], params)]
            if msg["method"] == "tool.invoke":
                problems += [f"{where} {params.get('tool')} args: {e}"
                             for e in schemas.tool_args_errors(params.get("tool", ""), params.get("arguments"))]
            if "id" in msg:
                pending[msg["id"]] = (msg["method"], params, d)
        else:
            if msg["id"] not in pending:
                problems.append(f"{where} response to unknown id {msg['id']}")
                continue
            method, params, req_dir = pending.pop(msg["id"])
            if req_dir == d:
                problems.append(f"{where} response travelled in the same direction as its request")
            if "result" in msg:
                spec = reg["methods"][method]
                problems += [f"{where} {method} result: {e}" for e in schemas.errors(spec["result"], msg["result"])]
                if method == "tool.invoke":
                    problems += [f"{where} {params['tool']} result: {e}"
                                 for e in schemas.tool_result_errors(params["tool"], msg["result"])]
    problems += [f"request {k} ({v[0]}) never answered" for k, v in pending.items()]
    return problems


def _mutations():
    """Each mutation breaks a recording in one specific way the checker must catch."""
    def drop_node_name(lines):
        for l in lines:
            r = l["msg"].get("result", {})
            if "nodes" in r:
                del r["nodes"][0]["name"]
                return True
    def numeric_id(lines):
        lines[0]["msg"]["id"] = 1
        return True
    def wrong_direction(lines):
        for l in lines:
            if l["msg"].get("method") == "tool.invoke":
                l["dir"] = "in"
                return True
    def unanswered(lines):
        for i, l in enumerate(lines):
            if "result" in l["msg"] or "error" in l["msg"]:
                del lines[i]
                return True
    def model_bypasses_ui(lines):
        lines.append({"dir": "in", "msg": {"jsonrpc": "2.0", "id": "x1", "method": "task.start", "params": {
            "text": "x", "mode": "execute", "origin": {"kind": "model", "widget": "", "action": ""},
            "context": {"epoch": 0, "active_scene": "", "selection": [], "open_scenes": []}}}})
        return True
    return [drop_node_name, numeric_id, wrong_direction, unanswered, model_bypasses_ui]


@pytest.mark.skipif(not RECORDINGS, reason="no recordings; run scripts/m0_roundtrip.ps1 first")
@pytest.mark.parametrize("mutate", _mutations(), ids=lambda f: f.__name__)
def test_checker_detects_broken_traffic(mutate):
    lines = [json.loads(l) for l in RECORDINGS[-1].read_text(encoding="utf-8").splitlines() if l.strip()]
    assert not check_recording(lines)
    assert mutate(lines), "mutation not applicable to this recording"
    assert check_recording(lines), f"checker missed: {mutate.__name__}"


@pytest.mark.skipif(not RECORDINGS, reason="no recordings; run scripts/m0_roundtrip.ps1 first")
@pytest.mark.parametrize("path", RECORDINGS, ids=lambda p: p.name)
def test_recorded_traffic_obeys_protocol(path):
    lines = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert lines, "empty recording"
    raw = path.read_text(encoding="utf-8")
    assert "<redacted:token>" in raw and '"token": "' not in raw.replace('"token": "<redacted:token>"', "")
    problems = check_recording(lines)
    assert not problems, "\n".join(problems[:30])

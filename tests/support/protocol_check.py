"""Checks a recorded message stream (GODOTFORGE_RECORD JSONL) against schemas/v2, message by message."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "runtime") not in sys.path:
    sys.path.insert(0, str(REPO / "runtime"))

from godotforge_runtime import schemas  # noqa: E402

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
            negative = msg["method"] == "tool.invoke" and str(params.get("request_id", "")).startswith("neg-")
            if msg["method"] == "tool.invoke" and not negative:
                problems += [f"{where} {params.get('tool')} args: {e}"
                             for e in schemas.tool_args_errors(params.get("tool", ""), params.get("arguments"))]
            if msg["method"] == "edit.apply":
                # every operation of a change group is checked like a tool.invoke ("neg-" marks negative tests)
                for op in params.get("operations", []):
                    if not str(op.get("request_id", "")).startswith("neg-"):
                        problems += [f"{where} edit.apply {op.get('tool')} args: {e}"
                                     for e in schemas.tool_args_errors(op.get("tool", ""), op.get("arguments"))]
                negative = negative or any(str(op.get("request_id", "")).startswith("neg-") for op in params.get("operations", []))
            if "id" in msg:
                pending[msg["id"]] = (msg["method"], params, d)
        else:
            if msg["id"] not in pending:
                problems.append(f"{where} response to unknown id {msg['id']}")
                continue
            method, params, req_dir = pending.pop(msg["id"])
            if req_dir == d:
                problems.append(f"{where} response travelled in the same direction as its request")
            if method == "tool.invoke" and str(params.get("request_id", "")).startswith("neg-") and "error" not in msg:
                problems.append(f"{where} negative test {params.get('tool')} was accepted by the editor")
                continue
            if method == "edit.apply" and any(str(op.get("request_id", "")).startswith("neg-")
                                              for op in params.get("operations", [])) and "error" not in msg:
                problems.append(f"{where} edit.apply with a negative-test operation was accepted (must be all-or-nothing)")
                continue
            if "result" in msg:
                spec = reg["methods"][method]
                problems += [f"{where} {method} result: {e}" for e in schemas.errors(spec["result"], msg["result"])]
                if method == "tool.invoke":
                    problems += [f"{where} {params['tool']} result: {e}"
                                 for e in schemas.tool_result_errors(params["tool"], msg["result"])]
                if method == "edit.apply":
                    sent = [op["request_id"] for op in params.get("operations", [])]
                    got = [r.get("request_id") for r in msg["result"].get("results", [])]
                    if got != sent:
                        problems.append(f"{where} edit.apply results {got} do not match the operations {sent}")
                    for r in msg["result"].get("results", []):
                        problems += [f"{where} edit.apply {r.get('tool')} result: {e}"
                                     for e in schemas.tool_result_errors(r.get("tool", ""), r.get("result"))]
    problems += [f"request {k} ({v[0]}) never answered" for k, v in pending.items()]
    return problems

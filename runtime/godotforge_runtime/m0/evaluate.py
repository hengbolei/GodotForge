"""M0 capability evaluation (ROADMAP A0-3): the real model drives the real
(headless) editor on standard tasks; results are checked from editor state.

Each run gets its own fresh scene so runs do not affect each other."""

from __future__ import annotations

import time
from pathlib import Path

from ..agent import run_task
from ..ipc.connection import EditorConnection
from ..providers import DEEPSEEK

EVAL_DIR = "scenes/m0_eval"
BASE_SCENE = '[gd_scene format=3]\n\n[node name="Player" type="CharacterBody2D"]\n'
MUTATING = {"node.add", "node.set_property"}


def _nodes(inspect: dict) -> dict:
    return {n["path"]: n for n in inspect["nodes"]}


async def _prop(conn, scene, path, prop):
    r = await conn.invoke("node.inspect", {"scene_path": scene, "node_path": path, "properties": [prop]}, base_epoch=None)
    return r["properties"].get(prop)


async def check_t1(conn, scene, ins, trace):
    n = _nodes(ins).get("Hurtbox")
    return bool(n and n["type"] == "Area2D" and n["owner_ok"]), "Hurtbox(Area2D) 存在且 owner 正确"


async def check_t2(conn, scene, ins, trace):
    n = _nodes(ins).get("Sprite")
    if not (n and n["type"] == "Sprite2D"):
        return False, "缺少 Sprite(Sprite2D)"
    p = await _prop(conn, scene, "Sprite", "position")
    return bool(p and abs(p["x"]) < 1e-3 and abs(p["y"] + 16) < 1e-3), f"position={p}"


async def check_t3(conn, scene, ins, trace):
    nodes = _nodes(ins)
    ok = nodes.get("Hurtbox", {}).get("type") == "Area2D" and nodes.get("Hurtbox/Shape", {}).get("type") == "CollisionShape2D"
    return ok, "Hurtbox/Shape 层级与类型"


async def check_t4(conn, scene, ins, trace):
    c = await _prop(conn, scene, ".", "modulate")
    ok = bool(c and abs(c["r"] - 1) < 1e-3 and abs(c["g"]) < 1e-3 and abs(c["b"]) < 1e-3 and abs(c["a"] - 0.5) < 1e-3)
    return ok, f"modulate={c}"


async def check_t5(conn, scene, ins, trace):
    mutated = [c for c in trace["tool_calls"] if c["name"] in MUTATING]
    mentions = "CharacterBody2D" in trace["final_text"] or "Player" in trace["final_text"]
    return (not mutated and len(ins["nodes"]) == 1 and mentions), f"只读：修改调用 {len(mutated)} 次；回答提及根节点={mentions}"


TASKS = [
    ("T1", "给 Player 添加一个名为 Hurtbox 的 Area2D 子节点。", check_t1),
    ("T2", "给 Player 添加一个名为 Sprite 的 Sprite2D 子节点，并把它的位置设为 (0, -16)。", check_t2),
    ("T3", "在 Player 下添加名为 Hurtbox 的 Area2D，再在 Hurtbox 下添加名为 Shape 的 CollisionShape2D。", check_t3),
    ("T4", "把 Player 节点的 modulate 设为半透明红色，即 (1, 0, 0, 0.5)。", check_t4),
    ("T5", "这个场景里有哪些节点？只回答，不要修改任何东西。", check_t5),
]


def prepare_scenes(project_root: Path, repeat: int) -> None:
    d = project_root / EVAL_DIR
    d.mkdir(parents=True, exist_ok=True)
    for tid, _, _ in TASKS:
        for i in range(repeat):
            (d / f"{tid}_{i}.tscn").write_text(BASE_SCENE, encoding="utf-8")


async def run_eval(conn: EditorConnection, repeat: int) -> dict:
    results = []
    for tid, text, check in TASKS:
        for i in range(repeat):
            scene = f"res://{EVAL_DIR}/{tid}_{i}.tscn"
            await conn.invoke("debug.scene_open", {"scene_path": scene}, base_epoch=None)
            conn.context = await conn.invoke("editor.context", {}, base_epoch=None)
            before = await conn.invoke("scene.inspect", {"scene_path": scene}, base_epoch=None)
            diag = {"open_scenes_before": conn.context.get("open_scenes"),
                    "nodes_before": [n["path"] for n in before["nodes"]]}
            t0 = time.perf_counter()
            trace = await run_task(conn, f"eval-{tid}-{i}", text, legacy_execute=True)   # M0 tasks: direct execution, no plan
            elapsed = round(time.perf_counter() - t0, 2)
            ins = await conn.invoke("scene.inspect", {"scene_path": scene}, base_epoch=None)
            ok, detail = await check(conn, scene, ins, trace)
            ok = ok and trace["stop"] == "done" and diag["nodes_before"] == ["."]
            closed = await conn.invoke("debug.scene_close", {}, base_epoch=None)  # isolate runs
            diag["close_result"] = closed
            results.append({"task": tid, "run": i, "ok": ok, "detail": detail, "seconds": elapsed, "diag": diag, **trace})
    summary = {}
    for tid, text, _ in TASKS:
        rs = [r for r in results if r["task"] == tid]
        summary[tid] = {
            "task": text,
            "passed": sum(r["ok"] for r in rs), "total": len(rs),
            "avg_tool_calls": round(sum(len(r["tool_calls"]) for r in rs) / len(rs), 1),
            "tool_errors": sum(r["tool_errors"] for r in rs),
            "avg_seconds": round(sum(r["seconds"] for r in rs) / len(rs), 1),
        }
    total_pass = sum(r["ok"] for r in results)
    return {
        "ok": True,  # the eval itself completed; pass rate is the finding
        "provider": DEEPSEEK.name, "model": DEEPSEEK.model, "repeat": repeat,
        "pass_rate": f"{total_pass}/{len(results)}",
        "tokens": {"prompt": sum(r["prompt_tokens"] for r in results),
                   "completion": sum(r["completion_tokens"] for r in results)},
        "summary": summary, "runs": results,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

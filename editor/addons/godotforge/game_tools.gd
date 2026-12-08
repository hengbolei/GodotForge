@tool
extends RefCounted
## game.* and runtime.* tools (M6, PROTOCOL 5.8), editor side: they reach the running game through the
## DebuggerBridge and the probe. The Runtime's policy has already decided (reading vs. acting, CP-EXEC); here the
## editor checks what only it can know: is a game running, did the AI start it (game.stop), is the probe there.
const UI := preload("res://addons/godotforge/ui.gd")

var ex       # tool_executor.gd
var bridge   # debugger_bridge.gd
var panel = null   # runtime_panel.gd: what the AI saw (curves, screenshot, temporary changes), for the developer


func _init(executor, b) -> void:
	ex = executor
	bridge = b


func call_tool(tool: String, a: Dictionary, session_id: String) -> Dictionary:
	match tool:
		"game.run":
			return await _run(a, session_id)
		"game.stop":
			return await _stop(a)
	if not bridge.running():
		return ex._err("INVALID_ARGUMENT", UI.t("没有正在运行的游戏：请开发者运行游戏（F5），或在执行模式中用 game.run"))
	var r: Dictionary
	match tool:
		"runtime.inspect":
			r = await bridge.request("inspect", {"node_path": str(a.get("node_path", ".")), "properties": a.get("properties", []),
				"depth": int(a.get("depth", 1))})
		"runtime.sample":
			var s := _sample(a)
			r = await bridge.request("sample", s, float(s["seconds"]) + 10.0)
		"runtime.inject_input":
			var req := {"steps": a.get("steps", [])}
			var frames := 0
			for st in req["steps"]:
				frames += int(st.get("frames", 0))
			if typeof(a.get("sample")) == TYPE_DICTIONARY:
				req["sample"] = _sample(a["sample"])
			var secs := float(frames) / Engine.physics_ticks_per_second + float(req.get("sample", {}).get("seconds", 0.0))
			r = await bridge.request("inject_input", req, secs + 10.0)
		"runtime.capture":
			r = await bridge.request("capture", {"max_width": int(a.get("max_width", 960))}, 15.0)
			if r.get("ok", false):
				var png: PackedByteArray = r.get("png", PackedByteArray())
				if panel != null:
					panel.show_capture(png)
				# the Runtime keeps the PNG for the developer's panel and decides whether the model gets it (egress)
				r["result"]["png_base64"] = Marshalls.raw_to_base64(png)
				r.erase("png")
		"runtime.set_temp":
			r = await bridge.request("set_temp", {"node_path": str(a.get("node_path", ".")), "property": str(a.get("property", "")),
				"value": a.get("value")})
		"runtime.revert_temp":
			r = await bridge.request("revert_temp", {"temp_id": a["temp_id"]} if a.has("temp_id") else {})
		_:
			return ex._err("UNSUPPORTED_OPERATION", "unknown tool: %s" % tool)
	if not r.get("ok", false):
		return ex._err("ENGINE_ERROR" if str(r.get("error", "")).contains("回复") else "INVALID_ARGUMENT", str(r.get("error", "探针请求失败")))   # i18n: keep (the probe's own words; read by the model)
	var out: Dictionary = r.get("result", {})
	out["run_id"] = bridge.run["run_id"] if not bridge.run.is_empty() else ""
	if panel != null:
		match tool:
			"runtime.sample", "runtime.inject_input":
				panel.show_samples(out, "AI %s · %s" % [UI.t("采样") if tool == "runtime.sample" else UI.t("按键并采样"), Time.get_time_string_from_system()])
			"runtime.set_temp":
				panel.add_temp(out, str(bridge.run.get("scene", "")))
			"runtime.revert_temp":
				panel.temps_reverted(out.get("reverted", []))
	if tool == "runtime.set_temp":
		out["message"] = UI.t("只在这次运行中有效，游戏停止后失效；要保留，用 node.set_property 或 script.edit 提出修改，由开发者审查。")
	return ex._ok(out)


static func _sample(a: Dictionary) -> Dictionary:
	return {"targets": a.get("targets", []), "hz": int(a.get("hz", 30)), "seconds": float(a.get("seconds", 2.0))}


func _run(a: Dictionary, session_id: String) -> Dictionary:
	if bridge.running():
		var by: String = bridge.run["started_by"]
		return ex._err("INVALID_ARGUMENT", UI.t("游戏已经在运行（%s，%s 启动）：直接用 runtime.* 观察") % [bridge.run["run_id"],
			UI.t("开发者") if by == "developer" else "AI"])
	var scene := str(a.get("scene", ""))
	if scene.is_empty() and str(ProjectSettings.get_setting("application/run/main_scene", "")).is_empty():
		return ex._err("INVALID_ARGUMENT", UI.t("工程没有主场景：请指定 scene"))
	if not scene.is_empty() and not ResourceLoader.exists(scene):
		return ex._err("INVALID_ARGUMENT", UI.t("场景不存在：%s") % scene)
	bridge.expect_ai_run(session_id)
	if scene.is_empty():
		EditorInterface.play_main_scene()
	else:
		EditorInterface.play_custom_scene(scene)
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < 20000 and not (bridge.running() and bridge.run["state"] == "running"):
		await ex.plugin.get_tree().process_frame
	if not bridge.running():
		bridge.cancel_expect()
		return ex._err("ENGINE_ERROR", UI.t("游戏没有启动"))
	var probe: bool = bridge.run["probe"] == "connected"
	var out := {"run_id": bridge.run["run_id"], "state": "running", "scene": bridge.run["scene"] if bridge.run["scene"] != "" else scene,
		"probe": probe}
	if not probe:
		out["message"] = UI.t("游戏在运行，但没有 GodotForge 探针（开发者没有安装），runtime.* 工具无法使用")
	return ex._ok(out)


func _stop(a: Dictionary) -> Dictionary:
	if not bridge.running():
		return ex._err("INVALID_ARGUMENT", UI.t("没有正在运行的游戏"))
	if bridge.run["started_by"] != "ai":
		return ex._err("POLICY_DENIED", UI.t("这次运行是开发者启动的，AI 不能停止它"))
	if a.has("run_id") and str(a["run_id"]) != bridge.run["run_id"]:
		return ex._err("INVALID_ARGUMENT", UI.t("当前运行是 %s") % bridge.run["run_id"])
	var rid: String = bridge.run["run_id"]
	EditorInterface.stop_playing_scene()
	var t0 := Time.get_ticks_msec()
	while bridge.running() and Time.get_ticks_msec() - t0 < 10000:
		await ex.plugin.get_tree().process_frame
	return ex._ok({"run_id": rid, "state": "stopped"})

@tool
extends RefCounted
## M6 in the real editor (scripts/m6_runtime.ps1). Step 2: installing the probe needs the developer's confirmation
## (CP-IMPACT) and writes the autoload to project.godot; removing it, and disabling the plugin, take it out again;
## an export takes the autoload out of the exported settings and puts it back afterwards.
## (The script restores editor/project.godot byte for byte after the run.)

const ProbeControl := preload("res://addons/godotforge/probe_control.gd")
const DIR := "res://m6_runtime"
const SCENE := "res://m6_runtime/mover.tscn"
const MOVER := """extends Node2D

@export var speed := 200.0


func _physics_process(delta: float) -> void:
	position.x += Input.get_axis("ui_left", "ui_right") * speed * delta
"""
const MOVER_SCENE := """[gd_scene load_steps=2 format=3]

[ext_resource type="Script" path="res://m6_runtime/mover.gd" id="1"]

[node name="Mover" type="Node2D"]
script = ExtResource("1")
"""

var plugin
var checks: Array = []


func _init(p) -> void:
	plugin = p


func _frames(n := 3) -> void:
	for i in n:
		await plugin.get_tree().process_frame


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge M6 test: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


## The autoload's script, whether Godot wrote it as a path or (4.7) as a uid; "*" marks a singleton.
func _probe_path() -> String:
	var v := str(ProjectSettings.get_setting(ProbeControl.SETTING, "")).trim_prefix("*")
	if v.begins_with("uid://"):
		var own := FileAccess.get_file_as_string(ProbeControl.PATH + ".uid").strip_edges()   # the probe script's own uid
		return ProbeControl.PATH if own == v else v
	return v


func _on_disk() -> bool:
	return FileAccess.get_file_as_string("res://project.godot").contains("GodotForgeProbe")


func run() -> Dictionary:
	var dock = plugin.dock
	await _frames(5)
	_check("probe not installed at first; the Dock says the AI cannot see the game",
		not ProbeControl.installed() and not dock.probe_installed() and not _on_disk())
	dock.press_probe()
	await _frames()
	_check("安装探针… asks first (CP-IMPACT): what it does, that it works only in editor debug runs and never in an export",
		dock.probe_confirm.visible and dock.probe_confirm.dialog_text.contains("只在从编辑器调试运行时工作")
		and dock.probe_confirm.dialog_text.contains("导出的游戏中不包含它"), dock.probe_confirm.dialog_text.left(200))
	dock.probe_confirm.get_cancel_button().pressed.emit()
	await _frames()
	_check("cancel: nothing installed", not ProbeControl.installed() and not _on_disk())
	dock.press_probe()
	await _frames()
	dock.probe_confirm.get_ok_button().pressed.emit()
	await _frames()
	_check("安装: the autoload is in the project settings and in project.godot", ProbeControl.installed() and _on_disk()
		and dock.probe_installed() and _probe_path() == ProbeControl.PATH,
		{"installed": ProbeControl.installed(), "on_disk": _on_disk(), "dock": dock.probe_installed(), "path": _probe_path()})
	var ex = ProbeControl.Exclude.new()
	ex._export_begin(PackedStringArray(), true, "x", 0)
	var during := ProbeControl.installed()
	ex._export_end()
	_check("export: the autoload is out of the settings while exporting and back afterwards", not during and ProbeControl.installed())
	dock.press_probe()
	await _frames()
	_check("移除探针: gone from the settings and project.godot", not ProbeControl.installed() and not _on_disk() and not dock.probe_installed())
	ProbeControl.install(plugin)
	plugin._disable_plugin()
	await _frames()
	_check("disabling the plugin removes the probe", not ProbeControl.installed() and not _on_disk())
	await _runs()
	await _panel()
	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}


# ---- step 3: real debug runs through the DebuggerBridge ------------------------------------------------
func _tool(tool: String, args := {}) -> Dictionary:
	return await plugin.executor.invoke({"request_id": "m6-%d" % randi(), "tool": tool, "arguments": args, "session_id": "sess-m6"})


func _wait(cond: Callable, timeout := 20.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > int(timeout * 1000.0):
			return false
		await plugin.get_tree().process_frame
	return true


func _moved(r: Dictionary) -> float:
	var s: Array = r.get("result", {}).get("series", [])
	return float(s[0]["last"]) - float(s[0]["first"]) if not s.is_empty() and s[0].get("first") != null else -1.0


func _runs() -> void:
	var gui := OS.get_environment("GODOTFORGE_TEST_M6_CAPTURE") == "1"
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	for pair in [["res://m6_runtime/mover.gd", MOVER], [SCENE, MOVER_SCENE]]:
		var f := FileAccess.open(pair[0], FileAccess.WRITE)
		f.store_string(pair[1])
		f.close()
	EditorInterface.get_resource_filesystem().scan()
	await _wait(func(): return ResourceLoader.exists(SCENE), 10.0)
	if not gui:
		ProjectSettings.set_setting("editor/run/main_run_args", "--headless")   # CI: the game without a window
	var runs: Array = plugin.game_runs

	# A. no probe: the game runs, the AI is told it cannot see it
	var r := await _tool("game.run", {"scene": SCENE})
	_check("game.run without the probe: running, probe false, and why", r.get("ok", false) and r["result"]["probe"] == false
		and str(r["result"].get("message", "")).contains("探针"), r)
	var st: Array = runs.filter(func(x): return x["state"] == "running")
	_check("game.state: running, started by the AI, probe absent", not st.is_empty() and st[-1]["started_by"] == "ai"
		and st[-1]["probe"] == "absent" and st[-1].get("session_id") == "sess-m6", st)
	r = await _tool("runtime.inspect", {"node_path": "."})
	_check("runtime.* without the probe: an honest error", not r.get("ok", false) and str(r.get("message", "")).contains("探针"), r)
	r = await _tool("game.stop", {})
	_check("game.stop: the AI's run stops; game.state stopped", r.get("ok", false) and not runs.is_empty() and runs[-1]["state"] == "stopped",
		runs[-1] if not runs.is_empty() else null)

	# B. with the probe
	ProbeControl.install(plugin)
	r = await _tool("game.run", {"scene": SCENE})
	_check("game.run with the probe: probe connected", r.get("ok", false) and r["result"]["probe"] == true, r)
	_check("game.state: running, probe connected", runs[-1]["state"] == "running" and runs[-1]["probe"] == "connected", runs[-1])
	r = await _tool("game.run", {"scene": SCENE})
	_check("a second game.run while one runs is refused", not r.get("ok", false), r.get("message"))
	r = await _tool("runtime.inspect", {"node_path": "."})
	_check("runtime.inspect through the real debugger channel: speed 200", r.get("ok", false)
		and r["result"]["node"]["properties"].get("speed", {}).get("value") == 200.0 and str(r["result"]["run_id"]).begins_with("run-"), r)
	var press := {"steps": [{"do": "press", "keys": ["Right"], "frames": 30}],
		"sample": {"targets": [{"node_path": ".", "property": "position", "component": "x"}], "hz": 60, "seconds": 0.5}}
	r = await _tool("runtime.inject_input", press)
	var m1 := _moved(r)
	_check("runtime.inject_input + sample: Right for half a second moves about speed x 0.5 = 100", r.get("ok", false)
		and absf(m1 - 100.0) < 12.0, m1)
	r = await _tool("runtime.sample", {"targets": [{"node_path": ".", "property": "position", "component": "x"}], "hz": 30, "seconds": 0.3})
	_check("runtime.sample alone: keys released, the node stands still", r.get("ok", false) and _moved(r) == 0.0, r.get("result"))
	r = await _tool("runtime.set_temp", {"node_path": ".", "property": "speed", "value": {"type": "float", "value": 400.0}})
	_check("runtime.set_temp: 200 -> 400, and how to keep it (node.set_property)", r.get("ok", false)
		and r["result"]["old"]["value"] == 200.0 and str(r["result"]["message"]).contains("node.set_property"), r)
	r = await _tool("runtime.inject_input", press)
	var m2 := _moved(r)
	_check("the temporary speed takes effect in the running game: about 200", absf(m2 - 200.0) < 20.0, m2)
	r = await _tool("runtime.revert_temp", {})
	var back := await _tool("runtime.inspect", {"node_path": ".", "properties": ["speed"]})
	_check("runtime.revert_temp: back to 200", r.get("ok", false) and back.get("ok", false)
		and back["result"]["node"]["properties"]["speed"]["value"] == 200.0, back)
	r = await _tool("runtime.capture", {"max_width": 320})
	if gui:
		var raw := Marshalls.base64_to_raw(str(r.get("result", {}).get("png_base64", "")))
		_check("runtime.capture (windowed run): a PNG", r.get("ok", false) and int(r["result"]["width"]) > 0
			and raw.slice(1, 4).get_string_from_ascii() == "PNG", {"w": r.get("result", {}).get("width"), "err": r.get("message")})
	else:
		_check("runtime.capture (headless run): an honest error", not r.get("ok", false) and str(r.get("message", "")).contains("无法截图"), r)
	r = await _tool("game.stop", {})
	_check("game.stop: stopped", r.get("ok", false) and not plugin.bridge.running())

	# C. the developer's own run: observed, never stopped by the AI
	EditorInterface.play_custom_scene(SCENE)
	var up := await _wait(func(): return plugin.bridge.probe_connected())
	_check("the developer's run: game.state started_by developer, probe connected", up and runs[-1]["started_by"] == "developer"
		and not runs[-1].has("session_id"), runs[-1])
	r = await _tool("runtime.inspect", {"node_path": ".", "properties": ["speed"]})
	_check("the AI can read the developer's run", r.get("ok", false), r)
	r = await _tool("game.stop", {})
	_check("game.stop refuses to stop the developer's run", not r.get("ok", false) and r.get("gf_code") == "POLICY_DENIED"
		and plugin.bridge.running(), r)
	EditorInterface.stop_playing_scene()
	await _wait(func(): return not plugin.bridge.running(), 10.0)
	ProbeControl.remove(plugin)


# ---- step 5: the runtime panel (G6-2) ------------------------------------------------------------------
func _panel() -> void:
	var gui := OS.get_environment("GODOTFORGE_TEST_M6_CAPTURE") == "1"
	var panel = plugin.runtime_panel
	ProbeControl.install(plugin)
	EditorInterface.play_custom_scene(SCENE)
	var up := await _wait(func(): return plugin.bridge.probe_connected())
	await plugin.get_tree().process_frame
	_check("panel: the developer's run, probe connected", up and panel.text().contains("开发者启动") and panel.text().contains("探针已连接"),
		panel.text().left(200))
	var r := await _tool("runtime.set_temp", {"node_path": ".", "property": "speed", "value": {"type": "float", "value": 400.0}})
	var tid := str(r.get("result", {}).get("temp_id", ""))
	_check("panel: the AI's temporary change is listed (old -> new) with 撤销 and 保留", r.get("ok", false) and panel.temps.size() == 1
		and panel.text().contains("speed：200.0 → 400.0") and panel.text().contains("保留（写回场景）"), panel.text().left(300))
	r = await _tool("runtime.inject_input", {"steps": [{"do": "press", "keys": ["Right"], "frames": 20}],
		"sample": {"targets": [{"node_path": ".", "property": "position", "component": "x"},
			{"node_path": ".", "property": "speed"}], "hz": 60, "seconds": 0.4}})
	await plugin.get_tree().process_frame
	_check("panel: the AI's sampling is drawn, one chart per property", r.get("ok", false) and panel.chart_count() == 2
		and panel.series_title.contains("按键并采样"), {"charts": panel.chart_count(), "title": panel.series_title})
	_check("撤销 in the panel", panel.press_revert(tid))
	await _wait(func(): return panel.temps[0]["state"] == "reverted", 10.0)
	var back := await _tool("runtime.inspect", {"node_path": ".", "properties": ["speed"]})
	_check("撤销: the game is back to 200, the row says so", panel.temps[0]["state"] == "reverted" and back.get("ok", false)
		and back["result"]["node"]["properties"]["speed"]["value"] == 200.0 and panel.text().contains("（已撤销）"))
	r = await _tool("runtime.set_temp", {"node_path": ".", "property": "speed", "value": {"type": "float", "value": 350.0}})
	var tid2 := str(r.get("result", {}).get("temp_id", ""))
	_check("保留 asks first: which scene, which node, old -> new, Ctrl+Z", panel.press_keep(tid2) and panel.keep_confirm.visible
		and panel.keep_confirm.dialog_text.contains(SCENE) and panel.keep_confirm.dialog_text.contains("从 200.0 改为 350.0")
		and panel.keep_confirm.dialog_text.contains("Ctrl+Z"), panel.keep_confirm.dialog_text)
	panel.keep_confirm.get_ok_button().pressed.emit()
	var kept := await _wait(func(): return panel.temps[-1]["state"] == "kept", 10.0)
	var root: Node = null
	for s in EditorInterface.get_open_scene_roots():
		if s.scene_file_path == SCENE:
			root = s
	var ur: EditorUndoRedoManager = plugin.get_undo_redo()
	if root != null and EditorInterface.get_edited_scene_root() != root:
		EditorInterface.open_scene_from_path(SCENE)   # a scene's own history is read while it is the current scene
		for i in 5:
			await plugin.get_tree().process_frame
	var hist := ur.get_history_undo_redo(ur.get_object_history_id(root)) if root != null else null
	_check("写回场景: the scene's node now has speed 350, as one Undo entry", kept and root != null and root.get("speed") == 350.0
		and hist != null and hist.get_current_action_name().contains("保留运行时调参"),
		{"kept": kept, "speed": root.get("speed") if root != null else null, "undo": hist.get_current_action_name() if hist != null else null})
	var on_disk := FileAccess.get_file_as_string(SCENE)
	_check("nothing reached the file before the developer saves", not on_disk.contains("speed = 350"))
	if gui:
		panel._capture_btn.pressed.emit()
		var shot := await _wait(func(): return panel.capture != null, 15.0)
		_check("截图 in the panel (the developer's own, not sent to any model)", shot)
	EditorInterface.stop_playing_scene()
	await _wait(func(): return not plugin.bridge.running(), 10.0)
	await plugin.get_tree().process_frame
	_check("the run ended: the panel says so; the temporary change in effect is marked ended", panel.text().contains("没有正在运行的游戏"),
		panel.text().left(200))
	ProbeControl.remove(plugin)

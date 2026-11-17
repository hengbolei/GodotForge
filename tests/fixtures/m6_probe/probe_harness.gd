extends SceneTree
## M6 step 2: drives the GodotForge probe without an editor (tests/runtime/test_probe.py). The probe is added to the
## running game with a test transport instead of EngineDebugger; the requests and replies are the same dictionaries
## the DebuggerBridge exchanges with it (schemas/v2/probe.json). The project is a copy of tests/fixtures/m5_runner
## (the WASD square, speed 300) with the probe at res://addons/godotforge/probe/godotforge_probe.gd.
##   godot --headless --path <copy> --script res://probe_harness.gd -- --report=<path>

const PROBE := "res://addons/godotforge/probe/godotforge_probe.gd"

var out := {"checks": {}, "messages": []}
var inbox: Array = []
var probe: Node


func _initialize() -> void:
	_run.call_deferred()


func _send(name: String, data: Dictionary) -> void:
	inbox.append({"name": name, "data": data})
	out["messages"].append(name)


func _ask(name: String, req: Dictionary, timeout_frames := 600) -> Dictionary:
	"""Send a request, wait for its reply (chunks collected on the way)."""
	var id: int = req.get("id", randi() % 100000)
	req["id"] = id
	probe.handle(name, req)
	var chunks: Array = []
	for i in timeout_frames:
		for m in inbox:
			if m["name"] == "chunk" and int(m["data"]["id"]) == id:
				chunks.append(m["data"])
		inbox = inbox.filter(func(m): return not (m["name"] == "chunk" and int(m["data"]["id"]) == id))
		for m in inbox:
			if m["name"] == "reply" and int(m["data"]["id"]) == id:
				inbox.erase(m)
				var r: Dictionary = m["data"]
				r["chunks"] = chunks.size()
				return r
		await physics_frame
	return {"id": id, "ok": false, "error": "timeout"}


func _check(name: String, ok: bool, detail = null) -> void:
	out["checks"][name] = {"ok": ok, "detail": detail}


func _run() -> void:
	var report := ""
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--report="):
			report = a.substr(9)
	var script: Script = load(PROBE)
	# 1. outside a debug run the probe removes itself and says nothing
	var idle: Node = script.new()
	root.add_child(idle)
	await process_frame
	_check("gate: outside an editor debug run the probe frees itself and sends nothing",
		not is_instance_valid(idle) or idle.is_queued_for_deletion())
	# the game: the WASD square as the current scene
	change_scene_to_file("res://scenes/player.tscn")
	for i in 5:
		await physics_frame
	probe = script.new()
	probe.name = "GodotForgeProbe"
	probe.transport = _send
	root.add_child(probe)
	await process_frame
	var hello: Array = inbox.filter(func(m): return m["name"] == "hello")
	_check("hello: version and scene", hello.size() == 1 and hello[0]["data"]["probe_version"] == 1
		and hello[0]["data"]["scene"] == "res://scenes/player.tscn", hello)
	inbox.clear()

	var r := await _ask("inspect", {"node_path": ".", "depth": 1})
	var props: Dictionary = r.get("result", {}).get("node", {}).get("properties", {})
	_check("inspect: the exported speed, position and velocity; the children", r["ok"] and props.get("speed", {}).get("value") == 300.0
		and props.has("position") and props.has("velocity")
		and r["result"]["children"].any(func(c): return c["path"] == "Shape"), r)
	r = await _ask("inspect", {"node_path": "Nope"})
	_check("inspect: a missing node is an error", not r["ok"] and str(r.get("error", "")).contains("Nope"), r)

	# 2. input and sampling: D held 30 frames at 60 Hz, sampled at 60 Hz for half a second
	var steps := [{"do": "press", "keys": ["D"], "frames": 30}]
	var sample := {"targets": [{"node_path": ".", "property": "position", "component": "x"},
		{"node_path": ".", "property": "velocity", "component": "x"}, {"node_path": ".", "property": "speed"},
		{"node_path": "Missing", "property": "position", "component": "x"}], "hz": 60, "seconds": 0.5}
	r = await _ask("inject_input", {"steps": steps, "sample": sample})
	var s: Array = r.get("result", {}).get("series", [])
	var moved := float(s[0]["last"]) - float(s[0]["first"]) if s.size() > 0 and s[0]["first"] != null else 0.0
	_check("inject_input + sample: 30 samples, the square moves about speed x 0.5, velocity.x reaches 300",
		r["ok"] and s[0]["values"].size() == 30 and absf(moved - 145.0) < 10.0 and s[1]["max"] == 300.0
		and s[2]["mean"] == 300.0, {"moved": moved, "n": s[0]["values"].size() if s.size() > 0 else 0, "v": s[1] if s.size() > 1 else null})
	_check("sample: a missing node gives nulls and an error, not a failure", s.size() == 4 and s[3]["values"].all(func(v): return v == null)
		and s[3].has("error"))
	r = await _ask("sample", {"targets": [{"node_path": ".", "property": "velocity", "component": "x"}], "hz": 30, "seconds": 0.3})
	_check("sample alone (no input): the keys were released, the square stands still", r["ok"]
		and r["result"]["series"][0]["max"] == 0.0 and r["result"]["series"][0]["values"].size() == 9, r.get("result"))

	# 3. one job at a time; unknown keys and steps are refused
	probe.handle("sample", {"id": 901, "targets": [{"node_path": ".", "property": "position", "component": "x"}], "hz": 30, "seconds": 0.5})
	r = await _ask("sample", {"targets": [{"node_path": ".", "property": "position", "component": "x"}], "hz": 30, "seconds": 0.2})
	_check("one job at a time", not r["ok"] and str(r.get("error", "")).contains("还没有结束"), r)
	for i in 40:
		await physics_frame
	inbox.clear()
	r = await _ask("inject_input", {"steps": [{"do": "press", "keys": ["NoSuchKey"], "frames": 2}]})
	_check("unknown key refused", not r["ok"], r)
	r = await _ask("inject_input", {"steps": [{"do": "eval", "code": "get_tree().quit()"}]})
	_check("unknown step kind refused (no code path)", not r["ok"], r)

	# 4. temporary changes: speed 600 for this run, then reverted
	r = await _ask("set_temp", {"node_path": ".", "property": "speed", "value": {"type": "float", "value": 600.0}})
	var temp_id := str(r.get("result", {}).get("temp_id", ""))
	_check("set_temp: old and new values, a temp id", r["ok"] and r["result"]["old"]["value"] == 300.0
		and r["result"]["new"]["value"] == 600.0 and temp_id.begins_with("temp-"), r)
	r = await _ask("inject_input", {"steps": steps, "sample": {"targets": [{"node_path": ".", "property": "velocity", "component": "x"}], "hz": 60, "seconds": 0.5}})
	_check("the temporary speed takes effect", r["ok"] and r["result"]["series"][0]["max"] == 600.0, r.get("result"))
	await _ask("set_temp", {"node_path": ".", "property": "speed", "value": {"type": "int", "value": 450}})
	r = await _ask("revert_temp", {})
	var speed_now = current_scene.get("speed")
	_check("revert_temp: every change undone, newest first, back to the original", r["ok"] and r["result"]["reverted"].size() == 2
		and speed_now == 300.0, {"reply": r, "speed": speed_now})
	r = await _ask("set_temp", {"node_path": ".", "property": "speed", "value": {"type": "String", "value": "fast"}})
	var r2 := await _ask("set_temp", {"node_path": ".", "property": "sped", "value": {"type": "float", "value": 1.0}})
	var r3 := await _ask("set_temp", {"node_path": "Shape", "property": "shape", "value": {"type": "Resource", "class": "CircleShape2D"}})
	_check("set_temp refuses a wrong type, an unknown property and a new resource", not r["ok"] and not r2["ok"] and not r3["ok"],
		[r.get("error"), r2.get("error"), r3.get("error")])

	# 5. pause and step
	r = await _ask("pause", {"paused": true})
	var x0: float = current_scene.position.x
	for i in 10:
		await physics_frame
	_check("pause: the game stops", r["ok"] and paused and current_scene.position.x == x0)
	r = await _ask("step", {"frames": 5})
	_check("step: runs 5 frames and pauses again", r["ok"] and paused, r)
	await _ask("pause", {"paused": false})

	# 6. screenshot: a headless run has no picture - an honest error
	r = await _ask("capture", {"max_width": 320})
	_check("capture without a picture (headless) is an error, not an empty image", not r["ok"] and str(r.get("error", "")).contains("无法截图"), r)
	r = await _ask("frobnicate", {})
	_check("unknown request refused", not r["ok"], r)

	var f := FileAccess.open(report, FileAccess.WRITE)
	f.store_string(JSON.stringify(out, " "))
	f.close()
	quit(0)

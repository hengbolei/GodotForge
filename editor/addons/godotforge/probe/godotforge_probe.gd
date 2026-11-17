extends Node
## GodotForge debug probe (M6, PERIPHERALS P3, ADR-0006): runs inside the game, registered as the autoload
## "GodotForgeProbe" while the GodotForge plugin is enabled. It works ONLY in a debug run started from the editor
## (EngineDebugger.is_active()); anywhere else - an exported game, a run from the command line - it removes itself
## at once and does nothing.
##
## It answers the editor's DebuggerBridge over EngineDebugger: messages "godotforge:<name>" with one Dictionary
## (schemas/v2/probe.json). It reads the running game (inspect, sample), acts on it when asked (inject_input,
## set_temp, pause, step) and takes screenshots (capture). It never writes to disk: a temporary change lives only in
## this run, and writing it back is a normal reviewed edit in the editor.
##
## This file is self-contained on purpose: it must load without the rest of the plugin (an export, or a project
## opened without GodotForge), so nothing here preloads or references other GodotForge files.

const PROBE_VERSION := 1
const PREFIX := "godotforge"
const CHUNK := 262144                 # bytes per chunk of a large payload (base64 grows it by 4/3)
const MAX_SAMPLES := 2400
const COMPONENTS := ["x", "y", "z", "w"]
const DEFAULT_PROPS := ["position", "rotation", "scale", "velocity", "visible", "global_position"]

## Where replies go: EngineDebugger in a debug run; a test harness can set its own Callable(name, Dictionary).
var transport := Callable()
var temp: Dictionary = {}             # temp_id -> {node: WeakRef, property, old}
var _temp_seq := 0
var _job: Dictionary = {}             # the running sample / input job (one at a time)
var _held: Array = []                 # keycodes held by the current press step
var _step_left := 0                   # physics frames still to run before pausing again (step)


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS   # answers while the game is paused
	if not transport.is_valid():
		if not EngineDebugger.is_active():
			queue_free()                      # not a debug run from the editor: do nothing at all
			return
		EngineDebugger.register_message_capture(PREFIX, _on_debugger_message)
		transport = func(name: String, data: Dictionary) -> void:
			EngineDebugger.send_message("%s:%s" % [PREFIX, name], [data])
	var scene := get_tree().current_scene
	_send("hello", {"probe_version": PROBE_VERSION, "engine": str(Engine.get_version_info().get("string", "")),
		"scene": scene.scene_file_path if scene != null else ""})


func _exit_tree() -> void:
	if EngineDebugger.is_active() and EngineDebugger.has_capture(PREFIX):
		EngineDebugger.unregister_message_capture(PREFIX)


func _on_debugger_message(message: String, data: Array) -> bool:
	var name := message.trim_prefix(PREFIX + ":")
	var req = data[0] if data.size() > 0 else {}
	handle(name, req if typeof(req) == TYPE_DICTIONARY else {})
	return true


func _send(name: String, data: Dictionary) -> void:
	if transport.is_valid():
		transport.call(name, data)


func _reply(id: int, result) -> void:
	_send("reply", {"id": id, "ok": true, "result": result})


func _fail(id: int, message: String) -> void:
	_send("reply", {"id": id, "ok": false, "error": message.left(1000)})


# ---- requests ------------------------------------------------------------------------------------------
func handle(name: String, req: Dictionary) -> void:
	var id := int(req.get("id", 0))
	match name:
		"inspect":
			_inspect(id, req)
		"sample":
			_start_job(id, req.get("steps", []), req)
		"inject_input":
			_start_job(id, req.get("steps", []), req.get("sample", {}) if typeof(req.get("sample")) == TYPE_DICTIONARY else {})
		"capture":
			_capture(id, req)
		"set_temp":
			_set_temp(id, req)
		"revert_temp":
			_revert_temp(id, req)
		"pause":
			get_tree().paused = bool(req.get("paused", true))
			_reply(id, {"paused": get_tree().paused})
		"step":
			if not get_tree().paused:
				_fail(id, "游戏没有暂停")
				return
			_step_left = clampi(int(req.get("frames", 1)), 1, 600)
			get_tree().paused = false
			_job = {"id": id, "kind": "step"}
		_:
			_fail(id, "未知的请求：%s" % name.left(32))


func _scene_node(path: String) -> Node:
	var scene := get_tree().current_scene
	if scene == null:
		return null
	return scene if path in ["", "."] else scene.get_node_or_null(NodePath(path))


func _has_property(o: Object, prop: String) -> bool:
	for p in o.get_property_list():
		if p["name"] == prop:
			return true
	return false


func _inspect(id: int, req: Dictionary) -> void:
	var path := str(req.get("node_path", "."))
	var node := _scene_node(path)
	if node == null:
		_fail(id, "运行中的游戏里没有节点 %s" % path.left(200))
		return
	var names: Array = req.get("properties", []) if typeof(req.get("properties")) == TYPE_ARRAY else []
	if names.is_empty():
		for p in node.get_property_list():
			if int(p["usage"]) & PROPERTY_USAGE_SCRIPT_VARIABLE and int(p["usage"]) & PROPERTY_USAGE_STORAGE:
				names.append(p["name"])
		for d in DEFAULT_PROPS:
			if _has_property(node, d) and not d in names:
				names.append(d)
	var props := {}
	for n in names.slice(0, 64):
		if _has_property(node, str(n)):
			props[str(n)] = encode(node.get(str(n)))
	var scene := get_tree().current_scene
	var out := {"frame": Engine.get_physics_frames(),
		"node": {"path": "." if node == scene else str(scene.get_path_to(node)), "type": node.get_class(),
			"script": node.get_script().resource_path if node.get_script() != null else "", "properties": props},
		"children": []}
	var depth := clampi(int(req.get("depth", 1)), 0, 3)
	var queue: Array = [[node, 0]]
	while not queue.is_empty() and out["children"].size() < 200:
		var item: Array = queue.pop_front()
		if item[1] >= depth:
			continue
		for c in (item[0] as Node).get_children():
			if c == self:
				continue
			out["children"].append({"path": str(scene.get_path_to(c)), "type": c.get_class()})
			queue.append([c, item[1] + 1])
	_reply(id, out)


# ---- sampling and input: one job, driven by physics frames ------------------------------------------------
func _start_job(id: int, steps, sample: Dictionary) -> void:
	if not _job.is_empty():
		_fail(id, "上一个采样或输入还没有结束")
		return
	if typeof(steps) != TYPE_ARRAY:
		steps = []
	for s in steps:
		if typeof(s) != TYPE_DICTIONARY or not str(s.get("do", "")) in ["wait", "press"]:
			_fail(id, "未知的输入步骤")
			return
		if s["do"] == "press":
			for k in s.get("keys", []):
				if OS.find_keycode_from_string(str(k)) == KEY_NONE:
					_fail(id, "未知按键：%s" % str(k).left(24))
					return
	var targets: Array = sample.get("targets", []) if typeof(sample.get("targets")) == TYPE_ARRAY else []
	var hz := clampi(int(sample.get("hz", 30)), 5, 120)
	var seconds := clampf(float(sample.get("seconds", 2.0)), 0.1, 20.0)
	var tps := Engine.physics_ticks_per_second
	_job = {"id": id, "kind": "run", "steps": steps.duplicate(true), "si": 0, "left": -1,
		"targets": targets.slice(0, 8), "series": [], "every": maxi(1, int(round(float(tps) / hz))),
		"hz": float(tps) / maxi(1, int(round(float(tps) / hz))), "total": int(ceil(seconds * tps)) if not targets.is_empty() else 0,
		"tick": 0, "frames": 0, "truncated": false}
	for t in _job["targets"]:
		_job["series"].append({"node_path": str(t.get("node_path", ".")), "property": str(t.get("property", "")),
			"component": str(t.get("component", "")), "values": []})
	if _job["total"] == 0 and steps.is_empty():
		_job = {}
		_fail(id, "没有要采样的属性，也没有输入步骤")


func _physics_process(_delta: float) -> void:
	if _job.is_empty():
		return
	if _job["kind"] == "step":
		_step_left -= 1
		if _step_left <= 0:
			get_tree().paused = true
			var id: int = _job["id"]
			_job = {}
			_reply(id, {"paused": true, "frame": Engine.get_physics_frames()})
		return
	_advance_input()
	if _job["total"] > 0 and _job["tick"] < _job["total"]:
		if _job["tick"] % int(_job["every"]) == 0:
			for s in _job["series"]:
				if s["values"].size() < MAX_SAMPLES:
					s["values"].append(_read_number(s))
				else:
					_job["truncated"] = true
		_job["tick"] += 1
	_job["frames"] += 1
	var input_done: bool = _job["si"] >= _job["steps"].size()
	var sample_done: bool = _job["tick"] >= _job["total"]
	if input_done and sample_done:
		_finish_job()


func _advance_input() -> void:
	var steps: Array = _job["steps"]
	while _job["si"] < steps.size():
		var s: Dictionary = steps[_job["si"]]
		if _job["left"] < 0:
			_job["left"] = clampi(int(s.get("frames", 1)), 1, 600)
			if s["do"] == "press":
				for k in s.get("keys", []):
					var code := OS.find_keycode_from_string(str(k))
					_key(code, true)
					_held.append(code)
		if _job["left"] > 0:
			_job["left"] -= 1
			return
		_release_held()
		_job["left"] = -1
		_job["si"] += 1


func _finish_job() -> void:
	_release_held()
	var id: int = _job["id"]
	var series: Array = []
	for s in _job["series"]:
		var nums: Array = s["values"].filter(func(v): return typeof(v) in [TYPE_INT, TYPE_FLOAT])
		var out := {"node_path": s["node_path"], "property": s["property"], "values": s["values"]}
		if not str(s["component"]).is_empty():
			out["component"] = s["component"]
		if nums.is_empty():
			out.merge({"min": null, "max": null, "mean": null, "first": null, "last": null})
			out["error"] = "节点或属性不存在，或不是数值（向量需要指定分量）"
		else:
			var total := 0.0
			for v in nums:
				total += float(v)
			out.merge({"min": nums.min(), "max": nums.max(), "mean": total / nums.size(), "first": nums[0], "last": nums[-1]})
		series.append(out)
	var result := {"hz": _job["hz"], "seconds": float(_job["tick"]) / Engine.physics_ticks_per_second,
		"frames": _job["frames"], "series": series, "truncated": _job["truncated"]}
	_job = {}
	_reply(id, result)


func _read_number(s: Dictionary):
	var node := _scene_node(s["node_path"])
	if node == null or not _has_property(node, s["property"]):
		return null
	var v = node.get(s["property"])
	var comp := str(s["component"])
	if comp == "length" and (v is Vector2 or v is Vector3):
		return snappedf(v.length(), 0.0001)
	if comp in COMPONENTS and (v is Vector2 or v is Vector3 or v is Vector4):
		var i := COMPONENTS.find(comp)
		if (v is Vector2 and i > 1) or (v is Vector3 and i > 2):
			return null
		return snappedf(v[i], 0.0001)
	if typeof(v) in [TYPE_INT, TYPE_FLOAT]:
		return snappedf(float(v), 0.0001) if typeof(v) == TYPE_FLOAT else v
	if typeof(v) == TYPE_BOOL:
		return 1 if v else 0
	return null


func _key(code: int, pressed: bool) -> void:
	var ev := InputEventKey.new()
	ev.keycode = code
	ev.physical_keycode = code
	ev.key_label = code
	ev.pressed = pressed
	Input.parse_input_event(ev)
	Input.flush_buffered_events()


func _release_held() -> void:
	for code in _held:
		_key(code, false)
	_held.clear()


# ---- screenshot ------------------------------------------------------------------------------------------
func _capture(id: int, req: Dictionary) -> void:
	if DisplayServer.get_name() == "headless":
		_fail(id, "无法截图：没有画面（无头运行）")   # nothing is drawn: waiting for a frame would never end
		return
	await RenderingServer.frame_post_draw
	var tex := get_viewport().get_texture()
	var img: Image = tex.get_image() if tex != null else null
	if img == null or img.is_empty():
		_fail(id, "无法截图：没有画面（例如无头运行）")
		return
	var max_w := clampi(int(req.get("max_width", 960)), 64, 1920)
	if img.get_width() > max_w:
		img.resize(max_w, int(round(float(img.get_height()) * max_w / img.get_width())), Image.INTERPOLATE_BILINEAR)
	var png := img.save_png_to_buffer()
	var count := maxi(1, int(ceil(float(png.size()) / CHUNK)))
	for i in count:
		_send("chunk", {"id": id, "index": i, "count": count,
			"data_base64": Marshalls.raw_to_base64(png.slice(i * CHUNK, mini(png.size(), (i + 1) * CHUNK)))})
	_reply(id, {"width": img.get_width(), "height": img.get_height(), "bytes": png.size(), "mime": "image/png"})


# ---- temporary changes (this run only; never written to disk) ---------------------------------------------
func _set_temp(id: int, req: Dictionary) -> void:
	var path := str(req.get("node_path", "."))
	var node := _scene_node(path)
	var prop := str(req.get("property", ""))
	if node == null:
		_fail(id, "运行中的游戏里没有节点 %s" % path.left(200))
		return
	if not _has_property(node, prop):
		_fail(id, "%s 没有属性 %s" % [node.get_class(), prop.left(128)])
		return
	var d := decode(req.get("value"))
	if not d["ok"]:
		_fail(id, d["message"])
		return
	var old = node.get(prop)
	var value = d["value"]
	if old != null and typeof(old) != typeof(value):
		if typeof(old) == TYPE_FLOAT and typeof(value) == TYPE_INT:
			value = float(value)
		else:
			_fail(id, "%s 的类型应为 %s" % [prop, type_string(typeof(old))])
			return
	node.set(prop, value)
	_temp_seq += 1
	var temp_id := "temp-%d" % _temp_seq
	temp[temp_id] = {"node": weakref(node), "property": prop, "old": old}
	_reply(id, {"temp_id": temp_id, "node_path": path, "property": prop, "old": encode(old), "new": encode(node.get(prop))})


func _revert_temp(id: int, req: Dictionary) -> void:
	var ids: Array = [str(req["temp_id"])] if req.has("temp_id") else temp.keys()
	ids.reverse()                          # newest first: several changes of one property end at the original
	var done: Array = []
	for t in ids:
		if not temp.has(t):
			continue
		var rec: Dictionary = temp[t]
		var node = rec["node"].get_ref()
		if node != null:
			node.set(rec["property"], rec["old"])
		temp.erase(t)
		done.append(t)
	_reply(id, {"reverted": done})


# ---- values (the same typed JSON as the editor tools; copied, the probe stands alone) -----------------------
static func decode(v) -> Dictionary:
	if typeof(v) != TYPE_DICTIONARY or not v.has("type"):
		return {"ok": false, "message": "值必须是带类型的对象 {type: ...}"}
	match str(v["type"]):
		"Vector2":
			return {"ok": true, "value": Vector2(float(v.get("x", 0)), float(v.get("y", 0)))}
		"Color":
			return {"ok": true, "value": Color(float(v.get("r", 0)), float(v.get("g", 0)), float(v.get("b", 0)), float(v.get("a", 1)))}
		"int":
			return {"ok": true, "value": int(v.get("value", 0))}
		"float":
			return {"ok": true, "value": float(v.get("value", 0.0))}
		"bool":
			return {"ok": true, "value": bool(v.get("value", false))}
		"String":
			return {"ok": true, "value": str(v.get("value", ""))}
	return {"ok": false, "message": "临时修改不支持这种值：%s" % str(v["type"])}


static func encode(v):
	match typeof(v):
		TYPE_NIL:
			return null
		TYPE_BOOL:
			return {"type": "bool", "value": v}
		TYPE_INT:
			return {"type": "int", "value": v}
		TYPE_FLOAT:
			return {"type": "float", "value": v}
		TYPE_STRING, TYPE_STRING_NAME:
			return {"type": "String", "value": str(v)}
		TYPE_VECTOR2:
			return {"type": "Vector2", "x": v.x, "y": v.y}
		TYPE_COLOR:
			return {"type": "Color", "r": v.r, "g": v.g, "b": v.b, "a": v.a}
		TYPE_OBJECT:
			if v == null:
				return null
			return {"type": "Object", "class": v.get_class(), "path": v.resource_path if v is Resource else ""}
	return {"type": type_string(typeof(v)), "repr": var_to_str(v).left(500)}

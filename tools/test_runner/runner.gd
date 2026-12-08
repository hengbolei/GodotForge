extends SceneTree
## GodotForge test driver (M5, DESIGN 10.4, PERIPHERALS P4).
##
## Runs confirmed declarative test plans (schemas/v2/common.json#/$defs/TestPlan) in a validation copy of the
## project. It only ever exists in that copy (res://godotforge_tests/), never in the developer's project or an
## export, and the model can change neither this file nor a confirmed plan. A plan is data: there is no step
## that runs code.
##
##   godot --headless --fixed-fps <fps> --path <copy> --script res://godotforge_tests/runner.gd -- \
##         --plan=<abs path to {"tests": [TestPlan, ...]}> --report=<abs path>
##
## Timing: everything is counted in physics ticks at the plan's fixed rate, so results do not depend on how fast
## the machine is. The driver acts at the start of a tick, before the scene's nodes process it:
##   wait N   - the scene processes N ticks
##   press K N - keys go down, the scene processes N ticks with them held, then they are released
##   record / assert - read the scene between ticks (no tick passes)
## Keys are real InputEventKey events through Input.parse_input_event, so the project's InputMap is what is
## tested; calling a movement method directly would prove nothing about the keyboard.
##
## Each test gets a fresh instance of its scene, its own seed and physics rate, and all input released before
## and after. Engine errors raised while a test runs (script errors with their real file and line) are captured
## and make that test an error even when its assertions held.
##
## L2 check mode (--check=<abs path to {"paths": [res://...]}> instead of --plan): load each listed script, scene
## and resource once and record the engine errors each one raised (parse errors, missing dependencies). Nothing is
## instantiated, so only script loading itself runs project code (static initialisers).
##
## Output: the report is written to <report>.tmp and renamed into place as the very last thing, with
## "complete": true; then GODOTFORGE_RUNNER_DONE is printed. A report that is missing, unreadable or not complete
## means the run did not finish, whatever the exit code says (R-10).

const RUNNER_VERSION := 1
const DONE_MARKER := "GODOTFORGE_RUNNER_DONE"
const MAX_ERRORS := 200
const COMPONENTS := ["x", "y", "z", "w"]


class ErrorLog extends Logger:
	const KINDS := ["engine_error", "warning", "script_error", "shader_error"]
	var mutex := Mutex.new()
	var records: Array = []

	func _log_message(_message: String, _error: bool) -> void:
		pass

	func _log_error(function: String, file: String, line: int, code: String, rationale: String,
			_editor_notify: bool, error_type: int, script_backtraces: Array[ScriptBacktrace]) -> void:
		# Script errors (parse errors among them) already name the script and line. For other errors, use the
		# innermost script frame that is the project's code, never the runner (it only called into the project).
		if not file.begins_with("res://"):
			for bt in script_backtraces:
				if bt == null:
					continue
				for i in bt.get_frame_count():
					if bt.get_frame_file(i).begins_with("res://godotforge_tests/"):
						continue
					file = bt.get_frame_file(i)
					line = bt.get_frame_line(i)
					function = bt.get_frame_function(i)
					break
				break
		var rec := {"kind": KINDS[error_type] if error_type >= 0 and error_type < KINDS.size() else "engine_error",
			"message": (rationale if not rationale.is_empty() else code).left(2000),
			"file": file, "line": line, "function": function}
		mutex.lock()
		if records.size() < MAX_ERRORS:
			records.append(rec)
		mutex.unlock()

	func count() -> int:
		mutex.lock()
		var n := records.size()
		mutex.unlock()
		return n

	func since(start: int) -> Array:
		mutex.lock()
		var out := records.slice(start).duplicate(true)
		mutex.unlock()
		return out


var _log := ErrorLog.new()
var _report_path := ""
var _report := {}
var _tests: Array = []
var _ti := -1                 # current test
var _phase := "next"          # next -> setup -> instantiate -> steps -> (next | finish)
var _scene: Node = null
var _steps: Array = []
var _si := 0                  # current step
var _left := 0                # ticks left in the current timed step (-1: not started)
var _held: Array = []         # keycodes held by the current press step
var _recorded := {}
var _watch := {}              # numeric values the test asserts on: their range over the test, for failure messages
var _frame := 0               # ticks the current test's scene has processed
var _result := {}
var _errors_at := 0
var _started_ms := 0
var _deadline_ms := 0
var _ticks := 0
var _finished := false


func _initialize() -> void:
	OS.add_logger(_log)
	var args := {}
	for a in OS.get_cmdline_user_args():
		var i: int = a.find("=")
		if a.begins_with("--") and i > 2:
			args[a.substr(2, i - 2)] = a.substr(i + 1)
	_report_path = args.get("report", "")
	_report = {"runner": "godotforge-runner", "runner_version": RUNNER_VERSION, "complete": false,
		"engine": Engine.get_version_info().get("string", ""), "plan_sha256": "", "tests": [], "errors": []}
	if _report_path.is_empty():
		printerr("runner: --report=<path> is required")
		_finished = true
		quit(2)
		return
	if args.has("check"):
		_check(str(args["check"]))
		return
	var plan_path: String = args.get("plan", "")
	var text := FileAccess.get_file_as_string(plan_path) if not plan_path.is_empty() else ""
	if text.is_empty():
		_fail_run("测试计划文件不存在或为空")
		return
	_report["plan_sha256"] = FileAccess.get_sha256(plan_path)
	var plan = JSON.parse_string(text)
	if typeof(plan) != TYPE_DICTIONARY or typeof(plan.get("tests")) != TYPE_ARRAY or plan["tests"].is_empty():
		_fail_run("测试计划格式不对：需要 {\"tests\": [...]}")
		return
	_tests = plan["tests"]


func _physics_process(_delta: float) -> bool:
	if _finished:
		return true
	_ticks += 1
	match _phase:
		"next":
			_ti += 1
			if _ti >= _tests.size():
				_finish()
				return true
			_begin_test(_tests[_ti])
		"setup":
			# The physics rate set in _begin_test takes effect from this tick on.
			_instantiate()
		"steps":
			if Time.get_ticks_msec() > _deadline_ms:
				_end_test("error", "测试超时（%d 秒）" % int(_tests[_ti].get("timeout_s", 30)))
			else:
				_run_steps()
	return false


func _finalize() -> void:
	if not _finished:
		_finish()


# ---- one test ---------------------------------------------------------------------------------------
func _begin_test(t) -> void:
	_release_all()
	_recorded = {}
	_watch = {}
	_frame = 0
	_steps = []
	_si = 0
	_left = -1
	_scene = null
	_started_ms = Time.get_ticks_msec()
	_errors_at = _log.count()
	if typeof(t) != TYPE_DICTIONARY:
		_result = {"test_id": "", "level": "L4", "status": "error", "assertions": [], "message": "测试不是对象"}
		_store_result()
		return
	_result = {"test_id": str(t.get("test_id", "")), "title": str(t.get("title", "")), "level": "L4",
		"status": "passed", "assertions": []}
	_steps = t.get("steps", []) if typeof(t.get("steps")) == TYPE_ARRAY else []
	_deadline_ms = _started_ms + 1000 * clampi(int(t.get("timeout_s", 30)), 1, 120)
	Engine.physics_ticks_per_second = clampi(int(t.get("physics_fps", 60)), 10, 240)
	Engine.time_scale = 1.0
	seed(int(t.get("seed", 0)))
	_phase = "setup"


func _instantiate() -> void:
	var t: Dictionary = _tests[_ti]
	var path := str(t.get("scene", ""))
	var packed = ResourceLoader.load(path, "PackedScene") if path.begins_with("res://") and ResourceLoader.exists(path) else null
	if packed == null or not packed is PackedScene:
		_end_test("error", "无法加载场景 %s" % path)
		return
	_scene = packed.instantiate()
	if _scene == null:
		_end_test("error", "无法实例化场景 %s" % path)
		return
	root.add_child(_scene)
	current_scene = _scene
	# A script that fails to parse still leaves a loadable scene (the node without its script); testing that
	# would only produce misleading assertion failures. Any engine error while loading ends the test here.
	var fatal := _log.since(_errors_at).filter(func(e): return e["kind"] != "warning")
	if not fatal.is_empty():
		_end_test("error", "加载场景时出错：%s:%d %s" % [fatal[0]["file"], fatal[0]["line"], fatal[0]["message"].left(300)])
		return
	_phase = "steps"


func _run_steps() -> void:
	_observe()
	while _si < _steps.size():
		var s = _steps[_si]
		var kind := str(s.get("do", "")) if typeof(s) == TYPE_DICTIONARY else ""
		match kind:
			"wait", "press":
				if _left < 0:  # starting
					_left = clampi(int(s.get("frames", 1)), 1, 3600)
					if kind == "press" and not _press(s.get("keys", [])):
						return
				if _left > 0:
					_left -= 1
					return  # the scene processes this tick
				if kind == "press":
					_release_held()
				_left = -1
				_si += 1
			"record":
				var v = _read(s)
				if v is String and v.begins_with("!"):
					_end_test("error", "记录 %s 失败：%s" % [s.get("name", ""), v.substr(1)])
					return
				_recorded[str(s.get("name", ""))] = v
				_si += 1
			"assert":
				_assert(s)
				_si += 1
			_:
				_end_test("error", "未知的步骤类型：%s" % kind.left(32))
				return
	_end_test("", "")


func _end_test(status: String, message: String) -> void:
	_release_all()
	var errs := _log.since(_errors_at)
	var fatal := errs.filter(func(e): return e["kind"] != "warning")
	if not status.is_empty():
		_result["status"] = status
	elif _result["assertions"].any(func(a): return a["status"] == "error"):
		_result["status"] = "error"
	elif _result["assertions"].any(func(a): return a["status"] == "failed"):
		_result["status"] = "failed"
	elif not fatal.is_empty():
		_result["status"] = "error"
		message = "运行中出现 %d 个引擎错误（首个：%s:%d %s）" % [fatal.size(), fatal[0]["file"], fatal[0]["line"], fatal[0]["message"].left(200)]
	if not message.is_empty():
		_result["message"] = message.left(2000)
	# A step that never ran is reported, not silently dropped (R-10).
	for i in range(_si, _steps.size()):
		var s = _steps[i]
		if typeof(s) == TYPE_DICTIONARY and s.get("do") == "assert":
			if not _result["assertions"].any(func(a): return a["id"] == str(s.get("id", ""))):
				_result["assertions"].append({"id": str(s.get("id", "")), "label": str(s.get("label", "")), "status": "blocked",
					"message": "测试提前结束，断言没有运行"})
	_store_result()
	if _scene != null:
		_scene.queue_free()
		_scene = null
	current_scene = null
	_phase = "next"


func _store_result() -> void:
	_result["duration_ms"] = Time.get_ticks_msec() - _started_ms
	_result["errors"] = _log.since(_errors_at)
	_report["tests"].append(_result)


# ---- input ------------------------------------------------------------------------------------------
func _press(keys) -> bool:
	var codes: Array = []
	for k in (keys if typeof(keys) == TYPE_ARRAY else []):
		var code := OS.find_keycode_from_string(str(k))
		if code == KEY_NONE:
			_end_test("error", "未知按键：%s" % str(k).left(24))
			return false
		codes.append(code)
	for code in codes:
		_key(code, true)
		_held.append(code)
	return true


func _release_held() -> void:
	for code in _held:
		_key(code, false)
	_held.clear()


func _release_all() -> void:
	_release_held()
	for action in InputMap.get_actions():
		Input.action_release(action)
	Input.flush_buffered_events()


func _key(code: int, pressed: bool) -> void:
	var ev := InputEventKey.new()
	ev.keycode = code
	ev.physical_keycode = code
	ev.key_label = code
	ev.pressed = pressed
	Input.parse_input_event(ev)
	Input.flush_buffered_events()


# ---- reading and asserting --------------------------------------------------------------------------
## The value, or a String starting with "!" saying why it could not be read.
func _read(ref) -> Variant:
	if _scene == null:
		return "!场景没有加载"
	var np := str(ref.get("node", "."))
	var node := _scene if np in ["", "."] else _scene.get_node_or_null(NodePath(np))
	if node == null:
		return "!找不到节点 %s" % np.left(200)
	var prop := str(ref.get("property", ""))
	if not prop in node:
		return "!节点 %s 没有属性 %s" % [np.left(200), prop.left(128)]
	var v = node.get(prop)
	if v is Callable:   # a method: the runner never calls anything named by the plan
		return "!%s 是方法，不是属性：断言只能读属性（可以让脚本把结果存进一个变量再读它）" % prop.left(128)
	return v


func _component(v: Variant, comp: String) -> Variant:
	if comp.is_empty():
		return v
	if comp == "length":
		return v.length() if v is Vector2 or v is Vector3 or v is Vector4 or v is Vector2i or v is Vector3i or v is Vector4i else "!%s 没有长度" % type_string(typeof(v))
	if v is Vector2 or v is Vector2i:
		return v[COMPONENTS.find(comp)] if comp in ["x", "y"] else "!Vector2 没有分量 %s" % comp
	if v is Vector3 or v is Vector3i:
		return v[COMPONENTS.find(comp)] if comp in ["x", "y", "z"] else "!Vector3 没有分量 %s" % comp
	if v is Vector4 or v is Vector4i or v is Quaternion:
		return v[COMPONENTS.find(comp)]
	return "!%s 没有分量 %s" % [type_string(typeof(v)), comp]


func _assert(s: Dictionary) -> void:
	var a := {"id": str(s.get("id", "")), "label": str(s.get("label", "")), "status": "passed"}
	var op := str(s.get("op", ""))
	var raw = _read(s)
	if op == "exists":
		if raw is String and raw.begins_with("!"):
			a["status"] = "failed"
			a["message"] = raw.substr(1)
		_result["assertions"].append(a)
		return
	var actual = _actual(s, raw)
	if actual is String and actual.begins_with("!"):
		_result["assertions"].append(_err(a, actual.substr(1)))
		return
	# a change (minus) with no expect is compared with 0: "lt" = it went down, "gt" = it went up
	var expected = _expected(s.get("expect", 0 if s.has("minus") else null))
	if expected is String and expected.begins_with("!"):
		_result["assertions"].append(_err(a, expected.substr(1)))
		return
	a["actual"] = _json(actual)
	var ok := false
	var numeric := (typeof(actual) in [TYPE_INT, TYPE_FLOAT]) and (typeof(expected) in [TYPE_INT, TYPE_FLOAT])
	match op:
		"eq", "ne":
			var same: bool = is_equal_approx(float(actual), float(expected)) if numeric else (typeof(actual) == typeof(expected) and actual == expected)
			ok = same if op == "eq" else not same
			a["expected"] = ("= " if op == "eq" else "≠ ") + str(_json(expected))
		"lt", "le", "gt", "ge":
			if not numeric:
				var bad = expected if typeof(actual) in [TYPE_INT, TYPE_FLOAT] else actual
				var which := "期望值" if typeof(actual) in [TYPE_INT, TYPE_FLOAT] else "实际值"
				_result["assertions"].append(_err(a, "%s 需要数值，%s是 %s" % [op, which, type_string(typeof(bad))]))
				return
			ok = {"lt": actual < expected, "le": actual <= expected, "gt": actual > expected, "ge": actual >= expected}[op]
			a["expected"] = {"lt": "< ", "le": "≤ ", "gt": "> ", "ge": "≥ "}[op] + str(_json(expected))
		"approx":
			if not numeric:
				_result["assertions"].append(_err(a, "approx 需要数值，实际是 %s" % type_string(typeof(actual))))
				return
			var tol := float(s.get("tolerance", 0.0001))
			var allowed := tol * absf(float(expected)) if s.get("relative", false) else tol
			ok = absf(float(actual) - float(expected)) <= allowed
			a["expected"] = "≈ %s ± %s" % [str(_json(expected)), ("%s%%" % str(tol * 100.0)) if s.get("relative", false) else str(tol)]
		_:
			_result["assertions"].append(_err(a, "未知的比较：%s" % op.left(16)))
			return
	if not ok:
		a["status"] = "failed"
		var np := str(s.get("node", "."))
		a["message"] = "%s%s%s%s：实际 %s，期望 %s%s" % ["" if np in ["", "."] else np + ".", str(s.get("property", "")),
			("." + str(s["component"])) if s.has("component") else "", (" 相对 " + str(s["minus"]) + " 的变化") if s.has("minus") else "",
			str(a["actual"]), a["expected"], _range_note(s) if numeric else ""]
	_result["assertions"].append(a)


## Every tick of the steps phase, before the driver acts: the numeric values the test asserts on are read, and
## their lowest and highest value (with the frame) kept. Only used to explain a failed assertion: "the value was
## -112 at frame 31, the assertion read it at frame 58" tells a test asserting too late from a feature that
## never worked (found in the M6 models CI: a jump test read the height after the player had landed, and the
## model concluded the key press never reached the game).
func _observe() -> void:
	_frame += 1
	if _frame == 1:
		for s in _steps:
			if typeof(s) == TYPE_DICTIONARY and s.get("do") == "assert" and s.has("property"):
				_watch[_watch_key(s)] = {"ref": s, "min": null, "max": null, "min_frame": 0, "max_frame": 0}
	for w in _watch.values():
		var v = _component(_read(w["ref"]), str(w["ref"].get("component", "")))
		if not typeof(v) in [TYPE_INT, TYPE_FLOAT]:
			continue
		if w["min"] == null or v < w["min"]:
			w["min"] = v
			w["min_frame"] = _frame
		if w["max"] == null or v > w["max"]:
			w["max"] = v
			w["max_frame"] = _frame


func _watch_key(s: Dictionary) -> String:
	return "%s|%s|%s" % [str(s.get("node", ".")), str(s.get("property", "")), str(s.get("component", ""))]


func _range_note(s: Dictionary) -> String:
	var w = _watch.get(_watch_key(s))
	if w == null or w["min"] == null:
		return ""
	var base := 0.0
	if s.has("minus"):
		var rec = _component(_recorded.get(str(s["minus"])), str(s.get("component", "")))
		if not typeof(rec) in [TYPE_INT, TYPE_FLOAT]:
			return ""
		base = float(rec)
	return "（断言在第 %d 帧；测试过程中%s最小 %s（第 %d 帧），最大 %s（第 %d 帧））" % [_frame,
		"相对 %s 的变化" % str(s["minus"]) if s.has("minus") else "这个值", str(_json(float(w["min"]) - base)),
		w["min_frame"], str(_json(float(w["max"]) - base)), w["max_frame"]]


func _actual(s: Dictionary, raw: Variant) -> Variant:
	if raw is String and raw.begins_with("!"):
		return raw
	var comp := str(s.get("component", ""))
	if not s.has("minus"):
		return _number(_component(raw, comp))
	var name := str(s["minus"])
	if not _recorded.has(name):
		return "!没有记录过 %s" % name
	var rec = _recorded[name]
	if typeof(rec) in [TYPE_INT, TYPE_FLOAT]:
		var cur = _component(raw, comp)
		if not typeof(cur) in [TYPE_INT, TYPE_FLOAT]:
			return "!%s 不是数值，不能减去记录值" % type_string(typeof(cur))
		return cur - rec
	if typeof(rec) != typeof(raw):
		return "!当前值（%s）与记录值（%s）类型不同" % [type_string(typeof(raw)), type_string(typeof(rec))]
	if not (raw is Vector2 or raw is Vector3 or raw is Vector4 or raw is Vector2i or raw is Vector3i or raw is Vector4i):
		return "!%s 不能相减" % type_string(typeof(raw))
	return _number(_component(raw - rec, comp))


func _expected(e: Variant) -> Variant:
	if typeof(e) != TYPE_DICTIONARY:
		return e
	var ref = e.get("from")
	if typeof(ref) != TYPE_DICTIONARY:
		return "!期望值缺少 from"
	var v = _read(ref)
	if v is String and v.begins_with("!"):
		return v
	v = _number(_component(v, str(ref.get("component", ""))))
	if v is String and v.begins_with("!"):
		return v
	if not typeof(v) in [TYPE_INT, TYPE_FLOAT]:
		return "!期望值 %s 不是数值" % str(ref.get("property", ""))
	return float(v) * float(e.get("times", 1.0))


func _number(v: Variant) -> Variant:
	# Vectors without a component cannot be compared with a JSON literal.
	if v is Vector2 or v is Vector3 or v is Vector4 or v is Vector2i or v is Vector3i or v is Vector4i or v is Quaternion:
		return "!%s 需要指定分量（x / y / z / w / length）" % type_string(typeof(v))
	return v


func _err(a: Dictionary, message: String) -> Dictionary:
	a["status"] = "error"
	a["message"] = message.left(1000)
	return a


func _json(v: Variant) -> Variant:
	match typeof(v):
		TYPE_NIL, TYPE_BOOL, TYPE_INT, TYPE_STRING:
			return v
		TYPE_FLOAT:
			if not is_finite(v):
				return str(v)
			# JSON numbers arrive as floats: show 4, not 4.0
			return int(v) if absf(v) < 1e15 and v == floorf(v) else snappedf(v, 0.0001)
		TYPE_STRING_NAME, TYPE_NODE_PATH:
			return str(v)
	return var_to_str(v).left(200)


# ---- L2: load each file ------------------------------------------------------------------------------
const CHECK_EXTENSIONS := ["gd", "tscn", "scn", "tres", "res", "gdshader"]


func _check(list_path: String) -> void:
	var data = JSON.parse_string(FileAccess.get_file_as_string(list_path))
	if typeof(data) != TYPE_DICTIONARY or typeof(data.get("paths")) != TYPE_ARRAY:
		_fail_run("检查清单格式不对：需要 {\"paths\": [...]}")
		return
	_report["plan_sha256"] = FileAccess.get_sha256(list_path)
	var checked: Array = []
	for p in data["paths"]:
		var path := str(p)
		var entry := {"path": path, "ok": false, "errors": []}
		if not path.begins_with("res://") or path.begins_with("res://godotforge_tests/") or ".." in path 				or not path.get_extension().to_lower() in CHECK_EXTENSIONS:
			entry["errors"] = [{"kind": "runner_error", "message": "不检查这个路径", "file": path, "line": 0, "function": ""}]
			checked.append(entry)
			continue
		var at := _log.count()
		var res = ResourceLoader.load(path) if ResourceLoader.exists(path) else null
		entry["errors"] = _log.since(at)
		entry["ok"] = res != null and entry["errors"].all(func(e): return e["kind"] == "warning")
		if res == null and entry["errors"].is_empty():
			entry["errors"] = [{"kind": "engine_error", "message": "无法加载", "file": path, "line": 0, "function": ""}]
		checked.append(entry)
	_report["checked"] = checked
	_finish()


# ---- the run ----------------------------------------------------------------------------------------
func _fail_run(message: String) -> void:
	_report["errors"].append({"kind": "runner_error", "message": message, "file": "", "line": 0, "function": ""})
	_finish()


func _finish() -> void:
	if _finished:
		return
	_finished = true
	_release_all()
	var all_errors: Array = _report["errors"]
	all_errors.append_array(_log.since(0))
	_report["errors"] = all_errors.slice(0, MAX_ERRORS)
	_report["physics_ticks"] = _ticks
	_report["complete"] = true
	var tmp := _report_path + ".tmp"
	var f := FileAccess.open(tmp, FileAccess.WRITE)
	if f == null:
		printerr("runner: cannot write the report: ", error_string(FileAccess.get_open_error()))
		quit(3)
		return
	f.store_string(JSON.stringify(_report, " "))
	f.close()
	if FileAccess.file_exists(_report_path):
		DirAccess.remove_absolute(_report_path)
	var err := DirAccess.rename_absolute(tmp, _report_path)
	if err != OK:
		printerr("runner: cannot move the report into place: ", error_string(err))
		quit(3)
		return
	print(DONE_MARKER, " ", _report["plan_sha256"])
	var all_passed: bool = not _report["tests"].is_empty() and _report["tests"].all(func(t): return t["status"] == "passed")
	if _report.has("checked"):
		all_passed = _report["checked"].all(func(c): return c["ok"])
	quit(0 if all_passed else 1)

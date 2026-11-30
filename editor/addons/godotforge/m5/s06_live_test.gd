@tool
extends RefCounted
## M5 exit, live S-06 with a real model in the real editor (scripts/m5_s06.ps1): "a blue square the WASD keys move,
## its speed in the Inspector" in execute mode. The scripted developer answers with the recommended option (also for
## CP-REPAIR), asks once for functional tests if the plan has none, confirms the plan, allows running project code
## for the session, and applies every step. Checked here: the session completed, a plan with tests was confirmed,
## the model validated its work with L4 assertions and the last validation passed. The script then runs the
## canonical S-06 tests (benchmarks/evaluator/check_s06.py) on what was built - an independent judge.

const DIR := "res://m5_s06"
const TASK := "在 res://m5_s06/ 里做一个蓝色方块玩家：新建场景 res://m5_s06/player.tscn（根节点 CharacterBody2D，名字 Player，" \
	+ "带一个 32×32 的蓝色方块和碰撞形状）和脚本 res://m5_s06/player.gd，用 WASD 移动（输入动作 move_up / move_down / " \
	+ "move_left / move_right 已经设好），速度是像素每秒，用 @export var speed 在 Inspector 中可调，松开按键就停下。"
const ASK_TESTS := "请在计划里加入功能测试（plan.propose 的 tests）：场景 res://m5_s06/player.tscn，按 W / A / S / D 各半秒，" \
	+ "检查朝正确方向移动、移动距离约为 speed × 0.5、松开后停下。"

var plugin
var checks: Array = []
var _log: Array = []
var _states := {}
var _validations: Array = []


func _init(p) -> void:
	plugin = p


func _wait(cond: Callable, timeout := 10.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > int(timeout * 1000.0):
			return false
		await plugin.get_tree().process_frame
	return true


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge S-06: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _on_note(method: String, params: Dictionary) -> void:
	if method == "task.event" and params.get("type", "") == "session_state":
		_states[str(params.get("session_id", ""))] = str(params.get("message", ""))
	if method == "validation.state" and str(params.get("state", "")) == "done":
		var r: Dictionary = params.get("report", {})
		_validations.append({"overall_status": r.get("overall_status"), "functional_validation": r.get("functional_validation"),
			"levels": r.get("levels", {}).keys().map(func(k): return "%s %s" % [k, r["levels"][k].get("status")]),
			"summary": str(r.get("summary", "")).left(500)})
	if method in ["ask.question", "plan.proposed", "step.proposed", "step.state", "plan.state", "exec.request", "validation.state"]:
		_log.append({"method": method, "params": params})


func _needs_developer(sid: String) -> bool:
	var dock = plugin.dock
	if _states.get(sid, "") in ["completed", "failed", "cancelled"]:
		return true
	if dock.question_card.visible and dock.question_card.state() == "WAITING":
		return true
	if dock.plan_card.visible and dock.plan_card.state() == "PROPOSED":
		return true
	if dock.exec_card.visible and dock.exec_card.state() == "WAITING":
		return true
	return dock.card.visible and dock.card.state() == "PROPOSED"


func _describe(e: Dictionary) -> String:
	var p: Dictionary = e["params"]
	match str(e["method"]):
		"ask.question":
			return "QUESTION %s: %s" % [str(p.get("checkpoint", "")), str(p.get("question", "")).left(200)]
		"plan.proposed":
			var parts: PackedStringArray = []
			for s in p.get("steps", []):
				parts.append("%s %s" % [str(s.get("title", "")), str(s.get("files", []))])
			return "PLAN %s | %s | tests: %s" % [str(p.get("summary", "")), " / ".join(parts),
				", ".join(PackedStringArray(p.get("tests", []).map(func(t): return str(t.get("test_id", "")))))]
		"step.proposed":
			var items: PackedStringArray = []
			for i in p.get("items", []):
				items.append(str(i.get("summary", "")))
			return "STEP %s %s" % [str(p.get("plan_step", "")), "; ".join(items)]
		"step.state":
			return "  -> %s %s" % [str(p.get("state", "")), str(p.get("message", ""))]
		"exec.request":
			return "EXEC %s" % str(p.get("levels", []))
		"validation.state":
			if str(p.get("state", "")) == "done":
				return "VALIDATION %s" % str(p.get("report", {}).get("summary", "")).left(300)
			return "  validating %s %s" % [str(p.get("level", "")), str(p.get("message", ""))]
	return "plan.state %s" % str(p.get("state", ""))


## Everything the model built, on disk: the post-run judge reads the project from disk.
func _save_all() -> void:
	EditorInterface.save_all_scenes()
	var se := EditorInterface.get_script_editor()
	if se == null:
		return
	for s in se.get_open_scripts():
		if s == null or not s.resource_path.begins_with(DIR + "/"):
			continue
		var ce: CodeEdit = plugin.executor.editing._open_code_edit(s.resource_path)
		if ce != null and ce.get_version() != ce.get_saved_version():
			s.source_code = ce.text
			ResourceSaver.save(s, s.resource_path)
			ce.tag_saved_version()


func run() -> Dictionary:
	var provider_id := OS.get_environment("GODOTFORGE_TEST_S06")
	var dock = plugin.dock
	var es := EditorInterface.get_editor_settings()
	var had_saved := es.has_setting(plugin.PROVIDER_SETTING)
	var saved_before = es.get_setting(plugin.PROVIDER_SETTING) if had_saved else null
	plugin.ipc.notification_received.connect(_on_note)
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	EditorInterface.get_resource_filesystem().scan()
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 60.0)
	_check("setup: connected", ok)
	plugin.context_push_now()
	var switched: bool = dock.select_provider(provider_id)
	if switched:
		switched = await _wait(func(): return dock.selected_provider() == provider_id and not dock.is_running(), 10.0)
	_check("provider %s selected" % provider_id, switched)
	dock._on_new_conversation()
	dock.set_mode("execute")
	var t0 := Time.get_ticks_msec()
	dock.submit(TASK)
	await _wait(func(): return dock.is_egress_confirm_visible() or not plugin.session_id.is_empty(), 15.0)
	if dock.is_egress_confirm_visible():
		dock.press_egress(true)
	ok = await _wait(func(): return not plugin.session_id.is_empty(), 15.0)
	_check("task started", ok)
	var sid: String = plugin.session_id
	var qc = dock.question_card
	var pc = dock.plan_card
	var xc = dock.exec_card
	var card = dock.card
	var questions := 0
	var repairs := 0
	var asked_for_tests := false
	var confirmed_tests := 0
	var steps_seen := 0
	var deadline := Time.get_ticks_msec() + 1200 * 1000
	while Time.get_ticks_msec() < deadline:
		var got: bool = await _wait(func(): return _needs_developer(sid), 300.0)
		if not got or _states.get(sid, "") in ["completed", "failed", "cancelled"]:
			break
		if xc.visible and xc.state() == "WAITING":
			xc.press_allow()
			await _wait(func(): return xc.state() != "SENDING", 10.0)
		elif qc.visible and qc.state() == "WAITING":
			var q: Dictionary = qc.question
			questions += q.get("questions", []).size() if qc.is_batch() else 1
			repairs += int(str(q.get("checkpoint", "")) == "CP-REPAIR")
			if not qc.is_batch():   # M8 plan level: one batched card, the recommended options already chosen
				qc.choose(str(q.get("recommended", q.get("options", [{}])[0].get("id", ""))))
			qc.press_send()
			await _wait(func(): return qc.state() != "SENDING", 10.0)
		elif pc.visible and pc.state() == "PROPOSED":
			var tests: Array = pc.plan.get("tests", [])
			if tests.is_empty() and not asked_for_tests:
				asked_for_tests = true
				pc.press("revise")
				pc.type_feedback(ASK_TESTS)
				pc.press("send_revision")
			else:
				confirmed_tests = tests.size()
				pc.press("confirm")
			await _wait(func(): return pc.state() != "PROPOSED", 10.0)
		elif card.visible and card.state() == "PROPOSED":
			steps_seen += 1
			card.press("apply")
			await _wait(func(): return card.state() != "PROPOSED", 60.0)
	var seconds := (Time.get_ticks_msec() - t0) / 1000.0
	var final_state: String = _states.get(sid, "timeout")
	if final_state not in ["completed", "failed", "cancelled"]:
		plugin._on_cancel()
		await _wait(func(): return _states.get(sid, "") in ["completed", "failed", "cancelled"], 15.0)
	_save_all()
	await plugin.get_tree().process_frame
	var functional: Array = _validations.filter(func(v): return v["functional_validation"])
	_check("S-06: completed", final_state == "completed", final_state)
	_check("S-06: a plan with functional tests was confirmed", confirmed_tests >= 1,
		{"tests": confirmed_tests, "asked_for_tests": asked_for_tests})
	_check("S-06: the model validated its work with L4 assertions", not functional.is_empty(), _validations.size())
	_check("S-06: its last validation passed", not _validations.is_empty() and _validations[-1]["overall_status"] == "passed"
		and _validations[-1]["functional_validation"], _validations[-1] if not _validations.is_empty() else null)
	_check("S-06: the scene and the script are on disk", FileAccess.file_exists(DIR + "/player.tscn")
		and FileAccess.file_exists(DIR + "/player.gd"))
	if had_saved:
		es.set_setting(plugin.PROVIDER_SETTING, saved_before)
	else:
		es.erase(plugin.PROVIDER_SETTING)
	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	var trail: Array = []
	for e in _log:
		trail.append(_describe(e))
	return {"ok": all_ok, "provider": provider_id, "seconds": seconds, "questions": questions, "repair_questions": repairs,
		"asked_for_tests": asked_for_tests, "confirmed_tests": confirmed_tests, "steps": steps_seen, "validations": _validations,
		"trail": trail, "player_gd": FileAccess.get_file_as_string(DIR + "/player.gd"),
		"answer": dock.log_text().right(2500), "checks": checks, "generated_at": Time.get_datetime_string_from_system(true)}

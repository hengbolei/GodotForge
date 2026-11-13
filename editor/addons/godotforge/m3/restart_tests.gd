@tool
extends RefCounted
## M3 exit criterion "等待回答期间重启编辑器或 Runtime，恢复后可以继续" in the real editor (scripts/m3_restart.ps1).
## Phase 1 (first editor): execute mode -> a question card -> marker q_waiting -> the script kills the Runtime and
##   starts a new one -> the editor reconnects, the same card comes back -> answered -> plan card -> marker
##   plan_waiting -> this editor quits while the plan waits.
## Phase 2 (a new editor process, the Runtime keeps running): the plan card comes back -> confirmed -> the step
##   is reviewed and applied -> the plan completes.

const DIR := "res://m3_restart"
const PROBE := "res://m3_restart/probe.gd"
const PROBE_TEXT := "extends Node\n\nvar hp := 3\n"

var plugin
var checks: Array = []
var _questions := 0
var _plans := 0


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
	print("GodotForge restart test: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _marker(name: String, data: Dictionary) -> void:
	var f := FileAccess.open(OS.get_environment("GODOTFORGE_TEST_WORK").path_join(name), FileAccess.WRITE)
	f.store_string(JSON.stringify(data))
	f.close()


func _read_marker(name: String) -> Dictionary:
	var t := FileAccess.get_file_as_string(OS.get_environment("GODOTFORGE_TEST_WORK").path_join(name))
	var d = JSON.parse_string(t)
	return d if d is Dictionary else {}


func _on_note(method: String, _params: Dictionary) -> void:
	if method == "ask.question":
		_questions += 1
	elif method == "plan.proposed":
		_plans += 1


func _buffer() -> String:
	var ce: CodeEdit = plugin.executor.editing._open_code_edit(PROBE)
	return ce.text if ce != null else FileAccess.get_file_as_string(PROBE)


func run() -> Dictionary:
	plugin.ipc.notification_received.connect(_on_note)
	var phase := OS.get_environment("GODOTFORGE_TEST_RESTART_PHASE")
	if phase == "1":
		await _phase1()
	else:
		await _phase2()
	var all_ok := not checks.is_empty()
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "phase": phase, "checks": checks, "generated_at": Time.get_datetime_string_from_system(true)}


func _phase1() -> void:
	var dock = plugin.dock
	var qc = dock.question_card
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	var f := FileAccess.open(PROBE, FileAccess.WRITE)
	f.store_string(PROBE_TEXT)
	f.close()
	EditorInterface.get_resource_filesystem().update_file(PROBE)
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 30.0)
	_check("phase 1: connected", ok)
	dock.set_mode("execute")
	dock.submit("把生命值调高")
	ok = await _wait(func(): return qc.visible and qc.state() == "WAITING", 20.0)
	var qid: String = qc.question_id()
	_check("question card waiting", ok and _questions == 1, qid)
	_marker("q_waiting", {"question_id": qid})

	# the script kills the Runtime here and starts a new one on the same data
	ok = await _wait(func(): return not plugin.ipc.is_open(), 30.0)
	_check("Runtime gone (killed by the test script); the card stays", ok and qc.state() == "WAITING")
	ok = await _wait(func(): return plugin.ipc.is_open(), 60.0)
	_check("reconnected to the new Runtime", ok)
	ok = await _wait(func(): return _questions >= 2, 20.0)
	_check("the new Runtime re-sent the same question", ok and qc.question_id() == qid and qc.state() == "WAITING", _questions)
	_check("Dock: waiting, cancel available, sending not", dock.is_waiting() and not dock.is_send_enabled())
	qc.choose("ten")
	_check("回答 pressed", qc.press_send())
	ok = await _wait(func(): return qc.state() == "ANSWERED", 10.0)
	_check("answered through the new Runtime", ok)
	var pc = dock.plan_card
	ok = await _wait(func(): return pc.visible and pc.state() == "PROPOSED", 20.0)
	_check("the run went on: plan card waiting", ok, pc.plan_id())
	_check("nothing changed yet", _buffer() == PROBE_TEXT)
	_marker("plan_waiting", {"plan_id": pc.plan_id(), "session_id": str(pc.plan.get("session_id", ""))})


func _phase2() -> void:
	var dock = plugin.dock
	var pc = dock.plan_card
	var card = dock.card
	var before := _read_marker("plan_waiting")
	var ok: bool = await _wait(func(): return plugin.ipc.is_open(), 30.0)
	_check("phase 2 (a new editor): connected", ok)
	ok = await _wait(func(): return pc.visible and pc.state() == "PROPOSED", 20.0)
	_check("the same plan card came back", ok and pc.plan_id() == str(before.get("plan_id", "")), pc.plan_id())
	_check("the Dock knows the session: waiting, cancel available", plugin.session_id == str(before.get("session_id", ""))
		and dock.is_waiting() and not dock.is_send_enabled(), plugin.session_id)
	_check("确认计划 pressed", pc.press("confirm"))
	ok = await _wait(func(): return card.visible and card.state() == "PROPOSED" and card.step.has("plan_id"), 20.0)
	_check("step card for the plan", ok and _buffer() == PROBE_TEXT)
	card.press("apply")
	ok = await _wait(func(): return card.state() == "APPLIED", 15.0)
	_check("applied: the change is in the buffer", ok and _buffer().contains("var hp := 10"))
	ok = await _wait(func(): return pc.state() == "COMPLETED", 20.0)
	_check("plan completed", ok and pc.step_statuses() == ["done"], pc.step_statuses())
	ok = await _wait(func(): return not dock.is_running() and not dock.is_waiting() and dock.is_send_enabled(), 10.0)
	_check("task ended normally; the Dock is ready", ok)

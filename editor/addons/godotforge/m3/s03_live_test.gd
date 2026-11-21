@tool
extends RefCounted
## M3 exit criteria S-03 and S-04 with a real model in the real editor (scripts/m3_s03.ps1).
## S-03: a feature of three or more steps in execute mode -> the model asks at a design decision, proposes a plan,
##   nothing changes before the plan is confirmed, each step is reviewed and applied.
## S-04: when the second step's card shows up, the developer edits a planned script by hand. The change must be
##   noticed (Dock note, or the step refused because the script changed) and never overwritten.
## The scripted developer: answers with the recommended option, confirms the plan, applies every step.
## M8: GODOTFORGE_TEST_LEVEL picks the execute permission level (default plan, what a developer gets). Every decision
## the developer makes is counted (the report's "decisions"). In the plan and auto levels no step card appears, so the
## developer's edit (S-04) is made right after the first step has been applied.
## S-03 is judged on the first plan. The model may later propose another one (M8, DeepSeek: after a CP-REPAIR
## answer it re-proposed a one-step plan to correct a test); that is allowed, is confirmed too and is counted.

const DIR := "res://m3_s03"
const PLAYER := "res://m3_s03/player.gd"
const SCENE := "res://m3_s03/player.tscn"
const PLAYER_TEXT := """extends CharacterBody2D

@export var speed := 200.0


func _physics_process(_delta: float) -> void:
	var direction := Input.get_axis("move_left", "move_right")
	velocity.x = direction * speed
	move_and_slide()
"""
const DEV_NOTE := "# 开发者备注：冲刺速度不要超过 600"

var plugin
var checks: Array = []
var runs: Array = []
var _log: Array = []          # what happened, in order
var _states := {}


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
	print("GodotForge S-03: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _on_note(method: String, params: Dictionary) -> void:
	if method == "task.event" and params.get("type", "") == "session_state":
		_states[str(params.get("session_id", ""))] = str(params.get("message", ""))
	if method in ["ask.question", "plan.proposed", "step.proposed", "step.state", "plan.state"]:
		_log.append({"method": method, "params": params, "player_unchanged": _player_text() == PLAYER_TEXT})


func _player_text() -> String:
	var ce: CodeEdit = plugin.executor.editing._open_code_edit(PLAYER)
	return ce.text if ce != null else FileAccess.get_file_as_string(PLAYER)


func _developer_edit() -> String:
	"""The developer adds a line to player.gd by hand (in the open script, else on disk)."""
	var ce: CodeEdit = plugin.executor.editing._open_code_edit(PLAYER)
	if ce != null:
		ce.text = ce.text.rstrip("\n") + "\n" + DEV_NOTE + "\n"
		return "buffer"
	var f := FileAccess.open(PLAYER, FileAccess.WRITE)
	f.store_string(FileAccess.get_file_as_string(PLAYER).rstrip("\n") + "\n" + DEV_NOTE + "\n")
	f.close()
	EditorInterface.get_resource_filesystem().update_file(PLAYER)
	return "disk"


var _dev_edit := ""
var _level := "plan"


func _applied_steps() -> int:
	return _log.filter(func(e): return e["method"] == "step.state" and str(e["params"].get("state", "")) == "APPLIED").size()


func _needs_developer(sid: String) -> bool:
	var dock = plugin.dock
	if _states.get(sid, "") in ["completed", "failed", "cancelled"]:
		return true
	if _level != "manual" and _dev_edit.is_empty() and _applied_steps() >= 1:
		return true   # S-04 in the plan / auto level: the developer edits between steps
	if dock.question_card.visible and dock.question_card.state() == "WAITING":
		return true
	if dock.plan_card.visible and dock.plan_card.state() == "PROPOSED":
		return true
	if dock.exec_card.visible and dock.exec_card.state() == "WAITING":
		return true   # M5: the model validates its work at the end and asks to run project code
	# a change group the Runtime applies by itself (plan / auto level) does not need the developer
	return dock.card.visible and dock.card.state() == "PROPOSED" and str(dock.card.step.get("policy", {}).get("level", "")) != "auto"


func _asked_before(index: int) -> bool:
	if index < 0:
		return false
	for e in _log.slice(0, index):
		if e["method"] == "ask.question":
			return true
	return false


func _describe(e: Dictionary) -> String:
	var p: Dictionary = e["params"]
	match str(e["method"]):
		"ask.question":
			return "QUESTION %s: %s" % [str(p.get("checkpoint", "")), str(p.get("question", ""))]
		"plan.proposed":
			var parts: PackedStringArray = []
			for s in p.get("steps", []):
				parts.append("%s %s" % [str(s.get("title", "")), str(s.get("files", []))])
			return "PLAN %s | %s" % [str(p.get("summary", "")), " / ".join(parts)]
		"step.proposed":
			var items: PackedStringArray = []
			for i in p.get("items", []):
				items.append(str(i.get("summary", "")))
			return "STEP %s %s %s" % [str(p.get("plan_step", "")), str(p.get("policy", {})), "; ".join(items)]
		"step.state":
			return "  -> %s %s" % [str(p.get("state", "")), str(p.get("message", ""))]
	var st: PackedStringArray = []
	for s in p.get("steps", []):
		st.append(str(s.get("status", "")))
	return "plan.state %s %s" % [str(p.get("state", "")), ",".join(st)]


func _setup() -> void:
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	var f := FileAccess.open(PLAYER, FileAccess.WRITE)
	f.store_string(PLAYER_TEXT)
	f.close()
	EditorInterface.get_resource_filesystem().update_file(PLAYER)
	var root := CharacterBody2D.new()
	root.name = "Player"
	root.set_script(load(PLAYER))   # the scene's root runs player.gd
	var shape := CollisionShape2D.new()
	shape.name = "CollisionShape2D"
	root.add_child(shape)
	shape.owner = root
	var packed := PackedScene.new()
	packed.pack(root)
	root.free()
	ResourceSaver.save(packed, SCENE)
	EditorInterface.get_resource_filesystem().update_file(SCENE)
	EditorInterface.open_scene_from_path(SCENE)
	for i in 10:
		await plugin.get_tree().process_frame


func run() -> Dictionary:
	var provider_id := OS.get_environment("GODOTFORGE_TEST_S03")
	var dock = plugin.dock
	# the Dock remembers the chosen model in the editor settings: put the developer's own choice back afterwards
	var es := EditorInterface.get_editor_settings()
	var had_saved := es.has_setting(plugin.PROVIDER_SETTING)
	var saved_before = es.get_setting(plugin.PROVIDER_SETTING) if had_saved else null
	plugin.ipc.notification_received.connect(_on_note)
	await _setup()
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 60.0)
	_check("setup: connected, test scene open", ok and EditorInterface.get_edited_scene_root() != null)
	plugin.context_push_now()
	var switched: bool = dock.select_provider(provider_id)
	if switched:
		switched = await _wait(func(): return dock.selected_provider() == provider_id and not dock.is_running(), 10.0)
	_check("provider %s selected" % provider_id, switched)
	dock._on_new_conversation()
	dock.set_mode("execute")
	var saved_level: String = dock.level()
	_level = OS.get_environment("GODOTFORGE_TEST_LEVEL") if OS.get_environment("GODOTFORGE_TEST_LEVEL") in ["manual", "plan", "auto"] else "plan"
	dock.set_level(_level)
	var decisions: Array = []
	var t0 := Time.get_ticks_msec()
	dock.submit("给 res://m3_s03/player.gd 的玩家加一个冲刺功能：按下冲刺键后短时间内加速，冲刺有冷却；冷却期间在玩家头顶显示一个提示文字。")
	await _wait(func(): return dock.is_egress_confirm_visible() or not plugin.session_id.is_empty(), 15.0)
	if dock.is_egress_confirm_visible():
		dock.press_egress(true)
	ok = await _wait(func(): return not plugin.session_id.is_empty(), 15.0)
	_check("task started", ok)
	var sid: String = plugin.session_id
	var qc = dock.question_card
	var pc = dock.plan_card
	var card = dock.card
	var questions := 0
	var steps_seen := 0
	var plan_steps := 0
	var plans := 0   # later plans (after CP-REPAIR or a developer edit) are allowed; S-03 is judged on the first
	var confirmed_at := -1
	while true:
		await plugin.get_tree().process_frame   # never spin without giving the editor a frame
		var ended: bool = await _wait(func(): return _needs_developer(sid), 300.0)
		if not ended or _states.get(sid, "") in ["completed", "failed", "cancelled"]:
			break
		if _level != "manual" and _dev_edit.is_empty() and _applied_steps() >= 1:
			_dev_edit = _developer_edit()   # S-04 between two steps that apply by themselves
			await plugin.get_tree().create_timer(0.3).timeout
			continue
		if dock.exec_card.visible and dock.exec_card.state() == "WAITING":
			decisions.append("exec")
			dock.exec_card.press_allow()   # the scripted developer allows it for the session (M5)
			await _wait(func(): return dock.exec_card.state() != "SENDING", 10.0)
		elif qc.visible and qc.state() == "WAITING":
			var q: Dictionary = qc.question
			var n: int = q.get("questions", []).size() if qc.is_batch() else 1
			questions += n
			decisions.append("question:%d %s" % [n, str(q.get("checkpoint", ""))])
			if qc.is_batch():
				qc.press_send()   # the recommended options are chosen already
			else:
				qc.choose(str(q.get("recommended", q.get("options", [{}])[0].get("id", ""))))
				qc.press_send()
			await _wait(func(): return qc.state() != "SENDING", 10.0)
		elif pc.visible and pc.state() == "PROPOSED":
			plans += 1
			decisions.append("plan")
			if plans == 1:
				plan_steps = pc.plan.get("steps", []).size()
				_check("before the plan is confirmed nothing has changed", _player_text() == PLAYER_TEXT)
				confirmed_at = _log.size()
			pc.press("confirm")
			await _wait(func(): return pc.state() != "PROPOSED", 10.0)
		elif card.visible and card.state() == "PROPOSED" and str(card.step.get("policy", {}).get("level", "")) != "auto":
			steps_seen += 1
			var cp := str(card.step.get("policy", {}).get("checkpoint", ""))
			decisions.append("step" + (":" + cp if cp != "" else ""))
			if _level == "manual" and steps_seen == 2 and _dev_edit.is_empty():
				_dev_edit = _developer_edit()   # S-04: the developer changes a planned script between steps
				await plugin.get_tree().create_timer(0.3).timeout
			card.press("apply")
			await _wait(func(): return card.state() != "PROPOSED", 60.0)
	var seconds := (Time.get_ticks_msec() - t0) / 1000.0
	var final_state: String = _states.get(sid, "timeout")
	var final_text := _player_text()
	var log_text: String = dock.log_text()
	var conflicted := false
	for e in _log:
		if e["method"] == "step.state" and str(e["params"].get("state", "")) == "CONFLICTED":
			conflicted = true
	_check("S-03: completed", final_state == "completed", final_state)
	_check("S-03: asked at least one design question before the plan", questions >= 1 and _asked_before(confirmed_at), questions)
	_check("S-03: a plan of three or more steps was confirmed", plan_steps >= 3, plan_steps)
	if _level == "manual":
		_check("S-03: every step was reviewed before it was applied", steps_seen >= 2, steps_seen)
	else:
		_check("S-03 (%s level): steps inside the plan applied without a review; several were applied" % _level,
			_applied_steps() >= 2, {"applied": _applied_steps(), "reviewed": steps_seen})
		_check("%s level: fewer decisions than before the levels (13 in the M8 model CI)" % _level, decisions.size() < 13, decisions)
	_check("S-03: the feature is there: player.gd reacts to a dash input", final_text.contains("is_action")
		and final_text.to_lower().contains("dash") and final_text != PLAYER_TEXT)
	_check("S-04: the developer's edit was made between steps", not _dev_edit.is_empty(), _dev_edit)
	_check("S-04: the developer's edit is still there (not overwritten)", final_text.contains(DEV_NOTE))
	var noticed: bool = log_text.contains("检测到你修改了")
	_check("S-04: the change was noticed (Dock note or the step refused as changed)", noticed or conflicted,
		{"note": noticed, "conflicted": conflicted})
	dock.set_level(saved_level)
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
	return {"ok": all_ok, "provider": provider_id, "level": _level, "decisions": decisions, "seconds": seconds,
		"questions": questions, "plan_steps": plan_steps, "plans": plans, "steps": steps_seen, "developer_edit": _dev_edit, "trail": trail, "final_player_gd": final_text,
		"answer": log_text.right(2500), "checks": checks, "generated_at": Time.get_datetime_string_from_system(true)}

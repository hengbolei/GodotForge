@tool
extends RefCounted
## M3 execute mode in the real editor (scripts/m3_execute.ps1): Dock in 执行 mode -> the (Fake) model asks a
## question (question card) -> proposes a plan (plan card) -> the developer asks for a revision, then
## confirms -> step 1 is reviewed and applied -> step 2 is skipped -> the plan shows done / skipped.
## Also: the autonomy panel (user scope) and the controls while the task waits.

const DIR := "res://m3_execute"
const PROBE := "res://m3_execute/probe.gd"
const PROBE_TEXT := "extends Node\n\nvar hp := 3\nvar speed := 1\n"

var plugin
var checks: Array = []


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
	print("GodotForge execute test: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _buffer() -> String:
	var ce: CodeEdit = plugin.executor.editing._open_code_edit(PROBE)
	return ce.text if ce != null else FileAccess.get_file_as_string(PROBE)


func _front_dock() -> void:
	var dock = plugin.dock
	var tabs: Node = dock.get_parent()
	while tabs != null and not (tabs is TabContainer):
		tabs = tabs.get_parent()
	if tabs is TabContainer:
		var n: Node = dock
		while n.get_parent() != tabs:
			n = n.get_parent()
		tabs.current_tab = n.get_index()


func run() -> Dictionary:
	var dock = plugin.dock
	var saved_level: String = dock.level()
	dock.set_level("manual")   # M8: this suite reviews every step of the plan - the manual level does that
	var qc = dock.question_card
	var pc = dock.plan_card
	var card = dock.card
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	var f := FileAccess.open(PROBE, FileAccess.WRITE)
	f.store_string(PROBE_TEXT)
	f.close()
	EditorInterface.get_resource_filesystem().update_file(PROBE)
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 30.0)
	_check("connected", ok)

	# regression (M3 S-04 live run): a script changed on disk by another program while it was cached but not open
	# must be opened with the disk text, never the stale cached copy
	const EXT := "res://m3_execute/external.gd"
	var w := FileAccess.open(EXT, FileAccess.WRITE)
	w.store_string("extends Node\n\nvar a := 1\n")
	w.close()
	EditorInterface.get_resource_filesystem().update_file(EXT)
	var cached: Script = load(EXT)
	w = FileAccess.open(EXT, FileAccess.WRITE)
	w.store_string("extends Node\n\nvar a := 1\n# changed outside the editor\n")
	w.close()
	var ce: CodeEdit = await plugin.executor.editing._code_edit(EXT)
	_check("a script changed on disk outside the editor opens with the disk text, not the cached copy",
		cached != null and ce != null and ce.text.contains("# changed outside the editor"), ce.text if ce != null else null)

	# ---- autonomy panel (user scope; the project's godotforge.toml is not touched) ----------------
	ok = await _wait(func(): return dock.autonomy.effective("scene_edit") == "ask", 10.0)
	_check("autonomy panel loaded: scene edits ask by default; hard rules listed", ok
		and dock.autonomy.find_children("*", "Label", true, false).any(func(l): return (l as Label).text.contains("执行前确认计划")))
	dock.toggle_autonomy(true)
	dock.autonomy.pick("user", "scene_edit", "auto")
	ok = await _wait(func(): return dock.autonomy.effective("scene_edit") == "auto", 10.0)
	_check("autonomy: my level set to 自动 takes effect", ok, dock.autonomy.policy.get("user", {}))
	dock.autonomy.pick("user", "scene_edit", "ask")
	ok = await _wait(func(): return dock.autonomy.effective("scene_edit") == "ask", 10.0)
	_check("autonomy: back to 询问", ok)
	dock.toggle_autonomy(false)

	# ---- execute mode ----------------------------------------------------------------------------
	dock.set_mode("execute")
	_check("mode picker offers 执行; error button reads 修复这条报错", dock.mode() == "execute" and dock.explain_label() == "修复这条报错")
	dock.submit("把生命值调高，速度也调一下")

	ok = await _wait(func(): return qc.visible and qc.state() == "WAITING", 20.0)
	var qtext: String = qc.text()
	_check("question card: question, options with pros, recommended marked", ok and qtext.contains("生命值上调到多少？")
		and qtext.contains("10（推荐）") and qtext.contains("优点：更耐打"), qtext.left(300))
	_check("while waiting: cancel available, sending not", dock.is_waiting() and not dock.is_send_enabled())
	qc.choose("ten")
	qc.type_text("先用 10 试试")
	_check("回答 pressed", qc.press_send())
	ok = await _wait(func(): return qc.state() == "ANSWERED", 10.0)
	_check("question answered; the card collapses to the question and the answer", ok and qc.text().contains("生命值上调到多少？ → 10；先用 10 试试"), qc.text())

	ok = await _wait(func(): return pc.visible and pc.state() == "PROPOSED", 20.0)
	var first_plan: String = pc.plan_id()
	_check("plan card: summary, steps with files, acceptance", ok and pc.text().contains("调整生命值与速度")
		and pc.text().contains("文件：res://m3_execute/probe.gd") and pc.text().contains("hp 为 10"), pc.text().left(300))
	_check("nothing changed before the plan is confirmed", _buffer() == PROBE_TEXT)
	pc.press("revise")
	pc.type_feedback("速度单独一步，我可能会跳过")
	_check("要求调整 sent with feedback", pc.press("send_revision"))
	ok = await _wait(func(): return pc.state() == "PROPOSED" and pc.plan_id() != first_plan, 20.0)
	_check("revised plan shown (marked as the revised version)", ok and pc.text().contains("调整后的版本") and pc.text().contains("speed 1 → 2"))
	_check("确认计划 pressed", pc.press("confirm"))

	ok = await _wait(func(): return card.visible and card.state() == "PROPOSED" and int(card.step.get("plan_step", 0)) == 1, 20.0)
	_check("step 1 card: plan step shown, 跳过 offered, nothing changed yet", ok and _buffer() == PROBE_TEXT
		and card._buttons.has("skip") and card._buttons.has("apply"))
	_check("plan card shows step 1 running", pc.step_statuses() == ["running", "pending"], pc.step_statuses())
	if DisplayServer.get_name() != "headless":
		_front_dock()
		await plugin.get_tree().create_timer(0.5).timeout
		var img: Image = EditorInterface.get_base_control().get_viewport().get_texture().get_image()
		img.resize(img.get_width() / 2, img.get_height() / 2, Image.INTERPOLATE_LANCZOS)
		img.save_png(ProjectSettings.globalize_path("res://").path_join("../docs/m3/execute_screenshot.png").simplify_path())
	card.press("apply")
	ok = await _wait(func(): return card.state() == "APPLIED", 15.0)
	_check("step 1 applied: the edit is in the buffer", ok and _buffer().contains("var hp := 10"))

	ok = await _wait(func(): return card.state() == "PROPOSED" and int(card.step.get("plan_step", 0)) == 2, 20.0)
	_check("step 2 card shown", ok)
	card.press("skip")
	ok = await _wait(func(): return card.state() == "SKIPPED", 15.0)
	_check("step 2 skipped: not applied", ok and _buffer().contains("var speed := 1"))

	ok = await _wait(func(): return pc.state() == "COMPLETED", 20.0)
	_check("plan completed: step 1 done, step 2 skipped; compact (no file lists)", ok and pc.step_statuses() == ["done", "skipped"]
		and not pc.text().contains("文件："), pc.step_statuses())
	ok = await _wait(func(): return not dock.is_running() and not dock.is_waiting() and dock.is_send_enabled(), 10.0)
	_check("task ended: the Dock is ready for the next question", ok)
	_check("the model's summary is in the log", dock.log_text().contains("第 2 步被跳过"))
	dock.set_level(saved_level)

	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}

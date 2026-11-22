@tool
extends RefCounted
## M5 step 4 in the real editor (scripts/m5_validation.ps1): execute mode -> the (Fake) model calls validate.run
## -> the execution authorization card (CP-EXEC) -> 本会话允许 -> the validation runs in a copy of this project
## -> the validation card shows the report (L1~L3 passed, "未做功能验证"). Then the developer's own 验证 on a
## project with an injected parse error: the card lists it with its real file and line, and a click opens the
## script there. The Runtime is real; the model is the Fake Provider, so nothing leaves the machine.

const DIR := "res://m5_validation"
const BROKEN := "res://m5_validation/broken.gd"
const BROKEN_TEXT := "extends Node\n\nfunc _ready() -> void:\n\tprint(\"x\"\n"
const MOVER := "res://m5_validation/mover.gd"
const MOVER_TEXT := "extends Node2D\n\n@export var speed := 200.0\n\nfunc _physics_process(delta: float) -> void:\n\tposition.x += Input.get_axis(\"ui_left\", \"ui_right\") * 100.0 * delta\n"
const MOVER_SCENE := "res://m5_validation/mover.tscn"
const MOVER_SCENE_TEXT := "[gd_scene load_steps=2 format=3]\n\n[ext_resource type=\"Script\" path=\"res://m5_validation/mover.gd\" id=\"1\"]\n\n[node name=\"Mover\" type=\"Node2D\"]\nscript = ExtResource(\"1\")\n"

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
	print("GodotForge validation test: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func run() -> Dictionary:
	var dock = plugin.dock
	var xc = dock.exec_card
	var vc = dock.validation_card
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	for pair in [[MOVER, MOVER_TEXT], [MOVER_SCENE, MOVER_SCENE_TEXT]]:
		var w := FileAccess.open(pair[0], FileAccess.WRITE)
		w.store_string(pair[1])
		w.close()
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 30.0)
	_check("connected", ok)
	_check("validation card idle with a 验证 button", vc.state() == "idle" and vc.text().contains("验证"), vc.text())

	# ---- the model asks to run project code ------------------------------------------------------
	dock.set_mode("execute")
	dock.submit("检查一下玩家场景")
	ok = await _wait(func(): return xc.visible and xc.state() == "WAITING", 20.0)
	var t: String = xc.text()
	_check("authorization card: what runs, where, why; 本会话允许 / 拒绝, no 'always'", ok and t.contains("允许 AI 运行项目代码")
		and t.contains("L2 解析与加载") and t.contains("res://scenes/player.tscn") and t.contains("检查玩家场景能否启动")
		and t.contains("本会话允许") and t.contains("拒绝") and not t.contains("总是"), t.left(400))
	_check("nothing runs before the developer decides", vc.state() == "idle")
	_check("while waiting: cancel available, sending not", dock.is_waiting() and not dock.is_send_enabled())
	_check("本会话允许 pressed", xc.press_allow())
	ok = await _wait(func(): return xc.state() == "GRANTED", 10.0)
	_check("card collapses to the decision", ok and xc.text().contains("已允许本会话"), xc.text())
	ok = await _wait(func(): return vc.state() == "running", 30.0)
	_check("validation card shows progress while it runs", ok and vc.text().contains("验证中"), vc.text())
	ok = await _wait(func(): return vc.state() == "done", 120.0)
	t = vc.text()
	_check("report shown: passed, each level, and 未做功能验证 (no L4)", ok and t.contains("验证通过") and t.contains("L1 结构")
		and t.contains("L3 运行") and t.contains("未做功能验证") and not t.contains("L4 功能"), t.left(500))
	ok = await _wait(func(): return not dock.is_running() and not dock.is_waiting() and dock.is_send_enabled(), 20.0)
	_check("task ended; the model's summary says no functional validation", ok and dock.log_text().contains("未做功能验证"))

	# ---- step 5: a plan with a test; the test fails; CP-REPAIR ---------------------------------------
	var pc = dock.plan_card
	var qc = dock.question_card
	dock._on_new_conversation()
	dock.submit("用方向键移动这个节点")
	ok = await _wait(func(): return pc.visible and pc.state() == "PROPOSED", 20.0)
	t = pc.text()
	_check("plan card shows the test in words, and that it is locked once confirmed", ok and t.contains("功能测试（确认计划后锁定")
		and t.contains("按右方向键，速度与 Inspector 一致") and t.contains("按住 Right 30 帧（0.50 秒）")
		and t.contains("检查「半秒移动 speed × 0.5」") and t.contains("speed × 0.5"), t.left(700))
	_check("确认计划 pressed", pc.press("confirm"))
	ok = await _wait(func(): return pc.state() == "CONFIRMED", 10.0)
	_check("confirmed plan: the test shown as locked", ok and pc.text().contains("🔒 1 个功能测试已锁定"), pc.text())
	ok = await _wait(func(): return xc.state() == "WAITING" and xc.session_id() == plugin.session_id, 20.0)
	_check("a new session asks again, now with L4 and the confirmed test", ok and xc.text().contains("L4 功能测试")
		and xc.text().contains("test-mover-right"), xc.text().left(400))
	xc.press_allow()
	ok = await _wait(func(): return qc.visible and qc.state() == "WAITING", 120.0)
	t = vc.text()
	_check("L4 failed: the card names the failed assertion; functional validation was done", ok and t.contains("验证失败")
		and t.contains("✖ L4 功能") and t.contains("半秒移动 speed × 0.5") and not t.contains("未做功能验证"), t.left(600))
	_check("then the repair question: 验证没有通过，选择修复方向", qc.text().contains("验证没有通过，选择修复方向")
		and qc.text().contains("改为 * speed"), qc.text().left(300))
	qc.choose("stop")
	_check("回答 pressed", qc.press_send())
	ok = await _wait(func(): return not dock.is_running() and not dock.is_waiting() and dock.is_send_enabled(), 20.0)
	_check("the model stops as asked and says why", ok and dock.log_text().contains("写死了速度 100"))
	_check("nothing was changed", FileAccess.get_file_as_string(MOVER) == MOVER_TEXT)

	# ---- step 6: the session's audit report (A-11; M8: in the title menu) -----------------------------------------------
	dock.press_audit()
	ok = await _wait(func(): return plugin.diff_panel.text().contains("审计报告"), 10.0)
	t = plugin.diff_panel.text()
	var want := ["用方向键移动这个节点", "功能测试 test-mover-right", "[CP-REPAIR]", "回答：先停下，我自己看",
		"**失败**（L1 通过，L2 通过，L3 通过，L4 失败）", "执行授权", "## Provider 与费用", "不含模型的推理过程"]
	var missing := want.filter(func(w): return not t.contains(w))
	_check("📄 shows the session's audit report: requirement, plan with the test, the repair question and answer, validation, cost",
		ok and missing.is_empty() and not t.contains("追问：[GodotForge]"), missing)
	var clip_before := DisplayServer.clipboard_get()
	dock.press_copy_session_id()
	var headless := DisplayServer.get_name() == "headless"   # no clipboard there: the note says what was copied
	_check("the title menu's 复制会话 ID copies this conversation's ID (M8)",
		plugin.session_id != "" and dock.log_text().contains("已复制会话 ID：" + plugin.session_id)
		and (headless or DisplayServer.clipboard_get() == plugin.session_id), plugin.session_id)
	DisplayServer.clipboard_set(clip_before)

	# ---- the developer's own 验证, with an injected parse error ------------------------------------
	dock._on_new_conversation()
	var f := FileAccess.open(BROKEN, FileAccess.WRITE)
	f.store_string(BROKEN_TEXT)
	f.close()
	_check("验证 pressed", vc.press_run())
	ok = await _wait(func(): return vc.state() == "running" and not vc.report_id.is_empty(), 10.0)
	_check("a developer run starts at once (the click is the authorization); 取消验证 offered",
		ok and vc.text().contains("取消验证") and xc.state() == "GRANTED", vc.text())
	ok = await _wait(func(): return vc.state() == "done", 120.0)
	t = vc.text()
	_check("parse error reported with its real file and line", ok and t.contains("验证失败")
		and t.contains("res://m5_validation/broken.gd:4"), t.left(600))
	var idx := -1
	for i in vc._issue_buttons.size():
		if (vc._issue_buttons[i] as Button).text.contains("broken.gd:4"):
			idx = i
	_check("clicking the problem opens the script at that line", vc.press_issue(idx))
	await plugin.get_tree().process_frame
	var se := EditorInterface.get_script_editor()
	var cur: Script = se.get_current_script() if se != null else null
	var ce: CodeEdit = plugin.executor.editing._open_code_edit(BROKEN)
	_check("script editor shows broken.gd at line 4", cur != null and cur.resource_path == BROKEN and ce != null
		and ce.get_caret_line() == 3, [cur.resource_path if cur != null else null, ce.get_caret_line() if ce != null else null])

	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}

@tool
extends RefCounted
## M8 UI pass (scripts/m8_ui.ps1): the Dock laid out like Claude Code's terminal UI. A second Dock is put into
## frames of fixed sizes - as narrow as the panel allows, medium, wide; short and tall - and filled with every
## card at once with long, realistic text. Checks:
##   - the Dock never needs more width than the panel gives it (that pushed buttons out of reach before);
##   - every button is inside the panel, or inside a scroll area that can bring it into view;
##   - the card that waits for the developer is the last one, right above the input, with a primary button;
##   - the keys the hint line names do what it says (1 2 3, Enter, Shift+Enter, Shift+Tab, Esc).
## No Runtime is needed: the cards are given what the Runtime would send. In the windowed editor every frame is
## also saved as a picture (docs/m8/ui/).

const AgentDock := preload("res://addons/godotforge/dock.gd")
const UI := preload("res://addons/godotforge/ui.gd")
const SIZES := [Vector2(300, 540), Vector2(340, 680), Vector2(460, 860)]
const LONG := "res://scenes/levels/world_01/characters/player/scripts/player_controller_with_a_long_name.gd"

var plugin
var checks: Array = []
var _frame: Panel
var _events: Array = []
var _drawn_n := 0   # how many texts the last _drawn_contrast looked at


func _init(p) -> void:
	plugin = p


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge M8 UI: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


## Longer than the Dock's refresh tick (0.25 s), which moves the waiting card down.
func _settle() -> void:
	await plugin.get_tree().create_timer(0.4).timeout


func _frames(n := 3) -> void:
	for i in n:
		await plugin.get_tree().process_frame


func _new_dock(size: Vector2, theme: Theme = null):
	if _frame != null:
		_frame.queue_free()
	_frame = Panel.new()
	_frame.position = Vector2(40, 40)
	_frame.size = size
	_frame.z_index = 100
	var ground := StyleBoxFlat.new()   # the Dock's panel: the editor's base colour (UI.SURFACE)
	ground.bg_color = UI.SURFACE
	_frame.add_theme_stylebox_override("panel", ground)
	_frame.theme = theme
	EditorInterface.get_base_control().add_child(_frame)
	var dock = AgentDock.new()
	dock.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_frame.add_child(dock)
	for s in ["send_requested", "cancel_requested", "egress_allowed", "egress_declined", "audit_requested", "copy_session_id_requested"]:
		dock.connect(s, func(a = null): _events.append([s, a]))
	dock.card.apply_requested.connect(func(id, ex): _events.append(["apply", id]))
	dock.card.reject_requested.connect(func(id): _events.append(["reject", id]))
	dock.plan_card.confirm_requested.connect(func(id): _events.append(["confirm", id]))
	dock.question_card.answered.connect(func(id, opt, t): _events.append(["answered", opt]))
	dock.exec_card.decided.connect(func(id, d): _events.append(["exec", d]))
	dock.set_status("Runtime: 已连接 (0.2.0-beta) · 索引 52 个文件")
	dock.set_connected(true)
	dock.set_providers([
		{"id": "deepseek", "label": "DeepSeek", "model": "deepseek-chat", "kind": "cloud", "available": true, "egress": true},
		{"id": "local", "label": "本地模型（llama.cpp / OpenAI 兼容）", "model": "qwen3.5-4b-q4km", "kind": "local", "available": false,
			"unavailable_reason": "无法连接 127.0.0.1:8080"}], "deepseek")
	dock.set_errors([{"file": LONG, "line": 17, "kind": "error",
		"message": "Invalid access to property or key 'velocity' on a base object of type 'null instance'. This is a very long engine message."}])
	await _frames(4)
	return dock


func _fill(dock) -> void:
	dock.user_line("给玩家加一个冲刺：按 Shift 后 0.2 秒内速度翻倍，随后 1 秒冷却，冷却时头顶显示提示文字")
	dock.append_delta("我先看一下玩家脚本和场景结构，然后会问你一个设计问题，再提出计划。")
	dock.end_answer()
	dock.tool_line("查看 ", "script.read ok")
	dock.tool_line("查看 ", "scene.inspect ok")
	dock.tool_line("计划 ", "plan.propose INVALID_ARGUMENT")
	dock.question_card.show_question({"question_id": "q1", "checkpoint": "CP-DECISION",
		"question": "冲刺用哪个按键？工程里目前没有 dash 输入动作，需要新建一个。",
		"options": [{"id": "a", "label": "Shift（新建 dash 动作）", "pros": "最常见", "cons": "要改 project.godot"},
			{"id": "b", "label": "双击方向键", "pros": "不用新按键", "cons": "实现更复杂，容易误触"},
			{"id": "c", "label": "鼠标右键", "pros": "", "cons": "与现有操作习惯不一致"}],
		"recommended": "a", "allow_free_text": true})
	dock.question_card.set_state("ANSWERED")
	dock.plan_card.show_plan({"plan_id": "p1", "summary": "给 player.gd 加冲刺：Shift 触发，0.2 秒内速度 ×2.5，随后 1 秒冷却，冷却时头顶 Label 显示提示。",
		"steps": [{"index": 1, "title": "新建 dash 输入动作（Shift）", "files": ["res://project.godot"], "status": "pending"},
			{"index": 2, "title": "在 player.tscn 的 Player 下加 CooldownLabel", "files": [LONG.replace(".gd", ".tscn")], "status": "pending"},
			{"index": 3, "title": "在 player.gd 实现冲刺与冷却", "files": [LONG], "detail": "导出 dash_speed_multiplier、dash_duration、dash_cooldown", "status": "pending"}],
		"acceptance": ["按 Shift 后 0.2 秒内速度约为 500", "冷却期间头顶显示“冷却中”"]})
	dock.plan_card.update_plan({"plan_id": "p1", "state": "CONFIRMED", "steps": [{"index": 1, "title": "新建 dash 输入动作（Shift）", "status": "done"},
		{"index": 2, "title": "在 player.tscn 的 Player 下加 CooldownLabel", "status": "done"},
		{"index": 3, "title": "在 player.gd 实现冲刺与冷却", "status": "running"}]})
	dock.card.show_step({"step_id": "s1", "title": "在 player.gd 实现冲刺与冷却", "plan_id": "p1", "plan_step": 3,
		"items": [{"item_id": "i1", "tool": "script.edit", "summary": "修改 %s（+35 -2 行）" % LONG, "status": "proposed",
				"proposed": {"kind": "text", "path": LONG},
				"api_warnings": [{"line": 41, "found": "move_and_slide", "suggestion": "move_and_slide(velocity, Vector2.UP) → move_and_slide()（Godot 4 中速度放在 velocity 属性里）", "source": "godot_3to4"},
					{"line": 57, "found": "Input.is_action_down", "suggestion": "Input 没有 is_action_down，是不是 is_action_pressed？", "source": "reference"}]},
			{"item_id": "i2", "tool": "node.add", "summary": "在 Player 下添加 CooldownLabel（Label）", "status": "proposed"}],
		"undo_scope": {"script": true, "scene": true},
		"semantic": {"scenes": [{"path": "res://scenes/player.tscn", "new": false, "nodes": [{"node_path": "CooldownLabel",
				"changes": [{"what": "added", "type": "Label"}, {"what": "property", "property": "position", "value": "Vector2(0, -48)"}]}]}],
			"scripts": [{"path": LONG, "new": false, "symbols": [{"kind": "export", "name": "dash_speed_multiplier", "change": "added"},
				{"kind": "export", "name": "dash_duration", "change": "added"}, {"kind": "func", "name": "_dash", "change": "added"},
				{"kind": "func", "name": "_physics_process", "change": "changed"}]}],
			"impact": [{"path": "res://scenes/main.tscn", "kind": "instance", "via": "res://scenes/player.tscn"},
				{"path": "res://scenes/levels/level_02_with_a_rather_long_name.tscn", "kind": "instance", "via": "res://scenes/player.tscn"}],
			"impact_total": 3}})
	dock.exec_card.show_request({"request_id": "r1", "session_id": "s", "tool": "validate.run", "project_option": true,
		"summary": "运行验证：L1~L4，包括已确认的两个功能测试", "levels": ["L1", "L2", "L3", "L4"], "tests": ["test-dash-speed", "test-cooldown-label"]})
	dock.set_running(false)
	dock.set_waiting(true)
	await _settle()


## M10: the same cards with English content, for the English interface.
func _fill_en(dock) -> void:
	dock.set_status(UI.t("Runtime: 已连接 (%s)") % "0.2.0-beta" + UI.t(" · 索引 %d 个文件") % 52)
	dock.set_providers([
		{"id": "deepseek", "label": "DeepSeek", "model": "deepseek-chat", "kind": "cloud", "available": true, "egress": true},
		{"id": "local", "label": "Local model (llama.cpp / OpenAI-compatible)", "model": "qwen3.5-4b-q4km", "kind": "local",
			"available": false, "unavailable_reason": "cannot reach 127.0.0.1:8080"}], "deepseek")
	dock.user_line("Give the player a dash: Shift doubles the speed for 0.2 s, then a 1 s cooldown with a hint above the head")
	dock.append_delta("I'll look at the player script and the scene first, then ask you one design question and propose a plan.")
	dock.end_answer()
	dock.tool_line(UI.t("查看 "), "script.read ok")
	dock.tool_line(UI.t("查看 "), "scene.inspect ok")
	dock.tool_line(UI.t("计划 "), "plan.propose INVALID_ARGUMENT")
	dock.question_card.show_question({"question_id": "q1", "checkpoint": "CP-DECISION",
		"question": "Which key should dash use? The project has no dash input action yet, so one has to be created.",
		"options": [{"id": "a", "label": "Shift (new dash action)", "pros": "the most common", "cons": "changes project.godot"},
			{"id": "b", "label": "Double-tap a direction", "pros": "no new key", "cons": "harder to build, easy to trigger by accident"},
			{"id": "c", "label": "Right mouse button", "pros": "", "cons": "unlike the existing controls"}],
		"recommended": "a", "allow_free_text": true})
	dock.question_card.set_state("ANSWERED")
	dock.plan_card.show_plan({"plan_id": "p1", "summary": "Add a dash to player.gd: Shift triggers it, speed ×2.5 for 0.2 s, then a 1 s cooldown with a Label above the head.",
		"steps": [{"index": 1, "title": "Create the dash input action (Shift)", "files": ["res://project.godot"], "status": "pending"},
			{"index": 2, "title": "Add CooldownLabel under Player in player.tscn", "files": [LONG.replace(".gd", ".tscn")], "status": "pending"},
			{"index": 3, "title": "Implement dash and cooldown in player.gd", "files": [LONG], "detail": "export dash_speed_multiplier, dash_duration, dash_cooldown", "status": "pending"}],
		"acceptance": ["speed is about 500 within 0.2 s of pressing Shift", "\"Cooling down\" shows above the head during the cooldown"]})
	dock.plan_card.update_plan({"plan_id": "p1", "state": "CONFIRMED", "steps": [{"index": 1, "title": "Create the dash input action (Shift)", "status": "done"},
		{"index": 2, "title": "Add CooldownLabel under Player in player.tscn", "status": "done"},
		{"index": 3, "title": "Implement dash and cooldown in player.gd", "status": "running"}]})
	dock.card.show_step({"step_id": "s1", "title": "Implement dash and cooldown in player.gd", "plan_id": "p1", "plan_step": 3,
		"items": [{"item_id": "i1", "tool": "script.edit", "summary": "Change %s (+35 -2 lines)" % LONG, "status": "proposed",
				"proposed": {"kind": "text", "path": LONG},
				"api_warnings": [{"line": 41, "found": "move_and_slide", "suggestion": "move_and_slide(velocity, Vector2.UP) → move_and_slide() (Godot 4 keeps the speed in the velocity property)", "source": "godot_3to4"},
					{"line": 57, "found": "Input.is_action_down", "suggestion": "Input has no is_action_down; did you mean is_action_pressed?", "source": "reference"}]},
			{"item_id": "i2", "tool": "node.add", "summary": "Add CooldownLabel (Label) under Player", "status": "proposed"}],
		"undo_scope": {"script": true, "scene": true},
		"semantic": {"scenes": [{"path": "res://scenes/player.tscn", "new": false, "nodes": [{"node_path": "CooldownLabel",
				"changes": [{"what": "added", "type": "Label"}, {"what": "property", "property": "position", "value": "Vector2(0, -48)"}]}]}],
			"scripts": [{"path": LONG, "new": false, "symbols": [{"kind": "export", "name": "dash_speed_multiplier", "change": "added"},
				{"kind": "export", "name": "dash_duration", "change": "added"}, {"kind": "func", "name": "_dash", "change": "added"},
				{"kind": "func", "name": "_physics_process", "change": "changed"}]}],
			"impact": [{"path": "res://scenes/main.tscn", "kind": "instance", "via": "res://scenes/player.tscn"},
				{"path": "res://scenes/levels/level_02_with_a_rather_long_name.tscn", "kind": "instance", "via": "res://scenes/player.tscn"}],
			"impact_total": 3}})
	# every level line and the no-functional-check note: longer in English than the Dock is wide
	dock.validation_card.update({"report_id": "v1", "state": "done", "report": {"overall_status": "failed",
		"levels": {"L1": {"status": "passed"}, "L2": {"status": "passed"}, "L3": {"status": "error"}, "L4": {"status": "not_run"}},
		"functional_validation": false, "summary": "L3: the main scene failed to start"}})
	dock.exec_card.show_request({"request_id": "r1", "session_id": "s", "tool": "validate.run", "project_option": true,
		"summary": "Run validation: L1–L4, including the two confirmed functional tests", "levels": ["L1", "L2", "L3", "L4"], "tests": ["test-dash-speed", "test-cooldown-label"]})
	dock.set_running(false)
	dock.set_waiting(true)
	await _settle()


const HAN_RE := "[\\x{4e00}-\\x{9fff}\\x{3000}-\\x{303f}\\x{ff00}-\\x{ffef}]"


## Visible text in the Dock that holds Chinese: labels, buttons, rich text, placeholders and tooltips.
func _chinese_text(dock) -> Array:
	var re := RegEx.create_from_string(HAN_RE)
	var out: Array = []
	for n in dock.find_children("*", "Control", true, false):
		var c := n as Control
		if not c.is_visible_in_tree():
			continue
		var texts: Array = [c.tooltip_text]
		if c is Label or c is Button or c is LineEdit:
			texts.append(c.text)
		if c is RichTextLabel:
			texts.append((c as RichTextLabel).get_parsed_text())
		if c is LineEdit or c is TextEdit:
			texts.append(c.placeholder_text)
		if c is OptionButton:
			for i in (c as OptionButton).item_count:
				texts.append((c as OptionButton).get_item_text(i))
		for t in texts:   # as drawn: the editor may translate a control's text through its own catalog
			if re.search(str(t)) != null or re.search(c.atr(str(t))) != null:
				out.append("%s %s「%s」" % [c.get_class(), c.name, str(t).left(40)])
	return out


## Buttons the developer could never reach: outside the panel and not inside a scroll area that can show them.
func _unreachable(dock) -> Array:
	var bad: Array = []
	var panel := Rect2(dock.get_global_rect())
	for n in dock.find_children("*", "BaseButton", true, false):
		var b := n as Control
		if not b.is_visible_in_tree():
			continue
		var r := b.get_global_rect()
		var scroll := _scroll_parent(b, dock)
		var area: Rect2 = panel if scroll == null else (scroll.get_global_rect() as Rect2).intersection(panel)
		var horizontally_ok := r.position.x >= panel.position.x - 1 and r.end.x <= panel.end.x + 1
		if scroll != null:
			horizontally_ok = horizontally_ok or scroll.horizontal_scroll_mode != ScrollContainer.SCROLL_MODE_DISABLED
		var vertically_ok := scroll != null or (r.position.y >= panel.position.y - 1 and r.end.y <= panel.end.y + 1)
		if not (horizontally_ok and vertically_ok) or (scroll != null and area.size.y < 20):
			bad.append("%s「%s」" % [b.get_class(), (b as Button).text if b is Button else ""])
	return bad


## The deepest visible controls that need more width than the panel has: what makes the Dock too wide.
func _too_wide(dock, width: float) -> Array:
	var out: Array = []
	for n in dock.find_children("*", "Control", true, false):
		var c := n as Control
		if not c.is_visible_in_tree() or c.get_combined_minimum_size().x <= width:
			continue
		var child_too := false
		for k in c.get_children():
			if k is Control and (k as Control).visible and (k as Control).get_combined_minimum_size().x > width:
				child_too = true
		if not child_too:
			out.append("%s %s %d「%s」" % [c.get_class(), c.name, int(c.get_combined_minimum_size().x),
				str(c.get("text") if c.get("text") != null else "").left(40)])
	return out


## Cards drawn as "waiting" (the accent frame), whatever their state.
func _lit_cards(dock) -> Array:
	return [dock.exec_card, dock.question_card, dock.plan_card, dock.txn_card, dock.card, dock._egress_box].filter(
		func(c): return (c as Control).visible and bool((c as Control).get_meta("gf_lit", false)))


## Visible labels and buttons whose text is smaller than 11 px at the editor's scale.
func _small_text(dock) -> Array:
	var floor_px := int(round(11 * UI.SCALE))
	var out: Array = []
	for n in dock.find_children("*", "Control", true, false):
		var c := n as Control
		if not (c is Label or c is Button) or not c.is_visible_in_tree() or str(c.get("text")) == "":
			continue
		var fs := c.get_theme_font_size("font_size")
		if fs < floor_px:
			out.append("%s %d「%s」" % [c.get_class(), fs, str(c.get("text")).left(20)])
	return out


## Text colour pairs below 4.5:1 with the current tokens.
func _contrast_report() -> Array:
	var bad: Array = []
	var lit := UI.CARD_BG.lerp(UI.ACCENT, 0.07)
	var pairs := [["正文/卡片", UI.INK, UI.CARD_BG], ["次要/卡片", UI.DIM, UI.CARD_BG], ["次要/等待卡片", UI.DIM, lit],
		["次要/面板", UI.DIM, UI.SURFACE], ["次要/输入框", UI.DIM, UI.FIELD_BG], ["强调文字/等待卡片", UI.ACCENT_TEXT, lit],
		["强调文字/面板", UI.ACCENT_TEXT, UI.SURFACE], ["白字/主按钮", Color.WHITE, UI.ACCENT_FILL],
		["警告/面板", UI.WARN, UI.SURFACE], ["成功/卡片", UI.OK, UI.CARD_BG], ["错误/卡片", UI.ERROR, UI.CARD_BG],
		["计划档/输入框", UI.LEVEL["plan"], UI.FIELD_BG], ["自动档/输入框", UI.LEVEL["auto"], UI.FIELD_BG],
		["正文/开发者的话", UI.INK, UI.USER_BG], ["次要/开发者的话", UI.DIM, UI.USER_BG],
		["正文/主选项行", UI.INK, UI.MAIN_ROW], ["强调文字/主选项行", UI.ACCENT_TEXT, UI.MAIN_ROW], ["次要/主选项行", UI.DIM, UI.MAIN_ROW]]
	for p in pairs:
		var r := UI.contrast(p[1], p[2])
		if r < 4.5:
			bad.append("%s %.2f" % [p[0], r])
	return bad


## M10 phase three: the text as it is drawn - every visible label, button and text run in the Dock, its font colour
## against the ground under it (its own box, else the nearest panel's, else the Dock's), below 4.5:1.
func _drawn_contrast(dock) -> Array:
	var bad: Array = []
	_drawn_n = 0
	for n in dock.find_children("*", "Control", true, false):
		var c := n as Control
		if not c.is_visible_in_tree():
			continue
		var fg: Color
		if c is RichTextLabel:
			if (c as RichTextLabel).get_parsed_text().strip_edges() == "":
				continue
			fg = c.get_theme_color("default_color")
		elif c is Label or (c is Button and not (c as Button).disabled):
			if str(c.get("text")).strip_edges() == "":
				continue
			fg = c.get_theme_color("font_color")
		else:
			continue
		_drawn_n += 1
		var bg := _ground(c, dock)
		var r := UI.contrast(fg, bg)
		if r < 4.5:
			bad.append("%s %.2f「%s」" % [c.get_class(), r, str(c.get("text") if not (c is RichTextLabel) else c.get_parsed_text()).strip_edges().left(16)])
	return bad


func _ground(c: Control, stop: Node) -> Color:
	var chain: Array = []
	var n: Node = c
	while n != null and n != stop.get_parent():
		if n is Control:
			var sb: StyleBox = null
			if n is Button and not (n as Button).flat:
				sb = (n as Control).get_theme_stylebox("normal")
			elif n is PanelContainer or n is Panel:
				sb = (n as Control).get_theme_stylebox("panel")
			if sb is StyleBoxFlat and (sb as StyleBoxFlat).draw_center and (sb as StyleBoxFlat).bg_color.a > 0.0:
				chain.append((sb as StyleBoxFlat).bg_color)
				if (sb as StyleBoxFlat).bg_color.a >= 1.0:
					break
		n = n.get_parent()
	var g := UI.SURFACE
	for i in range(chain.size() - 1, -1, -1):
		var b: Color = chain[i]
		g = g.lerp(Color(b, 1.0), b.a)
	return g


func _scroll_parent(n: Node, stop: Node) -> ScrollContainer:
	var p := n.get_parent()
	while p != null and p != stop:
		if p is ScrollContainer:
			return p
		p = p.get_parent()
	return null


func _shot(dock, name: String) -> void:
	if DisplayServer.get_name() == "headless":
		return
	await plugin.get_tree().create_timer(0.3).timeout
	var img: Image = EditorInterface.get_base_control().get_viewport().get_texture().get_image()
	var r := Rect2i(_frame.get_global_rect())
	img = img.get_region(r.intersection(Rect2i(Vector2i.ZERO, img.get_size())))
	var dir := ProjectSettings.globalize_path("res://").path_join("../docs/m8/ui").simplify_path()
	DirAccess.make_dir_recursive_absolute(dir)
	img.save_png(dir.path_join(name + ".png"))


func _key(dock, code: Key, shift := false) -> void:
	var e := InputEventKey.new()
	e.keycode = code
	e.pressed = true
	e.shift_pressed = shift
	dock._input.gui_input.emit(e)


func run() -> Dictionary:
	for size in SIZES:
		var dock = await _new_dock(size)
		await _fill(dock)
		var tag := "%dx%d" % [int(size.x), int(size.y)]
		var need: Vector2 = dock.get_combined_minimum_size()
		_check("%s: the Dock fits its panel (needs %d px wide)" % [tag, int(need.x)], need.x <= size.x + 0.5 and need.y <= size.y + 0.5,
			_too_wide(dock, size.x))
		var bad := _unreachable(dock)
		_check("%s: every button can be reached" % tag, bad.is_empty(), bad)
		var pending = dock.pending_card()
		_check("%s: the execution request waits; it is the last card, right above the input" % tag,
			pending == dock.exec_card and dock._action_box.get_children().filter(func(c): return c.visible).back() == dock.exec_card)
		_check("%s: the plan level's 本项目一直允许 is offered between the two" % tag,
			dock.exec_card.find_children("*", "Button", true, false).filter(func(b): return b.has_meta(UI.KEY_META)).map(func(b): return b.text)
			== ["本会话允许", "本项目一直允许", "拒绝"])
		var primary := UI.button_for_key(dock.exec_card, 0)
		_check("%s: it has one primary button (本会话允许), in view" % tag, primary != null and primary.text == "本会话允许"
			and Rect2(dock._action.get_global_rect()).grow(1).encloses(primary.get_global_rect()),
			[primary.text if primary else null, dock._action.get_global_rect(), primary.get_global_rect() if primary else null])
		# M10 UI phase one: the card says what is needed; the input only says why it is locked, the hint line the keys
		_check("%s: the next step is said once, on the card" % tag,
			dock._input.placeholder_text == "处理完上面的卡片后可以继续输入" and dock._hint.text.begins_with("数字键选择")
			and not dock._hint.text.contains("需要你") and not dock._input.placeholder_text.contains("允许"),
			[dock._input.placeholder_text, dock._hint.text])
		var lit := _lit_cards(dock)
		_check("%s: one card is drawn as waiting - the one that waits (the change group above it waits too, unlit)" % tag,
			lit == [dock.exec_card] and UI.is_pending(dock.card), lit.map(func(c): return c.name))
		var small := _small_text(dock)
		_check("%s: no text below 11 px at the editor's scale" % tag, small.is_empty(), small)
		var model: String = dock._providers.text
		var pf: Font = dock._providers.get_theme_font("font")
		var mw: float = pf.get_string_size(model, HORIZONTAL_ALIGNMENT_LEFT, -1, dock._providers.get_theme_font_size("font_size")).x
		_check("%s: the model shows its service (with the model when it fits); 验证 is a word unless narrow" % tag,
			model in ["DeepSeek", "DeepSeek · deepseek-chat"] and mw + dock._providers.get_theme_stylebox("normal").get_minimum_size().x + (0.0 if dock._providers.has_theme_icon_override("arrow") else dock._providers.get_theme_icon("arrow").get_width()) <= dock._providers.size.x
			and dock._validate_btn.text == ("✓" if size.x < 320 else "验证"),
			[model, mw, dock._providers.size.x, dock._providers.get_theme_stylebox("normal").get_minimum_size().x, dock._providers.get_theme_icon("arrow").get_width(), dock._providers.get_theme_font_size("font_size"), UI.FONT, dock._validate_btn.text])
		_check("%s: the level is a pill in its colour (计划: blue), its background drawn" % tag,
			dock._mode.get_theme_color("font_color") == UI.LEVEL["plan"] and dock._mode.has_theme_stylebox_override("normal")
			and not dock._mode.flat)
		await _shot(dock, "dock_" + tag)

	# ---- keys (the medium size) -----------------------------------------------------------------
	var d = await _new_dock(SIZES[1])
	await _fill(d)
	_events.clear()
	_key(d, KEY_3)   # exec card: 1 本会话允许 · 2 本项目一直允许 · 3 拒绝
	await _frames(2)
	_check("key 3 on the waiting card presses its third button (拒绝)", _events.has(["exec", "deny"]), _events)
	d.exec_card.set_state("DENIED")
	await _settle()
	_check("the change group is now the card that waits (it stays where it appeared in the chat)", d.pending_card() == d.card)
	var sem_line: String = d.card.semantic_summary()
	_check("semantic diff (2.16, G9-1): one summary line under the title", sem_line ==
		"1 个场景 · 1 个节点 · 脚本：+导出变量 2、+函数 1、~函数 1 · 影响 3 个文件", sem_line)
	var sem_detail: PackedStringArray = d.card.semantic_lines()
	_check("semantic diff details: per node and per declaration, folded", sem_detail.has("    CooldownLabel：新增（Label）；position = Vector2(0, -48)")
		and sem_detail.has("    ~ 函数 _physics_process") and d.card.find_children("SemanticDetail", "", true, false).size() == 1
		and not d.card.find_children("SemanticDetail", "", true, false)[0].is_visible_in_tree(), sem_detail)
	var opened: Array = []
	d.card.open_requested.connect(func(p): opened.append(p))
	_check("an affected file opens from the card", d.card.open_impact(1) and opened == ["res://scenes/levels/level_02_with_a_rather_long_name.tscn"]
		and not d.card.open_impact(2), opened)
	var warn_lines: PackedStringArray = d.card.api_warning_lines()
	_check("API warnings (2.14) show on the change group: the first one in view, the rest folded",
		warn_lines.size() == 2 and warn_lines[0].contains("第 41 行") and d.card.find_children("*", "Label", true, false).any(
			func(l): return l.is_visible_in_tree() and l.text.begins_with("⚠ 可能不是 Godot 4 的写法（2 处）")), warn_lines)
	_events.clear()
	_key(d, KEY_ENTER)
	await _frames(2)
	_check("Enter presses the primary button (应用)", _events.size() == 1 and _events[0][0] == "apply", _events)
	d.card.update_step({"step_id": "s1", "state": "APPLIED", "items": []})
	await _settle()
	_check("an applied change group shrinks: its items folded away, 撤销 stays with it in the chat",
		d.card.find_children("*", "CheckBox", true, false).filter(func(c): return c.is_visible_in_tree()).is_empty()
		and d.card.press("undo") == true)
	d.card.update_step({"step_id": "s1", "state": "UNDONE", "items": []})
	d.plan_card.show_plan({"plan_id": "p2", "summary": "修正冷却提示的位置", "steps": [{"index": 1, "title": "把 CooldownLabel 移到头顶上方 48 像素", "files": [], "status": "pending"}]})
	await _settle()
	_check("a new plan is now the waiting card, at the end of the chat", d.pending_card() == d.plan_card
		and d._action_box.get_children().filter(func(c): return c.visible).back() == d.plan_card)
	_events.clear()
	_key(d, KEY_1)
	await _frames(2)
	_check("key 1 confirms the plan", _events.has(["confirm", "p2"]), _events)

	d.question_card.show_question({"question_id": "q2", "checkpoint": "CP-CLARIFY", "question": "冷却提示显示什么文字？",
		"options": [{"id": "x", "label": "冷却中"}, {"id": "y", "label": "倒计时秒数"}], "recommended": "x", "allow_free_text": true})
	await _settle()
	_events.clear()
	_key(d, KEY_2)
	await _frames(2)
	_key(d, KEY_ENTER)
	await _frames(2)
	_check("question: 2 picks the second option, Enter answers with it", _events.has(["answered", "y"]), _events)

	# ---- several questions in one card (M8 plan level) ----------------------------------------------
	var batch_answers: Array = []
	d.question_card.answered_batch.connect(func(id, answers): batch_answers.append(answers))
	d.question_card.show_question({"question_id": "q3", "checkpoint": "CP-DECISION", "question": "2 个问题需要你决定", "options": [],
		"allow_free_text": true, "questions": [
			{"id": "key", "question": "冲刺用哪个键？", "options": [{"id": "shift", "label": "Shift"}, {"id": "dbl", "label": "双击方向键"}], "recommended": "shift"},
			{"id": "time", "question": "冲刺多久？", "options": [{"id": "t02", "label": "0.2 秒"}, {"id": "t04", "label": "0.4 秒"}], "recommended": "t02"}]})
	await _settle()
	var bad3 := _unreachable(d)
	_check("several questions: one card, every option reachable", d.pending_card() == d.question_card and bad3.is_empty(), bad3)
	_key(d, KEY_2)   # question 1: 双击方向键, then on to question 2
	await _frames(2)
	_key(d, KEY_2)   # question 2: 0.4 秒
	await _frames(2)
	_key(d, KEY_ENTER)
	await _frames(2)
	_check("several questions: number keys answer them in turn, Enter sends all",
		batch_answers.size() == 1 and batch_answers[0] == [{"id": "key", "option_id": "dbl"}, {"id": "time", "option_id": "t04"}], batch_answers)

	# ---- typing ---------------------------------------------------------------------------------
	d.set_waiting(false)
	d.question_card.set_state("ANSWERED")
	d.plan_card.update_plan({"plan_id": "p2", "state": "COMPLETED"})
	await _settle()
	_check("nothing waits: the input is editable and the hint names the level", d.pending_card() == null and d._input.editable
		and d._hint.text.contains("计划：") and d._hint.text.contains("Shift+Tab"), d._hint.text)
	d._input.text = "第一行"
	_key(d, KEY_ENTER, true)
	await _frames(1)
	_check("Shift+Enter does not send", not _events.any(func(e): return e[0] == "send_requested"))
	_events.clear()
	d._input.text = "为什么角色不动？"
	_key(d, KEY_ENTER)
	await _frames(2)
	_check("Enter sends; the message shows as ❯ …", _events.has(["send_requested", "为什么角色不动？"])
		and d.log_text().contains("❯ 为什么角色不动？") and d._input.text == "", _events)
	var before: String = d.level()
	_key(d, KEY_TAB, true)
	_check("Shift+Tab switches the permission level", d.level() != before and d.mode() == "execute", [before, d.level()])
	d.set_running(true)
	await _settle()
	_check("while running: one 停止 button instead of 发送", d._cancel_btn.visible and not d._send_btn.visible)
	_events.clear()
	_key(d, KEY_ESCAPE)
	_check("Esc stops the task", _events.any(func(e): return e[0] == "cancel_requested"), _events)
	d.set_running(false)

	# ---- title bar and input height (FRONTEND.md 5.2) -------------------------------------------
	var bar: Node = d._settings_btn.get_parent()
	_check("title bar: the conversation's name on the left, then ⚙ · 🕘 · ＋ on the right",
		d._title.get_parent() == bar and d._history_btn.get_parent() == bar and d._new_btn.get_parent() == bar
		and d._title.get_index() < d._settings_btn.get_index() and d._settings_btn.get_index() < d._history_btn.get_index()
		and d._history_btn.get_index() < d._new_btn.get_index(), [d._title.get_index(), d._settings_btn.get_index(),
		d._history_btn.get_index(), d._new_btn.get_index()])
	var first := d.conversation_title()
	d._on_new_conversation()
	d.user_line("为什么角色不动？")
	d.user_line("再看看跳跃")
	_check("title bar: the name is the conversation's first message (a new conversation, a new name)",
		first != "新对话" and d.conversation_title() == "为什么角色不动？", [first, d.conversation_title()])
	_events.clear()
	d.press_audit()
	d.press_copy_session_id()
	_check("title menu (FRONTEND.md 5.2): a click on the name offers this conversation's audit report and its session ID",
		d._title is MenuButton and d.title_menu_items() == PackedStringArray(["📄 本对话的审计报告", "复制会话 ID"])
		and _events.map(func(e): return e[0]) == ["audit_requested", "copy_session_id_requested"]
		and d._title.tooltip_text.contains("审计报告"), [d.title_menu_items(), _events])
	_check("the settings page no longer has the audit report (it belongs to a conversation)",
		not d._settings.find_children("*", "Button", true, false).any(func(b): return (b as Button).text.contains("审计报告")))
	_check("✓ validate sits in the composer, left of send", d._validate_btn.get_parent() == d._send_btn.get_parent()
		and d._validate_btn.get_index() < d._send_btn.get_index())
	var heights := []
	var h: float = d._input.get_line_height()
	var ok_h := true
	for n in range(1, 8):
		var lines := PackedStringArray()
		for i in n:
			lines.append("第 %d 行" % (i + 1))
		d._input.text = "\n".join(lines)
		d._fit_input()
		await _frames(2)
		var want := clampf(n + 0.5, 2.5, 5.5)
		heights.append([n, d.input_lines(), int(d._input.size.y)])
		ok_h = ok_h and is_equal_approx(d.input_lines(), want) and d._input.size.y >= want * h - 1.0
	_check("input: 2.5 lines high for 1-2 lines, +1 line from the third, at most 5.5 (line height %d px)" % int(h), ok_h, heights)
	d._input.text = "很长的一行，".repeat(40)
	d._fit_input()
	await _frames(2)
	_check("input: a long line that wraps counts as several lines", d.input_lines() >= 3.5, d.input_lines())
	var need3: Vector2 = d.get_combined_minimum_size()
	_check("input at 5.5 lines: the Dock still fits its panel", need3.y <= SIZES[1].y + 0.5 and need3.x <= SIZES[1].x + 0.5, need3)
	d._input.text = ""
	d._fit_input()
	await _frames(2)
	_check("input: back to 2.5 lines when emptied", is_equal_approx(d.input_lines(), 2.5), d.input_lines())
	d._on_new_conversation()
	_check("＋ new conversation: the title is 新对话 again", d.conversation_title() == "新对话", d.conversation_title())
	d.set_status("Runtime: 离线（测试）")
	d.set_connected(false)
	await _frames(1)
	_check("offline: the reason shows on the hint line, the dot's tooltip has it", d._hint.text.contains("离线（测试）")
		and d._dot.tooltip_text.contains("离线（测试）"), d._hint.text)
	d.set_connected(true)
	d.set_status("Runtime: 已连接 (0.2.0-beta) · 索引 52 个文件")

	# ---- new conversation and past conversations (FRONTEND.md 4.2) --------------------------------
	var hist_events := []
	d.history_requested.connect(func(before): hist_events.append(["list", before]))
	d.conversation_open_requested.connect(func(sid): hist_events.append(["open", sid]))
	d.set_history_supported(false)
	await _frames(1)
	_check("🕘 is off when the Runtime has no `conversations`", d._history_btn.disabled)
	d.set_history_supported(true)
	d.user_line("加一个二段跳")
	d.note("一条提示")
	await _frames(1)
	d._history_btn.button_pressed = true
	await _settle()
	_check("🕘 shows the past conversations instead of the chat and asks for the newest page",
		d.history_visible() and not d._log.visible and hist_events == [["list", ""]], hist_events)
	d.show_history([
		{"session_id": "s-now", "title": "加一个二段跳", "mode": "execute", "state": "COMPLETED", "waiting": false, "running": false,
			"updated_at": Time.get_datetime_string_from_system(true)},
		{"session_id": "s-old", "title": "为什么角色不动？这是一条很长很长很长很长很长很长很长很长的第一条消息，用来检查省略", "mode": "execute",
			"state": "COMPLETED", "waiting": false, "running": false, "updated_at": "2026-11-01T08:00:00Z"},
		{"session_id": "s-wait", "title": "调一下跳跃高度", "mode": "execute", "state": "ACTIVE", "waiting": true, "running": false,
			"updated_at": "2026-11-20T08:00:00Z"}], "2026-11-01T08:00:00Z|s-old", "s-now")
	await _settle()
	var rows: Array = d.history_rows()
	_check("rows: the one waiting for you first; the current one cannot be opened again",
		rows.size() == 3 and rows[0]["session_id"] == "s-wait" and rows[1]["session_id"] == "s-now" and rows[1]["disabled"]
		and not rows[0]["disabled"], rows)
	var bad4 := _unreachable(d)
	var need4: Vector2 = d.get_combined_minimum_size()
	_check("past conversations: every button reachable, the Dock still fits (long titles are shortened)",
		bad4.is_empty() and need4.x <= SIZES[1].x + 0.5, {"unreachable": bad4, "need": need4})
	_check("加载更多 is offered when there are older conversations", d._history_more.visible)
	d._history_more.pressed.emit()
	_check("加载更多 asks for the next page", hist_events.back() == ["list", "2026-11-01T08:00:00Z|s-old"], hist_events)
	await _shot(d, "history_340")
	d.set_running(true)
	await _frames(1)
	_check("while a task runs, no other conversation can be opened", d.history_rows().all(func(r): return r["disabled"]))
	d.set_running(false)
	await _frames(1)
	d.press_history_row(2)
	_check("clicking a row asks to open that conversation", hist_events.back() == ["open", "s-old"], hist_events)
	d.show_chat()
	await _frames(1)
	d.card.show_step({"session_id": "s-now", "step_id": "st-x", "title": "旧的修改组", "state": "APPLIED", "items": []})
	await _frames(1)
	var card_was_shown: bool = d.card.visible
	d._on_new_conversation()
	await _settle()
	_check("＋ new conversation: an empty chat, the title is 新对话, the chat is shown",
		d.log_text().strip_edges() == "" and d.conversation_title() == "新对话" and d._log.visible and not d.history_visible()
		and card_was_shown and not d.card.visible, d.log_text().left(80))
	d.user_line("再看看跳跃")
	d.card_line("✓ 修改组：冲刺脚本（已应用）")
	_check("a rebuilt conversation shows card outcomes as one line", d.log_text().contains("✓ 修改组：冲刺脚本（已应用）"))

	# ---- M9 A9-3: Skills - /name hints in the input box --------------------------------------
	d.set_skills_supported(true)
	d.set_skills({"folder": "res://godotforge/skills/", "skills": [
		{"name": "enemy-setup", "description": "新建敌人场景的约定：节点结构、碰撞层、受伤与死亡信号"},
		{"name": "save-format", "description": "存档格式（JSON，user://save.json）"}],
		"problems": [{"file": "res://godotforge/skills/draft.md", "message": "开头缺少元数据（--- 之间的 name 与 description）"}]})
	var skill_asks := [0]
	d.skills_refresh_requested.connect(func(): skill_asks[0] += 1)
	d.type_input("/")
	_check("typing / lists the Skills under the input (and asks for the current list)",
		d.skill_hint_text().contains("/enemy-setup") and d.skill_hint_text().contains("/save-format") and skill_asks[0] == 1, d.skill_hint_text())
	d.type_input("/en")
	_check("/en narrows to enemy-setup", d.skill_hint_text().begins_with("/enemy-setup — ") and not d.skill_hint_text().contains("save-format"),
		d.skill_hint_text())
	_key(d, KEY_TAB)
	await _frames(1)
	_check("Tab completes the name", d.input_text() == "/enemy-setup ", d.input_text())
	d.type_input("/enemy-setup /sa")
	_check("a second /name is hinted too", d.skill_hint_text().begins_with("/save-format"), d.skill_hint_text())
	d.type_input("/zz")
	_check("an unknown name is said at once", d.skill_hint_text() == "没有名为 zz 的 Skill", d.skill_hint_text())
	d.type_input("把 /enemy-setup 用上")
	_check("no hint when the text does not start with /", d.skill_hint_text() == "")
	d.type_input("")

	# ---- settings page ------------------------------------------------------------------------
	d.show_egress_confirm("DeepSeek")
	d._settings_btn.button_pressed = true
	await _settle()
	_check("⚙ shows the settings page instead of the chat; a banner leads back to the card that waits",
		d._settings.visible and not d._log.visible and d.pending_card() == d._egress_box and d._back_banner.visible
		and d._back_banner.text.contains("确认外发"), d._back_banner.text)
	_check("settings: the Skills section lists them and says why a file cannot be used",
		d.skills_text().contains("/enemy-setup — 新建敌人场景") and d.skills_text().contains("⚠ draft.md：开头缺少元数据"), d.skills_text())
	var bad2 := _unreachable(d)
	_check("settings: every button can be reached", bad2.is_empty(), bad2)
	var need2: Vector2 = d.get_combined_minimum_size()
	_check("settings: the Dock still fits its panel (needs %d px wide)" % int(need2.x), need2.x <= SIZES[1].x + 0.5, _too_wide(d, SIZES[1].x))
	_check("settings: the page fits its width - no sideways scrolling (needs %d px)" % int(d._settings_page.get_combined_minimum_size().x),
		d._settings_page.get_combined_minimum_size().x <= d._settings.size.x + 0.5)
	await _shot(d, "settings_340")
	d.press_egress(false)
	d._settings_btn.button_pressed = false
	await _frames(2)
	_check("返回对话: the transcript is back", d._log.visible and not d._settings.visible)

	# ---- M10 UI phase one: the error strip ------------------------------------------------------
	var e = await _new_dock(SIZES[1])
	_check("error strip: a short action (修复) with the full name kept (修复这条报错)",
		e.errors_strip_visible() and e._explain_btn.text == "修复" and e.explain_label() == "修复这条报错"
		and e._errors.get_theme_color("font_color") == UI.WARN)
	e._errors_hide.pressed.emit()
	e.set_errors([{"file": LONG, "line": 17, "kind": "error",
		"message": "Invalid access to property or key 'velocity' on a base object of type 'null instance'. This is a very long engine message."}])
	var hidden_same := not e.errors_strip_visible()
	e.set_errors([{"file": LONG, "line": 30, "kind": "error", "message": "another one"}])
	_check("error strip: × puts it away until a new error is captured", hidden_same and e.errors_strip_visible())
	e.set_mode("ask")
	_check("error strip: in ask mode the action is 解释 (问为什么)", e._explain_btn.text == "解释" and e.explain_label() == "问为什么")
	e.set_mode("execute")
	e.set_running(true)
	await _settle()
	_check("running: the hint line counts the time and says Esc", e._hint.text.begins_with("运行中 0:0") and e._hint.text.ends_with("Esc 停止"),
		e._hint.text)
	_check("running: a thin progress line under the title bar", e._progress.visible and e._progress.indeterminate)
	e.set_running(false)
	await _settle()
	_check("not running: no progress line", not e._progress.visible)

	# ---- M10 UI phase two: the chat stream, the empty chat, the option rows ---------------------------
	e.clear_conversation()
	await _settle()
	_check("an empty chat offers example tasks", e.examples_visible(), e.log_text())
	e.use_example(AgentDock.EXAMPLES[0])
	_check("an example fills the input (to edit or send)", e._input.text == AgentDock.EXAMPLES[0])
	e._input.text = ""
	e.user_line("给玩家加一个冲刺")
	await _settle()
	var blocks: Array = e._action_box.get_children().filter(func(c): return c.has_meta("gf_user"))
	_check("the developer's message is a faint block; the transcript still reads ❯ …; the examples go",
		blocks.size() == 1 and blocks[0] is PanelContainer and e.log_text().contains("❯ 给玩家加一个冲刺")
		and not e.examples_visible(), e.log_text())
	e.append_delta("好的，我先看一下。")
	e.end_answer()
	_check("the AI's answer is body text, no symbol in front (● only in the transcript)",
		e.log_text().contains("● 好的，我先看一下。") and not e._action_box.get_children().any(
			func(c): return c is RichTextLabel and (c as RichTextLabel).get_parsed_text().begins_with("●")))
	e.tool_line("查看 ", "script.read ok")
	e.tool_line("查看 ", "scene.inspect ok")
	e.tool_line("查看 ", "project.search ok")
	e.tool_line("提议 ", "script.edit POLICY_DENIED")
	var groups: Array = e._action_box.get_children().filter(func(c): return c.has_meta("gf_tools"))
	var head: Button = groups[0].get_meta("head") if groups.size() == 1 else null
	_check("consecutive tool lines are one line: what was done, a failure in the warning colour",
		head != null and head.text.contains("查看了 3 项") and head.text.contains("提议了 1 处修改")
		and head.text.contains("1 个没有成功") and head.get_theme_color("font_color") == UI.WARN
		and not (groups[0].get_meta("det") as Control).visible, head.text if head != null else groups.size())
	if head != null:
		head.button_pressed = true
	_check("the group opens to its lines, under its line; the transcript keeps them (⎿ 查看 script.read ✓)",
		head != null and (groups[0].get_meta("det") as Control).visible and (groups[0].get_meta("det") as Node).get_parent() == groups[0]
		and (groups[0].get_meta("det") as Node).get_index() > head.get_index() and head.text.ends_with("▾")
		and e.log_text().contains("⎿ 查看 script.read ✓"))
	e.append_delta("改好了。")
	e.end_answer()
	e.tool_line("查看 ", "script.read ok")
	groups = e._action_box.get_children().filter(func(c): return c.has_meta("gf_tools"))
	var one: Button = groups.back().get_meta("head")
	_check("after an answer a new group starts; a single line is shown as it is",
		groups.size() == 2 and one.text.strip_edges() == "⎿ 查看 script.read ✓" and one.mouse_filter == Control.MOUSE_FILTER_IGNORE,
		one.text)
	await _shot(e, "chat_phase2_340")
	e.exec_card.show_request({"request_id": "x9", "session_id": "s", "tool": "validate.run", "project_option": true,
		"summary": "运行验证：L1~L4", "levels": ["L1", "L2", "L3", "L4"], "tests": []})
	await _settle()
	var caps: Array = e.exec_card.find_children("*", "Label", true, false).filter(func(l): return l.has_meta("gf_key_cap"))
	var enter_tag: Array = e.exec_card.find_children("*", "Label", true, false).filter(func(l): return l.text == "Enter")
	var tag: Array = e.exec_card.find_children("*", "Label", true, false).filter(func(l): return l.text == "需要你决定")
	var first_row: Control = caps[0].get_parent().get_parent() if caps.size() > 0 else null
	_check("options: a key cap per row, Enter on the main row, rows at most 34 px x scale; the card says 需要你决定 once",
		caps.map(func(l): return l.text) == ["1", "2", "3"] and enter_tag.size() == 1 and tag.size() == 1
		and first_row != null and first_row.size.y <= 34 * UI.SCALE,
		[caps.map(func(l): return l.text), enter_tag.size(), tag.size(), first_row.size.y if first_row != null else -1])
	await _shot(e, "dock_phase2_340")

	# ---- M10 UI phase three: one status tag on every card; settings rows; history tags; a light theme ------
	e.card.show_step({"step_id": "s3", "title": "加冲刺", "items": [{"item_id": "i1", "tool": "script.edit",
		"summary": "修改 player.gd", "status": "proposed"}]})
	e.card.update_step({"step_id": "s3", "state": "APPLIED", "items": [{"item_id": "i1", "tool": "script.edit",
		"summary": "修改 player.gd", "status": "applied"}]})
	e.plan_card.show_plan({"plan_id": "p3", "summary": "加冲刺", "steps": [{"index": 1, "title": "实现冲刺", "status": "done"}]})
	e.plan_card.update_plan({"plan_id": "p3", "state": "COMPLETED", "steps": [{"index": 1, "title": "实现冲刺", "status": "done"}]})
	e.txn_card.show_txn({"txn_id": "t3", "session_id": "s", "title": "重命名 Player", "files": [{"path": "res://a.tscn", "op": "modify"}]})
	e.txn_card.update_txn({"txn_id": "t3", "state": "ROLLED_BACK"})
	e.validation_card.update({"report_id": "v3", "state": "done", "report": {"overall_status": "failed", "levels": {}, "summary": "L2 解析错误"}})
	await _settle()
	var heads := []
	for c in [e.card, e.plan_card, e.txn_card]:
		var hs: Array = c.find_children("*", "VBoxContainer", true, false).filter(func(h): return h.has_meta("gf_head"))
		heads.append([str(hs[0].get_child(0).text), str(hs[0].get_meta("gf_tag")), str(hs[0].get_meta("gf_head"))] if hs.size() > 0 else [])
	var vtag: Array = e.validation_card.find_children("*", "Label", true, false).filter(func(l): return l.has_meta("gf_tag"))
	heads.append([vtag[0].text, str(vtag[0].get_meta("gf_tag"))] if vtag.size() > 0 else [])
	_check("cards that moved on lead with a status tag in its colour over the title (已应用 / 已完成 / 已恢复 / 验证失败)",
		heads == [["已应用", "ok", "加冲刺"], ["计划 · 已完成", "ok", "加冲刺"], ["未提交，已恢复原样", "warn", "AI 批量修改：重命名 Player（1 个文件）"],
			["验证失败", "fail"]] and vtag[0].get_theme_color("font_color") == UI.ERROR, heads)
	e.show_history([{"session_id": "a", "title": "加冲刺", "waiting": true, "updated_at": ""},
		{"session_id": "b", "title": "修报错", "state": "FAILED", "updated_at": ""},
		{"session_id": "c", "title": "解释场景", "state": "COMPLETED", "updated_at": ""}], null, "c")
	var htags: Array = e._history_list.find_children("*", "Label", true, false).filter(func(l): return l.has_meta("gf_tag"))
	_check("history: each conversation's state is a coloured tag (等你决定 / 未完成 / 已完成)",
		htags.map(func(l): return [l.text, l.get_meta("gf_tag")]) == [["等你决定", "wait"], ["未完成", "fail"], ["已完成", "ok"]],
		htags.map(func(l): return [l.text, l.get_meta("gf_tag")]))
	var srows: Array = e._settings_page.get_children().filter(func(c): return c.has_meta("gf_setting_row"))
	var sections: Array = e._settings_page.get_children().filter(func(c): return c.has_meta("gf_section"))
	var flat_rows := srows.all(func(b): return b.get_theme_stylebox("normal") is StyleBoxFlat and not (b.get_theme_stylebox("normal") as StyleBoxFlat).draw_center)
	_check("settings: the page's own rows share one flat style; each section has a rule over its title",
		srows.size() >= 5 and flat_rows and sections.size() >= 6 and e._setup_btn in srows, [srows.size(), flat_rows, sections.size()])
	var dark_drawn := _drawn_contrast(e)
	_check("dark theme: every text drawn in the Dock reads (4.5:1) on the ground under it (%d texts)" % _drawn_n,
		dark_drawn.is_empty() and _drawn_n >= 30, dark_drawn)

	var lt := Theme.new()   # a light editor theme: the tokens come from it, and so do the controls' own colours
	lt.set_color("base_color", "Editor", Color("#e6e8ec"))
	for t in ["Label", "Button", "CheckBox", "OptionButton", "LineEdit", "TextEdit", "MenuButton"]:
		lt.set_color("font_color", t, Color("#1f2229"))
	lt.set_color("default_color", "RichTextLabel", Color("#1f2229"))
	for t in ["Button", "OptionButton", "MenuButton"]:
		var bsb := StyleBoxFlat.new()
		bsb.bg_color = Color("#d4d7dd")
		lt.set_stylebox("normal", t, bsb)
	lt.set_stylebox("normal", "CheckBox", StyleBoxEmpty.new())   # a check box draws its box, not a button
	for t in ["LineEdit", "TextEdit"]:
		lt.set_color("font_placeholder_color", t, Color("#5d616b"))
	lt.default_font_size = 14
	UI.refresh_theme(lt, 1.0)
	var l = await _new_dock(SIZES[1], lt)
	await _fill(l)
	var light_drawn := _drawn_contrast(l)
	_check("light theme: every text drawn in the Dock reads (4.5:1) on the ground under it (%d texts)" % _drawn_n,
		light_drawn.is_empty() and _drawn_n >= 30, light_drawn)
	await _shot(l, "dock_light_340")
	l._settings_btn.button_pressed = true
	await _frames(3)
	var light_settings := _drawn_contrast(l)
	_check("light theme: the settings page reads too (%d texts)" % _drawn_n, light_settings.is_empty() and _drawn_n >= 15, light_settings)
	await _shot(l, "settings_light_340")
	UI.refresh_theme()

	# ---- M10 UI phase one: colours from the editor theme; text contrast in a dark and a light theme --------
	UI.refresh_theme()
	var dark := _contrast_report()
	_check("the editor's theme: every text colour reads (4.5:1) on every ground it is used on", dark.is_empty(), dark)
	var light := Theme.new()
	light.set_color("base_color", "Editor", Color("#e6e8ec"))
	light.set_color("font_color", "Label", Color("#1f2229"))
	light.default_font_size = 14
	UI.refresh_theme(light, 1.0)
	var lr := _contrast_report()
	_check("a light theme: light tokens, the darker accent, and the same contrast", UI.LIGHT and UI.ACCENT == Color("#b0502f")
		and UI.CARD_BG.get_luminance() > 0.8 and lr.is_empty(), lr)
	UI.refresh_theme(light, 2.0)
	_check("display scale 2: no text below 22 px, spacing doubles", UI.size_caption() >= 22 and UI.sp(8) == 16, [UI.size_caption(), UI.sp(8)])
	UI.refresh_theme()   # back to the editor's own

	# ---- M10: the English interface - nothing Chinese shows, and English (longer) text still fits -----------
	UI.set_language("en")
	for size in SIZES:
		var en = await _new_dock(size)
		await _fill_en(en)
		var etag := "en %dx%d" % [int(size.x), int(size.y)]
		var eneed: Vector2 = en.get_combined_minimum_size()
		_check("%s: the Dock fits its panel (needs %d px wide)" % [etag, int(eneed.x)], eneed.x <= size.x + 0.5 and eneed.y <= size.y + 0.5,
			_too_wide(en, size.x))
		var ebad := _unreachable(en)
		_check("%s: every button can be reached" % etag, ebad.is_empty(), ebad)
		var ezh := _chinese_text(en)
		_check("%s: no Chinese text is shown (the editor's own translation is off for the Dock)" % etag,
			ezh.is_empty() and en.auto_translate_mode == Node.AUTO_TRANSLATE_MODE_DISABLED, ezh)
		_check("%s: the execution request offers its English buttons" % etag,
			en.exec_card.find_children("*", "Button", true, false).filter(func(b): return b.has_meta(UI.KEY_META)).map(func(b): return b.text)
			== [UI.t("本会话允许"), UI.t("本项目一直允许"), UI.t("拒绝")] and UI.t("拒绝") != "拒绝")
		if size == SIZES[1]:
			await _shot(en, "dock_en_340")
			en._settings_btn.button_pressed = true
			await _settle()
			var ezh2 := _chinese_text(en)
			_check("en: the settings page shows no Chinese", ezh2.is_empty(), ezh2)
			var eneed2: Vector2 = en.get_combined_minimum_size()
			_check("en: the settings page fits (needs %d px wide); every button can be reached" % int(eneed2.x),
				eneed2.x <= size.x + 0.5 and _unreachable(en).is_empty() and en._settings_page.get_combined_minimum_size().x <= en._settings.size.x + 0.5,
				[_too_wide(en, size.x), _unreachable(en)])
			await _shot(en, "settings_en_340")
	UI.set_language("zh")

	_frame.queue_free()
	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}

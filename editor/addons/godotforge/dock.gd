@tool
extends VBoxContainer
## AgentDock (M1 G1-4, M2 G2-4, M3 G3-1 / G3-3; laid out again in M8 after Codex / Claude Code):
##
##   title bar  ● connection · the conversation's name ··· ⚙ settings · 🕘 past conversations · ＋ new conversation
##              (docs/design/FRONTEND.md 5.2). ＋ empties the chat (the Runtime keeps the conversation); 🕘 shows this
##              project's past conversations in the chat's place - open one and the chat is rebuilt from it (4.2)
##   chat       one scrolling stream: ❯ your messages, ● the AI's answers, ⎿ what it looked at or proposed, and the
##              cards. A card that needs you is a small card at the end of the chat - its options one under the other,
##              numbered; a batch of questions one question at a time. Once decided it shrinks to one line and stays
##              in the history (an applied change keeps its 撤销 there). The settings page takes the chat's place.
##   errors     a captured error: ask why / fix it
##   composer   the input (Enter sends, Shift+Enter new line, Esc stops; 2.5 lines high, growing from the third line
##              up to 5.5) with, below it inside the same frame, the permission level (Shift+Tab), the model, ✓ validate
##              and the send / stop button; a hint line under it
##
## The dock only renders and emits signals; plugin.gd talks to the Runtime.

const UI := preload("res://addons/godotforge/ui.gd")
const StepCard := preload("res://addons/godotforge/step_card.gd")
const QuestionCard := preload("res://addons/godotforge/question_card.gd")
const PlanCard := preload("res://addons/godotforge/plan_card.gd")
const AutonomyPanel := preload("res://addons/godotforge/autonomy_panel.gd")
const TxnCard := preload("res://addons/godotforge/txn_card.gd")
const ExecCard := preload("res://addons/godotforge/exec_card.gd")
const ValidationCard := preload("res://addons/godotforge/validation_card.gd")
const SetupCard := preload("res://addons/godotforge/setup_card.gd")
const MODES := ["ask", "suggest", "execute"]
const MODE_TEXT := ["问答", "建议", "执行"]
## Execute mode's permission levels (M8). 问答 / 建议 are set aside for now: the Dock always runs execute mode and
## its first picker is the level; mode() / set_mode() stay for tests and the read-only "explain" touchpoint.
const LEVELS := ["manual", "plan", "auto"]
const LEVEL_TEXT := ["手动", "计划", "自动"]
const LEVEL_TIP := ["每一组修改都先给你审查；不需要先定计划",
	"先集中问清楚、提出计划由你确认；之后计划内的修改直接生效（可撤销），计划外与高影响的修改仍会问你",
	"不打扰你：计划自动确认，修改直接生效、自己验证与修复；只有 project.godot / 自动加载项与多场景写盘仍会问你"]

signal send_requested(text: String)
signal cancel_requested()
signal provider_selected(provider_id: String)
signal new_conversation_requested()
signal audit_requested()                       # the current session's audit report (M5, A-11)
signal copy_session_id_requested()             # M8 (FRONTEND.md 5.2): the title menu's 复制会话 ID
signal probe_install_requested()               # M6: after the developer confirmed (CP-IMPACT)
signal probe_remove_requested()
signal egress_allowed()
signal egress_declined()
signal egress_mode_changed(mode: String)     # confirm / redact / deny (M4)
signal egress_last_requested()
signal explain_error_requested(index: int)
signal level_changed(level: String)            # M8: the execute permission level picked in the header
signal exec_grant_revoke_requested()           # M8: withdraw "本项目一直允许"
signal mcp_access_changed(access: String)      # M9 (MCP.md 9): off / read / suggest, policy.update mcp
signal mcp_copy_config_requested()             # M9: the client configuration to the clipboard
signal mcp_group_open_requested(session_id: String)   # M9: "…（MCP）提交了一组修改 · 查看"
signal skills_refresh_requested()               # M9 A9-3 (AGENT.md 7.3.4): skill.list again
signal skills_folder_open_requested()           # M9: 打开 godotforge/skills/
signal history_requested(before: String)       # M8 (2.13): session.list - "" for the newest page
signal settings_requested()                    # M8 (FRONTEND.md 3): ⚙ with the Editor Settings route - plugin.gd opens it
signal conversation_open_requested(session_id: String)   # M8 (2.13): session.history, then the chat is rebuilt

var _dot: Label                              # the connection: ● (its reason in the tooltip and, offline, the hint line)
var _title: MenuButton                       # the conversation's name: its first message, "新对话" before that;
                                             # a click opens its menu (FRONTEND.md 5.2): audit report, session ID
const TITLE_MENU_AUDIT := 0
const TITLE_MENU_COPY_ID := 1
var _history_btn: Button                     # 🕘 past conversations (needs the Runtime's `conversations`, FRONTEND.md 4)
var _status_text := ""
var _conversation_title := ""
var _history: ScrollContainer                # the past conversations page; replaces the chat while open
var _history_list: VBoxContainer
var _history_more: Button
var _history_next := ""
var _history_supported := false
var _history_rows: Array[Button] = []
var _settings_page: VBoxContainer             # the settings themselves; lent to Editor Settings while it shows them
var _settings_head: HBoxContainer             # "设置 · 返回对话": the Dock page's own header
var _settings_lent := false
var settings_in_editor := false               # plugin.gd: ⚙ opens Godot's Editor Settings (FRONTEND.md 3.2)
var _start_hint: HBoxContainer                # an empty chat and no model service that works: "打开设置"
var _needs_setup := false
const STATE_TEXT := {"WAITING_FOR_DEVELOPER": "等你决定", "ACTIVE": "进行中", "COMPLETED": "已完成", "FAILED": "未完成",
	"CANCELLED": "已取消"}
const STATE_KIND := {"WAITING_FOR_DEVELOPER": "wait", "ACTIVE": "run", "COMPLETED": "ok", "FAILED": "fail", "CANCELLED": "off"}
var _providers: OptionButton
var _new_btn: Button
var _settings_btn: Button
var _log: ScrollContainer                    # the chat stream (M8: messages and cards)
var _settings: ScrollContainer               # the settings page; replaces the chat while open
var _action: ScrollContainer                 # = _log: cards live in the chat
var _action_box: VBoxContainer               # the chat's blocks: text runs and cards
var _text: RichTextLabel                     # the text run messages go to; a card after it starts a new one
var _validate_btn: Button
var _back_banner: Button                     # settings open while a card waits: back to it
var _card_keys: Dictionary = {}              # card -> what it showed last (a new one moves to the end of the chat)
var _card_lines: Dictionary = {}             # card -> its one-line summary, left in the history when it moves on
var _input: TextEdit
var _hint: Label
var _send_btn: Button
var _cancel_btn: Button
var _deny_check: CheckBox
var _redact_check: CheckBox
var _last_btn: Button
var _egress_box: PanelContainer
var _egress_label: Label
var _egress_allow: Button
var _egress_decline: Button
var _setting_policy := false
var _errors_row: HBoxContainer
var _errors: OptionButton
var _explain_btn: Button
var _explain_full := UI.t("修复这条报错")       # the action's full name (the button shows 修复 / 解释)
var _errors_hide: Button                     # × puts the strip away until the errors change (M10)
var _errors_key := ""
var _errors_hidden_for := "-"
var _run_started_ms := 0                     # the hint line's running time (M10)
var _bar_level := ""                         # the level the level pill was last styled for
var _arrow_w := 0.0   # the model button's arrow, measured while it was shown
var _verify_wide := true
var _mode: OptionButton      # the execute level picker (M8; the name stays for older code paths)
var _mode_name := "execute"
var _exec_grant_row: HBoxContainer
var _exec_grant_label: Label
const MCP_ACCESS := ["off", "read", "suggest"]
var _mcp_nodes: Array[Control] = []           # M9: the settings section (hidden for a Runtime before 2.15)
var _skill_nodes: Array[Control] = []         # M9 A9-3: the Skills section (hidden for a Runtime before 2.17)
var _skills: Array = []                       # skill.list skills: [{name, description}]
var _skills_label: Label
var _skills_open: Button
var _skill_hint: Label                        # under the input: Skills matching a leading /name
var _skills_asked_ms := -100000
var _mcp_option: OptionButton
var _mcp_clients: Label
var _mcp_copy: Button
var _mcp_config: Dictionary = {}
var _mcp_notice: HBoxContainer                # M9: an MCP client submitted a change group for another conversation
var _mcp_notice_sid := ""
var _level_supported := true
var card   # step_card.gd: the latest change group
var txn_card   # txn_card.gd: the latest batch transaction (M4)
var _probe_label: Label
var _probe_btn: Button
var _probe_installed := false
var probe_confirm: ConfirmationDialog   # CP-IMPACT: installing the probe writes project.godot
var question_card   # question_card.gd (M3)
var exec_card       # exec_card.gd: running project code needs the developer's authorization (M5)
var validation_card # validation_card.gd: run / cancel a validation, its report (M5)
var plan_card       # plan_card.gd (M3)
var autonomy        # autonomy_panel.gd (M3)
var _autonomy_btn: Button
var setup_card      # setup_card.gd: the first-run wizard (M8)
var _setup_btn: Button
var _waiting := false   # execute mode: the running session waits for the developer (a card below)

var _provider_ids: Array[String] = []
var _connected := false
var _running := false
var _answer_open := false
var _answer: RichTextLabel                     # the AI's answer being streamed (its own run, M10 phase two)
var _tools: VBoxContainer                      # the open group of consecutive tool lines ("⎿ 查看了 3 项 ▸")
var _examples: VBoxContainer                   # an empty chat: example tasks that fill the input
var _progress: ProgressBar                     # a thin line under the title bar while a task runs
const TOOL_COUNT := {"查看": "查看了 %d 项", "提议": "提议了 %d 处修改", "提问": "提问 %d 次", "计划": "提出计划 %d 次"}
const EXAMPLES := ["给玩家加一个冲刺：按 Shift 短时间加速，有冷却", "解释当前场景的结构", "检查项目里的报错并修复"]
var _updating_providers := false
var _setup_available := false
var _last_pending: Control = null


func _init() -> void:
	UI.ensure()   # M10: colours and sizes from the editor theme and scale
	UI.own_text(self)
	name = "GodotForge"
	custom_minimum_size = Vector2(220, 260)
	add_theme_constant_override("separation", 6)

	# ---- title bar: ● name ··· ⚙ 🕘 ＋ (FRONTEND.md 5.2) -----------------------------------------
	var top := HBoxContainer.new()
	top.add_theme_constant_override("separation", 2)
	_dot = Label.new()
	_dot.text = "●"
	_dot.mouse_filter = Control.MOUSE_FILTER_STOP   # for its tooltip
	_dot.add_theme_font_size_override("font_size", UI.size_small())
	top.add_child(_dot)
	_title = MenuButton.new()
	_title.text = UI.t("新对话")
	_title.flat = true
	_title.alignment = HORIZONTAL_ALIGNMENT_LEFT
	_title.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_title.clip_text = true
	_title.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	_title.custom_minimum_size = Vector2(30, 0)
	_title.tooltip_text = _title_tip("")
	var tmenu := _title.get_popup()
	tmenu.add_item(UI.t("📄 本对话的审计报告"), TITLE_MENU_AUDIT)
	tmenu.set_item_tooltip(0, UI.t("需求、计划、问答、修改、验证、模型与费用；显示在底部面板"))
	tmenu.add_item(UI.t("复制会话 ID"), TITLE_MENU_COPY_ID)
	tmenu.id_pressed.connect(_on_title_menu)
	top.add_child(_title)
	_settings_btn = _title_button("⚙", UI.t("设置：模型服务与 API Key、外发、运行项目代码、运行时探针、自主度"))
	_settings_btn.toggle_mode = true
	_settings_btn.toggled.connect(func(on: bool):
		if on and settings_in_editor:   # FRONTEND.md 3.2: the settings live in Godot's Editor Settings
			_settings_btn.set_pressed_no_signal(false)
			settings_requested.emit()
			return
		_show_settings(on))
	top.add_child(_settings_btn)
	_history_btn = _title_button("🕘", UI.t("过去的对话"))
	_history_btn.toggle_mode = true
	_history_btn.disabled = true    # until the Runtime says it has `conversations`
	_history_btn.toggled.connect(func(on: bool): _show_history(on))
	top.add_child(_history_btn)
	_new_btn = _title_button(UI.t("＋"), UI.t("新对话（之前的对话不再作为上下文）"))
	_new_btn.pressed.connect(_on_new_conversation)
	top.add_child(_new_btn)
	add_child(top)
	_progress = ProgressBar.new()   # M10 phase two: a task is running (the hint line says for how long)
	_progress.indeterminate = true
	_progress.show_percentage = false
	_progress.custom_minimum_size = Vector2(0, UI.sp(2))
	_progress.mouse_filter = Control.MOUSE_FILTER_IGNORE
	var pbg := StyleBoxFlat.new()
	pbg.bg_color = Color(UI.EDGE, 0.4)
	pbg.content_margin_top = 0
	pbg.content_margin_bottom = 0
	var pfill := StyleBoxFlat.new()
	pfill.bg_color = UI.LEVEL["plan"]
	_progress.add_theme_stylebox_override("background", pbg)
	_progress.add_theme_stylebox_override("fill", pfill)
	_progress.visible = false
	add_child(_progress)
	_set_dot()
	_start_hint = HBoxContainer.new()
	_start_hint.visible = false
	var sh_text := Label.new()
	sh_text.text = UI.t("还没有可以使用的模型服务")
	sh_text.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	sh_text.clip_text = true
	sh_text.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	sh_text.custom_minimum_size = Vector2(40, 0)
	sh_text.add_theme_color_override("font_color", UI.ACCENT_TEXT)
	_start_hint.add_child(sh_text)
	var sh_btn := UI.primary(Button.new())
	sh_btn.text = UI.t("打开设置")
	sh_btn.pressed.connect(open_settings)
	_start_hint.add_child(sh_btn)
	add_child(_start_hint)
	_examples = VBoxContainer.new()   # M10 phase two: an empty chat offers a few tasks (a click fills the input)
	_examples.name = "Examples"
	_examples.visible = false
	_examples.add_theme_constant_override("separation", UI.sp(2))
	var ex_head := Label.new()
	ex_head.text = UI.t("可以这样开始：")
	ex_head.add_theme_color_override("font_color", UI.DIM)
	ex_head.add_theme_font_size_override("font_size", UI.size_small())
	_examples.add_child(ex_head)
	for ex in EXAMPLES:
		var eb := Button.new()
		eb.text = UI.t(ex)
		eb.flat = true
		eb.alignment = HORIZONTAL_ALIGNMENT_LEFT
		eb.clip_text = true
		eb.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		eb.custom_minimum_size = Vector2(40, 0)
		eb.tooltip_text = UI.t("填进输入框：") + ex
		eb.add_theme_color_override("font_color", UI.INK)
		eb.pressed.connect(func(): use_example(UI.t(ex)))
		_examples.add_child(eb)
	add_child(_examples)
	_mcp_notice = HBoxContainer.new()
	_mcp_notice.name = "McpNotice"
	_mcp_notice.visible = false
	var mn_text := Label.new()
	mn_text.name = "Text"
	mn_text.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	mn_text.clip_text = true
	mn_text.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	mn_text.custom_minimum_size = Vector2(40, 0)
	mn_text.add_theme_color_override("font_color", UI.ACCENT_TEXT)
	_mcp_notice.add_child(mn_text)
	var mn_btn := UI.primary(Button.new())
	mn_btn.text = UI.t("查看")
	mn_btn.tooltip_text = UI.t("打开这个 MCP 客户端的对话，审查它提交的修改")
	mn_btn.pressed.connect(press_mcp_notice)
	_mcp_notice.add_child(mn_btn)
	add_child(_mcp_notice)

	# ✓ validate: in the composer, left of send (made here, placed there)
	_validate_btn = Button.new()
	_validate_btn.text = UI.t("验证")
	_validate_btn.flat = true
	_validate_btn.tooltip_text = UI.t("验证：在工程的副本中运行（L1~L4）；结果出现在对话里")
	_validate_btn.custom_minimum_size = Vector2(28, 0)
	_validate_btn.pressed.connect(func(): validation_card.press_run())

	# the level and model pickers live in the composer (below); made here, placed there
	_mode = OptionButton.new()
	_mode.flat = true
	_mode.fit_to_longest_item = false   # its longest item must not widen the Dock
	_mode.custom_minimum_size = Vector2(56, 0)
	for i in LEVELS.size():
		_mode.add_item(UI.t(str(LEVEL_TEXT[i])))
		_mode.set_item_tooltip(i, UI.t(str(LEVEL_TIP[i])))
	_mode.select(1)
	_mode.tooltip_text = UI.t("权限档位（在输入框中按 Shift+Tab 切换）")
	_mode.item_selected.connect(func(i: int):
		_refresh_controls()
		level_changed.emit(LEVELS[i]))
	_providers = OptionButton.new()
	_providers.flat = true
	_providers.fit_to_longest_item = false   # its longest item must not widen the Dock
	_providers.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_providers.clip_text = true   # its width is the row's leftover (never widens the Dock); _style_bar picks text that fits
	_providers.custom_minimum_size = Vector2(40, 0)
	_providers.tooltip_text = UI.t("选择模型")
	_providers.item_selected.connect(_on_provider_item_selected)
	# the row's flat buttons with compact padding (the editor theme's would not leave a 300 px Dock room for the model)
	for b in [_validate_btn, _providers]:
		for st in ["normal", "hover", "pressed", "focus", "disabled", "hover_pressed"]:
			var compact := StyleBoxEmpty.new()
			compact.content_margin_left = UI.sp(3 if b == _providers else 6)
			compact.content_margin_right = UI.sp(3 if b == _providers else 6)
			(b as Control).add_theme_stylebox_override(st, compact)

	# ---- chat --------------------------------------------------------------------------------
	_log = ScrollContainer.new()
	_log.size_flags_vertical = Control.SIZE_EXPAND_FILL
	_log.custom_minimum_size = Vector2(80, 80)
	_log.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_AUTO
	_action_box = VBoxContainer.new()
	_action_box.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_action_box.add_theme_constant_override("separation", 8)
	_log.add_child(_action_box)
	_action = _log
	add_child(_log)
	# the stream follows its end while you are reading at the end (not when you scrolled up to read)
	_action_box.resized.connect(func(): _follow.call_deferred())

	# ---- settings page -----------------------------------------------------------------------
	_settings = ScrollContainer.new()
	_settings.size_flags_vertical = Control.SIZE_EXPAND_FILL
	_settings.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_AUTO
	_settings.visible = false
	var page := VBoxContainer.new()
	page.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	page.add_theme_constant_override("separation", 8)
	_settings.add_child(page)
	_settings_page = page
	var phead := HBoxContainer.new()
	_settings_head = phead
	var ptitle := Label.new()
	ptitle.text = UI.t("设置")
	ptitle.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	ptitle.add_theme_color_override("font_color", UI.INK)
	phead.add_child(ptitle)
	var back := Button.new()
	back.text = UI.t("返回对话")
	back.pressed.connect(func(): _settings_btn.button_pressed = false)
	phead.add_child(back)
	page.add_child(phead)

	page.add_child(_section(UI.t("模型服务")))
	_setup_btn = Button.new()
	_setup_btn.text = UI.t("🔑 模型服务与 API Key…")
	_setup_btn.alignment = HORIZONTAL_ALIGNMENT_LEFT
	_setup_btn.tooltip_text = UI.t("选择模型服务、保存 API Key、本地模型地址、外发方式")
	_setup_btn.pressed.connect(func(): show_setup(true))
	page.add_child(_setup_btn)
	setup_card = SetupCard.new()
	setup_card.visible = false
	setup_card.autonomy_requested.connect(func(): toggle_autonomy(true))
	setup_card.closed.connect(func():
		if not _waiting and not _running:
			_settings_btn.button_pressed = false)
	page.add_child(setup_card)

	page.add_child(_section(UI.t("本项目内容外发")))
	_deny_check = CheckBox.new()
	_deny_check.text = UI.t("禁止向云端模型发送本项目内容")
	_deny_check.tooltip_text = UI.t("开启后只能使用本地模型；对本项目生效")
	_deny_check.toggled.connect(func(on: bool):
		_redact_check.disabled = on or not _connected or _running
		if not _setting_policy:
			egress_mode_changed.emit(_egress_mode()))
	page.add_child(_deny_check)
	_redact_check = CheckBox.new()
	_redact_check.text = UI.t("发送前脱敏")
	_redact_check.tooltip_text = UI.t("发往云端模型之前替换密钥形样的字符串、邮箱、本机路径与 godotforge.toml 中自定义的规则（只影响发送的内容，不影响工程）")
	_redact_check.toggled.connect(func(_on: bool):
		if not _setting_policy:
			egress_mode_changed.emit(_egress_mode()))
	page.add_child(_redact_check)
	_last_btn = Button.new()
	_last_btn.text = UI.t("查看最近发送的内容")
	_last_btn.alignment = HORIZONTAL_ALIGNMENT_LEFT
	_last_btn.tooltip_text = UI.t("在底部面板查看最近一次实际发往云端模型的内容（脱敏之后）")
	_last_btn.pressed.connect(func(): egress_last_requested.emit())
	page.add_child(_last_btn)

	page.add_child(_section(UI.t("运行项目代码（验证、运行游戏）")))
	_exec_grant_row = HBoxContainer.new()
	_exec_grant_label = UI.label(UI.t("每个会话第一次运行时询问（计划档可以选“本项目一直允许”；自动档不询问）"), UI.DIM)
	_exec_grant_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_exec_grant_row.add_child(_exec_grant_label)
	var revoke := Button.new()
	revoke.name = "RevokeExec"
	revoke.text = UI.t("撤销")
	revoke.tooltip_text = UI.t("撤销“本项目一直允许”：之后运行项目代码时重新询问")
	revoke.visible = false
	revoke.pressed.connect(func(): exec_grant_revoke_requested.emit())
	_exec_grant_row.add_child(revoke)
	page.add_child(_exec_grant_row)

	# M9 (MCP.md 9): external agents over MCP - off by default, per project
	var mcp_head := _section(UI.t("MCP 接入（外部 agent）"))
	_mcp_nodes.append(mcp_head)
	_mcp_option = OptionButton.new()
	_mcp_option.name = "McpAccess"
	for t in [UI.t("关闭"), UI.t("只读：可以读取工程"), UI.t("只读 + 建议修改：修改由你审查后应用")]:
		_mcp_option.add_item(t)
	_mcp_option.fit_to_longest_item = false   # M10 phase three: the longest choice must not widen the page
	_mcp_option.clip_text = true
	_mcp_option.custom_minimum_size.x = 80
	_mcp_option.tooltip_text = UI.t("Claude Code、Cursor 等 MCP 客户端经 GodotForge 读取本工程；它们提出的修改和 AI 的修改一样，由你在卡片上审查")
	_mcp_option.item_selected.connect(func(i: int):
		if not _setting_policy:
			mcp_access_changed.emit(MCP_ACCESS[i]))
	_mcp_nodes.append(_mcp_option)
	var mcp_why := UI.label(UI.t("MCP 客户端读到的内容会发给它使用的模型（按本工程的外发设置：脱敏时先脱敏，禁止外发时不能开启）。"), UI.DIM)
	mcp_why.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_mcp_nodes.append(mcp_why)
	_mcp_copy = Button.new()
	_mcp_copy.name = "McpCopy"
	_mcp_copy.text = UI.t("复制 MCP 配置")
	_mcp_copy.alignment = HORIZONTAL_ALIGNMENT_LEFT
	_mcp_copy.tooltip_text = UI.t("复制 MCP 客户端的服务器配置（JSON），粘贴到客户端的 MCP 设置中；其中没有密钥")
	_mcp_copy.pressed.connect(func(): mcp_copy_config_requested.emit())
	_mcp_nodes.append(_mcp_copy)
	_mcp_clients = UI.label("", UI.DIM)
	_mcp_nodes.append(_mcp_clients)
	for n in _mcp_nodes:
		page.add_child(n)

	# M9 A9-3 (AGENT.md 7.3): Skills - how-to notes in the project, loaded when a task needs them
	_skill_nodes.append(_section(UI.t("Skills（工程内的做法说明）")))
	_skills_label = UI.label("", UI.DIM)
	_skills_label.name = "SkillsList"
	_skills_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_skill_nodes.append(_skills_label)
	var skills_open := Button.new()
	_skills_open = skills_open
	skills_open.name = "SkillsOpen"
	skills_open.text = UI.t("打开 Skills 文件夹")
	skills_open.alignment = HORIZONTAL_ALIGNMENT_LEFT
	skills_open.tooltip_text = UI.t("godotforge/skills/ 中每个 .md 文件是一个 Skill：开头写 name 与 description。AI 需要时读取；也可以在输入框用 /名称 指定")
	skills_open.pressed.connect(func(): skills_folder_open_requested.emit())
	_skill_nodes.append(skills_open)
	for n in _skill_nodes:
		page.add_child(n)

	page.add_child(_section(UI.t("运行中的游戏")))
	_probe_label = UI.label("", UI.DIM)
	page.add_child(_probe_label)
	_probe_btn = Button.new()
	_probe_btn.alignment = HORIZONTAL_ALIGNMENT_LEFT
	_probe_btn.pressed.connect(func():
		if _probe_installed:
			probe_remove_requested.emit()
		else:
			probe_confirm.popup_centered())
	page.add_child(_probe_btn)

	page.add_child(_section(UI.t("自主度与预算")))
	_autonomy_btn = Button.new()
	_autonomy_btn.text = UI.t("每类操作：自动 / 询问 / 禁止")
	_autonomy_btn.toggle_mode = true
	_autonomy_btn.alignment = HORIZONTAL_ALIGNMENT_LEFT
	_autonomy_btn.toggled.connect(func(on: bool):
		autonomy.visible = on
		if on:
			_open_page_in_dock())
	page.add_child(_autonomy_btn)
	autonomy = AutonomyPanel.new()
	autonomy.visible = false
	page.add_child(autonomy)
	add_child(_settings)
	for c in page.find_children("*", "BaseButton", true, false):
		if c is Button and not (c.get_parent() is GridContainer) and c != back:
			_clip(c)   # long texts must not make the page (and the Dock) wider than its panel
		if c.get_parent() == page and c.get_class() == "Button":
			UI.setting_row(c)   # M10 phase three: the page's own rows, one flat style

	# ---- past conversations (FRONTEND.md 4.2) --------------------------------------------------
	_history = ScrollContainer.new()
	_history.size_flags_vertical = Control.SIZE_EXPAND_FILL
	_history.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	_history.visible = false
	var hpage := VBoxContainer.new()
	hpage.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	hpage.add_theme_constant_override("separation", 6)
	_history.add_child(hpage)
	var hhead := HBoxContainer.new()
	var htitle := Label.new()
	htitle.text = UI.t("过去的对话")
	htitle.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	htitle.add_theme_color_override("font_color", UI.INK)
	hhead.add_child(htitle)
	var hback := Button.new()
	hback.text = UI.t("‹ 返回对话")
	hback.pressed.connect(func(): _history_btn.button_pressed = false)
	hhead.add_child(hback)
	hpage.add_child(hhead)
	_history_list = VBoxContainer.new()
	_history_list.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_history_list.add_theme_constant_override("separation", 4)
	hpage.add_child(_history_list)
	_history_more = Button.new()
	_history_more.text = UI.t("加载更多")
	_history_more.flat = true
	_history_more.visible = false
	_history_more.pressed.connect(func(): history_requested.emit(_history_next))
	hpage.add_child(_history_more)
	add_child(_history)

	# ---- cards: in the chat ------------------------------------------------------------------
	validation_card = ValidationCard.new()
	question_card = QuestionCard.new()
	plan_card = PlanCard.new()
	txn_card = TxnCard.new()
	card = StepCard.new()
	exec_card = ExecCard.new()
	_build_egress_box()
	for c in [validation_card, plan_card, question_card, txn_card, card, exec_card, _egress_box]:
		_action_box.add_child(c)
	validation_card.visible = false   # shown when a validation starts (✓ 验证 in the header, or the AI's own)
	_back_banner = Button.new()
	_back_banner.flat = true
	_back_banner.alignment = HORIZONTAL_ALIGNMENT_LEFT
	_back_banner.add_theme_color_override("font_color", UI.ACCENT_TEXT)
	_back_banner.visible = false
	_clip(_back_banner)
	_back_banner.pressed.connect(func(): _settings_btn.button_pressed = false)
	add_child(_back_banner)

	# ---- errors (S-01): a compact strip above the input, there only while there is something to act on ---------
	# M10 UI phase one: a chip-sized picker in the warning colour, a short action (修复 / 解释: the mode's), and ×
	# to put the strip away until a new error is captured - instead of a full-height row that stayed.
	_errors_row = HBoxContainer.new()
	_errors_row.add_theme_constant_override("separation", UI.sp(4))
	_errors = OptionButton.new()
	_errors.flat = true
	_errors.fit_to_longest_item = false   # its longest item must not widen the Dock
	_errors.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_errors.clip_text = true
	_errors.custom_minimum_size = Vector2(60, 0)
	_errors.tooltip_text = UI.t("最近捕获的报错与警告")
	_errors.add_theme_color_override("font_color", UI.WARN)
	_errors.add_theme_color_override("font_hover_color", UI.WARN.lightened(0.15))
	_errors.add_theme_font_size_override("font_size", UI.size_small())
	_errors_row.add_child(_errors)
	_explain_btn = Button.new()
	_explain_btn.flat = true
	_explain_btn.add_theme_font_size_override("font_size", UI.size_small())
	_explain_btn.pressed.connect(func():
		if _errors.selected >= 0:
			explain_error_requested.emit(_errors.selected))
	_errors_row.add_child(_explain_btn)
	_errors_hide = Button.new()
	_errors_hide.name = "HideErrors"
	_errors_hide.flat = true
	_errors_hide.text = "×"
	_errors_hide.tooltip_text = UI.t("收起，直到捕获到新的报错")
	_errors_hide.custom_minimum_size = Vector2(UI.sp(24), 0)
	_errors_hide.pressed.connect(func():
		_errors_hidden_for = _errors_key
		_errors_row.visible = false)
	_errors_row.add_child(_errors_hide)
	_errors_row.visible = false
	_update_explain_label()
	add_child(_errors_row)

	# ---- composer (Codex / Claude Code): the input, and under it in the same frame level · model · send ----
	var composer := PanelContainer.new()
	var frame := StyleBoxFlat.new()
	frame.bg_color = UI.FIELD_BG
	frame.border_color = UI.EDGE
	frame.set_border_width_all(1)
	frame.set_corner_radius_all(8)
	frame.content_margin_left = 8
	frame.content_margin_right = 6
	frame.content_margin_top = 4
	frame.content_margin_bottom = 4
	composer.add_theme_stylebox_override("panel", frame)
	var cbox := VBoxContainer.new()
	cbox.add_theme_constant_override("separation", 2)
	composer.add_child(cbox)
	_input = TextEdit.new()
	_input.custom_minimum_size = Vector2(80, 52)   # until it knows its font: _fit_input()
	_input.wrap_mode = TextEdit.LINE_WRAPPING_BOUNDARY
	_input.text_changed.connect(_fit_input)
	_input.resized.connect(func(): _fit_input.call_deferred())   # a new width wraps differently
	_input.theme_changed.connect(_fit_input)
	for s in ["normal", "focus", "read_only"]:
		_input.add_theme_stylebox_override(s, StyleBoxEmpty.new())
	_input.gui_input.connect(_on_input_key)
	_input.text_changed.connect(_update_skill_hint)
	cbox.add_child(_input)
	_skill_hint = UI.label("", UI.DIM)
	_skill_hint.name = "SkillHint"
	_skill_hint.visible = false
	_skill_hint.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	_skill_hint.clip_text = true
	_skill_hint.custom_minimum_size = Vector2(40, 0)
	cbox.add_child(_skill_hint)
	var bar := HBoxContainer.new()
	bar.add_theme_constant_override("separation", 2)
	bar.add_child(_mode)
	bar.add_child(_providers)
	bar.add_child(_validate_btn)
	_send_btn = UI.primary(Button.new())
	_send_btn.text = UI.t("发送")
	_send_btn.tooltip_text = UI.t("发送（Enter）")
	_send_btn.pressed.connect(func(): _on_submit(_input.text))
	bar.add_child(_send_btn)
	_cancel_btn = Button.new()
	_cancel_btn.text = UI.t("停止")
	_cancel_btn.tooltip_text = UI.t("停止当前任务（Esc）；已显示的内容保留")
	_cancel_btn.pressed.connect(func(): cancel_requested.emit())
	bar.add_child(_cancel_btn)
	cbox.add_child(bar)
	add_child(composer)
	_hint = Label.new()
	_hint.clip_text = true
	_hint.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	_hint.custom_minimum_size = Vector2(40, 0)
	_hint.add_theme_color_override("font_color", UI.DIM)
	_hint.add_theme_font_size_override("font_size", UI.size_caption())
	add_child(_hint)

	probe_confirm = ConfirmationDialog.new()
	probe_confirm.title = UI.t("安装运行时探针")
	probe_confirm.dialog_text = (UI.t("在 project.godot 中注册一个自动加载项 GodotForgeProbe，让 AI 能观察从编辑器运行的游戏")
		+ UI.t("（读取属性、采样、按你的授权注入输入与临时调参）。\n\n· 只在从编辑器调试运行时工作，其他情况下不做任何事；\n")
		+ UI.t("· 从不写磁盘，临时调参只在这次运行中有效；\n· 导出的游戏中不包含它；\n· 禁用 GodotForge 插件时自动移除。"))
	probe_confirm.dialog_autowrap = true
	probe_confirm.min_size = Vector2i(460, 0)
	probe_confirm.ok_button_text = UI.t("安装")
	probe_confirm.confirmed.connect(func(): probe_install_requested.emit())
	add_child(probe_confirm)
	set_probe_installed(false)

	# Cards change state from plugin.gd without telling the dock: look at them a few times a second.
	var tick := Timer.new()
	tick.wait_time = 0.25
	tick.autostart = true
	tick.timeout.connect(_refresh_controls)
	add_child(tick)
	_refresh_controls()


static func _clip(b: Button) -> void:
	b.clip_text = true
	b.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	b.custom_minimum_size.x = maxf(b.custom_minimum_size.x, 40.0)
	if b.tooltip_text == "":
		b.tooltip_text = b.text


## A section of the settings page (M10 phase three): a thin rule over its title, body colour, a step smaller.
func _section(text: String) -> VBoxContainer:
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", UI.sp(4))
	box.set_meta("gf_section", text)
	var rule := ColorRect.new()
	rule.color = UI.EDGE
	rule.custom_minimum_size = Vector2(0, 1)
	rule.mouse_filter = Control.MOUSE_FILTER_IGNORE
	box.add_child(rule)
	var l := Label.new()
	l.text = text
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size = Vector2(80, 0)
	l.add_theme_color_override("font_color", UI.INK)
	l.add_theme_font_size_override("font_size", UI.size_small())
	box.add_child(l)
	return box


func _build_egress_box() -> void:
	_egress_box = PanelContainer.new()
	UI.card_style(_egress_box, true)
	var ebox := VBoxContainer.new()
	ebox.add_child(UI.needs_you(UI.t("确认外发")))
	_egress_label = UI.label("")
	ebox.add_child(_egress_label)
	_egress_allow = Button.new()
	_egress_allow.text = UI.t("允许并发送")
	_egress_allow.pressed.connect(func():
		_egress_box.visible = false
		_refresh_controls()
		egress_allowed.emit())
	_egress_decline = Button.new()
	_egress_decline.text = UI.t("不发送")
	_egress_decline.pressed.connect(func():
		_egress_box.visible = false
		_refresh_controls()
		egress_declined.emit())
	ebox.add_child(UI.options([_egress_allow, _egress_decline]))
	_egress_box.add_child(ebox)
	_egress_box.visible = false


# ---- state from the plugin ----------------------------------------------------------
func set_status(text: String) -> void:
	_status_text = text
	_set_dot()
	if _hint != null:
		_refresh_controls()


func set_connected(connected: bool) -> void:
	_connected = connected
	_set_dot()
	_refresh_controls()


func _set_dot() -> void:
	var problem := _status_text.contains(UI.t("不可用")) or _status_text.contains(UI.t("离线"))
	_dot.add_theme_color_override("font_color", UI.OK if _connected and not problem
		else (UI.WARN if _connected or _status_text.contains(UI.t("启动中")) or _status_text.contains(UI.t("重试")) else UI.ERROR))
	_dot.tooltip_text = _status_text if _status_text != "" else UI.t("Runtime: 未连接")


func _title_button(icon: String, tip: String) -> Button:
	var b := Button.new()
	b.text = icon
	b.flat = true
	b.tooltip_text = tip
	b.custom_minimum_size = Vector2(28, 0)
	return b


## The input's height (FRONTEND.md 5.2): 2.5 lines; from the third line on n + 0.5 lines, at most 5.5 (then it
## scrolls). Lines as shown, wrapping included. Only changes when the number of lines does.
const INPUT_MIN_LINES := 2.5
const INPUT_MAX_LINES := 5.5
var _input_lines := -1.0


func _ready() -> void:
	_fit_input.call_deferred()
	# the editor's own icons for the title bar (the text stays when a theme has none)
	for pair in [[_settings_btn, "Tools"], [_history_btn, "History"], [_new_btn, "Add"]]:
		var b: Button = pair[0]
		if has_theme_icon(pair[1], "EditorIcons"):
			b.icon = get_theme_icon(pair[1], "EditorIcons")
			b.text = ""


func _fit_input() -> void:
	if _input == null or not _input.is_inside_tree():
		return
	var h := _input.get_line_height()
	if h <= 0:
		return
	var n := maxi(_input.get_total_visible_line_count(), 1)
	var lines := clampf(n + 0.5, INPUT_MIN_LINES, INPUT_MAX_LINES)
	var want := ceilf(lines * h)
	if is_equal_approx(lines, _input_lines) and is_equal_approx(_input.custom_minimum_size.y, want):
		return
	_input_lines = lines
	_input.custom_minimum_size.y = want
	_follow.call_deferred()   # the chat gets shorter: keep its end in view


## Test helper: how many lines high the input is now.
func input_lines() -> float:
	return _input_lines


## The conversation's name in the title bar (FRONTEND.md 5.2): its first message, "新对话" before that.
func conversation_title() -> String:
	return _title.text


func _set_conversation_title(text: String) -> void:
	_conversation_title = text.strip_edges().replace("\n", " ")
	_title.text = _conversation_title if _conversation_title != "" else UI.t("新对话")
	_title.tooltip_text = _title_tip(_conversation_title)


func _title_tip(name: String) -> String:
	return (name + "\n" if name != "" else "") + UI.t("点击：本对话的审计报告 · 复制会话 ID")


func _on_title_menu(id: int) -> void:
	match id:
		TITLE_MENU_AUDIT:
			audit_requested.emit()
		TITLE_MENU_COPY_ID:
			copy_session_id_requested.emit()


## Test helper: the title menu's items, as the developer sees them.
func title_menu_items() -> PackedStringArray:
	var m := _title.get_popup()
	var out: PackedStringArray = []
	for i in m.item_count:
		out.append(m.get_item_text(i))
	return out


func set_running(running: bool) -> void:
	if running and not _running:
		_run_started_ms = Time.get_ticks_msec()
	_running = running
	if not running:
		end_answer()
	_refresh_controls()


func is_running() -> bool:
	return _running


## Execute mode: the session is still running but waits for the developer (question, plan or step card).
## Cancel stays available; a new question cannot be sent until the task ends.
func set_waiting(waiting: bool) -> void:
	_waiting = waiting
	_refresh_controls()


func is_waiting() -> bool:
	return _waiting


func show_setup(on: bool) -> void:
	setup_card.visible = on and _setup_available
	if setup_card.visible:
		_open_page_in_dock()
	elif on == false and _settings.visible and not autonomy.visible:
		_settings_btn.button_pressed = false


## The wizard needs a Runtime that has it (feature "setup"); older ones are set up by environment variables.
func set_setup_available(on: bool) -> void:
	_setup_available = on
	if not on:
		setup_card.visible = false
	_refresh_controls()


func toggle_autonomy(on: bool) -> void:
	_autonomy_btn.button_pressed = on


func _show_settings(on: bool) -> void:
	if on and _settings_lent:
		take_back_settings_page()
	if on and _history.visible:
		_history_btn.set_pressed_no_signal(false)
		_history.visible = false
	_settings.visible = on
	_log.visible = not on and not _history.visible
	if not on:
		setup_card.visible = false
		if _autonomy_btn.button_pressed:
			_autonomy_btn.set_pressed_no_signal(false)
			autonomy.visible = false
	_refresh_controls()


## "ask", "suggest" or "execute" - execute unless a test sets another (M8: the Dock offers execute only).
func mode() -> String:
	return _mode_name


func set_mode(m: String) -> void:
	if MODES.has(m):
		_mode_name = m
		_update_explain_label()
		_refresh_controls()


## Execute permission level: "manual", "plan" or "auto" (M8).
func level() -> String:
	return LEVELS[clampi(_mode.selected, 0, LEVELS.size() - 1)]


## From the editor settings, or Shift+Tab. Does not emit level_changed when nothing changes.
func set_level(l: String) -> void:
	var i := LEVELS.find(l)
	if i >= 0 and i != _mode.selected:
		_mode.select(i)
		_refresh_controls()
		level_changed.emit(l)


## A Runtime older than the levels (protocol feature "levels") runs execute mode as before M8.
func set_level_supported(on: bool) -> void:
	_level_supported = on
	_mode.tooltip_text = UI.t("权限档位（在输入框中按 Shift+Tab 切换）") if on else UI.t("这个版本的 Runtime 不支持权限档位：按计划 + 逐步审查运行")
	_refresh_controls()


## M9 (MCP.md 9): the policy's mcp part - the access, whether it can be on, the client configuration, the clients.
func set_mcp(m: Dictionary) -> void:
	var access := str(m.get("access", "off"))
	_setting_policy = true
	_mcp_option.select(maxi(0, MCP_ACCESS.find(access)))
	_setting_policy = false
	var available: bool = m.get("available", true)
	_mcp_option.disabled = not available
	_mcp_option.tooltip_text = _mcp_option.tooltip_text if available else UI.t("本工程设置为禁止外发，不能开启 MCP 接入")
	_mcp_config = m.get("client_config", {})
	_mcp_copy.disabled = _mcp_config.is_empty()
	var names := PackedStringArray()
	for c in m.get("clients", []):
		names.append(str(c.get("name", "")))
	if not names.is_empty():
		_mcp_clients.text = UI.t("已连接：") + UI.t("、").join(names)
	elif access != "off":
		_mcp_clients.text = UI.t("已开启，还没有客户端连接")
	else:
		_mcp_clients.text = "" if available else UI.t("本工程禁止外发：MCP 接入不可用")


## M9 A9-3: skill.list - the Skills in the project and the files that cannot be used.
func set_skills(r: Dictionary) -> void:
	_skills = r.get("skills", [])
	var lines := PackedStringArray()
	for s in _skills:
		lines.append("/%s — %s" % [str(s["name"]), str(s["description"])])
	for p in r.get("problems", []):
		lines.append(UI.t("⚠ %s：%s") % [str(p["file"]).get_file(), str(p["message"])])
	_skills_label.text = "\n".join(lines) if not lines.is_empty() else UI.t("还没有 Skill。在 godotforge/skills/ 中新建 .md 文件即可（开头写 name 与 description）。")
	_update_skill_hint()


func set_skills_supported(on: bool) -> void:
	for n in _skill_nodes:
		n.visible = on
	if not on:
		_skills = []
		_update_skill_hint()


func skills_text() -> String:
	return _skills_label.text


func skill_hint_text() -> String:
	return _skill_hint.text if _skill_hint.visible else ""


func press_skills_open() -> void:
	_skills_open.pressed.emit()


## The /name being typed at the start of the input (after any complete ones), or "" when not typing one.
func _typing_skill() -> String:
	var t := _input.text
	if not t.begins_with("/"):
		return "-"
	var parts := t.split(" ")
	var last := parts[parts.size() - 1]
	for i in parts.size() - 1:   # every earlier word must be a /name too
		if not parts[i].begins_with("/"):
			return "-"
	return last.substr(1) if last.begins_with("/") else "-"


func _skill_matches(prefix: String) -> Array:
	return _skills.filter(func(s): return str(s["name"]).begins_with(prefix))


func _update_skill_hint() -> void:
	if _skill_hint == null:
		return
	var typing := _typing_skill()
	if typing == "-":
		_skill_hint.visible = false
		return
	if Time.get_ticks_msec() - _skills_asked_ms > 5000:   # the folder may have changed since the last look
		_skills_asked_ms = Time.get_ticks_msec()
		skills_refresh_requested.emit()
	var found := _skill_matches(typing)
	if found.is_empty():
		_skill_hint.text = (UI.t("没有名为 %s 的 Skill") % typing) if typing != "" else UI.t("工程中还没有 Skill（⚙ 设置 → Skills）")
	else:
		var bits := PackedStringArray()
		for s in found.slice(0, 3):
			bits.append("/%s — %s" % [str(s["name"]), str(s["description"])])
		_skill_hint.text = UI.t("　").join(bits) + (UI.t("（Tab 补全）") if found.size() == 1 or typing != "" else "")
		_skill_hint.tooltip_text = "\n".join(bits)
	_skill_hint.visible = true


## Tab while typing a /name: complete it to the first match. False when there is nothing to complete.
func complete_skill() -> bool:
	var typing := _typing_skill()
	if typing == "-":
		return false
	var found := _skill_matches(typing)
	if found.is_empty():
		return false
	var t := _input.text
	_input.text = t.substr(0, t.length() - typing.length()) + str(found[0]["name"]) + " "
	_input.set_caret_column(_input.text.length())
	_update_skill_hint()
	return true


## As if the developer typed into the input box (tests).
func type_input(text: String) -> void:
	_input.text = text
	_input.text_changed.emit()


func input_text() -> String:
	return _input.text


## A Runtime before 2.15 has no MCP access: the section is hidden.
func set_mcp_supported(on: bool) -> void:
	for n in _mcp_nodes:
		n.visible = on


func mcp_access() -> String:
	return MCP_ACCESS[maxi(0, _mcp_option.selected)]


func mcp_config() -> Dictionary:
	return _mcp_config


func mcp_clients_text() -> String:
	return _mcp_clients.text


func mcp_section_visible() -> bool:
	return _mcp_option.visible


## As if the developer picked an MCP access in the settings page (tests).
func press_mcp_access(access: String) -> void:
	_mcp_option.select(MCP_ACCESS.find(access))
	_mcp_option.item_selected.emit(MCP_ACCESS.find(access))


func press_mcp_copy() -> void:
	_mcp_copy.pressed.emit()


## An MCP client submitted a change group while another conversation is shown.
func show_mcp_notice(client: String, session_id: String, count: int) -> void:
	_mcp_notice_sid = session_id
	(_mcp_notice.get_node("Text") as Label).text = UI.t("%s（MCP）提交了 %d 处修改") % [client, count]
	_mcp_notice.visible = true


func hide_mcp_notice() -> void:
	_mcp_notice.visible = false
	_mcp_notice_sid = ""


func mcp_notice_text() -> String:
	return (_mcp_notice.get_node("Text") as Label).text if _mcp_notice.visible else ""


func press_mcp_notice() -> void:
	if not _mcp_notice_sid.is_empty():
		mcp_group_open_requested.emit(_mcp_notice_sid)


## The project allowed running project code without asking (policy exec_project_granted).
func set_exec_project_granted(on: bool) -> void:
	_exec_grant_label.text = UI.t("本项目已允许运行项目代码，不再询问") if on \
		else UI.t("每个会话第一次运行时询问（计划档可以选“本项目一直允许”；自动档不询问）")
	_exec_grant_row.get_node("RevokeExec").visible = on


func exec_project_granted() -> bool:
	return _exec_grant_row.get_node("RevokeExec").visible


## The error button follows the mode: ask -> "问为什么", suggest / execute -> "修复这条报错". On the strip it shows the
## short verb (修复 / 解释, M10); the full name is its tooltip and explain_label().
func _update_explain_label() -> void:
	if _explain_btn == null:
		return
	var fix := mode() != "ask"
	_explain_full = UI.t("修复这条报错") if fix else UI.t("问为什么")
	_explain_btn.text = UI.t("修复") if fix else UI.t("解释")
	_explain_btn.tooltip_text = (UI.t("修复这条报错：让 AI 提出修复（先给你看 diff，由你决定是否应用）") if fix
		else UI.t("问为什么：解释选中的这条报错"))


func explain_label() -> String:
	return _explain_full


## providers: provider.list entries; selected: id or null.
func set_providers(providers: Array, selected) -> void:
	_updating_providers = true
	_providers.clear()
	_provider_ids.clear()
	for p in providers:
		var where := UI.t("本地") if p.get("kind", "") == "local" else (UI.t("测试") if p.get("kind", "") == "test" else UI.t("云端"))
		var label := UI.t("%s · %s（%s）") % [str(p.get("label", p.get("id", ""))), str(p.get("model", "")), where]
		var idx := _providers.item_count
		_providers.add_item(label)
		_provider_ids.append(str(p.get("id", "")))
		var tip := ""
		if not p.get("available", false):
			_providers.set_item_disabled(idx, true)
			tip = UI.t("不可用：%s（⚙ → 模型服务与 API Key）") % str(p.get("unavailable_reason", ""))
		elif p.get("egress", false):
			tip = UI.t("使用时，问题与相关的工程内容会发送到该服务")
		else:
			tip = UI.t("在本机运行，内容不离开这台电脑")
		_providers.set_item_tooltip(idx, tip)
		if selected != null and str(selected) == _provider_ids[idx]:
			_providers.select(idx)
			_providers.text = provider_short(_providers.get_item_text(idx))   # short at once; _style_bar widens it when it fits
	_updating_providers = false
	setup_card.set_providers(providers, selected)
	var usable := providers.filter(func(p): return p.get("available", false) and str(p.get("kind", "")) != "test")
	var sel_ok := providers.any(func(p): return selected != null and str(p.get("id", "")) == str(selected) and p.get("available", false))
	_needs_setup = not sel_ok and usable.is_empty()
	_refresh_controls()


func selected_provider() -> String:
	var i := _providers.selected
	return _provider_ids[i] if i >= 0 and i < _provider_ids.size() else ""


func provider_enabled(provider_id: String) -> bool:
	var i := _provider_ids.find(provider_id)
	return i >= 0 and not _providers.is_item_disabled(i)


func provider_count() -> int:
	return _provider_ids.size()


## CP-EGRESS: first time this project's content would go to a cloud provider.
func show_egress_confirm(provider_label: String) -> void:
	_egress_label.text = UI.t("首次向 %s 发送本项目内容。确认后本项目使用该模型时不再询问；可随时在 ⚙ 中禁止外发。") % provider_label
	_egress_label.tooltip_text = (UI.t("会发送：你的问题；编辑器上下文（当前场景、选中节点、当前脚本路径与光标、最近报错）；")
		+ UI.t("回答过程中模型读取的脚本、场景结构和工程文件列表。\n不会发送：API Key；.env、私钥、证书等文件不会被索引或读取。"))
	_egress_label.mouse_filter = Control.MOUSE_FILTER_STOP
	_egress_box.visible = true
	_refresh_controls()


func is_egress_confirm_visible() -> bool:
	return _egress_box.visible


func press_egress(allow: bool) -> void:
	(_egress_allow if allow else _egress_decline).pressed.emit()


func set_egress_policy(mode: String) -> void:
	setup_card.set_egress(mode)
	_setting_policy = true
	_deny_check.button_pressed = mode == "deny"
	if mode != "deny":       # deny keeps the redact choice for when the project allows egress again
		_redact_check.button_pressed = mode == "redact"
	_setting_policy = false
	_refresh_controls()


func _egress_mode() -> String:
	if _deny_check.button_pressed:
		return "deny"
	return "redact" if _redact_check.button_pressed else "confirm"


func egress_mode() -> String:
	return _egress_mode()


## test helper: the same path as ticking the box
func set_redact(on: bool) -> void:
	_redact_check.button_pressed = on


func egress_denied() -> bool:
	return _deny_check.button_pressed


## Recent errors (newest first) for the S-01 picker.
func set_errors(errors: Array) -> void:
	var keep := _errors.selected
	_errors.clear()
	for e in errors:
		var file := str(e.get("file", ""))
		var where := "%s:%d" % [file.get_file(), int(e.get("line", 0))] if not file.is_empty() else ""
		var kind := UI.t("⚠ 警告") if str(e.get("kind", "")) == "warning" else UI.t("✖ 报错")
		var label := "%s %s %s" % [kind, where, str(e.get("message", ""))]
		_errors.add_item(label.left(120))
		_errors.set_item_tooltip(_errors.item_count - 1, str(e.get("message", "")))
	if keep >= 0 and keep < _errors.item_count:
		_errors.select(keep)
	_errors_key = str(errors.map(func(e): return [e.get("file", ""), e.get("line", 0), e.get("message", "")]).hash())
	_errors_row.visible = not errors.is_empty() and _errors_key != _errors_hidden_for
	_refresh_controls()


func errors_strip_visible() -> bool:
	return _errors_row.visible


func error_count() -> int:
	return _errors.item_count


func select_error(index: int) -> void:
	_errors.select(index)


func press_explain() -> void:
	if not _explain_btn.disabled:
		_explain_btn.pressed.emit()


func is_send_enabled() -> bool:
	return not _send_btn.disabled


func status_text() -> String:
	return _status_text


# ---- chat ---------------------------------------------------------------------------------
## The text run messages go to: the last block of the chat if it is text, else a new one.
func _run() -> RichTextLabel:
	if _text != null and is_instance_valid(_text) and _text.get_parent() == _action_box \
			and _action_box.get_child(_action_box.get_child_count() - 1) == _text:
		return _text
	_text = _new_text()
	return _text


func append(bbcode: String) -> void:
	end_answer()
	_run().append_text(bbcode + "\n")


func note(text: String, color := "gray") -> void:
	append("[color=%s]%s[/color]" % [_note_color(color), escape(text)])


static func _note_color(color: String) -> String:
	return {"gray": UI.hex(UI.DIM), "orange": UI.hex(UI.WARN)}.get(color, color)


## What the AI looked at or proposed, under its answer. Consecutive lines are one group (M10 phase two): one line
## "⎿ 查看了 3 项、提议了 1 处修改 ▸" that opens to the lines themselves ("⎿ 查看 script.read ✓"); a single line is
## shown as it is; a failure turns the group's line the warning colour.
func tool_line(verb: String, message: String) -> void:
	end_answer()
	var ok := message.ends_with(" ok")
	var shown := (message.left(message.length() - 3) + " ✓") if ok else message
	var dim := UI.hex(UI.DIM)
	var line := ("[color=%s]  ⎿ %s%s[/color]" % [dim, escape(verb), escape(shown)] if ok
		else "[color=%s]  ⎿ %s[/color][color=%s]%s[/color]" % [dim, escape(verb), UI.hex(UI.WARN), escape(shown)])
	if _tools == null or not is_instance_valid(_tools) or _action_box.get_child(_action_box.get_child_count() - 1) != _tools:
		_tools = _tool_group()
	(_tools.get_meta("det") as RichTextLabel).append_text(line + "\n")
	var counts: Dictionary = _tools.get_meta("counts")
	var v := verb.strip_edges()
	counts[v] = int(counts.get(v, 0)) + 1
	_tools.set_meta("n", int(_tools.get_meta("n")) + 1)
	if not ok:
		_tools.set_meta("failed", int(_tools.get_meta("failed")) + 1)
	_tools.set_meta("last", "⎿ %s%s" % [verb, shown])
	_tool_summary(_tools)


func _tool_group() -> VBoxContainer:
	var g := VBoxContainer.new()
	g.add_theme_constant_override("separation", 0)
	g.set_meta("gf_tools", true)
	g.set_meta("counts", {})
	g.set_meta("n", 0)
	g.set_meta("failed", 0)
	var head := Button.new()
	head.flat = true
	head.toggle_mode = true
	head.alignment = HORIZONTAL_ALIGNMENT_LEFT
	head.clip_text = true
	head.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	head.custom_minimum_size = Vector2(40, 0)
	head.add_theme_font_size_override("font_size", UI.size_small())
	for st in ["normal", "hover", "pressed", "focus", "hover_pressed", "disabled"]:   # in line with the lines it opens to
		head.add_theme_stylebox_override(st, StyleBoxEmpty.new())
	var det := _new_text(false)
	det.visible = false
	head.toggled.connect(func(on: bool):
		det.visible = on
		_tool_summary(g))
	g.set_meta("head", head)
	g.set_meta("det", det)
	g.add_child(head)
	g.add_child(det)
	_action_box.add_child(g)
	return g


func _tool_summary(g: VBoxContainer) -> void:
	var head := g.get_meta("head") as Button
	var n := int(g.get_meta("n"))
	var failed := int(g.get_meta("failed"))
	var text := "  " + str(g.get_meta("last"))
	if n > 1:
		var parts: PackedStringArray = []
		var counts: Dictionary = g.get_meta("counts")
		for v in counts:   # v: the verb as shown (translated); TOOL_COUNT is keyed by the Chinese one
			var fmt: String = v + UI.t(" %d 次")
			for k in TOOL_COUNT:
				if UI.t(k) == v:
					fmt = UI.t(TOOL_COUNT[k])
			parts.append(fmt % int(counts[v]))
		text = "  ⎿ " + UI.t("、").join(parts) + (UI.t("，%d 个没有成功") % failed if failed > 0 else "") + (" ▾" if head.button_pressed else " ▸")
	head.text = text
	head.tooltip_text = UI.t("展开 / 收起这几步") if n > 1 else ""
	head.mouse_filter = Control.MOUSE_FILTER_STOP if n > 1 else Control.MOUSE_FILTER_IGNORE
	head.focus_mode = Control.FOCUS_ALL if n > 1 else Control.FOCUS_NONE
	var col := UI.WARN if failed > 0 else UI.DIM
	for key in ["font_color", "font_hover_color", "font_pressed_color", "font_focus_color", "font_hover_pressed_color"]:
		head.add_theme_color_override(key, col)


## The developer's message: a faint block, easy to find in a long chat (where: a touchpoint, e.g. "场景树").
func user_line(text: String, where := "") -> void:
	if _conversation_title == "":
		_set_conversation_title(text)
	end_answer()
	var blk := PanelContainer.new()
	var sb := StyleBoxFlat.new()
	sb.bg_color = UI.USER_BG
	sb.set_corner_radius_all(UI.sp(6))
	sb.content_margin_left = UI.sp(10)
	sb.content_margin_right = UI.sp(10)
	sb.content_margin_top = UI.sp(6)
	sb.content_margin_bottom = UI.sp(6)
	blk.add_theme_stylebox_override("panel", sb)
	blk.set_meta("gf_user", (UI.t("〔%s〕") % where if where != "" else "") + text)
	var l := _new_text(false)
	l.append_text(("[color=%s]%s[/color] " % [UI.hex(UI.DIM), escape(where)] if where != "" else "") + escape(text))
	blk.add_child(l)
	_action_box.add_child(blk)


## Streamed model text: plain text, never interpreted as BBCode; the answer is body text, no symbol in front.
func append_delta(text: String) -> void:
	if not _answer_open:
		_answer_open = true
		_answer = _new_text()
		_answer.set_meta("gf_answer", true)
	_answer.append_text(escape(text))


func end_answer() -> void:
	if _answer_open:
		_answer_open = false
		_answer = null


## A run of chat text (added to the chat unless add is false).
func _new_text(add := true) -> RichTextLabel:
	var r := RichTextLabel.new()
	r.bbcode_enabled = true
	r.fit_content = true
	r.scroll_active = false
	r.selection_enabled = true
	r.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	r.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	r.custom_minimum_size = Vector2(60, 0)
	r.add_theme_constant_override("line_separation", 3)
	for st in ["normal", "focus"]:   # plain text on the Dock, no box from the editor theme
		r.add_theme_stylebox_override(st, StyleBoxEmpty.new())
	if add:
		_action_box.add_child(r)
	return r


## Everything said in the chat, as a transcript (cards are not part of it; their outcome is noted in the text):
## the developer's messages "❯ …", the AI's answers "● …", tool lines "⎿ …" (folded or not).
func log_text() -> String:
	var parts: PackedStringArray = []
	for c in _action_box.get_children():
		if c.has_meta("gf_user"):
			parts.append("\n❯ %s\n" % str(c.get_meta("gf_user")))
		elif c.has_meta("gf_tools"):
			parts.append((c.get_meta("det") as RichTextLabel).get_parsed_text())
		elif c is RichTextLabel:
			parts.append(("● %s\n" if c.has_meta("gf_answer") else "%s") % (c as RichTextLabel).get_parsed_text())
	return "".join(parts)


## An example task from the empty chat: into the input, to be edited or sent.
func use_example(text: String) -> void:
	_input.text = text
	_input.set_caret_line(_input.get_line_count() - 1)
	_input.set_caret_column(_input.get_line(_input.get_line_count() - 1).length())
	_input.grab_focus()


func examples_visible() -> bool:
	return _examples.visible


static func escape(text: String) -> String:
	return text.replace("[", "[lb]")


## Follow the end of the chat - unless the developer scrolled up to read.
var _at_end := true


func _follow() -> void:
	if _log == null or not is_inside_tree():
		return
	var bar := _log.get_v_scroll_bar()
	var follow := _at_end or pending_card() != null
	if follow:
		# after the new content has its size (a card lays itself out over a frame or two)
		await get_tree().process_frame
		await get_tree().process_frame
		_log.scroll_vertical = int(bar.max_value)
	_at_end = _log.scroll_vertical + _log.size.y >= bar.max_value - 24


# ---- settings ---------------------------------------------------------------------------
func set_probe_installed(on: bool) -> void:
	_probe_installed = on
	_probe_label.text = UI.t("运行时探针：") + (UI.t("已安装") if on else UI.t("未安装（AI 看不到运行中的游戏）"))
	_probe_btn.text = UI.t("移除探针") if on else UI.t("安装探针…")
	_probe_btn.tooltip_text = UI.t("从 project.godot 移除 GodotForgeProbe") if on else UI.t("让 AI 能观察从编辑器运行的游戏（会先说明并请你确认）")


func probe_installed() -> bool:
	return _probe_installed


## Test helper: the same path as a click on 安装探针… / 移除探针.
func press_probe() -> void:
	_probe_btn.pressed.emit()


## Test helper: the same path as the title menu's 📄 本对话的审计报告.
func press_audit() -> void:
	_title.get_popup().id_pressed.emit(TITLE_MENU_AUDIT)


## Test helper: the title menu's 复制会话 ID.
func press_copy_session_id() -> void:
	_title.get_popup().id_pressed.emit(TITLE_MENU_COPY_ID)


# ---- input ------------------------------------------------------------------------------
func submit(text: String) -> void:
	_on_submit(text)


func _on_submit(text: String) -> void:
	text = text.strip_edges()
	if text.is_empty() or not _connected or _running or _waiting or _egress_box.visible:
		return
	_input.clear()
	if _settings.visible:
		_settings_btn.button_pressed = false
	user_line(text)
	send_requested.emit(text)


func press_cancel() -> void:
	if not _cancel_btn.disabled:
		_cancel_btn.pressed.emit()


## Keys in the input box, as in Claude Code: Enter sends, Shift+Enter is a new line, Esc stops the task,
## Shift+Tab switches the mode. While a card waits: its number keys and Enter.
func _on_input_key(event: InputEvent) -> void:
	var k := event as InputEventKey
	if k == null or not k.pressed or k.echo:
		return
	var pending := pending_card()
	if pending != null and _handle_card_key(pending, k):
		_input.accept_event()
		return
	match k.keycode:
		KEY_ENTER, KEY_KP_ENTER:
			if not k.shift_pressed:
				_on_submit(_input.text)
				_input.accept_event()
		KEY_ESCAPE:
			if not _cancel_btn.disabled:
				press_cancel()
				_input.accept_event()
		KEY_TAB:
			if not k.shift_pressed and complete_skill():
				_input.accept_event()
				return
			if k.shift_pressed:
				if not _mode.disabled:
					set_level(LEVELS[(LEVELS.find(level()) + 1) % LEVELS.size()])
				_input.accept_event()


## Number keys and Enter for the waiting card, also when a button inside the Dock has the focus.
func _unhandled_key_input(event: InputEvent) -> void:
	var k := event as InputEventKey
	if k == null or not k.pressed or k.echo:
		return
	var focus := get_viewport().gui_get_focus_owner()
	if focus == null or not is_ancestor_of(focus) or focus is LineEdit or focus is TextEdit:
		return
	var pending := pending_card()
	if pending != null and _handle_card_key(pending, k):
		get_viewport().set_input_as_handled()


func _handle_card_key(pending: Control, k: InputEventKey) -> bool:
	if k.ctrl_pressed or k.alt_pressed or k.meta_pressed:
		return false
	var n := -1
	if k.keycode >= KEY_1 and k.keycode <= KEY_9:
		n = k.keycode - KEY_0
	elif k.keycode >= KEY_KP_1 and k.keycode <= KEY_KP_9:
		n = k.keycode - KEY_KP_0
	elif k.keycode in [KEY_ENTER, KEY_KP_ENTER] and not k.shift_pressed and _input.text.strip_edges().is_empty():
		n = 0
	if n < 0:
		return false
	var b := UI.button_for_key(pending, n)
	if b == null:
		return false
	b.pressed.emit()
	return true


## The card that waits for the developer now (the egress confirmation first), or null.
func pending_card() -> Control:
	if _egress_box.visible:
		return _egress_box
	for c in [exec_card, question_card, plan_card, txn_card, card]:
		if UI.is_pending(c):
			return c
	return null


const PENDING_NAME := {"question": "回答问题", "plan": "确认计划", "step": "审查修改组", "txn": "批准批量修改",
	"exec": "允许或拒绝运行", "egress": "确认外发"}


func _pending_kind(c: Control) -> String:
	if c == _egress_box:
		return "egress"
	if c == question_card:
		return "question"
	if c == plan_card:
		return "plan"
	if c == txn_card:
		return "txn"
	if c == exec_card:
		return "exec"
	return "step"


## A card shows something new (a new question, plan, change group, request, validation): it moves to the end of the
## chat - the place where things happen now. What it showed before stays in the history as one line.
func _place_cards() -> void:
	for c in [validation_card, plan_card, question_card, txn_card, card, exec_card, _egress_box]:
		if not (c as Control).visible:
			continue
		var key := _card_key(c)
		if _card_keys.get(c, "") == key:
			if c.has_method("summary"):
				_card_lines[c] = c.summary()   # what stays in the history when the card moves on
			continue
		var line: String = _card_lines.get(c, "") if _card_keys.has(c) else ""
		_card_keys[c] = key
		_card_lines.erase(c)
		if line != "":
			var keep := RichTextLabel.new()
			keep.bbcode_enabled = true
			keep.fit_content = true
			keep.scroll_active = false
			keep.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
			keep.custom_minimum_size = Vector2(80, 0)
			keep.append_text("[color=%s]%s[/color]" % [UI.hex(UI.DIM), escape(line)])
			_action_box.add_child(keep)
			_action_box.move_child(keep, (c as Control).get_index())
		_action_box.move_child(c, -1)
		_text = null
		_at_end = true
		_follow.call_deferred()


func _card_key(c: Control) -> String:
	if c == _egress_box:
		return "egress:" + _egress_label.text
	if c == validation_card:
		return "validation:" + str(validation_card.report_id)
	if c == question_card:
		return "q:" + question_card.question_id()
	if c == plan_card:
		return "p:" + plan_card.plan_id()
	if c == exec_card:
		return "x:" + exec_card.request_id()
	if c == txn_card:
		return "t:" + txn_card.txn_id()
	return "s:" + str(card.step.get("step_id", ""))


## Kept for older code paths: the cards are part of the chat now.
func _layout_actions() -> void:
	_place_cards()


func _scroll_to_pending() -> void:
	_follow()


func _refresh_controls() -> void:
	if _send_btn == null:
		return
	var egress_waiting := _egress_box.visible
	var pending := pending_card()
	# M10: only the card that waits is drawn as waiting - never two at once
	for c in [exec_card, question_card, plan_card, txn_card, card, _egress_box]:
		(c as Control).set_meta("gf_managed", true)
		UI.highlight(c, c == pending)
	_style_bar()
	_send_btn.disabled = not _connected or _running or _waiting or egress_waiting
	_deny_check.disabled = not _connected or _running
	_redact_check.disabled = not _connected or _running or _deny_check.button_pressed
	_last_btn.disabled = not _connected
	_input.editable = _connected and not (_running or _waiting or egress_waiting)
	_cancel_btn.disabled = not (_connected and (_running or _waiting))
	_cancel_btn.visible = not _cancel_btn.disabled
	_send_btn.visible = _cancel_btn.disabled
	# the confirmation card is about the selected provider: no switching while it is shown
	_providers.disabled = not _connected or _running or egress_waiting or _provider_ids.is_empty()
	_new_btn.disabled = _running or _waiting
	_history_btn.disabled = not _history_supported
	var empty_chat := log_text().strip_edges() == ""
	_start_hint.visible = _connected and _needs_setup and empty_chat
	_examples.visible = _connected and not _needs_setup and empty_chat and pending == null and not _running \
		and not _waiting and _action_box.is_visible_in_tree()
	_progress.visible = _running
	for b in _history_rows:   # another conversation opens only when nothing runs or waits here
		b.disabled = _running or _waiting or bool(b.get_meta("current", false))
		b.tooltip_text = (UI.t("当前对话还在进行或在等你决定：完成或停止后再切换") if (_running or _waiting)
			else str(b.get_meta("title", "")))
	_mode.disabled = _running or _waiting or not _level_supported
	_explain_btn.disabled = not _connected or _running or egress_waiting or _errors.item_count == 0
	_setup_btn.disabled = not _connected or not _setup_available or _running or _waiting
	_validate_btn.disabled = not _connected or validation_card.state() in ["starting", "running"]
	if validation_card.state() != "idle" and not validation_card.visible:
		validation_card.visible = true
	_place_cards()
	if pending != _last_pending and pending != null:
		_follow.call_deferred()
	_last_pending = pending
	_back_banner.visible = _settings.visible and pending != null
	if _back_banner.visible:
		_back_banner.text = UI.t("▲ 有事等你决定：%s · 返回对话") % UI.t(str(PENDING_NAME[_pending_kind(pending)]))
	_input.placeholder_text = _placeholder(pending)
	_hint.text = _hint_text(pending)
	_hint.add_theme_color_override("font_color", UI.LEVEL["auto"] if pending == null and not _running and mode() == "execute"
		and level() == "auto" else UI.DIM)
	_hint.tooltip_text = _hint.text


func _placeholder(pending: Control) -> String:
	if not _connected:
		return UI.t("Runtime 未连接")
	if pending != null or _waiting:
		return UI.t("处理完上面的卡片后可以继续输入")
	if _running:
		return UI.t("AI 正在处理…")
	return {"ask": UI.t("问点什么，例如：为什么角色不动？"), "suggest": UI.t("要修什么，例如：修复角色不动的问题"),
		"execute": UI.t("要做什么，例如：修复角色不动；加一个二段跳")}[mode()]


func _hint_text(pending: Control) -> String:
	if not _connected:
		return "○ " + (_status_text if _status_text != "" else UI.t("未连接"))
	if pending != null:
		return UI.t("数字键选择 · Enter 主选项 · Esc 停止")
	if _running:
		return UI.t("运行中 %s · Esc 停止") % _elapsed()
	if mode() != "execute":
		return UI.t("%s模式 · Enter 发送 · Shift+Enter 换行") % UI.t(str(MODE_TEXT[MODES.find(mode())]))
	return {"manual": UI.t("手动：每组修改先给你审查 · Enter 发送 · Shift+Tab 切换"),
		"plan": UI.t("计划：先问清楚、确认计划，之后自动执行 · Enter 发送 · Shift+Tab 切换"),
		"auto": UI.t("⚠ 自动：修改直接生效（高影响操作仍会问你）· Shift+Tab 切换")}[level()]


## How long the current task has run, m:ss.
func _elapsed() -> String:
	var s := maxi(0, (Time.get_ticks_msec() - _run_started_ms) / 1000)
	return "%d:%02d" % [s / 60, s % 60]


## The composer's row (M10): the level as a coloured pill (手动 grey, 计划 blue, 自动 amber); the model as its
## service's name ("DeepSeek"), with the model too when the Dock is wide; 验证 as a word unless the Dock is narrow.
func _style_bar() -> void:
	var lv := level()
	if lv != _bar_level:
		_bar_level = lv
		var col: Color = UI.LEVEL.get(lv, UI.DIM)
		_mode.flat = false   # a flat button draws no background: the pill needs one
		# the pill is the affordance; no arrow (saves its width in a narrow Dock; Shift+Tab also switches)
		_mode.add_theme_icon_override("arrow", ImageTexture.new())
		_mode.custom_minimum_size = Vector2.ZERO
		for state in ["normal", "hover", "pressed", "focus", "disabled"]:
			var sb := StyleBoxFlat.new()
			sb.bg_color = Color(col, 0.16 if state != "hover" else 0.24)
			sb.draw_center = state != "focus"
			sb.set_corner_radius_all(UI.sp(10))
			sb.content_margin_left = UI.sp(6)
			sb.content_margin_right = UI.sp(6)
			sb.content_margin_top = UI.sp(2)
			sb.content_margin_bottom = UI.sp(2)
			if state == "focus":
				sb.border_color = Color(col, 0.6)
				sb.set_border_width_all(1)
			_mode.add_theme_stylebox_override(state, sb)
		for key in ["font_color", "font_hover_color", "font_pressed_color", "font_focus_color"]:
			_mode.add_theme_color_override(key, col)
		_mode.add_theme_color_override("font_disabled_color", Color(col, 0.6))
	# 发送 / 停止 with a narrower side padding in this row (the model needs the room); once in the editor's theme
	if is_inside_tree() and not _cancel_btn.has_theme_stylebox_override("hover_pressed"):
		for btn in [_send_btn, _cancel_btn]:
			for st in ["normal", "hover", "pressed", "focus", "disabled", "hover_pressed"]:
				var sb := (btn as Button).get_theme_stylebox(st).duplicate() as StyleBox
				sb.content_margin_left = UI.sp(8)
				sb.content_margin_right = UI.sp(8)
				(btn as Button).add_theme_stylebox_override(st, sb)
	var panel := get_parent() as Control   # the width the panel gives
	var w := panel.size.x if panel != null and panel.size.x > 0.0 else size.x
	var wide := w >= 320.0 or w <= 0.0
	if wide != _verify_wide:
		_verify_wide = wide
		_validate_btn.text = UI.t("验证") if wide else "✓"
	var i := _providers.selected
	if i < 0 or i >= _providers.item_count:
		return
	# The model button gets the row's leftover width. It shows the longest form that fits there:
	# "DeepSeek · deepseek-chat", else "DeepSeek"; in a narrow Dock without its arrow, then a step smaller.
	var full := _providers.get_item_text(i)
	var font := _providers.get_theme_font("font")
	var room := _providers.size.x - _providers.get_theme_stylebox("normal").get_minimum_size().x - UI.sp(2)
	if not _providers.has_theme_icon_override("arrow"):
		_arrow_w = _providers.get_theme_icon("arrow").get_width() + _providers.get_theme_constant("arrow_margin")
	var fits := func(s: String, fs: int, with_arrow: bool) -> bool:
		return font == null or _providers.size.x <= 0.0 \
			or font.get_string_size(s, HORIZONTAL_ALIGNMENT_LEFT, -1, fs).x + (_arrow_w if with_arrow else 0.0) <= room
	var text := provider_short(full, true)
	var with_arrow := true
	var fs := UI.FONT
	if not fits.call(text, fs, true):
		text = provider_short(full, false)
		if not fits.call(text, fs, true):
			with_arrow = false
			if not fits.call(text, fs, false):
				fs = UI.size_small()
	if with_arrow == _providers.has_theme_icon_override("arrow"):
		if with_arrow:
			_providers.remove_theme_icon_override("arrow")
		else:
			_providers.add_theme_icon_override("arrow", ImageTexture.new())
	if (fs != UI.FONT) != _providers.has_theme_font_size_override("font_size"):
		if fs != UI.FONT:
			_providers.add_theme_font_size_override("font_size", fs)
		else:
			_providers.remove_theme_font_size_override("font_size")
	if _providers.text != text:
		_providers.text = text

## "DeepSeek · deepseek-chat（云端）" -> "DeepSeek" (with_model: "DeepSeek · deepseek-chat");
## "本地模型（llama.cpp / OpenAI 兼容） · qwen（本地）" -> "本地模型".
static func provider_short(full: String, with_model := false) -> String:
	var parts := full.split(" · ", true, 1)
	var service := parts[0].split(UI.t("（"))[0].strip_edges()
	if with_model and parts.size() > 1:
		return service + " · " + parts[1].split(UI.t("（"))[0].strip_edges()
	return service


func select_provider(provider_id: String) -> bool:
	var i := _provider_ids.find(provider_id)
	if i < 0 or _providers.is_item_disabled(i):
		return false
	_providers.select(i)
	_providers.text = provider_short(_providers.get_item_text(i))   # short at once; _style_bar widens it when it fits
	_on_provider_item_selected(i)
	return true


func _on_provider_item_selected(index: int) -> void:
	if _updating_providers or index < 0 or index >= _provider_ids.size():
		return
	provider_selected.emit(_provider_ids[index])


func _on_new_conversation() -> void:
	clear_conversation()
	new_conversation_requested.emit()
	if _history.visible:
		_history_btn.button_pressed = false
	_input.grab_focus.call_deferred()


# ---- conversations (FRONTEND.md 4) -----------------------------------------------------------
## An empty chat for a new or another conversation: the text, the one-line history of cards and the undo buttons go;
## the cards are hidden (none is waiting - ＋ and opening another conversation are off while one is).
func clear_conversation() -> void:
	for c in _action_box.get_children():
		if c in [validation_card, plan_card, question_card, txn_card, card, exec_card, _egress_box]:
			continue
		_action_box.remove_child(c)
		c.queue_free()
	for c in [plan_card, question_card, txn_card, card, exec_card]:
		(c as Control).visible = false
	validation_card.reset()
	_card_keys.clear()
	_card_lines.clear()
	_text = null
	_answer_open = false
	_answer = null
	_tools = null
	_at_end = true
	_set_conversation_title("")
	_refresh_controls()


func set_conversation_title(text: String) -> void:
	_set_conversation_title(text)


## A card's one-line outcome in a rebuilt conversation (session.history), as the chat leaves it when a card moves on.
func card_line(text: String) -> void:
	append("[color=%s]%s[/color]" % [UI.hex(UI.DIM), escape(text)])


# ---- settings in Godot's Editor Settings (FRONTEND.md 3.2, 6) -----------------------------------
## ⚙ (and 打开设置): the Editor Settings route when the plugin has it, else the Dock's own page.
func open_settings() -> void:
	if settings_in_editor:
		settings_requested.emit()
	else:
		_open_page_in_dock()


## The Dock's own settings page (the fallback; and what the wizard and the autonomy panel open).
func _open_page_in_dock() -> void:
	if _settings_lent:
		return   # shown in Editor Settings right now
	if not _settings.visible:
		_settings_btn.set_pressed_no_signal(true)
		_show_settings(true)


## Editor Settings shows the GodotForge section: the settings page goes there (one page - every widget keeps its
## state and its connections); the Dock's page and its header step aside.
func lend_settings_page(holder: Control) -> void:
	if _settings.visible:
		_settings_btn.set_pressed_no_signal(false)
		_show_settings(false)
	if _settings_page.get_parent() != null:
		_settings_page.get_parent().remove_child(_settings_page)
	_settings_head.visible = false
	holder.add_child(_settings_page)
	_settings_lent = true


## The section is gone (another section, a rebuild, the dialog closed): the page comes home.
func take_back_settings_page() -> void:
	if not is_instance_valid(_settings_page):
		return
	if _settings_page.get_parent() != _settings:
		if _settings_page.get_parent() != null:
			_settings_page.get_parent().remove_child(_settings_page)
		_settings.add_child(_settings_page)
	_settings_head.visible = true
	_settings_lent = false


func settings_lent() -> bool:
	return _settings_lent


func settings_page() -> Control:
	return _settings_page


func start_hint_visible() -> bool:
	return _start_hint.visible


func set_history_supported(on: bool) -> void:
	_history_supported = on
	_history_btn.tooltip_text = UI.t("过去的对话") if on else UI.t("过去的对话（连接的 Runtime 版本较旧，不支持）")
	if not on and _history.visible:
		_history_btn.button_pressed = false
	_refresh_controls()


func _show_history(on: bool) -> void:
	if on and _settings.visible:
		_settings_btn.set_pressed_no_signal(false)
		_show_settings(false)
	_history.visible = on
	_log.visible = not on and not _settings.visible
	if on:
		_history_next = ""
		history_requested.emit("")
	_refresh_controls()


func history_visible() -> bool:
	return _history.visible


## session.list result: rows for the page (append: the next, older page). current: the conversation shown now.
func show_history(sessions: Array, next, current: String, append := false) -> void:
	if not append:
		for c in _history_list.get_children():
			_history_list.remove_child(c)
			c.queue_free()
		_history_rows.clear()
	var rows := sessions.duplicate()
	if not append:   # what waits for the developer first
		rows.sort_custom(func(a, b): return bool(a.get("waiting", false)) and not bool(b.get("waiting", false)))
	for s in rows:
		var sid := str(s.get("session_id", ""))
		var title := str(s.get("title", "")).strip_edges()
		var box := VBoxContainer.new()
		box.add_theme_constant_override("separation", 0)
		var b := Button.new()
		b.text = title if title != "" else UI.t("（没有内容）")
		b.flat = true
		b.alignment = HORIZONTAL_ALIGNMENT_LEFT
		b.clip_text = true
		b.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		b.custom_minimum_size = Vector2(60, 0)
		b.set_meta("session_id", sid)
		b.set_meta("title", title)
		b.set_meta("current", sid == current)
		b.pressed.connect(func(): conversation_open_requested.emit(sid))
		box.add_child(b)
		var st := str(s.get("state", ""))
		var state := UI.t("等你决定") if s.get("waiting", false) else (UI.t("进行中") if s.get("running", false)
			else UI.t(str(STATE_TEXT.get(st, st))))
		var kind := "wait" if s.get("waiting", false) else ("run" if s.get("running", false) else STATE_KIND.get(st, "off"))
		# M10 phase three: the state as a coloured tag, then when and whether it is the conversation shown now
		var line := HBoxContainer.new()
		line.add_theme_constant_override("separation", UI.sp(6))
		line.set_meta("gf_history_line", "%s · %s%s" % [_ago(str(s.get("updated_at", ""))), state, UI.t(" · 当前对话") if sid == current else ""])
		var tag := UI.tag(state, kind)
		line.add_child(tag)
		var meta := Label.new()
		meta.text = _ago(str(s.get("updated_at", ""))) + (UI.t(" · 当前对话") if sid == current else "")
		meta.clip_text = true
		meta.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		meta.custom_minimum_size = Vector2(40, 0)
		meta.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		meta.add_theme_font_size_override("font_size", UI.size_caption())
		meta.add_theme_color_override("font_color", UI.DIM)
		line.add_child(meta)
		box.add_child(line)
		if sid == current:   # the conversation shown now: a faint block, like the developer's messages
			UI.setting_row(b)
			var cur := StyleBoxFlat.new()
			cur.bg_color = UI.USER_BG
			cur.set_corner_radius_all(UI.sp(4))
			cur.content_margin_left = UI.sp(6)
			cur.content_margin_right = UI.sp(6)
			cur.content_margin_top = UI.sp(3)
			cur.content_margin_bottom = UI.sp(3)
			b.add_theme_stylebox_override("normal", cur)
			b.add_theme_stylebox_override("disabled", cur)   # it cannot be opened again, but still shows where you are
		else:
			UI.setting_row(b)
		_history_list.add_child(box)
		_history_rows.append(b)
	if _history_list.get_child_count() == 0:
		var empty := Label.new()
		empty.text = UI.t("还没有过去的对话。发出第一条消息后，对话会出现在这里。")
		empty.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		empty.custom_minimum_size = Vector2(80, 0)
		empty.add_theme_color_override("font_color", UI.DIM)
		_history_list.add_child(empty)
	_history_next = str(next) if next != null else ""
	_history_more.visible = _history_next != ""
	_refresh_controls()


## Test helpers: the rows on the page, and a click on one.
func history_rows() -> Array:
	return _history_rows.map(func(b): return {"session_id": b.get_meta("session_id"), "text": b.text, "disabled": b.disabled})


func press_history_row(i: int) -> void:
	if i >= 0 and i < _history_rows.size() and not _history_rows[i].disabled:
		_history_rows[i].pressed.emit()


## The chat is shown again (after a conversation was opened from the page).
func show_chat() -> void:
	if _history.visible:
		_history_btn.button_pressed = false


static func _ago(iso: String) -> String:
	if iso.length() < 19:
		return ""
	var t := Time.get_unix_time_from_datetime_string(iso.substr(0, 19))
	var s := int(Time.get_unix_time_from_system() - t)
	if s < 60:
		return UI.t("刚刚")
	if s < 3600:
		return UI.t("%d 分钟前") % (s / 60)
	if s < 86400:
		return UI.t("%d 小时前") % (s / 3600)
	if s < 86400 * 30:
		return UI.t("%d 天前") % (s / 86400)
	return iso.substr(0, 10)

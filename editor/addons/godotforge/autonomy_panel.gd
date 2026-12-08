@tool
extends VBoxContainer
const UI := preload("res://addons/godotforge/ui.gd")
## Autonomy settings (M3, ROADMAP G3-3): one row per kind of operation, a level for the project
## (godotforge.toml, shared) and one for this developer; the effective level is the stricter of the
## two (never > ask > auto). The hard rules are listed: no setting can relax them. Changes go out as
## policy.update (control plane) from plugin.gd; the model has no way to change any of this.

signal level_changed(scope: String, key: String, level: String)

const KEYS := ["read_project", "edit_current_script", "edit_other_script", "create_file", "scene_edit",
	"modify_project_godot", "autoload_change", "delete", "run_game", "repair_after_failure"]
const NAMES := {"read_project": "读取工程", "edit_current_script": "修改当前脚本", "edit_other_script": "修改其他脚本",
	"create_file": "新建文件", "scene_edit": "修改场景", "modify_project_godot": "修改 project.godot",
	"autoload_change": "修改自动加载", "delete": "删除文件", "run_game": "运行游戏", "repair_after_failure": "验证失败后修复"}
const LEVELS := ["auto", "ask", "never"]
const LEVEL_TEXT := {"auto": "自动", "ask": "询问", "never": "禁止"}
const HARD_TEXT := {"CP-PLAN": "执行前确认计划", "CP-SCOPE": "超出计划时询问", "CP-EGRESS": "首次外发时确认"}

var policy: Dictionary = {}       # AutonomyPolicy from policy.get / policy.update
var _pickers: Dictionary = {}     # "project:key" / "user:key" -> OptionButton
var _effective: Dictionary = {}   # key -> Label
var _hard: Label
var _setting := false


func _init() -> void:
	name = "AutonomyPanel"
	var head := Label.new()
	head.text = UI.t("自主度：每类操作的处理方式（项目设置写入 godotforge.toml，可提交共享；“我的”只对你生效）。生效值取两者中更严格的一个。")
	head.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	head.add_theme_color_override("font_color", UI.DIM)
	add_child(head)
	var grid := GridContainer.new()
	grid.columns = 4
	for t in [UI.t("操作"), UI.t("项目"), UI.t("我的"), UI.t("生效")]:
		var l := Label.new()
		l.text = t
		l.add_theme_color_override("font_color", UI.INFO)
		grid.add_child(l)
	for key in KEYS:
		var n := Label.new()
		n.text = UI.t(str(NAMES[key]))
		n.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		grid.add_child(n)
		for scope in ["project", "user"]:
			var o := OptionButton.new()
			o.fit_to_longest_item = false
			o.add_item("—")
			o.set_item_disabled(0, true)
			o.set_item_tooltip(0, UI.t("未设置：由另一层或内置默认值决定"))
			for lv in LEVELS:
				o.add_item(UI.t(str(LEVEL_TEXT[lv])))
			o.item_selected.connect(func(i: int):
				if not _setting and i > 0:
					level_changed.emit(scope, key, LEVELS[i - 1]))
			_pickers["%s:%s" % [scope, key]] = o
			grid.add_child(o)
		var e := Label.new()
		_effective[key] = e
		grid.add_child(e)
	add_child(grid)
	_hard = Label.new()
	_hard.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_hard.add_theme_color_override("font_color", UI.DIM)
	add_child(_hard)
	_build_budget()


# ---- budget (M4, G4-2) -------------------------------------------------------------------------
## Spending limits of this project: money for priced models (per task, per day), tokens per task for models
## without a price. 0 = no limit. Saved with policy.update (control plane) from plugin.gd.
signal budget_changed(limits: Dictionary)

var budget: Dictionary = {}
var _task_amount: SpinBox
var _day_amount: SpinBox
var _currency: LineEdit
var _task_tokens: SpinBox
var _spent: Label


func _build_budget() -> void:
	var head := Label.new()
	head.text = UI.t("费用预算（本项目）：达到上限时任务停止并提示。0 表示不限。没有价格的模型（本地模型等）按每个任务的 token 数计。")
	head.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	head.add_theme_color_override("font_color", UI.DIM)
	add_child(head)
	var grid := GridContainer.new()
	grid.columns = 2
	_task_amount = _spin(grid, UI.t("每个任务（金额）"), 0.0, 1000.0, 0.01)
	_day_amount = _spin(grid, UI.t("每天（金额）"), 0.0, 10000.0, 0.01)
	var cl := Label.new()
	cl.text = UI.t("货币")
	grid.add_child(cl)
	_currency = LineEdit.new()
	_currency.text = "USD"
	_currency.max_length = 3
	grid.add_child(_currency)
	_task_tokens = _spin(grid, UI.t("每个任务（token，无价格的模型）"), 0, 100000000, 1000)
	add_child(grid)
	var row := HBoxContainer.new()
	_spent = Label.new()
	_spent.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_spent.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	row.add_child(_spent)
	var save := Button.new()
	save.text = UI.t("保存预算")
	save.pressed.connect(func(): budget_changed.emit(limits_from_fields()))
	row.add_child(save)
	add_child(row)


func _spin(grid: GridContainer, text: String, lo: float, hi: float, step: float) -> SpinBox:
	var l := Label.new()
	l.text = text
	l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	grid.add_child(l)
	var s := SpinBox.new()
	s.min_value = lo
	s.max_value = hi
	s.step = step
	grid.add_child(s)
	return s


func limits_from_fields() -> Dictionary:
	var cur := _currency.text.strip_edges().to_upper()
	var money := func(v: float): return null if v <= 0.0 else {"amount": v, "currency": cur}
	return {"task": money.call(_task_amount.value), "day": money.call(_day_amount.value),
		"task_tokens": null if _task_tokens.value <= 0 else int(_task_tokens.value)}


func set_budget(state: Dictionary) -> void:
	budget = state.duplicate(true)
	var lim: Dictionary = budget.get("limits", {})
	var task = lim.get("task")
	var day = lim.get("day")
	_task_amount.value = float(task["amount"]) if task is Dictionary else 0.0
	_day_amount.value = float(day["amount"]) if day is Dictionary else 0.0
	if task is Dictionary or day is Dictionary:
		_currency.text = str((task if task is Dictionary else day)["currency"])
	_task_tokens.value = float(lim["task_tokens"]) if lim.get("task_tokens") != null else 0.0
	var today: Dictionary = budget.get("today", {})
	var spent = today.get("spent")
	_spent.text = UI.t("今天（%s）已用：%s，%d tokens") % [str(today.get("date", "")),
		("%.4f %s" % [float(spent["amount"]), str(spent["currency"])]) if spent is Dictionary else "—", int(today.get("tokens", 0))]


## test helper: fill the fields and press 保存预算
func save_budget(task_amount: float, day_amount: float, currency: String, task_tokens: int) -> void:
	_task_amount.value = task_amount
	_day_amount.value = day_amount
	_currency.text = currency
	_task_tokens.value = task_tokens
	budget_changed.emit(limits_from_fields())


func set_policy(autonomy: Dictionary) -> void:
	policy = autonomy.duplicate(true)
	_setting = true
	for key in KEYS:
		for scope in ["project", "user"]:
			var lv = policy.get(scope, {}).get(key)
			_pickers["%s:%s" % [scope, key]].select(0 if lv == null else LEVELS.find(str(lv)) + 1)
		var eff := str(policy.get("effective", {}).get(key, ""))
		_effective[key].text = UI.t(str(LEVEL_TEXT.get(eff, eff)))
		_effective[key].add_theme_color_override("font_color",
			{"auto": UI.OK, "ask": UI.WARN, "never": UI.ERROR}.get(eff, UI.INK))
	_setting = false
	var hard: Array = policy.get("hard_rules", [])
	_hard.text = UI.t("任何设置都不能放宽：") + UI.t("、").join(hard.map(func(h): return UI.t(str(HARD_TEXT.get(str(h), str(h)))))) \
		+ UI.t("；建议模式下每处修改都先给你看。")


func effective(key: String) -> String:
	return str(policy.get("effective", {}).get(key, ""))


## test helper: the same path as picking an item
func pick(scope: String, key: String, level: String) -> bool:
	var o: OptionButton = _pickers.get("%s:%s" % [scope, key])
	var i := LEVELS.find(level)
	if o == null or i < 0:
		return false
	o.select(i + 1)
	o.item_selected.emit(i + 1)
	return true

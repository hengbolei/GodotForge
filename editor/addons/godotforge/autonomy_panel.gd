@tool
extends VBoxContainer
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
	head.text = "自主度：每类操作的处理方式（项目设置写入 godotforge.toml，可提交共享；“我的”只对你生效）。生效值取两者中更严格的一个。"
	head.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	head.add_theme_color_override("font_color", Color(0.75, 0.75, 0.75))
	add_child(head)
	var grid := GridContainer.new()
	grid.columns = 4
	for t in ["操作", "项目", "我的", "生效"]:
		var l := Label.new()
		l.text = t
		l.add_theme_color_override("font_color", Color(0.55, 0.8, 1.0))
		grid.add_child(l)
	for key in KEYS:
		var n := Label.new()
		n.text = NAMES[key]
		n.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		grid.add_child(n)
		for scope in ["project", "user"]:
			var o := OptionButton.new()
			o.add_item("—")
			o.set_item_disabled(0, true)
			o.set_item_tooltip(0, "未设置：由另一层或内置默认值决定")
			for lv in LEVELS:
				o.add_item(LEVEL_TEXT[lv])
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
	_hard.add_theme_color_override("font_color", Color(0.75, 0.75, 0.75))
	add_child(_hard)


func set_policy(autonomy: Dictionary) -> void:
	policy = autonomy.duplicate(true)
	_setting = true
	for key in KEYS:
		for scope in ["project", "user"]:
			var lv = policy.get(scope, {}).get(key)
			_pickers["%s:%s" % [scope, key]].select(0 if lv == null else LEVELS.find(str(lv)) + 1)
		var eff := str(policy.get("effective", {}).get(key, ""))
		_effective[key].text = LEVEL_TEXT.get(eff, eff)
		_effective[key].add_theme_color_override("font_color",
			{"auto": Color(0.6, 0.85, 0.6), "ask": Color(1.0, 0.8, 0.4), "never": Color(1.0, 0.5, 0.5)}.get(eff, Color.WHITE))
	_setting = false
	var hard: Array = policy.get("hard_rules", [])
	_hard.text = "任何设置都不能放宽：" + "、".join(hard.map(func(h): return HARD_TEXT.get(str(h), str(h)))) \
		+ "；建议模式下每处修改都先给你看。"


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

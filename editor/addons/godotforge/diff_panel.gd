@tool
extends VBoxContainer
const UI := preload("res://addons/godotforge/ui.gd")
## Bottom panel "AI 修改" (M2, ROADMAP G2-4): the full diff of one change-group item.
## Text diffs are colored line by line; scene changes are listed. Once applied, the editor's actual
## change is shown, and flagged when it differs from the proposal. Model text is never BBCode.

var _header: Label
var _body: RichTextLabel


func _init() -> void:
	name = UI.t("AI 修改")
	UI.own_text(self)
	custom_minimum_size = Vector2(0, 280)
	_header = Label.new()
	_header.text = UI.t("在 Dock 的修改组中点击“查看”，这里显示完整的修改。")
	_header.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	add_child(_header)
	_body = RichTextLabel.new()
	_body.bbcode_enabled = true
	_body.selection_enabled = true
	_body.size_flags_vertical = Control.SIZE_EXPAND_FILL
	_body.scroll_following = false
	add_child(_body)


func _ready() -> void:
	var theme := EditorInterface.get_editor_theme()
	if theme != null and theme.has_font("source", "EditorFonts"):
		_body.add_theme_font_override("normal_font", theme.get_font("source", "EditorFonts"))


## item: a change-group item; unified: the text diff when it had to be fetched with blob.get.
func show_item(item: Dictionary, unified = null) -> void:
	var proposed: Dictionary = item.get("proposed", {})
	var actual = item.get("actual")
	_header.text = "%s · %s" % [str(item.get("item_id", "")), str(item.get("summary", ""))]
	if item.get("mismatch", false):
		_header.text += UI.t("（实际修改与提案不一致：下面先列提案，再列实际修改）")
	var out := PackedStringArray()
	out.append(_render(proposed, unified))
	if actual is Dictionary and item.get("mismatch", false):
		out.append(UI.t("\n[b]实际修改[/b]"))
		out.append(_render(actual, null))
	_body.clear()
	_body.append_text(_themed("\n".join(out)))


## The diff colours written below are the dark theme's; here they become the editor theme's (M10 UI tokens). Only
## whole [color=…] tags match: model text has every "[" escaped, so it can never contain one.
static func _themed(s: String) -> String:
	UI.ensure()
	for pair in [["#8a8a8a", UI.DIM], ["#6fb3d2", UI.INFO], ["#7fd17f", UI.OK], ["#e07a7a", UI.ERROR]]:
		s = s.replace("[color=%s]" % pair[0], "[color=%s]" % UI.hex(pair[1]))
	return s


## Plain text with a header (M4: what was last sent to a cloud model).
func show_text(header: String, body: String) -> void:
	_header.text = header
	_body.clear()
	_body.append_text(_esc(body))


func text() -> String:
	return _header.text + "\n" + _body.get_parsed_text()


static func _esc(s: String) -> String:
	return s.replace("[", "[lb]")


func _render(d: Dictionary, unified) -> String:
	match str(d.get("kind", "")):
		"text":
			var diff := str(unified if unified != null else d.get("unified", ""))
			if diff.is_empty():
				return UI.t("%s：+%d -%d 行%s") % [_esc(str(d.get("path", ""))), int(d.get("added", 0)), int(d.get("removed", 0)),
					UI.t("（新文件）") if d.get("new_file", false) else ""]
			var lines := PackedStringArray()
			for line in diff.split("\n"):
				var e := _esc(line)
				if line.begins_with("+++") or line.begins_with("---"):
					lines.append("[color=#8a8a8a]%s[/color]" % e)
				elif line.begins_with("@@"):
					lines.append("[color=#6fb3d2]%s[/color]" % e)
				elif line.begins_with("+"):
					lines.append("[color=#7fd17f]%s[/color]" % e)
				elif line.begins_with("-"):
					lines.append("[color=#e07a7a]%s[/color]" % e)
				else:
					lines.append(e)
			return "\n".join(lines)
		"node_add":
			return UI.t("[color=#7fd17f]+ 节点[/color] %s（%s）  场景 %s") % [_esc(str(d["node_path"])), _esc(str(d["type"])), _esc(str(d["scene_path"]))]
		"node_move":
			return UI.t("移动节点 %s → %s") % [_esc(str(d["from_path"])), _esc(str(d["to_path"]))]
		"property":
			return UI.t("属性 %s.%s：[color=#e07a7a]%s[/color] → [color=#7fd17f]%s[/color]") % [_esc(str(d["node_path"])),
				_esc(str(d["property"])), _esc(_value(d.get("old"))), _esc(_value(d.get("new")))]
		"signal_connect":
			return UI.t("[color=#7fd17f]+ 信号连接[/color] %s.%s → %s.%s()") % [_esc(str(d["source_path"])), _esc(str(d["signal"])),
				_esc(str(d["target_path"])), _esc(str(d["method"]))]
		"script_attach":
			return UI.t("挂载脚本 %s：%s → %s") % [_esc(str(d["node_path"])), _esc(str(d.get("old_script", "")) if str(d.get("old_script", "")) != "" else UI.t("（无）")),
				_esc(str(d["new_script"]))]
		"input_action":
			var before: Array = d.get("events_before", [])
			return UI.t("输入动作 %s：%s → [color=#7fd17f]%s[/color]（project.godot）") % [_esc(str(d["action"])),
				_esc(UI.t("、").join(before)) if not before.is_empty() else UI.t("（新动作）"), _esc(UI.t("、").join(d.get("events_after", [])))]
		"project_setting":
			return UI.t("项目设置 %s：[color=#e07a7a]%s[/color] → [color=#7fd17f]%s[/color]（project.godot）") % [_esc(str(d["name"])),
				_esc(_value(d.get("old"))) if d.get("old") != null else UI.t("（默认值）"), _esc(_value(d.get("new")))]
		"scene_create":
			return UI.t("[color=#7fd17f]+ 新场景[/color] %s（根节点 %s：%s）") % [_esc(str(d["path"])), _esc(str(d["root_name"])), _esc(str(d["root_type"]))]
	return _esc(JSON.stringify(d))


static func _value(v) -> String:
	if v == null:
		return UI.t("（未知 / 无）")
	if v is Dictionary:
		match str(v.get("type", "")):
			"Vector2":
				return "Vector2(%s, %s)" % [str(v["x"]), str(v["y"])]
			"Color":
				return "Color(%s, %s, %s, %s)" % [str(v["r"]), str(v["g"]), str(v["b"]), str(v.get("a", 1))]
			"Object":
				return str(v.get("path", "")) if str(v.get("path", "")) != "" else str(v.get("class", "Object"))
		if v.has("value"):
			return str(v["value"])
		if v.has("repr"):
			return str(v["repr"])
	return JSON.stringify(v)

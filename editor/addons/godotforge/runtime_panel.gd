@tool
extends VBoxContainer
const UI := preload("res://addons/godotforge/ui.gd")
## Runtime panel (M6, G6-2), a bottom panel "运行时": the running game as the AI sees it.
## - the current run: who started it, whether the probe is connected;
## - property curves from runtime.sample / runtime.inject_input (one small chart per series, min / max / last);
## - the latest screenshot (runtime.capture, or the developer's own 截图 button);
## - temporary changes still in effect, each with 撤销 and 保留（写回场景）. Keeping one asks first (old -> new, which
##   scene) and then writes it as a normal editor change - one Undo entry - never from the game, never unasked.
## The panel only renders and emits signals; plugin.gd talks to the bridge and the editor.

signal capture_requested()
signal revert_requested(temp_id: String)
signal keep_requested(temp: Dictionary)

const MAX_CHARTS := 8
const COLORS := [Color(0.4, 0.75, 1.0), Color(1.0, 0.7, 0.35), Color(0.55, 0.9, 0.55), Color(0.95, 0.5, 0.6),
	Color(0.8, 0.65, 1.0), Color(0.9, 0.9, 0.5), Color(0.5, 0.9, 0.9), Color(0.85, 0.85, 0.85)]

var run: Dictionary = {}
var series: Array = []          # the last sampling: SampleSeries dictionaries
var series_title := ""
var temps: Array = []           # {temp_id, node_path, property, old, new, scene, state: active | reverted | kept | ended}
var capture: Texture2D = null
var keep_confirm: ConfirmationDialog
var _pending_keep: Dictionary = {}
var _status: Label
var _capture_btn: Button
var _charts: VBoxContainer
var _shot: TextureRect
var _temps: VBoxContainer


func _init() -> void:
	name = "运行时"
	custom_minimum_size = Vector2(0, 220)
	var top := HBoxContainer.new()
	_status = Label.new()
	_status.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_status.clip_text = true
	top.add_child(_status)
	_capture_btn = Button.new()
	_capture_btn.text = "截图"
	_capture_btn.tooltip_text = "给运行中的游戏截一张图（只显示在这里，不发给模型）"
	_capture_btn.pressed.connect(func(): capture_requested.emit())
	top.add_child(_capture_btn)
	add_child(top)
	var body := HBoxContainer.new()
	body.size_flags_vertical = Control.SIZE_EXPAND_FILL
	var left := ScrollContainer.new()
	left.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	left.size_flags_stretch_ratio = 2.0
	_charts = VBoxContainer.new()
	_charts.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	left.add_child(_charts)
	body.add_child(left)
	var right := VBoxContainer.new()
	right.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_shot = TextureRect.new()
	_shot.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	_shot.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
	_shot.custom_minimum_size = Vector2(160, 90)
	_shot.size_flags_vertical = Control.SIZE_EXPAND_FILL
	right.add_child(_shot)
	_temps = VBoxContainer.new()
	right.add_child(_temps)
	body.add_child(right)
	add_child(body)
	keep_confirm = ConfirmationDialog.new()
	keep_confirm.title = "保留临时修改"
	keep_confirm.ok_button_text = "写回场景"
	keep_confirm.dialog_autowrap = true
	keep_confirm.min_size = Vector2i(420, 0)
	keep_confirm.confirmed.connect(func():
		if not _pending_keep.is_empty():
			keep_requested.emit(_pending_keep)
			_pending_keep = {})
	add_child(keep_confirm)
	_render()


# ---- data in --------------------------------------------------------------------------------------------
func set_run(params: Dictionary) -> void:
	var state := str(params.get("state", ""))
	if state in ["stopped", "crashed"]:
		for t in temps:
			if t["state"] == "active":
				t["state"] = "ended"          # gone with the run; still possible to keep it
		run = {}
	else:
		if str(params.get("run_id", "")) != str(run.get("run_id", "")):
			series = []                       # a new run: what was seen and changed in the last one no longer applies
			series_title = ""
			capture = null
			temps = []
		run = params.duplicate()
	_render()


func show_samples(result: Dictionary, title: String) -> void:
	series = result.get("series", []).duplicate(true)
	series_title = title
	_render()


func show_capture(png: PackedByteArray) -> void:
	var img := Image.new()
	if img.load_png_from_buffer(png) == OK:
		capture = ImageTexture.create_from_image(img)
	_render()


func add_temp(result: Dictionary, scene: String) -> void:
	temps.append({"temp_id": str(result.get("temp_id", "")), "node_path": str(result.get("node_path", ".")),
		"property": str(result.get("property", "")), "old": result.get("old"), "new": result.get("new"),
		"scene": scene, "state": "active"})
	_render()


func temps_reverted(ids: Array) -> void:
	for t in temps:
		if t["temp_id"] in ids and t["state"] == "active":
			t["state"] = "reverted"
	_render()


func temp_kept(temp_id: String, ok: bool, message := "") -> void:
	for t in temps:
		if t["temp_id"] == temp_id:
			if ok:
				t["state"] = "kept"
			t["note"] = message
	_render()


# ---- test helpers (the same paths a click takes) -----------------------------------------------------------
func chart_count() -> int:
	return _charts.get_child_count() - (1 if series_title != "" else 0)


func press_keep(temp_id: String) -> bool:
	var b := _temps.find_child("keep_" + temp_id.replace("-", "_"), true, false) as Button
	if b == null or b.disabled:
		return false
	b.pressed.emit()
	return true


func press_revert(temp_id: String) -> bool:
	var b := _temps.find_child("revert_" + temp_id.replace("-", "_"), true, false) as Button
	if b == null or b.disabled:
		return false
	b.pressed.emit()
	return true


func text() -> String:
	var parts: PackedStringArray = []
	for n in find_children("*", "Label", true, false):
		parts.append((n as Label).text)
	for n in find_children("*", "Button", true, false):
		parts.append((n as Button).text)
	return "\n".join(parts)


# ---- rendering ----------------------------------------------------------------------------------------------
static func _value(v) -> String:
	if typeof(v) != TYPE_DICTIONARY:
		return str(v)
	if v.has("value"):
		return str(v["value"])
	if str(v.get("type", "")) == "Vector2":
		return "(%s, %s)" % [str(v.get("x")), str(v.get("y"))]
	if str(v.get("type", "")) == "Color":
		return "Color(%s, %s, %s)" % [str(v.get("r")), str(v.get("g")), str(v.get("b"))]
	return str(v.get("repr", v))


func _render() -> void:
	if run.is_empty():
		_status.text = "没有正在运行的游戏"
	else:
		_status.text = "运行中：%s · %s启动 · 探针%s" % [str(run.get("scene", "")), "AI " if run.get("started_by") == "ai" else "开发者",
			"已连接" if run.get("probe") == "connected" else "未连接"]
	_capture_btn.disabled = run.is_empty() or run.get("probe") != "connected"
	for c in _charts.get_children():
		_charts.remove_child(c)
		c.queue_free()
	if series_title != "":
		var t := Label.new()
		t.text = series_title
		t.add_theme_color_override("font_color", UI.DIM)
		_charts.add_child(t)
	for i in mini(series.size(), MAX_CHARTS):
		var chart := Chart.new()
		chart.series = series[i]
		chart.color = COLORS[i % COLORS.size()]
		_charts.add_child(chart)
	_shot.texture = capture
	for c in _temps.get_children():
		_temps.remove_child(c)
		c.queue_free()
	for t in temps:
		var row := HBoxContainer.new()
		var l := Label.new()
		l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		l.clip_text = true
		l.text = "%s%s：%s → %s%s" % ["" if t["node_path"] in ["", "."] else t["node_path"] + ".", t["property"], _value(t["old"]), _value(t["new"]),
			{"active": "", "reverted": "（已撤销）", "kept": "（已写回）", "ended": "（运行已结束）"}[t["state"]]]
		if t.has("note") and str(t["note"]) != "":
			l.tooltip_text = str(t["note"])
		row.add_child(l)
		var rv := Button.new()
		rv.name = "revert_" + str(t["temp_id"]).replace("-", "_")
		rv.text = "撤销"
		rv.disabled = t["state"] != "active"
		var tid := str(t["temp_id"])
		rv.pressed.connect(func(): revert_requested.emit(tid))
		row.add_child(rv)
		var kb := Button.new()
		kb.name = "keep_" + str(t["temp_id"]).replace("-", "_")
		kb.text = "保留（写回场景）"
		kb.disabled = t["state"] in ["kept", "reverted"] or str(t["scene"]) == ""
		var temp: Dictionary = t
		kb.pressed.connect(func():
			_pending_keep = temp
			keep_confirm.dialog_text = "把 %s 中 %s 的 %s 从 %s 改为 %s？\n这是一次普通的编辑器修改，可以用 Ctrl+Z 撤销；保存场景后才写入文件。" % [
				temp["scene"], temp["node_path"], temp["property"], _value(temp["old"]), _value(temp["new"])]
			keep_confirm.popup_centered())
		row.add_child(kb)
		_temps.add_child(row)


## One sampled property: a polyline with its min / max / last.
class Chart extends Control:
	var series: Dictionary = {}
	var color := Color.WHITE

	func _init() -> void:
		custom_minimum_size = Vector2(240, 64)
		size_flags_horizontal = Control.SIZE_EXPAND_FILL

	func _draw() -> void:
		var vals: Array = series.get("values", []).filter(func(v): return v != null)
		var label := "%s.%s%s" % [str(series.get("node_path", ".")), str(series.get("property", "")),
			("." + str(series["component"])) if series.has("component") else ""]
		var font := get_theme_default_font()
		var fs := get_theme_default_font_size()
		draw_rect(Rect2(Vector2.ZERO, size), Color(0, 0, 0, 0.15))
		if vals.size() < 2:
			draw_string(font, Vector2(4, fs + 2), label + "：没有数值", HORIZONTAL_ALIGNMENT_LEFT, -1, fs, UI.DIM)
			return
		var lo := float(vals.min())
		var hi := float(vals.max())
		var span := maxf(hi - lo, 0.0001)
		var pts := PackedVector2Array()
		var h := size.y - fs - 6
		for i in vals.size():
			var x := size.x * i / float(vals.size() - 1)
			pts.append(Vector2(x, fs + 4 + h - (float(vals[i]) - lo) / span * h))
		draw_polyline(pts, color, 1.5, true)
		draw_string(font, Vector2(4, fs), "%s  最小 %s  最大 %s  最后 %s" % [label, str(snappedf(lo, 0.01)), str(snappedf(hi, 0.01)),
			str(snappedf(float(vals[-1]), 0.01))], HORIZONTAL_ALIGNMENT_LEFT, -1, fs, color)

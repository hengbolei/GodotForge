@tool
extends RefCounted
## Shared look of the GodotForge Dock (M8 UI pass, modelled on Claude Code's terminal UI): one accent colour for
## "this needs you", a highlighted primary button, button rows that wrap instead of pushing the Dock wider than its
## panel, and key hints (1 / 2 / 3, Enter) for the card that waits for the developer. Plain Controls only - no
## scripted nodes - so the editor's own theme still applies everywhere else.

const ACCENT := Color("#d97757")          # Claude Code's orange: "this is waiting for you"
const ACCENT_HOVER := Color("#e58a6c")
const ACCENT_PRESSED := Color("#b8603f")
const DIM := Color(0.62, 0.64, 0.68)
const OK := Color(0.55, 0.82, 0.55)
const WARN := Color(1.0, 0.66, 0.3)
const CARD_BG := Color(0.13, 0.14, 0.17)
const KEY_META := "gf_key"                # Button meta: the number key that presses it in a waiting card
const PRIMARY_META := "gf_primary"        # Button meta: what Enter presses in a waiting card


## A card's frame. pending: the accent border on the left that says "this waits for you".
static func card_style(panel: PanelContainer, pending: bool) -> void:
	var sb := StyleBoxFlat.new()
	sb.bg_color = CARD_BG
	sb.border_color = ACCENT if pending else Color(0.32, 0.34, 0.38)
	sb.border_width_left = 3
	sb.corner_radius_top_left = 4
	sb.corner_radius_bottom_left = 4
	sb.corner_radius_top_right = 4
	sb.corner_radius_bottom_right = 4
	sb.content_margin_left = 10
	sb.content_margin_right = 8
	sb.content_margin_top = 6
	sb.content_margin_bottom = 6
	panel.add_theme_stylebox_override("panel", sb)
	panel.set_meta("gf_pending", pending)


static func is_pending(panel: Control) -> bool:
	return panel.visible and bool(panel.get_meta("gf_pending", false))


## "需要你：…" - the first line of a waiting card.
static func needs_you(text: String) -> Label:
	var l := Label.new()
	l.text = "▶ 需要你：" + text
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.add_theme_color_override("font_color", ACCENT)
	return l


static func label(text: String, color = null) -> Label:
	var l := Label.new()
	l.text = text
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size = Vector2(80, 0)   # wraps instead of widening the Dock
	if color != null:
		l.add_theme_color_override("font_color", color)
	return l


## Buttons that wrap to the next line when the Dock is narrow, so none is ever pushed out of reach.
static func button_row() -> HFlowContainer:
	var row := HFlowContainer.new()
	row.add_theme_constant_override("h_separation", 6)
	row.add_theme_constant_override("v_separation", 4)
	return row


## The button that moves things forward (应用 / 确认计划 / 回答 / 允许…): accent-coloured, pressed by Enter.
static func primary(b: Button) -> Button:
	for state in ["normal", "hover", "pressed", "focus", "disabled"]:
		var sb := StyleBoxFlat.new()
		sb.bg_color = {"normal": ACCENT, "hover": ACCENT_HOVER, "pressed": ACCENT_PRESSED, "focus": ACCENT,
			"disabled": Color(0.3, 0.3, 0.32)}[state]
		sb.corner_radius_top_left = 4
		sb.corner_radius_top_right = 4
		sb.corner_radius_bottom_left = 4
		sb.corner_radius_bottom_right = 4
		sb.content_margin_left = 12
		sb.content_margin_right = 12
		sb.content_margin_top = 4
		sb.content_margin_bottom = 4
		if state == "focus":
			sb.draw_center = false
			sb.border_color = Color.WHITE
			sb.set_border_width_all(1)
		b.add_theme_stylebox_override(state, sb)
	b.add_theme_color_override("font_color", Color.WHITE)
	b.add_theme_color_override("font_hover_color", Color.WHITE)
	b.add_theme_color_override("font_pressed_color", Color.WHITE)
	b.add_theme_color_override("font_focus_color", Color.WHITE)
	b.set_meta(PRIMARY_META, true)
	return b


## Number the decision buttons of a waiting card (1, 2, 3 …) and say so under them. The button texts stay as
## they are; the keys are a shortcut, the buttons remain the way to decide.
static func key_hint(buttons: Array, enter := "") -> Label:
	var parts: PackedStringArray = []
	var n := 0
	for b in buttons:
		if b == null:
			continue
		n += 1
		(b as Button).set_meta(KEY_META, n)
		(b as Button).tooltip_text = ((b as Button).tooltip_text + "\n" if (b as Button).tooltip_text != "" else "") + "快捷键：%d" % n
		parts.append("%d %s" % [n, (b as Button).text])
	var l := Label.new()
	l.text = "按键：" + " · ".join(parts) + ((" · Enter = " + enter) if enter != "" else "")
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size = Vector2(80, 0)
	l.add_theme_color_override("font_color", DIM)
	l.add_theme_font_size_override("font_size", 12)
	return l


## The waiting card's button for a number key (0 = Enter: the primary one), or null.
static func button_for_key(panel: Control, key: int) -> Button:
	for b in panel.find_children("*", "Button", true, false):
		var btn := b as Button
		if btn.disabled or not _shown_within(btn, panel):
			continue
		if key == 0 and btn.has_meta(PRIMARY_META):
			return btn
		if key > 0 and int(btn.get_meta(KEY_META, -1)) == key:
			return btn
	return null


## Visible inside the card (whatever the Dock's own tab is): what a key in the Dock may press.
static func _shown_within(c: Control, panel: Control) -> bool:
	var n: Node = c
	while n != null:
		if n is CanvasItem and not (n as CanvasItem).visible:
			return false
		if n == panel:
			return true
		n = n.get_parent()
	return false


## A card's choices as Claude Code shows them: one under the other, numbered, the first (what moves things forward)
## marked ❯ in the accent colour (primary: its index, default the first). Each number is its key; Enter presses the ❯ one. The buttons keep their own text.
static func options(buttons: Array, primary := 0) -> VBoxContainer:
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", 0)
	var n := 0
	for b in buttons:
		if b == null:
			continue
		n += 1
		var btn := b as Button
		var row := HBoxContainer.new()
		var num := Label.new()
		var main := n == primary + 1
		num.text = ("❯ %d." if main else "  %d.") % n
		num.custom_minimum_size = Vector2(30, 0)
		num.add_theme_color_override("font_color", ACCENT if main else DIM)
		row.add_child(num)
		btn.flat = true
		btn.alignment = HORIZONTAL_ALIGNMENT_LEFT
		btn.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		btn.clip_text = true
		btn.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		btn.custom_minimum_size = Vector2(60, 0)
		_thin(btn)
		btn.set_meta(KEY_META, n)
		if main:
			btn.set_meta(PRIMARY_META, true)
			btn.add_theme_color_override("font_color", ACCENT)
			btn.add_theme_color_override("font_hover_color", ACCENT_HOVER)
		row.add_child(btn)
		box.add_child(row)
	return box


## A "详情 ▸" toggle and the details it shows; folded by default so a card stays small.
static func details(content: Control, label := "详情") -> VBoxContainer:
	var box := VBoxContainer.new()
	var t := Button.new()
	t.flat = true
	t.toggle_mode = true
	t.alignment = HORIZONTAL_ALIGNMENT_LEFT
	t.text = label + " ▸"
	t.add_theme_color_override("font_color", DIM)
	content.visible = false
	t.toggled.connect(func(on: bool):
		content.visible = on
		t.text = label + (" ▾" if on else " ▸"))
	box.add_child(t)
	box.add_child(content)
	return box


## A flat option row: little padding, a faint highlight under the pointer - a list, not a stack of buttons.
static func _thin(btn: Button) -> void:
	for state in ["normal", "pressed", "focus", "disabled", "hover"]:
		var sb := StyleBoxFlat.new()
		sb.draw_center = state in ["hover", "pressed"]
		sb.bg_color = Color(1, 1, 1, 0.06 if state == "hover" else 0.1)
		sb.set_corner_radius_all(3)
		sb.content_margin_left = 4
		sb.content_margin_right = 4
		sb.content_margin_top = 1
		sb.content_margin_bottom = 1
		if state == "focus":
			sb.draw_center = false
			sb.border_color = Color(1, 1, 1, 0.25)
			sb.set_border_width_all(1)
		btn.add_theme_stylebox_override(state, sb)

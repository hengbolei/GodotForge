@tool
extends RefCounted
## Shared look of the GodotForge Dock: one accent colour for "this needs you", a highlighted primary button,
## button rows that wrap instead of pushing the Dock wider than its panel, and key hints (1 / 2 / 3, Enter) for the
## card that waits for the developer. Plain Controls only - no scripted nodes - so the editor's own theme still
## applies everywhere else.
##
## M10 UI phase one (the design proposal's tokens): colours and sizes come from the editor's theme and scale, so the
## Dock reads well in a light theme, a custom one and on a high-DPI screen. Everything in the plugin takes them from
## here (refresh_theme() fills them; the values below are the fallbacks, the dark editor theme of M8). Only
## "needs you" is GodotForge's own colour.

static var ACCENT := Color("#d97757")          # "this is waiting for you" (a darker shade in a light theme)
static var ACCENT_HOVER := Color("#e58a6c")
static var ACCENT_PRESSED := Color("#b8603f")
static var ACCENT_TEXT := Color("#e9a58c")     # the accent as text ("需要你", the ❯ choice): 4.5:1 on a card
static var ACCENT_FILL := Color("#b0502f")     # the primary button's fill: white text on it reads 4.5:1
static var INK := Color(0.87, 0.89, 0.91)      # body text
static var DIM := Color(0.62, 0.64, 0.68)      # secondary text: tool lines, times, explanations
static var OK := Color(0.55, 0.82, 0.55)
static var WARN := Color(1.0, 0.66, 0.3)
static var ERROR := Color(1.0, 0.47, 0.42)
static var INFO := Color(0.55, 0.8, 1.0)
static var SURFACE := Color(0.13, 0.15, 0.19)  # the Dock's own background (editor base colour)
static var CARD_BG := Color(0.13, 0.14, 0.17)  # cards, the developer's messages
static var EDGE := Color(0.32, 0.34, 0.38)     # card and field borders
static var FIELD_BG := Color(0.11, 0.12, 0.14) # the composer
static var USER_BG := Color(0.19, 0.2, 0.24)   # the developer's messages: a faint block (M10 phase two)
static var MAIN_ROW := Color(0.2, 0.17, 0.17)  # the option Enter presses: a faintly tinted row
static var LEVEL := {"manual": Color(0.55, 0.57, 0.63), "plan": Color(0.49, 0.65, 0.91), "auto": Color(0.85, 0.65, 0.34)}
static var LIGHT := false                     # the editor theme is a light one
static var SCALE := 1.0                       # the editor's display scale (EDSCALE)
static var FONT := 16                         # body text, the editor's own size (already scaled)
static var _ready := false

# ---- language (M10: an English interface) ---------------------------------------------------------------------
## The interface language: "zh" or "en". The Chinese text in the code is the key; t() returns its English entry
## (i18n_en.gd) when the language is English. Resolved once: GODOTFORGE_LANGUAGE (zh / en; the test scripts set zh),
## else the editor setting godotforge/interface/language (auto / zh / en), else the editor's own language
## (zh* -> Chinese, anything else -> English). A change takes effect when the plugin is loaded again.
const LANGUAGE_SETTING := "godotforge/interface/language"
const _I18N := preload("res://addons/godotforge/i18n_en.gd")
static var LANG := ""


static func language() -> String:
	if LANG == "":
		LANG = resolve_language()
	return LANG


static func resolve_language() -> String:
	var env := OS.get_environment("GODOTFORGE_LANGUAGE").strip_edges().to_lower()
	if env in ["zh", "en"]:
		return env
	var pick := "auto"
	if Engine.is_editor_hint():
		var es := EditorInterface.get_editor_settings()
		if es.has_setting(LANGUAGE_SETTING):
			pick = str(es.get_setting(LANGUAGE_SETTING))
	if pick in ["zh", "en"]:
		return pick
	# the language the editor itself is shown in (its setting may be "auto", which follows the system)
	return "zh" if TranslationServer.get_tool_locale().begins_with("zh") else "en"


## Tests switch the language for the controls they build next.
static func set_language(lang: String) -> void:
	LANG = lang


## The text in the interface language. `text` is the Chinese source (a format template is translated before it is
## filled: t("第 %d 步") % n).
static func t(text: String) -> String:
	if language() != "en":
		return text
	return _I18N.EN.get(text, text)


## The editor translates control text through its own catalog ("Stop" is drawn as 停止 in a Chinese editor). In
## English our text is already final, so a root control of ours turns that off for itself and everything under it.
static func own_text(root: Node) -> void:
	if language() == "en":
		root.auto_translate_mode = Node.AUTO_TRANSLATE_MODE_DISABLED


const KEY_META := "gf_key"                # Button meta: the number key that presses it in a waiting card
const PRIMARY_META := "gf_primary"        # Button meta: what Enter presses in a waiting card


## The tokens from an editor theme (the editor's own when none is given; a test passes a light one). Idempotent.
static func refresh_theme(theme: Theme = null, scale := -1.0) -> void:
	if theme == null and Engine.is_editor_hint():
		theme = EditorInterface.get_editor_theme()
	if scale < 0.0:
		scale = EditorInterface.get_editor_scale() if Engine.is_editor_hint() else 1.0
	SCALE = maxf(scale, 0.5)
	if theme == null:
		_ready = true
		return
	var base := _color(theme, "base_color", "Editor", SURFACE)
	LIGHT = base.get_luminance() > 0.5
	SURFACE = base
	INK = _color(theme, "font_color", "Label", Color(0.12, 0.13, 0.16) if LIGHT else Color(0.87, 0.89, 0.91))
	CARD_BG = base.lerp(Color.WHITE, 0.55) if LIGHT else base.lerp(Color.WHITE, 0.035)
	FIELD_BG = base.lerp(Color.WHITE, 0.75) if LIGHT else base.darkened(0.22)
	EDGE = base.lerp(INK, 0.22)
	USER_BG = base.lerp(INK, 0.07)
	ACCENT = Color("#b0502f") if LIGHT else Color("#d97757")
	MAIN_ROW = CARD_BG.lerp(ACCENT, 0.07).lerp(ACCENT, 0.1)
	# text colours are worked out, not guessed: each must read (4.5:1) on every ground it is used on
	var grounds := [CARD_BG, CARD_BG.lerp(ACCENT, 0.07), SURFACE, FIELD_BG, USER_BG, MAIN_ROW]
	DIM = _readable(INK, base, grounds, 0.4)
	ACCENT_TEXT = _readable(ACCENT, INK, grounds, 0.0)
	ACCENT_FILL = ACCENT
	while contrast(Color.WHITE, ACCENT_FILL) < 4.5 and ACCENT_FILL.get_luminance() > 0.05:
		ACCENT_FILL = ACCENT_FILL.darkened(0.04)   # the primary button: white text on it reads
	ACCENT_HOVER = ACCENT_FILL.lightened(0.08)
	ACCENT_PRESSED = ACCENT_FILL.darkened(0.12)
	OK = _readable(_color(theme, "success_color", "Editor", Color("#2f8a4a") if LIGHT else Color(0.55, 0.82, 0.55)), INK, grounds, 0.0)
	WARN = _readable(_color(theme, "warning_color", "Editor", Color("#a86414") if LIGHT else Color(1.0, 0.66, 0.3)), INK, grounds, 0.0)
	ERROR = _readable(_color(theme, "error_color", "Editor", Color("#c9372c") if LIGHT else Color(1.0, 0.47, 0.42)), INK, grounds, 0.0)
	INFO = _readable(Color("#2f5ea8") if LIGHT else Color(0.55, 0.8, 1.0), INK, grounds, 0.0)
	LEVEL = {"manual": DIM, "plan": _readable(Color("#2f5ea8") if LIGHT else Color(0.49, 0.65, 0.91), INK, grounds, 0.0),
		"auto": _readable(Color("#9a5b10") if LIGHT else Color(0.85, 0.65, 0.34), INK, grounds, 0.0)}
	FONT = theme.default_font_size if theme.default_font_size > 0 else int(round(14 * SCALE))
	_ready = true


## A text colour that reads (contrast >= 4.5) on every one of `grounds`.
## start > 0, a secondary colour: fg.lerp(toward, start), stepped back toward fg until it reads.
## start 0, a colour used as text (accent, status): fg, stepped toward `toward` (the body colour) until it reads.
static func _readable(fg: Color, toward: Color, grounds: Array, start: float) -> Color:
	if start > 0.0:
		var t := start
		while t > 0.0 and min_contrast(fg.lerp(toward, t), grounds) < 4.5:
			t -= 0.02
		return fg.lerp(toward, maxf(t, 0.0))
	var u := 0.0
	while u < 1.0 and min_contrast(fg.lerp(toward, u), grounds) < 4.5:
		u += 0.05
	return fg.lerp(toward, minf(u, 1.0))


static func min_contrast(fg: Color, grounds: Array) -> float:
	var m := 99.0
	for g in grounds:
		m = minf(m, contrast(fg, g))
	return m


static func _color(theme: Theme, name: String, type: String, fallback: Color) -> Color:
	return theme.get_color(name, type) if theme.has_color(name, type) else fallback


static func ensure() -> void:
	if not _ready:
		refresh_theme()


## Font sizes: body, secondary (0.9), caption (0.82) - never below 11 px at the editor's scale.
static func size_small() -> int:
	return maxi(int(round(FONT * 0.9)), int(round(11 * SCALE)))


static func size_caption() -> int:
	return maxi(int(round(FONT * 0.82)), int(round(11 * SCALE)))


## Spacing steps 4 / 8 / 12 / 16 at the editor's scale.
static func sp(n: int) -> int:
	return int(round(n * SCALE))


static func hex(c: Color) -> String:
	return "#" + c.to_html(false)


## WCAG contrast ratio of two colours (the UI tests require 4.5:1 for text).
static func contrast(a: Color, b: Color) -> float:
	var la := _lum(a)
	var lb := _lum(b)
	return (maxf(la, lb) + 0.05) / (minf(la, lb) + 0.05)


static func _lum(c: Color) -> float:
	var f := func(v: float) -> float: return v / 12.92 if v <= 0.03928 else pow((v + 0.055) / 1.055, 2.4)
	return 0.2126 * f.call(c.r) + 0.7152 * f.call(c.g) + 0.0722 * f.call(c.b)


## A card's frame. pending: the card is waiting for the developer (key handling reads this). Whether it is drawn as
## waiting is highlight(): the Dock lights up only the one card that is pending_card(), so two cards never both look
## like "this needs you" (M10).
static func card_style(panel: PanelContainer, pending: bool) -> void:
	ensure()
	panel.set_meta("gf_pending", pending)
	# a card the Dock manages is lit by the Dock (only pending_card()); going dark is always safe at once
	if not pending or not bool(panel.get_meta("gf_managed", false)):
		highlight(panel, pending)


## Draw a card as the one that waits (accent border, faintly tinted) or as an ordinary card.
static func highlight(panel: PanelContainer, on: bool) -> void:
	ensure()
	if panel.has_meta("gf_lit") and bool(panel.get_meta("gf_lit")) == on and panel.has_theme_stylebox_override("panel"):
		return
	var sb := StyleBoxFlat.new()
	sb.bg_color = CARD_BG.lerp(ACCENT, 0.07) if on else CARD_BG
	sb.border_color = ACCENT if on else EDGE
	sb.set_border_width_all(1)
	sb.border_width_left = 3 if on else 1
	sb.set_corner_radius_all(sp(6))
	sb.content_margin_left = sp(10)
	sb.content_margin_right = sp(8)
	sb.content_margin_top = sp(6)
	sb.content_margin_bottom = sp(6)
	panel.add_theme_stylebox_override("panel", sb)
	panel.set_meta("gf_lit", on)


static func is_pending(panel: Control) -> bool:
	return panel.visible and bool(panel.get_meta("gf_pending", false))


## The head of a card (M10 phase three, one structure for every card): a small status tag over the card's title in
## the body colour. kind: wait (needs the developer, accent), run (under way, info), ok (done), fail (did not work),
## warn (partly), off (rejected / undone / skipped - over, nothing to look at). Meta gf_head = title, gf_tag = kind.
const TAG_KINDS := ["wait", "run", "ok", "fail", "warn", "off"]


static func tag_color(kind: String) -> Color:
	ensure()
	match kind:
		"wait": return ACCENT_TEXT
		"run": return INFO
		"ok": return OK
		"fail": return ERROR
		"warn": return WARN
	return DIM


static func tag(text: String, kind: String) -> Label:
	var t := Label.new()
	t.text = text
	t.set_meta("gf_tag", kind)
	t.add_theme_color_override("font_color", tag_color(kind))
	t.add_theme_font_size_override("font_size", size_caption())
	return t


static func status_head(tag_text: String, kind: String, title_text: String) -> VBoxContainer:
	ensure()
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", 0)
	box.set_meta("gf_head", title_text)
	box.set_meta("gf_tag", kind)
	box.add_child(tag(tag_text, kind))
	if title_text != "":
		var title := Label.new()
		title.text = title_text
		title.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		title.custom_minimum_size = Vector2(80, 0)
		title.add_theme_color_override("font_color", INK)
		box.add_child(title)
	return box


## The head of a waiting card: "需要你决定" over what is to be decided.
static func needs_you(text: String) -> VBoxContainer:
	return status_head(t("需要你决定"), "wait", text)


## A row on the settings page (M10 phase three): flat, the same padding for every row, a faint block under the
## pointer and while a toggle row is on - a list of settings, not a stack of raised buttons.
static func setting_row(b: BaseButton) -> void:
	ensure()
	if b is Button:
		(b as Button).flat = false   # a flat button draws no stylebox at all
	for state in ["normal", "hover", "pressed", "focus", "disabled", "hover_pressed"]:
		var sb := StyleBoxFlat.new()
		sb.draw_center = state in ["hover", "pressed", "hover_pressed"]
		sb.bg_color = MAIN_ROW if state in ["pressed", "hover_pressed"] else USER_BG
		sb.set_corner_radius_all(sp(4))
		sb.content_margin_left = sp(6)
		sb.content_margin_right = sp(6)
		sb.content_margin_top = sp(3)
		sb.content_margin_bottom = sp(3)
		if state == "focus":
			sb.draw_center = false
			sb.border_color = Color(INK, 0.25)
			sb.set_border_width_all(1)
		b.add_theme_stylebox_override(state, sb)
	for c in ["font_color", "font_hover_color", "font_pressed_color", "font_focus_color", "font_hover_pressed_color"]:
		b.add_theme_color_override(c, INK)
	b.set_meta("gf_setting_row", true)


## Series colours for charts (runtime panel): distinct hues, each made readable (4.5:1) on the chart's ground.
static func chart_colors() -> Array:
	ensure()
	var hues := [Color(0.4, 0.75, 1.0), Color(1.0, 0.7, 0.35), Color(0.55, 0.9, 0.55), Color(0.95, 0.5, 0.6),
		Color(0.8, 0.65, 1.0), Color(0.9, 0.9, 0.5), Color(0.5, 0.9, 0.9), Color(0.85, 0.85, 0.85)]
	if LIGHT:
		hues = [Color("#1f5fa8"), Color("#a0570f"), Color("#2c7a3c"), Color("#b0344f"), Color("#6a46b0"),
			Color("#7a6a00"), Color("#16707a"), Color("#4a4d55")]
	var out := []
	for h in hues:
		out.append(_readable(h, INK, [FIELD_BG, SURFACE, CARD_BG], 0.0))
	return out


## The mark beside lines an AI change group wrote (touchpoints, G7-2): the info hue of the current theme.
static func ai_line() -> Color:
	ensure()
	return Color(INFO, 0.9)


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
	ensure()
	for state in ["normal", "hover", "pressed", "focus", "disabled"]:
		var sb := StyleBoxFlat.new()
		sb.bg_color = {"normal": ACCENT_FILL, "hover": ACCENT_HOVER, "pressed": ACCENT_PRESSED, "focus": ACCENT_FILL,
			"disabled": EDGE}[state]
		sb.set_corner_radius_all(sp(4))
		sb.content_margin_left = sp(12)
		sb.content_margin_right = sp(12)
		sb.content_margin_top = sp(4)
		sb.content_margin_bottom = sp(4)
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
		(b as Button).tooltip_text = ((b as Button).tooltip_text + "\n" if (b as Button).tooltip_text != "" else "") + t("快捷键：%d") % n
		parts.append("%d %s" % [n, (b as Button).text])
	var l := Label.new()
	l.text = t("按键：") + " · ".join(parts) + ((" · Enter = " + enter) if enter != "" else "")
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size = Vector2(80, 0)
	l.add_theme_color_override("font_color", DIM)
	l.add_theme_font_size_override("font_size", size_caption())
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


## A card's choices (M10 phase two): compact rows, each with a small key cap (its number key). The row Enter presses
## (primary: its index, default the first) is faintly tinted and says "Enter" on the right. The buttons keep their text.
static func options(buttons: Array, primary := 0) -> VBoxContainer:
	ensure()
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", sp(2))
	var n := 0
	for b in buttons:
		if b == null:
			continue
		n += 1
		var btn := b as Button
		var main := n == primary + 1
		var frame := PanelContainer.new()
		var fsb := StyleBoxFlat.new()
		fsb.bg_color = MAIN_ROW
		fsb.draw_center = main
		fsb.set_corner_radius_all(sp(4))
		fsb.content_margin_left = sp(4)
		fsb.content_margin_right = sp(6)
		frame.add_theme_stylebox_override("panel", fsb)
		var row := HBoxContainer.new()
		row.add_theme_constant_override("separation", sp(6))
		var cap := Label.new()
		cap.text = str(n)
		cap.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
		cap.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
		cap.size_flags_vertical = Control.SIZE_SHRINK_CENTER
		cap.custom_minimum_size = Vector2(sp(18), 0)
		cap.add_theme_font_size_override("font_size", size_caption())
		cap.add_theme_color_override("font_color", ACCENT_TEXT if main else DIM)
		var csb := StyleBoxFlat.new()
		csb.draw_center = false
		csb.border_color = Color(ACCENT_TEXT if main else EDGE, 0.8)
		csb.set_border_width_all(1)
		csb.set_corner_radius_all(sp(3))
		csb.content_margin_left = sp(3)
		csb.content_margin_right = sp(3)
		cap.add_theme_stylebox_override("normal", csb)
		cap.set_meta("gf_key_cap", n)
		row.add_child(cap)
		btn.flat = true
		btn.alignment = HORIZONTAL_ALIGNMENT_LEFT
		btn.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		btn.clip_text = true
		btn.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		btn.custom_minimum_size = Vector2(60, sp(26))
		_thin(btn)
		btn.set_meta(KEY_META, n)
		if main:
			btn.set_meta(PRIMARY_META, true)
			btn.add_theme_color_override("font_color", INK)
			btn.add_theme_color_override("font_hover_color", INK)
		row.add_child(btn)
		if main:
			var enter := Label.new()
			enter.text = "Enter"
			enter.size_flags_vertical = Control.SIZE_SHRINK_CENTER
			enter.add_theme_font_size_override("font_size", size_caption())
			enter.add_theme_color_override("font_color", DIM)
			row.add_child(enter)
		frame.add_child(row)
		box.add_child(frame)
	return box


## A "详情 ▸" toggle and the details it shows; folded by default so a card stays small.
static func details(content: Control, label := "") -> VBoxContainer:
	if label == "":
		label = t("详情")
	var box := VBoxContainer.new()
	var tb := Button.new()
	tb.flat = true
	tb.toggle_mode = true
	tb.alignment = HORIZONTAL_ALIGNMENT_LEFT
	tb.text = label + " ▸"
	tb.add_theme_color_override("font_color", DIM)
	content.visible = false
	tb.toggled.connect(func(on: bool):
		content.visible = on
		tb.text = label + (" ▾" if on else " ▸"))
	box.add_child(tb)
	box.add_child(content)
	return box


## A flat option row: little padding, a faint highlight under the pointer - a list, not a stack of buttons.
static func _thin(btn: Button) -> void:
	for state in ["normal", "pressed", "focus", "disabled", "hover"]:
		var sb := StyleBoxFlat.new()
		sb.draw_center = state in ["hover", "pressed"]
		sb.bg_color = Color(INK, 0.06 if state == "hover" else 0.1)
		sb.set_corner_radius_all(sp(3))
		sb.content_margin_left = sp(4)
		sb.content_margin_right = sp(4)
		sb.content_margin_top = sp(1)
		sb.content_margin_bottom = sp(1)
		if state == "focus":
			sb.draw_center = false
			sb.border_color = Color(INK, 0.25)
			sb.set_border_width_all(1)
		btn.add_theme_stylebox_override(state, sb)

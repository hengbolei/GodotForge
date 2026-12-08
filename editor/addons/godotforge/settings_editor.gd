@tool
extends EditorInspectorPlugin
## GodotForge's settings in Godot's Editor Settings (M8, docs/design/FRONTEND.md 3.2 and 6).
##
## The section "Godotforge > 设置" holds one placeholder setting (SETTING, never a real value). When the Editor Settings
## inspector shows it, this plugin puts the Dock's own settings page in its place - lent, not copied: one page, so
## every widget keeps its state and its connections - and gives it back when the placeholder goes (another section,
## an inspector rebuild, the dialog closed). Verified in tools/prototypes/editor_settings (F-01, F-05).
##
## open(): Godot has no API to open Editor Settings at a section (F-02), so this goes through the editor's own
## "Editor Settings..." menu item, switches "Advanced Settings" on while the dialog is open (plugin settings only show
## there, F-03; it is switched back when the dialog closes) and selects the section. Each step that relies on the
## editor's inner structure is checked; open() reports what did not work, and plugin.gd falls back to the Dock's page.
const UI := preload("res://addons/godotforge/ui.gd")

# The placeholder's name is what the dialog shows, so it follows the interface language (UI.language()).
const SETTING_ZH := "godotforge/设置/面板"   # i18n: keep (a setting name)
const SETTING_EN := "godotforge/settings/panel"
const SECTION := "Godotforge"


static func setting() -> String:
	return SETTING_EN if UI.language() == "en" else SETTING_ZH


static func leaf() -> String:
	return setting().get_slice("/", 2)


static func subsection() -> String:
	return setting().get_slice("/", 1)

var dock   # dock.gd


func _init(d) -> void:
	dock = d


func _can_handle(object: Object) -> bool:
	return object.get_class() == "SectionedInspectorFilter"   # the Editor Settings inspector only


func _parse_property(_object: Object, _type: Variant.Type, name: String, _hint: PropertyHint, _hint_text: String,
		_usage: int, _wide: bool) -> bool:
	if name != leaf() and name != setting():
		return false
	var holder := VBoxContainer.new()
	holder.name = "GodotForgeSettings"
	holder.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	dock.lend_settings_page(holder)
	var give_back := func():
		if is_instance_valid(dock) and dock.settings_page() != null and dock.settings_page().get_parent() == holder:
			dock.take_back_settings_page()
	holder.tree_exiting.connect(give_back)
	holder.tree_entered.connect(func():   # the dialog closed but kept its controls: the page still comes home
		var w := holder.get_window()
		if w != null:
			w.visibility_changed.connect(func():
				if not w.visible:
					give_back.call(), CONNECT_ONE_SHOT), CONNECT_ONE_SHOT)
	add_custom_control(holder)
	return true


static func register() -> void:
	var es := EditorInterface.get_editor_settings()
	for other in [SETTING_ZH, SETTING_EN]:   # a language change leaves the other name behind
		if other != setting() and es.has_setting(other):
			es.erase(other)
	if not es.has_setting(setting()):
		es.set_setting(setting(), "")
	es.set_initial_value(setting(), "", false)
	es.add_property_info({"name": setting(), "type": TYPE_STRING})


static func unregister() -> void:
	var es := EditorInterface.get_editor_settings()
	for name in [SETTING_ZH, SETTING_EN]:
		if es.has_setting(name):
			es.erase(name)


## Open Editor Settings at the GodotForge section. Returns "" when done, else what did not work (for the fallback).
static func open(tree: SceneTree) -> String:
	var root := tree.root
	var item := _menu_item(root)
	if item.is_empty():
		return UI.t("找不到“编辑器设置”菜单项")
	var menu := item["menu"] as PopupMenu
	menu.id_pressed.emit(int(item["id"]))
	var dlg: Window = null
	for i in 30:
		await tree.process_frame
		dlg = _dialog(root)
		if dlg != null and dlg.visible:
			break
	if dlg == null or not dlg.visible:
		return UI.t("编辑器设置没有打开")
	var adv := _advanced(dlg)
	if adv != null and not adv.button_pressed:
		adv.button_pressed = true   # plugin settings only show with it on; switched back when the dialog closes
		var restore := func():
			if not dlg.visible and is_instance_valid(adv):
				adv.button_pressed = false
		dlg.visibility_changed.connect(restore, CONNECT_ONE_SHOT)
		for i in 5:
			await tree.process_frame
	var target := _subsection(dlg)
	if target == null:
		return UI.t("编辑器设置中找不到 %s › %s") % [SECTION, subsection()]
	target.select(0)
	target.get_tree().scroll_to_item(target, true)
	return ""


static func _menu_item(root: Node) -> Dictionary:
	for pm in root.find_children("*", "PopupMenu", true, false):
		var m := pm as PopupMenu
		for i in m.item_count:
			var sc := m.get_item_shortcut(i)
			var sc_name := sc.resource_name if sc != null else ""
			if m.get_item_text(i).begins_with("Editor Settings") or sc_name.begins_with("Editor Settings"):
				return {"menu": m, "id": m.get_item_id(i)}
	return {}


static func _dialog(root: Node) -> Window:
	for w in root.find_children("*", "Window", true, false):
		if w.get_class() == "EditorSettingsDialog":
			return w
	return null


static func _advanced(dlg: Node) -> CheckButton:
	for cb in dlg.find_children("*", "CheckButton", true, false):
		var t := (cb as CheckButton).text
		if t.begins_with("Advanced") or t.contains("高级"):   # i18n: keep (the editor's own Chinese label)
			return cb
	return null


static func _subsection(dlg: Node) -> TreeItem:
	for t in dlg.find_children("*", "Tree", true, false):
		var r := (t as Tree).get_root()
		if r == null:
			continue
		var it := r.get_first_child()
		while it != null:
			if it.get_text(0).to_lower() == SECTION.to_lower():
				var ch := it.get_first_child()
				while ch != null:
					if ch.get_text(0).to_lower() == subsection().to_lower():
						return ch
					ch = ch.get_next()
			it = it.get_next()
	return null

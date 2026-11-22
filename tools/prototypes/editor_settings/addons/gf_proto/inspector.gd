@tool
extends EditorInspectorPlugin
## F-01: does the Editor Settings dialog's inspector run inspector plugins, and can one show its own controls
## (a status, a password field, buttons) for GodotForge's properties instead of a stored value?

var seen_objects: Dictionary = {}     # class name -> times _can_handle was asked
var parsed: Array = []                # properties handed to _parse_property that start with our prefix
var categories: Array = []
var built := 0                        # custom controls created
var all_names: Array = []             # every property name handed to _parse_property (first 40)
var parse_calls := 0
var lend: Control = null      # F-05: a persistent panel lent to the inspector, given back when its placeholder goes
var home: Node = null
var lends := 0
var rescues := 0


func _can_handle(object: Object) -> bool:
	var c := object.get_class()
	seen_objects[c] = int(seen_objects.get(c, 0)) + 1
	return true


func _parse_category(object: Object, category: String) -> void:
	categories.append([object.get_class(), category])


func _parse_property(object: Object, type: Variant.Type, name: String, hint_type: PropertyHint, hint_string: String,
		usage_flags: int, wide: bool) -> bool:
	parse_calls += 1
	if all_names.size() < 40:
		all_names.append(name)
	if not (name.begins_with("godotforge/") or name.contains("api_key") or name.contains("this_project")):
		return false
	parsed.append({"object": object.get_class(), "name": name, "usage": usage_flags})
	if name.ends_with("api_key"):
		var row := HBoxContainer.new()
		row.name = "GFProtoKeyRow"
		var status := Label.new()
		status.text = "DeepSeek：未保存"
		row.add_child(status)
		var field := LineEdit.new()
		field.secret = true
		field.placeholder_text = "API Key（不会写入编辑器设置）"
		field.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		row.add_child(field)
		var save := Button.new()
		save.text = "保存"
		row.add_child(save)
		add_custom_control(row)
		built += 1
		return true   # hide the stock editor: the value is never stored
	if name.ends_with("this_project") and lend != null:
		var holder := VBoxContainer.new()
		holder.name = "GFProtoHolder"
		if lend.get_parent() != null:
			lend.get_parent().remove_child(lend)
		holder.add_child(lend)
		lends += 1
		holder.tree_exiting.connect(func():
			if is_instance_valid(lend) and lend.get_parent() == holder:
				holder.remove_child(lend)
				home.add_child(lend)
				rescues += 1)
		add_custom_control(holder)
		return true
	if name.ends_with("this_project"):
		var b := Button.new()
		b.name = "GFProtoProjectButton"
		b.text = "外发方式（本工程）：确认 · 修改…"
		add_custom_control(b)
		built += 1
		return true
	return false

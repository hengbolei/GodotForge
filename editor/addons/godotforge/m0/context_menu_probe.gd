@tool
extends EditorContextMenuPlugin
## M0 probe: minimal context-menu plugin for the scene tree.

var popup_calls := 0


func _popup_menu(paths: PackedStringArray) -> void:
	popup_calls += 1
	add_context_menu_item("GodotForge: 解释这个节点", _on_explain)


func _on_explain(_targets) -> void:
	print("GodotForge context menu clicked")

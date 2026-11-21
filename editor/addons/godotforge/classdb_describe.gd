@tool
extends RefCounted
## classdb.describe (M8, protocol 2.14, feature api_reference; docs/design/AGENT.md 7.1): a class the Runtime's
## engine API reference does not know. Read-only:
##   engine_class  in the editor's live ClassDB - classes an installed GDExtension or plugin registered;
##                 signatures of this class's own methods, properties, signals and constants.
##   script_class  a class_name script of the project: its path and base class from the project's class list.
##                 The script is NOT loaded - loading a GDScript runs its static initializers (project code).
##   none          unknown.
## Never instantiates a class, never calls a method.

const MAX_ITEMS := 400
const API := {0: "core", 1: "editor", 2: "extension", 3: "editor_extension", 4: "none"}


static func describe(params: Dictionary) -> Dictionary:
	var name := str(params.get("name", ""))
	var out := {"name": name, "kind": "none", "truncated": false}
	if ClassDB.class_exists(name):
		out["kind"] = "engine_class"
		out["inherits"] = str(ClassDB.get_parent_class(name))
		if ClassDB.has_method("class_get_api_type"):
			out["api_type"] = API.get(int(ClassDB.call("class_get_api_type", name)), "none")
		var methods := []
		for m in ClassDB.class_get_method_list(name, true):
			methods.append(_method_sig(m))
		var props := []
		for p in ClassDB.class_get_property_list(name, true):
			if int(p.get("usage", 0)) & (PROPERTY_USAGE_GROUP | PROPERTY_USAGE_SUBGROUP | PROPERTY_USAGE_CATEGORY):
				continue
			props.append("%s: %s" % [p["name"], _type(p)])
		var signals := []
		for s in ClassDB.class_get_signal_list(name, true):
			signals.append("signal " + _method_sig(s, false))
		var consts := []
		for c in ClassDB.class_get_integer_constant_list(name, true):
			consts.append("%s = %d" % [c, ClassDB.class_get_integer_constant(name, c)])
		for pair in [["methods", methods], ["properties", props], ["signals", signals], ["constants", consts]]:
			var items: Array = pair[1]
			items.sort()
			if items.size() > MAX_ITEMS:
				out["truncated"] = true
			out[pair[0]] = items.slice(0, MAX_ITEMS)
		return {"ok": true, "result": out}
	for g in ProjectSettings.get_global_class_list():
		if str(g.get("class", "")) == name:
			out["kind"] = "script_class"
			out["inherits"] = str(g.get("base", ""))
			out["script_path"] = str(g.get("path", ""))
			break
	return {"ok": true, "result": out}


static func _type(info: Dictionary) -> String:
	var cls := str(info.get("class_name", ""))
	if cls != "":
		return cls
	var t := int(info.get("type", TYPE_NIL))
	if t == TYPE_NIL:
		return "Variant" if int(info.get("usage", 0)) & PROPERTY_USAGE_NIL_IS_VARIANT else "void"
	return type_string(t)


static func _method_sig(m: Dictionary, with_return := true) -> String:
	var args := PackedStringArray()
	for a in m.get("args", []):
		args.append("%s: %s" % [a.get("name", ""), _type(a)])
	if int(m.get("flags", 0)) & METHOD_FLAG_VARARG:
		args.append("...")
	var sig := "%s(%s)" % [m.get("name", ""), ", ".join(args)]
	if with_return:
		sig += " -> " + _type(m.get("return", {}))
		if int(m.get("flags", 0)) & METHOD_FLAG_STATIC:
			sig = "static " + sig
	return sig

@tool
extends RefCounted
## M9 MCP access in the real editor (scripts/m9_mcp.ps1, docs/design/MCP.md; P9-1 with a scripted client). The
## editor plays the developer, through the Dock's own controls; scripts/m9_mcp_client.py plays an external agent:
## it starts the bridge exactly as the copied MCP configuration says and works over MCP's stdio. The Runtime is real
## and uses the test model only for the Dock's own conversation (none here).
## Steps: MCP section in the settings page -> switch on "只读 + 建议修改" -> 复制 MCP 配置 (handed to the client) ->
## the client reads, proposes a new script and submits -> the notice -> 查看 opens its conversation with the card
## (source shown) -> 应用 -> the client sees "applied" -> the file exists -> MCP switched off again; the test file goes.

const WORK_ENV := "GODOTFORGE_M9_WORK"
const TEST_DIR := "res://m9_mcp_test"
const SKILL_DIR := "res://godotforge/skills/"
const SKILL_NAME := "m9-test-skill"
## -Live (scripts/m9_mcp.ps1): a DeepSeek-driven agent instead of the scripted client - another name, file and pace
var client_name := OS.get_environment("GODOTFORGE_M9_CLIENT") if OS.get_environment("GODOTFORGE_M9_CLIENT") != "" else "godotforge-test-client"
var test_file := OS.get_environment("GODOTFORGE_M9_FILE") if OS.get_environment("GODOTFORGE_M9_FILE") != "" else "speed.gd"
var wait_s := float(OS.get_environment("GODOTFORGE_M9_WAIT")) if OS.get_environment("GODOTFORGE_M9_WAIT") != "" else 90.0

var plugin
var checks: Array = []


func _init(p) -> void:
	plugin = p


func _wait(cond: Callable, timeout := 10.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > int(timeout * 1000.0):
			return false
		await plugin.get_tree().process_frame
	return true


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge M9 MCP: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _read_json(path: String):
	if not FileAccess.file_exists(path):
		return null
	return JSON.parse_string(FileAccess.get_file_as_string(path))


func run() -> Dictionary:
	var dock = plugin.dock
	var work := OS.get_environment(WORK_ENV)
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and plugin.ipc.has_feature("mcp"), 30.0)
	_check("connected to a Runtime with MCP access (feature mcp, 2.15)", ok)
	await _wait(func(): return not dock.mcp_config().is_empty(), 10.0)
	_check("the settings page has the MCP section, off by default", dock.mcp_section_visible() and dock.mcp_access() == "off",
		{"visible": dock.mcp_section_visible(), "access": dock.mcp_access()})

	dock.press_mcp_access("suggest")
	ok = await _wait(func(): return dock.mcp_access() == "suggest" and dock.mcp_clients_text().begins_with("已开启"), 10.0)
	_check("switched on in the settings page (只读 + 建议修改)", ok, dock.mcp_clients_text())
	_check("the Dock says what was switched on", dock.log_text().contains("MCP 接入已开启"))

	# M9 A9-3: a Skill in the project - the settings page lists it, the client loads it over MCP
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(SKILL_DIR))
	var sf := FileAccess.open(SKILL_DIR.path_join(SKILL_NAME + ".md"), FileAccess.WRITE)
	sf.store_string("---\nname: %s\ndescription: M9 测试用的 Skill\n---\n脚本一律放在 res://m9_mcp_test/ 下。\n" % SKILL_NAME)
	sf.close()
	plugin.refresh_skills()
	ok = await _wait(func(): return dock.skills_text().contains("/" + SKILL_NAME), 10.0)
	_check("the settings page lists the project's Skill (skill.list, 2.17)", ok, dock.skills_text())
	dock.press_skills_open()
	_check("打开 Skills 文件夹 opens godotforge/skills/", plugin.last_opened_skills_dir == SKILL_DIR)

	dock.press_mcp_copy()
	var cfg = JSON.parse_string(plugin.last_mcp_config)
	var server: Dictionary = cfg.get("mcpServers", {}).get("godotforge", {}) if cfg is Dictionary else {}
	var args: Array = server.get("args", [])
	_check("复制 MCP 配置: the bridge command, no token", not server.is_empty() and "mcp" in args and "--project" in args
		and not plugin.last_mcp_config.contains("token"), {"args": args.size(), "command": not str(server.get("command", "")).is_empty()})   # no paths in the report
	var f := FileAccess.open(work.path_join("m9_mcp_config.json"), FileAccess.WRITE)
	f.store_string(plugin.last_mcp_config)   # the client starts exactly this
	f.close()

	ok = await _wait(func(): return dock.mcp_notice_text() != "", wait_s)
	_check("the client's change group arrives as a notice, not a switch", ok and dock.mcp_notice_text().contains("（MCP）"),
		dock.mcp_notice_text())
	ok = await _wait(func(): return dock.mcp_clients_text().contains(client_name), 5.0)
	_check("the settings page lists the connected client", ok, dock.mcp_clients_text())

	dock.press_mcp_notice()
	ok = await _wait(func(): return dock.card.state() == "PROPOSED", 10.0)
	_check("查看 opens the client's conversation with its change group", ok and plugin.session_id.begins_with("mcp-"),
		{"session": plugin.session_id, "state": dock.card.state()})
	_check("the card says who proposed it", dock.card.source_text().contains(client_name), dock.card.source_text())
	var sem_line: String = dock.card.semantic_summary()
	_check("the card shows the semantic diff (2.16, G9-1): the new script's declarations", sem_line.contains("脚本：")
		and dock.card.find_children("SemanticSummary", "Label", true, false).size() == 1, sem_line)
	_check("the conversation shows what the client did", dock.log_text().contains("script.create"), dock.log_text().right(400))
	_check("nothing was written before review", not FileAccess.file_exists(TEST_DIR.path_join(test_file)))
	_check("应用 pressed", dock.card.press("apply"))
	ok = await _wait(func(): return dock.card.state() == "APPLIED", 15.0)
	_check("applied by the developer", ok, dock.card.state())
	_check("the file the client proposed now exists", FileAccess.file_exists(TEST_DIR.path_join(test_file)))

	var result_path := work.path_join("m9_client_result.json")
	ok = await _wait(func(): return FileAccess.file_exists(result_path), wait_s)
	var client = _read_json(result_path)
	_check("the client finished", ok and client is Dictionary)
	if client is Dictionary:
		for c in client.get("checks", []):
			_check("client: " + str(c.get("name", "")), bool(c.get("ok", false)), c.get("detail"))

	dock.press_mcp_access("off")
	ok = await _wait(func(): return dock.mcp_access() == "off" and dock.log_text().contains("MCP 接入已关闭"), 10.0)
	_check("switched off again", ok)

	# leave the project as it was
	var dir := ProjectSettings.globalize_path(TEST_DIR)
	if DirAccess.dir_exists_absolute(dir):
		for name in DirAccess.get_files_at(dir):
			DirAccess.remove_absolute(dir.path_join(name))
		DirAccess.remove_absolute(dir)
	EditorInterface.get_resource_filesystem().scan()

	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "checks": checks, "display": DisplayServer.get_name()}

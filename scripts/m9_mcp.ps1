# M9 MCP access in the real editor (m9/mcp_tests.gd + scripts/m9_mcp_client.py; docs/design/MCP.md, P9-1 without
# a model). The editor plays the developer through the Dock's controls; a separate process plays an external agent:
# it starts the bridge exactly as the editor's "复制 MCP 配置" says and does a suggest-mode task over MCP's stdio.
# The Runtime is real (Fake model, unused). The test script the client proposes is removed afterwards.
# -Live: the external agent is driven by DeepSeek (scripts/m9_mcp_deepseek.py; paid). DEEPSEEK_API_KEY is read from the
# user environment and given to that process only. Reports: docs/m9/mcp_live_report.json and mcp_live_stats.json.
# -Dsh (P9-2, docs/m9/frameworks_eval.md): the external agent is DeepSeek Harness with its own loop, connected over MCP
# (scripts/m9_dsh_eval.py; paid). It runs with -DshPython, the Python of a temporary venv with deepseek-harness-sdk
# (or $env:GODOTFORGE_DSH_PYTHON). Reports: docs/m9/dsh_report.json and dsh_stats.json.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m9_mcp.ps1 [-Gui] [-Live | -Dsh [-DshPython <path>]]
param([switch]$Gui, [switch]$Live, [switch]$Dsh, [string]$DshPython = $env:GODOTFORGE_DSH_PYTHON)
if ($Dsh) {
    if (-not $DshPython -or -not (Test-Path $DshPython)) { throw "-Dsh needs -DshPython (a venv with deepseek-harness-sdk)" }
    $Live = $true
}
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$exe = if ($Gui) { "Godot_v4.7.2-stable_win64.exe" } else { "Godot_v4.7.2-stable_win64_console.exe" }
$godot = Join-Path $root "engine\bin\$exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m9 = Join-Path $root "docs\m9"
$work = Join-Path $editorDir ".godot\godotforge_test\m9mcp"
$instance = "m9mcp"
$data = Join-Path $env:TEMP ("gf_m9mcp_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$report = Join-Path $m9 $(if ($Dsh) { "dsh_report.json" } elseif ($Live) { "mcp_live_report.json" } elseif ($Gui) { "mcp_report_gui.json" } else { "mcp_report.json" })
$rec = Join-Path $root $(if ($Dsh) { "tests\contract\recordings\m9_mcp_dsh.jsonl" } elseif ($Live) { "tests\contract\recordings\m9_mcp_live.jsonl" } else { "tests\contract\recordings\m9_mcp.jsonl" })
$testDir = Join-Path $editorDir "m9_mcp_test"
New-Item -ItemType Directory -Force $m9, $work, $data | Out-Null
Get-ChildItem $work -File | Remove-Item
if (Test-Path $report) { Remove-Item $report }
if (Test-Path $testDir) { Remove-Item $testDir -Recurse -Force }
$skillsDir = Join-Path $editorDir "godotforge"   # the suite writes a Skill there (A9-3); the dev project has none
if (Test-Path $skillsDir) { Remove-Item $skillsDir -Recurse -Force }
Remove-Item (Join-Path $editorDir ".godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue

$env:GODOTFORGE_DATA_DIR = $data
$env:GODOTFORGE_DEFAULT_PROVIDER = "fake"
$env:GODOTFORGE_FAKE_SCRIPT = Join-Path $root "tests\fixtures\m7_touch_fake_script.json"
$env:GODOTFORGE_RECORD = $rec
$rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
    -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
    -RedirectStandardError (Join-Path $work "runtime_stderr.log") -RedirectStandardOutput (Join-Path $work "runtime_stdout.log")
$disc = Join-Path $data "runtime\$instance.json"
$deadline = (Get-Date).AddSeconds(15)
while (-not (Test-Path $disc)) {
    if ((Get-Date) -gt $deadline) { $rt.Kill(); throw "runtime did not write discovery file" }
    Start-Sleep -Milliseconds 200
}
Remove-Item Env:GODOTFORGE_RECORD   # the client's bridge is not the editor protocol

# the external agent: waits for the configuration the editor copies
if ($Live) {
    $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable("DEEPSEEK_API_KEY", "User")
    $env:GODOTFORGE_M9_CLIENT = "godotforge-deepseek-agent"; $env:GODOTFORGE_M9_FILE = "health.gd"; $env:GODOTFORGE_M9_WAIT = "400"
}
if ($Dsh) { $env:GODOTFORGE_M9_CLIENT = "dsh-mcp-client"; $env:GODOTFORGE_M9_REPORT = "m9/dsh_report" }
$clientScript = Join-Path $root $(if ($Dsh) { "scripts\m9_dsh_eval.py" } elseif ($Live) { "scripts\m9_mcp_deepseek.py" } else { "scripts\m9_mcp_client.py" })
$clientPy = if ($Dsh) { $DshPython } else { $py }
$client = Start-Process -FilePath $clientPy -ArgumentList $clientScript,"--work",$work -NoNewWindow -PassThru `
    -RedirectStandardOutput (Join-Path $work "client_stdout.log") -RedirectStandardError (Join-Path $work "client_stderr.log")

$env:GODOTFORGE_INSTANCE = $instance
$env:GODOTFORGE_TEST_M9_MCP = "1"
$env:GODOTFORGE_M9_WORK = $work
$edArgs = @("--editor", "--path", "`"$($editorDir)`"")
if (-not $Gui) { $edArgs = @("--headless") + $edArgs }
if ($Live) { Remove-Item Env:DEEPSEEK_API_KEY }   # the client has it; the editor and its Runtime do not need it
$ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList $edArgs -PassThru `
    -RedirectStandardOutput (Join-Path $work "editor_stdout.log") -RedirectStandardError (Join-Path $work "editor_stderr.log")
$null = $ed.Handle
if (-not $ed.WaitForExit($(if ($Live) { 900000 } else { 300000 }))) { $ed.Kill(); Write-Host "editor TIMEOUT" }
if (-not $client.WaitForExit(20000)) { $client.Kill(); Write-Host "client TIMEOUT" }
if (-not $rt.HasExited) { $rt.Kill(); $rt.WaitForExit(5000) | Out-Null }
$leftEndpoint = @(Get-ChildItem (Join-Path $data "mcp") -Filter *.json -ErrorAction SilentlyContinue)
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
if (Test-Path $testDir) { Remove-Item $testDir -Recurse -Force }
if (Test-Path $skillsDir) { Remove-Item $skillsDir -Recurse -Force }

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "editor_stderr.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}{2}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name, $(if (-not $c.ok -and $c.detail) { "  " + ($c.detail | ConvertTo-Json -Compress -Depth 3) } else { "" })) }
$stats = Join-Path $work "m9_live_stats.json"
if ($Live -and -not $Dsh -and (Test-Path $stats)) { Copy-Item $stats (Join-Path $m9 "mcp_live_stats.json") -Force }
$dshStats = Join-Path $work "m9_dsh_stats.json"
if ($Dsh -and (Test-Path $dshStats)) { Copy-Item $dshStats (Join-Path $m9 "dsh_stats.json") -Force }
if ($Dsh) { Remove-Item Env:GODOTFORGE_M9_REPORT, Env:GODOTFORGE_M9_CLIENT -ErrorAction SilentlyContinue }
$noEndpoint = $leftEndpoint.Count -eq 0
Write-Host ("[{0}] no MCP endpoint file left behind after MCP was switched off" -f $(if ($noEndpoint) { "PASS" } else { "FAIL" }))
$ok = $r.ok -and $noEndpoint
Write-Host ("overall: {0} ({1})" -f $(if ($ok) { "PASS" } else { "FAIL" }), $r.display)
if ($ok) { exit 0 } else { exit 1 }

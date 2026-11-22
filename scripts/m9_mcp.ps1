# M9 MCP access in the real editor (m9/mcp_tests.gd + scripts/m9_mcp_client.py; docs/design/MCP.md, P9-1 without
# a model). The editor plays the developer through the Dock's controls; a separate process plays an external agent:
# it starts the bridge exactly as the editor's "复制 MCP 配置" says and does a suggest-mode task over MCP's stdio.
# The Runtime is real (Fake model, unused). The test script the client proposes is removed afterwards.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m9_mcp.ps1 [-Gui]
param([switch]$Gui)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$exe = if ($Gui) { "Godot_v4.7.2-stable_win64.exe" } else { "Godot_v4.7.2-stable_win64_console.exe" }
$godot = Join-Path $root "engine\bin\$exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m9 = Join-Path $root "docs\m9"
$work = Join-Path $root "editor\.godot\godotforge_test\m9mcp"
$instance = "m9mcp"
$data = Join-Path $env:TEMP ("gf_m9mcp_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$report = Join-Path $m9 $(if ($Gui) { "mcp_report_gui.json" } else { "mcp_report.json" })
$rec = Join-Path $root "tests\contract\recordings\m9_mcp.jsonl"
$testDir = Join-Path $root "editor\m9_mcp_test"
New-Item -ItemType Directory -Force $m9, $work, $data | Out-Null
Get-ChildItem $work -File | Remove-Item
if (Test-Path $report) { Remove-Item $report }
if (Test-Path $testDir) { Remove-Item $testDir -Recurse -Force }
Remove-Item (Join-Path $root "editor\.godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue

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
$client = Start-Process -FilePath $py -ArgumentList (Join-Path $root "scripts\m9_mcp_client.py"),"--work",$work -NoNewWindow -PassThru `
    -RedirectStandardOutput (Join-Path $work "client_stdout.log") -RedirectStandardError (Join-Path $work "client_stderr.log")

$env:GODOTFORGE_INSTANCE = $instance
$env:GODOTFORGE_TEST_M9_MCP = "1"
$env:GODOTFORGE_M9_WORK = $work
$edArgs = @("--editor", "--path", "`"$(Join-Path $root 'editor')`"")
if (-not $Gui) { $edArgs = @("--headless") + $edArgs }
$ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList $edArgs -PassThru `
    -RedirectStandardOutput (Join-Path $work "editor_stdout.log") -RedirectStandardError (Join-Path $work "editor_stderr.log")
$null = $ed.Handle
if (-not $ed.WaitForExit(300000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
if (-not $client.WaitForExit(20000)) { $client.Kill(); Write-Host "client TIMEOUT" }
if (-not $rt.HasExited) { $rt.Kill(); $rt.WaitForExit(5000) | Out-Null }
$leftEndpoint = @(Get-ChildItem (Join-Path $data "mcp") -Filter *.json -ErrorAction SilentlyContinue)
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
if (Test-Path $testDir) { Remove-Item $testDir -Recurse -Force }

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "editor_stderr.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}{2}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name, $(if (-not $c.ok -and $c.detail) { "  " + ($c.detail | ConvertTo-Json -Compress -Depth 3) } else { "" })) }
$noEndpoint = $leftEndpoint.Count -eq 0
Write-Host ("[{0}] no MCP endpoint file left behind after MCP was switched off" -f $(if ($noEndpoint) { "PASS" } else { "FAIL" }))
$ok = $r.ok -and $noEndpoint
Write-Host ("overall: {0} ({1})" -f $(if ($ok) { "PASS" } else { "FAIL" }), $r.display)
if ($ok) { exit 0 } else { exit 1 }

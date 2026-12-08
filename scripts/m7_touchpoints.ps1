# M7 touchpoints in the real editor (m7/touchpoint_tests.gd): GodotForge in the scene tree, FileSystem and
# Inspector right-click menus; tasks go into the Dock's conversation without opening the Dock; 改这个… asks in a
# small prompt and the change is reviewed in the Dock with one Undo; busy and refusals are told with toasts.
# The Runtime is real; the model is the Fake Provider (tests/fixtures/m7_touch_fake_script.json).
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m7_touchpoints.ps1 [-Gui]
param([switch]$Gui)
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$exe = if ($Gui) { "Godot_v4.7.2-stable_win64.exe" } else { "Godot_v4.7.2-stable_win64_console.exe" }
$godot = Join-Path $root "engine\bin\$exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m7 = Join-Path $root "docs\m7"
$work = Join-Path $editorDir ".godot\godotforge_test"
$instance = "m7touch"
$data = Join-Path $env:TEMP ("gf_m7touch_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$report = Join-Path $m7 $(if ($Gui) { "touchpoint_report_gui.json" } else { "touchpoint_report.json" })
New-Item -ItemType Directory -Force $m7, $work, $data | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $editorDir ".godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue
Remove-Item (Join-Path $editorDir "m7_touch") -Recurse -Force -ErrorAction SilentlyContinue

$env:GODOTFORGE_DATA_DIR = $data
$env:GODOTFORGE_FAKE_SCRIPT = Join-Path $root "tests\fixtures\m7_touch_fake_script.json"
$env:GODOTFORGE_DEFAULT_PROVIDER = "fake"
$env:GODOTFORGE_RECORD = Join-Path $root "tests\contract\recordings\m7_touch.jsonl"
$rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
    -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
    -RedirectStandardError (Join-Path $work "m7_runtime_stderr.log") -RedirectStandardOutput (Join-Path $work "m7_runtime_stdout.log")
$disc = Join-Path $data "runtime\$instance.json"
$deadline = (Get-Date).AddSeconds(15)
while (-not (Test-Path $disc)) {
    if ((Get-Date) -gt $deadline) { $rt.Kill(); throw "runtime did not write discovery file" }
    Start-Sleep -Milliseconds 200
}

$env:GODOTFORGE_INSTANCE = $instance
$env:GODOTFORGE_TEST_M7 = "1"
$edArgs = @("--editor", "--path", "`"$($editorDir)`"")
if (-not $Gui) { $edArgs = @("--headless") + $edArgs }
$ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList $edArgs -PassThru `
    -RedirectStandardOutput (Join-Path $work "m7_stdout.log") -RedirectStandardError (Join-Path $work "m7_stderr.log")
$null = $ed.Handle
if (-not $ed.WaitForExit(180000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
if (-not $rt.HasExited) { $rt.Kill() }
Remove-Item (Join-Path $editorDir "m7_touch") -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "m7_stderr.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
Write-Host ("overall: {0} ({1})" -f $(if ($r.ok) { "PASS" } else { "FAIL" }), $r.display)
if ($r.ok) { exit 0 } else { exit 1 }

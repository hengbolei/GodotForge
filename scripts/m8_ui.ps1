# M8 UI pass in the real editor (m8/ui_tests.gd): a second Dock in fixed-size frames (narrow / medium / wide),
# filled with every card; every button reachable, the waiting card right above the input, the keys the hint line
# names. The plugin's own Runtime is started as usual (Fake model); the Dock under test needs none.
# -Gui also saves the frames as pictures (docs/m8/ui/).
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m8_ui.ps1 [-Gui]
param([switch]$Gui)
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$exe = if ($Gui) { "Godot_v4.7.2-stable_win64.exe" } else { "Godot_v4.7.2-stable_win64_console.exe" }
$godot = Join-Path $root "engine\bin\$exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m8 = Join-Path $root "docs\m8"
$work = Join-Path $editorDir ".godot\godotforge_test"
$instance = "m8ui"
$data = Join-Path $env:TEMP ("gf_m8ui_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$report = Join-Path $m8 $(if ($Gui) { "ui_report_gui.json" } else { "ui_report.json" })
New-Item -ItemType Directory -Force $m8, $work, $data | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $editorDir ".godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue

$env:GODOTFORGE_DATA_DIR = $data
$env:GODOTFORGE_DEFAULT_PROVIDER = "fake"
$env:GODOTFORGE_FAKE_SCRIPT = Join-Path $root "tests\fixtures\m7_touch_fake_script.json"
$rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
    -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
    -RedirectStandardError (Join-Path $work "m8ui_runtime_stderr.log") -RedirectStandardOutput (Join-Path $work "m8ui_runtime_stdout.log")
$disc = Join-Path $data "runtime\$instance.json"
$deadline = (Get-Date).AddSeconds(15)
while (-not (Test-Path $disc)) {
    if ((Get-Date) -gt $deadline) { $rt.Kill(); throw "runtime did not write discovery file" }
    Start-Sleep -Milliseconds 200
}

$env:GODOTFORGE_INSTANCE = $instance
$env:GODOTFORGE_TEST_M8_UI = "1"
$edArgs = @("--editor", "--path", "`"$($editorDir)`"")
if (-not $Gui) { $edArgs = @("--headless") + $edArgs }
$ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList $edArgs -PassThru `
    -RedirectStandardOutput (Join-Path $work "m8ui_stdout.log") -RedirectStandardError (Join-Path $work "m8ui_stderr.log")
$null = $ed.Handle
if (-not $ed.WaitForExit(180000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
if (-not $rt.HasExited) { $rt.Kill(); $rt.WaitForExit(5000) | Out-Null }
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "m8ui_stderr.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}{2}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name, $(if (-not $c.ok -and $c.detail) { "  " + ($c.detail | ConvertTo-Json -Compress -Depth 3) } else { "" })) }
Write-Host ("overall: {0} ({1})" -f $(if ($r.ok) { "PASS" } else { "FAIL" }), $r.display)
if ($r.ok) { exit 0 } else { exit 1 }

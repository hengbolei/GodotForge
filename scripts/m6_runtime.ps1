# M6 in the real editor (m6/runtime_tests.gd): the debug probe's install / remove (CP-IMPACT) and export exclusion;
# from step 3 on, real game runs through the DebuggerBridge. No Runtime or model is needed for these checks.
# editor/project.godot is saved byte for byte and restored afterwards (installing the probe writes it).
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m6_runtime.ps1 [-Gui]
param([switch]$Gui, [switch]$Capture)   # -Capture: the game runs with a window, so a real screenshot is checked
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$exe = if ($Gui) { "Godot_v4.7.2-stable_win64.exe" } else { "Godot_v4.7.2-stable_win64_console.exe" }
$godot = Join-Path $root "engine\bin\$exe"
$m6 = Join-Path $root "docs\m6"
$work = Join-Path $editorDir ".godot\godotforge_test"
$report = Join-Path $m6 $(if ($Capture) { "runtime_report_capture.json" } elseif ($Gui) { "runtime_report_gui.json" } else { "runtime_report.json" })
New-Item -ItemType Directory -Force $m6, $work | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $editorDir ".godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue
$projectGodot = Join-Path $editorDir "project.godot"
$projectGodotBytes = [System.IO.File]::ReadAllBytes($projectGodot)
$ed = $null
try {
    $env:GODOTFORGE_INSTANCE = "m6test"      # an external Runtime that never comes: the plugin does not launch one
    $env:GODOTFORGE_TEST_M6 = "1"
    if ($Capture) { $env:GODOTFORGE_TEST_M6_CAPTURE = "1" } else { Remove-Item Env:GODOTFORGE_TEST_M6_CAPTURE -ErrorAction SilentlyContinue }
    $edArgs = @("--editor", "--path", "`"$($editorDir)`"")
    if (-not $Gui) { $edArgs = @("--headless") + $edArgs }
    $ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList $edArgs -PassThru `
        -RedirectStandardOutput (Join-Path $work "m6_stdout.log") -RedirectStandardError (Join-Path $work "m6_stderr.log")
    $null = $ed.Handle
    if (-not $ed.WaitForExit(180000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
} finally {
    if ($ed -and -not $ed.HasExited) { $ed.Kill() }
    [System.IO.File]::WriteAllBytes($projectGodot, $projectGodotBytes)
    Remove-Item (Join-Path $editorDir "m6_runtime") -Recurse -Force -ErrorAction SilentlyContinue
}
if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "m6_stderr.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
Write-Host ("overall: {0} ({1})" -f $(if ($r.ok) { "PASS" } else { "FAIL" }), $r.display)
if ($r.ok) { exit 0 } else { exit 1 }

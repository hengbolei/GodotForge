# M2 exit criterion 2 in the real editor: one real Ctrl+Z undoes an applied change group.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m2_edit.ps1 [-Gui]
# No Runtime is needed: the test drives the plugin's executor directly and sends real key events.
param([switch]$Gui)
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$exe = if ($Gui) { "Godot_v4.7.2-stable_win64.exe" } else { "Godot_v4.7.2-stable_win64_console.exe" }
$godot = Join-Path $root "engine\bin\$exe"
$m2 = Join-Path $root "docs\m2"
$work = Join-Path $editorDir ".godot\godotforge_test"
$report = Join-Path $m2 $(if ($Gui) { "edit_report_gui.json" } else { "edit_report.json" })
New-Item -ItemType Directory -Force $m2, $work | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $editorDir ".godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue

$env:GODOTFORGE_INSTANCE = "edittest"      # an external Runtime that never comes: the plugin does not launch one
$env:GODOTFORGE_TEST_EDIT = "1"
$edArgs = @("--editor", "--path", "`"$($editorDir)`"")
if (-not $Gui) { $edArgs = @("--headless") + $edArgs }
$ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList $edArgs -PassThru `
    -RedirectStandardOutput (Join-Path $work "edit_stdout.log") -RedirectStandardError (Join-Path $work "edit_stderr.log")
$null = $ed.Handle
if (-not $ed.WaitForExit(120000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
foreach ($f in "scenes\m2_undo.tscn", "scripts\m2_undo_probe.gd", "scenes\m4_other.tscn", "scenes\m4_other2.tscn", "scenes\m4_fresh.tscn", "scenes\m4_batch.tscn", "scripts\m4_evil.gd", "scripts\m6_crlf.gd") { Remove-Item (Join-Path $editorDir "$f*") -ErrorAction SilentlyContinue }
# the path-policy check's junction (removes the link only, never what it points to)
$link = Join-Path $editorDir "m4_link"
if (Test-Path $link) { cmd /c rmdir "$link" | Out-Null }

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "edit_stderr.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
Write-Host ("overall: {0} ({1})" -f $(if ($r.ok) { "PASS" } else { "FAIL" }), $r.display)
if ($r.ok) { exit 0 } else { exit 1 }
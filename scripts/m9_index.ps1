# M9 G9-2 / A9-2: the project index on a project with 1000+ resources (docs/m9/README.md 5.5).
# Generates a sample project (scripts/m9_bigproject.py) in a temporary folder, copies the plugin in, opens it in the
# real editor with a real Runtime, and measures:
# - editor side (m9/index_tests.gd): first full scan, incremental scans after one file changes, full scan with cache;
# - Runtime side (scripts/m9_index_runtime.py): applying the recorded batches, reference queries, a group's impact.
# Report: docs/m9/index_report.json (no local paths). The temporary project is removed afterwards.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m9_index.ps1 [-Scale N] [-Keep]
param([int]$Scale = 1, [switch]$Keep)
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m9 = Join-Path $root "docs\m9"
$tag = [guid]::NewGuid().ToString("N").Substring(0, 8)
$work = Join-Path $env:TEMP "gf_m9index_work_$tag"
$big = Join-Path $env:TEMP "gf_m9index_project_$tag"
$data = Join-Path $env:TEMP "gf_m9index_data_$tag"
$instance = "m9index"
$report = Join-Path $m9 $(if ($Scale -eq 1) { "index_report.json" } else { "index_report_x$Scale.json" })
New-Item -ItemType Directory -Force $m9, $work, $data | Out-Null

# the sample project, with the plugin (and its EditorHost extension) copied in
& $py (Join-Path $root "scripts\m9_bigproject.py") $big --scale $Scale
if ($LASTEXITCODE -ne 0) { throw "generator failed" }
Copy-Item (Join-Path $editorDir "addons") (Join-Path $big "addons") -Recurse
Add-Content (Join-Path $big "project.godot") "`n[editor_plugins]`n`nenabled=PackedStringArray(`"res://addons/godotforge/plugin.cfg`")`n" -Encoding UTF8

$env:GODOTFORGE_DATA_DIR = $data
$env:GODOTFORGE_DEFAULT_PROVIDER = "fake"
$env:GODOTFORGE_RECORD = Join-Path $work "traffic.jsonl"
$rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
    -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
    -RedirectStandardError (Join-Path $work "runtime_stderr.log") -RedirectStandardOutput (Join-Path $work "runtime_stdout.log")
$disc = Join-Path $data "runtime\$instance.json"
$deadline = (Get-Date).AddSeconds(15)
while (-not (Test-Path $disc)) {
    if ((Get-Date) -gt $deadline) { $rt.Kill(); throw "runtime did not write discovery file" }
    Start-Sleep -Milliseconds 200
}
Remove-Item Env:GODOTFORGE_RECORD

$env:GODOTFORGE_INSTANCE = $instance
$env:GODOTFORGE_TEST_M9_INDEX = "1"
$env:GODOTFORGE_M9_WORK = $work
$env:GODOTFORGE_REPORT_DIR = $work
$t0 = Get-Date
$ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList @("--headless", "--editor", "--path", "`"$big`"") -PassThru `
    -RedirectStandardOutput (Join-Path $work "editor_stdout.log") -RedirectStandardError (Join-Path $work "editor_stderr.log")
$null = $ed.Handle
if (-not $ed.WaitForExit(900000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
$editorSeconds = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
if (-not $rt.HasExited) { $rt.Kill(); $rt.WaitForExit(5000) | Out-Null }
Remove-Item Env:GODOTFORGE_REPORT_DIR, Env:GODOTFORGE_TEST_M9_INDEX

$edReport = Join-Path $work "index_editor.json"
if (-not (Test-Path $edReport)) { Write-Host "NO EDITOR REPORT"; Get-Content (Join-Path $work "editor_stderr.log") -Tail 30; exit 1 }
& $py (Join-Path $root "scripts\m9_index_runtime.py") --recording (Join-Path $work "traffic.jsonl") --work $work | Out-Null
if ($LASTEXITCODE -ne 0) { throw "runtime measurement failed" }
& $py (Join-Path $root "scripts\m9_index_report.py") --work $work --out $report --scale $Scale --editor-seconds $editorSeconds
$code = $LASTEXITCODE

Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
if (-not $Keep) {
    Remove-Item $big -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
} else { Write-Host "kept: $big and $work" }
exit $code

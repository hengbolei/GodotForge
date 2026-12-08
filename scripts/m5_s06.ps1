# M5 exit, live S-06 with a real model in the real editor (m5/s06_live_test.gd): a blue square the WASD keys move,
# its speed in the Inspector, in execute mode with functional tests in the plan, the model's own validation (CP-EXEC
# allowed for the session) and CP-REPAIR if it fails. Then the canonical S-06 tests (benchmarks/evaluator/check_s06.py)
# run on what was built, as an independent judge.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m5_s06.ps1 [-Provider deepseek|local]
#   deepseek: needs DEEPSEEK_API_KEY (user environment variable or credential store). Project content of the
#             dev editor project is sent to it; the egress confirmation is clicked in the Dock, inside a
#             throw-away data directory (the developer's own grants are untouched).
#   local:    starts llama-server on 127.0.0.1 only and stops it afterwards (GODOTFORGE_LLAMA_SERVER,
#             GODOTFORGE_LOCAL_GGUF).
# The WASD input actions are added to editor/project.godot for the run; the file is restored byte for byte afterwards.
param([string]$Provider = "deepseek")
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m5 = Join-Path $root "docs\m5"
$report = Join-Path $m5 "s06_report.json"
$instance = "s06test"
$data = Join-Path $env:TEMP ("gf_s06_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$work = Join-Path $data "work"
New-Item -ItemType Directory -Force $work, $m5 | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $root "editor\.godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue
Remove-Item (Join-Path $root "editor\m5_s06") -Recurse -Force -ErrorAction SilentlyContinue
$projectGodot = Join-Path $root "editor\project.godot"
$projectGodotBytes = [System.IO.File]::ReadAllBytes($projectGodot)
# the WASD actions of the S-06 start project (benchmarks/fixtures/s06_wasd), for this run only
$wasd = (Get-Content (Join-Path $root "benchmarks\fixtures\s06_wasd\project.godot") -Raw -Encoding UTF8)
$inputSection = $wasd.Substring($wasd.IndexOf("[input]"))

if (-not $env:DEEPSEEK_API_KEY) { $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable("DEEPSEEK_API_KEY", "User") }
$llama = $null; $rt = $null; $ed = $null
try {
    if ($Provider -eq "local") {
        $server = $env:GODOTFORGE_LLAMA_SERVER; $gguf = $env:GODOTFORGE_LOCAL_GGUF
        if (-not $server) { $server = [Environment]::GetEnvironmentVariable("GODOTFORGE_LLAMA_SERVER", "User") }
        if (-not $gguf) { $gguf = [Environment]::GetEnvironmentVariable("GODOTFORGE_LOCAL_GGUF", "User") }
        if (-not ($server -and $gguf -and (Test-Path $server) -and (Test-Path $gguf))) { throw "local: set GODOTFORGE_LLAMA_SERVER and GODOTFORGE_LOCAL_GGUF" }
        $llama = Start-Process -FilePath $server -ArgumentList "-m","`"$gguf`"","--host","127.0.0.1","--port","18080","-c","32768","-ngl","99","-np","1","--jinja" `
            -PassThru -WindowStyle Hidden -RedirectStandardError (Join-Path $work "llama_err.log") -RedirectStandardOutput (Join-Path $work "llama_out.log")
        $ready = $false
        for ($i = 0; $i -lt 120 -and -not $ready; $i++) {
            Start-Sleep -Seconds 1
            try { $ready = (Invoke-RestMethod "http://127.0.0.1:18080/health" -TimeoutSec 2).status -eq "ok" } catch {}
        }
        if (-not $ready) { throw "llama-server did not become ready" }
        $env:GODOTFORGE_LOCAL_BASE_URL = "http://127.0.0.1:18080/v1"
        $env:GODOTFORGE_LOCAL_MODEL = "qwen3.5-4b-q4km"
    }
    [System.IO.File]::WriteAllText($projectGodot, [System.Text.Encoding]::UTF8.GetString($projectGodotBytes).TrimEnd() + "`n`n" + $inputSection, (New-Object System.Text.UTF8Encoding $false))
    $env:GODOTFORGE_DATA_DIR = $data
    $env:GODOTFORGE_DEFAULT_PROVIDER = $Provider
    $env:GODOTFORGE_RECORD = Join-Path $root "tests\contract\recordings\m5_s06_$Provider.jsonl"
    $rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
        -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
        -RedirectStandardError (Join-Path $work "runtime_stderr.log") -RedirectStandardOutput (Join-Path $work "runtime_stdout.log")
    $disc = Join-Path $data "runtime\$instance.json"
    $deadline = (Get-Date).AddSeconds(15)
    while (-not (Test-Path $disc)) {
        if ((Get-Date) -gt $deadline) { throw "runtime did not write discovery file" }
        Start-Sleep -Milliseconds 200
    }
    $env:GODOTFORGE_INSTANCE = $instance
    $env:GODOTFORGE_TEST_S06 = $Provider
    $ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList "--headless","--editor","--path","`"$(Join-Path $root 'editor')`"" -PassThru `
        -RedirectStandardOutput (Join-Path $work "editor_stdout.log") -RedirectStandardError (Join-Path $work "editor_stderr.log")
    $null = $ed.Handle
    if (-not $ed.WaitForExit(1500000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
    # the independent judge: canonical S-06 tests on what was built (the project as the model left it, still with WASD)
    $judge = Join-Path $work "canonical.json"
    & $py (Join-Path $root "benchmarks\evaluator\check_s06.py") --project (Join-Path $root "editor") --scene "res://m5_s06/player.tscn" --out $judge | Out-Null
} finally {
    if ($ed -and -not $ed.HasExited) { $ed.Kill() }
    if ($rt -and -not $rt.HasExited) { $rt.Kill() }
    if ($llama -and -not $llama.HasExited) { Stop-Process -Id $llama.Id -Force }
    [System.IO.File]::WriteAllBytes($projectGodot, $projectGodotBytes)
    Remove-Item (Join-Path $root "editor\m5_s06") -Recurse -Force -ErrorAction SilentlyContinue
}

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "editor_stdout.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
$canon = if (Test-Path $judge) { Get-Content $judge -Raw -Encoding UTF8 | ConvertFrom-Json } else { $null }
$canonOk = $canon -and $canon.overall_status -eq "passed" -and $canon.functional_validation
$r | Add-Member -NotePropertyName canonical -NotePropertyValue $canon -Force
$r | Add-Member -NotePropertyName canonical_ok -NotePropertyValue ([bool]$canonOk) -Force
$r.ok = [bool]($r.ok -and $canonOk)
[System.IO.File]::WriteAllText($report, ($r | ConvertTo-Json -Depth 8), (New-Object System.Text.UTF8Encoding $false))
foreach ($line in $r.trail) { Write-Host ("    " + $line) }
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
Write-Host ("[{0}] S-06: the canonical S-06 tests pass on what was built (independent judge)" -f $(if ($canonOk) { "PASS" } else { "FAIL" }))
if ($canon) { Write-Host ("    " + $canon.summary); foreach ($a in $canon.failed_assertions) { Write-Host ("    " + $a) } }
Write-Host ("{0}: {1:N0}s, {2} question(s) ({3} repair), tests confirmed {4}, {5} step card(s), {6} validation(s)" -f `
    $r.provider, $r.seconds, $r.questions, $r.repair_questions, $r.confirmed_tests, $r.steps, @($r.validations).Count)
Write-Host ("overall: {0}" -f $(if ($r.ok) { "PASS" } else { "FAIL" }))
if ($env:GODOTFORGE_KEEP_DATA) { Write-Host "data kept (GODOTFORGE_KEEP_DATA): $data" } else { Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue }
if ($r.ok) { exit 0 } else { exit 1 }

# M2 exit criterion 1 with real models in the real editor (scenario S-02, "fix this error"):
# a genuine runtime error is captured, the Dock is in suggest mode, the error is picked and "fix" is
# pressed; the model must propose a change group (nothing changes yet), the diff is shown, it is
# applied, the language server verifies it, and after saving the code runs without the error.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m2_s02.ps1 [-Providers deepseek,local]
#   deepseek: needs DEEPSEEK_API_KEY (user environment variable or credential store).
#   local:    starts llama-server on 127.0.0.1 only and stops it afterwards; needs
#             GODOTFORGE_LLAMA_SERVER (llama-server.exe) and GODOTFORGE_LOCAL_GGUF (model file).
# Project content of the dev editor project is sent to cloud providers; the egress confirmation is
# clicked in the Dock, inside a throw-away data directory (the developer's own grants are untouched).
param([string]$Providers = "deepseek,local")
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m1 = Join-Path $root "docs\m2"
$report = Join-Path $m1 "s02_report.json"
$instance = "s02test"
$data = Join-Path $env:TEMP ("gf_s02_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$work = Join-Path $data "work"
New-Item -ItemType Directory -Force $work | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $root "editor\.godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue

$list = $Providers.Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ }
if (-not $env:DEEPSEEK_API_KEY) { $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable("DEEPSEEK_API_KEY", "User") }
$llama = $null
. (Join-Path $PSScriptRoot "dev_project_guard.ps1")
$devGuard = Save-DevProject $root   # put back after the run (M10)
try {
    if ($list -contains "local") {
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

    $env:GODOTFORGE_DATA_DIR = $data
    $env:GODOTFORGE_DEFAULT_PROVIDER = $list[0]
    $env:GODOTFORGE_RECORD = Join-Path $root "tests\contract\recordings\m2_s02.jsonl"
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
    $env:GODOTFORGE_TEST_S02 = ($list -join ",")
    $ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList "--headless","--editor","--path","`"$(Join-Path $root 'editor')`"" -PassThru `
        -RedirectStandardOutput (Join-Path $work "editor_stdout.log") -RedirectStandardError (Join-Path $work "editor_stderr.log")
    $null = $ed.Handle
    if (-not $ed.WaitForExit(900000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
    if (-not $rt.HasExited) { $rt.Kill() }
} finally {
    if ($llama -and -not $llama.HasExited) { Stop-Process -Id $llama.Id -Force; $llama.WaitForExit(15000) | Out-Null }   # GPU memory freed before the next run
}

Restore-DevProject $devGuard
if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "editor_stdout.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($run in $r.runs) {
    foreach ($p in $run.checks.PSObject.Properties) {
        Write-Host ("[{0}] {1}: {2}" -f $(if ($p.Value) { "PASS" } else { "FAIL" }), $run.provider, $p.Name)
    }
    Write-Host ("        {0}: {1:N1}s to the proposal, {2:N1}s in all" -f $run.provider, $run.seconds_to_proposal, $run.seconds)
}
Write-Host ("S-02 with the first provider: {0}" -f $r.s02_first_provider)
Write-Host ("overall: {0}" -f $(if ($r.ok) { "PASS" } else { "FAIL" }))
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
if ($r.ok) { exit 0 } else { exit 1 }
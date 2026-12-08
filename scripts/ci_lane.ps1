# One lane of ci.ps1's editor layer: the given suites one after another on one copy of the dev project
# (GODOTFORGE_TEST_PROJECT), so that several lanes can run side by side.
# Each suite's output goes to <OutDir>\<suite>.log, never through a pipe: an editor a suite leaves behind cannot hold
# the lane open. A suite that runs past -TimeoutSec is ended with its whole process tree, and afterwards every Godot
# still running on this lane's project is ended too. One JSON line per suite in <OutDir>\results.jsonl.
# Usage: powershell -File scripts/ci_lane.ps1 -Project <dir> -OutDir <dir> -Suites "m0_roundtrip,m1_dock -NoExtension"
param([Parameter(Mandatory)][string]$Project, [Parameter(Mandatory)][string]$OutDir, [Parameter(Mandatory)][string[]]$Suites,
      [int]$TimeoutSec = 600)
$ErrorActionPreference = "Continue"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
# powershell -File passes "a,b" as one string: split it
$Suites = @($Suites | ForEach-Object { $_ -split "," } | Where-Object { $_ })
$root = Split-Path -Parent $PSScriptRoot
New-Item -ItemType Directory -Force $OutDir | Out-Null
$env:GODOTFORGE_TEST_PROJECT = $Project
# this lane's own Godot editor settings (%APPDATA%\Godot): lanes run side by side, and a suite that selects a provider
# must not change what another lane's editor uses (seen: m8_setup picking DeepSeek while m7_touchpoints ran)
$env:APPDATA = Join-Path $OutDir "appdata"
Remove-Item $env:APPDATA -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $env:APPDATA | Out-Null
$results = Join-Path $OutDir "results.jsonl"
Remove-Item $results -ErrorAction SilentlyContinue
$projectArg = $Project.TrimEnd("\")

function Stop-LaneGodot {
    # an editor (and the game or Runtime it started) left on this lane's project
    Get-CimInstance Win32_Process -Filter "Name LIKE 'Godot%'" | Where-Object { $_.CommandLine -and $_.CommandLine.Contains("`"$projectArg`"") } |
        ForEach-Object { & "$env:SystemRoot\System32\taskkill.exe" /T /F /PID $_.ProcessId 2>&1 | Out-Null }
}

foreach ($s in $Suites) {
    $parts = $s -split " "
    $name = ($parts -join "_").Replace("-", "")
    $log = Join-Path $OutDir "$name.log"
    $t0 = Get-Date
    $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$(Join-Path $root "scripts\$($parts[0]).ps1")`"") + @($parts | Select-Object -Skip 1)
    $p = Start-Process -FilePath "powershell.exe" -ArgumentList $argList -NoNewWindow -PassThru `
        -RedirectStandardOutput $log -RedirectStandardError "$log.err"
    $null = $p.Handle
    $timedOut = -not $p.WaitForExit($TimeoutSec * 1000)
    if ($timedOut) { & "$env:SystemRoot\System32\taskkill.exe" /T /F /PID $p.Id 2>&1 | Out-Null; $p.WaitForExit(10000) | Out-Null }
    Stop-LaneGodot
    $code = if ($timedOut) { -1 } else { $p.ExitCode }
    if ((Test-Path "$log.err") -and (Get-Item "$log.err").Length -gt 0) { Get-Content "$log.err" | Add-Content $log }
    Remove-Item "$log.err" -ErrorAction SilentlyContinue
    if ($timedOut) { Add-Content $log "TIMEOUT: ended after $TimeoutSec s" }
    $secs = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
    $line = [ordered]@{ suite = $s; ok = ($code -eq 0); exit = $code; seconds = $secs; log = $log } | ConvertTo-Json -Compress
    Add-Content -Path $results -Value $line -Encoding UTF8
}
exit 0

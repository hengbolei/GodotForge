# M8 step 5: the "new machine" install run, in a Windows account that has never had GodotForge (docs/m8 5.5).
# Runs in that account only; needs nothing from this repository. Copy this script, the release zip and the Godot
# 4.7.2 exe into one folder the new account can read (for example C:\Users\Public\GodotForgeTrial), sign in to the
# new account, and run:
#   powershell -ExecutionPolicy Bypass -File C:\Users\Public\GodotForgeTrial\alpha_trial.ps1
# The script does what INSTALL.md section 2 steps 1-4 say (unpack, install.ps1 into sample/ - since M10 G10-1 that
# installs the shared Runtime and enables the plugin -, open it in Godot) and times every step. You follow INSTALL.md
# from step 5 on (the panel, the setup card) and TESTING.md
# (the three execute permission levels); the script notices the connection and the saved model setting by itself and
# asks you to press Enter after each step. It writes trial_result.json next to the unpacked files; bring that file back.
# Saved as UTF-8 with BOM: Windows PowerShell 5.1 reads a file without one in the ANSI code page (Chinese prompts).
# It installs nothing, needs no administrator rights and changes nothing outside the trial folder (and what
# GodotForge itself writes: %LOCALAPPDATA%\GodotForge, the key you save, Godot's own settings).
param([string]$Zip = "", [string]$Godot = "", [string]$Dest = (Join-Path $env:USERPROFILE "GodotForgeTrial"))
$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
if (-not $Zip) { $Zip = @(Get-ChildItem $here -Filter "godotforge-*.zip" | Sort-Object Name | Select-Object -Last 1).FullName }
if (-not $Godot) { $Godot = @(Get-ChildItem $here -Filter "Godot_v4.7.2-stable_win64.exe" -Recurse | Select-Object -First 1).FullName }
if (-not $Zip -or -not (Test-Path $Zip)) { throw "no godotforge-*.zip next to this script (or pass -Zip)" }
if (-not $Godot -or -not (Test-Path $Godot)) { throw "no Godot_v4.7.2-stable_win64.exe next to this script (or pass -Godot)" }

$t0 = Get-Date
$marks = New-Object System.Collections.ArrayList
function Mark([string]$name, $ok = $true, $detail = $null) {
    $s = [math]::Round(((Get-Date) - $t0).TotalSeconds, 0)
    if ($detail) { $detail = ([string]$detail).Replace($env:USERPROFILE, "~") }   # the result file names no account
    [void]$marks.Add([pscustomobject][ordered]@{ step = $name; seconds = $s; ok = $ok; detail = $detail })
    Write-Host ("[{0,4}s] {1} {2}" -f $s, $(if ($ok) { "OK  " } else { "FAIL" }), $name) -ForegroundColor $(if ($ok) { "Green" } else { "Yellow" })
    if ($detail) { Write-Host "         $detail" }
}
$data = Join-Path $env:LOCALAPPDATA "GodotForge"
$logs = Join-Path $data "logs"
function LogHas([string]$pattern) {
    $files = @(Get-ChildItem $logs -Filter "runtime-*.log" -ErrorAction SilentlyContinue)
    return $files.Count -gt 0 -and (Select-String -Path $files.FullName -Pattern $pattern -Quiet)
}
function WaitLog([string]$pattern, [string]$what, [int]$seconds) {
    Write-Host "         waiting for: $what"
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        if (LogHas $pattern) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

# 0. is this account really new to GodotForge?
$py = @(Get-Command python.exe, python3.exe, py.exe -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })
$creds = @((& cmdkey.exe /list) | Select-String "GodotForge:" | ForEach-Object { $_.Line.Trim() })
$clean = -not (Test-Path $data) -and $creds.Count -eq 0 -and -not (Test-Path $Dest)
Mark "account is new to GodotForge (no data folder, no saved key, no trial folder)" $clean `
    ("Python on PATH: " + $(if ($py.Count) { $py -join ", " } else { "none" }))
if (Test-Path $Dest) { throw "$Dest exists: use a fresh account or pass -Dest" }

# INSTALL.md 2.1-2.3: unpack, install into the sample project (what install.cmd does)
Expand-Archive -Path $Zip -DestinationPath $Dest
$sample = Join-Path $Dest "sample"
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Dest "install.ps1") -Project $sample
$installed = ($LASTEXITCODE -eq 0) -and (Test-Path (Join-Path $sample "addons\godotforge\plugin.cfg"))
Mark "unpacked and installed into sample/ (install.ps1)" $installed $Dest

# INSTALL.md 2.4: open it in Godot (the plugin is already enabled)
$ed = Start-Process -FilePath $Godot -ArgumentList "--editor", "--path", "`"$sample`"" -PassThru
Mark "Godot opened on sample/"
Write-Host ""
Write-Host "Now follow INSTALL.md from step 2.5: the GodotForge panel at the top right." -ForegroundColor Cyan

# INSTALL.md 2.5: the plugin starts the shared Runtime, which connects
Mark "plugin enabled, shared Runtime connected" (WaitLog "editor connected" "the GodotForge panel to say 已连接" 900)
$shared = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.ExecutablePath -like "$data\app\*" }).Count -gt 0
Mark "the Runtime is the shared python.exe (data folder, app\)" $shared

# INSTALL.md 3: the setup card (a key or the local endpoint)
Write-Host "Now the setup card (INSTALL.md section 3): save a key or the local model address, then 完成." -ForegroundColor Cyan
Mark "a model service set up in the card" (WaitLog "API key for \S+ saved|local endpoint saved" "保存 / 保存并检测 in the card" 1800)
Mark "完成 pressed (a provider selected)" (WaitLog "provider selected" "完成 in the card" 900)

# INSTALL.md 4 and TESTING.md: the first answer, then the three permission levels; the developer says when each
# is done and whether it worked
foreach ($m in @("first answer: a question answered in the chat (INSTALL.md 4)",
                 "manual: 为什么角色不动？修复它 - the change group applied, the player moves in the game (TESTING.md 1)",
                 "plan: double jump - questions answered, plan confirmed, works in the game (TESTING.md 2)",
                 "auto: player speed raised to 300 without any decision (TESTING.md 3)")) {
    Write-Host ""
    Write-Host "Next: $m" -ForegroundColor Cyan
    $a = Read-Host "Press Enter when done (type n and Enter if it did not work, with a word on why)"
    Mark $m ($a -notmatch '^\s*n') $(if ($a) { $a } else { $null })
}

$total = [math]::Round(((Get-Date) - $t0).TotalMinutes, 1)
$result = [ordered]@{
    generated_at = (Get-Date).ToString("s"); zip = (Split-Path $Zip -Leaf); godot = (Split-Path $Godot -Leaf)
    total_minutes = $total; within_30_minutes = ($total -le 30); all_ok = -not ($marks | Where-Object { -not $_.ok })
    python_on_path = $py.Count -gt 0; steps = @($marks)
}
$out = Join-Path $Dest "trial_result.json"
[System.IO.File]::WriteAllText($out, ($result | ConvertTo-Json -Depth 4), (New-Object System.Text.UTF8Encoding $false))
Write-Host ""
Write-Host ("total {0} min, all steps ok: {1}; written to {2}" -f $total, $result.all_ok, $out) -ForegroundColor Cyan
Write-Host "Godot can stay open; uninstall / clean up as UNINSTALL.md says when you are done."

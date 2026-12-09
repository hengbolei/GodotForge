# GodotForge: install the plugin into a Godot project, or remove it (M10, G10-1). Shipped at the top of the release
# zip, next to addons/ and runtime/; install.cmd and remove.cmd call it (a folder can be dragged onto them).
#   - The Runtime (with its own Python) is installed once per machine, in the data directory under app/<version>,
#     and shared by every project. A copy that is already there (same build) is kept.
#   - addons/godotforge/ (a few MB) is copied into the project and enabled in project.godot.
#   - -Remove takes the plugin out of the project and disables it; the shared Runtime stays.
# Nothing outside the project and the GodotForge data directory is touched; no administrator rights are needed.
# Usage: install.ps1 [-Project <folder>] [-Remove] [-Force]   (no -Project: a folder picker opens)
param(
    [Parameter(Position = 0)][string]$Project = "",
    [switch]$Remove,
    [switch]$Force   # go on although Godot seems to have the project open
)
$ErrorActionPreference = "Stop"
$utf8 = New-Object System.Text.UTF8Encoding $false
$entry = "res://addons/godotforge/plugin.cfg"

# the language of the messages (M10): GODOTFORGE_LANGUAGE (zh / en, as for the plugin), else the Windows display
# language - Chinese for zh-*, English for anything else
$lang = if ($env:GODOTFORGE_LANGUAGE -in @("zh", "en")) { $env:GODOTFORGE_LANGUAGE } elseif ((Get-UICulture).Name -like "zh*") { "zh" } else { "en" }
function T([string]$zh, [string]$en) { if ($lang -eq "zh") { $zh } else { $en } }

function Fail([string]$msg) { Write-Host ""; Write-Host ("  " + (T "失败：" "Failed: ") + $msg) -ForegroundColor Red; exit 1 }
function Say([string]$msg) { Write-Host "  $msg" }

function Copy-Tree([string]$from, [string]$to) {
    # robocopy: fast for thousands of files and not limited to 260-character paths
    & robocopy.exe $from $to /E /NFL /NDL /NJH /NJS /NP /R:1 /W:1 | Out-Null
    if ($LASTEXITCODE -ge 8) { Fail (T "复制 $from 失败（robocopy $LASTEXITCODE）" "could not copy $from (robocopy $LASTEXITCODE)") }
}

## project.godot: add or take out our entry of [editor_plugins] enabled=PackedStringArray(...); when removing, also
## the probe autoload (the plugin takes it out itself when it is disabled in Godot, but not when it is just deleted).
function Set-PluginEnabled([string]$file, [bool]$on) {
    $text = [IO.File]::ReadAllText($file)
    $nl = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $lines = New-Object System.Collections.Generic.List[string]
    $text -split "`r?`n" | ForEach-Object { $lines.Add($_) }
    $sec = -1
    for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i].Trim() -eq "[editor_plugins]") { $sec = $i; break } }
    $end = $lines.Count
    if ($sec -ge 0) { for ($i = $sec + 1; $i -lt $lines.Count; $i++) { if ($lines[$i].StartsWith("[")) { $end = $i; break } } }
    $at = -1; $items = @()
    if ($sec -ge 0) {
        for ($i = $sec + 1; $i -lt $end; $i++) {
            if ($lines[$i] -match '^enabled\s*=\s*PackedStringArray\((.*)\)\s*$') {
                $at = $i; $items = @([regex]::Matches($Matches[1], '"((?:[^"\\]|\\.)*)"') | ForEach-Object { $_.Groups[1].Value }); break
            }
        }
    }
    $has = $items -contains $entry
    if ($on -and $has) { return $false }
    if ($on) {
        $items = @($items) + $entry
        $line = "enabled=PackedStringArray(" + (($items | ForEach-Object { '"' + $_ + '"' }) -join ", ") + ")"
        if ($at -ge 0) { $lines[$at] = $line }
        elseif ($sec -ge 0) { $lines.Insert($sec + 1, ""); $lines.Insert($sec + 2, $line) }
        else {
            while ($lines.Count -gt 0 -and $lines[$lines.Count - 1].Trim() -eq "") { $lines.RemoveAt($lines.Count - 1) }
            $lines.AddRange([string[]]@("", "[editor_plugins]", "", $line, ""))
        }
    } else {
        $changed = $false
        if ($has) {
            $items = @($items | Where-Object { $_ -ne $entry })
            if ($items.Count -gt 0) { $lines[$at] = "enabled=PackedStringArray(" + (($items | ForEach-Object { '"' + $_ + '"' }) -join ", ") + ")" }
            else {
                $lines.RemoveAt($at); $end--
                # a section left with nothing in it goes too
                $rest = @(); for ($i = $sec + 1; $i -lt $end; $i++) { if ($lines[$i].Trim() -ne "") { $rest += $lines[$i] } }
                if ($rest.Count -eq 0) { $lines.RemoveRange($sec, $end - $sec) }
            }
            $changed = $true
        }
        for ($i = $lines.Count - 1; $i -ge 0; $i--) {
            if ($lines[$i] -match '^GodotForgeProbe\s*=\s*".*res://addons/godotforge/') { $lines.RemoveAt($i); $changed = $true }
        }
        if (-not $changed) { return $false }
    }
    [IO.File]::WriteAllText($file, ($lines -join $nl), $utf8)
    return $true
}

# ---- where things are ---------------------------------------------------------------------------------------------
$addonSrc = Join-Path $PSScriptRoot "addons\godotforge"
$runtimeSrc = Join-Path $PSScriptRoot "runtime"
$infoFile = Join-Path $addonSrc "release.json"
if (-not (Test-Path $infoFile)) { Fail (T "这个脚本要放在解压后的发布包里运行（旁边应有 addons\godotforge\ 与 runtime\）" "run this script from the unzipped release (addons\godotforge\ and runtime\ should be next to it)") }
$info = [IO.File]::ReadAllText($infoFile) | ConvertFrom-Json
# the data directory: the same rule as the plugin and the Runtime (GODOTFORGE_DATA_DIR wins: tests)
$dataDir = if ($env:GODOTFORGE_DATA_DIR) { $env:GODOTFORGE_DATA_DIR } elseif ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "GodotForge" } else { Join-Path $env:USERPROFILE "GodotForge" }
$appDir = Join-Path $dataDir ("app\" + $info.runtime)

if (-not $Project) {
    Add-Type -AssemblyName System.Windows.Forms
    $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
    $dlg.Description = if ($Remove) { T "选择要移除 GodotForge 的 Godot 工程（project.godot 所在的文件夹）" "Choose the Godot project to remove GodotForge from (the folder with project.godot)" } else { T "选择要装入 GodotForge 的 Godot 工程（project.godot 所在的文件夹）" "Choose the Godot project to install GodotForge into (the folder with project.godot)" }
    if ($dlg.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { Fail (T "没有选择工程" "no project was chosen") }
    $Project = $dlg.SelectedPath
}
if ((Test-Path $Project -PathType Leaf) -and (Split-Path $Project -Leaf) -eq "project.godot") { $Project = Split-Path $Project }
if (-not (Test-Path $Project -PathType Container)) { Fail (T "找不到文件夹 $Project" "folder not found: $Project") }
$Project = (Resolve-Path $Project).Path
$godotFile = Join-Path $Project "project.godot"
if (-not (Test-Path $godotFile)) { Fail (T "$Project 里没有 project.godot：请选择 Godot 工程的根目录" "$Project has no project.godot: choose the root folder of a Godot project") }
$dest = Join-Path $Project "addons\godotforge"

Write-Host ""
Write-Host $(if ($Remove) { T "GodotForge $($info.version)：从工程移除 $Project" "GodotForge $($info.version): removing from $Project" } else { T "GodotForge $($info.version)：装入工程 $Project" "GodotForge $($info.version): installing into $Project" })

# Godot rewrites project.godot when it closes a project, and holds the plugin's files: the project must be closed
$open = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'Godot%'" -ErrorAction SilentlyContinue | Where-Object {
    $cl = $_.CommandLine
    $cl -and $cl.Replace("\", "/").ToLowerInvariant().Contains($Project.Replace("\", "/").TrimEnd("/").ToLowerInvariant())
})
if ($open.Count -gt 0 -and -not $Force) { Fail (T "这个工程正在 Godot 中打开：请先关闭它，再运行一次" "the project is open in Godot: close it, then run this again") }

$existing = Test-Path (Join-Path $dest "plugin.cfg")
if ((Test-Path $dest) -and -not ($existing -and (Select-String -Path (Join-Path $dest "plugin.cfg") -Pattern '^name="GodotForge"' -Quiet))) {
    Fail (T "$dest 已经存在，但不是 GodotForge 插件：没有做任何改动" "$dest exists but is not the GodotForge plugin: nothing was changed")
}

if ($Remove) {
    if (Test-Path $dest) { Remove-Item $dest -Recurse -Force; Say (T "已删除 addons\godotforge\" "Deleted addons\godotforge\") } else { Say (T "工程里没有 addons\godotforge\" "The project has no addons\godotforge\") }
    if (Set-PluginEnabled $godotFile $false) { Say (T "已在 project.godot 中停用插件" "Disabled the plugin in project.godot") }
    Say (T "共用的 Runtime 保留在 $appDir（其他工程还在用；都不用时可以删除，见 UNINSTALL.md）" "The shared Runtime stays in $appDir (other projects use it; once none does, you can delete it: see UNINSTALL.en.md)")
    Write-Host ""; Write-Host ("  " + (T "完成。" "Done.")) -ForegroundColor Green
    exit 0
}

# ---- 1. the shared Runtime ------------------------------------------------------------------------------------------
$marker = Join-Path $appDir ".installed"
$have = if (Test-Path $marker) { ([IO.File]::ReadAllText($marker)).Trim() } else { "" }
if ($have -eq $info.build) {
    Say (T "Runtime $($info.runtime) 已经装好（$appDir）" "Runtime $($info.runtime) is already installed ($appDir)")
} else {
    $busy = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($appDir, [StringComparison]::OrdinalIgnoreCase) })
    if ($busy.Count -gt 0) { Fail (T "另一个工程正在使用 Runtime $($info.runtime)：关闭所有打开 GodotForge 的 Godot 工程，再运行一次" "another project is using Runtime $($info.runtime): close every Godot project with GodotForge open, then run this again") }
    Say (T "正在安装 Runtime $($info.runtime)（约 60 MB，只需一次）…" "Installing Runtime $($info.runtime) (about 60 MB, only once)…")
    $tmp = "$appDir.new"
    if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
    Copy-Tree $runtimeSrc $tmp
    [IO.File]::WriteAllText((Join-Path $tmp ".installed"), $info.build, $utf8)
    if (Test-Path $appDir) { Remove-Item $appDir -Recurse -Force }
    Rename-Item $tmp (Split-Path $appDir -Leaf)
    Say (T "已安装 Runtime 到 $appDir" "Installed the Runtime in $appDir")
}

# ---- 2. the plugin in the project -----------------------------------------------------------------------------------
if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }   # (an M8 copy with its own Runtime inside goes too)
Copy-Tree $addonSrc $dest
Say $(if ($existing) { T "已更新 addons\godotforge\" "Updated addons\godotforge\" } else { T "已复制 addons\godotforge\" "Copied addons\godotforge\" })
if (Set-PluginEnabled $godotFile $true) { Say (T "已在 project.godot 中启用插件" "Enabled the plugin in project.godot") } else { Say (T "插件本来就已启用" "The plugin was already enabled") }

Write-Host ""
Write-Host ("  " + (T "完成。用 Godot 4.7.2 打开这个工程，GodotForge 面板会出现在右上方。" "Done. Open the project in Godot 4.7.2; the GodotForge panel appears at the top right.")) -ForegroundColor Green
exit 0

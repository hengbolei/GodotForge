# README pictures (M10): cut the pictures the README shows out of a readme_shots.ps1 run.
#   hero.png      the whole 1600x900 editor window (the plan card)
#   1_ask.png .. 4_code.png   435x640 cuts of the GodotForge panel (and of the code editor for the last one)
# The raw pictures are picked by name, since a real model run does not always give the same cards in the same order.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/readme_crop.ps1 -Lang en -Hero 03_plan -Ask 01_question `
#            -Plan 03_plan -Review 06_step -Code 12_code
param([ValidateSet("en", "zh")][string]$Lang = "en", [string]$Hero, [string]$Ask, [string]$Plan, [string]$Review,
      [string]$Code)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing
$root = Split-Path -Parent $PSScriptRoot
$raw = Join-Path $root "docs\readme\$Lang\raw"
$out = Join-Path $root "docs\readme\$Lang"

function Save-Cut([string]$name, [string]$to, [int]$x, [int]$y, [int]$w, [int]$h) {
    $src = [System.Drawing.Image]::FromFile((Join-Path $raw "$name.png"))
    try {
        if ($src.Width -ne 1600 -or $src.Height -ne 900) { throw "$name.png is $($src.Width)x$($src.Height), not 1600x900" }
        $bmp = New-Object System.Drawing.Bitmap $w, $h
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.DrawImage($src, (New-Object System.Drawing.Rectangle 0, 0, $w, $h), (New-Object System.Drawing.Rectangle $x, $y, $w, $h),
            [System.Drawing.GraphicsUnit]::Pixel)
        $g.Dispose()
        $bmp.Save((Join-Path $out $to), [System.Drawing.Imaging.ImageFormat]::Png)
        $bmp.Dispose()
        Write-Host "  $to <- $name.png ($x,$y ${w}x$h)"
    } finally { $src.Dispose() }
}

$panel = @{ x = 1165; y = 112; w = 435; h = 640 }   # the GodotForge panel, without the composer
Save-Cut $Hero "hero.png" 0 0 1600 900
Save-Cut $Ask "1_ask.png" $panel.x $panel.y $panel.w $panel.h
Save-Cut $Plan "2_plan.png" $panel.x $panel.y $panel.w $panel.h
Save-Cut $Review "3_review.png" $panel.x $panel.y $panel.w $panel.h
Save-Cut $Code "4_code.png" 540 115 435 640       # the script editor: the marked lines and the code they mark

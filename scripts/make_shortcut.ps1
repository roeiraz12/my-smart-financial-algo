# Recreate the desktop shortcut "ערב כלכלי אוטומטי".
#
# Also rebuilds web/icons/app.ico from icon-512.png, because a .lnk cannot
# take a PNG. Safe to re-run; it overwrites both.
#
# This file must stay UTF-8 WITH a BOM: Windows PowerShell 5.1 reads a .ps1
# as the system ANSI codepage without one, and the Hebrew below stops parsing.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$icons = Join-Path $root "web"
$icons = Join-Path $icons "icons"
$ico = Join-Path $icons "app.ico"

Add-Type -AssemblyName System.Drawing
$png = [System.Drawing.Bitmap]::FromFile((Join-Path $icons "icon-512.png"))
$sizes = @(16, 32, 48, 64, 128, 256)
$ms = New-Object System.IO.MemoryStream
$bw = New-Object System.IO.BinaryWriter($ms)
$bw.Write([UInt16]0); $bw.Write([UInt16]1); $bw.Write([UInt16]$sizes.Count)
$blobs = @()
foreach ($s in $sizes) {
    $bmp = New-Object System.Drawing.Bitmap($s, $s)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.InterpolationMode = 'HighQualityBicubic'
    $g.DrawImage($png, 0, 0, $s, $s)
    $g.Dispose()
    $bs = New-Object System.IO.MemoryStream
    $bmp.Save($bs, [System.Drawing.Imaging.ImageFormat]::Png)
    $blobs += , $bs.ToArray()
    $bmp.Dispose()
}
# 256 is written as 0 in an icon directory entry -- the field is one byte.
$offset = 6 + (16 * $sizes.Count)
for ($i = 0; $i -lt $sizes.Count; $i++) {
    $d = if ($sizes[$i] -ge 256) { 0 } else { $sizes[$i] }
    $bw.Write([Byte]$d); $bw.Write([Byte]$d); $bw.Write([Byte]0); $bw.Write([Byte]0)
    $bw.Write([UInt16]1); $bw.Write([UInt16]32)
    $bw.Write([UInt32]$blobs[$i].Length); $bw.Write([UInt32]$offset)
    $offset += $blobs[$i].Length
}
foreach ($b in $blobs) { $bw.Write($b) }
$bw.Flush()
[System.IO.File]::WriteAllBytes($ico, $ms.ToArray())
$png.Dispose()

$lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) "ערב כלכלי אוטומטי.lnk"
$ps = Join-Path $env:SystemRoot "System32"
$ps = Join-Path $ps "WindowsPowerShell"
$ps = Join-Path $ps "v1.0"
$ps = Join-Path $ps "powershell.exe"

$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = $ps
$s.Arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $root "start.ps1") + '"'
$s.WorkingDirectory = $root
$s.IconLocation = "$ico,0"
$s.Description = "מפעיל את אפליקציית התקציב ופותח אותה בדפדפן"
$s.WindowStyle = 1
$s.Save()

Write-Host ""
Write-Host "  נוצר: $lnk" -ForegroundColor Green

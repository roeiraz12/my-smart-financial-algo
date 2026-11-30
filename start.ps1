# "ערב כלכלי אוטומטי" -- what the desktop shortcut runs.
#   .\start.ps1          -> your own files in data/
#   .\start.ps1 -Demo    -> a copy of the synthetic sample-data/
#
# Starts the server if it is not already up, opens the browser on this
# machine, and prints the address to type on the phone. Closing this window
# stops the server, which is the whole point: the app is only reachable while
# you are actually using it.
param([int]$Port = 8000, [switch]$Demo)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$env:PYTHONUTF8 = "1"   # logging Hebrew to a cp1255 console otherwise throws
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$local = "http://127.0.0.1:$Port"

# -Demo: run on a private copy of the synthetic sample-data/ instead of data/.
# The copy keeps the committed samples pristine however much you click around;
# delete demo-data/ to start the demo over.
if ($Demo) {
    $demoDir = Join-Path $root "demo-data"
    if (-not (Test-Path $demoDir)) {
        New-Item -ItemType Directory $demoDir | Out-Null
        Get-ChildItem (Join-Path $root "sample-data") -File | Copy-Item -Destination $demoDir
    }
    $env:BUDGET_DATA_DIR = $demoDir
    Remove-Item Env:BUDGET_DB -ErrorAction SilentlyContinue
    Write-Host "  DEMO: synthetic data from $demoDir" -ForegroundColor Magenta
}

function Test-Up {
    try { (Invoke-WebRequest "$local/api/health" -TimeoutSec 2 -UseBasicParsing).StatusCode -eq 200 }
    catch { $false }
}

Write-Host ""
Write-Host "  ערב כלכלי אוטומטי" -ForegroundColor Green
Write-Host "  ------------------"

# Already running from another window? Just open the browser and stop; two
# uvicorn processes on one port would fail, and the second one owning the
# same sqlite file is not something to invite.
if (Test-Up) {
    Write-Host "  השרת כבר רץ. פותח את הדפדפן." -ForegroundColor Yellow
    Start-Process $local
    Start-Sleep -Seconds 2
    exit 0
}

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "  לא נמצאה סביבת הפייתון ב-.venv" -ForegroundColor Red
    Write-Host "  הרץ קודם:  py -m venv .venv ; .\.venv\Scripts\pip install -r requirements.txt"
    Read-Host "  Enter לסגירה"
    exit 1
}

Write-Host "  מחשב זה:  $local"
Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.PrefixOrigin -eq 'Dhcp' } |
    ForEach-Object { Write-Host "  טלפון:    http://$($_.IPAddress):$Port   ($($_.InterfaceAlias))" -ForegroundColor Cyan }
Write-Host ""
Write-Host "  סגירת החלון הזה מכבה את השרת." -ForegroundColor DarkGray
Write-Host ""

# Open the browser once the server answers, from a side job so the server
# itself can stay in the foreground and own this window.
Start-Job -ScriptBlock {
    param($url)
    for ($i = 0; $i -lt 40; $i++) {
        try {
            if ((Invoke-WebRequest "$url/api/health" -TimeoutSec 1 -UseBasicParsing).StatusCode -eq 200) {
                Start-Process $url
                break
            }
        } catch { Start-Sleep -Milliseconds 500 }
    }
} -ArgumentList $local | Out-Null

# --workers 1: the parse cache and the sqlite writer live in one process.
& $python -m uvicorn app.main:app --host 0.0.0.0 --port $Port --workers 1

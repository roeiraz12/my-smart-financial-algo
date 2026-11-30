# Start the budget app.
#   .\run.ps1            -> LAN accessible on port 8000
#   .\run.ps1 -Local     -> localhost only (secure context: PWA installable)
#   .\run.ps1 -Demo      -> on a copy of the synthetic sample-data/
param([switch]$Local, [switch]$Demo, [int]$Port = 8000)

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$env:PYTHONUTF8 = "1"   # logging Hebrew to a cp1255 console otherwise throws
$bind = if ($Local) { "127.0.0.1" } else { "0.0.0.0" }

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
  Write-Host "DEMO: synthetic data from $demoDir" -ForegroundColor Magenta
}

Write-Host "Starting on http://127.0.0.1:$Port" -ForegroundColor Green
if (-not $Local) {
  Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.PrefixOrigin -eq 'Dhcp' } |
    ForEach-Object { Write-Host "  phone: http://$($_.IPAddress):$Port  ($($_.InterfaceAlias))" -ForegroundColor Cyan }
}

# --workers 1: the parse cache and the sqlite writer live in one process.
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --host $bind --port $Port --workers 1

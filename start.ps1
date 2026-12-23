param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8899,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogDir = Join-Path $AppDir "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$Python = Get-Command python -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1
if (-not $Python) {
    $Python = Get-Command py -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1
}
if (-not $Python) {
    throw "Python 3 was not found in PATH. Install Python 3.10+ and re-run."
}

$PidFile = Join-Path $LogDir "server.pid"
if (Test-Path $PidFile) {
    $OldPid = Get-Content $PidFile -ErrorAction SilentlyContinue
    if ($OldPid -and (Get-Process -Id $OldPid -ErrorAction SilentlyContinue)) {
        Write-Host "NetOps Studio is already running (PID $OldPid) at http://${BindHost}:${Port}" -ForegroundColor Green
        if (-not $NoBrowser) { Start-Process "http://${BindHost}:${Port}" }
        exit 0
    }
}

$OutLog = Join-Path $LogDir "server.out.log"
$ErrLog = Join-Path $LogDir "server.err.log"
$ServerPy = Join-Path $AppDir "server.py"

$Proc = Start-Process -FilePath $Python `
    -ArgumentList "-u", "`"$ServerPy`"", "--host", $BindHost, "--port", "$Port" `
    -WorkingDirectory $AppDir `
    -RedirectStandardOutput $OutLog `
    -RedirectStandardError $ErrLog `
    -WindowStyle Hidden `
    -PassThru

$Proc.Id | Set-Content -Path $PidFile -Encoding ascii
Start-Sleep -Milliseconds 1200

if (Get-Process -Id $Proc.Id -ErrorAction SilentlyContinue) {
    Write-Host "NetOps Studio started (PID $($Proc.Id)) -> http://${BindHost}:${Port}" -ForegroundColor Cyan
    if (-not $NoBrowser) { Start-Process "http://${BindHost}:${Port}" }
} else {
    Write-Host "Failed to start server. Check $ErrLog" -ForegroundColor Red
    if (Test-Path $ErrLog) { Get-Content $ErrLog }
    exit 1
}

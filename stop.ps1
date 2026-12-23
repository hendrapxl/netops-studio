$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $AppDir "logs\server.pid"

if (Test-Path $PidFile) {
    $PidVal = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
    if ($PidVal -and (Get-Process -Id $PidVal -ErrorAction SilentlyContinue)) {
        Stop-Process -Id $PidVal -Force
        Write-Host "Stopped NetOps Studio (PID $PidVal)." -ForegroundColor Yellow
    } else {
        Write-Host "No running NetOps Studio process found for PID $PidVal."
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
} else {
    Write-Host "No server.pid file found."
}

param(
    [switch]$NoRestart,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $AppDir

# Ensure portable MinGit is discoverable if installed in user scope
$MinGit = Join-Path $env:LOCALAPPDATA "Programs\MinGit\cmd"
if ((Test-Path $MinGit) -and ($env:PATH -notlike "*$MinGit*")) {
    $env:PATH = "$MinGit;$env:PATH"
}

$Git = Get-Command git -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1
if (-not $Git) {
    throw "Git was not found in PATH. Install Git and re-run."
}

$Python = Get-Command python -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1
if (-not $Python) {
    $Python = Get-Command py -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1
}
if (-not $Python) {
    throw "Python 3 was not found in PATH. Install Python 3.10+ and re-run."
}

$StopScript = Join-Path $AppDir "stop.ps1"
if (Test-Path $StopScript) {
    Write-Host "[1/3] Stopping running NetOps Studio server..." -ForegroundColor Cyan
    & $StopScript | Out-Null
}

Write-Host "[2/3] Pulling latest updates from GitHub (local data/ is preserved)..." -ForegroundColor Cyan
& $Git pull --ff-only origin main
if ($LASTEXITCODE -ne 0) {
    throw "git pull failed. Make sure you have internet access and no conflicting local edits."
}

Write-Host "[3/3] Updating Python dependencies..." -ForegroundColor Cyan
& $Python -m pip install -r (Join-Path $AppDir "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "pip install failed."
}

Write-Host ""
Write-Host "Updated safely - your local data/ folder was preserved." -ForegroundColor Green

if (-not $NoRestart) {
    $StartScript = Join-Path $AppDir "start.ps1"
    if (Test-Path $StartScript) {
        if ($NoBrowser) {
            & $StartScript -NoBrowser
        } else {
            & $StartScript
        }
    }
}

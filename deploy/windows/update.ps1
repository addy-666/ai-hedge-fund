# One-click update and restart for the AI Fund Windows VPS (API + dashboard + engine).
# Sequence (fail-closed): stop services -> git pull --ff-only -> uv sync --extra mt5 ->
# alembic upgrade head -> npm ci && npm run build -> restart services.
# Any failure stops immediately and leaves services stopped so half-updated code never runs.
$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Backend = Join-Path $Repo "backend"
$Frontend = Join-Path $Repo "frontend"
$StopScript = Join-Path $PSScriptRoot "stop.ps1"
$RestartScript = Join-Path $PSScriptRoot "restart.ps1"

function Invoke-Step([string]$Label, [scriptblock]$Action) {
    Write-Host $Label -ForegroundColor Yellow
    $ErrorActionPreference = "Continue"
    $global:LASTEXITCODE = 0
    & $Action
    if ($LASTEXITCODE -ne 0) {
        throw "$Label failed with exit code $LASTEXITCODE"
    }
}

Write-Host "==========================================" -ForegroundColor Cyan
Write-Host " Updating & Restarting AI Fund Services" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""

try {
    # 1. Stop running services cleanly before pulling/migrating
    Write-Host "[1/6] Stopping existing services..." -ForegroundColor Yellow
    & $StopScript

    # 2. Fast-forward pull from origin (never creates merge commits or discards local config edits)
    Push-Location $Repo
    try {
        Invoke-Step "[2/6] Pulling latest code (git pull --ff-only)..." {
            git pull --ff-only
        }
    } finally {
        Pop-Location
    }

    # 3. Sync backend dependencies (incl. MetaTrader5 extra on Windows)
    Push-Location $Backend
    try {
        Invoke-Step "[3/6] Syncing backend dependencies (uv sync --python 3.12 --extra mt5)..." {
            uv sync --python 3.12 --extra mt5
        }

        # 4. Apply any pending database migrations while services are stopped
        Invoke-Step "[4/6] Running database migrations (alembic upgrade head)..." {
            uv run alembic upgrade head
        }
    } finally {
        Pop-Location
    }

    # 5. Rebuild dashboard frontend
    Push-Location $Frontend
    try {
        Invoke-Step "[5/6] Installing frontend deps and building dashboard (npm ci && npm run build)..." {
            npm ci
            if ($LASTEXITCODE -ne 0) { return }
            npm run build
        }
    } finally {
        Pop-Location
    }

    # 6. Relaunch API + engine via existing restart helper
    Write-Host "[6/6] Starting updated API & engine..." -ForegroundColor Yellow
    & $RestartScript

    Write-Host ""
    Write-Host "[OK] Update and restart complete!" -ForegroundColor Green
    exit 0
} catch {
    Write-Host ""
    Write-Host "[ERROR] Update aborted: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Services were left stopped so half-updated code does not run." -ForegroundColor Red
    Write-Host "Fix the issue above and re-run update.bat (or restart.bat if safe)." -ForegroundColor Yellow
    exit 1
}

#!/usr/bin/env powershell
# Smart Knowledge Assistant - Docker Startup Script
# cd d:\files\OneDrive\Desktop\SKA_01\ska_project
# .\start-docker.ps1
Write-Host "[*] Starting SKA with Docker..." -ForegroundColor Green
Write-Host ""

# Check if Docker is running
docker info >$null 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host "[X] Docker is not running. Please start Docker Desktop." -ForegroundColor Red
    exit 1
}

# Start containers (build if needed)
Write-Host "[*] Building and starting containers..." -ForegroundColor Cyan
docker compose version >$null 2>&1
if ($LASTEXITCODE -eq 0) {
    docker compose up -d --build
} else {
    docker-compose up -d --build
}

if ($LASTEXITCODE -eq 0) {
    Write-Host "[OK] Containers started successfully!" -ForegroundColor Green
    Write-Host ""
    Write-Host "[..] Waiting for services to be ready..." -ForegroundColor Yellow
    Start-Sleep -Seconds 3

    Write-Host ""
    Write-Host "[>] Frontend: http://localhost:3000" -ForegroundColor Cyan
    Write-Host "[>] Backend:  http://localhost:5000" -ForegroundColor Cyan
    Write-Host ""

    # Open links in default browser
    Write-Host "[*] Opening application in browser..." -ForegroundColor Green
    Start-Process "http://localhost:3000"

    Write-Host ""
    Write-Host "[i] View logs: docker-compose logs" -ForegroundColor Yellow
    Write-Host "[i] Stop:      docker-compose down" -ForegroundColor Yellow
} else {
    Write-Host "[X] Failed to start containers" -ForegroundColor Red
    exit 1
}

#!/usr/bin/env powershell
# Smart Knowledge Assistant - Local Development Startup Script
# cd d:\files\OneDrive\Desktop\SKA_01\ska_project
# .\start-local.ps1

Write-Host "[*] Starting SKA locally (no Docker)..." -ForegroundColor Green
Write-Host ""

# Check if venv exists
if (-not (Test-Path ".\venv\Scripts\activate.ps1")) {
    Write-Host "[!] Virtual environment not found. Creating one..." -ForegroundColor Yellow
    python -m venv venv
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[X] Failed to create virtual environment" -ForegroundColor Red
        exit 1
    }
}

# Activate venv and install backend deps
Write-Host "[*] Activating virtual environment..." -ForegroundColor Cyan
& .\venv\Scripts\activate.ps1

Write-Host "[*] Installing backend dependencies..." -ForegroundColor Cyan
pip install -r requirements.txt --quiet
if ($LASTEXITCODE -ne 0) {
    Write-Host "[X] Failed to install backend dependencies" -ForegroundColor Red
    exit 1
}
Write-Host "[OK] Backend dependencies ready" -ForegroundColor Green

# Start backend in background
Write-Host ""
Write-Host "[*] Starting backend on port 5000..." -ForegroundColor Cyan
$backendJob = Start-Job -ScriptBlock {
    Set-Location $using:PWD
    & .\venv\Scripts\activate.ps1
    python -m backend.app
}

# Check if frontend node_modules exist
if (-not (Test-Path ".\frontend\node_modules")) {
    Write-Host "[*] Installing frontend dependencies..." -ForegroundColor Cyan
    Push-Location .\frontend
    npm install
    Pop-Location
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[X] Failed to install frontend dependencies" -ForegroundColor Red
        Stop-Job $backendJob -ErrorAction SilentlyContinue
        Remove-Job $backendJob -ErrorAction SilentlyContinue
        exit 1
    }
}

# Start frontend
Write-Host "[*] Starting frontend on port 3000..." -ForegroundColor Cyan
$frontendJob = Start-Job -ScriptBlock {
    Set-Location "$using:PWD\frontend"
    npm run dev -- --port 3000
}

Start-Sleep -Seconds 3

Write-Host ""
Write-Host "=====================================" -ForegroundColor Green
Write-Host "   SKA is running locally!" -ForegroundColor Green
Write-Host "=====================================" -ForegroundColor Green
Write-Host ""
Write-Host "[>] Frontend: http://localhost:3000" -ForegroundColor Cyan
Write-Host "[>] Backend:  http://localhost:5000" -ForegroundColor Cyan
Write-Host ""
Write-Host "[*] Opening application in browser..." -ForegroundColor Green
Start-Process "http://localhost:3000"

Write-Host ""
Write-Host "[i] Press Ctrl+C to stop both servers" -ForegroundColor Yellow
Write-Host ""

# Wait and show logs
try {
    while ($true) {
        Receive-Job $backendJob -ErrorAction SilentlyContinue
        Receive-Job $frontendJob -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 1
    }
} finally {
    Write-Host ""
    Write-Host "[*] Stopping servers..." -ForegroundColor Yellow
    Stop-Job $backendJob -ErrorAction SilentlyContinue
    Stop-Job $frontendJob -ErrorAction SilentlyContinue
    Remove-Job $backendJob -ErrorAction SilentlyContinue
    Remove-Job $frontendJob -ErrorAction SilentlyContinue
    Write-Host "[OK] Servers stopped" -ForegroundColor Green
}

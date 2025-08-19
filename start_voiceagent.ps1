# Simple Twilio + OpenAI Setup Script
# No special characters to avoid parsing issues

Write-Host "=== Twilio OpenAI Setup ===" -ForegroundColor Green

# Check for OpenAI API key
if (-not $env:OPENAI_API_KEY) {
    Write-Host "OPENAI_API_KEY not found" -ForegroundColor Red
    $apiKey = Read-Host "Enter your OpenAI API key"
    if (-not $apiKey) {
        Write-Host "API key required. Exiting." -ForegroundColor Red
        exit 1
    }
    $env:OPENAI_API_KEY = $apiKey
    Write-Host "OpenAI API key set" -ForegroundColor Green
}

# Check if ngrok is installed
try {
    $null = Get-Command ngrok -ErrorAction Stop
    Write-Host "ngrok found" -ForegroundColor Green
} catch {
    Write-Host "ngrok not found. Install from: https://ngrok.com/download" -ForegroundColor Red
    exit 1
}

# Kill existing ngrok processes
Write-Host "Cleaning up ngrok processes..." -ForegroundColor Yellow
Get-Process -Name "ngrok" -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2

# Start ngrok
Write-Host "Starting ngrok on port 8000..." -ForegroundColor Yellow
$ngrokProcess = Start-Process -FilePath "ngrok" -ArgumentList "http", "8000" -NoNewWindow -PassThru

# Wait for ngrok
Write-Host "Waiting for ngrok..." -ForegroundColor Yellow
Start-Sleep -Seconds 8

# Get ngrok URL
$publicUrl = $null
$attempts = 0
$maxAttempts = 10

while ($attempts -lt $maxAttempts -and -not $publicUrl) {
    try {
        Write-Host "Getting ngrok URL (attempt $($attempts + 1))..." -ForegroundColor Yellow
        $ngrokData = Invoke-RestMethod -Uri "http://127.0.0.1:4040/api/tunnels" -TimeoutSec 5
        $httpsTraffic = $ngrokData.tunnels | Where-Object { $_.proto -eq "https" }
        
        if ($httpsTraffic) {
            $publicUrl = $httpsTraffic.public_url
            Write-Host "Found ngrok URL: $publicUrl" -ForegroundColor Green
        }
    } catch {
        Write-Host "Failed to get ngrok API, retrying..." -ForegroundColor Yellow
    }
    
    if (-not $publicUrl) {
        Start-Sleep -Seconds 2
        $attempts++
    }
}

if (-not $publicUrl) {
    Write-Host "Failed to get ngrok URL" -ForegroundColor Red
    Write-Host "Try running 'ngrok http 8000' manually" -ForegroundColor Yellow
    Stop-Process -Id $ngrokProcess.Id -Force -ErrorAction SilentlyContinue
    exit 1
}

# Set PUBLIC_URL
$env:PUBLIC_URL = ($publicUrl -replace "^https://", "")

Write-Host ""
Write-Host "Setup Complete:" -ForegroundColor Green
Write-Host "Public URL: $publicUrl" -ForegroundColor Cyan
Write-Host "PUBLIC_URL: $env:PUBLIC_URL" -ForegroundColor Cyan
Write-Host ""

# Display Twilio URLs
Write-Host "Twilio Configuration:" -ForegroundColor Green
Write-Host "Voice Webhook: $publicUrl/voice" -ForegroundColor Cyan
Write-Host "Status Callback: $publicUrl/webhook" -ForegroundColor Cyan
Write-Host "WebSocket URL: $($publicUrl -replace 'https://', 'wss://')/stream" -ForegroundColor Cyan
Write-Host ""

# Check Python
Write-Host "Checking Python..." -ForegroundColor Yellow
try {
    $pythonVer = python --version 2>&1
    Write-Host "Python found: $pythonVer" -ForegroundColor Green
} catch {
    Write-Host "Python not found. Install Python 3.7+" -ForegroundColor Red
    Stop-Process -Id $ngrokProcess.Id -Force -ErrorAction SilentlyContinue
    exit 1
}

# Check packages
$packages = @("quart", "aiohttp", "hypercorn")
$missing = @()

foreach ($pkg in $packages) {
    python -c "import $pkg" 2>$null
    if ($LASTEXITCODE -ne 0) {
        $missing += $pkg
    }
}

if ($missing.Count -gt 0) {
    Write-Host "Installing packages: $($missing -join ', ')" -ForegroundColor Yellow
    foreach ($pkg in $missing) {
        pip install $pkg
    }
} else {
    Write-Host "All Python packages installed" -ForegroundColor Green
}

# Run app
Write-Host ""
Write-Host "Starting application..." -ForegroundColor Green
Write-Host "Press Ctrl+C to stop" -ForegroundColor Yellow
Write-Host "================================" -ForegroundColor Gray

if (-not (Test-Path "main.py")) {
    Write-Host "main.py not found" -ForegroundColor Red
    Write-Host "Save the Python script as main.py" -ForegroundColor Yellow
    Stop-Process -Id $ngrokProcess.Id -Force -ErrorAction SilentlyContinue
    exit 1
}

try {
    python main.py
} catch {
    Write-Host "Error running app: $_" -ForegroundColor Red
} finally {
    Write-Host ""
    Write-Host "Cleaning up..." -ForegroundColor Yellow
    if ($ngrokProcess -and -not $ngrokProcess.HasExited) {
        Stop-Process -Id $ngrokProcess.Id -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped ngrok" -ForegroundColor Green
    }
    Write-Host "Done" -ForegroundColor Green
}
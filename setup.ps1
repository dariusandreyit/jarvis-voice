# One-time setup for Jarvis.   Right-click > Run with PowerShell,  or:  powershell -ExecutionPolicy Bypass -File setup.ps1
# Add -Gpu to also install NVIDIA libraries so speech recognition runs on your graphics card (~1 GB).
param([switch]$Gpu)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating Python environment..."
    py -3 -m venv .venv
}
Write-Host "Installing packages (first time takes a few minutes)..."
& .venv\Scripts\python.exe -m pip install --upgrade pip --quiet
& .venv\Scripts\python.exe -m pip install -r requirements.txt --quiet

if ($Gpu) {
    Write-Host "Installing NVIDIA CUDA libraries for GPU speech recognition..."
    & .venv\Scripts\python.exe -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10" --quiet
}

Write-Host "Downloading the speech recognition model (about 500 MB, once)..."
& .venv\Scripts\python.exe -c "from faster_whisper import WhisperModel; WhisperModel('small.en', device='cpu', compute_type='int8')"

$claude = ".venv\Lib\site-packages\claude_agent_sdk\_bundled\claude.exe"
$status = & $claude auth status | ConvertFrom-Json
if (-not $status.loggedIn) {
    Write-Host ""
    Write-Host "Jarvis needs to sign in to Claude once (the desktop app keeps its own login)."
    Write-Host "A browser window will open. Sign in with your Claude account."
    & $claude auth login
}

Write-Host ""
Write-Host "Done. Start Jarvis with start-jarvis.bat"

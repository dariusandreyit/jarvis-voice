@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up Jarvis...
  powershell -ExecutionPolicy Bypass -File setup.ps1
)
".venv\Scripts\python.exe" -m jarvis %*
if errorlevel 1 pause
